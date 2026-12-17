"""What the stdio transport adds: framing, lifecycle and the legacy handshake."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fpga_mcp import PROTOCOL_VERSION
from fpga_mcp.client import McpClient, StdioTransport, stdio_client
from tests.conftest import server_argv

LEGACY_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "old-client", "version": "1.0"},
    },
}


def transport(client: McpClient) -> StdioTransport:
    assert isinstance(client.transport, StdioTransport)
    return client.transport


def wait_for_unsolicited(client: McpClient, count: int = 1) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 10
    while len(transport(client).unsolicited) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return transport(client).unsolicited


def test_a_line_that_is_not_json_does_not_take_the_server_down(stdio: McpClient) -> None:
    """The SDK drops a line it cannot parse; there is no request id to answer.

    What matters for a long-lived local server is that the connection survives.
    """
    transport(stdio).send_raw(b"this is not json\n")
    transport(stdio).send_raw(b'{"jsonrpc": "2.0", "id": 1, "method": \n')
    assert stdio.discover()["supportedVersions"] == [PROTOCOL_VERSION]
    answers = transport(stdio).unsolicited
    assert all(answer.get("error", {}).get("code") == -32700 for answer in answers)


def test_stdout_carries_only_protocol_messages_and_stderr_stays_quiet(stdio: McpClient) -> None:
    stdio.discover()
    stdio.list_tools()
    workspace = stdio.call_tool("create_workspace", {}).structured["workspace"]
    stdio.call_tool("lint", {"workspace": workspace, "files": ["missing.v"]})
    stdio.close()
    assert transport(stdio).unsolicited == []
    assert transport(stdio).stderr_text == ""


def test_closing_stdin_ends_the_server_with_status_zero(stdio: McpClient) -> None:
    stdio.discover()
    stdio.close()
    assert transport(stdio).exit_code == 0


def test_a_notification_gets_no_response(stdio: McpClient) -> None:
    stdio.transport.notify(
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 12345}}
    )
    assert stdio.discover()["resultType"] == "complete"
    assert transport(stdio).unsolicited == []


def test_requests_are_answered_by_id_when_sent_back_to_back(stdio: McpClient) -> None:
    first = stdio.build("tools/list", request_id="a")
    second = stdio.build("server/discover", request_id="b")
    line = (json.dumps(first) + "\n" + json.dumps(second) + "\n").encode()
    transport(stdio).send_raw(line)
    answers = wait_for_unsolicited(stdio, 2)
    by_id = {answer["id"]: answer["result"] for answer in answers}
    assert set(by_id) == {"a", "b"}
    assert "tools" in by_id["a"]
    assert "supportedVersions" in by_id["b"]


def test_the_legacy_handshake_is_answered_by_default_on_stdio(stdio: McpClient) -> None:
    """Clients that predate the stateless revision open with `initialize`; local use keeps them
    working unless the operator turns that off."""
    response = stdio.transport.request(LEGACY_INITIALIZE, on_notification=None, timeout=20)
    assert response["result"]["protocolVersion"] == "2025-11-25"
    assert response["result"]["serverInfo"]["name"] == "fpga-toolchain-mcp"


@pytest.fixture
def strict(tmp_path: Path) -> Iterator[McpClient]:
    client = stdio_client(server_argv(tmp_path / "root", "--no-legacy-compat"), timeout=30)
    try:
        yield client
    finally:
        client.close()


def test_the_legacy_handshake_is_refused_when_compatibility_is_off(strict: McpClient) -> None:
    response = strict.transport.request(LEGACY_INITIALIZE, on_notification=None, timeout=20)
    assert response["id"] == 1
    assert response["error"]["code"] == -32022
    assert response["error"]["data"] == {
        "supported": [PROTOCOL_VERSION],
        "requested": "2025-11-25",
    }
    # A client that now retries with the supported revision, as the specification asks,
    # is served on the same connection.
    assert strict.discover()["supportedVersions"] == [PROTOCOL_VERSION]
    assert len(strict.list_tools()) == 11
    assert transport(strict).stderr_text == ""


def test_a_strict_server_refuses_a_request_without_the_envelope(strict: McpClient) -> None:
    message = {"jsonrpc": "2.0", "id": "old", "method": "tools/list", "params": {}}
    response = strict.transport.request(message, on_notification=None, timeout=20)
    assert response["id"] == "old"
    assert response["error"]["code"] == -32602
    assert "io.modelcontextprotocol/protocolVersion" in response["error"]["message"]
    workspace = strict.call_tool("create_workspace", {}).structured["workspace"]
    assert workspace.startswith("ws_")
    strict.close()
    assert transport(strict).exit_code == 0


def test_initialize_after_a_modern_request_is_refused(stdio: McpClient) -> None:
    stdio.discover()
    response = stdio.transport.request(LEGACY_INITIALIZE, on_notification=None, timeout=20)
    assert response["error"]["code"] == -32022
    assert PROTOCOL_VERSION in response["error"]["data"]["supported"]


@pytest.mark.parametrize("request_id", [0, 7, "abc", "0"])
def test_the_request_id_is_echoed_with_its_type(stdio: McpClient, request_id: object) -> None:
    message = stdio.build("server/discover", request_id=request_id)
    response = stdio.transport.request(message, on_notification=None, timeout=20)
    assert response["id"] == request_id
    assert type(response["id"]) is type(request_id)
    assert response["jsonrpc"] == "2.0"
