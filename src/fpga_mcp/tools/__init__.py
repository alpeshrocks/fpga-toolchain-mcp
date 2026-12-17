"""Tool implementations: plain functions from validated arguments to typed results.

They know nothing about MCP. `fpga_mcp.server` adapts them to the protocol,
which keeps each one testable with a direct call.
"""

from fpga_mcp.tools.common import ToolContext
from fpga_mcp.tools.lint import lint
from fpga_mcp.tools.pnr import pack_bitstream, place_and_route
from fpga_mcp.tools.prove import prove
from fpga_mcp.tools.report import parse_report
from fpga_mcp.tools.simulate import simulate
from fpga_mcp.tools.synthesize import synthesize
from fpga_mcp.tools.waveform import summarize_waveform
from fpga_mcp.tools.workspace_tools import create_workspace, list_workspace, write_source

__all__ = [
    "ToolContext",
    "create_workspace",
    "lint",
    "list_workspace",
    "pack_bitstream",
    "parse_report",
    "place_and_route",
    "prove",
    "simulate",
    "summarize_waveform",
    "synthesize",
    "write_source",
]
