# ADR-0015: Supported connection proxies and poolers

- Status: Accepted
- Date: 2026-12-23
- Deciders: maintainer (@devgyurak) - written under the maintainer's standing instruction of 2026-12-22 to
  finish the roadmap with the recommended options; acceptance of this ADR was given by the maintainer on 2026-12-25
- Architect review: APPROVE WITH CHANGES (2026-12-23; 13 required changes applied)
- Clarifies: [ADR-0003](0003-driver-contract.md), the protocol of the Decision (`Capabilities.server_side_cursors`: "false under poolers" means
  that the user sets `DISABLE_SERVER_SIDE_CURSORS`; no pooler is detected) and Validation ("a killed
  connection raises `OperationalError`" holds on a direct connection; behind PgBouncer the two cases of
  Decision 3 below raise `InternalError`, and the connection is discarded all the same);
  [ADR-0001](0001-connection-ownership.md) Decision 6c (that first error does not mark the executor broken).
  The marks in those ADRs were added when this one was accepted (2026-12-25).

## Context
Issue #89: production databases often sit behind a connection proxy, and the driver was designed for one
server session behind each client connection. What happens behind PgBouncer 1.26 (session and
transaction pooling) and ProxySQL 3.0 (multiplexing, MySQL 8.4 and MariaDB 11.8) was measured with the
driver and a large part of the integration suite. Every result is in
[`docs/proxy-measurements.md`](../proxy-measurements.md), pinned by a test unless it is marked *manual*
there. What matters here:

- A transaction stays in one server session everywhere. Statements outside one may each run in another.
  No public API needs more: `async_atomic` begins before its first statement, and `pin()` without a
  transaction is internal.
- PgBouncer in transaction mode breaks what lives in a session outside a transaction: a server-side cursor
  in autocommit fails or stays open on another session, a named prepared statement works only through
  PgBouncer's own tracking, and session state it does not track (`SET ROLE`, `search_path`, `lock_timeout`,
  custom settings) **leaks to the next client**. ProxySQL kept all session state that was measured with
  its client: it replays `time_zone`, isolation level, `sql_mode`, `SQL_AUTO_IS_NULL` and `lock_wait_timeout` on
  the next thread, and for a user variable, another setting or a named lock it reserves the thread for the client.
- Cancelling works. In every measured case PgBouncer passed psycopg's cancel request to the right session (a
  cancel that crosses the end of its statement was not tried). ProxySQL, with its default
  `mysql-kill_backend_connection_when_disconnect=true`, stops the statement of a client that disconnected,
  which the servers themselves do not do.
- `kill_on_cancel` (ADR-0003 Decision 7) turns itself off behind ProxySQL. A `KILL` of a server thread sent
  through ProxySQL does not reach it and reports success (the number is read as a client id of ProxySQL).
- A server session lost while its client is idle is a disconnect directly, unseen behind ProxySQL and
  PgBouncer's transaction mode, and Django's `InternalError` (not a disconnect) behind PgBouncer's session
  mode; so is a `COMMIT` that finds its session lost, in both modes.

## Options
### Option A - Document supported modes and settings; the driver does not know about proxies
+ no behaviour that depends on a proxy's version or on guessing; what is supported is what is tested.
- a wrong configuration can stay hidden until clients compete for server connections: a stream then fails,
  an untracked prepared statement can return another client's rows, and leaking session state raises nothing.

### Option B - The driver detects a proxy and adapts, warns or refuses
PgBouncer 1.26 reports `pgbouncer.pool_mode` at login; ProxySQL answers `SELECT CONNECTION_ID()` with an id of
its own.
+ a missing `DISABLE_SERVER_SIDE_CURSORS` could be set or reported at start.
- each proxy and version needs its own test; hosted poolers hide what they run; a detection that misses one is
  trusted all the same. Django does not detect poolers either, so sync and async would differ.

A smaller form, only a warning when PgBouncer reports transaction pooling while server-side cursors are on,
would change no behaviour. It is left out for now, because it covers one proxy from one version on; it can be
added without changing this decision.

## Decision
**Option A.**

1. **Supported** means: the measured versions, with the settings below, run by `make test-proxy` and
   `make test-proxysql`.

   | Proxy | Supported | Settings |
   |---|---|---|
   | PgBouncer, session pooling | yes | `default_pool_size` for every open client connection, idle ones included (`max_size` per process and alias); no `OPTIONS["options"]`, which PgBouncer refuses by default |
   | PgBouncer, transaction pooling | yes | `DISABLE_SERVER_SIDE_CURSORS = True`; no `OPTIONS["options"]` (as above); no `OPTIONS["assume_role"]`; no session-wide `SET` in application code (`SET LOCAL` in a transaction is fine); if `server_side_binding` is combined with a `prepare_threshold`, PgBouncer's `max_prepared_statements` above 0 (200 by default in 1.26) |
   | PgBouncer, statement pooling | no | it refuses transactions (PgBouncer's documentation) |
   | ProxySQL, MySQL and MariaDB | yes | `transaction_persistent=1` for the user (the default); `mysql-server_version` and the default charset as on the server (the MariaDB measurements ran with the collation `utf8mb4_general_ci` in ProxySQL and `utf8mb4_uca1400_ai_ci` on the server); leave `kill_on_cancel` off, it has no effect. Tested with one hostgroup, no query rules (no read/write split) and TLS from ProxySQL to the server, not from the driver to ProxySQL |
   | Amazon RDS Proxy | not tested | the checklist in `docs/proxy-measurements.md` says what to try before relying on it |
   | others (Supavisor, Odyssey, PgCat, MaxScale, HAProxy, ...) | not tested | PostgreSQL poolers that pool per transaction need at least what PgBouncer's transaction mode needs |

2. **No detection.** The one exception stays the identity check of `kill_on_cancel`, because a KILL that
   reaches another session does damage.
3. **The error of a lost session is not normalized further.** `InternalError` is what Django's sync backend
   raises there too, and the connection is discarded in any case. Telling it apart would mean matching
   psycopg's message texts. Code behind PgBouncer that treats `OperationalError` as "the connection was lost"
   has to expect `InternalError` as well. After a failed `COMMIT` neither says whether the transaction was
   applied.
4. **CI.** A `proxy` job runs both make targets on every push to `develop` and `main`, and on a pull request
   that carries the label `proxy`; not on every pull request, because the measurements depend on timing. The
   label counts from the next push on (`labeled` is no trigger: any label would restart the whole CI; a re-run keeps the
   labels of its first run). A pull request that touches `drivers/`, `connection/` or `docker/` proxy files
   gets the label.
5. **Pool sizes.** Behind a pooler, plan its client limit (`max_client_conn`, ProxySQL's
   `mysql-max_connections`) for `max_size` per process and alias, and its server pool for the transactions
   and statements that run at the same time; PgBouncer in session mode needs a server connection per open
   client connection, idle ones included.

## Consequences
- The user guide ([proxies](../guide/proxies.md)) has the table and the settings; a user of a hosted pooler can tell which row applies.
- A leak of session state in transaction mode stays the user's to avoid. The driver itself sets nothing
  that was seen to leak except `assume_role`, excluded above; `TIME_ZONE` is tracked.
- A new proxy version is a deliberate update: the version tests fail until the measurements ran again.
- RDS Proxy users are told that nobody tested it.

## Validation
- `make proxy-up && make test-proxy`; `make proxysql-up && make test-proxysql`; the CI job `proxy`.
- `tests/integration/proxy/`: every row of the measurements not marked *manual*;
  `tests/unit/support/test_proxy_support.py`: recorded versions and the exclusion table.
