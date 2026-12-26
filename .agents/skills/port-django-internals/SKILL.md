---
name: port-django-internals
description: Procedure for porting or reusing Django internals (ModelIterable, prefetch_one_level, Collector, fetch modes, get_or_create...) into async code with attribution, ledger entries and drift protection. Use before copying or importing any non-public Django code.
---
# Porting Django internals

1. **Research**: delegate to `django-researcher` with the entry point (e.g.
   `QuerySet._fetch_all -> ModelIterable.__iter__`). Get file:line call chain and I/O points.
2. **Decide reuse vs port** for each function:
   - no I/O -> import and reuse (ledger entry only);
   - I/O mixed with logic -> port into the owning layer.
3. **Port faithfully**: copy the function, keep names/branch order/comments, convert only the
   I/O lines to `await` calls on our layers. Add the header:
   ```python
   # Ported from django/db/models/query.py::ModelIterable.__iter__ @ 6.1.3
   # Changes: cursor iteration -> await driver.fetchmany(); otherwise identical.
   ```
   A202 enforces the header for `ported = true` entries: every `used_by` file must be a `.py` under
   `src/asyncopation/` and hold a *comment* with `Ported from django/<module path>.py` (the module
   `django.db.utils` -> `django/db/utils.py`; a package also accepts `.../__init__.py`; the path must
   directly follow `Ported from`, one header per Django file, not on a continuation line). Strings and
   docstrings do not count; the version and names are not compared (the drift test owns them).
4. **Ledger**: add or extend an `[[internal]]` entry in `docs/django-api-ledger.toml`
   (`module`, `names` (required; `"*"` = the whole module), `used_by`, `reason`, `verified_against = "<django version>"`; optional
   `signatures = { "Name.method" = "<str(inspect.signature(obj))>" }` with dotted keys quoted;
   `ported = true` when you port it without importing it - dotted names allowed, no `signatures`). Import it only inside
   `src/asyncopation/_django/` (A203). Every private attribute you access directly (`qs._fetch_mode`), inside `_django` or not,
   gets an `[[attribute]]` entry (`owner` dotted class path, `names`, `used_by`, `reason`,
   `verified_against`). `tests/unit/django_drift` verifies every entry against installed Django.
   A third-party package we rely on without importing it (asgiref `Local`) gets a `[[dependency]]`
   row (`package`, `names`, `used_by`, `reason`, exact `verified_against`); the installed version
   must equal it.
5. **Tests**: differential tests covering every branch you ported (backends included). A function
   split at its I/O seam cannot be AST-compared with ours: pin Django's function by digest in
   `tests/support/ported_drift.py` (`PORTED`; a Django function you call as it is because it runs no
   I/O on your paths goes into `REUSED`), and list the module with the header in `PORT_FILES`
   (`tests/unit/django_drift/test_ported_functions_drift.py` checks both). Each pin is the set of
   reviewed digests, the `verified_against` version's first; compute one with
   `function_digest("<path below django/>", "<qualname>")` (the same on Python 3.12 and 3.13+).
   When the `django-main` canary reports an unreviewed digest (leave `verified_against` alone):
   read the upstream diff of that function, and the module's import changes (the digest does not
   cover the module-level names it uses). If the port and the no-I/O claim still hold, add the new
   digest to its set with a comment (review date, upstream commit, what changed, why it is
   harmless), computed with `function_digest(path, qualname, root=<scratch copy of that Django's
   django/ package>)` (never change the locked environment). If they do not hold, do not add it:
   leave the canary red and tell the maintainer (adapt the port so it holds on both versions, or
   port a `REUSED` function that now does I/O and move it to `PORTED`, possibly with the next
   Django minor). Do not mark the pins `django_pin`: the canary must run them (ADR-0010 Decision 9).
   A port adapted to hold on two patch releases of the pinned minor is version-gated (ADR-0010
   Decision 9, amended in #15; the first was `ForwardManyToOneDescriptor.__get__`, until the floor
   moved to 6.1.4): one gate in the
   `_django` module that carries the port, chosen once at import from `django.__version__` (never
   compare `django.VERSION` with three or more components: Django main deprecates it), one function
   per variant (each unit-tested on the locked Django), both reviewed digests in the pin, and
   a tie test in `tests/unit/django_drift` asserting that the installed digest is the selected
   variant's.
   A port adapted to hold on Django main too: branch on `_django.release.AFTER_6_1` (it goes when the
   next minor becomes the floor), pin both digests, and list the function in `BY_RELEASE`
   (`ported_drift.py`), which is the tie test. `ABSENT` is the digest of a function main removed, and
   `MOVED` names the new place of one it moved. Expected values that differ are chosen in
   `tests/support/`.
6. **Verify**: `uv run python -m tools.guards` (no A201/A202/A203), `uv run lint-imports`.

When Django is upgraded: for each ledger entry, diff upstream between the old and new
`verified_against` versions (`git diff 6.1.3..6.1.4 -- django/db/models/query.py` in a Django
checkout), apply relevant changes to ports, bump `verified_against`, and keep only the new version's
digest in each set of `tests/support/ported_drift.py` (reviewed main digests go too: the canary
reports main again and it is reviewed against the new base; a function whose digest is the same in
both versions keeps its reviewed main digests, because the base they were reviewed against did not
change). A version-gated port loses its older
variant, its gate and its tie entry in the change that moves the lock and raises the `django` floor
to the newer patch (a maintainer decision).
