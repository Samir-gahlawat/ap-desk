"""Command line: process PDFs and print the full trace.

    python -m engine.cli samples/01-happy-path-acme.pdf
    python -m engine.cli --reset samples/*.pdf        # clean history first, then run in order
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys

from . import config, db
from .pipeline import create_run, run_pipeline

COL = {"ok": "\033[32m", "warn": "\033[33m", "error": "\033[31m", "info": "", "fail": "\033[31m", "skipped": "\033[90m"}
END = "\033[0m"


def printer(row: dict) -> None:
    t = row["type"]
    if t == "stage_start":
        print(f"\n\033[1m> {row['msg']}{END}")
    elif t == "log":
        lvl = row["data"].get("level", "info")
        print(f"    {COL.get(lvl, '')}{row['msg']}{END}")
    elif t == "stage_end":
        print(f"  {COL.get(row['status'], '')}[{row['status'].upper()}] {row['msg']}{END}  ({row['data'].get('duration_ms', 0)} ms)")
    elif t == "run_end":
        c = {"APPROVED": "\033[32m", "NEEDS_REVIEW": "\033[33m", "REJECTED": "\033[31m"}.get(row["status"], "")
        print(f"\n{c}\033[1m=== {row['status']} ==={END}\n{row['msg']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Process invoice PDFs with the AP Desk pipeline")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--reset", action="store_true", help="clear run history first")
    args = ap.parse_args()
    db.init_db()
    conn = db.connect()
    if args.reset:
        db.reset_runs(conn)
    for f in args.files:
        dst = os.path.join(config.UPLOAD_DIR, f"cli-{os.path.basename(f)}")
        shutil.copyfile(f, dst)
        run_id = create_run(conn, os.path.basename(f), dst, "cli", 0)
        print(f"\n{'#' * 78}\n# run #{run_id}: {f}\n{'#' * 78}")
        run_pipeline(run_id, sink=printer)


if __name__ == "__main__":
    main()
