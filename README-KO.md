<!-- i18n: source=README.md source-sha256=17e50d36a17a -->
<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</p>

**Django ORM을 위한 진짜 비동기 실행 계층**

[웹사이트](https://asyncopation.devgyurak.com/ko/) · [빠른 시작](#빠른-시작) · [가이드](#가이드) · [Django async ORM에서 옮겨오기](docs/guide/migration-KO.md) · [API 참조](docs/guide/reference-KO.md) · [English](README.md) · [스페인어](README-ES.md) · [포르투갈어](README-PT.md)

[![CI](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-4A515B)](pyproject.toml)
[![Django 6.1](https://img.shields.io/badge/django-6.1-4A515B)](docs/guide/migration-KO.md#알려진-제한)
[![라이선스: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-4A515B)](LICENSE)

<br>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-dark.svg">
    <img alt="asyncio.gather() 하나에 담긴 쿼리 세 개: Django의 async ORM은 스레드 하나에서 차례로, Asyncopation은 각자의 연결에서 동시에 실행한다" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-light.svg" width="760">
  </picture>
</p>

<sub><code>asyncio.gather()</code> 하나에 담긴 쿼리 세 개. 측정값이 아니라 도식이다.</sub>

<br>

</div>

SQL은 여전히 Django가 만든다. Asyncopation은 `sync_to_async`로 스레드를 쓰는 대신 네이티브 async 드라이버(PostgreSQL은
psycopg 3, MySQL과 MariaDB는 asyncmy, Oracle은 python-oracledb)로 실행한다.

```python
books = await Book.aobjects.filter(published=True).alist()  # 네이티브 async I/O
await books[0].afetch("author")  # 이 책들 모두의 저자를 쿼리 한 번으로 로드한다
```

> [!WARNING]
> **상태: 알파(alpha).** 읽기, 관계 로드, 쓰기, 삭제, 트랜잭션이 동작하며 PostgreSQL, MySQL, MariaDB, Oracle에서 Django 자체의
> 결과와 비교해 테스트한다. API는 바뀔 수 있다.
> [알려진 제한](docs/guide/migration-KO.md#알려진-제한)과 [계획](docs/design/plan-KO.md) 참고.

## 주요 특징

- **정말로 동시에 실행되는 쿼리.** 트랜잭션 밖이라면 `asyncio.gather()` 안의 쿼리는 저마다 풀에서 연결을 하나씩 받는다.
- **익숙한 ORM 그대로.** 모델, 마이그레이션, 매니저, QuerySet은 그대로이고, 결과는 PostgreSQL, MySQL, MariaDB, Oracle에서 동기 ORM과
  비교해 테스트한다.
- **숨은 쿼리 없음.** 로드하지 않은 관계는 예외를 낸다. `afetch()`는 결과의 모든 객체에 대해 관계를 쿼리 한 번으로 로드한다.
- **비동기 트랜잭션.** `async_atomic`은 세이브포인트와 `on_commit`을 지원하고, 블록을 벗어날 Django 자체의 쓰기는 예외를 낸다.
- **뷰 하나씩 옮기기.** 동기 ORM과 나란히 동작하며, `aq()`는 고칠 수 없는 모델의 것까지 어떤 QuerySet이든 감싼다.

## 빠른 시작

**1. 설치한다.** Python 3.12+, Django 6.1(6.1.4 이상), asgiref 3.13+와 ASGI 서버가 필요하다.
PostgreSQL extra는 `psycopg-pool>=3.3`이 필요하다.

```bash
pip install "django-asyncopation[postgresql]"  # MySQL과 MariaDB는 [mysql], Oracle은 [oracle]
```

**2. 앱을 추가하고 ASGI 애플리케이션을 감싼다.**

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

**3. 모델에 async 매니저를 단다.**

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

**4. 쿼리한다.**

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

> [!IMPORTANT]
> **`await book.asave()`가 아니라 `await asave(book)`을 쓴다.** 앞의 것은 Django의 메서드로, 다른 연결에서 저장하므로 `async_atomic`
> 안에서 `TransactionEscapeError`를 낸다. `book.adelete()`, `Book.objects.acreate()`, `book.tags.aadd()`도 같다
> ([트랜잭션](docs/guide/transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다)). 인스턴스 메서드를 Django의 이름 그대로 쓰려면
> 모델을 `class Book(AsyncModel, models.Model)`로 선언한다([쓰기](docs/guide/writing-KO.md#asyncmodel-django의-이름-그대로)). Django의 `TestCase`를 Asyncopation과 함께 쓸 수
> 없는 것도 같은 이유다. `RollbackTestCase`를 쓴다([테스트](docs/guide/testing-KO.md)).

## 가이드

가이드는 검색을 지원하는 **[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/ko/)** 에서도 볼 수 있다.

| 쪽 | |
|---|---|
| [설정](docs/guide/setup-KO.md) | 설치, ASGI, 커넥션 풀 |
| [Django 기본 async ORM에서 옮겨오기](docs/guide/migration-KO.md) | 무엇을 바꾸는지, 무엇이 다르게 동작하는지, 알려진 제한 |
| [데이터 읽기](docs/guide/reading-KO.md) | `aq()`, `aobjects`, 스트리밍, prefetch, related manager |
| [관계 로드하기](docs/guide/relations-KO.md) | `afetch()` |
| [쓰기와 삭제](docs/guide/writing-KO.md) | `asave()`, `acreate()`, 여러 행 쓰기, 시그널, `adelete()` |
| [트랜잭션](docs/guide/transactions-KO.md) | `async_atomic`, `on_commit`, 동시성 |
| [세션](docs/guide/sessions-KO.md) | 스레드 없는 데이터베이스 세션 |
| [인증](docs/guide/authentication-KO.md) | Asyncopation의 연결을 쓰는 사용자, 권한, 로그인 |
| [API 프레임워크](docs/guide/api-frameworks-KO.md) | django-modern-rest, django-ninja, django-bolt, adrf. 페이지네이션과 제네릭 뷰용 어댑터 포함 |
| [MySQL과 MariaDB](docs/guide/mysql-KO.md) | mysqlclient, 옵션, 취소된 문장 |
| [Oracle](docs/guide/oracle-KO.md) | Thin 모드, 옵션, 취소된 문장, 다른 점 |
| [커넥션 프록시](docs/guide/proxies-KO.md) | PgBouncer, ProxySQL |
| [쿼리 관찰하기](docs/guide/observing-KO.md) | 로깅, 메트릭, 인터셉터 |
| [테스트](docs/guide/testing-KO.md) | 롤백하는 테스트, 쿼리 수 세기, 데이터베이스 없는 테스트 |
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
- Django에는 MySQL과 MariaDB용 풀이 없으므로, 거기서의 차이에는 그 커넥션 비용이 들어 있다. MySQL 표는 커넥션을 기다리는 요청의
  p95를 줄인 변경 이전에 잰 값이다.
- 이 측정에서는 대체로 WSGI보다 처리량이 많지만(MySQL의 insert는 예외이고, MySQL에서는 p95도 더 높은 편이다), 그것이 ASGI로 옮길 이유는 아니다. 동기 미들웨어가 없는 사이트여야 하고, CPU가 4개인 머신에서 핸들러를 만들기 전에 쟀을
  때는 WSGI가 더 빨랐다. Asyncopation은 ASGI가 필요한 애플리케이션을 위한 것이다.
- Oracle에서는 CPU가 4개인 머신에서 쟀으며, Django 자체 풀을 쓰는 Django 비동기 ORM보다 처리량이 1.9-2.6배이고, WSGI와는 비슷하다.
- 데이터베이스는 같은 머신에서 메모리에만 저장하며 디스크를 기다리지 않게 돌렸으므로, 쓰기는 실제 서버보다 빠르게 나온다.
- 측정한 머신이 한가하지 않아 실행마다 차이가 크다. 범위, MariaDB와 Oracle 결과, 측정 방법은 [docs/benchmarks.md](docs/benchmarks.md)에 있다(영어).

## 개발

필요 도구: [uv](https://docs.astral.sh/uv/), Docker, `mysqlclient` 빌드 의존성
(`brew install mysql-client pkg-config` 또는 `apt install libmysqlclient-dev`).

```bash
uv sync --group mysql-sync   # dev + e2e 그룹 + mysqlclient (일반 `uv sync`는 mysqlclient를 제거한다)
make db-up                  # docker compose로 PostgreSQL, MySQL, MariaDB 실행 (tmpfs)
make check                  # ruff + ty + import-linter + guards + 에이전트 설정 동기화 + 단위 테스트
make test-int               # 통합 테스트 (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer session/transaction 모드: 측정 + 스위트 일부
make proxysql-up && make test-proxysql  # MySQL과 MariaDB 앞의 ProxySQL에 대해 같은 것
make oracle-up && make test-oracle  # Oracle Database Free(디스크 7 GB), 약 40분
make test-e2e               # 하네스 사이트와 API 프레임워크 예제를 uvicorn으로 띄워 테스트 (ASYNCOPATION_DB는 위와 같다)
make bench-micro            # 프로세스 내 마이크로 벤치마크
make bench                  # k6 부하 테스트: WSGI vs ASGI 코어 vs Asyncopation
make bench-external-wait    # 요청이 외부 서비스를 기다리는 동안의 커넥션 수 (PostgreSQL)
make website                # 가이드로 웹사이트를 빌드하고 링크를 검사한다(node 필요)
make help                   # 나머지 전부
```

<details>
<summary>설정 더 보기: mysqlclient, 환경 변수, 도구</summary>
<br>

mysqlclient는 MySQL 차등 테스트에 쓰인다. 설치되어 있으면
`ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`도
실행한다. MySQL wrapper drift 스위트와 "`MySQLdb`가 로드되지 않음" 검사는 그 환경에서만 의미가 있다
(CI는 integration job과 Django main job에서 실행한다).

`harness/settings.py`는 `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`, `ASYNCOPATION_TEST_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL`, `ASYNCOPATION_LOG_LEVEL`을 읽는다. MySQL/MariaDB에서
e2e lifespan 테스트는 서버를, `kill_on_cancel` 테스트는 드라이버를, 컨테이너의 root 계정
(`ASYNCOPATION_DB_ROOT_PASSWORD`, 기본값 `asyncopation`)으로 만든 전용 사용자로 접속시킨다(`test-db` 스킬 참고).

도구: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, pytest-xdist, Hypothesis), ruff (포맷 + 린트),
ty (타입), import-linter (레이어), `tools/guards`의 프로젝트 가드, k6 (부하).

</details>

이 저장소는 Claude Code, Codex, Pi를 1급으로 지원하도록 구성되어 있다.
[docs/workflow-KO.md](docs/workflow-KO.md)부터 읽자. 에이전트는 [AGENTS.md](AGENTS.md)를 읽는다
(Claude Code는 [CLAUDE.md](CLAUDE.md) 경유).

## 프로젝트 문서

- [docs/design/plan-KO.md](docs/design/plan-KO.md) - 배경, 설계, 로드맵
- [docs/architecture.md](docs/architecture.md) - 레이어와 불변 조건
- [docs/adr/](docs/adr/) - 아키텍처 결정 기록
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - 커넥션 프록시 뒤에서 측정한 동작 (PgBouncer, ProxySQL, 이슈 #89)
- [docs/benchmarks.md](docs/benchmarks.md) - 부하 벤치마크: 수치와 측정 방법
- [docs/free-threading.md](docs/free-threading.md) - GIL 없는 Python에서 스레드와 프로세스를 비교한 측정
- [docs/workflow-KO.md](docs/workflow-KO.md) - 에이전트 개발 워크플로
- [branding/](branding/README.md) - 로고 파일, 색상, 사용법 (영어)
- 원본 언어는 영어이고, 번역 문서는 `-<LANG>` 접미사를 쓴다(`README-KO.md`).
  [docs/i18n.toml](docs/i18n.toml) 참고.

## 이름

*syncopation*은 당김음, 엇박의 리듬이다. 앞에 *async*를 붙인 이 이름은 Django라는 이름의 유래인 기타리스트 Django Reinhardt에 대한 오마주이기도 하다.

## 라이선스

[BSD-3-Clause](LICENSE). 다른 프로젝트에서 가져와 고친 코드는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있다.
