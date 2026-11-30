"""Behaviour pins of `FETCH_RAISE_PEERS` against Django's source (ADR-0010 Decision 9).

The subclass works because Django only ever calls ``fetch_mode.fetch(...)`` and reads
``fetch_mode.track_peers``: it never compares a mode with one of its ``FETCH_*`` singletons and
reads ``track_peers`` in exactly the two iterables and the ``select_related`` populator. The
Django package is read and parsed (``ast``), never executed, so the pins also run in the
``django-main`` canary.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import django

_ROOT = Path(django.__file__).resolve().parent

# The names a comparison would use to single out a mode (`mode is FETCH_RAISE`, `mode ==
# DEFAULT_FETCH_MODE`, `isinstance(mode, FetchRaise)`, `type(mode) is FetchPeers`).
MODE_NAMES = frozenset(
    {
        "FETCH_ONE",
        "FETCH_PEERS",
        "FETCH_RAISE",
        "DEFAULT_FETCH_MODE",
        "FetchMode",
        "FetchOne",
        "FetchPeers",
        "FetchRaise",
    }
)
_COMPARISONS = (ast.Is, ast.IsNot, ast.Eq, ast.NotEq, ast.In, ast.NotIn)

# Where Django 6.1.3 reads `track_peers` (outside `fetch_modes.py`, which defines it).
TRACK_PEERS_READERS = frozenset(
    {
        ("db/models/query.py", "ModelIterable.__iter__"),
        ("db/models/query.py", "RawModelIterable.__iter__"),
        ("db/models/query.py", "RelatedPopulator.populate"),
    }
)


def _modules_mentioning(word: str) -> Iterator[tuple[str, ast.Module]]:
    """``(path relative to the django package, parsed module)`` of every file whose text mentions
    ``word`` (a cheap filter before parsing)."""
    for path in sorted(_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if word in text:
            yield path.relative_to(_ROOT).as_posix(), ast.parse(text)


def _name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _mentions_a_mode(nodes: list[ast.expr]) -> bool:
    """Whether a mode name appears anywhere in ``nodes`` (a tuple of modes included)."""
    return any(_name_of(inner) in MODE_NAMES for node in nodes for inner in ast.walk(node))


def _singles_out_a_mode(node: ast.AST) -> bool:
    if isinstance(node, ast.Compare) and any(isinstance(op, _COMPARISONS) for op in node.ops):
        return _mentions_a_mode([node.left, *node.comparators])
    if isinstance(node, ast.Call) and _name_of(node.func) in {"isinstance", "issubclass"}:
        return _mentions_a_mode(node.args)
    return False


def comparison_lines(module: ast.Module) -> list[int]:
    """The lines of ``module`` with a comparison or ``isinstance`` check that singles out a mode."""
    return sorted(
        {
            node.lineno
            for node in ast.walk(module)
            if isinstance(node, ast.Compare | ast.Call) and _singles_out_a_mode(node)
        }
    )


def mode_comparisons() -> list[str]:
    """``path:line`` of every comparison or ``isinstance`` check in Django's source that singles
    out a fetch mode."""
    found = {
        f"{relative}:{line}"
        for name in ("FETCH_", "Fetch")
        for relative, module in _modules_mentioning(name)
        for line in comparison_lines(module)
    }
    return sorted(found)


def _functions(node: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    """``(qualified name, function node)`` of every function under ``node``, methods included,
    each before the functions nested in it."""

    def visit(parent: ast.AST, prefix: str) -> Iterator[tuple[str, ast.AST]]:
        for child in ast.iter_child_nodes(parent):
            if isinstance(child, ast.ClassDef):
                yield from visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                yield f"{prefix}{child.name}", child
                yield from visit(child, f"{prefix}{child.name}.<locals>.")

    yield from visit(node, "")


def _reads_track_peers(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "track_peers" and isinstance(node.ctx, ast.Load)
    # `getattr(mode, "track_peers")` and similar dynamic reads
    return isinstance(node, ast.Constant) and node.value == "track_peers"


def track_peers_reads(module: ast.Module) -> set[str]:
    """The innermost function (``<module>`` outside any) of every read of ``track_peers``."""
    owner: dict[int, str] = {}
    for qualname, function in _functions(module):
        owner.update((id(node), qualname) for node in ast.walk(function))
    return {
        owner.get(id(node), "<module>") for node in ast.walk(module) if _reads_track_peers(node)
    }


def track_peers_readers() -> set[tuple[str, str]]:
    """``(path, innermost function)`` of every read of ``track_peers`` outside ``fetch_modes.py``."""
    return {
        (relative, qualname)
        for relative, module in _modules_mentioning("track_peers")
        if relative != "db/models/fetch_modes.py"
        for qualname in track_peers_reads(module)
    }
