<!-- i18n: source=docs/guide/oracle.md source-sha256=34b5b0a8ad24 -->
# Oracle

> **드라이버는 하나, 연결은 두 종류다.** Django와 Asyncopation은 같은 `DATABASES` 항목으로 python-oracledb를 함께 쓴다. Asyncopation은
> asyncio 연결을 쓰는데, 이 연결은 **Thin 모드**에서만 된다. `oracledb.init_oracle_client()`를 부르는 프로세스에서는 Oracle에
> Asyncopation을 쓸 수 없다.

## 설치와 버전

```bash
pip install "django-asyncopation[oracle]"
```

- **python-oracledb 26.2.** 취소된 문장이 남기는 상태가 버전마다 다르므로, 다른 마이너 버전은 거부한다.
- **Oracle 19c 이상**, Django 6.1과 같다. 테스트는 변경마다 23에서, 매일 밤 21에서 돈다. 19c에서는 테스트하지 않는다.
- **Thick 모드는 안 된다.** settings에서 `init_oracle_client()`를 부르거나 python-oracledb 버전이 맞지 않으면 `setup()`은 경고를 남기고
  Oracle 데이터베이스를 건너뛰며, 그 데이터베이스에 쿼리하면 `ImproperlyConfigured`가 난다. 반드시 settings에서 부른다.
  `asgi.py`의 `get_asgi_application()` 뒤나 Asyncopation 다음에 실행되는 `AppConfig.ready()`처럼 더 늦게 부르면 `setup()`이 실패하고,
  모든 데이터베이스에서 시작이 실패한다. Asyncopation이 연결한 뒤에는 python-oracledb가 Thick 모드를 거부한다.
- **암호화:** Thin 모드에는 Oracle 고유의 네트워크 암호화가 없다. TLS를 쓴다.

Oracle 데이터베이스를 Django에만 맡기려면 [직접 만든 lifespan 핸들러](setup-KO.md#구성)에서 `setup()`에 Asyncopation이 열 별칭만 넘긴다:
`await asyncopation.setup(["default"])`. Oracle 데이터베이스와, SQLite처럼 Django만 쓰는 다른 데이터베이스는 뺀다. 열 수 없는 데이터베이스를 넘기면 `setup()`이 오류를 낸다. 여기에 이름을 적은 Oracle 데이터베이스는 쓸 수 있어야 한다. 이때는
버전, 모드, 옵션이 맞지 않으면 건너뛰지 않고 오류를 낸다.

## 옵션

`ENGINE`은 `django.db.backends.oracle` 그대로이거나, 이를 상속하면서 `ASYNCOPATION["engine"]`에 표준 엔진을 적은
프로젝트 백엔드다([프로젝트의 백엔드](setup-KO.md#프로젝트의-백엔드)). `OPTIONS`는 Django와 함께 쓴다. python-oracledb가 모르는 옵션은 거부하며,
자체 코드로 토큰을 가져오는 옵션, `params`, `pool_alias`, `conn_class`, 콜백(`on_connect_callback` 등), `"use_returning_into": False`도 거부한다.
거부된 옵션이 있으면 Thick 모드와 똑같다. 경고가 나오고, `setup()`이 그 데이터베이스를 건너뛰며, 쿼리하면 `ImproperlyConfigured`가 난다.

`OPTIONS["pool"]`은 Django의 연결에 쓰이므로 풀 설정은 따로 있다.

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.oracle",
        "NAME": "db.example.com:1521/service",
        # USER, PASSWORD ... as before
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
        },
    }
}
```

위 값이 기본값이다. 옵션의 뜻은 [MySQL](mysql-KO.md#드라이버와-옵션)과 같다. `CONN_HEALTH_CHECKS`도 같아서, 트랜잭션 밖의 쿼리마다
ping을 보낸다.

`ASYNCOPATION["password"]`는 드라이버가 여는 모든 연결, `open()`의 첫 연결까지 부를 [async 비밀번호 함수](setup-KO.md#함수에서-비밀번호를-받기)를 받는다.
`PASSWORD`와 `OPTIONS["password"]`보다 우선한다. 옆에 `OPTIONS["access_token"]`을 두면 거부하며, `user/password@host:1521/service`처럼 자격 증명을 담은 `NAME` 연결 문자열도 거부한다. `USER`가 비어 있으면 python-oracledb는 슬래시가 있는 이름(`user/password`, `host:1521/service`)도 자격 증명으로 읽으므로, `USER`를 설정하고 주소는 `NAME`에 둔다(`USER`가 설정돼 있으면 `host/service`, `host:1521/service`, `//host/service`가 되며, `tcp://`, `tcps://` 또는 `//`로 시작하고 쿼리 값에 `@`가 있는 URL, 예를 들어 `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, 그리고 올바른 연결 설명자를 받는다. `config-file://`나 `ldap://` 같은 다른 스킴의 URL은 함수와 함께 쓰면 거부한다). OAuth나 OCI 액세스 토큰은 그 자리에 쓸 수 없다.

**호스트 이름:** python-oracledb는 연결을 열 때마다 호스트 이름을 블로킹 호출로 찾고, 그동안 이벤트 루프가 멈춘다. IP 주소를 쓰거나 같은
머신에 resolver를 두면 피할 수 있다. TLS를 쓰면 인증서가 적은 이름이나 주소와 맞아야 한다. `NAME`이
`tnsnames.ora`의 별칭이면 그 파일도 매번 블로킹 호출로 확인한다.

## 취소된 문장

태스크는 타임아웃, 실패한 `TaskGroup`, 또는 클라이언트가 연결을 끊었을 때 Django의 ASGI 핸들러가 취소한다. 드라이버는 서버에 문장을
멈추라고 요청하고 답을 최대 0.5초 기다린다.

- **계산 중인 쿼리**는 몇 밀리초 안에 멈추고 연결은 그대로 쓴다.
- **행 락 대기나 sleep**은 멈추지 않는다. 0.5초 뒤에 연결을 닫고, **서버는** 대기가 끝날 때까지 **계속한다**. 트랜잭션 밖에서 락을
  기다리다 취소된 쓰기는 그때 **실제로 저장된다**.
- **트랜잭션 안에서는** 언제나 연결을 닫는다. 서버는 늦어도 대기가 끝날 때 트랜잭션을 롤백하고, 그때까지 락을 잡고 있다. COMMIT 자체가
  취소됐다면 이미 커밋됐을 수도 있다.
- 서버의 세션이 한동안 `max_size`보다 많을 수 있다. `SESSIONS_PER_USER`와 `processes`에 여유를 둔다. 짧은 시간에 많이 취소하면
  리스너가 최대 1분 동안 새 연결을 거부할 수 있다(`ORA-12516`, `DPY-6000`, `DPY-6005`).
- 서버까지 왕복이 약 0.15초를 넘으면 취소할 때마다 연결을 잃는다.
- 드물게, 취소할 때 asyncio가 python-oracledb의 `data_received()`에서 난 오류를 로그에 남긴다. 그 연결은 닫히고 다시 쓰이지 않는다.

## Oracle에서 다른 점

결과는 Django와 같고, Oracle의 규칙을 따른다. 아래 목록의 대부분은 Django에서도 마찬가지이며, 마지막 부분만 Django와 다르다.

**빈 문자열은 NULL이다.** Oracle이 `default` 데이터베이스이면 `filter(name="")`는 `name`이 NULL인 행을 찾고, `name=""` 필터가 있는
[선언된 쿼리](reading-KO.md#자주-실행하는-쿼리-declare)도 똑같이 한다. 올바른 행을 보장할 수 없는 곳에서는 선언된 쿼리가 대신 `ValueError`를 낸다. 예를 들면 다음과 같다.

- annotation이 있는 쿼리의 부정 필터
- annotation, 표현식, XOR, `select_for_update()` 등이 있는 쿼리에서, 없을 수도 있는 관계에 거는 필터

**쓸 수 없는 것**(Django에서도 마찬가지): `ignore_conflicts`와 `update_conflicts`, `explain()`, 슬라이스한 `select_for_update()`, `JSONField`의
`contains`. `abulk_create()`는 객체의 기본 키를 채우지 않는다.

**외래 키는 COMMIT 때 검사한다.** 잘못된 외래 키는 블록 안이 아니라 블록이 끝날 때 오류를 낸다.

**긴 글.** 32,767바이트가 넘는 글은 `abulk_create()`와 `abulk_update()`에서, 그리고 `UUIDField`처럼 기본 키를 직접 정하는 모델의 `asave()`와
`acreate()`에서 `ORA-01461`로 실패한다. 자동 증가 키를 쓰는 모델과 `aupdate()`에서는 저장된다.

**복합 키를 쓰는 1000개 넘는 행**은 Oracle 23.4부터 `abulk_update()`에 `batch_size=1000`이 필요하다.

**연결이 끊기면** 보통 `DatabaseError`가 난다. 다른 데이터베이스에서는 `OperationalError`다. 그 연결에서 문장을 더 실행하면 `InterfaceError`가 날 수
있다.

### Django와 다른 점

- **COMMIT이 실패하면** Django는 python-oracledb의 오류를 그대로 내보낼 수 있고, 그 오류는 `except django.db.DatabaseError`로 잡히지 않는다.
  Asyncopation은 언제나 `except django.db.Error`로 잡히는 `django.db`의 오류를 내며, 원래 오류는 `__cause__`에 있다. 또 Django는 실패한 블록의 `on_commit()` 훅을 남겨 두었다가,
  그 전에 롤백하거나 연결을 닫지 않으면 같은 연결의 다음 COMMIT 때 실행한다. Asyncopation은 블록과 함께 버린다.
- **LOB 값**은 행과 함께 온다. 어떤 필드에도 속하지 않는 `raw()`의 컬럼처럼 Django가 읽어야 하는 `oracledb.LOB`을 주는 곳에서 `str`이나 `bytes`를
  받는다. NULL이 아닌 빈 LOB은 그런 컬럼과 `JSONField`에서 `None`이다. Oracle 21에서 `JSONObject()`가 있는 쿼리는 값을 주는데,
  Django 6.1은 `ORA-24826`으로 실패할 수 있다.
- **외래 키의 `prefetch_related()`**는 서로 다른 키가 1000개를 넘어도 된다. Django 6.1은 Oracle 23.4부터 실패한다.

이유와 측정값은 [ADR-0024](../adr/0024-oracle-driver.md)에 있다.
