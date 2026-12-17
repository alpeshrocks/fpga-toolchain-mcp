# Runtime image: the server plus the open-source FPGA tools from Debian packages.
# It serves two purposes: `docker run` starts the MCP server, and `--runner docker`
# on a host uses the same image to run each job in its own container.
# Build with `make docker-build`.
FROM python:3.12-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.13.16 /uv /uvx /usr/local/bin/

# Debian's own builds of the tools. They are older than current upstream releases;
# the server detects what each version supports (Verilator's SARIF output, for one)
# and falls back to parsing text. SymbiYosys is not packaged for this Debian release,
# so the `prove` tool reports `tool_missing` in this image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        yosys iverilog verilator nextpnr-ice40 nextpnr-ecp5 fpga-icestorm fpga-trellis \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    FPGA_MCP_ROOT=/workspaces

WORKDIR /app

# Dependencies first, so the layer is reused until the lock file changes.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 fpga && mkdir -p /workspaces && chown fpga /workspaces
USER fpga
VOLUME ["/workspaces"]
EXPOSE 8000

# stdio by default: `docker run -i --rm fpga-toolchain-mcp`.
# For HTTP: `docker run -p 127.0.0.1:8000:8000 fpga-toolchain-mcp serve --transport http --host 0.0.0.0`
# with the FPGA_MCP_AUTH_* variables set; the server refuses a non-loopback bind without them.
ENTRYPOINT ["fpga-mcp"]
CMD ["serve"]
