# AP Desk: invoice PDF to reasoned decision (PS-1)

A real process, not a mockup. You give it an invoice PDF. It reads the file, extracts the data, checks it,
matches it to a purchase order, and returns **APPROVED**, **NEEDS_REVIEW** or **REJECTED** with the reasons.
You watch every stage while it runs. Every run is saved and shown on a dashboard.

## Run it (one command)

```bash
pip install -r requirements.txt          # Python 3.10+
# OCR for scanned invoices also needs two system programs:
#   macOS:   brew install tesseract poppler
#   Ubuntu:  sudo apt install tesseract-ocr poppler-utils
python app.py                            # then open http://localhost:8000
```

No API key is needed. Reading, OCR, extraction and all rules run on your machine.

With Docker: `docker build -t apdesk . && docker run -p 8000:8000 apdesk`

## Deploy a public link

The `Dockerfile` installs Tesseract and starts gunicorn with **one worker** (on purpose: the duplicate and
PO-balance checks need one process that sees the whole history).

**Render** (free): push this folder to a GitHub repository → Render → *New* → *Blueprint* → pick the repository →
*Apply*. The link looks like `https://ap-desk.onrender.com`. A free service sleeps after idle time and needs about
a minute to wake: open the link once before your demo.
**Railway / Fly.io**: create a service from the repository. The `Dockerfile` is used automatically.

Free hosts have a temporary disk. Run history is lost on a restart. That is fine for a demo.

## What is in the box

| Path | What it is |
|---|---|
| `app.py` | Flask server: upload, live event stream (SSE), history, resolve, stats |
| `engine/` | The process: `reader` → `extractor` → `validator` → `vendor` → `duplicates` → `matcher` → `decider`, run by `pipeline.py` |
| `static/` | The web app (plain HTML, CSS, JavaScript; no build step) |
| `data/` | Vendor master and purchase orders (CSV, the source of truth) |
| `samples/` | 17 test invoices (PDF) and `manifest.json` |
| `tools/generate_samples.py` | Rebuilds the test invoices (text PDFs and a noisy, rotated scan) |
| `tests/` | 22 tests: every sample in demo order, split-PO balances, HTTP, live stream, resolve flow |
| `docs/` | `PROCESS_MAP.md`, `RULES.md`, `ASSUMPTIONS.md`, `DEMO_SCRIPT.md`, `SUBMISSION_EMAIL.md` |

Command line (no browser): `python -m engine.cli --reset samples/01-happy-path-acme.pdf`

## Tests

```bash
python -m pytest -q
```

## Settings (environment variables)

| Variable | Default | Use |
|---|---|---|
| `PORT` | 8000 | Server port |
| `AP_DB_PATH` / `AP_UPLOAD_DIR` | `./apdesk.sqlite3`, `./uploads` | Where history and files are stored |
| `AP_AS_OF` | today | Pin the date that invoice dates are checked against |
| `AP_ALLOW_RESET` | 1 | Set to 0 to hide the reset action on a shared server |
| `ANTHROPIC_API_KEY` | none | Optional AI assist: fills a missing critical field, only with text found on the page |

## Limits (honest list)

- The extractor is rule based. It handles the common invoice layouts and the 7 styles in `samples/`.
  A very unusual layout may lose fields. Then the process says so and asks for review. It does not guess.
- Quantity is not tracked across invoices (only money is). Money balance is tracked per PO.
- Invoices arrive by upload. E-mail intake is not built.
- AI assist is optional and was not exercised against the live API in this build.
