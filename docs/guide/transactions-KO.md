<!-- i18n: source=docs/guide/transactions.md source-sha256=5d48f6ef3cf2 -->
# 동시성과 트랜잭션

트랜잭션 밖에서는 문장마다 풀에서 연결을 따로 빌리므로 `asyncio.gather` 아래의 문장이 병렬로 실행된다. `async_atomic`은 async
버전의 `transaction.atomic`이다([ADR-0011](../adr/0011-async-atomic.md)). 중첩 블록은 savepoint를 쓰고,
`savepoint=False`와 `durable=True`는 Django와 똑같이 동작하며, 예외가 나면 블록이 롤백된다.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, 고정된 연결 하나
        ...  # aq() / aobjects의 읽기는 블록이 쓴 것을 본다
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # 동기 또는 async callable. 반드시 await한다


@async_atomic  # 또는 @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

블록은 `aq()` / `aobjects`의 읽기, 쓰기(`asave(obj)`, `acreate()`, `aupdate()` 등), 삭제, 커밋 훅을 묶는다. 데이터베이스마다
독립된 블록을 갖는다. `@async_atomic`은 코루틴 함수만 데코레이트하며(아니면 `TypeError`), 호출할 때마다 별개의 블록이다.

## Django 자체 메서드는 블록에 들어가지 않는다

> **주의.** `obj.asave()`, `obj.adelete()`, 그리고 `objects`와 related manager의 `a*` 메서드(`book.tags.aadd()`, `aset()`,
> `aremove()`, `aclear()`)는 Django의 것이다. 스레드에서 Django 자체 연결로 실행되고 따로 커밋되며, `async_atomic` 블록
> 안에서도 아무 예외를 내지 않는다.

| 블록 안에서 | 블록이 롤백되면 |
|---|---|
| `await asave(obj)`, `await Tag.aobjects.acreate(...)` | 행이 사라진다 |
| `await obj.asave()`, `await Tag.objects.acreate(...)`, `await book.tags.aadd(tag)` | **행이 남는다** |
| `await adelete(obj)`, `await aq(qs).adelete()` | 행이 돌아온다 |
| `await obj.adelete()`, `await qs.adelete()`, `await book.tags.aremove(tag)` | **행이 지워진 채로 남는다** |

- **끝없이 기다릴 수 있다.** 같은 행에 `await asave(obj)`와 `await obj.asave()`를 이어 쓰면 블록 자신이 잡은 락을 기다린다.
  PostgreSQL에는 기본 제한이 없고, MySQL과 MariaDB는 50초 뒤에 포기한다.
- **블록이 쓴 것을 보지 못한다.** 블록도 그 결과를 다른 클라이언트가 쓴 것으로만 본다.
- Django의 연결을 쓰는 다른 코드도 모두 같다. `sync_to_async` 헬퍼, 동기 시그널 리시버, 서드파티 코드가 그렇다.
- **다대다 쓰기**는 아직 대신할 것이 없다. 블록 안에서는 `through` 모델의 행을 만들고 지운다.
  `await aq(Book.tags.through.objects).acreate(book=book, tag=tag)`,
  `await aq(Book.tags.through.objects.filter(book=book, tag=tag)).adelete()`. `aadd()`와 달리 `m2m_changed`를 보내지 않고, 이미
  있는 쌍이면 `IntegrityError`가 난다.

`asave(obj)`와 `obj.asave()`는 헷갈리기 쉽다. Asyncopation으로 옮기는 코드에서는 찾아보라.

```bash
grep -rnE "\.a(save|delete|create[a-z_]*|update[a-z_]*|bulk_[a-z]+|get_or_create|add|set|remove|clear)\(" --include="*.py" .
```

`aq(...)`, `aobjects`, 모듈(`asyncopation.asave(obj)`)에서 부른 것과 `@asave_override`를 붙인 모델의 `asave()`는 Asyncopation의
것이다. 모델, 매니저, QuerySet에서 부른 나머지는 모두 Django의 것이다.

## 한 번에 한 태스크

블록은 연결 하나를 자기를 연 태스크에 고정한다. 다음 경우 `asyncopation.ConcurrentQueryError`가 난다.

- 다른 태스크가 쓴다. `gather`나 `TaskGroup`의 자식, 블록 안에서 만든 모든 태스크가 그렇다.
- 같은 태스크가, 문장이나 스트림이 아직 진행 중일 때 쓴다.
- 블록이 끝난 뒤에 쓴다.

동시에 실행할 작업은 트랜잭션 밖에서 한다. 이 오류는 `DatabaseError`가 아니라 `RuntimeError`라서 재시도 루프가 삼키지 않는다.

## 커밋한 뒤에: `on_commit`

`await on_commit(fn, using=None, robust=False)`는 가장 바깥 블록이 커밋된 뒤 `fn`을 실행하고, 블록이 없으면 바로 실행한다.

- **반드시 await한다.** `await`가 없으면 아무것도 등록되지 않는다. Python은 코루틴이 await되지 않았다고 경고만 한다.
- 훅은 연결이 풀로 돌아간 뒤 등록한 순서대로 하나씩 실행된다. 결과가 awaitable이면 await한다. 롤백한 savepoint의 훅은
  버려진다.
- 실패한 훅의 예외는 블록 밖으로 나가고(데이터는 이미 커밋됐다) 나머지는 실행되지 않는다. `robust=True`면 그 `Exception`을
  `django.db.backends.base`에 로그로 남기고 다음 훅을 실행한다.
- 훅은 최대 한 번 실행된다. COMMIT 뒤에 취소되면 아직 실행되지 않은 훅은 버려진다.

## 오류와 취소

- **숨긴 실패는 예외가 된다.** 안쪽 `async_atomic(savepoint=False)`가 실패했는데 그 예외를 잡았거나, 문장이 취소됐는데 계속하는
  경우다. 그러면 트랜잭션은 롤백 대상으로 표시되고 쿼리는 Django와 마찬가지로 `TransactionManagementError`를 낸다. 그런
  블록이 예외 없이 끝나면 롤백한 뒤 `TransactionManagementError`를 낸다. **Django는 이때 조용히 롤백한다.** (표시되지 않은
  블록에서 연결이 끊긴 뒤라면 Django의 COMMIT이 대신 실패하고 블록은 그 `OperationalError`로 끝난다.)
- **취소**는 블록을 롤백하고 연결을 돌려주거나 폐기한다. 취소를 삼키는 일은 없다.

## 블록을 쥔 async generator

이런 generator는 순회하는 태스크에서 닫고, 한 태스크에서만 순회한다.

```python
async with contextlib.aclosing(rows_in_a_transaction()) as rows:
    async for row in rows:
        ...
```

- **`break`는 generator를 닫지 않는다.** 자기 블록 안에서 멈춘 채 남으면 바깥 블록은 롤백하고 `RuntimeError`를 낸다. 이벤트
  루프가 다른 태스크에서 정리한 generator는 커밋하지 않고 블록을 떠난다.
- **generator의 블록은 그 본문을 위한 것이다.** generator가 멈춰 있는 동안에는, `async for` 본문에서도, 그 데이터베이스에 대한
  쿼리, 블록, `on_commit`이 `ConcurrentQueryError`를 낸다(동기 Django와 다르다). 거기서 데이터베이스를 쓰려면 루프를 별도의
  `async_atomic()` 블록으로 감싼다. 그러면 generator의 블록은 그 savepoint가 된다.
- **다른 태스크가 실행한 단계**(`create_task(anext(gen))`, 다른 태스크에서 정리되는 fixture)는 `ConcurrentQueryError`를
  낸다.
- **`@asynccontextmanager`**는 블록을 쥘 수 있고 `async with` 본문에서 쓸 수 있다. `yield` 뒤의 코드만 진입한 태스크에서
  실행하면 된다.
- **공유 인스턴스**(여러 요청이 쓰는 모듈 수준의 `async_atomic()`)는 다른 태스크에서 빠져나올 수 없다. 그 태스크의 generator를
  닫는 것도 마찬가지다. `RuntimeError`가 나고, 연결은 블록을 연 태스크가 끝난 뒤 돌아온다.

## 컨텍스트를 공유하는 코루틴

한 시그널의 async 리시버(`Signal.asend`)와 `context=`로 만든 태스크가 해당한다.

- 각자 자기 블록을 유지한다. 그 컨텍스트에서 같은 데이터베이스에 두 번째 블록을 열면 `ConcurrentQueryError`가 난다.
- 컨텍스트를 복사했다가 다시 써 넣는 코드(중첩된 시그널, `sync_to_async`, Django 자체의 `acreate()`나 `aget()`)는 두 가지
  영향을 준다. 그런 await와 다음 쿼리 사이에 만든 태스크는 블록을 물려받지 않는다. 그리고 이미 끝난 블록이 되살아날 수 있다.
  그러면 그 데이터베이스에 대한 다음 쿼리가 `ConcurrentQueryError`를 내며, 트랜잭션 밖에서 실행되는 일은 없다.
- `aq(qs).adelete()`와 `asave()`는 자기가 보낸 시그널을 정리한다. 직접 await한 `Signal.asend`나 Django 자신의 시그널은
  정리되지 않는다. ASGI 핸들러는 요청 전에 `request_started.asend`를 await하므로, 그 리시버가 남긴 블록이 있으면 요청이 직접
  블록을 열 때까지 요청의 쿼리가 예외를 낸다.

그러므로 Asyncopation이 보내지 않는 시그널의 리시버에서는 `async_atomic`을 쓰지 않는다.
