"""Run each job in its own container.

The container is the security boundary for untrusted designs on hosts without
a native sandbox: no network, a read-only root file system, no capabilities, a
process limit, and only the job's workspace mounted read-write. The same
relative argument vector used by the local runner runs unchanged because the
workspace is the working directory in both.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path

from fpga_mcp.runner import JobOutcome, JobSpec, LineCallback, supervise

CONTAINER_WORKDIR = "/work"


def docker_available() -> bool:
    """True when the Docker CLI exists and its daemon answers."""
    if shutil.which("docker") is None:
        return False
    try:
        probe = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


class DockerRunner:
    name = "docker"
    sandbox = "container"

    def __init__(self, image: str, *, cpus: float = 2.0, user: str | None = None) -> None:
        self._image = image
        self._cpus = cpus
        self._user = user if user is not None else f"{os.getuid()}:{os.getgid()}"

    def container_name(self, spec: JobSpec) -> str:
        return f"fpga-mcp-{spec.log_path.parent.name}"

    def command(self, spec: JobSpec) -> list[str]:
        limits = spec.limits
        relative_tmp = spec.tmp_dir.relative_to(spec.cwd).as_posix()
        tmp = f"{CONTAINER_WORKDIR}/{relative_tmp}"
        command = [
            "docker",
            "run",
            "--rm",
            "--name",
            self.container_name(spec),
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "256",
            "--cpus",
            str(self._cpus),
            "--memory",
            f"{limits.memory_mb}m",
            "--memory-swap",
            f"{limits.memory_mb}m",
            "--ulimit",
            f"cpu={limits.cpu_seconds}:{limits.cpu_seconds + 2}",
            "--ulimit",
            f"fsize={limits.file_mb * 1024 * 1024}",
            "--ulimit",
            "core=0",
            "--user",
            self._user,
            "--mount",
            f"type=bind,source={spec.cwd},target={CONTAINER_WORKDIR}",
            "--workdir",
            CONTAINER_WORKDIR,
            "--env",
            f"HOME={tmp}",
            "--env",
            f"TMPDIR={tmp}",
            "--env",
            "LC_ALL=C",
        ]
        for key, value in sorted(spec.env.items()):
            command += ["--env", f"{key}={value}"]
        # An explicit entrypoint keeps the image's own entrypoint from
        # reinterpreting the tool's arguments.
        return [*command, "--entrypoint", spec.argv[0], self._image, *spec.argv[1:]]

    def run(
        self,
        spec: JobSpec,
        *,
        cancel: threading.Event | None = None,
        on_line: LineCallback | None = None,
    ) -> JobOutcome:
        name = self.container_name(spec)

        def kill_container() -> None:
            subprocess.run(["docker", "kill", name], capture_output=True, timeout=20, check=False)

        outcome = supervise(
            self.command(spec),
            cwd=Path(spec.cwd),
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(spec.tmp_dir)},
            spec=spec,
            cancel=cancel,
            on_line=on_line,
            watch_memory=False,
            on_kill=kill_container,
        )
        if outcome.limit_hit is None and not outcome.cancelled and outcome.exit_code == 137:
            # 137 is SIGKILL inside the container; with the limits above, that
            # is the kernel's out-of-memory killer.
            return JobOutcome(
                outcome.started,
                outcome.exit_code,
                outcome.signal,
                outcome.duration_s,
                "memory",
                False,
                outcome.output_bytes,
                outcome.error,
            )
        return outcome
