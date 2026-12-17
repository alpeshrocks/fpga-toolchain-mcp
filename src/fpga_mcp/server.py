"""The MCP server: adapts the plain tool functions to the protocol.

Built on the official Python SDK (`mcp`), which implements the stateless
2026-07-28 revision. This module only decides what the server exposes: tool
names, argument and output schemas, resources, cache hints and the tasks
extension. Everything a tool actually does lives in `fpga_mcp.tools`.
"""

# The SDK reads the tool signatures below at run time to build each input and
# output schema, so annotations here must stay real objects, not strings.

import contextlib
import functools
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

import anyio
import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
from mcp.server.caching import CacheHint
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    UNSUPPORTED_PROTOCOL_VERSION,
    CallToolResult,
    TextContent,
    ToolAnnotations,
)
from pydantic import BaseModel, ConfigDict, Field

from fpga_mcp import PROTOCOL_VERSION, SERVER_NAME, __version__, tools
from fpga_mcp.auth import build_auth
from fpga_mcp.config import Settings
from fpga_mcp.context import build_context
from fpga_mcp.models import (
    BitstreamResult,
    LintResult,
    ParsedReport,
    PlaceRouteResult,
    ProofResult,
    SimulationResult,
    SynthesisResult,
    ToolchainReport,
    ToolResult,
    WaveformSummary,
    WorkspaceInfo,
    WorkspaceListing,
    WriteResult,
)
from fpga_mcp.tasks import StatusCallback, TaskManager, TasksExtension, TaskStore, TaskTool, Work
from fpga_mcp.tools.common import ToolContext
from fpga_mcp.validation import ValidationError
from fpga_mcp.workspace import BUILD_DIR

INSTRUCTIONS = """\
Drives an open-source FPGA flow: Verilator (lint), Icarus Verilog (simulate), \
Yosys (synthesize), nextpnr (place_and_route), icepack (pack_bitstream) and \
SymbiYosys (prove).

Start with create_workspace and pass the returned handle to every other tool; \
the server keeps no session. Put Verilog in the workspace with write_source, \
then lint, simulate, synthesize and place_and_route in that order. Each tool \
returns structured fields (pass or fail, diagnostics with file and line, cell \
counts, fmax, utilisation). The full tool log is not returned inline: read the \
resource in `log_uri` only when the structured fields are not enough. After a \
failing simulation, use summarize_waveform to see what selected signals did \
around the failure time instead of reading the VCD file.

A result with `ok: false` means the tool could not do the job and `error` says \
why. A design that lints with warnings, fails its testbench or misses timing is \
a normal result with `ok: true` and the finding in the typed fields.
"""

TOOL_NAMES = (
    "create_workspace",
    "write_source",
    "list_workspace",
    "lint",
    "simulate",
    "synthesize",
    "place_and_route",
    "pack_bitstream",
    "parse_report",
    "summarize_waveform",
    "prove",
)
TASK_TOOLS = ("place_and_route", "prove")
LIST_TTL_MS = 300_000
MAX_RESOURCE_BYTES = 8_000_000

Workspace = Annotated[str, Field(description="Workspace handle returned by create_workspace")]
SourceFiles = Annotated[
    list[str],
    Field(description="Workspace-relative Verilog or SystemVerilog files, e.g. ['counter.v']"),
]
DiagnosticLimit = Annotated[
    int | None,
    Field(description="Return at most this many diagnostics (server default 20, maximum 200)"),
]


class PlaceRouteArguments(BaseModel):
    """Arguments of `place_and_route`; used to validate a call that becomes a task."""

    model_config = ConfigDict(extra="forbid")

    workspace: str
    netlist: str
    device: str
    package: str
    target: str = "ice40"
    constraints: str | None = None
    target_frequency_mhz: float | None = None
    seed: int = 1


class ProveArguments(BaseModel):
    """Arguments of `prove`; used to validate a call that becomes a task."""

    model_config = ConfigDict(extra="forbid")

    workspace: str
    files: list[str]
    top: str
    depth: int = 20
    mode: str = "bmc"


def to_call_result(model: ToolResult) -> CallToolResult:
    """Wrap a typed tool result for the wire.

    The structured content is the result; the text block repeats it as JSON
    for clients that do not read structured content, as the specification
    recommends. `isError` follows `ok`, so a model sees a failed tool as one.
    """
    structured = model.model_dump(mode="json", exclude_none=True)
    text = json.dumps(structured, separators=(",", ":"))
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=structured,
        is_error=not model.ok,
    )


def to_wire(model: ToolResult) -> dict[str, Any]:
    """The same result as the JSON object a `tools/call` response would carry."""
    return to_call_result(model).model_dump(mode="json", by_alias=True, exclude_none=True)


async def run_blocking(
    function: Callable[..., ToolResult], *args: Any, **kwargs: Any
) -> CallToolResult:
    """Run a blocking tool on a worker thread, killing its job if the call is cancelled.

    The tools block on a subprocess, so they run off the event loop. When the
    client cancels the request (a `notifications/cancelled` on stdio, a closed
    response stream on HTTP) the SDK cancels this coroutine; the event tells
    the job supervisor to kill the process group.
    """
    cancel = threading.Event()
    call = functools.partial(function, *args, cancel=cancel, **kwargs)
    try:
        model = await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
    except anyio.get_cancelled_exc_class():
        cancel.set()
        raise
    return to_call_result(model)


async def run_quick(
    function: Callable[..., ToolResult], *args: Any, **kwargs: Any
) -> CallToolResult:
    """Run a tool that only touches the file system; still off the event loop."""
    model = await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs))
    return to_call_result(model)


class ModernOnlyMiddleware:
    """Refuses the pre-2026 `initialize` handshake.

    The SDK serves both protocol eras. With legacy compatibility off, a
    handshake is answered with the error the specification gives for an
    unsupported version, naming the revision this server does speak.
    """

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        if ctx.method == "initialize":
            params = ctx.params if isinstance(ctx.params, dict) else {}
            raise MCPError(
                code=UNSUPPORTED_PROTOCOL_VERSION,
                message="Unsupported protocol version",
                data={
                    "supported": [PROTOCOL_VERSION],
                    "requested": str(params.get("protocolVersion", "")),
                },
            )
        return await call_next(ctx)


class UnknownToolMiddleware:
    """Makes a call to a tool that does not exist a protocol error.

    The SDK answers it with an `isError` tool result. The specification lists
    an unknown tool among the protocol errors, with code -32602, because a
    model cannot fix it by retrying with other arguments.
    """

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        if ctx.method == "tools/call" and isinstance(ctx.params, dict):
            name = ctx.params.get("name")
            if isinstance(name, str) and name not in TOOL_NAMES:
                raise MCPError(code=INVALID_PARAMS, message=f"Unknown tool: {name[:80]}")
        return await call_next(ctx)


def task_tools(ctx: ToolContext) -> dict[str, TaskTool]:
    """How each task-capable tool is validated and run when a call becomes a task."""

    def place_and_route(arguments: dict[str, Any]) -> Work:
        checked = PlaceRouteArguments.model_validate(arguments)

        def work(cancel: threading.Event, status: StatusCallback) -> dict[str, Any]:
            def progress(step: int, total: int, message: str) -> None:
                status(f"{message} ({step}/{total})")

            model = tools.place_and_route(
                ctx, **checked.model_dump(), cancel=cancel, progress=progress
            )
            return to_wire(model)

        return work

    def prove(arguments: dict[str, Any]) -> Work:
        checked = ProveArguments.model_validate(arguments)

        def work(cancel: threading.Event, status: StatusCallback) -> dict[str, Any]:
            status(f"running {checked.mode} to depth {checked.depth}")
            return to_wire(tools.prove(ctx, **checked.model_dump(), cancel=cancel))

        return work

    return {"place_and_route": place_and_route, "prove": prove}


def build_server(
    settings: Settings,
    *,
    context: ToolContext | None = None,
    legacy_compat: bool = True,
) -> MCPServer[None]:
    """Create the server. Nothing is read from the environment here."""
    ctx = context if context is not None else build_context(settings)
    manager = TaskManager(
        TaskStore(
            settings.root / ".tasks",
            ttl_ms=settings.task_ttl_ms,
            poll_interval_ms=settings.task_poll_ms,
        )
    )
    extension = TasksExtension(manager, task_tools(ctx))

    @contextlib.asynccontextmanager
    async def lifespan(_: MCPServer[None]) -> AsyncIterator[None]:
        try:
            yield
        finally:
            # Do not leave place-and-route jobs running after the server exits.
            await anyio.to_thread.run_sync(manager.cancel_all)

    auth_settings, verifier = build_auth(settings.auth)
    listing = CacheHint(ttl_ms=LIST_TTL_MS, scope="public")
    server: MCPServer[None] = MCPServer(
        SERVER_NAME,
        title="FPGA toolchain",
        description="Lint, simulate, synthesise and place-and-route Verilog with open-source tools",
        instructions=INSTRUCTIONS,
        version=__version__,
        extensions=[extension],
        lifespan=lifespan,
        auth=auth_settings,
        token_verifier=verifier,
        # The tool list and templates are fixed for the life of the process and
        # the same for every caller. Resource contents stay uncached (the SDK
        # default of ttlMs 0, private): a workspace file can change at any time.
        cache_hints={
            "server/discover": listing,
            "tools/list": listing,
            "resources/list": listing,
            "resources/templates/list": listing,
            "prompts/list": listing,
        },
        # Nothing in the tool or resource lists changes while the server runs,
        # so there is nothing to subscribe to.
        subscriptions=False,
        middleware=[
            UnknownToolMiddleware(),
            *([] if legacy_compat else [ModernOnlyMiddleware()]),
        ],
        log_level="WARNING",
    )
    _register_tools(server, ctx)
    _register_resources(server, ctx)
    return server


def _register_tools(server: MCPServer[None], ctx: ToolContext) -> None:
    edits = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    )
    overwrites = ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
    )
    reads = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)

    async def create_workspace(
        label: Annotated[
            str | None, Field(description="Optional short name, letters, digits, '-' and '_'")
        ] = None,
    ) -> Annotated[CallToolResult, WorkspaceInfo]:
        return await run_quick(tools.create_workspace, ctx, label)

    server.add_tool(
        create_workspace,
        title="Create workspace",
        description=(
            "Create an empty, isolated workspace directory and return its handle. "
            "Call this first; every other tool takes the handle."
        ),
        annotations=edits,
    )

    async def write_source(
        workspace: Workspace,
        path: Annotated[
            str,
            Field(
                description=(
                    "Workspace-relative path, e.g. 'counter.v' or 'tb/counter_tb.v'. "
                    "Allowed extensions: .v .sv .vh .svh .pcf .lpf .hex .mem .txt .md"
                )
            ),
        ],
        content: Annotated[str, Field(description="Complete text of the file")],
    ) -> Annotated[CallToolResult, WriteResult]:
        return await run_quick(tools.write_source, ctx, workspace, path, content)

    server.add_tool(
        write_source,
        title="Write source file",
        description=(
            "Create or replace one text file in a workspace: Verilog or SystemVerilog "
            "sources and headers, pin constraints, or memory initialisation files."
        ),
        annotations=overwrites,
    )

    async def list_workspace(workspace: Workspace) -> Annotated[CallToolResult, WorkspaceListing]:
        return await run_quick(tools.list_workspace, ctx, workspace)

    server.add_tool(
        list_workspace,
        title="List workspace files",
        description="List the files in a workspace, including build outputs, with their sizes.",
        annotations=reads,
    )

    async def lint(
        workspace: Workspace,
        files: SourceFiles,
        top: Annotated[
            str | None, Field(description="Top module name; needed when several modules are tops")
        ] = None,
        max_diagnostics: DiagnosticLimit = None,
    ) -> Annotated[CallToolResult, LintResult]:
        return await run_blocking(tools.lint, ctx, workspace, files, top, max_diagnostics)

    server.add_tool(
        lint,
        title="Lint (Verilator)",
        description=(
            "Lint Verilog with `verilator --lint-only -Wall`. Returns whether the design is "
            "clean, error and warning counts, and the first diagnostics with file, line, "
            "severity, rule code and message."
        ),
        annotations=edits,
    )

    async def simulate(
        workspace: Workspace,
        files: Annotated[
            list[str],
            Field(description="Design and testbench files, e.g. ['counter.v', 'counter_tb.v']"),
        ],
        top: Annotated[str, Field(description="Testbench module name")],
        plusargs: Annotated[
            list[str] | None,
            Field(description="Plusargs without the leading '+', e.g. ['SEED=3']"),
        ] = None,
        max_diagnostics: DiagnosticLimit = None,
    ) -> Annotated[CallToolResult, SimulationResult]:
        return await run_blocking(
            tools.simulate, ctx, workspace, files, top, plusargs, max_diagnostics
        )

    server.add_tool(
        simulate,
        title="Simulate (Icarus Verilog)",
        description=(
            "Compile with `iverilog -g2012` and run the testbench with `vvp`. The run passes "
            "when it ends through $finish with exit status 0 and prints no line starting with "
            "FAIL, ERROR or FATAL. Returns pass or fail, the failing lines and the time of the "
            "first one, compile diagnostics, and any VCD files the testbench dumped. The "
            "testbench must end with $finish; a run that never finishes is killed at the "
            "time limit and reported in `limit_hit`."
        ),
        annotations=edits,
    )

    async def synthesize(
        workspace: Workspace,
        files: SourceFiles,
        top: Annotated[str, Field(description="Top module name")],
        target: Annotated[str, Field(description="FPGA family: 'ice40' or 'ecp5'")] = "ice40",
        max_diagnostics: DiagnosticLimit = None,
    ) -> Annotated[CallToolResult, SynthesisResult]:
        return await run_blocking(
            tools.synthesize, ctx, workspace, files, top, target, max_diagnostics
        )

    server.add_tool(
        synthesize,
        title="Synthesise (Yosys)",
        description=(
            "Synthesise for Lattice iCE40 (`synth_ice40`) or ECP5 (`synth_ecp5`) with Yosys. "
            "Returns LUT, flip-flop, carry, block RAM and DSP counts, the cell breakdown, and "
            "the path of the JSON netlist to pass to place_and_route."
        ),
        annotations=edits,
    )

    async def place_and_route(
        workspace: Workspace,
        netlist: Annotated[
            str, Field(description="JSON netlist from synthesize, e.g. 'build/counter.ice40.json'")
        ],
        device: Annotated[
            str, Field(description="Device, e.g. 'hx1k', 'up5k' (iCE40) or '25k', '85k' (ECP5)")
        ],
        package: Annotated[str, Field(description="Package, e.g. 'tq144', 'sg48', 'CABGA381'")],
        mcp: Context,
        target: Annotated[str, Field(description="FPGA family: 'ice40' or 'ecp5'")] = "ice40",
        constraints: Annotated[
            str | None,
            Field(description="Pin constraint file in the workspace: .pcf (iCE40) or .lpf (ECP5)"),
        ] = None,
        target_frequency_mhz: Annotated[
            float | None, Field(description="Clock constraint applied to every clock, in MHz")
        ] = None,
        seed: Annotated[int, Field(description="Placer seed; the same seed reproduces a run")] = 1,
    ) -> Annotated[CallToolResult, PlaceRouteResult]:
        loop = anyio.lowlevel.current_token()

        def progress(step: int, total: int, message: str) -> None:
            # Called on the thread that reads nextpnr's output, so hop back to
            # the event loop. Best effort: the request may already be gone.
            with contextlib.suppress(Exception):
                anyio.from_thread.run(mcp.report_progress, step, total, message, token=loop)

        return await run_blocking(
            tools.place_and_route,
            ctx,
            workspace,
            netlist,
            device,
            package,
            target,
            constraints,
            target_frequency_mhz,
            seed,
            progress=progress,
        )

    server.add_tool(
        place_and_route,
        title="Place and route (nextpnr)",
        description=(
            "Place and route a synthesised netlist with nextpnr. Returns whether timing was "
            "met, fmax per clock against its constraint, utilisation per resource, the "
            "critical paths and the number of failing paths. Missing a constraint is a normal "
            "result with `timing_met: false`. This is the long step: a client that declares "
            "the tasks extension gets a task to poll, any other client gets progress "
            "notifications and the result when it is done."
        ),
        annotations=edits,
    )

    async def pack_bitstream(
        workspace: Workspace,
        routed_design: Annotated[
            str,
            Field(description="Routed design from place_and_route, e.g. 'build/counter.ice40.asc'"),
        ],
    ) -> Annotated[CallToolResult, BitstreamResult]:
        return await run_blocking(tools.pack_bitstream, ctx, workspace, routed_design)

    server.add_tool(
        pack_bitstream,
        title="Pack bitstream (icepack)",
        description=(
            "Turn a routed iCE40 design (.asc) into a binary bitstream with icepack. Returns "
            "the bitstream path, size and SHA-256. It does not program a board."
        ),
        annotations=edits,
    )

    async def parse_report(
        source_tool: Annotated[
            str,
            Field(
                description="Tool that wrote the log: verilator, iverilog, vvp, yosys, nextpnr, sby"
            ),
        ],
        workspace: Annotated[
            str | None, Field(description="Workspace handle, with `job`, to parse a stored log")
        ] = None,
        job: Annotated[
            str | None, Field(description="`job_id` of an earlier tool result in that workspace")
        ] = None,
        text: Annotated[
            str | None, Field(description="Raw log text to parse instead of a stored log")
        ] = None,
        max_diagnostics: DiagnosticLimit = None,
    ) -> Annotated[CallToolResult, ParsedReport]:
        return await run_quick(
            tools.parse_report, ctx, source_tool, workspace, job, text, max_diagnostics
        )

    server.add_tool(
        parse_report,
        title="Parse a tool log",
        description=(
            "Extract structured fields from a tool log: diagnostics, clock fmax, utilisation "
            "and cell counts. Give either the `job` of an earlier result in a workspace or "
            "raw log `text`. Use it to look at an old job again or at more diagnostics than "
            "the first result returned."
        ),
        annotations=reads,
    )

    async def summarize_waveform(
        workspace: Workspace,
        vcd_file: Annotated[
            str, Field(description="VCD file in the workspace, e.g. 'counter_tb.vcd'")
        ],
        signals: Annotated[
            list[str],
            Field(
                description=(
                    "Signals to report: full hierarchical names ('counter_tb.dut.count'), "
                    "unambiguous suffixes ('dut.count') or bit selects ('dut.count[3:0]')"
                )
            ),
        ],
        around: Annotated[
            int, Field(description="Centre of the window, in the VCD's time unit (see `timescale`)")
        ],
        before: Annotated[int, Field(description="Time units to include before `around`")] = 100,
        after: Annotated[int, Field(description="Time units to include after `around`")] = 100,
        max_transitions: Annotated[
            int, Field(description="At most this many transitions per signal (maximum 1000)")
        ] = 50,
    ) -> Annotated[CallToolResult, WaveformSummary]:
        return await run_quick(
            tools.summarize_waveform,
            ctx,
            workspace,
            vcd_file,
            signals,
            around,
            before,
            after,
            max_transitions,
        )

    server.add_tool(
        summarize_waveform,
        title="Summarise a waveform",
        description=(
            "Report what selected signals did in a time window of a VCD file: the value each "
            "held when the window opened and every transition inside it. The file is read as "
            "a stream and never returned. A name that matches no signal, or more than one, is "
            "listed in `unknown_signals` together with the available names."
        ),
        annotations=reads,
    )

    async def prove(
        workspace: Workspace,
        files: SourceFiles,
        top: Annotated[str, Field(description="Top module containing the assertions")],
        depth: Annotated[
            int, Field(description="Number of clock cycles to explore (1 to 500)")
        ] = 20,
        mode: Annotated[
            str,
            Field(description="'bmc' (bounded check), 'prove' (induction) or 'cover'"),
        ] = "bmc",
    ) -> Annotated[CallToolResult, ProofResult]:
        return await run_blocking(tools.prove, ctx, workspace, files, top, depth, mode)

    server.add_tool(
        prove,
        title="Formal check (SymbiYosys)",
        description=(
            "Check the `assert`, `assume` and `cover` statements of a design with SymbiYosys "
            "and the Yices SMT solver. Returns the verdict, and for a failure the assertion "
            "that failed, the step it failed at and a counterexample VCD to pass to "
            "summarize_waveform. Like place_and_route, it can run as a task."
        ),
        annotations=edits,
    )


def _register_resources(server: MCPServer[None], ctx: ToolContext) -> None:
    @server.resource(
        "fpga://toolchain",
        name="toolchain",
        title="Installed toolchain",
        description="Which FPGA tools the server found, with versions, and the active sandbox",
        mime_type="application/json",
    )
    def toolchain() -> str:
        report = ToolchainReport(
            tools=ctx.toolchain.report(),
            runner=ctx.runner.name,
            sandbox=ctx.runner.sandbox,
        )
        return report.model_dump_json()

    @server.resource(
        "fpga://workspace/{workspace}/logs/{job}",
        name="job_log",
        title="Job log",
        description="Complete output of one tool run; `log_uri` in a tool result points here",
        mime_type="text/plain",
    )
    def job_log(workspace: str, job: str) -> str:
        try:
            return ctx.store.read_log(workspace, job)
        except ValidationError as exc:
            raise ResourceNotFoundError(exc.message) from exc

    @server.resource(
        "fpga://workspace/{workspace}/files/{+path}",
        name="workspace_file",
        title="Workspace file",
        description="One file of a workspace: a source, a netlist, a report or a bitstream",
        mime_type="application/octet-stream",
    )
    def workspace_file(workspace: str, path: str) -> str | bytes:
        try:
            resolved = ctx.store.resolve(workspace, path, must_exist=True)
        except ValidationError as exc:
            raise ResourceNotFoundError(exc.message) from exc
        if resolved.stat().st_size > MAX_RESOURCE_BYTES:
            raise ResourceError(
                f"{path} is larger than {MAX_RESOURCE_BYTES} bytes and is not served; "
                "use parse_report or summarize_waveform instead"
            )
        data = resolved.read_bytes()
        if path.startswith(f"{BUILD_DIR}/") and path.endswith(".bin"):
            return data
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data
