"""The streaming VCD reader behind `summarize_waveform`."""

from __future__ import annotations

import io
import itertools

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fpga_mcp.parsers import vcd
from tests.conftest import DATA

SMALL = """\
$date today $end
$version hand written $end
$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var reg 8 " count [7:0] $end
$var wire 1 # en $end
$scope module dut $end
$var wire 8 " count [7:0] $end
$var wire 4 $ state [3:0] $end
$var real 1 % volts $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
b0 "
0#
bx $
r0.5 %
$end
#5
1!
#10
0!
1#
b1 "
b1010 $
#15
1!
b10 "
#20
0!
b11 "
r1.25 %
#25
1!
b11 "
#30
0#
bz $
"""


def summarize(signals: list[str], start: int, end: int, **options: int) -> vcd.Summary:
    return vcd.summarize(io.StringIO(SMALL), signals, start=start, end=end, **options)


def test_header_lists_every_variable_with_its_scope() -> None:
    header = vcd.read_header(vcd._tokens(io.StringIO(SMALL)))
    assert header.timescale == "1ns"
    assert [v.name for v in header.variables] == [
        "tb.clk",
        "tb.count",
        "tb.en",
        "tb.dut.count",
        "tb.dut.state",
        "tb.dut.volts",
    ]
    count = header.variables[1]
    assert (count.width, count.msb, count.lsb, count.code) == (8, 7, 0, '"')


def test_window_reports_initial_value_and_transitions() -> None:
    summary = summarize(["tb.count"], start=12, end=22)
    (trace,) = summary.traces
    assert trace.initial_value == "00000001"
    assert trace.transitions == [(15, "00000010"), (20, "00000011")]
    assert summary.end_time == 30
    assert summary.timescale == "1ns"


def test_a_value_written_again_unchanged_is_not_a_transition() -> None:
    (trace,) = summarize(["tb.count"], start=0, end=30).traces
    assert [time for time, _ in trace.transitions] == [10, 15, 20]


def test_window_boundaries_are_inclusive() -> None:
    (trace,) = summarize(["tb.en"], start=10, end=30).traces
    # The change at the opening instant is the value the window starts with.
    assert trace.initial_value == "0"
    assert trace.transitions == [(10, "1"), (30, "0")]


def test_a_signal_never_driven_before_the_window_has_no_initial_value() -> None:
    text = SMALL.replace("0#\nbx $", "bx $", 1)
    summary = vcd.summarize(io.StringIO(text), ["tb.en"], start=0, end=5)
    assert summary.traces[0].initial_value is None
    assert summary.traces[0].transitions == []


def test_names_resolve_by_unambiguous_suffix() -> None:
    summary = summarize(["en", "dut.state", "state", "clk"], start=0, end=30)
    assert [t.name for t in summary.traces] == ["en", "dut.state", "state", "clk"]
    assert summary.unknown == []


def test_one_net_dumped_in_two_scopes_is_not_ambiguous() -> None:
    """`tb.count` and `tb.dut.count` share an identifier code, so `count` is one signal."""
    summary = summarize(["count"], start=0, end=30)
    assert summary.unknown == []
    assert summary.traces[0].width == 8


def test_unknown_and_ambiguous_names_are_reported_with_the_alternatives() -> None:
    text = SMALL.replace(
        '$var wire 8 " count [7:0] $end\n$var wire 4', "$var wire 8 & count [7:0] $end\n$var wire 4"
    )
    summary = vcd.summarize(io.StringIO(text), ["count", "nosuch", "tb.count"], start=0, end=30)
    assert summary.unknown == ["count", "nosuch"]
    assert [t.name for t in summary.traces] == ["tb.count"]
    assert "tb.dut.count" in summary.available


def test_available_names_are_listed_only_when_something_was_unknown() -> None:
    assert summarize(["en"], start=0, end=1).available == []


def test_bit_and_range_selects() -> None:
    summary = summarize(["tb.count[0]", "tb.count[1:0]", "tb.dut.state[3:2]"], start=0, end=30)
    bit, pair, state = summary.traces
    assert (bit.width, pair.width, state.width) == (1, 2, 2)
    assert bit.transitions == [(10, "1"), (15, "0"), (20, "1")]
    assert pair.transitions == [(10, "01"), (15, "10"), (20, "11")]
    assert state.initial_value == "xx"
    assert state.transitions == [(10, "10"), (30, "zz")]


def test_out_of_range_selects_are_unknown() -> None:
    summary = summarize(["tb.count[8]", "tb.clk[0]", "tb.count[3:9]"], start=0, end=30)
    assert summary.unknown == ["tb.count[8]", "tb.clk[0]", "tb.count[3:9]"]


def test_vectors_are_extended_to_their_declared_width() -> None:
    (trace,) = summarize(["tb.dut.state"], start=0, end=30).traces
    assert trace.initial_value == "xxxx"
    assert trace.transitions == [(10, "1010"), (30, "zzzz")]


def test_real_values_are_kept_as_written() -> None:
    (trace,) = summarize(["tb.dut.volts"], start=1, end=30).traces
    assert trace.initial_value == "0.5"
    assert trace.transitions == [(20, "1.25")]


def test_transition_cap_marks_the_trace_truncated() -> None:
    (trace,) = summarize(["tb.clk"], start=0, end=30, max_transitions=3).traces
    assert len(trace.transitions) == 3
    assert trace.truncated


def test_the_end_time_is_found_past_the_window() -> None:
    assert summarize(["tb.clk"], start=0, end=5).end_time == 30


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "missing \\$enddefinitions"),
        ("$scope module tb $end\n$var wire 1 ! clk $end\n", "enddefinitions"),
        (SMALL.replace("#15", "#abc"), "malformed timestamp"),
        (SMALL.replace("b1010 $", "q1010 $"), "unexpected word"),
        (SMALL.replace("$var wire 1 ! clk $end", "$var wire one ! clk $end"), "malformed \\$var"),
        (SMALL.replace("$scope module tb $end", "$scope $end"), "malformed \\$scope"),
    ],
)
def test_malformed_files_raise_one_error_type(text: str, message: str) -> None:
    with pytest.raises(vcd.VcdError, match=message):
        vcd.summarize(io.StringIO(text), ["tb.clk"], start=0, end=100)


def test_start_after_end_is_rejected() -> None:
    with pytest.raises(ValueError, match="start"):
        summarize(["tb.clk"], start=5, end=1)


def test_a_real_icarus_dump() -> None:
    with (DATA / "counter_tb.vcd").open(encoding="utf-8") as stream:
        summary = vcd.summarize(
            stream, ["counter_tb.count", "counter_tb.en"], start=40000, end=70000
        )
    count, enable = summary.traces
    assert summary.timescale == "1ps"
    assert summary.end_time == 2616000
    assert count.width == 8
    assert enable.transitions == [(66000, "0")]
    # The counter increments on each rising edge while enabled: one step per 10 ns.
    values = [int(value, 2) for _, value in count.transitions]
    assert values == sorted(values)
    assert all(b - a == 1 for a, b in itertools.pairwise(values))


def test_memory_use_does_not_grow_with_the_dump() -> None:
    """A long dump is read as a stream: the result holds only the window."""

    def lines() -> io.StringIO:
        body = "".join(f"#{t}\n{t % 2}!\n" for t in range(1, 50_000))
        header = "$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! clk $end\n"
        return io.StringIO(header + "$upscope $end\n$enddefinitions $end\n#0\n0!\n" + body)

    summary = vcd.summarize(lines(), ["tb.clk"], start=100, end=110, max_transitions=50)
    assert len(summary.traces[0].transitions) == 11
    assert summary.end_time == 49_999


@st.composite
def dumps(draw: st.DrawFn) -> tuple[str, list[tuple[int, int]]]:
    """A VCD for one 8-bit signal plus the (time, value) changes it encodes."""
    count = draw(st.integers(min_value=0, max_value=30))
    steps = draw(st.lists(st.integers(min_value=1, max_value=50), min_size=count, max_size=count))
    values = draw(st.lists(st.integers(min_value=0, max_value=255), min_size=count, max_size=count))
    time = 0
    changes: list[tuple[int, int]] = []
    body = ["#0", "b0 !"]
    for step, value in zip(steps, values, strict=True):
        time += step
        changes.append((time, value))
        body += [f"#{time}", f"b{value:b} !"]
    header = "$timescale 1ns $end\n$scope module tb $end\n$var reg 8 ! v [7:0] $end\n"
    return header + "$upscope $end\n$enddefinitions $end\n" + "\n".join(body) + "\n", changes


@settings(max_examples=60, deadline=None)
@given(dumps(), st.integers(min_value=0, max_value=1600), st.integers(min_value=0, max_value=400))
def test_summary_matches_a_reference_model(
    dump: tuple[str, list[tuple[int, int]]], start: int, span: int
) -> None:
    """Whatever the window, the summary is what replaying the changes by hand gives."""
    text, changes = dump
    end = start + span
    summary = vcd.summarize(io.StringIO(text), ["tb.v"], start=start, end=end, max_transitions=1000)
    (trace,) = summary.traces

    current = 0
    expected_initial = 0
    expected: list[tuple[int, int]] = []
    for time, value in changes:
        if value == current:
            continue
        current = value
        if time < start:
            expected_initial = value
        elif time <= end:
            expected.append((time, value))
    if start == 0:
        # The value set at time zero is the opening value of a window starting there.
        expected_initial = 0
    assert trace.initial_value is not None
    assert int(trace.initial_value, 2) == expected_initial
    assert [(time, int(value, 2)) for time, value in trace.transitions] == expected
    assert summary.end_time == (changes[-1][0] if changes else 0)
    assert all(start <= time <= end for time, _ in trace.transitions)
