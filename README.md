# fpga-toolchain-mcp

<!-- badges -->
[![ci](https://github.com/alpeshrocks/fpga-toolchain-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/alpeshrocks/fpga-toolchain-mcp/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.12-blue)
![types](https://img.shields.io/badge/mypy-strict-blue)
![lint](https://img.shields.io/badge/lint-ruff-blue)
![licence](https://img.shields.io/badge/licence-MIT-green)

A Model Context Protocol server that lets an agent lint, simulate, synthesise and
place-and-route Verilog with open-source FPGA tools, and returns small typed results
instead of raw tool logs.

It speaks protocol revision `2026-07-28` (stateless, `server/discover`, Streamable HTTP,
the tasks extension) over stdio and HTTP, wraps Verilator, Icarus Verilog, Yosys, nextpnr,
IceStorm and SymbiYosys, and treats every argument a model sends as untrusted input.
Only open-source tools and designs written for this repository are used.

## Results

Everything in this section is **measured**: a command in this repository produced it in
this build, the artefact is under [`results/`](results/), and `make results` regenerates
it. Conditions: Apple M3, macOS, Homebrew builds of Yosys 0.72, nextpnr-ice40 0.11.1,
Verilator 5.054, Icarus Verilog 13.0, IceStorm 1.2 and SymbiYosys 0.72, jobs run by the
local runner inside the macOS seatbelt sandbox. The exact versions are in
[`results/environment.json`](results/environment.json).

### Reference designs through the server

Measured by `scripts/measure.py` through a real server over stdio. iCE40 figures are Yosys
`synth_ice40` cell counts and nextpnr results for an HX1K in a TQ144 package, seed 1,
constrained to 100 MHz, pins placed automatically. Source:
[`results/designs.json`](results/designs.json).

| Design | Lint clean | Testbench | LUTs | Flip-flops | Carries | Block RAMs | Logic cells used | fmax (MHz) | Timing met at 100 MHz |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `counter` | yes | pass | 12 | 8 | 6 | 0 | 15 of 1280 | 365.36 | yes |
| `uart_tx` | yes | pass | 30 | 18 | 3 | 0 | 42 of 1280 | 188.32 | yes |
| `uart_rx` | yes | pass | 48 | 31 | 5 | 0 | 66 of 1280 | 181.75 | yes |
| `sync_fifo` | yes | pass | 27 | 10 | 10 | 1 | 33 of 1280 | 166.78 | yes |

ECP5 was synthesised only (`synth_ecp5`: 6, 35, 50 and 11 LUTs for the four designs); no
ECP5 place-and-route was run, because `nextpnr-ecp5` has no Homebrew formula.

### Structured results against raw logs

Measured by the same script over the same 20 jobs. `Raw` is the tool's complete log (for
`summarize_waveform`, the VCD file), which is what a server returning raw output would
send. `Structured` is the JSON text this server returns for the same job. Token columns
are **estimates at four characters per token; no tokeniser was run.** Source:
[`results/result_sizes.json`](results/result_sizes.json), per-job table in
[`results/summary.md`](results/summary.md).

| Tool | Jobs | Raw bytes | Structured bytes | Raw tokens (est.) | Structured tokens (est.) | Raw / structured |
| --- | --- | --- | --- | --- | --- | --- |
| `synthesize` | 4 | 220,653 | 2,089 | 55,164 | 523 | 105.6x |
| `summarize_waveform` | 4 | 52,358 | 2,208 | 13,090 | 552 | 23.7x |
| `place_and_route` | 4 | 41,926 | 7,757 | 10,481 | 1,939 | 5.4x |
| `lint` | 4 | 2,036 | 1,060 | 509 | 264 | 1.9x |
| `simulate` | 4 | 1,128 | 2,244 | 283 | 562 | 0.5x |
| All | 20 | 318,101 | 15,358 | 79,527 | 3,840 | 20.7x |

Byte counts move by a few bytes from run to run, because results and logs carry job
durations; the ratios do not move at the precision shown.

The last row before the total is a result against the design, and it is left in: for a
short passing simulation the structured result is twice the size of the log, because the
typed fields carry names and the log is five lines. The interface pays for itself on
synthesis, waveforms and place-and-route, where the log is tens of kilobytes. This table
measures size only. Whether smaller, typed results make a model more successful is the
experiment in the projected section below, and it has not been run.

### The RTL suite through the evaluation harness

Measured with **scripted agents, not a model**, through the real `evals run` command of
the sibling `agent-eval-harness` (version 0.1.0), 20 tasks, 1 trial each, seed 0. The
oracle holds each task's reference solution and takes it through a real server over stdio
(134 tool calls in the run); `noop` does nothing. These two rows validate the suite, the
grader and the server end to end. They say nothing about what a model would score.
Intervals are 95 percent Wilson score intervals. Sources:
[`results/harness/oracle_summary.json`](results/harness/oracle_summary.json),
[`results/harness/noop_summary.json`](results/harness/noop_summary.json).

| Scripted agent | Tasks passed | Success rate [95% interval] | Write (8) | Debug (8) | Optimise (4) | Timing closed at 100 MHz | Simulator runs per task |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `fpga_mcp.evals_adapter:oracle` (reference solutions) | 20 of 20 | 100.0% [83.9, 100.0] | 8 | 8 | 4 | 13 of 13 measured | 1.0 |
| `noop` (starter files untouched) | 0 of 20 | 0.0% [0.0, 16.1] | 0 | 0 | 0 | 2 of 2 measured | 0.0 |

Timing is measured only for submissions that pass simulation and have a
register-to-register path, which is why the denominators are 13 and 2 and not 20.

### Quality gates

| Gate | Command | Result in this build |
| --- | --- | --- |
| Lint | `uv run ruff check .` | All checks passed |
| Format | `uv run ruff format --check .` | 67 files already formatted |
| Types | `uv run mypy` (strict, over `src/`) | no issues in 38 source files |
| Tests | `uv run pytest` | 493 passed, 2 skipped (Docker daemon not running) |

## Projected results (not yet measured)

No model was called in this build: no API key was available. The code path exists and is
tested against a scripted provider (`tests/test_evals_adapter.py`), but every cell below
is **not yet run**, and no figure is estimated.

| Arm | What the model is given | Pass rate on hidden testbenches | Timing closure rate | Simulator runs to success |
| --- | --- | --- | --- | --- |
| With the server, structured results | all 11 tools; typed JSON results | not yet run | not yet run | not yet run |
| With the server, raw results | all 11 tools; each job's raw log, clipped to 20,000 characters | not yet run | not yet run | not yet run |
| Without the server | one tool that saves a file; no feedback | not yet run | not yet run | not applicable |

The commands that will fill it in (three trials per task; `ANTHROPIC_API_KEY` must be set;
the harness's own provider makes the calls, this repository contains no model client):

```sh
uv sync --extra evals
RUN="uv run evals run --suite evals/suites/rtl --agent fpga_mcp.evals_adapter:model \
  --agent-arg provider=anthropic --agent-arg model=claude-opus-5-5 --trials 3 --workers 2"
$RUN --agent-arg server=true  --agent-arg results=structured --run-id rtl-mcp-structured
$RUN --agent-arg server=true  --agent-arg results=raw        --run-id rtl-mcp-raw
$RUN --agent-arg server=false                                --run-id rtl-no-server
uv run evals diff runs/rtl-no-server runs/rtl-mcp-structured
uv run evals diff runs/rtl-mcp-raw   runs/rtl-mcp-structured
```

What to expect, as reasoning and not as a number: the write tasks are small enough that a
strong model may pass many of them blind, so the largest gap between the first and third
arm should be on the debug tasks, where the bug only shows in simulation, and on the
optimise tasks, where the pass condition is a LUT count the model cannot know without
synthesis. The gap between structured and raw results should show mostly as tokens per
task, since a Yosys log is about a hundred times the size of its structured result. The
suite's budget bounds the spend at 200,000 tokens per trial, 12 million per arm.

One thing about the strict tool schemas is also unverified: the adapter closes every
object schema before handing the tools to the model provider
(`fpga_mcp.evals_adapter.strict_schema`), which is tested, but no live model API has
accepted those schemas yet.

## Demo

`make demo` starts a real server and drives it with the example client in
`fpga_mcp.demo`. **The driver is a script, not a model.** It writes a counter with a bug,
lets the tools find it, fixes it and takes the design to a bitstream. This is the captured
output, [`docs/demo.txt`](docs/demo.txt), shortened only where marked `[...]`:

```text
$ fpga-mcp serve --transport stdio --root <tmp>        (protocol 2026-07-28)
-> server/discover
<- fpga-toolchain-mcp 0.1.0, supportedVersions=['2026-07-28'], extensions=['io.modelcontextprotocol/tasks']
-> tools/list
<- 11 tools: create_workspace, write_source, list_workspace, lint, simulate, synthesize, place_and_route, pack_bitstream, parse_report, summarize_waveform, prove

# 1. A workspace, and a counter with a bug in it (the enable is ignored)
-> tools/call create_workspace {"label": "demo"}
<- isError=false (0.00s) {"workspace": "ws_4d3df359a44913b3fb76913a3a9e4c0a"}
-> tools/call write_source {"path": "counter.v", "content": "<540 characters>"}
<- isError=false (0.00s) {"path": "counter.v", "bytes_written": 540}
[...]

# 2. Lint is clean (the bug is behavioural); simulation says what failed and when
-> tools/call lint {"files": ["counter.v"]}
<- isError=false (0.41s) {"clean": true, "errors": 0, "warnings": 0, "diagnostics": []}
-> tools/call simulate {"files": ["counter.v", "counter_tb.v"], "top": "counter_tb"}
<- isError=false (0.26s) {"passed": false, "failure_count": 5, "first_failure_time": 96000, "time_unit": "1ps", "failures": ["FAIL: holds when disabled: count=8 expected=5 at t=96000", [...]]}

# 3. The waveform around the failure, as transitions instead of a VCD file
-> tools/call summarize_waveform {"vcd_file": "counter_tb.vcd", "signals": ["counter_tb.en", "counter_tb.count"], "around": 96000, "before":...
<- isError=false (0.01s) {"timescale": "1ps", "window_start": 71000, "window_end": 96000, "signals": [{"name": "counter_tb.en", "width": 1, "initial_value": "0", "transitions": [{"time": 96000, "value": "1"}], "truncated": false}, [...]
   (the VCD file is 16189 bytes; this summary is 548 bytes)

# 4. The fix: count only when enabled
-> tools/call write_source {"path": "counter.v", "content": "<548 characters>"}
<- isError=false (0.00s) {"path": "counter.v", "bytes_written": 548}
-> tools/call simulate {"files": ["counter.v", "counter_tb.v"], "top": "counter_tb"}
<- isError=false (0.23s) {"passed": true, "failure_count": 0, "finish_time": 2616000, "time_unit": "1ps"}

# 5. Synthesis and place-and-route for an iCE40 HX1K
-> tools/call synthesize {"files": ["counter.v"], "top": "counter", "target": "ice40"}
<- isError=false (0.60s) {"luts": 12, "flip_flops": 8, "carries": 6, "brams": 0, "netlist": "build/counter.ice40.json"}
-> tools/call place_and_route {"netlist": "build/counter.ice40.json", "device": "hx1k", "package": "tq144", "constraints": "counter_icest...
   notifications/progress: 1/8 packing | 2/8 packed | 3/8 placing | 4/8 refining placement | 5/8 routing | 6/8 routed | 7/8 timing analysis | 8/8 finished
<- isError=false (0.18s) {"timing_met": true, "max_frequency_mhz": 365.36, "failing_paths": 0, "routed_design": "build/counter.ice40.asc"}
   logic cells: 15/1280 (1.17%)
-> resources/read fpga://workspace/ws_4d.../logs/place_and_route-74a599dbb734
<- 12124 bytes of nextpnr log (the structured result above was 1989 bytes)

# 6. Bitstream
-> tools/call pack_bitstream {"routed_design": "build/counter.ice40.asc"}
<- isError=false (0.08s) {"bitstream": "build/counter.ice40.bin", "size_bytes": 32220, "sha256": "3ddc7863132f34312f61f32f19c84a57ef3dbf92ff2be81e2850208d6aa28aa8"}

Done: 13 tool calls, 6855 bytes of structured results in total.
```

`uv run fpga-mcp demo --transport http --tasks` runs the same flow over Streamable HTTP
with place-and-route as a polled task.

## Architecture

```mermaid
flowchart LR
    subgraph clients [MCP clients]
        A[Agent or IDE]
        B[fpga_mcp.client<br/>demo, conformance tests]
        H[Harness adapter<br/>oracle and model agents]
    end

    subgraph server [fpga-mcp serve]
        T1[stdio<br/>newline-delimited JSON]
        T2[Streamable HTTP<br/>modern-only gate, Origin and Host checks,<br/>optional bearer-token validation]
        P[Official MCP SDK 2.3.0<br/>server/discover, tools, resources]
        X[Tasks extension<br/>tasks/get, update, cancel]
        V[Validation<br/>names, paths, option allow-lists]
        TL[Tools<br/>lint, simulate, synthesize,<br/>place_and_route, pack_bitstream,<br/>parse_report, summarize_waveform, prove]
        PR[Parsers<br/>SARIF, stat JSON, report JSON,<br/>log text, streaming VCD]
        R[Job runner<br/>argument vectors, rlimits, watchdog,<br/>seatbelt sandbox or one container per job]
    end

    subgraph disk [Workspace root on disk]
        W[ws_handle/ sources, build/, .jobs/ logs]
        K[.tasks/ one JSON file per task]
    end

    E[Verilator, Icarus Verilog, Yosys,<br/>nextpnr, icepack, SymbiYosys]

    A --> T1
    A --> T2
    B --> T1
    B --> T2
    H --> T1
    T1 --> P
    T2 --> P
    P --> X
    P --> V
    X --> V
    V --> TL
    TL --> R
    R --> E
    E --> W
    TL --> PR
    PR --> P
    X --> K
    P -- "log and file resources" --> W
```

A request carries everything needed to serve it: the protocol version and client
capabilities in `_meta`, and a workspace handle in the arguments. The server keeps nothing
in memory between requests, so the workspace root is the only state, and a second server
process on the same root can answer for the first.

## Quick start

Install the FPGA tools with the system package manager (macOS shown; one formula at a
time, since some pull large dependencies):

```sh
brew install icarus-verilog
brew install verilator
brew install yosys
brew install icestorm
brew install nextpnr-ice40
brew install sby          # optional, for the prove tool
```

On Debian or Ubuntu: `apt-get install yosys iverilog verilator nextpnr-ice40 fpga-icestorm`.

Then:

```sh
make setup                 # uv sync
uv run fpga-mcp doctor     # which tools the server can find
make demo                  # the transcript above
make check                 # ruff, mypy, pytest
uv run fpga-mcp serve      # stdio server; see docs/clients.md to connect a client
uv run fpga-mcp serve --transport http --port 8000
```

Client configuration for Claude Code and Claude Desktop is in
[`docs/clients.md`](docs/clients.md). Those two snippets are configuration only: neither
client was run in this build. The clients that were run against the server are this
repository's own client and the official SDK's `mcp.Client`, each over both transports.

To reproduce the numbers: `make measure` (reference designs and sizes) and `make harness`
(the suite through `evals run`; needs the sibling `agent-eval-harness` checked out next to
this repository). `make results` runs both.

### Tools

| Tool | Wraps | Returns |
| --- | --- | --- |
| `create_workspace`, `write_source`, `list_workspace` | the file system | a handle; a written file's size, hash and resource URI; a listing |
| `lint` | `verilator --lint-only -Wall` | clean or not, counts, first diagnostics with file, line, column, rule |
| `simulate` | `iverilog` and `vvp` | compiled, passed, finish time, failure lines, first failure time, VCD files |
| `synthesize` | Yosys `synth_ice40` or `synth_ecp5` | LUTs, flip-flops, carries, block RAMs, cell breakdown, netlist path |
| `place_and_route` | `nextpnr-ice40` or `nextpnr-ecp5` | fmax per clock, timing met, utilisation, critical paths, failing paths |
| `pack_bitstream` | `icepack` | bitstream path, size, SHA-256 |
| `summarize_waveform` | a streaming VCD parser written for this project | transitions of chosen signals in a time window |
| `parse_report` | the parsers alone | the same structures from a stored log or pasted text |
| `prove` | SymbiYosys with Yices | pass, fail or unknown; failing assertion, step, counter-example trace |

Every result has `ok`, `tool`, `job_id` and `log_uri`. The full log is the resource at
`log_uri`, never part of the result.

## Design decisions

The longer discussion, with the alternatives and what was verified in the protocol
documents, is in [`DESIGN.md`](DESIGN.md).

- **Typed results are the product.** Each tool returns a Pydantic model published as the
  tool's `outputSchema`. Where a tool can write a machine-readable report (Verilator
  SARIF, Yosys `stat -json`, nextpnr `--report`), the parser reads that and falls back to
  log text only when it must. Parser tests run over logs captured from the installed tools.
- **A failing design is a successful tool call.** A lint warning, a failed testbench or
  missed timing is `ok: true` with the finding in typed fields. `ok: false` with an error
  code means the tool could not do the job. A call to a tool that does not exist is a
  protocol error.
- **Explicit handles, no session.** `create_workspace` returns a handle and every other
  call passes it back, which is what the stateless revision of the protocol asks for.
- **No shell, ever.** Jobs are argument vectors. Module names, file names, devices and
  plusargs must match a pattern that cannot start with a dash; options come from an
  allow-list; every path is resolved and must stay inside the workspace.
- **Limits enforced twice.** `setrlimit` in a launcher just before `exec`, and a
  supervisor that watches wall-clock time, resident memory and output size and kills the
  process group. On macOS jobs also run in a seatbelt sandbox with no network and no
  writes outside the workspace; `--runner docker` runs each job in its own container.
- **Built on the official SDK, checked by a client that is not.** The conformance suite
  talks to a real server process through a hand-written client, so the two do not share a
  misreading of the specification. Where the SDK and the specification differ, the server
  follows the specification (see the limitations for the three places this came up).
- **Long jobs as tasks, stored on disk.** A client that declares the tasks extension gets
  a task for `place_and_route` and `prove`; a client that does not gets a blocking call
  with progress notifications. Task state is a file per task, so it survives the
  connection that created it.

## Limitations

Failure cases observed during this build, with what was done about each:

- **A testbench is a program.** Path confinement covers the arguments a model sends, not
  what a simulated design does: a testbench can call `$fopen` on any absolute path, and
  `` `include `` any readable file. The first sandbox profile blocked writes outside the
  workspace but a test showed an `` `include `` still reading a file from the system
  temporary directory. The profile now denies reads of user data directories and of other
  workspaces. It is a deny-list, not an allow-list: world-readable system files remain
  visible to a job. Without the seatbelt sandbox or the container runner, which is the
  case for the local runner on Linux, only the resource limits apply, and untrusted
  designs should be run with `--runner docker`.
- **The Docker runner has never executed a job here.** The Docker daemon was not running
  in this build. The container command line is unit-tested as an argument vector
  (`tests/test_docker_runner.py`); its two execution tests are skipped; the image in the
  `Dockerfile` has not been built.
- **The SDK answers an unknown tool with a tool error.** The specification makes it a
  protocol error, `-32602`. The conformance suite caught the difference and a small
  middleware now applies the specification's rule.
- **The SDK lets the first stdio request choose the protocol era for the connection.**
  With `--no-legacy-compat`, a client that opened with the old `initialize` handshake was
  correctly refused and then refused again when it retried with a `2026-07-28` request.
  The strict stdio mode now answers handshake-era requests itself, in front of the SDK,
  so the retry is served. Doing so uses one private attribute of the SDK, which is pinned.
- **The token verifier raised instead of refusing.** A token naming an elliptic-curve
  algorithm for an RSA key made PyJWT raise `TypeError`, which would have been a 500 and
  not a 401. The verifier now pins each key to the algorithm its JWK declares.
- **Structured is not always smaller.** For a short passing simulation the structured
  result is about twice the size of the log (table above).
- **SymbiYosys needed two repairs to run under the sandbox**: it opens an SQLite database
  that checks each ancestor directory, and it printed the server's absolute paths into its
  log. The sandbox now allows metadata reads on the workspace's ancestors, and logs are
  served with the workspace directory replaced by `<workspace>`.

Known gaps:

- ECP5: synthesis is tested; place-and-route is validated and assembled the same way as
  iCE40 but has never run here (no `nextpnr-ecp5` on this machine), and there is no ECP5
  bitstream packing tool.
- Timing figures are nextpnr's estimates for one seed. Nothing here programs a device.
- The evaluation suite's hidden testbench sits in each task's grader configuration. It is
  kept out of the trial directory and out of the model's prompt, but an agent running
  inside the harness process could read it. The scripted oracle does, by design.
- A submission may not call system tasks (`$display`, `$finish` and the rest): otherwise a
  design could print the pass line itself. This also rejects legitimate uses such as
  `$readmemh`.
- Authorisation is the resource-server half only: the server validates tokens against a
  JWKS file read at start-up. It does not fetch keys over the network, rotate them, or
  issue tokens. It was tested with keys generated in the test suite, not against a real
  authorisation server.
- Which protocol revision Claude Code and Claude Desktop send was not verified.
- `fpga_mcp/client.py` and `fpga_mcp/server.py` are over 400 lines each: the first holds
  two transports and the second registers eleven tools with their descriptions.

## Roadmap

Not built, in the order they would be:

1. Run the three model arms above and replace "not yet run" with measured figures.
2. Build the container image and run the two skipped Docker tests; make the container
   runner the default on Linux.
3. ECP5 place-and-route and `ecppack` on a machine that has them.
4. cocotb testbenches alongside Verilog ones.
5. The coding agent of the sibling `coding-agent-from-scratch` project using this server
   to write a module from a natural-language specification and iterate to timing closure.
6. Fetching the authorisation server's keys by URL with rotation.

## Credits and licences

This repository is MIT licensed ([`LICENSE`](LICENSE)). It contains no code copied from
another project. The reference designs, testbenches and evaluation tasks were written for
it. It runs these programs as separate processes and depends on these libraries:

| Component | Use | Licence |
| --- | --- | --- |
| Yosys, nextpnr, Project IceStorm, SymbiYosys | synthesis, place-and-route, bitstream, formal | ISC |
| Icarus Verilog | simulation | GPL-2.0-or-later |
| Verilator | lint | LGPL-3.0-only or Artistic-2.0 |
| Yices 2 | solver behind `prove` | GPL-3.0 |
| MCP Python SDK (`mcp` 2.3.0) | protocol implementation | MIT |
| Pydantic, PyJWT, PyYAML | models, token validation, suite files | MIT |
| psutil, uvicorn | process supervision, HTTP server | BSD-3-Clause |

## Part of a portfolio

This is one of eight repositories that form a single system, with the evaluation harness as
the spine. Each stands alone; cloned side by side, they connect.

| # | Repository | Role |
| --- | --- | --- |
| 1 | [agent-eval-harness](https://github.com/alpeshrocks/agent-eval-harness) | The spine: runs any agent on task suites and scores it with confidence intervals |
| 2 | [coding-agent-from-scratch](https://github.com/alpeshrocks/coding-agent-from-scratch) | Framework-free coding agent: loop, tools, sandbox, compaction |
| 3 | **fpga-toolchain-mcp** (this repository) | MCP server for lint, simulation, synthesis and place-and-route |
| 4 | [durable-agent-orchestrator](https://github.com/alpeshrocks/durable-agent-orchestrator) | Crash-safe multi-agent workflows with human gates |
| 5 | [pytorch-gpt-tool-calling](https://github.com/alpeshrocks/pytorch-gpt-tool-calling) | Transformer from scratch plus a tool-calling fine-tune |
| 6 | [agentic-rag-ablation-benchmark](https://github.com/alpeshrocks/agentic-rag-ablation-benchmark) | Agentic retrieval with a stage-by-stage ablation |
| 7 | [agent-memory-system](https://github.com/alpeshrocks/agent-memory-system) | Long-term memory with write, recall and forget policies |
| 8 | [prompt-injection-redteam-guardrails](https://github.com/alpeshrocks/prompt-injection-redteam-guardrails) | Prompt-injection evaluation suite and defence matrix |

Overview, master plan and shared engineering standards: [agentic-ai-portfolio-overview](https://github.com/alpeshrocks/agentic-ai-portfolio-overview).

This repository works on its own: `make setup && make check` needs no sibling. The
connection to the rest of the system is an optional extra that resolves sibling folders,
so clone them into the same parent directory:

```bash
git clone https://github.com/alpeshrocks/agent-eval-harness ../agent-eval-harness
uv sync --extra evals
```

The `integration` workflow does the same on GitHub: it checks the siblings out side by
side and runs the tests that go through the real harness. The interface between the
repositories is frozen in the harness's [CONTRACT.md](https://github.com/alpeshrocks/agent-eval-harness/blob/main/docs/CONTRACT.md).
