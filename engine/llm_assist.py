"""Optional AI assist. OFF unless ANTHROPIC_API_KEY is set.

Rules that keep it safe:
- It runs only when the rule-based extractor left a critical field empty or unsure.
- It may fill ONLY those fields. It never changes a value the extractor already read with confidence.
- Every value it returns must be found in the document text (grounding check), or it is dropped.
- Its fields are marked source="llm" with a capped confidence. The decision logic is still rules, not AI.
"""
from __future__ import annotations

import json
import re

from . import config
from .extractor import Field
from .util import find_dates, find_money, norm_invoice_no

CRITICAL = ("invoice_number", "invoice_date", "total")

PROMPT = """You read invoice text. Return ONLY a JSON object with these keys (use null if the text does not show it):
{"invoice_number": string|null, "invoice_date": "YYYY-MM-DD"|null, "total": number|null, "vendor_name": string|null}
Copy values exactly from the text. Never guess or compute. If the field is not printed, return null.

INVOICE TEXT:
"""


def needed(ctx) -> list[str]:
    ex = ctx.ex
    out = []
    for k in CRITICAL:
        f = ex.fields.get(k)
        if f is None or f.conf < config.LOW_CONFIDENCE:
            out.append(k)
    return out


def _call(text: str) -> dict:
    import requests

    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": config.AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": config.AI_MODEL, "max_tokens": 300, "messages": [{"role": "user", "content": PROMPT + text[:6000]}]},
        timeout=25)
    r.raise_for_status()
    raw = "".join(b.get("text", "") for b in r.json().get("content", []))
    m = re.search(r"\{.*\}", raw, re.S)
    return json.loads(m.group(0)) if m else {}


def apply_answer(ex, answer: dict, wanted: list[str], text: str) -> list[str]:
    """Merge a model answer into the extraction. Returns the list of fields that were filled."""
    filled = []
    low = text.lower().replace(" ", "")
    if "invoice_number" in wanted and answer.get("invoice_number"):
        v = str(answer["invoice_number"]).strip()
        if v and v.lower().replace(" ", "") in low and any(c.isdigit() for c in v):
            ex.fields["invoice_number"] = Field(v.upper(), 0.7, "AI assist (value found in the text)", 1, "llm")
            filled.append("invoice_number")
    if "invoice_date" in wanted and answer.get("invoice_date"):
        try:
            from datetime import date
            d = date.fromisoformat(str(answer["invoice_date"]))
            if any(fd.value == d for line in text.splitlines() for fd in find_dates(line)):
                ex.fields["invoice_date"] = Field(d, 0.7, "AI assist (date found in the text)", 1, "llm")
                filled.append("invoice_date")
        except ValueError:
            pass
    if "total" in wanted and answer.get("total") is not None:
        try:
            t = float(answer["total"])
            if any(abs(m.value - t) < 0.005 for line in text.splitlines() for m in find_money(line)):
                ex.fields["total"] = Field(t, 0.7, "AI assist (amount found in the text)", 1, "llm")
                filled.append("total")
        except (TypeError, ValueError):
            pass
    return filled


def maybe_assist(ctx) -> dict:
    """Returns a small status dict for the trace."""
    if not config.AI_ENABLED:
        return dict(status="off", note="AI assist is off (no API key). The rule-based extractor works alone.")
    wanted = needed(ctx)
    if not wanted:
        return dict(status="not_needed", note="All critical fields were read with confidence. AI not called.")
    try:
        ctx.log(f"Asking the AI model for: {', '.join(wanted)} (only these fields can be filled).", level="warn")
        answer = _call(ctx.ex.text)
        filled = apply_answer(ctx.ex, answer, wanted, ctx.ex.text)
        ctx.log(f"AI assist filled {len(filled)} field(s): {', '.join(filled) or 'none (values not found in the text)'}.")
        return dict(status="used", wanted=wanted, filled=filled)
    except Exception as e:  # never let the optional helper break a run
        ctx.log(f"AI assist failed ({type(e).__name__}). Continuing with the rule-based result.", level="warn")
        return dict(status="error", wanted=wanted, error=type(e).__name__)
