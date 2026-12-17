"""nextpnr: timing and utilisation from the `--report` JSON, diagnostics from the log."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from fpga_mcp.models import ClockTiming, CriticalPath, Diagnostic, Severity, Utilisation
from fpga_mcp.parsers import strict_document


@dataclass
class Report:
    clocks: list[ClockTiming] = field(default_factory=list)
    utilisation: list[Utilisation] = field(default_factory=list)
    critical_paths: list[CriticalPath] = field(default_factory=list)
    failing_paths: int = 0

    @property
    def timing_met(self) -> bool | None:
        constrained = [clock.met for clock in self.clocks if clock.met is not None]
        if not constrained:
            return None
        return all(constrained) and self.failing_paths == 0

    @property
    def max_frequency_mhz(self) -> float | None:
        return min((clock.fmax_mhz for clock in self.clocks), default=None)


def _endpoint(node: dict[str, Any]) -> str:
    return f"{node.get('cell', '?')}.{node.get('port', '?')}"


def _clock_of(domain: str) -> str:
    """'posedge clk$SB_IO_IN_$glb_clk' -> 'clk$SB_IO_IN_$glb_clk'."""
    return domain.split(" ", 1)[1] if domain.startswith(("posedge ", "negedge ")) else domain


@strict_document
def parse_report(document: dict[str, Any], *, max_paths: int = 5) -> Report:
    report = Report()
    constraints: dict[str, float] = {}
    for name, entry in sorted(document.get("fmax", {}).items()):
        achieved = float(entry["achieved"])
        constraint_raw = entry.get("constraint")
        constraint = float(constraint_raw) if constraint_raw else None
        met: bool | None = None
        slack: float | None = None
        if constraint is not None and achieved > 0:
            met = achieved >= constraint
            slack = round(1000.0 / constraint - 1000.0 / achieved, 3)
            constraints[name] = constraint
        report.clocks.append(
            ClockTiming(
                clock=name,
                fmax_mhz=round(achieved, 2),
                constraint_mhz=constraint,
                met=met,
                slack_ns=slack,
            )
        )
    for resource, entry in sorted(document.get("utilization", {}).items()):
        used, available = int(entry["used"]), int(entry["available"])
        percent = round(100.0 * used / available, 2) if available else 0.0
        report.utilisation.append(
            Utilisation(resource=resource, used=used, available=available, percent=percent)
        )
    paths: list[CriticalPath] = []
    for entry in document.get("critical_paths", []):
        segments = entry.get("path") or []
        if not segments:
            continue
        logic = sum(float(s.get("delay", 0.0)) for s in segments if s.get("type") != "routing")
        routing = sum(float(s.get("delay", 0.0)) for s in segments if s.get("type") == "routing")
        source: str | None = None
        for segment in segments:
            sources = segment.get("sources") or []
            if sources:
                source = str(sources[0])
                break
        path = CriticalPath(
            from_clock=str(entry.get("from", "")),
            to_clock=str(entry.get("to", "")),
            start=_endpoint(segments[0].get("from", {})),
            end=_endpoint(segments[-1].get("to", {})),
            delay_ns=round(logic + routing, 3),
            logic_ns=round(logic, 3),
            routing_ns=round(routing, 3),
            hops=len(segments),
            source=source,
        )
        paths.append(path)
        # Only a register-to-register path in one clock domain is bounded by
        # that clock's period; cross-domain and asynchronous paths are not.
        clock = _clock_of(path.from_clock)
        same_domain = path.from_clock == path.to_clock and clock in constraints
        if same_domain and path.delay_ns > 1000.0 / constraints[clock]:
            report.failing_paths += 1
    paths.sort(key=lambda p: p.delay_ns, reverse=True)
    report.critical_paths = paths[:max_paths]
    return report


# Info: Max frequency for clock 'clk$SB_IO_IN_$glb_clk': 365.36 MHz (PASS at 100.00 MHz)
_FMAX = re.compile(
    r"^(?:Info|ERROR|Warning): Max frequency for clock\s+'(?P<clock>[^']+)': "
    r"(?P<fmax>[0-9.]+) MHz(?: \((?P<verdict>PASS|FAIL) at (?P<constraint>[0-9.]+) MHz\))?"
)
# Info: 	         ICESTORM_LC:      15/   1280     1%
_UTILISATION = re.compile(
    r"^Info:\s+(?P<resource>[A-Za-z0-9_]+):\s+(?P<used>\d+)/\s*(?P<available>\d+)\s+\d+%"
)
_DIAGNOSTIC = re.compile(r"^(?P<kind>ERROR|Warning): (?P<message>.+)$")


def parse_log(text: str) -> tuple[Report, list[Diagnostic]]:
    """Parse a nextpnr log when no JSON report is available.

    nextpnr prints the maximum frequency after placement and again after
    routing; the last value per clock is the routed one and is kept.
    """
    clocks: dict[str, ClockTiming] = {}
    utilisation: dict[str, Utilisation] = {}
    diagnostics: list[Diagnostic] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        fmax = _FMAX.match(line)
        if fmax is not None:
            achieved = float(fmax["fmax"])
            constraint = float(fmax["constraint"]) if fmax["constraint"] else None
            clocks[fmax["clock"]] = ClockTiming(
                clock=fmax["clock"],
                fmax_mhz=achieved,
                constraint_mhz=constraint,
                met=(fmax["verdict"] == "PASS") if fmax["verdict"] else None,
                slack_ns=round(1000.0 / constraint - 1000.0 / achieved, 3)
                if constraint and achieved > 0
                else None,
            )
            continue
        used = _UTILISATION.match(line)
        if used is not None:
            count, available = int(used["used"]), int(used["available"])
            utilisation[used["resource"]] = Utilisation(
                resource=used["resource"],
                used=count,
                available=available,
                percent=round(100.0 * count / available, 2) if available else 0.0,
            )
            continue
        diagnostic = _DIAGNOSTIC.match(line)
        if diagnostic is not None:
            severity: Severity = "error" if diagnostic["kind"] == "ERROR" else "warning"
            diagnostics.append(Diagnostic(severity=severity, message=diagnostic["message"]))
    report = Report(
        clocks=[clocks[name] for name in sorted(clocks)],
        utilisation=[utilisation[name] for name in sorted(utilisation)],
    )
    return report, diagnostics


# nextpnr phases, in order, used to turn the log stream into progress.
PHASES: tuple[tuple[str, str], ...] = (
    ("Info: Packing constants", "packing"),
    ("Info: Device utilisation", "packed"),
    ("Info: Running main analytical placer", "placing"),
    ("Info: Running simulated annealing placer", "refining placement"),
    ("Info: Routing..", "routing"),
    ("Info: Routing complete", "routed"),
    ("Info: Critical path report", "timing analysis"),
    ("Info: Program finished normally", "finished"),
)


def phase_of(line: str) -> tuple[int, str] | None:
    """Return (1-based phase index, phase name) if the line starts a phase."""
    for index, (marker, name) in enumerate(PHASES, start=1):
        if line.startswith(marker):
            return index, name
    return None
