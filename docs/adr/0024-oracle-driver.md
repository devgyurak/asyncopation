# ADR-0024: Oracle through python-oracledb's Thin mode

- Status: Accepted
- Date: 2026-12-26
- Deciders: maintainer (@devgyurak) - accepted on 2026-12-27 for PR #162, the host name lookup (Consequences) included
- Architect review: APPROVE (2026-12-26, third round, after APPROVE WITH CHANGES twice); the required changes are in this text: the pool and `terminate()`,
  Decision 7 rewritten, both measured, unsupported claims corrected. One differs: the wrapper is composed as on MySQL, so no guard list grows
- Amended: 2026-12-27 (#157, PR #163) - Decision 10 and Validation (a declared query compared with `""` is `IS NULL` now); approved by: maintainer (@devgyurak), 2026-12-27; architect verdict: APPROVE (architect review 2026-12-27 of the final text, after APPROVE WITH CHANGES at 05ded762, required changes applied)

- Amended: 2026-12-27 (#157, PR #164) - Context (two rows of the measurements), Decisions 1 and 2 (the installed version is checked, and a wrong one or Thick mode concerns this alias only; the nightly run comes with the last pull request), Decision 6 (`open()` has a time limit), Decision 7 (a question after each cancel, a second cancel of a call that is left behind, what `close()` does with calls that do not end), Consequences (options that fetch a token are refused, among others), Amendments of other ADRs and Validation; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #165); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)

- Amended: 2026-12-27 (#157, PR #165) - Decisions 10 (LOB values) and 11 (which lists are split) and Validation; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #165); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)

- Amended: 2026-12-27 (#157, PR #166) - Decisions 9 (the release of a savepoint), 10 (errors and long texts in writes) and 11 (`abulk_update()` with composite keys) and Validation; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #166: the limit of long texts and what differs after a failed COMMIT were asked for one by one; the rest is what was measured); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)

- Amended: 2026-12-27 (#157, PR #167) - Decisions 1 (the nightly run on 21 exists) and 10 (a JSON object of the server on 21), Consequences (the throughput against Django's async ORM and WSGI, and connections without a pool) and Validation; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #167); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)
- Amended: 2026-12-29 (#160, PR #174) - Decision 6 (`ASYNCOPATION["password"]` calls the async password function for every new connection; `OPTIONS["access_token"]` is refused beside it, and OAuth or OCI tokens are not supported; `ASYNCOPATION["engine"]` names the canonical engine beside a project backend); approved by: maintainer (@devgyurak), 2026-12-29 in the PR #174 review, with [ADR-0027](0027-changing-database-passwords.md); architect verdict: APPROVE (architect review 2026-12-30, no change)
- Amended: 2026-12-31 (#157, PR #175) - Decision 10 (after a COMMIT that fails with an `oracledb.InterfaceError` the error is `django.db.InterfaceError`, and no ROLLBACK is asked for; after a `DatabaseError` it is sent only when the server has ended the transaction, because the driver closes the connection otherwise; as the code does, no change of behaviour); approved by: maintainer (@devgyurak), 2026-12-31, for the `InterfaceError`; for the ROLLBACK after a `DatabaseError` to be confirmed in the PR review; architect verdict: APPROVE (architect review 2026-12-31 of the final text, after APPROVE WITH CHANGES)
- Amended: 2026-12-31 (#160, PR #174) - Decision 6 (beside the password function a URL in `NAME` is `tcp://`, `tcps://` or `//` only, with `@` in its query only, because other schemes call a protocol hook; a login that fails gives up the local variables of python-oracledb's frames, which hold the password; `close()` ends a call of the function under way); approved by: maintainer (@devgyurak), 2026-12-31, with [ADR-0027](0027-changing-database-passwords.md); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-31, required changes applied)
- Amended: 2026-12-30 (#160, PR #174) - Decision 6 (`USER` is required; a credential-bearing `NAME` connect string is refused without echo; with `USER` set a URL with a scheme or leading `//` whose query value contains `@` or a valid descriptor is accepted, and an invalid descriptor or ambiguous slash address with `@` is refused without echo; a provider `CancelledError` becomes an `OperationalError` with it as cause; `OPTIONS["password"]` is ignored beside the function); approved by: maintainer (@devgyurak), 2026-12-31, after the merge of PR #174, with [ADR-0027](0027-changing-database-passwords.md); architect verdict: APPROVE (architect review 2026-12-30, changes verified)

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

**python-oracledb 26.2.0** (measured on 2026-12-26 with Oracle Free 23.26 and Oracle XE 21.3 in GitHub Actions; both gave the same results unless a row says otherwise):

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
| 169,972 cancels of a running `execute()`, fetch or insert with an answered break, at random steps of the event loop, each followed by a query with a value of its own | no wrong answer. By the way the steps were drawn, less than a tenth of them came before the statement was sent. *Amended 2026-12-27 (#157, PR #164): none of them used `RETURNING`; see Decision 7* |
| The same runs: calls that ended by themselves while they were cancelled | 15. The connection was closed each time. In the whole run, cancelled connects included, python-oracledb's protocol raised 10 times in `data_received()`, which asyncio reports to the loop's exception handler; the run did not record which calls these were |
| 2,721 cancels just after the end of a statement | no wrong answer, no connection lost |
| 271 cancelled connects | ended within 0.5 s, no session left. On 23.26 another 14 connects of that run failed with DPY-6005; the cause was not examined (*Amended 2026-12-27 (#157, PR #164): the same error came when a run opened connections faster than the listener learns that old ones are gone, DPY-6000 or ORA-12516; `ALTER SYSTEM REGISTER` ended it*) |
| Django 6.1.4: forward foreign key prefetch, and `pk__in` on a composite key, with 1001 keys | **fails on 23.26** (ORA-01722, ORA-00906), works on 21.3. Up to 1000 keys, and reverse prefetches, `pk__in` and `in_bulk()` with 1200, work on both |

The runs are 51959777083, 51960133776, 51960977245, 51961320824, 51962211202 and 51962888375 of the workflow `oracle-spike`.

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
   23 (Oracle Free) for every pull request and 21 (XE) every night (*Amended 2026-12-27 (#157, PR #164): the nightly run comes with the last pull request of #157; amended 2026-12-27 (#157, PR #167): it is `.github/workflows/oracle.yml`, with the integration and the E2E tests*). We have no 19c to test with, and the guide says so.
   The guards learn the driver: `oracledb` in `DRIVER_LIBS` (A104), Django's Oracle modules that re-export it, the import contract of the drivers.
   *Amended 2026-12-27 (#157, PR #164): another minor version is refused with `ImproperlyConfigured`, as is Thick mode: when the configuration is read,
   so that `setup()` skips this alias and opens the others, and again in `open()`. A project that uses Oracle with Django has python-oracledb without
   our extra, and what a cancel leaves behind differs between versions.*
2. **Thick mode is refused.** `open()` raises `ImproperlyConfigured` in a process in Thick mode (*Amended 2026-12-27 (#157, PR #164): and so
   does reading the configuration, as for a wrong version, Decision 1*). The reverse, Django's connection asking for Thick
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
   `CONN_HEALTH_CHECKS` pings at a borrow; a connection idle longer than `max_idle` is replaced at a borrow, as on MySQL.
   A connection is opened by the borrow that needs it. Opening one, turn included, is bounded by `timeout`. `OPTIONS["pool"]` keeps its meaning for
   Django's connection. ADR-0001 Decision 8 rejected a pool of our own for asyncmy, whose pool can drop a closed connection; this one cannot.
   *Amended 2026-12-27 (#157, PR #164): `open()` has the limit of one borrow, `timeout`, for all `min_size` connections together, because python-oracledb ignores `tcp_connect_timeout` with asyncio.*
   *Amended 2026-12-29 (#160, PR #174, ADR-0027): `DATABASES[alias]["ASYNCOPATION"]["password"]` is an async
   function called for every connection the driver opens, including the first one, bounded by the
   pool `timeout`; its error is raised as the function's own error object. It wins over `PASSWORD`;
   `OPTIONS["access_token"]` is refused beside it, and so is a `NAME` that contains credentials
   (put the user in `USER` and the address in `NAME`); OAuth or OCI tokens are not supported in its
   place. `ASYNCOPATION["engine"]` names the canonical engine beside a project backend in `ENGINE`.
   Approved by the maintainer with ADR-0027.*
   *Amended 2026-12-30 (#160, PR #174): `USER` is required; a credential-bearing `NAME` connect
   string is refused without echo; with `USER` set a simple address, a `tcp://`, `tcps://` or `//`
   URL, whose query may contain `@`, or a valid descriptor is accepted, and an invalid descriptor
   or ambiguous slash address with `@` is refused without echo; the function also wins over
   `OPTIONS["password"]`; a provider `CancelledError` while our task is not cancelled becomes an
   `OperationalError` with it as cause.*
   *Amended 2026-12-31 (#160, PR #174): beside the function a URL in `NAME` is `tcp://`, `tcps://` or `//` only, with `@` in its query only: for another scheme python-oracledb
   calls a protocol hook, which may read a file in the event loop. With or without the function, a login that fails gives up the local variables of python-oracledb's frames, which hold
   the password, because Django's HTML error report shows them (ADR-0027 Decision 9). `close()` ends a call of the function under way (ADR-0027 Decision 5).*
7. **A cancel ends within a bound.** Every call that waits for the server (statement, fetch, commit, rollback, savepoint, session setup, health
   check) runs in a task of its own. The caller waits with `asyncio.wait()`, not `shield()`, and drops its reference to the task before an error leaves the frame
   (ADR-0003 Decision 4). When the caller is cancelled:
   - A call that had already ended is not broken off; its result or error is read and dropped.
   - Otherwise the inner task is cancelled once, which sends the break, and gets 0.5 s.
   - If it does not end in time, or the caller is cancelled again, the connection is closed with `terminate()`, which awaits nothing. The driver
     keeps the inner task until it ends and reads its error; `close()` waits for it. *Amended 2026-12-27 (#157, PR #164): it is also cancelled again, see below.*
   - The break counts as answered only if the task was cancelled exactly once (`cancelling() == 1`) and ended as cancelled.
   - Between `begin()` and the end of the transaction the connection is always closed (ADR-0003 Decision 7), by a flag of our own. A cancelled
     `commit()` leaves its outcome unknown (ADR-0001 Decision 6c).
   - Outside a transaction it goes back to the pool after a call that had already ended without losing the connection, or after an answered break.
     In both cases a `rollback()` has to succeed first, in a task of its own, within what is left of the 0.5 s. Otherwise, or when the caller is
     cancelled again meanwhile, it is closed with `terminate()`. `asyncio.wait_for()` is not used: its timeout would wait for the server.
     *Amended 2026-12-27 (#157, PR #164): and the question below has to be answered. After a cancelled health check or session setup the connection is
     always closed.*
   - The caller gets its first `CancelledError`; no error of the cleanup replaces it.
   - *Amended 2026-12-27 (#157, PR #164): an ended task does not prove that the answer was read.* python-oracledb 26.2.0 has waits that send no break when they
     are cancelled: for the values of `RETURNING ... INTO` (`_process_message`, "flush out binds"), and, by reading, for the end of a reset after an
     error that came behind rows (`except MarkerDetected`). The next call would take the late answer for its own, each later one the answer of the
     one before, and a `rollback()` or a ping sees nothing wrong. A review reproduced the first with a stand-in server that speaks the protocol (not in
     the repository); the second was not reproduced. So after the `rollback()` the driver asks for a number that no other statement asked for
     (`SELECT :1 FROM DUAL`), within the same 0.5 s, and closes the connection if anything else comes back. The check does not depend on which wait
     it was: the server answers in order, so the right number means that nothing older is unread. Closing after every cancel of a statement with
     out binds was not chosen: it would miss the second wait and open more connections.
   - *Amended 2026-12-27 (#157, PR #164): the caller's call, when it is left behind, is cancelled again after its connection was closed.* With data left to send to a peer
     that reads nothing, asyncio keeps the socket of a closed transport open, and the call would not end. A rollback or question that is late ends
     with the closed connection, at the latest in `close()`, which cancels the calls that are left after 5 s.

   A cancelled fetch of a **stream** follows the same rules; a body cancelled between two fetches leaves nothing on the wire, so its cursor is
   closed locally. A cancelled **connect** closes its socket and gives its turn back. The rollback at the **return** of a connection has the same
   bound, and one that fails closes the connection. **`close()`** waits 5 s for borrowed connections, then terminates them.
   *Amended 2026-12-27 (#157, PR #164): then it waits up to 5 s for the calls, see ADR-0004 Decision 5.*

   python-oracledb documents `terminate()` for connections whose event loop is gone. We use it while the loop runs; a test pins what it does.

   Measured: a computing query ended after 2 ms, a lock wait and a sleep after 0.5 s, each at once when cancelled twice, in a transaction and
   outside. The task costs 0.01 to 0.02 ms per statement (76 to 81 µs without, 87 to 96 µs with it).
   Commit, savepoint and the return of a connection were not measured under a cancel; the tests under Validation cover them.
8. **What a cancel cannot do.** An abandoned session goes on until its wait ends. Until then its transaction keeps its locks; then it is rolled
   back. Outside a transaction a cancelled write that waited for a lock **is still written** when the lock is free (measured). MySQL without
   `kill_on_cancel` does the same (ADR-0003 Decision 7). Stopping the session on the server is not part of this ADR.
9. **Transactions.** `begin()` turns autocommit off, which sends nothing; `commit()` and `rollback()` turn it on again. Savepoints are SQL.
   Oracle cannot release one, so `release_savepoint()` does nothing and is still counted, as Django counts it.
   `Capabilities`: `server_side_cursors=True`, `rollback_discards_open_streams=False`.
   *Amended 2026-12-27 (#157, PR #166): the release sends nothing, but it is refused where a statement would be: with `InterfaceError` on a
   connection that is back in the pool, and by our executor with `TransactionManagementError` in a transaction that is marked for rollback (ADR-0001 Decision 10b).
   Django's `savepoint_commit()` does not refuse the latter on Oracle. No public call of ours gets there: a nested block of a marked transaction does not
   release, it rolls back. A connection that was lost in a nested block is noticed by the next call that sends something: a statement, the COMMIT or the
   ROLLBACK. So the nested block can end without an error, as with Django.*
10. **Results are Django's**, including what Oracle does differently: empty strings are NULL, no `ignore_conflicts`, no `select_for_update()` with
    a slice. A declared query compared with `""` has to become `IS NULL` as in `filter()`; today it does not (ADR-0020).
    *Amended 2026-12-27 (#157, PR #163): it does now, and finds the rows of `filter()`. In a negated filter it does
    so without annotations only, and for a relation that may be missing in a plain query only; the others raise `ValueError` for `""`
    (ADR-0020 Decision 4).*
    *Amended 2026-12-27 (#157, PR #165): LOB columns differ in two ways, because the driver fetches them with their row. Where no converter of
    Django reads the LOB (a column of `raw()` that belongs to no field, an expression whose `output_field` is no text, JSON or binary field), Django
    gives an `oracledb.LOB` to `read()`, which is synchronous I/O, and we give `str` or `bytes`. And an empty LOB that is not NULL looks as NULL
    does: a column of `raw()` that belongs to no field is `None`, and so is a `JSONField`, where Django gives `""`. A text or binary field reads `""`
    or `b""` for both, as in Django. Accepted: telling them apart needs a locator and a further read per value. `DBMS_LOB.GETLENGTH()`
    in the statement tells them apart.*
    *Amended 2026-12-27 (#157, PR #167), measured on 21.3 with 100 rows: `JSONObject()` is a "value LOB" there, which is gone after a further fetch.
    Django reads it only when it has fetched all rows, and so can let `oracledb.DatabaseError` (`ORA-24826`) out; a result that needs no further fetch
    was not measured. We give the value, because it comes with its row. On 23 both do.*
    *Amended 2026-12-27 (#157, PR #166), errors of writes, measured on 23.26: Django creates foreign keys as `DEFERRABLE INITIALLY DEFERRED`, so in a
    block a wrong one fails at the COMMIT, when the outermost block ends: a missing parent as `IntegrityError`, a child that is left (`ORA-02292`) as
    `DatabaseError`. NULL in a number column that is NOT NULL is a `DatabaseError` in an UPDATE (`ORA-01407`) and an `IntegrityError` in an INSERT.
    Text columns take NULL: Django creates them nullable on Oracle. A connection that the server closed is usually a `DatabaseError` (ADR-0003
    Decision 4), where the other databases give `OperationalError`. The classes are Django's with one deliberate difference: when a COMMIT fails for
    another reason than `ORA-02291` or `ORA-00001`, Django lets the driver's own `oracledb.DatabaseError` or `oracledb.InterfaceError` through,
    which `except django.db.DatabaseError` does not catch; ours is an error of `django.db` (ADR-0003 Decision 4): `DatabaseError`,
    or `InterfaceError` for an `oracledb.InterfaceError`, which only `except django.db.Error` catches. Two things follow from it: after a `DatabaseError`
    our block asks for a ROLLBACK and Django's does not (ADR-0005 Decision 7); the driver sends it when the server has ended the transaction (`ORA-02091`), and has closed the
    connection otherwise. After an `InterfaceError` neither block asks for one, and our driver has closed the connection *(amended
    2026-12-31 (#157, PR #175): it said `DatabaseError` for both, and that a ROLLBACK is always sent)*. And Django keeps the `on_commit()` hooks of the
    failed block on the connection: its next COMMIT runs them, unless a rollback or a close comes first. Ours are dropped with the block.*
    *Amended 2026-12-27 (#157, PR #166), long texts, measured on 23.26, the same for Django and for us: a text of more than 32,767 bytes fails with
    `ORA-01461` where the SQL has it in an expression: in `abulk_create()` (`TO_NCLOB(...)`), in `abulk_update()` (`CASE WHEN`), and in `asave()` and
    `acreate()` of a model whose INSERT returns no column, as one with a key of its own or the child table of a multi-table model (the last by
    reading). It is stored by `aupdate()` with a plain value and by `asave()` and `acreate()` of a model with an automatic key. JSON and binary values
    were not measured. A temporary LOB (`createlob()`) as the parameter worked in every form, up to 200,000 characters. We do not use it: it needs
    further calls to the server for each value, and the limit is Django's.*
11. **One deliberate difference** in what works (Decision 10 has those in LOB values and after a failed COMMIT): a forward foreign key prefetch with more than 1000 keys works where Django 6.1.4 fails: measured on 23.26, by
    reading from 23.4 on (`supports_tuple_lookups`). Our key filter (`KeyIn`, `_django/lookups.py`) writes lists of at most `max_in_list_size()`
    keys joined with `OR`, in the same single statement, so the number of queries stays Django's. Up to 1000 keys, and on other databases, the SQL
    does not change. A `pk__in` the project writes itself goes through Django's compiler and fails as it does there.
    *Amended 2026-12-27 (#157, PR #165): a list for a key of several columns is split too, and one that has only NULL keys is left out. Before 23.4 Django
    compares each key by itself, without a list, and so does the filter. This replaces the sentence on `pk__in`: Django splits the list of a
    key of one column itself, and that works. From 23.4 on a `pk__in` over a composite key fails, and by reading so does a filter with that
    many objects on a relation over several columns. The limit that is left is the number of parameters of a statement (65,535).*
    *Amended 2026-12-27 (#157, PR #166): from 23.4 on (measured on 23.26, `ORA-00906`) `abulk_update()` of more than 1000 rows with a composite key
    fails too, as `bulk_update()` does: its SQL is Django's `pk__in`, without our key filter. A `batch_size` of at most 1000 avoids it.*
12. **Development and CI.** The image has 6.5 GB and the server took 2.1 GB of memory, so `make db-up` does not start it; it has its own target.
    Preparing the server took 75 s in CI.

## Consequences
- A project that needs Thick mode cannot use Asyncopation on Oracle.
- `asyncio.timeout()` around a statement that waits can take up to 0.5 s longer.
- After cancels the server can hold more sessions than `max_size`; a profile with a limit needs room. Many cancels in a short time open
  many connections, and the listener, whose count is up to a minute old, can refuse new ones for that long (*Amended 2026-12-27 (#157, PR #164): seen in the live tests*).
- python-oracledb resolves the host name with a blocking call each time it opens a connection. That stops the event loop for as long as the lookup
  takes. An address, or a resolver on the same machine, avoids it. `loop.getaddrinfo()`, which psycopg uses, would not block, but python-oracledb
  would then get an address, and with TLS it checks the certificate against the host name. This is a known exception to rule 1 of
  `async-correctness`, accepted with this ADR. (*Amended 2026-12-27 (#157, PR #164): with a TNS alias in `NAME` it also
  looks at `tnsnames.ora` at each connect, and reads it at the first one and after a change. Options that fetch a token with
  code of a plugin or of the project, `extra_auth_params` and a function as `access_token`, are refused, because they would block too.*)
- In rare cases (10 times in about 170,000 cancels) the server's data arrives in the same step of the loop as the cancel, and python-oracledb raises
  in `data_received()`. The loop closes the transport and reports it to its exception handler; the text differs between asyncio, TLS and uvloop.
  The call then ends with a connection error, so the connection is never used again.
- *Amended 2026-12-27 (#157, PR #164): a cancel after which the connection is kept costs two round trips, the rollback and the question. With the break they have to fit
  into 0.5 s, so above about 0.15 s per round trip a cancel always costs the connection.*
- *Added 2026-12-27 (#157, PR #167), measured in five runs on machines with 4 CPUs, which the database and the load generator shared; medians of the
  ratios inside each run, lowest and highest of four scenarios (`docs/benchmarks.md`):* 1.9 to 2.6 times the throughput of Django's async ORM with its
  pool, and about that of the synchronous ORM under WSGI (0.9 to 1.0 times; `gather` was slower in every run). Whoever leaves WSGI for more throughput
  alone gains nothing on such machines. Django's default under ASGI, a connection per request, had a 17th to a 30th of our throughput. In an attempt
  before, in which nobody told the listener the number of sessions, it refused 75-96 % of those requests.
- The pool is ours to maintain. An upgrade of python-oracledb repeats the cancel tests.
- Our driver code creates tasks: the inner ones of Decision 7. ADR-0004 Decision 3 allowed only the KILL worker.

## Amendments of other ADRs
They are written into those ADRs by the pull request that brings the code, and decided here (*Amended 2026-12-27 (#157, PR #164): ADR-0001, 0003 and 0004 and rules 1 and 6; what goes beyond this text is named in their headers*):
- ADR-0001 Decision 6 (a connection after a cancel) and 8 (the pool, its options and counters).
- ADR-0003 Decision 2 (server data), 4 (ORA-02091), 5 (streams) and 7 (the cancel rule).
- ADR-0004 Decision 3 (tasks of the driver), 5 (bounded close) and 6 (counters).
- ADR-0008 Decision 5 (the Oracle wrapper).
- ADR-0020 (a declared query compared with `""`).
- Rule 6 of `.agents/rules/async-correctness.md` (the inner tasks), with ADR-0004 in the first pull request that creates one.

## Validation
- `tests/unit`: the compile-only wrapper for 19 and 23 opens no connection; parameters and values against Django's cursor; the refusals of
  Decisions 2 and 5; the pool with waiters after several cancels; drift pins of everything reused, in `docs/django-api-ledger.toml`.
- `tests/integration` with `ASYNCOPATION_DB=oracle`: the differential suite, writes, `async_atomic`, streams and `raw()`; a forward prefetch with
  1001 keys on 23.
- *Added 2026-12-27 (#157, PR #163):* the same, in the pull request that brings the reads: declared queries compared with `""` find the rows of
  `filter()` on the server, for negated filters, relations that may be missing and keys, and the refused ones raise.
- Cancels: once, twice and on every step of the loop, for every kind of call of Decision 7, inside and outside a transaction, and during acquire,
  return and `close()`; all tasks at once. The task ends within 1 s, the next statement of another task gives the right answer, nothing of the
  transaction stays, and no task of ours leaves an unread error. The loop's exception handler may be
  called only for an error raised in python-oracledb's `data_received()`, and that connection is not lent again.
- *Added 2026-12-27 (#157, PR #165):* the read tests of the other databases run on Oracle, except for what it refuses: JSON `contains`,
  `select_for_update()` with a slice, the order that Django writes into the parts of a union, and in the random queries the order by an NCLOB and
  `only()` or `defer()` beside a `COUNT(DISTINCT ...)` and an expression with a value. Two equal errors compare nothing. For the same reason the models that every query uses have JSON and one text in an `NVARCHAR2`
  without a check there (`harness/catalog/fields.py`); `FieldZoo` and `Comment` keep the NCLOB. The declared comparisons leave out the NCLOB and `""` as
  a key, the largest float of the seed is smaller, and `test_query_capture.py` comes with the writes. `tests/integration/oracle/test_reads_live.py` has the
  refused queries and compares the errors.
- *Added 2026-12-27 (#157, PR #164):* unit: a cancel that leaves one or two answers unread closes the connection although the rollback succeeded; a call
  that a closed transport does not end is cancelled; `open()` ends after `timeout`; another minor version is refused
  (`tests/unit/drivers/test_oracle_driver.py`, `test_oracle_build_config.py`). On a server: cancels of `RETURNING ... INTO`, and of a query that fails after some rows, leave no wrong
  answer (`tests/integration/oracle/test_cancel_live.py`).
- *Added 2026-12-27 (#157, PR #166):* the write, deletion, transaction and connection tests of the other databases run on Oracle, those with a stream
  left open included, except for the tests of another driver's own behaviour. What Django or the server refuses there has the error of Django: the options
  for conflicts, `explain()` and a raw `DELETE ... RETURNING`. `tests/integration/oracle/test_writes_live.py` checks that long texts are stored
  unchanged, and compares the refused writes of Decisions 10 and 11 with Django's. `tests/integration/test_query_capture.py` has
  the lost connection and the refused release.
- *Added 2026-12-27 (#157, PR #167):* the E2E tests run on 23 for every pull request, and with the integration tests on 21 every night. What is different on 21 has a marker
  in `tests/support/backends.py`: `ORA-22848` is `ORA-00932`; more than 1000 composite keys are accepted, and Django's own forward prefetch of more than
  1000 keys works (Decision 11), because Django writes both in another way before 23.4; and Django cannot read the JSON object of Decision 10.
  `Invoice.total` of the harness is not stored there (Django needs 23.7 for that).
- No reference cycle keeps the locals of the caller alive after an error, as for the other drivers.
- E2E on Oracle, and a benchmark against Django's ORM.
