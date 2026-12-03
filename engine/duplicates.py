"""Stage 6: has this invoice been seen before?

Three layers:
1. The very same file (SHA-256).
2. The same vendor and the same invoice number.
3. A likely re-send under a new number: same vendor, same amount, same PO, same lines, close date.
   Each signal adds to a score. A high score is refused. A middle score goes to a person.
"""
from __future__ import annotations

from . import config, db
from .model import Ctx, Finding, StageResult
from .util import days_between, money, norm_invoice_no, ratio, sha1_text, tokens

STAGE = "duplicates"


def fingerprint(items: list[dict]) -> str:
    """A hash of what was billed, independent of layout, invoice number, and date."""
    if not items:
        return ""
    rows = []
    for it in items:
        rows.append((" ".join(sorted(set(tokens(it["desc"])))), round(it["qty"] or 0, 3),
                     round(it["unit_price"] or 0, 2), round(it["amount"], 2)))
    rows.sort()
    return sha1_text(repr(rows))


def _num_similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return (len(short) >= 4 and long_.startswith(short)) or ratio(a, b) >= 0.8


def check_duplicates(ctx: Ctx) -> StageResult:
    ex = ctx.ex
    res = StageResult()
    cur = ex.val("currency", "")
    run_id = ctx.run_id

    same = db.hash_seen(ctx.conn, ctx.file_hash, exclude_run=run_id)
    if same:
        ctx.add(Finding("DUP_SAME_FILE", "reject", STAGE, "This exact file was already processed",
                        f"The file has the same SHA-256 hash as run #{same['id']} ({same['filename']}, "
                        f"decision {db.effective_decision(same)}).",
                        action=f"Do not process again. See run #{same['id']}.",
                        vendor_note="We already received this exact invoice file. We will not pay it twice.",
                        evidence=dict(original_run=same["id"])))
        res.status, res.summary = "fail", f"Same file as run #{same['id']}"
        res.data = dict(kind="same_file", original_run=same["id"])
        return res
    ctx.log("File hash is new: no identical file was processed before.")

    if ctx.vendor is None:
        res.status, res.summary = "skipped", "Vendor unknown, so invoice numbers cannot be compared"
        ctx.log("Skipped number and similarity checks: vendor is not known.", level="warn")
        return res

    inv_no = norm_invoice_no(ex.val("invoice_number"))
    total = ex.val("total")
    net = ctx.derived.get("net")
    fp = fingerprint(ex.items)
    ctx.derived["fingerprint"] = fp
    po_now = {p.value for p in ex.po_refs}
    inv_date = ex.val("invoice_date")

    rows = [r for r in db.ledger_rows(ctx.conn, exclude_run=run_id) if r["vendor_id"] == ctx.vendor["vendor_id"]]
    ctx.log(f"Compared with {len(rows)} earlier invoice(s) from {ctx.vendor['name']}.", data=dict(compared=len(rows)))

    best = None
    for r in rows:
        prev = r["result"].get("invoice", {})
        prev_no = norm_invoice_no(prev.get("invoice_number"))
        if inv_no and prev_no and inv_no == prev_no:
            ctx.add(Finding("DUP_SAME_NUMBER", "reject", STAGE, "Same vendor and same invoice number",
                            f"{ctx.vendor['name']} already sent invoice {prev.get('invoice_number')} (run #{r['id']}, "
                            f"decision {db.effective_decision(r)}).",
                            action=f"Do not pay. The original is run #{r['id']}.",
                            vendor_note=f"Invoice {prev.get('invoice_number')} was already received. We will not pay it twice.",
                            evidence=dict(original_run=r["id"], invoice_number=prev.get("invoice_number"))))
            res.status, res.summary = "fail", f"Same invoice number as run #{r['id']}"
            res.data = dict(kind="same_number", original_run=r["id"])
            return res
        parts = {}
        pt = prev.get("total")
        parts["same total"] = 0.35 if (pt is not None and total is not None and abs(pt - total) <= 0.01) else 0.0
        prev_pos = set(prev.get("po_refs", []))
        parts["same PO"] = 0.15 if (po_now and prev_pos and po_now == prev_pos) else 0.0
        parts["same lines"] = 0.25 if (fp and prev.get("fingerprint") == fp) else 0.0
        near_date = False
        if inv_date and prev.get("invoice_date"):
            from datetime import date as _d
            near_date = days_between(inv_date, _d.fromisoformat(prev["invoice_date"])) <= config.DUP_DATE_WINDOW_DAYS
        parts["date within 7 days"] = 0.15 if near_date else 0.0
        parts["similar number"] = 0.10 if _num_similar(inv_no, prev_no) else 0.0
        score = sum(parts.values())
        if not near_date:
            score *= 0.5      # a recurring bill of the same size is normal; a re-send is not 30 days later
        score = round(score, 3)
        cand = dict(run_id=r["id"], invoice_number=prev.get("invoice_number"), score=score, parts=parts,
                    decision=db.effective_decision(r), total=pt, date=prev.get("invoice_date"))
        if best is None or score > best["score"]:
            best = cand

    res.data = dict(compared=len(rows), best=best)
    if best:
        shown = ", ".join(f"{k} +{v:.2f}" for k, v in best["parts"].items() if v)
        ctx.log(f"Closest earlier invoice: {best['invoice_number']} (run #{best['run_id']}) similarity {best['score']:.2f}"
                f"{' (' + shown + ')' if shown else ''}.", data=best)
        if best["score"] >= config.DUP_REJECT_SCORE:
            ctx.add(Finding("DUP_LIKELY", "reject", STAGE, "Likely duplicate under a new invoice number",
                            f"Invoice {ex.val('invoice_number')} matches invoice {best['invoice_number']} (run #{best['run_id']}) "
                            f"on {shown}. Similarity {best['score']:.2f} is at or above the refuse limit {config.DUP_REJECT_SCORE:.2f}.",
                            action=f"Do not pay. The original is run #{best['run_id']} ({best['decision']}).",
                            vendor_note=f"This invoice looks the same as invoice {best['invoice_number']} that we already have. "
                                        f"If it is a different delivery, please explain what is new.",
                            evidence=dict(original_run=best["run_id"], score=best["score"], signals=best["parts"])))
            res.status, res.summary = "fail", f"Likely duplicate of {best['invoice_number']} (score {best['score']:.2f})"
            res.data["kind"] = "likely"
            return res
        if best["score"] >= config.DUP_REVIEW_SCORE:
            ctx.add(Finding("DUP_POSSIBLE", "review", STAGE, "Possible duplicate",
                            f"Invoice {ex.val('invoice_number')} partly matches invoice {best['invoice_number']} (run #{best['run_id']}): "
                            f"{shown}. Similarity {best['score']:.2f}.",
                            action=f"Compare with run #{best['run_id']} before paying.",
                            evidence=dict(original_run=best["run_id"], score=best["score"])))
            res.status, res.summary = "warn", f"Possible duplicate of {best['invoice_number']}"
            res.data["kind"] = "possible"
            return res
    ctx.ok("No earlier invoice has the same number, file, or the same amount, lines, PO, and date")
    res.status, res.summary = "ok", "Not a duplicate"
    res.data["kind"] = "none"
    return res
