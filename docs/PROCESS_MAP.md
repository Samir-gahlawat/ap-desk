# Process map — AP Desk (PS-1: invoice PDF to decision)

This map was written before the code. The code follows it stage by stage.

## Goal

Take one vendor invoice (a PDF) as input.
Produce one reasoned decision as output: **APPROVED**, **NEEDS_REVIEW**, or **REJECTED**.
Show everything that happens in between.

## Input

| Input | Source |
|---|---|
| Invoice PDF (text PDF or scanned image) | Upload in the UI, sample button, `POST /api/runs`, or CLI |
| Vendor master (approved / blocked vendors) | `data/vendors.csv` |
| Purchase orders and PO lines | `data/purchase_orders.csv`, `data/po_lines.csv` |
| History of earlier runs (for duplicates and PO balance) | SQLite database |

## Flow

```
 PDF in
   |
   v
[1 RECEIVE]  file type check, SHA-256 hash, page count
   |   unreadable file -> REJECT (ask vendor to resend)
   v
[2 READ]     per page: text layer? yes -> text parser
   |                              no  -> render 300 dpi -> clean -> OCR (Tesseract)
   v
[3 EXTRACT]  vendor hint, invoice no., date, due date, PO ref, currency,
   |         line items, subtotal, charges, tax, total, terms
   |         every field has a value, a confidence, and the source line
   |         optional AI assist fills only MISSING fields (off by default)
   v
[4 VALIDATE] complete?  dates sane?  line items add up?  total adds up?
   |         not an invoice? credit note?
   v
[5 VENDOR]   match to vendor master (tax ID > name > e-mail domain)
   |         blocked -> REJECT, not on list -> REJECT, unknown -> REVIEW
   v
[6 DUPLICATES] same file hash / same invoice no. -> REJECT
   |           same vendor + amount + lines + date but new no. -> REJECT / REVIEW
   v
[7 MATCH PO] explicit PO ref  -> look up (OCR-safe), check vendor, status
   |         no PO ref        -> infer PO (amount + text + date score)
   |         remaining balance = PO net - earlier approved invoices
   |         compare invoice net with remaining balance (tolerance)
   |         compare line prices and quantities (itemised invoices only)
   |         compare currency and tax rate
   v
[8 DECIDE]   collect all findings -> worst severity wins
             write reasons, next action, vendor message, payment plan
   v
 Decision out  ->  run record + dashboard + (human may resolve REVIEW items)
```

All stages run when they have data to work with.
A stage that has no data is marked **skipped**, with the reason.
This way, a human sees every problem at once, not only the first.

## Decision points

| Decision point | Outcome |
|---|---|
| File cannot be opened | REJECT |
| Document is not an invoice | REJECT |
| Vendor blocked | REJECT |
| Vendor not on approved list | REJECT |
| Exact duplicate (same file or same invoice no.) | REJECT |
| Likely duplicate (score >= 0.85) | REJECT |
| PO closed or cancelled | REJECT |
| Missing invoice no., date, or total | REVIEW |
| Low OCR confidence on a critical field | REVIEW |
| Numbers do not add up | REVIEW |
| Possible duplicate (score 0.50 to 0.85) | REVIEW |
| PO not found, ambiguous, or belongs to another vendor | REVIEW |
| Invoice exceeds remaining PO balance beyond tolerance | REVIEW |
| Line price or quantity differs from PO | REVIEW |
| Currency or tax rate differs from PO | REVIEW |
| Everything passes | APPROVED |

## Output

One JSON record per run, with:

- decision and one-line headline
- ordered reasons (rule ID, severity, plain sentence, evidence)
- list of checks that passed
- all extracted fields with confidence and source
- vendor match, duplicate check, PO match (balance, variance, line checks)
- next action for the AP clerk
- draft message to the vendor (when information is missing or the invoice is refused)
- payment plan (amount, pay-by date) for approved invoices
- full event trace (every stage, every log line, every timing)

## Edge cases built on purpose

| # | Edge case | What the process must do differently |
|---|---|---|
| 1 | **Scanned invoice** (image only, slightly rotated, noisy) | Detect no text layer, switch to OCR, show OCR confidence, still match the PO |
| 2 | **Split PO** (deposit invoice, then final invoice, then an extra invoice) | Track the remaining PO balance across runs; the extra invoice is held |
| 3 | **Implied PO + near-match amount** (no PO number; freight not on PO) | Infer the PO with a confidence score; approve the small variance inside tolerance and explain it |
| 4 | **Duplicate with a changed invoice number** (vendor re-sends) | Catch it with a multi-signal score, refuse it, and cite the original |

Extra rule coverage: bundled invoice with embedded tax, ambiguous implied PO,
missing fields, blocked vendor, unknown vendor, price increase over tolerance,
arithmetic mismatch, unreadable file, non-invoice document.
