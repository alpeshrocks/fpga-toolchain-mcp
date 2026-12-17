"""`place_and_route` (nextpnr) and `pack_bitstream` (icepack)."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import PurePosixPath

from fpga_mcp.models import BitstreamResult, PlaceRouteResult
from fpga_mcp.parsers import count_severity, nextpnr, take
from fpga_mcp.tools.common import (
    ToolContext,
    failure,
    invalid,
    require_tools,
    result,
    run_job,
    stopped,
)
from fpga_mcp.validation import (
    ValidationError,
    check_device,
    check_frequency,
    check_int,
    check_relative_path,
    check_target,
)

TOOL = "place_and_route"
PACK_TOOL = "pack_bitstream"

ProgressCallback = Callable[[int, int, str], None]
"""Called with (step, total steps, message) as nextpnr moves through its phases."""

_CONSTRAINT_EXTENSION = {"ice40": frozenset({".pcf"}), "ecp5": frozenset({".lpf"})}
_ROUTED_SUFFIX = {"ice40": "asc", "ecp5": "config"}


def build_argv(
    *,
    target: str,
    device: str,
    package: str,
    netlist: str,
    routed: str,
    report: str,
    constraints: str | None,
    frequency: float | None,
    seed: int,
) -> list[str]:
    """The nextpnr argument vector. Every value is validated before it gets here."""
    argv = [f"nextpnr-{target}", f"--{device}", "--package", package, "--json", netlist]
    argv += ["--report", report, "--seed", str(seed)]
    # Report a missed constraint as data instead of failing the whole run.
    argv.append("--timing-allow-fail")
    if frequency is not None:
        argv += ["--freq", f"{frequency:g}"]
    if target == "ice40":
        argv += ["--asc", routed]
        argv += ["--pcf", constraints] if constraints else []
        argv.append("--pcf-allow-unconstrained")
    else:
        argv += ["--textcfg", routed]
        argv += ["--lpf", constraints] if constraints else []
        argv.append("--lpf-allow-unconstrained")
    return argv


def place_and_route(
    ctx: ToolContext,
    workspace: str,
    netlist: str,
    device: str,
    package: str,
    target: str = "ice40",
    constraints: str | None = None,
    target_frequency_mhz: float | None = None,
    seed: int = 1,
    *,
    cancel: threading.Event | None = None,
    progress: ProgressCallback | None = None,
) -> PlaceRouteResult:
    try:
        check_target(target)
        require_tools(ctx, f"nextpnr-{target}")
        check_device(target, device, package)
        ctx.store.resolve(workspace, netlist, must_exist=True, extensions=frozenset({".json"}))
        if constraints is not None:
            ctx.store.resolve(
                workspace, constraints, must_exist=True, extensions=_CONSTRAINT_EXTENSION[target]
            )
        frequency = check_frequency(target_frequency_mhz)
        check_int(seed, "seed", 0, 2**31 - 1)
        stem = PurePosixPath(netlist).name.removesuffix(".json")
        check_relative_path(stem)
        _, routed = ctx.store.build_path(workspace, f"{stem}.{_ROUTED_SUFFIX[target]}")
        report_path, report = ctx.store.build_path(workspace, f"{stem}.report.json")
        job = ctx.store.new_job(workspace, TOOL)
    except ValidationError as exc:
        return invalid(PlaceRouteResult, TOOL, exc)

    argv = build_argv(
        target=target,
        device=device,
        package=package,
        netlist=netlist,
        routed=routed,
        report=report,
        constraints=constraints,
        frequency=frequency,
        seed=seed,
    )
    report_path.unlink(missing_ok=True)

    reached = 0

    def on_line(line: str) -> None:
        # Progress values must strictly increase, and nextpnr prints some
        # phase markers more than once.
        nonlocal reached
        phase = nextpnr.phase_of(line)
        if phase is not None and progress is not None and phase[0] > reached:
            reached = phase[0]
            progress(phase[0], len(nextpnr.PHASES), phase[1])

    outcome = run_job(ctx, job, argv, cancel=cancel, on_line=on_line)
    identity = {"target": target, "device": device, "package": package}
    halted = stopped(PlaceRouteResult, TOOL, job, outcome)
    if halted is not None:
        return halted.model_copy(update=identity)

    log = job.log_path.read_text(encoding="utf-8", errors="replace")
    log_report, diagnostics = nextpnr.parse_log(log)
    shown, _ = take(diagnostics, ctx.settings.max_diagnostics)
    warnings = count_severity(diagnostics, "warning")
    if outcome.exit_code != 0:
        errors = [d.message for d in diagnostics if d.severity == "error"]
        message = errors[0] if errors else "nextpnr failed; read the log"
        return failure(
            PlaceRouteResult,
            TOOL,
            "place_and_route_failed",
            message,
            job,
            outcome,
            warnings=warnings,
            diagnostics=shown,
            **identity,
        )

    parsed = log_report
    report_field: str | None = None
    if report_path.is_file():
        try:
            parsed = nextpnr.parse_report(json.loads(report_path.read_text(encoding="utf-8")))
            report_field = report
        except (ValueError, KeyError, TypeError):
            parsed = log_report
    return result(
        PlaceRouteResult,
        TOOL,
        job,
        outcome,
        timing_met=parsed.timing_met,
        max_frequency_mhz=parsed.max_frequency_mhz,
        clocks=parsed.clocks,
        utilisation=parsed.utilisation,
        critical_paths=parsed.critical_paths,
        failing_paths=parsed.failing_paths,
        routed_design=routed,
        report=report_field,
        warnings=warnings,
        diagnostics=shown,
        **identity,
    )


def pack_bitstream(
    ctx: ToolContext,
    workspace: str,
    routed_design: str,
    *,
    cancel: threading.Event | None = None,
) -> BitstreamResult:
    try:
        require_tools(ctx, "icepack")
        ctx.store.resolve(workspace, routed_design, must_exist=True, extensions=frozenset({".asc"}))
        stem = PurePosixPath(routed_design).name.removesuffix(".asc")
        check_relative_path(stem)
        output_path, output = ctx.store.build_path(workspace, f"{stem}.bin")
        job = ctx.store.new_job(workspace, PACK_TOOL)
    except ValidationError as exc:
        return invalid(BitstreamResult, PACK_TOOL, exc)

    output_path.unlink(missing_ok=True)
    outcome = run_job(ctx, job, ["icepack", routed_design, output], cancel=cancel)
    halted = stopped(BitstreamResult, PACK_TOOL, job, outcome)
    if halted is not None:
        return halted
    if outcome.exit_code != 0 or not output_path.is_file():
        message = "icepack did not produce a bitstream; read the log"
        return failure(BitstreamResult, PACK_TOOL, "pack_failed", message, job, outcome)
    data = output_path.read_bytes()
    return result(
        BitstreamResult,
        PACK_TOOL,
        job,
        outcome,
        bitstream=output,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
