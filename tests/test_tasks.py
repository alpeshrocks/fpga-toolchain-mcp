"""The task store and manager, without a server: state on disk, expiry, cancellation."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil
import pytest

from fpga_mcp.tasks import (
    TASK_ID_RE,
    TERMINAL,
    StatusCallback,
    TaskManager,
    TaskRecord,
    TaskStore,
)


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / ".tasks", ttl_ms=60_000, poll_interval_ms=50)


def wait_for(store: TaskStore, task_id: str, timeout: float = 10.0) -> TaskRecord:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = store.get(task_id)
        assert record is not None
        if record.status in TERMINAL:
            return record
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} did not finish")


def test_a_new_task_is_working_and_written_to_disk(store: TaskStore, tmp_path: Path) -> None:
    record = store.create("place_and_route", owner=None)
    assert TASK_ID_RE.fullmatch(record.task_id)
    assert record.status == "working"
    assert record.pid == psutil.Process().pid
    stored = json.loads((tmp_path / ".tasks" / f"{record.task_id}.json").read_text())
    assert stored["tool"] == "place_and_route"
    assert store.get(record.task_id) == record
    # No temporary file is left behind by the atomic write.
    assert [path.suffix for path in (tmp_path / ".tasks").iterdir()] == [".json"]


def test_task_identifiers_are_unpredictable(store: TaskStore) -> None:
    identifiers = {store.create("prove", None).task_id for _ in range(50)}
    assert len(identifiers) == 50
    assert all(len(identifier) == 37 for identifier in identifiers)


def test_the_wire_form_carries_only_what_the_status_allows(store: TaskStore) -> None:
    record = store.create("prove", None)
    wire = record.wire()
    assert set(wire) == {
        "taskId",
        "status",
        "createdAt",
        "lastUpdatedAt",
        "ttlMs",
        "pollIntervalMs",
        "statusMessage",
    }
    assert wire["ttlMs"] == 60_000
    assert wire["pollIntervalMs"] == 50
    done = store.update(record.task_id, status="completed", result={"isError": False})
    assert done is not None
    assert done.wire()["result"] == {"isError": False}
    assert "error" not in done.wire()
    failed = store.create("prove", None)
    broken = store.update(failed.task_id, status="failed", error={"code": -32603, "message": "x"})
    assert broken is not None
    assert broken.wire()["error"] == {"code": -32603, "message": "x"}
    assert "result" not in broken.wire()


def test_a_terminal_task_never_changes_again(store: TaskStore) -> None:
    record = store.create("prove", None)
    store.update(record.task_id, status="cancelled", status_message="Cancelled by the client")
    late = store.update(record.task_id, status="completed", result={"isError": False})
    assert late is not None
    assert late.status == "cancelled"
    assert late.result is None


@pytest.mark.parametrize(
    "task_id", ["", "task_", "task_" + "g" * 32, "../../etc/passwd", "task_" + "0" * 32 + "/../x"]
)
def test_an_identifier_that_is_not_a_task_identifier_finds_nothing(
    store: TaskStore, task_id: str
) -> None:
    store.create("prove", None)
    assert store.get(task_id) is None
    assert store.update(task_id, status="completed") is None


def test_a_task_expires_after_its_time_to_live(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / ".tasks", ttl_ms=30, poll_interval_ms=10)
    finished = store.create("prove", None)
    store.update(finished.task_id, status="completed", result={})
    running = store.create("prove", None)
    time.sleep(0.08)
    assert store.get(finished.task_id) is None
    assert store.get(running.task_id) is None
    assert not (tmp_path / ".tasks" / f"{finished.task_id}.json").exists()
    # Nobody can collect the running job's result any more, so it is told to stop.
    assert store.cancel_marker(running.task_id).exists()
    assert not store.cancel_marker(finished.task_id).exists()


def test_purge_removes_every_expired_task(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / ".tasks", ttl_ms=30, poll_interval_ms=10)
    assert store.purge_expired() == 0
    for _ in range(3):
        store.create("prove", None)
    time.sleep(0.08)
    assert store.purge_expired() == 3
    assert list((tmp_path / ".tasks").glob("task_*.json")) == []


def test_a_task_whose_server_process_died_is_reported_failed(store: TaskStore) -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    record = store.create("place_and_route", None)
    orphan = TaskRecord(**{**record.__dict__, "pid": child.pid, "pid_started": 1.0})
    store._write(orphan)
    seen = store.get(record.task_id)
    assert seen is not None
    assert seen.status == "failed"
    assert seen.error == {
        "code": -32603,
        "message": "The server process running this task exited",
    }
    # The verdict is stored, so the next reader sees the same thing.
    assert store.get(record.task_id) == seen


def completing(_: threading.Event, status: StatusCallback) -> dict[str, Any]:
    status("placing (2/5)")
    return {"isError": False, "structuredContent": {"ok": True}}


def test_the_manager_runs_work_and_stores_its_result(store: TaskStore) -> None:
    manager = TaskManager(store)
    record = manager.start("place_and_route", None, completing)
    manager.wait(record.task_id, timeout=10)
    final = wait_for(store, record.task_id)
    assert final.status == "completed"
    assert final.status_message == "finished"
    assert final.result == {"isError": False, "structuredContent": {"ok": True}}
    assert final.last_updated_at >= final.created_at


def test_a_tool_error_is_a_completed_task(store: TaskStore) -> None:
    def failing(_: threading.Event, __: StatusCallback) -> dict[str, Any]:
        return {"isError": True, "structuredContent": {"ok": False}}

    manager = TaskManager(store)
    record = manager.start("prove", None, failing)
    final = wait_for(store, record.task_id)
    assert final.status == "completed"
    assert final.status_message == "finished with a tool error"
    assert final.result is not None
    assert final.result["isError"] is True


def test_a_crash_in_the_work_is_a_failed_task(store: TaskStore) -> None:
    def crashing(_: threading.Event, __: StatusCallback) -> dict[str, Any]:
        raise RuntimeError("the supervisor lost its child")

    manager = TaskManager(store)
    record = manager.start("prove", None, crashing)
    final = wait_for(store, record.task_id)
    assert final.status == "failed"
    assert final.error == {
        "code": -32603,
        "message": "Tool execution failed: the supervisor lost its child",
    }
    assert final.result is None


def waiting(started: threading.Event) -> Any:
    def work(cancel: threading.Event, status: StatusCallback) -> dict[str, Any]:
        status("routing (4/5)")
        started.set()
        deadline = time.monotonic() + 10
        while not cancel.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        return {"isError": True, "structuredContent": {"ok": False, "cancelled": cancel.is_set()}}

    return work


def test_a_cancel_request_reaches_running_work_through_the_marker_file(store: TaskStore) -> None:
    manager = TaskManager(store)
    started = threading.Event()
    record = manager.start("place_and_route", None, waiting(started))
    assert started.wait(5)
    running = store.get(record.task_id)
    assert running is not None
    assert running.status == "working"
    assert running.status_message == "routing (4/5)"
    # A second store on the same directory stands in for another server process.
    other = TaskStore(store._directory, ttl_ms=60_000, poll_interval_ms=50)
    other.request_cancel(record.task_id)
    final = wait_for(store, record.task_id)
    assert final.status == "cancelled"
    assert final.status_message == "Cancelled by the client"
    assert final.result is None
    manager.wait(record.task_id, timeout=5)
    assert not store.cancel_marker(record.task_id).exists()


def test_a_cancel_that_arrives_after_the_work_ended_changes_nothing(store: TaskStore) -> None:
    manager = TaskManager(store)
    record = manager.start("prove", None, completing)
    final = wait_for(store, record.task_id)
    store.request_cancel(record.task_id)
    assert store.get(record.task_id) == final


def test_shutdown_cancels_everything_still_running(store: TaskStore) -> None:
    manager = TaskManager(store)
    events = [threading.Event(), threading.Event()]
    records = [manager.start("prove", None, waiting(event)) for event in events]
    assert all(event.wait(5) for event in events)
    began = time.monotonic()
    manager.cancel_all(timeout=5)
    assert time.monotonic() - began < 5
    assert [wait_for(store, record.task_id).status for record in records] == [
        "cancelled",
        "cancelled",
    ]


def test_tasks_carry_their_owner(store: TaskStore) -> None:
    record = store.create("prove", owner="a" * 64)
    loaded = store.get(record.task_id)
    assert loaded is not None
    assert loaded.owner == "a" * 64
    assert "owner" not in loaded.wire()
