# Demo script

Two parts: the **5-minute video** (you record it) and the **live interview run order**.

## Before you record or present
1. Open the live link. Free hosts sleep: open it 1 minute early.
2. Click **Reset demo data** twice (it asks you to click again). This clears history and PO balances.
3. Keep **Slow motion** ticked. It only adds a short pause per stage so people can watch. It does not change any result.
4. Browser at 100 % zoom, window about 1360 px wide, dark or light theme both fine.
5. Do **not** re-run a file twice in one take. A second run of the same file is correctly refused as a duplicate.
   Reset again between rehearsals.

## The 5-minute video (about 700 words)

| Time | On screen | Say |
|---|---|---|
| 0:00 | Process page | "This is AP Desk. It takes a vendor invoice as a PDF and returns a decision with reasons. This is a real process: it reads the file, it does not play a recording." |
| 0:20 | Click **Run** on *Happy path*. Watch the tape fill. | "Eight stages. Receive, read, extract, validate, identify the vendor, check duplicates, match the purchase order, decide. Each stage shows what it did as it runs." |
| 0:50 | Decision card, then open **Extract** stage | "Approved: 6,559.95 matches PO 0381. Here is every field with a confidence and the line it came from. Nothing is hidden." |
| 1:15 | Back, run **Edge 1 scanned** | "Edge case one. This is a photo-like scan, rotated, with noise. There is no text layer. The process switches to OCR." |
| 1:35 | Open **Read** stage | "It straightened the page by about one degree, read it at 90 % confidence, and kept per-line confidence. Low confidence on a key field would send it to a person. Here it passes." |
| 1:55 | Run **Edge 2a**, **2b**, then **2c** (fast; skip narration between) | "Edge case two. One 24,000 purchase order, billed in parts. Deposit: 12,000 net, approved. Final bill: 12,000 net, approved. The process tracks the remaining balance across runs." |
| 2:30 | Result of 2c; read the reasons | "A third invoice arrives after the PO is fully billed. It is not compared with the PO total. It is compared with the **remaining balance**: zero. Needs review." |
| 2:55 | Point at the **Your decision** panel (do not press it) | "A person can approve or reject here. They need a PO and can add a note. The original engine decision stays on record." |
| 3:10 | Run **Edge 3** | "Edge case three. No PO number on the invoice. The process infers the PO from vendor, amount and text: 99 % confidence. The invoice includes freight that is not on the PO, so the amount is 210 over. That is inside the tolerance: the smaller of 2 % and 250. Approved, with both facts recorded as notes." |
| 3:45 | Run **Edge 4** | "Edge case four. The same Acme invoice, re-sent with a new number. A file hash would miss it. The similarity score looks at total, PO, line items, date and number. Score 0.90. Rejected as a duplicate, and the vendor message draft is ready." |
| 4:10 | Dashboard | "Every run is saved. Tiles show totals and the share approved without a person. The bars show which rules stop invoices most. Each row opens the full trace again." |
| 4:30 | Data and rules | "Purchase orders with live balances, the vendor master, and every rule the engine can raise, with its severity." |
| 4:45 | Process page | "It also refuses what it should: a blocked vendor, an unknown vendor, a wrong total, a corrupt file, a letter that is not an invoice. 22 automated tests cover all of it. Thank you." |

Tips: speak slower than you think. If a take goes wrong, reset and redo. Stay under 5:00.

## Live interview run order (reset first)

Run in this order. "Why it matters" is what to say if asked.

| # | Button | Result | Rule(s) | Why it matters |
|---|---|---|---|---|
| 1 | Happy path | APPROVED | none | Baseline: every check passes, payment plan created |
| 2 | Edge 1 scanned | APPROVED | (OCR read) | Real OCR, deskew, confidence |
| 3 | Edge 2a deposit | APPROVED | PO_PARTIAL_BILLING | 12,000 net of the 24,000 PO used (12,990 with tax) |
| 4 | Edge 2b final | APPROVED | none | Itemised final bill, deposit credited; PO balance now 0.00 |
| 5 | Edge 2c extra | NEEDS_REVIEW | PO_OVER_BALANCE | 2,400 net billed against 0.00 remaining |
| 6 | Edge 3 implied PO | APPROVED | PO_INFERRED, PO_AMOUNT_WITHIN_TOLERANCE | No PO number; freight 210 over; inside tolerance |
| 7 | Edge 4 duplicate | REJECTED | DUP_LIKELY (0.90) | New number, same bill |
| 8 | Bundled lump sum | APPROVED | none | One 19,800 line, tax included, no subtotal: net 18,000 is worked out as total minus the tax shown (see Validate stage) |
| 9 | Ambiguous implied PO | NEEDS_REVIEW | PO_AMBIGUOUS | Two similar POs: it refuses to guess |
| 10 | Duplicate same number | REJECTED | DUP_SAME_NUMBER | Same vendor, same number |
| 11 | Missing number and date | NEEDS_REVIEW | MISSING_INVOICE_NUMBER, MISSING_INVOICE_DATE | Never invents a field |
| 12 | Blocked vendor | REJECTED | VENDOR_BLOCKED | No message is drafted to a blocked vendor |
| 13 | Vendor not on list | REJECTED | VENDOR_NOT_APPROVED, NO_PO_FOUND | |
| 14 | Price over tolerance | NEEDS_REVIEW | LINE_PRICE_VARIANCE, PO_OVER_BALANCE | 324.50 vs 299.00 per monitor |
| 15 | Arithmetic mismatch | NEEDS_REVIEW | TOTAL_MISMATCH | Digit-swap hint |
| 16 | Unreadable | REJECTED | UNREADABLE_FILE | Corrupt PDF |
| 17 | Not an invoice | REJECTED | NOT_AN_INVOICE | A letter |

Also try live: **drag in a PDF of your own** (any invoice). The process reads it for real. If it cannot find a
field, it says which, and asks for review. Do not apologise: this is the design.

### Likely questions and short answers
- **What if the layout is new?** The extractor uses labels first, then layout guesses, each with a confidence. Low
  confidence on a key field → review. Optional AI assist can fill a missing field using only text found on the page.
- **How do you stop a wrong auto-approval?** Worst finding wins, a safety guard needs vendor + PO + net amount, and a
  crash becomes review. Approvals need every check to pass.
- **How would this go to production?** Add e-mail intake, ERP write-back for POs and payment, per-quantity tracking,
  and a feedback loop from human overrides to tune tolerances.
- **Why a single worker?** Duplicate and balance checks must see a stable history. In production that would be a
  database transaction per vendor instead of a process lock.
