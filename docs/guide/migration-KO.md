<!-- i18n: source=docs/guide/migration.md source-sha256=a9b9133f7e35 -->
# Django 기본 async ORM에서 옮겨오기

Django의 `aget()`, `acreate()`, `asave()`, `async for`는 동기 ORM을 스레드에서(`sync_to_async`), 요청마다 한 번에 하나씩
실행한다. Asyncopation은 같은 QuerySet을 async 드라이버로 실행한다. 모델, 마이그레이션, QuerySet, admin은 그대로이고 두
방식을 함께 쓸 수 있으므로 뷰 하나씩 옮기면 된다.

## 순서

1. 설치하고 ASGI 애플리케이션을 감싼다([설정](setup-KO.md)).
2. 자주 쿼리하는 모델에 `aobjects = AsyncObjects()`를 선언하거나, 이미 있는 QuerySet을 `aq(...)`로 감싼다.
3. 아래 표대로 호출을 바꾼다.
4. 뷰를 실행한다. 로드하지 않은 관계나 필드는 `FieldFetchBlocked`를 내고 메시지가 그 이름을 알려준다.
   `select_related()` / `prefetch_related()`를 붙이거나 [`afetch()`](relations-KO.md)로 로드한다.
5. `transaction.atomic()`을 감싼 `sync_to_async` 헬퍼를 [`async_atomic`](transactions-KO.md)으로 바꾼다.

## 무엇을 바꾸나

| Django | Asyncopation |
|---|---|
| `[b async for b in qs]` | `await aq(qs).alist()` |
| `async for b in qs` | `async for b in aq(qs)` |
| `qs.aiterator()` | `aq(qs).aiterator()`, `contextlib.aclosing`으로 닫는다 |
| `await Book.objects.aget(pk=1)` | `await Book.aobjects.aget(pk=1)` |
| `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()` | `aq(qs)`나 `aobjects`의 같은 이름 |
| `await sync_to_async(lambda: book.author)()` | `await afetch(book, "author")` |
| `await aprefetch_related_objects(books, "tags")` | 그대로. `from asyncopation import aprefetch_related_objects`로 가져온다. QuerySet이 아니라 리스트를 넘긴다 |
| `await Book.objects.acreate(...)` | `await Book.aobjects.acreate(...)` |
| `abulk_create()`, `abulk_update()`, `aupdate()`, `aget_or_create()`, `aupdate_or_create()` | `aq(qs)`나 `aobjects`의 같은 이름 |
| `await book.asave()` | `await asave(book)`. [`AsyncModel`](writing-KO.md#asyncmodel-django의-이름-그대로)이면 그대로 |
| `await qs.adelete()` | `await aq(qs).adelete()` |
| `await book.adelete()` | `await adelete(book)`. `AsyncModel`이면 그대로 |
| `await book.arefresh_from_db(fields=["price"])` | `await arefresh_from_db(book, fields=["price"])`. `AsyncModel`이면 그대로 |
| `async for book in Book.objects.raw(sql)` | `async for book in aq(Book.objects).raw(sql)` |
| `await author.books.acreate(...)` | `await aq(author.books).acreate(...)` |
| `await book.tags.aadd(tag)`, `aset()`, `aremove()`, `aclear()` | `aq(book.tags)`의 같은 이름 |
| `transaction.atomic()`을 감싼 `sync_to_async` | `async with async_atomic():` |
| `transaction.on_commit(fn)` | `await on_commit(fn)` |
| `CaptureQueriesContext`, `assertNumQueries` | [`capture_queries()`, `assert_num_queries()`](testing-KO.md) |

**`objects`의 메서드는 여전히 스레드에서 실행된다.** `await Book.objects.aget(pk=1)`은 예외를 내지 않지만 Asyncopation을 쓰지도
않는다. 옮길 때는 `objects`, related manager(`aadd()`, `aset()` 등), 인스턴스의 `a*` 메서드를 찾아 바꾼다. `async_atomic` 블록 안에서는
이들의 쓰기가 `TransactionEscapeError`를 내고 읽기는 경고한다(찾는 방법은
[트랜잭션](transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다)에 있다).

## 다르게 동작하는 것

- **지연 접근은 예외를 낸다.** Asyncopation이 로드한 객체에서 `book.author`는 `SynchronousOnlyOperation`이 아니라
  `FieldFetchBlocked`를 내며, 동기 코드에서도 그렇다. 지연 로드에 기대는 코드(템플릿, serializer)에 객체를 넘기려면 관계를
  먼저 로드해야 한다.
- **쿼리가 정말로 동시에 실행된다.** 쿼리 열 개를 `asyncio.gather()`하면 풀의 연결을 최대 열 개 쓴다. Django는 연결 하나에서
  차례로 실행한다. 풀 크기를 그에 맞춘다([설정](setup-KO.md)).
- **Django의 연결은 다른 세션이다.** `transaction.atomic()`이 쓰고 커밋하지 않은 것은 Asyncopation에 보이지 않고, 반대도
  마찬가지다. 한 작업 단위에서 둘을 섞지 않는다. `async_atomic` 블록 안의 동기 시그널 리시버, `sync_to_async` 헬퍼, 서드파티
  코드는 그 트랜잭션 밖에서 동작하므로, [허용하지](transactions-KO.md#일부러-블록을-벗어나기) 않으면 거기서의 쓰기는
  `TransactionEscapeError`를 낸다.
- **실패를 숨긴 블록은 예외를 낸다.** Django가 조용히 롤백하는 곳에서 `async_atomic`은
  `TransactionManagementError`를 낸다([트랜잭션](transactions-KO.md)).
- **직접 정의한 `save()`, `delete()`, QuerySet과 매니저의 메서드**는 동기 코드다. 이것을 건너뛰게 되는 호출은 async 버전이 무엇인지 알려줄
  때까지(`@async_override`) 거부된다. `acount()` 같은 읽기도 마찬가지다. 쿼리하는 함수를 쓰는 `on_delete=SET(함수)`에는 `@async_version_of`가 필요하다([쓰기](writing-KO.md)).
- **테스트.** Django의 `TestCase`는 테스트를 Django 연결의 트랜잭션으로 감싼다. 테스트가 거기서 만든 데이터는 Asyncopation에
  보이지 않고, Asyncopation이 쓴 것은 롤백되지 않는다. `RollbackTestCase`를 쓰고 행은 `aobjects`로 만든다([테스트](testing-KO.md)).
  Django ORM으로 만든 팩토리를 쓰는 테스트는 `TransactionTestCase`를 계속 쓴다.

## Django에 남는 것

마이그레이션, admin, 폼, 동기 뷰는 계속 Django의 연결을 쓰며, async 코드에서
부르면 스레드에서 실행된다. 세션과 인증(`request.auser()`, `aauthenticate()`)도 Asyncopation의 [세션 엔진](sessions-KO.md)과 [인증 백엔드](authentication-KO.md)를 고르기 전까지는 그렇다. Asyncopation과 함께 써도 안전하다. `ATOMIC_REQUESTS`는 Django에서도 async 뷰와 함께 쓸 수 없으니
뷰에 `@async_atomic`을 붙인다.

## 알려진 제한

- 데이터베이스: PostgreSQL, MySQL, MariaDB, Oracle. SQLite는 지원하지 않는다. Oracle은 python-oracledb의 Thin 모드에서만 되고
  [다른 점](oracle-KO.md#oracle에서-다른-점)이 있다.
- Django 6.1만 지원한다. ORM 내부를 쓰므로 Django 마이너 버전마다 새 릴리스가 필요하다.
- ASGI(또는 [django-bolt](api-frameworks-KO.md#django-bolt)의 서버)만 지원한다. 풀은 이벤트 루프에 속하는데, WSGI에서는 async 뷰마다 자기 루프에서 실행된다.
- async 버전이 사용자의 코드를 건너뛰게 되므로 `NotImplementedError`로 거부하는 것:
  [async 버전을 선언](writing-KO.md#메서드를-오버라이드한-queryset과-매니저-클래스)하지 않은 `save()`, `delete()`, QuerySet과 매니저 클래스의 읽기·쓰기 메서드의 오버라이드, 내부 단계 `_insert()`, `_batched_insert()`, `_raw_delete()`, `_earliest()`의
  오버라이드, 직접 만든 관계 디스크립터.
- 오류 없이 호출되지 않는 것: **매니저** 클래스에서 오버라이드한 `count()` 같은 읽기 메서드와 `iterator()`. Django의 `acount()`와 `aiterator()`도 이것을 호출하지
  않는다. `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()`, `__aiter__()`의 오버라이드([상당수는 `manage.py check`가 알려 준다](reading-KO.md#읽는-동안-행을-바꾸는-클래스)), QuerySet 인스턴스에 직접 붙인 메서드, 패키지가 Django의 `QuerySet` 클래스 자체를 패치한 메서드도 쿼리로 읽은 행에 대해 호출되지 않는데, 이것은 **Django라면 호출한다**. 쓰고 있는 패키지에 있는지 확인한다. `get_queryset()`과 직접 만든 체이닝 메서드는 적용된다.
- 직접 만든 `on_delete` 핸들러는 기록하는 collector를 받으며, 거기에는 [Django 메서드의 일부](writing-KO.md#삭제에서-실행되는-직접-만든-코드)만 있다.
- MySQL과 MariaDB에서 취소된 문장은 `kill_on_cancel`을 켜지 않으면 서버에서 계속 실행된다([MySQL](mysql-KO.md)). Oracle에서는 락을 기다리는 문장이 계속된다([Oracle](oracle-KO.md#취소된-문장)).
- **MySQL과 MariaDB의 로그인 제한 시간.** `OPTIONS["connect_timeout"]`은 `setup()`(과 첫 쿼리)의 `init_command`와 프로브
  쿼리도 제한한다. 제한보다 느린 `init_command`는 Django의 `connect_timeout`이 덮지 않는 곳에서도 `OperationalError` 2013으로
  실패한다([MySQL](mysql-KO.md#드라이버와-옵션)).
- Django의 deprecation 경고가 호출한 파일이 아니라 Asyncopation의 파일을 가리킬 수 있다([읽기](reading-KO.md)).
- 비밀번호가 바뀌는 경우: `DATABASES[alias]["ASYNCOPATION"]["password"]`는 Asyncopation의 연결에 쓸 async 함수를 받는다.
  Django 자체 연결에는 `ENGINE`의 백엔드 서브클래스와 `ASYNCOPATION["engine"]`이 필요하다. django-iam-dbauth처럼
  `OPTIONS`에서 자기 키를 읽는 패키지는 같은 별칭에서 쓸 수 없으며, IAM 예제는 실제
  RDS 인스턴스로 시험하지 않았다([설정](setup-KO.md#함수에서-비밀번호를-받기)).
