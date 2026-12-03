"""Shared data types for the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

SEVERITY_ORDER = {"info": 0, "review": 1, "reject": 2}


@dataclass
class Finding:
    code: str                 # stable rule name, e.g. PO_OVER_BALANCE
    severity: str             # info | review | reject
    stage: str
    title: str                # short, plain
    detail: str               # one or two plain sentences with the numbers
    action: str = ""          # what the AP clerk should do
    vendor_note: str = ""     # line for the vendor message (empty = nothing for the vendor)
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(code=self.code, severity=self.severity, stage=self.stage, title=self.title,
                    detail=self.detail, action=self.action, vendor_note=self.vendor_note, evidence=self.evidence)


@dataclass
class StageResult:
    status: str = "ok"                        # ok | warn | fail | skipped
    summary: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class Ctx:
    """Everything the stages share during one run."""
    conn: Any
    run_id: int
    path: str
    filename: str
    log: Callable[..., None]
    file_bytes: bytes = b""
    file_hash: str = ""
    doc: Any = None
    ex: Any = None
    derived: dict = field(default_factory=dict)
    vendor: dict | None = None
    vendor_match: dict = field(default_factory=dict)
    dup: dict = field(default_factory=dict)
    po_match: dict = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)
    halt: str = ""                            # set when no later stage can do useful work

    def add(self, f: Finding) -> Finding:
        self.findings.append(f)
        self.log(f"Finding [{f.severity.upper()}] {f.title}: {f.detail}", level={"info": "info", "review": "warn", "reject": "error"}[f.severity],
                 data=dict(code=f.code))
        return f

    def ok(self, text: str) -> None:
        self.passed.append(text)
        self.log(f"Check passed: {text}", level="ok")
