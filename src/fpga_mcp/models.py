"""Typed results returned by every tool.

These models are the product: they decide what a model sees instead of a raw
log. Each one is small, names its units, and is published to clients as the
tool's `outputSchema`, so a client can validate what it receives.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["error", "warning", "info"]
LimitName = Literal["cpu", "wall", "memory", "output", "file_size"]


class ToolError(BaseModel):
    """A failure the caller can act on. `code` is stable; `message` is for reading."""

    code: str
    message: str


class Diagnostic(BaseModel):
    severity: Severity
    message: str
    file: str | None = None
    line: int | None = None
    column: int | None = None
    code: str | None = Field(default=None, description="Tool rule name, such as WIDTHTRUNC")


class ToolResult(BaseModel):
    """Fields common to every tool result."""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(description="False when the tool could not do what was asked")
    error: ToolError | None = None
    tool: str = Field(description="Name of the MCP tool that produced this result")
    job_id: str | None = None
    log_uri: str | None = Field(
        default=None, description="MCP resource URI of the full log; read it only when needed"
    )
    duration_s: float | None = None
    exit_code: int | None = None
    limit_hit: LimitName | None = Field(
        default=None, description="Set when the job was killed for exceeding a resource limit"
    )
    cancelled: bool = False


class WorkspaceInfo(ToolResult):
    workspace: str | None = Field(default=None, description="Handle to pass to every other tool")
    label: str | None = None


class WriteResult(ToolResult):
    workspace: str | None = None
    path: str | None = None
    bytes_written: int | None = None
    sha256: str | None = None
    uri: str | None = None


class FileEntry(BaseModel):
    path: str
    size_bytes: int


class WorkspaceListing(ToolResult):
    workspace: str | None = None
    files: list[FileEntry] = Field(default_factory=list)
    truncated: bool = False


class LintResult(ToolResult):
    clean: bool = Field(default=False, description="True when there are no errors or warnings")
    errors: int = 0
    warnings: int = 0
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    truncated: bool = Field(default=False, description="More diagnostics exist in the log")


class SimulationResult(ToolResult):
    compiled: bool = False
    passed: bool = Field(
        default=False,
        description=(
            "True when the design compiled, the run ended with $finish and exit status 0, "
            "and no failure line was printed"
        ),
    )
    finished: bool = Field(default=False, description="The testbench reached $finish")
    finish_time: int | None = Field(default=None, description="Simulation time at $finish")
    time_unit: str | None = None
    failures: list[str] = Field(
        default_factory=list, description="First failure lines printed by the testbench"
    )
    failure_count: int = 0
    first_failure_time: int | None = Field(
        default=None, description="Simulation time of the first failure, when the line states it"
    )
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    vcd_files: list[str] = Field(default_factory=list)
    output_tail: list[str] = Field(
        default_factory=list, description="Last lines of simulator output"
    )


class SynthesisResult(ToolResult):
    target: str | None = None
    top: str | None = None
    luts: int | None = None
    flip_flops: int | None = None
    carries: int | None = None
    brams: int | None = None
    dsps: int | None = None
    distributed_rams: int | None = None
    cells: int | None = None
    wires: int | None = None
    wire_bits: int | None = None
    cell_breakdown: dict[str, int] = Field(default_factory=dict)
    netlist: str | None = Field(default=None, description="Workspace path of the JSON netlist")
    warnings: int = 0
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    truncated: bool = False


class ClockTiming(BaseModel):
    clock: str
    fmax_mhz: float
    constraint_mhz: float | None = None
    met: bool | None = Field(default=None, description="None when the clock is unconstrained")
    slack_ns: float | None = None


class Utilisation(BaseModel):
    resource: str
    used: int
    available: int
    percent: float


class CriticalPath(BaseModel):
    from_clock: str
    to_clock: str
    start: str = Field(description="Cell and port where the path starts")
    end: str = Field(description="Cell and port where the path ends")
    delay_ns: float
    logic_ns: float
    routing_ns: float
    hops: int
    source: str | None = Field(default=None, description="Verilog location of the first net")


class PlaceRouteResult(ToolResult):
    target: str | None = None
    device: str | None = None
    package: str | None = None
    timing_met: bool | None = None
    max_frequency_mhz: float | None = Field(
        default=None, description="Lowest maximum frequency across the design's clocks"
    )
    clocks: list[ClockTiming] = Field(default_factory=list)
    utilisation: list[Utilisation] = Field(default_factory=list)
    critical_paths: list[CriticalPath] = Field(default_factory=list)
    failing_paths: int = Field(
        default=0, description="Reported paths whose delay exceeds their clock's constraint"
    )
    routed_design: str | None = Field(default=None, description="Workspace path of the routed file")
    report: str | None = Field(default=None, description="Workspace path of the JSON report")
    warnings: int = 0
    diagnostics: list[Diagnostic] = Field(default_factory=list)


class BitstreamResult(ToolResult):
    bitstream: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None


class Transition(BaseModel):
    time: int
    value: str = Field(description="Binary digits, or x and z, most significant bit first")


class SignalSummary(BaseModel):
    name: str
    width: int
    initial_value: str | None = Field(
        default=None, description="Value at the start of the window; None if never driven before"
    )
    transitions: list[Transition] = Field(default_factory=list)
    truncated: bool = False


class WaveformSummary(ToolResult):
    vcd: str | None = None
    timescale: str | None = None
    end_time: int | None = Field(default=None, description="Last timestamp in the dump")
    window_start: int | None = None
    window_end: int | None = None
    signals: list[SignalSummary] = Field(default_factory=list)
    unknown_signals: list[str] = Field(default_factory=list)
    available_signals: list[str] = Field(
        default_factory=list, description="Filled only when a requested signal was not found"
    )
    vcd_bytes: int | None = None


class ProofResult(ToolResult):
    status: Literal["pass", "fail", "unknown", "error"] = "error"
    mode: str | None = None
    depth: int | None = None
    engine: str | None = None
    failed_assertion: str | None = None
    failed_at: str | None = Field(default=None, description="Source location of the assertion")
    failed_step: int | None = None
    trace: str | None = Field(default=None, description="Workspace path of the counter-example VCD")
    diagnostics: list[Diagnostic] = Field(default_factory=list)


class ParsedReport(ToolResult):
    source_tool: str | None = None
    source_bytes: int | None = None
    errors: int = 0
    warnings: int = 0
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    truncated: bool = False
    simulation: SimulationResult | None = None
    clocks: list[ClockTiming] = Field(default_factory=list)
    utilisation: list[Utilisation] = Field(default_factory=list)
    cell_breakdown: dict[str, int] = Field(default_factory=dict)
    proof: ProofResult | None = None


class ToolInfo(BaseModel):
    name: str
    path: str | None = None
    version: str | None = None
    available: bool = False


class ToolchainReport(BaseModel):
    tools: list[ToolInfo]
    runner: str
    sandbox: str
