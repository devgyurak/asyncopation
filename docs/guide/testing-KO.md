<!-- i18n: source=docs/guide/testing.md source-sha256=04b54b006c93 -->
# 테스트

## 테스트 데이터베이스와 트랜잭션

Asyncopation은 자기 연결을 쓰므로 Django 테스트의 습관 두 가지가 통하지 않는다.

- **Django의 `TestCase`**는 테스트마다 Django 연결의 트랜잭션으로 감싼다. 테스트가 거기서 만든 행은 커밋되지 않으므로
  Asyncopation에 보이지 않고, Asyncopation이 쓴 행은 커밋되어 남는다. `TransactionTestCase`(pytest-django에서는
  `@pytest.mark.django_db(transaction=True)`)를 쓰거나, 전체 실행에 한 번 커밋해 두고 읽기만 하는 데이터를 쓴다.
  예제는 [아래](#django-테스트-케이스)에 있다.
- **테스트 러너는** `AppConfig.ready()`가 `DATABASES`를 읽은 뒤에 데이터베이스 이름을 바꾼다. 테스트 데이터베이스가 만들어진
  뒤, 예를 들어 `setup_databases()` 직후의 세션 픽스처에서 `asyncopation.configure()`를 한 번 호출한다. 그 전에 드라이버를
  열면 실제 데이터베이스에 연결하는 대신 `ImproperlyConfigured`로 실패한다.

풀은 그것을 연 이벤트 루프에 속한다. 테스트마다 루프가 따로 있으면 테스트 끝에 `await asyncopation.close()`로 풀을 닫는다.
다음 쿼리가 다시 연다.

### Django 테스트 케이스

```python
import contextlib

import asyncopation
from django.test import TransactionTestCase


@contextlib.asynccontextmanager
async def pools():
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()  # async 테스트마다 이벤트 루프가 따로 있다


class RenameTests(TransactionTestCase):
    def setUp(self):  # 여기에는 setUpTestData()가 없다
        asyncopation.configure()  # 이제 테스트 데이터베이스의 이름이 정해졌다
        self.book = Book.objects.create(title="old")

    async def test_the_new_title_is_saved(self):
        async with pools():
            await rename(self.book.pk, "new")
            self.assertEqual((await Book.aobjects.aget()).title, "new")
```

Django는 테스트마다 테이블을 비우므로 `TestCase`의 롤백보다 느리다. Asyncopation의 코드만 호출하는 테스트는 테스트 본문에서
스스로 롤백할 수 있다.

```python
import contextlib

from asyncopation import async_atomic


class Undo(Exception): ...


async def test_the_new_title_is_saved():
    with contextlib.suppress(Undo):
        async with async_atomic():
            await rename(1, "new")
            assert (await Book.aobjects.aget(pk=1)).title == "new"
            raise Undo
```

픽스처나 `asyncSetUp()`에서는 안 된다. 블록은 자기를 연 태스크의 것이다. 이때 테스트 대상 코드는 savepoint 안에서 돌기 때문에
`on_commit` 훅이 실행되지 않고, `durable=True`는 예외를 내며,
[Django 자체 메서드](transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다)로 쓰면 예외가 난다.

### pytest-django와 함께

```python
# conftest.py
import asyncopation
import pytest
import pytest_asyncio


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):  # pytest-django가 테스트 데이터베이스를 만든 뒤
    asyncopation.configure()


@pytest_asyncio.fixture
async def pools(transactional_db):  # 테스트가 끝나면 테이블을 비운다
    await asyncopation.setup()
    yield
    await asyncopation.close()
```

async 테스트(`@pytest.mark.asyncio`나 `asyncio_mode = auto`)는 `pools` 픽스처를 받고 행은 `aobjects`로 만든다.

## 쿼리 수 세기

`asyncopation.testing.capture_queries()`와 `assert_num_queries(n)`은 Django의 `CaptureQueriesContext`와
`assertNumQueries`에 대응하는 async 버전이며, 옵저버 위에 구축되어 있다. 둘 다 `with`와 `async with`로
쓸 수 있다. Django 6.1이 세는 것을 그대로 센다: 모든 문장과 스트림, 모든 SAVEPOINT / RELEASE SAVEPOINT /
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

- 범위는 연결이 아니라 블록의 태스크 트리다. `gather` 자식의 쿼리도 캡처되며, 자식 안에서 연 캡처는
  그 자식의 쿼리만 본다. 코루틴들이 공유하는 컨텍스트(한 시그널의 async 리시버)에서는 캡처가 다른
  코루틴의 쿼리도 본다.
- asyncopation이 실행하는 쿼리만 캡처된다. 동기 ORM과 Django 코어 async(일반 QuerySet의 `aget()`은
  스레드에서 동기 ORM을 실행한다)는 캡처되지 않는다.
- `sql`은 플레이스홀더가 남아 있는 문장이고, 트랜잭션 제어에는 설명용 텍스트(`SAVEPOINT s1`)가 들어간다.
  Django와 비교할 때는 SQL 텍스트가 아니라 개수를 비교한다.
- `params`는 `params=True`를 넘길 때(또는 `settings.DEBUG`가 참일 때)만 채워지고, 그 밖에는 `None`이다.
- 트랜잭션이 롤백되어야 하는 상태(예: savepoint 없는 중첩 블록에서 오류가 난 뒤의 `TransactionManagementError`)라서
  `async_atomic`이 거부한 문장(또는 스트림 / savepoint 호출)은 세지 않는다. 실행되기 전에 거부되기 때문이다.
  Django는 이런 문장도 기록하므로 `assertNumQueries`는 이를 센다.
- `async_atomic` 안의 문장, 스트림, savepoint 호출이 실행 중에 연결을 잃거나 취소되면 트랜잭션이 깨지고, 서버가
  스스로 롤백한다. 그래서 그 뒤의 COMMIT, ROLLBACK, savepoint 호출은 보내지도 세지도 않으며, 블록 안의 이후
  호출도 거부되고 세지 않는다. 가장 바깥의 COMMIT이나 ROLLBACK이 연결이 끊긴 것을 처음 발견하면 그 호출은
  (실패한) 1개로 센다. Django는 연결이 끊긴 뒤에도 시도하는 ROLLBACK을 세고, 블록이 롤백 대상으로 표시되지
  않은 채 예외 없이 끝나면 COMMIT과 그 뒤의 ROLLBACK을 모두 센다(MySQL / MariaDB에서는 블록 안의 이후 호출과,
  블록이 끝나면서 일어나는 재연결의 설정 문장도 센다). 연결이 끊기기 전에 쿼리를 하나 실행한 블록이라면,
  문장이나 스트림이 끊김을 발견할 때 Django는 PostgreSQL에서 4개(MySQL / MariaDB에서 5개), 여기서는 3개로 세고,
  블록이 그 오류를 잡았으면 5(6)개와 3개, 중첩 블록의 RELEASE SAVEPOINT가 발견하면 5(7)개와 4개, COMMIT이
  발견하면 4(5)개와 3개, ROLLBACK이 발견하면 3(4)개와 3개로 센다.
- MySQL / MariaDB에서 연결을 닫아 트랜잭션을 끝낸 ROLLBACK(스트림이 아직 열려 있던 경우,
  [MySQL / MariaDB](mysql-KO.md) 참고)도 Django처럼 한 번 센다.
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
필요한 결과를 큐에 넣고, 테스트 대상 코드를 실행한 뒤, 실행된 문장 로그를 확인하면 된다.
`Capabilities`와 `ExecResult`도 `asyncopation.testing`에서 다시 내보낸다.
`Capabilities.rollback_discards_open_streams`(기본값 `False`)는 드라이버의 `rollback()`이 스트림이
열린 채로 그것을 읽지 않고 트랜잭션을 끝낸다는 것을 pinned executor에 알린다.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, 문장마다 하나
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

`raw()` 쿼리의 응답에는 컬럼 이름이 필요하다: `ExecResult(rowcount=1, rows=[(1, "a")], columns=("id", "name"))`.
