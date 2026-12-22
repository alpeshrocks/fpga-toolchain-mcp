"""`parse_report`: structure a stored job log, or text the caller supplies."""

from __future__ import annotations

import re
from typing import Final

from fpga_mcp.models import Diagnostic, ParsedReport, ProofResult, SimulationResult
from fpga_mcp.parsers import count_severity, iverilog, nextpnr, sby, take, verilator, yosys
from fpga_mcp.tools.common import ToolContext, invalid, result
from fpga_mcp.validation import ValidationError

TOOL = "parse_report"
SOURCES: Final = ("verilator", "iverilog", "vvp", "yosys", "nextpnr", "sby")
_MAX_TEXT = 8_000_000


def parse_report(
    ctx: ToolContext,
    source_tool: str,
    workspace: str | None = None,
    job: str | None = None,
    text: str | None = None,
    max_diagnostics: int | None = None,
) -> ParsedReport:
    try:
        limit = ctx.max_diagnostics(max_diagnostics)
        if source_tool not in SOURCES:
            raise ValidationError(
                "invalid_argument", f"source_tool must be one of: {', '.join(SOURCES)}"
            )
        if text is not None and (workspace is not None or job is not None):
            raise ValidationError(
                "invalid_argument", "give either text, or workspace and job, not both"
            )
        if text is None:
            if workspace is None or job is None:
                raise ValidationError(
                    "invalid_argument", "give either text, or both workspace and job"
                )
            text = ctx.store.read_log(workspace, job)
        if not isinstance(text, str) or len(text) > _MAX_TEXT:
            raise ValidationError(
                "invalid_argument", f"text must be at most {_MAX_TEXT} characters"
            )
    except ValidationError as exc:
        return invalid(ParsedReport, TOOL, exc)

    diagnostics: list[Diagnostic] = []
    extra: dict[str, object] = {}
    if source_tool == "verilator":
        diagnostics = verilator.parse_text(text)
    elif source_tool == "iverilog":
        diagnostics = iverilog.parse_compile(text)
    elif source_tool == "vvp":
        run = iverilog.parse_run(text)
        diagnostics = run.diagnostics
        extra["simulation"] = SimulationResult(
            ok=True,
            tool="simulate",
            compiled=True,
            passed=run.finished and run.failure_count == 0,
            finished=run.finished,
            finish_time=run.finish_time,
            time_unit=run.time_unit,
            failures=run.failures,
            failure_count=run.failure_count,
            first_failure_time=run.first_failure_time,
            output_tail=run.tail,
        )
    elif source_tool == "yosys":
        diagnostics = yosys.parse_log(text)
        extra["cell_breakdown"] = _cells_from_log(text)
    elif source_tool == "nextpnr":
        report, diagnostics = nextpnr.parse_log(text)
        extra["clocks"] = report.clocks
        extra["utilisation"] = report.utilisation
    else:
        proof = sby.parse_log(text)
        diagnostics = proof.diagnostics
        extra["proof"] = ProofResult(
            ok=True,
            tool="prove",
            status=proof.status,
            engine=proof.engine,
            failed_assertion=proof.failed_assertion,
            failed_at=proof.failed_at,
            failed_step=proof.failed_step,
            trace=proof.trace,
        )

    shown, truncated = take(diagnostics, limit)
    return result(
        ParsedReport,
        TOOL,
        source_tool=source_tool,
        source_bytes=len(text.encode("utf-8")),
        errors=count_severity(diagnostics, "error"),
        warnings=count_severity(diagnostics, "warning"),
        diagnostics=shown,
        truncated=truncated,
        job_id=job,
        **extra,
    )


_CELL = r"(?P<cell>[A-Z$\\][A-Za-z0-9_$\\]*)"
# Current Yosys prints "   12   SB_LUT4"; releases before the statistics table was
# redesigned (0.33, as packaged by Ubuntu 24.04, is one) print "  SB_LUT4      12".
_CELL_ROWS = (
    re.compile(rf"^\s+(?P<count>\d+)\s+{_CELL}$"),
    re.compile(rf"^\s+{_CELL}\s+(?P<count>\d+)$"),
)


def _cells_from_log(text: str) -> dict[str, int]:
    """Read the last cell-count table of a Yosys log.

    Yosys prints a statistics table after several passes; the last one
    describes the final netlist. A cell row pairs a count with a cell type in
    capitals, in either order; the surrounding rows ("21 wires", "Number of
    wires: 21") do not have that shape. The table's heading and column order
    differ between Yosys versions, so the rows themselves are what is matched.
    """
    last_table: dict[str, int] = {}
    table: dict[str, int] = {}
    for line in text.splitlines():
        row = next((m for m in (p.match(line) for p in _CELL_ROWS) if m is not None), None)
        if row is not None:
            table[row["cell"].lstrip("$\\")] = int(row["count"])
        elif table:
            last_table, table = table, {}
    if table:
        last_table = table
    return dict(sorted(last_table.items()))
