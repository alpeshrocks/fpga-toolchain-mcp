"""Generate `evals/suites/rtl` from the task sources under `evals/rtl_tasks`.

Each task is authored as a directory of plain Verilog files so that it can be
simulated, linted and reviewed like any other design. The harness wants one
YAML document per task with the text embedded; this script is the only thing
that writes those documents, and a test fails when they drift.

    uv run python scripts/build_suite.py            # rewrite the suite
    uv run python scripts/build_suite.py --check    # exit 1 if it is out of date
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
SOURCES = REPO / "evals" / "rtl_tasks"
SUITE = REPO / "evals" / "suites" / "rtl"
CHECK = "fpga_mcp.evals_adapter:check_rtl"
TIMING_MHZ = 100.0
CATEGORIES = ("write", "debug", "optimise")

RULES = """\
Rules for every task in this suite: the design is one file of synthesisable Verilog-2005 with the
module name and ports given above. It may not call system tasks or functions other than `$signed`,
`$unsigned`, `$clog2` and `$bits`. It is graded by a hidden testbench.
"""

SUITE_DOCUMENT = {
    "name": "rtl",
    "description": (
        "20 register-transfer-level tasks for an agent with an FPGA toolchain: 8 write a module "
        "from a specification, 8 debug a module that fails, 4 optimise a module that is too "
        "large. Every task is graded by a hidden self-checking testbench run in Icarus Verilog; "
        "optimisation tasks also have a Yosys LUT budget, and clocked designs are placed and "
        "routed for an iCE40 HX8K at 100 MHz to report timing closure. Each task carries a "
        "reference solution under metadata.reference_solution."
    ),
    "budget": {"max_steps": 30, "max_tokens": 200000, "max_seconds": 300},
    "trials": 1,
}


class _Dumper(yaml.SafeDumper):
    """Multi-line strings as block scalars, so the embedded Verilog stays readable."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _represent_str)


def dump(document: Any) -> str:
    return yaml.dump(
        document, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100, indent=2
    )


def is_clocked(solution: str) -> bool:
    header = solution.split(");", 1)[0]
    return re.search(r"\bclk\b", header) is not None


def task_document(directory: Path) -> dict[str, Any]:
    meta = yaml.safe_load((directory / "task.yaml").read_text(encoding="utf-8"))
    category = meta["category"]
    if category not in CATEGORIES:
        raise ValueError(f"{directory.name}: unknown category {category!r}")
    solution = (directory / "solution.v").read_text(encoding="utf-8")
    testbench = (directory / "tb.v").read_text(encoding="utf-8")
    starter_path = directory / "starter.v"
    if (category == "write") == starter_path.exists():
        raise ValueError(f"{directory.name}: only debug and optimise tasks have a starter")
    if f'$display("PASS: {meta["top"]}")' not in testbench:
        raise ValueError(f"{directory.name}: testbench does not print the pass line")

    config: dict[str, Any] = {
        "check": CHECK,
        "file": meta["file"],
        "top": meta["top"],
        "testbench_top": "hidden_tb",
    }
    if "max_luts" in meta:
        config["max_luts"] = int(meta["max_luts"])
    if is_clocked(solution):
        config["timing_mhz"] = TIMING_MHZ
    config["testbench"] = testbench

    document: dict[str, Any] = {
        "id": directory.name,
        "category": category,
        "instruction": meta["instruction"].rstrip() + "\n\n" + RULES,
    }
    if starter_path.exists():
        starter = starter_path.read_text(encoding="utf-8")
        document["environment"] = {"files": {meta["file"]: starter}}
    document["grader"] = {"type": "programmatic", "config": config}
    document["metadata"] = {
        "top": meta["top"],
        "reference_solution": {"path": meta["file"], "content": solution},
    }
    return document


def render(sources: Path = SOURCES) -> dict[str, str]:
    """Every file of the suite, as relative path to text."""
    files = {"suite.yaml": dump(SUITE_DOCUMENT)}
    for directory in sorted(p for p in sources.iterdir() if p.is_dir()):
        files[f"tasks/{directory.name}.yaml"] = dump(task_document(directory))
    return files


def stale(files: dict[str, str], suite: Path = SUITE) -> list[str]:
    """Paths that are missing, different or left over on disk."""
    problems = [
        path
        for path, text in files.items()
        if not (suite / path).is_file() or (suite / path).read_text(encoding="utf-8") != text
    ]
    tasks = suite / "tasks"
    if tasks.is_dir():
        problems.extend(
            f"tasks/{p.name}" for p in sorted(tasks.iterdir()) if f"tasks/{p.name}" not in files
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report drift instead of writing")
    args = parser.parse_args(argv)
    files = render()
    if args.check:
        problems = stale(files)
        for path in problems:
            sys.stderr.write(f"out of date: {SUITE.relative_to(REPO) / path}\n")
        return 1 if problems else 0
    (SUITE / "tasks").mkdir(parents=True, exist_ok=True)
    for path in stale(files):
        if path not in files:
            (SUITE / path).unlink()
    for path, text in files.items():
        (SUITE / path).write_text(text, encoding="utf-8")
    sys.stdout.write(f"wrote {len(files) - 1} tasks to {SUITE.relative_to(REPO)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
