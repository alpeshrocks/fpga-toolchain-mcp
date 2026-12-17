"""Adapter between this server and the evaluation harness (`agent_evals`).

Three things live here, all thin: the grading hook the RTL suite names, a
scripted oracle that takes each reference solution through a real server over
stdio, and a model-driven agent whose tool results can be switched between the
server's structured fields and raw tool logs, or whose server can be taken
away altogether. Those switches are the experiment the suite exists for.

The harness is an optional dependency. Importing this module without it fails
with a message that says how to install it; nothing else in the package
imports this module.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

try:
    from agent_evals.agents import llm as build_llm_agent
    from agent_evals.agents.providers.base import Provider, ProviderError, ToolCall, ToolOutcome
    from agent_evals.agents.tools import ToolSchema
    from agent_evals.types import Event, GradeResult, PreparedTask, StopReason, Trajectory, Usage
except ImportError as exc:  # pragma: no cover - exercised only without the optional extra
    raise ImportError(
        "fpga_mcp.evals_adapter needs agent-eval-harness; run `uv sync --extra evals` "
        "with the sibling repository checked out next to this one"
    ) from exc

from fpga_mcp.client import McpError, TransportError
from fpga_mcp.rtl_flow import (
    CallRecord,
    FlowError,
    ResultMode,
    ToolSession,
    apply_reference,
    write_local,
)
from fpga_mcp.rtl_grading import grade_workdir
from fpga_mcp.workspace import file_uri

REFERENCE_KEY = "reference_solution"

SERVER_PROMPT = """\
You are a digital design engineer completing one Verilog task.

You work through the tools of an FPGA toolchain server. A workspace has already \
been created for you and holds the task's files; its handle is given in the \
task, and every tool takes it as `workspace`. Save your work with write_source \
under the exact file name the task gives: that file is what gets graded, by a \
hidden testbench you cannot see, after you finish.

Check your work before you finish. Lint the module, write a testbench of your \
own and simulate it, and when a failure is unclear use summarize_waveform \
around the failure time. When the task has an area or timing goal, synthesize \
and place_and_route to measure it. You have a limited number of steps, so do \
not repeat a call that already succeeded.

When the task is complete, reply with a one-paragraph summary and no tool call."""

LOCAL_PROMPT = """\
You are a digital design engineer completing one Verilog task.

You have one tool, write_source, which saves a file in the working directory. \
No simulator, linter or synthesis tool is available, so reason carefully about \
the behaviour before you write. Save your work under the exact file name the \
task gives: that file is what gets graded, by a hidden testbench you cannot \
see, after you finish.

When the task is complete, reply with a one-paragraph summary and no tool call."""

LOCAL_TOOLS = (
    ToolSchema(
        "write_source",
        "Create or overwrite a text file in the working directory. The whole content is "
        "replaced, so include everything the file should hold.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path, e.g. 'counter.v'"},
                "content": {"type": "string", "description": "Complete text of the file"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    ),
)


def check_rtl(task: PreparedTask, trajectory: Trajectory, config: dict[str, Any]) -> GradeResult:
    """Custom check for the RTL suite: run the hidden testbench on the submitted file."""
    grade = grade_workdir(task.workdir, config)
    calls = [event for event in trajectory.events if event.kind == "tool_call"]
    metrics = dict(grade.metrics)
    metrics["tool_calls"] = float(len(calls))
    # "Iterations to success" in the specification: how many times the agent ran the simulator.
    metrics["simulate_calls"] = float(sum(1 for event in calls if event.tool == "simulate"))
    return GradeResult(
        passed=grade.passed, score=grade.score, metrics=metrics, details=grade.details
    )


def strict_schema(schema: Any) -> Any:
    """Close every object schema and drop generator titles.

    Model APIs with strict tool schemas reject open objects; the server's
    schemas come from Pydantic, which leaves them open and adds a `title` to
    every property.
    """
    if isinstance(schema, list):
        return [strict_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned = {
        key: strict_schema(value)
        for key, value in schema.items()
        if not (key == "title" and isinstance(value, str))
    }
    if cleaned.get("type") == "object":
        cleaned.setdefault("properties", {})
        cleaned["additionalProperties"] = False
    return cleaned


def to_tool_schemas(tools: Sequence[Mapping[str, Any]]) -> list[ToolSchema]:
    return [
        ToolSchema(
            str(tool["name"]), str(tool.get("description", "")), strict_schema(tool["inputSchema"])
        )
        for tool in tools
    ]


def _tool_event(record: CallRecord, step: int) -> Event:
    return Event(
        kind="tool_call",
        step=step,
        started_at=record.started_at,
        latency_ms=record.latency_ms,
        tool=record.tool,
        arguments=record.arguments,
        result=record.result,
        is_error=record.is_error,
    )


def _error(trajectory: Trajectory, step: int, message: str) -> None:
    trajectory.events.append(
        Event(kind="error", step=step, started_at=time.time(), content=message)
    )


def _total_tokens(usage: Usage) -> int:
    return int(
        usage.input_tokens
        + usage.output_tokens
        + usage.cache_read_tokens
        + usage.cache_write_tokens
    )


def _add_usage(total: Usage, part: Usage) -> Usage:
    return Usage(
        input_tokens=total.input_tokens + part.input_tokens,
        output_tokens=total.output_tokens + part.output_tokens,
        cache_read_tokens=total.cache_read_tokens + part.cache_read_tokens,
        cache_write_tokens=total.cache_write_tokens + part.cache_write_tokens,
        cost_usd=total.cost_usd + part.cost_usd,
    )


class OracleAgent:
    """Applies each task's reference solution through a real server over stdio.

    A scripted ceiling: it holds the answer and the hidden testbench. It
    validates the suite, the grader and the server end to end, and says nothing
    about what a model would do.
    """

    def __init__(self, name: str = "fpga-oracle") -> None:
        self.name = name

    async def run(self, task: PreparedTask) -> Trajectory:
        return await asyncio.to_thread(self._run, task)

    def _run(self, task: PreparedTask) -> Trajectory:
        trajectory = Trajectory(task_id=task.spec.id, agent=self.name)
        reference = task.spec.metadata.get(REFERENCE_KEY)
        config = task.spec.grader.config
        if not isinstance(reference, Mapping):
            _error(trajectory, 0, f"task has no metadata.{REFERENCE_KEY}")
            trajectory.stop_reason = "error"
            return trajectory
        root = Path(tempfile.mkdtemp(prefix="fpga-oracle-"))
        session = ToolSession.start(root, timeout=task.spec.budget.max_seconds)
        try:
            timing = config.get("timing_mhz")
            content = apply_reference(
                session,
                file=str(reference["path"]),
                content=str(reference["content"]),
                top=str(config["top"]),
                testbench=str(config["testbench"]),
                testbench_top=str(config.get("testbench_top", "hidden_tb")),
                timing_mhz=float(timing) if timing is not None else None,
            )
            target = task.workdir / str(reference["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            trajectory.final_output = f"wrote {reference['path']}"
        except (FlowError, McpError, TransportError) as exc:
            _error(trajectory, len(session.records), str(exc))
            trajectory.stop_reason = "error"
        finally:
            session.close()
            shutil.rmtree(root, ignore_errors=True)
        trajectory.events[:0] = [
            _tool_event(record, step) for step, record in enumerate(session.records)
        ]
        return trajectory


class ModelAgent:
    """A hand-written tool loop over a harness model provider.

    `server` decides whether the model gets the toolchain at all; `results`
    decides whether it is shown the server's structured fields or the raw log
    of each job. Everything else, the prompt's task text, the budgets and the
    grader, is the same in every arm.
    """

    def __init__(
        self,
        provider: Provider,
        *,
        server: bool = True,
        results: ResultMode = "structured",
        name: str | None = None,
    ) -> None:
        self.provider = provider
        self.server = server
        self.results: ResultMode = results
        arm = f"mcp-{results}" if server else "no-server"
        self.name = name or f"fpga-{arm}-{provider.model}"

    async def run(self, task: PreparedTask) -> Trajectory:
        trajectory = Trajectory(task_id=task.spec.id, agent=self.name, model=self.provider.model)
        if not self.server:
            await self._loop(task, trajectory, None, None)
            return trajectory
        root = Path(tempfile.mkdtemp(prefix="fpga-agent-"))
        session = await asyncio.to_thread(
            ToolSession.start, root, results=self.results, timeout=task.spec.budget.max_seconds
        )
        try:
            workspace = await asyncio.to_thread(self._prepare, session, task)
            await self._loop(task, trajectory, session, workspace)
            await asyncio.to_thread(self._collect, session, task, workspace)
        except (McpError, TransportError, FlowError) as exc:
            _error(trajectory, len(trajectory.events), str(exc))
            trajectory.stop_reason = "error"
        finally:
            await asyncio.to_thread(session.close)
            shutil.rmtree(root, ignore_errors=True)
        return trajectory

    @staticmethod
    def _prepare(session: ToolSession, task: PreparedTask) -> str:
        """Create the workspace and load the task's files; not part of the trajectory."""
        created = session.client.call_tool("create_workspace", {"label": "task"}).structured
        workspace = created.get("workspace")
        if not isinstance(workspace, str):
            raise FlowError("the server did not return a workspace handle")
        for path, content in task.spec.environment.files.items():
            session.client.call_tool(
                "write_source", {"workspace": workspace, "path": path, "content": content}
            )
        return workspace

    @staticmethod
    def _collect(session: ToolSession, task: PreparedTask, workspace: str) -> None:
        """Copy the graded file from the server's workspace to the trial directory."""
        path = str(task.spec.grader.config["file"])
        try:
            content = session.read_file(file_uri(workspace, path))
        except McpError:
            return  # the model never wrote it; the grader reports the missing file
        target = task.workdir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def _message(self, task: PreparedTask, workspace: str | None) -> str:
        parts = [task.spec.instruction.rstrip()]
        if workspace is not None:
            parts.append(f"Workspace handle: {workspace}")
        for path, content in task.spec.environment.files.items():
            parts.append(f"Current content of `{path}`:\n\n```verilog\n{content.rstrip()}\n```")
        return "\n\n".join(parts)

    async def _loop(
        self,
        task: PreparedTask,
        trajectory: Trajectory,
        session: ToolSession | None,
        workspace: str | None,
    ) -> None:
        budget = task.spec.budget
        if session is None:
            tools: Sequence[ToolSchema] = LOCAL_TOOLS
            prompt = LOCAL_PROMPT
        else:
            tools = to_tool_schemas(await asyncio.to_thread(session.tool_schemas))
            prompt = SERVER_PROMPT
        conversation = self.provider.start(prompt, tools, self._message(task, workspace))
        deadline = time.monotonic() + budget.max_seconds
        usage = Usage()
        stop: StopReason = "max_steps"
        for step in range(budget.max_steps):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stop = "timeout"
                break
            started = time.time()
            clock = time.perf_counter()
            try:
                turn = await asyncio.wait_for(conversation.next_turn(), timeout=remaining)
            except TimeoutError:
                _error(trajectory, step, "model call exceeded the wall-clock budget")
                stop = "timeout"
                break
            except ProviderError as exc:
                _error(trajectory, step, str(exc))
                stop = "max_tokens" if exc.context_overflow else "error"
                break
            trajectory.events.append(
                Event(
                    kind="model_call",
                    step=step,
                    started_at=started,
                    latency_ms=(time.perf_counter() - clock) * 1000.0,
                    model=turn.model,
                    usage=turn.usage,
                )
            )
            usage = _add_usage(usage, turn.usage)
            if turn.text:
                trajectory.final_output = turn.text
                trajectory.events.append(
                    Event(
                        kind="message",
                        step=step,
                        started_at=time.time(),
                        role="assistant",
                        content=turn.text,
                    )
                )
            if turn.finish == "refusal":
                stop = "refusal"
                break
            if turn.finish in ("max_tokens", "context_overflow"):
                stop = "max_tokens"
                break
            if turn.finish == "pause":
                continue
            if not turn.tool_calls:
                stop = "completed"
                break
            outcomes = [
                await asyncio.to_thread(self._execute, trajectory, task, session, call, step)
                for call in turn.tool_calls
            ]
            conversation.add_tool_results(outcomes)
            if _total_tokens(usage) >= budget.max_tokens:
                stop = "max_tokens"
                break
        trajectory.usage = usage
        trajectory.stop_reason = stop

    @staticmethod
    def _execute(
        trajectory: Trajectory,
        task: PreparedTask,
        session: ToolSession | None,
        call: ToolCall,
        step: int,
    ) -> ToolOutcome:
        started = time.time()
        clock = time.perf_counter()
        if call.parse_error is not None:
            text, failed = f"invalid arguments: {call.parse_error}", True
        elif session is not None:
            _, text, failed = session.call(call.name, call.arguments)
            trajectory.events.append(_tool_event(session.records[-1], step))
            return ToolOutcome(call.id, call.name, text, failed)
        elif call.name != "write_source":
            text, failed = f"unknown tool: {call.name}", True
        else:
            path, content = call.arguments.get("path"), call.arguments.get("content")
            if isinstance(path, str) and isinstance(content, str):
                text, failed = write_local(task.workdir, path, content)
            else:
                text, failed = "invalid arguments: path and content must be strings", True
        record = CallRecord(
            tool=call.name,
            arguments=dict(call.arguments),
            result=text,
            is_error=failed,
            started_at=started,
            latency_ms=(time.perf_counter() - clock) * 1000.0,
        )
        trajectory.events.append(_tool_event(record, step))
        return ToolOutcome(call.id, call.name, text, failed)


def oracle(name: str = "fpga-oracle") -> OracleAgent:
    """`--agent fpga_mcp.evals_adapter:oracle`: the scripted ceiling."""
    return OracleAgent(name=name)


def model(
    provider: str = "anthropic",
    model: str | None = None,
    server: bool = True,
    results: Literal["structured", "raw"] = "structured",
    base_url: str | None = None,
    effort: str | None = None,
    max_output_tokens: int | None = None,
    name: str | None = None,
) -> ModelAgent:
    """`--agent fpga_mcp.evals_adapter:model`: a real model, with or without the server.

    The model client is the harness's own provider (the official Anthropic SDK
    or any OpenAI-compatible endpoint); this repository contains no model
    client code.
    """
    if results not in ("structured", "raw"):
        raise ValueError("results must be 'structured' or 'raw'")
    built = build_llm_agent(
        provider=provider,
        model=model,
        base_url=base_url,
        max_output_tokens=max_output_tokens,
        effort=effort,
    )
    return ModelAgent(built.provider, server=bool(server), results=results, name=name)
