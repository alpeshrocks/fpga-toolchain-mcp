"""A small MCP client for revision 2026-07-28, written against the specification.

It exists so the demo, the conformance tests and the evaluation adapter talk
to the server over a real transport without sharing any code with it: the
server is built on the official SDK, this client is not, so a request the two
agree on has been checked against two independent readings of the protocol.

It is synchronous on purpose. A script that lints, simulates and synthesises
one design reads top to bottom, and a blocking call is what such a script
wants.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import queue
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from fpga_mcp import PROTOCOL_VERSION, __version__

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"

ProgressHandler = Callable[[dict[str, Any]], None]
_HEADER_SAFE = re.compile(r"^[\x21-\x7e](?:[\x20-\x7e\t]*[\x21-\x7e])?$")


class McpError(Exception):
    """A JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class TransportError(Exception):
    """The transport failed: the process died, the socket closed, or a timeout."""

    def __init__(self, message: str, *, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def encode_header_value(value: str) -> str:
    """Encode a routing-header value as the specification's value encoding requires."""
    plain = _HEADER_SAFE.fullmatch(value) is not None
    if plain and not (value.startswith("=?base64?") and value.endswith("?=")):
        return value
    return "=?base64?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def routing_name(method: str, params: Mapping[str, Any]) -> str | None:
    """The body value mirrored in the `Mcp-Name` header, if the method has one."""
    if method in ("tools/call", "prompts/get"):
        value = params.get("name")
    elif method == "resources/read":
        value = params.get("uri")
    elif method.startswith("tasks/"):
        value = params.get("taskId")
    else:
        value = None
    return value if isinstance(value, str) else None


class Transport(Protocol):
    def request(
        self,
        message: dict[str, Any],
        *,
        on_notification: ProgressHandler | None,
        timeout: float,
    ) -> dict[str, Any]:
        """Send one JSON-RPC request and return its response message."""

    def notify(self, message: dict[str, Any]) -> None: ...

    def close(self) -> None: ...


class StdioTransport:
    """Runs the server as a child process and speaks newline-delimited JSON to it."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> None:
        self._process = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(env) if env is not None else None,
            cwd=cwd,
        )
        self._write_lock = threading.Lock()
        self._waiting: dict[object, queue.Queue[dict[str, Any]]] = {}
        self._handlers: dict[object, ProgressHandler] = {}
        self._state_lock = threading.Lock()
        self._stderr: list[str] = []
        self.unsolicited: list[dict[str, Any]] = []
        self.exit_code: int | None = None
        self._reader = threading.Thread(target=self._read, name="mcp-stdio-reader", daemon=True)
        self._reader.start()
        self._errors = threading.Thread(target=self._drain, name="mcp-stdio-stderr", daemon=True)
        self._errors.start()

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr)

    def _drain(self) -> None:
        assert self._process.stderr is not None
        for raw in self._process.stderr:
            self._stderr.append(raw.decode("utf-8", errors="replace"))

    def _read(self) -> None:
        assert self._process.stdout is not None
        for raw in self._process.stdout:
            try:
                message = json.loads(raw)
            except ValueError:
                self.unsolicited.append({"invalid": raw.decode("utf-8", errors="replace")})
                continue
            if not isinstance(message, dict):
                continue
            if "id" in message and ("result" in message or "error" in message):
                with self._state_lock:
                    waiter = self._waiting.get(message["id"])
                if waiter is not None:
                    waiter.put(message)
                else:
                    self.unsolicited.append(message)
                continue
            self._dispatch_notification(message)
        # End of stream: wake every caller still waiting.
        with self._state_lock:
            waiters = list(self._waiting.values())
        for waiter in waiters:
            waiter.put({"closed": True})

    def _dispatch_notification(self, message: dict[str, Any]) -> None:
        params = message.get("params")
        token = params.get("progressToken") if isinstance(params, dict) else None
        with self._state_lock:
            handler = self._handlers.get(token) if token is not None else None
        if handler is not None:
            handler(message)
        else:
            self.unsolicited.append(message)

    def send_raw(self, line: bytes) -> None:
        """Write bytes as they are; the conformance tests use this to send bad input."""
        assert self._process.stdin is not None
        with self._write_lock:
            try:
                self._process.stdin.write(line)
                self._process.stdin.flush()
            except (BrokenPipeError, ValueError) as exc:
                raise TransportError(f"server process is gone: {self.stderr_text[-500:]}") from exc

    def _send(self, message: dict[str, Any]) -> None:
        self.send_raw(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")

    def request(
        self,
        message: dict[str, Any],
        *,
        on_notification: ProgressHandler | None,
        timeout: float,
    ) -> dict[str, Any]:
        waiter: queue.Queue[dict[str, Any]] = queue.Queue()
        token = message.get("params", {}).get("_meta", {}).get("progressToken")
        with self._state_lock:
            self._waiting[message["id"]] = waiter
            if on_notification is not None and token is not None:
                self._handlers[token] = on_notification
        try:
            self._send(message)
            try:
                response = waiter.get(timeout=timeout)
            except queue.Empty as exc:
                raise TransportError(f"no response to {message['method']} in {timeout}s") from exc
            if response.get("closed"):
                raise TransportError(
                    f"server closed the stream before answering: {self.stderr_text[-500:]}"
                )
            return response
        finally:
            with self._state_lock:
                self._waiting.pop(message["id"], None)
                if token is not None:
                    self._handlers.pop(token, None)

    def notify(self, message: dict[str, Any]) -> None:
        self._send(message)

    def close(self) -> None:
        """Close stdin, which the server must treat as the signal to exit."""
        if self._process.stdin is not None and not self._process.stdin.closed:
            with contextlib.suppress(BrokenPipeError):
                self._process.stdin.close()
        try:
            self.exit_code = self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self.exit_code = self._process.wait(timeout=5)
        self._reader.join(timeout=2)
        self._errors.join(timeout=2)
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None:
                stream.close()


@dataclass
class HttpExchange:
    """What one HTTP round trip looked like; kept for tests and the transcript."""

    status: int
    content_type: str
    headers: dict[str, str]
    events: int = 0


def iter_sse(lines: Iterator[bytes]) -> Iterator[tuple[str, str]]:
    """Parse a `text/event-stream` body into (event, data) pairs."""
    event = "message"
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


class HttpTransport:
    """Streamable HTTP: one POST per request, JSON or SSE in the response."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"not an http(s) URL: {url}")
        self._secure = parts.scheme == "https"
        self._host = parts.hostname
        self._port = parts.port or (443 if self._secure else 80)
        self._path = parts.path or "/"
        self._token = token
        self._extra = dict(headers or {})
        self.last: HttpExchange | None = None
        self._active: dict[object, http.client.HTTPConnection] = {}
        self._lock = threading.Lock()

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        if self._secure:
            return http.client.HTTPSConnection(self._host, self._port, timeout=timeout)
        return http.client.HTTPConnection(self._host, self._port, timeout=timeout)

    def headers_for(self, message: Mapping[str, Any]) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        method = message.get("method")
        if isinstance(method, str):
            headers["Mcp-Method"] = method
            params = message.get("params")
            name = routing_name(method, params if isinstance(params, dict) else {})
            if name is not None:
                headers["Mcp-Name"] = encode_header_value(name)
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        headers.update(self._extra)
        return headers

    def post(
        self,
        body: bytes,
        headers: Mapping[str, str],
        *,
        timeout: float,
        on_event: Callable[[dict[str, Any]], bool] | None = None,
        key: object = None,
    ) -> tuple[HttpExchange, list[dict[str, Any]], str]:
        """POST raw bytes with explicit headers. Returns the exchange, the
        JSON messages received and the raw body text of a non-stream response.

        `on_event` sees each SSE message and returns True to stop reading.
        """
        connection = self._connect(timeout)
        if key is not None:
            with self._lock:
                self._active[key] = connection
        try:
            connection.request("POST", self._path, body=body, headers=dict(headers))
            response = connection.getresponse()
            content_type = response.getheader("Content-Type", "") or ""
            exchange = HttpExchange(
                status=response.status,
                content_type=content_type,
                headers={name.lower(): value for name, value in response.getheaders()},
            )
            self.last = exchange
            messages: list[dict[str, Any]] = []
            if content_type.startswith("text/event-stream"):
                for _, data in iter_sse(iter(response.readline, b"")):
                    exchange.events += 1
                    try:
                        message = json.loads(data)
                    except ValueError:
                        continue
                    messages.append(message)
                    if on_event is not None and on_event(message):
                        break
                return exchange, messages, ""
            text = response.read().decode("utf-8", errors="replace")
            if text:
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    messages.append(parsed)
            return exchange, messages, text
        except (OSError, http.client.HTTPException) as exc:
            raise TransportError(f"HTTP request failed: {exc}") from exc
        finally:
            if key is not None:
                with self._lock:
                    self._active.pop(key, None)
            connection.close()

    def get(self, path: str, *, timeout: float = 10.0) -> tuple[int, dict[str, str], str]:
        """A plain GET, used for the protected-resource metadata document."""
        connection = self._connect(timeout)
        try:
            connection.request("GET", path, headers={"Accept": "application/json"})
            response = connection.getresponse()
            headers = {name.lower(): value for name, value in response.getheaders()}
            return response.status, headers, response.read().decode("utf-8", errors="replace")
        finally:
            connection.close()

    def request(
        self,
        message: dict[str, Any],
        *,
        on_notification: ProgressHandler | None,
        timeout: float,
    ) -> dict[str, Any]:
        answer: list[dict[str, Any]] = []

        def on_event(received: dict[str, Any]) -> bool:
            if received.get("id") == message["id"] and (
                "result" in received or "error" in received
            ):
                answer.append(received)
                return True
            if on_notification is not None and "method" in received:
                on_notification(received)
            return False

        exchange, messages, text = self.post(
            json.dumps(message).encode("utf-8"),
            self.headers_for(message),
            timeout=timeout,
            on_event=on_event,
            key=message["id"],
        )
        if answer:
            return answer[0]
        for received in messages:
            # An OAuth error body also has an `error` member; only a JSON-RPC
            # message is an answer to the request.
            if received.get("jsonrpc") == "2.0" and ("result" in received or "error" in received):
                return received
        raise TransportError(
            f"HTTP {exchange.status} without a JSON-RPC response",
            status=exchange.status,
            body=text,
        )

    def abort(self, request_id: object) -> bool:
        """Close the connection carrying a request; on HTTP that is how a call is cancelled."""
        with self._lock:
            connection = self._active.get(request_id)
        if connection is None:
            return False
        sock = connection.sock
        if sock is not None:
            # shutdown, not just close: with a reader blocked on the socket in
            # another thread, close alone does not send the FIN the server waits for.
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        return True

    def notify(self, message: dict[str, Any]) -> None:
        exchange, _, text = self.post(
            json.dumps(message).encode("utf-8"), self.headers_for(message), timeout=10.0
        )
        if exchange.status != 202:
            raise TransportError(
                f"notification answered with HTTP {exchange.status}",
                status=exchange.status,
                body=text,
            )

    def close(self) -> None:
        with self._lock:
            connections = list(self._active.values())
        for connection in connections:
            connection.close()


@dataclass(frozen=True)
class ToolCall:
    """The result of a `tools/call`: a normal result or a created task."""

    result: dict[str, Any]

    @property
    def is_task(self) -> bool:
        return self.result.get("resultType") == "task"

    @property
    def is_error(self) -> bool:
        return bool(self.result.get("isError"))

    @property
    def structured(self) -> dict[str, Any]:
        content = self.result.get("structuredContent")
        return content if isinstance(content, dict) else {}


class McpClient:
    """Requests for the methods this project uses, over either transport."""

    def __init__(
        self,
        transport: Transport,
        *,
        tasks: bool = False,
        client_name: str = "fpga-mcp-client",
        timeout: float = 120.0,
    ) -> None:
        self.transport = transport
        self._tasks = tasks
        self._client_name = client_name
        self._timeout = timeout
        self._ids = iter(range(1, 2**31))
        self._id_lock = threading.Lock()

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def next_id(self) -> int:
        with self._id_lock:
            return next(self._ids)

    def meta(self, *, tasks: bool | None = None) -> dict[str, Any]:
        """The per-request `_meta` every 2026-07-28 request must carry."""
        declare = self._tasks if tasks is None else tasks
        capabilities: dict[str, Any] = {}
        if declare:
            capabilities["extensions"] = {TASKS_EXTENSION: {}}
        return {
            META_VERSION: PROTOCOL_VERSION,
            META_CAPABILITIES: capabilities,
            META_CLIENT_INFO: {"name": self._client_name, "version": __version__},
        }

    def build(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        request_id: object = None,
        tasks: bool | None = None,
        progress_token: object = None,
    ) -> dict[str, Any]:
        meta = self.meta(tasks=tasks)
        if progress_token is not None:
            meta["progressToken"] = progress_token
        return {
            "jsonrpc": "2.0",
            "id": self.next_id() if request_id is None else request_id,
            "method": method,
            "params": {**(params or {}), "_meta": meta},
        }

    def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        on_progress: ProgressHandler | None = None,
        timeout: float | None = None,
        tasks: bool | None = None,
        request_id: object = None,
    ) -> dict[str, Any]:
        """Send a request and return its `result`; raise `McpError` on an error response."""
        identifier = self.next_id() if request_id is None else request_id
        token = f"progress-{identifier}" if on_progress is not None else None
        message = self.build(
            method, params, request_id=identifier, tasks=tasks, progress_token=token
        )

        def forward(notification: dict[str, Any]) -> None:
            if on_progress is not None and notification.get("method") == "notifications/progress":
                on_progress(notification.get("params", {}))

        response = self.transport.request(
            message,
            on_notification=forward if on_progress is not None else None,
            timeout=self._timeout if timeout is None else timeout,
        )
        error = response.get("error")
        if isinstance(error, dict):
            raise McpError(
                int(error.get("code", 0)), str(error.get("message", "")), error.get("data")
            )
        result = response.get("result")
        if not isinstance(result, dict):
            raise TransportError(f"response to {method} has no result object")
        return result

    def cancel(self, request_id: object, reason: str | None = None) -> None:
        """Cancel an in-flight request the way the transport defines it."""
        if isinstance(self.transport, HttpTransport):
            self.transport.abort(request_id)
            return
        params: dict[str, Any] = {"requestId": request_id}
        if reason is not None:
            params["reason"] = reason
        self.transport.notify(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
        )

    def discover(self) -> dict[str, Any]:
        return self.request("server/discover")

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.request("tools/list", {"cursor": cursor} if cursor else None)
            tools.extend(page.get("tools", []))
            cursor = page.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        on_progress: ProgressHandler | None = None,
        timeout: float | None = None,
        tasks: bool | None = None,
        request_id: object = None,
    ) -> ToolCall:
        result = self.request(
            "tools/call",
            {"name": name, "arguments": dict(arguments or {})},
            on_progress=on_progress,
            timeout=timeout,
            tasks=tasks,
            request_id=request_id,
        )
        return ToolCall(result)

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self.request("tasks/get", {"taskId": task_id}, tasks=True)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return self.request("tasks/cancel", {"taskId": task_id}, tasks=True)

    def wait_for_task(
        self,
        task: Mapping[str, Any],
        *,
        timeout: float = 600.0,
        on_status: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Poll `tasks/get` at the interval the server asks for until the task is terminal."""
        deadline = time.monotonic() + timeout
        current = dict(task)
        while True:
            if current.get("status") in ("completed", "failed", "cancelled"):
                return current
            if time.monotonic() > deadline:
                raise TransportError(f"task {task.get('taskId')} still running after {timeout}s")
            time.sleep(max(0.01, float(current.get("pollIntervalMs", 500)) / 1000))
            current = self.get_task(str(task["taskId"]))
            if on_status is not None:
                on_status(current)

    def call_tool_to_completion(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        timeout: float = 600.0,
        on_status: Callable[[dict[str, Any]], None] | None = None,
    ) -> ToolCall:
        """Call a tool and, if the server answers with a task, poll it to its result."""
        call = self.call_tool(name, arguments, timeout=timeout)
        if not call.is_task:
            return call
        final = self.wait_for_task(call.result, timeout=timeout, on_status=on_status)
        if final["status"] == "completed":
            return ToolCall(final["result"])
        if final["status"] == "failed":
            error = final.get("error", {})
            raise McpError(
                int(error.get("code", 0)), str(error.get("message", "")), error.get("data")
            )
        raise McpError(0, f"task {final['taskId']} was cancelled")

    def list_resources(self) -> list[dict[str, Any]]:
        return list(self.request("resources/list").get("resources", []))

    def list_resource_templates(self) -> list[dict[str, Any]]:
        return list(self.request("resources/templates/list").get("resourceTemplates", []))

    def read_resource(self, uri: str) -> list[dict[str, Any]]:
        return list(self.request("resources/read", {"uri": uri}).get("contents", []))

    def read_text(self, uri: str) -> str:
        return "".join(str(item.get("text", "")) for item in self.read_resource(uri))


def stdio_client(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    tasks: bool = False,
    timeout: float = 120.0,
) -> McpClient:
    return McpClient(StdioTransport(argv, env=env), tasks=tasks, timeout=timeout)


def http_client(
    url: str, *, token: str | None = None, tasks: bool = False, timeout: float = 120.0
) -> McpClient:
    return McpClient(HttpTransport(url, token=token), tasks=tasks, timeout=timeout)
