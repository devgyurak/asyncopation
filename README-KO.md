<!-- i18n: source=README.md source-sha256=8a9dd438a807 -->
# Asyncopation

Django ORM을 위한 진짜 비동기 실행 계층. SQL은 여전히 Django가 만들고, Asyncopation은 `sync_to_async`로 스레드를 쓰는
대신 네이티브 async 드라이버(PostgreSQL은 psycopg 3, MySQL과 MariaDB는 asyncmy)로 실행한다.

```python
books = await Book.aobjects.filter(published=True).alist()  # 네이티브 async I/O
await books[0].afetch("author")  # 이 책들 모두의 저자를 쿼리 한 번으로 로드한다
```

> **상태: pre-alpha.** 읽기, 관계 로드, 쓰기, 삭제, 트랜잭션이 동작하며 PostgreSQL, MySQL, MariaDB에서 Django 자체의
> 결과와 비교해 테스트한다. 다대다 쓰기(`aadd()`, `aset()`)와 `raw()`는 아직 구현되지 않았다. API는 바뀔 수 있다.
> [알려진 제한](docs/guide/migration-KO.md#알려진-제한)과 [계획](docs/design/plan-KO.md) 참고.

| | |
|---|---|
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| 요구 사항 | Python 3.12+, Django 6.1, asgiref 3.13+, ASGI |
| 이름 | *syncopation*(당김음, 엇박의 리듬) + *async*. Django Reinhardt에 대한 오마주 |

번역: [영어](README.md)

## 빠른 시작

```bash
pip install "django-asyncopation[postgresql]"  # MySQL과 MariaDB는 [mysql]
```

```python
# settings.py: DATABASES는 그대로 둔다
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py: 시작할 때 커넥션 풀을 열고 종료할 때 닫는다
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

개발할 때도 ASGI 서버로 실행한다(`uvicorn mysite.asgi:application --reload`). `manage.py runserver`는 WSGI라서 요청마다 새 풀을
연다([설정](docs/guide/setup-KO.md)).

```python
# models.py
from asyncopation import AsyncFetch, AsyncObjects
from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey("Author", on_delete=models.CASCADE)

    objects = models.Manager()  # 동기 ORM은 그대로 남는다
    aobjects = AsyncObjects()
    afetch = AsyncFetch()
```

```python
# views.py
import asyncio

from asyncopation import aq, asave, async_atomic


async def dashboard(request):
    books, total = await asyncio.gather(  # 두 쿼리가 연결 두 개에서 동시에 실행된다
        Book.aobjects.select_related("author").order_by("-id")[:20].alist(),
        Book.aobjects.acount(),
    )
    ...


async def rename(request, pk):
    async with async_atomic():
        book = await aq(Book.objects.select_for_update()).aget(pk=pk)
        book.title = request.POST["title"]
        await asave(book)
    ...
```

고칠 수 없는 모델은 `aq(User.objects.filter(...))`로 쓴다. 로드하지 않은 것은 몰래 쿼리하지 않고 예외를 낸다.
`book.author`에는 `select_related("author")`나 `await book.afetch("author")`가 필요하다.

> **`await book.asave()`가 아니라 `await asave(book)`을 쓴다.** 앞의 것은 Django의 메서드로, 다른 연결에서 저장하므로 `async_atomic`
> 안에서 `TransactionEscapeError`를 낸다. `book.adelete()`, `Book.objects.acreate()`, `book.tags.aadd()`도 같다
> ([트랜잭션](docs/guide/transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다)). Django의 `TestCase`를 Asyncopation과 함께 쓸 수
> 없는 것도 같은 이유다([테스트](docs/guide/testing-KO.md)).

## 가이드

| 쪽 | |
|---|---|
| [설정](docs/guide/setup-KO.md) | 설치, ASGI, 커넥션 풀 |
| [Django 기본 async ORM에서 옮겨오기](docs/guide/migration-KO.md) | 무엇을 바꾸는지, 무엇이 다르게 동작하는지, 알려진 제한 |
| [데이터 읽기](docs/guide/reading-KO.md) | `aq()`, `aobjects`, 스트리밍, prefetch, related manager |
| [관계 로드하기](docs/guide/relations-KO.md) | `afetch()` |
| [쓰기와 삭제](docs/guide/writing-KO.md) | `asave()`, `acreate()`, 여러 행 쓰기, 시그널, `adelete()` |
| [트랜잭션](docs/guide/transactions-KO.md) | `async_atomic`, `on_commit`, 동시성 |
| [MySQL과 MariaDB](docs/guide/mysql-KO.md) | mysqlclient, 옵션, 취소된 문장 |
| [커넥션 프록시](docs/guide/proxies-KO.md) | PgBouncer, ProxySQL |
| [쿼리 관찰하기](docs/guide/observing-KO.md) | 로깅, 메트릭, 인터셉터 |
| [테스트](docs/guide/testing-KO.md) | 쿼리 수 세기, 테스트 데이터베이스, 데이터베이스 없는 테스트 |
| [API 참조](docs/guide/reference-KO.md) | 공개 이름과 설정 전부 |

## 벤치마크

같은 Django 사이트의 초당 요청 수와 p95 지연 시간이다. 동시 클라이언트 50개, 한 머신에서 다섯 번 잰 값의 중앙값:

| PostgreSQL | WSGI, 동기 ORM | ASGI, Django 비동기 | ASGI, Django 비동기 + 자체 풀 | ASGI, Asyncopation |
|---|---|---|---|---|
| 기본 키로 한 행 조회 | 3,923 / 26 ms | 1,014 / 77 ms | 3,080 / 23 ms | 7,906 / 11 ms |
| 독립된 쿼리 세 개 (Asyncopation만 동시에 실행) | 2,583 / 32 ms | 875 / 98 ms | 2,039 / 40 ms | 3,894 / 24 ms |
| 20행과 관계 하나 | 2,469 / 42 ms | 1,006 / 79 ms | 1,787 / 41 ms | 3,297 / 24 ms |
| 트랜잭션 안의 insert | 2,434 / 47 ms | 1,006 / 76 ms | 1,994 / 39 ms | 4,270 / 22 ms |
| DB 커넥션 (최대) | 39-40 | 44-49 | 40 | 36-40 |
| 메모리, MB | 272-275 | 333-342 | 337-342 | 330-332 |

| MySQL | WSGI, 동기 ORM | ASGI, Django 비동기 | ASGI, Asyncopation |
|---|---|---|---|
| 기본 키로 한 행 조회 | 4,158 / 25 ms | 711 / 107 ms | 7,703 / 12 ms |
| 독립된 쿼리 세 개 (Asyncopation만 동시에 실행) | 2,933 / 31 ms | 683 / 115 ms | 3,653 / 41 ms |
| 20행과 관계 하나 | 2,680 / 33 ms | 778 / 97 ms | 2,998 / 44 ms |
| 트랜잭션 안의 insert | 3,116 / 27 ms | 661 / 104 ms | 3,065 / 39 ms |
| DB 커넥션 (최대) | 40 | 43-49 | 35-40 |
| 메모리, MB | 317-321 | 393-476 | 288-328 |

- PostgreSQL에서 Asyncopation의 처리량은 Django 자체 풀을 쓰는 Django 비동기 ORM의 1.8-2.6배다. ORM이 1.2-1.4배이고 나머지는 우리 ASGI
  핸들러의 몫인데, 동기 미들웨어가 없을 때만 그렇다. 이 사이트에는 미들웨어가 없다. 풀이 없는 "Django 비동기"는 요청마다 커넥션을 새로 연다.
- Django에는 MySQL과 MariaDB용 풀이 없으므로, 거기서의 차이에는 그 커넥션 비용이 들어 있다.
- 일반적으로 WSGI보다 빠르지는 않다. ASGI가 필요한 애플리케이션을 위한 것이다.
- 측정한 머신이 한가하지 않아 실행마다 차이가 크다. 범위, MariaDB 결과, 측정 방법은 [docs/benchmarks.md](docs/benchmarks.md)에 있다(영어).

## 개발

필요 도구: [uv](https://docs.astral.sh/uv/), Docker. MySQL 차등 테스트에는 `mysqlclient` 빌드
의존성(`brew install mysql-client pkg-config` 또는 `apt install libmysqlclient-dev`)과
`uv sync --group mysql-sync`도 필요하다. mysqlclient가 설치되어 있으면
`ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`도
실행한다. MySQL wrapper drift 스위트와 "`MySQLdb`가 로드되지 않음" 검사는 그 환경에서만 의미가 있다
(CI는 integration job과 Django main job에서 실행한다).

```bash
uv sync --group mysql-sync   # dev + e2e 그룹 + mysqlclient (일반 `uv sync`는 mysqlclient를 제거한다)
make db-up                  # docker compose로 PostgreSQL, MySQL, MariaDB 실행 (tmpfs)
make check                  # ruff + ty + import-linter + guards + 에이전트 설정 동기화 + 단위 테스트
make test-int               # 통합 테스트 (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer session/transaction 모드: 측정 + 스위트 일부
make proxysql-up && make test-proxysql  # MySQL과 MariaDB 앞의 ProxySQL에 대해 같은 것
make test-e2e               # 하네스 사이트를 uvicorn으로 띄워 테스트 (ASYNCOPATION_DB는 위와 같다)
make bench-micro            # 프로세스 내 마이크로 벤치마크
make bench                  # k6 부하 테스트: WSGI vs ASGI 코어 vs Asyncopation
make help                   # 나머지 전부
```

`harness/settings.py`는 `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL`, `ASYNCOPATION_LOG_LEVEL`을 읽는다. MySQL/MariaDB에서
e2e lifespan 테스트는 서버를, `kill_on_cancel` 테스트는 드라이버를, 컨테이너의 root 계정
(`ASYNCOPATION_DB_ROOT_PASSWORD`, 기본값 `asyncopation`)으로 만든 전용 사용자로 접속시킨다(`test-db` 스킬 참고).

도구: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, Hypothesis), ruff (포맷 + 린트),
ty (타입), import-linter (레이어), `tools/guards`의 프로젝트 가드, k6 (부하).

## 코딩 에이전트와 함께 작업하기

이 저장소는 Claude Code, Codex, Pi를 1급으로 지원하도록 구성되어 있다.
[docs/workflow-KO.md](docs/workflow-KO.md)부터 읽자. 에이전트는 [AGENTS.md](AGENTS.md)를 읽는다
(Claude Code는 [CLAUDE.md](CLAUDE.md) 경유).

## 문서

- [docs/design/plan-KO.md](docs/design/plan-KO.md) - 배경, 설계, 로드맵
- [docs/architecture.md](docs/architecture.md) - 레이어와 불변 조건
- [docs/adr/](docs/adr/) - 아키텍처 결정 기록
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - 커넥션 프록시 뒤에서 측정한 동작 (PgBouncer, ProxySQL, 이슈 #89)
- [docs/benchmarks.md](docs/benchmarks.md) - 부하 벤치마크: 수치와 측정 방법
- [docs/workflow-KO.md](docs/workflow-KO.md) - 에이전트 개발 워크플로
- 원본 언어는 영어이고, 번역 문서는 `-<LANG>` 접미사를 쓴다(`README-KO.md`).
  [docs/i18n.toml](docs/i18n.toml) 참고.
