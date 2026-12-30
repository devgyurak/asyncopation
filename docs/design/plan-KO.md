<!-- i18n: source=docs/design/plan.md source-sha256=c3363e581a3f -->
# Asyncopation — 진짜 비동기 Django ORM 설계 및 로드맵

> 상태: 구상 / 설계 초안
> 작성일: 2026-11-24
> 형태: Django 코어 기여가 아닌 **서드파티 패키지**
>
> 원문(영어): [plan.md](plan.md)

| 항목 | 값 |
|---|---|
| 프로젝트 | **Asyncopation** |
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| 이름 유래 | syncopation(당김음, 엇박) + async. 정박(sync)에서 벗어난 박자라는 뜻이고, Django의 이름이 온 재즈 기타리스트 장고 라인하르트와도 이어진다 |

---

## 1. 배경: 왜 Django의 async ORM은 "진짜" 비동기가 아닌가

### 1.1 구현이 `sync_to_async` 래퍼

`QuerySet`의 async 메서드는 대부분 동기 메서드를 감싼 형태다.

```python
# django/db/models/query.py
async def aget(self, *args, **kwargs):
    return await sync_to_async(self.get)(*args, **kwargs)


async def acreate(self, **kwargs):
    return await sync_to_async(self.create)(**kwargs)
```

- 동기 `get()`을 asgiref의 `sync_to_async`로 스레드에 위임하고, 이벤트 루프는 결과만 await한다.
- 이벤트 루프가 소켓 I/O를 직접 다루는 구조가 아니다. "블로킹 작업을 스레드로 보내 루프를 막지 않는" 수준이다.
- `aiterator()`도 청크를 읽을 때마다 `sync_to_async`로 감싼 메서드를 호출한다.

### 1.2 `thread_sensitive=True` → 사실상 직렬 실행

- `sync_to_async`의 기본값은 `thread_sensitive=True`다.
- Django `ASGIHandler`는 요청마다 `ThreadSensitiveContext`를 씌운다. 그래서 **한 요청 안의 sync 호출은 전부 같은 스레드 하나에서 순서대로** 실행된다.

```python
# 기대: 쿼리 3개가 동시에 나감
# 실제: 같은 스레드에서 하나씩 순서대로 실행됨
a, b, c = await asyncio.gather(
    User.objects.aget(pk=1),
    Order.objects.acount(),
    Item.objects.afirst(),
)
```

### 1.3 근본 원인: DB 레이어 전체가 동기 전제

| 영역 | 동기 전제인 이유 |
|---|---|
| 커넥션 | `django.db.connections`가 스레드(컨텍스트) 로컬이다. 생성, 재사용, `CONN_MAX_AGE`, 트랜잭션 상태가 모두 스레드 기준으로 관리된다 |
| 안전 가드 | 백엔드 메서드에 `@async_unsafe`가 붙어 있어서, 이벤트 루프 스레드에서 직접 호출하면 `SynchronousOnlyOperation`이 발생한다 |
| 트랜잭션 | `transaction.atomic`은 sync 컨텍스트 매니저이고 async 버전이 없다 |
| 실행 경로 | SQLCompiler → backend → cursor, 시그널, lazy 로딩이 전부 sync 체인이다 |
| 드라이버 | psycopg3를 지원하지만 sync `Connection`만 쓴다. `AsyncConnection`은 통합되어 있지 않다 |

### 1.4 실무 영향

- 장점: 이벤트 루프가 막히지 않는다.
- 단점: 쿼리마다 스레드 홉 비용이 들고, 요청 안에서 쿼리를 병렬로 실행할 수 없다. 스레드 수만큼 커넥션이 생긴다.
- 결과적으로 DB 위주 엔드포인트에서는 ASGI + async ORM이 WSGI + sync보다 느린 경우가 흔하다.

### 1.5 코어 진행 상황

- **#35629 Implement async cursors**: 1단계로 저수준 API(`new_connection()` + `acursor()`)를 여는 방향이다. ORM 전체가 async로 바뀌는 건 그 이후다.
- **Django 6.1 (2026-08) fetch modes**: `FETCH_ONE` / `FETCH_PEERS` / `FETCH_RAISE` 모드가 도입됐다.
- **#37218**: lazy relation 접근이 sync 전용이라는 점을 문서화한 티켓이다. async에서 `FETCH_PEERS`를 쓰면 `SynchronousOnlyOperation`이 발생한다. 논의 중에 `AFETCH_PEERS` / `afetch_{one,many}()`가 필요하다는 의견이 나왔다. → **Asyncopation이 채울 수 있는 빈자리다.**

---

## 2. 기존 서드파티 현황

### 2.1 진짜 async I/O를 하는 쪽

| 프로젝트 | 내용 | 한계 |
|---|---|---|
| **django-async-backend** (Arfey) | psycopg3 async 커서, `async_atomic`(중첩 savepoint, async `on_commit`), a-메서드 대부분, `async for` | PostgreSQL 전용, ASGI 전용. `prefetch_related`, `aiterator`, `arefresh_from_db`, related manager 미지원 |
| **django-turbo-orm** | django-async-backend 위에서 Django `Query`/SQLCompiler로 SQL을 만들고, `AsyncConnectionPool`에서 직접 실행 | Alpha(0.2.0, 2026-01). PostgreSQL 전용. 성능 주장(2~4배)의 측정 방법이 공개되지 않음 |

### 2.2 이름만 async인 래퍼 계열 (코어와 같은 한계)

- **django-async-orm** (rednaks): 모델에 `async_*` 메서드를 패치하는 방식이고 내부는 스레드 위임이다. 2023년 이후 사실상 중단됐다.
- **asgimod**: 작성자 스스로 sync ORM 래퍼라고 명시했다.

### 2.3 Django ORM 밖의 대안

- **Tortoise ORM**: Django 스타일 API를 가진 네이티브 async ORM이다. Django 모델, admin, 마이그레이션과는 연동되지 않는다.

### 2.4 Asyncopation의 차별점

1. **MySQL 지원** (asyncmy). 기존 진짜 async 구현은 전부 PostgreSQL 전용이다.
2. **async fetch modes**: Django 6.1 fetch modes의 async 버전 (lazy + 자동 배치 로딩)
3. **async `prefetch_related`**: 기존 프로젝트들이 공통으로 비워둔 영역이다.

---

## 3. 확정된 방향

| # | 결정 사항 |
|---|---|
| 1 | 드라이버: **psycopg3 (PostgreSQL) + asyncmy (MySQL)** |
| 2 | API: 기존 `objects`는 그대로 두고 **`aobjects`** 접근자(`Manager`가 아닌 디스크립터 - ADR-0006)를 추가한다. 그 값은 기본 매니저 위의 매니저 수준 객체다. 매니저 메서드는 프록시되고, async 매니저 메서드는 `AsyncObjects` 서브클래스에 작성한다 (ADR-0009) |
| 3 | 목표 범위: Django ORM의 핵심 특징인 **lazy loading + eager loading**까지 지원한다 |
| 4 | 최종 목표: **SQL 생성 경로까지 비동기 친화적으로** 만든다 (정의는 §4.4 참고) |

전제 조건: **Django 6.1+**, **Python 3.12+**, **ASGI 전용**

---

## 4. 핵심 설계

### 4.1 기본 원칙: SQL 생성은 Django에, 실행은 async로

```python
compiler = qs.query.get_compiler(using=qs.db)
sql, params = compiler.as_sql()  # 순수 SQL 생성, DB I/O 없음
cur = await aconn.execute(sql, params)  # 비동기 드라이버로 실행
rows = await cur.fetchall()
# 이후 ModelIterable.__iter__ 로직(converters 적용 → Model.from_db)을 옮겨온다
```

- QuerySet 빌드(`filter`, `order_by`, `select_related` …)는 lazy하고 I/O가 없으므로 그대로 재사용한다.
- async 레이어는 **평가 시점**에만 개입한다.

### 4.2 커넥션 소유 모델 (프로젝트의 핵심 설계)

- thread-local 대신 **`contextvars`**로 요청/task 단위 커넥션을 관리한다.
- 풀은 `psycopg_pool.AsyncConnectionPool`과 asyncmy pool을 쓴다.
- **`asyncio.gather` 문제**: 자식 task는 contextvar를 복사해 가므로 부모 커넥션을 공유하게 된다. psycopg 커넥션 하나로는 쿼리를 동시에 실행할 수 없다.

| 전략 | 설명 |
|---|---|
| (a) lock | 커넥션 하나를 lock으로 직렬화한다. 안전하지만 병렬성이 없다 |
| (b) 쿼리 단위 대여 | 트랜잭션 밖에서는 쿼리마다 풀에서 빌리고 반납한다 |
| (c) 트랜잭션 고정 | 트랜잭션 안에서만 커넥션을 고정한다 |

→ **(b) + (c) 조합**을 기본으로 한다. 실제 병렬성을 얻을 수 있는 방식이다. ADR-0001로 채택됐다. 트랜잭션 안에서 다른 task가 고정된 커넥션을 쓰면 직렬화하지 않고 `ConcurrentQueryError`를 발생시킨다.

### 4.3 드라이버 추상화

인터페이스는 처음부터 두 구현체를 전제로 잡고, 구현은 PostgreSQL을 먼저 한다.

```
AsyncDriver (protocol)                       AsyncDbConnection (protocol)
├── capabilities: Capabilities (frozen)      ├── fetch_all / execute / execute_many
├── open / close                             ├── stream(...) -> async context manager
└── connection() -> borrow                   └── begin / commit / rollback / savepoints
```

드라이버는 Django의 sync 백엔드 커넥션과 똑같이 동작하고(값, rowcount 의미, 세션 설정) 예외를
`django.db` 예외로 변환한다. SQL 모양은 Django의 `features`가 결정한다(ADR-0003).

**드라이버별 함정**

| 항목 | PostgreSQL (psycopg3) | MySQL (asyncmy) |
|---|---|---|
| 바인딩 | `AsyncConnection` 기본 커서는 서버 사이드 바인딩이다. Django 호환성을 위해 **`AsyncClientCursor`**를 사용한다(기본값. `OPTIONS["server_side_binding"] = True`이면 Django sync 백엔드처럼 `AsyncCursor`) | `%s` 플레이스홀더라 호환된다 |
| `RETURNING` | 지원 | MySQL은 미지원이라 `lastrowid`로 처리한다. MariaDB는 지원하므로 분기가 필요하다. `bulk_create`의 pk 반환도 분기한다 |
| 서버 정보 | `pg_version`이 커넥션을 요구한다 | `mysql_server_data` 등이 실제 쿼리를 날린다 |
| 타입 변환 | Django 기준과 거의 같다 | Django는 mysqlclient 기준이다. asyncmy(PyMySQL 계열)와 datetime/Decimal/JSON 반환 타입이 다를 수 있다 → 차등 테스트로 검증한다 |

### 4.4 "SQL 생성 비동기화"의 재정의

**`as_sql()`을 `async def`로 바꾸지 않는다.**

- SQL 생성은 CPU 작업이라 await할 I/O가 없다. async로 바꾸면 코루틴 오버헤드만 생긴다.
- Expression/Lookup/Func 트리가 재귀적으로 `as_sql`을 호출한다. 서드파티 패키지와 사용자 코드의 커스텀 lookup이 전부 sync `as_sql`이므로 생태계 호환성이 깨진다.

**대신 아래 두 가지를 목표로 한다.**

1. **SQL 생성 경로에서 sync I/O 0개 보장**
   - 절대 연결하지 않는 **컴파일 전용 `DatabaseWrapper`**를 만든다.
   - 앱 시작 시 서버 버전/정보를 async로 조회해 features/ops 캐시에 미리 주입한다.
   - 결과적으로 SQL 생성이 sync 커넥션 객체에서 완전히 분리된다.
   - 일부 Django 컴파일러(aggregate, update)는 `connections[using]`을 다시 조회한다. 이들이 컴파일 전용
     wrapper에 닿는 방법은 ADR-0008에서 정한다(Accepted: compile 호출마다 동기적이고 범위가 한정된 `connections[alias]` 교체).
2. **I/O와 로직이 섞인 오케스트레이션을 async로 재작성**
   - `Collector.collect` (cascade 삭제 대상 수집 중 쿼리 실행)
   - `get_or_create`, `update_or_create`
   - `prefetch_related_objects`
   - `async def` 복사본이 아니라 하나의 async 실행기가 구동하는 sans-I/O 제너레이터 코어로 작성한다(ADR-0007).
   - 두 번째 코어가 `compile_scope` 밖에서 변환을 필요로 하면, `engine/runner.py`가 더 이상 `_django.aggregation`을 import하지 않도록 `Convert`가 자체 callable을 담도록 일반화한다(ADR-0007, Decision 1).

### 4.5 Lazy loading

파이썬 속성 접근은 await할 수 없으므로 **명시적 async 접근자 + 기본으로 예외를 내는 fetch mode** 방식을 쓴다 ([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)).

```python
books = await Book.aobjects.filter(...).alist()  # aobjects는 기본 FETCH_RAISE_PEERS
books[0].author  # 로드 안 됐으면 FieldFetchBlocked (빠르게 실패)
await books[0].afetch("author")  # AFETCH_PEERS: peers 전체를 쿼리 1번으로 채움
books[1].author  # 이미 채워져 있으니 sync 접근 OK
await afetch(books[0], "title", mode=AFETCH_ONE)  # 자유 함수; deferred 필드도 지원
```

- 기본 mode는 `FETCH_RAISE_PEERS`다. Django의 `FETCH_RAISE`처럼 예외를 내지만 peers를 추적하므로
  (`track_peers = True`), Django 자신의 `ModelIterable` / `RelatedPopulator` / fetcher 전파가
  `afetch()`가 묶어서 읽을 peers 리스트를 만든다.
- `afetch(instance, name, /, *, mode=AFETCH_PEERS)`와 `AsyncFetch` 디스크립터
  (`afetch = AsyncFetch()`, `AsyncFetch.attach(Model)`)는 정방향 FK / one-to-one, 역방향
  one-to-one, GenericForeignKey, deferred 필드를 다룬다. 한 번 호출에 이름 하나, 한 단계만 읽는다.

- `await book.author`처럼 디스크립터가 awaitable을 반환하는 방식은 **채택하지 않는다**.
  - 로드 여부에 따라 반환 타입이 달라진다.
  - `select_related`로 이미 로드된 경우에도 `book.author.name`이 깨진다.
  - 참고: SQLAlchemy도 같은 이유로 `awaitable_attrs`와 `lazy="raise"`를 분리했다.
- `afetch`는 Django 6.1 fetch modes의 의미를 따른다 (`AFETCH_ONE` / `AFETCH_PEERS`). `FETCH_ONE` / `FETCH_PEERS`에서 속성 접근이 돌려주거나 내는 것을 그대로 돌려주거나 내며, 읽어 온 객체는 `FETCH_RAISE_PEERS`다.
- fetcher의 `fetch_one` / `fetch_many`는 중간에 sync I/O를 하므로 sans-I/O 코어로 포팅한다(ADR-0007). peers 경로에는 **단일 레벨 prefetch 코어**가 필요하며, Phase 3(#15)에서 만들고 Phase 4(#17)에서 `prefetch_related_objects` 전체로 확장한다. `Evaluate` 요청과 GFK fetch의 id 기준 ContentType 읽기도 이때 함께 들어온다. 자연 키 기준 ContentType 캐시 채우기는 #18에서 들어왔고(`aprime_content_types()`, ADR-0012), #15는 그 `_django.contenttypes` 절반을 확장한다.
- 버전 고정: `django>=6.1.4,<6.2` 핀, ledger, drift 스위트(포팅한 Django 함수마다 AST 고정 포함, `django-main` canary에서도 실행)로 충분하며 버전별 테스트 매트릭스는 두지 않는다(ADR-0010 Decision 9).

### 4.6 Eager loading

| 기능 | 난이도 | 방식 |
|---|---|---|
| `select_related` | 쉬움 | 컴파일러가 JOIN을 생성하고 `RelatedPopulator`(순수 파이썬)를 재사용한다. 실행 부분만 교체한다 |
| `prefetch_related` | 어려움 | `prefetch_one_level`을 async로 포팅한다. 디스크립터의 `get_prefetch_querysets`(숨은 I/O 점검 필요: GenericForeignKey 쪽은 캐시 미스 시 ContentType을 조회한다)로 쿼리셋을 만들고 → async로 평가하고 → 할당 로직을 재사용한다. `Prefetch` 객체, `to_attr`, 중첩 lookup, GenericForeignKey를 지원해야 한다 |
| related manager | 보통 | `author.book_set.filter(...)`는 lazy QuerySet이므로 **`aq()` 어댑터**로 평가 시점에만 개입한다 |

```python
from asyncopation import aq

books = await aq(author.book_set.filter(published=True)).alist()
```

관계 매니저의 어댑터는 계속 `aq()`다. 매니저 수준 `aobjects`는 기본 매니저만 다룬다 (ADR-0009). generic relation의 디스크립터는 `aq()`가 실행되기 전에 ContentType을 동기로 조회하므로, 코루틴은 먼저 `await asyncopation.aprime_content_types(...)`로 Django의 ContentType 캐시를 채운다 (ADR-0012, #18). #17의 GenericForeignKey prefetch도 같은 캐시를 만나며 `_django.contenttypes`를 재사용한다.

---

## 5. 테스트 & 벤치마크 전략

### 5.1 차등 테스트 (정합성 검증의 핵심)

- 같은 QuerySet을 **sync ORM과 async ORM으로 각각 실행**하고 결과가 같은지 비교한다.
- Hypothesis로 쿼리셋 조합(filter/annotate/order_by/select_related/slicing …)을 생성한다.
- PostgreSQL과 MySQL 양쪽에서 실행한다. 드라이버 타입 변환 차이를 잡는 용도이기도 하다.

### 5.2 벤치마크

같은 엔드포인트를 다음 구성으로 비교한다.

1. WSGI + sync ORM
2. ASGI + Django 코어 async ORM (`sync_to_async`): 요청마다 새 연결, PostgreSQL에서는 Django의 풀을 쓰는 구성도 함께
3. ASGI + Asyncopation

- 도구: k6 또는 locust
- 지표: p50/p95/p99 레이턴시, 처리량, **DB 커넥션 수**, 메모리
- 시나리오: 단건 조회, `gather` 병렬 조회, N+1 (`afetch` peers vs `prefetch_related`), 쓰기 + 트랜잭션

---

## 6. 로드맵

| Phase | 내용 | 난이도 | 산출물 |
|---|---|---|---|
| 0 | **테스트 하네스**: 차등 테스트 러너, 쿼리셋 생성 전략, async 쿼리 캡처, CI 매트릭스 | 중 | 하네스, CI |
| 1 | 드라이버 추상화 + 컴파일 전용 커넥션 + `aq()` / `aobjects` 읽기 API (`alist`/`aget`/`afirst`/`acount`/`aexists`; `async for`는 `aq()`에서) — PG → MySQL. 하네스를 실제 구현에 붙여서 다듬는 단계 | 중 | 첫 동작 버전 |
| 2 | `select_related`, `values` / `values_list` | 중하 | |
| 3 | **`afetch` + 기본으로 예외를 내는 fetch mode(`FETCH_RAISE_PEERS`) + async peers 로딩** (대표 기능) | 중상 | async fetch modes |
| 4 | `prefetch_related` async 포팅, `aq()` 어댑터 | 상 | |
| 5 | 쓰기 연산 (`acreate`/`asave`/`aupdate`/`adelete`), async `Collector`, `async_atomic`, `Signal.asend` 연동 | 상 | |
| 6 | 벤치마크, 문서, 첫 공개 릴리스 | 중 | README 비교표 |

진행 관리: 각 Phase는 GitHub 마일스톤, 각 로드맵 항목은 이슈로 관리한다 -
[마일스톤](https://github.com/devgyurak/asyncopation/milestones).

> Phase 0~1은 사실상 **테스트 하네스를 잡는 데 대부분의 시간**을 쓴다. 이후 Phase 2~5는 모두 "하네스에 케이스를 추가하고 통과시키는" 반복이 되므로, 여기에 들인 시간이 이후 속도를 결정한다.

### Phase 0 체크리스트 (테스트 하네스)

- [x] 테스트용 모델 세트 (FK, O2O, M2M, reverse FK, GenericForeignKey, composite pk, 자기 참조 FK, 다중 테이블 상속, 다양한 필드 타입) - `harness/catalog`
- [x] 차등 테스트 러너: 같은 QuerySet을 sync / async로 실행하고 결과(인스턴스 필드, 순서, 타입)를 비교 - `tests/support/differential.py`
- [x] Hypothesis 쿼리셋 생성 전략 (filter / exclude / order_by / select_related / slicing / annotate / 역방향 FK editions / only()와 defer() 조합 / Book, FieldZoo, 표현식에 대한 values()와 values_list() 투영) - `tests/support/strategies.py`
- [x] async 쪽 쿼리 캡처 유틸 (`assertNumQueries`의 async 버전, 실행 SQL 기록) - Phase 1의 드라이버 계측 훅 위에 구축 (#9, PR #79; 훅은 #4, PR #74 / #76): `asyncopation.testing.capture_queries()` / `assert_num_queries(n)`, 그리고 모든 차등 테스트가 쿼리 수를 비교한다(실행기 아래에서 도는 드라이버 수준 비교와, 쿼리를 실행하지 않는 compile-only 차등 테스트는 예외). PostgreSQL, MySQL, MariaDB에서 검증했으며, ADR-0005 savepoint 동등성 검사는 `async_atomic`으로 실행한다
- [x] CI 매트릭스: PostgreSQL / MySQL / MariaDB × 지원 Django 버전 (+ Django main 카나리아)
- [x] E2E 하네스(uvicorn + 하네스 사이트)와 벤치마크 하네스(micro + k6)

### Phase 1 체크리스트 (첫 스파이크)

- [x] `as_sql()` + async 드라이버로 `alist` 동작 확인: PostgreSQL의 `aq(qs).alist()` (#6, PR #65; MySQL/MariaDB는 MySQL wrapper(#6, PR #68)와 asyncmy 드라이버(#7a, PR #70)로)
- [x] `ModelIterable` 로직 이식 (converters → `Model.from_db`)과 values / values_list / flat / named 이터러블 (`engine.materialize`, #6, PR #65)
- [x] `as_sql()` 도중 sync 커넥션이 열리는 경로 탐지 (`SynchronousOnlyOperation` 발생 지점 기록) - 스파이크 결과는 ADR-0008에 있음 (#29, ADR-0008 Accepted)
- [x] 컴파일 전용 `DatabaseWrapper`(PostgreSQL) + 동기 `compile_scope` 교체 (#3, ADR-0008); MySQL/MariaDB 합성 wrapper(`compile.mysql`, #6, PR #68; asyncmy 드라이버·프로브·엔진 등록 #7a, ADR-0001 D8, ADR-0003)
- [x] 서버 정보 async 프리로드 → 컴파일 전용 커넥션에 주입 (PostgreSQL; #5, ADR-0004; MySQL/MariaDB: asyncmy 드라이버의 `open()`이 Django의 `mysql_server_data` `SELECT`를 한 번 실행하고 순수 프로브가 그 결과를 읽는다, #7a)
- [x] asyncmy 드라이버(`drivers/mysql`): 획득 타임아웃과 대기 카운터가 있는 풀 래퍼, 디코더 shim, `FOUND_ROWS`, unbuffered 스트림, 트랜잭션과 savepoint, 드라이버가 직접 맡는 `execute_many`, Django의 에러 매핑 (#7a, ADR-0001 D8, ADR-0003); 읽기 차등(`aq`, 매니저 수준 `aobjects`, field-zoo 타입을 포함한 하네스 셀프체크)과 e2e `/aopt`는 #7a에서 MySQL/MariaDB로 돈다
- [x] 실행기와 연결 소유권: `BorrowedExecutor` / `PinnedExecutor`, `ConcurrentQueryError`, 깨진 트랜잭션 상태, 열린 pin과 스트림을 기다리는 `close()` (#5, ADR-0001; `async_atomic` → #19, 풀 크기 → #8(완료: `max_size=10` 유지, `docs/benchmarks.md`), 훅 → #4)
- [x] 드라이버 쿼리 계측 훅 (#4, ADR-0005): 옵저버 - `QueryEvent`, 태스크 트리 범위의 `asyncopation.observe()`, `add_observer()` / `remove_observer()`, 실행기의 `_run`에서 호출, 구독자 0개일 때의 마이크로 벤치(`hooks.*`) - PR #74; 인터셉터(`asyncopation.intercept()`, `add_interceptor()` / `remove_interceptor()`)와 크기 제한 큐 옵저버 `QueueObserver` - PR #76
- [x] `django.contrib.postgres`가 설치된 경우 PostgreSQL 드라이버의 hstore/citext 타입 등록 (#43, ADR-0003 Decision 2); `harness.pgcatalog`
- [x] drift 스위트에서 asgiref 버전과 `compile_scope`가 의존하는 `Local(thread_critical=True)` 동작을 고정 (ledger `[[dependency]]` 행, `asgiref>=3.13`; #49, ADR-0008)
- [x] 첫 차등 테스트 1개 통과 (`tests/integration/test_harness_selfcheck.py::test_asyncopation_list_matches_sync`): PostgreSQL. `aget` / `afirst` / `acount` / `aexists` / `async for`, `aobjects` 디스크립터, `get_aggregation` / `has_results` 코어가 있는 sans-I/O 러너 포함 (#6, PR #67; MySQL/MariaDB는 MySQL wrapper(#6, PR #68)와 asyncmy 드라이버(#7a, PR #70)로)
- [x] 매니저 수준 `aobjects` (ADR-0009): 매니저 전용 메서드를 프록시하고 다시 래핑, async 매니저 메서드는 `AsyncObjects` 서브클래스에, 매니저가 정의한 코루틴은 거부 (#72)
- [x] asyncmy로 같은 흐름 재현 (#7a); 인수 조건(#7): 서버 정보 프로브는 드라이버의 `MySQLServerData`(Django의 `mysql_server_data`가 실행하는 정확한 `SELECT`의 행을 `_django.mysql.mysql_server_data_from_row`로 매핑한 값)에서 `MySQLServerInfo`를 키워드로 만든다 (ADR-0008 결정 5, 2026-11-26 개정; 소스 drift 테스트가 행 인덱스와 필드 순서를 고정한다)
- [x] MySQL/MariaDB 테스트와 하네스 동등성 (#7b, PR #96): executor, 옵저버, 인터셉터 통합 테스트가 모든 백엔드에서 돈다(`tests/integration/connection/test_executor_live.py`, `test_hooks_live.py`, `test_hooks_intercept_live.py`, 공통 헬퍼 `tests/support/live_backend.py`; ADR-0001, ADR-0004 Validation 개정); PostgreSQL 전용 드라이버·라이프사이클 테스트를 모두 MySQL/MariaDB 짝 있음, PostgreSQL 전용, 빠짐으로 분류하고 빠진 것을 포팅했다(분류표는 PR에 있다)(`tests/integration/mysql/`, `test_lifecycle_mysql.py`); 하네스 사이트는 모든 백엔드에서 `LifespanApp`으로 감싸고, e2e lifespan 테스트(MySQL/MariaDB 세션은 서버 전용 DB 사용자로 센다)와 CI e2e job이 PostgreSQL, MySQL, MariaDB에서 돈다; k6 `asyncopation` 구성은 MySQL/MariaDB에서 더 이상 unavailable로 보고되지 않는다(`--lifespan on`으로 서비스)
- [ ] MySQL/MariaDB 후속 작업 (#7b): 조용한 머신에서의 `mysqldriver.*` 성능 재측정(#8; 측정했지만 머신이 한가하지 않았다: `docs/benchmarks.md`); 취소된 문장의 한계(메인테이너 결정 2026-11-30): asyncmy 드라이버는 취소된 문장을 서버에서 멈추지 않으며(`KILL` 없음), 7a에서는 이를 문서화된 한계로 받아들인다(ADR-0003 Decision 7); opt-in `kill_on_cancel`(PR #109)은 서버의 신원을 비교한 뒤 드라이버의 백그라운드 태스크가 자기 연결로 `KILL CONNECTION`을 보내 문장을 멈추고(프록시 뒤는 #89), 취소가 서버에 남기는 세션 수는 ADR-0003에 적었다; `aiterator`가 stream을 공개하기 전(#15)의 stream 항목은 #7b PR 2a(PR #99, 2026-12-01, 2026-12-05, 2026-12-06 메인테이너 결정)에서 정하고 구현했다: unbuffered stream이 열린 채 가장 바깥 ROLLBACK을 하면 drain하지 않고 연결을 폐기한다(PostgreSQL처럼 ROLLBACK 이벤트 하나), 트랜잭션 안의 drain은 task가 취소되는 중이 아니면 총량 제한이 없다(취소 중이면 5초), 가장 바깥 ROLLBACK은 다른 task의 stream close를 기다리지 않고 COMMIT이나 savepoint는 guard를 두고 기다린다(취소 중이면 최대 5초), 모든 백엔드에서 깨진 pinned 트랜잭션을 busy보다 먼저 알리고, 본문 오류 뒤에는 문장 시간 제한이나 `KILL QUERY`로 끝난 drain만 연결을 유지한다(그 밖의 오류는 cursor 종류와 관계없이 `begin()` 트랜잭션을 잃는다)(ADR-0001 Decision 7, 10b, ADR-0003 Decision 2, 5, 7, ADR-0005 Decision 1, 7, ADR-0011 Decision 3, 4, 7, 8, 11, 12 개정); 드라이버 오류 변환이 만들던 순환 참조(메인테이너 결정 2026-12-08)는 #7b PR 2b(PR #101)에서 고쳤고, 모든 백엔드와 Python 3.12, 3.14에서 cyclic GC를 끈 live 테스트를 둔다(ADR-0003 Decision 4 개정)
- [x] 커넥션 프록시와 풀러 검증, 지원 모드 결정 (#89): PgBouncer session / transaction 모드 측정 - compose 서비스(`proxy` 프로필, 버전을 고정한 `docker/pgbouncer/`), `ASYNCOPATION_DB_PROXY`, `make proxy-up` / `make test-proxy`, `tests/integration/proxy/`의 측정과 그 기록 [`docs/proxy-measurements.md`](../proxy-measurements.md), 프로세스마다 무작위 토큰을 붙인 스트림 커서 이름 (PR 1); MySQL과 MariaDB 앞의 ProxySQL을 같은 방식으로 측정, `async_atomic` 케이스 포함(이제 PgBouncer 뒤에서도 돈다): `make proxysql-up` / `make test-proxysql`, 드라이버 변경 불필요 (PR 2); 지원 모드와 설정([ADR-0015](../adr/0015-connection-proxies.md)), README 표, CI 잡 `proxy` (PR 2); RDS Proxy는 테스트하지 않았고 무엇을 확인할지 수동 체크리스트로 적었다

### Phase 2 체크리스트 (select_related와 values)

- [x] `values()` / `values_list()` / `flat` / `named` 행이 PostgreSQL, MySQL, MariaDB에서 sync ORM과 일치 (MySQL/MariaDB는 #7, PR #70부터; 이터러블은 #6, PR #65에서 이식): 모든 FieldZoo 열(PostgreSQL에서는 PgFieldZoo의 hstore / citext 포함), JSON 키 변환, 표현식(산술, `Cast`, `TruncDate` / `TruncMonth`, 그룹별 집계), nullable 조인 경로, 다시 체이닝한 투영, 빈 결과, 인자 `TypeError`, Django 6.1의 필드 없는 `values_list(flat=True)` deprecation에 대한 차등 테스트; 스냅샷은 이제 같다고 비교되지만 다르게 읽히는 값(Decimal 지수, float 부호, tzinfo, dict 키 순서)을 구별한다; Hypothesis `zoo_projection_specs()` / `expression_projection_specs()` (#13) - `tests/integration/test_values_differential.py`, `test_values_before_io.py`
- [x] `select_related` 인스턴스가 PostgreSQL, MySQL, MariaDB에서 sync ORM과 일치 (MySQL/MariaDB는 #7, PR #70부터; `RelatedPopulator`는 #6, PR #65부터 재사용): 다른 루트 모델, 역방향 일대일, NULL FK, 두 갈래, composite pk `BookEdition`에서 세 단계, `Comment.content_type`, `FilteredRelation`, annotate / distinct / union 조합, `select_related(None)`, 알 수 없는 이름·다대다·역방향 FK 이름의 `FieldError`, Django 6.1의 인자 없는 `select_related()` deprecation에 대한 차등 테스트; 새 하네스 모델 `Category`(자기 참조 FK, 첫째 또는 둘째 단계에서 NULL)와 `Place` -> `Restaurant`(다중 테이블 상속: 자식, 부모에서 자식, 자식에서 부모의 FK); 다중 테이블 자식의 `aobjects`, union / `values()` 뒤 select_related의 `NotSupportedError` / `TypeError`; Hypothesis `rooted_select_related_specs()` (#12) - `tests/integration/test_select_related_differential.py`, `test_select_related_before_io.py`
- [x] `aq()` / `aobjects`를 거쳐 발생한 Django deprecation 경고의 위치 결정: 경고는 Asyncopation 프레임을 가리키며(인자 없는 `select_related()`와 `%` 별칭은 프록시, JSONField `exact=None`은 컴파일 단계, `fetch_mode`를 받지 않는 `from_db()` 오버라이드는 `from_db()` 바인딩), 이를 수용하고 문서화했다(ADR-0006 Decision 2 개정, README); 경로별로 파일을 고정한다; Django 위치 계산 헬퍼 패치는 #84로 미룬다; `fetch_mode`를 받지 않는 `from_db()` 오버라이드의 인스턴스가 이제 예외를 내는 fetch mode를 유지한다 (#81) - `tests/unit/query/test_warning_location.py`, `tests/integration/test_warning_location.py`, `tests/integration/test_legacy_from_db_fetch_mode.py`

### Phase 3 체크리스트 (async fetch modes)

- [x] Django 6.1 fetch-mode 내부 조사(fetcher 네 가지, 단일 레벨 prefetch 경로, 스파이크 두 개)와 `afetch()` 형태, 기본 `FETCH_RAISE_PEERS`, reuse/port 분할, 버전 고정 영향 결정 (#14, [ADR-0010](../adr/0010-async-fetch-modes-afetch.md))
- [x] `afetch()` / `AsyncFetch`와 `AFETCH_ONE` / `AFETCH_PEERS`, 기본 `FETCH_RAISE_PEERS`, 정방향 FK / O2O, 역방향 O2O, GenericForeignKey, deferred 필드, 단일 레벨 prefetch 코어와 `Evaluate` (#15); `aiterator`가 의존하는 MySQL/MariaDB stream 항목은 #7b PR 2a에서 정했다(가장 바깥 ROLLBACK에서 폐기, 트랜잭션이 이어지면 무제한 drain; `aiterator`는 순회하는 task에서 stream을 닫아야 한다. 예: `contextlib.aclosing`)
- [x] N+1 벤치마크: `afetch` peers 대 `prefetch_related` (#16): 둘 다 쿼리 두 번, 하나씩 로드하면 책마다 한 번

### Phase 4 체크리스트 (async prefetch_related)

- [x] `prefetch_related` async 포팅 (`Prefetch` 객체, `to_attr`, 중첩 lookup, 모든 관계, `_django.contenttypes`의 ContentType 캐시 절반을 쓰는 GenericForeignKey), 모든 평가에서 실행 (#17)
- [x] related manager의 `aq()`가 PostgreSQL, MySQL, MariaDB에서 sync manager와 일치: 역방향 FK, 양방향 다대다, composite pk 역방향 FK, 빈 manager와 generic relation, 모든 평가 메서드와 필터 체이닝, 저장 안 된 인스턴스, prefetch된 다대다·generic 캐시는 SQL 없이 읽음; `aprime_content_types()`가 우리 실행기로 Django의 ContentType 캐시를 채우고, 캐시가 비었을 때의 한계를 테스트로 고정 (#18, [ADR-0012](../adr/0012-content-type-cache-priming.md))
- [x] 이미 로드된 객체에 쓰는 `aprefetch_related_objects()` (#131)
- [x] `raw()`: `alist()`, `async for`, `prefetch_related()`, `using()`을 가진 `AsyncRawQuerySet` (#130, [ADR-0022](../adr/0022-raw-queries.md))
- [x] 나머지 읽기 API: `aiterator`(스트리밍, 청크마다 peers 리스트와 prefetch), `alast`, `aearliest`, `alatest`, `acontains`, `aaggregate`, `ain_bulk`, `aexplain` (PR #103)

### Phase 5 체크리스트 (쓰기와 트랜잭션)

- [x] `async_atomic` (중첩 savepoint, `durable`, 롤백 표시)과 await하는 `on_commit` (sync / async 콜백, pin이 연결을 반환한 뒤 실행), 취소 시 롤백하고 연결 반환 (#19, [ADR-0011](../adr/0011-async-atomic.md), Accepted; MySQL / MariaDB는 #7, PR #70에서 검증(통합 테스트가 마커 없이 돈다); 트랜잭션 없는 raw `pin()` 안에서 취소된 문장의 MySQL/MariaDB 동작은 문서화된 한계다. ADR-0001 Decision 6c, #7, PR #70에서 개정: 고정된 asyncmy 연결이 닫혀 이후 문장은 `InterfaceError`를 내고 이후 `begin()`은 executor를 broken으로 만든다; #19는 `pin()`을 내부 API로 둔 채 들어왔으므로, 재검토 조건은 트랜잭션 밖에서 pin하는 이후의 공개 API로 넘어간다)
- [x] async `Collector`: `aq(qs).adelete()`와 `adelete(obj)`. 내장 `on_delete` 규칙 전부, 다중 테이블 상속, `GenericRelation`, `pre_delete` / `post_delete` 포함 (#22, [ADR-0013](../adr/0013-async-collector-and-adelete.md))
- [x] 열린 블록 안에서 Django 자체의 쓰기는 예외, 읽기는 경고, `allow_django_connection()`으로 허용 ([ADR-0016](../adr/0016-django-connection-guard.md))
- [x] `asave(obj)`, `acreate()`, `abulk_create()`. `pre_save` / `post_save`와 모델 자체 `save()`의 async 짝 포함 (#20, #23, [ADR-0014](../adr/0014-async-writes.md))
- [x] `AsyncModel`(`obj.asave()`, `obj.adelete()`, `obj.arefresh_from_db()`를 우리 연결로 실행)과 `arefresh_from_db(obj)` (#120, [ADR-0019](../adr/0019-async-model.md))
- [x] `aupdate()`, `abulk_update()`, `aget_or_create()`, `aupdate_or_create()`. Django의 경쟁 상황 처리 포함 (#21, [ADR-0014](../adr/0014-async-writes.md) Decision 12)
- [x] related manager의 `aadd()`, `aremove()`, `aclear()`, `aset()`와 다대다 매니저를 거친 `acreate()` 계열. `m2m_changed` 포함 (#129, [ADR-0021](../adr/0021-related-manager-writes.md))
- [x] 프로젝트가 직접 정의한 `save()`, `delete()`, QuerySet과 매니저 메서드, `SET(함수)`, `on_delete` 핸들러의 async 버전 선언 (#132, [ADR-0023](../adr/0023-declared-async-overrides.md))

### Phase 6 체크리스트 (벤치마크, 문서, 첫 릴리스)

- [x] 릴리스 파이프라인 (#26): 태그로 시작하는 워크플로, 태그에서 정하는 버전, 버전 정책과 CHANGELOG 절차(`docs/workflow.md` 8절), 릴리스 노트 분류
- [x] 첫 릴리스 `0.1.0` (#26), 2026-12-26, PyPI와 GitHub
- [x] 첫 PostgreSQL 벤치마크 기준선 (#8; 한가하지 않은 머신에서 측정했고, 조용한 머신에서의 측정은 남아 있다), 벤치마크 보고서(`docs/benchmarks.md`)와 README 비교표 (#24)
- [x] 관계 로드가 한 컬럼 키의 `IN` 목록을 직접 만든다. SQL은 Django와 같다 (#117)
- [x] 평범한 모델의 인스턴스는 `Model.__init__` 없이 만든다 (#118, [ADR-0017](../adr/0017-plain-model-instances.md))
- [x] 요청마다 스레드를 만들지 않는 ASGI 핸들러와 Django 미들웨어 (#119, [ADR-0018](../adr/0018-asgi-handler.md))
- [x] `declare()`와 `Param`: 한 번 컴파일해 다른 값으로 평가하는 쿼리 (#121, [ADR-0020](../adr/0020-declared-queries.md))
- [x] MySQL/MariaDB: 풀의 연결을 요청한 순서대로 준다 (#115, ADR-0001 Decision 8)
- [x] django-modern-rest, django-ninja, django-bolt, adrf 연동 예제와 어댑터: `examples/api_frameworks`, `docs/guide/api-frameworks-KO.md`. JWT 인증은 아직 남아 있다(#127)
- [x] free-threaded Python 측정 (`docs/free-threading.md`). 아직 지원 버전은 아니다
- [x] 사용자 문서 (#25), MySQL 설정 안내 (#37): `docs/guide/`의 사용자 가이드(영어와 한국어), 짧은 README, 예제를 컴파일하고 링크와 공개 이름을 확인하는 테스트

### 0.2.0 체크리스트

- [x] python-oracledb를 쓰는 Oracle 지원 (#157, [ADR-0024](../adr/0024-oracle-driver.md)): 컴파일 전용 wrapper(PR #163), 드라이버(PR #164), 읽기(PR #165), 쓰기(PR #166), 그리고 E2E, Oracle 21에서 밤마다 하는 실행, 가이드, 벤치마크(PR #167)
- [x] 롤백하는 테스트: `RollbackTestCase`와 `rolled_back()` (#158, PR #168, [ADR-0025](../adr/0025-test-rollback.md))
- [x] Asyncopation 연결을 쓰는 인증과 DB 세션 (#159, [ADR-0026](../adr/0026-authentication-and-sessions.md)): 세션과 그 미들웨어는 PR #171, 백엔드와 `alogin()`은 PR #173
- [x] 바뀌는 데이터베이스 비밀번호 (#160, [ADR-0027](../adr/0027-changing-database-passwords.md))

---

## 7. 먼저 읽을 코드

| 파일 | 볼 부분 | 이유 |
|---|---|---|
| `django/db/models/sql/compiler.py` | `as_sql`, `execute_sql`, `results_iter`, `get_converters`, Insert/Update/Delete 컴파일러 | SQL 생성과 실행이 갈리는 지점 |
| `django/db/models/query.py` | `ModelIterable.__iter__`, `_fetch_all`, `RelatedPopulator`, `prefetch_related_objects`, `prefetch_one_level` | 인스턴스 변환, eager loading |
| `django/db/models/fetch_modes.py` | 전체 | Django 6.1 fetch modes 구조 |
| `django/db/models/fields/related_descriptors.py` | `fetch_one`, `fetch_many`, `get_prefetch_querysets` | lazy/eager 로딩 진입점 |
| `django/db/backends/base/base.py`, `postgresql/base.py`, `mysql/base.py` | `DatabaseWrapper`, `async_unsafe`, 서버 정보 조회 | 커넥션 생명주기, 숨은 I/O |
| `django/db/transaction.py` | `Atomic` | savepoint, `on_commit` |
| `django/db/models/deletion.py` | `Collector` | cascade 삭제 오케스트레이션 |

같이 참고할 것: django-async-backend 소스와 `UPSTREAMING.md`, 코어 티켓 #35629 패치

---

## 8. 참고 자료

- Django 티켓 #35629 — Implement async cursors: https://code.djangoproject.com/ticket/35629
- Django 티켓 #37218 — Document that lazy relation access is synchronous only: https://code.djangoproject.com/ticket/37218
- Django 6.1 fetch modes 문서: https://docs.djangoproject.com/en/6.1/topics/db/fetch-modes/
- Django 6.1 릴리스 노트: https://docs.djangoproject.com/en/dev/releases/6.1/
- django-async-backend: https://github.com/Arfey/django-async-backend
- django-turbo-orm: https://pypi.org/project/django-turbo-orm/
- django-async-orm (래퍼 계열): https://github.com/rednaks/django-async-orm
- Django 포럼 — Asynchronous ORM 논의: https://forum.djangoproject.com/t/asynchronous-orm/5925
