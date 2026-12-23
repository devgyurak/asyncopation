# Connection proxies

Tested with PgBouncer 1.26 and ProxySQL 3.0 in front of the supported servers
([ADR-0015](../adr/0015-connection-proxies.md); every measured detail is in
[docs/proxy-measurements.md](../proxy-measurements.md)):

| Proxy | Works | What to set |
|---|---|---|
| PgBouncer, session pooling | yes | `default_pool_size` for `max_size` × processes: every open connection of the pool, idle or not, holds a server connection. No `OPTIONS["options"]`: PgBouncer refuses it by default |
| PgBouncer, transaction pooling | yes | `"DISABLE_SERVER_SIDE_CURSORS": True`; no `OPTIONS["assume_role"]` and no session-wide `SET` in your code: they leak to other clients (`SET LOCAL` in a transaction is fine); no `OPTIONS["options"]`; with `server_side_binding` and a `prepare_threshold`, keep PgBouncer's `max_prepared_statements` above 0, or a statement can return another client's rows |
| PgBouncer, statement pooling | no | it refuses transactions |
| ProxySQL (MySQL, MariaDB) | yes, with one hostgroup and no query rules; a read/write split was not tested | `transaction_persistent=1` for the user (the default), `mysql-server_version` and the default charset as on the server; the default collation too if you compare strings with it (tested on MariaDB with `utf8mb4_general_ci` in the proxy). Leave `kill_on_cancel` off: it turns itself off there. ProxySQL stops a cancelled statement itself by default; a cancelled write outside a transaction may still have been applied. A stream arrives once 4 MiB of it are there or the statement ended |
| Amazon RDS Proxy and others | not tested | [what to check first](../proxy-measurements.md#rds-proxy-a-manual-checklist) |

Other PostgreSQL poolers that pool per transaction need at least the settings of PgBouncer's transaction mode.
Asyncopation does not detect a proxy. Size the proxy's client limit for `max_size` per process and alias.
When a PostgreSQL session is lost behind PgBouncer, the next transaction (session mode) or the `COMMIT`
raises `InternalError` instead of `OperationalError`, as with Django's own backend: code that checks for a
lost connection has to expect both.
