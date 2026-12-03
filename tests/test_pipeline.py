"""End to end: every bundled invoice, in demo order, against the real pipeline (real PDF reading, real OCR)."""
import pytest
from conftest import process, codes

# (file, decision, rule codes that must be present)
EXPECTED = [
    ("01-happy-path-acme", "APPROVED", set()),
    ("03-scanned-northstar", "APPROVED", set()),
    ("04-split-po-1-deposit-pinnacle", "APPROVED", {"PO_PARTIAL_BILLING"}),
    ("05-split-po-2-final-pinnacle", "APPROVED", set()),
    ("06-split-po-3-extra-pinnacle", "NEEDS_REVIEW", {"PO_OVER_BALANCE"}),
    ("07-implied-po-near-match-helix", "APPROVED", {"PO_INFERRED", "PO_AMOUNT_WITHIN_TOLERANCE"}),
    ("09-duplicate-new-number-acme", "REJECTED", {"DUP_LIKELY"}),
    ("02-bundled-tax-included-brightline", "APPROVED", set()),
    ("08-ambiguous-implied-po-greenfield", "NEEDS_REVIEW", {"PO_AMBIGUOUS"}),
    ("10-duplicate-same-number-acme", "REJECTED", {"DUP_SAME_NUMBER"}),
    ("11-missing-number-and-date-greenfield", "NEEDS_REVIEW", {"MISSING_INVOICE_NUMBER", "MISSING_INVOICE_DATE"}),
    ("12-blocked-vendor-quickfix", "REJECTED", {"VENDOR_BLOCKED"}),
    ("13-unknown-vendor-zenith", "REJECTED", {"VENDOR_NOT_APPROVED"}),
    ("14-price-over-tolerance-helix", "NEEDS_REVIEW", {"LINE_PRICE_VARIANCE"}),
    ("15-arithmetic-mismatch-vertex", "NEEDS_REVIEW", {"TOTAL_MISMATCH"}),
    ("16-unreadable-file", "REJECTED", {"UNREADABLE_FILE"}),
    ("17-not-an-invoice-letter", "REJECTED", {"NOT_AN_INVOICE"}),
]


def test_all_samples_in_demo_order(fresh):
    for name, decision, must in EXPECTED:
        res = process(name)
        assert res["decision"] == decision, f"{name}: got {res['decision']} {sorted(codes(res))}"
        assert must <= codes(res), f"{name}: missing {must - codes(res)}; got {sorted(codes(res))}"


def test_split_po_balance_is_tracked_across_runs(fresh):
    process("04-split-po-1-deposit-pinnacle")
    from engine import db
    conn = db.connect()
    po = db.load_po(conn, "PO-2026-0470")
    consumed = db.po_consumed(conn, "PO-2026-0470")
    conn.close()
    assert 11000 < consumed < 13000          # deposit only, not the whole 24,000


def test_approved_always_has_payment_plan_and_rejected_never_does(fresh):
    ok = process("01-happy-path-acme")
    assert ok["payment"] and ok["payment"]["po_number"] == "PO-2026-0381"
    bad = process("12-blocked-vendor-quickfix")
    assert not bad.get("payment")
    assert not bad.get("vendor_message")      # never write to a blocked vendor


def test_same_file_twice_is_refused(fresh):
    process("01-happy-path-acme")
    again = process("01-happy-path-acme")
    assert again["decision"] == "REJECTED" and "DUP_SAME_FILE" in codes(again)


def test_scanned_invoice_uses_ocr_and_reads_the_amount(fresh):
    res = process("03-scanned-northstar")
    assert res["invoice"]["invoice_number"] == "NSL-88214"
    assert abs(res["invoice"]["total"] - 11300.00) < 0.01


def test_no_approval_without_a_po(fresh):
    res = process("13-unknown-vendor-zenith")
    assert res["decision"] != "APPROVED"


def _make_invoice_pdf(path, lines):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=letter)
    y = 740
    for ln in lines:
        c.drawString(60, y, ln)
        y -= 18
    c.save()


def test_closed_po_is_refused(fresh, tmp_path):
    f = tmp_path / "closed.pdf"
    _make_invoice_pdf(f, [
        "Acme Industrial Fasteners Ltd", "Tax ID: 47-2918365", "INVOICE",
        "Invoice #: INV-30001", "Date: 2026-11-20", "PO Number: PO-2026-0299", "Bill To: Meridian Industrial Co.",
        "Description   Qty   Unit Price   Amount",
        "Hex bolt M10x50 stainless A2   100   $1.15   $115.00",
        "Subtotal   $115.00", "Total Due   $115.00"])
    res = process("closed-po", f)
    assert res["decision"] == "REJECTED" and "PO_CLOSED" in codes(res), (res["decision"], codes(res))


def test_credit_note_is_not_paid(fresh, tmp_path):
    f = tmp_path / "credit.pdf"
    _make_invoice_pdf(f, [
        "Acme Industrial Fasteners Ltd", "Tax ID: 47-2918365", "CREDIT NOTE",
        "Credit note #: CN-1001", "Date: 2026-11-20", "PO Number: PO-2026-0381",
        "Hex bolt M10x50 stainless A2   100   $1.15   $115.00", "Total   $115.00"])
    res = process("credit-note", f)
    assert res["decision"] != "APPROVED" and "CREDIT_NOTE" in codes(res), (res["decision"], codes(res))
