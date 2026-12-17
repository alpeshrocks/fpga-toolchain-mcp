"""Workspace handles map to directories, and nothing escapes one."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fpga_mcp.validation import ValidationError
from fpga_mcp.workspace import WorkspaceStore, file_uri, log_uri


@pytest.fixture
def store(tmp_path: Path) -> WorkspaceStore:
    return WorkspaceStore(tmp_path / "root", max_source_bytes=1000, max_files=5)


def test_create_gives_an_unguessable_private_directory(store: WorkspaceStore) -> None:
    first, second = store.create("one"), store.create()
    assert first != second
    assert len(first) == 3 + 32
    directory = store.directory(first)
    assert directory.parent == store.root
    assert directory.stat().st_mode & 0o077 == 0


def test_unknown_and_malformed_handles(store: WorkspaceStore) -> None:
    with pytest.raises(ValidationError) as caught:
        store.directory("ws_" + "0" * 32)
    assert caught.value.code == "unknown_workspace"
    for bad in ("..", "ws_../x", "", "ws_" + "0" * 31):
        with pytest.raises(ValidationError) as caught:
            store.directory(bad)
        assert caught.value.code == "invalid_workspace"


def test_a_handle_naming_a_file_or_link_is_not_a_workspace(
    store: WorkspaceStore, tmp_path: Path
) -> None:
    store.create()
    handle = "ws_" + "1" * 32
    (store.root / handle).symlink_to(tmp_path)
    with pytest.raises(ValidationError) as caught:
        store.directory(handle)
    assert caught.value.code == "unknown_workspace"


def test_write_read_list_round_trip(store: WorkspaceStore) -> None:
    handle = store.create()
    size, digest = store.write_text(handle, "rtl/counter.v", "module counter; endmodule\n")
    assert size == 26
    assert len(digest) == 64
    assert store.read_text(handle, "rtl/counter.v") == "module counter; endmodule\n"
    files, truncated = store.list_files(handle)
    assert files == [("rtl/counter.v", 26)]
    assert not truncated


@pytest.mark.parametrize(
    "path",
    ["../escape.v", "/tmp/escape.v", "a/../../escape.v", ".jobs/x.v", "sub/../../../x.v"],
)
def test_traversal_is_refused_on_write(store: WorkspaceStore, path: str) -> None:
    handle = store.create()
    with pytest.raises(ValidationError) as caught:
        store.write_text(handle, path, "x")
    assert caught.value.code == "invalid_path"
    assert not (store.root / "escape.v").exists()


def test_a_symlinked_directory_cannot_be_written_through(
    store: WorkspaceStore, tmp_path: Path
) -> None:
    """A job could plant a link inside its workspace; a later write must not follow it."""
    handle = store.create()
    outside = tmp_path / "outside"
    outside.mkdir()
    (store.directory(handle) / "link").symlink_to(outside)
    with pytest.raises(ValidationError) as caught:
        store.write_text(handle, "link/pwned.v", "x")
    assert caught.value.code == "path_escape"
    assert list(outside.iterdir()) == []


def test_a_symlinked_file_cannot_be_read_or_overwritten(
    store: WorkspaceStore, tmp_path: Path
) -> None:
    handle = store.create()
    secret = tmp_path / "secret.v"
    secret.write_text("secret")
    (store.directory(handle) / "leak.v").symlink_to(secret)
    with pytest.raises(ValidationError) as caught:
        store.read_text(handle, "leak.v")
    assert caught.value.code == "path_escape"
    with pytest.raises(ValidationError):
        store.write_text(handle, "leak.v", "overwritten")
    assert secret.read_text() == "secret"
    # Links are not listed either.
    assert store.list_files(handle)[0] == []


def test_a_link_that_stays_inside_the_workspace_is_still_not_followed_on_write(
    store: WorkspaceStore,
) -> None:
    handle = store.create()
    store.write_text(handle, "real.v", "real")
    link = store.directory(handle) / "alias.v"
    link.symlink_to("real.v")
    # resolve() maps the alias to real.v, which is inside the workspace, so the
    # write goes to the real file rather than through a dangling name.
    store.write_text(handle, "alias.v", "changed")
    assert store.read_text(handle, "real.v") == "changed"
    assert os.path.islink(link)


def test_size_and_count_limits(store: WorkspaceStore) -> None:
    handle = store.create()
    with pytest.raises(ValidationError) as caught:
        store.write_text(handle, "big.v", "x" * 1001)
    assert caught.value.code == "file_too_large"
    for index in range(5):
        store.write_text(handle, f"f{index}.v", "x")
    with pytest.raises(ValidationError) as caught:
        store.write_text(handle, "one_more.v", "x")
    assert caught.value.code == "workspace_full"
    # Replacing an existing file is still allowed at the limit.
    store.write_text(handle, "f0.v", "y")


def test_only_text_with_an_allowed_extension_is_written(store: WorkspaceStore) -> None:
    handle = store.create()
    for path in ("run.sh", "a.py", "Makefile", "x.sby", "x.ys", "x.tcl"):
        with pytest.raises(ValidationError):
            store.write_text(handle, path, "x")
    with pytest.raises(ValidationError) as caught:
        store.write_text(handle, "a.v", b"bytes")  # type: ignore[arg-type]
    assert caught.value.code == "invalid_content"


def test_jobs_get_their_own_directory_and_log(store: WorkspaceStore) -> None:
    handle = store.create()
    job = store.new_job(handle, "lint")
    assert job.directory.is_dir()
    assert (job.directory / "tmp").is_dir()
    assert job.relative_dir == f".jobs/{job.job_id}"
    assert job.log_uri == log_uri(handle, job.job_id)
    assert job.log_uri == f"fpga://workspace/{handle}/logs/{job.job_id}"
    with pytest.raises(ValidationError) as caught:
        store.read_log(handle, job.job_id)
    assert caught.value.code == "unknown_job"
    job.log_path.write_text("hello\n")
    assert store.read_log(handle, job.job_id) == "hello\n"
    with pytest.raises(ValidationError):
        store.read_log(handle, "../../etc/passwd")
    # Job directories never appear in the listing.
    assert store.list_files(handle)[0] == []


def test_build_paths_and_uris(store: WorkspaceStore) -> None:
    handle = store.create()
    absolute, relative = store.build_path(handle, "counter.ice40.json")
    assert relative == "build/counter.ice40.json"
    assert absolute == store.directory(handle).resolve() / "build" / "counter.ice40.json"
    assert file_uri(handle, relative) == f"fpga://workspace/{handle}/files/{relative}"
    with pytest.raises(ValidationError):
        store.build_path(handle, "../x.json")
