"""Icarus Verilog: compile diagnostics from `iverilog`, run results from `vvp`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from fpga_mcp.models import Diagnostic, Severity

# bad.v:9: error: Could not find variable ``z'' in ``bad''
# bad2.v:2: syntax error
_COMPILE = re.compile(
    r"^(?P<file>[^:\s][^:]*):(?P<line>\d+): (?:(?P<kind>error|warning|sorry): )?(?P<message>.+)$"
)
_FINISH = re.compile(r"\$finish called at (?P<time>\d+) \((?P<unit>[0-9]*\s*[a-z]+)\)")
# ERROR: tb.v:6: message        FATAL: tb.v:7: message
_RUNTIME = re.compile(r"^(?P<kind>ERROR|FATAL): (?P<file>[^:]+):(?P<line>\d+): (?P<message>.*)$")
_RUNTIME_TIME = re.compile(r"^\s+Time: (?P<time>\d+)\s+Scope: (?P<scope>\S+)")
_FAIL_WORD = re.compile(r"\b(FAIL(?:ED|URE)?|ASSERT(?:ION)? (?:FAILED|ERROR)|MISMATCH)\b")
_AT_TIME = re.compile(r"\b(?:at\s+)?(?:t|time)\s*=\s*(?P<time>\d+)\b", re.IGNORECASE)


def parse_compile(text: str) -> list[Diagnostic]:
    """Parse `iverilog` output. A bare "syntax error" line is an error."""
    diagnostics: list[Diagnostic] = []
    for raw in text.splitlines():
        match = _COMPILE.match(raw)
        if match is None:
            continue
        message = match["message"].strip()
        kind = match["kind"]
        if kind is None and "error" not in message.lower():
            continue
        severity: Severity = "warning" if kind == "warning" else "error"
        diagnostics.append(
            Diagnostic(
                severity=severity,
                message=message,
                file=PurePosixPath(match["file"]).name,
                line=int(match["line"]),
            )
        )
    return diagnostics


@dataclass
class RunSummary:
    finished: bool = False
    finish_time: int | None = None
    time_unit: str | None = None
    failures: list[str] = field(default_factory=list)
    failure_count: int = 0
    first_failure_time: int | None = None
    fatal: bool = False
    diagnostics: list[Diagnostic] = field(default_factory=list)
    tail: list[str] = field(default_factory=list)


def parse_run(text: str, *, max_failures: int = 20, tail_lines: int = 15) -> RunSummary:
    """Summarise `vvp` output.

    A failure is a `$error` or `$fatal` report, or any testbench line that
    says FAIL, FAILED, MISMATCH or ASSERTION FAILED as a whole word. The time
    of the first failure is taken from the simulator's own "Time:" line when
    there is one, otherwise from a `t=` or `time=` field in the line.
    """
    summary = RunSummary()
    lines = text.splitlines()
    pending_runtime = False
    for raw in lines:
        line = raw.rstrip()
        if pending_runtime:
            pending_runtime = False
            timed = _RUNTIME_TIME.match(line)
            if timed is not None:
                if summary.first_failure_time is None:
                    summary.first_failure_time = int(timed["time"])
                continue
        finish = _FINISH.search(line)
        if finish is not None:
            summary.finished = True
            summary.finish_time = int(finish["time"])
            summary.time_unit = finish["unit"].replace(" ", "")
            continue
        runtime = _RUNTIME.match(line)
        if runtime is not None:
            summary.failure_count += 1
            summary.fatal = summary.fatal or runtime["kind"] == "FATAL"
            if len(summary.failures) < max_failures:
                summary.failures.append(line)
            summary.diagnostics.append(
                Diagnostic(
                    severity="error",
                    message=runtime["message"],
                    file=PurePosixPath(runtime["file"]).name,
                    line=int(runtime["line"]),
                    code="$fatal" if runtime["kind"] == "FATAL" else "$error",
                )
            )
            pending_runtime = True
            continue
        if _FAIL_WORD.search(line):
            summary.failure_count += 1
            if len(summary.failures) < max_failures:
                summary.failures.append(line.strip())
            if summary.first_failure_time is None:
                timed_field = _AT_TIME.search(line)
                if timed_field is not None:
                    summary.first_failure_time = int(timed_field["time"])
    summary.tail = [line.rstrip() for line in lines[-tail_lines:] if line.strip()]
    return summary
