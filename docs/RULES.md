# Rulebook

Every rule the engine can raise. The worst severity across all findings decides the result: any **Rejects** → REJECTED, else any **Needs review** → NEEDS_REVIEW, else APPROVED. Notes never block payment.

Generated from `engine/rulebook.py`.


## receive

| Code | Effect | What it means |
|---|---|---|
| `UNREADABLE_FILE` | Rejects | The file is empty, is not a PDF, or cannot be opened or read. The vendor must resend. |

## validate

| Code | Effect | What it means |
|---|---|---|
| `NOT_AN_INVOICE` | Rejects | No invoice wording and no total amount. The document is something else. |
| `CREDIT_NOTE` | Needs review | The document is a credit note. This process only pays invoices. |
| `MISSING_INVOICE_NUMBER` | Needs review | No invoice number found. The process never guesses a missing field. |
| `MISSING_INVOICE_DATE` | Needs review | No invoice date found. |
| `MISSING_TOTAL` | Needs review | No total amount found. |
| `LOW_CONFIDENCE` | Needs review | A critical field was read (often by OCR) with confidence below 60%. |
| `DATE_FUTURE` | Needs review | The invoice date is more than 7 days in the future. |
| `DUE_BEFORE_INVOICE` | Needs review | The due date is before the invoice date. |
| `DATE_STALE` | Note only | The invoice is more than 180 days old. |
| `DATE_AMBIGUOUS` | Note only | A date such as 03/04/2026 could be read two ways. |
| `LINE_CALC_MISMATCH` | Needs review | Quantity times unit price does not equal the line amount. |
| `ITEMS_SUBTOTAL_MISMATCH` | Needs review | The lines do not add up to the subtotal. |
| `TOTAL_MISMATCH` | Needs review | Subtotal + charges - credits + tax does not equal the total. Doubles as an OCR integrity check. |
| `TAX_CALC_MISMATCH` | Needs review | The tax amount is not the stated percentage of the base. |
| `NON_POSITIVE_TOTAL` | Needs review | The total is zero or negative. |

## vendor

| Code | Effect | What it means |
|---|---|---|
| `VENDOR_BLOCKED` | Rejects | The vendor is blocked in the vendor master. |
| `VENDOR_NOT_APPROVED` | Rejects | The vendor is not in the approved vendor list. |
| `VENDOR_UNIDENTIFIED` | Needs review | No vendor name, tax ID, or e-mail could be read. |
| `VENDOR_TAXID_MISMATCH` | Needs review | The tax ID on the invoice differs from the master record. |
| `VENDOR_IDENTITY_CONFLICT` | Needs review | Tax ID, name, and e-mail point to different vendors (possible spoofing). |

## duplicates

| Code | Effect | What it means |
|---|---|---|
| `DUP_SAME_FILE` | Rejects | The exact same file (SHA-256) was processed before. |
| `DUP_SAME_NUMBER` | Rejects | The same vendor already sent this invoice number. |
| `DUP_LIKELY` | Rejects | Same vendor, amount, PO, lines, and close date under a new number. Score 0.85 or more. |
| `DUP_POSSIBLE` | Needs review | Partly the same as an earlier invoice. Score 0.50 to 0.85. |

## po

| Code | Effect | What it means |
|---|---|---|
| `PO_NOT_FOUND` | Needs review | The PO number on the invoice is not in the PO list (a close number is suggested). |
| `NO_PO_FOUND` | Needs review | No PO number, and no open PO to suggest. |
| `PO_AMBIGUOUS` | Needs review | No PO number, and the best candidate is below 80% or less than 15 points ahead. |
| `PO_INFERRED` | Note only | No PO number. One PO is clearly the best match (80% or more, 15 points ahead). |
| `PO_REF_CORRECTED` | Note only | The PO number matched only after ignoring O/0, I/1, S/5 confusion from OCR. |
| `MULTIPLE_PO_REFS` | Needs review | The invoice mentions more than one PO number. |
| `PO_VENDOR_MISMATCH` | Needs review | The PO was issued to a different vendor. |
| `PO_CLOSED` | Rejects | The PO is closed or cancelled. |
| `CURRENCY_MISMATCH` | Needs review | The invoice currency differs from the PO currency. |
| `INVOICE_BEFORE_PO` | Needs review | The invoice date is before the PO date. |
| `NET_ASSUMED` | Note only | Tax is included with no amount printed, so the PO tax rate was used to find the net. |
| `PO_AMOUNT_WITHIN_TOLERANCE` | Note only | Close but not exact. Within the smaller of 2% and 250.00 of the balance. |
| `PO_PARTIAL_BILLING` | Note only | The invoice bills part of the remaining PO balance. |
| `PO_OVER_BALANCE` | Needs review | The invoice is above the remaining PO balance by more than the tolerance. |
| `LINE_PRICE_VARIANCE` | Needs review | A unit price differs from the PO by more than 2%. |
| `LINE_QTY_EXCEEDS` | Needs review | An invoiced quantity is above the ordered quantity. |
| `LINE_NOT_ON_PO` | Needs review | An item line has no matching PO line. |
| `TAX_RATE_DIFFERS` | Needs review | The invoice tax rate differs from the PO rate by more than 1 point. |

## decide

| Code | Effect | What it means |
|---|---|---|
| `SAFETY_GUARD` | Needs review | Approval is blocked unless vendor, PO, and net amount are all known. |

## any

| Code | Effect | What it means |
|---|---|---|
| `SYSTEM_ERROR` | Needs review | A stage crashed. The engine never approves after an error. |
