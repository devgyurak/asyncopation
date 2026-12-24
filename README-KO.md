<!-- i18n: source=README.md source-sha256=1d357c069c1b -->
# Asyncopation

> **상태: pre-alpha.** PostgreSQL과 MySQL/MariaDB 라이프사이클(`INSTALLED_APPS`, `setup()` / `close()`, `LifespanApp`, 드라이버 레지스트리)과 `asyncopation.testing`을 사용할 수 있고, PostgreSQL, MySQL, MariaDB에서 `aq(qs)`(`alist` / `aget` / `afirst` / `acount` / `aexists` / `async for`)와 매니저 수준 `aobjects`(`async for`를 뺀 같은 evaluator와 async 매니저 메서드)로 데이터를 읽을 수 있다(related manager의 `aq()` 포함. generic relation은 `asyncopation.aprime_content_types()` 뒤에). 반환된 인스턴스의 정방향 외래 키, generic foreign key, 일대일 관계, 역방향 일대일 관계와 지연된 필드는 `afetch()`로 로드할 수 있다. `asyncopation.observe()`는 모든 쿼리를 동기 옵저버에 알리고, `asyncopation.intercept()`는 구문을 async 체인으로 감싸고, `asyncopation.testing.assert_num_queries()`는 테스트에서 쿼리 수를 세며, PostgreSQL, MySQL, MariaDB에서 `async_atomic` / `on_commit`으로 savepoint와 커밋 훅을 갖춘 트랜잭션을 실행할 수 있고, `asave(obj)` / `acreate()` / `aget_or_create()` / `aupdate_or_create()`로 Django의 시그널과 함께 저장하고, `aupdate()` / `abulk_create()` / `abulk_update()`로 여러 행을 쓰고, `aq(qs).adelete()` / `adelete(obj)`로 Django의 cascade 규칙에 따라 삭제할 수 있다. 다대다 쓰기(`aadd()`, `aset()`)와 `raw()`는 아직 구현되지 않았다. [계획](docs/design/plan-KO.md) 참고.

Django ORM을 위한 진짜 비동기 실행 계층. SQL은 여전히 Django가 만들고, Asyncopation은
`sync_to_async`로 스레드를 오가는 대신 네이티브 async 드라이버(PostgreSQL은 psycopg3,
MySQL/MariaDB는 asyncmy)로 실행한다.

| | |
|---|---|
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| 요구 사항 | Python 3.12+, Django 6.1, asgiref 3.13+, ASGI |
| 이름 | *syncopation*(당김음, 엇박) + *async*. 장고 라인하르트에 대한 오마주 |

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads authors for all peers in one query
```

원문(영어): [README.md](README.md)

## 설정

앱을 등록하면 `AppConfig.ready()`가 `DATABASES`로부터 async 드라이버를 구성한다. 그리고 ASGI 애플리케이션을 감싸서 시작할 때 풀을 열고 종료할 때 닫는다
(`LifespanApp`은 `lifespan` 스코프를 직접 처리하며 안쪽 앱으로 전달하지 않는다. Django의 ASGI 핸들러는 이를 처리할 수 없다).

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.connection.asgi import LifespanApp
from django.core.asgi import get_asgi_application

application = LifespanApp(get_asgi_application())
```

스크립트와 테스트는 `await asyncopation.setup()`과 `await asyncopation.close(timeout=10)`을 직접 호출한다. `setup()` 이전에 데이터베이스를 사용하면(쿼리 경로, 예: `alist()`) 풀이 지연 방식으로 한 번 열리며, lifespan 래퍼 사용을 권장하는 경고가 로그에 남는다. `setup()`은 엔진이 지원되는 모든 데이터베이스를 열고 나머지는 건너뛴다. MySQL/MariaDB는 아직 지원하지 않는다.

풀을 다른 시작/종료 작업과 함께 사용하려면 앱을 감싸는 대신 직접 작성한 lifespan 핸들러에서 `setup()` / `close()`를 호출한다.

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # e.g. Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**테스트에서는** 테스트 러너가 `ready()` 이후에 테스트 데이터베이스를 만들고 `NAME`을 바꾼다. 테스트 데이터베이스가 만들어진 뒤(예를 들어 세션 픽스처에서 `setup_databases` 직후) `asyncopation.configure()`를 한 번 호출한다. 그 전에 드라이버를 열면 원래 데이터베이스에 연결하는 대신 `ImproperlyConfigured`로 실패한다.

## 데이터 읽기

`aq()`는 모든 QuerySet 또는 Manager를 감싼다. 평소처럼 체이닝한 뒤 평가를 `await`한다. 평가는
처음부터 끝까지 비동기다. SQL은 Django가 만들고 네이티브 async 드라이버가 실행한다.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # 모델에 `aobjects = AsyncObjects()`를 선언한 경우
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

`aq()`는 넘겨받은 QuerySet의 복제본을 감싼다(예외는 결과 캐시가 이미 채워진 QuerySet이며, `alist()`는 그 캐시를 읽기만 한다. prefetch된 관계 매니저나 사용자 정의 메서드가 돌려주는 보관된 QuerySet이 여기에 해당한다). 따라서 `alist()`는 래퍼 자신의 캐시를 채울 뿐 사용자의 QuerySet은 건드리지 않는다. 클래스 속성에 보관한 QuerySet이 이후 요청에 오래된 행을 돌려주는 일이 없다. 조합에도 같은 규칙이 적용된다(`aq(Book.objects.none()) | qs`, `.union(qs)`는 Django가 `qs` 자체를 돌려주지만 결과는 복제본이다). 사용자 정의 체이닝 메서드는 새 QuerySet을 돌려줘야 한다. 인자 안에 중첩된 래퍼(`Prefetch(queryset=aq(...))`, 리스트, `Q`)는 풀리지 않으며 지원하지 않는다. 대신 `.queryset`을 넘긴다. `|`, `&`, `^`에서는 래퍼를 왼쪽에 두어야 한다. `QuerySet | aq(...)`는 래퍼에 위임하지 않는 Django 연산자를 그대로 실행하므로 `aq()`의 예외 발생 fetch 모드가 적용되지 않은 일반 QuerySet을 돌려준다. 결과 캐시가 이미 채워진 QuerySet(prefetch된 관계 매니저, 동기로 평가된 QuerySet)을 감싸면 그 캐시의 인스턴스는 처음 로드될 때의 fetch 모드를 유지하며, 그 모드는 동기로 지연 로드할 수 있다(`aq()`의 예외 발생 모드가 아니다). Manager가 막 만든 QuerySet은 그대로 사용한다(`Manager.get_queryset()`은 Django의 매니저와 관계 매니저처럼 새 QuerySet을 돌려준다고 가정한다). `aq()`와 `aobjects`는 예외를 내는 fetch 모드를 적용한다. 로드되지 않은 관계나 deferred 필드에 접근하면 동기 쿼리를
실행하는 대신 `FieldFetchBlocked`(Django의 메시지에 `afetch()`를 안내하는 note가 붙는다)가 발생한다.
인스턴스는 생성이 끝난 뒤에야 이 모드를 받는다(Django의 `from_db()`는 `__init__` 뒤에 모드를 설정한다).
`__init__`, `pre_init` / `post_init` 핸들러, `super().from_db()`가 반환되기 전의 `from_db()` 오버라이드에
있는 코드는 Django의 기본값 `FETCH_ONE`을 보므로, 그곳의 지연 접근은 이벤트 루프에서
`SynchronousOnlyOperation`을 낸다(sync ORM은 그 자리에서 쿼리한다).
이 모드는 `FETCH_PEERS`처럼 peers도 추적하는 Django의 `FETCH_RAISE`다(내부 이름 `FETCH_RAISE_PEERS`, ADR-0010).
한 쿼리가 로드한 인스턴스는 peers 리스트를 공유하므로, `afetch()`(아래)는 그 인스턴스 전체의 관계를 쿼리 한 번으로
로드한다. 인스턴스를 pickle하면 모드는 `asyncopation._django.fetch_modes`에 대한 참조로 저장되므로, unpickle하려면
Asyncopation이 설치돼 있어야 한다. Django의 `FETCH_RAISE`인 QuerySet을 넘기면 이 모드로 복제된다. 동기 평가(`list(aq(qs))`, `aq(qs).get()`,
`len(...)`, `aq(qs).iterator()`, `aq(qs)[::2]` 같은 step 슬라이스)는
`asyncopation.SyncEvaluationError`를 낸다.
`raw()`(래핑되지 않은 `RawQuerySet`을 돌려주게 된다)는 `NotImplementedError`를 내고, 이후의 Django가
추가하는 `a*` 메서드도 Asyncopation이 구현하기 전까지는 그렇다. 일치할 수 없는
`QuerySet`(`.none()`, `pk__in=[]`)은 SQL을 실행하지 않지만, 읽기 API는 먼저 해당 alias의 풀을 연다(ADR-0004).
PostgreSQL, MySQL, MariaDB의 읽기 API는 `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`,
`acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()`, `async for`이며
`select_related()`와 `prefetch_related()`를 지원한다. related manager는 아래를 보라.

`aq()` QuerySet에 대한 `async for`는 Django처럼 모든 행을 먼저 로드하고 보관한다. `aiterator()`는 서버에서
`chunk_size`행씩 읽고 아무것도 보관하지 않는다.

```python
import contextlib

async with contextlib.aclosing(aq(Book.objects.all()).aiterator(chunk_size=500)) as books:
    async for book in books:
        ...
```

- 순회가 끝날 때까지 연결 하나를 잡고 있다. 루프를 일찍 빠져나가면 `aclosing`이 연결을 즉시 놓아준다.
  `aclosing`이 없으면 이벤트 루프가 나중에 제너레이터를 닫는다.
- 루프 안의 쿼리는 풀에서 두 번째 연결을 빌린다. 이런 루프들이 풀의 연결을 모두 잡고 있으면 그 쿼리들은
  풀의 타임아웃까지 기다린다. `max_size`는 동시에 도는 루프 수보다 크게 잡는다.
- `async_atomic` 안에는 트랜잭션의 연결 하나뿐이므로 루프 안의 쿼리는 `ConcurrentQueryError`를 낸다.
  그 안에서 `prefetch_related()`를 쓰면 `aiterator()`는 대신 첫 청크 전에 모든 행을 가져와 끝날 때까지
  보관하고(인스턴스는 그래도 청크 단위로 만든다), 루프 안에서 다른 쿼리를 실행할 수 있다.
  중첩 블록이 끝나면 그 안에서 시작한 stream은 닫힌다. `prefetch_related()` 때문에 가져온 행은 바깥
  블록에서 계속 읽을 수 있다.
- `prefetch_related()`와 `afetch()`는 청크 하나 단위로 관계를 로드한다.

`ain_bulk(field_name=...)`는 `defer()` / `only()`가 뺀 `field_name`을 행과 함께 가져온다. Django는
객체마다 쿼리 하나로 로드한다. 키로 쓴 관계(`author`)는 대신 로드해 주지 않으므로(`FieldFetchBlocked`)
`select_related("author")`를 붙이거나 컬럼(`author_id`)을 쓴다.

`prefetch_related()`는 Django와 같은 것을 받는다. 이름, 중첩 lookup, QuerySet(슬라이스 포함)과 `to_attr`를
가진 `Prefetch` 객체, `GenericPrefetch`, 그리고 모든 관계(양방향 외래 키와 일대일, 다대다, generic 외래 키,
generic relation)를 지원하며 Django와 같은 문장을 실행한다.

```python
authors = await Author.aobjects.prefetch_related(
    "books__tags",
    Prefetch("books", Book.objects.filter(published=True), to_attr="published"),
).alist()
[book.title for book in authors[0].published]  # 쿼리 없음
```

동기 ORM과 다른 점은 다음과 같다. `only()` / `defer()`로 지연된 키는 행마다 한 번이 아니라 모든 행에 대해
쿼리 한 번으로 로드한다. 로드된 객체는 `Prefetch` QuerySet의 `fetch_mode()`와 관계없이 Asyncopation이
로드하는 다른 객체처럼 지연 접근 시 예외를 낸다(`await obj.afetch(...)`를 쓰라). prefetch가 실패하거나
취소되면 다음 `alist()`는 QuerySet 전체를 다시 실행한다. 직접 만든 prefetcher(`get_prefetch_querysets`
메서드를 가진 속성)와, 매니저를 만드는 부분을 재정의한 Django 관계 디스크립터의 서브클래스는
`NotImplementedError`를 낸다. 평가 밖에서 쓰는 async 함수(`prefetch_related_objects()`)는 아직 없다.

`aq()`나 `aobjects`를 거쳐 발생한 일부 Django deprecation 경고는 호출한 줄이 아니라 Asyncopation
파일을 위치로 가리킨다. 인자 없는 `select_related()`, 컬럼 별칭의 `%`, JSONField `exact=None`,
`fetch_mode`를 받지 않는 `from_db()` 오버라이드가 해당한다. 앞의 두 경우는 사용자가 직접 정의한
QuerySet이나 매니저 메서드가 deprecated 호출을 하면 영향이 없고, Django와 같이 그 메서드를 가리킨다.
메시지와 범주는 Django와 같다. 이 경고를 켜면(`-W default`, `python -X dev`) 모든 호출 지점이 그 한
위치를 공유하므로 호출 지점마다가 아니라 프로세스당 한 번만 표시되고(`from_db()` 경고는 모델당 한 번),
사용자 모듈로 범위를 정한 `filterwarnings` 규칙은 맞지 않는다. 메시지나 범주로 필터링하고, 호출한 줄이
담긴 트레이스백이 필요하면 `-W error`로 실행한다. 알려진 제한 사항이다(ADR-0006 Decision 2, #84).
이런 `from_db()` 오버라이드의 인스턴스도 `aq()`와 `aobjects`에서는 예외를 내는 fetch mode를 받으며,
오버라이드가 직접 설정한 모드는 이것으로 바뀐다. 따라서 지연 접근 시 `FieldFetchBlocked`가 발생한다(sync
ORM은 이 인스턴스를 `FETCH_ONE`으로 둔다). `fetch_mode`를 받는 오버라이드는 이를 `super().from_db()`에
넘겨야 하며, 그렇지 않으면 Django와 같이 인스턴스가 `FETCH_ONE`으로 남는다.

### `aobjects`: 매니저 수준

`aobjects = AsyncObjects()`를 선언한 모델(서드파티 모델은 `AsyncObjects.attach(Model)`)에는
`objects` 옆에 매니저 수준 객체가 생긴다(ADR-0009). 이 객체는 Django `Manager`가 아니며 `objects`를
대체하지 않는다. 모델의 기본 매니저에 바인딩되어 그 매니저처럼 동작한다.

- QuerySet 메서드는 `AsyncQuerySet`을 돌려준다(`Book.aobjects.filter(...)`, 사용자 QuerySet의
  메서드). 매니저에만 정의된 메서드도 마찬가지다(`Book.aobjects.published()`).
  `Book.aobjects.all()`은 `Book.objects.all()`처럼 매니저의 `all()` 오버라이드를 따른다.
- evaluator를 쓸 수 있다: `await Book.aobjects.aget(pk=1)`, `alist()`, `afirst()`, `acount()`,
  `aexists()`. 매니저에서처럼 호출할 때마다 쿼리를 따로 실행한다.
- 매니저가 할 수 없는 일은 먼저 `.all()`을 거친다: 슬라이싱(`Book.aobjects.all()[:20]`), `|` / `&` /
  `^`, `.queryset`, `async for`.
- `Book.aobjects.db_manager("replica")`는 사용자 서브클래스를 유지하고, `aq(Book.aobjects)`는 새
  `AsyncQuerySet`이다.
- Django 매니저가 정의한 코루틴과 async generator(`UserManager.acreate_user`,
  `aget_by_natural_key`)는 `sync_to_async`(스레드)에서 실행되므로 `NotImplementedError`를 낸다.
  코루틴이나 async generator를 반환하는 매니저 메서드도 마찬가지다.
- 동기로 쿼리하는 매니저 메서드나 QuerySet 메서드(`create_user`, `get_by_natural_key`,
  `return self.first().title`)는 여전히 `SynchronousOnlyOperation`을 낸다.

async 매니저 로직은 서브클래스에 작성한다. 서브클래스는 `self`로 QuerySet API에 닿고 I/O는
evaluator로 하므로 스레드 홉이 없다.

```python
from asyncopation import AsyncObjects


class BookAsyncObjects(AsyncObjects):
    async def apublished_by(self, author):
        return await self.filter(author=author, published=True).alist()

    async def aget(self, *args, **kwargs):  # evaluators can be overridden
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # third-party model: BookAsyncObjects.attach(Book)
```

서브클래스에 대해 알아 둘 점:

- `self.model`은 객체를 읽어 온 클래스다(자식 모델이나 프록시 모델은 자기 클래스에 바인딩된다).
  `model`과 `name`은 다시 정의할 수 없다(`TypeError`).
- `_asyncopation_`으로 시작하는 이름은 바인딩 장치용으로 예약되어 있다. 검사하지 않으므로
  서브클래스에 이런 이름을 정의하지 않는다.
- `super()`는 `AsyncObjects`가 정의한 것(evaluator)에만 닿는다. 프록시되는 이름에는 닿지 않는다.
  매니저 자신의 메서드는 `super().__getattr__("published")(...)`로, QuerySet 메서드는
  `aq(self).filter(...)`로 호출한다.
- evaluator 오버라이드는 매니저 수준 호출에만 적용된다. `Book.aobjects.filter(...).aget()`과
  `aq(Book.aobjects).aget()`은 `AsyncQuerySet`으로 가므로 오버라이드를 거치지 않는다.
  `Manager.get`을 오버라이드해도 `Book.objects.filter().get()`이 바뀌지 않는 것과 같다. 접근 제어용
  오버라이드라면 체이닝 메서드까지 다뤄야 한다.

async `create_user`는 `return await self.acreate(username=username,
password=make_password(password))` 같은 서브클래스 메서드로 만든다. `make_password`는
이벤트 루프에서 해시를 계산하므로, 그 CPU 시간 동안 루프를 막는다.

`aobjects`는 교체되어 쓰이지 않는 모델을 거부하지 않으므로, 실제로 사용하는 모델에 붙여야 한다.

### related manager와 generic relation

`aq()`는 QuerySet을 받듯이 related manager도 받는다. 역방향 외래 키, 양방향 다대다, composite pk의
역방향 외래 키, generic relation 모두 모든 평가 메서드와 체이닝이 된다. prefetch된 manager는 sync
manager처럼 prefetch 캐시에서 읽으며 SQL을 실행하지 않는다.

```python
books = await aq(author.books.filter(published=True)).alist()
tags = await aq(book.tags).acount()
has_editions = await aq(book.editions).aexists()  # composite pk의 역방향 외래 키
```

generic relation(`GenericRelation`, 예: `author.comments`)은 `aq()`가 실행되기 전에 ContentType이
필요하다. Django의 descriptor가 `author.comments`를 읽을 때 ContentType을 조회하고, ContentType
캐시가 비어 있으면 그 조회는 동기 쿼리이므로 코루틴에서는 `SynchronousOnlyOperation`을 낸다. 먼저
`aprime_content_types()`로 Django의 캐시를 채워라. 이 헬퍼는 조회를 Asyncopation의 드라이버에서
실행한다(ADR-0012).

```python
import asyncopation

# 시작할 때 한 번(예: lifespan 핸들러에서 `await asyncopation.setup()` 다음에):
# default 데이터베이스의 모든 ContentType 행, 쿼리 하나
await asyncopation.aprime_content_types()

# 또는 모델별로. 이미 캐시된 모델은 쿼리가 없다
await asyncopation.aprime_content_types(Author, Book)

# 데이터베이스별로: 캐시는 alias별이고, descriptor는 인스턴스를 읽어 온 alias를 읽는다
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # "replica"에서 읽은 author
```

- 인자 없이 부르면(빈 리스트를 풀어 넘긴 `aprime_content_types(*[])`도 같다) alias의 행을 읽지만
  **누락된 행은 알리지 않는다**. ContentType 행이 없는 모델은
  generic relation을 읽을 때 여전히 쿼리한다(그리고 `SynchronousOnlyOperation`을 낸다). 누락을
  알리려면 모델을 넘겨라. 행이 없는 모델은 찾은 행을 캐시한 뒤 `ContentType.DoesNotExist`를 낸다.
  헬퍼는 행을 만들지 않는다(Django 자신의 조회는 만든다). `migrate`를 실행하라.
- 인스턴스를 넘겨도 그 인스턴스를 읽어 온 alias가 채워지지는 않는다. `using=instance._state.db`를
  넘겨라.
- `using=None`은 라우터가 ContentType에 고르는 alias를 채운다. generic relation을 거치는
  조인(`Book.objects.filter(comments__body=...)`)이 Django가 SQL을 만드는 동안 읽는 alias도 이것이며,
  캐시가 비어 있으면 그 조인은 `CompileOnlyConnectionError`를 낸다.
- 캐시는 프로세스 전역이고 Django는 `ContentType.objects.clear_cache()`(`flush`,
  `TransactionTestCase`, `remove_stale_contenttypes`)에서 비운다. 그 뒤에는 다시 채워라.
- `INSTALLED_APPS`에 `django.contrib.contenttypes`가 있어야 한다(없으면 `ImproperlyConfigured`).
  `import asyncopation`은 그것을 import하지 않는다.
## 관계 로드하기: `afetch()`

`aq()` / `aobjects`가 로드하지 않은 관계나 지연된 필드를 읽으면 `FieldFetchBlocked`가 발생한다.
`afetch()`로 로드하며(ADR-0010), 그 뒤에는 일반 속성 접근이 동작한다.

```python
from asyncopation import AFETCH_ONE, AsyncFetch, AsyncObjects, afetch


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()  # 선택: `await book.afetch("author")`
    author = models.ForeignKey(Author, on_delete=models.CASCADE)


books = await Book.aobjects.filter(published=True).alist()
author = await afetch(books[0], "author")  # `books`의 모든 책의 저자: 쿼리 한 번
books[1].author  # 이미 로드됨: 쿼리도 오류도 없다
profile = await afetch(author, "profile", mode=AFETCH_ONE)  # 이 저자만
AsyncFetch.attach(User)  # 수정할 수 없는 모델에서 `await user.afetch(...)`

books = await Book.aobjects.only("id").alist()
title = await afetch(books[0], "title")  # 모든 책의 제목: 쿼리 한 번
author = await afetch(books[0], "author")  # 지연된 `author_id`를 먼저 로드한다: 쿼리 두 번
```

- `await afetch(instance, name)`은 Django의 `FETCH_PEERS`(기본값, `AFETCH_PEERS`) 또는
  `FETCH_ONE`(`AFETCH_ONE`)에서 `instance.<name>`이 돌려주거나 발생시키는 것을 그대로 돌려주거나
  발생시킨다. Django의 예외와 메시지(`RelatedObjectDoesNotExist`, 행이 사라진 키의 `DoesNotExist`)도
  같다.
- `AFETCH_PEERS`는 인스턴스에 살아 있는 다른 peer가 있으면, 아직 관계가 없는 모든 peer의 관계를
  쿼리 한 번으로 로드한다. peer는 한 `alist()`의 인스턴스, 한 `select_related` 단계의 인스턴스, 앞선
  `afetch()` 한 번이 로드한 인스턴스, 동기 ORM이 `FETCH_PEERS`로 로드한 인스턴스다. 그렇지 않으면
  인스턴스 자신의 관계만 로드한다(`aget()` 결과, unpickle한 인스턴스, 자식에서 만든 MTI 부모).
  Django처럼 두 경로는 행이 사라진 키에서 다르게 동작한다. peer가 있으면 관계가 None으로 캐시되고
  (Django 6.1.3은 그 읽기에서 None을 돌려주고 다음 읽기에서 예외를 발생시키며, 6.1.4는 두 번 모두
  예외를 발생시킨다), 혼자이면 `DoesNotExist`가 발생하고 아무것도 캐시되지 않는다.
- 지원하는 이름: generic foreign key(아래), 정방향 외래 키와 일대일 관계(MTI 부모 링크 포함. `AFETCH_ONE`은 자식의 컬럼으로
  쿼리 없이 부모를 만든다), 역방향 일대일 관계, 필드 이름이나 attname으로 지정한 지연된 필드
  (`"title"`, `"author_id"`). 이미 로드된 관계나 필드(`select_related`, `only()`, 앞선 `afetch()`,
  대입)는 쿼리를 실행하지 않는다. 역방향 외래 키, 다대다, `GenericRelation`은 `TypeError`가
  발생하므로 `aq(instance.<name>)`을 평가한다.
- `GenericForeignKey`(`await afetch(comments[0], "target")`)는 peer들의 content type마다 쿼리 한 번으로
  로드하며, Django의 캐시에 없는 ContentType 행마다 쿼리가 한 번 더 든다. Django처럼 그 캐시를
  채우므로, 그 뒤에 `comments[1].target`을 읽어도 쿼리를 실행하지 않는다. 나중에
  `ContentType.objects.clear_cache()`를 호출하면 그런 읽기가 다시 쿼리를 실행해야 하므로 코루틴에서는
  `SynchronousOnlyOperation`이 발생한다. `afetch()`를 다시 호출하라. 존재하지 않는 ContentType 행은
  만들지 않는다(`ContentType.DoesNotExist`). 대상 행이 사라졌으면 Django처럼 두 경로 모두
  None이다(`DoesNotExist`가 발생하지 않는다).
- 지연된 필드는 Django의 `DeferredAttribute`가 로드하는 방식대로 로드된다. peer가 있으면 그 필드가
  없는 모든 peer에 대해 `in_bulk()` 쿼리 한 번으로 로드한다(행이 사라진 peer는 지연된 채로 남고, 그
  peer가 인스턴스 자신이면 `DoesNotExist`가 발생한다). 혼자이면 Django의 `refresh_from_db(fields=[...])`
  쿼리로 로드하며, 행이 사라졌으면 `DoesNotExist`가 발생하고, Django처럼 다시 로드한 컬럼에 속한 캐시된
  관계를 버린다(`author_id`를 다시 로드한 책에 캐시된 저자, MTI 자식의 부모 링크). MTI 부모의 pk는
  쿼리 없이 자식의 링크에서 가져온다. 값은 클래스 속성을 통해 읽으므로 `FileField`는 `FieldFile`을
  돌려준다. 저장되지 않은 인스턴스는 Django의 `AttributeError`가 발생한다.
- 키 컬럼이 지연된 관계(`only("id")` 뒤 `afetch(book, "author")`)는 Django의 순서대로, 호출의 모드로
  키를 먼저 로드한 뒤 관계를 로드한다: 쿼리 두 번. 모든 peer의 관계를 로드할 때 키가 여전히 없는
  peer(행이 사라진 peer)는 자신의 키를 따로 로드하며, Django처럼 그 `DoesNotExist`가 호출을 끝낸다.
  모델의 기본 매니저가 그 관계를 따라가면(`select_related`) Django처럼 키를 다시 로드할 때 관계 객체의
  복사본도 함께 온다. 그래도 관계 자체의 쿼리는 실행되고, 캐시되는 것은 그 쿼리의 객체다(일대일
  관계라면 그 객체가 사용자의 인스턴스를 가리킨다). 그 쿼리가 실행되는 동안 복사본은 인스턴스에서
  떼어 두며(그 사이 같은 관계를 요청한 다른 `afetch()`는 직접 로드한다), 호출이 실패하면 되돌려 놓는다.
- `afetch()`가 로드하는 모든 객체는 호출한 인스턴스의 모드와 상관없이 접근 시 예외를 발생시키며,
  한 쿼리가 로드한 객체끼리는 peer이므로 그 객체들에 대한 다음 `afetch()`도 한 번에 로드된다.
- 다른 태스크와 함께: 쿼리가 실행되는 동안 다른 태스크가 캐시한 관계나 쓴 필드 값은 유지되고
  반환된다. 예외는 필드를 인스턴스 하나로 다시 로드할 때(`refresh_from_db`의 write-back) 갱신되는
  관계 캐시다. Django처럼 그 로드가 캐시를 교체하거나 지우며(MTI 자식의 부모 링크, non-concrete 관계), 관계는
  다음 접근 때 다시 로드된다(그 태스크가 키도 썼다면 호출은 그 키를 유지한다. Django는 부모 링크의 값을 쓴다. ADR-0010
  Decision 2). 그 사이 다른 태스크가 인스턴스의 키(필드라면 pk)를 바꾸면 `afetch()`는 새 키로 다시
  실행된다(그 태스크가 캐시한 관계는 쿼리 없이 반환된다). pk가 바뀐 peer는 지연된 채로 남는다.
  취소된 `afetch()`는 모든 관계 캐시와 필드를 그대로 두며, 관계 쿼리 전에 로드한 키 컬럼은 로드된
  채로 남는다(키를 다시 로드할 때 `select_related` 기본 매니저에서 복사된 관계 객체는 되돌려 놓는다. 중단된
  Django 접근도 그렇게 남긴다).
- 지원하지 않는 것: 기본 매니저가 select for update를 하는 관계 모델을 쿼리로 로드하는 경우
  (`NotImplementedError`. Django는 그 경우 트랜잭션이 필요하다. `AFETCH_ONE`이 자식의 컬럼으로 만드는 MTI
  부모는 쿼리를 실행하지 않으므로 거부되지 않는다. 관계의 키가 지연되어 있으면 Django처럼 키 쿼리가 먼저
  실행된다), 그리고 `get_object`, `fetch_one`, `fetch_many`,
  `get_prefetch_querysets`를 재정의한 Django 관계 디스크립터의 서브클래스(`NotImplementedError`).
  그 밖의 서브클래스는 기반 클래스처럼 처리되며, 그 서브클래스의 `__get__`은 호출되지 않는다.
  필드의 경우: 기본 매니저가 select for update를 하는 모델,
  `fetch_one`, `fetch_many`, `_check_parent_chain`을 재정의한 `DeferredAttribute`의 서브클래스
  (`FileDescriptor`처럼 `__get__`이나 `__set__`을 재정의한 서브클래스는 그대로 사용된다),
  `width_field` / `height_field`가 있는 `ImageField`의 로드(그 `post_init` 핸들러가 지연된 크기
  필드를 동기로 읽는다. 이미 로드된 값은 그대로 반환된다)는 `NotImplementedError`가 발생한다. Django가
  사용자 정의 디스크립터 클래스(`DeferredAttribute`가 아닌 클래스 속성)를 통해 지연된 키를 읽게 되는
  관계나 필드도 마찬가지다. 모델이 재정의한 `refresh_from_db()`는 호출되지
  않는다. Django는 인스턴스 하나 경로에서 그것을 호출한다. `fetch_mode`를 `super().from_db()`에
  넘기고 그 뒤에서 다시 로드한 행의 다른 지연된 필드를 읽는 `from_db()` 오버라이드는 `FieldFetchBlocked`를
  받는다(Django는 쿼리한다).
  `__init__`이나 `post_init` 핸들러에서 그렇게 하면 `aq()`(위)와 마찬가지로
  `SynchronousOnlyOperation`이 발생한다.

## 데이터 만들고 저장하기

```python
from asyncopation import aq, asave

book = await Book.aobjects.acreate(title="Dune", author=author)
book.title = "Dune Messiah"
await asave(book)  # book.save()
await asave(book, update_fields=["title"])
await Book.aobjects.abulk_create([Book(title="a", author=author), Book(title="b", author=author)])
await aq(author.books).acreate(title="c")  # adds author=author, as author.books.create()

tag, created = await Tag.aobjects.aget_or_create(name="scifi")
book, created = await Book.aobjects.aupdate_or_create({"pages": 412}, title="Dune", author=author)
await Book.aobjects.filter(author=author).aupdate(price=F("price") * 2)  # the number of rows
await Book.aobjects.abulk_update(books, ["price"])
```

Django의 `save()`, `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()`, `update()`,
`bulk_update()`와 인자, 결과, SQL 문, 에러, `pre_save` / `post_save` 시그널이 같다([ADR-0014](docs/adr/0014-async-writes.md)). Django가 이미 `obj.asave()`를 정의하고 있어서 `asave`는
함수로 제공한다. Django의 `obj.asave()`는 스레드에서 Django 자체 연결로 저장한다. Django의
`QuerySet.acreate()`, `aget_or_create()` 등도 그러므로 `aq(...)`나 `aobjects`를 쓰라.

**`save()`를 오버라이드한 모델**은 `NotImplementedError`로 거부된다. 그 메서드는 동기 코드이고, 건너뛰면
그 메서드가 하는 일이 사라지기 때문이다. 모델에 async 짝을 만들어 두면 `asave(obj)`, `acreate()`, `aget_or_create()`,
`aupdate_or_create()`가 그것을 호출한다.

```python
from asyncopation import asave_base, asave_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @asave_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # not super().asave(): Django's saves in a thread
```

데코레이터가 없는 `asave()`는 거부된다. 상속받은 `asave()`를 정의한 클래스보다 아래에서 `save()`를 다시
정의한 모델도 거부된다. `AbstractBaseUser.save()`는 그대로 지원한다. 내부 단계(`save_base()`,
`_do_update()`, base manager의 `_update()` 등)를 오버라이드한 클래스와, Django가 실행할 메서드(`create()`,
`update()`, `get_or_create()` 등)를 오버라이드한 QuerySet이나 매니저 클래스도 거부된다. Django와
마찬가지로 `aupdate()`, `abulk_create()`, `abulk_update()`는 `save()`를 호출하지 않고 시그널도 보내지
않는다.

알아 둘 점:

- **시그널.** 직접 연 `async_atomic` 블록 안에서는 어떤 `post_save` 리시버도 그 블록의 트랜잭션을 쓸 수
  없다. "새 사용자의 프로필 만들기" 같은 흔한 리시버가 거기서는 동작하지 않는다. 동기 리시버는 스레드에서
  Django 자체 연결로 실행되는데, 그 연결에서는 아직 커밋되지 않은 행이 보이지 않아 실패하거나 락을
  기다린다. `async def` 리시버는 별도 태스크에서 실행되므로 쿼리하면 `ConcurrentQueryError`가 난다. 이런
  작업은 `await asave(...)` 다음에 하거나, 모델의 `asave()`(위 참고)에서 `asave_base()` 다음에 하라. 블록
  밖에서는 Asyncopation을 쓰는 `async def` 리시버로 작성하라.
- **`Field.pre_save()`와 `get_db_prep_save()`는** SQL 문을 만드는 동안 **이벤트 루프에서 실행된다**.
  거기서 쓰는 중인 데이터베이스에 쿼리, 트랜잭션, `on_commit()`을 쓰면 `CompileOnlyConnectionError`가 난다. `FileField`에 새로
  올린 파일은 `pre_save()`가 스토리지에 쓰므로 루프를 막는다. 먼저 스레드에서 파일을 저장하라
  (`await asyncio.to_thread(obj.file.save, name, content, save=False)`).
- **비밀번호 검증기**는 행을 저장한 뒤 이벤트 루프에서 새 비밀번호를 전달받는다(`password_changed()`).
  거기서 데이터베이스에 쿼리하면 예외가 난다.
- 저장이 읽는 **지연된 필드**는 Django가 로드하는 시점에 필드마다 쿼리 하나로 로드한다.
- **취소.** 행 하나를 저장하다 취소되면, 인스턴스는 저장되지 않은 것처럼 보여도 서버가 커밋했을 수 있다.
  이것이 중요하면 `async_atomic`을 쓰라. 다중 테이블 저장은 롤백된다.
- **`aget_or_create()`는** Django에서처럼 조회 조건에 **유니크 제약이 있을 때만 동시 생성에 안전하다.**
  늦은 태스크의 `IntegrityError` 다음에 한 번 더 읽는다. 연결을 `REPEATABLE READ` 이상으로
  설정했고(Django의 기본값은 `READ COMMITTED`) 직접 연 `async_atomic` 블록 안이라면, 그 읽기가 다른
  태스크의 행을 보지 못할 수 있고 그때는 `IntegrityError`가 그대로 난다.
- **`aupdate_or_create()`는** 찾은 행을 자기 트랜잭션이 끝날 때까지, `async_atomic` 블록 안이라면 그 블록이
  끝날 때까지 잠근다.
- **다대다** 매니저에는 아직 `acreate()`, `aget_or_create()`, `aupdate_or_create()`가 없고 `aadd()` /
  `aset()`도 없다. 객체를 만든 다음 `through` 모델의 행을 만들라.
- 이 메서드들이 돌려준 객체는 `aq()`로 로드한 객체처럼 지연 접근 시 예외를 낸다.

## 데이터 삭제하기

`await aq(qs).adelete()`는 `qs.delete()`와 같다. `(total, {"app.Model": count, ...})`를 돌려주고,
삭제가 닿는 모델의 `on_delete` 규칙을 모두 따르며 `pre_delete` / `post_delete`를 보낸다
([ADR-0013](docs/adr/0013-async-collector-and-adelete.md)). Django 매니저와 마찬가지로 매니저
수준에는 `adelete()`가 없고, 매니저를 감싼 래퍼(`aq(Book.objects)`)에도 없으므로 먼저 필터링하거나
`.all()`을 호출한다. 클래스가 `delete()`, `adelete()`, `_raw_delete()` 중 하나를 오버라이드한
QuerySet(소프트 삭제)은 아무것도 실행하기 전에 `NotImplementedError`로 거부되며, 관련 모델의 그런
QuerySet에 빠른 삭제(fast delete)로 닿는 삭제도 마찬가지다. `adelete()`는 오버라이드를 건너뛰고 행을
삭제해 버리기 때문이다. 대신 직접 정의한 메서드를 호출하라. 삭제가 관련 모델의 외래 키를 바꿔야
하는데(`SET_NULL`, `SET(value)`) 그 모델의 기본 매니저(base manager) QuerySet이 `update()`를
오버라이드한 경우도, 관련 행을 수집하는 동안 아무것도 쓰기 전에 거부된다. Django는 그 `update()`를
호출하기 때문이다.

```python
from asyncopation import aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()
await Book.aobjects.filter(pages__lt=10).adelete()  # Book.aobjects.adelete() does not exist
```

인스턴스 하나는 함수 `adelete(obj)`로 삭제한다. `obj.delete()`와 키워드 인자(`using`, `keep_parents`),
결과, 시그널, pk 초기화가 같다. Django가 이미 `obj.adelete()`를 정의하고 있어서 함수로 제공한다.

```python
from asyncopation import adelete

deleted, per_model = await adelete(book)
await adelete(restaurant, keep_parents=True)  # keeps the row of its parent model, Place
```

`delete()`나 `adelete()`를 오버라이드한 모델은 위의 QuerySet과 같은 이유로 아무것도 실행하기 전에
`NotImplementedError`로 거부된다. 그 모델의 메서드를 직접 호출하라. 그 메서드 안에서는
`await aq(Model.objects.filter(pk=self.pk)).adelete()`로 행을 삭제할 수 있다.

Django 자체의 `QuerySet.adelete()` / `Model.adelete()`는 여전히 동기 ORM을 스레드에서
실행한다(`sync_to_async`). `aq(...)`와 `adelete(obj)`를 쓰라. 동작 방식과 Django와 다른 점:

- 먼저 관련 행을 수집하고(읽기만 한다), 그다음 삭제를 트랜잭션 하나에서 실행한다
  (`async_atomic(savepoint=False)`. 사용자의 `async_atomic` 블록 안이면 그 블록에 합류한다). 삭제를
  거부하는 것 - `ProtectedError`, `RestrictedError`, 지원하지 않는 핸들러 - 은 아무것도 쓰기 전에
  발생하며, 그것을 잡으면 사용자 블록은 계속 쓸 수 있다. 삭제 자체의 실패(데이터베이스 오류, 시그널
  리시버의 예외)를 사용자 블록 안에서 잡으면 블록은 표시된 채로 남으므로, 블록이 끝날 때
  `TransactionManagementError`가 발생한다(ADR-0011).
- 지원하는 `on_delete`: `CASCADE`, `PROTECT`, `RESTRICT`, `SET_NULL`, `SET_DEFAULT`, `SET(value)`,
  `DO_NOTHING`, 그리고 Django 6.1의 `DB_CASCADE` / `DB_SET_NULL` / `DB_SET_DEFAULT`(데이터베이스에
  맡긴다). `SET(callable)` - Django의 `on_delete=SET(get_sentinel_user)` 관용구 - 과 사용자 정의
  핸들러는 삭제가 그 관계에 닿는 즉시 `NotImplementedError`를 낸다. 삭제되는 객체를 참조하는 행이
  없어도 마찬가지다. 데이터베이스를 조회하는 `SET_DEFAULT` 기본값은 `SynchronousOnlyOperation`을
  낸다.
- 다중 테이블 상속 자식의 부모 행과 `GenericRelation`의 행은 함께 삭제된다. 필드가 로드되지 않은
  부모는 삭제하는 데이터베이스에서 배치당 쿼리 하나로 읽는다(Django는 read 라우터가 고른
  데이터베이스에서 자식마다 쿼리 하나). Django의 `FETCH_RAISE` 모드인 인스턴스도 마찬가지로 삭제되며,
  이때 `obj.delete()`는 `FieldFetchBlocked`를 낸다(이 모드에서 관계가 읽는 키를 defer한 인스턴스도 같으며,
  `adelete(obj)`는 그 키를 로드한다). `ContentType` 행이 없으면 아무것도 삭제하기 전에
  `ContentType.DoesNotExist`를 내고(Django는 행을 만든다), 자체 `bulk_related_objects()`를 가진
  private 필드(서드파티 generic relation)는 `NotImplementedError`를 낸다.
- 리시버: 동기 리시버는 Django 자체 연결로 스레드에서 실행되며, 삭제 트랜잭션 밖에 있다(그 쓰기는
  삭제와 함께 롤백되지 않고, 그곳에서 Django의 `transaction.on_commit`은 즉시 실행되며, 삭제가 쥔 행
  잠금을 기다릴 수 있다 - `lock_timeout` / `innodb_lock_wait_timeout`을 설정하라). async 리시버는
  Django의 `TaskGroup`에서 실행되므로, 삭제 트랜잭션 안에서는 asyncopation으로 그 데이터베이스를
  조회하거나 `on_commit`을 호출할 수 없다(`ConcurrentQueryError`). 한 시그널의 async 리시버는 모두
  컨텍스트 하나를 공유한다. 한 리시버의 `async_atomic` 블록은 다른 리시버에게도 보이며, 그러면 다른
  리시버는 그 데이터베이스에서 `ConcurrentQueryError`를 받는다(그 데이터베이스에 두 번째 블록을 여는
  것도 거부된다). 다른 리시버가 Django의 네이티브 async 메서드(`acreate()`, `aget()`, ... 는
  `sync_to_async`에서 실행된다)나 중첩 시그널을 await해도 리시버는 자기 블록을 유지한다. 하지만 그런
  await와 다음 쿼리 사이에 리시버가 만든 태스크는 블록을 물려받지 않고, 끝난 블록이 공유 컨텍스트로
  되돌아올 수 있다(그 데이터베이스에서 다른 리시버가 나중에 실행하는 쿼리는 `ConcurrentQueryError`를
  낸다). 삭제가 끝나면 호출자의 컨텍스트는 정리되지만, 직접 await한 `Signal.asend`나 Django 자신이 보내는 시그널(동시성과 트랜잭션 참고)은 정리되지 않는다.
  리시버가 받는 인스턴스는 지연 관계 접근 시 예외를 낸다. `afetch()`를 쓰라(`adelete(obj)`에 넘긴 인스턴스는 자기 fetch mode를 유지한다). 시그널은 그 모델에 리시버가 연결되어 있을 때만
  보낸다. 리시버가 없으면 삭제는 시그널을 하나도 보내지 않는다.
- 삭제되는 QuerySet의 `prefetch_related()`와 관련 모델 base 매니저의 `prefetch_related()`는
  무시된다(Django는 prefetch 쿼리를 실행한 뒤 버린다).
  수집된 인스턴스의 pk는 삭제 후 Django와 마찬가지로 `None`이 된다.
- 삭제되는 QuerySet의 `.defer()` / `.only()`는 무시되며, 인스턴스가 만들어지는 동안 필드를 읽을 수
  있는 관련 모델(`post_init` 리시버, `__init__` 또는 `from_db` 오버라이드)은 통째로 로드된다. Django라면
  그런 필드를 인스턴스마다 쿼리 하나씩으로 로드할 것이다. `ProtectedError` / `RestrictedError`의
  객체도 통째로 로드되므로, 오류 후에 그 객체를 읽어도 쿼리가 실행되지 않는다.

## MySQL / MariaDB

`django.db.backends.mysql`은 두 서버를 모두 포함하며, 드라이버는 asyncmy다(`pip install
"django-asyncopation[mysql]"`. MySQL 8의 기본 `caching_sha2_password` 로그인에 필요한 `cryptography`도 함께 설치된다).
Asyncopation은 mysqlclient(`MySQLdb`)를 import하지 않는다. 다만 기본 `ENGINE`으로 모델을 정의하는 동안 Django 자체는
여전히 MySQL 백엔드를, 따라서 mysqlclient를 로드한다(ADR-0008). `OPTIONS`는 `asyncmy.connect`를 기준으로
검사하며(mysqlclient만 아는 키는, 그리고 asyncmy가 받기만 하고 무시하는 참 값의 `binary_prefix`도 `ImproperlyConfigured`를 일으킨다), 값은 mysqlclient를 쓸 때와 같게 디코딩된다(`TIME`은
`datetime.time`, 0000-00-00 날짜는 `None`).

Django의 MySQL 백엔드는 모든 `OPTIONS` 키를 `MySQLdb.connect`로 전달하므로 풀은 별도의 키에서 설정한다(PostgreSQL은
백엔드가 이해하는 `OPTIONS["pool"]`을 계속 사용한다).

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        ...,
        "ASYNCOPATION": {
            "pool": {"min_size": 1, "max_size": 10, "timeout": 30.0, "max_waiting": 0,
                     "max_idle": 3600},
        },
    }
}
```

`timeout`은 획득 타임아웃(`OperationalError`)이고, `max_waiting`은 진행 중인 획득 수를 제한하며(0: 제한 없음),
`max_idle`은 그 시간(초) 이상 유휴 상태인 연결을 재생성한다(PostgreSQL의 `max_lifetime`처럼 총 수명이 아니다). PostgreSQL 별칭에 `ASYNCOPATION` 키를 쓰면 `ImproperlyConfigured`이다(`OPTIONS["pool"]`를 쓴다). 풀 크기 기본값은 #8 벤치마크 전까지 잠정값이다. 실행 중에 취소된 문장은
재연결 비용이 들고, 서버는 그 문장을 계속 실행한다(asyncmy는 소켓만 닫고 `KILL QUERY`를 보내지 않는다. 서버는 대기 자체가 연결을 확인하는 경우가 아니면 다음에 소켓에 쓸 때에야 끊긴 것을 알아채므로, 쓰기와 행 lock 대기는 끝까지 실행된다). 행 lock 대기는 lock을 얻거나 `innodb_lock_wait_timeout`(기본 50초)이 지날 때까지 이어지고, MySQL에서는 메타데이터 lock 대기가 `lock_wait_timeout`까지 이어진다(MariaDB는 약 1초 안에 알아챈다). 그 트랜잭션이 이미 잡은 lock도 그때까지 남는다. `SLEEP()`은 약 5초, `GET_LOCK()`은 약 1초 안에 연결 끊김을 확인해 일찍 반환하지만 문장은 계속된다(행마다 도는 `SLEEP()`은 남은 행마다 최대 약 5초씩 실행된다. MySQL 8.4와 MariaDB 11.8에서 측정). 트랜잭션 밖에서 취소된 쓰기는 그대로 커밋될 수 있고, 서버 세션은 취소된 문장이 끝날 때까지 남으므로 서버에서는 연결이 `max_size`보다 많아 보일 수 있다. Django의 ASGI 핸들러는 클라이언트 연결이 끊기면 뷰를 취소하므로, 끊긴 요청도 마찬가지다. 이런 문장을 제한하려면 `OPTIONS["init_command"]`로 서버 쪽 제한을 두라: MariaDB의 `max_statement_time`(초 단위, 예: `SET SESSION max_statement_time = 30`)은 모든 문장에 적용되고, MySQL의 `max_execution_time`(밀리초 단위)은 `SELECT`에만 적용되므로 MySQL에서는 쓰기를 lock 대기로 제한한다(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

그런 문장을 아예 멈추려면 `"ASYNCOPATION": {"kill_on_cancel": True}`를 켠다(기본값 `False`). 취소된 문장, 버려진 stream, 제때 끝까지 읽지 못한 stream 때문에 연결이 닫히면 드라이버가 `KILL CONNECTION`으로 서버 세션을 끝낸다. 백그라운드 태스크 하나가 풀과 별도인 자기 연결 하나로 보낸다. `async_atomic` 안에서는 가장 바깥 블록을 나갈 때 보낸다. lock은 서버가 트랜잭션을 롤백하고 나면 풀리고, 취소된 쓰기는 그 전에 끝난 경우에만 커밋된다. 보내지 못한 KILL은 `asyncopation.drivers.mysql` logger에 WARNING으로 남는다. 프록시나 로드 밸런서 뒤에서는 켜지 말라: 드라이버가 먼저 서버의 신원을 비교하고 프록시를 알아채면 옵션을 끄지만, 모든 프록시를 알아챌 수는 없다. 데이터베이스 사용자에게 추가 권한은 필요 없다. 다른 사용자의 세션까지 끝낼 수 있게 되므로 `CONNECTION_ADMIN`이나 `SUPER`를 주지 말라.

서버의 `max_connections`는 프로세스와 별칭마다 `max_size`에, 초당 취소 수 × 취소된 문장이 더 실행되는 시간(초, 최대 lock 대기 타임아웃)을 더해 잡는다. `kill_on_cancel`을 켜면 하나에, 초당 취소 수 × KILL과 롤백에 걸리는 시간(보통 1초 미만, 큰 쓰기는 더 길다)을 더한다(측정값은 [ADR-0003](docs/adr/0003-driver-contract.md)에 있다). `async for`를 느리게 소비하면 서버의 `net_write_timeout` 때문에 연결을 잃을 수 있다.

`break`로 일찍 빠져나온 stream은 연결이 다른 일을 하기 전에 남은 결과를 읽는다. 루프 본문의 오류로 빠져나온 stream은 트랜잭션 안에서만 그렇게 한다(트랜잭션 밖이거나 루프가 취소되면 연결을 바로 버리고 새로 연다. `DISABLE_SERVER_SIDE_CURSORS`면 쿼리를 실행할 때 결과를 읽으므로 쿼리 하나는 drain하거나 버릴 것을 남기지 않는다. `CALL`의 뒤쪽 결과는 close 때 여전히 읽는다). 트랜잭션 안에서는 이 읽기에 시간 제한이 없어서, task가 취소되는 중이 아니면(아래) drain이 길다고 트랜잭션을 잃지는 않는다. 다만 루프 본문의 오류 뒤 서버가 문장 시간 제한(`max_execution_time` / `max_statement_time`)이나 `KILL QUERY` 말고 다른 오류(예: deadlock, lock 대기 시간 초과)로 drain을 끝내면 트랜잭션을 잃는다(서버가 이미 롤백했을 수 있다. lock 대기 시간 초과는 서버가 트랜잭션을 유지했을 수 있어도 잃는다). 이때 루프의 오류에 note가 붙고, 블록의 다음 문장은 트랜잭션이 깨졌다는 `TransactionManagementError`를 낸다. 긴 drain은 5초를 넘으면 `asyncopation.drivers.mysql` logger에 WARNING을 한 번 남기고, 남은 결과가 크면 그만큼 오래 걸리므로 루프가 일찍 멈출 수 있으면 쿼리를 제한하라(slicing, `LIMIT`). 트랜잭션 밖에서 `break`한 stream은 최대 5초 drain한 뒤 연결을 바꾼다. unbuffered stream(기본값)을 연 채 `async_atomic` 블록이 취소되거나 실패하면 ROLLBACK이 남은 결과를 읽지 않고 연결을 닫는다(서버는 알아채는 대로 롤백하고, 다음 대여는 새 연결을 연다). 가장 바깥 블록의 ROLLBACK은 기다리지 않는다. `DISABLE_SERVER_SIDE_CURSORS`면 다른 close와 같은 방식으로(아래) stream을 먼저 닫은 뒤 ROLLBACK을 보낸다. task가 취소되는 중에는(`except asyncio.CancelledError:`나 `finally` 안의 정리 코드, `Task.uncancel()` 없이 취소를 삼킨 task 포함) 트랜잭션 안의 drain도 5초 뒤 멈추고, 그 트랜잭션은 잃는다(`OperationalError`). 그래서 중첩 블록이 `asyncio.timeout`으로 끊기고 바깥 블록이 `TimeoutError`를 잡아 계속하면, 남은 결과를 읽는 데 5초가 넘을 때 MySQL / MariaDB에서는 바깥 트랜잭션을 잃는다(다음 문장이 `TransactionManagementError`). PostgreSQL은 cursor를 바로 닫으므로 바깥 블록이 커밋된다. 닫지 않고 떠난 async generator가 쥔 stream은 나중에 event loop가 다른 task에서 닫는다. unbuffered stream이면 가장 바깥 블록의 ROLLBACK은 그 close를 기다리지 않고, COMMIT이나 savepoint 요청은 기다린다(task가 취소되는 중이면 최대 5초, 기다리는 중에 취소되면 바로 롤백한다. 5초를 넘으면 `TransactionManagementError`). `DISABLE_SERVER_SIDE_CURSORS`면 ROLLBACK, COMMIT, savepoint 요청이 모두 시간 제한 없이 그 close를 기다린다. 그래서 그런 generator는 순회하는 task에서 닫아라: `async with contextlib.aclosing(gen()) as rows:`. `UNLOCK TABLES`로 끝내지 않은
`LOCK TABLES`는 연결이 풀로 돌아간 뒤에도 남는다(드라이버는 추적하지 않는다). 직접 설정한 다른 세션 상태도 마찬가지다.

## 커넥션 프록시

지원하는 서버 앞에 PgBouncer 1.26과 ProxySQL 3.0을 두고 테스트했다
([ADR-0015](docs/adr/0015-connection-proxies.md). 측정한 내용 전체는
[docs/proxy-measurements.md](docs/proxy-measurements.md)에 있다):

| 프록시 | 동작 | 설정할 것 |
|---|---|---|
| PgBouncer, session pooling | 됨 | `default_pool_size`를 `max_size` × 프로세스 수만큼: 풀이 연 연결은 쉬고 있어도 서버 연결을 하나씩 잡는다. `OPTIONS["options"]`는 쓰지 말 것: PgBouncer가 기본으로 거부한다 |
| PgBouncer, transaction pooling | 됨 | `"DISABLE_SERVER_SIDE_CURSORS": True`. `OPTIONS["assume_role"]`과 코드에서 세션 전체에 거는 `SET`은 쓰지 말 것: 다른 클라이언트로 새어 나간다(트랜잭션 안의 `SET LOCAL`은 괜찮다). `OPTIONS["options"]`도 쓰지 말 것. `server_side_binding`과 `prepare_threshold`를 함께 쓰면 PgBouncer의 `max_prepared_statements`를 0보다 크게 둘 것: 아니면 다른 클라이언트의 행이 돌아올 수 있다 |
| PgBouncer, statement pooling | 안 됨 | 트랜잭션을 거부한다 |
| ProxySQL (MySQL, MariaDB) | 호스트그룹 하나, 쿼리 규칙 없이 됨. 읽기/쓰기 분리는 테스트하지 않았다 | 사용자의 `transaction_persistent=1`(기본값), 서버와 같은 `mysql-server_version`과 기본 charset. 문자열 비교가 collation에 의존하면 기본 collation도 같게 할 것(MariaDB에서는 프록시의 `utf8mb4_general_ci`로 테스트했다). `kill_on_cancel`은 끈 채로 둘 것: 거기서는 스스로 꺼진다. 취소된 문장은 기본 설정의 ProxySQL이 직접 멈춘다. 트랜잭션 밖에서 취소된 쓰기는 이미 적용됐을 수 있다. 스트림은 4 MiB가 모이거나 문장이 끝나야 도착한다 |
| Amazon RDS Proxy와 그 밖 | 테스트 안 함 | [먼저 확인할 것](docs/proxy-measurements.md#rds-proxy-a-manual-checklist) |

트랜잭션 단위로 풀링하는 다른 PostgreSQL 풀러에도 최소한 PgBouncer transaction 모드의 설정이 필요하다.
Asyncopation은 프록시를 감지하지 않는다. 프록시의 클라이언트 한도는 프로세스와 별칭마다 `max_size`로 잡는다.
PgBouncer 뒤에서 PostgreSQL 세션을 잃으면 다음 트랜잭션(session 모드)이나 `COMMIT`이 `OperationalError` 대신
`InternalError`를 낸다. Django 자체 백엔드도 같다. 연결이 끊겼는지 확인하는 코드는 둘 다 예상해야 한다.

## 동시성과 트랜잭션

트랜잭션 밖에서는 구문마다 풀에서 연결을 따로 빌리므로 `asyncio.gather` 아래의 구문이 병렬로
실행된다. `async_atomic`은 async 버전의 `transaction.atomic`이다
([ADR-0011](docs/adr/0011-async-atomic.md)). 중첩 블록은 savepoint를 쓰고, `savepoint=False`와
`durable=True`는 Django와 똑같이 동작하며, 예외가 나면 블록이 롤백된다.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, one pinned connection
        ...  # aq() / aobjects reads see the block's own writes
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # sync or async callable; must be awaited


@async_atomic  # or @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

블록은 `aq()` / `aobjects`의 읽기, 쓰기(`asave(obj)`, `acreate()`, `aupdate()` 등), 삭제와 커밋 훅을
묶는다.

- 연결 하나가 블록을 연 태스크에 고정된다. 다른 태스크(`gather`나 `TaskGroup`의 자식, 블록 안에서
  만든 태스크)에서 쓰거나, 구문이나 스트림이 진행 중일 때 다시 쓰거나, 블록이 끝난 뒤에 쓰면
  `asyncopation.ConcurrentQueryError`가 발생한다(`DatabaseError`가 아니라 `RuntimeError`이므로 재시도
  루프가 삼키지 않는다). 동시에 실행할 작업은 트랜잭션 밖에서 하라. 다른 alias는 자기만의 독립된 블록을
  갖는다.
- `@async_atomic`은 코루틴 함수(`async def`)만 데코레이트한다. 그 밖의 대상에는 `TypeError`가 발생한다.
  데코레이트된 함수는 호출할 때마다 별개의 블록이 된다.
- `await on_commit(fn, using=None, robust=False)`는 가장 바깥 블록이 커밋된 뒤 실행할 `fn`을 등록하고,
  트랜잭션 밖이면 바로 실행한다. **반드시 await해야 한다**: `await` 없이 `on_commit(fn)`을 호출하면 아무것도
  등록되지 않는다(Python은 코루틴이 await되지 않았다고 경고만 한다). 훅은 블록이 연결을 풀에 돌려준 뒤
  등록 순서대로 하나씩 실행되며, 결과가 awaitable이면 await한다. 롤백된 savepoint 안에서 등록된 훅은
  버려진다. 실패한 훅의 예외는 블록 밖으로 전파되고(데이터는 이미 커밋되었다) 남은 훅은 실행되지 않는다.
  `robust=True`이면 그 `Exception`을 `django.db.backends.base`에 로그로 남기고 다음 훅을 실행한다. 훅은
  최대 한 번 실행된다: COMMIT 이후에 취소되면 아직 실행되지 않은 훅은 버려진다.
- **Django와 다른 점:** 앞선 오류로 트랜잭션이 롤백 대상으로 표시되었는데(실패한 안쪽
  `async_atomic(savepoint=False)`의 예외를 잡은 경우, 또는 구문이 취소된 경우) 블록이 예외 *없이* 끝나면,
  Django처럼 롤백한 뒤 `TransactionManagementError`를 낸다. Django는 조용히 롤백한다(롤백 대상으로 표시되지
  않은 블록에서 연결이 끊긴 뒤라면 Django의 COMMIT이 대신 실패하고 블록은 그 `OperationalError`로 끝난다).
  트랜잭션이 표시된 동안 쿼리는 Django와 마찬가지로 `TransactionManagementError`를 낸다.
- 블록 안에서 취소가 일어나면 블록을 롤백하고 연결을 돌려준다(또는 폐기한다). 취소를 삼키는 일은 없다.
- 블록을 쥔 async generator는 그것을 순회하는 태스크에서 닫아야 한다
  (`async with contextlib.aclosing(gen()) as rows:`). `async for ... break`로는 닫히지 않는다. 블록 안에서
  멈춘 채 남은 generator가 있으면 바깥 블록은 커밋하지 않고 롤백한 뒤 `RuntimeError`를 내고, generator가
  연 블록은 generator 본문에만 쓰이며(generator가 멈춰 있는 동안 - 동기 Django와 달리 `async for` 본문에서도 -
  그리고 닫힐 때까지, 순회하는 태스크가 그 alias에서 실행하는 쿼리, 블록, `on_commit` 호출은
  `ConcurrentQueryError`를 낸다. 루프 본문에서 그 alias를 써야 한다면 루프를 바깥 `async_atomic()` 블록으로
  감싼다. 그러면 generator의 블록은 그 트랜잭션의 savepoint가 된다. generator는 여전히 `aclosing`으로
  닫는다), 이벤트 루프가 다른 태스크에서 finalize한 generator는 커밋하지 않은 채
  블록을 떠난다. 이런 generator의 모든 단계는 한 태스크에서 실행하라. 다른 태스크가 블록 안의 단계를
  실행하면(`create_task(anext(gen))`, 다른 태스크에서 정리되는 fixture) 그 alias에서
  `ConcurrentQueryError`가 난다. `@asynccontextmanager` generator 안의 블록은 그 `async with` 본문에서도
  쓸 수 있다. `yield` 뒤에 있는 generator 자신의 코드만 진입한 태스크에서 실행하면 된다. 공유 인스턴스(여러 요청이 쓰는
  모듈 수준 `async_atomic()`)는 다른 태스크에서 아예 빠져나올 수 없다. 그 연결은 블록을 연 태스크가
  끝난 뒤에야 반환된다. 같은 공유 인스턴스를 쥔 다른 태스크의 generator를 닫으면, 그 인스턴스로 연
  자기 블록 안에서라도 같은 `RuntimeError`가 난다. 자기 블록은 그대로 열려 있다.
- 컨텍스트 하나를 공유하는 코루틴(한 `Signal.asend`의 async 리시버, 또는 `context=`로 만든 태스크)은
  그중 하나가 컨텍스트를 복사했다가 다시 써 넣는 코드(중첩된 시그널, `sync_to_async`, Django의 네이티브
  `acreate()` / `aget()` ...)를 await하더라도 각자 자기 블록을 유지한다. 그 공유 컨텍스트에서 같은
  데이터베이스에 두 번째 블록을 열면 `ConcurrentQueryError`가 발생한다. 그중 하나가 그런 await와 다음
  쿼리 사이에 만드는 태스크는 블록을 물려받지 않는다. 이런 써 넣기는 이미 끝난 블록을
  공유 컨텍스트에 되살릴 수 있다. 그러면 그 컨텍스트에서 그 데이터베이스에 대한 다음 쿼리가
  `ConcurrentQueryError`를 낸다(트랜잭션 밖에서 실행되는 일은 없다). `aq(qs).adelete()`는 자기가 보낸
  시그널을 정리하지만, 그 밖에는 아무것도 정리하지 않는다. 직접 await하는 `Signal.asend`나 Django 자신이
  보내는 시그널도 마찬가지다. ASGI 핸들러는 요청을 시작하기 전에 `request_started.asend`를 await하므로,
  `request_started` 리시버가 그렇게 남긴 블록이 있으면 그 요청이 그 데이터베이스에 블록을 열 때까지
  그 요청이 그 데이터베이스에 실행하는 쿼리가 예외를 낸다. asyncopation이 직접 보내지 않는 시그널의 리시버에서는 `async_atomic` 블록을 쓰지 마라.

## 쿼리 관찰하기

`asyncopation.observe(fn)`은 블록이 끝날 때까지 현재 태스크(와 그 태스크가 시작한 `gather` 자식 같은
태스크)가 실행하는 모든 구문, 스트림, 트랜잭션 제어 호출마다 동기 함수 `fn(event)`를 호출한다
(ADR-0005; 블록보다 오래 사는 태스크는 블록이 끝나면 더 이상 보고하지 않는다). 호출마다 드라이버 호출 직전(인터셉터 체인이 있으면 그 직전)에 `query_started` 이벤트가, 호출이 반환되거나 실패하거나
취소될 때(스트림은 닫힐 때) `query_finished` 이벤트가 전달된다. 이벤트에는 `alias`, `kind`(`query`,
BEGIN/COMMIT/ROLLBACK이면 `transaction`), `sql`, `params`, `many`, `rowcount`, `error`, `queue_time`,
`query_time`, `total_time`(초)이 담긴다. 이벤트는 모든 백엔드에서 executor 호출마다 하나다.
드라이버가 내부에서 실행하는 구문(MySQL/MariaDB의 `DO 0` 상태 갱신, `SET autocommit` 전환과 복원,
`execute_many` 한 번이 나눠 보내는 chunk 또는 행별 구문)은 보고되지 않으며, `execute_many`는
합산한 `rowcount`를 보고한다. 파라미터는 `params=True`로 등록한 옵저버에만 포함되며,
`settings.DEBUG`가 참인 동안에는 모든 옵저버에 포함된다. `Exception`을 던진 옵저버는 로그만
남기고 쿼리를 실패시키지 않는다. `BaseException`(취소, `KeyboardInterrupt`, `pytest.fail`)은 다른
옵저버들이 이벤트를 받은 뒤에 전파된다. 옵저버는 모든 쿼리마다 이벤트 루프 위에서 인라인으로 실행되므로 블로킹해서는 안 된다(파일
I/O나 네트워크 I/O 금지). async 소비자는 `asyncopation.connection.QueueObserver(maxsize=1000)`을
(실행 중인 루프 안에서 만들어) 등록하고 `await queue.get()`이나 `async for`로 비운다. 큐가 가득 차면
새 이벤트는 버려지고 `dropped`에 집계된다. 프로세스 전체 옵저버는 `asyncopation.connection.add_observer(fn)` / `remove_observer(fn)`을 쓴다.

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

`asyncopation.intercept(fn)`은 현재 태스크 트리가 실행하는 모든 `fetch_all` / `execute` /
`execute_many`를 Django의 `execute_wrapper`와 같은 모양의 async 체인으로 감싼다: `await fn(execute,
sql, params, many, context)`이며, `context`는 `{"alias", "method", "pinned"}`이다. 계속 진행하려면
`await execute(sql, params, many, context)`를 호출하고, 호출하지 않고 행 리스트(`fetch_all`)나
`ExecResult`를 반환하면 쿼리를 대체한다(테스트 더블). 스트림과 트랜잭션 제어는 가로챌 수 없다.
대체된 쿼리도 옵저버에는 원래 SQL과 함께 보인다. 커넥션은 체인이 실행되기 전에 획득되므로, await하는
인터셉터는 그동안 커넥션을 붙잡고 있다. 인터셉터 자신의 오류는 호출자에게 전파된다. 트랜잭션 안에서는
드라이버 호출 자체가 실패하지 않은 한 트랜잭션을 깨뜨리지 않는다. 스스로 쿼리를 실행하는 인터셉터는
다시 가로채지므로(재귀에 주의) 트랜잭션 밖에서는 첫 커넥션을 붙잡은 채 두 번째 풀 커넥션을 빌린다. 프로세스 전체 인터셉터는
`asyncopation.connection.add_interceptor(fn)` / `remove_interceptor(fn)`을 쓴다.

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all":
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # pretend every write touched nothing


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

## 테스트에서 쿼리 수 세기

`asyncopation.testing.capture_queries()`와 `assert_num_queries(n)`은 Django의 `CaptureQueriesContext`와
`assertNumQueries`에 대응하는 async 버전이며, 옵저버 위에 구축되어 있다. 둘 다 `with`와 `async with`로
쓸 수 있다. Django 6.1이 세는 것을 그대로 센다: 모든 구문과 스트림, 모든 SAVEPOINT / RELEASE SAVEPOINT /
ROLLBACK TO SAVEPOINT, 모든 BEGIN / COMMIT / ROLLBACK이며, 실패한 쿼리와 인터셉터가 대신 응답한 쿼리도
포함된다. `assert_num_queries`는 Django의 `assertNumQueries`가 던지는 것과 같은 텍스트(`"2 != 1 : 2 queries
executed, 1 expected\nCaptured queries were:\n1. ..."`)로 `AssertionError`를 던진다. 단, 블록이 예외를 던졌다면 그 예외가 그대로 전파된다.
다른 코루틴과 context를 공유하는 코루틴(async 시그널 리시버)에서는, 다른 쪽이 context를 되돌려 쓴 직후에
시작한 태스크의 쿼리는 블록을 연 코루틴이 쿼리를 한 번 실행한 뒤부터 세어진다.

```python
from asyncopation.testing import assert_num_queries, capture_queries


async def test_book_list_runs_one_query():
    async with assert_num_queries(1):
        books = await Book.aobjects.filter(published=True).alist()

    with capture_queries(params=True) as captured:  # using="default"
        await Book.aobjects.aget(pk=books[0].pk)
    assert len(captured) == 1
    assert captured[0].params is not None
```

각 항목은 고정된(frozen) `CapturedQuery`(`sql`, `params`, `many`, `rowcount`, `error`, `time`)이다.
Django와 다른 점:

- 범위는 커넥션이 아니라 블록의 태스크 트리다. `gather` 자식의 쿼리도 캡처되며, 자식 안에서 연 캡처는
  그 자식의 쿼리만 본다. 코루틴들이 공유하는 컨텍스트(한 시그널의 async 리시버)에서는 캡처가 다른
  코루틴의 쿼리도 본다.
- asyncopation이 실행하는 쿼리만 캡처된다. 동기 ORM과 Django 코어 async(일반 QuerySet의 `aget()`은
  스레드에서 동기 ORM을 실행한다)는 캡처되지 않는다.
- `sql`은 플레이스홀더가 남아 있는 구문이고, 트랜잭션 제어에는 설명용 텍스트(`SAVEPOINT s1`)가 들어간다.
  Django와 비교할 때는 SQL 텍스트가 아니라 개수를 비교한다.
- `params`는 `params=True`를 넘길 때(또는 `settings.DEBUG`가 참일 때)만 채워지고, 그 밖에는 `None`이다.
- 트랜잭션이 롤백되어야 하는 상태(예: savepoint 없는 중첩 블록에서 오류가 난 뒤의 `TransactionManagementError`)라서
  `async_atomic`이 거부한 구문(또는 스트림 / savepoint 호출)은 세지 않는다. 실행되기 전에 거부되기 때문이다.
  Django는 이런 구문도 기록하므로 `assertNumQueries`는 이를 센다.
- `async_atomic` 안의 구문, 스트림, savepoint 호출이 실행 중에 연결을 잃거나 취소되면 트랜잭션이 깨지고, 서버가
  스스로 롤백한다. 그래서 그 뒤의 COMMIT, ROLLBACK, savepoint 호출은 보내지도 세지도 않으며, 블록 안의 이후
  호출도 거부되고 세지 않는다. 가장 바깥의 COMMIT이나 ROLLBACK이 연결이 끊긴 것을 처음 발견하면 그 호출은
  (실패한) 1개로 센다. Django는 연결이 끊긴 뒤에도 시도하는 ROLLBACK을 세고, 블록이 롤백 대상으로 표시되지
  않은 채 예외 없이 끝나면 COMMIT과 그 뒤의 ROLLBACK을 모두 센다(MySQL / MariaDB에서는 블록 안의 이후 호출과,
  블록이 끝나면서 일어나는 재연결의 설정 구문도 센다). 연결이 끊기기 전에 쿼리를 하나 실행한 블록이라면,
  구문이나 스트림이 끊김을 발견할 때 Django는 PostgreSQL에서 4개(MySQL / MariaDB에서 5개), 여기서는 3개로 세고,
  블록이 그 오류를 잡았으면 5(6)개와 3개, 중첩 블록의 RELEASE SAVEPOINT가 발견하면 5(7)개와 4개, COMMIT이
  발견하면 4(5)개와 3개, ROLLBACK이 발견하면 3(4)개와 3개로 센다.
- MySQL / MariaDB에서 연결을 닫아 트랜잭션을 끝낸 ROLLBACK(stream이 아직 열려 있던 경우,
  [MySQL / MariaDB](#mysql--mariadb) 참고)도 Django처럼 한 번 센다.
- Django의 `TestCase` 안에서 동기 `atomic()`은 테스트 트랜잭션의 savepoint가 되지만, `async_atomic`은 자기
  연결에서 테스트 트랜잭션 밖의 트랜잭션을 따로 연다. 그래서 롤백되는 블록은 Django에서 4개(SAVEPOINT, 쿼리,
  ROLLBACK TO SAVEPOINT, RELEASE SAVEPOINT), 여기서는 3개(BEGIN, 쿼리, ROLLBACK)로 센다. 커밋되는 블록은
  개수가 같다.
- 캡처는 블록이 끝날 때 고정되며, 블록이 예외를 던졌을 때도 마찬가지다. 끝날 때 아직 열려 있는 스트림은
  한 번으로 세며, `time`과 `rowcount`는 `None`으로 남는다.
- 캡처는 한 번만 쓸 수 있다(다시 진입하면 `RuntimeError`). `DATABASES`에 없는 별칭은
  `ConnectionDoesNotExist`를 던진다. `assert_num_queries`에서 `using`은 키워드 전용이며, 호출 가능 객체를
  넘기는 형태 `assertNumQueries(n, func)`는 제공하지 않는다.

## 데이터베이스 없이 상위 레이어 테스트하기

`asyncopation.testing.RecordingDriver`는 `AsyncDriver` 프로토콜을 메모리에서 구현한다. 테스트에
필요한 결과를 큐에 넣고, 테스트 대상 코드를 실행한 뒤, 실행된 구문 로그를 확인하면 된다.
`Capabilities`와 `ExecResult`도 `asyncopation.testing`에서 다시 내보낸다.
`Capabilities.rollback_discards_open_streams`(기본값 `False`)는 드라이버의 `rollback()`이 stream이
열린 채로 그것을 읽지 않고 트랜잭션을 끝낸다는 것을 pinned executor에 알린다.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, one per statement
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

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
- [docs/workflow-KO.md](docs/workflow-KO.md) - 에이전트 개발 워크플로
- 원본 언어는 영어이고, 번역 문서는 `-<LANG>` 접미사를 쓴다(`README-KO.md`).
  [docs/i18n.toml](docs/i18n.toml) 참고.
