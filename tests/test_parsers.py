"""Log parsers, exercised on logs captured from real tool runs (tests/data/logs).

The versions that wrote them: Verilator 5.054, Icarus Verilog 13.0, Yosys 0.72,
nextpnr-ice40 0.11 and SymbiYosys 0.72. Paths were shortened; nothing else
was edited.
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fpga_mcp.models import Diagnostic
from fpga_mcp.parsers import (
    MalformedDocumentError,
    count_severity,
    iverilog,
    nextpnr,
    sby,
    take,
    verilator,
    yosys,
)
from tests.conftest import LOGS


def text(name: str) -> str:
    return (LOGS / name).read_text(encoding="utf-8")


def document(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(text(name))
    return loaded


class TestVerilator:
    def test_clean_run_has_no_diagnostics(self) -> None:
        assert verilator.parse_text(text("verilator_clean.log")) == []

    def test_warnings_carry_rule_file_line_and_column(self) -> None:
        found = verilator.parse_text(text("verilator_warnings.log"))
        assert [(d.severity, d.code, d.file, d.line, d.column) for d in found] == [
            ("warning", "WIDTHTRUNC", "w.v", 3, 32),
            ("warning", "WIDTHTRUNC", "w.v", 4, 32),
        ]
        assert found[0].message.startswith("Operator VAR 'LAST' expects 4 bits")

    def test_errors(self) -> None:
        (found,) = verilator.parse_text(text("verilator_error.log"))
        assert found == Diagnostic(
            severity="error",
            message="Can't find definition of variable: 'z'",
            file="bad.v",
            line=9,
            column=9,
        )
        (syntax,) = verilator.parse_text(text("verilator_syntax.log"))
        assert (syntax.severity, syntax.file, syntax.line) == ("error", "bad2.v", 2)
        assert "syntax error" in syntax.message

    @pytest.mark.parametrize("stem", ["verilator_warnings", "verilator_error"])
    def test_sarif_and_text_output_agree(self, stem: str) -> None:
        """Two independent outputs of one run must give the same diagnostics."""
        from_text = verilator.parse_text(text(f"{stem}.log"))
        from_sarif = verilator.parse_sarif(document(f"{stem}.sarif"))
        assert from_sarif == from_text

    def test_sarif_without_results_or_with_junk(self) -> None:
        assert verilator.parse_sarif({}) == []
        assert verilator.parse_sarif({"runs": [{"results": [{"message": {}}]}]}) == []
        with pytest.raises(MalformedDocumentError):
            verilator.parse_sarif({"runs": "nonsense"})

    def test_summary_lines_are_not_diagnostics(self) -> None:
        assert "%Error: Exiting due to" in text("verilator_error.log")
        assert verilator.parse_text("%Error: Exiting due to 1 error(s)\n") == []


class TestIcarus:
    def test_elaboration_and_syntax_errors(self) -> None:
        (elab,) = iverilog.parse_compile(text("iverilog_elab_error.log"))
        assert (elab.severity, elab.file, elab.line) == ("error", "bad.v", 9)
        assert "Could not find variable" in elab.message
        (syntax,) = iverilog.parse_compile(text("iverilog_syntax_error.log"))
        assert (syntax.file, syntax.line, syntax.message) == ("bad2.v", 2, "syntax error")

    def test_passing_run(self) -> None:
        run = iverilog.parse_run(text("vvp_pass.log"))
        assert run.finished
        assert (run.finish_time, run.time_unit) == (2616000, "1ps")
        assert run.failure_count == 0
        assert run.failures == []
        assert not run.fatal
        assert run.tail[-2] == "PASS: counter_tb"

    def test_failing_run_reports_lines_count_and_first_time(self) -> None:
        run = iverilog.parse_run(text("vvp_fail.log"))
        assert run.finished
        assert run.failure_count == 5
        assert run.failures[0] == "FAIL: counts when enabled: count=10 expected=5 at t=66000"
        assert run.first_failure_time == 66000

    def test_fatal_run_did_not_finish(self) -> None:
        run = iverilog.parse_run(text("vvp_fatal.log"))
        assert not run.finished
        assert run.fatal
        assert run.first_failure_time == 10000
        assert [(d.code, d.file, d.line, d.message) for d in run.diagnostics] == [
            ("$error", "fatal_tb.v", 6, "a was 3"),
            ("$fatal", "fatal_tb.v", 7, "giving up"),
        ]

    def test_failure_list_is_capped_but_the_count_is_not(self) -> None:
        log = "".join(f"FAIL: case {i} at t={i * 10}\n" for i in range(100))
        run = iverilog.parse_run(log, max_failures=5)
        assert len(run.failures) == 5
        assert run.failure_count == 100
        assert run.first_failure_time == 0

    def test_a_word_containing_fail_is_not_a_failure(self) -> None:
        run = iverilog.parse_run("failsafe engaged\nNo failures\nPASS: tb\n")
        assert run.failure_count == 0


class TestYosys:
    def test_ice40_counter_statistics(self) -> None:
        stats = yosys.parse_stat(document("yosys_counter_stat.json"), "ice40")
        assert (stats.luts, stats.flip_flops, stats.carries, stats.brams) == (12, 8, 6, 0)
        assert stats.cell_breakdown == {"SB_CARRY": 6, "SB_DFFESR": 8, "SB_LUT4": 12}
        assert stats.cells == 26

    def test_ice40_fifo_infers_a_block_ram(self) -> None:
        stats = yosys.parse_stat(document("yosys_fifo_stat.json"), "ice40")
        assert (stats.luts, stats.flip_flops, stats.brams) == (27, 10, 1)
        assert stats.cell_breakdown["SB_RAM40_4K"] == 1

    def test_ecp5_fifo_uses_distributed_ram(self) -> None:
        stats = yosys.parse_stat(document("yosys_fifo_ecp5_stat.json"), "ecp5")
        assert (stats.luts, stats.flip_flops, stats.carries) == (11, 18, 9)
        assert (stats.brams, stats.distributed_rams) == (0, 2)

    def test_classification_by_family(self) -> None:
        ice = yosys.classify({"SB_LUT4": 3, "SB_DFF": 1, "SB_DFFE": 2, "SB_MAC16": 1}, "ice40")
        assert (ice.luts, ice.flip_flops, ice.dsps) == (3, 3, 1)
        ecp = yosys.classify({"LUT4": 4, "TRELLIS_FF": 2, "DP16KD": 1, "MULT18X18D": 2}, "ecp5")
        assert (ecp.luts, ecp.flip_flops, ecp.brams, ecp.dsps) == (4, 2, 1, 2)

    def test_empty_or_malformed_statistics(self) -> None:
        for malformed in ({}, {"design": "x"}, {"design": {"num_cells_by_type": {"a": "b"}}}):
            with pytest.raises(MalformedDocumentError):
                yosys.parse_stat(malformed, "ice40")

    def test_a_clean_log_has_no_diagnostics(self) -> None:
        assert yosys.parse_log(text("yosys_counter.log")) == []

    def test_warnings_with_and_without_a_leading_location(self) -> None:
        found = yosys.parse_log(text("yosys_error.log"))
        assert [(d.severity, d.file, d.line) for d in found] == [
            ("warning", "bad.v", 9),
            ("warning", "bad.v", 9),
        ]

    def test_syntax_error(self) -> None:
        found = yosys.parse_log(text("yosys_syntax_error.log"))
        errors = [d for d in found if d.severity == "error"]
        assert [(d.file, d.line) for d in errors] == [("bad2.v", 2)]
        assert errors[0].message.startswith("syntax error")

    def test_repeated_warnings_are_reported_once(self) -> None:
        log = "Warning: something odd\nWarning: something odd\nWarning: something else\n"
        assert [d.message for d in yosys.parse_log(log)] == ["something odd", "something else"]


class TestNextpnr:
    def test_report_with_timing_met(self) -> None:
        report = nextpnr.parse_report(document("nextpnr_counter_report.json"))
        assert report.timing_met is True
        assert report.max_frequency_mhz == 365.36
        (clock,) = report.clocks
        assert (clock.fmax_mhz, clock.constraint_mhz, clock.met) == (365.36, 100.0, True)
        assert clock.slack_ns == pytest.approx(7.263)
        cells = {row.resource: row for row in report.utilisation}
        assert (cells["ICESTORM_LC"].used, cells["ICESTORM_LC"].available) == (15, 1280)
        assert cells["ICESTORM_LC"].percent == 1.17
        assert report.failing_paths == 0

    def test_report_with_timing_missed(self) -> None:
        report = nextpnr.parse_report(document("nextpnr_counter_fail_report.json"))
        assert report.timing_met is False
        (clock,) = report.clocks
        assert clock.constraint_mhz == 900.0
        assert clock.met is False
        assert clock.slack_ns is not None
        assert clock.slack_ns < 0
        assert report.failing_paths == 1

    def test_critical_paths_are_longest_first_and_capped(self) -> None:
        report = nextpnr.parse_report(document("nextpnr_counter_report.json"), max_paths=2)
        assert len(report.critical_paths) == 2
        first, second = report.critical_paths
        assert first.delay_ns >= second.delay_ns
        assert first.delay_ns == pytest.approx(first.logic_ns + first.routing_ns, abs=0.002)
        assert first.source == "counter.v:10.29-10.34"
        assert first.hops > 0

    @pytest.mark.parametrize("stem", ["nextpnr_counter", "nextpnr_counter_fail"])
    def test_log_parser_agrees_with_the_json_report(self, stem: str) -> None:
        """The log is the fallback when a report is missing; it must tell the same story."""
        from_log, diagnostics = nextpnr.parse_log(text(f"{stem}.log"))
        from_report = nextpnr.parse_report(document(f"{stem}_report.json"))
        assert diagnostics == []
        assert from_log.timing_met == from_report.timing_met
        assert from_log.max_frequency_mhz == from_report.max_frequency_mhz
        assert from_log.clocks == from_report.clocks
        assert from_log.utilisation == from_report.utilisation

    def test_errors_and_warnings_in_a_log(self) -> None:
        log = (
            "Info: Packing constants..\n"
            "Warning: unconstrained IO 'led'\n"
            "ERROR: Unable to place cell 'x', no BELs remaining\n"
        )
        report, diagnostics = nextpnr.parse_log(log)
        assert [(d.severity, d.message) for d in diagnostics] == [
            ("warning", "unconstrained IO 'led'"),
            ("error", "Unable to place cell 'x', no BELs remaining"),
        ]
        assert report.timing_met is None

    def test_phases_are_recognised_in_order(self) -> None:
        indices = [
            phase[0]
            for line in text("nextpnr_counter.log").splitlines()
            if (phase := nextpnr.phase_of(line)) is not None
        ]
        assert indices[0] == 1
        assert indices[-1] == len(nextpnr.PHASES)
        assert sorted(set(indices)) == list(range(1, len(nextpnr.PHASES) + 1))

    def test_an_empty_report(self) -> None:
        report = nextpnr.parse_report({})
        assert report.timing_met is None
        assert report.max_frequency_mhz is None


class TestSymbiYosys:
    def test_pass(self) -> None:
        summary = sby.parse_log(text("sby_pass.log"))
        assert summary.status == "pass"
        assert summary.engine == "smtbmc yices"
        assert summary.trace is None

    def test_fail_names_the_assertion_step_and_trace(self) -> None:
        summary = sby.parse_log(text("sby_fail.log"))
        assert summary.status == "fail"
        assert summary.failed_assertion == "cnt_fail._witness_.check_cnt_fail_sv_10_assert_4"
        assert summary.failed_at == "cnt_fail.sv:10.33-10.55"
        assert summary.failed_step == 11
        assert summary.trace is not None
        assert summary.trace.endswith("engine_0/trace.vcd")

    def test_error_and_unknown(self) -> None:
        errored = sby.parse_log("SBY 1:00:00 [w] ERROR: sby file syntax error: x\n")
        assert errored.status == "error"
        assert errored.diagnostics[0].message == "sby file syntax error: x"
        assert sby.parse_log("SBY 1:00:00 [w] DONE (UNKNOWN, rc=4)\n").status == "unknown"
        assert sby.parse_log("").status == "error"


def test_take_and_count() -> None:
    diagnostics = [
        Diagnostic(severity="warning", message="w1"),
        Diagnostic(severity="error", message="e1"),
        Diagnostic(severity="warning", message="w2"),
    ]
    shown, truncated = take(diagnostics, 2)
    # Errors come first: they are what the caller must fix.
    assert [d.message for d in shown] == ["e1", "w1"]
    assert truncated
    assert take(diagnostics, 3) == ([diagnostics[1], diagnostics[0], diagnostics[2]], False)
    assert count_severity(diagnostics, "warning") == 2


@given(st.text(max_size=400))
def test_no_parser_raises_on_arbitrary_text(log: str) -> None:
    """A parser that throws on an odd log turns a tool result into a server error."""
    verilator.parse_text(log)
    iverilog.parse_compile(log)
    iverilog.parse_run(log)
    yosys.parse_log(log)
    nextpnr.parse_log(log)
    sby.parse_log(log)


@given(
    st.recursive(
        st.none()
        | st.booleans()
        | st.integers()
        | st.floats(allow_nan=False)
        | st.text(max_size=8),
        lambda children: (
            st.lists(children, max_size=3)
            | st.dictionaries(
                st.sampled_from(
                    [
                        "runs",
                        "results",
                        "design",
                        "modules",
                        "fmax",
                        "utilization",
                        "critical_paths",
                        "num_cells_by_type",
                        "achieved",
                        "constraint",
                        "from",
                        "to",
                        "path",
                        "x",
                    ]
                ),
                children,
                max_size=4,
            )
        ),
        max_leaves=12,
    )
)
def test_no_json_parser_raises_on_arbitrary_documents(value: object) -> None:
    """They read files a job can overwrite: the only failure allowed is the declared one."""
    payload = value if isinstance(value, dict) else {"x": value}
    for parser in (
        verilator.parse_sarif,
        lambda document: yosys.parse_stat(document, "ice40"),
        nextpnr.parse_report,
    ):
        with contextlib.suppress(MalformedDocumentError):
            parser(payload)
