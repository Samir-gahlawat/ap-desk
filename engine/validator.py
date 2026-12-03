"""Stage 4: is the invoice complete, sensible, and does the arithmetic add up?"""
from __future__ import annotations

from datetime import timedelta

from . import config
from .model import Ctx, Finding, StageResult
from .util import money, r2

STAGE = "validate"
CRITICAL = (("invoice_number", "MISSING_INVOICE_NUMBER", "invoice number"),
            ("invoice_date", "MISSING_INVOICE_DATE", "invoice date"),
            ("total", "MISSING_TOTAL", "total amount"))


def compute_net(ex) -> tuple[float | None, str, dict]:
    """The invoice amount that counts against a PO: before tax, after discounts, with charges."""
    total, sub, tax = ex.val("total"), ex.val("subtotal"), ex.val("tax_amount")
    adj, chg = ex.flags.get("adjustments", 0.0), ex.flags.get("charges", 0.0)
    items_sum = round(sum(i["amount"] for i in ex.items), 2)
    info = dict(items_sum=items_sum, adjustments=adj, charges=chg)
    if ex.flags.get("tax_embedded"):
        if total is not None and tax is not None:
            return r2(total - tax), "total minus the tax amount printed on the invoice", info
        rate = ex.val("tax_rate")
        if total is not None and rate is not None:
            return r2(total / (1 + rate / 100)), f"total divided by 1 + {rate:g}% (tax is included in the total)", info
        return None, "tax is included in the total but no tax amount or rate is printed", info
    base = sub if sub is not None else (items_sum if ex.items else None)
    if base is not None:
        return r2(base + adj + chg), "subtotal + charges - discounts and credits", info
    if total is not None:
        return r2(total - (tax or 0.0)), "total minus tax (no subtotal on the invoice)", info
    return None, "no amounts found", info


def validate(ctx: Ctx) -> StageResult:
    ex = ctx.ex
    cur = ex.val("currency", "")
    res = StageResult()

    if not ex.flags.get("looks_like_invoice"):
        ctx.add(Finding("NOT_AN_INVOICE", "reject", STAGE, "The document is not an invoice",
                        "The document has no invoice wording and no total amount, so it does not look like an invoice.",
                        action="Do not process. Tell the sender this is not an invoice.",
                        vendor_note="The document you sent is not an invoice. Please send the invoice as a PDF."))
        ctx.halt = "The document is not an invoice, so there is nothing to check or match."
        res.status, res.summary = "fail", "Not an invoice"
        return res

    if ex.flags.get("credit_note"):
        ctx.add(Finding("CREDIT_NOTE", "review", STAGE, "Credit note, not an invoice",
                        "The document says it is a credit note or credit memo. This process only pays invoices.",
                        action="Send to the AP lead to apply the credit manually."))

    # --- completeness -------------------------------------------------------------
    missing = []
    for key, code, label in CRITICAL:
        if ex.val(key) in (None, ""):
            missing.append(label)
            ctx.add(Finding(code, "review", STAGE, f"Missing {label}",
                            f"No {label} was found on the document. The process does not guess missing fields.",
                            action=f"Ask the vendor for the {label}, or key it in if it is known.",
                            vendor_note=f"The {label} is missing. Please send a corrected invoice that shows it."))
    if not missing:
        ctx.ok("Invoice number, date, and total are all present")

    low = []
    for key, _, label in CRITICAL:
        f = ex.fields.get(key)
        if f is not None and f.conf < config.LOW_CONFIDENCE:
            low.append((label, f.conf))
    for label, c in low:
        ctx.add(Finding("LOW_CONFIDENCE", "review", STAGE, f"Low reading confidence for {label}",
                        f"The {label} was read with only {c:.0%} confidence (limit {config.LOW_CONFIDENCE:.0%}).",
                        action=f"Open the PDF and confirm the {label} by eye."))
    if not low and not missing:
        ctx.ok("All critical fields were read with enough confidence")

    # --- dates ----------------------------------------------------------------------------
    inv_d, due_d = ex.val("invoice_date"), ex.val("due_date")
    today = config.as_of()
    if inv_d:
        if inv_d > today + timedelta(days=config.FUTURE_DAYS_ALLOWED):
            ctx.add(Finding("DATE_FUTURE", "review", STAGE, "Invoice date is in the future",
                            f"The invoice date {inv_d} is after today ({today}).",
                            action="Confirm the date with the vendor."))
        elif (today - inv_d).days > config.STALE_DAYS:
            ctx.add(Finding("DATE_STALE", "info", STAGE, "Invoice is old",
                            f"The invoice date {inv_d} is {(today - inv_d).days} days ago.",
                            action="Check that the invoice is not a late re-send."))
        else:
            ctx.ok(f"Invoice date {inv_d} is plausible")
        if ex.flags.get("date_ambiguous"):
            ctx.add(Finding("DATE_AMBIGUOUS", "info", STAGE, "Date format is ambiguous",
                            f"The date {inv_d} could be day/month or month/day. The process used {config.DATE_ORDER} order.",
                            action="No action needed unless the month looks wrong."))
        if due_d and inv_d and due_d < inv_d:
            ctx.add(Finding("DUE_BEFORE_INVOICE", "review", STAGE, "Due date is before the invoice date",
                            f"The due date {due_d} is before the invoice date {inv_d}.",
                            action="Check the dates with the vendor."))

    # --- arithmetic ---------------------------------------------------------------------------------
    tol = config.ARITH_TOL
    net, net_method, info = compute_net(ex)
    ctx.derived.update(net=net, net_method=net_method, **info)
    total, sub, tax = ex.val("total"), ex.val("subtotal"), ex.val("tax_amount")
    sub_is_label = ex.fields.get("subtotal") is not None and ex.fields["subtotal"].source == "label"
    problems = 0

    bad_lines = [i for i in ex.items if not i["calc_ok"]]
    for i in bad_lines:
        problems += 1
        ctx.add(Finding("LINE_CALC_MISMATCH", "review", STAGE, "A line does not multiply out",
                        f"Line \"{i['desc']}\": {i['qty']:g} x {money(i['unit_price'])} is {money(r2(i['qty'] * i['unit_price']))}, "
                        f"but the line says {money(i['amount'])}.",
                        action="Check this line against the PDF. A digit may have been misread.",
                        vendor_note=f"Line \"{i['desc']}\" does not multiply out. Please send a corrected invoice."))

    if ex.items and sub_is_label and abs(info["items_sum"] - sub) > tol:
        problems += 1
        ctx.add(Finding("ITEMS_SUBTOTAL_MISMATCH", "review", STAGE, "Line items do not add up to the subtotal",
                        f"The lines add up to {money(info['items_sum'], cur)} but the subtotal is {money(sub, cur)} "
                        f"(difference {money(r2(sub - info['items_sum']), cur)}).",
                        action="Check the lines and the subtotal against the PDF.",
                        vendor_note="The line items do not add up to the subtotal. Please send a corrected invoice."))
    if total is not None:
        base = sub if sub is not None else (info["items_sum"] if ex.items else None)
        if base is not None:
            expected = base + info["adjustments"] + info["charges"] + (0.0 if ex.flags.get("tax_embedded") else (tax or 0.0))
            diff = r2(total - expected)
            if abs(diff) > tol:
                problems += 1
                hint = ""
                if abs(diff) >= 9 and abs(round(diff)) % 9 == 0 and abs(diff - round(diff)) < 0.005:
                    hint = " The difference divides by 9, which often means two digits were swapped."
                ctx.add(Finding("TOTAL_MISMATCH", "review", STAGE, "The total does not add up",
                                f"Subtotal {money(base, cur)}"
                                f"{' + charges ' + money(info['charges'], cur) if info['charges'] else ''}"
                                f"{' + adjustments ' + money(info['adjustments'], cur) if info['adjustments'] else ''}"
                                f"{' + tax ' + money(tax, cur) if tax is not None and not ex.flags.get('tax_embedded') else ''}"
                                f" should be {money(r2(expected), cur)}, but the invoice total is {money(total, cur)} "
                                f"(difference {money(diff, cur)}).{hint}",
                                action="Do not pay until the vendor or a person confirms the right total.",
                                vendor_note="The invoice total does not equal the sum of its parts. Please send a corrected invoice.",
                                evidence=dict(expected=r2(expected), printed=total, difference=diff)))
        if total <= 0:
            problems += 1
            ctx.add(Finding("NON_POSITIVE_TOTAL", "review", STAGE, "Total is zero or negative",
                            f"The total is {money(total, cur)}.", action="Treat as a credit or a mistake; a person must decide."))

    # tax calculation check (separate tax only)
    if tax is not None and not ex.flags.get("tax_embedded") and sub is not None:
        b1 = sub + info["adjustments"]
        b2 = b1 + info["charges"]
        rate = ex.val("tax_rate")
        implied = round(tax / b2 * 100, 3) if b2 else None
        ctx.derived["tax_rate_effective"] = rate if rate is not None else implied
        if rate is not None:
            ok = any(abs(r2(b * rate / 100) - tax) <= 0.02 for b in (b1, b2, sub))
            if not ok:
                problems += 1
                ctx.add(Finding("TAX_CALC_MISMATCH", "review", STAGE, "Tax is not the stated percentage of the base",
                                f"Tax {money(tax, cur)} is not {rate:g}% of {money(b2, cur)} or {money(b1, cur)}.",
                                action="Check the tax amount against the PDF."))
    elif ex.flags.get("tax_embedded"):
        ctx.derived["tax_rate_effective"] = ex.val("tax_rate")

    if problems == 0 and total is not None:
        ctx.ok("Line items, charges, tax, and total add up")
    if net is not None:
        ctx.log(f"Net amount for PO matching: {money(net, cur)} ({net_method}).", data=dict(net=net))

    res.data = dict(net=net, net_method=net_method, **info, missing=missing, arithmetic_problems=problems)
    n_issue = sum(1 for f in ctx.findings if f.stage == STAGE and f.severity != "info")
    res.status = "warn" if n_issue else "ok"
    res.summary = "All validation checks passed" if not n_issue else f"{n_issue} problem(s) found"
    return res
