<!-- i18n: source=docs/guide/testing.md source-sha256=087f42ba261c -->
# 테스트

## 롤백하는 테스트

Asyncopation은 자기 연결을 쓰므로 Django의 `TestCase`와 함께 쓸 수 없다. 테스트가 Django 연결로 만든 행은 커밋되지 않아서 Asyncopation에
보이지 않고, Asyncopation이 쓴 행은 커밋되어 남는다. 대신 `RollbackTestCase`를 쓴다.

```python
from asyncopation.testing import RollbackTestCase


class RenameTests(RollbackTestCase):
    async def asyncSetUp(self):
        self.book = await Book.aobjects.acreate(title="old")

    async def test_the_new_title_is_saved(self):
        await rename(self.book.pk, "new")
        self.assertEqual((await Book.aobjects.aget()).title, "new")
```

`asyncSetUp()`, 테스트, `asyncTearDown()`이 한 트랜잭션에서 돌고, 끝나면 롤백된다. Django의 테스트 러너(`--parallel` 포함)와 pytest-django에서
모두 동작한다.

> [!IMPORTANT]
> **테스트 데이터는 `asyncSetUp()`에서 Asyncopation으로 만든다.** Django의 연결은 다른 세션이다. 그래서 Django ORM으로 만든 팩토리(factory_boy),
> `setUpTestData()`, `fixtures`, `Book.objects.create()`는 `TransactionEscapeError`를 낸다. 거기서 만든 행은 테스트에 보이지 않기 때문이다. 이것들이
> 필요한 테스트는 [`TransactionTestCase`](#transactiontestcase와-함께)를 계속 쓴다. `setUp()`이나 `tearDown()`에서 `async_to_sync()`로 Asyncopation 쿼리를
> 실행하면 `RuntimeError`가 난다. 트랜잭션은 `asyncSetUp()`부터 `asyncTearDown()`까지만 열려 있기 때문이다.

테스트 대상 코드는 프로덕션에서와 같이 동작한다. `async_atomic(durable=True)`를 쓸 수 있고, `on_commit()` 훅은 가장 바깥 블록이 끝날 때
실행되며(`captureOnCommitCallbacks()`가 필요 없다), `AsyncClient`로 보낸 요청은 테스트가 만든 행을 본다. [세션](sessions-KO.md#테스트에서)을 쓰는 요청은 `self.async_client`나
`asyncopation.testing.AsyncClient`로 보낸다. 몇 가지는 다르다.

- **모든 태스크가 연결 하나를 같이 쓴다.** `gather()`의 쿼리는 하나씩 차례로 돌기 때문에, 두 연결 사이의 경쟁 상태나 데드락은 테스트에 드러나지 않는다.
  블록 안에서 연결이 필요한 다른 태스크를 기다리면 5초 뒤에 `RuntimeError`가 난다(클래스의 `rollback_timeout`이나 `rolled_back(timeout=...)`로 바꾼다).
- **취소된 문장은 테스트를 오류로 끝낸다.** 연결을 잃기 때문이다. 쿼리를 감싼 `asyncio.timeout()`이 그 예다.
- **스스로 커밋하는 것도 테스트를 끝낸다.** MySQL, MariaDB, Oracle의 `CREATE TABLE`, `TRUNCATE` 등과, raw SQL의 `COMMIT`이다.
  데이터베이스에 행이 남았을 수 있으면 오류가 그렇게 알려 준다.
- **스트림은 열 때 끝까지 읽는다.**
- **백그라운드 태스크는 테스트와 함께 끝난다.** 아직 도는 태스크는 `RollbackTestCase`가 취소한다. `rolled_back()`에서는 테스트가 끝날 때 쿼리 중인 태스크가
  있으면 오류다. 테스트 안에서 기다리거나 취소한다.
- 테스트 메서드는 모두 `async`다. 동기 코드는 Django의 `TestCase`에서 테스트한다.
- 테스트는 `databases`에 적은 데이터베이스를 쓴다. 기본값은 `"default"` 하나다. 다른 데이터베이스에 쿼리하면 예외가 난다.

자세한 내용은 [ADR-0025](../adr/0025-test-rollback.md)에 있다.

### pytest 픽스처와 함께

`rolled_back()`은 같은 일을 하는 컨텍스트 매니저다. 들어간 태스크와 나오는 태스크가 달라도 되므로 픽스처가 쥐고 있을 수 있다.

```python
# conftest.py
import asyncopation
import pytest
import pytest_asyncio
from asyncopation.testing import rolled_back


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):  # pytest-django가 테스트 데이터베이스를 만든 뒤
    asyncopation.configure()


@pytest_asyncio.fixture
async def rollback(db):
    async with rolled_back():
        yield


@pytest_asyncio.fixture
async def book(rollback):
    return await Book.aobjects.acreate(title="old")
```

anyio에서는 `@pytest_asyncio.fixture` 대신 `@pytest.fixture`를 쓰고 테스트에 `@pytest.mark.anyio`를 붙인다. Asyncopation은 asyncio에서만 돌아가므로
백엔드로 asyncio를 고른다.

```python
@pytest.fixture
def anyio_backend():
    return "asyncio"
```

데이터베이스가 여럿이면 이름을 두 곳에 적는다. 픽스처에는 `rolled_back("default", "reports")`, 테스트에는
`@pytest.mark.django_db(databases=["default", "reports"])`를 쓴다. `db` 픽스처만 쓰면 `default`의 테스트 데이터베이스만 만들어지고, 나머지는 실제
데이터베이스에 연결된다.

## 테스트 데이터베이스

- **테스트 러너는** `AppConfig.ready()`가 `DATABASES`를 읽은 뒤에 데이터베이스 이름을 바꾼다. `RollbackTestCase`는 이것을 알아서 처리한다. 그 밖에는
  테스트 데이터베이스가 만들어진 뒤, 예를 들어 위와 같은 세션 픽스처에서 `asyncopation.configure()`를 한 번 호출한다. 그 전에 드라이버를
  열면 실제 데이터베이스에 연결하는 대신 `ImproperlyConfigured`로 실패한다.
- **풀은 그것을 연 이벤트 루프에 속한다.** 테스트마다 루프가 따로 있으면 테스트 끝에 `await asyncopation.close()`로 풀을 닫는다.
  다음 쿼리가 다시 연다. 이것도 `RollbackTestCase`는 알아서 한다.

### `TransactionTestCase`와 함께

Django ORM으로 만든 팩토리를 쓰는 테스트나, 실제 세션이 둘 필요한 테스트(행 잠금, 데드락)에 쓴다. Django가 테스트마다 테이블을 비우므로 더 느리다.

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

pytest-django에서는 같은 것을 픽스처로 쓴다.

```python
# conftest.py
import asyncopation
import pytest_asyncio


@pytest_asyncio.fixture
async def pools(transactional_db):  # 테스트가 끝나면 테이블을 비운다
    await asyncopation.setup()
    yield
    await asyncopation.close()
```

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
