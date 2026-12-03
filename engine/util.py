"""Small shared helpers: money, dates, text normalisation, similarity."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher
from typing import Iterable

from . import config

# ----------------------------------------------------------------------------
# Money
# ----------------------------------------------------------------------------
_CUR = r"(?:[$€£₹]|USD|EUR|GBP|INR|Rs\.?)"
MONEY_RE = re.compile(
    r"(?<![\w.,])(?P<open>\()?(?P<sign>-)?\s?(?P<cur>" + _CUR + r")?\s?(?P<neg2>-)?"
    r"(?P<num>\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+\.\d{1,2}|\d+)"
    r"(?P<close>\))?(?![\w]|\s?%|[.,]\d)"
)

CURRENCY_CODES = {"$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP",
                  "₹": "INR", "inr": "INR", "rs": "INR", "rs.": "INR"}


class Money:
    __slots__ = ("value", "start", "end", "raw", "currency", "has_marker")

    def __init__(self, value: float, start: int, end: int, raw: str, currency: str | None, has_marker: bool):
        self.value, self.start, self.end, self.raw = value, start, end, raw
        self.currency, self.has_marker = currency, has_marker

    def __repr__(self) -> str:  # pragma: no cover
        return f"Money({self.value})"


def _to_float(num: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{2}", num):          # European 1.234,56
        return float(num.replace(".", "").replace(",", "."))
    return float(num.replace(",", ""))


def find_money(line: str) -> list[Money]:
    """Every money-looking amount in a line. A bare integer is not money (it is a quantity)."""
    out: list[Money] = []
    for m in MONEY_RE.finditer(line):
        num = m.group("num")
        cur = m.group("cur")
        has_marker = bool(cur) or "." in num or "," in num
        if not has_marker:
            continue
        val = _to_float(num)
        if m.group("open") and m.group("close") or m.group("sign") or m.group("neg2"):
            val = -val
        code = CURRENCY_CODES.get(cur.lower()) if cur else None
        out.append(Money(val, m.start(), m.end(), m.group(0), code, bool(cur)))
    return out


def parse_money(tok: str) -> float | None:
    ms = find_money(tok.strip())
    if len(ms) == 1 and ms[0].start == 0 and ms[0].end == len(tok.strip()):
        return ms[0].value
    return None


def parse_number(tok: str) -> float | None:
    t = tok.strip().replace(",", "")
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    return None


def money(x: float | None, cur: str = "") -> str:
    if x is None:
        return "-"
    s = f"{abs(x):,.2f}"
    s = f"-{s}" if x < 0 else s
    return f"{cur} {s}".strip()


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


# ----------------------------------------------------------------------------
# Dates
# ----------------------------------------------------------------------------
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_DATE_PATTERNS = [
    ("iso", re.compile(r"(?<![\d/.-])(\d{4})-(\d{2})-(\d{2})(?![\d])")),
    ("dmy_text", re.compile(r"(?<![\w])(\d{1,2})(?:st|nd|rd|th)?[\s\-.,]+([A-Za-z]{3,9})\.?[\s\-.,]+(\d{4})(?![\d])")),
    ("mdy_text", re.compile(r"(?<![\w])([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?![\d])")),
    ("numeric", re.compile(r"(?<![\d/.-])(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})(?![\d])")),
]


class FoundDate:
    __slots__ = ("value", "start", "end", "ambiguous", "raw")

    def __init__(self, value: date, start: int, end: int, ambiguous: bool, raw: str):
        self.value, self.start, self.end, self.ambiguous, self.raw = value, start, end, ambiguous, raw


def _mk(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def find_dates(line: str) -> list[FoundDate]:
    found: list[FoundDate] = []
    taken: list[tuple[int, int]] = []

    def free(s: int, e: int) -> bool:
        return all(e <= a or s >= b for a, b in taken)

    for kind, rx in _DATE_PATTERNS:
        for m in rx.finditer(line):
            if not free(m.start(), m.end()):
                continue
            d: date | None = None
            amb = False
            if kind == "iso":
                d = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            elif kind == "dmy_text":
                mon = MONTHS.get(m.group(2)[:3].lower())
                if mon:
                    d = _mk(int(m.group(3)), mon, int(m.group(1)))
            elif kind == "mdy_text":
                mon = MONTHS.get(m.group(1)[:3].lower())
                if mon:
                    d = _mk(int(m.group(3)), mon, int(m.group(2)))
            else:
                a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                y = y + 2000 if y < 100 else y
                if a > 12 and b <= 12:
                    d = _mk(y, b, a)
                elif b > 12 and a <= 12:
                    d = _mk(y, a, b)
                elif a <= 12 and b <= 12:
                    amb = a != b
                    d = _mk(y, a, b) if config.DATE_ORDER == "MDY" else _mk(y, b, a)
            if d and 2000 <= d.year <= 2100:
                found.append(FoundDate(d, m.start(), m.end(), amb, m.group(0)))
                taken.append((m.start(), m.end()))
    found.sort(key=lambda f: f.start)
    return found


# ----------------------------------------------------------------------------
# Text normalisation
# ----------------------------------------------------------------------------
def clean_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"[ \t ]+", " ", s).strip()


_SUFFIX = {"inc", "ltd", "llc", "llp", "co", "corp", "corporation", "company", "limited", "pvt", "plc",
           "gmbh", "the", "and", "sa", "ag", "lp", "pllc"}


def core_name(name: str) -> str:
    toks = [t for t in re.findall(r"[a-z0-9]+", name.lower()) if t not in _SUFFIX]
    return " ".join(toks)


_STOP = {"and", "the", "of", "for", "to", "a", "an", "with", "in", "on", "at", "by", "re", "per", "x", "pcs", "pc"}


def _stem(t: str) -> str:
    if len(t) > 5 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 4 and (t.endswith("xes") or t.endswith("ches") or t.endswith("shes") or t.endswith("sses")):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z0-9]+", text.lower()):
        if t in _STOP:
            continue
        out.append(_stem(t))
    return out


def dice(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return 2 * len(sa & sb) / (len(sa) + len(sb))


def coverage(a: Iterable[str], b: Iterable[str]) -> float:
    """Share of the tokens of `b` that appear in `a`."""
    sa, sb = set(a), set(b)
    if not sb:
        return 0.0
    return len(sa & sb) / len(sb)


def desc_similarity(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    return max(dice(ta, tb), 0.5 * dice(ta, tb) + 0.5 * coverage(ta, tb))


def ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def norm_invoice_no(s: str | None) -> str:
    if not s:
        return ""
    t = re.sub(r"[^A-Z0-9]", "", s.upper())
    return t.lstrip("0") or t


_OCR_FIX = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2"})


def ocr_key(s: str) -> str:
    """A key that ignores letters which OCR often confuses with digits (O/0, I/1, S/5 ...)."""
    return re.sub(r"[^A-Z0-9]", "", s.upper()).translate(_OCR_FIX)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha1_text(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def days_between(a: date, b: date) -> int:
    return abs((a - b).days)
