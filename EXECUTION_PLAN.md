# Execution plan: fpga-toolchain-mcp

Status values: `done`, `partial` (with the reason), `not done` (with the reason).
The status column is filled in at the end of the build from what actually exists.

## Milestones

| # | Milestone | Deliverables | Verification command | Status |
| --- | --- | --- | --- | --- |
| 0 | Protocol research | Verified reading of the `2026-07-28` revision, the tasks extension and the official Python SDK; decision recorded in `DESIGN.md` section 1 | `uv run pytest tests/test_conformance.py tests/test_conformance_stdio.py tests/test_conformance_http.py -q` | done |
| 1 | Toolchain | Homebrew installs of Yosys, Icarus Verilog, Verilator, IceStorm, nextpnr-ice40, SymbiYosys; `fpga-mcp doctor` | `uv run fpga-mcp doctor` | partial: `nextpnr-ecp5` and `ecppack` have no Homebrew formula and are not installed |
| 2 | Scaffold | `pyproject.toml`, lock file, ruff, mypy strict, pytest markers, Makefile, CI, Dockerfile, pre-commit | `make check` | partial: the gates pass; the Docker image and the CI workflow were written and not run (no daemon, no remote) |
| 3 | Safety core | Validation, workspace store, job runner with limits, seatbelt sandbox, Docker runner | `uv run pytest tests/test_validation.py tests/test_workspace.py tests/test_runner.py tests/test_docker_runner.py -q` | partial: the Docker runner is tested as an argument vector only; its 2 execution tests skip because the daemon is not running |
| 4 | Parsers | Verilator, Icarus, Yosys, nextpnr, SymbiYosys log and JSON parsers; streaming VCD parser; tests over captured real logs | `uv run pytest tests/test_parsers.py tests/test_vcd.py -q` | done |
| 5 | Reference designs | Counter, UART transmitter, UART receiver, synchronous FIFO, each with a self-checking testbench | `uv run python scripts/measure.py` | done |
| 6 | Tools | Workspace tools, `lint`, `simulate`, `synthesize`, `place_and_route`, `pack_bitstream`, `parse_report`, `summarize_waveform` | `uv run pytest tests/test_tools.py -q` | partial: ECP5 synthesis is tested; ECP5 place-and-route is tested only up to the argument vector |
| 7 | Server and transports | MCP server on the official SDK, log and file resources, stdio and Streamable HTTP, modern-only gates, conformance suite, second client | `uv run pytest tests/test_server.py tests/test_conformance.py tests/test_conformance_stdio.py tests/test_conformance_http.py tests/test_sdk_client.py -q` | done |
| 8 | Stretch: tasks | Tasks extension for `place_and_route` and `prove`: creation, polling, status messages, cancellation, expiry, owner binding | `uv run pytest tests/test_tasks.py tests/test_conformance.py -q -k task` | done |
| 9 | Stretch: formal | `prove` tool over SymbiYosys | `uv run pytest tests/test_tools.py -q -k prove` | done |
| 10 | Stretch: authorisation | Resource-server side for HTTP: JWT validation, protected-resource metadata, challenges | `uv run pytest tests/test_auth.py -q` | done for the resource-server half, with keys from a file; not tested against a real authorisation server |
| 11 | Demo client | `fpga_mcp.client`, `fpga-mcp demo`, transcript in `docs/demo.txt`, client configuration snippets | `make demo` | partial: demo and transcript done; the Claude Code and Claude Desktop snippets in `docs/clients.md` are configuration only and were not run |
| 12 | Evaluation suite | 20 RTL tasks with hidden testbenches and reference solutions; fail-before and pass-after test | `uv run pytest tests/test_rtl_suite.py -q` | done |
| 13 | Measured results | Synthesis and place-and-route figures per design; structured-versus-raw size comparison | `make measure` | done; token figures are estimates at four characters per token |
| 14 | Harness integration | Adapter agents over stdio, custom check, run through `evals run`, summaries under `results/harness/` | `make harness` | partial: the scripted oracle and `noop` runs are done and measured; the three model arms are implemented, tested against a scripted provider, and not yet run (no API key) |
| 15 | Documentation | `README.md`, `DESIGN.md`, `SPEC.md` reconciled with the code, this plan updated | `make check` | done |

Stretch features left out, never stubbed: cocotb testbenches, and the demo with the
Project 2 coding agent. Both are in the README roadmap.

Final gate results for this build: `uv run ruff check .` passed; `uv run ruff format
--check .` reported 67 files already formatted; `uv run mypy` found no issues in 38 source
files; `uv run pytest` gave 493 passed and 2 skipped.

## Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| The named protocol revision cannot be fetched, or the official SDK does not implement it | Fetch the specification pages first and record URLs and date. If the SDK lags, write a small JSON-RPC layer by hand. Record the outcome in `DESIGN.md` |
| A tool is not available from Homebrew (nextpnr is not in core under that name; ECP5 place-and-route has no formula) | Install what exists, detect tools at run time, return a structured `tool_missing` error, mark tests `toolchain`, and report the gap |
| Memory limits are not enforceable with `setrlimit` on macOS | Apply `RLIMIT_AS` where the platform accepts it and add a resident-set watchdog that kills the process group |
| Log formats differ between tool versions | Prefer machine-readable outputs (`stat -json`, `--report`); keep text parsers tolerant; test against logs captured from the installed versions and record those versions |
| A runaway simulation ties up the shared machine | Wall-clock and CPU limits are on by default and covered by a test with a testbench that never finishes |
| The harness is not ready when this build reaches integration | Adapter imports are guarded; the test is marked `integration`; poll for `.contract-ready` as the common brief specifies |
| Docker daemon is not running | The container runner is implemented and unit-tested at the argument-vector level; execution tests are marked `docker` |
| Background tasks outlive a stdio process | Task state is stored on disk with a time-to-live; a reader marks a `working` task whose server process is gone as failed, and running jobs are cancelled when the server shuts down |

## Risks that materialised

| Risk | What happened |
| --- | --- |
| A tool is not available from Homebrew | `nextpnr-ecp5` and `ecppack` are not; ECP5 place-and-route is untested at run time. `brew install icestorm` also relinked the unversioned `python3` to Python 3.15, which was restored by hand |
| The SDK differs from the specification | Three differences were found by the conformance suite and corrected in the server: the unknown-tool error, dual-era HTTP, and stdio era locking (`DESIGN.md` section 2.1) |
| Docker daemon is not running | As expected; the container runner and the image are untested at run time |
| Sandbox gaps | A test showed a testbench reading a file outside its workspace through `` `include ``; the seatbelt profile was tightened and the remaining gap is documented |
