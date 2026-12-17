"""Workspaces: the only state the server keeps, and all of it on disk.

A workspace handle is a random identifier that maps to one directory under the
configured root. The protocol has no sessions, so the handle is what a client
passes back to say which project it means. Because the mapping is purely
`root / handle`, any server process that shares the root can serve any request.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from fpga_mcp.validation import (
    WRITABLE_EXTENSIONS,
    ValidationError,
    check_handle,
    check_job,
    check_relative_path,
)

JOBS_DIR = ".jobs"
BUILD_DIR = "build"
_INTERNAL = frozenset({JOBS_DIR})


@dataclass(frozen=True)
class Job:
    """One tool invocation: where it runs and where its log goes."""

    workspace: str
    job_id: str
    directory: Path
    log_path: Path

    @property
    def log_uri(self) -> str:
        return log_uri(self.workspace, self.job_id)

    @property
    def relative_dir(self) -> str:
        return f"{JOBS_DIR}/{self.job_id}"


def log_uri(workspace: str, job_id: str) -> str:
    return f"fpga://workspace/{workspace}/logs/{job_id}"


def file_uri(workspace: str, path: str) -> str:
    return f"fpga://workspace/{workspace}/files/{path}"


class WorkspaceStore:
    def __init__(
        self,
        root: Path,
        *,
        max_source_bytes: int = 1_000_000,
        max_files: int = 500,
    ) -> None:
        self._root = root
        self._max_source_bytes = max_source_bytes
        self._max_files = max_files

    @property
    def root(self) -> Path:
        return self._root

    def create(self, label: str | None = None) -> str:
        self._root.mkdir(parents=True, exist_ok=True)
        handle = f"ws_{secrets.token_hex(16)}"
        directory = self._root / handle
        directory.mkdir(mode=0o700)
        (directory / JOBS_DIR).mkdir(mode=0o700)
        (directory / BUILD_DIR).mkdir(mode=0o700)
        meta = {"label": label}
        (directory / JOBS_DIR / "workspace.json").write_text(json.dumps(meta), encoding="utf-8")
        return handle

    def directory(self, handle: str) -> Path:
        """Return the workspace directory for a validated, existing handle."""
        check_handle(handle)
        directory = self._root / handle
        try:
            info = directory.lstat()
        except OSError:
            raise ValidationError(
                "unknown_workspace", f"workspace {handle} does not exist on this server"
            ) from None
        if not stat.S_ISDIR(info.st_mode):
            raise ValidationError("unknown_workspace", f"workspace {handle} does not exist")
        return directory

    def resolve(
        self,
        handle: str,
        relative: str,
        *,
        must_exist: bool = False,
        extensions: frozenset[str] | None = None,
    ) -> Path:
        """Map a client path to a real path that is provably inside the workspace.

        The lexical check rejects `..` and absolute paths. Resolving and
        comparing against the resolved workspace then also defeats a symbolic
        link planted inside the workspace by an earlier job.
        """
        check_relative_path(relative, extensions=extensions)
        base = self.directory(handle).resolve()
        if relative.split("/")[0] in _INTERNAL:
            raise ValidationError("invalid_path", f"path '{relative}' is reserved for the server")
        candidate = (base / relative).resolve()
        if candidate != base and base not in candidate.parents:
            raise ValidationError("path_escape", f"path '{relative}' leaves the workspace")
        if must_exist and not candidate.is_file():
            raise ValidationError("file_not_found", f"file '{relative}' is not in the workspace")
        return candidate

    def write_text(self, handle: str, relative: str, content: str) -> tuple[int, str]:
        if not isinstance(content, str):
            raise ValidationError("invalid_content", "content must be text")
        data = content.encode("utf-8")
        if len(data) > self._max_source_bytes:
            raise ValidationError(
                "file_too_large",
                f"content is {len(data)} bytes; the limit is {self._max_source_bytes}",
            )
        path = self.resolve(handle, relative, extensions=WRITABLE_EXTENSIONS)
        if not path.exists() and self._count_files(handle) >= self._max_files:
            raise ValidationError(
                "workspace_full", f"workspace already holds {self._max_files} files"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_NOFOLLOW: if the final component became a link between resolve() and
        # here, fail instead of writing through it.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise ValidationError(
                "write_failed", f"cannot write '{relative}': {exc.strerror}"
            ) from None
        with os.fdopen(descriptor, "wb") as handle_file:
            handle_file.write(data)
        return len(data), hashlib.sha256(data).hexdigest()

    def read_text(self, handle: str, relative: str, *, limit: int = 4_000_000) -> str:
        path = self.resolve(handle, relative, must_exist=True)
        if path.stat().st_size > limit:
            raise ValidationError(
                "file_too_large", f"file '{relative}' is larger than {limit} bytes"
            )
        return path.read_text(encoding="utf-8", errors="replace")

    def list_files(self, handle: str, *, limit: int = 1000) -> tuple[list[tuple[str, int]], bool]:
        base = self.directory(handle)
        entries: list[tuple[str, int]] = []
        truncated = False
        for current, directories, files in os.walk(base, followlinks=False):
            directories[:] = sorted(d for d in directories if d not in _INTERNAL)
            for name in sorted(files):
                path = Path(current) / name
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                if len(entries) >= limit:
                    truncated = True
                    break
                entries.append((path.relative_to(base).as_posix(), info.st_size))
        entries.sort()
        return entries, truncated

    def _count_files(self, handle: str) -> int:
        return len(self.list_files(handle, limit=self._max_files + 1)[0])

    def new_job(self, handle: str, tool: str) -> Job:
        base = self.directory(handle)
        job_id = f"{tool}-{secrets.token_hex(6)}"
        check_job(job_id)
        directory = base / JOBS_DIR / job_id
        directory.mkdir(mode=0o700, parents=True)
        (directory / "tmp").mkdir(mode=0o700)
        return Job(handle, job_id, directory, directory / "log.txt")

    def log_path(self, handle: str, job_id: str) -> Path:
        check_job(job_id)
        path = self.directory(handle) / JOBS_DIR / job_id / "log.txt"
        if not path.is_file():
            raise ValidationError("unknown_job", f"job {job_id} has no log in workspace {handle}")
        return path

    def read_log(self, handle: str, job_id: str) -> str:
        """The job's log, with the server's own directory layout taken out.

        Some tools print absolute paths. A client has no use for where the
        server keeps its workspaces, so the prefix is replaced.
        """
        text = self.log_path(handle, job_id).read_text(encoding="utf-8", errors="replace")
        directory = self.directory(handle)
        prefixes = {os.path.realpath(directory), str(directory)}
        for prefix in sorted(prefixes, key=len, reverse=True):
            text = text.replace(prefix, "<workspace>")
        return text

    def build_path(self, handle: str, name: str) -> tuple[Path, str]:
        """Return the absolute and workspace-relative path of a build artefact."""
        relative = f"{BUILD_DIR}/{name}"
        check_relative_path(relative)
        directory = self.directory(handle) / BUILD_DIR
        directory.mkdir(exist_ok=True)
        return directory / name, relative
