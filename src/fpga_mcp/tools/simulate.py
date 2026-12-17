"""`simulate`: compile with Icarus Verilog and run the testbench with vvp."""

from __future__ import annotations

import threading
import time

from fpga_mcp.models import SimulationResult
from fpga_mcp.parsers import iverilog, take
from fpga_mcp.tools.common import (
    ToolContext,
    combined_duration,
    failure,
    invalid,
    require_tools,
    result,
    run_job,
    stopped,
)
from fpga_mcp.validation import (
    ValidationError,
    check_module,
    check_plusargs,
    check_source_files,
)

TOOL = "simulate"


def simulate(
    ctx: ToolContext,
    workspace: str,
    files: list[str],
    top: str,
    plusargs: list[str] | None = None,
    max_diagnostics: int | None = None,
    *,
    cancel: threading.Event | None = None,
) -> SimulationResult:
    try:
        require_tools(ctx, "iverilog", "vvp")
        limit = ctx.max_diagnostics(max_diagnostics)
        sources = check_source_files(files)
        for source in sources:
            ctx.store.resolve(workspace, source, must_exist=True)
        check_module(top, "testbench module name")
        extra = check_plusargs(plusargs)
        job = ctx.store.new_job(workspace, TOOL)
    except ValidationError as exc:
        return invalid(SimulationResult, TOOL, exc)

    started = time.time()
    image = f"{job.relative_dir}/sim.vvp"
    compile_argv = ["iverilog", "-g2012", "-Wall", "-Wno-timescale", "-s", top, "-o", image]
    compiled = run_job(ctx, job, [*compile_argv, *sources], cancel=cancel)
    halted = stopped(SimulationResult, TOOL, job, compiled)
    if halted is not None:
        return halted

    log = job.log_path.read_text(encoding="utf-8", errors="replace")
    diagnostics = iverilog.parse_compile(log)
    if compiled.exit_code != 0:
        shown, _ = take(diagnostics, limit)
        return result(
            SimulationResult,
            TOOL,
            job,
            compiled,
            compiled=False,
            passed=False,
            diagnostics=shown,
            output_tail=[line for line in log.splitlines()[-10:] if line.strip()],
        )

    compile_size = job.log_path.stat().st_size
    # -n: a $stop ends the run instead of opening an interactive prompt.
    run = run_job(ctx, job, ["vvp", "-n", image, *(f"+{arg}" for arg in extra)], cancel=cancel)
    with job.log_path.open("r", encoding="utf-8", errors="replace") as handle:
        handle.seek(compile_size)
        run_log = handle.read()
    summary = iverilog.parse_run(run_log)
    duration = combined_duration(compiled, run)
    vcd_files = _fresh_vcds(ctx, workspace, started)
    shown, _ = take([*diagnostics, *summary.diagnostics], limit)
    common = {
        "compiled": True,
        "finished": summary.finished,
        "finish_time": summary.finish_time,
        "time_unit": summary.time_unit,
        "failures": summary.failures,
        "failure_count": summary.failure_count,
        "first_failure_time": summary.first_failure_time,
        "diagnostics": shown,
        "vcd_files": vcd_files,
        "output_tail": summary.tail,
        "duration_s": duration,
    }
    halted = stopped(SimulationResult, TOOL, job, run)
    if halted is not None:
        return halted.model_copy(update={**common, "passed": False})
    if not summary.finished and run.exit_code == 0 and summary.failure_count == 0:
        message = "the simulation ran out of events without reaching $finish"
        return failure(SimulationResult, TOOL, "no_finish", message, job, run, **common)
    passed = run.exit_code == 0 and summary.finished and summary.failure_count == 0
    return result(SimulationResult, TOOL, job, run, passed=passed, **common)


def _fresh_vcds(ctx: ToolContext, workspace: str, since: float) -> list[str]:
    """Waveform dumps written by this run, as workspace paths."""
    base = ctx.store.directory(workspace)
    entries, _ = ctx.store.list_files(workspace)
    fresh: list[str] = []
    for path, _size in entries:
        if path.endswith(".vcd") and (base / path).stat().st_mtime >= since - 1.0:
            fresh.append(path)
    return fresh
