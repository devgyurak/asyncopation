"""Behaviour pins of `FETCH_RAISE_PEERS` against Django's source (ADR-0010 Decision 9).

The subclass works because Django only ever calls ``fetch_mode.fetch(...)`` and reads
``fetch_mode.track_peers``: it never singles out one of its modes (identity or equality with a
``FETCH_*`` singleton, ``isinstance`` / ``match`` on a mode class, a dict keyed by a mode, a
comparison with a mode's name as a string), it reads ``track_peers`` once in each of the two
iterables and the ``select_related`` populator, and the fetch-mode classes have no other hook
our subclass would miss. The Django package is read and parsed (``ast``), never executed, so the
pins also run in the ``django-main`` canary.

Known gaps of the detector (a check written this way would go unnoticed): a mode reached through a
variable that is neither a mode name nor an import alias of one (``m = FETCH_RAISE`` then
``x is m``), ``getattr(models, "FETCH_" + name)`` and a mapping built by a call
(``dict([(FETCH_ONE, 1)])[mode]``). It errs the other way too: a mode name anywhere inside a
comparison is flagged (``qs.fetch_mode(FETCH_ONE) == other``), which fails loudly.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import django

_ROOT = Path(django.__file__).resolve().parent
FETCH_MODES_PATH = "db/models/fetch_modes.py"

# The names a check would use to single out a mode (`mode is FETCH_RAISE`, `mode ==
# DEFAULT_FETCH_MODE`, `isinstance(mode, FetchRaise)`, `type(mode).__name__ == "FetchPeers"`).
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

# Where Django 6.1.3 reads `track_peers`, and how often.
TRACK_PEERS_READERS = {
    ("db/models/query.py", "ModelIterable.__iter__"): 1,
    ("db/models/query.py", "RawModelIterable.__iter__"): 1,
    ("db/models/query.py", "RelatedPopulator.populate"): 1,
}

# The classes of Django 6.1.3's `fetch_modes.py`: bases and class-body names. A new hook on a base
# class (next to `track_peers`) or a new mode shows up here.
FETCH_MODE_CLASSES = {
    "FetchMode": ((), ("__slots__", "fetch", "track_peers")),
    "FetchOne": (("FetchMode",), ("__reduce__", "__slots__", "fetch")),
    "FetchPeers": (("FetchMode",), ("__reduce__", "__slots__", "fetch", "track_peers")),
    "FetchRaise": (("FetchMode",), ("__reduce__", "__slots__", "fetch")),
}


def _modules_mentioning(word: str) -> Iterator[tuple[str, ast.Module]]:
    """``(path relative to the django package, parsed module)`` of every file whose text mentions
    ``word`` (a cheap filter before parsing)."""
    for path in sorted(_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if word in text:
            yield path.relative_to(_ROOT).as_posix(), ast.parse(text)


def _name_of(node: ast.AST) -> str | None:
    """The name a node refers to: a name, an attribute or a string constant."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _mode_names_of(module: ast.Module) -> frozenset[str]:
    """``MODE_NAMES`` plus the aliases ``module`` imports them under (``import ... as R``)."""
    aliases = {
        alias.asname
        for node in ast.walk(module)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
        if alias.asname and alias.name.rpartition(".")[2] in MODE_NAMES
    }
    return MODE_NAMES | aliases


def _mentions(nodes: list[ast.AST], names: frozenset[str]) -> bool:
    """Whether a mode name appears anywhere in ``nodes`` (a tuple of modes included)."""
    return any(_name_of(inner) in names for node in nodes for inner in ast.walk(node))


def _singles_out_a_mode(node: ast.AST, names: frozenset[str]) -> bool:
    if isinstance(node, ast.Compare) and any(isinstance(op, _COMPARISONS) for op in node.ops):
        return _mentions([node.left, *node.comparators], names)
    if isinstance(node, ast.Call) and _name_of(node.func) in {"isinstance", "issubclass"}:
        return _mentions(list(node.args), names)
    if isinstance(node, ast.Dict):
        return _mentions([key for key in node.keys if key is not None], names)
    if isinstance(node, ast.MatchClass):
        return _mentions([node.cls], names)
    if isinstance(node, ast.MatchValue):
        return _mentions([node.value], names)
    return False


def comparison_lines(module: ast.Module) -> list[int]:
    """The lines of ``module`` with a check that singles out a mode."""
    names = _mode_names_of(module)
    return sorted(
        {
            node.lineno
            for node in ast.walk(module)
            if isinstance(node, ast.expr | ast.pattern) and _singles_out_a_mode(node, names)
        }
    )


def mode_comparisons() -> list[str]:
    """``path:line`` of every check in Django's source that singles out a fetch mode."""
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


def track_peers_reads(module: ast.Module) -> Counter[str]:
    """How often each innermost function (``<module>`` outside any) reads ``track_peers``."""
    owner: dict[int, str] = {}
    for qualname, function in _functions(module):
        owner.update((id(node), qualname) for node in ast.walk(function))
    return Counter(
        owner.get(id(node), "<module>") for node in ast.walk(module) if _reads_track_peers(node)
    )


def track_peers_readers() -> dict[tuple[str, str], int]:
    """``{(path, innermost function): reads}`` of every read of ``track_peers`` in Django."""
    return {
        (relative, qualname): count
        for relative, module in _modules_mentioning("track_peers")
        for qualname, count in track_peers_reads(module).items()
    }


def class_surface(module: ast.Module) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    """``{class: (base names, sorted class-body names)}`` of the top-level classes of ``module``."""
    return {
        node.name: (
            tuple(str(_name_of(base)) for base in node.bases),
            tuple(sorted(_body_names(node))),
        )
        for node in module.body
        if isinstance(node, ast.ClassDef)
    }


def _body_names(node: ast.ClassDef) -> Iterator[str]:
    for statement in node.body:
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield statement.name
        elif isinstance(statement, ast.Assign):
            yield from (str(_name_of(target)) for target in statement.targets)
        elif isinstance(statement, ast.AnnAssign):
            yield str(_name_of(statement.target))


def fetch_mode_classes() -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    """The class surface of Django's ``fetch_modes.py``."""
    source = (_ROOT / FETCH_MODES_PATH).read_text(encoding="utf-8")
    return class_surface(ast.parse(source))
