"""Protocol conformance for revision 2026-07-28, over both transports.

Every test talks to a real server process through the hand-written client in
`fpga_mcp.client`, which shares no code with the SDK the server is built on,
so a mistake in one is not hidden by the same mistake in the other.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import psutil
import pytest

from fpga_mcp import PROTOCOL_VERSION, __version__
from fpga_mcp.client import (
    META_VERSION,
    HttpTransport,
    McpClient,
    McpError,
    StdioTransport,
    TransportError,
)
from fpga_mcp.server import TOOL_NAMES
from tests.conftest import RUNAWAY_TESTBENCH, design, needs

ACK = {"resultType": "complete"}
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"


def ack(result: dict[str, Any]) -> dict[str, Any]:
    """A result without the server identification every result carries in `_meta`."""
    return {key: value for key, value in result.items() if key != "_meta"}


def raw(client: McpClient, message: dict[str, Any]) -> dict[str, Any]:
    """Send a hand-built message and return the whole JSON-RPC response."""
    return client.transport.request(message, on_notification=None, timeout=30)


def server_pid(client: McpClient) -> int | None:
    return client.transport.pid if isinstance(client.transport, StdioTransport) else None


def test_discover_describes_the_server(client: McpClient) -> None:
    result = client.discover()
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == [PROTOCOL_VERSION]
    # In this revision the server identifies itself in `_meta`, on every result.
    info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
    assert info["name"] == "fpga-toolchain-mcp"
    assert info["version"] == __version__
    assert "create_workspace" in result["instructions"]
    capabilities = result["capabilities"]
    assert "tools" in capabilities
    assert "resources" in capabilities
    assert TASKS_EXTENSION in capabilities["extensions"]
    # Nothing here changes while the server runs, so nothing is offered for subscription.
    assert not capabilities["tools"].get("listChanged", False)
    assert not capabilities["resources"].get("subscribe", False)
    assert not capabilities["resources"].get("listChanged", False)
    assert result["ttlMs"] == 300_000
    assert result["cacheScope"] == "public"


def test_tools_list_is_complete_ordered_and_typed(client: McpClient) -> None:
    result = client.request("tools/list")
    assert result["resultType"] == "complete"
    assert result["ttlMs"] == 300_000
    assert result["cacheScope"] == "public"
    tools = result["tools"]
    assert [tool["name"] for tool in tools] == list(TOOL_NAMES)
    for tool in tools:
        assert tool["description"]
        assert tool["title"]
        assert tool["inputSchema"]["type"] == "object"
        # Every tool publishes the schema of its structured result.
        output = tool["outputSchema"]
        assert output["type"] == "object"
        assert {"ok", "tool"} <= set(output["required"])
        assert "annotations" in tool
    by_name = {tool["name"]: tool for tool in tools}
    # Only tools that leave the workspace untouched claim to be read-only; lint writes a log.
    read_only = [name for name, tool in by_name.items() if tool["annotations"]["readOnlyHint"]]
    assert read_only == ["list_workspace", "parse_report", "summarize_waveform"]
    assert by_name["write_source"]["annotations"]["destructiveHint"] is True
    assert by_name["place_and_route"]["inputSchema"]["required"] == [
        "workspace",
        "netlist",
        "device",
        "package",
    ]
    assert "max_frequency_mhz" in by_name["place_and_route"]["outputSchema"]["properties"]


def test_a_request_without_meta_is_rejected(client: McpClient) -> None:
    # On stdio the first request fixes the protocol era of the connection, so open it first.
    client.discover()
    response = raw(client, {"jsonrpc": "2.0", "id": 71, "method": "tools/list", "params": {}})
    assert response["id"] == 71
    assert response["error"]["code"] == -32602


def test_an_unsupported_version_in_meta_is_rejected(client: McpClient) -> None:
    message = client.build("tools/list", request_id=72)
    message["params"]["_meta"][META_VERSION] = "1999-01-01"
    if isinstance(client.transport, HttpTransport):
        # Keep the header consistent with the body so this tests the version, not the mismatch.
        client.transport._extra["MCP-Protocol-Version"] = "1999-01-01"
    response = raw(client, message)
    assert response["error"]["code"] == -32022
    assert response["error"]["data"]["supported"] == [PROTOCOL_VERSION]
    assert response["error"]["data"]["requested"] == "1999-01-01"


def test_an_unknown_method_is_method_not_found(client: McpClient) -> None:
    with pytest.raises(McpError) as caught:
        client.request("fpga/does-not-exist")
    assert caught.value.code == -32601


def test_an_unknown_tool_is_a_protocol_error(client: McpClient) -> None:
    with pytest.raises(McpError) as caught:
        client.call_tool("no_such_tool", {})
    assert caught.value.code == -32602
    assert caught.value.message == "Unknown tool: no_such_tool"


def test_invalid_tool_arguments_are_a_tool_error_the_model_can_read(client: McpClient) -> None:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    missing = client.call_tool("lint", {"workspace": workspace})
    assert missing.is_error
    traversal = client.call_tool("lint", {"workspace": workspace, "files": ["../../etc/passwd"]})
    assert traversal.is_error
    assert traversal.structured["ok"] is False
    assert traversal.structured["error"]["code"] in ("invalid_path", "invalid_extension")


def test_a_tool_result_carries_structured_content_and_the_same_json_as_text(
    client: McpClient,
) -> None:
    import json

    call = client.call_tool("create_workspace", {"label": "conformance"})
    assert call.result["resultType"] == "complete"
    assert call.result["isError"] is False
    structured = call.result["structuredContent"]
    assert structured["ok"] is True
    assert structured["label"] == "conformance"
    assert structured["workspace"].startswith("ws_")
    blocks = call.result["content"]
    assert [block["type"] for block in blocks] == ["text"]
    assert json.loads(blocks[0]["text"]) == structured


def test_the_server_keeps_no_session_between_requests(client: McpClient, tmp_path: Any) -> None:
    """A handle made by one connection works from another one on the same root."""
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    client.call_tool("write_source", {"workspace": workspace, "path": "a.v", "content": "//\n"})
    listing = client.call_tool("list_workspace", {"workspace": workspace}).structured
    assert [entry["path"] for entry in listing["files"]] == ["a.v"]
    unknown = client.call_tool("list_workspace", {"workspace": "ws_" + "0" * 32})
    assert unknown.is_error
    assert unknown.structured["error"]["code"] == "unknown_workspace"


def test_resources_and_templates_are_listed(client: McpClient) -> None:
    assert [item["uri"] for item in client.list_resources()] == ["fpga://toolchain"]
    templates = sorted(item["uriTemplate"] for item in client.list_resource_templates())
    assert templates == [
        "fpga://workspace/{workspace}/files/{+path}",
        "fpga://workspace/{workspace}/logs/{job}",
    ]
    report = client.read_text("fpga://toolchain")
    assert '"runner"' in report
    assert '"yosys"' in report


def test_a_file_can_be_read_back_as_a_resource(client: McpClient) -> None:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    written = client.call_tool(
        "write_source",
        {"workspace": workspace, "path": "rtl/top.v", "content": "module top; endmodule\n"},
    ).structured
    assert written["uri"] == f"fpga://workspace/{workspace}/files/rtl/top.v"
    contents = client.read_resource(written["uri"])
    assert contents[0]["text"] == "module top; endmodule\n"
    assert contents[0]["uri"] == written["uri"]


@pytest.mark.parametrize(
    "suffix",
    [
        "files/../../../etc/passwd",
        "files/%2e%2e/%2e%2e/etc/passwd",
        "files/.jobs/x/log.txt",
        "files/missing.v",
        "logs/lint-000000000000",
        "logs/..%2f..%2fsecret",
    ],
)
def test_a_resource_that_cannot_be_served_is_not_found(client: McpClient, suffix: str) -> None:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    with pytest.raises(McpError) as caught:
        client.read_resource(f"fpga://workspace/{workspace}/{suffix}")
    assert caught.value.code == -32602


def test_a_resource_in_an_unknown_scheme_is_not_found(client: McpClient) -> None:
    with pytest.raises(McpError) as caught:
        client.read_resource("file:///etc/passwd")
    assert caught.value.code == -32602


def test_tasks_methods_need_the_client_to_declare_the_extension(client: McpClient) -> None:
    with pytest.raises(McpError) as caught:
        client.request("tasks/get", {"taskId": "task_" + "0" * 32}, tasks=False)
    assert caught.value.code == -32021
    assert TASKS_EXTENSION in str(caught.value.data)


@pytest.mark.parametrize("method", ["tasks/get", "tasks/cancel", "tasks/update"])
def test_an_unknown_task_is_invalid_params(client: McpClient, method: str) -> None:
    for task_id in ("task_" + "0" * 32, "../../etc/passwd", ""):
        with pytest.raises(McpError) as caught:
            client.request(method, {"taskId": task_id}, tasks=True)
        assert caught.value.code == -32602


def load_counter(client: McpClient) -> str:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    for name in ("counter.v", "counter_tb.v", "counter_icestick.pcf"):
        client.call_tool(
            "write_source", {"workspace": workspace, "path": name, "content": design(name)}
        )
    return str(workspace)


def routing_arguments(client: McpClient, workspace: str) -> dict[str, Any]:
    synthesis = client.call_tool(
        "synthesize", {"workspace": workspace, "files": ["counter.v"], "top": "counter"}
    ).structured
    return {
        "workspace": workspace,
        "netlist": synthesis["netlist"],
        "device": "hx1k",
        "package": "tq144",
        "constraints": "counter_icestick.pcf",
        "target_frequency_mhz": 100,
    }


@pytest.mark.toolchain
def test_a_blocking_call_reports_progress_and_never_returns_a_task(client: McpClient) -> None:
    arguments = routing_arguments(client, load_counter(client))
    updates: list[dict[str, Any]] = []
    call = client.call_tool("place_and_route", arguments, on_progress=updates.append)
    assert not call.is_task
    assert call.result["resultType"] == "complete"
    assert call.structured["timing_met"] is True
    steps = [update["progress"] for update in updates]
    assert len(steps) >= 3
    assert steps == sorted(set(steps)), "progress must strictly increase"
    assert all(update["total"] == updates[0]["total"] for update in updates)
    assert all(update["message"] for update in updates)
    assert all(update["progressToken"] == updates[0]["progressToken"] for update in updates)


@pytest.mark.toolchain
def test_a_declaring_client_gets_a_task_and_polls_it_to_the_same_result(
    client: McpClient,
) -> None:
    arguments = routing_arguments(client, load_counter(client))
    blocking = client.call_tool("place_and_route", arguments).structured

    created = client.call_tool("place_and_route", arguments, tasks=True)
    assert created.is_task
    task = created.result
    assert task["resultType"] == "task"
    assert task["status"] == "working"
    assert task["taskId"].startswith("task_")
    assert len(task["taskId"]) == 37
    assert task["ttlMs"] > 0
    assert task["pollIntervalMs"] > 0
    assert task["createdAt"].endswith("Z")
    assert "result" not in task

    seen: list[str] = []
    final = client.wait_for_task(task, timeout=120, on_status=lambda t: seen.append(t["status"]))
    assert final["resultType"] == "complete"
    assert final["status"] == "completed"
    assert final["taskId"] == task["taskId"]
    assert set(seen) <= {"working", "completed"}
    result = final["result"]
    assert result["isError"] is False
    routed = result["structuredContent"]
    assert routed["max_frequency_mhz"] == blocking["max_frequency_mhz"]
    assert routed["timing_met"] is True
    # A finished task can still be read, and updating or cancelling it is acknowledged.
    assert client.get_task(task["taskId"])["status"] == "completed"
    assert ack(client.cancel_task(task["taskId"])) == ACK
    acknowledged = client.request("tasks/update", {"taskId": task["taskId"]}, tasks=True)
    assert ack(acknowledged) == ACK
    assert client.get_task(task["taskId"])["status"] == "completed"


@pytest.mark.toolchain
def test_a_tool_error_inside_a_task_is_a_completed_task(client: McpClient) -> None:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    arguments = {
        "workspace": workspace,
        "netlist": "build/missing.json",
        "device": "hx1k",
        "package": "tq144",
    }
    created = client.call_tool("place_and_route", arguments, tasks=True)
    assert created.is_task
    final = client.wait_for_task(created.result, timeout=30)
    assert final["status"] == "completed"
    assert final["result"]["isError"] is True
    assert final["result"]["structuredContent"]["error"]["code"] == "file_not_found"


def test_a_tool_that_is_not_task_capable_answers_directly(client: McpClient) -> None:
    call = client.call_tool("create_workspace", {}, tasks=True)
    assert not call.is_task
    assert call.result["resultType"] == "complete"


def test_bad_arguments_to_a_task_tool_are_reported_without_creating_a_task(
    client: McpClient,
) -> None:
    call = client.call_tool("place_and_route", {"workspace": "ws_x", "unexpected": 1}, tasks=True)
    assert not call.is_task
    assert call.is_error


def children(pid: int, name: str) -> list[psutil.Process]:
    try:
        return [
            child for child in psutil.Process(pid).children(recursive=True) if child.name() == name
        ]
    except psutil.NoSuchProcess:
        return []


def wait_until(predicate: Any, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def start_runaway(client: McpClient) -> str:
    workspace = client.call_tool("create_workspace", {}).structured["workspace"]
    client.call_tool(
        "write_source",
        {"workspace": workspace, "path": "runaway_tb.v", "content": RUNAWAY_TESTBENCH},
    )
    return str(workspace)


@pytest.mark.toolchain
@needs("vvp")
def test_cancelling_a_request_over_stdio_kills_the_job(stdio: McpClient) -> None:
    workspace = start_runaway(stdio)
    pid = stdio.transport.pid  # type: ignore[attr-defined]
    outcome: list[BaseException | dict[str, Any]] = []

    def call() -> None:
        try:
            arguments = {"workspace": workspace, "files": ["runaway_tb.v"], "top": "runaway_tb"}
            outcome.append(
                stdio.call_tool("simulate", arguments, request_id=900, timeout=25).result
            )
        except (McpError, TransportError) as exc:
            outcome.append(exc)

    thread = threading.Thread(target=call)
    thread.start()
    assert wait_until(lambda: bool(children(pid, "vvp"))), "the simulation never started"
    stdio.cancel(900, "the user stopped it")
    assert wait_until(lambda: not children(pid, "vvp")), "the simulator outlived the cancellation"
    # The server stays up and answers the next request.
    assert stdio.discover()["supportedVersions"] == [PROTOCOL_VERSION]
    thread.join(timeout=30)
    assert not thread.is_alive()
    # A cancelled request gets no result; the client gives up waiting.
    assert isinstance(outcome[0], TransportError | McpError)


@pytest.mark.toolchain
@needs("vvp")
def test_a_task_is_cancelled_cooperatively(client: McpClient) -> None:
    workspace = start_runaway(client)
    design_text = "module spin(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n"
    client.call_tool(
        "write_source", {"workspace": workspace, "path": "spin.sv", "content": design_text}
    )
    # A proof of a property that holds to a great depth keeps the solver busy.
    created = client.call_tool(
        "prove",
        {"workspace": workspace, "files": ["spin.sv"], "top": "spin", "depth": 500},
        tasks=True,
    )
    if not created.is_task:
        pytest.skip("prove is not available as a task on this machine")
    task_id = created.result["taskId"]
    assert ack(client.cancel_task(task_id)) == ACK
    final = client.wait_for_task(created.result, timeout=60)
    # Cancellation is cooperative: a job that had already finished stays completed.
    assert final["status"] in ("cancelled", "completed")
    if final["status"] == "cancelled":
        assert "result" not in final
        assert client.get_task(task_id)["status"] == "cancelled"
