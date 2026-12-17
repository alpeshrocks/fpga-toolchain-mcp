"""stdio for a server that speaks revision 2026-07-28 and nothing older.

The SDK lets the first request on a stdio connection choose the protocol era
for the life of that connection. A client that opens with the old `initialize`
handshake therefore locks the connection into the old era, and when it retries
with a 2026-07-28 request, as the specification tells it to after an
"unsupported version" error, the retry is refused. With legacy compatibility
off, this module answers old-era requests itself, before the SDK sees them, so
the first request the SDK sees is always a modern one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage
from mcp_types import (
    INVALID_PARAMS,
    PROTOCOL_VERSION_META_KEY,
    UNSUPPORTED_PROTOCOL_VERSION,
    ErrorData,
    JSONRPCError,
    JSONRPCMessage,
    JSONRPCRequest,
)

from fpga_mcp import PROTOCOL_VERSION


def has_envelope(params: Mapping[str, Any] | None) -> bool:
    meta = params.get("_meta") if params else None
    return isinstance(meta, Mapping) and PROTOCOL_VERSION_META_KEY in meta


def refusal(message: JSONRPCMessage) -> JSONRPCError | None:
    """The error for a request from the handshake era, or None for anything else."""
    if not isinstance(message, JSONRPCRequest):
        return None
    if message.method == "initialize":
        requested = str((message.params or {}).get("protocolVersion", ""))
        error = ErrorData(
            code=UNSUPPORTED_PROTOCOL_VERSION,
            message="Unsupported protocol version",
            data={"supported": [PROTOCOL_VERSION], "requested": requested},
        )
    elif not has_envelope(message.params):
        error = ErrorData(
            code=INVALID_PARAMS,
            message=f"params._meta must carry '{PROTOCOL_VERSION_META_KEY}'; "
            f"this server speaks protocol revision {PROTOCOL_VERSION} only",
        )
    else:
        return None
    return JSONRPCError(jsonrpc="2.0", id=message.id, error=error)


async def serve_modern_only(server: MCPServer[None]) -> None:
    """Serve stdio, refusing handshake-era requests without giving up the connection."""
    # The SDK exposes no public way to run its low-level server over caller-supplied
    # streams from an MCPServer; the dependency is pinned and this path is tested.
    lowlevel = server._lowlevel_server
    async with stdio_server() as (read_stream, write_stream):
        forward, filtered = anyio.create_memory_object_stream[SessionMessage | Exception](0)

        async def gate() -> None:
            async with forward:
                async for item in read_stream:
                    refused = refusal(item.message) if isinstance(item, SessionMessage) else None
                    try:
                        if refused is None:
                            await forward.send(item)
                        else:
                            await write_stream.send(SessionMessage(refused))
                    except (anyio.BrokenResourceError, anyio.ClosedResourceError):
                        return

        async with anyio.create_task_group() as group:
            group.start_soon(gate)
            await lowlevel.run(filtered, write_stream, lowlevel.create_initialization_options())
            group.cancel_scope.cancel()
