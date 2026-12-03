FROM python:3.12-slim

# Tesseract does the OCR for scanned invoices. Poppler turns PDF pages into images.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p /app/uploads /app/var

ENV PORT=8000 \
    AP_DB_PATH=/app/var/apdesk.sqlite3 \
    AP_UPLOAD_DIR=/app/uploads \
    PYTHONUNBUFFERED=1

EXPOSE 8000

# ONE worker on purpose: the duplicate and PO-balance checks assume one process.
# Threads serve the live event streams (each open run page holds one thread).
CMD gunicorn app:app -k gthread -w 1 --threads 24 --timeout 120 -b 0.0.0.0:${PORT}
