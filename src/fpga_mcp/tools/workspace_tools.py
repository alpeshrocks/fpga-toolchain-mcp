"""Workspace tools: create a handle, write a source file, list files."""

from __future__ import annotations

from fpga_mcp.models import FileEntry, WorkspaceInfo, WorkspaceListing, WriteResult
from fpga_mcp.tools.common import ToolContext, invalid
from fpga_mcp.validation import ValidationError, check_label
from fpga_mcp.workspace import file_uri


def create_workspace(ctx: ToolContext, label: str | None = None) -> WorkspaceInfo:
    tool = "create_workspace"
    try:
        handle = ctx.store.create(check_label(label))
    except ValidationError as exc:
        return invalid(WorkspaceInfo, tool, exc)
    return WorkspaceInfo(ok=True, tool=tool, workspace=handle, label=label)


def write_source(ctx: ToolContext, workspace: str, path: str, content: str) -> WriteResult:
    tool = "write_source"
    try:
        size, digest = ctx.store.write_text(workspace, path, content)
    except ValidationError as exc:
        return invalid(WriteResult, tool, exc)
    return WriteResult(
        ok=True,
        tool=tool,
        workspace=workspace,
        path=path,
        bytes_written=size,
        sha256=digest,
        uri=file_uri(workspace, path),
    )


def list_workspace(ctx: ToolContext, workspace: str) -> WorkspaceListing:
    tool = "list_workspace"
    try:
        entries, truncated = ctx.store.list_files(workspace)
    except ValidationError as exc:
        return invalid(WorkspaceListing, tool, exc)
    return WorkspaceListing(
        ok=True,
        tool=tool,
        workspace=workspace,
        files=[FileEntry(path=path, size_bytes=size) for path, size in entries],
        truncated=truncated,
    )
