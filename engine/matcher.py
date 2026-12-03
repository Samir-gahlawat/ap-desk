"""Stage 7: match the invoice to a purchase order.

1. Pick the PO: use the PO number on the invoice (OCR-safe), or infer it from amount, text, and date.
2. Compare the invoice net amount with the REMAINING PO balance (PO net minus earlier approved invoices).
3. Compare line prices and quantities (itemised invoices), the currency, and the tax rate.
"""
from __future__ import annotations

from datetime import date

from . import config, db
from .model import Ctx, Finding, StageResult
from .util import desc_similarity, money, ocr_key, r2, ratio, tokens, coverage, dice

STAGE = "po"


def tolerance_limit(base: float) -> float:
    """Allowed difference: the SMALLER of pct% of the balance and the absolute cap."""
    return round(min(abs(base) * config.TOLERANCE_PCT / 100.0, config.TOLERANCE_ABS), 2)


def remaining_balance(conn, po: dict, exclude_run: int | None) -> tuple[float, float]:
    consumed = db.po_consumed(conn, po["po_number"], exclude_run=exclude_run)
    return consumed, r2(po["net_amount"] - consumed)


# ----------------------------------------------------------------------------
# choosing the PO
# ----------------------------------------------------------------------------
def _explicit(ctx: Ctx) -> tuple[dict | None, dict]:
    ex, conn = ctx.ex, ctx.conn
    refs = [p.value for p in ex.po_refs]
    all_pos = db.load_all_pos(conn)
    keymap = {ocr_key(p["po_number"]): p["po_number"] for p in all_pos}
    found = []
    for ref in refs:
        po = db.load_po(conn, ref)
        if po:
            found.append((po, ref, None))
            continue
        k = ocr_key(ref)
        if k in keymap:
            found.append((db.load_po(conn, keymap[k]), ref, keymap[k]))
    if len(set(refs)) > 1:
        ctx.add(Finding("MULTIPLE_PO_REFS", "review", STAGE, "More than one PO number on the invoice",
                        f"The invoice mentions several PO numbers: {', '.join(refs)}.",
                        action="Decide which PO this invoice belongs to.",
                        vendor_note="Your invoice shows more than one PO number. Please send one invoice per PO."))
    if not found:
        ref = refs[0]
        near = sorted(((ratio(ref, p["po_number"]), p["po_number"]) for p in all_pos), reverse=True)[:2]
        hint = ""
        if near and near[0][0] >= 0.75:
            hint = f" Did you mean {near[0][1]}?"
        ctx.add(Finding("PO_NOT_FOUND", "review", STAGE, "PO number not found",
                        f"The PO number {ref} is not in the purchase order list.{hint}",
                        action="Check the number against the PDF. If it is right, ask the vendor which PO this is.",
                        vendor_note=f"We cannot find purchase order {ref}. Please confirm the PO number."))
        return None, dict(method="explicit", ref=ref, found=False)
    po, ref, corrected = found[0]
    meta = dict(method="explicit", ref=ref, found=True)
    if corrected:
        meta["corrected_from"] = ref
        ctx.add(Finding("PO_REF_CORRECTED", "info", STAGE, "PO number matched after OCR-safe comparison",
                        f"The text says {ref}. It matches {corrected} when letters that look like digits (O/0, I/1, S/5) are ignored.",
                        action="Glance at the PDF to confirm the number."))
    return po, meta


def _inferred(ctx: Ctx) -> tuple[dict | None, dict]:
    ex, conn, vendor = ex_ctx(ctx)
    if vendor is None:
        ctx.add(Finding("NO_PO_FOUND", "review", STAGE, "No PO number and vendor unknown",
                        "The invoice has no PO number, and the vendor is not known, so no PO can be suggested.",
                        action="Find the right PO by hand.",
                        vendor_note="Your invoice has no purchase order number. Please resend it with the PO number."))
        return None, dict(method="none")
    net = ctx.derived.get("net")
    goods = (net - ex.flags.get("charges", 0.0)) if net is not None else None
    text = " ".join([ex.subject] + [i["desc"] for i in ex.items])
    cands = []
    for po in db.load_all_pos(conn):
        if po["vendor_id"] != vendor["vendor_id"] or po["status"] != "open":
            continue
        consumed, remaining = remaining_balance(conn, po, ctx.run_id)
        if remaining <= 0.01:
            continue
        amt = 0.0
        if net is not None:
            rels = []
            for basis in (net, goods):
                for ref_amt in (remaining, po["net_amount"]):
                    if basis is not None and ref_amt > 0:
                        rels.append(abs(basis - ref_amt) / ref_amt)
            amt = max(0.0, 1.0 - min(rels) / 0.10) if rels else 0.0
        po_text = po["description"] + " " + " ".join(l["description"] for l in po["lines"])
        line_sims = []
        for it in ex.items:
            line_sims.append(max((desc_similarity(it["desc"], l["description"]) for l in po["lines"]), default=0.0))
        txt = max(desc_similarity(text, po_text), (sum(line_sims) / len(line_sims)) if line_sims else 0.0)
        inv_d = ex.val("invoice_date")
        dsc = 0.5 if inv_d is None else (1.0 if inv_d >= date.fromisoformat(po["issue_date"]) else 0.0)
        score = round(0.5 * amt + 0.4 * txt + 0.1 * dsc, 3)
        cands.append(dict(po_number=po["po_number"], score=score, amount_score=round(amt, 3), text_score=round(txt, 3),
                          date_score=dsc, remaining=remaining, description=po["description"]))
    cands.sort(key=lambda c: -c["score"])
    for c in cands[:4]:
        ctx.log(f"Candidate {c['po_number']}: score {c['score']:.2f} (amount {c['amount_score']:.2f}, text {c['text_score']:.2f}, "
                f"date {c['date_score']:.1f}). {c['description']}.", data=c)
    if not cands:
        ctx.add(Finding("NO_PO_FOUND", "review", STAGE, "No PO number and no open PO for this vendor",
                        f"The invoice has no PO number, and {vendor['name']} has no open PO with a balance.",
                        action="Check if this is a non-PO invoice (utilities, rent) or ask the vendor for a PO.",
                        vendor_note="Your invoice has no purchase order number, and we have no open order for you. "
                                    "Please send the PO number."))
        return None, dict(method="none", candidates=[])
    top = cands[0]
    margin = top["score"] - (cands[1]["score"] if len(cands) > 1 else 0.0)
    meta = dict(method="inferred", candidates=cands[:4], margin=round(margin, 3), confidence=top["score"])
    if top["score"] >= config.IMPLIED_PO_MIN_SCORE and margin >= config.IMPLIED_PO_MIN_MARGIN:
        ctx.add(Finding("PO_INFERRED", "info", STAGE, f"PO inferred: {top['po_number']}",
                        f"No PO number is printed. {top['po_number']} is the best match with confidence {top['score']:.0%} "
                        f"(amount {top['amount_score']:.0%}, text {top['text_score']:.0%}), "
                        f"{margin:.0%} ahead of the next candidate. The limit is {config.IMPLIED_PO_MIN_SCORE:.0%} "
                        f"with a {config.IMPLIED_PO_MIN_MARGIN:.0%} lead.",
                        action="Confirm the inferred PO on the PDF when you audit.",
                        evidence=dict(candidates=cands[:3])))
        return db.load_po(conn, top["po_number"]), meta
    short = ", ".join(f"{c['po_number']} ({c['score']:.0%})" for c in cands[:3])
    why = (f"the best score {top['score']:.0%} is below the limit {config.IMPLIED_PO_MIN_SCORE:.0%}"
           if top["score"] < config.IMPLIED_PO_MIN_SCORE
           else f"the lead over the next candidate is only {margin:.0%} (limit {config.IMPLIED_PO_MIN_MARGIN:.0%})")
    ctx.add(Finding("PO_AMBIGUOUS", "review", STAGE, "PO cannot be chosen with confidence",
                    f"No PO number is printed, and {why}. Candidates: {short}.",
                    action="Choose the right PO from the candidates, or ask the vendor.",
                    vendor_note="Your invoice has no purchase order number. Please tell us which PO it belongs to.",
                    evidence=dict(candidates=cands[:3])))
    return None, meta


def ex_ctx(ctx: Ctx):
    return ctx.ex, ctx.conn, ctx.vendor


# ----------------------------------------------------------------------------
# line checks
# ----------------------------------------------------------------------------
def _line_checks(ctx: Ctx, po: dict) -> list[dict]:
    ex = ctx.ex
    itemised = [i for i in ex.items if i["qty"] is not None and i["unit_price"] is not None]
    if not itemised:
        ctx.log("Bundled invoice (no quantity and unit price per line). Matched at total level only.")
        return []
    out = []
    from .extractor import RE_CHARGE
    for it in itemised:
        best, sim = None, 0.0
        for pl in po["lines"]:
            s = desc_similarity(it["desc"], pl["description"])
            if s > sim:
                best, sim = pl, s
        row = dict(desc=it["desc"], qty=it["qty"], unit_price=it["unit_price"], po_line=None, similarity=round(sim, 2), status="ok")
        if best is None or sim < 0.5:
            row["status"] = "not_on_po"
            if RE_CHARGE.search(it["desc"]):
                row["status"] = "charge"
            else:
                ctx.add(Finding("LINE_NOT_ON_PO", "review", STAGE, "Invoice line is not on the PO",
                                f"\"{it['desc']}\" has no matching line on {po['po_number']} (best similarity {sim:.0%}).",
                                action="Check if this extra item was approved.",
                                vendor_note=f"The item \"{it['desc']}\" is not on purchase order {po['po_number']}."))
            out.append(row)
            continue
        row["po_line"] = dict(line_no=best["line_no"], description=best["description"], qty=best["qty"], unit_price=best["unit_price"])
        var = (it["unit_price"] - best["unit_price"]) / best["unit_price"] * 100 if best["unit_price"] else 0.0
        row["price_variance_pct"] = round(var, 2)
        if abs(var) > config.LINE_PRICE_TOL_PCT:
            row["status"] = "price_variance"
            ctx.add(Finding("LINE_PRICE_VARIANCE", "review", STAGE, "Unit price differs from the PO",
                            f"\"{it['desc']}\": invoice price {money(it['unit_price'])} vs PO price {money(best['unit_price'])} "
                            f"({var:+.2f}%). The limit is {config.LINE_PRICE_TOL_PCT:g}%.",
                            action="Ask the buyer if the price change was agreed.",
                            vendor_note=f"The unit price of \"{it['desc']}\" is {money(it['unit_price'])}, "
                                        f"but the purchase order says {money(best['unit_price'])}. Please confirm or send a corrected invoice."))
        if it["qty"] > best["qty"] + 1e-9:
            row["status"] = "qty_exceeds"
            ctx.add(Finding("LINE_QTY_EXCEEDS", "review", STAGE, "Quantity is above the PO",
                            f"\"{it['desc']}\": invoiced {it['qty']:g}, ordered {best['qty']:g}.",
                            action="Check the goods receipt. Pay only for what was ordered and received.",
                            vendor_note=f"You invoiced {it['qty']:g} of \"{it['desc']}\" but the purchase order is for {best['qty']:g}."))
        out.append(row)
    if all(r["status"] in ("ok", "charge") for r in out):
        ctx.ok(f"All {len(out)} invoice lines match PO lines on description, price, and quantity")
    return out


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def match_po(ctx: Ctx) -> StageResult:
    ex, conn = ctx.ex, ctx.conn
    res = StageResult()
    inv_cur = ex.val("currency")

    if ex.po_refs:
        ctx.log(f"PO number on the invoice: {', '.join(p.value for p in ex.po_refs)}.")
        po, meta = _explicit(ctx)
    else:
        ctx.log("No PO number printed on the invoice. Trying to infer the PO from amount, text, and date.", level="warn")
        po, meta = _inferred(ctx)

    ctx.po_match = dict(meta)
    if po is None:
        res.status = "warn"
        res.summary = {"explicit": "PO number not found", "inferred": "PO could not be chosen", "none": "No PO available"}.get(meta["method"], "No PO")
        res.data = dict(ctx.po_match)
        return res

    ctx.log(f"Matched PO {po['po_number']}: {po['description']} (vendor {po['vendor_id']}, status {po['status']}).", level="ok",
            data=dict(po_number=po["po_number"]))
    pm = ctx.po_match
    pm.update(po_number=po["po_number"], po_description=po["description"], po_status=po["status"], po_vendor=po["vendor_id"],
              po_net=po["net_amount"], po_tax_rate=po["tax_rate"], po_issue_date=po["issue_date"])
    if pm["method"] == "explicit":
        pm["confidence"] = round(ex.conf("po_reference") if ex.po_refs else 1.0, 3)

    # vendor on the PO
    if ctx.vendor and po["vendor_id"] != ctx.vendor["vendor_id"]:
        ctx.add(Finding("PO_VENDOR_MISMATCH", "review", STAGE, "PO belongs to a different vendor",
                        f"{po['po_number']} was issued to {po['vendor_id']}, but the invoice is from {ctx.vendor['name']} ({ctx.vendor['vendor_id']}).",
                        action="Check for a wrong PO number or a billing mistake.",
                        vendor_note=f"Purchase order {po['po_number']} was not issued to your company. Please check the PO number."))
    elif ctx.vendor:
        ctx.ok(f"PO {po['po_number']} was issued to {ctx.vendor['name']}")

    # status
    if po["status"] != "open":
        ctx.add(Finding("PO_CLOSED", "reject", STAGE, f"PO is {po['status']}",
                        f"{po['po_number']} has status \"{po['status']}\" and cannot receive new invoices.",
                        action="Do not pay. Ask procurement if the PO should be re-opened.",
                        vendor_note=f"Purchase order {po['po_number']} is {po['status']}. We cannot pay against it."))
    else:
        ctx.ok(f"PO {po['po_number']} is open")

    # currency
    po_cur = po["currency"]
    if inv_cur is None:
        ctx.log(f"No currency symbol found on the invoice. Assuming the PO currency ({po_cur}).", level="warn")
    elif inv_cur != po_cur:
        ctx.add(Finding("CURRENCY_MISMATCH", "review", STAGE, "Currency differs from the PO",
                        f"The invoice is in {inv_cur}, the PO is in {po_cur}.", action="Confirm the currency and the exchange rate.",
                        vendor_note=f"Your invoice is in {inv_cur}, but the purchase order is in {po_cur}."))
    else:
        ctx.ok(f"Currency {inv_cur} equals the PO currency")

    # date vs PO
    inv_d = ex.val("invoice_date")
    if inv_d and inv_d < date.fromisoformat(po["issue_date"]):
        ctx.add(Finding("INVOICE_BEFORE_PO", "review", STAGE, "Invoice is dated before the PO",
                        f"The invoice date {inv_d} is before the PO issue date {po['issue_date']}. The PO may have been raised after the fact.",
                        action="Ask procurement why the PO came after the invoice."))

    # net amount (embedded tax without a printed rate or amount)
    net = ctx.derived.get("net")
    if net is None and ex.val("total") is not None:
        net = r2(ex.val("total") / (1 + po["tax_rate"] / 100))
        ctx.derived["net"] = net
        ctx.derived["net_method"] = f"total divided by 1 + PO tax rate {po['tax_rate']:g}% (assumption)"
        ctx.add(Finding("NET_ASSUMED", "info", STAGE, "Net amount uses the PO tax rate",
                        f"Tax is included in the total with no printed amount. The PO tax rate {po['tax_rate']:g}% was used: net {money(net, inv_cur or '')}.",
                        action="No action needed."))
    cur = inv_cur or po_cur

    # balance
    consumed, remaining = remaining_balance(conn, po, ctx.run_id)
    pm.update(consumed=consumed, remaining=remaining, invoice_net=net,
              tolerance_pct=config.TOLERANCE_PCT, tolerance_abs=config.TOLERANCE_ABS)
    ctx.log(f"PO net {money(po['net_amount'], cur)}, already billed {money(consumed, cur)}, remaining {money(remaining, cur)}.",
            data=dict(po_net=po["net_amount"], consumed=consumed, remaining=remaining))
    dup_reject = any(f.code.startswith("DUP_") and f.severity == "reject" for f in ctx.findings)
    if dup_reject:
        pm.update(balance_check="skipped_duplicate")
        ctx.log("Balance comparison skipped: this invoice is refused as a duplicate, so it is not billed against the PO again.",
                level="warn")
    elif net is not None:
        limit = tolerance_limit(remaining)
        var = r2(net - remaining)
        pct = round(var / remaining * 100, 2) if remaining > 0.005 else None
        pm.update(variance=var, variance_pct=pct, tolerance_limit=limit)
        tol_txt = (f"The limit is the smaller of {config.TOLERANCE_PCT:g}% of the balance and {money(config.TOLERANCE_ABS)}, "
                   f"here {money(limit, cur)}.")
        if abs(var) <= limit and remaining > 0.005:
            pm.update(within_tolerance=True, partial=False, closes_po=True, remaining_after=r2(remaining - net))
            if abs(var) > 0.005:
                ctx.add(Finding("PO_AMOUNT_WITHIN_TOLERANCE", "info", STAGE, "Amount is close but not exact: within tolerance",
                                f"Invoice net {money(net, cur)} vs remaining PO balance {money(remaining, cur)}: "
                                f"{money(var, cur)} ({pct:+.2f}%). {tol_txt}"
                                f"{' Charges on the invoice: ' + money(ex.flags['charges'], cur) + '.' if ex.flags.get('charges') else ''}",
                                action="No action needed. The small difference is accepted by the tolerance rule."))
            else:
                ctx.ok(f"Invoice net {money(net, cur)} equals the remaining PO balance exactly")
            pm["closes_po"] = True
        elif net < remaining:
            pm.update(within_tolerance=True, partial=True, closes_po=False, remaining_after=r2(remaining - net))
            ctx.add(Finding("PO_PARTIAL_BILLING", "info", STAGE, "Partial billing against the PO",
                            f"Invoice net {money(net, cur)} is part of the remaining balance {money(remaining, cur)}. "
                            f"After this invoice {money(r2(remaining - net), cur)} remains on {po['po_number']}.",
                            action="No action needed. Expect a further invoice for the balance."))
        else:
            pm.update(within_tolerance=False, partial=False, closes_po=False)
            pct_txt = f" ({pct:+.2f}%)" if pct is not None else ""
            if remaining <= 0.005:
                detail = (f"{po['po_number']} is already fully billed (remaining balance {money(0, cur)}). "
                          f"This invoice would add {money(net, cur)} on top of the PO.")
            else:
                detail = (f"Invoice net {money(net, cur)} is {money(var, cur)}{pct_txt} above the remaining PO balance "
                          f"{money(remaining, cur)}. {tol_txt}")
            ctx.add(Finding("PO_OVER_BALANCE", "review", STAGE, "Invoice is more than the PO balance",
                            detail,
                            action="Do not pay until procurement confirms the extra amount (change order) or the vendor corrects the invoice.",
                            vendor_note=f"The invoice amount {money(net, cur)} is higher than the open balance "
                                        f"{money(remaining, cur)} on purchase order {po['po_number']}. "
                                        f"Please send the approved change order or a corrected invoice.",
                            evidence=dict(variance=var, variance_pct=pct, remaining=remaining, limit=limit)))
    else:
        ctx.log("Net amount unknown, so the PO balance could not be compared.", level="warn")

    # tax rate
    eff = ctx.derived.get("tax_rate_effective")
    if eff is not None:
        pm["invoice_tax_rate"] = eff
        if abs(eff - po["tax_rate"]) > config.TAX_RATE_TOL_POINTS:
            ctx.add(Finding("TAX_RATE_DIFFERS", "review", STAGE, "Tax rate differs from the PO",
                            f"The invoice tax rate is {eff:g}%, the PO tax rate is {po['tax_rate']:g}%.",
                            action="Check the tax treatment with the tax team.",
                            vendor_note=f"Your invoice charges tax at {eff:g}%, but the purchase order expects {po['tax_rate']:g}%."))
        else:
            ctx.ok(f"Tax rate {eff:g}% equals the PO tax rate")

    pm["line_checks"] = _line_checks(ctx, po)

    bad = [f for f in ctx.findings if f.stage == STAGE and f.severity != "info"]
    res.status = "fail" if any(f.severity == "reject" for f in bad) else ("warn" if bad else "ok")
    how = "PO number on invoice" if pm["method"] == "explicit" else f"inferred ({pm.get('confidence', 0):.0%})"
    res.summary = f"{po['po_number']} ({how}); " + ("all PO checks passed" if not bad else f"{len(bad)} problem(s)")
    res.data = dict(pm)
    return res
