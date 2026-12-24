# ADR-0017: Instances of a plain model are built without `Model.__init__`

- Status: Proposed
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - decided on 2026-12-24 that faster object building goes into 0.1.0 (#118);
  acceptance of this text is to be confirmed by the maintainer
- Architect review: not run; reviewed with the code in the PR
- Clarifies: [ADR-0002](0002-pipeline-contracts.md) Decision 4 (the materializer ends in `Model.from_db`: for a plain
  model it ends in the function of Decision 1) and [ADR-0010](0010-async-fetch-modes-afetch.md) Consequences (the 10%
  threshold, see Consequences below). The marks in those ADRs are added when this one is Accepted.

## Context
Building the instances is the largest part of the CPU time of a list. `Model.from_db` calls the class with every
value; `Model.__init__` (`django/db/models/base.py`) then sends `pre_init` and `post_init`, walks the fields and runs one
`setattr` per value. For most models nothing can tell: no receiver, no override, and a field descriptor whose
assignment is a write to `__dict__`.

Some models can tell: an `__init__` that computes something, a `post_init` receiver, a field whose descriptor converts
the value (`FileField`), a tracker that overrides `__setattr__`. For them the result must stay Django's.

## Options
### Option A - leave it
+ Nothing to maintain. - A list of 1000 rows spends about 40% of its materialization on calls without an effect.

### Option B - skip `Model.__init__` when nothing can observe it
+ Faster for most models, without a setting. - The conditions depend on Django internals and must be checked at every
upgrade.

### Option C - an opt-in on the model or the QuerySet
+ No condition to get wrong. - Nobody finds it, and a wrong opt-in silently drops a receiver.

## Decision
Option B.

1. **What is built.** `_django.instances.plain_from_db` returns a function that creates the object with
   `object.__new__`, gives it a `ModelState` (`adding=False`, the alias, the fetch mode) and writes the loaded values to
   its `__dict__` in the model's field order. A deferred field is left out, as Django leaves it out. The materializer
   uses it for the root model and for each `select_related` model.
2. **What is plain.** All of these hold, otherwise Django's `from_db` runs as before:
   - `from_db`, `__init__`, `__new__` and `__setattr__` are Django's (or `object`'s), no base class after `Model` in the
     MRO has an `__init__`, and the metaclass does not override `__call__`;
   - the class attribute of every concrete field is exactly a `DeferredAttribute` or a `ForeignKeyDeferredAttribute`;
   - neither `pre_init` nor `post_init` has a receiver for the model.
3. **When it is asked.** Once per evaluation and model, never cached: a receiver can be connected, and a method
   replaced, at any time. It costs about 2 µs for a model of 8 fields.
4. **No setting.** A model that must be built by Django has one of the hooks above by definition.

## Consequences
+ Materializing 1000 books takes about 0.6 times the CPU time.
+ Hooks run exactly as often as under Django, with the same arguments.
- `Model.__init__` and `Model.from_db` are ported: their AST is pinned, and a change in Django must be read against
  the conditions of Decision 2.
- A library that replaces `Model.__init__` itself **before** `asyncopation` is imported is not noticed, because the
  replacement is then what we take for Django's. Replaced later, it is.
- A profiler or a debugger that counts calls of `Model.__init__` sees none for a plain model.
- **The threshold of ADR-0010 is exceeded.** That ADR reopens its decision (every loaded instance knows its peers) when
  materializing 1000 rows costs more than 10% more with `FETCH_RAISE_PEERS` than with `FETCH_RAISE`. In CPU time the ratio
  was 1.09-1.11 before this change and is 1.15-1.17 after it. The peers did not become slower, about 0.3 µs per instance
  before and after; the rest became faster, and the total with peers is about 40% lower than before. This ADR
  proposes to keep the peers. The benchmark and its threshold are unchanged; whether to keep, raise or restate the
  threshold is the maintainer's decision.

## Validation
- `tests/unit/engine/test_plain_instances.py`: the raw `__dict__` and `_state` of the instances, in order, equal Django's
  (root, `select_related`, deferred fields, multi-table inheritance, annotations, known related objects); for each hook of
  Decision 2 what it saw equals what it saw under Django, for the root and behind `select_related`; hooks added later.
- The differential suites on PostgreSQL, MySQL and MariaDB.
- `tests/unit/django_drift`: the AST of `Model.__init__` and `Model.from_db`.
- `make bench-micro`, cases `fetch_mode.materialize1000`.
