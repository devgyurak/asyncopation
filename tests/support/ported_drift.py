"""AST pins of the Django functions the `afetch()` work ports or relies on (ADR-0010 Decision 9).

A ported function is split at its I/O seam, so its AST cannot be compared with ours (the MySQL
wrapper's ports can, ``mysql_source_drift``). Instead each Django function's AST (no line numbers,
no comments; docstrings included) is pinned by digest: when a patch release or Django main changes
one, the drift test fails and names it, so the port is re-read against the upstream diff and the
digest updated with ``verified_against``. ``PORTED`` holds the functions we ported, ``REUSED`` the
ones we call as they are because they run no I/O on the paths we accept (a change could add some).
Django's source is parsed, never executed, so the pins run in the ``django-main`` canary too. The
dump is the same on every supported Python (3.13 stopped dumping empty fields by default).

To port or rely on another function: add its digest here (``function_digest``), list the module
that carries its ``# Ported from`` header in ``PORT_FILES``, and record it in the ledger.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from pathlib import Path

import django

_DJANGO = Path(django.__file__).resolve().parent
_SRC = Path(__file__).resolve().parents[2] / "src" / "asyncopation"
_DESCRIPTORS = "db/models/fields/related_descriptors.py"
# Python 3.13 leaves empty lists and `None` fields out of `ast.dump` unless asked.
_DUMP_OPTIONS: dict[str, bool] = {"show_empty": True} if sys.version_info >= (3, 13) else {}

# (path below the django package, qualified name) -> digest of its AST on Django 6.1.3.
PORTED: dict[tuple[str, str], str] = {
    ("db/models/query.py", "prefetch_related_objects"): "56fa6d54d7b718b8",
    ("db/models/query.py", "prefetch_one_level"): "4636afedc5bd1d80",
}

# Called as they are, with no I/O on the paths `_django/prefetch.py` accepts.
REUSED: dict[tuple[str, str], str] = {
    ("db/models/query.py", "get_prefetcher"): "7ecec15d124d64cc",
    ("db/models/query.py", "normalize_prefetch_lookups"): "5af2f9557f18d99e",
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_prefetch_querysets"): "fedfffcb541eb995",
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_queryset"): "5d79a247e186d98b",
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.is_cached"): "03d9517ebb1fc2fb",
}

# The modules that carry the `# Ported from` headers of the pinned functions.
PORT_FILES = ("_django/prefetch.py", "engine/prefetch_level.py")

_HEADER = re.compile(r"^# Ported from django/(?P<path>\S+?)::(?P<names>.+?) @ ", re.MULTILINE)


def _find(module: ast.Module, qualname: str) -> ast.AST:
    node: ast.AST = module
    for part in qualname.split("."):
        node = next(
            child
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and child.name == part
        )
    return node


def function_digest(path: str, qualname: str) -> str:
    """The digest of ``qualname``'s AST in ``django/<path>``."""
    module = ast.parse((_DJANGO / path).read_text(encoding="utf-8"))
    dump = ast.dump(_find(module, qualname), include_attributes=False, **_DUMP_OPTIONS)
    return hashlib.sha256(dump.encode()).hexdigest()[:16]


def digests_of(pins: dict[tuple[str, str], str]) -> dict[tuple[str, str], str]:
    """The current digests of the functions ``pins`` names."""
    return {key: function_digest(*key) for key in pins}


def header_names() -> set[tuple[str, str]]:
    """``(path, name)`` of every function the ``# Ported from`` headers of ``PORT_FILES`` name."""
    names: set[tuple[str, str]] = set()
    for relative in PORT_FILES:
        text = (_SRC / relative).read_text(encoding="utf-8")
        for match in _HEADER.finditer(text):
            names.update((match["path"], name.strip()) for name in match["names"].split(","))
    return names
