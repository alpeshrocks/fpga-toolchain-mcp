"""Produce every measured number quoted in the README, from real tool runs.

For each bundled reference design the script starts a real server over stdio
and takes the design through lint, simulation, synthesis and place-and-route.
It records what the flow reported (cells, maximum frequency, utilisation) and,
for every job, how large the structured result a model receives is next to the
tool's own log, which is what a server that returned raw output would send.

    uv run python scripts/measure.py            # writes results/*.json and results/summary.md

Token figures are estimates: one token per four characters. No tokeniser is
run, so they are comparable with each other and nothing more.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from fpga_mcp import PROTOCOL_VERSION, __version__
from fpga_mcp.client import McpClient, stdio_client
from fpga_mcp.rtl_flow import server_command

REPO = Path(__file__).resolve().parent.parent
RESULTS = REPO / "results"
DEVICE, PACKAGE, TARGET_MHZ = "hx1k", "tq144", 100.0
CHARS_PER_TOKEN = 4

DESIGNS: tuple[dict[str, Any], ...] = (
    {"name": "counter", "top": "counter", "signals": ["dut.count", "dut.wrap"]},
    {"name": "uart_tx", "top": "uart_tx", "signals": ["dut.tx", "dut.busy"]},
    {"name": "uart_rx", "top": "uart_rx", "signals": ["dut.rx", "dut.valid"]},
    {"name": "sync_fifo", "top": "sync_fifo", "signals": ["dut.full", "dut.empty"]},
)


def tokens(size: int) -> int:
    return round(size / CHARS_PER_TOKEN)


def source(name: str) -> str:
    return (resources.files("fpga_mcp.designs") / name).read_text(encoding="utf-8")


class Recorder:
    """Calls tools and keeps the size of each structured result and of its raw log."""

    def __init__(self, client: McpClient, design: str) -> None:
        self.client = client
        self.design = design
        self.sizes: list[dict[str, Any]] = []

    def call(self, tool: str, arguments: dict[str, Any], raw: str | None = None) -> dict[str, Any]:
        call = self.client.call_tool(tool, arguments, timeout=300)
        structured = call.structured
        if call.is_error:
            raise RuntimeError(f"{self.design}: {tool} failed: {structured.get('error')}")
        # The text block is what a model that does not read structured content is given.
        shown = "".join(block.get("text", "") for block in call.result["content"])
        log_uri = structured.get("log_uri")
        if raw is None and isinstance(log_uri, str):
            raw = self.client.read_text(log_uri)
        if raw is not None:
            structured_bytes, raw_bytes = len(shown.encode()), len(raw.encode())
            self.sizes.append(
                {
                    "design": self.design,
                    "tool": tool,
                    "structured_bytes": structured_bytes,
                    "raw_bytes": raw_bytes,
                    "structured_tokens_est": tokens(len(shown)),
                    "raw_tokens_est": tokens(len(raw)),
                    "ratio": round(raw_bytes / structured_bytes, 1),
                }
            )
        return structured


def measure_design(client: McpClient, design: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
    name, top = design["name"], design["top"]
    recorder = Recorder(client, name)
    workspace = client.call_tool("create_workspace", {"label": name}).structured["workspace"]
    for file in (f"{name}.v", f"{name}_tb.v"):
        client.call_tool(
            "write_source", {"workspace": workspace, "path": file, "content": source(file)}
        )
    common = {"workspace": workspace}
    lint = recorder.call("lint", {**common, "files": [f"{name}.v"], "top": top})
    simulation = recorder.call(
        "simulate", {**common, "files": [f"{name}.v", f"{name}_tb.v"], "top": f"{name}_tb"}
    )
    vcd = simulation["vcd_files"][0]
    vcd_text = client.read_text(f"fpga://workspace/{workspace}/files/{vcd}")
    recorder.call(
        "summarize_waveform",
        {
            **common,
            "vcd_file": vcd,
            "signals": design["signals"],
            "around": simulation["finish_time"] // 2,
            "before": 50_000,
            "after": 50_000,
        },
        raw=vcd_text,
    )
    synthesis = recorder.call("synthesize", {**common, "files": [f"{name}.v"], "top": top})
    routed = recorder.call(
        "place_and_route",
        {
            **common,
            "netlist": synthesis["netlist"],
            "device": DEVICE,
            "package": PACKAGE,
            "target_frequency_mhz": TARGET_MHZ,
        },
    )
    ecp5 = client.call_tool(
        "synthesize", {**common, "files": [f"{name}.v"], "top": top, "target": "ecp5"}
    ).structured
    cells = next(u for u in routed["utilisation"] if u["resource"] == "ICESTORM_LC")
    row = {
        "design": name,
        "lint_clean": lint["clean"],
        "simulation_passed": simulation["passed"],
        "ice40": {
            "luts": synthesis["luts"],
            "flip_flops": synthesis["flip_flops"],
            "carries": synthesis["carries"],
            "brams": synthesis.get("brams") or 0,
            "device": f"{DEVICE}-{PACKAGE}",
            "logic_cells_used": cells["used"],
            "logic_cells_available": cells["available"],
            "target_mhz": TARGET_MHZ,
            "fmax_mhz": routed["max_frequency_mhz"],
            "timing_met": routed["timing_met"],
        },
        "ecp5_synthesis": {
            "luts": ecp5["luts"],
            "flip_flops": ecp5["flip_flops"],
            "distributed_rams": ecp5.get("distributed_rams") or 0,
            "brams": ecp5.get("brams") or 0,
        },
    }
    return row, recorder.sizes


BREW_FORMULAE = (
    "verilator",
    "icarus-verilog",
    "yosys",
    "nextpnr-ice40",
    "icestorm",
    "sby",
    "yices2",
)


def homebrew_versions() -> dict[str, str]:
    """Package versions, for the tools that do not report one themselves."""
    brew = shutil.which("brew")
    if brew is None:
        return {}
    done = subprocess.run(
        [brew, "list", "--versions", *BREW_FORMULAE],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    versions = {}
    for line in done.stdout.splitlines():
        name, _, version = line.partition(" ")
        if version:
            versions[name] = version.split()[-1]
    return versions


def environment(client: McpClient) -> dict[str, Any]:
    report = json.loads(client.read_text("fpga://toolchain"))
    return {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "server": f"fpga-toolchain-mcp {__version__}",
        "protocol": PROTOCOL_VERSION,
        "transport": "stdio",
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "runner": report["runner"],
        "sandbox": report["sandbox"],
        "tools": {
            tool["name"]: tool["version"] or "installed, reports no version"
            for tool in report["tools"]
            if tool["available"]
        },
        "tools_not_installed": [tool["name"] for tool in report["tools"] if not tool["available"]],
        "homebrew_packages": homebrew_versions(),
    }


def table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def summary(env: dict[str, Any], designs: list[dict[str, Any]], sizes: list[dict[str, Any]]) -> str:
    design_rows = [
        [
            d["design"],
            d["ice40"]["luts"],
            d["ice40"]["flip_flops"],
            d["ice40"]["carries"],
            d["ice40"]["brams"],
            f"{d['ice40']['logic_cells_used']}/{d['ice40']['logic_cells_available']}",
            d["ice40"]["fmax_mhz"],
            "yes" if d["ice40"]["timing_met"] else "no",
            d["ecp5_synthesis"]["luts"],
            d["ecp5_synthesis"]["flip_flops"],
        ]
        for d in designs
    ]
    size_rows = [
        [
            s["design"],
            s["tool"],
            s["raw_bytes"],
            s["structured_bytes"],
            s["raw_tokens_est"],
            s["structured_tokens_est"],
            f"{s['ratio']}x",
        ]
        for s in sizes
    ]
    by_tool: dict[str, list[dict[str, Any]]] = {}
    for size in sizes:
        by_tool.setdefault(size["tool"], []).append(size)
    total_rows = []
    for tool, entries in by_tool.items():
        raw = sum(e["raw_bytes"] for e in entries)
        shown = sum(e["structured_bytes"] for e in entries)
        total_rows.append([tool, len(entries), raw, shown, f"{raw / shown:.1f}x"])
    raw_all = sum(s["raw_bytes"] for s in sizes)
    shown_all = sum(s["structured_bytes"] for s in sizes)
    total_rows.append(["all", len(sizes), raw_all, shown_all, f"{raw_all / shown_all:.1f}x"])
    versions = ", ".join(f"{name} {version}" for name, version in env["tools"].items())
    packages = ", ".join(f"{name} {version}" for name, version in env["homebrew_packages"].items())
    missing = ", ".join(env["tools_not_installed"]) or "none"
    return (
        "\n\n".join(
            [
                "# Measured results",
                f"Generated by `scripts/measure.py` on {env['measured_at']} through a real server "
                f"over {env['transport']} ({env['server']}, protocol {env['protocol']}), on "
                f"{env['platform']}, runner `{env['runner']}`, sandbox `{env['sandbox']}`. "
                f"Tools as reported by the server: {versions}. Not installed: {missing}. "
                f"Homebrew packages: {packages or 'not a Homebrew install'}.",
                "## Reference designs",
                "Measured. iCE40 figures are Yosys `synth_ice40` cell counts and nextpnr "
                f"results for an {DEVICE.upper()} in a {PACKAGE.upper()} package, seed 1, "
                f"constrained to {TARGET_MHZ:g} MHz, pins placed automatically. ECP5 figures are "
                "Yosys `synth_ecp5` cell counts only; no ECP5 place-and-route was run.",
                table(
                    [
                        "Design",
                        "LUTs",
                        "FFs",
                        "Carries",
                        "BRAMs",
                        "Logic cells",
                        "fmax (MHz)",
                        "Timing met",
                        "ECP5 LUTs",
                        "ECP5 FFs",
                    ],
                    design_rows,
                ),
                "## Structured result size against the raw log",
                "Measured. `Raw` is the tool's complete log (for `summarize_waveform`, the VCD "
                "file) as a server returning raw output would send it. `Structured` is the JSON "
                "text block this server returns for the same job. Token columns are estimates at "
                f"{CHARS_PER_TOKEN} characters per token; no tokeniser was run.",
                table(
                    [
                        "Design",
                        "Tool",
                        "Raw bytes",
                        "Structured bytes",
                        "Raw tokens (est.)",
                        "Structured tokens (est.)",
                        "Raw / structured",
                    ],
                    size_rows,
                ),
                "### Totals by tool",
                table(
                    ["Tool", "Jobs", "Raw bytes", "Structured bytes", "Raw / structured"],
                    total_rows,
                ),
            ]
        )
        + "\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS, help="Directory for the artefacts")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    designs: list[dict[str, Any]] = []
    sizes: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="fpga-measure-") as root:
        client = stdio_client(server_command(Path(root)), timeout=300)
        try:
            env = environment(client)
            for design in DESIGNS:
                row, measured = measure_design(client, design)
                designs.append(row)
                sizes.extend(measured)
                print(f"measured {design['name']}", file=sys.stderr)
        finally:
            client.close()
    (args.out / "environment.json").write_text(json.dumps(env, indent=2) + "\n")
    (args.out / "designs.json").write_text(json.dumps(designs, indent=2) + "\n")
    (args.out / "result_sizes.json").write_text(json.dumps(sizes, indent=2) + "\n")
    (args.out / "summary.md").write_text(summary(env, designs, sizes))
    print(f"wrote {args.out / 'summary.md'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
