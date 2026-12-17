"""Discovery of the external tools and their versions."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
from dataclasses import dataclass

from fpga_mcp.models import ToolInfo

# Tool name -> (executable, version arguments). Fixed vectors: nothing here
# comes from a client.
TOOLS: dict[str, tuple[str, tuple[str, ...]]] = {
    "verilator": ("verilator", ("--version",)),
    "iverilog": ("iverilog", ("-V",)),
    "vvp": ("vvp", ("-V",)),
    "yosys": ("yosys", ("-V",)),
    "nextpnr-ice40": ("nextpnr-ice40", ("--version",)),
    "nextpnr-ecp5": ("nextpnr-ecp5", ("--version",)),
    "icepack": ("icepack", ()),
    "ecppack": ("ecppack", ("--version",)),
    "sby": ("sby", ("--version",)),
    "yices-smt2": ("yices-smt2", ("--version",)),
}

_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[+-][A-Za-z0-9.]+)?")


@dataclass(frozen=True)
class _Probe:
    path: str | None
    version: str | None


class Toolchain:
    """Finds tools on PATH once and remembers the answer."""

    def __init__(self) -> None:
        self._cache: dict[str, _Probe] = {}
        self._features: dict[str, bool] = {}
        self._lock = threading.Lock()

    def path(self, tool: str) -> str | None:
        return self._probe(tool).path

    def available(self, tool: str) -> bool:
        return self._probe(tool).path is not None

    def missing(self, *tools: str) -> list[str]:
        return [tool for tool in tools if not self.available(tool)]

    def info(self, tool: str) -> ToolInfo:
        probe = self._probe(tool)
        return ToolInfo(
            name=tool, path=probe.path, version=probe.version, available=probe.path is not None
        )

    def report(self) -> list[ToolInfo]:
        return [self.info(tool) for tool in TOOLS]

    def verilator_has_sarif(self) -> bool:
        """Whether this Verilator can write diagnostics as SARIF (a recent option)."""
        with self._lock:
            cached = self._features.get("sarif")
        if cached is not None:
            return cached
        supported = False
        path = self.path("verilator")
        if path is not None:
            output = _capture([path, "--help"])
            supported = "--diagnostics-sarif-output" in output
        with self._lock:
            self._features["sarif"] = supported
        return supported

    def _probe(self, tool: str) -> _Probe:
        with self._lock:
            cached = self._cache.get(tool)
        if cached is not None:
            return cached
        executable, version_args = TOOLS[tool]
        path = shutil.which(executable)
        version: str | None = None
        if path is not None and version_args:
            match = _VERSION_RE.search(_capture([path, *version_args]))
            version = match.group(0) if match else None
        probe = _Probe(path, version)
        with self._lock:
            self._cache[tool] = probe
        return probe


def _capture(argv: list[str]) -> str:
    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, timeout=20, check=False, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (completed.stdout or "") + (completed.stderr or "")
