"""Streamable HTTP transport: the SDK's ASGI app behind a modern-only gate.

The SDK serves two protocol eras on one endpoint. A POST without an
`MCP-Protocol-Version` header, or with a handshake-era version, is handled
with the older session-based semantics, and a GET opens a long-lived
server-to-client stream. This server is stateless and implements revision
2026-07-28 only, so by default it refuses those requests itself, the way the
specification tells a modern-only server to: 405 for GET and DELETE, a
protocol error for a missing or unsupported version.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import HEADER_MISMATCH, UNSUPPORTED_PROTOCOL_VERSION
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fpga_mcp import PROTOCOL_VERSION

MCP_PATH = "/mcp"
MAX_BODY_BYTES = 4 * 1024 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


async def _send_json(
    send: Send, status: int, body: dict[str, Any], headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    payload = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
                *(headers or []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def _error(request_id: object, code: int, message: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message, "data": data},
    }


class ModernOnlyGate:
    """ASGI middleware that admits only revision 2026-07-28 traffic to the MCP endpoint."""

    def __init__(self, app: ASGIApp, *, path: str = MCP_PATH) -> None:
        self._app = app
        self._path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].rstrip("/") != self._path:
            await self._app(scope, receive, send)
            return
        method = scope["method"]
        if method in ("GET", "DELETE"):
            # No standalone stream and no session to end in a stateless server.
            await _send_json(
                send,
                405,
                {"error": "method_not_allowed", "error_description": "Use POST"},
                [(b"allow", b"POST")],
            )
            return
        if method != "POST":
            await self._app(scope, receive, send)
            return

        headers = {name.lower(): value for name, value in scope["headers"]}
        version = headers.get(b"mcp-protocol-version", b"").decode("latin-1").strip()
        if version == PROTOCOL_VERSION:
            await self._app(scope, receive, send)
            return

        # The request is refused, but the error should still carry its id.
        request_id = _request_id(await _read_body(receive))
        if not version:
            await _send_json(
                send,
                400,
                _error(
                    request_id,
                    HEADER_MISMATCH,
                    "Missing required MCP-Protocol-Version header",
                    {"header": "MCP-Protocol-Version", "supported": [PROTOCOL_VERSION]},
                ),
            )
            return
        await _send_json(
            send,
            400,
            _error(
                request_id,
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                {"supported": [PROTOCOL_VERSION], "requested": version},
            ),
        )


async def _read_body(receive: Receive) -> bytes:
    """Read the request body, up to the size limit."""
    chunks: list[bytes] = []
    size = 0
    while True:
        message: Message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size <= MAX_BODY_BYTES:
            chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def _request_id(body: bytes) -> object:
    try:
        document = json.loads(body)
    except ValueError:
        return None
    if isinstance(document, dict):
        request_id = document.get("id")
        if isinstance(request_id, str | int) and not isinstance(request_id, bool):
            return request_id
    return None


def transport_security(
    host: str, port: int, allowed_origins: list[str]
) -> TransportSecuritySettings:
    """Host and Origin validation, which is what defeats DNS rebinding.

    On a loopback bind only loopback names are accepted. On any other bind the
    operator must list the origins and the server accepts its own host name.
    """
    if host in LOOPBACK_HOSTS:
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=[
                "http://127.0.0.1:*",
                "http://localhost:*",
                "http://[::1]:*",
                *allowed_origins,
            ],
        )
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{host}:{port}", f"{host}:*", host],
        allowed_origins=allowed_origins,
    )


def build_http_app(
    server: MCPServer[None],
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    allowed_origins: list[str] | None = None,
    legacy_compat: bool = False,
) -> ASGIApp:
    """The ASGI application for `fpga-mcp serve --transport http`.

    Stateless: no session id is issued or expected, so any replica that shares
    the workspace root can answer any request. Responses are SSE when the
    handler emits progress and plain JSON otherwise.
    """
    app: ASGIApp = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=False,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=transport_security(host, port, allowed_origins or []),
        host=host,
    )
    return app if legacy_compat else ModernOnlyGate(app)
