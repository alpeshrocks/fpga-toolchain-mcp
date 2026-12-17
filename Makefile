.PHONY: setup lint format typecheck test check suite measure harness results demo docker-build clean

SUITE := evals/suites/rtl
RUNS := runs
HARNESS := results/harness
EVALS = uv run --extra evals evals

setup:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy

test:
	uv run pytest

check: lint typecheck test

# Rewrites evals/suites/rtl from the Verilog sources under evals/rtl_tasks.
suite:
	uv run python scripts/build_suite.py

# Reference-design figures and the structured-versus-raw size comparison. Needs the FPGA tools.
measure:
	uv run python scripts/measure.py

# Runs the RTL suite through the evaluation harness with the two offline agents.
# Needs the sibling agent-eval-harness repository next to this one, and the FPGA tools.
harness:
	uv sync --extra evals
	mkdir -p $(HARNESS)
	$(EVALS) validate --suite $(SUITE)
	rm -rf $(RUNS)/rtl-oracle $(RUNS)/rtl-noop
	$(EVALS) run --suite $(SUITE) --agent fpga_mcp.evals_adapter:oracle --workers 2 --seed 0 --run-id rtl-oracle --out $(RUNS) --quiet
	$(EVALS) run --suite $(SUITE) --agent noop --workers 2 --seed 0 --run-id rtl-noop --out $(RUNS) --quiet
	cp $(RUNS)/rtl-oracle/summary.json $(HARNESS)/oracle_summary.json
	cp $(RUNS)/rtl-noop/summary.json $(HARNESS)/noop_summary.json
	$(EVALS) report $(RUNS)/rtl-oracle --format md --out $(HARNESS)/oracle_report.md
	$(EVALS) report $(RUNS)/rtl-noop --format md --out $(HARNESS)/noop_report.md

# Regenerates every measured number quoted in README.md.
results: measure harness

# The transcript in docs/demo.txt is the captured output of this target.
demo:
	@mkdir -p docs
	@uv run fpga-mcp demo 2>&1 | tee docs/demo.txt

docker-build:
	docker build -t fpga-toolchain-mcp:latest .

clean:
	rm -rf $(RUNS) .pytest_cache .mypy_cache .ruff_cache .hypothesis dist
