<!-- i18n: source=docs/guide/proxies.md source-sha256=4c91b6ec5230 -->
# Proxies de conexiones

Probado con PgBouncer 1.26 y ProxySQL 3.0 delante de los servidores que se admiten
([ADR-0015](../adr/0015-connection-proxies.md); todos los detalles medidos están en
[docs/proxy-measurements.md](../proxy-measurements.md)):

| Proxy | Funciona | Qué configurar |
|---|---|---|
| PgBouncer, pooling por sesión | sí | `default_pool_size` para `max_size` × procesos: cada conexión abierta del pool, inactiva o no, retiene una conexión al servidor. Sin `OPTIONS["options"]`: PgBouncer lo rechaza por defecto |
| PgBouncer, pooling por transacción | sí | `"DISABLE_SERVER_SIDE_CURSORS": True`; sin `OPTIONS["assume_role"]` y sin ningún `SET` a nivel de sesión en tu código: se filtran a otros clientes (`SET LOCAL` en una transacción no da problemas); sin `OPTIONS["options"]`; con `server_side_binding` y un `prepare_threshold`, mantén el `max_prepared_statements` de PgBouncer por encima de 0, o una sentencia puede devolver las filas de otro cliente |
| PgBouncer, pooling por sentencia | no | rechaza las transacciones |
| ProxySQL (MySQL, MariaDB) | sí, con un solo hostgroup y sin reglas de consulta; no se probó una separación de lecturas y escrituras | `transaction_persistent=1` para el usuario (el valor por defecto), `mysql-server_version` y el charset por defecto igual que en el servidor; también la collation por defecto si comparas cadenas con ella (probado en MariaDB con `utf8mb4_general_ci` en el proxy). Deja `kill_on_cancel` desactivado: ahí se desactiva solo. El propio ProxySQL detiene por defecto una sentencia cancelada; una escritura cancelada fuera de una transacción puede haberse aplicado de todos modos. Un stream llega cuando ya hay 4 MiB de él o cuando terminó la sentencia |
| Amazon RDS Proxy y otros | sin probar | [qué comprobar primero](../proxy-measurements.md#rds-proxy-a-manual-checklist) |

Otros poolers de PostgreSQL que hacen pooling por transacción necesitan al menos la configuración del modo transacción de PgBouncer.
Asyncopation no detecta un proxy. Dimensiona el límite de clientes del proxy para `max_size` por proceso y alias.
Cuando se pierde una sesión de PostgreSQL detrás de PgBouncer, la siguiente transacción (modo sesión) o el `COMMIT`
lanza `InternalError` en lugar de `OperationalError`, como con el backend del propio Django: el código que comprueba si se
perdió la conexión tiene que prever ambos.
