"""`python -m fpga_mcp` is the same as the `fpga-mcp` command."""

from fpga_mcp.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
