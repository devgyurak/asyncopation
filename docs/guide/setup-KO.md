<!-- i18n: source=docs/guide/setup.md source-sha256=338d0e786745 -->
# 설정

## 설치

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3와 psycopg_pool
pip install "django-asyncopation[mysql]"        # asyncmy, MySQL과 MariaDB용
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg에는 머신에 설치된 PostgreSQL 클라이언트 라이브러리(libpq)가 필요하다. `pip install "psycopg[binary]"`는 자체
라이브러리를 포함한다. MySQL과 MariaDB에서는 전과 같이 Django에 `mysqlclient`가 필요하다. [MySQL과 MariaDB](mysql-KO.md)를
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

추적 도구처럼 미들웨어 로딩에 끼어드는 패키지에는 Django의 경로 대신 `asyncopation._django.middleware.…`가 보인다. `settings.MIDDLEWARE`를 읽으면 언제나 직접 쓴 값이 나온다.

스크립트와 테스트는 `await asyncopation.setup()`과 `await asyncopation.close(timeout=10)`을 직접 호출한다. `setup()` 이전에 데이터베이스를 사용하면(쿼리 경로, 예: `alist()`) 풀이 지연 방식으로 한 번 열리며, lifespan 래퍼 사용을 권장하는 경고가 로그에 남는다. `setup()`은 엔진이 지원되는 모든 데이터베이스(`django.db.backends.postgresql`, MySQL과 MariaDB를 함께 맡는 `django.db.backends.mysql`, `django.db.backends.oracle`)를 열고 나머지는 건너뛴다.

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

설정하지 않으면 Asyncopation은 `min_size=1`, `max_size=10`을 쓴다. MySQL, MariaDB, Oracle에는 별도의 설정이 있다([MySQL](mysql-KO.md), [Oracle](oracle-KO.md)).

**양쪽을 모두 센다.** 동기 코드(admin, 동기 뷰, `sync_to_async`, Django 자체의 `a*` 메서드)는 Asyncopation의 풀과 별개로
Django의 연결을 쓴다. `OPTIONS["pool"]`을 설정하면 Django도 같은 숫자로 연결을 풀링한다(이때 Django는 `CONN_MAX_AGE`가 0이어야
한다). 서버는 워커 프로세스와 데이터베이스마다 Asyncopation의 `max_size`에, Django가 여는 만큼을 더 받아야 한다. 풀을 쓰면 다시
`max_size`, 쓰지 않으면 스레드마다 연결 하나다.

**`max_size`는** 한 프로세스에서 동시에 실행되는 쿼리 수로 정한다. 진행 중인 요청 수에, 각 요청이 `gather()`로 함께 실행하는
쿼리 수를 곱한다. 빈 연결을 찾지 못한 쿼리는 `timeout`초를 기다린 뒤 `OperationalError`를 낸다. `aiterator()` 루프와
`async_atomic` 블록은 도는 내내 연결을 잡고 있다.

**`CONN_HEALTH_CHECKS`를** 켜면 어느 데이터베이스에서나 풀이 연결을 빌려줄 때마다 연결을 확인한다. 그래서 트랜잭션 밖의 쿼리마다 왕복이 한 번
늘어난다. Django는 요청마다 한 번만 확인한다.

PgBouncer, ProxySQL 같은 풀러 뒤에서는 [커넥션 프록시](proxies-KO.md)를 보라.
