# Specification: fpga-toolchain-mcp

## 1. Purpose

A Model Context Protocol (MCP) server that lets any MCP-capable agent lint,
simulate, synthesise, place-and-route and (for iCE40) pack Verilog designs using
open-source tools only. The server is the interface layer: it turns sprawling
tool logs into small, typed, validated results that a model can act on, and it
treats every argument a model sends as untrusted input.

## 2. Scope

In scope:

- MCP protocol revision `2026-07-28` (stateless, per-request metadata,
  `server/discover`, Streamable HTTP, tasks extension), served through the
  official Python SDK, over stdio and Streamable HTTP.
- Tools wrapping Verilator, Icarus Verilog, Yosys, nextpnr, IceStorm and
  SymbiYosys, each returning a Pydantic-validated structured result.
- A hand-written streaming VCD parser and waveform summary tool.
- A sandboxed job runner (argument vectors, option allow-lists, path
  confinement, CPU, memory, output, file-size and wall-clock limits), with a
  container runner for deployments that have Docker.
- Reference designs written for this repository (counter, UART transmitter and
  receiver, synchronous FIFO) with self-checking testbenches.
- An RTL evaluation suite of 20 tasks in the portfolio harness format, an
  oracle-style harness agent that works through the server over stdio, and
  measured synthesis, place-and-route and interface-size figures.

Out of scope (see the README roadmap):

- Any vendor-proprietary tool, device database or design. Only open-source
  tools and designs written for this repository are used.
- cocotb testbenches, and the Project 2 agent demo, which need a model.
- ECP5 place-and-route on machines where `nextpnr-ecp5` is not installed. ECP5
  synthesis is supported everywhere Yosys is.
- Acting as an OAuth authorisation server. The server is a resource server
  only.

## 3. Functional requirements

| ID | Requirement |
| --- | --- |
| FR-1 | `create_workspace` returns an opaque handle that maps to a directory under a configured root. No other server state identifies a project; every later call passes the handle back. |
| FR-2 | `write_source` writes a UTF-8 text file into a workspace; `list_workspace` lists files with sizes. File names are validated and confined to the workspace. |
| FR-3 | `lint` runs `verilator --lint-only` and returns the error and warning counts and the first N diagnostics, each with file, line, column, severity, code and message. |
| FR-4 | `simulate` compiles with `iverilog`, runs with `vvp`, and returns pass or fail, the simulated finish time, assertion and error lines, compile diagnostics, whether a limit stopped the run, and the VCD file the testbench produced. |
| FR-5 | `synthesize` runs Yosys for iCE40 or ECP5 and returns cell counts (LUTs, flip-flops, carry cells, block RAMs), wire and cell totals, and diagnostics, read from `stat -json`. |
| FR-6 | `place_and_route` runs nextpnr and returns maximum frequency per clock, whether timing constraints were met, utilisation per resource, and the worst paths, read from `--report` JSON. |
| FR-7 | `pack_bitstream` runs `icepack` on a routed iCE40 design and returns the bitstream path, size and SHA-256. |
| FR-8 | `parse_report` parses a stored job log, or raw text supplied by the caller, into the same structured form (Verilator, Icarus, Yosys, nextpnr, SymbiYosys). |
| FR-9 | `summarize_waveform` reads a VCD with a streaming parser and returns the transitions of selected signals in a window around a time, with the value of each signal at the start of the window, without loading the whole dump. |
| FR-10 | `prove` runs SymbiYosys bounded model checking when `sby` and a solver are present, and returns pass, fail or unknown with the failing assertion and the counter-example trace file. |
| FR-11 | Every tool result is validated against a declared output schema and carries a `log_uri`. The full log is served as an MCP resource (`fpga://workspace/{handle}/logs/{job}`), never inline. |
| FR-12 | Errors a model must act on (bad argument, missing tool, failed compile, limit exceeded) are returned as structured results with `ok: false` and an error code, not raised as protocol errors. A call to a tool that does not exist is a protocol error (`-32602`), as the specification requires. |
| FR-13 | The server implements `server/discover`, per-request `_meta` validation, `resultType`, caching hints, and both transports of the `2026-07-28` revision, and rejects unsupported versions with `-32022`. |
| FR-14 | When the client declares the `io.modelcontextprotocol/tasks` extension, `place_and_route` and `prove` return a task handle; `tasks/get`, `tasks/update` and `tasks/cancel` are served, with status messages for progress and cooperative cancellation that stops the job. |
| FR-15 | When the client does not declare the extension, the same tools run inline and send `notifications/progress` if a progress token was supplied. |
| FR-16 | Over HTTP the server can run as an OAuth 2.1 resource server: bearer JWT validation (signature, issuer, audience, expiry, scope), protected-resource metadata, and `WWW-Authenticate` challenges. |
| FR-17 | An example client drives the server over stdio from Verilog source through lint, simulation, synthesis, place-and-route and bitstream packing, and its transcript is captured to `docs/demo.txt`. |
| FR-18 | A harness adapter runs the RTL suite through `evals run`, applying each task's reference solution through the server over stdio. |

## 4. Non-functional requirements

| ID | Requirement |
| --- | --- |
| NFR-1 | Safety: subprocesses are started from argument vectors only. No shell. Model-supplied values never become options: names are matched against a regular expression, options against an allow-list, and file arguments are passed after validation as paths inside the workspace. |
| NFR-2 | Confinement: every path is resolved (following symbolic links) and must stay inside its workspace. Handles are validated before any file system access. |
| NFR-3 | Limits per job: CPU seconds, wall-clock seconds, resident memory, per-file size and captured output size. A job that exceeds a limit is killed with its process group and reported as such. |
| NFR-4 | Statelessness: no request depends on an earlier request on the same connection. Workspaces and tasks are identified by handles and live on disk under the root, so any server process sharing the root can serve them. |
| NFR-5 | Quality gates: `ruff check`, `ruff format --check`, `mypy --strict` over `src/`, and `pytest`. Tests that need the FPGA tools are marked `toolchain`; Docker tests `docker`; harness tests `integration`. All skip cleanly. |
| NFR-6 | Results integrity: every number in the README is produced by `make results` and stored under `results/`. Real-model figures are reported as not yet run. |
| NFR-7 | Python 3.12, typed, Pydantic v2 at every boundary, `logging` only (stdout belongs to the stdio transport). |

## 5. Interfaces

### 5.1 MCP tools

| Tool | Arguments | Result model |
| --- | --- | --- |
| `create_workspace` | `label?` | `WorkspaceInfo` |
| `write_source` | `workspace`, `path`, `content` | `WriteResult` |
| `list_workspace` | `workspace` | `WorkspaceListing` |
| `lint` | `workspace`, `files`, `top?`, `max_diagnostics?` | `LintResult` |
| `simulate` | `workspace`, `files`, `top`, `plusargs?`, `max_diagnostics?` | `SimulationResult` |
| `synthesize` | `workspace`, `files`, `top`, `target`, `max_diagnostics?` | `SynthesisResult` |
| `place_and_route` | `workspace`, `netlist`, `device`, `package`, `target?`, `constraints?`, `target_frequency_mhz?`, `seed?` | `PlaceRouteResult` |
| `pack_bitstream` | `workspace`, `routed_design` | `BitstreamResult` |
| `parse_report` | `source_tool`, `workspace?`, `job?`, `text?`, `max_diagnostics?` | `ParsedReport` |
| `summarize_waveform` | `workspace`, `vcd_file`, `signals`, `around`, `before?`, `after?`, `max_transitions?` | `WaveformSummary` |
| `prove` | `workspace`, `files`, `top`, `depth?`, `mode?` | `ProofResult` |

`write_source` accepts the extensions `.v`, `.sv`, `.vh`, `.svh`, `.pcf`, `.lpf`, `.hex`,
`.mem`, `.txt` and `.md`.

### 5.2 MCP resources

- `fpga://workspace/{workspace}/logs/{job}`: full captured log of a job, with the server's
  own directory replaced by `<workspace>`.
- `fpga://workspace/{workspace}/files/{+path}`: a file in a workspace (text, or bytes for a
  bitstream under `build/`), up to 8 MB.
- `fpga://toolchain`: detected tools and versions, the runner and the sandbox.

### 5.3 Command line

```text
fpga-mcp serve  [--transport stdio|http] [--host H] [--port P] [--root DIR]
                [--runner local|docker] [--sandbox auto|seatbelt|none]
                [--allowed-origin ORIGIN]... [--legacy-compat | --no-legacy-compat]
fpga-mcp doctor [--json] [--root DIR] [--runner ...] [--sandbox ...]
fpga-mcp demo   [--transport stdio|http] [--tasks] [--keep]
```

The legacy `initialize` handshake is answered by default on stdio and refused by default
on HTTP. `serve --transport http` refuses a non-loopback `--host` unless authorisation is
configured.

### 5.4 Environment

`FPGA_MCP_ROOT`, `FPGA_MCP_RUNNER`, `FPGA_MCP_SANDBOX`, `FPGA_MCP_DOCKER_IMAGE`, the limit variables
`FPGA_MCP_CPU_SECONDS`, `FPGA_MCP_WALL_SECONDS`, `FPGA_MCP_MEMORY_MB`,
`FPGA_MCP_OUTPUT_KB`, `FPGA_MCP_FILE_MB`, and for HTTP authorisation
`FPGA_MCP_AUTH_ISSUER`, `FPGA_MCP_AUTH_RESOURCE`, `FPGA_MCP_AUTH_JWKS`,
`FPGA_MCP_AUTH_SCOPES`. See `.env.example`.

## 6. Data models

All results derive from `ToolResult`:

```text
ToolResult       ok, error?: {code, message}, tool, job_id?, log_uri?, duration_s?,
                 exit_code?, limit_hit?: cpu|wall|memory|output|file_size, cancelled
Diagnostic       severity: error|warning|info, message, file?, line?, column?, code?
WorkspaceInfo    + workspace, label?
WriteResult      + workspace, path, bytes_written, sha256, uri
WorkspaceListing + workspace, files[{path, size_bytes}], truncated
LintResult       + clean, errors, warnings, diagnostics[], truncated
SimulationResult + compiled, passed, finished, finish_time?, time_unit?, failures[],
                 failure_count, first_failure_time?, diagnostics[], vcd_files[], output_tail[]
SynthesisResult  + target, top, luts, flip_flops, carries, brams, dsps, distributed_rams,
                 cells, wires, wire_bits, cell_breakdown{}, netlist?, warnings,
                 diagnostics[], truncated
PlaceRouteResult + target, device, package, timing_met?, max_frequency_mhz?,
                 clocks[{clock, fmax_mhz, constraint_mhz?, met?, slack_ns?}],
                 utilisation[{resource, used, available, percent}],
                 critical_paths[{from_clock, to_clock, start, end, delay_ns, logic_ns,
                 routing_ns, hops, source?}], failing_paths, routed_design?, report?,
                 warnings, diagnostics[]
BitstreamResult  + bitstream, size_bytes, sha256
WaveformSummary  + vcd, timescale, end_time, window_start, window_end,
                 signals[{name, width, initial_value?, transitions[{time, value}], truncated}],
                 unknown_signals[], available_signals[], vcd_bytes
ProofResult      + status: pass|fail|unknown|error, mode, depth, engine, failed_assertion?,
                 failed_at?, failed_step?, trace?, diagnostics[]
ParsedReport     + source_tool, source_bytes, errors, warnings, diagnostics[], truncated,
                 simulation?, clocks[], utilisation[], cell_breakdown{}, proof?
```

The source of truth is `src/fpga_mcp/models.py`; each tool publishes its model as
`outputSchema`.

Task state (tasks extension) is stored as one JSON file per task under
`<root>/.tasks/`.

## 7. Acceptance tests mapped to "Done when"

| "Done when" clause | Acceptance test in this build |
| --- | --- |
| Installs with one command | `make setup` (`uv sync`), then `uv run fpga-mcp doctor`. The FPGA tools themselves come from the system package manager |
| Passes its conformance tests | `tests/test_conformance.py` (both transports), `tests/test_conformance_stdio.py`, `tests/test_conformance_http.py`: a real server process driven with hand-built JSON-RPC, checked against the revision cited in `DESIGN.md` |
| Works in at least two MCP clients | Tested: the hand-written client in `fpga_mcp.client` and the official SDK `mcp.Client` (`tests/test_sdk_client.py`), each over stdio and HTTP. Claude Code and Claude Desktop are documented in `docs/clients.md` as configuration only |
| Recorded session from specification to routed bitstream | `make demo` runs the demo client through lint, simulate, synthesise, place-and-route and `icepack`; transcript in `docs/demo.txt`. The driver is a script, not a model, and is labelled as such |
| Unit tests per tool against counter, UART and FIFO | `tests/test_tools.py` (marked `toolchain`) |
| Evaluation suite through the harness | `evals/suites/rtl` with 20 tasks; `tests/test_rtl_suite.py` proves each fails before and passes after; `make harness` runs it through `evals run` |
