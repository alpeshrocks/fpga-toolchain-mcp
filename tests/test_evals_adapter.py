"""The harness adapter: the grading hook, the scripted oracle and the model loop.

The model loop is driven by a scripted provider, so every arm of the planned
experiment (structured results, raw logs, no server) is exercised against a
real server process without calling a model.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("agent_evals")

from agent_evals import PreparedTask, Task, Trajectory, Usage, load_suite
from agent_evals.agents.providers.base import (
    ModelTurn,
    ProviderError,
    ToolCall,
    ToolOutcome,
)
from agent_evals.agents.tools import ToolSchema

from fpga_mcp import evals_adapter
from fpga_mcp.evals_adapter import (
    ModelAgent,
    OracleAgent,
    check_rtl,
    strict_schema,
    to_tool_schemas,
)

pytestmark = pytest.mark.integration

SUITE_DIR = Path(__file__).resolve().parent.parent / "evals" / "suites" / "rtl"
SUITE = load_suite(SUITE_DIR)

Script = Callable[[str, list[list[ToolOutcome]]], ModelTurn]


def prepared(task_id: str, workdir: Path, **budget: Any) -> PreparedTask:
    spec: Task = SUITE.task(task_id)
    if budget:
        spec = spec.model_copy(update={"budget": spec.budget.model_copy(update=budget)})
    workdir.mkdir(parents=True, exist_ok=True)
    for path, content in spec.environment.files.items():
        (workdir / path).write_text(content, encoding="utf-8")
    return PreparedTask(spec=spec, workdir=workdir, trial=0, seed=0)


def turn(*calls: ToolCall, text: str = "", finish: str = "") -> ModelTurn:
    usage = Usage(input_tokens=100, output_tokens=20)
    chosen = finish or ("tool_use" if calls else "end")
    return ModelTurn(
        text=text, tool_calls=tuple(calls), usage=usage, model="scripted", finish=chosen
    )  # type: ignore[arg-type]


class ScriptedConversation:
    def __init__(self, script: Sequence[Script], message: str) -> None:
        self._script = list(script)
        self._message = message
        self.results: list[list[ToolOutcome]] = []
        self.turns = 0

    async def next_turn(self) -> ModelTurn:
        step = self._script[min(self.turns, len(self._script) - 1)]
        self.turns += 1
        return step(self._message, self.results)

    def add_tool_results(self, outcomes: Sequence[ToolOutcome]) -> None:
        self.results.append(list(outcomes))


class ScriptedProvider:
    """Stands in for a model: each turn is a function of the task message and earlier results."""

    model = "scripted"

    def __init__(self, script: Sequence[Script]) -> None:
        self._script = script
        self.system = ""
        self.tools: list[ToolSchema] = []
        self.message = ""
        self.conversation: ScriptedConversation | None = None

    def start(
        self, system: str, tools: Sequence[ToolSchema], user_message: str
    ) -> ScriptedConversation:
        self.system, self.tools, self.message = system, list(tools), user_message
        self.conversation = ScriptedConversation(self._script, user_message)
        return self.conversation


def handle(message: str) -> str:
    found = re.search(r"Workspace handle: (\S+)", message)
    assert found is not None
    return found.group(1)


def solving_script(task_id: str) -> list[Script]:
    """Write the reference, lint and simulate it against a small own testbench, then stop."""
    spec = SUITE.task(task_id)
    reference = spec.metadata["reference_solution"]
    top = spec.grader.config["top"]
    bench = (
        'module own_tb;\n  initial begin\n    #10 $display("FAIL: deliberate at t=%0t", $time);\n'
        "    $finish;\n  end\nendmodule\n"
    )

    def write(message: str, _: list[list[ToolOutcome]]) -> ModelTurn:
        workspace = handle(message)
        return turn(
            ToolCall(
                "c1",
                "write_source",
                {
                    "workspace": workspace,
                    "path": reference["path"],
                    "content": reference["content"],
                },
            ),
            ToolCall(
                "c2", "write_source", {"workspace": workspace, "path": "own_tb.v", "content": bench}
            ),
        )

    def check(message: str, _: list[list[ToolOutcome]]) -> ModelTurn:
        workspace = handle(message)
        return turn(
            ToolCall(
                "c3", "lint", {"workspace": workspace, "files": [reference["path"]], "top": top}
            ),
            ToolCall(
                "c4", "simulate", {"workspace": workspace, "files": ["own_tb.v"], "top": "own_tb"}
            ),
            text="checking",
        )

    def finish(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
        return turn(text="The module is written and checked.")

    return [write, check, finish]


def run(agent: Any, task: PreparedTask) -> Trajectory:
    trajectory = asyncio.run(agent.run(task))
    assert isinstance(trajectory, Trajectory)
    return trajectory


def test_strict_schema_closes_objects_and_drops_titles() -> None:
    schema = {
        "type": "object",
        "title": "lintArguments",
        "properties": {
            "title": {"type": "string", "title": "Title"},
            "top": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "title": "Top",
            },
            "nested": {"type": "object", "properties": {"n": {"type": "integer"}}},
            "files": {"type": "array", "items": {"type": "string"}, "title": "Files"},
        },
        "required": ["files"],
    }
    cleaned = strict_schema(schema)
    assert cleaned["additionalProperties"] is False
    assert "title" not in cleaned
    # A property that happens to be called `title` is a schema, not a label, and survives.
    assert cleaned["properties"]["title"] == {"type": "string"}
    assert cleaned["properties"]["top"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
    }
    assert cleaned["properties"]["nested"]["additionalProperties"] is False
    assert cleaned["required"] == ["files"]
    assert schema["properties"]["files"]["title"] == "Files"  # the input is not modified


def test_to_tool_schemas_keeps_name_description_and_order() -> None:
    listed = [
        {"name": "b", "description": "second", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "a", "inputSchema": {"type": "object"}},
    ]
    schemas = to_tool_schemas(listed)
    assert [(s.name, s.description) for s in schemas] == [("b", "second"), ("a", "")]
    assert schemas[1].input_schema == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }


def test_model_factory_rejects_an_unknown_result_mode() -> None:
    with pytest.raises(ValueError, match="results must be"):
        evals_adapter.model(provider="openai", model="m", results="logs")  # type: ignore[arg-type]


def test_model_factory_builds_each_arm_without_calling_a_model() -> None:
    with_server = evals_adapter.model(provider="openai", model="local-model")
    raw = evals_adapter.model(provider="openai", model="local-model", results="raw")
    without = evals_adapter.model(provider="openai", model="local-model", server=False)
    assert (with_server.name, raw.name, without.name) == (
        "fpga-mcp-structured-local-model",
        "fpga-mcp-raw-local-model",
        "fpga-no-server-local-model",
    )
    assert evals_adapter.oracle().name == "fpga-oracle"


@pytest.mark.toolchain
def test_check_rtl_grades_the_workdir_and_counts_simulator_runs(tmp_path: Path) -> None:
    task = prepared("d01_counter_enable", tmp_path / "work")
    config = dict(task.spec.grader.config)
    trajectory = Trajectory(task_id=task.spec.id, agent="test")
    unchanged = check_rtl(task, trajectory, config)
    assert not unchanged.passed
    assert unchanged.details["reason"] == "hidden_testbench_failed"
    assert unchanged.metrics["tool_calls"] == 0.0

    reference = task.spec.metadata["reference_solution"]
    (task.workdir / reference["path"]).write_text(reference["content"], encoding="utf-8")
    from agent_evals import Event

    for index, tool in enumerate(["lint", "simulate", "simulate", "synthesize"]):
        trajectory.events.append(Event(kind="tool_call", step=index, started_at=0.0, tool=tool))
    fixed = check_rtl(task, trajectory, config)
    assert fixed.passed
    assert fixed.score == 1.0
    assert fixed.metrics["simulate_calls"] == 2.0
    assert fixed.metrics["tool_calls"] == 4.0
    assert fixed.metrics["timing_met"] == 1.0


@pytest.mark.toolchain
@pytest.mark.parametrize("task_id", ["w01_gray_counter", "d02_fifo_full", "o04_serial_multiplier"])
def test_the_oracle_solves_a_task_through_a_real_server(task_id: str, tmp_path: Path) -> None:
    task = prepared(task_id, tmp_path / "work")
    trajectory = run(OracleAgent(), task)
    assert trajectory.stop_reason == "completed"
    tools = [event.tool for event in trajectory.events if event.kind == "tool_call"]
    assert tools == [
        "create_workspace",
        "write_source",
        "lint",
        "write_source",
        "simulate",
        "synthesize",
        "place_and_route",
    ]
    assert not any(event.is_error for event in trajectory.events)
    simulated = json.loads(next(e.result for e in trajectory.events if e.tool == "simulate") or "")
    assert simulated["passed"] is True
    reference = task.spec.metadata["reference_solution"]
    assert (task.workdir / reference["path"]).read_text() == reference["content"]
    grade = check_rtl(task, trajectory, dict(task.spec.grader.config))
    assert grade.passed
    assert grade.metrics["simulate_calls"] == 1.0


def test_the_oracle_reports_a_task_without_a_reference(tmp_path: Path) -> None:
    task = prepared("w01_gray_counter", tmp_path / "work")
    task = task.model_copy(update={"spec": task.spec.model_copy(update={"metadata": {}})})
    trajectory = run(OracleAgent(), task)
    assert trajectory.stop_reason == "error"
    assert "reference_solution" in (trajectory.events[0].content or "")


@pytest.mark.toolchain
def test_the_model_loop_with_structured_results(tmp_path: Path) -> None:
    task = prepared("d01_counter_enable", tmp_path / "work")
    provider = ScriptedProvider(solving_script("d01_counter_enable"))
    trajectory = run(ModelAgent(provider), task)

    assert trajectory.stop_reason == "completed"
    assert trajectory.final_output == "The module is written and checked."
    assert trajectory.model == "scripted"
    assert trajectory.usage.input_tokens == 300
    assert trajectory.usage.output_tokens == 60
    assert [e.kind for e in trajectory.events].count("model_call") == 3

    # The model saw the server's real tool list, closed for strict tool use.
    names = [tool.name for tool in provider.tools]
    assert names[:4] == ["create_workspace", "write_source", "list_workspace", "lint"]
    assert all(tool.input_schema["additionalProperties"] is False for tool in provider.tools)
    assert "FPGA toolchain server" in provider.system
    # The starter is shown in the message; the hidden testbench is not.
    assert "Current content of `event_counter.v`" in provider.message
    assert "hidden_tb" not in provider.message

    calls = [event for event in trajectory.events if event.kind == "tool_call"]
    assert [event.tool for event in calls] == ["write_source", "write_source", "lint", "simulate"]
    simulate = json.loads(calls[3].result or "")
    assert simulate["passed"] is False
    assert simulate["failure_count"] == 1
    assert simulate["first_failure_time"] == 10
    assert provider.conversation is not None
    assert [len(batch) for batch in provider.conversation.results] == [2, 2]

    # The graded file was copied out of the server's workspace.
    grade = check_rtl(task, trajectory, dict(task.spec.grader.config))
    assert grade.passed
    assert grade.metrics["simulate_calls"] == 1.0


@pytest.mark.toolchain
def test_the_model_loop_with_raw_results_shows_logs_instead_of_fields(tmp_path: Path) -> None:
    task = prepared("d01_counter_enable", tmp_path / "work")
    provider = ScriptedProvider(solving_script("d01_counter_enable"))
    trajectory = run(ModelAgent(provider, results="raw"), task)
    calls = [event for event in trajectory.events if event.kind == "tool_call"]
    simulate = calls[3].result or ""
    assert simulate.startswith("$ iverilog ")
    assert "FAIL: deliberate at t=10" in simulate
    with pytest.raises(json.JSONDecodeError):
        json.loads(simulate)
    # A tool with no log still answers with its structured result.
    assert json.loads(calls[0].result or "")["ok"] is True
    assert check_rtl(task, trajectory, dict(task.spec.grader.config)).passed


def test_the_model_loop_without_a_server_has_one_local_tool(tmp_path: Path) -> None:
    task = prepared("d01_counter_enable", tmp_path / "work")
    reference = task.spec.metadata["reference_solution"]

    def write(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
        return turn(
            ToolCall(
                "c1", "write_source", {"path": reference["path"], "content": reference["content"]}
            ),
            ToolCall("c2", "simulate", {"files": ["x.v"], "top": "x"}),
            ToolCall("c3", "write_source", {"path": "../outside.v", "content": "x"}),
            ToolCall("c4", "write_source", {"path": 3}),
            ToolCall("c5", "write_source", {}, parse_error="not a JSON object"),
        )

    def finish(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
        return turn(text="done")

    provider = ScriptedProvider([write, finish])
    trajectory = run(ModelAgent(provider, server=False), task)
    assert trajectory.stop_reason == "completed"
    assert [tool.name for tool in provider.tools] == ["write_source"]
    assert "No simulator" in provider.system
    assert "Workspace handle" not in provider.message
    calls = [event for event in trajectory.events if event.kind == "tool_call"]
    assert [event.is_error for event in calls] == [False, True, True, True, True]
    assert "unknown tool: simulate" in (calls[1].result or "")
    assert "invalid_path" in (calls[2].result or "")
    assert (task.workdir / reference["path"]).read_text() == reference["content"]
    assert not (task.workdir.parent / "outside.v").exists()


def looping(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
    return turn(ToolCall("c", "write_source", {"path": "a.v", "content": "module a; endmodule\n"}))


@pytest.mark.parametrize(
    ("script", "budget", "expected"),
    [
        ([looping], {"max_steps": 3}, "max_steps"),
        ([looping], {"max_tokens": 200}, "max_tokens"),
        ([lambda _m, _r: turn(text="I cannot help with that.", finish="refusal")], {}, "refusal"),
        ([lambda _m, _r: turn(text="partial", finish="max_tokens")], {}, "max_tokens"),
    ],
)
def test_each_way_the_loop_ends_has_one_stop_reason(
    script: list[Script], budget: dict[str, Any], expected: str, tmp_path: Path
) -> None:
    task = prepared("w01_gray_counter", tmp_path / "work", **budget)
    trajectory = run(ModelAgent(ScriptedProvider(script), server=False), task)
    assert trajectory.stop_reason == expected


def test_a_provider_failure_is_recorded_as_an_error(tmp_path: Path) -> None:
    def broken(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
        raise ProviderError("the endpoint returned 529")

    def overflow(_: str, __: list[list[ToolOutcome]]) -> ModelTurn:
        raise ProviderError("prompt is too long", context_overflow=True)

    task = prepared("w01_gray_counter", tmp_path / "work")
    failed = run(ModelAgent(ScriptedProvider([broken]), server=False), task)
    assert failed.stop_reason == "error"
    assert failed.events[-1].kind == "error"
    assert "529" in (failed.events[-1].content or "")
    assert (
        run(ModelAgent(ScriptedProvider([overflow]), server=False), task).stop_reason
        == "max_tokens"
    )


def test_a_slow_model_call_ends_the_trial_as_a_timeout(tmp_path: Path) -> None:
    class Slow(ScriptedConversation):
        async def next_turn(self) -> ModelTurn:
            await asyncio.sleep(5)
            return turn(text="late")

    class SlowProvider(ScriptedProvider):
        def start(
            self, system: str, tools: Sequence[ToolSchema], user_message: str
        ) -> ScriptedConversation:
            return Slow([], user_message)

    task = prepared("w01_gray_counter", tmp_path / "work", max_seconds=0.2)
    trajectory = run(ModelAgent(SlowProvider([]), server=False), task)
    assert trajectory.stop_reason == "timeout"


@pytest.mark.toolchain
def test_the_suite_runs_through_the_harness_command_line(tmp_path: Path) -> None:
    """The contract's entry point: `evals run --suite DIR --agent package.module:factory`."""
    import subprocess
    import sys

    command = [
        str(Path(sys.executable).parent / "evals"),
        "run",
        "--suite",
        str(SUITE_DIR),
        "--agent",
        "fpga_mcp.evals_adapter:oracle",
        "--filter",
        "o0*",
        "--workers",
        "2",
        "--run-id",
        "optimise",
        "--out",
        str(tmp_path),
        "--quiet",
    ]
    done = subprocess.run(command, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    summary = json.loads((tmp_path / "optimise" / "summary.json").read_text())
    assert summary["suite"] == "rtl"
    assert summary["agent"] == "fpga-oracle"
    assert summary["counts"] == {
        "expected": 4,
        "completed": 4,
        "passed": 4,
        "failed": 0,
        "errored": 0,
    }
    assert summary["extra_metrics"]["area_met"]["mean"] == 1.0
    assert summary["extra_metrics"]["simulate_calls"]["mean"] == 1.0
