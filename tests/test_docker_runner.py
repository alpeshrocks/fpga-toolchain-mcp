"""The container runner: its command line is tested everywhere, its execution where Docker runs."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from fpga_mcp.config import Limits, Settings
from fpga_mcp.context import build_context
from fpga_mcp.docker_runner import DockerRunner, docker_available
from fpga_mcp.runner import JobSpec


def spec(tmp_path: Path, *argv: str) -> JobSpec:
    workspace = tmp_path / "ws"
    job = workspace / ".jobs" / "lint-0123456789ab"
    (job / "tmp").mkdir(parents=True)
    return JobSpec(
        argv=tuple(argv),
        cwd=workspace,
        log_path=job / "log.txt",
        tmp_dir=job / "tmp",
        limits=Limits(cpu_seconds=10, wall_seconds=20, memory_mb=256, file_mb=8),
        env={"EXTRA": "1"},
    )


def option(command: list[str], name: str) -> list[str]:
    return [command[i + 1] for i, word in enumerate(command) if word == name]


def test_command_isolates_the_job(tmp_path: Path) -> None:
    job = spec(tmp_path, "verilator", "--lint-only", "-Wall", "counter.v")
    command = DockerRunner("fpga-toolchain-mcp:latest", user="1000:1000").command(job)
    assert command[:3] == ["docker", "run", "--rm"]
    assert option(command, "--network") == ["none"]
    assert "--read-only" in command
    assert option(command, "--cap-drop") == ["ALL"]
    assert option(command, "--security-opt") == ["no-new-privileges"]
    assert option(command, "--pids-limit") == ["256"]
    assert option(command, "--user") == ["1000:1000"]
    assert "--privileged" not in command
    # Exactly one mount: the job's own workspace, and nothing else from the host.
    assert option(command, "--mount") == [f"type=bind,source={job.cwd},target=/work"]
    assert "-v" not in command
    assert "--volume" not in command
    assert option(command, "--workdir") == ["/work"]


def test_command_carries_the_limits(tmp_path: Path) -> None:
    command = DockerRunner("image").command(spec(tmp_path, "yosys", "-s", "synth.ys"))
    assert option(command, "--memory") == ["256m"]
    # Swap equal to memory means no swap, so the memory limit is the real limit.
    assert option(command, "--memory-swap") == ["256m"]
    assert option(command, "--cpus") == ["2.0"]
    assert option(command, "--ulimit") == ["cpu=10:12", f"fsize={8 * 1024 * 1024}", "core=0"]


def test_the_tool_is_the_entrypoint_and_its_arguments_follow_the_image(tmp_path: Path) -> None:
    """Arguments after the image name go to the tool verbatim; none can become a docker option."""
    job = spec(tmp_path, "iverilog", "-g2012", "-s", "tb", "-o", ".jobs/x/sim.vvp", "a.v")
    command = DockerRunner("image").command(job)
    image_at = command.index("image")
    assert command[image_at - 2 : image_at] == ["--entrypoint", "iverilog"]
    assert command[image_at + 1 :] == ["-g2012", "-s", "tb", "-o", ".jobs/x/sim.vvp", "a.v"]


def test_environment_is_explicit(tmp_path: Path) -> None:
    command = DockerRunner("image").command(spec(tmp_path, "vvp", "x"))
    assert option(command, "--env") == [
        "HOME=/work/.jobs/lint-0123456789ab/tmp",
        "TMPDIR=/work/.jobs/lint-0123456789ab/tmp",
        "LC_ALL=C",
        "EXTRA=1",
    ]
    assert "--env-file" not in command


def test_container_names_are_per_job(tmp_path: Path) -> None:
    assert DockerRunner("image").container_name(spec(tmp_path, "x")) == "fpga-mcp-lint-0123456789ab"


def test_settings_select_the_container_runner(tmp_path: Path) -> None:
    context = build_context(Settings(root=tmp_path / "root", runner="docker", docker_image="img"))
    assert context.runner.name == "docker"
    assert context.runner.sandbox == "container"


def test_availability_probe_is_false_without_a_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert docker_available() is False


@pytest.mark.docker
def test_a_job_runs_in_a_container_without_network(tmp_path: Path) -> None:
    job = spec(
        tmp_path, "sh", "-c", "echo inside; wget -q -T 2 -O- http://example.com || echo no-net"
    )
    outcome = DockerRunner("busybox:stable").run(job)
    log = job.log_path.read_text()
    assert outcome.started
    assert "inside" in log
    assert "no-net" in log


@pytest.mark.docker
def test_container_wall_clock_limit(tmp_path: Path) -> None:
    job = spec(tmp_path, "sleep", "60")
    limited = JobSpec(
        argv=job.argv,
        cwd=job.cwd,
        log_path=job.log_path,
        tmp_dir=job.tmp_dir,
        limits=Limits(wall_seconds=2),
    )
    assert DockerRunner("busybox:stable").run(limited).limit_hit == "wall"
