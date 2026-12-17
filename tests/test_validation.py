"""Argument validation: the first line of defence, so it is tested exhaustively."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fpga_mcp.validation import (
    SOURCE_EXTENSIONS,
    ValidationError,
    check_device,
    check_frequency,
    check_handle,
    check_int,
    check_job,
    check_label,
    check_module,
    check_plusargs,
    check_relative_path,
    check_signals,
    check_source_files,
    check_target,
)


@pytest.mark.parametrize("name", ["counter", "_x", "uart_tx", "a$b", "A" * 128])
def test_module_names_accepted(name: str) -> None:
    assert check_module(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "-top",  # would be read by a tool as an option
        "--top-module",
        "-p",
        "9lives",
        "a b",
        "a;b",
        "a\nb",
        "top\x00",
        "$(reboot)",
        "`id`",
        "a/b",
        "A" * 129,
        "tb -o /tmp/x",
    ],
)
def test_module_names_rejected(name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        check_module(name)
    assert caught.value.code == "invalid_module_name"


@pytest.mark.parametrize(
    "path",
    ["counter.v", "rtl/counter.sv", "a/b/c/d.v", "tb/uart_tx_tb.v", "x.vh", "with-dash_1.v"],
)
def test_source_paths_accepted(path: str) -> None:
    assert check_relative_path(path, extensions=SOURCE_EXTENSIONS) == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/etc/passwd",
        "../secret.v",
        "a/../../b.v",
        "a/./b.v",
        "./a.v",
        "a//b.v",
        "-f.v",  # a leading dash would make the file name an option
        "a/-b.v",
        "~/x.v",
        "a\\b.v",
        "a b.v",
        "a\x00.v",
        "a/b/c/d/e.v",  # too deep
        ".hidden.v",
        "C:/x.v",
        "x.v\n",
        "x.v;rm",
        "é.v",
    ],
)
def test_source_paths_rejected(path: str) -> None:
    with pytest.raises(ValidationError) as caught:
        check_relative_path(path, extensions=SOURCE_EXTENSIONS)
    assert caught.value.code == "invalid_path"


@pytest.mark.parametrize("path", ["counter.py", "counter", "x.sh", "counter.v.exe", "Makefile"])
def test_extension_allow_list(path: str) -> None:
    with pytest.raises(ValidationError):
        check_relative_path(path, extensions=SOURCE_EXTENSIONS)


def test_source_file_lists() -> None:
    assert check_source_files(["a.v", "b.sv"]) == ["a.v", "b.sv"]
    for bad in ([], ["a.v", "a.v"], [f"f{i}.v" for i in range(65)]):
        with pytest.raises(ValidationError) as caught:
            check_source_files(bad)
        assert caught.value.code == "invalid_files"
    with pytest.raises(ValidationError):
        check_source_files("a.v")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        check_source_files([1])  # type: ignore[list-item]


def test_handles_and_jobs() -> None:
    handle = "ws_" + "a" * 32
    assert check_handle(handle) == handle
    for bad in ("", "ws_", "ws_" + "g" * 32, "../" + handle, handle + "/..", "WS_" + "a" * 32):
        with pytest.raises(ValidationError):
            check_handle(bad)
    assert check_job("lint-0123456789ab") == "lint-0123456789ab"
    for bad in ("lint", "lint-xyz", "../lint-0123456789ab", "lint-0123456789ab/.."):
        with pytest.raises(ValidationError):
            check_job(bad)


def test_plusargs() -> None:
    assert check_plusargs(None) == []
    assert check_plusargs(["SEED=3", "VERBOSE"]) == ["SEED=3", "VERBOSE"]
    for bad in (["-M."], ["+x"], ["a b"], ["a=$(id)"], ["a;b"], ["x"] * 33):
        with pytest.raises(ValidationError):
            check_plusargs(bad)


def test_signals() -> None:
    assert check_signals(["tb.dut.count", "count[3:0]", "a$b"]) == [
        "tb.dut.count",
        "count[3:0]",
        "a$b",
    ]
    for bad in ([], ["a b"], ["a[x]"], ["-x"], ["s"] * 65):
        with pytest.raises(ValidationError):
            check_signals(bad)


def test_targets_and_devices() -> None:
    assert check_target("ice40") == "ice40"
    with pytest.raises(ValidationError):
        check_target("xc7")
    check_device("ice40", "hx1k", "tq144")
    check_device("ecp5", "25k", "CABGA381")
    for target, device, package in (
        ("ice40", "25k", "tq144"),
        ("ice40", "hx1k", "--pcf"),
        ("ice40", "--help", "tq144"),
        ("ecp5", "hx1k", "CABGA381"),
        ("ice40", "hx1k", "tq 144"),
    ):
        with pytest.raises(ValidationError):
            check_device(target, device, package)


def test_numbers() -> None:
    assert check_int(5, "seed", 0, 10) == 5
    for bad in (-1, 11, True, 1.5, "3", None):
        with pytest.raises(ValidationError):
            check_int(bad, "seed", 0, 10)  # type: ignore[arg-type]
    assert check_frequency(None) is None
    assert check_frequency(12) == 12.0
    for bad in (0, -1, 1e9, float("nan"), float("inf"), "12", True):
        with pytest.raises(ValidationError):
            check_frequency(bad)  # type: ignore[arg-type]


def test_labels() -> None:
    assert check_label(None) is None
    assert check_label("my design 1") == "my design 1"
    for bad in ("", "-x", "a/b", "x" * 65, "a\nb"):
        with pytest.raises(ValidationError):
            check_label(bad)


@given(st.text(max_size=40))
def test_accepted_paths_are_always_safe(path: str) -> None:
    """Whatever passes validation is relative, stays below its root and cannot be an option."""
    try:
        checked = check_relative_path(path)
    except ValidationError:
        return
    parts = checked.split("/")
    assert not checked.startswith("/")
    assert ".." not in parts
    assert "." not in parts
    assert all(part and not part.startswith("-") for part in parts)
    assert checked.isascii()
    assert checked.isprintable()


@given(st.text(max_size=40))
def test_accepted_module_names_cannot_be_options(name: str) -> None:
    try:
        checked = check_module(name)
    except ValidationError:
        return
    assert not checked.startswith("-")
    assert checked.isascii()
    assert not any(character.isspace() for character in checked)
