"""AST pins of the Django functions the `afetch()` work (ADR-0010 Decision 9), `async_atomic`
(ADR-0011) and the engine write path (ADR-0013 Decisions 7 and 8) port or rely on.

A ported function is split at its I/O seam, so its AST cannot be compared with ours (the MySQL
wrapper's ports can, ``mysql_source_drift``). Instead each Django function's AST (no line numbers,
no comments; docstrings included) is pinned by digest. ``PORTED`` holds the functions we ported,
``REUSED`` the ones we call as they are because they run no I/O on the paths we accept (a change
could add some). Django's source is parsed, never executed, so the pins run in the ``django-main``
canary too. The dump is the same on every supported Python (3.13 stopped dumping empty fields by
default).

Each pin is the set of digests that have been reviewed: the first is the version the ledger's
``verified_against`` names, the next ones are upstream (Django main) versions someone read the diff
of and found harmless for the port or the no-I/O claim. The drift test passes when the installed
function's digest is in its set and otherwise fails naming the function and its digest, so a red
canary means only an upstream change nobody has reviewed yet. When the installed Django is the
``verified_against`` version, the first digest must be the installed one, and that version must be
the Django ``uv.lock`` pins (so a lock bump fails until the ledger and the pins are moved too).

- The canary reports an unreviewed digest (Django main changed a pinned function; leave
  ``verified_against`` alone): read the upstream diff. If the port and the no-I/O claim still hold,
  add the digest (``function_digest(path, qualname, root=<scratch copy of that Django's package>)``,
  the same on Python 3.12 and 3.13+; never change the locked environment) with a comment: review
  date, upstream commit, what changed, why it is harmless. If they do not hold, do not add it: the
  canary stays red until the port is adapted so that it holds on both versions, or (a ``REUSED``
  function that now does I/O) ported and moved to ``PORTED``, possibly with the next Django minor;
  tell the maintainer.
- The ledger's ``verified_against`` moves to a new Django version (an upgrade): re-read the ports
  against the diff, then keep only the new version's digest in each set (reviewed main digests go
  too; the canary reports main again and it is reviewed against the new base).
- Port or rely on another function: add its pin here, list the module that carries its
  ``# Ported from`` header in ``PORT_FILES``, and record it in the ledger.

Known gap: a digest covers the function's own AST, not the module-level names it uses (an upstream
change that only rebinds an imported name, as 816ea69cb8d2 rebound ``cached_property``, would not
move it); read the module's import changes when reviewing a diff.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
import tomllib
from pathlib import Path

import django

_DJANGO = Path(django.__file__).resolve().parent
_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "asyncopation"
_LEDGER = _ROOT / "docs" / "django-api-ledger.toml"
_DESCRIPTORS = "db/models/fields/related_descriptors.py"
# Python 3.13 leaves empty lists and `None` fields out of `ast.dump` unless asked.
_DUMP_OPTIONS: dict[str, bool] = {"show_empty": True} if sys.version_info >= (3, 13) else {}

type Pins = dict[tuple[str, str], tuple[str, ...]]

# (path below the django package, qualified name) -> the reviewed digests of its AST, the ledger's
# `verified_against` version first.
PORTED: Pins = {
    ("db/models/query.py", "prefetch_related_objects"): ("56fa6d54d7b718b8",),
    ("db/models/query.py", "prefetch_one_level"): ("4636afedc5bd1d80",),
    # The ports named by the `_django/query.py` header: `aget` / a querying `afirst` (#6) and the
    # `populate` of the populators of a model that overrides from_db(), which keeps a None out of
    # the peers list (#15, PR #85, ADR-0006 Decision 4).
    ("db/models/query.py", "QuerySet.get"): ("be0e06fdd7ff7cd4",),
    ("db/models/query.py", "QuerySet.first"): ("f7060eb84d25d0cb",),
    ("db/models/query.py", "RelatedPopulator.populate"): ("2564666f090a9f1d",),
    # The engine write path of #22 (ADR-0013 Decisions 7 and 8): `_django/update.py`,
    # `_django/deletion.py`, `engine/write.py` and `transaction/atomic.py`.
    ("db/models/query.py", "QuerySet._raw_delete"): ("4ddce080db3f95d8",),
    ("db/models/query.py", "QuerySet.update"): ("71509f490573c17a",),
    ("db/models/sql/subqueries.py", "DeleteQuery.delete_batch"): ("2af8db7dba3d6d75",),
    ("db/models/sql/subqueries.py", "DeleteQuery.do_query"): ("d5eb9a0150dee377",),
    ("db/models/sql/subqueries.py", "UpdateQuery.update_batch"): ("a4b159e19d2e2cbf",),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.pre_sql_setup"): ("4514db359f38d2b7",),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.execute_sql"): ("e7866e42f4c6657b",),
    ("db/transaction.py", "mark_for_rollback_on_error"): ("97fafcb60e9d6bdf",),
    # The async Collector and `aq(qs).adelete()` of #22 (ADR-0013 Decisions 1 to 6): the pure half
    # of `Collector` (the class digest covers `add`, `can_fast_delete`, `related_objects`, `sort`
    # and every other method) and the handlers in `_django/deletion.py`, `collect` and the
    # handlers it runs inline in `deletion/collect.py`, `delete` in `deletion/delete.py` and the
    # `QuerySet.delete` preamble in `_django/deletion.py` and `deletion/api.py`.
    ("db/models/deletion.py", "Collector"): ("4cb617842235cfe0",),
    ("db/models/deletion.py", "Collector.collect"): ("b8a105fc95b69269",),
    ("db/models/deletion.py", "Collector.delete"): ("0f9645fad2546588",),
    ("db/models/deletion.py", "Collector.get_del_batches"): ("21f47d9022e3159f",),
    ("db/models/deletion.py", "Collector.clear_restricted_objects_from_queryset"): (
        "628a33b92026cddb",
    ),
    ("db/models/deletion.py", "CASCADE"): ("1518ee1fd8217909",),
    ("db/models/deletion.py", "PROTECT"): ("311d1d8ccf1ac7c6",),
    ("db/models/deletion.py", "RESTRICT"): ("f6f3023454e5068b",),
    ("db/models/deletion.py", "SET"): ("318aedd500447be5",),
    ("db/models/deletion.py", "SET_NULL"): ("b5d9df5e853bc213",),
    ("db/models/deletion.py", "SET_DEFAULT"): ("a470956f858ff819",),
    ("db/models/query.py", "QuerySet.delete"): ("a9112844062ea6c1",),
    # The ADR-0011 ports in `transaction/atomic.py` (#19), named by its headers.
    ("db/transaction.py", "atomic"): ("5de3dcc9cb68e09e",),
    ("db/transaction.py", "Atomic"): ("24571586fe91b3b0",),
    ("db/backends/base/base.py", "BaseDatabaseWrapper.on_commit"): ("2817346f60fbe424",),
    ("db/backends/base/base.py", "BaseDatabaseWrapper.run_and_clear_commit_hooks"): (
        "4fd8ba344ddd4034",
    ),
}

# Called as they are, with no I/O on the paths `_django/prefetch.py` accepts.
REUSED: Pins = {
    ("db/models/query.py", "get_prefetcher"): (
        "7ecec15d124d64cc",
        # Django main, reviewed 2026-11-30 (main at 7028aa69a231): 816ea69cb8d2 "Refs #30949 --
        # Replaced django.utils.functional.cached_property with functools.cached_property".
        # `is_to_attr_fetched` now tests `isinstance(getattr(model, to_attr, None),
        # (functools.cached_property, functional.cached_property))` instead of Django's own class
        # alone; nothing else in the function changed (512b92a493f8 only adds a comment). Harmless:
        # it still reads a class attribute only (no I/O), and for the plain forward FK the class
        # attribute is the descriptor, which has `get_prefetch_querysets` with `through_attr ==
        # to_attr`, so `is_fetched` is still `descriptor.is_cached`; `prepare_level` answers a
        # concrete field before `get_prefetcher` is called.
        "cdd939f90f9a3b0a",
    ),
    ("db/models/query.py", "normalize_prefetch_lookups"): ("5af2f9557f18d99e",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_prefetch_querysets"): ("fedfffcb541eb995",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_queryset"): ("5d79a247e186d98b",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.is_cached"): ("03d9517ebb1fc2fb",),
    # Called as it is by the ported Collector (`_django/deletion.py`, ADR-0013): reads `_meta`.
    ("db/models/deletion.py", "get_candidate_relations_to_delete"): ("6cebc2180138c461",),
}

# The modules that carry the `# Ported from` headers of the pinned functions.
PORT_FILES = (
    "_django/prefetch.py",
    "engine/prefetch_level.py",
    "_django/query.py",
    "_django/update.py",
    "_django/deletion.py",
    "engine/write.py",
    "transaction/atomic.py",
    "deletion/collect.py",
    "deletion/delete.py",
    "deletion/api.py",
)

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


def function_digest(path: str, qualname: str, root: Path | None = None) -> str:
    """The digest of ``qualname``'s AST in ``<root>/<path>``; ``root`` is a ``django`` package
    directory, the installed one by default (another one: a scratch copy of Django main)."""
    module = ast.parse(((root or _DJANGO) / path).read_text(encoding="utf-8"))
    dump = ast.dump(_find(module, qualname), include_attributes=False, **_DUMP_OPTIONS)
    return hashlib.sha256(dump.encode()).hexdigest()[:16]


def installed_digests(pins: Pins) -> dict[tuple[str, str], str]:
    """The digest of each function of ``pins`` in the installed Django."""
    return {key: function_digest(*key) for key in pins}


def unreviewed(pins: Pins) -> dict[tuple[str, str], str]:
    """The functions of ``pins`` whose installed AST has a digest outside their reviewed set, with
    that digest (empty when every one is reviewed)."""
    current = installed_digests(pins)
    return {key: digest for key, digest in current.items() if digest not in pins[key]}


def without_the_installed_digest(pins: Pins) -> Pins:
    """``pins`` with the installed digest of each function removed from its reviewed set: what the
    table looks like when an upstream change has not been reviewed yet."""
    current = installed_digests(pins)
    return {
        key: tuple(digest for digest in reviewed if digest != current[key])
        for key, reviewed in pins.items()
    }


def ledger_version(key: tuple[str, str]) -> str:
    """The ``verified_against`` of the ledger entry that covers the function ``key`` names."""
    module = "django." + key[0].removesuffix(".py").replace("/", ".")
    names = {key[1], key[1].split(".")[0]}  # a ported method is named in full, a class by itself
    entries = tomllib.loads(_LEDGER.read_text(encoding="utf-8"))["internal"]
    found = next(
        (entry for entry in entries if entry["module"] == module and names & set(entry["names"])),
        None,
    )
    if found is None:
        raise LookupError(f"no [[internal]] ledger entry covers {key[1]} in {module}")
    return found["verified_against"]


def locked_django_version() -> str:
    """The Django version ``uv.lock`` pins (the canary installs Django main without re-syncing,
    so this stays the locked release there too)."""
    packages = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    return next(package["version"] for package in packages if package["name"] == "django")


def copy_with_one_change(key: tuple[str, str], root: Path, old: str, new: str) -> Path:
    """A ``django`` package directory under ``root`` holding the installed module of ``key`` with
    ``old`` replaced by ``new`` (for checking that ``function_digest`` reads ``root``)."""
    target = root / key[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (_DJANGO / key[0]).read_text(encoding="utf-8")
    if old not in source:
        raise LookupError(f"{old!r} is not in django/{key[0]}")
    target.write_text(source.replace(old, new, 1), encoding="utf-8")
    return root


def ledger_version_of(pins: Pins) -> str:
    """The one ``verified_against`` of the ledger entries that cover ``pins``."""
    (version,) = {ledger_version(key) for key in pins}
    return version


def stale_first_digests(pins: Pins, installed: str) -> dict[tuple[str, str], str]:
    """When the ``installed`` Django is the ``verified_against`` version of a function, its first
    reviewed digest must be the installed one: the functions where it is not, with the installed
    digest. Nothing is checked against another version (the canary on Django main)."""
    return {
        key: digest
        for key, digest in installed_digests(pins).items()
        if ledger_version(key) == installed and pins[key][0] != digest
    }


def with_another_reviewed_digest_first(pins: Pins) -> Pins:
    """``pins`` with another reviewed digest in front of each set, so the installed one is not the
    first: what the table looks like on Django main after an upstream change was reviewed."""
    return {key: ("0" * 16, *reviewed) for key, reviewed in pins.items()}


def header_names() -> set[tuple[str, str]]:
    """``(path, name)`` of every function the ``# Ported from`` headers of ``PORT_FILES`` name."""
    names: set[tuple[str, str]] = set()
    for relative in PORT_FILES:
        text = (_SRC / relative).read_text(encoding="utf-8")
        for match in _HEADER.finditer(text):
            names.update((match["path"], name.strip()) for name in match["names"].split(","))
    return names
