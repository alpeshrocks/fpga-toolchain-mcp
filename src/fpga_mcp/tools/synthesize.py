"""`synthesize`: Yosys for iCE40 or ECP5, with counts read from `stat -json`."""

from __future__ import annotations

import json
import threading

from fpga_mcp.models import SynthesisResult
from fpga_mcp.parsers import count_severity, take, yosys
from fpga_mcp.tools.common import (
    ToolContext,
    failure,
    invalid,
    require_tools,
    result,
    run_job,
    stopped,
)
from fpga_mcp.validation import ValidationError, check_module, check_source_files, check_target

TOOL = "synthesize"


def build_script(sources: list[str], top: str, target: str, netlist: str, stat: str) -> str:
    """The Yosys script for one synthesis run.

    Every interpolated value has passed validation that excludes whitespace,
    quotes and semicolons, so none can end a command and start another.
    """
    lines = [f"read_verilog -sv {source}" for source in sources]
    lines.append(f"synth_{target} -top {top} -json {netlist}")
    lines.append(f"tee -q -o {stat} stat -json")
    return "\n".join(lines) + "\n"


def synthesize(
    ctx: ToolContext,
    workspace: str,
    files: list[str],
    top: str,
    target: str = "ice40",
    max_diagnostics: int | None = None,
    *,
    cancel: threading.Event | None = None,
) -> SynthesisResult:
    try:
        require_tools(ctx, "yosys")
        limit = ctx.max_diagnostics(max_diagnostics)
        sources = check_source_files(files)
        for source in sources:
            ctx.store.resolve(workspace, source, must_exist=True)
        check_module(top, "top module name")
        check_target(target)
        job = ctx.store.new_job(workspace, TOOL)
        _, netlist = ctx.store.build_path(workspace, f"{top}.{target}.json")
    except ValidationError as exc:
        return invalid(SynthesisResult, TOOL, exc)

    stat_path = job.directory / "stat.json"
    script = build_script(sources, top, target, netlist, f"{job.relative_dir}/stat.json")
    (job.directory / "synth.ys").write_text(script, encoding="utf-8")

    outcome = run_job(ctx, job, ["yosys", "-s", f"{job.relative_dir}/synth.ys"], cancel=cancel)
    halted = stopped(SynthesisResult, TOOL, job, outcome)
    if halted is not None:
        return halted

    log = job.log_path.read_text(encoding="utf-8", errors="replace")
    diagnostics = yosys.parse_log(log)
    shown, truncated = take(diagnostics, limit)
    warnings = count_severity(diagnostics, "warning")
    if outcome.exit_code != 0 or not stat_path.is_file():
        errors = [d.message for d in diagnostics if d.severity == "error"]
        message = errors[0] if errors else "yosys failed; read the log"
        return failure(
            SynthesisResult,
            TOOL,
            "synthesis_failed",
            message,
            job,
            outcome,
            target=target,
            top=top,
            warnings=warnings,
            diagnostics=shown,
            truncated=truncated,
        )
    try:
        resources = yosys.parse_stat(json.loads(stat_path.read_text(encoding="utf-8")), target, top)
    except (ValueError, KeyError, TypeError) as exc:
        message = f"could not read the yosys statistics: {exc}"
        return failure(SynthesisResult, TOOL, "parse_failed", message, job, outcome)
    return result(
        SynthesisResult,
        TOOL,
        job,
        outcome,
        target=target,
        top=top,
        luts=resources.luts,
        flip_flops=resources.flip_flops,
        carries=resources.carries,
        brams=resources.brams,
        dsps=resources.dsps,
        distributed_rams=resources.distributed_rams,
        cells=resources.cells,
        wires=resources.wires,
        wire_bits=resources.wire_bits,
        cell_breakdown=resources.cell_breakdown,
        netlist=netlist,
        warnings=warnings,
        diagnostics=shown,
        truncated=truncated,
    )
