"""The `io.modelcontextprotocol/tasks` extension: long jobs as pollable tasks.

Place-and-route and formal proofs can run for minutes. A client that declares
the tasks extension gets a `CreateTaskResult` back at once and then polls
`tasks/get`; a client that does not declare it gets the ordinary blocking
`tools/call` with progress notifications. The protocol revision is stateless,
so nothing here depends on a connection: a task is a JSON file under the
workspace root and any later request can find it by its identifier.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import psutil
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import principal_components
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver.server import require_client_extension
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_PARAMS, CallToolRequestParams, RequestParams
from pydantic import ValidationError as ArgumentError

EXTENSION_ID = "io.modelcontextprotocol/tasks"
TASK_ID_RE = re.compile(r"^task_[0-9a-f]{32}$")

TaskStatus = Literal["working", "input_required", "completed", "failed", "cancelled"]
TERMINAL: frozenset[str] = frozenset({"completed", "failed", "cancelled"})

StatusCallback = Callable[[str], None]
Work = Callable[[threading.Event, StatusCallback], dict[str, Any]]
"""Runs the job. Gets a cancellation event and a status-message sink; returns
the `CallToolResult` the blocking call would have returned, in wire form."""

TaskTool = Callable[[dict[str, Any]], Work]
"""Validates raw `tools/call` arguments and returns the work to run."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass(frozen=True)
class TaskRecord:
    """One task as stored on disk."""

    task_id: str
    tool: str
    status: TaskStatus
    created_at: str
    last_updated_at: str
    ttl_ms: int
    poll_interval_ms: int
    pid: int
    pid_started: float
    owner: str | None = None
    status_message: str | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    def wire(self) -> dict[str, Any]:
        """The `Task` object of the extension, with the status-specific payload."""
        task: dict[str, Any] = {
            "taskId": self.task_id,
            "status": self.status,
            "createdAt": self.created_at,
            "lastUpdatedAt": self.last_updated_at,
            "ttlMs": self.ttl_ms,
            "pollIntervalMs": self.poll_interval_ms,
        }
        if self.status_message is not None:
            task["statusMessage"] = self.status_message
        if self.status == "completed" and self.result is not None:
            task["result"] = self.result
        if self.status == "failed" and self.error is not None:
            task["error"] = self.error
        return task

    def expired(self, now: datetime) -> bool:
        age_ms = (now - _parse_time(self.created_at)).total_seconds() * 1000
        return age_ms > self.ttl_ms


class TaskStore:
    """Task records as one JSON file each, written atomically.

    Files rather than memory because the protocol has no session to hang
    state on: a stdio server restarted by its client, or a second HTTP worker
    sharing the workspace root, must still be able to answer `tasks/get`.
    """

    def __init__(self, directory: Path, *, ttl_ms: int, poll_interval_ms: int) -> None:
        self._directory = directory
        self._ttl_ms = ttl_ms
        self._poll_interval_ms = poll_interval_ms
        self._lock = threading.Lock()

    def _path(self, task_id: str) -> Path:
        return self._directory / f"{task_id}.json"

    def cancel_marker(self, task_id: str) -> Path:
        return self._directory / f"{task_id}.cancel"

    def _write(self, record: TaskRecord) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._path(record.task_id)
        temporary = path.with_suffix(f".{secrets.token_hex(4)}.tmp")
        temporary.write_text(json.dumps(asdict(record)), encoding="utf-8")
        os.replace(temporary, path)

    def _read(self, task_id: str) -> TaskRecord | None:
        if not TASK_ID_RE.fullmatch(task_id):
            return None
        try:
            raw = json.loads(self._path(task_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return TaskRecord(**raw)

    def create(self, tool: str, owner: str | None) -> TaskRecord:
        process = psutil.Process()
        stamp = _now()
        record = TaskRecord(
            # 128 random bits: the identifier is the only handle on the task,
            # so it must not be guessable.
            task_id=f"task_{secrets.token_hex(16)}",
            tool=tool,
            status="working",
            created_at=stamp,
            last_updated_at=stamp,
            ttl_ms=self._ttl_ms,
            poll_interval_ms=self._poll_interval_ms,
            pid=process.pid,
            pid_started=process.create_time(),
            owner=owner,
            status_message="queued",
        )
        with self._lock:
            self._write(record)
        return record

    def update(self, task_id: str, **changes: Any) -> TaskRecord | None:
        """Apply changes unless the task is gone or already terminal."""
        with self._lock:
            current = self._read(task_id)
            if current is None or current.status in TERMINAL:
                return current
            updated = replace(current, last_updated_at=_now(), **changes)
            self._write(updated)
            return updated

    def get(self, task_id: str) -> TaskRecord | None:
        """Load a task, expiring it or failing it if its server process died."""
        with self._lock:
            record = self._read(task_id)
            if record is None:
                return None
            if record.expired(datetime.now(UTC)):
                self._discard(record)
                return None
            if record.status not in TERMINAL and not _process_alive(record):
                record = replace(
                    record,
                    status="failed",
                    last_updated_at=_now(),
                    status_message="The server process running this task exited",
                    error={
                        "code": INTERNAL_ERROR,
                        "message": "The server process running this task exited",
                    },
                )
                self._write(record)
            return record

    def request_cancel(self, task_id: str) -> None:
        """Leave a marker the running job polls; works across server processes."""
        self._directory.mkdir(parents=True, exist_ok=True)
        self.cancel_marker(task_id).touch()

    def _discard(self, record: TaskRecord) -> None:
        if record.status not in TERMINAL:
            # Stop the job; nobody can collect its result any more.
            self.cancel_marker(record.task_id).touch()
        self._path(record.task_id).unlink(missing_ok=True)
        if record.status in TERMINAL:
            self.cancel_marker(record.task_id).unlink(missing_ok=True)

    def purge_expired(self) -> int:
        """Delete every expired task; returns how many were removed."""
        if not self._directory.is_dir():
            return 0
        now = datetime.now(UTC)
        removed = 0
        with self._lock:
            for path in sorted(self._directory.glob("task_*.json")):
                record = self._read(path.stem)
                if record is not None and record.expired(now):
                    self._discard(record)
                    removed += 1
        return removed


def _process_alive(record: TaskRecord) -> bool:
    try:
        process = psutil.Process(record.pid)
        # A recycled pid has a different start time.
        return abs(process.create_time() - record.pid_started) < 1.0
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


class _CancelSignal(threading.Event):
    """An event that is also set once the task's cancel marker file exists."""

    def __init__(self, marker: Path) -> None:
        super().__init__()
        self._marker = marker

    def is_set(self) -> bool:
        if super().is_set():
            return True
        if self._marker.exists():
            self.set()
            return True
        return False


class TaskManager:
    """Runs task work on background threads and records the outcome."""

    def __init__(self, store: TaskStore) -> None:
        self.store = store
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def start(self, tool: str, owner: str | None, work: Work) -> TaskRecord:
        self.store.purge_expired()
        record = self.store.create(tool, owner)
        cancel = _CancelSignal(self.store.cancel_marker(record.task_id))
        thread = threading.Thread(
            target=self._run,
            args=(record.task_id, work, cancel),
            name=f"fpga-mcp-{record.task_id[:13]}",
            daemon=True,
        )
        with self._lock:
            self._threads[record.task_id] = thread
        thread.start()
        return record

    def _run(self, task_id: str, work: Work, cancel: _CancelSignal) -> None:
        def status(message: str) -> None:
            self.store.update(task_id, status_message=message)

        try:
            status("running")
            result = work(cancel, status)
        except Exception as exc:
            # A crash in the job is a protocol-level failure of the request.
            self.store.update(
                task_id,
                status="failed",
                status_message=f"Tool execution failed: {type(exc).__name__}",
                error={"code": INTERNAL_ERROR, "message": f"Tool execution failed: {exc}"},
            )
        else:
            structured = result.get("structuredContent") or {}
            if cancel.is_set() and structured.get("cancelled"):
                self.store.update(
                    task_id, status="cancelled", status_message="Cancelled by the client"
                )
            else:
                # A tool-level error (`isError: true`) is still a completed task.
                summary = "finished with a tool error" if result.get("isError") else "finished"
                self.store.update(
                    task_id, status="completed", status_message=summary, result=result
                )
        finally:
            with self._lock:
                self._threads.pop(task_id, None)
            with contextlib.suppress(OSError):
                self.store.cancel_marker(task_id).unlink(missing_ok=True)

    def wait(self, task_id: str, timeout: float | None = None) -> None:
        """Block until the task's thread has finished (used on shutdown and in tests)."""
        with self._lock:
            thread = self._threads.get(task_id)
        if thread is not None:
            thread.join(timeout)

    def cancel_all(self, timeout: float = 5.0) -> None:
        """Stop every running task; called when the server shuts down."""
        with self._lock:
            running = dict(self._threads)
        for task_id in running:
            self.store.request_cancel(task_id)
        for thread in running.values():
            thread.join(timeout)


class TaskParams(RequestParams):
    task_id: str


class UpdateTaskParams(RequestParams):
    task_id: str
    input_responses: dict[str, Any] | None = None


def current_owner() -> str | None:
    """A stable digest of the authenticated principal, or None without auth."""
    token = get_access_token()
    if token is None:
        return None
    client_id, issuer, subject = principal_components(token)
    material = "\x1f".join((client_id, issuer or "", subject or ""))
    return hashlib.sha256(material.encode()).hexdigest()


def client_declares_tasks(ctx: ServerRequestContext[Any, Any]) -> bool:
    capabilities = ctx.session.client_capabilities
    declared = capabilities.extensions if capabilities else None
    return bool(declared) and EXTENSION_ID in (declared or {})


class TasksExtension(Extension):
    """Advertises the extension, augments eligible tool calls and serves `tasks/*`."""

    identifier = EXTENSION_ID

    def __init__(self, manager: TaskManager, tools: Mapping[str, TaskTool]) -> None:
        self._manager = manager
        self._tools = dict(tools)

    @property
    def task_tools(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding(method="tasks/get", params_type=TaskParams, handler=self._get),
            MethodBinding(
                method="tasks/update", params_type=UpdateTaskParams, handler=self._update
            ),
            MethodBinding(method="tasks/cancel", params_type=TaskParams, handler=self._cancel),
        )

    async def intercept_tool_call(
        self,
        params: CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        prepare = self._tools.get(params.name)
        # A task must never be returned to a client that did not declare the
        # extension: it would not know to poll.
        if prepare is None or not client_declares_tasks(ctx):
            return await call_next(ctx)
        try:
            work = prepare(dict(params.arguments or {}))
        except ArgumentError:
            # Let the ordinary path report the bad arguments in its usual shape.
            return await call_next(ctx)
        record = self._manager.start(params.name, current_owner(), work)
        return {"resultType": "task", **record.wire()}

    def _load(self, ctx: ServerRequestContext[Any, Any], task_id: str) -> TaskRecord:
        require_client_extension(ctx, EXTENSION_ID)
        record = self._manager.store.get(task_id)
        # Another principal's task is reported exactly like a missing one, so
        # the answer does not reveal that the identifier exists.
        if record is None or record.owner != current_owner():
            raise MCPError(
                code=INVALID_PARAMS, message="Failed to retrieve task: task not found or expired"
            )
        return record

    async def _get(self, ctx: ServerRequestContext[Any, Any], params: TaskParams) -> HandlerResult:
        record = self._load(ctx, params.task_id)
        return {"resultType": "complete", **record.wire()}

    async def _update(
        self, ctx: ServerRequestContext[Any, Any], params: UpdateTaskParams
    ) -> HandlerResult:
        # No tool here asks for input mid-task, so no key is ever outstanding
        # and every response is ignored, as the extension tells servers to do.
        self._load(ctx, params.task_id)
        return {"resultType": "complete"}

    async def _cancel(
        self, ctx: ServerRequestContext[Any, Any], params: TaskParams
    ) -> HandlerResult:
        record = self._load(ctx, params.task_id)
        if record.status not in TERMINAL:
            self._manager.store.request_cancel(record.task_id)
        return {"resultType": "complete"}
