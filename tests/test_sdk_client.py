"""A second, independent client: the official SDK's `Client`, on both transports.

The conformance tests use this project's own client. These tests show that a
client written by someone else, with its own reading of the specification,
reaches the same server and gets the same answers.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from fpga_mcp import PROTOCOL_VERSION
from fpga_mcp.server import TOOL_NAMES
from tests.conftest import design


def stdio_parameters(root: Path, *extra: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable, args=["-m", "fpga_mcp", "serve", "--root", str(root), *extra]
    )


async def exercise(client: Client) -> dict[str, Any]:
    """The same short session for either transport."""
    assert client.protocol_version == PROTOCOL_VERSION
    assert client.server_info is not None
    assert client.server_info.name == "fpga-toolchain-mcp"
    assert "create_workspace" in (client.instructions or "")

    listed = await client.list_tools()
    assert [tool.name for tool in listed.tools] == list(TOOL_NAMES)
    assert all(tool.output_schema is not None for tool in listed.tools)

    created = await client.call_tool("create_workspace", {"label": "sdk"})
    assert created.is_error is False
    assert created.structured_content is not None
    workspace = created.structured_content["workspace"]

    written = await client.call_tool(
        "write_source",
        {"workspace": workspace, "path": "counter.v", "content": design("counter.v")},
    )
    assert written.structured_content is not None
    read_back = await client.read_resource(written.structured_content["uri"])
    assert read_back.contents[0].text == design("counter.v")  # type: ignore[union-attr]

    refused = await client.call_tool("lint", {"workspace": workspace, "files": ["../x.v"]})
    assert refused.is_error is True
    assert refused.structured_content is not None
    assert refused.structured_content["error"]["code"] == "invalid_path"

    templates = await client.list_resource_templates()
    assert len(templates.resource_templates) == 2
    return {"workspace": workspace}


async def test_the_sdk_client_over_stdio(tmp_path: Path) -> None:
    async with Client(stdio_parameters(tmp_path / "root")) as client:
        await exercise(client)


async def test_the_sdk_client_over_stdio_against_a_strict_server(tmp_path: Path) -> None:
    async with Client(stdio_parameters(tmp_path / "root", "--no-legacy-compat")) as client:
        await exercise(client)


async def test_the_sdk_client_over_http(http_url: str) -> None:
    async with Client(http_url) as client:
        await exercise(client)


@pytest.mark.toolchain
async def test_the_sdk_client_runs_the_flow_and_receives_progress(tmp_path: Path) -> None:
    updates: list[tuple[float, float | None, str | None]] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        updates.append((progress, total, message))

    async with Client(stdio_parameters(tmp_path / "root")) as client:
        workspace = (await exercise(client))["workspace"]
        await client.call_tool(
            "write_source",
            {"workspace": workspace, "path": "counter_tb.v", "content": design("counter_tb.v")},
        )
        simulated = await client.call_tool(
            "simulate",
            {"workspace": workspace, "files": ["counter.v", "counter_tb.v"], "top": "counter_tb"},
        )
        assert simulated.structured_content is not None
        assert simulated.structured_content["passed"] is True
        synthesised = await client.call_tool(
            "synthesize", {"workspace": workspace, "files": ["counter.v"], "top": "counter"}
        )
        assert synthesised.structured_content is not None
        routed = await client.call_tool(
            "place_and_route",
            {
                "workspace": workspace,
                "netlist": synthesised.structured_content["netlist"],
                "device": "hx1k",
                "package": "tq144",
                "target_frequency_mhz": 100,
            },
            progress_callback=on_progress,
        )
        assert routed.structured_content is not None
        assert routed.structured_content["timing_met"] is True
        log = await client.read_resource(routed.structured_content["log_uri"])
        assert "nextpnr" in log.contents[0].text  # type: ignore[union-attr]
    assert len(updates) >= 3
    assert [update[0] for update in updates] == sorted({update[0] for update in updates})
