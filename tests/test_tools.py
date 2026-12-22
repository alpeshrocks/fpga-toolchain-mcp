"""Each tool against the reference designs, with the real open-source tools."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from fpga_mcp import tools
from fpga_mcp.config import Limits, Settings
from fpga_mcp.context import build_context
from fpga_mcp.tools.common import ToolContext
from fpga_mcp.tools.pnr import build_argv
from fpga_mcp.tools.prove import build_config
from fpga_mcp.tools.synthesize import build_script
from tests.conftest import design, needs

pytestmark = pytest.mark.toolchain

DESIGNS = ("counter", "uart_tx", "uart_rx", "sync_fifo")
BUGGY_COUNTER = design("counter.v").replace("else if (en)", "else")


def write(ctx: ToolContext, workspace: str, path: str, content: str) -> None:
    result = tools.write_source(ctx, workspace, path, content)
    assert result.ok, result.error


class TestWorkspaceTools:
    def test_create_write_list(self, ctx: ToolContext) -> None:
        created = tools.create_workspace(ctx, "demo")
        assert created.ok
        assert created.workspace is not None
        written = tools.write_source(ctx, created.workspace, "rtl/a.v", "module a; endmodule\n")
        assert written.ok
        assert written.bytes_written == 20
        assert written.uri == f"fpga://workspace/{created.workspace}/files/rtl/a.v"
        listing = tools.list_workspace(ctx, created.workspace)
        assert [(f.path, f.size_bytes) for f in listing.files] == [("rtl/a.v", 20)]

    @pytest.mark.parametrize("path", ["../a.v", "/etc/a.v", "a.sh", ".jobs/a.v", "-a.v"])
    def test_bad_paths_are_reported_as_results_not_exceptions(
        self, ctx: ToolContext, workspace: str, path: str
    ) -> None:
        result = tools.write_source(ctx, workspace, path, "x")
        assert not result.ok
        assert result.error is not None
        assert result.error.code in ("invalid_path", "invalid_extension")

    def test_unknown_workspace(self, ctx: ToolContext) -> None:
        result = tools.list_workspace(ctx, "ws_" + "0" * 32)
        assert result.error is not None
        assert result.error.code == "unknown_workspace"


class TestLint:
    @pytest.mark.parametrize("name", DESIGNS)
    def test_reference_designs_are_clean(self, ctx: ToolContext, loaded: str, name: str) -> None:
        result = tools.lint(ctx, loaded, [f"{name}.v"], top=name)
        assert result.ok
        assert result.clean, result.diagnostics
        assert (result.errors, result.warnings) == (0, 0)
        assert result.log_uri == f"fpga://workspace/{loaded}/logs/{result.job_id}"

    def test_warnings_have_rule_file_and_line(self, ctx: ToolContext, workspace: str) -> None:
        write(
            ctx,
            workspace,
            "narrow.v",
            "module narrow (input wire [7:0] a, output wire [3:0] y);\n    assign y = a;\nendmodule\n",
        )
        result = tools.lint(ctx, workspace, ["narrow.v"])
        assert result.ok
        assert not result.clean
        assert result.warnings >= 1
        first = result.diagnostics[0]
        assert (first.severity, first.code, first.file, first.line) == (
            "warning",
            "WIDTHTRUNC",
            "narrow.v",
            2,
        )

    def test_errors_and_the_diagnostic_limit(self, ctx: ToolContext, workspace: str) -> None:
        body = "".join(f"    assign y{i} = undefined{i};\n" for i in range(8))
        write(ctx, workspace, "many.v", f"module many;\n{body}endmodule\n")
        result = tools.lint(ctx, workspace, ["many.v"], max_diagnostics=3)
        assert result.ok
        assert not result.clean
        assert result.errors >= 8
        assert len(result.diagnostics) == 3
        assert result.truncated
        assert all(d.severity == "error" for d in result.diagnostics)

    def test_missing_file_and_bad_limit(self, ctx: ToolContext, workspace: str) -> None:
        missing = tools.lint(ctx, workspace, ["nothing.v"])
        assert missing.error is not None
        assert missing.error.code == "file_not_found"
        bad = tools.lint(ctx, workspace, ["nothing.v"], max_diagnostics=0)
        assert bad.error is not None
        assert bad.error.code == "invalid_argument"


class TestSimulate:
    @pytest.mark.parametrize("name", DESIGNS)
    def test_reference_testbenches_pass(self, ctx: ToolContext, loaded: str, name: str) -> None:
        result = tools.simulate(ctx, loaded, [f"{name}.v", f"{name}_tb.v"], top=f"{name}_tb")
        assert result.ok
        assert result.compiled
        assert result.passed, result.output_tail
        assert result.finished
        assert result.failure_count == 0
        assert result.vcd_files == [f"{name}_tb.vcd"]
        assert f"PASS: {name}_tb" in result.output_tail

    def test_a_bug_gives_the_failing_checks_and_the_first_failure_time(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        write(ctx, loaded, "counter.v", BUGGY_COUNTER)
        result = tools.simulate(ctx, loaded, ["counter.v", "counter_tb.v"], top="counter_tb")
        assert result.ok, "a failing testbench is a result, not a tool error"
        assert result.compiled
        assert not result.passed
        assert result.finished
        assert result.failures[0].startswith("FAIL: holds when disabled: count=8 expected=5")
        assert result.first_failure_time == 96000
        assert result.time_unit == "1ps"

    def test_compile_errors_are_diagnostics(self, ctx: ToolContext, workspace: str) -> None:
        write(ctx, workspace, "bad.v", "module bad;\n    assign x = ;\nendmodule\n")
        result = tools.simulate(ctx, workspace, ["bad.v"], top="bad")
        assert result.ok
        assert not result.compiled
        assert not result.passed
        assert result.diagnostics[0].file == "bad.v"
        assert result.diagnostics[0].line == 2

    def test_a_testbench_without_finish_is_not_a_pass(
        self, ctx: ToolContext, workspace: str
    ) -> None:
        write(
            ctx, workspace, "quiet.v", 'module quiet;\n    initial $display("hello");\nendmodule\n'
        )
        result = tools.simulate(ctx, workspace, ["quiet.v"], top="quiet")
        assert not result.passed
        assert not result.finished

    def test_plusargs_reach_the_simulation(self, ctx: ToolContext, workspace: str) -> None:
        source = (
            "module args;\n    integer seed;\n    initial begin\n"
            '        if (!$value$plusargs("SEED=%d", seed)) seed = 0;\n'
            '        if (seed == 7) $display("PASS: seed"); else $display("FAIL: seed=%0d", seed);\n'
            "        $finish;\n    end\nendmodule\n"
        )
        write(ctx, workspace, "args.v", source)
        assert tools.simulate(ctx, workspace, ["args.v"], top="args", plusargs=["SEED=7"]).passed
        assert not tools.simulate(ctx, workspace, ["args.v"], top="args").passed


class TestSynthesize:
    def test_counter_on_ice40(self, ctx: ToolContext, loaded: str) -> None:
        result = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert result.ok
        assert result.target == "ice40"
        # An 8-bit counter needs eight flip-flops whatever the tool version.
        assert result.flip_flops == 8
        assert result.luts is not None
        assert 8 <= result.luts <= 24
        assert result.brams == 0
        assert result.netlist == "build/counter.ice40.json"
        assert result.cell_breakdown["SB_DFFESR"] == 8
        netlist = ctx.store.resolve(loaded, result.netlist, must_exist=True)
        assert "counter" in json.loads(netlist.read_text())["modules"]

    def test_fifo_infers_block_ram_on_ice40(self, ctx: ToolContext, loaded: str) -> None:
        result = tools.synthesize(ctx, loaded, ["sync_fifo.v"], top="sync_fifo")
        assert result.ok
        assert result.brams == 1

    @pytest.mark.parametrize("name", DESIGNS)
    def test_every_design_synthesises_for_ecp5(
        self, ctx: ToolContext, loaded: str, name: str
    ) -> None:
        result = tools.synthesize(ctx, loaded, [f"{name}.v"], top=name, target="ecp5")
        assert result.ok, result.error
        assert result.target == "ecp5"
        assert result.flip_flops is not None
        assert result.flip_flops > 0
        assert result.netlist == f"build/{name}.ecp5.json"
        assert any(cell.startswith("TRELLIS_") for cell in result.cell_breakdown)

    def test_errors_are_reported_with_location(self, ctx: ToolContext, workspace: str) -> None:
        write(
            ctx,
            workspace,
            "bad.v",
            "module bad (input wire clk, output reg q)\nalways @(posedge clk) q <= ~q;\nendmodule\n",
        )
        result = tools.synthesize(ctx, workspace, ["bad.v"], top="bad")
        assert not result.ok
        assert result.error is not None
        assert result.error.code == "synthesis_failed"
        assert (result.diagnostics[0].file, result.diagnostics[0].line) == ("bad.v", 2)

    def test_missing_top_module(self, ctx: ToolContext, loaded: str) -> None:
        result = tools.synthesize(ctx, loaded, ["counter.v"], top="nosuch")
        assert not result.ok
        assert result.error is not None
        assert "nosuch" in result.error.message

    def test_unknown_target(self, ctx: ToolContext, loaded: str) -> None:
        result = tools.synthesize(ctx, loaded, ["counter.v"], top="counter", target="xc7")
        assert result.error is not None
        assert result.error.code == "invalid_target"
        assert result.job_id is None

    def test_script_reads_files_with_fixed_commands_only(self) -> None:
        script = build_script(
            ["a.v", "b.sv"], "top", "ice40", "build/top.json", ".jobs/j/stat.json"
        )
        assert script.splitlines()[0] == "read_verilog -sv a.v"
        assert "synth_ice40 -top top -json build/top.json" in script
        assert "stat -json" in script


class TestPlaceAndRoute:
    def routed(
        self, ctx: ToolContext, workspace: str, **options: object
    ) -> tools.pnr.PlaceRouteResult:
        synthesis = tools.synthesize(ctx, workspace, ["counter.v"], top="counter")
        assert synthesis.netlist is not None
        return tools.place_and_route(
            ctx,
            workspace,
            synthesis.netlist,
            "hx1k",
            "tq144",
            constraints="counter_icestick.pcf",
            **options,  # type: ignore[arg-type]
        )

    def test_counter_meets_a_100_mhz_constraint(self, ctx: ToolContext, loaded: str) -> None:
        steps: list[tuple[int, int, str]] = []
        result = self.routed(
            ctx, loaded, target_frequency_mhz=100, progress=lambda *step: steps.append(step)
        )
        assert result.ok, result.error
        assert result.timing_met is True
        assert result.max_frequency_mhz is not None
        assert result.max_frequency_mhz > 100
        assert result.failing_paths == 0
        (clock,) = result.clocks
        assert clock.constraint_mhz == 100.0
        assert clock.met is True
        cells = next(row for row in result.utilisation if row.resource == "ICESTORM_LC")
        assert cells.available == 1280
        assert 8 <= cells.used <= 32
        assert result.critical_paths
        assert result.routed_design == "build/counter.ice40.asc"
        assert result.report == "build/counter.ice40.report.json"
        # Progress is strictly increasing and ends at the total.
        assert [step[0] for step in steps] == sorted({step[0] for step in steps})
        assert steps[-1][0] == steps[-1][1]

    def test_an_impossible_constraint_is_a_result_with_timing_not_met(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        result = self.routed(ctx, loaded, target_frequency_mhz=900)
        assert result.ok
        assert result.timing_met is False
        assert result.clocks[0].met is False
        assert result.clocks[0].slack_ns is not None
        assert result.clocks[0].slack_ns < 0
        assert result.failing_paths >= 1

    def test_the_same_seed_reproduces_the_result(self, ctx: ToolContext, loaded: str) -> None:
        first = self.routed(ctx, loaded, seed=3)
        second = self.routed(ctx, loaded, seed=3)
        assert first.max_frequency_mhz == second.max_frequency_mhz
        assert first.utilisation == second.utilisation

    def test_a_design_too_large_for_the_device_fails_with_the_reason(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        # The FIFO needs a block RAM and the LP384 has none.
        synthesis = tools.synthesize(ctx, loaded, ["sync_fifo.v"], top="sync_fifo")
        assert synthesis.netlist is not None
        result = tools.place_and_route(ctx, loaded, synthesis.netlist, "lp384", "qn32")
        assert not result.ok
        assert result.error is not None
        assert result.error.code == "place_and_route_failed"
        assert result.diagnostics

    @pytest.mark.parametrize(
        ("device", "package", "code"),
        [
            ("hx1k", "nosuch", "place_and_route_failed"),
            ("xc7a35", "tq144", "invalid_device"),
            ("hx1k", "--pcf", "invalid_package"),
            ("--help", "tq144", "invalid_device"),
        ],
    )
    def test_bad_devices_and_packages(
        self, ctx: ToolContext, loaded: str, device: str, package: str, code: str
    ) -> None:
        synthesis = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert synthesis.netlist is not None
        result = tools.place_and_route(ctx, loaded, synthesis.netlist, device, package)
        assert not result.ok
        assert result.error is not None
        assert result.error.code == code

    def test_netlist_must_be_a_json_file_in_the_workspace(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        for netlist in ("counter.v", "../x.json", "build/missing.json"):
            result = tools.place_and_route(ctx, loaded, netlist, "hx1k", "tq144")
            assert not result.ok

    def test_cancellation_stops_the_job(self, ctx: ToolContext, loaded: str) -> None:
        synthesis = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert synthesis.netlist is not None
        cancel = threading.Event()
        cancel.set()
        result = tools.place_and_route(
            ctx, loaded, synthesis.netlist, "hx1k", "tq144", cancel=cancel
        )
        assert not result.ok
        assert result.cancelled
        assert result.error is not None
        assert result.error.code == "cancelled"

    def test_bitstream(self, ctx: ToolContext, loaded: str) -> None:
        routed = self.routed(ctx, loaded)
        assert routed.routed_design is not None
        packed = tools.pack_bitstream(ctx, loaded, routed.routed_design)
        assert packed.ok, packed.error
        assert packed.bitstream == "build/counter.ice40.bin"
        # An HX1K bitstream has one size whatever the design.
        assert packed.size_bytes == 32220
        assert packed.sha256 is not None
        again = tools.pack_bitstream(ctx, loaded, routed.routed_design)
        assert again.sha256 == packed.sha256
        refused = tools.pack_bitstream(ctx, loaded, "counter.v")
        assert not refused.ok

    def test_ecp5_argument_vector(self) -> None:
        """nextpnr-ecp5 is not installed on the build machine, so its command line is
        checked here and its execution is not."""
        argv = build_argv(
            target="ecp5",
            device="25k",
            package="CABGA381",
            netlist="build/top.ecp5.json",
            routed="build/top.ecp5.config",
            report="build/top.ecp5.report.json",
            constraints="pins.lpf",
            frequency=50.0,
            seed=2,
        )
        assert argv[:4] == ["nextpnr-ecp5", "--25k", "--package", "CABGA381"]
        assert argv[argv.index("--textcfg") + 1] == "build/top.ecp5.config"
        assert argv[argv.index("--lpf") + 1] == "pins.lpf"
        assert argv[argv.index("--freq") + 1] == "50"
        assert "--timing-allow-fail" in argv

    @pytest.mark.skipif(
        __import__("shutil").which("nextpnr-ecp5") is not None, reason="nextpnr-ecp5 is installed"
    )
    def test_a_missing_tool_is_reported_by_name(self, ctx: ToolContext, loaded: str) -> None:
        synthesis = tools.synthesize(ctx, loaded, ["counter.v"], top="counter", target="ecp5")
        assert synthesis.netlist is not None
        result = tools.place_and_route(
            ctx, loaded, synthesis.netlist, "25k", "CABGA381", target="ecp5"
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code == "tool_missing"
        assert "nextpnr-ecp5" in result.error.message


class TestWaveform:
    def test_transitions_around_a_failure(self, ctx: ToolContext, loaded: str) -> None:
        write(ctx, loaded, "counter.v", BUGGY_COUNTER)
        simulation = tools.simulate(ctx, loaded, ["counter.v", "counter_tb.v"], top="counter_tb")
        assert simulation.first_failure_time == 96000
        summary = tools.summarize_waveform(
            ctx,
            loaded,
            simulation.vcd_files[0],
            ["counter_tb.en", "counter_tb.count"],
            around=96000,
            before=25000,
            after=0,
        )
        assert summary.ok
        assert (summary.window_start, summary.window_end) == (71000, 96000)
        enable, count = summary.signals
        # The bug in one picture: enable is low and the count still moves.
        assert enable.initial_value == "0"
        assert count.initial_value == "00000101"
        assert [t.value for t in count.transitions] == ["00000110", "00000111", "00001000"]
        assert summary.vcd_bytes is not None
        assert len(summary.model_dump_json()) < summary.vcd_bytes / 10

    def test_unknown_signals_come_back_with_the_available_names(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        tools.simulate(ctx, loaded, ["counter.v", "counter_tb.v"], top="counter_tb")
        summary = tools.summarize_waveform(ctx, loaded, "counter_tb.vcd", ["nosuch"], around=0)
        assert summary.ok
        assert summary.unknown_signals == ["nosuch"]
        assert "counter_tb.dut.count" in summary.available_signals

    def test_bad_arguments(self, ctx: ToolContext, loaded: str) -> None:
        for arguments in (
            {"vcd_file": "counter.v", "signals": ["a"], "around": 0},
            {"vcd_file": "missing.vcd", "signals": ["a"], "around": 0},
            {"vcd_file": "../x.vcd", "signals": ["a"], "around": 0},
        ):
            result = tools.summarize_waveform(ctx, loaded, **arguments)  # type: ignore[arg-type]
            assert not result.ok

    def test_a_file_that_is_not_a_vcd(self, ctx: ToolContext, workspace: str) -> None:
        (ctx.store.directory(workspace) / "junk.vcd").write_text("this is not a waveform\n")
        result = tools.summarize_waveform(ctx, workspace, "junk.vcd", ["a"], around=0)
        assert not result.ok
        assert result.error is not None
        assert result.error.code == "invalid_vcd"


class TestParseReport:
    def test_a_stored_job_log(self, ctx: ToolContext, loaded: str) -> None:
        synthesis = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert synthesis.job_id is not None
        report = tools.parse_report(ctx, "yosys", workspace=loaded, job=synthesis.job_id)
        assert report.ok
        assert report.cell_breakdown == synthesis.cell_breakdown
        assert report.source_bytes is not None
        assert report.source_bytes > 1000

    def test_the_statistics_table_of_older_yosys_releases(self, ctx: ToolContext) -> None:
        """Found on the first hosted CI run: Ubuntu 24.04 ships Yosys 0.33, whose
        statistics table puts the cell type before the count."""
        log = (
            "2.27. Printing statistics.\n"
            "\n"
            "=== counter ===\n"
            "\n"
            "   Number of wires:                 21\n"
            "   Number of wire bits:             31\n"
            "   Number of public wires:          21\n"
            "   Number of public wire bits:      31\n"
            "   Number of memories:               0\n"
            "   Number of memory bits:            0\n"
            "   Number of processes:              0\n"
            "   Number of cells:                 26\n"
            "     SB_CARRY                        6\n"
            "     SB_DFFESR                       8\n"
            "     SB_LUT4                        12\n"
            "\n"
            "2.28. Executing CHECK pass (checking for obvious problems).\n"
        )
        report = tools.parse_report(ctx, "yosys", text=log)
        assert report.cell_breakdown == {"SB_CARRY": 6, "SB_DFFESR": 8, "SB_LUT4": 12}

    def test_a_place_and_route_log(self, ctx: ToolContext, loaded: str) -> None:
        synthesis = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert synthesis.netlist is not None
        routed = tools.place_and_route(
            ctx, loaded, synthesis.netlist, "hx1k", "tq144", target_frequency_mhz=100
        )
        assert routed.job_id is not None
        report = tools.parse_report(ctx, "nextpnr", workspace=loaded, job=routed.job_id)
        assert report.clocks == routed.clocks
        assert report.utilisation == routed.utilisation

    def test_raw_text(self, ctx: ToolContext) -> None:
        log = "%Warning-WIDTHTRUNC: a.v:3:9: Operator ASSIGNW expects 4 bits\n%Error: a.v:5:1: syntax error\n"
        report = tools.parse_report(ctx, "verilator", text=log)
        assert report.ok
        assert (report.errors, report.warnings) == (1, 1)
        assert report.diagnostics[0].severity == "error"

    def test_simulation_text(self, ctx: ToolContext) -> None:
        report = tools.parse_report(
            ctx, "vvp", text="FAIL: x at t=40\ntb.v:9: $finish called at 50 (1ns)\n"
        )
        assert report.simulation is not None
        assert report.simulation.first_failure_time == 40
        assert not report.simulation.passed

    def test_argument_rules(self, ctx: ToolContext, workspace: str) -> None:
        for arguments in (
            {"source_tool": "vivado", "text": "x"},
            {"source_tool": "yosys"},
            {
                "source_tool": "yosys",
                "text": "x",
                "workspace": workspace,
                "job": "lint-0123456789ab",
            },
            {"source_tool": "yosys", "workspace": workspace, "job": "lint-0123456789ab"},
            {"source_tool": "yosys", "workspace": workspace, "job": "../../etc"},
        ):
            assert not tools.parse_report(ctx, **arguments).ok  # type: ignore[arg-type]


@needs("sby", "yices-smt2")
class TestProve:
    HARNESS = (
        "module check (input wire clk, input wire rst, input wire en);\n"
        "    wire [3:0] count;\n    wire wrap;\n"
        "    counter #(.WIDTH(4)) dut (.clk(clk), .rst(rst), .en(en), .count(count), .wrap(wrap));\n"
        "    reg seen_reset = 1'b0;\n"
        "    always @(posedge clk) begin\n"
        "        if (rst) seen_reset <= 1'b1;\n"
        "        if (seen_reset && !rst) assert (PROPERTY);\n"
        "    end\nendmodule\n"
    )

    def test_a_true_property_passes(self, ctx: ToolContext, loaded: str) -> None:
        write(
            ctx,
            loaded,
            "check.sv",
            self.HARNESS.replace("PROPERTY", "wrap == (en && count == 4'hf)"),
        )
        result = tools.prove(ctx, loaded, ["counter.v", "check.sv"], top="check", depth=20)
        assert result.ok, result.error
        assert result.status == "pass"
        assert result.engine == "smtbmc yices"
        assert result.trace is None

    def test_a_false_property_gives_a_counterexample(self, ctx: ToolContext, loaded: str) -> None:
        write(ctx, loaded, "check.sv", self.HARNESS.replace("PROPERTY", "count != 4'd9"))
        result = tools.prove(ctx, loaded, ["counter.v", "check.sv"], top="check", depth=20)
        assert result.ok, "a failed proof is a result, not a tool error"
        assert result.status == "fail"
        assert result.failed_at is not None
        assert result.failed_at.startswith("check.sv:8")
        assert result.failed_step == 11
        assert result.trace == "build/check.trace.vcd"
        wave = tools.summarize_waveform(
            ctx, loaded, result.trace, ["check.count"], around=0, before=0, after=1000
        )
        assert wave.signals[0].transitions[-1].value == "1001"

    def test_depth_too_small_to_reach_the_failure_passes(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        write(ctx, loaded, "check.sv", self.HARNESS.replace("PROPERTY", "count != 4'd9"))
        result = tools.prove(ctx, loaded, ["counter.v", "check.sv"], top="check", depth=5)
        assert result.status == "pass"

    def test_argument_rules(self, ctx: ToolContext, loaded: str) -> None:
        for arguments in (
            {"top": "-check"},
            {"top": "check", "depth": 0},
            {"top": "check", "depth": 501},
            {"top": "check", "mode": "live; rm -rf"},
        ):
            result = tools.prove(ctx, loaded, ["counter.v"], **arguments)  # type: ignore[arg-type]
            assert not result.ok
            assert result.job_id is None, "nothing may run for invalid arguments"

    def test_config_holds_only_validated_values(self) -> None:
        config = build_config(["a.v", "sub/b.sv"], "top", "prove", 30)
        assert "mode prove" in config
        assert "depth 30" in config
        assert "smtbmc yices" in config
        assert "read -formal a.v b.sv" in config
        assert "prep -top top" in config


class TestSafety:
    """The inputs here are what a confused or hostile model would send."""

    @pytest.mark.parametrize("top", ["-o/tmp/pwned", "--top-module", "-p", "-s", "x;id", "a b"])
    def test_a_top_name_that_looks_like_an_option_runs_nothing(
        self, ctx: ToolContext, loaded: str, top: str
    ) -> None:
        for call in (
            lambda: tools.lint(ctx, loaded, ["counter.v"], top=top),
            lambda: tools.simulate(ctx, loaded, ["counter.v"], top=top),
            lambda: tools.synthesize(ctx, loaded, ["counter.v"], top=top),
        ):
            result = call()
            assert not result.ok
            assert result.error is not None
            assert result.error.code == "invalid_module_name"
            assert result.job_id is None
        assert [p for p in (ctx.store.directory(loaded) / ".jobs").iterdir() if p.is_dir()] == []

    @pytest.mark.parametrize(
        "path",
        ["../../etc/passwd", "/etc/passwd", "-f", "--help.v", "a.v -o x", "$(id).v", "counter.v\n"],
    )
    def test_a_file_name_that_escapes_or_injects_runs_nothing(
        self, ctx: ToolContext, loaded: str, path: str
    ) -> None:
        for call in (
            lambda: tools.lint(ctx, loaded, [path]),
            lambda: tools.simulate(ctx, loaded, [path], top="counter_tb"),
            lambda: tools.synthesize(ctx, loaded, [path], top="counter"),
        ):
            result = call()
            assert not result.ok
            assert result.job_id is None

    def test_plusargs_cannot_carry_vvp_options(self, ctx: ToolContext, loaded: str) -> None:
        result = tools.simulate(
            ctx, loaded, ["counter.v", "counter_tb.v"], top="counter_tb", plusargs=["-M/tmp"]
        )
        assert not result.ok
        assert result.job_id is None

    def test_include_cannot_read_outside_the_workspace(
        self, ctx: ToolContext, workspace: str, tmp_path: Path
    ) -> None:
        secret = tmp_path / "secret.vh"
        secret.write_text("`define SECRET 42\n")
        write(
            ctx,
            workspace,
            "inc.v",
            f'`include "{secret}"\nmodule inc;\n    initial begin $display("%0d", `SECRET); $finish; end\nendmodule\n',
        )
        result = tools.simulate(ctx, workspace, ["inc.v"], top="inc")
        if ctx.runner.sandbox == "none":
            pytest.skip("reading other files is only prevented by the sandbox or the container")
        assert not result.passed
        assert "42" not in "\n".join(result.output_tail)

    def test_a_testbench_cannot_write_outside_the_workspace(
        self, ctx: ToolContext, workspace: str, tmp_path: Path
    ) -> None:
        """Found during the build: without a sandbox this write succeeds."""
        target = tmp_path / "escaped.txt"
        source = (
            "module escape;\n    integer f;\n    initial begin\n"
            f'        f = $fopen("{target}", "w");\n'
            '        if (f != 0) begin $fwrite(f, "pwned"); $fclose(f); end\n'
            '        f = $fopen("inside.txt", "w");\n'
            '        $fwrite(f, "ok"); $fclose(f);\n'
            "        $finish;\n    end\nendmodule\n"
        )
        write(ctx, workspace, "escape.v", source)
        result = tools.simulate(ctx, workspace, ["escape.v"], top="escape")
        assert result.finished
        assert (ctx.store.directory(workspace) / "inside.txt").read_text() == "ok"
        if ctx.runner.sandbox == "none":
            pytest.skip("writes outside the workspace are only prevented by the sandbox")
        assert not target.exists()

    def test_a_runaway_simulation_is_killed_at_the_time_limit(self, tmp_path: Path) -> None:
        settings = Settings(
            root=tmp_path / "root", limits=Limits(cpu_seconds=20, wall_seconds=2, output_kb=256)
        )
        ctx = build_context(settings)
        workspace = ctx.store.create()
        write(
            ctx,
            workspace,
            "forever.v",
            "module forever_tb;\n    reg clk = 0;\n    always #1 clk = ~clk;\nendmodule\n",
        )
        started = time.monotonic()
        result = tools.simulate(ctx, workspace, ["forever.v"], top="forever_tb")
        assert time.monotonic() - started < 15
        assert not result.ok
        assert result.limit_hit == "wall"
        assert result.error is not None
        assert result.error.code == "limit_exceeded"
        assert not result.passed

    def test_a_simulation_that_floods_output_is_killed(self, tmp_path: Path) -> None:
        settings = Settings(
            root=tmp_path / "root", limits=Limits(cpu_seconds=20, wall_seconds=20, output_kb=64)
        )
        ctx = build_context(settings)
        workspace = ctx.store.create()
        source = 'module flood;\n    initial forever begin $display("%0d spam spam spam spam", $time); #1; end\nendmodule\n'
        write(ctx, workspace, "flood.v", source)
        result = tools.simulate(ctx, workspace, ["flood.v"], top="flood")
        assert result.limit_hit == "output"
        assert result.job_id is not None
        assert len(ctx.store.read_log(workspace, result.job_id)) < 80 * 1024

    def test_a_simulation_that_spins_without_advancing_time_hits_the_cpu_limit(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(
            root=tmp_path / "root", limits=Limits(cpu_seconds=1, wall_seconds=30, output_kb=64)
        )
        ctx = build_context(settings)
        workspace = ctx.store.create()
        write(
            ctx,
            workspace,
            "spin.v",
            "module spin;\n    integer i;\n    initial begin i = 0; while (1) i = i + 1; end\nendmodule\n",
        )
        result = tools.simulate(ctx, workspace, ["spin.v"], top="spin")
        assert result.limit_hit in ("cpu", "wall")
        assert not result.passed

    def test_job_logs_do_not_reveal_the_server_directory(
        self, ctx: ToolContext, loaded: str
    ) -> None:
        result = tools.synthesize(ctx, loaded, ["counter.v"], top="counter")
        assert result.job_id is not None
        log = ctx.store.read_log(loaded, result.job_id)
        assert str(ctx.store.root) not in log
        assert str(ctx.store.root.resolve()) not in log
