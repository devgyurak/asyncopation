"""The exclusion table of docs/proxy-measurements.md against the markers in the code (issue #89).

`make test-proxy` runs the modules in `PROXY_TESTS`, `make test-proxysql` those in `PROXYSQL_TESTS`
(Makefile); a test of those modules that cannot
hold behind a proxy carries a marker from `tests/support/backends.py`, and the record lists it in
the row of that marker. Pure file reading (AST and Markdown), no database.

Only two ways of applying a marker are understood: a bare `@MARKER` decorator on a module-level
test function, and `pytest.param(..., marks=MARKER or [MARKER, ...], id="...")` inside one of its
decorators. Any other use of a marker name in a subset module (`pytestmark`, a class, an
attribute `backends.MARKER`, an import alias, a `pytest.param` without `id=`) is reported as
unrecognised, so the check never passes by not seeing a marker.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = ROOT / "tests" / "integration"
RECORD = ROOT / "docs" / "proxy-measurements.md"
EXCLUSION_MARKERS = (
    "NEEDS_SERVER_SIDE_CURSORS",
    "CLIENT_OWNS_BACKEND",
    "CLIENT_BOUND_TO_BACKEND",
    "CANCELLED_STATEMENT_RUNS_ON",
    "BACKEND_TERMINATION_DIRECT_ONLY",
)
MEASUREMENTS = "tests/integration/proxy"
UNRECOGNISED = "unrecognised"

type Entry = tuple[str, str]  # (module path relative to the base, test name[param id])


def proxy_test_paths(makefile: Path = ROOT / "Makefile") -> list[str]:
    """The paths of `PROXY_TESTS ?= ...` and `PROXYSQL_TESTS ?= ...` in the Makefile (backslash
    continuations joined), each once."""
    text = makefile.read_text().replace("\\\n", " ")
    lists = [
        line.split("=", 1)[1].split()
        for line in text.splitlines()
        if line.startswith(("PROXY_TESTS", "PROXYSQL_TESTS"))
    ]
    return list(dict.fromkeys(path for paths in lists for path in paths))


def suite_modules() -> list[Path]:
    """The suite modules of the subset (the measurements themselves are not excluded tests)."""
    paths = [ROOT / path for path in proxy_test_paths() if path != MEASUREMENTS]
    return [
        m for path in paths for m in (sorted(path.glob("test_*.py")) if path.is_dir() else [path])
    ]


def _names_in(node: ast.expr) -> list[ast.Name] | None:
    """The marker `Name`s of a `marks=` value (a name, or a list/tuple of names); None otherwise."""
    items = node.elts if isinstance(node, ast.List | ast.Tuple) else [node]
    names = [item for item in items if isinstance(item, ast.Name) and item.id in EXCLUSION_MARKERS]
    return names if len(names) == len(items) else None


def _param_marks(decorator: ast.expr, test: str) -> list[tuple[ast.Name, str]]:
    """`(marker name node, "test[id]")` for each understood `pytest.param` in a decorator."""
    found: list[tuple[ast.Name, str]] = []
    for node in ast.walk(decorator):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "param"):
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        names = _names_in(keywords["marks"]) if "marks" in keywords else None
        param_id = keywords.get("id")
        if names and isinstance(param_id, ast.Constant):
            found += [(name, f"{test}[{param_id.value}]") for name in names]
    return found


def _marker_uses(tree: ast.Module) -> list[ast.AST]:
    """Every node that names a marker, except a plain `from ... import MARKER` (an alias counts)."""
    uses: list[ast.AST] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in EXCLUSION_MARKERS) or (
            isinstance(node, ast.Attribute) and node.attr in EXCLUSION_MARKERS
        ):
            uses.append(node)
        elif isinstance(node, ast.ImportFrom):
            uses += [a for a in node.names if a.name in EXCLUSION_MARKERS and a.asname is not None]
    return uses


def marked_tests(modules: Iterable[Path], base: Path = INTEGRATION) -> dict[str, set[Entry]]:
    """Per marker, the tests of `modules` carrying it; `UNRECOGNISED` holds every other use of a
    marker name as `(module, "line N")`."""
    marked: dict[str, set[Entry]] = {marker: set() for marker in (*EXCLUSION_MARKERS, UNRECOGNISED)}
    for module in modules:
        relative = module.relative_to(base).as_posix()
        tree = ast.parse(module.read_text())
        understood: set[int] = set()
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Name) and decorator.id in EXCLUSION_MARKERS:
                    marked[decorator.id].add((relative, node.name))
                    understood.add(id(decorator))
                for name, entry in _param_marks(decorator, node.name):
                    marked[name.id].add((relative, entry))
                    understood.add(id(name))
        for use in _marker_uses(tree):
            if id(use) not in understood:
                marked[UNRECOGNISED].add((relative, f"line {getattr(use, 'lineno', '?')}"))
    return marked


_PARENTHESES = re.compile(r"\([^()]*(\([^()]*\)[^()]*)*\)")  # notes on counterparts, not entries


def documented_exclusions(record: str) -> dict[str, set[Entry]]:
    """The tests the record's exclusion table lists per marker: in the row's last cell, a
    `` `module.py`: `test`, ... `` list per module; parenthesised notes are not entries (and are
    not checked)."""
    documented: dict[str, set[Entry]] = {
        marker: set() for marker in (*EXCLUSION_MARKERS, UNRECOGNISED)
    }
    rows = {line.split("`")[1]: line for line in record.splitlines() if line.startswith("| `")}
    for marker in EXCLUSION_MARKERS:
        cell = _PARENTHESES.sub("", rows[marker].split("|")[4]) if marker in rows else ""
        module: str | None = None
        for token in re.findall(r"`([^`]+)`", cell):
            if token.endswith(".py"):
                module = token
            elif token.startswith("test_") and module is not None:
                documented[marker].add((module, token))
    return documented


def exclusion_table_mismatches(
    modules: Iterable[Path] | None = None, record: str | None = None, base: Path = INTEGRATION
) -> dict[str, tuple[list[Entry], list[Entry]]]:
    """Per marker with a difference: (marked but not listed, listed but not marked); unrecognised
    marker uses always show up as "marked but not listed" under `UNRECOGNISED`."""
    marked = marked_tests(suite_modules() if modules is None else modules, base)
    documented = documented_exclusions(RECORD.read_text() if record is None else record)
    return {
        marker: (
            sorted(marked[marker] - documented[marker]),
            sorted(documented[marker] - marked[marker]),
        )
        for marker in (*EXCLUSION_MARKERS, UNRECOGNISED)
        if marked[marker] != documented[marker]
    }


def synthetic_module(base: Path, source: str) -> Path:
    """`base/drivers/test_x.py` holding `source`: a subset module for the check's own tests."""
    module = base / "drivers" / "test_x.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(source)
    return module
