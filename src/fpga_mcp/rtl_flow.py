"""Drive a real server over stdio on behalf of an evaluation agent.

Nothing here depends on the evaluation harness. `ToolSession` is the one place
that decides what an agent sees after a tool call, which is what the
structured-versus-raw comparison varies: the typed result the server designed,
or the tool's own log as a simpler server would have returned it.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fpga_mcp.client import McpClient, McpError, TransportError, stdio_client
from fpga_mcp.rtl_grading import TESTBENCH_FILE, TIMING_DEVICE, TIMING_PACKAGE
from fpga_mcp.validation import WRITABLE_EXTENSIONS, ValidationError, check_relative_path

ResultMode = Literal["structured", "raw"]
MAX_RESULT_CHARS = 20_000
CLIP_MARKER = "\n[... {dropped} characters omitted ...]\n"


@dataclass(frozen=True)
class CallRecord:
    tool: str
    arguments: dict[str, Any]
    result: str
    is_error: bool
    started_at: float
    latency_ms: float


def server_command(root: Path) -> list[str]:
    """Argument vector that starts this package's server on stdio."""
    return [sys.executable, "-m", "fpga_mcp", "serve", "--root", str(root)]


def clip(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    """Keep the head and the tail: tool logs put the banner first and the verdict last."""
    if len(text) <= limit:
        return text
    marker = CLIP_MARKER.format(dropped=len(text) - limit)
    head = limit // 4
    return text[:head] + marker + text[len(text) - (limit - head) :]


@dataclass
class ToolSession:
    """A recorded conversation with one server process."""

    client: McpClient
    results: ResultMode = "structured"
    timeout: float = 300.0
    records: list[CallRecord] = field(default_factory=list)

    @classmethod
    def start(
        cls, root: Path, *, results: ResultMode = "structured", timeout: float = 300.0
    ) -> ToolSession:
        client = stdio_client(server_command(root), timeout=timeout)
        return cls(client=client, results=results, timeout=timeout)

    def close(self) -> None:
        self.client.close()

    def tool_schemas(self) -> list[dict[str, Any]]:
        return self.client.list_tools()

    def call(self, name: str, arguments: Mapping[str, Any]) -> tuple[dict[str, Any], str, bool]:
        """Call a tool and record it.

        Returns the structured result, the text an agent is shown and whether
        the call failed. Protocol and transport errors become error text: an
        agent has to be able to read them and carry on.
        """
        started = time.time()
        clock = time.perf_counter()
        structured: dict[str, Any] = {}
        try:
            call = self.client.call_tool(name, arguments, timeout=self.timeout)
            structured = call.structured
            is_error = call.is_error
            text = self._shown(structured)
        except McpError as exc:
            text, is_error = f"protocol error {exc.code}: {exc.message}", True
        except TransportError as exc:
            text, is_error = f"transport error: {exc}", True
        self.records.append(
            CallRecord(
                tool=name,
                arguments=dict(arguments),
                result=text,
                is_error=is_error,
                started_at=started,
                latency_ms=(time.perf_counter() - clock) * 1000.0,
            )
        )
        return structured, text, is_error

    def _shown(self, structured: Mapping[str, Any]) -> str:
        compact = json.dumps(structured, separators=(",", ":"), ensure_ascii=False)
        log_uri = structured.get("log_uri")
        if self.results == "structured" or not isinstance(log_uri, str):
            return clip(compact)
        try:
            return clip(self.client.read_text(log_uri))
        except (McpError, TransportError):
            return clip(compact)

    def read_file(self, uri: str) -> str:
        return self.client.read_text(uri)


class FlowError(RuntimeError):
    """A step of the scripted reference flow did not do what it must."""


def apply_reference(
    session: ToolSession,
    *,
    file: str,
    content: str,
    top: str,
    testbench: str | None = None,
    testbench_top: str = "hidden_tb",
    timing_mhz: float | None = None,
) -> str:
    """Take a reference solution through the whole flow and return the file as the server holds it.

    This is the scripted ceiling for the evaluation suite: it has the answer
    and, when given, the hidden testbench. Its purpose is to prove that every
    task is solvable through the server, not to say anything about a model.
    """
    created, _, failed = session.call("create_workspace", {"label": top})
    if failed or not created.get("workspace"):
        raise FlowError("create_workspace failed")
    workspace = str(created["workspace"])
    written, text, failed = session.call(
        "write_source", {"workspace": workspace, "path": file, "content": content}
    )
    if failed:
        raise FlowError(f"write_source failed: {text}")
    session.call("lint", {"workspace": workspace, "files": [file], "top": top})
    if testbench is not None:
        session.call(
            "write_source", {"workspace": workspace, "path": TESTBENCH_FILE, "content": testbench}
        )
        session.call(
            "simulate",
            {"workspace": workspace, "files": [file, TESTBENCH_FILE], "top": testbench_top},
        )
    synthesis, _, failed = session.call(
        "synthesize", {"workspace": workspace, "files": [file], "top": top, "target": "ice40"}
    )
    netlist = synthesis.get("netlist")
    if timing_mhz is not None and not failed and isinstance(netlist, str):
        session.call(
            "place_and_route",
            {
                "workspace": workspace,
                "netlist": netlist,
                "device": TIMING_DEVICE,
                "package": TIMING_PACKAGE,
                "target_frequency_mhz": timing_mhz,
            },
        )
    return session.read_file(str(written["uri"]))


def write_local(workdir: Path, path: str, content: str) -> tuple[str, bool]:
    """The only tool of the no-server arm: put a file in the trial directory.

    It applies the same path and extension rules as the server's `write_source`
    so that the two arms differ in feedback, not in what may be written.
    """
    try:
        check_relative_path(path, extensions=WRITABLE_EXTENSIONS)
    except ValidationError as exc:
        return json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}), True
    base = workdir.resolve()
    target = (base / path).resolve()
    if base not in target.parents:
        message = f"path '{path}' leaves the working directory"
        return json.dumps({"ok": False, "error": {"code": "path_escape", "message": message}}), True
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    target.write_bytes(data)
    return json.dumps({"ok": True, "path": path, "bytes_written": len(data)}), False
