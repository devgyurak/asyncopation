<!-- i18n: source=docs/guide/proxies.md source-sha256=4c91b6ec5230 -->
# Proxies de conexão

Testado com PgBouncer 1.26 e ProxySQL 3.0 na frente dos servidores com suporte
([ADR-0015](../adr/0015-connection-proxies.md); todos os detalhes medidos estão em
[docs/proxy-measurements.md](../proxy-measurements.md)):

| Proxy | Funciona | O que configurar |
|---|---|---|
| PgBouncer, session pooling | sim | `default_pool_size` para `max_size` × processos: cada conexão aberta do pool, ociosa ou não, retém uma conexão com o servidor. Sem `OPTIONS["options"]`: o PgBouncer o recusa por padrão |
| PgBouncer, transaction pooling | sim | `"DISABLE_SERVER_SIDE_CURSORS": True`; sem `OPTIONS["assume_role"]` e sem `SET` para a sessão inteira no seu código: eles vazam para outros clientes (`SET LOCAL` em uma transação não tem problema); sem `OPTIONS["options"]`; com `server_side_binding` e um `prepare_threshold`, mantenha o `max_prepared_statements` do PgBouncer acima de 0, ou uma instrução pode retornar as linhas de outro cliente |
| PgBouncer, statement pooling | não | recusa transações |
| ProxySQL (MySQL, MariaDB) | sim, com um hostgroup e sem query rules; uma divisão entre leitura e escrita não foi testada | `transaction_persistent=1` para o usuário (o padrão), `mysql-server_version` e o charset padrão iguais aos do servidor; também a collation padrão, se você compara strings com ela (testado no MariaDB com `utf8mb4_general_ci` no proxy). Deixe `kill_on_cancel` desativado: ali ele se desativa sozinho. O próprio ProxySQL interrompe por padrão uma instrução cancelada; uma escrita cancelada fora de uma transação ainda pode ter sido aplicada. Um stream chega quando há 4 MiB dele ou quando a instrução terminou |
| Amazon RDS Proxy e outros | não testado | [o que verificar primeiro](../proxy-measurements.md#rds-proxy-a-manual-checklist) |

Outros poolers do PostgreSQL que fazem pooling por transação precisam, no mínimo, das configurações do modo de transação do PgBouncer.
O Asyncopation não detecta um proxy. Dimensione o limite de clientes do proxy para `max_size` por processo e alias.
Quando uma sessão do PostgreSQL é perdida atrás do PgBouncer, a próxima transação (modo de sessão) ou o `COMMIT`
lança `InternalError` em vez de `OperationalError`, como no backend do próprio Django: código que verifica se
uma conexão foi perdida precisa esperar os dois.
