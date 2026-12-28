# ADR-0016: Django's own connection inside an open block

- Status: Accepted
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - direction decided on 2026-12-24: refuse Django's own writes inside an open
  `async_atomic` block before 0.1.0, warn about reads, offer an explicit way out; acceptance of this text was given by the maintainer on 2026-12-25
- Architect review: APPROVE WITH CHANGES (2026-12-24); the changes are in this text and in the code
- Amended: 2026-12-25 (#129, PR #134) - Consequences (many-to-many writes exist); decided by [ADR-0021](0021-related-manager-writes.md), whose architect review covers it; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0021, 2026-12-25, required changes applied)
- Amended: 2026-12-27 (#157, PR #166) - Decision 4 (`ALTER SESSION` passes, as `SET` does) and Validation; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #166); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)
- Clarifies: [ADR-0013](0013-async-collector-and-adelete.md) Decision 10 and
  [ADR-0014](0014-async-writes.md) Decision 4 (what a synchronous receiver does on Django's connection inside a
  transaction of ours is refused or warned about now, no longer only documented),
  [ADR-0001](0001-connection-ownership.md) Decision 9 (which calls this a documented limitation) and
  [ADR-0008](0008-compile-only-wrapper-reachability.md) Decision 6 (what "any other use of a sync connection" means, see
  Decision 1). The marks in those ADRs were added when this one was accepted (2026-12-25).
- Amended: 2026-12-27 (#158, PR #168) - Decision 3 (an open `rolled_back()` and a class of `RollbackTestCase` count like an open block); decided by [ADR-0025](0025-test-rollback.md) Decision 8, whose architect review covers it; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #168); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0025, 2026-12-27, required changes applied)
- Amended: 2026-12-28 (#159, PR #171, PR #173) - Consequences (a session of our own store and our `alogin()` are part of the block); decided by [ADR-0026](0026-authentication-and-sessions.md) Decision 6; approved by: maintainer (@devgyurak), 2026-12-28 (approval of ADR-0026 in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0026, 2026-12-28, required changes applied)
- Amended: 2026-12-28 (#159, PR #171) - Decision 4 (in a test that rolls back, a session that synchronous code loads or deletes is refused, not only warned about); decided by [ADR-0026](0026-authentication-and-sessions.md) Decision 4; approved by: maintainer (@devgyurak), 2026-12-29 (confirmed in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)

## Context
`async_atomic` pins a connection of our pool. Django's own `obj.asave()`, `obj.adelete()`, `objects.acreate()`,
`book.tags.aadd()`, a synchronous signal receiver and third-party code run on Django's connection, another session of the
server. Inside a block they

- **commit on their own**: a rollback leaves their rows (measured on the three databases,
  `tests/integration/transaction/test_django_methods.py`);
- **do not see** what the block wrote;
- **wait for ever** when they touch a row the block has locked: PostgreSQL has no limit by default.

Nothing raises. `asave(obj)` and `obj.asave()` differ by one dot, and for many-to-many writes the wrong form is
the only one Django users know, because we have no replacement yet. The guide documents it, which does not help who
has not read it.

What decides the moment: a call that is refused now can be allowed later without breaking anyone; one that works now
and raises later breaks code. 0.1.0 is not released.

Facts from Django 6.1.3 (`D` = `django`):

- `connection_created` (`D/db/backends/signals.py`) is a documented signal. `BaseDatabaseWrapper.connect` sends it at the
  end of every connect and reconnect, in the thread that connects, with the `DatabaseWrapper`, before the first statement of the
  user runs (`D/db/backends/base/base.py:259`).
- `connection.execute_wrapper()` is the documented way to put a function around every statement. It is a context
  manager: it appends to the list `connection.execute_wrappers`, which is not documented, and **pops the last entry** on exit
  (`base.py:769-778`). `CursorWrapper.execute` and `executemany` call the wrappers, the first of the list outermost
  (`D/db/backends/utils.py:86-92`). `callproc()` and driver methods reached through the cursor (`copy()`) do not.
- `sync_to_async` runs the thread with a copy of the caller's Context, so the thread sees which pins the caller has.

## Options
### Option A - Document it
+ no code between Django and its connection.
- silent data errors stay possible, and refusing them later is a breaking change.

### Option B - Check Django's connections (chosen)
A wrapper on every connection Django opens looks up whether the calling Context is inside an open block of the
same alias.
+ covers every path at the one place all of them pass, third-party code included; nothing is patched, and our own path (the
  driver) is not touched.
- one dictionary lookup per statement of Django's connections; a list that is not public API; code that worked by
  accident (a receiver that writes an audit row) raises until it says that it means it.

### Option C - Refuse by name
Replace `Model.asave` and the others, or check in `pre_save`.
- a patch of Django, or a receiver that turns off `can_fast_delete` and costs every save; both miss
  `bulk_create`, `update()`, many-to-many rows and raw SQL.

## Decision
Option B.

1. **`configure()` installs the check once** (`connection.django_guard.install`): a `connection_created` receiver puts one
   function into `execute_wrappers` of each connection Django opens. The connection comes with the signal, so nothing reads
   `django.db.connections`.
   ADR-0008 Decision 6 forbids `.cursor()`, `connect`, `django.db.transaction` "and any other use of a sync connection" in
   `src/`. The operations it names make a sync connection do our work. This one does not: Asyncopation originates no
   statement, opens nothing and changes no transaction there. It reads `alias`, inserts into the list, and passes a
   statement of the caller on or refuses it; who never uses Django's connection never runs it. So the three exceptions to
   non-negotiable 1 stay three. This reading is limited to those two accesses; the maintainer confirmed it on 2026-12-25.
2. **First in the list.** So it is the outermost, and the `pop()` of an `execute_wrapper()` block in which the connection is
   first opened removes the user's wrapper and not ours. A reconnect finds it in place and adds nothing.
3. **Only an open block counts, of the same alias.** The pin of the Context must be there and its block not have ended
   (`executor.block_open`; a block whose event loop was closed has ended). A task that was created inside the block and lives
   longer may use Django's connection once the block has ended; `on_commit` hooks run after the pin is released, so they may
   too. While the block is open, a child task and a thread of it are refused like the owner.
   The transactions Asyncopation opens itself count as well: `adelete()`, `aget_or_create()` when it creates and
   `aupdate_or_create()` send their signals inside one, so a synchronous receiver runs in it. (`asave()` and `acreate()` send
   theirs outside, ADR-0014 Decision 4.) What a receiver writes there would survive the rollback in the same way. Only
   warning in these cases was considered and not chosen: it can be relaxed later, not tightened. The message names the
   methods, for who opened no block.
   *Amended 2026-12-27 (#158, PR #168): in tests, an alias that `rolled_back()` holds, and those of a `RollbackTestCase` class from `setUpClass()` to its
   end, count as if a block were open: for the whole process, not only in the Context (ADR-0025 Decision 8).*
4. **What the statement does decides** (`connection.statements.statement_kind`, by keywords, with literals, quoted names and
   comments taken out; of several statements in one string the strictest):
   - a write, a row lock (`FOR UPDATE`, `FOR SHARE`, `LOCK IN SHARE MODE`), DDL and whatever is not recognised raise
     `asyncopation.TransactionEscapeError` before the statement is sent. A `RuntimeError`, not a `DatabaseError`: a retry loop
     must not swallow it;
   - a read of a table warns with `asyncopation.TransactionEscapeWarning`, a `RuntimeWarning` of its own so that a project can
     turn just this one into an error, and runs. It can become an error later. The warning names the table, not the
     statement, so that the interpreter's once-per-text memory stays small. Reads of no table and of the server's
     catalogs, which Django sends when it connects, are silent. *Amended 2026-12-28 (#159, PR #171): in a test that rolls back,
     a session of `asyncopation.sessions.db` that synchronous code loads or deletes raises `TransactionEscapeError` before the read (ADR-0026 Decision 4)*;
   - transaction control and `SET` pass: they accompany a statement that is judged itself.
     *Amended 2026-12-27 (#157, PR #166): so does `ALTER SESSION`, with which Oracle changes the settings of a session, as `SET` does on the
     other databases. It changes no data and does not commit. `ALTER SYSTEM` and every other `ALTER` still raise.*
5. **`asyncopation.allow_django_connection()`** is the way out, a synchronous context manager for async and synchronous
   code: an audit row that must survive a rollback, `alogin()`, a receiver that means it. For a receiver of a package that
   cannot be edited it goes around the call that sends the signal: `with allow_django_connection(): await adelete(obj)`. It
   lifts the check for Django's connection and moves nothing: `asave(obj)` in it is still part of the block.
   Each use is an entry of its own in a contextvar, added to and removed from the value it finds, and invalid once its `with`
   block ends. The receivers of one signal share a Context and Django writes copies of it back; a flag that is reset to
   the value it had would stay set there. A task started inside loses the permission with it.

## Consequences
- The mistake is an error at the line that makes it, in the first test that runs it.
- `alogin()`, `request.session.asave()` and the database cache inside a block need `allow_django_connection()`.
  *Amended 2026-12-28 (#159, PR #171, PR #173): not `request.session.asave()` of `asyncopation.sessions.db`, which is part of the block, and not `asyncopation.auth.alogin()` ([ADR-0026](0026-authentication-and-sessions.md)).*
- **Some raise only at times**, so a test can pass and production raise: `request.auser()` writes when the session was
  signed with a fallback secret key or no longer verifies, a read of the database cache deletes expired entries,
  `ContentType.objects.get_for_model()` inserts a missing row.
- A synchronous receiver that writes now makes the `adelete()`, `aget_or_create()` or `aupdate_or_create()` that sends its
  signal fail and roll back. Before, its row stayed when the deletion did not.
- Refused too, as ADR-0001 Decision 3 has it for our own connection: a receiver that shares a Context with another
  receiver's open block, and the consumer of an async generator that is suspended inside a block.
- **Not covered:** `cursor.callproc()` and the driver's own cursor methods; a connection opened before `configure()` ran
  (a query in the `ready()` of an app listed before `asyncopation`); code that does not carry the Context
  (`loop.run_in_executor`, a plain `threading.Thread`, a generator step run by another task); a statement after a Context
  write-back dropped the pin (ADR-0001 Decision 3: only a task can find it again, not a thread); a second alias of
  the same database; a `SELECT` of a function that writes, which at most warns; a string with an escape the reader does not
  know; what MySQL runs from a `/*! ... */` comment.
- The warning cannot point at the caller's line: the read runs in a thread, whose stack has no frame of theirs. As an
  error it is raised at their `await`.
- With `DEBUG`, a refused statement is in `connection.queries`: Django logs around the wrappers.
- The keyword reader is no SQL parser. It errs towards raising.
- `execute_wrappers` is recorded in the ledger; unit tests pin the order of the wrappers and the `pop()`.
- Many-to-many writes, which Asyncopation does not have yet, are now refused in a block instead of leaving it. *Amended 2026-12-25 (#129, PR #134):
  `aq(book.tags).aadd()` and its relatives exist and belong to the block ([ADR-0021](0021-related-manager-writes.md)).*
- Cost: about 0.06 us per statement of Django's connections outside a block (Python 3.13, measured with the wrapper called
  directly) and about 7 us to classify one inside a block. Nothing on the driver's path.

## Validation
- `tests/unit/connection/test_django_guard.py`: the reader's table of statements, the open and the ended block, a closed
  loop, another alias, the way out with overlapping uses, a write-back and a task that outlives it, the position in the
  list, one entry after a reconnect, a copied connection, the warning as an error through `sync_to_async`.
- `tests/integration/transaction/test_django_methods.py` on PostgreSQL, MySQL and MariaDB (*#157, PR #166:* and on Oracle, without `aexplain()`): Django's writes and many-to-many
  writes raise and leave no row; a row lock raises instead of waiting; a read and `aexplain(analyze=True)` warn; a writing
  receiver of `adelete()`, `aget_or_create()` and `aupdate_or_create()` raises, one of a multi-table `asave()` runs; what is
  allowed survives the rollback.
- `tests/e2e/test_site.py`: a view whose block calls Django's `obj.asave()` fails and leaves no row.
- The complete integration suite: nothing of Asyncopation's own uses Django's connection inside a block.
