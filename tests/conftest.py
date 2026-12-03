"""Test setup. Settings must be in the environment before any engine module is imported."""
import os, sys, tempfile, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_tmp = Path(tempfile.mkdtemp(prefix="apdesk_test_"))
os.environ.update(AP_DB_PATH=str(_tmp / "t.sqlite3"), AP_UPLOAD_DIR=str(_tmp / "up"), AP_AS_OF="2026-12-03")
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from engine import db  # noqa: E402
from engine.pipeline import create_run, run_pipeline  # noqa: E402

UP = _tmp / "up"
UP.mkdir(parents=True, exist_ok=True)


def process(name: str, src: Path | None = None) -> dict:
    """Run one sample (or any PDF) through the real pipeline and return the result dict."""
    src = src or ROOT / "samples" / f"{name}.pdf"
    dst = UP / f"{name}-{len(list(UP.iterdir()))}.pdf"
    shutil.copy(src, dst)
    conn = db.connect()
    try:
        rid = create_run(conn, name + ".pdf", str(dst), "test", 0)
    finally:
        conn.close()
    res = run_pipeline(rid)
    res["_run_id"] = rid
    return res


def codes(res) -> set:
    return {r["code"] for r in res["reasons"]}


@pytest.fixture()
def fresh():
    """Empty run history and PO balances back to the start."""
    db.init_db()
    conn = db.connect()
    db.reset_runs(conn)
    conn.close()
    yield
