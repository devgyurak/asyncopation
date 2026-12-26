# ADR-0024: Oracle through python-oracledb's Thin mode

- Status: Proposed
- Date: 2026-12-26
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-12-26, on the first draft); the required changes are in this text: the pool and `terminate()`,
  Decision 7 rewritten, both measured, unsupported claims corrected. One differs: the wrapper is composed as on MySQL, so no guard list grows

## Context
Issue #157 adds `django.db.backends.oracle` to the supported engines. The rules stay: Django's compiler builds the SQL without I/O (ADR-0008), a
driver behaves like Django's own connection (ADR-0003), and `src/` has no thread hops.

**Django 6.1.4's backend** (read, `django/db/backends/oracle/`):
- It uses python-oracledb and needs Oracle 19c or later.
- Building SQL reads two facts of the server: its version (`oracle_version`, which connects on first use) and whether `LIKE` works or `LIKEC` is
  needed (`operators` and `pattern_ops`, set after one query). With both filled in, about a dozen query shapes compiled for 19.3 and 23.26
  with a stub in place of `oracledb` and no database.
- `operations.py` and `utils.py` import `oracledb` through `base.py`, which also sets `NLS_LANG` in the environment. Django does both itself when
  it loads this engine.
- Its cursor does work per statement: `%s` becomes `:argN`, parameters get input sizes (`OracleParam`), numbers are fetched as text and converted.
- `RETURNING ... INTO` puts `BoundVar` objects into the parameters while compiling; values come back through them, not as rows.

**python-oracledb 26.2.0** (measured on 2026-12-26 with Oracle Free 23.26 and Oracle XE 21.3 in GitHub Actions; both gave the same results):

| Question | Result |
|---|---|
| asyncio | Thin mode only. In a process in Thick mode our connection fails with DPY-2053; after our first connection `init_oracle_client()` fails with DPY-2019 |
| A synchronous Thin connection in the same process | works |
| Autocommit switched off, a commit or a rollback, switched on again | behaves as a transaction |
| `RETURNING INTO` | one row and `executemany()` with three rows give their values |
| LOB columns | the default is an `AsyncLOB`, which Django's converters do not know. 300 rows: 0.02 s fetched as `LONG` types, 0.05 to 0.20 s with `fetch_lobs=False`, 0.11 to 0.14 s read one by one. Only the first also leaves `IS JSON` columns as text, as Django needs them |
| `cursor.lastrowid` | a ROWID string, not a key |
| An error inside a transaction | the transaction goes on, as on MySQL |
| A connection returned to the pool in a transaction | rolled back |
| A second statement while a cursor is open, and fetching after a commit | both work |
| Two tasks on one connection | the driver runs them one after the other |
| A cancelled task, the server computes | the server stops at once (2 ms); the session and its transaction survive |
| A cancelled task, the server waits (a row lock, `DBMS_SESSION.SLEEP`) | **the task does not end until the server's wait does.** The driver sends a break and waits for the answer without a limit; asyncio connections have no out-of-band break. A lock wait lasted until the script's limit of 280 s |
| `AsyncConnection.terminate()` in all these cases | closes at once, without an `await`. The pool of python-oracledb would lose the slot |
| 34,660 cancels at random moments around the end of a short statement, each followed by a query with a value of its own | no wrong answer, no connection lost |
| Django 6.1.4: forward foreign key prefetch, and `pk__in` on a composite key, with 1001 keys | **fails on 23.26** (ORA-01722, ORA-00906), works on 21.3. Up to 1000 keys, and reverse prefetches, `pk__in` and `in_bulk()` with 1200, work on both |

The runs are 51959777083, 51960133776, 51960977245, 51961320824 and 51962211202 of the workflow `oracle-spike`.

## Options
### A - python-oracledb in Thin mode, a pool of our own
+ The driver Django uses, so values and errors have one source; asyncio without threads; Django's parameter code can be reused.
- No Thick mode in the process. The cancel and the pool need code of ours.

### A2 - the same with python-oracledb's pool
+ Less code. - It has no way to drop a connection at once: `drop()` and closing talk to the server, which does not answer while it waits. By
reading, its background task holds the pool's lock during a logoff, so one stuck connection blocks every borrow, and closing the pool waits for
borrowed connections without a limit.

### B - Thick mode, or the synchronous driver, in threads
+ Thick-only features. - Breaks non-negotiable 1; it is what Django does already.

### C - Another driver
Not looked into further: values and errors would have to be matched with those of the driver Django uses.

### D - Leave Oracle unsupported
+ No work, no CI time. - The request of the maintainer for 0.2.0.

## Decision
**Option A.**

1. **Driver and versions.** `asyncopation.drivers.oracle` is the only importer of `oracledb`, behind an `oracle` extra with `oracledb>=26.2,<26.3`:
   we rely on what a cancel does, so each minor version is taken by hand, with the cancel tests. Servers: Oracle 19c and later, as Django. CI runs
   23 (Oracle Free) for every pull request and 21 (XE) every night. We have no 19c to test with, and the guide says so.
   The guards learn the driver: `oracledb` in `DRIVER_LIBS` (A104), Django's Oracle modules that re-export it, the import contract of the drivers.
2. **Thick mode is refused.** `open()` raises `ImproperlyConfigured` in a process in Thick mode. The reverse, Django's connection asking for Thick
   mode after ours, fails in python-oracledb; the guide names both. Thin mode has no native network encryption: use TLS.
3. **Compile-only wrapper**, composed as on MySQL (ADR-0008 Decision 5): `CompileOnlyMixin`, Django's `BaseDatabaseWrapper`, the feature and
   operation classes of the Oracle backend, and its attributes ported with a drift pin. Django's real Oracle wrapper is not used, so the list of
   modules that may import a real one (A102) stays as it is. `OracleServerInfo` has the version and the `LIKE` or `LIKEC` answer; `open()` reads
   both once (`SupportsServerData`), the second with Django's own query.
4. **Parameters and values.** Django's pure code is reused through `_django/oracle_params.py`, for `drivers/oracle` only: placeholders,
   `OracleParam`, input sizes, number converters. LOB columns are fetched as `LONG` types, so no `AsyncLOB` reaches a converter. The session is set
   up as Django does, once per physical connection. ORA-02091 around an integrity error becomes `IntegrityError`, also at commit.
5. **`RETURNING INTO`.** The driver reads the `BoundVar`s after the statement and returns them as `ExecResult.rows`, several for an update;
   `lastrowid` stays `None`. The engine does not change. `abulk_create()` leaves keys unset, as Django does on Oracle.
   `OPTIONS["use_returning_into"] = False` is refused with `ImproperlyConfigured`: it needs further queries after each insert.
6. **A small pool of our own** in `drivers/oracle`, over `connect_async()`: a list of idle connections, the last returned lent first; turns in the
   order of asking; `min_size`, `max_size`, `timeout` and `max_waiting` with the names and defaults of the other drivers, in
   `DATABASES[alias]["ASYNCOPATION"]["pool"]` as on MySQL, because `OPTIONS["pool"]` would switch on Django's own. No background task.
   A connection is opened by the borrow that needs it. Opening one, turn included, is bounded by `timeout`. `OPTIONS["pool"]` keeps its meaning for
   Django's connection. ADR-0001 Decision 8 rejected a pool of our own for asyncmy, whose pool can drop a closed connection; this one cannot.
7. **A cancel ends within a bound.** Every call that waits for the server (statement, fetch, commit, rollback, savepoint, health check) runs in a
   task of its own. The caller waits with `asyncio.wait()`, not `shield()`, and drops its reference to the task before an error leaves the frame
   (ADR-0003 Decision 4). When the caller is cancelled:
   - A call that had already ended is not broken off; its result or error is read and dropped.
   - Otherwise the inner task is cancelled once, which sends the break, and gets 0.5 s.
   - If it does not end in time, or the caller is cancelled again, the connection is closed with `terminate()`, which awaits nothing. The driver
     keeps the inner task until it ends and reads its error; `close()` waits for it.
   - The break counts as answered only if the task was cancelled exactly once (`cancelling() == 1`) and ended as cancelled.
   - Between `begin()` and the end of the transaction the connection is always closed (ADR-0003 Decision 7), by a flag of our own. A cancelled
     `commit()` leaves its outcome unknown (ADR-0001 Decision 6c).
   - Outside a transaction it goes back to the pool only after an answered break and a `rollback()` within 0.5 s. Otherwise it is closed.
   - The caller gets its first `CancelledError`; no error of the cleanup replaces it.

   A cancelled fetch of a **stream** follows the same rules; a body cancelled between two fetches leaves nothing on the wire, so its cursor is
   closed locally. A cancelled **connect** closes its socket and gives its turn back. The rollback at the **return** of a connection has the same
   bound, and one that fails closes the connection. **`close()`** waits 5 s for borrowed connections, then terminates them.

   python-oracledb documents `terminate()` for connections whose event loop is gone. We use it while the loop runs; a test pins what it does.

   Measured: a computing query ended after 2 ms, a lock wait and a sleep after 0.5 s, each at once when cancelled twice, in a transaction and
   outside. The task costs about 0.01 ms per statement (76 to 81 µs without, 87 to 96 µs with it).
8. **What a cancel cannot do.** An abandoned session goes on until its wait ends. Until then its transaction keeps its locks; then it is rolled
   back. Outside a transaction a cancelled write that waited for a lock **is still written** when the lock is free (measured). MySQL without
   `kill_on_cancel` does the same (ADR-0003 Decision 7). Stopping the session on the server is not part of this ADR.
9. **Transactions.** `begin()` turns autocommit off, which sends nothing; `commit()` and `rollback()` turn it on again. Savepoints are SQL.
   Oracle cannot release one, so `release_savepoint()` does nothing and is still counted, as Django counts it.
   `Capabilities`: `server_side_cursors=True`, `rollback_discards_open_streams=False`.
10. **Results are Django's**, including what Oracle does differently: empty strings are NULL, no `ignore_conflicts`, no `select_for_update()` with
    a slice. A declared query compared with `""` has to become `IS NULL` as in `filter()`; today it does not (ADR-0020).
11. **One deliberate difference:** a forward foreign key prefetch with more than 1000 keys works on 23.4 and later, where Django 6.1.4 fails. We split
    the keys. A `pk__in` the project writes itself goes through Django's compiler and fails as it does there.
12. **Development and CI.** The image has 6.5 GB and the server took 2.1 GB of memory, so `make db-up` does not start it; it has its own target.
    Preparing the server took 75 s in CI.

## Consequences
- A project that needs Thick mode cannot use Asyncopation on Oracle.
- `asyncio.timeout()` around a statement that waits can take up to 0.5 s longer.
- After cancels the server can hold more sessions than `max_size`; a profile with a limit needs room.
- python-oracledb resolves the host name with a blocking call each time it opens a connection. That stops the event loop for as long as the lookup
  takes. An address, or a resolver on the same machine, avoids it. Resolving it ourselves would need a thread.
- The pool is ours to maintain. An upgrade of python-oracledb repeats the cancel tests.
- Our driver code creates tasks: the inner ones of Decision 7. ADR-0004 Decision 3 allowed only the KILL worker.

## Amendments of other ADRs
They are written into those ADRs by the pull request that brings the code, and decided here:
- ADR-0001 Decision 6 (a connection after a cancel) and 8 (the pool, its options and counters).
- ADR-0003 Decision 2 (server data), 4 (ORA-02091), 5 (streams) and 7 (the cancel rule).
- ADR-0004 Decision 3 (tasks of the driver) and 5 (bounded close).
- ADR-0008 Decision 5 (the Oracle wrapper).
- ADR-0020 (a declared query compared with `""`).

## Validation
- `tests/unit`: the compile-only wrapper for 19 and 23 opens no connection; parameters and values against Django's cursor; the refusals of
  Decisions 2 and 5; the pool with waiters after several cancels; drift pins of everything reused, in `docs/django-api-ledger.toml`.
- `tests/integration` with `ASYNCOPATION_DB=oracle`: the differential suite, writes, `async_atomic`, streams and `raw()`; a forward prefetch with
  1001 keys on 23.
- Cancels: once, twice and on every step of the loop, for every kind of call of Decision 7, inside and outside a transaction, and during acquire,
  return and `close()`; all tasks at once. The task ends within 1 s, the next statement of another task gives the right answer, nothing of the
  transaction stays, and the loop's exception handler is not called.
- No reference cycle keeps the locals of the caller alive after an error, as for the other drivers.
- E2E on Oracle, and a benchmark against Django's ORM.
