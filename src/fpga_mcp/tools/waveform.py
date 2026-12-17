"""`summarize_waveform`: a window of selected signals from a VCD."""

from __future__ import annotations

from fpga_mcp.models import SignalSummary, Transition, WaveformSummary
from fpga_mcp.parsers import vcd
from fpga_mcp.tools.common import ToolContext, failure, invalid, result
from fpga_mcp.validation import ValidationError, check_int, check_signals

TOOL = "summarize_waveform"
_MAX_TIME = 2**62


def summarize_waveform(
    ctx: ToolContext,
    workspace: str,
    vcd_file: str,
    signals: list[str],
    around: int,
    before: int = 100,
    after: int = 100,
    max_transitions: int = 50,
) -> WaveformSummary:
    try:
        path = ctx.store.resolve(
            workspace, vcd_file, must_exist=True, extensions=frozenset({".vcd"})
        )
        names = check_signals(signals)
        check_int(around, "around", 0, _MAX_TIME)
        check_int(before, "before", 0, _MAX_TIME)
        check_int(after, "after", 0, _MAX_TIME)
        check_int(max_transitions, "max_transitions", 1, 1000)
    except ValidationError as exc:
        return invalid(WaveformSummary, TOOL, exc)

    start, end = max(around - before, 0), around + after
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            summary = vcd.summarize(
                stream, names, start=start, end=end, max_transitions=max_transitions
            )
    except vcd.VcdError as exc:
        return failure(WaveformSummary, TOOL, "invalid_vcd", str(exc), vcd=vcd_file)

    return result(
        WaveformSummary,
        TOOL,
        vcd=vcd_file,
        timescale=summary.timescale,
        end_time=summary.end_time,
        window_start=start,
        window_end=end,
        signals=[
            SignalSummary(
                name=trace.name,
                width=trace.width,
                initial_value=trace.initial_value,
                transitions=[Transition(time=t, value=v) for t, v in trace.transitions],
                truncated=trace.truncated,
            )
            for trace in summary.traces
        ],
        unknown_signals=summary.unknown,
        available_signals=summary.available,
        vcd_bytes=path.stat().st_size,
    )
