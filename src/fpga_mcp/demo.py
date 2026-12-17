"""`fpga-mcp demo`: a scripted client that takes one design from Verilog to a bitstream.

No model is involved. The script plays the part of one: it submits a counter
with a bug, reads the structured failure, looks at the waveform around the
failing time, submits the fix and carries on through synthesis,
place-and-route and bitstream packing. Every step is a real request to a real
server process over the chosen transport, and the transcript it prints is
what `docs/demo.txt` holds.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from importlib import resources
from typing import Any

from fpga_mcp import PROTOCOL_VERSION
from fpga_mcp.client import McpClient, ToolCall, TransportError, http_client, stdio_client

BUGGY_LINE = "        else if (en)\n            count <= count + 1'b1;"
BUG = "        else\n            count <= count + 1'b1;"


def _design(name: str) -> str:
    return (resources.files("fpga_mcp.designs") / name).read_text(encoding="utf-8")


def _say(text: str = "") -> None:
    print(text, flush=True)


def _brief(value: Any, limit: int = 110) -> str:
    text = json.dumps(value, separators=(", ", ": "))
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def _server(transport: str, root: str, tasks: bool) -> Iterator[McpClient]:
    base = [sys.executable, "-m", "fpga_mcp", "serve", "--root", root]
    if transport == "stdio":
        _say(
            f"$ fpga-mcp serve --transport stdio --root <tmp>        (protocol {PROTOCOL_VERSION})"
        )
        client = stdio_client(base, tasks=tasks)
        try:
            yield client
        finally:
            client.close()
        return

    port = _free_port()
    _say(f"$ fpga-mcp serve --transport http --port {port} --root <tmp>")
    _say(f"  (protocol {PROTOCOL_VERSION}, POST http://127.0.0.1:{port}/mcp)")
    process = subprocess.Popen(
        [*base, "--transport", "http", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    client = http_client(f"http://127.0.0.1:{port}/mcp", tasks=tasks)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                client.discover()
                break
            except TransportError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield client
    finally:
        client.close()
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if process.stderr is not None:
            process.stderr.close()


class _Session:
    """Prints each call and the fields a model would read from its result."""

    def __init__(self, client: McpClient) -> None:
        self.client = client
        self.calls = 0
        self.result_bytes = 0

    def call(self, name: str, arguments: dict[str, Any], show: tuple[str, ...]) -> ToolCall:
        shown = {
            key: (f"<{len(value)} characters>" if key == "content" else value)
            for key, value in arguments.items()
            if key != "workspace"
        }
        _say(f"-> tools/call {name} {_brief(shown)}")
        progress: list[str] = []
        started = time.monotonic()

        def on_progress(params: dict[str, Any]) -> None:
            progress.append(
                f"{params.get('progress')}/{params.get('total')} {params.get('message')}"
            )

        call = self.client.call_tool(name, arguments, on_progress=on_progress)
        if call.is_task:
            task = call.result
            _say(
                f"<- resultType=task taskId={task['taskId'][:13]}... status={task['status']} "
                f"pollIntervalMs={task['pollIntervalMs']}"
            )
            seen: list[str] = []

            def on_status(current: dict[str, Any]) -> None:
                line = f"{current['status']}: {current.get('statusMessage', '')}"
                if not seen or seen[-1] != line:
                    seen.append(line)
                    _say(f"   tasks/get -> {line}")

            final = self.client.wait_for_task(task, on_status=on_status)
            call = ToolCall(final["result"])
        elapsed = time.monotonic() - started
        if progress:
            _say(f"   notifications/progress: {' | '.join(progress)}")
        self.calls += 1
        self.result_bytes += len(json.dumps(call.structured, separators=(",", ":")))
        fields = {key: call.structured.get(key) for key in show if key in call.structured}
        _say(f"<- isError={str(call.is_error).lower()} ({elapsed:.2f}s) {_brief(fields, 400)}")
        return call


def run_demo(*, transport: str = "stdio", tasks: bool = False, keep: bool = False) -> int:
    root = tempfile.mkdtemp(prefix="fpga-mcp-demo-")
    try:
        with _server(transport, root, tasks) as client:
            return _flow(client)
    finally:
        if keep:
            _say(f"workspace root kept at {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)


def _flow(client: McpClient) -> int:
    session = _Session(client)
    discovered = client.discover()
    info = discovered["_meta"]["io.modelcontextprotocol/serverInfo"]
    _say(
        f"-> server/discover\n<- {info['name']} {info['version']}, "
        f"supportedVersions={discovered['supportedVersions']}, "
        f"extensions={sorted(discovered['capabilities'].get('extensions', {}))}"
    )
    tools = client.list_tools()
    _say(f"-> tools/list\n<- {len(tools)} tools: {', '.join(tool['name'] for tool in tools)}")
    toolchain = json.loads(client.read_text("fpga://toolchain"))
    found = [
        f"{tool['name']} {tool['version'] or ''}".strip()
        for tool in toolchain["tools"]
        if tool["available"]
    ]
    missing = [tool["name"] for tool in toolchain["tools"] if not tool["available"]]
    _say("-> resources/read fpga://toolchain")
    _say(f"<- sandbox={toolchain['sandbox']}; found: {', '.join(found)}")
    if missing:
        _say(f"   not installed: {', '.join(missing)}")
    needed = {"verilator", "iverilog", "vvp", "yosys", "nextpnr-ice40"}
    if needed & set(missing):
        _say("The demo needs verilator, iverilog, yosys and nextpnr-ice40; stopping here.")
        return 1

    _say("\n# 1. A workspace, and a counter with a bug in it (the enable is ignored)")
    workspace = session.call("create_workspace", {"label": "demo"}, ("workspace",)).structured[
        "workspace"
    ]
    good = _design("counter.v")
    if BUGGY_LINE not in good:
        raise RuntimeError("the bundled counter no longer contains the line the demo edits")
    files = {
        "counter.v": good.replace(BUGGY_LINE, BUG),
        "counter_tb.v": _design("counter_tb.v"),
        "counter_icestick.pcf": _design("counter_icestick.pcf"),
    }
    for path, content in files.items():
        session.call(
            "write_source",
            {"workspace": workspace, "path": path, "content": content},
            ("path", "bytes_written"),
        )

    _say("\n# 2. Lint is clean (the bug is behavioural); simulation says what failed and when")
    session.call(
        "lint",
        {"workspace": workspace, "files": ["counter.v"]},
        ("clean", "errors", "warnings", "diagnostics"),
    )
    simulation = session.call(
        "simulate",
        {"workspace": workspace, "files": ["counter.v", "counter_tb.v"], "top": "counter_tb"},
        ("passed", "failure_count", "first_failure_time", "time_unit", "failures"),
    )
    failed_at = simulation.structured.get("first_failure_time")
    if simulation.structured.get("passed") or failed_at is None:
        _say("expected the buggy design to fail its testbench; stopping")
        return 1

    _say("\n# 3. The waveform around the failure, as transitions instead of a VCD file")
    wave = session.call(
        "summarize_waveform",
        {
            "workspace": workspace,
            "vcd_file": simulation.structured["vcd_files"][0],
            "signals": ["counter_tb.en", "counter_tb.count"],
            "around": failed_at,
            "before": 25000,
            "after": 0,
        },
        ("timescale", "window_start", "window_end", "signals"),
    )
    _say(
        f"   (the VCD file is {wave.structured['vcd_bytes']} bytes; "
        f"this summary is {len(json.dumps(wave.structured, separators=(',', ':')))} bytes)"
    )

    _say("\n# 4. The fix: count only when enabled")
    session.call(
        "write_source",
        {"workspace": workspace, "path": "counter.v", "content": good},
        ("path", "bytes_written"),
    )
    session.call(
        "lint", {"workspace": workspace, "files": ["counter.v"]}, ("clean", "errors", "warnings")
    )
    fixed = session.call(
        "simulate",
        {"workspace": workspace, "files": ["counter.v", "counter_tb.v"], "top": "counter_tb"},
        ("passed", "failure_count", "finish_time", "time_unit"),
    )
    if not fixed.structured.get("passed"):
        _say("the reference counter failed its testbench; stopping")
        return 1

    _say("\n# 5. Synthesis and place-and-route for an iCE40 HX1K")
    synthesis = session.call(
        "synthesize",
        {"workspace": workspace, "files": ["counter.v"], "top": "counter", "target": "ice40"},
        ("luts", "flip_flops", "carries", "brams", "netlist"),
    )
    routed = session.call(
        "place_and_route",
        {
            "workspace": workspace,
            "netlist": synthesis.structured["netlist"],
            "device": "hx1k",
            "package": "tq144",
            "constraints": "counter_icestick.pcf",
            "target_frequency_mhz": 100,
        },
        ("timing_met", "max_frequency_mhz", "failing_paths", "routed_design"),
    )
    cells = next(
        (
            row
            for row in routed.structured.get("utilisation", [])
            if row["resource"] == "ICESTORM_LC"
        ),
        None,
    )
    if cells is not None:
        _say(f"   logic cells: {cells['used']}/{cells['available']} ({cells['percent']}%)")
    log = client.read_text(routed.structured["log_uri"])
    structured_size = len(json.dumps(routed.structured, separators=(",", ":")))
    _say(
        f"-> resources/read {routed.structured['log_uri'].split('/logs/')[0][:22]}.../logs/"
        f"{routed.structured['job_id']}\n<- {len(log.encode())} bytes of nextpnr log "
        f"(the structured result above was {structured_size} bytes)"
    )

    _say("\n# 6. Bitstream")
    if "icepack" in missing:
        _say("icepack is not installed; skipping pack_bitstream")
    else:
        session.call(
            "pack_bitstream",
            {"workspace": workspace, "routed_design": routed.structured["routed_design"]},
            ("bitstream", "size_bytes", "sha256"),
        )

    _say(
        f"\nDone: {session.calls} tool calls, {session.result_bytes} bytes of structured results "
        "in total."
    )
    return 0
