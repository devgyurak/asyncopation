# Connection proxies: measured behaviour

Issue #89. This document records what was **measured** with Asyncopation's
PostgreSQL driver behind PgBouncer in session and transaction pooling mode, and with its
MySQL/MariaDB driver behind ProxySQL ([below](#proxysql-mysql-and-mariadb)). It decides nothing: the
supported modes and the recommended settings are in
[ADR-0015](adr/0015-connection-proxies.md) and the [user guide](guide/proxies.md). RDS Proxy cannot run locally: see the
[checklist](#rds-proxy-a-manual-checklist).

Every result in the tables that is not marked *manual* is pinned by a test that asserts the **observed** behaviour, including
behaviour we would not want; if PgBouncer, psycopg or the driver changes it, the test fails and
this document must be revisited. Run them with `make proxy-up && make test-proxy` and
`make proxysql-up && make test-proxysql`, one run at a time per machine (see Method). Results marked *manual* were checked by hand once and have no test;
statements marked "code, no test" describe what the harness code does and are not measured.

## Setup

| Component | Version / value |
|---|---|
| PgBouncer | 1.26.1, built from the release tarball (sha256 `00886a29...3f42d9`) in `docker/pgbouncer/Dockerfile` on Alpine 3.22 (its libevent, c-ares and OpenSSL packages are not pinned) |
| PostgreSQL | 17 (`postgres` compose service, `max_connections=500`; `test_the_database_is_postgresql_17`) |
| psycopg | 3.3.11 (binary), libpq 18.7; psycopg_pool 3.3.4 (`test_the_installed_psycopg_is_the_recorded_one`) |
| Django | 6.1 (pinned minor) |
| Host ports | session mode 25433, transaction mode 25434 (the database stays on 25432) |
| Version check | `make proxy-up` rebuilds the image (`--build`); `test_the_running_pgbouncer_is_the_dockerfile_version` (both modes) compares `SHOW VERSION` with the Dockerfile's `PGBOUNCER_VERSION`; `test_the_dockerfile_builds_the_recorded_pgbouncer` compares the Dockerfile's version with the one above, and `test_the_record_states_the_recorded_versions` checks that this table states the recorded versions |

The version tests (PgBouncer, PostgreSQL, psycopg, libpq, psycopg_pool) fail on purpose after an
upgrade: re-run `make test-proxy`, then update the rows of this document and the recorded
constants (`RECORDED_*` in `tests/support/proxy.py`). The two that only read files (the
Dockerfile, this table) are unit tests in `tests/unit/support/test_proxy_support.py` and run in
`make check`; the others, like every test in `tests/integration/proxy/`, run only behind a proxy
(`make test-proxy`), not in `make test-int`; in CI only in the `proxy` job.

PgBouncer settings (`docker/pgbouncer/session.ini`, `docker/pgbouncer/transaction.ini`; the two
files differ only in `pool_mode` and `default_pool_size`):

| Setting | Session | Transaction | Note |
|---|---|---|---|
| `pool_mode` | `session` | `transaction` | |
| `[databases]` | `* = host=postgres port=5432` | same | every database name is routed (`test_asyncopation`, `postgres`, isolated test databases) |
| `auth_type` / `auth_file` | `scram-sha-256` / `userlist.txt` (plain-text test password) | same | PgBouncer does SCRAM to the server with the stored password |
| `admin_users` | `asyncopation` | same | admin console: database `pgbouncer` (`SHOW POOLS`, `SHOW SERVERS`, `SHOW CLIENTS`, `RECONNECT`, `SET`) |
| `max_client_conn` | 500 | 500 | |
| `default_pool_size` | 50 | 20 | session mode needs a server connection per client connection of the run |
| `max_prepared_statements` | 200 | 200 | the 1.26 default, set explicitly; the measurements switch it to 0 at run time with `SET` on the admin console and restore it |
| `query_wait_timeout` | 30 s | 30 s | fail a queued client before pytest's 120 s timeout |
| `server_reset_query` | `DISCARD ALL` (default) | not run (default `server_reset_query_always = 0`) | |
| `server_round_robin` | 0 (default: LIFO) | 0 | the measurements rely on LIFO hand-off (they record the pids, so the tests pin it) |
| `track_extra_parameters` | empty (default) | empty | the setting only adds parameters: PgBouncer 1.26 always tracks, per its documentation, the parameters PostgreSQL reports to the client and a client may change. Measured in transaction mode on PostgreSQL 17: `application_name`, `client_encoding`, `DateStyle`, `default_transaction_read_only`, `IntervalStyle`, `scram_iterations`, `session_authorization`, `standard_conforming_strings` and `TimeZone` are tracked; `search_path` and `lock_timeout` (not on the list) leak (Session state below). That `search_path` is reported, and so tracked, from PostgreSQL 18 on is PgBouncer's documentation, not measured here |
| `ignore_startup_parameters` | empty (default) | empty | a startup `options` parameter (`-c lock_timeout=5s`) is refused: "unsupported startup parameter in options" (`test_a_startup_options_parameter_is_refused`, both modes) |

Harness (`harness/settings.py`): `ASYNCOPATION_DB_PROXY=pgbouncer-session|pgbouncer-transaction`
(PostgreSQL only) moves the `default` alias to the proxy port; transaction mode also sets
Django's `DISABLE_SERVER_SIDE_CURSORS = True`. Unset, nothing changes. Test helpers that observe
the server (`admin_query`, the scratch-database DDL; `direct_connection_params` in
`tests/support/drivers/admin.py`) connect to the database port directly while a proxy is set
(`test_server_side_helpers_connect_to_the_database_port_behind_a_proxy` in
`tests/unit/support/test_proxy_support.py`). Benchmarks refuse to run with `ASYNCOPATION_DB_PROXY`
set (`refuse_proxy` in `bench/db.py`, `test_benchmarks_refuse_to_run_through_a_proxy`; code: the
calls in `bench/micro.py` and `bench/run.py`, no test; the one in `bench/external_wait.py`,
`test_it_refuses_what_it_cannot_measure`).

*Manual:* Django creates and migrates the test database through either mode, including
`CREATE EXTENSION` for hstore and citext (the database was dropped and re-created by a run through
each mode); `make test-proxy` itself reuses the test database (`--reuse-db`).

## Method

The scenarios (`tests/support/proxy.py`) combine the driver under test with raw psycopg clients
through the same proxy: an **observer** that asks on the server connection another client just
released, a **holder** that keeps a server connection inside a transaction so that the next
statement of another client must run elsewhere, and an **impostor** that leaves a same-named
prepared statement or cursor on another server connection (what a second application process
would do). Server pids are read inside the statement or transaction being measured and returned,
so a test pins both the hand-off and its consequence. In the suite tests that run in transaction
mode, the pid of the backend a test is about is read inside the transaction it describes (after
`begin()`, psycopg sends the deferred `BEGIN` with the first statement), or, for an autocommit
statement, is the one `pg_stat_activity` shows running that statement (its text carries a unique
marker). The only other pid such a test compares is the next borrow's, read in autocommit, and
only to assert that it differs from a backend that ended (for example
`test_the_pool_replaces_the_connection_after_the_cancel`,
`test_cancelled_statement_in_transaction_replaces_the_connection`,
`test_a_connection_whose_reset_rollback_is_cancelled_is_discarded`): an ended backend cannot come
back, whichever server connection that statement lands on. Helpers that read a pid before `BEGIN`
remain; the tests asserting those pids are excluded behind a proxy by the markers below, and
`terminate_pinned_backend` reads it there on purpose (the lost-idle-backend case below).

Because they rely on PgBouncer handing server connections only to the scenario's own clients, some
change PgBouncer-wide settings, and every other test through the same PgBouncer could get a server
connection a measurement left state on, every integration run with `ASYNCOPATION_DB_PROXY` set
holds a PostgreSQL advisory lock for the whole run (taken in the `postgres` database, so runs with
isolated test databases exclude each other too) and stops before its first test when another run
holds it (`exclusive_proxy_run` in `tests/integration/conftest.py`;
`test_a_second_run_cannot_take_the_measurement_lock`,
`test_a_second_run_through_the_proxy_stops_before_its_first_test`). Right after taking the lock
the run restores `max_prepared_statements` and closes every released server connection (an
aborted earlier run may have left state on them; code: `reset_proxy_state` in
`tests/support/proxy.py`, no test). State a scenario leaves on server connections
is removed in a `finally`, and again after every measurement test (together with restoring
`max_prepared_statements`, also when the test failed), by `RECONNECT "<test database>"` on the
admin console followed by a wait until no released server connection is left (in transaction mode
nothing else resets them); a backend that survives `pg_terminate_backend` there fails the test
(code: `scrub`, no test). At
the end of a run the remaining server connections to the test database are closed too, so it can
be dropped right after (PgBouncer's idle server connections would make `DROP DATABASE` fail;
`test_releasing_the_proxy_servers_leaves_none_to_the_test_database`); the test database is still
dropped when that times out (code: `django_db_setup` in `tests/conftest.py`, no test). e2e tests
refuse `ASYNCOPATION_DB_PROXY` (code: `direct_database_only` in `tests/e2e/conftest.py`, no test),
and so do benchmarks (above).

## Results

Tests are in `tests/integration/proxy/` (module `test_pgbouncer_<topic>.py`); "(both)" means one
test runs in both modes.

### Session state

| Item | Session mode | Transaction mode | Tests (`test_pgbouncer_session_state.py`) |
|---|---|---|---|
| `TimeZone` set by the driver's connection set-up (`DATABASES["TIME_ZONE"] = "Asia/Seoul"`) | stays with the client | **tracked**: the next client on that server connection sees its own `Etc/UTC`, the driver keeps `Asia/Seoul` on another server connection | `test_session_mode_keeps_the_time_zone_with_its_client`, `test_transaction_mode_tracks_the_time_zone_per_client` |
| `SET ROLE` from `OPTIONS["assume_role"]` | stays with the client | **leaks**: the next client runs as the role; the driver runs as the login user once it lands on another server connection | `test_session_mode_keeps_the_assumed_role_with_its_client`, `test_transaction_mode_leaks_the_assumed_role_to_the_next_client` |
| a user `SET` (custom setting) | stays with the client | **leaks** to the next client; lost by the client that set it | `test_session_mode_keeps_a_user_set_with_its_client`, `test_transaction_mode_leaks_a_user_set_to_the_next_client` |
| `application_name` of a driver's idle client connections | each client's server session carries it (2 clients, 2 tagged server sessions; what the suite's session counts rely on in session mode) | not measured (an idle client holds no server connection, and a released one keeps the last client's name) | `test_session_mode_server_sessions_carry_the_clients_application_name` |
| a `SET` of a parameter PgBouncer tracks (`application_name`, `client_encoding`, `DateStyle`, `default_transaction_read_only`, `IntervalStyle`, `scram_iterations`, `session_authorization`, `standard_conforming_strings`, `TimeZone`), raw clients | not measured (the client keeps its server connection) | **tracked**: the next client on that server connection sees the server default, the client that set it sees its value again | `test_transaction_mode_tracks_the_reported_parameters_per_client`, `test_transaction_mode_tracks_the_session_authorization_per_client` |
| a `SET` of `search_path` (PostgreSQL 17) or `lock_timeout`, raw clients | not measured | **leaks** to the next client; the client that set it sees it again when it gets that server connection back (LIFO, asserted) | `test_transaction_mode_leaks_a_parameter_it_does_not_track` |

### Pins (ADR-0001)

| Item | Session mode | Transaction mode | Tests (`test_pgbouncer_pins.py`) |
|---|---|---|---|
| `pin()` without `begin()`: two statements, another client in between | same server session | **different** server sessions: the holder got the pin's server connection | `test_session_mode_a_pin_without_a_transaction_keeps_its_server_session`, `test_transaction_mode_a_pin_without_a_transaction_changes_server_session` |
| `pin()` inside `begin()` (from the first statement on: psycopg sends `BEGIN` with it) | same server session | same server session | `test_session_mode_a_pin_inside_a_transaction_keeps_its_server_session`, `test_transaction_mode_a_pin_inside_a_transaction_keeps_its_server_session` |

### Cancellation and lost backends (ADR-0001 6b/6c, ADR-0003 Decision 7)

| Item | Session mode | Transaction mode | Tests (`test_pgbouncer_cancel.py`) |
|---|---|---|---|
| cancel in autocommit (`cancel_safe()` + rollback) | statement stops on the server; the client connection is kept in the pool (pool counters unchanged), not in a transaction, and keeps its server connection | statement stops; the client connection is kept, not in a transaction (its server connection is whichever the next statement gets) | `test_cancel_in_autocommit_stops_the_statement_on_the_server`, `test_after_a_cancel_in_autocommit_the_next_borrow_is_usable_and_idle`, `test_cancel_in_autocommit_keeps_the_client_connection` (both); `test_session_mode_cancel_in_autocommit_keeps_the_backend` |
| cancel while another client runs a statement | only the cancelled statement stops | same | `test_cancel_leaves_another_clients_statement_alone` (both) |
| cancel request from an idle client (no statement in flight) while another client sleeps 5 s ("not reached": that statement ends without an error after its full 5 s, timed by the server's clock inside the statement) | hits nobody (its server connection is still its own) | **does not** reach the client now running on the sender's former server connection | `test_session_mode_a_stale_cancel_hits_nobody`, `test_transaction_mode_a_stale_cancel_does_not_reach_the_next_client` |
| cancel inside a transaction (ADR-0003 D7) | client connection closed, statement stopped, **backend ended**, next borrower gets another backend, not in a transaction, write rolled back | same | `test_cancel_inside_a_transaction_closes_the_client_connection`, `test_cancel_inside_a_transaction_loses_the_write`, `test_after_a_cancel_inside_a_transaction_the_next_borrow_is_usable_and_idle`, `test_cancel_inside_a_transaction_stops_the_statement_and_ends_the_backend` (both) |
| cancel during `COMMIT` | client connection closed, row **not** committed, backend **kept** and handed to the next client | same | `test_a_cancelled_commit_closes_the_client_connection_and_loses_the_row`, `test_a_cancelled_commit_keeps_its_backend_for_the_next_client` (both) |
| client discarded with a stream open inside a transaction | client connection closed, backend ended | same | `test_a_client_discarded_inside_a_transaction_ends_its_backend` (both) |
| client discarded while idle with an open autocommit stream (a held cursor), or while its cursor `CLOSE` is in flight client side | client connection closed, backend **kept**, reset (`DISCARD ALL`) and handed to the next client, which sees no open cursor there and the discarded client's custom setting reset to `''` | n/a: an idle client holds no server connection | `test_session_mode_a_discarded_idle_client_keeps_its_backend_for_the_next_client`, `test_session_mode_a_cancelled_cursor_close_keeps_its_backend_for_the_next_client` |
| backend terminated (`pg_terminate_backend`, asserted to have ended) while the client is idle, then `begin()` + statement | `django.db.InternalError` (psycopg's "received 2 results from command 'BEGIN'", normalized by the driver as ADR-0003 says): PgBouncer forwarded the server's FATAL while the client was idle. The driver discards the connection, but `is_disconnect()` is false for it; the next statement raises `django.db.OperationalError`, which is a disconnect. A pin is therefore **not** marked broken by that first error (ADR-0001 6c), only by the next statement; its rollback and exit raise nothing. Direct: `django.db.OperationalError`, a disconnect (`test_a_terminated_backend_surfaces_as_a_django_operational_error`; psycopg's class there, `AdminShutdown`, is not asserted). *Manual:* Django's sync `atomic()` raises the same `django.db.InternalError` there | the client is not affected: its next transaction (and a pin's, with a second statement) runs on another server connection; the pin's rollback and exit raise nothing and leave nothing in flight or in use | `test_session_mode_a_terminated_backend_fails_the_next_transaction_as_internal_error`, `test_session_mode_after_a_lost_idle_backend_the_next_statement_is_a_disconnect`, `test_session_mode_a_terminated_pinned_backend_does_not_mark_the_pin_broken`, `test_session_mode_the_statement_after_a_lost_pin_backend_marks_the_pin_broken`, `test_transaction_mode_a_terminated_idle_backend_does_not_reach_the_client`, `test_transaction_mode_a_terminated_idle_pin_backend_does_not_reach_the_pin`, `test_transaction_mode_a_pin_whose_idle_backend_was_terminated_leaves_cleanly` |
| backend terminated (`pg_terminate_backend`, asserted to have ended) after the pin's transaction ran a statement on it (pid read inside the transaction), then (a) one more statement or (b) `commit()` | (a) `django.db.OperationalError` ("terminating connection due to administrator command"), a disconnect: the driver discards the connection and marks the pin broken, as on a direct connection. (b) **`django.db.InternalError`** (psycopg: "received 2 results from command 'COMMIT'"), not a disconnect: the driver discards the connection, but the pin is **not** marked broken; direct: `OperationalError`, a disconnect (*manual* here; `test_query_capture.py`'s `exit-commit` cases assert it on a direct connection). Either way rollback and the pin exit raise nothing and nothing stays in flight or in use. *Manual:* Django's sync `atomic()` raises `InternalError` at that COMMIT too, and `async_atomic` then sends one more `ROLLBACK` (`assert_num_queries` captures `BEGIN`, the statement, `COMMIT`, `ROLLBACK`; directly the first three): *manual*, no test | same (the transaction holds its server connection, so the termination reaches the client) | `test_a_backend_lost_inside_a_transaction_fails_the_next_statement_as_a_disconnect`, `test_a_backend_lost_inside_a_transaction_marks_the_pin_broken_at_the_next_statement`, `test_a_backend_lost_inside_a_transaction_fails_commit_as_internal_error`, `test_a_backend_lost_inside_a_transaction_does_not_mark_the_pin_broken_at_commit`, `test_a_pin_whose_backend_was_lost_inside_a_transaction_leaves_cleanly` (both) |

Not attempted: a cancel request that crosses the end of its statement (the race the stale-cancel
case approximates without timing the cancel against the statement's end).

### Prepared statements

`prepared_after_hop`: the driver runs a statement and a follow-up; a holder takes its server
connection and an impostor prepares a different statement under the same psycopg name (`_pg3_0`)
on another one; the driver runs both statements again. The statement returns its server pid, so
"moved" is measured in the statement itself.

| Driver options | `max_prepared_statements` | Session mode | Transaction mode | Tests (`test_pgbouncer_prepared.py`) |
|---|---|---|---|---|
| client binding (default), `prepare_threshold` `None` or 0 | 0 (session: 0 and 200) | correct | correct (a client cursor never prepares) | `test_session_mode_prepared_statements_stay_on_the_clients_server`, `test_transaction_mode_statements_survive_a_server_hop` |
| `server_side_binding`, `prepare_threshold=None` (Django's default) | 0 (session: 0 and 200) | correct | correct (unnamed statements only) | same |
| `server_side_binding`, `prepare_threshold=0` | 200 | correct | correct: PgBouncer re-prepares the statements on the new server connection | same |
| `server_side_binding`, `prepare_threshold=0` | 0 | correct | **the pool cannot open** (`OperationalError` once psycopg_pool's `open()` gives up; its default wait is 30 s, not asserted: the test only bounds itself at 60 s); the test asserts the cause from psycopg_pool's log ("prepared statement ... already exists" for its connections' session set-up: `open()`'s probe connection prepared the same TimeZone statement as `_pg3_0` on that server connection) | `test_transaction_mode_untracked_named_statements_keep_the_pool_from_opening` |
| same, without the set-up statement (`USE_TZ = False`, server zone) | 0 | correct | **silently wrong**: the statement executes the impostor's `_pg3_0` and returns `2000` instead of `2`; the follow-up (`_pg3_1`) then fails with `ProgrammingError` (it does not exist on that server connection) | `test_session_mode_untracked_named_statements_without_set_up_stay_correct`, `test_transaction_mode_untracked_named_statements_run_another_clients_statement` |

### Streams (server-side cursors)

`stream_after_hop`: the driver reads a stream's first chunk, a holder takes a server connection
(in transaction mode: the one the stream's cursor was declared on), the driver reads the rest and
leaves the stream; then the holder counts the stream's cursors on its server connection and the
impostor counts its own. In autocommit the driver swallows a failed `CLOSE` and keeps the cursor
tracked for the connection's release to retry (`connection.py`, `_close_cursor`), so "leaving the
stream raised nothing" is not "the cursor was closed".

| Stream | Session mode | Transaction mode | Tests (`test_pgbouncer_streams.py`) |
|---|---|---|---|
| server cursor, autocommit (`WITH HOLD`, Django's choice) | correct | **error**: the FETCH lands on another server connection, `ProgrammingError` (cursor does not exist); the `CLOSE` fails there too and is swallowed (the cursor stays tracked); the cursor **stays open on the server connection it was declared on** (1 seen there by the holder) | `test_session_mode_streams_read_their_own_rows`, `test_transaction_mode_a_held_cursor_is_missing_after_a_server_hop` |
| server cursor, autocommit, another client's held cursor **with the same name** on the other server connection | correct; the other client's cursor is untouched | **silently wrong**: the stream returns the other cursor's rows, its `CLOSE` **closes the other client's cursor** (0 left), and its own cursor stays on its first server connection | `test_session_mode_a_cursor_of_another_client_does_not_matter`, `test_transaction_mode_a_same_named_cursor_elsewhere_is_read_silently` |
| server cursor, autocommit, another process's held cursor named by the counter alone (`_asyncopation_curs_<n>`, the names before this PR) | correct; untouched | `ProgrammingError`: the process token keeps the names apart; the other cursor is untouched (1 left), the stream's own stays on its first server connection | `test_session_mode_a_cursor_of_another_client_does_not_matter`, `test_transaction_mode_another_process_counter_name_is_not_read` |
| server cursor inside a transaction | correct | correct, on one server connection | `test_session_mode_streams_read_their_own_rows`, `test_transaction_mode_streams_that_need_no_held_cursor_read_their_own_rows` |
| `DISABLE_SERVER_SIDE_CURSORS = True`, autocommit or transaction | correct | correct (the first statement read every row) | same |

### Client pool and PgBouncer pool

`pool_mapping`: a driver with 4 client connections (`min_size = max_size = 4`) on a database
created for the run; `SHOW POOLS` deltas while idle and while 3 of them hold a transaction.

| | Session mode | Transaction mode | Tests (`test_pgbouncer_pool.py`) |
|---|---|---|---|
| 4 idle client connections | 4 client, **4 server** connections in use | 4 client, **0 server** connections in use | `test_session_mode_every_client_connection_holds_a_server_connection`, `test_transaction_mode_only_open_transactions_hold_server_connections` |
| 3 of them inside a transaction | 4 server connections | 3 server connections | same |
| after the driver closed (3 client connections, tagged by `application_name`) | no client connection left on PgBouncer | same | `test_closing_the_driver_leaves_no_client_connection_on_the_proxy` (both) |

## Hypotheses checked

What was expected before measuring, and where the expectation came from:

| Expectation | Source | Result |
|---|---|---|
| PgBouncer forwards a cancel request to the right server connection | issue #89 ("does psycopg's server-side cancel still reach the right backend through PgBouncer?") | **Confirmed** in both modes: the cancelled statement stops, a concurrent statement of another client does not, and a cancel sent by an idle client in transaction mode does not reach the client now using its former server connection (the victim sleeps its full 5 s, timed by the server's clock). The race of a cancel crossing the end of its statement was not attempted. |
| `TimeZone` is tracked, so it survives transaction mode | PgBouncer documentation (`track_extra_parameters`) | **Confirmed** (1.26 tracks it by default). |
| `SET ROLE` is not tracked and leaks in transaction mode | PgBouncer documentation (`role` is not a reported parameter); issue #89 (session state may leak) | **Confirmed**: it leaks to the next client and is lost by its own client. |
| `WITH HOLD` cursors break in transaction mode | Django documentation (`DISABLE_SERVER_SIDE_CURSORS` for transaction pooling) | **Confirmed**, once a FETCH lands on another server connection: an error, or the rows of another client's cursor with the same name (whose cursor the stream's `CLOSE` then closes); the stream's own cursor stays open on its first server connection. Inside a transaction they work. |
| Protocol-level prepared statements need `max_prepared_statements` | PgBouncer documentation (`max_prepared_statements`); issue #89 (`prepare_threshold`) | **Confirmed** for named statements (`server_side_binding` with a `prepare_threshold`): with tracking off the pool did not open, or a statement ran another client's statement. With client binding, or with `prepare_threshold=None` (the default), every measured case returned the expected rows with tracking off too. |

## The existing suite through the proxies

`make test-proxy` runs the measurements plus a subset of the suite (`PROXY_TESTS` in the
`Makefile`): the read differentials (`test_read_api`, `test_alist`, `test_values`,
`test_select_related`, `test_cores`, `test_prefetch_level`, `test_afetch`, `test_fetch_cores`), the
driver transaction, stream, cancellation, cancel-contract and return-contract tests, the
executor/pin tests and the observer/interceptor tests (`connection/test_executor_live.py`,
`test_hooks_live.py`, `test_hooks_intercept_live.py`, which run on every backend since #7b, PR #96,
and the live `alist()` observer test, `test_hooks_live_alist.py`), the `alist()` lifecycle,
`prefetch_related`, and of `async_atomic` the differential against Django, cancellation, commit hooks,
streams and tasks. All of these pass in both modes. The differentials compare query
counts with Django's (#9, PR #79): they are counted on the client side, so a proxy does not enter
them, and they are equal to Django's behind either mode. Server-side probes of these tests
(`statements_running` in `tests/support/live_backend.py` and `tests/support/slow_sql.py`,
`Sessions.count`, `backend_ends`, `terminate_backend`; all through
`tests/support/drivers/admin.py`) connect to the database directly while a proxy is set, and their
pids are read as Method describes. Not in the subset: `connection/test_poll_server.py` (it tests
the admin connection, which never goes through the proxy) and `test_query_capture.py` (its query
counts are the client-side counting the differentials already run behind the proxies). Behind
PgBouncer it fails (*manual*: run in both modes) in its `exit-commit` cases, three tests in both
modes: the `COMMIT` that finds its backend lost raises `InternalError` (the cancel table's row on a
backend lost inside a transaction). In transaction mode
`test_django_logs_the_calls_it_tries_on_a_connection_the_server_ended[postgresql-stream-uncaught]`
fails too, for another reason: with `DISABLE_SERVER_SIDE_CURSORS` Django logs a `SELECT` where the
test expects a `DECLARE`. Every test of the subset that runs behind a proxy passes; tests that
cannot hold there are excluded with markers from `tests/support/backends.py` that state the reason.
An excluded test asserts only the proxy-dependent part; its proxy-independent assertions are
separate tests that run. A test is excluded when, behind the proxy, it would fail, or would pass
only vacuously (no server cursor to look at, or nothing that could fail; a test about server
cursors is excluded in transaction mode as a whole, including its parameter cases that declare
none, and a cursor check in a scenario that never opens a stream is not kept) or only through
PgBouncer's LIFO reuse of the server connection a client just released (equal pids across
statements outside a transaction, or across a client connection the driver may have discarded).
Whether the driver kept a client connection is asserted on the client side instead (`same_client`:
the next borrow gets the same psycopg connection, still open), in tests that run in every mode.
`test_the_exclusion_table_lists_exactly_the_marked_tests_of_the_proxy_subset`
(`tests/unit/support/test_proxy_support.py`, part of `make check`) compares this table with the
decorators of the `PROXY_TESTS` modules and reports any marker use it does not understand; the
notes in parentheses (counterpart tests) are not part of that check:

| Marker | Modes | Reason | Tests |
|---|---|---|---|
| `NEEDS_SERVER_SIDE_CURSORS` | transaction (the harness sets `DISABLE_SERVER_SIDE_CURSORS`) | no server cursor or FETCH to observe: a client cursor holds the whole result, so reading, closing or dropping it never reaches the server, and a failing or patched server-cursor `CLOSE` never runs - the test would fail or pass vacuously (*manual*: the subset, run directly with the setting, created no `AsyncServerCursor`, counted by a local pytest plugin) | `drivers/test_postgresql_stream.py`: `test_stream_declares_non_scrollable_cursor`, `test_stream_in_autocommit_declares_holdable_cursor`, `test_stream_inside_transaction_declares_non_holdable_cursor`, `test_stream_exit_closes_cursor_after_partial_read`, `test_stream_exit_closes_cursor_inside_transaction`, `test_stream_closes_cursor_when_body_raises`, `test_stream_binding_mode_selects_cursor_statement_text`, `test_no_cursor_is_open_on_a_fresh_connection`, `test_stream_left_open_at_release_leaves_no_cursor_for_the_next_borrower`, `test_stale_stream_does_not_disturb_the_next_borrowers_transaction`, `test_failed_close_of_a_held_cursor_leaves_none_for_the_next_borrower`, `test_stream_failing_under_a_savepoint_leaks_no_cursor_object`, `test_second_stream_on_one_connection_does_not_leak_the_first_cursor`, `test_stream_error_after_a_raw_begin_leaves_no_held_cursor`, `test_stream_error_after_a_raw_begin_leaks_no_resource`, `test_stream_exit_after_the_savepoint_was_rolled_back_raises_a_django_error`, `test_failing_close_inside_a_transaction_raises_a_django_error`, `test_rollback_after_a_failing_close_in_a_transaction_succeeds`, `test_rollback_after_a_failing_close_and_a_savepoint_rollback_succeeds`, `test_failing_close_in_transaction_leaves_it_recoverable_by_rollback_to_savepoint`, `test_failing_close_in_autocommit_is_swallowed`, `test_failing_close_in_autocommit_keeps_the_client_connection`, `test_failing_close_in_autocommit_keeps_the_backend`, `test_failing_close_in_autocommit_leaves_no_cursor`, `test_failing_close_in_autocommit_leaks_no_cursor_object`, `test_body_error_wins_over_a_failing_close`, `test_close_error_in_autocommit_is_swallowed_and_keeps_the_client_connection`, `test_close_error_in_autocommit_is_retried_by_release_on_the_same_backend`, `test_close_error_in_autocommit_is_retried_by_release_leaving_no_cursor`, `test_close_error_in_autocommit_leaks_no_cursor_object`, `test_non_cursor_close_error_on_a_held_cursor_in_a_transaction_leaves_no_cursor`, `test_non_cursor_close_error_on_a_held_cursor_in_a_transaction_raises_a_django_error`, `test_non_cursor_close_error_on_a_held_cursor_in_a_transaction_keeps_the_client`, `test_discarded_connection_with_an_open_stream_leaves_no_unclosed_cursor_warning`; `drivers/test_postgresql_cancellation.py`: `test_cancelled_open_stream_leaves_no_cursor_for_the_next_borrower`, `test_cancel_during_stream_fetch_discards_the_connection`, `test_cancel_during_stream_fetch_leaves_no_cursor_for_the_next_borrower`, `test_cancel_during_cursor_close_propagates_cancellation`, `test_cancel_during_cursor_close_discards_the_backend`, `test_cancel_during_cursor_close_leaves_no_held_cursor_for_the_next_borrower`; `drivers/test_postgresql_return_contract.py`: `test_the_next_borrower_has_no_open_stream` |
| `CLIENT_OWNS_BACKEND` | all | a client connection does not own its backend behind a pooler: discarding one ends the backend only when it is left inside a transaction (open or failed); otherwise session mode resets it (`DISCARD ALL`), transaction mode has released it already (no reset query), and the next client gets it (measured above) - so neither an ended backend nor an equal pid in the next borrow shows whether the driver discarded or kept the client connection | `drivers/test_postgresql_cancellation.py`: `test_cancelled_open_stream_discards_the_connection[autocommit-withhold]`, `test_cancel_during_commit_discards_the_connection`, `test_cancel_during_commit_replaces_the_connection`, `test_cancel_during_cursor_close_discards_the_backend`, `test_cancelled_raw_begin_keeps_the_same_backend`; `drivers/test_postgresql_stream.py`: `test_stream_left_open_at_release_keeps_the_same_backend`, `test_stream_error_after_a_raw_begin_keeps_the_healthy_connection`, `test_failing_close_in_autocommit_keeps_the_backend`, `test_close_error_in_autocommit_is_retried_by_release_on_the_same_backend`, `test_non_cursor_close_error_on_a_held_cursor_in_a_transaction_keeps_the_connection`; `drivers/test_postgresql_return_contract.py`: `test_a_rolled_back_connection_is_reused`; `mysql/test_cancellation.py`: `test_cancel_during_commit_ends_the_servers_thread` (ProxySQL may get the answer of the `COMMIT` first and keep the thread; `test_cancel_during_commit_ends_cancelled_and_discards_the_connection` runs in every mode); `drivers/test_postgresql_cancel_contract.py`: `test_cancelled_statement_outside_a_transaction_keeps_the_backend`; `connection/test_executor_live.py`: `test_leaving_a_pin_after_close_gave_up_ends_the_backend` (after `begin()` alone psycopg has not sent `BEGIN`). (The equal-pid tests have client-side counterparts, `same_client`: `test_cancelled_raw_begin_keeps_the_client_connection`, `test_cancelled_statement_outside_a_transaction_keeps_the_client_connection` and `test_a_rolled_back_client_connection_is_reused` run in every mode; `test_stream_left_open_at_release_keeps_the_client_connection` and `test_stream_error_after_a_raw_begin_keeps_the_client_connection` too; `test_failing_close_in_autocommit_keeps_the_client_connection`, `test_close_error_in_autocommit_is_swallowed_and_keeps_the_client_connection` and `test_non_cursor_close_error_on_a_held_cursor_in_a_transaction_keeps_the_client` need server cursors.) |
| `CLIENT_BOUND_TO_BACKEND` | transaction, ProxySQL | statements outside a transaction may run on any backend (equal pids hold only through LIFO reuse, and a pid read before `BEGIN` names an idle server connection, not the one the transaction then gets), and server sessions keep the last client's `application_name` after it closed, so backend pids and sessions counted per `application_name` do not describe a client | `connection/test_executor_live.py`: `test_a_pin_reuses_one_backend_for_all_its_statements`, `test_the_owners_pin_keeps_its_backend_through_the_children`, `test_gathered_queries_leave_nothing_on_the_server_after_close`, `test_cancelling_the_owner_leaves_no_session_behind_after_close`, `test_a_refused_use_after_the_block_takes_no_connection_from_the_pool`, `test_no_session_is_left_after_leaving_a_pin_close_gave_up_on`, `test_a_stream_left_open_at_pin_exit_leaves_no_session_after_close`, `test_rollback_and_the_pin_exit_after_a_terminated_backend_raise_nothing`, `test_the_pool_replaces_a_terminated_backend_and_nothing_stays_in_flight` (the last two terminate the backend whose pid the pin read before `BEGIN`: in transaction mode an idle server connection, so the pin is not affected - `test_transaction_mode_a_terminated_idle_pin_backend_does_not_reach_the_pin` measures that); `connection/test_hooks_intercept_live.py`: `test_rollback_after_an_interceptor_cancelled_in_a_real_transaction_undoes_it` (it looks for the rolled-back temporary table after the rollback, outside a transaction; `..._raises_nothing` keeps the rollback itself); `drivers/test_postgresql_stream.py`: `test_stale_stream_does_not_change_the_next_borrowers_backend`; `drivers/test_postgresql_cancel_contract.py`: `test_connection_keeps_its_backend_after_a_cancelled_statement`; `test_read_api_differential.py`: `test_a_pin_keeps_its_connection_after_a_cancelled_read` (a pin without a transaction; the rest of that scenario is `test_a_pin_keeps_reading_after_a_cancelled_read`). The two pin tests have client-side counterparts that run in every mode (`test_a_pin_keeps_one_client_connection_for_all_its_statements`, `test_the_owners_pin_keeps_its_client_connection_through_the_children`). The five session-count tests have transaction-mode counterparts that count PgBouncer's client connections of their `application_name` instead, while the client is open and after `close()` (`test_transaction_mode_gathered_queries_leave_no_proxy_client_after_close`, `test_transaction_mode_cancelling_the_owner_leaves_no_proxy_client_after_close`, `test_transaction_mode_a_refused_use_after_the_block_leaves_no_proxy_client`, `test_transaction_mode_no_proxy_client_is_left_after_leaving_a_pin_close_gave_up_on`, `test_transaction_mode_a_stream_left_open_at_pin_exit_leaves_no_proxy_client`) |
| `CANCELLED_STATEMENT_RUNS_ON` | ProxySQL | the proxy stops the statement of a client that disconnected, where MySQL and MariaDB themselves run it to its end; these tests assert the latter | `mysql/test_cancellation.py`: `test_a_cancelled_autocommit_write_still_commits_on_the_mysql_family`; `test_read_api_differential.py`: `test_a_cancelled_read_leaves_its_statement_running_on_the_server`, `test_a_cancelled_locking_aget_inside_a_pin_leaves_its_statement_running_on_the_server` (counterparts: `test_a_cancelled_statement_is_stopped_by_the_proxy` and `test_a_cancelled_statement_runs_on_when_the_proxy_does_not_kill`) |
| `BACKEND_TERMINATION_DIRECT_ONLY` | all | terminating an idle client's backend (these tests read the pid before `BEGIN`): session mode reports `InternalError`, transaction mode does not reach the client (measured above, for a pin too; a backend lost inside a transaction does reach it, see the cancel table); ProxySQL does not reach the client either: the next statement runs on another thread (`test_a_thread_lost_while_idle_is_replaced_unseen`) | `connection/test_executor_live.py`: `test_a_terminated_backend_surfaces_as_a_django_operational_error`, `test_a_terminated_backend_marks_the_pin_broken` |

`server_connections_after_settling` (`tests/support/lifecycle/postgres.py`) and
`Sessions.after_settling` (`tests/support/live_backend.py`) return the count left at their bound
instead of raising, and the bound is 1 s instead of 10 s behind a transaction pooler, where the
count never settles; every caller that asserts a count still asserts `== 0`, and the
close-under-pin scenario still reports its other outcomes in transaction mode
(`test_close_gives_up_on_an_open_pin_transaction_with_a_timeout_error`,
`test_a_statement_on_a_pin_close_gave_up_on_raises_concurrent_query_error` and
`test_leaving_a_pin_after_close_gave_up_raises_nothing` run in both modes).

## Driver changes and open defects

Fixed in this PR (no design change):

- **Stream cursor names differ between processes** (64 random bits per process: a collision is
  improbable, not impossible). `_asyncopation_curs_<n>` used a per-process counter, so two
  application processes behind one transaction-pooling proxy used the same names, and a FETCH that
  landed on the other process's server connection read its rows. The name now carries a
  per-process token read from the OS (`os.urandom`, never the seedable `random`) and renewed in a
  child after `fork()` (`os.register_at_fork`, where it exists) (`_stream_cursor_name()` in
  `drivers/postgresql/connection.py`); a collision becomes "cursor does not exist" -
  `tests/unit/drivers/test_postgres_driver.py::test_stream_cursor_names_differ_between_processes`
  (two interpreters seeding `random` alike, each forked), and
  `test_transaction_mode_another_process_counter_name_is_not_read` through PgBouncer.

Recorded, not fixed (ADR-0015 decides that the driver neither detects a pooler nor translates further):

- **A backend lost behind PgBouncer is not always classified as a disconnect.** Two cases raise
  `InternalError` (psycopg reads two results for the command): the next transaction of a
  session-pooled client whose idle backend was lost, and, in both modes, a `COMMIT` that finds the
  backend of its transaction lost (the next ordinary statement there is a disconnect, as
  directly). The error is the one Django's sync backend raises too (`InternalError`; *manual* for
  the sync backend, see the cancel table), so ADR-0003's normalization holds, but
  `is_disconnect()` is false and a pin is not marked broken by it (ADR-0001 6c); the driver still
  discards the connection. Of ADR-0003's Validation item "a killed connection raises
  `OperationalError` and is not returned to the pool", the first half does not hold there (the
  error is `InternalError`); the second does (the driver discards the connection). Classifying it
  needs psycopg message matching or a connection-aware `is_disconnect` (a protocol change,
  ADR-0003).
- **Server-side cursors in autocommit under transaction pooling** fail, leave their cursor open on
  the first server connection, or (on a name collision) return and close another client's cursor;
  Django documents `DISABLE_SERVER_SIDE_CURSORS = True` for this setup. ADR-0003's code block has
  `server_side_cursors: bool  # false under poolers / DISABLE_SERVER_SIDE_CURSORS`; the driver
  sets the value from `DISABLE_SERVER_SIDE_CURSORS` alone (`settings.py`) and does not detect a
  pooler. PgBouncer 1.26 reports `pgbouncer.pool_mode` at login (*manual*: seen with a raw client), so
  detection is possible (ADR-0015, Option B, not chosen).
- **Named prepared statements under transaction pooling without PgBouncer's tracking** (a user
  setting: `server_side_binding` with a `prepare_threshold`) kept the pool from opening or returned
  another client's statement's rows. With the default options (client binding,
  `prepare_threshold=None`) every measured case returned the expected rows.
- **Session state other than tracked parameters** leaks between clients in transaction mode:
  measured for `assume_role` (`SET ROLE`), a user `SET`, `search_path` and `lock_timeout`; other
  session state was not measured.

## ProxySQL (MySQL and MariaDB)

### Setup

| Component | Version / value |
|---|---|
| ProxySQL | 3.0.14 (`proxysql/proxysql:3.0.14-debian`), one service in front of each server because the server version it reports to clients is one setting (`test_the_running_proxysql_is_the_recorded_version`) |
| Servers | MySQL 8.4 and MariaDB 11.8 (the compose services); every result below is the same on both unless it says otherwise |
| Host ports | client 23316 (MySQL), 23317 (MariaDB); admin 23318, 23319 |
| Settings | `docker/proxysql/mysql.cnf`, `docker/proxysql/mariadb.cnf`: `server_version`, `default_charset` / `default_collation_connection`, TLS from ProxySQL to the server (the tests connect to ProxySQL without it), `transaction_persistent=1` for the user, no monitor user; everything else is ProxySQL's default |
| Defaults the results depend on | `mysql-multiplexing=true`, `mysql-kill_backend_connection_when_disconnect=true`, `mysql-threshold_resultset_size=4194304` (`test_the_measured_variables_have_their_configured_values`); the measurements change them at run time and restore them |

`ASYNCOPATION_DB_PROXY=proxysql` (with `ASYNCOPATION_DB=mysql` or `mariadb`) moves the `default` alias to
the proxy port. A run holds the named lock `asyncopation_proxysql` on the database server. Probes and
`KILL`s of the tests go to the server directly.

A **thread** below is a session on the server, a **client id** the number ProxySQL gives a client in the
handshake. ProxySQL answers the bare statement `SELECT CONNECTION_ID()` with the client id, so a thread
is read with `SELECT CONNECTION_ID() + 0` (`test_the_bare_connection_id_is_the_proxys_own`).

### Results

| Item | Measured | Tests (`proxysql/test_proxysql_sessions.py`, `proxysql/test_proxysql_cancel.py`) |
|---|---|---|
| session state ProxySQL tracks: `time_zone`, isolation level, `sql_mode`, `SQL_AUTO_IS_NULL`, `lock_wait_timeout` | the client keeps no thread while idle; on the thread it gets next, after another client took its own, it still has the state, and no other client sees it | `test_replayed_state_follows_its_client_to_another_thread`, `test_the_isolation_level_follows_its_client_and_leaves_the_thread` |
| other session state: a user variable, `div_precision_increment`, a named lock | ProxySQL **keeps the thread with the client**, also while it is idle, so such a client is not multiplexed; no other client sees the state | `test_other_state_keeps_the_thread_with_its_client` |
| two statements outside a transaction | may run on **different** threads when another client asks in between | `test_statements_outside_a_transaction_may_change_threads` |
| the statements of a transaction | one thread | `test_a_transaction_stays_on_one_thread` |
| two statements of one borrow without multiplexing | one thread, whose number is not the client id | `test_without_multiplexing_a_borrow_keeps_its_thread` |
| 4 idle clients; 3 of them inside a transaction | 0 and 3 threads in use | `test_only_open_transactions_use_server_connections` |
| an unbuffered stream | the proxy holds the rows back until `mysql-threshold_resultset_size` (4 MiB) of them arrived or the statement ended; the rows are complete and in order | `test_the_proxy_holds_a_stream_back_until_its_threshold` |
| a cancelled `SELECT SLEEP()`, in autocommit and in a transaction | ProxySQL **ends the statement and its thread** when the client disconnects; the row the transaction wrote before is rolled back (no longer there for a `READ UNCOMMITTED` reader). Whether a cancelled autocommit write is applied is a race and was not measured. Directly on the server the statement runs to its end (ADR-0003 Decision 7) | `test_a_cancelled_statement_is_stopped_by_the_proxy` |
| the same with `mysql-kill_backend_connection_when_disconnect=false` | the statement runs on; the transaction is rolled back all the same | `test_a_cancelled_statement_runs_on_when_the_proxy_does_not_kill` |
| a `COMMIT` cancelled on its way | the client connection is discarded. Whether its thread ends too is a race: the server may have answered first, and then ProxySQL keeps it. As on the server itself, whether the transaction was applied is not known | `mysql/test_cancellation.py::test_cancel_during_commit_ends_cancelled_and_discards_the_connection` |
| `kill_on_cancel` (ADR-0003 Decision 7), multiplexing on or off | turns itself off with one WARNING: the id of the handshake is not the server's | `test_kill_on_cancel_turns_itself_off` |
| `KILL CONNECTION <thread>` sent through the proxy | reports success and **does not reach that thread**: ProxySQL reads the number as one of its own client ids | `test_a_kill_of_the_servers_thread_does_not_reach_it_and_reports_success` |
| `KILL CONNECTION <client id>` sent through the proxy | ends that client | `test_a_kill_of_the_clients_id_ends_that_client` |
| the thread of an idle client is lost | not seen: the next statement runs on another one | `test_a_thread_lost_while_idle_is_replaced_unseen` |
| the thread is lost inside a transaction, before a statement or the `COMMIT` | `OperationalError` that is a disconnect; the client connection is discarded | `test_a_thread_lost_in_a_transaction_is_a_disconnect` |
| a client that goes away inside a transaction | rolled back; the thread serves other clients | `test_a_client_gone_in_a_transaction_is_rolled_back_and_its_thread_reused` |

*Manual:* ProxySQL gives a client only a thread that was opened with the same capability flags, so
clients of another library do not take the driver's threads. On MariaDB a session's
`collation_connection` is `utf8mb4_general_ci` through the proxy and `utf8mb4_uca1400_ai_ci` directly;
no test of the subset depends on it.

### The suite through ProxySQL

`make test-proxysql` runs `PROXYSQL_TESTS` of the `Makefile` on MySQL and then MariaDB: the measurements,
the read differentials (with `prefetch_related` and the `alist()` lifecycle), the driver's transaction,
stream and cancellation tests, the executor, pin and hook tests, and of `async_atomic` the differential
against Django, cancellation, commit hooks, streams and tasks. All of it passes on both, without a change to
the driver, except the tests in the rows `CLIENT_OWNS_BACKEND`, `CLIENT_BOUND_TO_BACKEND`,
`BACKEND_TERMINATION_DIRECT_ONLY` and `CANCELLED_STATEMENT_RUNS_ON` of the table above.

*Manual:* the whole integration suite was run once behind ProxySQL on MySQL. What failed outside the subset
does not describe the driver: tests that create a database user (ProxySQL knows only the users in its own
list), tests that `KILL` or count server threads by the driver's connections, and the scenarios of
`transaction/test_stream_exits.py` and `mysql/test_stream_rollback.py` that need a stream the server is
still sending (the proxy has read it already). So the driver's handling of an abandoned stream (how long it
drains, when it closes the connection; ADR-0003 Decision 7) was not validated behind ProxySQL.

## Conclusions for ADR-0015 and the pool size

These follow from the measurements above.

- Pins: with `pin()` + `begin()` every statement ran in one server session in both modes, which
  is the shape `async_atomic` uses (it begins before any statement); without `begin()` a pin's
  statements ran in different server sessions under transaction pooling (`pin()` alone is
  internal).
- Cancel (PostgreSQL, psycopg): client side, every cancel case behaved as ADR-0003 Decision 7
  states for PostgreSQL, in both modes. Server side, a discarded client's backend ended when it
  was left inside a transaction (open, or failed by the cancel), in both modes. Otherwise it went
  to the next client: in session mode for an idle autocommit client (reset by `DISCARD ALL` first:
  the next client saw no cursor and a reset setting) and for a cancelled `COMMIT` (whether it was
  reset was not measured); in transaction mode, which runs no reset query, for a cancelled
  `COMMIT` (an idle client holds no backend there). On PostgreSQL behind PgBouncer a discarded
  client's backend is a pool member, not an extra server session. The MySQL/MariaDB sessions a
  cancel leaves on the server are in the ProxySQL section.
- Pool mapping (the default size is in ADR-0001 Decision 8): in session mode each client connection held a server connection while open,
  idle or not (4 idle clients, 4 server connections); in transaction mode only clients inside a
  transaction did (4 idle clients, 0; 3 in a transaction, 3; clients in the middle of an
  autocommit statement were not measured). Not measured: the behaviour when the clients of all
  processes exceed `default_pool_size` (PgBouncer queues them up to `query_wait_timeout`, per its
  documentation).

## RDS Proxy: a manual checklist

Amazon RDS Proxy multiplexes like PgBouncer's transaction mode, except that it *pins* a client to a server
session when it sees session state it cannot track; it runs only inside AWS and was **not** tested. Its
[documentation](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-proxy-pinning.html) lists what
pins a session for each engine. Two of its statements (read 2026-12-23) matter here:

- **PostgreSQL: a client cannot cancel a query**
  ([limitations](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-proxy.html): "RDS Proxy doesn't
  currently support canceling a query from a client by issuing a `CancelRequest`"). The PostgreSQL driver stops a
  cancelled statement that way, so expect it to run to its end; set a `statement_timeout`.
- Any `SET` outside `SET LOCAL` in a transaction pins a PostgreSQL client, and so do cursors. The driver sets
  the time zone when the server's differs from Django's: give the role or the database the same time zone
  (UTC with `USE_TZ`). For MySQL and MariaDB the proxy tracks `time_zone`, `sql_mode`, `autocommit` and the
  session's isolation level instead of pinning.

Before relying on it, try with your own
settings, on a database that is not in production:

1. `aq(qs).alist()` and a stream (`async for` over `aq(qs)`), alone and inside `async_atomic`. On PostgreSQL
   set `DISABLE_SERVER_SIDE_CURSORS = True` first.
2. `asyncio.gather` over a few queries, then two concurrent `async_atomic` blocks that write; compare the rows.
3. A cancelled statement (`asyncio.timeout(1)` around a query that sleeps 10 s): how long does the cancelled
   task take to return? Then look for it in
   `pg_stat_activity` or the processlist of the database itself: does it stop, and does the next query work?
4. The proxy's metric `DatabaseConnectionsCurrentlySessionPinned` under normal load. If every
   client is pinned, the proxy adds a hop and saves no connections.
5. MySQL and MariaDB: leave `kill_on_cancel` off.
6. A failover of the database while requests run: which errors arrive, and does the pool recover?

Results are welcome in issue #89 with the engine and its version.
