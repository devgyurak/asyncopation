<!-- i18n: source=docs/guide/reading.md source-sha256=590cfdb5a048 -->
<!-- i18n: source=docs/guide/reading.md source-sha256=3cb4f6789f24 -->
# 데이터 읽기

`aq()`는 모든 QuerySet과 매니저를 감싼다. 평소처럼 체이닝한 뒤 평가를 `await`한다. SQL은 Django가 만들고 네이티브 async
드라이버가 실행한다.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # 모델에 `aobjects = AsyncObjects()`를 선언한 경우
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

메서드는 `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`,
`acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()`, `async for`이고 `select_related()`와
`prefetch_related()`를 지원한다. [related manager](#related-manager와-generic-relation)에도 쓸 수 있다.

## 쿼리하지 않고 예외를 내는 것

- **로드하지 않은 관계나 필드**를 읽으면 `FieldFetchBlocked`가 난다. Django의 메시지에 `afetch()`를 안내하는 note가
  붙는다. 쿼리에서 함께 로드하거나(`select_related()`, `prefetch_related()`) 나중에 [`afetch()`](relations-KO.md)로
  로드한다.
- **동기 평가**(`list(aq(qs))`, `aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, `aq(qs)[::2]` 같은 step 슬라이스)는
  `asyncopation.SyncEvaluationError`를 낸다.
- **이후의 Django가 추가하는 `a*` 메서드**는 Asyncopation이 구현하기 전까지 `NotImplementedError`를 낸다.

## `aq()`가 QuerySet을 다루는 방식

- **복제본**을 감싸므로 `alist()`는 넘겨받은 QuerySet의 캐시를 채우지 않는다. 클래스 속성에 보관한 QuerySet이 이후
  요청에 오래된 행을 돌려주는 일이 없다. 조합도 같다(`aq(Book.objects.none()) | qs`, `.union(qs)`. Django는 여기서
  `qs` 자체를 돌려준다). 매니저가 막 만든 QuerySet은 그대로 쓴다. 직접 만든 `Manager.get_queryset()`과 체이닝 메서드는
  Django의 것처럼 새 QuerySet을 돌려줘야 한다.
- 결과 캐시가 **이미 채워진** QuerySet(prefetch된 related manager, 동기로 평가된 QuerySet)은 읽기만 한다. 그 인스턴스는
  로드될 때의 fetch mode를 유지하며, 그 모드는 동기로 지연 로드할 수 있다.
- `|`, `&`, `^`에서는 래퍼를 **왼쪽에** 둔다. `QuerySet | aq(...)`는 Django의 연산자를 실행해 예외를 내는 모드가 없는 일반
  QuerySet을 돌려준다.
- **인자 안의** 래퍼(`Prefetch(queryset=aq(...))`, 리스트, `Q`)는 지원하지 않는다. `.queryset`을 넘긴다.
- 일치할 수 없는 QuerySet(`.none()`, `pk__in=[]`)은 문장을 실행하지 않지만, 처음이라면 그 데이터베이스의 풀을 연다.

## 인스턴스의 fetch mode

`aq()`와 `aobjects`는 Django의 `FETCH_RAISE`에, 한 쿼리가 어떤 인스턴스들을 로드했는지 기억하는 기능을 더한 모드를
쓴다([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)). 그래서 `afetch()`가 그 인스턴스 전체의 관계를 쿼리 한 번으로
로드한다. Django의 `FETCH_RAISE`인 QuerySet을 넘겨도 이 모드가 된다.

- 인스턴스는 **생성이 끝난 뒤에야** 이 모드를 받는다. `__init__`, `pre_init` / `post_init` 핸들러, `super().from_db()`가
  반환되기 전의 `from_db()` 오버라이드는 Django의 기본 모드를 본다. 그곳의 지연 접근은 이벤트 루프에서
  `SynchronousOnlyOperation`을 낸다(sync ORM이라면 쿼리한다).
- `fetch_mode`를 받는 **`from_db()` 오버라이드**는 그것을 `super().from_db()`에 넘겨야 한다. 넘기지 않으면 Django와
  같이 인스턴스가 `FETCH_ONE`으로 남는다. 받지 않는 오버라이드의 인스턴스도 여기서는 예외를 내는 모드를 받고(sync ORM은
  `FETCH_ONE`으로 둔다), 오버라이드가 직접 설정한 모드는 이것으로 바뀐다.
- **pickle한** 인스턴스는 모드를 import 경로로 가리키므로, unpickle하려면 Asyncopation이 설치돼 있어야 한다.

## 많은 행 읽기: `aiterator()`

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
  중첩 블록이 끝나면 그 안에서 시작한 스트림은 닫힌다. `prefetch_related()` 때문에 가져온 행은 바깥
  블록에서 계속 읽을 수 있다.
- `prefetch_related()`와 `afetch()`는 청크 하나 단위로 관계를 로드한다.

## 페이지 나누기: Django의 `AsyncPaginator`

`django.core.paginator.AsyncPaginator`에 `aobjects`나 `aq()`의 QuerySet을 그대로 넘기면 된다.

```python
from django.core.paginator import AsyncPaginator
from django.http import JsonResponse


async def book_list(request):
    paginator = AsyncPaginator(Book.aobjects.order_by("title", "pk"), per_page=25)
    page = await paginator.aget_page(request.GET.get("page"))
    books = await page.aget_object_list()
    return JsonResponse(
        {
            "books": [book.title for book in books],
            "page": page.number,
            "pages": await paginator.anum_pages(),
        }
    )
```

쿼리는 전체 개수와 그 페이지의 행, 두 번이고 `prefetch_related()`가 있으면 그 쿼리가 더해진다. 행이 하나도 없으면 많아야 개수를 세는 쿼리 하나다. 그 뒤에 같은 paginator에서 다른 페이지를 읽을 때는 개수를 다시 세지 않는다. paginator와 페이지의 메서드는 모두 동작하고, 둘 다 `async for`로 돌 수 있다. `len(page)`와 `page[0]`은 먼저 `aget_object_list()`를 불러야 한다.

- 매니저가 아니라 QuerySet을 넘긴다. `AsyncPaginator(Book.aobjects, 25)`는 페이지를 읽을 때 `TypeError`를 낸다. 매니저는 슬라이싱할 수 없기 때문이다.
  `Book.aobjects.order_by("pk")`는 QuerySet이다. `order_by()`도 모델의 `Meta.ordering`도 없어 정렬이 없으면 행이 빠지거나 두 번 나올 수 있어서 Django가 경고한다(`UnorderedObjectListWarning`).
- 템플릿에서는 `await`를 쓸 수 없으니, 필요한 값은 뷰에서 읽어 넘긴다. `aget_object_list()`를 부른 뒤에는 템플릿에서 페이지 자체를 반복할 수 있다. 다만 `page.has_next` 같은 것은 거기에 없어서, Django 기본 설정에서는 오류 없이 아무것도 표시되지 않는다.
- Django의 `Paginator`는 동기식이라 이 QuerySet들을 넘기면 `SyncEvaluationError`를 낸다. `Book.objects`의 QuerySet을 넘긴 `AsyncPaginator`는 스레드에서 Django의 연결로 쿼리한다.
- API 프레임워크에는 자체 페이지네이션이 있다. [API 프레임워크](api-frameworks-KO.md)를 본다.

## 자주 실행하는 쿼리: `declare()`

Django는 평가할 때마다 쿼리를 다시 만들고 컴파일한다. 모든 요청이 실행하는 쿼리라면 한 번만 선언하고, 바뀌는 값마다
`Param`을 둔다.

```python
from asyncopation import Param, declare

book_by_pk = declare(Book.objects.select_related("author").filter(pk=Param("pk")))
recent = declare(
    Book.objects.filter(author=Param("author"), pages__gte=Param("pages")).order_by("-pk")[:20]
)

book = await book_by_pk.aget(pk=1)
books = await recent.alist(author=1, pages=100)
```

`alist()`, `aget()`, `afirst()`는 그 값을 넣은 QuerySet과 같은 결과를 Django의 SQL로 돌려주며, 이 라이브러리가 쓰는 CPU 시간은
절반 정도다. `prefetch_related()`, `values()`, `only()`, 슬라이스는 평소처럼 동작한다.

- `Param`은 컬럼과 `=`, `__gt`, `__gte`, `__lt`, `__lte`로 비교할 수 있다. 목록(`__in`), 패턴, boolean이나 JSON 필드,
  변환(`__year`), 표현식, union, `Prefetch` 안에서는 `NotImplementedError`를 낸다.
- `None`은 `ValueError`를 낸다. `filter(field__isnull=True)`는 다른 쿼리다. 관계에는 객체가 아니라 키를 넘긴다.
- `Param`이 아닌 것은 모두 `declare()`를 실행할 때 정해진다. 현재 테넌트로 거르는 매니저나 QuerySet 안의 `timezone.now()`는
  임포트할 때 한 번만 평가되므로 `Param`으로 만든다.
- 시간대 함수(`TruncDate`, `__date`), 서브쿼리, union, 윈도 함수에 대한 필터, 직접 만든 표현식·관계·쿼리 클래스가 있거나, 직접 만든 필드
  클래스를 상수나 표현식에 쓰면 결과는 맞지만 매번 컴파일한다. 그런 필드를 조회하거나 정렬에 쓰거나 `Param`과 비교하는 것은 괜찮다. 다만
  `select_format()`이 있으면 조회만 해도 매번 컴파일한다.

## `ain_bulk()`

`ain_bulk(field_name=...)`는 `defer()` / `only()`가 뺀 `field_name`을 행과 함께 가져온다. Django는
객체마다 쿼리 하나로 로드한다. 키로 쓴 관계(`author`)는 대신 로드해 주지 않으므로(`FieldFetchBlocked`)
`select_related("author")`를 붙이거나 컬럼(`author_id`)을 쓴다.

## `prefetch_related()`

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
`NotImplementedError`를 낸다.

이미 가지고 있는 객체에는 `aprefetch_related_objects()`를 쓴다. 같은 lookup을 받고, Django의 `prefetch_related_objects()`에 해당한다.

```python
from asyncopation import aprefetch_related_objects

await aprefetch_related_objects(authors, "books__tags")
```

객체는 `aq()`로 읽었든 Django ORM으로 읽었든 상관없지만 한 모델의 객체여야 한다. 이미 로드된 관계는 다시 로드하지 않고, 새로 로드한
객체는 지연 접근 시 예외를 낸다. Django와 다른 점이 두 가지 있다.

- `alist()`가 돌려준 리스트처럼 이미 로드된 객체를 넘겨야 한다. QuerySet을 넘기면 `SyncEvaluationError`가 난다. 이미 평가된
  Django QuerySet만 예외다.
- 넘긴 객체의 fetch mode는 그대로다. lookup 경로에서 로드되지 않은 것을 읽으면 Django는 쿼리를 실행하지만 여기서는 예외가 난다. 직접 만든
  프로퍼티가 관계를 읽는 경우, generic foreign key의 대상은 로드돼 있지만 그 뒤에 키가 바뀐 경우가 그렇다.

## `count()`나 `get()`을 오버라이드한 QuerySet 클래스

Django의 `acount()`는 QuerySet 클래스에 직접 정의한 `count()`를 스레드에서 호출한다. `aq(qs).acount()`는 그럴 수 없으므로, 클래스가 async 버전이 무엇인지 알려줄 때까지 `NotImplementedError`를 낸다.

```python
from asyncopation import aq_base, async_override


class BookQuerySet(models.QuerySet):
    def count(self):
        return cache.get("books") or super().count()

    @async_override
    async def acount(self):
        return await cache.aget("books") or await aq_base(self).acount()
```

- `aq_base(self).acount()`가 `super().count()`에 해당한다. `super().acount()`는 Django의 것을 스레드에서 실행한다. 나머지 규칙은 [쓰기](writing-KO.md#메서드를-오버라이드한-queryset과-매니저-클래스)와 같다.
- `get`, `first`, `last`, `earliest`, `latest`, `count`, `exists`, `contains`, `aggregate`, `in_bulk`, `explain`에 적용되고, Django가 안에서 이 메서드를 호출하는 곳에도 적용된다. `acontains()`는 직접 만든 `aexists()`를,
  `aearliest()`, `alatest()`, `aget_or_create()`, `aupdate_or_create()`는 직접 만든 `aget()`을 실행한다. `afetch()`는 불러오는 모델의 base manager에 대해, `arefresh_from_db()`는 객체 모델의 base manager나 `from_queryset=`으로 준 QuerySet에 대해 그렇게 한다.
- `only()`나 `defer()`로 미뤄 둔 키를 프리페치, 삭제, 쓰기가 읽어야 할 때는 모든 객체를 쿼리 하나로 읽는다. 직접 정의한 `get()`이나 표시한 `aget()`이 있는 base manager는 거기서 거부된다. 그 키를 함께 조회하거나 미리 `afetch(obj, "author_id")`로 불러온다.
- **매니저** 클래스에서만 오버라이드한 `count()`는 Django의 `acount()`에서처럼 호출되지 않는다. 매니저 클래스에 표시한 `acount()`는 호출된다.
- [선언한 쿼리](#자주-실행하는-쿼리-declare)는 클래스에 직접 정의한 것이 있으면 `aget()`과 `afirst()`를 거부한다. 그때는 `aq(qs)`를 쓴다.

## 읽는 동안 행을 바꾸는 클래스

어떤 QuerySet 클래스는 Django가 읽은 행을 바꾸려고 `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()`, `__aiter__()`를 오버라이드한다.
Asyncopation은 쿼리로 읽은 행에 대해 이 메서드들을 호출하지 않고 오류도 내지 않는다. 아무것도 바꾸지 않거나 특정한 경우에만 바꾸는 것도 있기 때문이다. 그래서 결과가 Django와 다를 수 있다.
`manage.py check`가 모델, 클래스, 메서드의 이름과 함께 경고한다(`asyncopation.W004`). 매니저 클래스가 직접 정의한 `aiterator()`도 경고한다.

- 그 메서드가 무엇을 하는지 본다. SQL로 할 수 있는 일은 그대로 적용되는 `get_queryset()`이나 `annotate()`로 옮긴다. 아니면 `alist()` 뒤에 하거나, Django의 QuerySet으로 읽는다.
- 읽는 내용에 영향이 없는 오버라이드라면 settings에서 경고를 끈다. Django는 모든 모델에 대해 끈다.

```python
SILENCED_SYSTEM_CHECKS = ["asyncopation.W004"]
```

- `aobjects`가 있는 모델과 `AsyncModel`의 매니저를 검사하며, 매니저가 오버라이드한 `get_queryset()`을 호출한다. 그 안에서 쿼리를 실행한다면 이때도 실행된다.
  거기서 난 오류는 그냥 넘어간다. 나중에, 예를 들어 요청 중에 다른 클래스를 돌려주는 경우 그 클래스는 검사하지 못한다.
- 다른 모델에 `aq()`만 쓰는 코드, prefetch가 읽는 `aobjects` 없는 관련 모델, 읽을 때 디스크립터가 만드는 매니저(django-simple-history의 `history`),
  QuerySet 인스턴스에 직접 붙인 메서드, Django의 `QuerySet` 자체를 패치하는 패키지는 찾지 못한다.

## 직접 쓴 SQL: `raw()`

```python
books = await aq(Book.objects).raw("SELECT * FROM catalog_book WHERE pages > %s", [300]).alist()

async for book in Book.aobjects.raw("SELECT id, title, pages * 2 AS twice FROM catalog_book"):
    print(book.title, book.twice)
```

Django의 `raw()`와 같은 인자를 받고 같은 객체를 돌려준다([ADR-0022](../adr/0022-raw-queries.md)). 필드가 아닌 컬럼은 속성이 된다. SQL에서 뺀 필드는 읽으면 예외가 나고,
`afetch()`로 로드할 수 있다. `prefetch_related()`와 `using()`을 쓸 수 있고, 이미 가지고 있는 `RawQuerySet`도 `aq()`에 넘길 수 있다. Django에서처럼 값은 SQL 문자열에 넣지 말고
파라미터로 넘긴다.

- `async for`를 써도 모든 행을 한 번에 로드한다. 결과가 크면 일반 쿼리의 [`aiterator()`](#많은-행-읽기-aiterator)를 써라.
- lookup에는 행을 넘긴다: `filter(author__in=await authors.alist())`. raw 쿼리 자체를 넘기면 `SyncEvaluationError`가 난다.
- 행을 돌려주지 않는 문장은 실행된 뒤에 `TypeError`를 낸다.
- 쓰면서 행을 돌려주는 문장(`UPDATE ... RETURNING`)은 `alist()`를 동시에 두 번 부르면 두 번 실행된다. 첫 호출이 행을 받은 뒤에는, `prefetch_related()`가
  실패했더라도, 다시 불러도 또 쓰지 않는다.
- `RawQuerySet`을 상속한 클래스는 `NotImplementedError`를 낸다.

## `aobjects`: 매니저 수준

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

    async def aget(self, *args, **kwargs):  # 평가 메서드를 오버라이드할 수 있다
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # 서드파티 모델이면 BookAsyncObjects.attach(Book)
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

## related manager와 generic relation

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

# 데이터베이스별로: 캐시는 alias별이고, descriptor는 인스턴스를 읽어 온 별칭을 읽는다
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # "replica"에서 읽은 author
```

- 인자 없이 부르면(빈 리스트를 풀어 넘긴 `aprime_content_types(*[])`도 같다) 별칭의 행을 읽지만
  **누락된 행은 알리지 않는다**. ContentType 행이 없는 모델은
  generic relation을 읽을 때 여전히 쿼리한다(그리고 `SynchronousOnlyOperation`을 낸다). 누락을
  알리려면 모델을 넘겨라. 행이 없는 모델은 찾은 행을 캐시한 뒤 `ContentType.DoesNotExist`를 낸다.
  헬퍼는 행을 만들지 않는다(Django 자신의 조회는 만든다). `migrate`를 실행하라.
- 인스턴스를 넘겨도 그 인스턴스를 읽어 온 별칭이 채워지지는 않는다. `using=instance._state.db`를
  넘겨라.
- `using=None`은 라우터가 ContentType에 고르는 별칭을 채운다. generic relation을 거치는
  조인(`Book.objects.filter(comments__body=...)`)이 Django가 SQL을 만드는 동안 읽는 별칭도 이것이며,
  캐시가 비어 있으면 그 조인은 `CompileOnlyConnectionError`를 낸다.
- 캐시는 프로세스 전역이고 Django는 `ContentType.objects.clear_cache()`(`flush`,
  `TransactionTestCase`, `remove_stale_contenttypes`)에서 비운다. 그 뒤에는 다시 채워라.
- `INSTALLED_APPS`에 `django.contrib.contenttypes`가 있어야 한다(없으면 `ImproperlyConfigured`).
  `import asyncopation`은 그것을 import하지 않는다.

## Django의 deprecation 경고

일부 경고는 호출한 줄이 아니라 Asyncopation 파일을 가리킨다. 인자 없는 `select_related()`, 컬럼 별칭의 `%`, JSONField
`exact=None`, `fetch_mode`를 받지 않는 `from_db()` 오버라이드가 그렇다. (앞의 두 경우는 직접 정의한 QuerySet이나 매니저
메서드가 deprecated 호출을 하면 올바르게 가리킨다.) 그래서 경고를 켜면(`-W default`, `python -X dev`) 프로세스당 한 번,
`from_db()` 경고는 모델당 한 번만 표시되고, 사용자 모듈로 범위를 정한 `filterwarnings` 규칙은 맞지 않는다. 메시지나
범주로 필터링하고, 호출한 줄이 담긴 트레이스백이 필요하면 `-W error`로 실행한다. 알려진 제한 사항이다
([ADR-0006](../adr/0006-public-api-attachment.md) Decision 2, #84).
