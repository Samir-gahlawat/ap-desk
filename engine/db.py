"""SQLite storage: master data (from CSV), runs, and the event trace."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import threading
from typing import Any

from . import config

_init_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors(
  vendor_id TEXT PRIMARY KEY, name TEXT, aliases TEXT, tax_id TEXT, email_domain TEXT,
  status TEXT, status_note TEXT, payment_terms_days INTEGER);
CREATE TABLE IF NOT EXISTS purchase_orders(
  po_number TEXT PRIMARY KEY, vendor_id TEXT, description TEXT, currency TEXT,
  tax_rate REAL, issue_date TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS po_lines(
  po_number TEXT, line_no INTEGER, description TEXT, qty REAL, unit_price REAL,
  PRIMARY KEY(po_number, line_no));
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT, finished_at TEXT, filename TEXT, stored_path TEXT, file_hash TEXT,
  status TEXT, decision TEXT, resolution TEXT, resolution_note TEXT, resolved_at TEXT,
  headline TEXT, vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_date TEXT,
  currency TEXT, total REAL, net REAL, po_number TEXT, duration_ms INTEGER,
  rule_ids TEXT, result_json TEXT, pace_ms INTEGER, source TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, seq INTEGER, type TEXT,
  stage TEXT, status TEXT, msg TEXT, data TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id, seq);
CREATE INDEX IF NOT EXISTS ix_runs_hash ON runs(file_hash);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _read_csv(name: str) -> list[dict]:
    with open(os.path.join(config.DATA_DIR, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def seed_master(conn: sqlite3.Connection) -> None:
    """The CSV files are the source of truth for vendors and POs. Reload them every start."""
    conn.execute("BEGIN")
    try:
        for t in ("vendors", "purchase_orders", "po_lines"):
            conn.execute(f"DELETE FROM {t}")
        for r in _read_csv("vendors.csv"):
            conn.execute("INSERT INTO vendors VALUES(?,?,?,?,?,?,?,?)",
                         (r["vendor_id"], r["name"], r["aliases"], r["tax_id"], r["email_domain"],
                          r["status"], r["status_note"], int(r["payment_terms_days"] or 30)))
        for r in _read_csv("purchase_orders.csv"):
            conn.execute("INSERT INTO purchase_orders VALUES(?,?,?,?,?,?,?)",
                         (r["po_number"], r["vendor_id"], r["description"], r["currency"],
                          float(r["tax_rate"]), r["issue_date"], r["status"]))
        for r in _read_csv("po_lines.csv"):
            conn.execute("INSERT INTO po_lines VALUES(?,?,?,?,?)",
                         (r["po_number"], int(r["line_no"]), r["description"], float(r["qty"]), float(r["unit_price"])))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def init_db() -> None:
    with _init_lock:
        os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
        os.makedirs(config.UPLOAD_DIR, exist_ok=True)
        conn = connect()
        try:
            conn.executescript(SCHEMA)
            seed_master(conn)
        finally:
            conn.close()


def fail_stale_runs(conn: sqlite3.Connection) -> int:
    """After a restart, runs that were still running can never finish. Mark them for review."""
    rows = conn.execute("SELECT id FROM runs WHERE status IN ('running','queued')").fetchall()
    for r in rows:
        conn.execute("UPDATE runs SET status='error', decision='NEEDS_REVIEW', headline=? WHERE id=?",
                     ("Needs review: the server restarted during this run.", r["id"]))
        conn.execute("INSERT INTO events(run_id,seq,type,stage,status,msg,data,ts) VALUES(?,?,?,?,?,?,?,?)",
                     (r["id"], 9999, "run_end", None, "NEEDS_REVIEW", "The server restarted during this run.",
                      json.dumps(dict(decision="NEEDS_REVIEW")), 0))
    return len(rows)


def reset_runs(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM events")
    conn.execute("DELETE FROM runs")
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('runs','events')")


# ---------------------------------------------------------------------------
# Master data access
# ---------------------------------------------------------------------------
def load_vendors(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM vendors ORDER BY vendor_id")]


def load_po(conn, po_number: str) -> dict | None:
    r = conn.execute("SELECT * FROM purchase_orders WHERE po_number=?", (po_number,)).fetchone()
    if not r:
        return None
    po = dict(r)
    po["lines"] = [dict(x) for x in conn.execute(
        "SELECT * FROM po_lines WHERE po_number=? ORDER BY line_no", (po_number,))]
    po["net_amount"] = round(sum(x["qty"] * x["unit_price"] for x in po["lines"]), 2)
    return po


def load_all_pos(conn) -> list[dict]:
    return [load_po(conn, r["po_number"]) for r in conn.execute("SELECT po_number FROM purchase_orders ORDER BY po_number")]


def effective_decision(row) -> str:
    """The decision that counts: a human resolution overrides the engine decision."""
    res = row["resolution"]
    if res == "approved":
        return "APPROVED"
    if res == "rejected":
        return "REJECTED"
    return row["decision"]


def po_consumed(conn, po_number: str, exclude_run: int | None = None) -> float:
    """Net amount already billed against a PO by invoices that are effectively approved."""
    total = 0.0
    for r in conn.execute("SELECT * FROM runs WHERE po_number=? AND status='done'", (po_number,)):
        if exclude_run is not None and r["id"] == exclude_run:
            continue
        if effective_decision(r) == "APPROVED" and r["net"] is not None:
            total += r["net"]
    return round(total, 2)


def ledger_rows(conn, exclude_run: int | None = None) -> list[dict]:
    """Earlier runs that could make a new invoice a duplicate (approved or waiting for review)."""
    rows = []
    for r in conn.execute("SELECT * FROM runs WHERE status='done' ORDER BY id"):
        if exclude_run is not None and r["id"] == exclude_run:
            continue
        if effective_decision(r) in ("APPROVED", "NEEDS_REVIEW"):
            d = dict(r)
            d["result"] = json.loads(r["result_json"]) if r["result_json"] else {}
            rows.append(d)
    return rows


def hash_seen(conn, file_hash: str, exclude_run: int | None = None) -> dict | None:
    for r in conn.execute("SELECT * FROM runs WHERE file_hash=? AND status='done' ORDER BY id", (file_hash,)):
        if exclude_run is not None and r["id"] == exclude_run:
            continue
        if effective_decision(r) in ("APPROVED", "NEEDS_REVIEW"):
            return dict(r)
    return None


def row_to_json(row: Any) -> dict:
    d = dict(row)
    d["effective_decision"] = effective_decision(row) if d.get("decision") else None
    return d
