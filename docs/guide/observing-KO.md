<!-- i18n: source=docs/guide/observing.md source-sha256=9e6b6c5590d1 -->
# 쿼리 관찰하기

## 옵저버

`asyncopation.observe(fn)`은 블록이 실행하는 모든 쿼리마다 동기 함수를 호출한다.

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

블록은 현재 태스크와 그 태스크가 시작한 태스크(`gather`의 자식 등)에 적용된다. 블록보다 오래 사는 태스크는 블록이 끝나면 더
보고하지 않는다. 프로세스 전체에는 `asyncopation.connection.add_observer(fn)`과 `remove_observer(fn)`을 쓴다.

문장, 스트림, BEGIN / COMMIT / ROLLBACK마다 이벤트가 두 개 온다. `query_started`는 드라이버 호출 직전에, `query_finished`는
호출이 반환되거나 실패하거나 취소됐을 때(스트림은 닫혔을 때) 온다.

| 필드 | |
|---|---|
| `name` | `query_started` 또는 `query_finished` |
| `alias` | 데이터베이스 |
| `kind` | `query`, 트랜잭션 제어면 `transaction` |
| `sql`, `many` | 플레이스홀더가 든 문장. `execute_many`면 `many` |
| `params` | `observe(fn, params=True)`일 때만. `settings.DEBUG`가 참인 동안에는 모든 옵저버에 |
| `rowcount`, `error` | 결과. `execute_many`는 합계를 보고한다 |
| `queue_time`, `query_time`, `total_time` | 초 단위. 연결을 기다린 시간, 쿼리 시간, 둘의 합 |

- **옵저버는 블로킹하면 안 된다.** 쿼리마다 이벤트 루프에서 실행된다. 파일이나 네트워크에 쓰려면 실행 중인 루프 안에서 만든
  `asyncopation.connection.QueueObserver(maxsize=1000)`을 등록하고, 별도의 태스크에서 `await queue.get()`이나
  `async for`로 읽는다. 가득 차면 새 이벤트는 버려지고 `dropped`에 집계된다.
- 옵저버가 낸 `Exception`은 로그에 남을 뿐 쿼리를 실패시키지 않는다. `BaseException`(취소, `KeyboardInterrupt`,
  `pytest.fail`)은 다른 옵저버들이 이벤트를 받은 뒤 전파된다.
- 드라이버가 스스로 보내는 문장은 보고하지 않는다(MySQL과 MariaDB에서 `DO 0` 상태 갱신, `SET autocommit` 전환,
  `execute_many` 하나를 나눈 문장들).

이유는 [ADR-0005](../adr/0005-instrumentation-hooks.md)에 있다.

## 인터셉터

`asyncopation.intercept(fn)`은 블록의 모든 문장을 Django의 `execute_wrapper`와 같은 모양의 async 함수로 감싼다. 계속하려면
`execute`를 호출하고, 호출하지 않고 결과를 돌려주면 쿼리를 대체한다.

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all" or sql.lstrip().upper().startswith("SELECT"):
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # 모든 쓰기가 아무 행도 바꾸지 않은 척한다


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

`context`는 `{"alias", "method", "pinned"}`이다. 대체한 쿼리는 `fetch_all`이면 행의 리스트를, `execute`와
`execute_many`면 `ExecResult`를 돌려준다. [`raw()`](reading-KO.md#직접-쓴-sql-raw) 쿼리는 `execute`로 실행되며, 대체하려면 결과의 `rows`와 `columns`를 채운다. 프로세스 전체에는 `asyncopation.connection.add_interceptor(fn)`과
`remove_interceptor(fn)`을 쓴다.

- 스트림과 트랜잭션 제어는 가로채지 않는다. 대체된 쿼리도 옵저버에는 원래 SQL로 보인다.
- 인터셉터가 실행되기 전에 연결을 잡으므로, await하는 인터셉터는 그동안 연결을 붙잡는다.
- 인터셉터 자신의 오류는 호출자에게 간다. 트랜잭션 안에서는 드라이버 호출 자체가 실패하지 않은 한 트랜잭션을 깨뜨리지
  않는다.
- 쿼리를 실행하는 인터셉터는 그 쿼리에도 호출된다. 재귀에 주의한다. 트랜잭션 밖에서는 첫 연결을 잡은 채 두 번째 연결을
  쓴다.
