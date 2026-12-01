"""The exclusion table of docs/proxy-measurements.md against the markers in the code (issue #89).

`make test-proxy` runs the modules in `PROXY_TESTS` (Makefile); a test of those modules that cannot
hold behind a proxy carries a marker from `tests/support/backends.py`, and the record lists it in
the row of that marker. Pure file reading (AST and Markdown), no database.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXCLUSION_MARKERS = (
    "NEEDS_SERVER_SIDE_CURSORS",
    "CLIENT_OWNS_BACKEND",
    "CLIENT_BOUND_TO_BACKEND",
    "BACKEND_TERMINATION_DIRECT_ONLY",
)
MEASUREMENTS = "tests/integration/proxy"
INTEGRATION = ROOT / "tests" / "integration"

type Entry = tuple[str, str]  # (module path relative to tests/integration, test name[param id])


def proxy_test_paths(makefile: Path = ROOT / "Makefile") -> list[str]:
    """The paths of `PROXY_TESTS ?= ...` in the Makefile (backslash continuations joined)."""
    text = makefile.read_text().replace("\\\n", " ")
    line = next(line for line in text.splitlines() if line.startswith("PROXY_TESTS"))
    return line.split("=", 1)[1].split()


def _suite_modules() -> list[Path]:
    """The suite modules of the subset (the measurements themselves are not excluded tests)."""
    return [ROOT / path for path in proxy_test_paths() if path != MEASUREMENTS]


def _marker_of(node: ast.expr) -> str | None:
    return node.id if isinstance(node, ast.Name) and node.id in EXCLUSION_MARKERS else None


def _param_marks(decorator: ast.expr) -> list[tuple[str, str]]:
    """`(marker, id)` of each `pytest.param(..., marks=MARKER, id=...)` inside a decorator."""
    found: list[tuple[str, str]] = []
    for node in ast.walk(decorator):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "param"):
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        marker = _marker_of(keywords["marks"]) if "marks" in keywords else None
        param_id = keywords.get("id")
        if marker and isinstance(param_id, ast.Constant):
            found.append((marker, str(param_id.value)))
    return found


def marked_tests() -> dict[str, set[Entry]]:
    """Every test function of the subset's suite modules per exclusion marker it carries."""
    marked: dict[str, set[Entry]] = {marker: set() for marker in EXCLUSION_MARKERS}
    for module in _suite_modules():
        relative = module.relative_to(INTEGRATION).as_posix()
        for node in ast.parse(module.read_text()).body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                marker = _marker_of(decorator)
                if marker:
                    marked[marker].add((relative, node.name))
                for param_marker, param_id in _param_marks(decorator):
                    marked[param_marker].add((relative, f"{node.name}[{param_id}]"))
    return marked


_PARENTHESES = re.compile(r"\([^()]*(\([^()]*\)[^()]*)*\)")  # notes on counterparts, not entries


def documented_exclusions(
    record: Path = ROOT / "docs" / "proxy-measurements.md",
) -> dict[str, set[Entry]]:
    """The tests the record's exclusion table lists per marker: in the row's last cell, a
    `` `module.py`: `test`, ... `` list per module; parenthesised notes are not entries."""
    documented: dict[str, set[Entry]] = {}
    for marker in EXCLUSION_MARKERS:
        row = next(
            line for line in record.read_text().splitlines() if line.startswith(f"| `{marker}`")
        )
        cell = _PARENTHESES.sub("", row.split("|")[4])
        entries: set[Entry] = set()
        module: str | None = None
        for token in re.findall(r"`([^`]+)`", cell):
            if token.endswith(".py"):
                module = token
            elif token.startswith("test_") and module is not None:
                entries.add((module, token))
        documented[marker] = entries
    return documented


def exclusion_table_mismatches() -> dict[str, tuple[list[Entry], list[Entry]]]:
    """Per marker with a difference: (marked but not listed, listed but not marked)."""
    marked, documented = marked_tests(), documented_exclusions()
    return {
        marker: (
            sorted(marked[marker] - documented[marker]),
            sorted(documented[marker] - marked[marker]),
        )
        for marker in EXCLUSION_MARKERS
        if marked[marker] != documented[marker]
    }
