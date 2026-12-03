#!/usr/bin/env python3
"""Generate the realistic sample invoice PDFs used for the demo and the tests.

Each vendor gets its own layout: different fonts, label words, column names,
date formats, and tax handling. One invoice is degraded into an image-only scan.

Run:  python tools/generate_samples.py
"""
from __future__ import annotations

import io
import json
import os
import random
import subprocess
import sys
import tempfile
from datetime import date, datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "samples")

W, H = letter

for _name, _file in (("DejaVu", "DejaVuSans.ttf"), ("DejaVu-Bold", "DejaVuSans-Bold.ttf"),
                     ("DejaVuSerif", "DejaVuSerif.ttf"), ("DejaVuSerif-Bold", "DejaVuSerif-Bold.ttf")):
    p = os.path.join("/usr/share/fonts/truetype/dejavu", _file)
    if os.path.exists(p):
        pdfmetrics.registerFont(TTFont(_name, p))

HAVE_DEJAVU = "DejaVu" in pdfmetrics.getRegisteredFontNames()

BUYER = {
    "name": "Meridian Industrial Co.",
    "lines": ["400 Harbor Way, Suite 12", "Austin, TX 78701"],
}


def fmt_money(x: float, sym: str = "$", paren_neg: bool = False) -> str:
    neg = x < 0
    s = f"{abs(x):,.2f}"
    if neg:
        return f"({sym}{s})" if paren_neg else f"-{sym}{s}"
    return f"{sym}{s}"


def fmt_date(d: str, style: str) -> str:
    dt = datetime.strptime(d, "%Y-%m-%d")
    if style == "iso":
        return dt.strftime("%Y-%m-%d")
    if style == "us":
        return dt.strftime("%m/%d/%Y")
    if style == "long":
        return f"{dt.day} {dt.strftime('%B %Y')}"
    if style == "mdy_long":
        return f"{dt.strftime('%B')} {dt.day}, {dt.year}"
    if style == "dmy_short":
        return dt.strftime("%d-%b-%Y")
    return d


VENDORS = {
    "acme": dict(name="Acme Industrial Fasteners Ltd", lines=["1180 Foundry Road", "Cleveland, OH 44114"],
                 tax_id="47-2918365", email="billing@acmefasteners.com", phone="+1 216 555 0142"),
    "brightline": dict(name="Brightline Consulting LLP", lines=["22 Market Square, 5th Floor", "Chicago, IL 60601"],
                       tax_id="82-1740256", email="accounts@brightline-consulting.com", phone="+1 312 555 0190"),
    "northstar": dict(name="NorthStar Logistics Inc.", lines=["9 Depot Lane", "Dallas, TX 75201"],
                      tax_id="36-5521904", email="ar@northstarlogistics.com", phone="+1 214 555 0177"),
    "pinnacle": dict(name="Pinnacle Office Furniture Co.", lines=["77 Commerce Drive", "Grand Rapids, MI 49503"],
                     tax_id="91-3382710", email="invoices@pinnaclefurniture.com", phone="+1 616 555 0133"),
    "helix": dict(name="Helix Computer Systems", lines=["500 Innovation Parkway", "San Jose, CA 95134"],
                  tax_id="55-0917324", email="finance@helixcs.com", phone="+1 408 555 0108"),
    "greenfield": dict(name="Greenfield Packaging Supplies", lines=["14 Mill Street", "Columbus, OH 43215"],
                       tax_id="27-6608143", email="billing@greenfieldpack.com", phone="+1 614 555 0166"),
    "quickfix": dict(name="Quickfix Maintenance Services", lines=["301 Service Road", "Houston, TX 77002"],
                     tax_id="63-1129087", email="office@quickfixmaint.com", phone="+1 713 555 0121"),
    "vertex": dict(name="Vertex Cloud Services", lines=["88 Cloud Avenue", "Seattle, WA 98101"],
                   tax_id="71-4402981", email="billing@vertexcloud.io", phone="+1 206 555 0149"),
    "zenith": dict(name="Zenith Trading Co.", lines=["5 Bazaar Street", "Newark, NJ 07102"],
                   tax_id="12-3456780", email="sales@zenithtrading.example", phone="+1 973 555 0112"),
}

# ---------------------------------------------------------------------------
# Layout styles
# ---------------------------------------------------------------------------
STYLES = {
    "acme": dict(font="Helvetica", bold="Helvetica-Bold", accent=(0.10, 0.27, 0.55), header="left",
                 title="INVOICE", meta="right_block", grid=True, date_fmt="iso", sym="$",
                 labels=dict(no="Invoice #", date="Date", due="Due Date", po="PO Number", terms="Terms"),
                 cols=dict(desc="Description", qty="Qty", unit="Unit Price", amount="Amount"),
                 sum=dict(sub="Subtotal", tax="Sales Tax", total="Total Due"), item_no=False),
    "brightline": dict(font="Times-Roman", bold="Times-Bold", accent=(0.25, 0.25, 0.25), header="center",
                       title="TAX INVOICE", meta="left_stack", grid=False, date_fmt="long", sym="$",
                       labels=dict(no="Invoice No:", date="Issue date:", due="Payment due:", po="Your ref:", terms="Terms:"),
                       cols=dict(desc="Description of services", qty="", unit="", amount="Amount"),
                       sum=dict(sub="Subtotal", tax="Tax", total="Total due (tax included)"), item_no=False),
    "northstar": dict(font="Helvetica", bold="Helvetica-Bold", accent=(0.05, 0.05, 0.05), header="left",
                      title="FREIGHT BILL", meta="right_block", grid=True, date_fmt="dmy_short", sym="$",
                      labels=dict(no="Bill No.", date="Dt:", due="Pay by:", po="PO:", terms="Terms"),
                      cols=dict(desc="Particulars", qty="Qty", unit="Rate", amount="Amount"),
                      sum=dict(sub="Sub Total", tax="Tax", total="Grand Total"), item_no=True),
    "pinnacle": dict(font="Times-Roman", bold="Times-Bold", accent=(0.45, 0.15, 0.10), header="left",
                     title="INVOICE", meta="right_block", grid=False, date_fmt="mdy_long", sym="$",
                     labels=dict(no="Invoice Number", date="Invoice Date", due="Due Date", po="Customer PO", terms="Terms"),
                     cols=dict(desc="Item", qty="Qty", unit="Price", amount="Total"),
                     sum=dict(sub="Subtotal", tax="Sales tax", total="Amount Due"), item_no=False),
    "helix": dict(font="Helvetica", bold="Helvetica-Bold", accent=(0.0, 0.45, 0.45), header="left",
                  title="Invoice", meta="left_stack", grid=False, date_fmt="us", sym="$",
                  labels=dict(no="Invoice No.", date="Invoice Date", due="Due Date", po="", terms="Payment terms"),
                  cols=dict(desc="Item", qty="Qty", unit="Unit", amount="Line total"),
                  sum=dict(sub="Subtotal", tax="Tax", total="Total"), item_no=False),
    "greenfield": dict(font="DejaVu" if HAVE_DEJAVU else "Helvetica", bold="DejaVu-Bold" if HAVE_DEJAVU else "Helvetica-Bold",
                       accent=(0.10, 0.45, 0.20), header="left", title="BILL / INVOICE", meta="left_stack",
                       grid=True, date_fmt="dmy_short", sym="$",
                       labels=dict(no="Inv. No.", date="Dated", due="Due on", po="Your PO", terms="Terms"),
                       cols=dict(desc="Particulars", qty="Qty", unit="Rate", amount="Amount"),
                       sum=dict(sub="Net amount", tax="Sales Tax", total="Total payable"), item_no=True),
    "plain": dict(font="Helvetica", bold="Helvetica-Bold", accent=(0.30, 0.30, 0.55), header="left",
                  title="INVOICE", meta="right_block", grid=False, date_fmt="iso", sym="$",
                  labels=dict(no="Invoice No", date="Invoice Date", due="Due Date", po="PO Reference", terms="Terms"),
                  cols=dict(desc="Description", qty="Qty", unit="Unit Price", amount="Amount"),
                  sum=dict(sub="Subtotal", tax="Tax", total="Total Due"), item_no=False),
}


def render_invoice(path: str, spec: dict, style_key: str) -> None:
    st = STYLES[style_key]
    v = VENDORS[spec["vendor"]]
    c = canvas.Canvas(path, pagesize=letter)
    c.setTitle(f"Invoice {spec.get('invoice_no') or ''}".strip())
    c.setAuthor(v["name"])
    font, bold = st["font"], st["bold"]
    acc = colors.Color(*st["accent"])
    left, right = 50, W - 50
    y = H - 60

    # ---- header
    if st["header"] == "center":
        c.setFillColor(acc)
        c.setFont(bold, 20)
        c.drawCentredString(W / 2, y, v["name"])
        c.setFillColor(colors.black)
        c.setFont(font, 9.5)
        yy = y - 16
        for ln in v["lines"] + [f"{v['email']}  |  {v['phone']}"]:
            c.drawCentredString(W / 2, yy, ln)
            yy -= 12
        c.setStrokeColor(acc)
        c.line(left, yy - 2, right, yy - 2)
        y = yy - 22
        c.setFont(bold, 15)
        c.drawCentredString(W / 2, y, st["title"])
        y -= 28
    else:
        c.setFillColor(acc)
        c.setFont(bold, 19)
        c.drawString(left, y, v["name"])
        c.setFillColor(colors.black)
        c.setFont(font, 9.5)
        yy = y - 15
        for ln in v["lines"] + [v["email"], v["phone"]]:
            c.drawString(left, yy, ln)
            yy -= 12
        if spec.get("show_tax_id", True):
            c.drawString(left, yy, f"Tax ID: {v['tax_id']}")
            yy -= 12
        if st["meta"] == "right_block":
            c.setFillColor(acc)
            c.setFont(bold, 24)
            c.drawRightString(right, y, st["title"])
            c.setFillColor(colors.black)
        else:
            c.setFillColor(acc)
            c.setFont(bold, 20)
            c.drawString(left, yy - 10, st["title"])
            c.setFillColor(colors.black)
            yy -= 34
        y = yy - 8

    # ---- meta
    lab = st["labels"]
    meta_rows = []
    if spec.get("invoice_no"):
        meta_rows.append((lab["no"], spec["invoice_no"]))
    if spec.get("date"):
        meta_rows.append((lab["date"], fmt_date(spec["date"], st["date_fmt"])))
    if spec.get("due"):
        meta_rows.append((lab["due"], fmt_date(spec["due"], st["date_fmt"])))
    if spec.get("po") and lab["po"]:
        meta_rows.append((lab["po"], spec["po"]))
    if spec.get("terms"):
        meta_rows.append((lab["terms"], spec["terms"]))

    bill_y = y
    if st["meta"] == "right_block" and st["header"] != "center":
        my = H - 60 - 34
        c.setFont(font, 10)
        for k, val in meta_rows:
            c.setFont(bold, 10)
            c.drawString(right - 200, my, k)
            c.setFont(font, 10)
            c.drawRightString(right, my, val)
            my -= 15
        y = min(y, my - 6)
    else:
        c.setFont(font, 10)
        yy = y
        for k, val in meta_rows:
            c.setFont(bold, 10)
            c.drawString(left, yy, k)
            c.setFont(font, 10)
            c.drawString(left + 110, yy, val)
            yy -= 15
        y = yy - 4

    # ---- bill to
    y -= 6
    c.setFont(bold, 10)
    c.drawString(left, y, "Bill To:")
    c.setFont(font, 10)
    y -= 14
    c.drawString(left, y, BUYER["name"])
    for ln in BUYER["lines"]:
        y -= 12
        c.drawString(left, y, ln)
    y -= 22

    if spec.get("subject"):
        c.setFont(bold, 10)
        c.drawString(left, y, spec["subject"])
        y -= 20

    # ---- table
    cols = st["cols"]
    x_no, x_desc = left, left + (22 if st["item_no"] else 0)
    x_qty, x_unit, x_amt = right - 205, right - 120, right
    bundled = all(it.get("qty") is None for it in spec["items"])
    c.setFillColor(acc if st["grid"] else colors.black)
    if st["grid"]:
        c.setFillColor(acc)
        c.rect(left, y - 4, right - left, 17, fill=1, stroke=0)
        c.setFillColor(colors.white)
    c.setFont(bold, 9.5)
    if st["item_no"]:
        c.drawString(x_no + 3, y, "Sr")
    c.drawString(x_desc + 3, y, cols["desc"])
    if not bundled:
        c.drawRightString(x_qty, y, cols["qty"])
        c.drawRightString(x_unit, y, cols["unit"])
    c.drawRightString(x_amt - 3, y, cols["amount"])
    c.setFillColor(colors.black)
    y -= 18
    c.setFont(font, 9.5)
    for i, it in enumerate(spec["items"], 1):
        if st["item_no"]:
            c.drawString(x_no + 3, y, str(i))
        c.drawString(x_desc + 3, y, it["desc"])
        if it.get("qty") is not None:
            qty = it["qty"]
            c.drawRightString(x_qty, y, f"{qty:,}" if float(qty).is_integer() else f"{qty}")
            c.drawRightString(x_unit, y, fmt_money(it["unit"], st["sym"]))
        c.drawRightString(x_amt - 3, y, fmt_money(it["amount"], st["sym"]))
        if st["grid"]:
            c.setStrokeColor(colors.lightgrey)
            c.line(left, y - 5, right, y - 5)
        y -= 17
    y -= 8

    # ---- summary
    def srow(label, amount_txt, is_bold=False):
        nonlocal y
        c.setFont(bold if is_bold else font, 10.5 if is_bold else 10)
        c.drawString(right - 230, y, label)
        c.drawRightString(right - 3, y, amount_txt)
        y -= 16

    for label, amount, is_bold in spec["summary"]:
        srow(label, amount, is_bold)

    y -= 10
    c.setFont(font, 9)
    for note in spec.get("notes", []):
        c.drawString(left, y, note)
        y -= 12

    if spec.get("stamp"):
        c.saveState()
        c.setFillColor(colors.Color(0.8, 0.1, 0.1, alpha=0.8))
        c.setFont(bold, 26)
        c.translate(W / 2, H / 2 - 60)
        c.rotate(18)
        c.drawCentredString(0, 0, spec["stamp"])
        c.restoreState()

    c.setFont(font, 8)
    c.setFillColor(colors.grey)
    c.drawCentredString(W / 2, 40, spec.get("footer", f"{v['name']}  -  Thank you for your business"))
    c.showPage()
    c.save()


def render_letter(path: str) -> None:
    """A PDF that is not an invoice: a price-list letter."""
    v = VENDORS["acme"]
    c = canvas.Canvas(path, pagesize=letter)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, H - 70, v["name"])
    c.setFont("Helvetica", 10)
    y = H - 100
    body = [
        "Dear valued customer,",
        "",
        "We are writing to let you know that our price list for the new year is attached.",
        "Prices for stainless fasteners will change from 1 January. Please contact your",
        "account manager if you have any questions about delivery lead times.",
        "",
        "Thank you for your continued trust in Acme.",
        "",
        "Kind regards,",
        "Customer Service Team",
    ]
    for ln in body:
        c.drawString(50, y, ln)
        y -= 15
    c.showPage()
    c.save()


# ---------------------------------------------------------------------------
# Scan simulation
# ---------------------------------------------------------------------------

def make_scan(src_pdf: str, dst_pdf: str, seed: int = 7) -> None:
    """Rasterise a PDF page, degrade it like a real office scan, save as image-only PDF."""
    import numpy as np
    from PIL import Image, ImageFilter

    rnd = random.Random(seed)
    with tempfile.TemporaryDirectory() as td:
        prefix = os.path.join(td, "pg")
        subprocess.run(["pdftoppm", "-r", "200", "-png", "-singlefile", src_pdf, prefix], check=True)
        img = Image.open(prefix + ".png").convert("L")
    # slight rotation (page not fed straight), filled with paper-grey
    img = img.rotate(rnd.uniform(0.9, 1.4), resample=Image.BICUBIC, expand=False, fillcolor=238)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    arr = np.asarray(img).astype("float32")
    gen = np.random.default_rng(seed)
    arr = arr * 0.93 + 8                                 # greyer paper, softer black
    arr += gen.normal(0, 7, arr.shape)                   # sensor noise
    yy, xx = np.mgrid[0:arr.shape[0], 0:arr.shape[1]]
    arr -= 10 * ((xx / arr.shape[1] - 0.5) ** 2 + (yy / arr.shape[0] - 0.5) ** 2)  # vignette
    for _ in range(140):                                  # dust specks
        x, y = gen.integers(0, arr.shape[1]), gen.integers(0, arr.shape[0])
        arr[y:y + 2, x:x + 2] -= gen.integers(40, 120)
    arr = np.clip(arr, 0, 255).astype("uint8")
    out = Image.fromarray(arr).convert("RGB")
    out.save(dst_pdf, "PDF", resolution=200.0, quality=72)


# ---------------------------------------------------------------------------
# Sample definitions
# ---------------------------------------------------------------------------

def S(label, amount, bold=False):
    return (label, amount, bold)


def build_specs() -> dict:
    m = fmt_money
    specs: dict[str, tuple[dict, str]] = {}

    # 1. happy path - Acme, itemised, tax separate, explicit PO, exact match
    specs["01-happy-path-acme"] = (dict(
        vendor="acme", invoice_no="INV-20877", date="2026-11-12", due="2026-12-12", po="PO-2026-0381", terms="Net 30",
        items=[
            dict(desc="Hex bolt M10x50 stainless A2", qty=2000, unit=1.15, amount=2300.00),
            dict(desc="Hex nut M10 stainless A2", qty=2000, unit=0.42, amount=840.00),
            dict(desc="Flat washer M10 stainless A2", qty=4000, unit=0.18, amount=720.00),
            dict(desc="Anchor bolt 12x120 zinc plated", qty=500, unit=4.40, amount=2200.00),
        ],
        summary=[S("Subtotal", m(6060.00)), S("Sales Tax (8.25%)", m(499.95)), S("Total Due", m(6559.95), True)],
        notes=["Payment terms: Net 30 days from invoice date.", "Bank transfer details are on file with your AP team."],
    ), "acme")

    # 2. bundled invoice, tax embedded, PO as 'Your ref'
    specs["02-bundled-tax-included-brightline"] = (dict(
        vendor="brightline", invoice_no="BC-2026-0173", date="2026-11-12", due="2026-12-27", po="PO-2026-0412", terms="Net 45",
        subject="Re: ERP integration programme - Phase 2 delivery",
        items=[dict(desc="Professional services - ERP integration Phase 2 (Oct-Nov 2026)", amount=19800.00)],
        summary=[S("Total due (tax included)", m(19800.00), True), S("Includes tax at 10%", m(1800.00))],
        notes=["All amounts are in US dollars and include applicable tax."],
    ), "brightline")

    # 3. scanned freight bill (image only)
    specs["03-scanned-northstar"] = (dict(
        vendor="northstar", invoice_no="NSL-88214", date="2026-11-14", due="2026-12-14", po="PO-2026-0455", terms="Net 30",
        items=[
            dict(desc="Freight Austin to Dallas FTL", qty=6, unit=1150.00, amount=6900.00),
            dict(desc="Freight Austin to Houston FTL", qty=4, unit=980.00, amount=3920.00),
            dict(desc="Fuel surcharge flat", qty=1, unit=480.00, amount=480.00),
        ],
        summary=[S("Sub Total", m(11300.00)), S("Tax (0%)", m(0.00)), S("Grand Total", m(11300.00), True)],
        notes=["Freight services November 2026. Delivery receipts attached on request."],
    ), "northstar")

    # 4-6. split PO - Pinnacle
    specs["04-split-po-1-deposit-pinnacle"] = (dict(
        vendor="pinnacle", invoice_no="PF-1034", date="2026-11-02", due="2026-12-02", po="PO-2026-0470", terms="Net 30",
        subject="Deposit invoice - 50% of order PO-2026-0470",
        items=[dict(desc="Deposit - 50% of executive standing desk order", amount=12000.00)],
        summary=[S("Subtotal", m(12000.00)), S("Sales tax (8.25%)", m(990.00)), S("Amount Due", m(12990.00), True)],
        notes=["Balance of 50% is invoiced on delivery."],
    ), "pinnacle")
    specs["05-split-po-2-final-pinnacle"] = (dict(
        vendor="pinnacle", invoice_no="PF-1051", date="2026-11-24", due="2026-12-24", po="PO-2026-0470", terms="Net 30",
        subject="Final invoice - delivered and installed",
        items=[
            dict(desc="Executive standing desk 180x90 walnut", qty=10, unit=2200.00, amount=22000.00),
            dict(desc="Cable management tray", qty=10, unit=120.00, amount=1200.00),
            dict(desc="Delivery and installation", qty=1, unit=800.00, amount=800.00),
        ],
        summary=[S("Subtotal", m(24000.00)), S("Less: deposit invoice PF-1034", m(-12000.00, paren_neg=True) if False else "(" + m(12000.00) + ")"),
                 S("Sales tax (8.25%)", m(990.00)), S("Amount Due", m(12990.00), True)],
        notes=["Balance after deposit of PF-1034."],
    ), "pinnacle")
    specs["06-split-po-3-extra-pinnacle"] = (dict(
        vendor="pinnacle", invoice_no="PF-1077", date="2026-12-01", due="2026-12-31", po="PO-2026-0470", terms="Net 30",
        subject="Additional work - second site visit",
        items=[dict(desc="Additional installation labour - second site visit", amount=2400.00)],
        summary=[S("Subtotal", m(2400.00)), S("Sales tax (8.25%)", m(198.00)), S("Amount Due", m(2598.00), True)],
    ), "pinnacle")

    # 7. implied PO + near-match (freight not on PO)
    specs["07-implied-po-near-match-helix"] = (dict(
        vendor="helix", invoice_no="HCS-30571", date="2026-11-18", due="2026-12-18", po=None, terms="Net 30",
        subject="Re: Q4 laptop refresh - 12 ProBook 14 units",
        items=[
            dict(desc="ProBook 14 laptop, i7 / 16GB / 512GB", qty=12, unit=1385.00, amount=16620.00),
            dict(desc="USB-C dock station", qty=12, unit=145.00, amount=1740.00),
            dict(desc="Laptop sleeve 14 inch", qty=12, unit=22.00, amount=264.00),
        ],
        summary=[S("Subtotal", m(18624.00)), S("Freight & handling", m(210.00)), S("Tax (8.25%)", m(1553.81)),
                 S("Total", m(20387.81), True)],
        notes=["Shipped to Meridian Industrial Co., Austin warehouse."],
    ), "helix")

    # 8. ambiguous implied PO - two similar open POs
    specs["08-ambiguous-implied-po-greenfield"] = (dict(
        vendor="greenfield", invoice_no="GP-77120", date="2026-11-20", due="2026-12-20", po=None, terms="Net 30",
        subject="Re: Corrugated shipping boxes, assorted sizes",
        items=[
            dict(desc="Corrugated shipping boxes (small)", qty=1500, unit=1.40, amount=2100.00),
            dict(desc="Corrugated shipping boxes (medium)", qty=1000, unit=2.13, amount=2130.00),
        ],
        summary=[S("Net amount", m(4230.00)), S("Sales Tax (8.25%)", m(348.98)), S("Total payable", m(4578.98), True)],
    ), "greenfield")

    # 9. duplicate - same lines/total/PO but a NEW invoice number and date two days later
    specs["09-duplicate-new-number-acme"] = (dict(
        vendor="acme", invoice_no="INV-20912", date="2026-11-14", due="2026-12-14", po="PO-2026-0381", terms="Net 30",
        items=[
            dict(desc="Hex bolt M10x50 stainless A2", qty=2000, unit=1.15, amount=2300.00),
            dict(desc="Hex nut M10 stainless A2", qty=2000, unit=0.42, amount=840.00),
            dict(desc="Flat washer M10 stainless A2", qty=4000, unit=0.18, amount=720.00),
            dict(desc="Anchor bolt 12x120 zinc plated", qty=500, unit=4.40, amount=2200.00),
        ],
        summary=[S("Subtotal", m(6060.00)), S("Sales Tax (8.25%)", m(499.95)), S("Total Due", m(6559.95), True)],
        notes=["Payment terms: Net 30 days from invoice date.", "Reminder: please confirm receipt."],
    ), "acme")

    # 10. duplicate - same invoice number, re-sent copy (different bytes)
    specs["10-duplicate-same-number-acme"] = (dict(
        vendor="acme", invoice_no="INV-20877", date="2026-11-12", due="2026-12-12", po="PO-2026-0381", terms="Net 30",
        items=[
            dict(desc="Hex bolt M10x50 stainless A2", qty=2000, unit=1.15, amount=2300.00),
            dict(desc="Hex nut M10 stainless A2", qty=2000, unit=0.42, amount=840.00),
            dict(desc="Flat washer M10 stainless A2", qty=4000, unit=0.18, amount=720.00),
            dict(desc="Anchor bolt 12x120 zinc plated", qty=500, unit=4.40, amount=2200.00),
        ],
        summary=[S("Subtotal", m(6060.00)), S("Sales Tax (8.25%)", m(499.95)), S("Total Due", m(6559.95), True)],
        notes=["Second copy sent by e-mail - please confirm payment date."], stamp="COPY",
    ), "acme")

    # 11. missing invoice number and date
    specs["11-missing-number-and-date-greenfield"] = (dict(
        vendor="greenfield", invoice_no=None, date=None, due=None, po="PO-2026-0503", terms="Net 30",
        items=[
            dict(desc="Stretch film 500mm x 300m clear", qty=120, unit=11.50, amount=1380.00),
            dict(desc="Packing tape 48mm x 100m brown", qty=240, unit=2.00, amount=480.00),
        ],
        summary=[S("Net amount", m(1860.00)), S("Sales Tax (8.25%)", m(153.45)), S("Total payable", m(2013.45), True)],
    ), "greenfield")

    # 12. blocked vendor
    specs["12-blocked-vendor-quickfix"] = (dict(
        vendor="quickfix", invoice_no="QF-5502", date="2026-11-16", due="2026-12-16", po="PO-2026-0520", terms="Net 30",
        items=[dict(desc="HVAC preventive maintenance visit Q4", qty=1, unit=3200.00, amount=3200.00)],
        summary=[S("Subtotal", m(3200.00)), S("Tax (8.25%)", m(264.00)), S("Total Due", m(3464.00), True)],
    ), "plain")

    # 13. vendor not on the approved list
    specs["13-unknown-vendor-zenith"] = (dict(
        vendor="zenith", invoice_no="ZT-0091", date="2026-11-17", due="2026-12-17", po=None, terms="Net 30",
        subject="Re: Office supplies, November",
        items=[dict(desc="Office supplies - assorted stationery", qty=1, unit=1150.00, amount=1150.00)],
        summary=[S("Subtotal", m(1150.00)), S("Tax (8.25%)", m(94.88)), S("Total Due", m(1244.88), True)],
    ), "plain")

    # 14. price increase beyond tolerance
    specs["14-price-over-tolerance-helix"] = (dict(
        vendor="helix", invoice_no="HCS-30602", date="2026-11-21", due="2026-12-21", po="PO-2026-0489", terms="Net 30",
        subject="PO-2026-0489 monitors",
        items=[dict(desc="27 inch IPS monitor 4K", qty=20, unit=324.50, amount=6490.00)],
        summary=[S("Subtotal", m(6490.00)), S("Tax (8.25%)", m(535.43)), S("Total", m(7025.43), True)],
    ), "helix")

    # 15. arithmetic mismatch (total printed with transposed digits)
    specs["15-arithmetic-mismatch-vertex"] = (dict(
        vendor="vertex", invoice_no="VCS-2027-004", date="2026-11-19", due="2026-12-19", po="PO-2026-0530", terms="Net 30",
        items=[dict(desc="Annual platform subscription renewal 2027", qty=1, unit=9600.00, amount=9600.00)],
        summary=[S("Subtotal", m(9600.00)), S("Tax (0%)", m(0.00)), S("Total Due", m(9060.00), True)],
    ), "plain")

    return specs


# short descriptions for the UI sample picker
MANIFEST = [
    ("01-happy-path-acme", "happy", "Happy path - clean text PDF", "Acme Industrial Fasteners. Itemised table, tax shown separately, PO number printed on the invoice, every number matches the PO."),
    ("03-scanned-northstar", "edge", "Edge 1 - scanned image", "NorthStar Logistics. Image only, slightly rotated, noisy. No text layer, so the process must switch to OCR."),
    ("04-split-po-1-deposit-pinnacle", "edge", "Edge 2a - split PO: deposit", "Pinnacle Furniture. 50% deposit against a 24,000 PO. Run this first."),
    ("05-split-po-2-final-pinnacle", "edge", "Edge 2b - split PO: final balance", "Same PO. Itemised final bill with the deposit credited. Run after 2a."),
    ("06-split-po-3-extra-pinnacle", "edge", "Edge 2c - split PO: extra invoice", "Same PO again, after it is fully billed. Run after 2b."),
    ("07-implied-po-near-match-helix", "edge", "Edge 3 - implied PO, near-match amount", "Helix. No PO number on the invoice. Freight is not on the PO, so the amount is close but not exact."),
    ("09-duplicate-new-number-acme", "edge", "Edge 4 - duplicate with a new number", "Acme re-sends the happy-path invoice under a new invoice number. Run after the happy path."),
    ("02-bundled-tax-included-brightline", "extra", "Bundled lump sum, tax included", "Brightline. One bundled line, no subtotal, tax embedded in the total."),
    ("08-ambiguous-implied-po-greenfield", "extra", "Ambiguous implied PO", "Greenfield. No PO number, two similar open POs."),
    ("10-duplicate-same-number-acme", "extra", "Duplicate - same number, new file", "Same invoice number as the happy path, different file. Run after the happy path."),
    ("11-missing-number-and-date-greenfield", "extra", "Missing invoice number and date", "Greenfield. Two critical fields are not on the document."),
    ("12-blocked-vendor-quickfix", "extra", "Blocked vendor", "Quickfix is on the blocked list."),
    ("13-unknown-vendor-zenith", "extra", "Vendor not on approved list", "Zenith Trading is not in the vendor master."),
    ("14-price-over-tolerance-helix", "extra", "Price increase over tolerance", "Helix bills 324.50 per monitor, the PO says 299.00."),
    ("15-arithmetic-mismatch-vertex", "extra", "Arithmetic mismatch", "Vertex. The printed total does not equal subtotal plus tax."),
    ("16-unreadable-file", "extra", "Unreadable / corrupt file", "A truncated PDF that cannot be opened."),
    ("17-not-an-invoice-letter", "extra", "Not an invoice", "A price-list letter, not an invoice."),
]


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    specs = build_specs()
    for name, (spec, style) in specs.items():
        dst = os.path.join(OUT, f"{name}.pdf")
        if name.startswith("03-"):
            with tempfile.TemporaryDirectory() as td:
                tmp = os.path.join(td, "clean.pdf")
                render_invoice(tmp, spec, style)
                make_scan(tmp, dst)
        else:
            render_invoice(dst, spec, style)
        print("wrote", os.path.relpath(dst, ROOT))

    # 16: unreadable (truncate a valid PDF)
    with open(os.path.join(OUT, "01-happy-path-acme.pdf"), "rb") as f:
        data = f.read()
    with open(os.path.join(OUT, "16-unreadable-file.pdf"), "wb") as f:
        f.write(data[: len(data) // 3])
    print("wrote samples/16-unreadable-file.pdf")

    # 17: not an invoice
    render_letter(os.path.join(OUT, "17-not-an-invoice-letter.pdf"))
    print("wrote samples/17-not-an-invoice-letter.pdf")

    manifest = [dict(file=f"{n}.pdf", group=g, title=t, watch_for=d, order=i + 1) for i, (n, g, t, d) in enumerate(MANIFEST)]
    with open(os.path.join(OUT, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2)
    print("wrote samples/manifest.json")


if __name__ == "__main__":
    main()
