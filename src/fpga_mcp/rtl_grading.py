"""Grade one RTL submission against a hidden testbench.

The grader is deliberately independent of the evaluation harness and of MCP:
it calls the tool functions directly, in a private workspace the agent never
sees, so the testbench cannot leak and a submission cannot leave anything
behind. `fpga_mcp.evals_adapter` wraps it for the harness.

A submission passes when the hidden testbench prints its pass line and, for
optimisation tasks, when synthesis stays within the LUT budget. Timing closure
is measured and reported but does not decide the pass: the specification asks
for it as a separate rate.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fpga_mcp import tools
from fpga_mcp.config import Limits, Settings
from fpga_mcp.context import build_context
from fpga_mcp.tools.common import ToolContext

TESTBENCH_FILE = "hidden_tb.v"
DEFAULT_TESTBENCH_TOP = "hidden_tb"
TIMING_DEVICE = "hx8k"
TIMING_PACKAGE = "ct256"
MAX_SUBMISSION_BYTES = 200_000

# A design under test has no business printing or ending the simulation: a
# module that prints the pass line and calls $finish would otherwise beat any
# testbench. These four are the system functions synthesisable code uses.
ALLOWED_SYSTEM_FUNCTIONS = frozenset({"$signed", "$unsigned", "$clog2", "$bits"})

_COMMENT_OR_STRING = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"", re.DOTALL)
_SYSTEM_NAME = re.compile(r"\$[A-Za-z_][A-Za-z0-9_$]*")
_GRADER_LIMITS = Limits(cpu_seconds=60, wall_seconds=90, memory_mb=2048, output_kb=1024)


@dataclass(frozen=True)
class RtlGrade:
    passed: bool
    score: float
    metrics: dict[str, float] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)


def forbidden_system_tasks(source: str) -> list[str]:
    """System tasks used by the submission that a design under test may not use."""
    code = _COMMENT_OR_STRING.sub(" ", source)
    found = {name for name in _SYSTEM_NAME.findall(code) if name not in ALLOWED_SYSTEM_FUNCTIONS}
    return sorted(found)


def grading_context(root: Path) -> ToolContext:
    return build_context(Settings(root=root, limits=_GRADER_LIMITS))


def _fail(reason: str, **details: Any) -> RtlGrade:
    return RtlGrade(
        passed=False,
        score=0.0,
        metrics={"simulation_passed": 0.0},
        details={"reason": reason, **details},
    )


def grade_source(
    source: str | None, config: Mapping[str, Any], *, ctx: ToolContext | None = None
) -> RtlGrade:
    """Grade the text of one submission.

    `config` is the task's grader configuration: `file`, `top`, `testbench`
    (the text), and optionally `testbench_top`, `max_luts` and
    `timing_mhz`. Passing `ctx` reuses a tool context; otherwise a private
    one is created under a temporary directory and removed afterwards.
    """
    file_name = str(config["file"])
    if source is None:
        return _fail("missing_file", message=f"{file_name} was not found in the working directory")
    if len(source.encode("utf-8", errors="replace")) > MAX_SUBMISSION_BYTES:
        return _fail(
            "too_large", message=f"{file_name} is larger than {MAX_SUBMISSION_BYTES} bytes"
        )
    forbidden = forbidden_system_tasks(source)
    if forbidden:
        return _fail(
            "forbidden_system_task",
            message="the design under test may not use " + ", ".join(forbidden),
        )
    if ctx is not None:
        return _grade(ctx, source, config)
    root = Path(tempfile.mkdtemp(prefix="fpga-grade-"))
    try:
        return _grade(grading_context(root), source, config)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def grade_workdir(
    workdir: Path, config: Mapping[str, Any], *, ctx: ToolContext | None = None
) -> RtlGrade:
    """Grade the file the task names, read from a trial's working directory."""
    target = workdir / str(config["file"])
    source: str | None = None
    # A symbolic link could point the grader at any file the user can read.
    if target.is_file() and not target.is_symlink():
        source = target.read_text(encoding="utf-8", errors="replace")
    return grade_source(source, config, ctx=ctx)


def _grade(ctx: ToolContext, source: str, config: Mapping[str, Any]) -> RtlGrade:
    file_name = str(config["file"])
    top = str(config["top"])
    bench_top = str(config.get("testbench_top", DEFAULT_TESTBENCH_TOP))
    workspace = ctx.store.create("grade")
    written = tools.write_source(ctx, workspace, file_name, source)
    if not written.ok:
        assert written.error is not None
        return _fail("invalid_submission", message=written.error.message)
    bench = tools.write_source(ctx, workspace, TESTBENCH_FILE, str(config["testbench"]))
    assert bench.ok, bench.error

    simulation = tools.simulate(ctx, workspace, [file_name, TESTBENCH_FILE], bench_top)
    pass_line = f"PASS: {top}"
    simulated = simulation.passed and pass_line in simulation.output_tail
    metrics: dict[str, float] = {"simulation_passed": float(simulated)}
    details: dict[str, Any] = {
        "compiled": simulation.compiled,
        "failure_count": simulation.failure_count,
        "failures": simulation.failures[:5],
    }
    if simulation.error is not None:
        details["simulation_error"] = simulation.error.code
    if simulation.limit_hit is not None:
        details["limit_hit"] = simulation.limit_hit
    if not simulated:
        details["reason"] = (
            "compile_error" if not simulation.compiled else "hidden_testbench_failed"
        )
        if simulation.diagnostics:
            first = simulation.diagnostics[0]
            details["first_diagnostic"] = f"{first.file}:{first.line}: {first.message}"
        return RtlGrade(passed=False, score=0.0, metrics=metrics, details=details)

    passed = True
    max_luts = config.get("max_luts")
    timing_mhz = config.get("timing_mhz")
    if max_luts is not None or timing_mhz is not None:
        synthesis = tools.synthesize(ctx, workspace, [file_name], top, "ice40")
        if not synthesis.ok or synthesis.luts is None or synthesis.netlist is None:
            code = synthesis.error.code if synthesis.error else "no_cell_report"
            details.update(reason="synthesis_failed", synthesis_error=code)
            if max_luts is not None:
                metrics["area_met"] = 0.0
            return RtlGrade(passed=False, score=0.5, metrics=metrics, details=details)
        metrics["luts"] = float(synthesis.luts)
        metrics["flip_flops"] = float(synthesis.flip_flops or 0)
        if max_luts is not None:
            area_met = synthesis.luts <= int(max_luts)
            metrics["area_met"] = float(area_met)
            details["max_luts"] = int(max_luts)
            if not area_met:
                passed = False
                details["reason"] = "over_lut_budget"
        if timing_mhz is not None:
            _measure_timing(ctx, workspace, synthesis.netlist, float(timing_mhz), metrics, details)
    return RtlGrade(passed=passed, score=1.0 if passed else 0.5, metrics=metrics, details=details)


def _measure_timing(
    ctx: ToolContext,
    workspace: str,
    netlist: str,
    frequency_mhz: float,
    metrics: dict[str, float],
    details: dict[str, Any],
) -> None:
    """Place and route on a fixed device and record whether timing closed."""
    routed = tools.place_and_route(
        ctx,
        workspace,
        netlist,
        TIMING_DEVICE,
        TIMING_PACKAGE,
        "ice40",
        target_frequency_mhz=frequency_mhz,
    )
    details["timing_target_mhz"] = frequency_mhz
    if routed.error is not None and routed.error.code == "tool_missing":
        details["timing"] = "not measured: nextpnr-ice40 is not installed"
        return
    if routed.error is not None:
        details["timing"] = routed.error.code
        metrics["timing_met"] = 0.0
        return
    if routed.timing_met is None or routed.max_frequency_mhz is None:
        # No register-to-register path, so there is nothing to close.
        details["timing"] = "not measured: no clock was reported"
        return
    metrics["timing_met"] = float(routed.timing_met)
    metrics["fmax_mhz"] = routed.max_frequency_mhz
