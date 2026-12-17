"""Command line: `fpga-mcp serve`, `fpga-mcp doctor`, `fpga-mcp demo`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from fpga_mcp import PROTOCOL_VERSION, __version__
from fpga_mcp.config import Settings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fpga-mcp",
        description="MCP server for an open-source FPGA toolchain (protocol revision "
        f"{PROTOCOL_VERSION}).",
    )
    parser.add_argument("--version", action="version", version=f"fpga-mcp {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--root", type=Path, help="Directory that holds workspaces")
        sub.add_argument("--runner", choices=("local", "docker"), help="Where jobs run")
        sub.add_argument(
            "--sandbox",
            choices=("auto", "seatbelt", "none"),
            help="Local runner sandbox (auto: seatbelt on macOS, none elsewhere)",
        )

    serve = commands.add_parser("serve", help="Run the MCP server")
    common(serve)
    serve.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    serve.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    serve.add_argument("--port", type=int, default=8000, help="HTTP port")
    serve.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Extra Origin accepted by the HTTP transport; repeatable",
    )
    serve.add_argument(
        "--legacy-compat",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Also answer the pre-2026 initialize handshake (default: on for stdio, off for http)",
    )

    doctor = commands.add_parser("doctor", help="Report which FPGA tools are installed")
    common(doctor)
    doctor.add_argument("--json", action="store_true", help="Print the report as JSON")

    demo = commands.add_parser(
        "demo", help="Drive the server through a whole flow with the bundled counter"
    )
    demo.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    demo.add_argument("--tasks", action="store_true", help="Run place-and-route as a task")
    demo.add_argument("--keep", action="store_true", help="Keep the workspace directory")
    return parser


def _settings(arguments: argparse.Namespace) -> Settings:
    overrides: dict[str, object] = {}
    for name in ("root", "runner", "sandbox"):
        value = getattr(arguments, name, None)
        if value is not None:
            overrides[name] = value
    return Settings.from_env(None, **overrides)


def _serve(arguments: argparse.Namespace) -> int:
    # Imported here so `doctor` and `--help` start without loading the server.
    from fpga_mcp.server import build_server

    settings = _settings(arguments)
    if arguments.transport == "stdio":
        legacy = True if arguments.legacy_compat is None else arguments.legacy_compat
        # stdout carries the protocol; nothing else may be written to it.
        server = build_server(settings, legacy_compat=legacy)
        if legacy:
            server.run("stdio")
        else:
            import anyio

            from fpga_mcp.stdio import serve_modern_only

            anyio.run(serve_modern_only, server)
        return 0

    import uvicorn

    from fpga_mcp.http import LOOPBACK_HOSTS, build_http_app

    legacy = bool(arguments.legacy_compat)
    if arguments.host not in LOOPBACK_HOSTS and settings.auth is None:
        print(
            "refusing to listen on a non-loopback address without authorisation; "
            "set FPGA_MCP_AUTH_ISSUER, FPGA_MCP_AUTH_RESOURCE and FPGA_MCP_AUTH_JWKS",
            file=sys.stderr,
        )
        return 2
    app = build_http_app(
        build_server(settings, legacy_compat=legacy),
        host=arguments.host,
        port=arguments.port,
        allowed_origins=arguments.allowed_origin,
        legacy_compat=legacy,
    )
    uvicorn.run(app, host=arguments.host, port=arguments.port, log_level="warning")
    return 0


def _doctor(arguments: argparse.Namespace) -> int:
    from fpga_mcp.context import build_context
    from fpga_mcp.models import ToolchainReport

    context = build_context(_settings(arguments))
    report = ToolchainReport(
        tools=context.toolchain.report(),
        runner=context.runner.name,
        sandbox=context.runner.sandbox,
    )
    if arguments.json:
        print(report.model_dump_json(indent=2))
    else:
        print(f"runner: {report.runner}    sandbox: {report.sandbox}")
        for tool in report.tools:
            state = (tool.version or "found") if tool.available else "MISSING"
            print(f"  {tool.name:<16} {state:<14} {tool.path or ''}")
    needed = {"verilator", "iverilog", "vvp", "yosys", "nextpnr-ice40"}
    missing = sorted(
        tool.name for tool in report.tools if tool.name in needed and not tool.available
    )
    if missing:
        print(f"missing core tools: {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


def _demo(arguments: argparse.Namespace) -> int:
    from fpga_mcp.demo import run_demo

    return run_demo(transport=arguments.transport, tasks=arguments.tasks, keep=arguments.keep)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        if arguments.command == "serve":
            return _serve(arguments)
        if arguments.command == "doctor":
            return _doctor(arguments)
        return _demo(arguments)
    except (ValueError, OSError) as exc:
        print(f"fpga-mcp: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
