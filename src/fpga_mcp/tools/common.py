"""Shared plumbing for the tool implementations."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

from fpga_mcp.config import Limits, Settings
from fpga_mcp.models import ToolError, ToolResult
from fpga_mcp.runner import JobOutcome, JobSpec, LineCallback, Runner
from fpga_mcp.toolchain import Toolchain
from fpga_mcp.validation import ValidationError
from fpga_mcp.workspace import Job, WorkspaceStore

ResultT = TypeVar("ResultT", bound=ToolResult)


@dataclass(frozen=True)
class ToolContext:
    """What a tool needs from the server. Passed explicitly; no globals."""

    settings: Settings
    store: WorkspaceStore
    runner: Runner
    toolchain: Toolchain

    def max_diagnostics(self, requested: int | None) -> int:
        if requested is None:
            return self.settings.max_diagnostics
        if (
            isinstance(requested, bool)
            or not isinstance(requested, int)
            or not 1 <= requested <= 200
        ):
            raise ValidationError("invalid_argument", "max_diagnostics must be from 1 to 200")
        return requested


def result[ResultT: ToolResult](
    model: type[ResultT],
    tool: str,
    job: Job | None = None,
    outcome: JobOutcome | None = None,
    /,
    **fields: object,
) -> ResultT:
    """Build and validate a result, filling the job and outcome fields once."""
    data: dict[str, object] = {"ok": True, "tool": tool}
    if job is not None:
        data.update(job_id=job.job_id, log_uri=job.log_uri)
    if outcome is not None:
        data.update(
            duration_s=outcome.duration_s,
            exit_code=outcome.exit_code,
            limit_hit=outcome.limit_hit,
            cancelled=outcome.cancelled,
        )
    data.update(fields)
    return model.model_validate(data)


def failure[ResultT: ToolResult](
    model: type[ResultT],
    tool: str,
    code: str,
    message: str,
    job: Job | None = None,
    outcome: JobOutcome | None = None,
    /,
    **fields: object,
) -> ResultT:
    """Build an `ok: false` result. Errors a model must act on are data."""
    error = ToolError(code=code, message=message)
    return result(model, tool, job, outcome, ok=False, error=error, **fields)


def invalid[ResultT: ToolResult](model: type[ResultT], tool: str, exc: ValidationError) -> ResultT:
    return failure(model, tool, exc.code, exc.message)


def require_tools(ctx: ToolContext, *tools: str) -> None:
    missing = ctx.toolchain.missing(*tools)
    if missing:
        raise ValidationError(
            "tool_missing",
            f"not installed on this server: {', '.join(missing)}",
        )


def run_job(
    ctx: ToolContext,
    job: Job,
    argv: Sequence[str],
    *,
    cancel: threading.Event | None = None,
    on_line: LineCallback | None = None,
    limits: Limits | None = None,
    env: Mapping[str, str] | None = None,
) -> JobOutcome:
    spec = JobSpec(
        argv=tuple(argv),
        cwd=ctx.store.directory(job.workspace),
        log_path=job.log_path,
        tmp_dir=job.directory / "tmp",
        limits=limits or ctx.settings.limits,
        env=dict(env or {}),
    )
    with job.log_path.open("ab") as log:
        log.write(f"$ {' '.join(argv)}\n".encode())
    return ctx.runner.run(spec, cancel=cancel, on_line=on_line)


def stopped[ResultT: ToolResult](
    model: type[ResultT], tool: str, job: Job, outcome: JobOutcome
) -> ResultT | None:
    """Return a failure result if the job did not run to its own conclusion."""
    if not outcome.started:
        message = outcome.error or "the tool could not be started"
        return failure(model, tool, "tool_failed_to_start", message, job, outcome)
    if outcome.cancelled:
        return failure(model, tool, "cancelled", "the job was cancelled", job, outcome)
    if outcome.limit_hit is not None:
        message = f"the job was killed for exceeding its {outcome.limit_hit} limit"
        return failure(model, tool, "limit_exceeded", message, job, outcome)
    return None


def combined_duration(*outcomes: JobOutcome) -> float:
    return round(sum(outcome.duration_s for outcome in outcomes), 3)
