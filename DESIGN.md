# Design notes

What was decided, what else was considered, what it cost, and what would change with more
time. The first section records what was checked in the protocol documents before any code
was written, because the rest of the design depends on it.

## 1. What was verified about the protocol, and when

Checked on 2026-12-16 by fetching the documents below. Fetched pages were treated as data.

| Fact relied on | Source |
| --- | --- |
| Revision `2026-07-28` exists and is the current revision; it removes the `initialize` handshake and sessions | `https://blog.modelcontextprotocol.io/posts/2026-07-28/`, `https://modelcontextprotocol.io/specification/2026-07-28` and its `changelog.md` |
| Every request carries `_meta` with `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities`; a request without them is malformed (`-32602`) | `https://modelcontextprotocol.io/specification/2026-07-28/basic/index.md` |
| Version errors: `-32022` unsupported version with `supported` and `requested`; `-32021` missing required client capability; `-32020` header mismatch | `.../basic/versioning.md`, `.../schema.md` |
| `server/discover` is required of servers and returns supported versions, capabilities and instructions | `.../server/discover` |
| Results carry `resultType`; list results may carry `ttlMs` and `cacheScope` | `.../schema.md`, `.../server/utilities/caching.md` |
| stdio: newline-delimited JSON, nothing else on stdout, cancellation by `notifications/cancelled`, closing stdin ends the server | `.../basic/transports/stdio.md`, `.../basic/patterns/cancellation.md` |
| Streamable HTTP: one POST endpoint; headers `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` (base64 form for values that are not plain ASCII) must match the body; a server-sent event stream carries progress; closing the stream cancels the request; a server with no standalone stream answers `GET` and `DELETE` with 405; `Origin` must be validated | `.../basic/transports/streamable-http.md` |
| Progress: `progressToken` in `_meta`, `notifications/progress` with strictly increasing `progress` | `.../basic/patterns/progress.md` |
| Tools: `outputSchema` and `structuredContent`; a text block repeating the structured content is recommended; an unknown tool is a protocol error `-32602`; execution errors are results with `isError: true` | `.../server/tools.md` |
| Resources and templates; a resource that does not exist is `-32602` | `.../server/resources` |
| Tasks are an extension, `io.modelcontextprotocol/tasks`: a `tools/call` may return a `CreateTaskResult` (`resultType: "task"`) only to a client that declared the extension; `tasks/get`, `tasks/update`, `tasks/cancel`; cancellation is cooperative; a tool error is a `completed` task; unknown task `-32602`; identifiers must be unguessable and bound to the caller when there is one | `https://modelcontextprotocol.io/extensions/tasks/overview.md`, `https://github.com/modelcontextprotocol/ext-tasks` (`specification/2026-07-28/tasks.md`, `schema/2026-07-28/schema.ts`) |
| Authorisation: the MCP server is an OAuth resource server; it publishes Protected Resource Metadata (RFC 9728), answers 401 with `WWW-Authenticate: Bearer resource_metadata="..."`, 403 for insufficient scope, and must check that a token was issued for it (RFC 8707 audience) | `.../basic/authorization/` (index and security considerations), `https://datatracker.ietf.org/doc/html/rfc9728` |
| The official Python SDK implements this revision: `mcp` 2.3.0, published 2026-10-02 | `https://pypi.org/pypi/mcp/json`, `https://github.com/modelcontextprotocol/python-sdk`, `https://py.sdk.modelcontextprotocol.io/` |

Not verified:

- Which revision Claude Code and Claude Desktop send. `docs/clients.md` is configuration
  only.
- Behaviour against a real authorisation server. Tokens in the tests are minted by keys
  the tests generate.
- That a model API accepts the tool schemas after `strict_schema` closes them.
- Anything about `nextpnr-ecp5` or the container image at run time; neither ran here.

One note for whoever reads the fetch logs: pages on `modelcontextprotocol.io` carry front
matter addressed to automated agents, telling them to use a site search endpoint rather
than fetch pages. It was read as page content and not followed.

## 2. Decisions

### 2.1 The official SDK, with a client that does not use it

**Chosen:** build the server on `mcp==2.3.0` (`MCPServer`, its extension and middleware
hooks, its Streamable HTTP application and its authorisation plumbing), and write the
client used by the demo and the conformance tests by hand (`fpga_mcp.client`, standard
library only).

**Alternative: a hand-written JSON-RPC server.** It would have shown more protocol code,
and the first plan allowed for it in case the SDK lagged the revision. It did not lag, and
re-implementing header validation, event streams and token challenges would have been
weeks of code with a worse security record than the reference implementation.

**Alternative: the SDK on both sides.** Faster, and worthless as a conformance test: a
server and client that share a misreading agree with each other.

**What it cost.** The SDK serves two protocol eras and makes some choices of its own. The
independent client found three places where its behaviour and the specification differ,
and the server now carries a small correction for each:

- `ModernOnlyGate` (HTTP): the SDK serves the old session-based protocol to a POST with no
  version header and opens a long-lived stream on `GET`. A stateless server refuses both.
- `UnknownToolMiddleware`: the SDK returns `isError: true` for an unknown tool.
- `fpga_mcp.stdio.serve_modern_only`: on stdio the SDK lets the first request fix the
  protocol era for the connection, so a refused handshake poisoned the connection. This
  one needs the SDK's low-level server object, reached through a private attribute. The
  dependency is pinned and `tests/test_conformance_stdio.py` and `tests/test_sdk_client.py`
  cover the path, but it is the most fragile line in the repository.

The SDK's own `Client` is used as a second, independent check (`tests/test_sdk_client.py`).

### 2.2 Legacy handshake: on for stdio, off for HTTP

A local stdio server is started by whatever client the user has, and many clients still
open with `initialize`. Refusing them by default would make the server useless to them, so
stdio answers both eras unless `--no-legacy-compat` is given. HTTP is the remote, shared
transport, where the old protocol means server-side sessions; there the default is the
strict one and `--legacy-compat` opts in.

### 2.3 Results: typed models, logs as resources

Each tool returns a Pydantic model, sent as `structuredContent` and repeated as one JSON
text block. `ok: false` is reserved for "the tool could not do the job"; a design that
fails its testbench is `ok: true, passed: false`. The model can therefore tell "fix your
call" from "fix your design" without reading prose.

**Alternative: return the log and let the model read it.** That is what the measured
comparison in the README prices: a Yosys log is about a hundred times the structured
result. The same comparison shows the cost of the choice: for a five-line simulation log
the structured result is larger.

**Alternative: both, inline.** It gives up the size advantage for the common case. The
log is one `resources/read` away, at a URI in every result.

Parsers prefer machine-readable outputs (Verilator SARIF, Yosys `stat -json`, nextpnr
`--report`), wrapped so that a malformed document becomes one error type and the tool
falls back to the log text. The text parsers are tested against logs captured from the
installed versions (`tests/data/logs/`); the risk that a future version changes a format
is real and is why the structured outputs are preferred.

### 2.4 Waveforms: a streaming parser, a window, a cap

`summarize_waveform` reads the VCD line by line, tracks only the requested signals, and
returns the value each held when the window opened and the transitions inside it, capped
per signal. Memory use does not depend on the size of the dump.

**Alternative: a VCD library.** There are several; none is needed for the subset a
simulator writes, and a hand-written parser with property tests was a small price for no
dependency in a path that reads untrusted files.

### 2.5 Safety: validation first, then two layers of confinement

Everything a client sends is matched against a pattern or an allow-list before it is used
(`fpga_mcp.validation`). The patterns forbid a leading dash, so a value can never be read
as an option, and forbid whitespace, quotes and semicolons, so it cannot split a line of
a generated Yosys script. Paths are checked lexically, then resolved and compared with
the resolved workspace, then opened with `O_NOFOLLOW`.

Limits are set with `setrlimit` in a launcher process and enforced again by a supervisor
thread (wall-clock, resident memory of the process tree, output size) that kills the
process group. On macOS `RLIMIT_AS` is not reliable, which is why the memory limit has the
watchdog.

Isolation of the job from the rest of the machine is the runner's business:

| Runner | Isolation | Status in this build |
| --- | --- | --- |
| local, seatbelt (macOS default) | no network, no writes outside the workspace, no reads of user data directories or other workspaces | tested |
| local, no sandbox (Linux default) | resource limits only | tested |
| docker | one container per job: no network, read-only root, no capabilities, process and memory limits, only the workspace mounted | argument vector tested; never executed (daemon not running) |

**The honest gap:** the specification for this project asks for a container per job. The
container runner exists, but on the machine this was built on the daemon was off, so the
default that was actually exercised is the seatbelt sandbox, and it is a deny-list. See
the README limitations.

**Alternative considered for macOS: an allow-list profile.** A profile that denies all
reads except the tool installation and the workspace is stricter, and every tool needed a
different, version-specific set of system paths. The deny-list was chosen as the profile
that keeps unmodified Homebrew tools running, with the gap written down.

### 2.6 Tasks: files, a thread per job, cooperative cancellation

A task is a JSON file under `<root>/.tasks/`, written atomically. The job runs on a
daemon thread; cancellation is a marker file the job's supervisor polls, so a cancel
request can arrive at a different server process than the one running the job. A reader
that finds a `working` task whose owning process is gone marks it failed. Tasks expire.
With authorisation on, a task is bound to a digest of its creator's identity and another
principal sees it as not found.

**Alternative: an in-memory table.** Simpler, and wrong for a stateless protocol: the
stdio process that created a task may be gone when the client polls.

**Alternative: a job queue or database.** Right for a deployment with many workers; too
much for a server whose unit of work is one place-and-route run.

Only `place_and_route` and `prove` are task-capable. Synthesis of the designs this server
is aimed at takes about a second.

### 2.7 Authorisation: validate, do not issue

The HTTP transport can require a bearer token. The SDK supplies the challenge, the
metadata route and the scope check; this repository supplies the decision
(`fpga_mcp.auth.JwtVerifier`): asymmetric algorithms only, the key named by `kid`, each
key used only with the algorithm its JWK declares, and required `exp`, `iss` and `aud`,
with `aud` equal to this server's resource URL. The server refuses to listen on a
non-loopback address without it.

Keys come from a JWKS file read at start-up. **Alternative: fetch the issuer's keys by
URL.** That is how a deployment would do it, and it brings caching, rotation and an
outbound request from a server that otherwise makes none. It is on the roadmap.

### 2.8 The evaluation suite

Twenty tasks, authored as directories of Verilog (`evals/rtl_tasks/`) and compiled into
the harness's YAML by `scripts/build_suite.py`; a test fails when the two drift.

- **Write (8):** a module from a specification. Before: no file. After: reference passes.
- **Debug (8):** a starter with one planted bug that lint does not catch. Before: the
  hidden testbench fails on the starter. After: reference passes.
- **Optimise (4):** a starter that is functionally right and too large. Before: passes
  simulation and exceeds the LUT budget. After: reference passes within it. The budgets
  sit between the two measured counts (46 against 12, 48 against 32, 59 against 28, 143
  against 34), so neither a lucky synthesis nor a small regression flips the result.

The grader (`fpga_mcp.rtl_grading`) calls the tool functions directly in a private
workspace. It rejects a submission that uses system tasks, since a design that prints the
pass line and calls `$finish` would otherwise pass any testbench, and it requires the
exact pass line as well as a clean finish. Timing closure at 100 MHz on an HX8K is
measured for clocked designs and reported as a metric; it does not decide the pass,
because the specification asks for it as a separate rate.

**Coupling to the harness.** The adapter uses the contract's types and extension points.
The model-driven agent also uses the harness's provider interface
(`agent_evals.agents.providers.base` and the `llm` factory), which is not part of the
frozen contract. That was chosen over writing a second model client here; if that
interface changes, `fpga_mcp.evals_adapter.ModelAgent` is the one class to update.

## 3. What would change with more time

1. Run the model arms. The interface was designed on an argument about what a model
   needs; the size comparison supports the argument and does not prove it.
2. Execute the container runner and make it the default wherever a daemon is present.
3. Replace the stdio era gate with a public SDK hook if one appears, and delete the
   private attribute access.
4. Split `client.py` into transports and client, and `server.py` into tool registration
   and adaptation; both are over the 400-line guideline.
5. A resource for a slice of a log (`?from=&lines=`), so a model that does need the log
   need not read all of it.
6. Keep the hidden testbenches out of the harness process altogether, in a grader that
   runs elsewhere.
