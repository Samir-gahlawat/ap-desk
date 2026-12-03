"""Stage 8: turn all findings into one decision with reasons, a next action, and a vendor message."""
from __future__ import annotations

from datetime import timedelta

from . import db
from .model import SEVERITY_ORDER, Ctx, Finding, StageResult
from .util import money

STAGE = "decide"
STAGE_RANK = {"receive": 0, "read": 1, "extract": 2, "validate": 3, "vendor": 4, "duplicates": 5, "po": 6, "decide": 7}


def _sorted(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (-SEVERITY_ORDER[f.severity], STAGE_RANK.get(f.stage, 9)))


def invoice_record(ctx: Ctx) -> dict:
    ex, d = ctx.ex, ctx.derived
    pm = ctx.po_match or {}
    if ex is None:
        return dict(vendor_id=ctx.vendor["vendor_id"] if ctx.vendor else None)
    iso = lambda v: v.isoformat() if v else None
    return dict(
        vendor_id=ctx.vendor["vendor_id"] if ctx.vendor else None,
        vendor_name=ctx.vendor["name"] if ctx.vendor else ex.val("vendor_name"),
        invoice_number=ex.val("invoice_number"), invoice_date=iso(ex.val("invoice_date")), due_date=iso(ex.val("due_date")),
        currency=ex.val("currency"), subtotal=ex.val("subtotal"), tax_amount=ex.val("tax_amount"), total=ex.val("total"),
        net=d.get("net"), net_method=d.get("net_method"), tax_embedded=ex.flags.get("tax_embedded", False),
        po_refs=[p.value for p in ex.po_refs], po_number=pm.get("po_number"),
        fingerprint=d.get("fingerprint", ""), items=ex.items, payment_terms_days=ex.val("payment_terms_days"),
        charges=ex.flags.get("charges", 0.0), adjustments=ex.flags.get("adjustments", 0.0))


def _vendor_message(ctx: Ctx, ordered: list[Finding]) -> dict | None:
    if any(f.code == "VENDOR_BLOCKED" for f in ordered):
        return None                                     # never write to a blocked vendor from AP
    notes, seen = [], set()
    for f in ordered:
        if f.severity != "info" and f.vendor_note and f.vendor_note not in seen:
            seen.add(f.vendor_note)
            notes.append(f.vendor_note)
    if not notes:
        return None
    ex = ctx.ex
    name = (ctx.vendor["name"] if ctx.vendor else (ex.val("vendor_name") if ex else None)) or "team"
    ref = (ex.val("invoice_number") if ex else None) or ctx.filename
    body = (f"Hello {name},\n\nThank you for your invoice ({ref}). We cannot process it yet:\n\n"
            + "\n".join(f"  {i}. {n}" for i, n in enumerate(notes, 1))
            + "\n\nPlease reply with the missing or corrected information. We will process it as soon as we have it.\n\n"
              "Accounts Payable, Meridian Industrial Co.")
    return dict(subject=f"Invoice {ref}: action needed", body=body)


def decide(ctx: Ctx) -> StageResult:
    fs = list(ctx.findings)
    worst = max((SEVERITY_ORDER[f.severity] for f in fs), default=0)
    decision = {2: "REJECTED", 1: "NEEDS_REVIEW", 0: "APPROVED"}[worst]

    if decision == "APPROVED":
        # A payment must never go out on a guess. These facts are mandatory.
        guard = []
        if ctx.vendor is None:
            guard.append("the vendor is not identified")
        if not ctx.po_match.get("po_number"):
            guard.append("no PO is matched")
        if ctx.derived.get("net") is None:
            guard.append("the net amount is unknown")
        if guard:
            ctx.add(Finding("SAFETY_GUARD", "review", STAGE, "Safety guard stopped an approval",
                            "The engine would approve, but " + " and ".join(guard) + ".",
                            action="A person must check this invoice."))
            fs = list(ctx.findings)
            decision = "NEEDS_REVIEW"

    ordered = _sorted(fs)
    blocking = [f for f in ordered if f.severity != "info"]
    ex = ctx.ex
    cur = (ex.val("currency") if ex else None) or ctx.po_match.get("po_currency") or ""
    vname = (ctx.vendor["name"] if ctx.vendor else (ex.val("vendor_name") if ex else None)) or "Unknown vendor"
    no = (ex.val("invoice_number") if ex else None) or "(no number)"
    total = ex.val("total") if ex else None
    po = ctx.po_match.get("po_number")
    inferred = ctx.po_match.get("method") == "inferred"

    # ---- headline ---------------------------------------------------------------------------
    if decision == "APPROVED":
        headline = (f"Approved for payment: {vname} invoice {no} for {money(total, cur)} matches {po}"
                    f"{' (PO inferred, ' + format(ctx.po_match.get('confidence', 0), '.0%') + ' confidence)' if inferred else ''}.")
    elif decision == "NEEDS_REVIEW":
        headline = f"Needs review: {blocking[0].title}" + (f" (+{len(blocking) - 1} more)" if len(blocking) > 1 else "") + "."
    else:
        headline = f"Rejected: {blocking[0].title}" + (f" (+{len(blocking) - 1} more)" if len(blocking) > 1 else "") + "."

    # ---- summary ----------------------------------------------------------------------------------
    parts = []
    if ex and (ex.val("total") is not None or ex.val("invoice_number")):
        parts.append(f"{vname} sent invoice {no}"
                     f"{' dated ' + ex.val('invoice_date').isoformat() if ex.val('invoice_date') else ''}"
                     f"{' for ' + money(total, cur) if total is not None else ''}.")
    else:
        parts.append(f"The document from {vname} could not be read as an invoice.")
    pm = ctx.po_match
    if po:
        how = "from the PO number on the invoice" if pm.get("method") == "explicit" else f"by inference ({pm.get('confidence', 0):.0%} confidence)"
        parts.append(f"It was matched to {po} {how}.")
        if pm.get("invoice_net") is not None and pm.get("remaining") is not None:
            parts.append(f"Net amount {money(pm['invoice_net'], cur)} against a remaining PO balance of {money(pm['remaining'], cur)}"
                         + (f" (difference {money(pm.get('variance'), cur)})." if pm.get("variance") is not None else "."))
    if decision == "APPROVED":
        n_info = sum(1 for f in ordered if f.severity == "info")
        parts.append(f"All {len(ctx.passed)} checks passed" + (f", with {n_info} note(s) for the record." if n_info else "."))
    else:
        parts.append(f"{len(blocking)} problem(s) stop automatic approval: " + "; ".join(f.title for f in blocking) + ".")

    # ---- payment plan / next action -----------------------------------------------------------------------
    payment = None
    if decision == "APPROVED":
        terms = (ex.val("payment_terms_days") if ex and ex.val("payment_terms_days") is not None else
                 (ctx.vendor or {}).get("payment_terms_days", 30))
        pay_by = ex.val("due_date") or (ex.val("invoice_date") + timedelta(days=terms))
        payment = dict(amount=total, currency=cur, pay_by=pay_by.isoformat(), terms_days=terms, po_number=po,
                       vendor=vname, vendor_id=ctx.vendor["vendor_id"])
        next_action = f"Schedule payment of {money(total, cur)} to {vname} by {pay_by.isoformat()} (terms: net {terms})."
    else:
        acts = []
        for f in blocking:
            if f.action and f.action not in acts:
                acts.append(f.action)
        next_action = acts[0] if len(acts) == 1 else " ".join(f"{i}) {a}" for i, a in enumerate(acts[:4], 1))

    vendor_message = _vendor_message(ctx, ordered)
    result = dict(
        decision=decision, headline=headline, summary=" ".join(parts),
        reasons=[f.to_dict() for f in ordered], passed_checks=list(ctx.passed),
        next_action=next_action, vendor_message=vendor_message, payment=payment,
        invoice=invoice_record(ctx), vendor=ctx.vendor_match, duplicates=ctx.dup, po_match=ctx.po_match,
        extraction=ex.to_dict() if ex else None)
    ctx.result = result
    ctx.log(f"Decision: {decision}. {headline}", level={"APPROVED": "ok", "NEEDS_REVIEW": "warn", "REJECTED": "error"}[decision])

    res = StageResult(status={"APPROVED": "ok", "NEEDS_REVIEW": "warn", "REJECTED": "fail"}[decision], summary=headline)
    res.data = dict(decision=decision, headline=headline, summary=result["summary"], next_action=next_action,
                    reasons=result["reasons"], passed_checks=result["passed_checks"], payment=payment, vendor_message=vendor_message)
    return res
