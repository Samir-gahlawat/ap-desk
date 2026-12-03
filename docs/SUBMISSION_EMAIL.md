# Submission

## Before you send (checklist)
- [ ] Deployed: the live link opens and a sample run finishes (try *Happy path*, then **Reset demo data**).
- [ ] Video recorded, **5:00 or less**, uploaded (YouTube *unlisted*, Loom, or Drive with "anyone with the link").
- [ ] Code link ready (GitHub repository, public or shared with the reviewer).
- [ ] Replace `[Your Name]` below.

## Google Form fields
| Form field | Put this |
|---|---|
| Live link to the process | `https://<your-app>.onrender.com` |
| Demo video link (5 min or less) | `<video link>` |
| Other links | Code: `https://github.com/<you>/ap-desk` , Process map and rules: `…/blob/main/docs/PROCESS_MAP.md` and `…/docs/RULES.md` |

## E-mail

**Subject:** ASA Case Study — [Your Name] — PS-1

**Body:**

Hello,

I am sending my ASA case study for **PS-1: invoice processing, PDF to reasoned decision**.

**What I built.** AP Desk is a working process, not a mockup. You upload an invoice PDF (text or scanned).
It reads the file, extracts the data, validates it, identifies the vendor, checks for duplicates, matches a
purchase order, and returns APPROVED, NEEDS_REVIEW or REJECTED with reasons, a next action, a draft message to the
vendor, and a payment plan. A live view shows each stage as it runs. A dashboard keeps every run.

**Links**
- Live process: <live link>
- Demo video (5 min): <video link>
- Code, process map, rules, assumptions: <repository link>

**Edge cases I designed**
1. **Scanned image invoice.** No text layer, slightly rotated and noisy. The process deskews the page and uses OCR, keeps per-line confidence, and sends low-confidence key fields to a person.
2. **One PO billed in parts.** Deposit, then final bill, then an extra bill after the PO is full. The process tracks the remaining balance across runs.
3. **No PO number, close amount.** The process infers the PO from vendor, amount and text. A freight charge not on the PO makes the amount 210.00 over; that is inside the tolerance (the smaller of 2 % and 250.00), so it approves and records both facts.
4. **Duplicate under a new number.** The same bill, re-sent with a new invoice number. A similarity score on total, PO, line items, date and number rejects it.

I also covered: bundled lump sum with tax included, two similar open POs (it refuses to guess), same-number duplicate,
missing fields, blocked vendor, unknown vendor, price over tolerance, wrong arithmetic, corrupt file, and a document that is not an invoice.

**Test inputs.** 17 invoice PDFs are in the `samples/` folder (and on the Process page as buttons), with a vendor master and PO dataset in `data/`.
22 automated tests pass.

**Known limits.** The extractor is rule based and tuned for common layouts; unusual layouts go to review instead of guessing.
E-mail intake and payment execution are not built. Quantity is not tracked across invoices.

I am ready to run it live in the interview.

Thank you,
[Your Name]
