# Connecting an MCP client

The server speaks protocol revision `2026-07-28` over stdio and Streamable HTTP.

## What was tested, and what is configuration only

| Client | Transport | Status |
| --- | --- | --- |
| `fpga_mcp.client` (this repository, hand-written, shares no code with the SDK) | stdio and HTTP | Tested: `tests/test_conformance*.py`, `tests/test_auth.py`, `fpga-mcp demo` |
| Official MCP Python SDK `mcp.Client` 2.3.0 | stdio and HTTP | Tested: `tests/test_sdk_client.py` |
| Claude Code | stdio | Configuration below; not run in this build |
| Claude Desktop | stdio | Configuration below; not run in this build |

The two Claude clients were not available to this build, so nothing here claims they were
exercised. It was also not verified which protocol revision each of them sends. That matters
less than it sounds: on stdio the server answers the older `initialize` handshake as well as
the `2026-07-28` envelope unless it is started with `--no-legacy-compat`, so a client of either
generation can connect.

In every snippet, replace `/absolute/path/to/fpga-toolchain-mcp` with the location of this
repository. The FPGA tools must be on the `PATH` the client gives the server; a desktop
application often starts with a shorter `PATH` than a terminal, which is why the snippets set
it. `fpga-mcp doctor` prints what the server can find.

## Claude Code

Project scope, in `.mcp.json` at the root of the project that will use the server:

```json
{
  "mcpServers": {
    "fpga": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/fpga-toolchain-mcp", "fpga-mcp", "serve"],
      "env": {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "FPGA_MCP_ROOT": "/absolute/path/to/a/workspace/root"
      }
    }
  }
}
```

The same registration from the command line:

```sh
claude mcp add fpga -- uv run --directory /absolute/path/to/fpga-toolchain-mcp fpga-mcp serve
```

For the HTTP transport, start the server yourself and point the client at it:

```sh
uv run fpga-mcp serve --transport http --port 8000
```

```json
{
  "mcpServers": {
    "fpga": { "type": "http", "url": "http://127.0.0.1:8000/mcp" }
  }
}
```

## Claude Desktop

In `claude_desktop_config.json` (on macOS under
`~/Library/Application Support/Claude/`), then restart the application:

```json
{
  "mcpServers": {
    "fpga": {
      "command": "/opt/homebrew/bin/uv",
      "args": ["run", "--directory", "/absolute/path/to/fpga-toolchain-mcp", "fpga-mcp", "serve"],
      "env": {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
      }
    }
  }
}
```

## Any other client

- **stdio**: run `fpga-mcp serve`. Messages are newline-delimited JSON on stdin and stdout;
  nothing else is written to stdout, and closing stdin ends the server.
- **HTTP**: `POST http://127.0.0.1:8000/mcp` with `MCP-Protocol-Version: 2026-07-28`,
  `Mcp-Method`, and `Mcp-Name` where the method has a name. `GET` and `DELETE` answer 405.
  The server refuses to listen on a non-loopback address unless authorisation is configured
  (`FPGA_MCP_AUTH_ISSUER`, `FPGA_MCP_AUTH_RESOURCE`, `FPGA_MCP_AUTH_JWKS`).
- **Long jobs**: a client that declares the `io.modelcontextprotocol/tasks` extension gets a
  task back from `place_and_route` and `prove` and polls `tasks/get`. A client that does not
  gets a blocking call with progress notifications.

## Tool names a client will see

`create_workspace`, `write_source`, `list_workspace`, `lint`, `simulate`, `synthesize`,
`place_and_route`, `pack_bitstream`, `parse_report`, `summarize_waveform`, `prove`.
