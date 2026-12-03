"""Stage 5: who sent this invoice, and are they allowed to be paid?

Identity is decided by several independent signals (tax ID, name in the header, e-mail domain).
Signals that point to different vendors are a warning sign, so they are reported.
"""
from __future__ import annotations

from . import db
from .model import Ctx, Finding, StageResult
from .util import core_name, ocr_key, ratio, tokens

STAGE = "vendor"


def _header_tokens(ctx: Ctx) -> set[str]:
    lines = [l.text for l in ctx.doc.lines[:14]]
    return set(tokens(" ".join(lines)))


def resolve_vendor(ctx: Ctx) -> StageResult:
    ex = ctx.ex
    vendors = db.load_vendors(ctx.conn)
    head = _header_tokens(ctx)
    guess = ex.val("vendor_name")
    tin = ex.val("vendor_tax_id")
    doms = set(ex.flags.get("email_domains", []))

    signals: dict[str, tuple[dict, float, str]] = {}   # signal name -> (vendor, score, why)
    for v in vendors:
        # tax id
        if tin and ocr_key(tin) == ocr_key(v["tax_id"]):
            cur = signals.get("tax_id")
            if not cur or 0.99 > cur[1]:
                signals["tax_id"] = (v, 0.99, f"Tax ID {tin} equals the tax ID on file")
        # name in header
        names = [v["name"]] + [a for a in v["aliases"].split("|") if a]
        for nm in names:
            toks = tokens(core_name(nm))
            if toks and set(toks) <= head:
                cur = signals.get("name")
                if not cur or 0.95 > cur[1]:
                    signals["name"] = (v, 0.95, f"\"{nm}\" appears in the document header")
        if "name" not in signals and guess:
            r = ratio(core_name(guess), core_name(v["name"]))
            if r >= 0.85:
                cur = signals.get("name_fuzzy")
                if not cur or r * 0.9 > cur[1]:
                    signals["name_fuzzy"] = (v, round(r * 0.9, 3), f"Header \"{guess}\" is {r:.0%} similar to \"{v['name']}\" (possible OCR error)")
        # e-mail domain
        if v["email_domain"] and v["email_domain"].lower() in doms:
            cur = signals.get("email")
            if not cur or 0.9 > cur[1]:
                signals["email"] = (v, 0.9, f"E-mail domain {v['email_domain']} equals the domain on file")

    for name, (v, sc, why) in signals.items():
        ctx.log(f"Signal {name}: {v['name']} ({sc:.0%}). {why}.", data=dict(signal=name, vendor=v["vendor_id"], score=sc))
    if not signals:
        ctx.log("No signal matched any vendor in the master list.", level="warn")

    res = StageResult()
    ids = {v["vendor_id"] for v, _, _ in signals.values()}
    best_name = None
    if signals:
        best_name = max(signals, key=lambda k: signals[k][1])
    if len(ids) > 1:
        det = "; ".join(f"{k} points to {signals[k][0]['name']}" for k in signals)
        ctx.add(Finding("VENDOR_IDENTITY_CONFLICT", "review", STAGE, "Vendor signals disagree",
                        f"The identity signals point to different vendors: {det}. This can mean a spoofed invoice.",
                        action="Check the invoice with the vendor on a known phone number before paying."))
        res.status, res.summary = "warn", "Vendor signals disagree"
        ctx.vendor_match = dict(matched=False, signals={k: dict(vendor=s[0]["name"], score=s[1], why=s[2]) for k, s in signals.items()})
        return res

    if best_name is None:
        ctx.vendor_match = dict(matched=False, guess=guess, signals={})
        if guess:
            ctx.add(Finding("VENDOR_NOT_APPROVED", "reject", STAGE, "Vendor is not on the approved vendor list",
                            f"\"{guess}\" does not match any vendor in the vendor master (tax ID, name, or e-mail domain).",
                            action="Do not pay. Send the vendor to onboarding first.",
                            vendor_note="We cannot pay this invoice because your company is not yet an approved vendor. "
                                        "Please complete vendor onboarding with the procurement team."))
            res.status, res.summary = "fail", f"\"{guess}\" is not an approved vendor"
        else:
            ctx.add(Finding("VENDOR_UNIDENTIFIED", "review", STAGE, "Vendor could not be identified",
                            "No vendor name, tax ID, or e-mail address could be read from the document.",
                            action="Open the PDF and find out who sent it.",
                            vendor_note="We could not see who issued this invoice. Please resend it on company letterhead."))
            res.status, res.summary = "warn", "Vendor could not be identified"
        return res

    v, score, why = signals[best_name]
    ctx.vendor = v
    agree = sorted(k for k in signals)
    ctx.vendor_match = dict(matched=True, vendor_id=v["vendor_id"], name=v["name"], status=v["status"], score=score,
                            method=best_name, agreeing_signals=agree,
                            signals={k: dict(vendor=s[0]["name"], score=s[1], why=s[2]) for k, s in signals.items()})
    ctx.log(f"Vendor identified: {v['name']} ({v['vendor_id']}) by {', '.join(agree)}.", level="ok")

    if tin and ocr_key(tin) != ocr_key(v["tax_id"]):
        ctx.add(Finding("VENDOR_TAXID_MISMATCH", "review", STAGE, "Tax ID differs from the vendor master",
                        f"The invoice shows tax ID {tin}, but the master record for {v['name']} has {v['tax_id']}.",
                        action="Check with the vendor. A changed tax ID can mean fraud or a typing error."))
    elif tin:
        ctx.ok(f"Tax ID {tin} matches the master record")

    if v["status"] == "blocked":
        ctx.add(Finding("VENDOR_BLOCKED", "reject", STAGE, "Vendor is blocked",
                        f"{v['name']} is blocked in the vendor master. Reason on file: {v['status_note'] or 'none given'}.",
                        action="Do not pay. Send to Vendor Management. Do not reply to the vendor from AP."))
        res.status, res.summary = "fail", f"{v['name']} is blocked"
    elif v["status"] != "approved":
        ctx.add(Finding("VENDOR_NOT_APPROVED", "reject", STAGE, "Vendor is not approved",
                        f"{v['name']} has status \"{v['status']}\" in the vendor master.",
                        action="Do not pay until the vendor is approved."))
        res.status, res.summary = "fail", f"{v['name']} is not approved"
    else:
        ctx.ok(f"{v['name']} is an approved vendor")
        res.status, res.summary = "ok", f"{v['name']} ({v['vendor_id']}), approved"
        if any(f.stage == STAGE and f.severity != "info" for f in ctx.findings):
            res.status = "warn"
    res.data = dict(ctx.vendor_match)
    return res
