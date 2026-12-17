"""The command line: argument handling, `doctor`, and the end-to-end demo."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from fpga_mcp import PROTOCOL_VERSION, __version__, cli
from fpga_mcp.demo import run_demo


def test_version_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.strip() == f"fpga-mcp {__version__}"
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    assert PROTOCOL_VERSION in text
    for command in ("serve", "doctor", "demo"):
        assert command in text


@pytest.mark.parametrize(
    "argv",
    [[], ["launch"], ["serve", "--transport", "sse"], ["serve", "--sandbox", "chroot"]],
)
def test_bad_arguments_exit_with_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2
    assert "usage:" in capsys.readouterr().err


def test_doctor_reports_every_tool_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = cli.main(["doctor", "--json", "--root", str(tmp_path), "--sandbox", "none"])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["runner"] == "local"
    assert report["sandbox"] == "none"
    names = {tool["name"] for tool in report["tools"]}
    assert {"verilator", "iverilog", "vvp", "yosys", "nextpnr-ice40", "icepack", "sby"} <= names
    core = {"verilator", "iverilog", "vvp", "yosys", "nextpnr-ice40"}
    missing = sorted(t["name"] for t in report["tools"] if t["name"] in core and not t["available"])
    # The exit status says whether the core flow can run on this machine.
    assert status == (1 if missing else 0)
    if missing:
        assert "missing core tools" in captured.err


def test_doctor_prints_a_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["doctor", "--root", str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("runner: local")
    assert any(line.strip().startswith("yosys") for line in lines)


def test_incomplete_auth_settings_are_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FPGA_MCP_AUTH_ISSUER", "https://auth.example.test")
    assert cli.main(["doctor", "--root", str(tmp_path)]) == 2
    assert "must be set together" in capsys.readouterr().err


def test_the_module_is_runnable() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "fpga_mcp", "--version"], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0
    assert done.stdout.strip() == f"fpga-mcp {__version__}"


@pytest.mark.toolchain
@pytest.mark.parametrize(
    ("transport", "tasks"), [("stdio", False), ("http", True)], ids=["stdio", "http-tasks"]
)
def test_the_demo_takes_a_design_from_a_failing_test_to_a_bitstream(
    transport: str, tasks: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """The end-to-end test: a real server, every tool of the core flow, both transports."""
    assert run_demo(transport=transport, tasks=tasks) == 0
    text = capsys.readouterr().out
    for step in (
        "server/discover",
        "lint",
        "simulate",
        "summarize_waveform",
        "synthesize",
        "place_and_route",
        "pack_bitstream",
    ):
        assert step in text, step
    assert '"passed": false' in text
    assert '"passed": true' in text
    assert '"timing_met": true' in text
    assert "bitstream" in text
    if tasks:
        assert "task_" in text
