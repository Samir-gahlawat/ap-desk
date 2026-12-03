#!/usr/bin/env python3
"""AP Desk web server.

    python app.py                 # http://localhost:8000
    gunicorn -k gthread --threads 8 -w 1 -b 0.0.0.0:$PORT app:app     # production (ONE worker)

API
    POST /api/runs                 multipart file=<pdf> [pace=0|1]    start a run from an uploaded PDF
    POST /api/runs/sample          {"file": "...pdf", "pace": 1}      start a run from a bundled sample
    GET  /api/runs                 list of runs (dashboard)
    GET  /api/runs/<id>            one run with its result and full event trace
    GET  /api/runs/<id>/stream     Server-Sent Events: stages as they execute
    GET  /api/runs/<id>/file       the PDF of the run
    POST /api/runs/<id>/resolve    {"action": "approve|reject", "note": "...", "po_number": "..."}
    GET  /api/stats  /api/pos  /api/vendors  /api/rules  /api/samples  /api/config  /api/health
    POST /api/reset                clear run history (master data stays)
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from collections import Counter

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

from engine import config, db
from engine.pipeline import create_run, now_iso, run_pipeline
from engine.rulebook import RULES

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_BYTES

db.init_db()
_c = db.connect()
try:
    db.fail_stale_runs(_c)
finally:
    _c.close()

RUN_LOCK = threading.Lock()      # one invoice at a time: duplicate and PO-balance checks must see a stable history


# ---------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------
def _start(run_id: int) -> None:
    def work():
        with RUN_LOCK:
            c = db.connect()
            try:
                c.execute("UPDATE runs SET status='running' WHERE id=? AND status='queued'", (run_id,))
            finally:
                c.close()
            try:
                run_pipeline(run_id)
            except Exception:
                app.logger.exception("run %s crashed", run_id)

    threading.Thread(target=work, daemon=True, name=f"run-{run_id}").start()


def _pace(v) -> int:
    return config.PACE_MS_DEFAULT if str(v) in ("1", "true", "True", "on") else 0


def _event(r) -> dict:
    return dict(seq=r["seq"], type=r["type"], stage=r["stage"], status=r["status"], msg=r["msg"],
                data=json.loads(r["data"] or "{}"), ts=r["ts"])


def _run_summary(r) -> dict:
    return dict(id=r["id"], created_at=r["created_at"], finished_at=r["finished_at"], filename=r["filename"],
                status=r["status"], decision=r["decision"], effective_decision=db.effective_decision(r) if r["decision"] else None,
                resolution=r["resolution"], headline=r["headline"], vendor_name=r["vendor_name"], vendor_id=r["vendor_id"],
                invoice_number=r["invoice_number"], invoice_date=r["invoice_date"], currency=r["currency"], total=r["total"],
                net=r["net"], po_number=r["po_number"], duration_ms=r["duration_ms"], source=r["source"],
                rule_ids=json.loads(r["rule_ids"]) if r["rule_ids"] else [])


# ---------------------------------------------------------------------------------
# pages and files
# ---------------------------------------------------------------------------------
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/health")
def health():
    return jsonify(ok=True, time=now_iso())


@app.get("/api/config")
def get_config():
    import shutil as sh
    return jsonify(
        buyer=config.BUYER_NAME, tolerance_pct=config.TOLERANCE_PCT, tolerance_abs=config.TOLERANCE_ABS,
        line_price_tol_pct=config.LINE_PRICE_TOL_PCT, tax_rate_tol_points=config.TAX_RATE_TOL_POINTS,
        dup_reject_score=config.DUP_REJECT_SCORE, dup_review_score=config.DUP_REVIEW_SCORE,
        implied_po_min_score=config.IMPLIED_PO_MIN_SCORE, implied_po_min_margin=config.IMPLIED_PO_MIN_MARGIN,
        low_confidence=config.LOW_CONFIDENCE, pace_ms_default=config.PACE_MS_DEFAULT,
        ai_assist=config.AI_ENABLED, ocr_available=bool(sh.which("tesseract")), as_of=config.as_of().isoformat())


@app.get("/api/samples")
def samples():
    p = os.path.join(config.SAMPLES_DIR, "manifest.json")
    if not os.path.exists(p):
        return jsonify([])
    with open(p) as f:
        items = json.load(f)
    return jsonify([m for m in items if os.path.exists(os.path.join(config.SAMPLES_DIR, m["file"]))])


@app.get("/api/samples/<path:name>")
def sample_file(name):
    if "/" in name or ".." in name or not name.endswith(".pdf"):
        abort(404)
    return send_from_directory(config.SAMPLES_DIR, name, mimetype="application/pdf")


# ---------------------------------------------------------------------------------
# runs
# ---------------------------------------------------------------------------------
@app.post("/api/runs")
def post_run():
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify(error="Send the invoice as multipart form field 'file'."), 400
    data = f.read()
    if not data:
        return jsonify(error="The file is empty."), 400
    stored = os.path.join(config.UPLOAD_DIR, f"{int(time.time())}-{uuid.uuid4().hex[:8]}.pdf")
    with open(stored, "wb") as out:
        out.write(data)
    conn = db.connect()
    try:
        run_id = create_run(conn, os.path.basename(f.filename)[:120], stored, "upload", _pace(request.form.get("pace", "1")))
        conn.execute("UPDATE runs SET status='queued' WHERE id=?", (run_id,))
    finally:
        conn.close()
    _start(run_id)
    return jsonify(run_id=run_id), 202


@app.post("/api/runs/sample")
def post_sample():
    body = request.get_json(silent=True) or {}
    name = body.get("file", "")
    if "/" in name or ".." in name or not name.endswith(".pdf"):
        return jsonify(error="Unknown sample."), 400
    src = os.path.join(config.SAMPLES_DIR, name)
    if not os.path.exists(src):
        return jsonify(error="Unknown sample."), 404
    stored = os.path.join(config.UPLOAD_DIR, f"{int(time.time())}-{uuid.uuid4().hex[:8]}.pdf")
    shutil.copyfile(src, stored)
    conn = db.connect()
    try:
        run_id = create_run(conn, name, stored, "sample", _pace(body.get("pace", 1)))
        conn.execute("UPDATE runs SET status='queued' WHERE id=?", (run_id,))
    finally:
        conn.close()
    _start(run_id)
    return jsonify(run_id=run_id), 202


@app.get("/api/runs")
def list_runs():
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 500").fetchall()
        return jsonify([_run_summary(r) for r in rows])
    finally:
        conn.close()


@app.get("/api/runs/<int:run_id>")
def get_run(run_id):
    conn = db.connect()
    try:
        r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            abort(404)
        events = [_event(e) for e in conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))]
        for e in events:
            if e["type"] == "run_end":
                e["data"].pop("result", None)      # the result is returned once, in "result"
        out = _run_summary(r)
        out.update(result=json.loads(r["result_json"]) if r["result_json"] else None, events=events,
                   resolution_note=r["resolution_note"], resolved_at=r["resolved_at"], pace_ms=r["pace_ms"])
        return jsonify(out)
    finally:
        conn.close()


@app.get("/api/runs/<int:run_id>/stream")
def stream(run_id):
    state = {"last": int(request.args.get("after", 0) or 0)}

    def gen():
        conn = db.connect()
        idle = 0
        try:
            if not conn.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
                yield "event: error\ndata: {\"error\": \"not found\"}\n\n"
                return
            while True:
                rows = conn.execute("SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, state["last"])).fetchall()
                for r in rows:
                    state["last"] = r["seq"]
                    yield f"id: {r['seq']}\nevent: {r['type']}\ndata: {json.dumps(_event(r), default=str)}\n\n"
                    if r["type"] == "run_end":
                        yield "event: close\ndata: {}\n\n"
                        return
                if not rows:
                    st = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
                    if st and st["status"] in ("done", "error"):
                        yield "event: close\ndata: {}\n\n"
                        return
                    idle += 1
                    if idle % 80 == 0:
                        yield ": keepalive\n\n"
                time.sleep(0.08)
        finally:
            conn.close()

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


@app.get("/api/runs/<int:run_id>/file")
def run_file(run_id):
    conn = db.connect()
    try:
        r = conn.execute("SELECT stored_path, filename FROM runs WHERE id=?", (run_id,)).fetchone()
    finally:
        conn.close()
    if not r or not r["stored_path"] or not os.path.exists(r["stored_path"]):
        abort(404)
    resp = send_file(r["stored_path"], mimetype="application/pdf", download_name=r["filename"], as_attachment=False)
    return resp


@app.post("/api/runs/<int:run_id>/resolve")
def resolve(run_id):
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    note = (body.get("note") or "").strip()[:500]
    if action not in ("approve", "reject"):
        return jsonify(error="action must be approve or reject"), 400
    conn = db.connect()
    try:
        r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            abort(404)
        if r["status"] != "done" or r["decision"] != "NEEDS_REVIEW" or r["resolution"]:
            return jsonify(error="Only a finished run that needs review, and has no resolution yet, can be resolved."), 409
        po = r["po_number"]
        if action == "approve":
            chosen = body.get("po_number")
            if chosen:
                if not db.load_po(conn, chosen):
                    return jsonify(error=f"PO {chosen} does not exist."), 400
                po = chosen
            if not po:
                return jsonify(error="Choose the PO this invoice belongs to before approving."), 400
            if r["net"] is None:
                return jsonify(error="The net amount is unknown, so this invoice cannot be approved here."), 400
            conn.execute("UPDATE runs SET po_number=? WHERE id=?", (po, run_id))
        conn.execute("UPDATE runs SET resolution=?, resolution_note=?, resolved_at=? WHERE id=?",
                     ("approved" if action == "approve" else "rejected", note, now_iso(), run_id))
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run_id=? AND seq<9999", (run_id,)).fetchone()[0]
        conn.execute("INSERT INTO events(run_id,seq,type,stage,status,msg,data,ts) VALUES(?,?,?,?,?,?,?,?)",
                     (run_id, seq, "resolved", None, action, f"A person {action}d this invoice." + (f" Note: {note}" if note else ""),
                      json.dumps(dict(action=action, note=note, po_number=po)), time.time()))
        r = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return jsonify(_run_summary(r))
    finally:
        conn.close()


# ---------------------------------------------------------------------------------
# dashboard data
# ---------------------------------------------------------------------------------
@app.get("/api/stats")
def stats():
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM runs WHERE status IN ('done','error')").fetchall()
        by = Counter()
        amount = Counter()
        engine_approved = 0
        durs = []
        rules = Counter()
        for r in rows:
            eff = db.effective_decision(r)
            by[eff] += 1
            amount[eff] += r["total"] or 0
            if r["decision"] == "APPROVED":
                engine_approved += 1
            if r["duration_ms"]:
                durs.append(r["duration_ms"])
            if r["result_json"]:
                for x in json.loads(r["result_json"]).get("reasons", []):
                    if x["severity"] != "info":
                        rules[x["code"]] += 1
        n = len(rows)
        running = conn.execute("SELECT COUNT(*) FROM runs WHERE status IN ('running','queued')").fetchone()[0]
        waiting = sum(1 for r in rows if r["decision"] == "NEEDS_REVIEW" and not r["resolution"])
        return jsonify(
            total=n, running=running, awaiting_review=waiting,
            by_decision={k: by.get(k, 0) for k in ("APPROVED", "NEEDS_REVIEW", "REJECTED")},
            amount_by_decision={k: round(amount.get(k, 0), 2) for k in ("APPROVED", "NEEDS_REVIEW", "REJECTED")},
            straight_through_rate=round(engine_approved / n, 3) if n else None,
            avg_duration_ms=int(sum(durs) / len(durs)) if durs else None,
            top_rules=[dict(code=k, count=v) for k, v in rules.most_common(8)])
    finally:
        conn.close()


@app.get("/api/pos")
def pos():
    conn = db.connect()
    try:
        out = []
        for po in db.load_all_pos(conn):
            consumed = db.po_consumed(conn, po["po_number"])
            invs = [dict(run=r["id"], invoice_number=r["invoice_number"], net=r["net"])
                    for r in conn.execute("SELECT * FROM runs WHERE po_number=? AND status='done' ORDER BY id", (po["po_number"],))
                    if db.effective_decision(r) == "APPROVED"]
            out.append(dict(po_number=po["po_number"], vendor_id=po["vendor_id"], description=po["description"],
                            currency=po["currency"], tax_rate=po["tax_rate"], issue_date=po["issue_date"], status=po["status"],
                            net_amount=po["net_amount"], billed=consumed, remaining=round(po["net_amount"] - consumed, 2),
                            lines=po["lines"], invoices=invs))
        return jsonify(out)
    finally:
        conn.close()


@app.get("/api/vendors")
def vendors():
    conn = db.connect()
    try:
        return jsonify(db.load_vendors(conn))
    finally:
        conn.close()


@app.get("/api/rules")
def rules():
    return jsonify([dict(stage=s, code=c, severity=v, text=t) for s, c, v, t in RULES])


@app.post("/api/reset")
def reset():
    if os.environ.get("AP_ALLOW_RESET", "1") != "1":
        return jsonify(error="Reset is disabled on this server."), 403
    with RUN_LOCK:
        conn = db.connect()
        try:
            db.reset_runs(conn)
            db.seed_master(conn)
        finally:
            conn.close()
    return jsonify(ok=True)


@app.errorhandler(413)
def too_big(_):
    return jsonify(error=f"The file is larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB."), 413


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"AP Desk running on http://localhost:{port}")
    app.run(host=os.environ.get("HOST", "0.0.0.0"), port=port, threaded=True, debug=False)
