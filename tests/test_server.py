"""The MCP adaptation layer, in process: result wrapping, argument models, gates."""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp_types import JSONRPCNotification, JSONRPCRequest
from pydantic import ValidationError

from fpga_mcp import PROTOCOL_VERSION, tools
from fpga_mcp.config import Settings
from fpga_mcp.http import LOOPBACK_HOSTS, ModernOnlyGate, _request_id, transport_security
from fpga_mcp.models import LintResult, ToolError
from fpga_mcp.server import (
    TASK_TOOLS,
    TOOL_NAMES,
    ModernOnlyMiddleware,
    PlaceRouteArguments,
    ProveArguments,
    UnknownToolMiddleware,
    build_server,
    task_tools,
    to_call_result,
    to_wire,
)
from fpga_mcp.stdio import has_envelope, refusal
from fpga_mcp.tools.common import ToolContext

META = {"io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION}


def test_a_result_is_wrapped_as_structured_content_and_matching_text() -> None:
    model = LintResult(ok=True, tool="lint", clean=True, job_id="lint-0123456789ab")
    wrapped = to_call_result(model)
    assert wrapped.is_error is False
    assert wrapped.structured_content == {
        "ok": True,
        "tool": "lint",
        "job_id": "lint-0123456789ab",
        "cancelled": False,
        "clean": True,
        "errors": 0,
        "warnings": 0,
        "diagnostics": [],
        "truncated": False,
    }
    assert json.loads(wrapped.content[0].text) == wrapped.structured_content  # type: ignore[union-attr]
    # Unset optional fields are left out instead of being sent as nulls.
    assert "log_uri" not in (wrapped.structured_content or {})


def test_a_failed_result_is_marked_as_an_error_for_the_model() -> None:
    error = ToolError(code="invalid_path", message="path '../x' is not valid")
    wire = to_wire(LintResult(ok=False, tool="lint", error=error))
    assert wire["isError"] is True
    assert wire["structuredContent"]["error"] == {
        "code": "invalid_path",
        "message": "path '../x' is not valid",
    }
    assert wire["content"][0]["type"] == "text"


@pytest.mark.parametrize(
    ("model", "function"),
    [(PlaceRouteArguments, tools.place_and_route), (ProveArguments, tools.prove)],
)
def test_task_argument_models_match_the_tool_signatures(model: Any, function: Any) -> None:
    """A call that becomes a task is validated by these models; they must not drift."""
    parameters = [
        parameter
        for name, parameter in inspect.signature(function).parameters.items()
        if name != "ctx" and parameter.kind is not inspect.Parameter.KEYWORD_ONLY
    ]
    assert [parameter.name for parameter in parameters] == list(model.model_fields)
    for parameter in parameters:
        field = model.model_fields[parameter.name]
        if parameter.default is inspect.Parameter.empty:
            assert field.is_required(), parameter.name
        else:
            assert field.default == parameter.default, parameter.name


def test_task_argument_models_reject_unknown_and_missing_arguments() -> None:
    with pytest.raises(ValidationError):
        PlaceRouteArguments.model_validate({"workspace": "ws", "netlist": "n.json"})
    with pytest.raises(ValidationError):
        ProveArguments.model_validate(
            {"workspace": "ws", "files": ["a.sv"], "top": "a", "engine": "z3"}
        )


def test_every_task_tool_is_a_tool(ctx: ToolContext) -> None:
    assert set(TASK_TOOLS) <= set(TOOL_NAMES)
    assert sorted(task_tools(ctx)) == sorted(TASK_TOOLS)


def test_task_work_returns_the_same_wire_result_as_a_blocking_call(
    ctx: ToolContext, workspace: str
) -> None:
    prepare = task_tools(ctx)["place_and_route"]
    with pytest.raises(ValidationError):
        prepare({"workspace": workspace})
    work = prepare(
        {"workspace": workspace, "netlist": "build/none.json", "device": "hx1k", "package": "tq144"}
    )
    messages: list[str] = []
    result = work(threading.Event(), messages.append)
    assert result["isError"] is True
    assert result["structuredContent"]["tool"] == "place_and_route"
    assert result["structuredContent"]["ok"] is False


def test_the_server_builds_without_reading_the_environment(settings: Settings) -> None:
    server = build_server(settings)
    assert server.name == "fpga-toolchain-mcp"
    assert "create_workspace" in (server.instructions or "")
    assert not (settings.root / ".tasks").exists()


class FakeContext:
    def __init__(self, method: str, params: Any) -> None:
        self.method = method
        self.params = params


async def passed_through(_: Any) -> dict[str, Any]:
    return {"reached": True}


def test_the_handshake_is_refused_by_the_modern_only_middleware() -> None:
    middleware = ModernOnlyMiddleware()
    context: Any = FakeContext("initialize", {"protocolVersion": "2025-06-18"})
    with pytest.raises(MCPError) as caught:
        asyncio.run(middleware(context, passed_through))
    assert caught.value.error.code == -32022
    assert caught.value.error.data == {"supported": [PROTOCOL_VERSION], "requested": "2025-06-18"}
    other: Any = FakeContext("tools/list", {})
    assert asyncio.run(middleware(other, passed_through)) == {"reached": True}


def test_an_unknown_tool_is_refused_before_the_sdk_sees_it() -> None:
    middleware = UnknownToolMiddleware()
    unknown: Any = FakeContext("tools/call", {"name": "rm_rf" + "x" * 200, "arguments": {}})
    with pytest.raises(MCPError) as caught:
        asyncio.run(middleware(unknown, passed_through))
    assert caught.value.error.code == -32602
    assert len(caught.value.error.message) < 100
    known: Any = FakeContext("tools/call", {"name": "lint", "arguments": {}})
    assert asyncio.run(middleware(known, passed_through)) == {"reached": True}
    listing: Any = FakeContext("tools/list", None)
    assert asyncio.run(middleware(listing, passed_through)) == {"reached": True}


def request(method: str, params: dict[str, Any] | None, request_id: Any = 1) -> JSONRPCRequest:
    return JSONRPCRequest(jsonrpc="2.0", id=request_id, method=method, params=params)


def test_the_stdio_gate_refuses_only_handshake_era_requests() -> None:
    handshake = refusal(request("initialize", {"protocolVersion": "2025-11-25"}, "init"))
    assert handshake is not None
    assert handshake.id == "init"
    assert handshake.error.code == -32022
    assert handshake.error.data == {"supported": [PROTOCOL_VERSION], "requested": "2025-11-25"}
    # Stamping the envelope on a handshake does not make it a 2026 request.
    assert refusal(request("initialize", {"_meta": META})) is not None

    bare = refusal(request("tools/list", {}))
    assert bare is not None
    assert bare.error.code == -32602
    assert refusal(request("tools/list", None)) is not None
    assert refusal(request("tools/list", {"_meta": {"progressToken": 1}})) is not None

    assert refusal(request("tools/list", {"_meta": META})) is None
    notification = JSONRPCNotification(jsonrpc="2.0", method="notifications/cancelled", params={})
    assert refusal(notification) is None
    assert has_envelope({"_meta": META})
    assert not has_envelope({"_meta": "x"})


def test_loopback_binds_accept_only_loopback_hosts_and_origins() -> None:
    for host in LOOPBACK_HOSTS:
        security = transport_security(host, 8000, ["https://app.example"])
        assert security.enable_dns_rebinding_protection
        assert "127.0.0.1:*" in security.allowed_hosts
        assert "https://app.example" in security.allowed_origins
        assert "http://localhost:*" in security.allowed_origins
    public = transport_security("mcp.example.org", 443, ["https://app.example"])
    assert public.allowed_origins == ["https://app.example"]
    assert "mcp.example.org:443" in public.allowed_hosts
    assert not any("127.0.0.1" in host for host in public.allowed_hosts)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"id": 7}', 7),
        (b'{"id": "abc"}', "abc"),
        (b'{"id": true}', None),
        (b'{"id": [1]}', None),
        (b"[1, 2]", None),
        (b"not json", None),
        (b"", None),
    ],
)
def test_the_gate_echoes_only_a_well_formed_request_id(body: bytes, expected: object) -> None:
    assert _request_id(body) == expected


def run_gate(method: str, headers: list[tuple[bytes, bytes]], path: str = "/mcp") -> dict[str, Any]:
    """Drive the ASGI gate directly and report what it did."""
    seen: dict[str, Any] = {"forwarded": False, "status": None, "body": b""}

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen["forwarded"] = True

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b'{"id": 3}', "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]
            seen["headers"] = dict(message["headers"])
        else:
            seen["body"] += message.get("body", b"")

    scope = {"type": "http", "method": method, "path": path, "headers": headers}
    asyncio.run(ModernOnlyGate(app)(scope, receive, send))
    return seen


def test_the_http_gate_admits_only_modern_posts_to_the_endpoint() -> None:
    version = (b"mcp-protocol-version", PROTOCOL_VERSION.encode())
    assert run_gate("POST", [version])["forwarded"]
    assert run_gate("POST", [version], path="/mcp/")["forwarded"]
    # Other paths (the metadata document, for one) are not this gate's business.
    assert run_gate("GET", [], path="/.well-known/oauth-protected-resource/mcp")["forwarded"]

    get = run_gate("GET", [])
    assert (get["forwarded"], get["status"]) == (False, 405)
    assert get["headers"][b"allow"] == b"POST"

    missing = run_gate("POST", [])
    assert (missing["forwarded"], missing["status"]) == (False, 400)
    body = json.loads(missing["body"])
    assert body["id"] == 3
    assert body["error"]["code"] == -32020

    old = run_gate("POST", [(b"mcp-protocol-version", b"2025-11-25")])
    assert json.loads(old["body"])["error"]["code"] == -32022
    assert json.loads(old["body"])["error"]["data"]["requested"] == "2025-11-25"
