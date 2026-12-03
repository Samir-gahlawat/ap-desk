# Assumptions and design choices

Short list of the decisions behind the rules. Change them in `engine/config.py` or by environment variable.

## The company and the data
- The buyer is **Meridian Industrial Co.** (an invented company). Vendors and POs in `data/` are invented.
- The vendor master and PO list are loaded from CSV at start. The CSV is the source of truth.
- PO net amount = sum of line quantity × unit price. PO tax is a rate. Invoices are compared to the **net** amount.
- All sample invoices use USD. A different currency on an invoice raises `CURRENCY_MISMATCH` (review).

## Decision policy
- **Worst finding wins.** Any reject-level finding → REJECTED. Else any review-level finding → NEEDS_REVIEW. Else APPROVED.
- **Never guess a critical field.** A missing invoice number, date or total goes to a person.
- **Safety guard.** An invoice is never approved unless vendor, PO and net amount are all known.
- **Errors fail safe.** If a stage crashes, the run becomes NEEDS_REVIEW with `SYSTEM_ERROR`, never APPROVED.
- **A person can override only NEEDS_REVIEW.** Approving needs a PO. The override is stored with a note and time,
  and the original engine decision stays visible.

## Tolerances (why these numbers)
- **Amount:** the invoice net may exceed the remaining PO balance by at most `min(2 %, 250.00)`. The percentage
  protects small POs. The cap protects large ones. Freight or rounding of this size is routine; more is a question.
- **Unit price:** 2 % over the PO price. **Tax rate:** 1 point.
- **Arithmetic:** 0.05 absolute (rounding).
- **Low confidence:** a critical field read below 60 % confidence goes to review. This matters for OCR.

## Duplicates
- Same file hash → reject (`DUP_SAME_FILE`). Same vendor and same invoice number → reject (`DUP_SAME_NUMBER`).
- A re-sent bill under a **new number** is found by a similarity score:
  same total 0.35 + same PO 0.15 + same line fingerprint 0.25 + date within 7 days 0.15 + similar number 0.10.
  0.85 or more → reject. 0.50 to 0.85 → review. Halved if the dates are more than 7 days apart.

## Implied PO (no PO number on the invoice)
- Candidates are the vendor's open POs. Score = 0.5 amount + 0.4 text + 0.1 date.
- The process picks one only if the score is at least 0.80 **and** it is 0.15 ahead of the next. Otherwise `PO_AMBIGUOUS`.
- A chosen PO is always flagged `PO_INFERRED` so the reader knows it was not printed on the invoice.

## Split billing
- Money billed per PO is summed over approved runs (and over human-approved reviews). The next invoice is compared
  with the **remaining** balance, not the PO total. That is how deposit → final → extra bill is handled.
- Runs that were rejected, or are still waiting for review, do not use up balance.

## Dates
- Dates are read as month/day/year when ambiguous, and flagged `DATE_AMBIGUOUS`. A day above 12 is never ambiguous.
- Dates are checked against today (or `AP_AS_OF`). More than 7 days in the future → review. Over 180 days old → note.

## Not built (on purpose)
- E-mail intake, payment execution, ERP write-back, multi-currency conversion, quantity tracking across invoices,
  user accounts. The process ends with a payment **plan**; a person or system executes it.
