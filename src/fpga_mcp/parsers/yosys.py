"""Yosys: resource counts from `stat -json`, diagnostics from the log."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from fpga_mcp.models import Diagnostic, Severity
from fpga_mcp.parsers import MalformedDocumentError, strict_document

# Cell-type prefixes per resource class and target. A cell type is counted in
# the first class whose prefix it starts with; anything unmatched still shows
# up in the full breakdown.
_CLASSES: dict[str, dict[str, tuple[str, ...]]] = {
    "ice40": {
        "luts": ("SB_LUT4",),
        "flip_flops": ("SB_DFF",),
        "carries": ("SB_CARRY",),
        "brams": ("SB_RAM40_4K", "SB_RAM256x16", "SB_SPRAM256KA"),
        "dsps": ("SB_MAC16",),
        "distributed_rams": (),
    },
    "ecp5": {
        "luts": ("LUT4",),
        "flip_flops": ("TRELLIS_FF",),
        "carries": ("CCU2C",),
        "brams": ("DP16KD", "PDPW16KD"),
        "dsps": ("MULT18X18D", "MULT9X9D", "ALU54B", "ALU24B"),
        "distributed_rams": ("TRELLIS_DPR16X4", "TRELLIS_RAMW"),
    },
}


@dataclass
class Resources:
    luts: int = 0
    flip_flops: int = 0
    carries: int = 0
    brams: int = 0
    dsps: int = 0
    distributed_rams: int = 0
    cells: int = 0
    wires: int = 0
    wire_bits: int = 0
    cell_breakdown: dict[str, int] = field(default_factory=dict)


def classify(cell_counts: dict[str, int], target: str) -> Resources:
    classes = _CLASSES[target]
    resources = Resources(cell_breakdown=dict(sorted(cell_counts.items())))
    for cell, count in cell_counts.items():
        name = cell.lstrip("\\$")
        for resource, prefixes in classes.items():
            if any(name.startswith(prefix) for prefix in prefixes):
                setattr(resources, resource, getattr(resources, resource) + count)
                break
    return resources


@strict_document
def parse_stat(document: dict[str, Any], target: str, top: str | None = None) -> Resources:
    """Read the design totals from a `stat -json` document.

    Yosys writes per-module counts under `modules` and, for a hierarchical
    design, totals under `design`. After `synth_*` the design is flat, so the
    two agree; `design` is preferred and the top module is the fallback.
    """
    section = document.get("design")
    if not isinstance(section, dict):
        modules = document.get("modules", {})
        key = f"\\{top}" if top is not None and f"\\{top}" in modules else None
        if key is None and len(modules) == 1:
            key = next(iter(modules))
        if key is None:
            raise MalformedDocumentError(
                "stat JSON has neither a design section nor the top module"
            )
        section = modules[key]
    counts_raw = section.get("num_cells_by_type", {})
    counts = {str(k): int(v) for k, v in counts_raw.items()}
    resources = classify(counts, target)
    resources.cells = int(section.get("num_cells", sum(counts.values())))
    resources.wires = int(section.get("num_wires", 0))
    resources.wire_bits = int(section.get("num_wire_bits", 0))
    return resources


# counter.v:9: Warning: Identifier `\z' is implicitly declared.
# Warning: wire '\z' is assigned in a block at bad.v:9.9-9.18.
# ERROR: Module `nosuch' not found!
# bad.v:3: ERROR: syntax error, unexpected TOK_ID
_LOCATED = re.compile(
    r"^(?P<file>[^:\s][^:]*):(?P<line>\d+): (?P<kind>Warning|ERROR): (?P<message>.+)$"
)
_PLAIN = re.compile(r"^(?:ABC: )?(?P<kind>Warning|ERROR): (?P<message>.+)$")
_TRAILING_LOCATION = re.compile(r" at (?P<file>[^\s:]+):(?P<line>\d+)\.\d+-\d+\.\d+\.$")
# ABC prints this for every purely combinational sub-network; it is not about the design.
_NOISE = ("The network is combinational",)


def parse_log(text: str) -> list[Diagnostic]:
    """Collect warnings and errors from a Yosys log, without duplicates.

    Yosys repeats each warning in a summary at the end of the log, so
    identical messages are reported once.
    """
    diagnostics: list[Diagnostic] = []
    seen: set[tuple[str, str, str | None, int | None]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        located = _LOCATED.match(line)
        plain = None if located else _PLAIN.match(line)
        match = located or plain
        if match is None:
            continue
        message = match["message"].strip()
        if any(noise in message for noise in _NOISE):
            continue
        severity: Severity = "error" if match["kind"] == "ERROR" else "warning"
        file: str | None = None
        line_number: int | None = None
        if located is not None:
            file = PurePosixPath(located["file"]).name
            line_number = int(located["line"])
        else:
            trailing = _TRAILING_LOCATION.search(message)
            if trailing is not None:
                file = PurePosixPath(trailing["file"]).name
                line_number = int(trailing["line"])
        key = (severity, message, file, line_number)
        if key in seen:
            continue
        seen.add(key)
        diagnostics.append(
            Diagnostic(severity=severity, message=message, file=file, line=line_number)
        )
    return diagnostics
