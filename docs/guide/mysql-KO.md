<!-- i18n: source=docs/guide/mysql.md source-sha256=7b5632cce215 -->
# MySQL과 MariaDB

> **`kill_on_cancel`부터 정한다.** 기본값은 꺼짐이다. 요청이 락을 기다리는 동안 클라이언트가 연결을 끊으면 요청은 취소되지만,
> 문장은 자기 세션과 함께 최대 50초(`innodb_lock_wait_timeout`) 동안 서버에 남는다. `"ASYNCOPATION": {"kill_on_cancel": True}`를
> 켜면 Asyncopation이 프로세스마다 연결 하나를 더 써서 그 세션을 바로 끝낸다. 프록시 뒤에서는 끈 채로 둔다. 자세한 것은 [취소된 문장](#취소된-문장)에 있다.

## 무엇이 설치되고 어떤 드라이버가 무엇을 실행하는가

| 코드 | 드라이버 | 연결 |
|---|---|---|
| `aq()`, `aobjects`, `asave()`, `async_atomic`, ... | asyncmy | Asyncopation의 풀 |
| `Model.objects`, `migrate`, admin, 동기 뷰, Django 자체의 `a*` 메서드 | mysqlclient | Django의 연결, 스레드마다 하나 |

- **mysqlclient는 계속 설치해야 한다.** 운영 환경도 마찬가지다. `ENGINE = "django.db.backends.mysql"`이면 모델을 정의할 때
  백엔드가 로드되므로, Django는 쿼리 전에 시작 시점부터 mysqlclient를 로드한다. Asyncopation 자체는 import하지 않는다.
- 둘은 **settings 모듈 하나와 `DATABASES` 항목 하나**를 함께 쓴다. Asyncopation 전용 `ENGINE`은 없으며, mysqlclient를 뺀
  이미지는 지원하지 않는다([ADR-0008](../adr/0008-compile-only-wrapper-reachability.md)).
- 서버에는 **두 종류의 연결**이 붙는다. 워커 프로세스와 데이터베이스마다 풀의 `max_size`, `kill_on_cancel`을 쓰면 그 연결
  하나, 그리고 Django의 동기 ORM을 실행하는 스레드마다 하나를 잡는다(얼마나 유지되는지는 `CONN_MAX_AGE`가 정한다).
  Asyncopation을 쓰는 async 뷰만 처리하는 프로세스는 후자를 거의 열지 않는다. 보통은 Django의 세션과 인증이 열며, Asyncopation의
  [세션 엔진](sessions-KO.md)과 [인증 백엔드](authentication-KO.md)를 쓰면 거의 남지 않는다.
- 취소된 문장은 서버에 세션을 한동안 남길 수 있으므로 `max_connections`에 여유를 둔다([아래](#취소된-문장)).

## 드라이버와 옵션

두 서버 모두 `ENGINE`은 `django.db.backends.mysql`이거나, 이를 상속하면서 `ASYNCOPATION["engine"]`에 표준 엔진을
적은 프로젝트 백엔드다([프로젝트의 백엔드](setup-KO.md#프로젝트의-백엔드)). `pip install "django-asyncopation[mysql]"`은 asyncmy와, MySQL 8의
기본 `caching_sha2_password` 로그인에 필요한 `cryptography`를 설치한다.

`OPTIONS`는 mysqlclient와 함께 쓰며 `asyncmy.connect`를 기준으로 검사한다. mysqlclient만 아는 키는
`ImproperlyConfigured`를 내고, asyncmy가 받기만 하고 무시하는 참 값의 `binary_prefix`도 그렇다. 값은 mysqlclient를 쓸 때와
같게 디코딩된다(`TIME`은 `datetime.time`, 0000-00-00 날짜는 `None`).

**로그인 제한 시간.** `OPTIONS["connect_timeout"]`(초, 기본 10)은 `setup()`이 여는 연결마다 - 첫 프로브 연결과
`min_size` 연결 각각을 하나씩 - 그리고 `setup()` 없이 프로세스의 첫 쿼리가 여는 연결을 제한한다. TCP 연결과 TLS
핸드셰이크, 서버의 인사, 로그인, asyncmy의 세션 쿼리(`sql_mode`, `init_command`, autocommit), 프로브의
`mysql_server_data` 쿼리까지 적용된다. 바깥 기한은 50ms를 더해 asyncmy 자체의 TCP/TLS 기한이 먼저 끝나면 오류 번호
2003(`Can't connect to MySQL server ...`)을 내게 한다. 그 밖에 인사, 로그인, 쿼리에서 멈추면 `django.db.OperationalError`
오류 번호 2013과 `Lost connection to MySQL server ...` 문구를 낸다(TCP 연결만 받고 응답하지 않는 서버에는 Django
연결도 첫 패킷에 같은 클래스와 번호를 내지만, 뒤의 정지에는 Django에 제한이 없다). TLS 핸드셰이크에서
멈추면 두 번호 중 어느 것이든 나올 수 있다. 값으로 `True`나 `False`를 주면 `ValueError`가 난다.
`ASYNCOPATION["password"]` 함수의 시간은 세지 않으며 풀의 `timeout`이 제한한다(`OPTIONS["password_creator"]` 호출은
센다). Django의 `connect_timeout`과 달리 이 제한은 `init_command`와 프로브 쿼리도 덮는다. 제한보다 느린
`init_command`는 이제 Django가 기다리는 곳에서 실패한다. `setup()` 뒤의 쿼리는 `connect_timeout`이 제한하지 않는다.
서버 쪽 제한(`max_statement_time`, `max_execution_time`, 락 대기 시간)이나 서버의 모든 응답을 제한하는
`OPTIONS["read_timeout"]`을 쓴다. 풀이 나중에(커지거나 연결을 바꿀 때) 여는 연결은 풀의 `timeout`이 제한하고,
`connect_timeout`에서는 asyncmy가 TCP 연결과 TLS 핸드셰이크에 직접 거는 제한만 남는다. `setup()`의 로그인(`setup()` 없이 처음 실행한 쿼리가 여는 로그인도 포함)이 실패하거나
취소되면 TLS가 맺어진 뒤에도 전송을 바로 끊는다. 풀이 나중에 여는 연결이 실패하거나 취소되면 asyncmy가 이를
정상적으로 닫으므로, TLS에서는 응답 없는 서버가 종료 대기 시간(30초)까지 연결을 붙들 수 있다.

**TLS:** mysqlclient는 서버가 지원하면 언제나 TLS를 쓰지만, asyncmy는 `OPTIONS`에 `ssl`이 있을 때만 쓴다. 서버가 다른 호스트에
있으면 두 드라이버가 모두 받는 `"OPTIONS": {"ssl": {"ca": "/path/to/ca.pem"}}`을 설정한다. 그러면 asyncmy가 인증서와 호스트
이름을 검증한다. MySQL이 스스로 만든 인증서로는 되지 않는다. Python 3.13 이상은 그 `ca.pem`을 주어도 거부한다. 그런 서버에는
`{"ssl": {"verify_mode": False}}`로 검증 없이 암호화만 하거나, 서버에 제대로 발급한 인증서를 둔다. 인증서를 검증하지 않으면
애플리케이션과 서버 사이의 트래픽을 바꿀 수 있는 사람이 비밀번호를 알아내고 데이터를 읽을 수 있다.

**비밀번호를 평문으로 보내는 로그인**에는 인증서와 호스트 이름을 검증하는 `ssl`이 필요하다. RDS와 Aurora의 AWS IAM 인증, 일부
LDAP·PAM 로그인이 여기에 해당한다. RDS라면 `ca`에 AWS의 인증서 번들을 지정한다. Unix 소켓에는 `ssl`이
필요 없다. 그 밖에는 오류 2059로 실패한다.

기본값 `utf8mb4`가 아닌 **다른 charset**은 `OPTIONS["charset"]`에 설정한다. `init_command`를 포함해 어디에서도
**`SET NAMES`로 바꾸지 않는다.** 값은 드라이버가 아는 charset에 맞춰 이스케이프되므로, 서버만 `gbk` 같은 다른 charset이면 값이
SQL로 실행될 수 있다.

Django는 모든 `OPTIONS` 키를 `MySQLdb.connect`에 넘기므로 Asyncopation의 설정은 별도의 키에 둔다.

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        # NAME, USER, PASSWORD, HOST ... 는 그대로
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
            "kill_on_cancel": False,
        },
    }
}
```

| 풀 옵션 | |
|---|---|
| `min_size`, `max_size` | 열어 두는 연결 수와 최대 연결 수 |
| `timeout` | 쿼리가 연결을 기다리는 시간(초). 넘으면 `OperationalError` |
| `max_waiting` | 동시에 기다릴 수 있는 수. 0이면 제한 없음 |
| `max_idle` | 연결이 유휴 상태로 있을 수 있는 시간(초). 넘으면 새 연결로 바꾼다. PostgreSQL의 `max_lifetime` 같은 총 수명이 아니다 |

위 값이 기본값이다. `CONN_HEALTH_CHECKS`를 켜면 풀이 연결을 빌려줄 때마다 ping을 보내므로 트랜잭션 밖의 쿼리마다 왕복이 한 번
늘어난다. Django는 요청마다 한 번만 보낸다.

`ASYNCOPATION["password"]`는 풀의 모든 연결, 첫 연결, `kill_on_cancel`에 쓸 [async 비밀번호 함수](setup-KO.md#함수에서-비밀번호를-받기)를 받는다.
`PASSWORD`와 `OPTIONS["password"]`보다 우선한다. 옆에 `OPTIONS["password_creator"]`를 두면 거부한다.
MySQL과 MariaDB는 비밀번호를 `latin1`로 인코딩하므로 함수는 `latin1`에 맞는 텍스트를 반환해야 한다. 다른 결과는 함수와 `latin1`을 알려 주는 `ValueError`를 내며, 값은 결코 알려 주지 않는다.
asyncmy는 풀의 lock을 잡은 채 함수를 부르므로, 느린 함수는 연결이 놀고 있을 때도 그 별칭의 모든 빌림을 늦춘다.
함수 안의 캐시가 이를 피한다.
비밀번호 함수를 쓰면 비밀번호를 평문으로 보내는 로그인(AWS IAM 인증)에는 위에서 설명한 대로 서버와 호스트 이름을
검증하는 `OPTIONS["ssl"]`이 여전히 필요하다. PostgreSQL 별칭에서 `ASYNCOPATION`은 `password`와 `engine`만 받으며, 풀은
`OPTIONS["pool"]`에 둔다.

## 취소된 문장

태스크는 타임아웃, 실패한 `TaskGroup`, 또는 클라이언트 연결이 끊겼을 때 Django의 ASGI 핸들러가 취소한다. 그러면 asyncmy는
연결을 닫고(재연결 비용이 든다) **서버는 그 문장을 계속 실행한다**. 서버는 다음에 그 연결에 쓸 때에야 끊긴 것을 알아채므로
쓰기와 행 락 대기는 끝까지 실행된다.

- **행 락 대기**는 락을 얻거나 `innodb_lock_wait_timeout`(기본 50초)이 지날 때까지 이어진다. MySQL의 메타데이터 락
  대기는 `lock_wait_timeout`까지 이어지고, MariaDB는 약 1초 안에 알아챈다. 트랜잭션이 잡은 락도 그때까지 남는다.
- **`SLEEP()`**은 약 5초, `GET_LOCK()`은 약 1초 안에 반환하지만 문장은 계속된다. 행마다 도는 `SLEEP()`은 남은 행마다
  실행된다(MySQL 8.4와 MariaDB 11.8에서 측정).
- **트랜잭션 밖에서** 취소된 쓰기는 **그대로 커밋될 수 있다**.
- 세션은 문장이 끝날 때까지 남으므로 서버의 연결이 `max_size`보다 많을 수 있다.

**이런 문장을 제한하려면** `OPTIONS["init_command"]`로 서버에 제한을 둔다. MariaDB의 `max_statement_time`(초 단위,
`SET SESSION max_statement_time = 30`)은 모든 문장에 적용된다. MySQL의 `max_execution_time`(밀리초 단위)은 `SELECT`에만
적용되므로 쓰기는 락 대기로 제한한다(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

**아예 멈추려면** `"kill_on_cancel": True`를 켠다. 취소된 문장, 버려진 스트림, 제때 끝까지 읽지 못한 스트림 때문에 연결이
닫히면 드라이버가 `KILL CONNECTION`으로 서버 세션을 끝낸다. 백그라운드 태스크 하나가 풀과 별도인 자기 연결 하나로 보내며,
`async_atomic` 안에서는 가장 바깥 블록을 나갈 때 보낸다.

- 락은 서버가 트랜잭션을 롤백하고 나면 풀린다. 취소된 쓰기는 그 전에 끝난 경우에만 커밋된다.
- 보내지 못한 KILL은 `asyncopation.drivers.mysql` logger에 WARNING으로 남는다.
- **프록시나 로드 밸런서 뒤에서는 켜지 않는다.** 드라이버가 먼저 서버의 신원을 비교하고 프록시를 알아채면 옵션을 끄지만, 모든
  프록시를 알아챌 수는 없다.
- 데이터베이스 사용자에게 추가 권한은 필요 없다. `CONNECTION_ADMIN`이나 `SUPER`는 주지 않는다. 다른 사용자의 세션까지 끝낼
  수 있게 된다.

**`max_connections`의 여유:** 프로세스와 별칭마다 `max_size`에, 초당 취소 수 × 취소된 문장이 더 실행되는 시간(초, 최대 락
대기 타임아웃)을 더한다. `kill_on_cancel`을 켜면 하나에, 초당 취소 수 × KILL과 롤백에 걸리는 시간(보통 1초 미만, 큰 쓰기는
더 길다)을 더한다. 측정값은 [ADR-0003](../adr/0003-driver-contract.md)에 있다.

## 일찍 끝나는 스트림

`aiterator()`의 `async for`는 루프를 도는 동안 서버에서 읽는다. MySQL 프로토콜은 결과를 끝까지 읽어야 그 연결로 다른 일을 할
수 있으므로, 루프를 일찍 나가면 비용이 든다. 요약하면 **루프가 일찍 멈출 수 있으면 쿼리를 제한하고(slicing, `LIMIT`),
스트림을 쥔 generator는 순회하는 태스크에서 닫는다**(`async with contextlib.aclosing(gen()) as rows:`).

| 루프가 끝나는 방식 | 트랜잭션 밖 | 트랜잭션 안 |
|---|---|---|
| `break` | 남은 결과를 최대 5초 읽고, 넘으면 연결을 바꾼다 | 남은 결과를 시간 제한 없이 읽는다 |
| 루프 본문의 오류 | 연결을 바로 바꾼다 | 남은 결과를 시간 제한 없이 읽는다 |
| 루프가 취소됨 | 연결을 바로 바꾼다 | 같다. 그래서 트랜잭션을 잃는다 |

- 남은 결과가 크면 그만큼 오래 걸리고, 5초를 넘으면 `asyncopation.drivers.mysql`에 WARNING을 한 번 남긴다.
- 스트림을 연 채 **가장 바깥 블록이 롤백하면** ROLLBACK은 남은 결과를 읽지 않고 연결을 닫는다. 서버는 알아채는 대로
  롤백하고, 다음 쿼리는 새 연결을 연다.
- **루프 본문의 오류 뒤** 서버가 문장 시간 제한이나 `KILL QUERY`가 아닌 오류(deadlock, 락 대기 시간 초과 등)로 읽기를
  끝내면 트랜잭션을 잃는다. 루프의 오류에 note가 붙고, 블록의 다음 문장은 `TransactionManagementError`를 낸다.
- **태스크가 취소되는 중에** 트랜잭션 안에서 스트림을 닫으면 최대 5초만 읽고, 넘으면 트랜잭션을 잃는다
  (`OperationalError`). `except asyncio.CancelledError:`나 `finally` 안의 정리 코드, `Task.uncancel()` 없이 취소를 삼킨
  태스크도 해당한다. 그래서 `asyncio.timeout`이 중첩 블록을 끊고 바깥 블록이 계속하면, 남은 결과를 읽는 데 5초가 넘을 때
  바깥 트랜잭션을 잃는다. PostgreSQL은 cursor를 바로 닫으므로 바깥 블록이 커밋된다.
- **닫지 않고 떠난 generator**는 나중에 이벤트 루프가 다른 태스크에서 닫는다. 가장 바깥 ROLLBACK은 그것을 기다리지 않는다.
  COMMIT과 savepoint는 기다린다. 태스크가 취소되는 중이면 최대 5초이고 넘으면 `TransactionManagementError`이며, 기다리는
  중에 취소되면 바로 롤백한다.
- **느리게 소비하면** 서버의 `net_write_timeout` 때문에 연결을 잃을 수 있다.

**`DISABLE_SERVER_SIDE_CURSORS`**면 쿼리를 실행할 때 결과를 읽으므로 쿼리 하나는 남기는 것이 없다. `CALL`의 뒤쪽 결과는 close
때 여전히 읽는다. ROLLBACK은 스트림을 먼저 닫고, ROLLBACK, COMMIT, savepoint는 다른 태스크가 닫고 있는 스트림을 시간
제한 없이 기다린다.

## 세션 상태

직접 설정한 상태는 연결이 풀로 돌아간 뒤에도 남는다. `UNLOCK TABLES`가 없는 `LOCK TABLES`, `SET SESSION`이 그렇다.
드라이버는 추적하지 않는다. 모든 연결에 필요한 설정은 `OPTIONS["init_command"]`에 둔다.
