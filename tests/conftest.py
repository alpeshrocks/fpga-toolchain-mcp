"""Shared fixtures, and the rules that skip tests whose prerequisites are absent."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from importlib import resources
from pathlib import Path

import pytest

from fpga_mcp.client import McpClient, TransportError, http_client, stdio_client
from fpga_mcp.config import Limits, Settings
from fpga_mcp.context import build_context
from fpga_mcp.docker_runner import docker_available
from fpga_mcp.tools.common import ToolContext

DATA = Path(__file__).parent / "data"
LOGS = DATA / "logs"
CORE_TOOLS = ("verilator", "iverilog", "vvp", "yosys", "nextpnr-ice40")


def have(*tools: str) -> bool:
    return all(shutil.which(tool) is not None for tool in tools)


def needs(*tools: str) -> pytest.MarkDecorator:
    """Skip a test unless every named tool is installed."""
    missing = [tool for tool in tools if shutil.which(tool) is None]
    return pytest.mark.skipif(bool(missing), reason=f"not installed: {', '.join(missing)}")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    missing = [tool for tool in CORE_TOOLS if shutil.which(tool) is None]
    no_tools = pytest.mark.skip(reason=f"FPGA tools not installed: {', '.join(missing)}")
    no_docker = pytest.mark.skip(reason="Docker daemon is not running")
    no_harness = pytest.mark.skip(reason="agent-eval-harness is not installed")
    no_network = pytest.mark.skip(reason="network tests are off by default")
    docker = None
    harness = importlib.util.find_spec("agent_evals") is not None
    for item in items:
        if "toolchain" in item.keywords and missing:
            item.add_marker(no_tools)
        if "docker" in item.keywords:
            if docker is None:
                docker = docker_available()
            if not docker:
                item.add_marker(no_docker)
        if "integration" in item.keywords and not harness:
            item.add_marker(no_harness)
        if "network" in item.keywords:
            item.add_marker(no_network)


def design(name: str) -> str:
    return (resources.files("fpga_mcp.designs") / name).read_text(encoding="utf-8")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Short limits: nothing in the suite needs more, and a runaway job in a
    # test should cost seconds.
    return Settings(
        root=tmp_path / "root",
        limits=Limits(cpu_seconds=30, wall_seconds=40, memory_mb=2048, output_kb=1024),
    )


@pytest.fixture
def ctx(settings: Settings) -> ToolContext:
    return build_context(settings)


@pytest.fixture
def workspace(ctx: ToolContext) -> str:
    return ctx.store.create("test")


@pytest.fixture
def loaded(ctx: ToolContext, workspace: str) -> str:
    """A workspace holding every reference design and testbench."""
    for entry in resources.files("fpga_mcp.designs").iterdir():
        if entry.name.endswith((".v", ".pcf")):
            ctx.store.write_text(workspace, entry.name, entry.read_text(encoding="utf-8"))
    return workspace


def server_argv(root: Path, *extra: str) -> list[str]:
    return [sys.executable, "-m", "fpga_mcp", "serve", "--root", str(root), *extra]


@pytest.fixture
def stdio(tmp_path: Path) -> Iterator[McpClient]:
    """A client connected to a real server process over stdio."""
    client = stdio_client(server_argv(tmp_path / "root"), timeout=60)
    try:
        yield client
    finally:
        client.close()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def http_server(
    root: Path, *extra: str, env: Mapping[str, str] | None = None, port: int | None = None
) -> Iterator[tuple[str, subprocess.Popen[bytes]]]:
    """A real `fpga-mcp serve --transport http` process on a free loopback port."""
    port = port or free_port()
    process = subprocess.Popen(
        [*server_argv(root, "--transport", "http", "--port", str(port)), *extra],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, **(env or {})},
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if process.poll() is not None:
                    raise RuntimeError(f"server exited with {process.returncode}") from None
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp", process
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@pytest.fixture(scope="module")
def http_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """One HTTP server shared by a test module: start-up costs about a second."""
    with http_server(tmp_path_factory.mktemp("http-root")) as (url, _):
        yield url


@pytest.fixture(params=["stdio", "http"])
def client(request: pytest.FixtureRequest, tmp_path: Path, http_url: str) -> Iterator[McpClient]:
    """The same test against both transports."""
    if request.param == "stdio":
        connected = stdio_client(server_argv(tmp_path / "root"), timeout=60)
    else:
        connected = http_client(http_url, timeout=60)
    try:
        yield connected
    finally:
        connected.close()


RUNAWAY_TESTBENCH = """\
module runaway_tb;
  reg clk = 0;
  always #1 clk = ~clk;
endmodule
"""

__all__ = ["RUNAWAY_TESTBENCH", "TransportError", "free_port", "http_server"]
