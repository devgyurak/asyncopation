# ADR-0019: `AsyncModel`, a mixin with Django's names for the instance methods

- Status: Accepted
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - decided on 2026-12-24 that the mixin goes into 0.1.0 (#120). Acceptance of this text
  was given by the maintainer on 2026-12-25
- Architect review: not run; reviewed with the code in the PR
- Clarifies: [ADR-0014](0014-async-writes.md) Decisions 1 and 2 (`asave()` as a method; what counts as a model's own
  `asave()`), [ADR-0013](0013-async-collector-and-adelete.md) Decision 1 (the mixin's `adelete()` is not an override) and
  [ADR-0010](0010-async-fetch-modes-afetch.md) Decision 4 (the full `refresh_from_db()`, of which it ports one call). The
  marks in those ADRs were added when this one was accepted (2026-12-25).
- Amended: 2026-12-25 (#132, PR #137) - Decisions 3, 4 and 6 (`adelete(obj)` calls a model's own `adelete()`; the mark works for `adelete()` too); decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-26 (#147, PR #150) - Decision 5 (a `get()` of the QuerySet class is called through its declared version); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE (architect review 2026-12-26)
- Amended: 2027-01-02 (#191, PR #198) - Consequences (the type-checker note now names why type checkers still see `Model`'s methods: ours are plain functions returning a coroutine and set `alters_data`; django-types 0.25.0 matches Django 6.1's keyword-only `asave()` signature); approved by: maintainer (@devgyurak), 2027-01-02 (confirmed in the session that wrote PR #198); architect verdict: APPROVE WITH CHANGES (architect review 2027-01-02, required changes applied)

## Context
`await book.asave()`, `book.adelete()` and `book.arefresh_from_db()` are Django's documented names. They run the
synchronous method in a thread, on Django's own connection: outside the caller's `async_atomic` block, where a write
raises `TransactionEscapeError`. Ours are the functions `asave(book)` and `adelete(book)`, because a method would need
the class (ADR-0014 Decision 1). Code and tutorials written for Django keep the wrong spelling, and a call that was
missed in a migration is only noticed inside a block. An async `refresh_from_db()` did not exist at all.

## Options
### Option A - the functions only
+ Nothing to add. - The familiar spelling stays the wrong one.

### Option B - replace the methods of `django.db.models.Model`
+ No model changes. - Monkeypatching: the admin and other packages would change connection without knowing it. Excluded
by ADR-0006.

### Option C - a mixin the model's author adds
+ Explicit, per model, and one word long. - A model's own `save()` needs the same care as with the functions.

## Decision
Option C.

1. **`class Book(AsyncModel, models.Model)`.** A plain class without fields, so there is no migration to make. Exactly three
   methods, with Django's signatures: `asave()`, `adelete()`, `arefresh_from_db()`. They are coroutine functions, as Django's
   are: a refusal is raised when they are awaited. Managers are not part of it: `aobjects` is declared on its own
   (ADR-0009).
2. **Order of the bases.** `AsyncModel` after `models.Model` would have no effect. The class statement raises `TypeError`.
3. **Overrides are never skipped.** The base implementation runs when nothing else has to:
   - each class that overrides `save()`, `delete()` or `refresh_from_db()` needs an `async def` twin of its own, in the same
     class or in one that derives from it (a mixin beside it cannot know of it). One twin stands for one override:
     `super().save()` goes on to the `save()` of the next class, and `super().asave()` would pass it when that class has no
     `asave()`. Of several twins that could stand for the same override, all count for that one, because nobody can tell
     which it is. Django's own `asave()` in a class body is no twin. The method raises `NotImplementedError` instead. An override behind Django's own method, which Django does not
     run either, needs none;
   - `delete = None`, which switches the method off, is an override: Django raises, and ours is refused, also by the function;
   - a twin in a class that derives from `AsyncModel` ends in `await super().asave(...)`, which is the mixin's, so it needs no
     `@asave_override`. `asave(obj)`, `acreate()` and the others call it;
   - an `asave()` marked with `@asave_override` stands for every `save()` from its class on (ADR-0014 Decision 2): the way out when
     a class of another package has a `save()` only. There is no such mark for the other two methods; a twin that does the
     work itself, with `aq(...)` in place of `super()`, never reaches the check;
     *Amended 2026-12-25 (#132, PR #137): the mark, now `@async_override`, works for `adelete()` too, for one override like a twin; `adelete_base()` makes
     the same check. A twin stands for an override only while it runs: a method of another name that calls `super().adelete()` goes on behind its class, and an override there is refused. The class is that of the code which makes the call, not of the one that awaits it
     ([ADR-0023](0023-declared-async-overrides.md) Decision 3);*
   - an `asave()` marked with `@asave_override` in a class behind the mixin is called, with the arguments that were given;
   - any other twin in a class behind the mixin is refused: it would end in Django's method.

   The check is made in the mixin's methods and by the system checks, so what a twin does before `super()` has happened when
   it raises.
4. **The functions stay strict.** `adelete(obj)` and `arefresh_from_db(obj)` refuse a model with a method of its own, as
   before: the caller calls that method. The mixin's own methods do not count as such.
   *Amended 2026-12-25 (#132, PR #137): `adelete(obj)` calls the model's own `adelete()` when it is a twin or marked, as `asave(obj)` does, and refuses only what
   would be skipped; W002 (Decision 6) follows. `arefresh_from_db(obj)` is unchanged ([ADR-0023](0023-declared-async-overrides.md)).*
5. **`arefresh_from_db(obj, *, using, fields, from_queryset)`** is a function too. It is Django's method around one `get()`;
   `from_queryset` may be an `aq()` QuerySet or an `aobjects`. A `get()` of the project's own QuerySet class is not called, as with
   `aq(qs).aget()` (*amended 2026-12-26 (#147, PR #150): a declared `aget()` is called in both, and a `get()` without one is refused,
   [ADR-0023](0023-declared-async-overrides.md) Decision 11*). What a refresh writes is not checked against changes other tasks made while
   the query ran, as in Django; ADR-0010 Decision 8 is about loads nobody asked for by name.
6. **System checks.** `asyncopation.W001` also covers `AsyncModel`s; `asyncopation.W002` names those whose `adelete()` or
   `arefresh_from_db()` is refused. *Clarified 2027-01-02 (#195, PR #204): `asyncopation.W004` looks at the managers of `AsyncModel`s too ([ADR-0023](0023-declared-async-overrides.md) Decision 11).*
7. **Migrations** write the class as `asyncopation.AsyncModel`.

## Consequences
+ Django's spelling takes part in the block. `auser.acheck_password()` of Django, which ends in `self.asave()`, does too.
- A migration that creates such a model imports `asyncopation`: a project that removes the package edits it.
- Code of other packages that calls `obj.asave()` changes connection with the model. Inside Django's `transaction.atomic()`,
  and so in a `TestCase`, that write is outside the transaction and is not rolled back.
- Type checkers see the methods of `Model`: ours are plain functions returning a coroutine, incompatible with `Model`'s
  `async def` methods (reported on every `AsyncModel` subclass), and set `alters_data` on that function type (reported on the
  assignment), so they stay behind `if not TYPE_CHECKING:`. *Amended 2027-01-02 (#191, PR #198): django-types 0.25.0 now
  matches Django 6.1's keyword-only `asave()` signature; the earlier "stubs still allow positional arguments" reason no
  longer holds.*

## Validation
- `tests/unit/writes/test_async_model.py`: signatures, every combination of Decision 3, the order of the bases, the checks,
  what a migration writes.
- `tests/integration/writes/test_async_model.py`: the cases of `asave(obj)` and `adelete(obj)` through the methods, beside
  Django's synchronous ones: values, rows, signals, statements, errors.
- `tests/integration/test_arefresh_from_db.py`: `refresh_from_db()` beside ours, as a function and as a method: values,
  relation caches, statements, errors.
