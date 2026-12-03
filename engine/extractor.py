"""Stage 3: find the invoice fields in the lines of text.

The extractor works on labels and layout, not on a fixed template. It reads the vendor
header, the label/value pairs (invoice number, dates, PO reference), the item table, and the
summary rows (subtotal, charges, tax, total). Every field keeps its confidence and the line it
came from, so a person can check it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from . import config
from .reader import Line
from .util import (Money, desc_similarity, find_dates, find_money, parse_money, parse_number)

LogFn = Callable[..., None]


def _noop(*a, **k):  # pragma: no cover
    pass


@dataclass
class Field:
    value: Any
    conf: float
    evidence: str = ""
    page: int = 1
    source: str = "label"        # label | heuristic | derived | llm

    def to_dict(self) -> dict:
        v = self.value.isoformat() if isinstance(self.value, date) else self.value
        return dict(value=v, confidence=round(self.conf, 3), evidence=self.evidence, page=self.page, source=self.source)


@dataclass
class Extraction:
    fields: dict[str, Field] = field(default_factory=dict)
    items: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)          # summary rows (subtotal, tax, total ...)
    po_refs: list[Field] = field(default_factory=list)
    flags: dict[str, Any] = field(default_factory=dict)
    subject: str = ""
    text: str = ""

    def val(self, name: str, default=None):
        f = self.fields.get(name)
        return f.value if f is not None else default

    def conf(self, name: str) -> float:
        f = self.fields.get(name)
        return f.conf if f is not None else 0.0

    def to_dict(self) -> dict:
        return dict(
            fields={k: v.to_dict() for k, v in self.fields.items()},
            items=self.items, rows=self.rows,
            po_refs=[p.to_dict() for p in self.po_refs],
            flags=self.flags, subject=self.subject)


# ----------------------------------------------------------------------------
# Patterns
# ----------------------------------------------------------------------------
_TOKEN = r"[A-Z0-9][A-Z0-9\-/_.]*"
RE_INV_NO = re.compile(
    r"(?i)(?<![A-Za-z])(?:invoice|inv|bill|document|doc)\.?\s*(?:(?:no|number|num|nr)\b\.?|#)\s*[:#\-]?\s*(?P<v>" + _TOKEN + r")")
RE_INV_COLON = re.compile(r"(?i)(?<![A-Za-z])invoice\s*:\s*(?P<v>" + _TOKEN + r")")
RE_PO_LABEL = re.compile(
    r"(?i)(?<![A-Za-z])(?:purchase\s*order|customer\s*po|your\s*po|po\s*ref(?:erence)?|your\s*ref(?:erence)?|"
    r"order\s*(?:no|number|ref)|p\.?\s?o\.?)(?![\-\d])\b\.?\s*(?:no\b\.?|number|#)?\s*[:#\-]?\s*(?P<v>" + _TOKEN + r")")
RE_PO_TOKEN = re.compile(r"(?<![A-Za-z0-9])P[O0][-\s]?(\d{4})[-\s]?(\d{3,5})(?![0-9])", re.I)
RE_EIN = re.compile(r"(?<![\d-])(\d{2}-\d{7})(?![\d-])")
RE_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
RE_TERMS = re.compile(r"(?i)\bnet\s*(\d{1,3})\b")
RE_RECEIPT = re.compile(r"(?i)due\s+on\s+receipt")
RE_CREDIT = re.compile(r"(?i)\b(credit\s+(?:note|memo)|credit\s+advice)\b")
RE_INVOICE_WORD = re.compile(r"(?i)\b(invoice|tax\s+invoice|freight\s+bill|bill\s*/\s*invoice|bill\s+no)\b")
RE_HEADER = re.compile(
    r"(?i)^\W*(?:sr\.?|s\.?\s?no\.?|no\.?|#|sl\.?)?\s*\b(description|item|items|particulars|details|service|services)\b.*"
    r"\b(amount|total|price|rate|unit|qty|quantity)\b")
RE_SR_HEADER = re.compile(r"(?i)^\W*(sr|s\.?\s?no|no|#|sl)\b")

RE_SUBTOTAL = re.compile(
    r"(?i)\b(sub\s*-?\s*total|net\s+amount|net\s+total|amount\s+before\s+tax|taxable\s+(?:value|amount)|"
    r"total\s+(?:excl\w*|excluding|before|ex)\b)")
RE_TOTAL = re.compile(
    r"(?i)\b(grand\s+total|total\s+due|amount\s+due|balance\s+due|total\s+payable|amount\s+payable|"
    r"invoice\s+total|net\s+payable|total\s+amount|total)\b(?!\s+tax)")
RE_TOTAL_STRONG = re.compile(
    r"(?i)\b(amount\s+due|balance\s+due|total\s+due|total\s+payable|amount\s+payable|net\s+payable)\b")
RE_TAX = re.compile(r"(?i)\b(sales\s+tax|service\s+tax|tax|vat|gst|hst|igst|cgst|sgst)\b")
RE_TAX_EXCL = re.compile(r"(?i)\b(tax|vat|gst)\s*(id|invoice|reg\w*|no\b|number|point)|gstin|tax\s+id")
RE_EMBEDDED = re.compile(
    r"(?i)(\b(tax|vat|gst)\s+(is\s+)?(included|incl\w*)|\bincl\w*\s*(of\s+)?(tax|vat|gst)|\binclusive\b|\bincludes\b)")
RE_ADJUST = re.compile(r"(?i)(^\W*less\b|\b(discount|rebate|credit|deposit|advance|prepaid|amount\s+paid|already\s+paid)\b)")
RE_CHARGE = re.compile(r"(?i)\b(freight|shipping|delivery|handling|postage|surcharge|fuel|courier|packing|insurance|fee|fees)\b")
RE_META = re.compile(r"(?i)\b(invoice|date|due|terms|tax\s+id|bill\s+to|phone|tel|fax|po\b|purchase\s+order|page)\b")
RE_TITLE = re.compile(r"(?i)^\W*(tax\s+invoice|invoice|freight\s+bill|bill\s*/\s*invoice|bill|statement|credit\s+note)\W*$")
RE_TITLE_WORDS = re.compile(r"(?i)\b(tax\s+invoice|freight\s+bill|bill\s*/\s*invoice|invoice)\b")

DUE_CTX = re.compile(r"(?i)\b(due|pay\s*by|payable\s+by|pay\s*on)\b")
SKIP_CTX = re.compile(r"(?i)\b(order|delivery|shipping|ship|service|period|received|effective|valid|until|expir\w*)\b|po\s*date")
STRONG_DATE = re.compile(r"(?i)\b(invoice\s*date|date\s*of\s*issue|issue\s*date|issued|bill\s*date|tax\s*point)\b")
WEAK_DATE = re.compile(r"(?i)\b(dated|date|dt)\b")


def _strip_label(label: str) -> str:
    return label.strip().rstrip(" :(-$").strip()


def _norm_po(raw: str) -> str:
    t = raw.upper().replace(" ", "-").replace("_", "-").strip("-.,;:")
    m = re.fullmatch(r"P[O0]-?(\d{4})-?(\d{3,5})", t)
    if m:
        return f"PO-{m.group(1)}-{m.group(2)}"
    return t


def _conf(base: float, line: Line) -> float:
    return round(base * (line.conf if line.method == "ocr" else 1.0), 3)


# ----------------------------------------------------------------------------
# Item rows
# ----------------------------------------------------------------------------
def parse_item_line(text: str, strip_serial: bool) -> dict | None:
    toks = text.split()
    if len(toks) < 2:
        return None
    amt = parse_money(toks[-1])
    if amt is None:
        return None
    qty = unit = None
    rest = toks[:-1]
    if len(toks) >= 4:
        u = parse_money(toks[-2])
        q = parse_number(toks[-3])
        if u is not None and q is not None and ("." in toks[-2] or "$" in toks[-2]):
            qty, unit = q, u
            rest = toks[:-3]
    if strip_serial and rest and re.fullmatch(r"\d{1,2}[.'`)\]]*", rest[0]) and len(rest) > 1:
        rest = rest[1:]
    desc = " ".join(rest).strip(" .'`|:-")
    if not re.search(r"[A-Za-z]{2,}", desc):
        return None
    calc_ok = True
    if qty is not None and unit is not None:
        calc_ok = abs(qty * unit - amt) <= max(0.02, 0.005 * abs(amt))
    return dict(desc=desc, qty=qty, unit_price=unit, amount=amt, calc_ok=calc_ok)


def classify_label(label: str) -> str | None:
    lab = label.lower()
    if RE_SUBTOTAL.search(lab):
        return "subtotal"
    if RE_TOTAL.search(lab) and not RE_TAX_EXCL.search(lab):
        return "total"
    if RE_TAX.search(lab) and not RE_TAX_EXCL.search(lab):
        return "tax"
    if RE_ADJUST.search(lab):
        return "adjust"
    if RE_CHARGE.search(lab):
        return "charge"
    return None


# ----------------------------------------------------------------------------
# Main entry
# ----------------------------------------------------------------------------
def extract(lines: list[Line], log: LogFn = _noop) -> Extraction:
    ex = Extraction()
    texts = [l.text for l in lines]
    ex.text = "\n".join(texts)
    n = len(lines)

    ex.flags["credit_note"] = bool(RE_CREDIT.search(ex.text))

    # ---- classify money lines ------------------------------------------------
    info: list[dict | None] = []
    for t in texts:
        ms = find_money(t)
        if not ms:
            info.append(None)
            continue
        label = _strip_label(t[: ms[0].start])
        info.append(dict(moneys=ms, label=label, kind=classify_label(label)))

    # ---- table region ----------------------------------------------------------
    hdr = next((i for i, t in enumerate(texts) if info[i] is None and RE_HEADER.search(t)), None)
    start = (hdr + 1) if hdr is not None else 0
    end = next((i for i in range(start, n) if info[i] and info[i]["kind"] in ("subtotal", "total", "tax")), None)
    strip_serial = bool(hdr is not None and RE_SR_HEADER.search(texts[hdr]))
    item_end = end if end is not None else n
    if hdr is not None:
        log(f"Item table header found on line {hdr + 1}: \"{texts[hdr]}\".", line=hdr + 1)
    else:
        log("No item table header found. Reading every amount row above the totals as an item.", level="warn")

    for i in range(start, item_end):
        if not info[i]:
            continue
        if hdr is None and RE_META.search(texts[i]):
            continue
        it = parse_item_line(texts[i], strip_serial)
        if it:
            it.update(line_no=len(ex.items) + 1, evidence=texts[i], page=lines[i].page, conf=_conf(0.9, lines[i]))
            ex.items.append(it)
    log(f"Item rows read: {len(ex.items)}.", data=dict(rows=len(ex.items)))

    # ---- summary rows -------------------------------------------------------------
    summary_from = end if end is not None else n
    for i in range(summary_from, n):
        d = info[i]
        if not d or not d["kind"]:
            continue
        amt = d["moneys"][-1].value
        kind = d["kind"]
        if kind == "adjust" and amt > 0:
            amt = -amt
        row = dict(kind=kind, label=d["label"], amount=amt, evidence=texts[i], page=lines[i].page,
                   conf=_conf(0.95, lines[i]), embedded=bool(RE_EMBEDDED.search(d["label"])))
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", texts[i])
        if m:
            row["rate"] = float(m.group(1))
        ex.rows.append(row)

    # ---- subtotal / tax / total fields -------------------------------------------------
    sub = next((r for r in ex.rows if r["kind"] == "subtotal"), None)
    if sub:
        ex.fields["subtotal"] = Field(sub["amount"], sub["conf"], sub["evidence"], sub["page"], "label")
    elif ex.items:
        s = round(sum(i["amount"] for i in ex.items), 2)
        ex.fields["subtotal"] = Field(s, 0.7, "sum of the item rows", ex.items[0]["page"], "derived")

    tax_rows = [r for r in ex.rows if r["kind"] == "tax"]
    total_rows = [r for r in ex.rows if r["kind"] == "total"]
    embedded = any(r["embedded"] for r in tax_rows + total_rows)
    ex.flags["tax_embedded"] = embedded
    if tax_rows:
        tax_amt = round(sum(r["amount"] for r in tax_rows), 2)
        c = min(r["conf"] for r in tax_rows)
        ex.fields["tax_amount"] = Field(tax_amt, c, "; ".join(r["evidence"] for r in tax_rows), tax_rows[0]["page"], "label")
        rates = [r["rate"] for r in tax_rows if "rate" in r]
        if rates:
            ex.fields["tax_rate"] = Field(rates[0], c, tax_rows[0]["evidence"], tax_rows[0]["page"], "label")

    chosen_total = None
    strong = [r for r in total_rows if RE_TOTAL_STRONG.search(r["label"])]
    grand = [r for r in total_rows if re.search(r"(?i)grand\s+total", r["label"])]
    if strong:
        chosen_total = strong[-1]
    elif grand:
        chosen_total = grand[-1]
    elif total_rows:
        chosen_total = total_rows[-1]
    if chosen_total:
        ex.fields["total"] = Field(chosen_total["amount"], chosen_total["conf"], chosen_total["evidence"],
                                   chosen_total["page"], "label")

    adj = [r for r in ex.rows if r["kind"] == "adjust"]
    chg = [r for r in ex.rows if r["kind"] == "charge"]
    ex.flags["adjustments"] = round(sum(r["amount"] for r in adj), 2)
    ex.flags["charges"] = round(sum(r["amount"] for r in chg), 2)
    ex.flags["adjustment_rows"] = [dict(label=r["label"], amount=r["amount"]) for r in adj]
    ex.flags["charge_rows"] = [dict(label=r["label"], amount=r["amount"]) for r in chg]

    # ---- currency --------------------------------------------------------------------------
    counts: dict[str, int] = {}
    for d in info:
        if d:
            for m in d["moneys"]:
                if m.currency:
                    counts[m.currency] = counts.get(m.currency, 0) + 1
    if counts:
        cur = max(counts, key=counts.get)
        ex.fields["currency"] = Field(cur, 0.95, f"{counts[cur]} amounts carry the {cur} symbol or code", 1, "label")

    # ---- invoice number ------------------------------------------------------------------------
    for rx in (RE_INV_NO, RE_INV_COLON):
        hit = None
        for i, t in enumerate(texts):
            for m in rx.finditer(t):
                v = m.group("v").strip(".,;:")
                if re.search(r"\d", v) and len(v) >= 3:
                    hit = (i, v)
                    break
            if hit:
                break
        if hit:
            i, v = hit
            ex.fields["invoice_number"] = Field(v.upper(), _conf(0.95, lines[i]), texts[i], lines[i].page, "label")
            break

    # ---- dates --------------------------------------------------------------------------------------
    inv_c: list[tuple[int, int, Any, Line, str, bool]] = []
    due_c: list[tuple[int, Any, Line, str]] = []
    first_unlabelled = None
    for i, t in enumerate(texts):
        for fd in find_dates(t):
            ctx = t[: fd.start][-28:]
            snippet = " ".join(t[: fd.end].split()[-3:])          # the label and the date, not the whole line
            if not re.search(r"[A-Za-z]{2,}", ctx) and i > 0:
                ctx = texts[i - 1][-28:]
                snippet = f"{' '.join(texts[i - 1].split()[-2:])} {fd.raw}"
            if DUE_CTX.search(ctx):
                due_c.append((i, fd.value, lines[i], snippet))
            elif SKIP_CTX.search(ctx):
                continue
            elif STRONG_DATE.search(ctx):
                inv_c.append((2, i, fd.value, lines[i], snippet, fd.ambiguous))
            elif WEAK_DATE.search(ctx):
                inv_c.append((1, i, fd.value, lines[i], snippet, fd.ambiguous))
            elif first_unlabelled is None and i < 30:
                first_unlabelled = (i, fd.value, lines[i], snippet, fd.ambiguous)
    if inv_c:
        inv_c.sort(key=lambda x: (-x[0], x[1]))
        s, i, v, ln, t, amb = inv_c[0]
        ex.fields["invoice_date"] = Field(v, _conf(0.95 if s == 2 else 0.9, ln), t, ln.page, "label")
        ex.flags["date_ambiguous"] = amb
    elif first_unlabelled:
        i, v, ln, t, amb = first_unlabelled
        ex.fields["invoice_date"] = Field(v, _conf(0.5, ln), t, ln.page, "heuristic")
        ex.flags["date_ambiguous"] = amb
    if due_c:
        i, v, ln, t = due_c[0]
        ex.fields["due_date"] = Field(v, _conf(0.9, ln), t, ln.page, "label")

    # ---- payment terms ---------------------------------------------------------------------------------
    for i, t in enumerate(texts):
        m = RE_TERMS.search(t)
        if m:
            ex.fields["payment_terms_days"] = Field(int(m.group(1)), _conf(0.9, lines[i]), t, lines[i].page, "label")
            break
        if RE_RECEIPT.search(t):
            ex.fields["payment_terms_days"] = Field(0, _conf(0.9, lines[i]), t, lines[i].page, "label")
            break

    # ---- PO references ---------------------------------------------------------------------------------------
    seen: dict[str, Field] = {}
    for i, t in enumerate(texts):
        for m in RE_PO_LABEL.finditer(t):
            v = m.group("v").strip(".,;:")
            if re.search(r"\d", v) and len(v) >= 4:
                key = _norm_po(v)
                seen.setdefault(key, Field(key, _conf(0.95, lines[i]), t, lines[i].page, "label"))
        for m in RE_PO_TOKEN.finditer(t):
            key = _norm_po(m.group(0))
            seen.setdefault(key, Field(key, _conf(0.85, lines[i]), t, lines[i].page, "label"))
    ex.po_refs = list(seen.values())
    if ex.po_refs:
        ex.fields["po_reference"] = ex.po_refs[0]

    # ---- vendor identity hints ---------------------------------------------------------------------------------
    buyer_hit = lambda s: any(b in s.lower() for b in config.BUYER_ALIASES)
    head_idx = None
    for i, t in enumerate(texts[:14]):
        if RE_TITLE.match(t) or buyer_hit(t):
            continue
        cleaned = RE_TITLE_WORDS.sub(" ", t)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -:|/")
        letters = re.sub(r"[^A-Za-z]", "", cleaned)
        if len(cleaned.split()) >= 2 and len(letters) >= 6 and len(letters) / max(1, len(cleaned.replace(" ", ""))) > 0.7 \
                and not re.search(r"@|www\.|http|\d{3}", cleaned) and not RE_META.search(cleaned):
            head_idx = i
            ex.fields["vendor_name"] = Field(cleaned, _conf(0.6, lines[i]), t, lines[i].page, "heuristic")
            break
    ein_hits = []
    for i, t in enumerate(texts):
        if buyer_hit(t):
            continue
        for m in RE_EIN.finditer(t):
            ein_hits.append((m.group(1), i))
    if ein_hits:
        v, i = ein_hits[0]
        ex.fields["vendor_tax_id"] = Field(v, _conf(0.9, lines[i]), texts[i], lines[i].page, "label")
    doms = []
    for i, t in enumerate(texts):
        for m in RE_EMAIL.finditer(t):
            doms.append(m.group(1).lower())
    ex.flags["email_domains"] = sorted(set(doms))

    # ---- subject / description text -------------------------------------------------------------------------------------
    subj = ""
    for i, t in enumerate(texts):
        if re.match(r"(?i)^\s*(re|subject|regarding)\s*:", t):
            subj = re.sub(r"(?i)^\s*(re|subject|regarding)\s*:\s*", "", t)
            break
    if not subj and hdr is not None:
        bill = next((i for i, t in enumerate(texts) if re.match(r"(?i)^\s*bill\s+to\b", t)), None)
        if bill is not None:
            cands = [texts[j] for j in range(bill + 4, hdr) if re.search(r"[A-Za-z]{3,}", texts[j])]
            if cands:
                subj = cands[0]
    ex.subject = subj

    ex.flags["looks_like_invoice"] = bool(
        RE_INVOICE_WORD.search(ex.text) or ("total" in ex.fields and (ex.items or "subtotal" in ex.fields)))
    return ex
