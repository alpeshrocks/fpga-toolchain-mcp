"""What the Streamable HTTP transport adds: headers, status codes, streams and origins."""

from __future__ import annotations

import base64
import http.client
import json
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from fpga_mcp import PROTOCOL_VERSION
from fpga_mcp.client import (
    HttpTransport,
    McpClient,
    TransportError,
    encode_header_value,
    http_client,
)
from tests.conftest import http_server, needs
from tests.test_conformance import (
    children,
    load_counter,
    routing_arguments,
    start_runaway,
    wait_until,
)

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


@pytest.fixture
def web(http_url: str) -> McpClient:
    return http_client(http_url, timeout=60)


def transport(client: McpClient) -> HttpTransport:
    assert isinstance(client.transport, HttpTransport)
    return client.transport


def post(
    client: McpClient,
    message: dict[str, Any] | bytes,
    *,
    drop: tuple[str, ...] = (),
    **headers: str,
) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
    """POST with the right headers, minus `drop`, plus overrides. Returns status, body, headers."""
    carrier = transport(client)
    if isinstance(message, bytes):
        body, built = message, carrier.headers_for({"method": "tools/list"})
    else:
        body, built = json.dumps(message).encode(), carrier.headers_for(message)
    for name in drop:
        built.pop(name, None)
    built.update({name.replace("_", "-"): value for name, value in headers.items()})
    exchange, messages, _ = carrier.post(body, built, timeout=30)
    return exchange.status, (messages[0] if messages else None), exchange.headers


def plain(url: str, method: str, path: str | None = None) -> tuple[int, dict[str, str], str]:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname or "", parts.port or 80, timeout=10)
    try:
        connection.request(method, path or parts.path)
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read().decode()
    finally:
        connection.close()


def test_a_request_is_one_post_answered_with_json_and_no_session(web: McpClient) -> None:
    status, body, headers = post(web, web.build("server/discover", request_id=5))
    assert status == 200
    assert headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in headers
    assert body is not None
    assert body["id"] == 5
    assert body["result"]["supportedVersions"] == [PROTOCOL_VERSION]


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_get_and_delete_are_not_allowed(http_url: str, method: str) -> None:
    status, headers, _ = plain(http_url, method)
    assert status == 405
    assert headers["allow"] == "POST"


def test_a_missing_version_header_is_a_header_mismatch(web: McpClient) -> None:
    message = web.build("tools/list", request_id=31)
    status, body, _ = post(web, message, drop=("MCP-Protocol-Version",))
    assert status == 400
    assert body is not None
    assert body["id"] == 31
    assert body["error"]["code"] == -32020
    assert body["error"]["data"]["supported"] == [PROTOCOL_VERSION]


def test_an_unsupported_version_header_names_the_supported_revision(web: McpClient) -> None:
    message = web.build("tools/list", request_id="v")
    status, body, _ = post(web, message, MCP_Protocol_Version="2025-11-25")
    assert status == 400
    assert body is not None
    assert body["id"] == "v"
    assert body["error"]["code"] == -32022
    assert body["error"]["data"] == {"supported": [PROTOCOL_VERSION], "requested": "2025-11-25"}


def test_the_legacy_handshake_is_refused_over_http(web: McpClient) -> None:
    status, body, _ = post(web, LEGACY_INITIALIZE, drop=("MCP-Protocol-Version", "Mcp-Method"))
    assert status == 400
    assert body is not None
    assert body["error"]["code"] == -32020
    # Stamping the new version on the header does not make a handshake acceptable:
    # the body still has no envelope.
    status, body, _ = post(web, LEGACY_INITIALIZE)
    assert status == 400
    assert body is not None
    assert body["error"]["code"] in (-32602, -32022)


@pytest.mark.parametrize(
    ("drop", "override"),
    [
        (("Mcp-Method",), {}),
        ((), {"Mcp_Method": "tools/list"}),
        (("Mcp-Name",), {}),
        ((), {"Mcp_Name": "lint"}),
    ],
    ids=["no-method", "wrong-method", "no-name", "wrong-name"],
)
def test_routing_headers_must_match_the_body(
    web: McpClient, drop: tuple[str, ...], override: dict[str, str]
) -> None:
    message = web.build("tools/call", {"name": "create_workspace", "arguments": {}}, request_id=9)
    status, body, _ = post(web, message, drop=drop, **override)
    assert status == 400
    assert body is not None
    assert body["error"]["code"] == -32020


def test_the_version_header_must_match_the_version_in_the_body(web: McpClient) -> None:
    message = web.build("tools/list", request_id=10)
    message["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = "2025-11-25"
    status, body, _ = post(web, message)
    assert status == 400
    assert body is not None
    assert body["error"]["code"] in (-32020, -32022)


def test_a_name_that_is_not_plain_ascii_travels_base64_encoded(web: McpClient) -> None:
    uri = "fpga://workspace/ws_" + "0" * 32 + "/files/größe.v"
    encoded = encode_header_value(uri)
    assert encoded.startswith("=?base64?")
    assert encoded.endswith("?=")
    assert base64.b64decode(encoded[9:-2]).decode() == uri
    assert encode_header_value("plain-name") == "plain-name"
    message = web.build("resources/read", {"uri": uri}, request_id=11)
    status, body, _ = post(web, message)
    # The header matched the body, so the request was routed and failed on its merits.
    assert body is not None
    assert body["error"]["code"] == -32602
    assert status in (200, 400, 404)


def test_a_notification_is_accepted_with_202_and_no_body(web: McpClient) -> None:
    notification = {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": 424242},
    }
    status, body, _ = post(web, notification)
    assert status == 202
    assert body is None


def test_a_body_that_is_not_json_is_a_parse_error(web: McpClient) -> None:
    status, body, _ = post(web, b"{not json")
    assert status == 400
    assert body is not None
    assert body["error"]["code"] == -32700


@pytest.mark.parametrize("origin", ["http://evil.example", "https://127.0.0.1.evil.example"])
def test_a_foreign_origin_is_refused(web: McpClient, origin: str) -> None:
    status, _, _ = post(web, web.build("server/discover"), Origin=origin)
    assert status == 403


def test_a_loopback_origin_and_an_absent_origin_are_accepted(web: McpClient) -> None:
    assert post(web, web.build("server/discover"), Origin="http://localhost:5173")[0] == 200
    assert post(web, web.build("server/discover"))[0] == 200


def test_a_foreign_host_header_is_refused(web: McpClient) -> None:
    """DNS rebinding: the browser connects to loopback but names the attacker's host."""
    status, _, _ = post(web, web.build("server/discover"), Host="attacker.example")
    assert status in (400, 403, 421)


def test_an_operator_listed_origin_is_accepted(tmp_path: Path) -> None:
    with http_server(tmp_path / "root", "--allowed-origin", "https://app.example") as (url, _):
        client = http_client(url)
        assert post(client, client.build("server/discover"), Origin="https://app.example")[0] == 200
        assert (
            post(client, client.build("server/discover"), Origin="https://other.example")[0] == 403
        )


def test_a_stale_session_header_is_ignored(web: McpClient) -> None:
    status, body, headers = post(web, web.build("tools/list"), Mcp_Session_Id="left-over")
    assert status == 200
    assert body is not None
    assert len(body["result"]["tools"]) == 11
    assert "mcp-session-id" not in headers


def test_another_path_is_not_the_endpoint(http_url: str) -> None:
    assert plain(http_url, "GET", "/")[0] == 404
    assert plain(http_url, "GET", "/mcp/extra")[0] == 404


def test_an_oversized_body_is_refused(web: McpClient) -> None:
    message = web.build(
        "tools/call",
        {
            "name": "write_source",
            "arguments": {"workspace": "ws_" + "0" * 32, "path": "a.v", "content": "x" * 5_000_000},
        },
    )
    try:
        status, _, _ = post(web, message)
    except TransportError:
        return  # the server closed the connection while the body was still being sent
    assert status == 413


def test_with_legacy_compatibility_on_the_handshake_is_served(tmp_path: Path) -> None:
    with http_server(tmp_path / "root", "--legacy-compat") as (url, _):
        client = http_client(url)
        status, body, _ = post(
            client, LEGACY_INITIALIZE, drop=("MCP-Protocol-Version", "Mcp-Method")
        )
        assert status == 200
        assert body is not None
        assert body["result"]["protocolVersion"] == "2025-11-25"
        assert client.discover()["supportedVersions"] == [PROTOCOL_VERSION]


def test_binding_a_public_address_without_authorisation_is_refused(tmp_path: Path) -> None:
    with (
        pytest.raises(RuntimeError, match="server exited with 2"),
        http_server(tmp_path / "root", "--host", "0.0.0.0"),
    ):
        pytest.fail("the server must not start")


@pytest.mark.toolchain
def test_progress_arrives_as_an_event_stream_before_the_result(web: McpClient) -> None:
    arguments = routing_arguments(web, load_counter(web))
    message = web.build(
        "tools/call",
        {"name": "place_and_route", "arguments": arguments},
        request_id=77,
        progress_token="pnr-77",
    )
    carrier = transport(web)
    exchange, messages, _ = carrier.post(
        json.dumps(message).encode(), carrier.headers_for(message), timeout=120
    )
    assert exchange.status == 200
    assert exchange.content_type.startswith("text/event-stream")
    methods = [item.get("method") for item in messages[:-1]]
    assert methods
    assert set(methods) == {"notifications/progress"}
    assert all(item["params"]["progressToken"] == "pnr-77" for item in messages[:-1])
    assert messages[-1]["id"] == 77
    assert messages[-1]["result"]["structuredContent"]["timing_met"] is True


@pytest.mark.toolchain
@needs("vvp")
def test_closing_the_response_stream_cancels_the_job(tmp_path: Path) -> None:
    with http_server(tmp_path / "root") as (url, process):
        client = http_client(url, timeout=60)
        workspace = start_runaway(client)
        failures: list[BaseException] = []

        def call() -> None:
            try:
                arguments = {"workspace": workspace, "files": ["runaway_tb.v"], "top": "runaway_tb"}
                client.call_tool("simulate", arguments, request_id=555, timeout=60)
            except TransportError as exc:
                failures.append(exc)

        thread = threading.Thread(target=call)
        thread.start()
        assert wait_until(lambda: bool(children(process.pid, "vvp"))), (
            "the simulation never started"
        )
        assert transport(client).abort(555)
        assert wait_until(lambda: not children(process.pid, "vvp")), "the simulator kept running"
        thread.join(timeout=30)
        assert failures, "the aborted call should fail on the client"
        assert client.discover()["supportedVersions"] == [PROTOCOL_VERSION]
