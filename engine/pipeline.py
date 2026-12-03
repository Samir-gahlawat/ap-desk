"""The pipeline: run all stages in order, record every event, and save the result."""
from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime, timezone
from typing import Callable

from . import config, db, llm_assist
from .decider import decide, invoice_record
from .duplicates import check_duplicates
from .extractor import extract
from .matcher import match_po
from .model import Ctx, Finding, StageResult
from .reader import Unreadable, read_pdf
from .util import sha256_bytes
from .validator import validate
from .vendor import resolve_vendor

STAGES = [
    ("receive", "Receive file"),
    ("read", "Read document"),
    ("extract", "Extract fields"),
    ("validate", "Validate invoice"),
    ("vendor", "Identify vendor"),
    ("duplicates", "Duplicate check"),
    ("po", "Match purchase order"),
    ("decide", "Decide"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Emitter:
    """Writes every event to the database (the UI streams from there) and to an optional sink."""

    def __init__(self, conn, run_id: int, sink: Callable[[dict], None] | None = None):
        self.conn, self.run_id, self.sink, self.seq = conn, run_id, sink, 0
        self.stage: str | None = None

    def emit(self, type_: str, stage: str | None = None, status: str | None = None, msg: str = "", data: dict | None = None) -> None:
        self.seq += 1
        row = dict(run_id=self.run_id, seq=self.seq, type=type_, stage=stage, status=status, msg=msg, data=data or {}, ts=time.time())
        self.conn.execute("INSERT INTO events(run_id,seq,type,stage,status,msg,data,ts) VALUES(?,?,?,?,?,?,?,?)",
                          (self.run_id, self.seq, type_, stage, status, msg, json.dumps(data or {}, default=str), row["ts"]))
        if self.sink:
            self.sink(row)

    def log(self, msg: str, level: str = "info", data: dict | None = None, **extra) -> None:
        d = dict(data or {})
        d.update(extra)
        d["level"] = level
        self.emit("log", stage=self.stage, status=level, msg=msg, data=d)


def create_run(conn, filename: str, stored_path: str, source: str, pace_ms: int) -> int:
    cur = conn.execute("INSERT INTO runs(created_at,filename,stored_path,status,pace_ms,source) VALUES(?,?,?,?,?,?)",
                       (now_iso(), filename, stored_path, "running", pace_ms, source))
    return cur.lastrowid


def run_pipeline(run_id: int, sink: Callable[[dict], None] | None = None) -> dict:
    """Process one run that already exists in the database. Always finishes with a decision."""
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        path, filename, pace = row["stored_path"], row["filename"], row["pace_ms"] or 0
        em = Emitter(conn, run_id, sink)
        ctx = Ctx(conn=conn, run_id=run_id, path=path, filename=filename, log=em.log)
        ctx.result = None  # type: ignore[attr-defined]
        t_run = time.perf_counter()
        em.emit("run_start", msg=f"Started processing {filename}", data=dict(filename=filename, stages=[s for s, _ in STAGES],
                                                                              titles=dict(STAGES), pace_ms=pace))

        def sleep(frac: float) -> None:
            if pace > 0:
                time.sleep(pace * frac / 1000.0)

        def stage(name: str, title: str, fn: Callable[[], StageResult]) -> None:
            em.stage = name
            em.emit("stage_start", stage=name, msg=title)
            sleep(0.5)
            n0 = len(ctx.findings)
            t0 = time.perf_counter()
            if ctx.halt and name != "decide":
                r = StageResult("skipped", f"Skipped: {ctx.halt}")
            else:
                try:
                    r = fn()
                except Exception as e:                       # fail safe: never approve after a crash
                    tb = traceback.format_exc(limit=4)
                    em.log(f"Internal error in stage {name}: {type(e).__name__}: {e}", level="error", data=dict(trace=tb))
                    ctx.add(Finding("SYSTEM_ERROR", "review", name, "The process hit an internal error",
                                    f"Stage \"{title}\" failed with {type(e).__name__}. The invoice was not approved.",
                                    action="A person must process this invoice by hand and report the error."))
                    ctx.halt = ctx.halt or f"stage \"{title}\" failed"
                    r = StageResult("fail", f"Internal error: {type(e).__name__}")
            dur = int((time.perf_counter() - t0) * 1000)
            new = [f.to_dict() for f in ctx.findings[n0:]]
            em.emit("stage_end", stage=name, status=r.status, msg=r.summary,
                    data=dict(r.data, findings=new, duration_ms=dur))
            sleep(0.5)

        # ---- 1 receive ---------------------------------------------------------------------------
        def s_receive() -> StageResult:
            with open(path, "rb") as f:
                ctx.file_bytes = f.read()
            ctx.file_hash = sha256_bytes(ctx.file_bytes)
            size = len(ctx.file_bytes)
            ctx.log(f"File \"{filename}\": {size:,} bytes. SHA-256 {ctx.file_hash[:16]}...", data=dict(sha256=ctx.file_hash, bytes=size))
            conn.execute("UPDATE runs SET file_hash=? WHERE id=?", (ctx.file_hash, run_id))
            if size == 0:
                ctx.add(Finding("UNREADABLE_FILE", "reject", "receive", "The file is empty", "The file has 0 bytes.",
                                action="Ask the vendor to resend.", vendor_note="The file we received is empty. Please resend the invoice as a PDF."))
                ctx.halt = "the file is empty"
                return StageResult("fail", "Empty file", dict(bytes=size, sha256=ctx.file_hash))
            if b"%PDF-" not in ctx.file_bytes[:1024]:
                ctx.add(Finding("UNREADABLE_FILE", "reject", "receive", "The file is not a PDF",
                                "The file does not start with the PDF signature. Only PDF invoices are accepted.",
                                action="Ask the vendor to resend the invoice as a PDF.",
                                vendor_note="We can only process invoices sent as PDF files. Please resend it as a PDF."))
                ctx.halt = "the file is not a PDF"
                return StageResult("fail", "Not a PDF file", dict(bytes=size, sha256=ctx.file_hash))
            ctx.ok("The file has a PDF signature")
            return StageResult("ok", f"{size:,} bytes, PDF", dict(bytes=size, sha256=ctx.file_hash, filename=filename))

        # ---- 2 read -------------------------------------------------------------------------------------
        def s_read() -> StageResult:
            try:
                doc = read_pdf(path, em.log)
            except Unreadable as e:
                ctx.add(Finding("UNREADABLE_FILE", "reject", "read", "The document cannot be read", str(e) + ".",
                                action="Ask the vendor to resend a clear, complete PDF.",
                                vendor_note="We could not open or read your file. Please resend the invoice as a clear PDF."))
                ctx.halt = "the document cannot be read"
                return StageResult("fail", "Cannot read the document", dict(error=str(e)))
            ctx.doc = doc
            label = {"text": "text layer", "ocr": "OCR (scanned image)", "mixed": "text layer and OCR"}[doc.method]
            lines = [dict(text=l.text, conf=round(l.conf, 3), page=l.page, method=l.method) for l in doc.lines[:140]]
            status = "warn" if doc.method != "text" and doc.avg_conf < 0.8 else "ok"
            return StageResult(status, f"{len(doc.pages)} page(s) read by {label}; {len(doc.lines)} lines; confidence {doc.avg_conf:.0%}",
                               dict(method=doc.method, pages=doc.pages, line_count=len(doc.lines), avg_confidence=doc.avg_conf, lines=lines))

        # ---- 3 extract ---------------------------------------------------------------------------------------
        def s_extract() -> StageResult:
            ctx.ex = extract(ctx.doc.lines, em.log)
            ai = llm_assist.maybe_assist(ctx)
            ctx.log(ai.get("note") or f"AI assist: {ai['status']}.", data=dict(ai=ai))
            ex = ctx.ex
            for k in ("vendor_name", "invoice_number", "invoice_date", "due_date", "total", "po_reference"):
                f = ex.fields.get(k)
                if f:
                    v = f.value.isoformat() if hasattr(f.value, "isoformat") else f.value
                    ctx.log(f"{k}: {v} (confidence {f.conf:.0%}, {f.source}) from \"{f.evidence[:70]}\"", data=dict(field=k))
                else:
                    ctx.log(f"{k}: not found", level="warn", data=dict(field=k))
            d = ex.to_dict()
            d["ai_assist"] = ai
            n_fields = len(ex.fields)
            return StageResult("ok" if ex.fields else "warn", f"{n_fields} fields and {len(ex.items)} item row(s) extracted", d)

        # ---- stages that already exist as functions --------------------------------------------------------------
        stage("receive", "Receive file", s_receive)
        stage("read", "Read document", s_read)
        stage("extract", "Extract fields", s_extract)
        stage("validate", "Validate invoice", lambda: validate(ctx))
        stage("vendor", "Identify vendor", lambda: _with_dup(ctx, resolve_vendor(ctx)))
        stage("duplicates", "Duplicate check", lambda: _dup(ctx))
        stage("po", "Match purchase order", lambda: match_po(ctx))
        stage("decide", "Decide", lambda: decide(ctx))

        result = ctx.result or dict(decision="NEEDS_REVIEW", headline="Needs review: the process could not finish.", summary="",
                                    reasons=[f.to_dict() for f in ctx.findings], passed_checks=ctx.passed, invoice={}, next_action="A person must review.")
        inv = result.get("invoice", {})
        dur = int((time.perf_counter() - t_run) * 1000 - (pace * len(STAGES)))   # processing time without demo pacing
        dur = max(dur, 1)
        conn.execute(
            """UPDATE runs SET status='done', finished_at=?, decision=?, headline=?, vendor_id=?, vendor_name=?, invoice_number=?,
               invoice_date=?, currency=?, total=?, net=?, po_number=?, duration_ms=?, rule_ids=?, result_json=? WHERE id=?""",
            (now_iso(), result["decision"], result["headline"], inv.get("vendor_id"), inv.get("vendor_name"), inv.get("invoice_number"),
             inv.get("invoice_date"), inv.get("currency"), inv.get("total"), inv.get("net"), inv.get("po_number"), dur,
             json.dumps([r["code"] for r in result.get("reasons", [])]), json.dumps(result, default=str), run_id))
        em.stage = None
        em.emit("run_end", status=result["decision"], msg=result["headline"], data=dict(decision=result["decision"], duration_ms=dur, result=result))
        return result
    except Exception as e:  # last resort: record the failure, never leave a run 'running'
        try:
            conn.execute("UPDATE runs SET status='error', decision='NEEDS_REVIEW', headline=?, finished_at=? WHERE id=?",
                         (f"Needs review: internal error ({type(e).__name__})", now_iso(), run_id))
            conn.execute("INSERT INTO events(run_id,seq,type,stage,status,msg,data,ts) VALUES(?,?,?,?,?,?,?,?)",
                         (run_id, 9999, "run_end", None, "NEEDS_REVIEW", f"Internal error: {e}", json.dumps(dict(decision="NEEDS_REVIEW")), time.time()))
        finally:
            raise
    finally:
        conn.close()


def _with_dup(ctx: Ctx, r: StageResult) -> StageResult:
    return r


def _dup(ctx: Ctx) -> StageResult:
    r = check_duplicates(ctx)
    ctx.dup = r.data
    return r
