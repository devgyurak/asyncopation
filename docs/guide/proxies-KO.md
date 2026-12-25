<!-- i18n: source=docs/guide/proxies.md source-sha256=4c91b6ec5230 -->
# 커넥션 프록시

지원하는 서버 앞에 PgBouncer 1.26과 ProxySQL 3.0을 두고 테스트했다
([ADR-0015](../adr/0015-connection-proxies.md). 측정한 내용 전체는
[docs/proxy-measurements.md](../proxy-measurements.md)에 있다):

| 프록시 | 동작 | 설정할 것 |
|---|---|---|
| PgBouncer, session pooling | 됨 | `default_pool_size`를 `max_size` × 프로세스 수만큼: 풀이 연 연결은 쉬고 있어도 서버 연결을 하나씩 잡는다. `OPTIONS["options"]`는 쓰지 말 것: PgBouncer가 기본으로 거부한다 |
| PgBouncer, transaction pooling | 됨 | `"DISABLE_SERVER_SIDE_CURSORS": True`. `OPTIONS["assume_role"]`과 코드에서 세션 전체에 거는 `SET`은 쓰지 말 것: 다른 클라이언트로 새어 나간다(트랜잭션 안의 `SET LOCAL`은 괜찮다). `OPTIONS["options"]`도 쓰지 말 것. `server_side_binding`과 `prepare_threshold`를 함께 쓰면 PgBouncer의 `max_prepared_statements`를 0보다 크게 둘 것: 아니면 다른 클라이언트의 행이 돌아올 수 있다 |
| PgBouncer, statement pooling | 안 됨 | 트랜잭션을 거부한다 |
| ProxySQL (MySQL, MariaDB) | 호스트그룹 하나, 쿼리 규칙 없이 됨. 읽기/쓰기 분리는 테스트하지 않았다 | 사용자의 `transaction_persistent=1`(기본값), 서버와 같은 `mysql-server_version`과 기본 charset. 문자열 비교가 collation에 의존하면 기본 collation도 같게 할 것(MariaDB에서는 프록시의 `utf8mb4_general_ci`로 테스트했다). `kill_on_cancel`은 끈 채로 둘 것: 거기서는 스스로 꺼진다. 취소된 문장은 기본 설정의 ProxySQL이 직접 멈춘다. 트랜잭션 밖에서 취소된 쓰기는 이미 적용됐을 수 있다. 스트림은 4 MiB가 모이거나 문장이 끝나야 도착한다 |
| Amazon RDS Proxy와 그 밖 | 테스트 안 함 | [먼저 확인할 것](../proxy-measurements.md#rds-proxy-a-manual-checklist) |

트랜잭션 단위로 풀링하는 다른 PostgreSQL 풀러에도 최소한 PgBouncer transaction 모드의 설정이 필요하다.
Asyncopation은 프록시를 감지하지 않는다. 프록시의 클라이언트 한도는 프로세스와 별칭마다 `max_size`로 잡는다.
PgBouncer 뒤에서 PostgreSQL 세션을 잃으면 다음 트랜잭션(session 모드)이나 `COMMIT`이 `OperationalError` 대신
`InternalError`를 낸다. Django 자체 백엔드도 같다. 연결이 끊겼는지 확인하는 코드는 둘 다 예상해야 한다.
