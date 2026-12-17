"""SymbiYosys: the verdict, the failed assertion and the trace from the log."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from fpga_mcp.models import Diagnostic

# SBY  2:53:14 [t] DONE (FAIL, rc=2)
_DONE = re.compile(r"\] DONE \((?P<status>[A-Z_]+), rc=(?P<rc>\d+)\)")
# SBY ... summary: engine_0 (smtbmc yices) returned FAIL
_ENGINE = re.compile(r"summary: engine_\d+ \((?P<engine>[^)]+)\) returned (?P<status>[A-Za-z_]+)")
# SBY ... summary: counterexample trace: t/engine_0/trace.vcd
_TRACE = re.compile(r"summary: counterexample trace: (?P<path>\S+)")
# SBY ... summary:   failed assertion top._witness_.check at file.sv:8.33-8.55 step 11
_ASSERTION = re.compile(
    r"summary:\s+failed assertion (?P<name>\S+) at (?P<location>\S+?)"
    r"(?: in step| step) (?P<step>\d+)"
)
_ERROR = re.compile(r"\] (?:ERROR|Error): (?P<message>.+)$")


@dataclass
class ProofSummary:
    status: Literal["pass", "fail", "unknown", "error"] = "error"
    engine: str | None = None
    failed_assertion: str | None = None
    failed_at: str | None = None
    failed_step: int | None = None
    trace: str | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)


_STATUS: dict[str, Literal["pass", "fail", "unknown", "error"]] = {
    "PASS": "pass",
    "FAIL": "fail",
    "UNKNOWN": "unknown",
    "TIMEOUT": "unknown",
    "ERROR": "error",
}


def parse_log(text: str) -> ProofSummary:
    summary = ProofSummary()
    for raw in text.splitlines():
        line = raw.rstrip()
        done = _DONE.search(line)
        if done is not None:
            summary.status = _STATUS.get(done["status"], "error")
            continue
        engine = _ENGINE.search(line)
        if engine is not None:
            summary.engine = engine["engine"]
            continue
        trace = _TRACE.search(line)
        if trace is not None:
            summary.trace = trace["path"]
            continue
        assertion = _ASSERTION.search(line)
        if assertion is not None and summary.failed_assertion is None:
            summary.failed_assertion = assertion["name"]
            summary.failed_at = assertion["location"]
            summary.failed_step = int(assertion["step"])
            continue
        error = _ERROR.search(line)
        if error is not None:
            summary.diagnostics.append(Diagnostic(severity="error", message=error["message"]))
    return summary
