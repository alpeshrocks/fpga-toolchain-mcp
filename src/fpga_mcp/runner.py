"""Run one external tool under resource limits, without a shell.

Every job is an argument vector whose file arguments are relative to the
workspace directory it runs in. That one convention is what lets the same
vector run on the host (`LocalRunner`) or in a container that mounts the
workspace (`DockerRunner`).

Limits are enforced twice where possible: by the kernel (`setrlimit`, set in a
small launcher process just before `exec`) and by a supervisor thread in the
server that watches wall-clock time, resident memory and output size and kills
the whole process group.
"""

from __future__ import annotations

import codecs
import contextlib
import io
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, cast

import psutil

from fpga_mcp.config import Limits
from fpga_mcp.models import LimitName

logger = logging.getLogger(__name__)

LineCallback = Callable[[str], None]

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Where user data lives on macOS: home directories, mounted volumes and the
# per-user and shared temporary directories. A job may read none of it.
PRIVATE_DIRECTORIES = (
    "/Users",
    "/Volumes",
    "/private/var/folders",
    "/private/var/tmp",
    "/private/tmp",
    "/private/var/root",
)

# Runs in a fresh interpreter: apply the kernel limits, then replace the
# process with the tool. Kept free of any import outside the standard library
# so it starts in a few milliseconds and cannot be influenced by the workspace.
_LAUNCHER = r"""
import json, os, resource, sys
limits = json.loads(sys.argv[1])
def cap(name, soft, hard=None):
    kind = getattr(resource, name, None)
    if kind is None:
        return
    hard = soft if hard is None else hard
    try:
        _, current_hard = resource.getrlimit(kind)
        if current_hard != resource.RLIM_INFINITY:
            soft, hard = min(soft, current_hard), min(hard, current_hard)
        resource.setrlimit(kind, (soft, hard))
    except (ValueError, OSError):
        pass
cap("RLIMIT_CPU", limits["cpu"], limits["cpu"] + 2)
cap("RLIMIT_FSIZE", limits["fsize"])
cap("RLIMIT_CORE", 0)
cap("RLIMIT_NOFILE", 256)
if limits.get("address_space"):
    cap("RLIMIT_AS", limits["address_space"])
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as exc:
    sys.stderr.write("fpga-mcp: cannot execute %s: %s\n" % (sys.argv[2], exc.strerror))
    sys.exit(127)
"""


@dataclass(frozen=True)
class JobSpec:
    """Everything needed to run one tool once."""

    argv: tuple[str, ...]
    cwd: Path
    log_path: Path
    tmp_dir: Path
    limits: Limits
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class JobOutcome:
    started: bool
    exit_code: int | None
    signal: int | None
    duration_s: float
    limit_hit: LimitName | None
    cancelled: bool
    output_bytes: int
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        return (
            self.started and self.exit_code == 0 and self.limit_hit is None and not self.cancelled
        )


class Runner(Protocol):
    name: str
    sandbox: str

    def run(
        self,
        spec: JobSpec,
        *,
        cancel: threading.Event | None = None,
        on_line: LineCallback | None = None,
    ) -> JobOutcome: ...


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _tree_rss(pid: int) -> int:
    """Resident memory of a process and all of its descendants, in bytes."""
    try:
        parent = psutil.Process(pid)
        processes = [parent, *parent.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0
    total = 0
    for process in processes:
        try:
            total += process.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


class _OutputPump(threading.Thread):
    """Copy the job's output to its log file, up to a cap, and report lines."""

    def __init__(
        self,
        stream: io.BufferedReader,
        log_path: Path,
        cap_bytes: int,
        on_line: LineCallback | None,
    ) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._log_path = log_path
        self._cap = cap_bytes
        self._on_line = on_line
        self.total = 0
        self.over_cap = threading.Event()

    def run(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        with self._log_path.open("ab") as log:
            while True:
                chunk = self._stream.read1(65536)
                if not chunk:
                    break
                room = self._cap - self.total
                self.total += len(chunk)
                if room > 0:
                    log.write(chunk[:room])
                    log.flush()
                if self.total > self._cap:
                    self.over_cap.set()
                    continue
                if self._on_line is not None:
                    pending += decoder.decode(chunk)
                    *lines, pending = pending.split("\n")
                    for line in lines:
                        self._emit(line)
            if self._on_line is not None and pending and not self.over_cap.is_set():
                self._emit(pending)

    def _emit(self, line: str) -> None:
        assert self._on_line is not None
        try:
            self._on_line(line.rstrip("\r"))
        except Exception:
            logger.exception("line callback failed; continuing")


def supervise(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    spec: JobSpec,
    cancel: threading.Event | None,
    on_line: LineCallback | None,
    watch_memory: bool,
    on_kill: Callable[[], None] | None = None,
) -> JobOutcome:
    """Start `command`, enforce the supervisor-side limits, and wait for it."""
    started_at = time.monotonic()
    try:
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        return JobOutcome(False, None, None, 0.0, None, False, 0, f"cannot start: {exc.strerror}")

    stream = cast(io.BufferedReader, process.stdout)
    pump = _OutputPump(stream, spec.log_path, spec.limits.output_kb * 1024, on_line)
    pump.start()

    limit_hit: LimitName | None = None
    cancelled = False
    memory_cap = spec.limits.memory_mb * 1024 * 1024
    next_memory_check = 0.0

    def stop(reason: LimitName | None) -> None:
        nonlocal limit_hit
        limit_hit = limit_hit or reason
        if on_kill is not None:
            on_kill()
        _kill_group(process)

    while process.poll() is None:
        now = time.monotonic()
        if cancel is not None and cancel.is_set():
            cancelled = True
            stop(None)
            break
        if now - started_at > spec.limits.wall_seconds:
            stop("wall")
            break
        if pump.over_cap.is_set():
            stop("output")
            break
        if watch_memory and now >= next_memory_check:
            next_memory_check = now + 0.1
            if _tree_rss(process.pid) > memory_cap:
                stop("memory")
                break
        time.sleep(0.02)

    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _kill_group(process)
        process.wait()
    # A descendant that escaped the group kill could hold the pipe open.
    pump.join(timeout=5)
    if pump.over_cap.is_set() and limit_hit is None:
        limit_hit = "output"

    code = process.returncode
    exit_code: int | None = code if code >= 0 else None
    signal_number: int | None = -code if code < 0 else None
    if limit_hit is None and not cancelled:
        if signal_number == signal.SIGXCPU or exit_code == 128 + signal.SIGXCPU:
            limit_hit = "cpu"
        elif signal_number == signal.SIGXFSZ or exit_code == 128 + signal.SIGXFSZ:
            limit_hit = "file_size"
    return JobOutcome(
        started=exit_code != 127,
        exit_code=exit_code,
        signal=signal_number,
        duration_s=round(time.monotonic() - started_at, 3),
        limit_hit=limit_hit,
        cancelled=cancelled,
        output_bytes=pump.total,
        error="program not found" if exit_code == 127 else None,
    )


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt_profile(workspace: Path, root: Path) -> str:
    """A macOS sandbox profile that confines a job to its own workspace.

    Writes are denied everywhere except the workspace. Reads of user data
    (home directories, mounted volumes, temporary directories, other
    workspaces under the root) are denied. The network is denied. The
    read-only system and the tool installation stay readable so that
    unmodified tools still run: this is a deny-list for user data, not a
    full allow-list, and world-readable system files remain visible.
    """
    real_workspace = _real(workspace)
    ws, all_workspaces = _quote(real_workspace), _quote(_real(root))
    devices = " ".join(
        f"(literal {_quote(d)})"
        for d in ("/dev/null", "/dev/tty", "/dev/dtracehelper", "/dev/stdout", "/dev/stderr")
    )
    # A program that resolves its own absolute path (SQLite does, and
    # SymbiYosys keeps its status in SQLite) calls lstat on every directory
    # above the workspace. Allow exactly that: metadata of the ancestors, not
    # their contents.
    private = " ".join(f"(subpath {_quote(d)})" for d in PRIVATE_DIRECTORIES)
    ancestors = " ".join(f"(literal {_quote(str(a))})" for a in Path(real_workspace).parents)
    return "\n".join(
        (
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            "(deny file-write*)",
            f"(allow file-write* (subpath {ws}) {devices})",
            f"(deny file-read* {private} (subpath {all_workspaces}))",
            f"(allow file-read-metadata {ancestors})",
            f"(allow file-read* (subpath {ws}))",
        )
    )


_seatbelt_lock = threading.Lock()
_seatbelt_available: bool | None = None


def seatbelt_available() -> bool:
    """Whether `sandbox-exec` exists and may be used from this process.

    It cannot be nested, so a server that is itself sandboxed has to fall back.
    """
    global _seatbelt_available
    with _seatbelt_lock:
        if _seatbelt_available is None:
            usable = False
            if sys.platform == "darwin" and Path(SANDBOX_EXEC).is_file():
                try:
                    probe = subprocess.run(
                        [SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                        capture_output=True,
                        timeout=10,
                        check=False,
                    )
                    usable = probe.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    usable = False
            _seatbelt_available = usable
        return _seatbelt_available


def base_environment(spec: JobSpec, path: str) -> dict[str, str]:
    """A minimal environment: nothing from the server's own is inherited.

    The server may hold secrets in its environment (an API key, a token). A
    testbench is a program, so it gets none of them.
    """
    tmp = str(spec.tmp_dir)
    env = {"PATH": path, "HOME": tmp, "TMPDIR": tmp, "LC_ALL": "C", "LANG": "C"}
    env.update(spec.env)
    return env


def default_tool_path() -> str:
    """Directories searched for tools: where the known tools are, then the system."""
    directories: list[str] = []
    for tool in (
        "yosys",
        "iverilog",
        "verilator",
        "nextpnr-ice40",
        "nextpnr-ecp5",
        "icepack",
        "sby",
    ):
        found = shutil.which(tool)
        if found:
            directory = str(Path(found).parent)
            if directory not in directories:
                directories.append(directory)
    for directory in ("/usr/bin", "/bin"):
        if directory not in directories:
            directories.append(directory)
    return os.pathsep.join(directories)


class LocalRunner:
    """Run jobs on the host with kernel limits and, on macOS, a seatbelt sandbox."""

    name = "local"

    def __init__(
        self,
        root: Path,
        *,
        sandbox: Literal["auto", "seatbelt", "none"] = "auto",
        tool_path: str | None = None,
    ) -> None:
        self._root = root
        self._tool_path = tool_path or default_tool_path()
        if sandbox == "seatbelt" and not seatbelt_available():
            raise RuntimeError("sandbox 'seatbelt' was requested but sandbox-exec is not usable")
        use_seatbelt = sandbox == "seatbelt" or (sandbox == "auto" and seatbelt_available())
        self.sandbox = "seatbelt" if use_seatbelt else "none"

    def command(self, spec: JobSpec) -> list[str]:
        limits = {
            "cpu": spec.limits.cpu_seconds,
            "fsize": spec.limits.file_mb * 1024 * 1024,
            # Address-space limits are only meaningful on Linux; macOS accepts
            # the call but does not enforce it, and the watchdog covers both.
            "address_space": spec.limits.memory_mb * 1024 * 1024 * 4
            if sys.platform.startswith("linux")
            else 0,
        }
        command = [sys.executable, "-I", "-S", "-c", _LAUNCHER, json.dumps(limits)]
        if self.sandbox == "seatbelt":
            command += [SANDBOX_EXEC, "-p", seatbelt_profile(spec.cwd, self._root)]
        return [*command, *spec.argv]

    def run(
        self,
        spec: JobSpec,
        *,
        cancel: threading.Event | None = None,
        on_line: LineCallback | None = None,
    ) -> JobOutcome:
        return supervise(
            self.command(spec),
            cwd=spec.cwd,
            env=base_environment(spec, self._tool_path),
            spec=spec,
            cancel=cancel,
            on_line=on_line,
            watch_memory=True,
        )
