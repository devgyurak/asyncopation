<!-- i18n: source=docs/guide/setup.md source-sha256=84fa2f37cef1 -->
# 설정

## 설치

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3와 psycopg_pool 3.3+
pip install "django-asyncopation[mysql]"        # asyncmy, MySQL과 MariaDB용
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg에는 머신에 설치된 PostgreSQL 클라이언트 라이브러리(libpq)가 필요하다. `pip install "psycopg[binary]"`는 자체
라이브러리를 포함한다. PostgreSQL extra는 async 비밀번호 함수를 받는 첫 릴리스인 `psycopg-pool>=3.3`이 필요하다. MySQL과 MariaDB에서는 전과 같이 Django에 `mysqlclient`가 필요하다. [MySQL과 MariaDB](mysql-KO.md)를
보라. [Oracle](oracle-KO.md)도 따로 페이지가 있다.

요구 사항: Python 3.12+, Django 6.1(6.1.4 이상), asgiref 3.13+, lifespan 이벤트를 보내는 ASGI 서버(uvicorn, hypercorn, granian) 또는 [django-bolt](api-frameworks-KO.md#django-bolt).
`DATABASES`의 `ENGINE`은 Django의 것을 그대로 쓴다.

개발할 때도 이런 서버를 쓴다: `uvicorn mysite.asgi:application --reload`. Django의 `manage.py runserver`는 WSGI라서 요청마다 자기
이벤트 루프에서 실행되어 새 풀을 열고 그대로 버려둔다. Daphne는 lifespan 이벤트를 보내지 않으므로 풀이 처음 쓸 때
경고와 함께 열리고, 종료할 때 닫히지 않는다.

## 구성

앱을 등록하면 `AppConfig.ready()`가 `DATABASES`로부터 async 드라이버를 구성한다. 그리고 ASGI 애플리케이션을 감싸서 시작할 때 풀을 열고 종료할 때 닫는다
(`LifespanApp`은 `lifespan` 스코프를 직접 처리하며 안쪽 앱으로 전달하지 않는다. Django의 ASGI 핸들러는 이를 처리할 수 없다).

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

`asyncopation.asgi.get_asgi_application()`은 `django.core.asgi.get_asgi_application()`의 자리에 쓴다. Django의 것을 써도 동작한다. Django의
핸들러는 동기 ORM의 연결을 닫기 위해 요청마다 스레드를 시작한다. 이 핸들러는 동기 코드를 실행한 요청에서만 시작하고([ADR-0018](../adr/0018-asgi-handler.md)),
Django의 security, common, CSRF, X-Frame-Options, CSP, session, authentication, message 미들웨어를 이벤트 루프에서 실행한다. `MIDDLEWARE`는
그대로 둔다. 다음과 같은 요청에서는 스레드를 다시 쓴다.

- 동기 뷰, 스트리밍이나 파일 응답, 업로드된 파일, `FILE_UPLOAD_MAX_MEMORY_SIZE`보다 큰 본문
- Django ORM의 쿼리, 저장되는 세션(`SESSION_SAVE_EVERY_REQUEST`면 매번. [직접 만든 부분](sessions-KO.md#세션을-스레드에서-저장하는-경우)이 없는 [`asyncopation.sessions.db`](sessions-KO.md)의 세션은 예외), Django의 [인증 백엔드](authentication-KO.md)가 읽는 사용자와 권한, 로그인, 다시 만들어야 하는 오래된 비밀번호 해시, 메시지, CSRF 검사(POST, PUT, PATCH, DELETE.
  `CSRF_USE_SESSIONS`면 모든 요청)
- Memcached나 Redis처럼 자기 `close()`가 있는 캐시 백엔드를 사용한 요청, 직접 만든 세션 엔진이나 메시지 저장소
- 동기이거나 `MiddlewareMixin`만 상속한 다른 미들웨어, 직접 만들었거나 패키지에 있는 `request_started` / `request_finished` 리시버

`asgiref`가 3.13이나 3.14가 아니면 Asyncopation의 릴리스가 지원할 때까지 Django처럼 모든 요청이 스레드를 쓴다.

추적 도구처럼 미들웨어 로딩에 끼어드는 패키지에는 Django의 경로 대신 `asyncopation._django.middleware.…`가 보인다. `settings.MIDDLEWARE`를 읽으면 언제나 직접 쓴 값이 나온다. 다른 핸들러가 같은 순간에 로딩하는 일이 열 번 연달아 겹치면 Django의 미들웨어가 스레드에서 실행되고, `RuntimeWarning`이 이를 알린다.

스크립트와 테스트는 `await asyncopation.setup()`과 `await asyncopation.close(timeout=10)`을 직접 호출한다. `setup()` 이전에 데이터베이스를 사용하면(쿼리 경로, 예: `alist()`) 풀이 지연 방식으로 한 번 열리며, lifespan 래퍼 사용을 권장하는 경고가 로그에 남는다. `setup()`은 엔진이 지원되는 모든 데이터베이스(`django.db.backends.postgresql`, MySQL과 MariaDB를 함께 맡는 `django.db.backends.mysql`, `django.db.backends.oracle`, 또는 `ASYNCOPATION["engine"]`에 표준 엔진을 적은 프로젝트 백엔드)를 열고 나머지는 건너뛴다.

풀을 다른 시작/종료 작업과 함께 사용하려면 앱을 감싸는 대신 직접 작성한 lifespan 핸들러에서 `setup()` / `close()`를 호출한다.

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # 예: Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**테스트에서는** 테스트 러너가 `ready()` 이후에 테스트 데이터베이스를 만들고 `NAME`을 바꾼다. 테스트 데이터베이스가 만들어진 뒤(예를 들어 세션 픽스처에서 `setup_databases` 직후) `asyncopation.configure()`를 한 번 호출한다. 그 전에 드라이버를 열면 원래 데이터베이스에 연결하는 대신 `ImproperlyConfigured`로 실패한다.

## 커넥션 풀

Asyncopation은 데이터베이스와 이벤트 루프마다 풀을 하나 둔다. 즉 워커 프로세스마다 하나다(django-bolt는 워커 스레드마다). 트랜잭션 밖의 문장은 실행하는
동안만 연결을 빌리고, `async_atomic` 블록은 끝날 때까지 연결 하나를 잡는다.

PostgreSQL의 풀은 Django와 같은 자리인 `OPTIONS["pool"]`에서 설정하며, 옵션은
[`psycopg_pool.AsyncConnectionPool`](https://www.psycopg.org/psycopg3/docs/api/pool.html)의 것이다.

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... 는 그대로
        "OPTIONS": {"pool": {"min_size": 2, "max_size": 20, "timeout": 10}},
    }
}
```

설정하지 않으면 Asyncopation은 `min_size=1`, `max_size=10`을 쓴다. MySQL, MariaDB, Oracle에는 풀 설정이 따로 있다([MySQL](mysql-KO.md), [Oracle](oracle-KO.md)). 모든 데이터베이스는 아래에서 설명하는 비밀번호 함수와 엔진 키도 `DATABASES[alias]["ASYNCOPATION"]`에 받는다.

**양쪽을 모두 센다.** 동기 코드(admin, 동기 뷰, `sync_to_async`, Django 자체의 `a*` 메서드)는 Asyncopation의 풀과 별개로
Django의 연결을 쓴다. `OPTIONS["pool"]`을 설정하면 Django도 같은 숫자로 연결을 풀링한다(이때 Django는 `CONN_MAX_AGE`가 0이어야
한다). 서버는 워커 프로세스와 데이터베이스마다 Asyncopation의 `max_size`에, Django가 여는 만큼을 더 받아야 한다. 풀을 쓰면 다시
`max_size`, 쓰지 않으면 스레드마다 연결 하나다.

**`max_size`는** 한 프로세스에서 동시에 실행되는 쿼리 수로 정한다. 진행 중인 요청 수에, 각 요청이 `gather()`로 함께 실행하는
쿼리 수를 곱한다. 빈 연결을 찾지 못한 쿼리는 `timeout`초를 기다린 뒤 `OperationalError`를 낸다. `aiterator()` 루프와
`async_atomic` 블록은 도는 내내 연결을 잡고 있다. 사용 중인 연결 수와 연결을 기다리는 쿼리 수는 [`pool_stats()`](observing-KO.md#풀의-숫자)로 본다.

**`CONN_HEALTH_CHECKS`를** 켜면 어느 데이터베이스에서나 풀이 연결을 빌려줄 때마다 연결을 확인한다. 그래서 트랜잭션 밖의 쿼리마다 왕복이 한 번
늘어난다. Django는 요청마다 한 번만 확인한다.

PgBouncer, ProxySQL 같은 풀러 뒤에서는 [커넥션 프록시](proxies-KO.md)를 보라.

## 함수에서 비밀번호를 받기

프로세스가 실행되는 동안 비밀번호가 바뀌면, 예를 들어 RDS나 Aurora의 AWS IAM 인증 토큰이라면,
`ASYNCOPATION["password"]`에 async 함수를 둔다:

```python
# settings.py
from myproject.passwords import password_for

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... as before
        "ASYNCOPATION": {
            "password": password_for,
        },
    }
}
```

```python
# myproject/passwords.py
async def password_for(alias: str) -> str: ...
```

Asyncopation은 열려고 시도하는 모든 연결마다 `password_for(alias)`를 기다린다. `setup()`의 첫 연결,
시작할 때 풀이 여는 모든 연결, 풀이 커질 때와 연결을 바꾼 뒤에 여는 연결, 그리고 MySQL과 MariaDB의 `kill_on_cancel` 연결이
해당한다. 함수는 별칭을 받으므로 하나의 함수가 여러 데이터베이스를 맡을 수 있고, `str`을 돌려준다.

`DATABASES`의 `PASSWORD`는 Django의 것이다. 마이그레이션, admin, 동기 뷰는 이것을 쓰거나
[프로젝트의 백엔드](#프로젝트의-백엔드)에서 설명하는 프로젝트 백엔드를 쓴다. Asyncopation의 연결에서는
함수가 `PASSWORD`와 `OPTIONS`의 비밀번호보다 우선한다.

async 함수만 받는다. `async def`이거나 `__call__`이 async인 객체이며, 후자는 토큰 캐시에 잘 맞는다.
동기 함수는 이벤트 루프를 막게 된다. `boto3`의 자격 증명 갱신이 HTTP 요청을 보낼 수 있기 때문이다. `boto3`는 `await asyncio.to_thread(...)`로 부른다. `inspect.markcoroutinefunction`으로만 표시한 동기 함수도 거부한다. 본문이 여전히 인라인으로 실행되기 때문이다. 점으로 구분한 경로는 받지 않는다. `settings.py`에서
함수를 import한다. 함수의 모듈은 모델을 import하면 안 되고, 함수는 자기 비밀번호를 돌려주는 데이터베이스를 쿼리하면
안 된다(그 쿼리가 연결을 열고 함수를 다시 부른다). 호출이 겹칠 수 있으므로 캐시에는 `asyncio.Lock`이 필요하다.
워커 태스크가 PostgreSQL의 풀과 MySQL/MariaDB의 `kill_on_cancel` 연결에서 함수를 부르므로 함수가 컨텍스트 변수에 기대면 안 된다.

모든 호출은 풀의 `timeout`(기본 30초)으로 제한되며 첫 연결도 마찬가지다. 타임아웃이 만료될 때 아직
실행 중인 호출은 함수, 별칭, 제한 시간을 알려 주는 `TimeoutError`로 끝난다. PostgreSQL, MySQL, MariaDB의
첫 연결은 그 `TimeoutError`를 직접 내고, 그 밖의 경우에는 타임아웃 `OperationalError`의 원인이 된다
(PostgreSQL에서는 `psycopg_pool.PoolTimeout`의 원인이 되고, 그것이 `OperationalError`의 원인이다). Oracle은
초기 연결을 모두 여는 데 하나의 기한을 쓰므로, 첫 연결이 멈춰도 `OperationalError`를 낸다. `setup()`은 첫
연결에서 함수가 낸 오류를 즉시 내고, `min_size`의 뒤쪽 초기 연결이 실패하면 MySQL, MariaDB, Oracle에서는
즉시, PostgreSQL에서는 풀의 30초 시작 대기 후에 그렇게 한다. MySQL, MariaDB, Oracle에서는 함수의 오류가
일어나는 즉시 같은 오류 객체로 호출자에게 전달된다: `OSError`, `TimeoutError`, 데이터베이스 라이브러리의
오류는 변환되지 않으며 끊긴 연결이 아니다. 함수가 작업 자체는 취소되지 않았는데 내는 `CancelledError`는
`CancelledError`를 원인으로 한 `OperationalError`로 난다(PostgreSQL 풀의 시작이나 빌릴 때는 `PoolTimeout`의 원인으로),
그래서 호출자를 취소하지 않는다. 반대로 함수가 취소를 잡고 비밀번호를 돌려주어도 취소는 없던 일이 되지 않는다. 그래도 호출은 시간이 초과된 것이고,
호출자는 취소된 것이다. 풀을 닫으면 진행 중인 호출이 취소된다. `kill_on_cancel`은 시도마다 함수 호출까지 합해 5초가 주어지며, 실패하면 로그만 남긴다. MySQL과 MariaDB에서는 `setup()`과 첫 쿼리의 로그인 제한 `OPTIONS["connect_timeout"]`이 함수의 시간을 세지 않는다([MySQL](mysql-KO.md#드라이버와-옵션)). 위의 풀 `timeout`은 센다. PostgreSQL을 위해 저장한 오류는 다음 성공과 `close()`에서
지워진다.

MySQL과 MariaDB에서는 반환된 비밀번호가 `latin1`에 들어맞아야 한다. 다른 텍스트는 함수와 `latin1`을
알려 주는 `ValueError`를 내며, 값은 결코 알려 주지 않는다.

비밀번호는 설정의 어떤 `repr()`에도 없고, Asyncopation은 연결의 결과나 인자를 로그에 남기지 않는다.
비밀번호 함수의 오류는 로그 메시지에 클래스 이름으로만 나타난다. Asyncopation 자체, `robust=True`인 `on_commit()` 훅,
세션 저장소, Django의 요청, 보안, 디스패치 및 작업 로거 모두 클래스만 보여 준다. `LifespanApp`의 시작이 실패했을 때의 메시지도 그렇다. 예외 자체를 로그에 남기는 프로젝트 자체 로거는 다루지 않는다. 이 로거들의 필터는 비밀번호 함수가 있는 데이터베이스가 있을 때만 설치된다. 시작 후에 생성되는
`django.security.<class>` 로거까지 다루려고 필터는 프로세스 전역의 `logging` 레코드 팩터리와 `makeLogRecord`를 감싼다.
둘 중 하나를 바꾸는 프로젝트는 `setup()` 전에 `configure()`를 다시 부르면 된다.

거부되는 설정은 `ImproperlyConfigured`를 낸다. 동기 함수, 점으로 구분한 경로,
PostgreSQL의 `ASYNCOPATION`에 있는 `pool`(풀은 `OPTIONS["pool"]`에 남는다), MySQL과 MariaDB에서 함수와 함께
쓰는 `OPTIONS["password_creator"]`, Oracle에서 함수와 함께 쓰는 `OPTIONS["access_token"]`, 그리고 Oracle에서
함수와 함께 쓰는 자격 증명(`user/password@...`, `USER`가 비어 있으면 `user/password`나 `host:1521/service`도 포함)을 담은 `NAME` 연결 문자열, 또는 빈 `USER`다: 사용자는 `USER`에, 주소는 `NAME`에 둔다(`USER`가 설정돼 있으면 `host/service`, `host:1521/service`, `//host/service`는 주소다. `tcp://`, `tcps://` 또는 `//`로 시작하고 쿼리 값에 `@`가 있는 URL, 예를 들어 `tcps://h/s?ssl_server_cert_dn="CN=a@b"`도 받으며, 올바른 연결 설명자도 받는다). `str`이 아닌 결과는
함수를 부를 때 `TypeError`를 내며, 메시지에 함수의 이름과 결과의 타입이 있고 결과 값은 결코 없다.

### 토큰 캐시

RDS와 Aurora의 AWS IAM 인증 토큰은 15분 동안 유효하다. 토큰을 별칭마다 캐시하고 1분 전에 갱신한다.
lock이 겹치는 호출을 한 번의 가져오기로 묶는다:

```python
# myproject/passwords.py
import asyncio
import time

import boto3
from django.conf import settings


class TokenPassword:
    def __init__(self, region: str, lifetime: float = 14 * 60) -> None:
        self.region = region
        self.lifetime = lifetime
        self.lock = asyncio.Lock()
        self.tokens: dict[str, tuple[str, float]] = {}

    async def __call__(self, alias: str) -> str:
        async with self.lock:
            now = time.monotonic()
            token, expires = self.tokens.get(alias, ("", 0.0))
            if not token or now >= expires:
                db = settings.DATABASES[alias]

                def generate() -> str:
                    client = boto3.client("rds", region_name=self.region)
                    return client.generate_db_auth_token(
                        DBHostname=db["HOST"],
                        Port=int(db["PORT"] or 5432),
                        DBUsername=db["USER"],
                        Region=self.region,
                    )

                token = await asyncio.to_thread(generate)
                self.tokens[alias] = (token, now + self.lifetime)
            return token


tokens = TokenPassword("eu-west-1")
```

```python
# settings.py
from myproject.passwords import tokens

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST, PORT ... as before
        "ASYNCOPATION": {"password": tokens},
    }
}
```

이 예제는 `PORT`가 비어 있으면 PostgreSQL의 기본 포트 5432를 쓴다. MySQL과 MariaDB에는 3306을 쓴다.
하나의 `asyncio.Lock`은 하나의 이벤트 루프에 속한다. 프로세스가 하나 이상의 이벤트 루프에서 풀을
실행하면 루프마다 자기 `TokenPassword`를 둔다.

MySQL과 MariaDB에서 AWS IAM 인증은 비밀번호를 평문으로 보내므로, [MySQL 페이지](mysql-KO.md#드라이버와-옵션)에서 설명하는 대로
`OPTIONS["ssl"]`에 RDS 인증서 번들을 지정한다. 그렇지 않으면 로그인이 오류 2059로 실패한다. `boto3`는 동기이므로
클라이언트 생성과 토큰 서명 모두 `asyncio.to_thread()`에서 실행된다.

### 프로젝트의 백엔드

Django 자체 연결은 함수를 부르지 않는다. 그 연결에도 바뀌는 비밀번호를 주려면 Django 백엔드를 상속하고
`get_connection_params()`를 오버라이드하며(Oracle에서는 비밀번호를 바꾸도록 `get_new_connection()`) `ENGINE`에
그 서브클래스를 적는다. `ASYNCOPATION["engine"]`에는 서브클래스가 확장하는 Django의 세 엔진 중 하나를 적는다:

```python
# myproject/db/backend/base.py
from django.db.backends.postgresql.base import DatabaseWrapper


class DatabaseWrapper(DatabaseWrapper):
    def get_connection_params(self):
        params = super().get_connection_params()
        params["password"] = current_password()  # Django's synchronous password source
        return params
```

```python
# settings.py
DATABASES = {
    "default": {
        "ENGINE": "myproject.db.backend",
        "ASYNCOPATION": {
            "engine": "django.db.backends.postgresql",
            "password": password_for,
        },
    }
}
```

`ASYNCOPATION["engine"]`은 `django.db.backends.postgresql`, `django.db.backends.mysql`(MySQL과 MariaDB),
`django.db.backends.oracle` 중 하나다. Asyncopation은 프로젝트 백엔드를 import하지 않고 서브클래스인지
확인하지도 않는다. 그 값을 그대로 신뢰한다. `ENGINE`이 이 세 이름 중 하나면 같은 값이어야 한다.
키가 없으면 예전처럼 다른 `ENGINE`은 지원하지 않는다. `django.contrib.gis`의 엔진
(`django.contrib.gis.db.backends.postgis`, `.mysql`, `.oracle`, `.spatialite`)은 이 키와 함께 거부된다. 이들은
자기만의 GIS 컴파일 래퍼가 필요하다.

Django의 PostgreSQL 풀(`OPTIONS["pool"]`)에서는 Django가 풀을 만들 때 백엔드의 `get_connection_params()`가 한 번
실행되고, 풀이 여는 모든 연결이 그 한 번의 결과를 쓴다. 돌려주는 비밀번호나 토큰은 갱신되지 않는다.
비밀번호가 바뀐다면 그 별칭에서는 Django의 풀을 꺼 두고 Django가 새 연결마다 `get_connection_params()`를 부르게 한다.

백엔드가 SQL, `OPTIONS`, 연결에서 바꾸는 것은 Asyncopation의 연결에 닿지 않는다. 컴파일 전용 래퍼는 Django의
기본 것을 그대로 쓴다. 백엔드만 아는 `OPTIONS` 키, 예컨대 django-iam-dbauth의 `use_iam_auth`는 우리 드라이버에서
여전히 실패한다. MySQL과 Oracle에서는 설정할 때, PostgreSQL에서는 풀을 열 때 실패한다. 추가 `OPTIONS` 키가
필요 없는 몇 줄짜리 프로젝트 백엔드면 충분하다.

### 한계

- RDS에 IAM 인증으로 로그인하는 것은 **AWS를 상대로 시험하지 않았다**. 테스트는 비밀번호가 바뀌는 로컬
  데이터베이스 서버와 토큰 원본을 대신하는 가짜를 쓴다. 실제 RDS 인스턴스를 대상으로 한 검증은 없다.
- django-iam-dbauth처럼 `OPTIONS`에서 자기 키를 읽는 패키지는 같은 별칭에서 Asyncopation과 함께 쓸 수
  없다. 우리 드라이버가 모르는 키를 거부하기 때문이다. 위에서 보인 대로 직접 백엔드를 쓰라.
- PostgreSQL에서는 함수의 오류가 빌리는 시간(기본 30초)이 다될 때 나타난다. 오늘 잘못된 비밀번호가 그렇듯이
  말이다. `setup()`은 첫 연결의 오류를 바로 내고, 뒤쪽 초기 연결의 오류는 풀의 30초가 지난 뒤에 낸다.
- 함수는 자기 비밀번호를 주는 데이터베이스를 쿼리하면 안 된다. Oracle의 `access_token`(OAuth 및 OCI 토큰)과
  인증서나 사용자 이름처럼 바뀌는 다른 인자는 지원하지 않는다.
- MySQL과 MariaDB에서 asyncmy는 풀의 lock을 잡은 채 함수를 부르므로, 느린 함수는 연결이 놀고 있을
  때도 그 별칭의 모든 빌림을 막는다. 함수 안의 캐시가 이를 피한다. 어느 데이터베이스에서든 `close()`는
  함수를 기다리는 빌림에 자기 `timeout`(기본 10초)만큼 시간을 준 뒤 그 호출을 취소한다. 그러면 빌림은 `OperationalError`를
  받고, `close()`는 `TimeoutError`를 낸다.
- 취소된 뒤 정리에 오래 걸리는 함수가 있으면 `close()`가 더 기다린다. PostgreSQL에서는 최대 5초를 기다리며,
  그 뒤에 함수는 로그인하지 않고 혼자 끝난다. 함수는 자신을 실행하는 태스크에 `uncancel()`을 부르면 안 된다. 그 태스크는
  함수의 것이 아니다.
