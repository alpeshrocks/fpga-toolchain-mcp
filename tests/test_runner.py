"""The job supervisor: limits, cancellation, isolation. No FPGA tool is needed here."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from fpga_mcp.config import Limits
from fpga_mcp.runner import (
    JobSpec,
    LocalRunner,
    base_environment,
    seatbelt_available,
    seatbelt_profile,
)

PYTHON = sys.executable
seatbelt = pytest.mark.skipif(not seatbelt_available(), reason="needs macOS sandbox-exec")


def job(tmp_path: Path, *argv: str, **limits: float) -> JobSpec:
    workspace = tmp_path / "root" / "ws"
    (workspace / "tmp").mkdir(parents=True, exist_ok=True)
    defaults: dict[str, float] = {
        "cpu_seconds": 20,
        "wall_seconds": 20,
        "memory_mb": 1024,
        "output_kb": 64,
    }
    defaults.update(limits)
    return JobSpec(
        argv=tuple(argv),
        cwd=workspace,
        log_path=workspace / "log.txt",
        tmp_dir=workspace / "tmp",
        limits=Limits.model_validate(defaults),
    )


def plain(tmp_path: Path) -> LocalRunner:
    """A runner without the sandbox, with the test interpreter on its PATH."""
    path = os.pathsep.join([str(Path(PYTHON).parent), "/usr/bin", "/bin"])
    return LocalRunner(tmp_path / "root", sandbox="none", tool_path=path)


def test_successful_job_writes_its_log(tmp_path: Path) -> None:
    spec = job(tmp_path, PYTHON, "-c", "print('hello'); import sys; sys.stderr.write('err\\n')")
    outcome = plain(tmp_path).run(spec)
    assert outcome.succeeded
    assert outcome.exit_code == 0
    assert outcome.limit_hit is None
    log = spec.log_path.read_text()
    assert "hello" in log
    assert "err" in log


def test_exit_status_is_reported(tmp_path: Path) -> None:
    outcome = plain(tmp_path).run(job(tmp_path, PYTHON, "-c", "raise SystemExit(3)"))
    assert outcome.started
    assert outcome.exit_code == 3
    assert not outcome.succeeded


def test_missing_program_is_reported_not_raised(tmp_path: Path) -> None:
    outcome = plain(tmp_path).run(job(tmp_path, "no-such-fpga-tool", "--version"))
    assert not outcome.started
    assert outcome.error == "program not found"


def test_lines_are_delivered_as_they_arrive(tmp_path: Path) -> None:
    seen: list[str] = []
    spec = job(tmp_path, PYTHON, "-u", "-c", "print('one'); print('two')")
    plain(tmp_path).run(spec, on_line=seen.append)
    assert seen == ["one", "two"]


def test_a_failing_line_callback_does_not_stop_the_job(tmp_path: Path) -> None:
    def explode(_: str) -> None:
        raise RuntimeError("callback bug")

    spec = job(tmp_path, PYTHON, "-c", "print('one'); print('two')")
    outcome = plain(tmp_path).run(spec, on_line=explode)
    assert outcome.succeeded
    assert "two" in spec.log_path.read_text()


def test_wall_clock_limit_kills_a_sleeping_job(tmp_path: Path) -> None:
    started = time.monotonic()
    spec = job(tmp_path, PYTHON, "-c", "import time; time.sleep(60)", wall_seconds=0.5)
    outcome = plain(tmp_path).run(spec)
    assert outcome.limit_hit == "wall"
    assert not outcome.succeeded
    assert time.monotonic() - started < 10


def test_cpu_limit_kills_a_spinning_job(tmp_path: Path) -> None:
    spec = job(tmp_path, PYTHON, "-c", "while True: pass", cpu_seconds=1, wall_seconds=30)
    started = time.monotonic()
    outcome = plain(tmp_path).run(spec)
    assert outcome.limit_hit == "cpu"
    assert time.monotonic() - started < 15


def test_output_limit_kills_a_chatty_job_and_caps_the_log(tmp_path: Path) -> None:
    spec = job(tmp_path, PYTHON, "-c", "while True: print('x' * 1000)", output_kb=16)
    outcome = plain(tmp_path).run(spec)
    assert outcome.limit_hit == "output"
    assert spec.log_path.stat().st_size <= 16 * 1024 + 200


def test_memory_limit_kills_a_growing_job(tmp_path: Path) -> None:
    code = (
        "import time\nblocks = []\n"
        "while True:\n    blocks.append(bytearray(8 << 20))\n    time.sleep(0.01)"
    )
    spec = job(tmp_path, PYTHON, "-c", code, memory_mb=128, wall_seconds=30)
    outcome = plain(tmp_path).run(spec)
    assert outcome.limit_hit == "memory"


def test_file_size_limit_stops_a_job_filling_the_disk(tmp_path: Path) -> None:
    code = "f = open('big.bin', 'wb')\nwhile True:\n    f.write(b'x' * (1 << 20))"
    spec = job(tmp_path, PYTHON, "-c", code, file_mb=2, wall_seconds=30)
    outcome = plain(tmp_path).run(spec)
    assert not outcome.succeeded
    assert (spec.cwd / "big.bin").stat().st_size <= 2 * 1024 * 1024


def test_cancellation_kills_the_whole_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-alive"
    child = tmp_path / "child.py"
    child.write_text(
        "import pathlib, sys, time\ntime.sleep(3)\npathlib.Path(sys.argv[1]).write_text('x')\n"
    )
    code = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
        "time.sleep(60)"
    )
    spec = job(tmp_path, PYTHON, "-c", code, str(child), str(marker))
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    started = time.monotonic()
    outcome = plain(tmp_path).run(spec, cancel=cancel)
    assert outcome.cancelled
    assert outcome.limit_hit is None
    assert time.monotonic() - started < 10
    time.sleep(3.5)
    assert not marker.exists(), "the grandchild survived the cancellation"


def test_the_job_environment_holds_no_inherited_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("FPGA_MCP_SECRET", "hunter2")
    spec = job(tmp_path, PYTHON, "-c", "import os; print(sorted(os.environ))")
    outcome = plain(tmp_path).run(spec)
    assert outcome.succeeded
    log = spec.log_path.read_text()
    assert "ANTHROPIC_API_KEY" not in log
    assert "FPGA_MCP_SECRET" not in log
    environment = base_environment(spec, "/usr/bin")
    assert set(environment) == {"PATH", "HOME", "TMPDIR", "LC_ALL", "LANG"}
    assert environment["HOME"] == str(spec.tmp_dir)


def test_requesting_an_unavailable_sandbox_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("fpga_mcp.runner.seatbelt_available", lambda: False)
    with pytest.raises(RuntimeError, match="sandbox-exec"):
        LocalRunner(tmp_path, sandbox="seatbelt")
    assert LocalRunner(tmp_path, sandbox="auto").sandbox == "none"


def test_seatbelt_profile_names_only_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "root" / 'ws "quoted"'
    profile = seatbelt_profile(workspace, tmp_path / "root")
    assert "(deny network*)" in profile
    assert "(deny file-write*)" in profile
    assert '\\"quoted\\"' in profile  # the path cannot break out of its string
    assert profile.count("(allow file-write*") >= 1


@seatbelt
def test_seatbelt_blocks_writes_outside_the_workspace(tmp_path: Path) -> None:
    """The reason the sandbox exists: a testbench is a program and can open files."""
    target = tmp_path / "outside.txt"
    runner = LocalRunner(tmp_path / "root", sandbox="seatbelt", tool_path="/usr/bin:/bin")
    spec = job(tmp_path, "/bin/sh", "-c", f"echo pwned > {target}; echo inside > ok.txt")
    outcome = runner.run(spec)
    assert runner.sandbox == "seatbelt"
    assert outcome.started
    assert not target.exists()
    assert (spec.cwd / "ok.txt").read_text() == "inside\n"


@seatbelt
def test_seatbelt_blocks_reads_of_other_workspaces_and_home(tmp_path: Path) -> None:
    other = tmp_path / "root" / "other"
    other.mkdir(parents=True)
    (other / "secret.v").write_text("other tenant's design")
    runner = LocalRunner(tmp_path / "root", sandbox="seatbelt", tool_path="/usr/bin:/bin")
    home = Path.home()
    spec = job(tmp_path, "/bin/sh", "-c", f"cat {other / 'secret.v'}; ls {home}; echo done")
    runner.run(spec)
    log = spec.log_path.read_text()
    assert "other tenant's design" not in log
    assert "done" in log
    assert "Operation not permitted" in log or "Permission denied" in log


@seatbelt
@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="needs the system python3")
def test_seatbelt_blocks_the_network(tmp_path: Path) -> None:
    runner = LocalRunner(tmp_path / "root", sandbox="seatbelt", tool_path="/usr/bin:/bin")
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', 9), timeout=2)\n"
        "except PermissionError:\n"
        "    print('BLOCKED')\n"
        "except OSError as exc:\n"
        "    print('OTHER', exc)\n"
    )
    spec = job(tmp_path, "/usr/bin/python3", "-c", code)
    runner.run(spec)
    assert "BLOCKED" in spec.log_path.read_text()
