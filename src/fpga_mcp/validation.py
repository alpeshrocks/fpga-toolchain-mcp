"""Validation of every value a model can supply.

Nothing a client sends is ever placed on a command line until it has matched
one of the patterns or allow-lists here. Each pattern forbids a leading dash,
so a validated value can never be read by a tool as an option, and forbids
whitespace, quotes and semicolons, so it cannot split a Yosys script line.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Final

HANDLE_RE: Final = re.compile(r"ws_[0-9a-f]{32}")
JOB_RE: Final = re.compile(r"[a-z_]{2,24}-[0-9a-f]{12}")
MODULE_RE: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,127}")
COMPONENT_RE: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
LABEL_RE: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,63}")
PLUSARG_RE: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(=[A-Za-z0-9_.+-]{0,64})?")
SIGNAL_RE: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_$.]{0,255}(\[[0-9]{1,6}(:[0-9]{1,6})?\])?")
PACKAGE_RE: Final = re.compile(r"[A-Za-z0-9]{2,16}(:[A-Za-z0-9]{1,8})?")

MAX_PATH_DEPTH: Final = 4

SOURCE_EXTENSIONS: Final = frozenset({".v", ".sv", ".vh", ".svh"})
WRITABLE_EXTENSIONS: Final = SOURCE_EXTENSIONS | {".pcf", ".lpf", ".hex", ".mem", ".txt", ".md"}

ICE40_DEVICES: Final = frozenset(
    {"lp384", "lp1k", "lp4k", "lp8k", "hx1k", "hx4k", "hx8k", "up3k", "up5k", "u1k", "u2k", "u4k"}
)
ECP5_DEVICES: Final = frozenset(
    {"12k", "25k", "45k", "85k", "um-25k", "um-45k", "um-85k", "um5g-25k", "um5g-45k", "um5g-85k"}
)
TARGETS: Final = frozenset({"ice40", "ecp5"})


class ValidationError(ValueError):
    """A client-supplied value failed validation. Carries a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _shorten(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def check_handle(value: str) -> str:
    if not isinstance(value, str) or not HANDLE_RE.fullmatch(value):
        raise ValidationError(
            "invalid_workspace",
            f"workspace handle {_shorten(value)} is not a handle returned by create_workspace",
        )
    return value


def check_job(value: str) -> str:
    if not isinstance(value, str) or not JOB_RE.fullmatch(value):
        raise ValidationError("invalid_job", f"job id {_shorten(value)} is not valid")
    return value


def check_module(value: str, what: str = "module name") -> str:
    if not isinstance(value, str) or not MODULE_RE.fullmatch(value):
        raise ValidationError(
            "invalid_module_name",
            f"{what} {_shorten(value)} must match [A-Za-z_][A-Za-z0-9_$]* (at most 128 characters)",
        )
    return value


def check_relative_path(value: str, *, extensions: frozenset[str] | None = None) -> str:
    """Return a normalised workspace-relative POSIX path, or raise.

    Lexical checks only; `WorkspaceStore.resolve` adds the file-system check
    that the path still lies inside the workspace once links are followed.
    """
    if not isinstance(value, str) or not value or len(value) > 400 or "\x00" in value:
        raise ValidationError("invalid_path", f"path {_shorten(value)} is not valid")
    if value.startswith("/") or "\\" in value:
        raise ValidationError("invalid_path", f"path {_shorten(value)} must be relative")
    parts = value.split("/")
    if len(parts) > MAX_PATH_DEPTH:
        raise ValidationError(
            "invalid_path", f"path {_shorten(value)} is deeper than {MAX_PATH_DEPTH} levels"
        )
    for part in parts:
        if part in {"", ".", ".."} or not COMPONENT_RE.fullmatch(part):
            raise ValidationError(
                "invalid_path",
                f"path {_shorten(value)} has a component that is not [A-Za-z0-9_][A-Za-z0-9_.-]*",
            )
    if extensions is not None and PurePosixPath(value).suffix.lower() not in extensions:
        allowed = ", ".join(sorted(extensions))
        raise ValidationError(
            "invalid_extension", f"path {_shorten(value)} must end in one of: {allowed}"
        )
    return value


def check_source_files(values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values:
        raise ValidationError("invalid_files", "at least one source file is required")
    if len(values) > 64:
        raise ValidationError("invalid_files", "at most 64 source files per job")
    checked = [check_relative_path(v, extensions=SOURCE_EXTENSIONS) for v in values]
    if len(set(checked)) != len(checked):
        raise ValidationError("invalid_files", "source files must not repeat")
    return checked


def check_label(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not LABEL_RE.fullmatch(value):
        raise ValidationError("invalid_label", f"label {_shorten(value)} is not valid")
    return value


def check_plusargs(values: list[str] | None) -> list[str]:
    if not values:
        return []
    if len(values) > 16:
        raise ValidationError("invalid_plusarg", "at most 16 plusargs")
    for value in values:
        if not isinstance(value, str) or not PLUSARG_RE.fullmatch(value):
            raise ValidationError(
                "invalid_plusarg",
                f"plusarg {_shorten(value)} must look like name or name=value, without the '+'",
            )
    return list(values)


def check_signals(values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values:
        raise ValidationError("invalid_signal", "at least one signal name is required")
    if len(values) > 64:
        raise ValidationError("invalid_signal", "at most 64 signals per request")
    for value in values:
        if not isinstance(value, str) or not SIGNAL_RE.fullmatch(value):
            raise ValidationError("invalid_signal", f"signal name {_shorten(value)} is not valid")
    return list(values)


def check_target(value: str) -> str:
    if value not in TARGETS:
        raise ValidationError(
            "invalid_target", f"target {_shorten(value)} must be one of: ecp5, ice40"
        )
    return value


def check_device(target: str, device: str, package: str) -> tuple[str, str]:
    devices = ICE40_DEVICES if check_target(target) == "ice40" else ECP5_DEVICES
    if device not in devices:
        raise ValidationError(
            "invalid_device",
            f"device {_shorten(device)} is not a {target} device; "
            f"choose one of: {', '.join(sorted(devices))}",
        )
    if not isinstance(package, str) or not PACKAGE_RE.fullmatch(package):
        raise ValidationError("invalid_package", f"package {_shorten(package)} is not valid")
    return device, package


def check_int(value: int, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError("invalid_argument", f"{what} must be an integer from {low} to {high}")
    return value


def check_frequency(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0.001 <= value <= 2000:
        raise ValidationError(
            "invalid_argument", "target_frequency_mhz must be a number from 0.001 to 2000"
        )
    return float(value)
