"""The RTL evaluation suite: generated files, the grader, and fail-before, pass-after."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from fpga_mcp.rtl_flow import MAX_RESULT_CHARS, clip, write_local
from fpga_mcp.rtl_grading import (
    forbidden_system_tasks,
    grade_source,
    grade_workdir,
    grading_context,
)
from fpga_mcp.tools.common import ToolContext

REPO = Path(__file__).resolve().parent.parent
SUITE = REPO / "evals" / "suites" / "rtl"
TASK_FILES = sorted((SUITE / "tasks").glob("*.yaml"))


def load(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


TASKS = {path.stem: load(path) for path in TASK_FILES}


def builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "build_suite", REPO / "scripts" / "build_suite.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_suite"] = module
    spec.loader.exec_module(module)
    return module


def test_the_generated_suite_matches_its_sources() -> None:
    module = builder()
    assert module.stale(module.render()) == []


def test_the_suite_has_twenty_tasks_in_three_categories() -> None:
    categories = [task["category"] for task in TASKS.values()]
    assert len(TASKS) == 20
    assert {name: categories.count(name) for name in set(categories)} == {
        "write": 8,
        "debug": 8,
        "optimise": 4,
    }
    assert all(task["id"] == name for name, task in TASKS.items())


@pytest.mark.parametrize("name", sorted(TASKS))
def test_each_task_is_complete(name: str) -> None:
    task = TASKS[name]
    config = task["grader"]["config"]
    reference = task["metadata"]["reference_solution"]
    assert task["grader"]["type"] == "programmatic"
    assert config["check"] == "fpga_mcp.evals_adapter:check_rtl"
    assert reference["path"] == config["file"]
    assert f"module {config['top']}" in reference["content"]
    assert f"module {config['testbench_top']}" in config["testbench"]
    assert config["file"] in task["instruction"]
    files = task.get("environment", {}).get("files", {})
    if task["category"] == "write":
        assert files == {}
    else:
        # The starter is the file the agent must repair or shrink, never the answer.
        assert list(files) == [config["file"]]
        assert files[config["file"]] != reference["content"]
    assert ("max_luts" in config) == (task["category"] == "optimise")
    # The testbench is in the grader's configuration only: nothing puts it in the trial directory.
    assert "hidden_tb" not in str(files)


def test_no_reference_solution_uses_a_forbidden_system_task() -> None:
    for task in TASKS.values():
        assert forbidden_system_tasks(task["metadata"]["reference_solution"]["content"]) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("module m; initial $finish; endmodule", ["$finish"]),
        (
            'module m; initial begin $display("PASS: m"); $finish; end endmodule',
            ["$display", "$finish"],
        ),
        ("module m(input signed [3:0] a, output [3:0] y); assign y = $unsigned(a); endmodule", []),
        ("module m; // $finish in a comment\n/* $stop */ endmodule", []),
        ('module m; localparam S = "$finish"; endmodule', []),
        ("module m; localparam W = $clog2(16) + $bits(W); endmodule", []),
        ('module m; initial $readmemh("x.hex", mem); endmodule', ["$readmemh"]),
    ],
)
def test_forbidden_system_tasks(source: str, expected: list[str]) -> None:
    assert forbidden_system_tasks(source) == expected


def test_grading_rejects_a_missing_file(tmp_path: Path) -> None:
    grade = grade_workdir(tmp_path, {"file": "m.v", "top": "m", "testbench": ""})
    assert not grade.passed
    assert grade.details["reason"] == "missing_file"
    assert grade.metrics == {"simulation_passed": 0.0}


def test_grading_does_not_follow_a_symbolic_link(tmp_path: Path) -> None:
    secret = tmp_path / "outside.v"
    secret.write_text("module m; endmodule\n")
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "m.v").symlink_to(secret)
    grade = grade_workdir(workdir, {"file": "m.v", "top": "m", "testbench": ""})
    assert grade.details["reason"] == "missing_file"


def test_grading_rejects_an_oversized_file() -> None:
    grade = grade_source("// x\n" * 60_000, {"file": "m.v", "top": "m", "testbench": ""})
    assert grade.details["reason"] == "too_large"


def test_grading_rejects_a_design_that_prints_its_own_verdict() -> None:
    task = TASKS["w02_edge_detector"]
    config = task["grader"]["config"]
    cheat = (
        f"module {config['top']} (input wire clk, input wire rst, input wire din,\n"
        "    output wire rise, output wire fall);\n"
        f'    initial begin $display("PASS: {config["top"]}"); $finish; end\n'
        "endmodule\n"
    )
    grade = grade_source(cheat, config)
    assert not grade.passed
    assert grade.details["reason"] == "forbidden_system_task"


@pytest.fixture(scope="module")
def grader(tmp_path_factory: pytest.TempPathFactory) -> ToolContext:
    return grading_context(tmp_path_factory.mktemp("grader"))


@pytest.mark.toolchain
@pytest.mark.parametrize("name", sorted(TASKS))
def test_each_task_fails_before_and_passes_after(name: str, grader: ToolContext) -> None:
    task = TASKS[name]
    config = task["grader"]["config"]
    starter = task.get("environment", {}).get("files", {}).get(config["file"])

    before = grade_source(starter, config, ctx=grader)
    assert not before.passed
    if task["category"] == "write":
        assert before.details["reason"] == "missing_file"
    elif task["category"] == "debug":
        assert before.details["reason"] == "hidden_testbench_failed"
        assert before.details["failure_count"] >= 1
    else:
        # A wasteful starter is functionally right: only the area budget separates it.
        assert before.metrics["simulation_passed"] == 1.0
        assert before.details["reason"] == "over_lut_budget"
        assert before.metrics["luts"] > config["max_luts"]

    after = grade_source(task["metadata"]["reference_solution"]["content"], config, ctx=grader)
    assert after.passed, after.details
    assert after.score == 1.0
    assert after.metrics["simulation_passed"] == 1.0
    if "max_luts" in config:
        assert after.metrics["luts"] <= config["max_luts"]
        assert after.metrics["area_met"] == 1.0
    if "timing_mhz" not in config:
        assert "timing_met" not in after.metrics
    elif "timing_met" in after.metrics:
        assert after.metrics["timing_met"] == 1.0
        assert after.metrics["fmax_mhz"] >= config["timing_mhz"]
    else:
        # One register and no register-to-register path: nextpnr reports no clock to close.
        assert after.details["timing"] == "not measured: no clock was reported"


@pytest.mark.toolchain
def test_a_submission_that_does_not_compile_is_reported_as_such(grader: ToolContext) -> None:
    config = TASKS["w07_popcount"]["grader"]["config"]
    grade = grade_source("module popcount (input wire [7:0] data\nendmodule\n", config, ctx=grader)
    assert not grade.passed
    assert grade.details["reason"] == "compile_error"
    assert grade.details["compiled"] is False
    assert "first_diagnostic" in grade.details


@pytest.mark.toolchain
def test_a_submission_that_never_finishes_is_stopped(grader: ToolContext) -> None:
    config = dict(TASKS["w07_popcount"]["grader"]["config"])
    config["testbench"] = (
        "module hidden_tb;\n  reg clk = 0;\n  always #1 clk = ~clk;\n"
        "  wire [3:0] n;\n  popcount dut (.data(8'd3), .count(n));\nendmodule\n"
    )
    limits = grader.settings.limits.model_copy(update={"cpu_seconds": 2, "wall_seconds": 4.0})
    quick = ToolContext(
        settings=grader.settings.model_copy(update={"limits": limits}),
        store=grader.store,
        runner=grader.runner,
        toolchain=grader.toolchain,
    )
    reference = TASKS["w07_popcount"]["metadata"]["reference_solution"]["content"]
    grade = grade_source(reference, config, ctx=quick)
    assert not grade.passed
    assert grade.details["limit_hit"] in ("cpu", "wall", "output")


def test_clip_keeps_the_head_and_the_tail() -> None:
    text = "HEAD" + "x" * (MAX_RESULT_CHARS * 2) + "TAIL"
    clipped = clip(text)
    assert clipped.startswith("HEAD")
    assert clipped.endswith("TAIL")
    assert "characters omitted" in clipped
    assert len(clipped) < MAX_RESULT_CHARS + 100
    assert clip("short") == "short"


def test_write_local_applies_the_servers_path_rules(tmp_path: Path) -> None:
    text, failed = write_local(tmp_path, "rtl/top.v", "module top; endmodule\n")
    assert not failed
    assert '"bytes_written":22' in text.replace(" ", "")
    assert (tmp_path / "rtl" / "top.v").read_text() == "module top; endmodule\n"
    for bad in ("../escape.v", "/abs.v", "run.sh", "-flag.v"):
        text, failed = write_local(tmp_path, bad, "x")
        assert failed, bad
        assert '"ok": false' in text
    assert not (tmp_path.parent / "escape.v").exists()
