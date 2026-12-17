"""Verilator diagnostics, from SARIF where the tool can write it, else from text."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urlparse

from fpga_mcp.models import Diagnostic, Severity
from fpga_mcp.parsers import strict_document

# %Warning-WIDTHTRUNC: w.v:3:32: message      %Error: bad.v:9:9: message
_HEADER = re.compile(
    r"^%(?P<kind>Error|Warning)(?:-(?P<code>[A-Z0-9_]+))?: "
    r"(?:(?P<file>[^:\s][^:]*):(?P<line>\d+):(?:(?P<column>\d+):)? )?(?P<message>.*)$"
)
_SUMMARY = re.compile(r"^Exiting due to \d+ (?:error|warning)\(s\)")


def parse_text(text: str) -> list[Diagnostic]:
    """Parse Verilator's console output.

    Only header lines start with a percent sign; the source excerpt and the
    advice lines that follow are indented and are skipped. The closing
    "Exiting due to" line restates the count and is not a diagnostic.
    """
    diagnostics: list[Diagnostic] = []
    for raw in text.splitlines():
        match = _HEADER.match(raw)
        if match is None:
            continue
        message = match["message"].strip()
        if _SUMMARY.match(message):
            continue
        severity: Severity = "error" if match["kind"] == "Error" else "warning"
        file = match["file"]
        diagnostics.append(
            Diagnostic(
                severity=severity,
                message=message,
                file=PurePosixPath(file).name if file else None,
                line=int(match["line"]) if match["line"] else None,
                column=int(match["column"]) if match["column"] else None,
                code=match["code"],
            )
        )
    return diagnostics


_SARIF_HEADER = re.compile(r"%(?:Error|Warning)(?:-(?P<code>[A-Z0-9_]+))?:")


@strict_document
def parse_sarif(document: dict[str, Any]) -> list[Diagnostic]:
    """Parse a SARIF 2.1.0 document written by `--diagnostics-sarif-output`."""
    diagnostics: list[Diagnostic] = []
    for run in document.get("runs", []):
        for result in run.get("results", []):
            message = result.get("message", {})
            text = str(message.get("text", "")).split("\n", 1)[0].strip()
            if not text or _SUMMARY.match(text):
                continue
            level = result.get("level", "warning")
            severity: Severity = "error" if level == "error" else "warning"
            file: str | None = None
            line: int | None = None
            column: int | None = None
            locations = result.get("locations") or []
            if locations:
                physical = locations[0].get("physicalLocation", {})
                uri = physical.get("artifactLocation", {}).get("uri")
                if isinstance(uri, str):
                    file = PurePosixPath(unquote(urlparse(uri).path)).name or None
                region = physical.get("region", {})
                line = region.get("startLine") if isinstance(region.get("startLine"), int) else None
                column = (
                    region.get("startColumn")
                    if isinstance(region.get("startColumn"), int)
                    else None
                )
            code = result.get("ruleId") if isinstance(result.get("ruleId"), str) else None
            if code is None:
                header = _SARIF_HEADER.search(str(message.get("markdown", "")))
                code = header["code"] if header else None
            diagnostics.append(
                Diagnostic(
                    severity=severity, message=text, file=file, line=line, column=column, code=code
                )
            )
    return diagnostics
