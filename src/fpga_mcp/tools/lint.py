"""`lint`: Verilator in lint-only mode."""

from __future__ import annotations

import json
import threading

from fpga_mcp.models import Diagnostic, LintResult
from fpga_mcp.parsers import count_severity, take, verilator
from fpga_mcp.tools.common import (
    ToolContext,
    failure,
    invalid,
    require_tools,
    result,
    run_job,
    stopped,
)
from fpga_mcp.validation import ValidationError, check_module, check_source_files

TOOL = "lint"


def lint(
    ctx: ToolContext,
    workspace: str,
    files: list[str],
    top: str | None = None,
    max_diagnostics: int | None = None,
    *,
    cancel: threading.Event | None = None,
) -> LintResult:
    try:
        require_tools(ctx, "verilator")
        limit = ctx.max_diagnostics(max_diagnostics)
        sources = check_source_files(files)
        for source in sources:
            ctx.store.resolve(workspace, source, must_exist=True)
        if top is not None:
            check_module(top, "top module name")
        job = ctx.store.new_job(workspace, TOOL)
    except ValidationError as exc:
        return invalid(LintResult, TOOL, exc)

    # -Wall is the point of linting. DECLFILENAME only objects to a module
    # living in a file of another name, which says nothing about the design.
    argv = ["verilator", "--lint-only", "-Wall", "-Wno-DECLFILENAME", "--timing"]
    argv += ["--Mdir", f"{job.relative_dir}/obj"]
    sarif = job.directory / "lint.sarif"
    if ctx.toolchain.verilator_has_sarif():
        argv += [
            "--diagnostics-sarif",
            "--diagnostics-sarif-output",
            f"{job.relative_dir}/lint.sarif",
        ]
    if top is not None:
        argv += ["--top-module", top]
    argv += sources

    outcome = run_job(ctx, job, argv, cancel=cancel)
    halted = stopped(LintResult, TOOL, job, outcome)
    if halted is not None:
        return halted

    log = job.log_path.read_text(encoding="utf-8", errors="replace")
    diagnostics: list[Diagnostic] | None = None
    if sarif.is_file():
        try:
            diagnostics = verilator.parse_sarif(json.loads(sarif.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError):
            diagnostics = None
    if diagnostics is None:
        diagnostics = verilator.parse_text(log)

    errors = count_severity(diagnostics, "error")
    warnings = count_severity(diagnostics, "warning")
    if outcome.exit_code != 0 and not diagnostics:
        message = "verilator exited with an error but reported no diagnostic; read the log"
        return failure(LintResult, TOOL, "tool_failed", message, job, outcome)
    shown, truncated = take(diagnostics, limit)
    return result(
        LintResult,
        TOOL,
        job,
        outcome,
        clean=errors == 0 and warnings == 0,
        errors=errors,
        warnings=warnings,
        diagnostics=shown,
        truncated=truncated,
    )
