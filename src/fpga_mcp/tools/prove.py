"""`prove`: bounded model checking and induction with SymbiYosys."""

from __future__ import annotations

import shutil
import threading
from pathlib import PurePosixPath

from fpga_mcp.models import ProofResult
from fpga_mcp.parsers import sby, take
from fpga_mcp.tools.common import (
    ToolContext,
    failure,
    invalid,
    require_tools,
    result,
    run_job,
    stopped,
)
from fpga_mcp.validation import ValidationError, check_int, check_module, check_source_files

TOOL = "prove"
MODES = ("bmc", "prove", "cover")
ENGINE = "smtbmc yices"


def build_config(sources: list[str], top: str, mode: str, depth: int) -> str:
    """The SymbiYosys job file. Sources are copied in under their base names."""
    names = [PurePosixPath(source).name for source in sources]
    lines = [
        "[options]",
        f"mode {mode}",
        f"depth {depth}",
        "",
        "[engines]",
        ENGINE,
        "",
        "[script]",
        f"read -formal {' '.join(names)}",
        f"prep -top {top}",
        "",
        "[files]",
        *(f"{name} {source}" for name, source in zip(names, sources, strict=True)),
    ]
    return "\n".join(lines) + "\n"


def prove(
    ctx: ToolContext,
    workspace: str,
    files: list[str],
    top: str,
    depth: int = 20,
    mode: str = "bmc",
    *,
    cancel: threading.Event | None = None,
) -> ProofResult:
    try:
        require_tools(ctx, "sby", "yosys", "yices-smt2")
        sources = check_source_files(files)
        names = [PurePosixPath(source).name for source in sources]
        if len(set(names)) != len(names):
            raise ValidationError("invalid_files", "source files must have distinct base names")
        for source in sources:
            ctx.store.resolve(workspace, source, must_exist=True)
        check_module(top, "top module name")
        check_int(depth, "depth", 1, 500)
        if mode not in MODES:
            raise ValidationError("invalid_argument", f"mode must be one of: {', '.join(MODES)}")
        job = ctx.store.new_job(workspace, TOOL)
        trace_path, trace = ctx.store.build_path(workspace, f"{top}.trace.vcd")
    except ValidationError as exc:
        return invalid(ProofResult, TOOL, exc)

    (job.directory / "job.sby").write_text(
        build_config(sources, top, mode, depth), encoding="utf-8"
    )
    work = f"{job.relative_dir}/work"
    outcome = run_job(
        ctx, job, ["sby", "-f", "-d", work, f"{job.relative_dir}/job.sby"], cancel=cancel
    )
    identity = {"mode": mode, "depth": depth}
    halted = stopped(ProofResult, TOOL, job, outcome)
    if halted is not None:
        return halted.model_copy(update=identity)

    log = job.log_path.read_text(encoding="utf-8", errors="replace")
    summary = sby.parse_log(log)
    shown, _ = take(summary.diagnostics, ctx.settings.max_diagnostics)
    if summary.status == "error":
        message = shown[0].message if shown else "SymbiYosys reported an error; read the log"
        return failure(
            ProofResult,
            TOOL,
            "proof_error",
            message,
            job,
            outcome,
            status="error",
            engine=summary.engine,
            diagnostics=shown,
            **identity,
        )

    trace_field: str | None = None
    produced = job.directory / "work" / "engine_0" / "trace.vcd"
    if summary.status == "fail" and produced.is_file():
        # Copy the counter-example where `summarize_waveform` is allowed to read.
        shutil.copyfile(produced, trace_path)
        trace_field = trace
    return result(
        ProofResult,
        TOOL,
        job,
        outcome,
        status=summary.status,
        engine=summary.engine,
        failed_assertion=summary.failed_assertion,
        failed_at=summary.failed_at,
        failed_step=summary.failed_step,
        trace=trace_field,
        diagnostics=shown,
        **identity,
    )
