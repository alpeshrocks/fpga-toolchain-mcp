"""Assemble a `ToolContext` from settings."""

from __future__ import annotations

from fpga_mcp.config import Settings
from fpga_mcp.docker_runner import DockerRunner
from fpga_mcp.runner import LocalRunner, Runner
from fpga_mcp.toolchain import Toolchain
from fpga_mcp.tools.common import ToolContext
from fpga_mcp.workspace import WorkspaceStore


def build_context(settings: Settings, *, runner: Runner | None = None) -> ToolContext:
    store = WorkspaceStore(
        settings.root,
        max_source_bytes=settings.max_source_bytes,
        max_files=settings.max_workspace_files,
    )
    settings.root.mkdir(parents=True, exist_ok=True)
    chosen: Runner
    if runner is not None:
        chosen = runner
    elif settings.runner == "docker":
        chosen = DockerRunner(settings.docker_image)
    else:
        chosen = LocalRunner(settings.root, sandbox=settings.sandbox)
    return ToolContext(settings=settings, store=store, runner=chosen, toolchain=Toolchain())
