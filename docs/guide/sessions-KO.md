<!-- i18n: source=docs/guide/sessions.md source-sha256=e41271772821 -->
# 세션

Django의 데이터베이스 세션(`django.contrib.sessions.backends.db`)은 Django ORM으로 읽고 쓴다. 그래서 이 세션을 쓰는 async 뷰에는 다른 쿼리가 모두 Asyncopation에서
실행되더라도 스레드와 두 번째 데이터베이스 연결이 필요하다. 이 엔진은 세션을 Asyncopation의 연결에서 처리한다.

```python
# settings.py
SESSION_ENGINE = "asyncopation.sessions.db"
```

```python
async def add_to_cart(request, pk):
    cart = await request.session.aget("cart", [])
    await request.session.aset("cart", [*cart, pk])
    return JsonResponse({"items": len(cart) + 1})
```

`INSTALLED_APPS`의 `"django.contrib.sessions"`와 `MIDDLEWARE`의 Django `SessionMiddleware`는 그대로 둔다. 테이블, 행, 쿠키가 모두 Django의 것이므로 기존 세션이
그대로 이어지고, 언제든 Django의 엔진으로 돌아갈 수 있다. 동기 뷰와 admin은 전처럼 Django의 연결에서 세션을 읽는다.

[`asyncopation.asgi.get_asgi_application()`](setup-KO.md#구성)을 쓰면 바뀐 세션을 요청이 끝날 때 스레드 없이 저장한다. 동기 뷰 다음에도 그렇다. 다만 [프로젝트의 코드](#세션을-스레드에서-저장하는-경우)가
끼어들면 스레드에서 저장한다. Django의 핸들러에서도 엔진은
동작하지만, 이 저장은 스레드에서 Django의 연결로 실행된다.

## 알아둘 점

- async 뷰에서는 **`a`가 붙은 메서드를 쓴다**: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]`는 세션을 로드해야
  할 때 `SynchronousOnlyOperation`을 낸다. Django의 엔진도 같다.
- **블록 안에서 `await request.session.asave()`가 쓴 내용은 그 블록에 속한다.** 하지만 롤백해도 `request.session`은 바뀌지 않는다. 변경한 내용이 그대로 남아, `aset()`으로 바꾼 것처럼
  요청이 끝날 때 다시 저장된다. 블록 안의 `acycle_key()`나 방문자의 [로그인](authentication-KO.md)으로 세션이 새 키를 받았다면 그 키의 행은 사라졌으므로,
  요청이 끝날 때 저장하면 상태 400으로 응답한다. 둘 다 `transaction.atomic()`을 쓰는 Django의 엔진도 같다.
  [세션을 다시 연다](#롤백한-뒤). `async_atomic()` 블록 안에서는 Django의 엔진이 세션을 저장할 때 `TransactionEscapeError`를 낸다.
- **클라이언트가 연결을 끊으면** 요청이 취소되고, 아직 커밋되지 않은 세션 저장도 함께 취소된다. 그때 행에는 이전 데이터가 남는다. 스레드에서 하는 저장은 Django의 엔진처럼 끝까지
  실행된다.
- **시그널.** `await request.session.asave()`에서 세션 모델의 리시버는 다른 [`asave()`](writing-KO.md)에서처럼 실행된다.
  - `pre_save`와 `post_save`의 동기 리시버는 Django의 연결에서, 저장의 트랜잭션 밖에서 실행된다. Django ORM으로 쓰면 `TransactionEscapeError`를 내고, Django의
    `on_commit()`은 세션을 기다리지 않는다. 같은 데이터베이스를 Asyncopation으로 쿼리하는 async 리시버는 `ConcurrentQueryError`를 낸다.
  - `pre_init`과 `post_init`은 그 트랜잭션보다 먼저, 인스턴스를 만들 때 보내며, 세션을 읽거나 지울 때도 보낸다. 동기 리시버는 이벤트 루프에서 실행되므로 Django ORM으로 쿼리하면
    `SynchronousOnlyOperation`을 낸다. async 리시버가 있으면 `NotImplementedError`를 낸다. 그런 프로젝트는 Django의 엔진을 쓴다.
- **메시지와 `CSRF_USE_SESSIONS`**는 여전히 스레드에서 Django의 연결로 세션을 쓴다.
- `await request.auser()`는 사용자가 [Asyncopation의 인증 백엔드](authentication-KO.md)로 로그인했어야 우리 연결로 읽는다. 아니면 Django ORM으로 읽는다.
- `manage.py clearsessions`는 전과 같이 동작한다. async 코드에서는 `await SessionStore.aclear_expired()`를 쓴다.
- Django의 `cached_db` 엔진은 그대로다.
- 스토어를 바꾸려면 서브클래스를 만든다. 우리 스토어나 Django 스토어의 메서드를 패치하지 않는다. 패치한 `save()`를 `asave()`는 부르지 않는다.

## 롤백한 뒤

저장되어 있는 세션으로 돌아가려면 세션을 다시 연다. 이때 되돌아오는 것은 세션의 데이터와 키뿐이다. 블록 안에서 로그인했다면 `request.user`와 `request.auser()`는 여전히 로그인한
사용자를 돌려준다. 블록 전에 바꾸고 저장하지 않은 내용도 사라지므로, 그런 변경은 블록 전에
`await request.session.asave()`로 저장한다.

```python
key = request.session.session_key
try:
    async with async_atomic():
        await request.session.acycle_key()
        await place_order(request)
except OutOfStock:
    request.session = type(request.session)(key)
    request.session.accessed = True  # 응답이 세션에 따라 달라질 수 있다: `Vary: Cookie`
```

## 세션을 스레드에서 저장하는 경우

모든 부분이 Django의 것인 세션만 스레드 없이 저장한다. 프로젝트에 다음이 있으면 Django의 엔진처럼 스레드에서 저장한다.

- 직접 만든 세션 엔진(이 엔진의 서브클래스 포함), 세션 모델, 또는 Django의 `Session`에 직접 붙인 매니저
- Django의 기본값이 아닌 `SESSION_SERIALIZER`
- 세션 모델에 대한 `pre_save`, `post_save`, `pre_init`, `post_init`의 리시버(모든 모델에 연결한 리시버 포함)
- 추적 도구처럼 `SessionMiddleware.process_response`를 바꿔 넣는 패키지

이 엔진이나 그 서브클래스를 쓰면 이때도 뷰에서 세션을 읽는 것과 `await request.session.asave()`는 Asyncopation의 연결에서 실행된다. 직접 만든 시리얼라이저는 Django의 async 메서드에서처럼 이벤트 루프에서
실행된다. 데이터베이스를 쿼리하는 등의 이유로 `loads()`가 실패하면 세션은 비어 있게 되고, `asave()`는 그대로 저장한다.

## 직접 만드는 세션 엔진

동기 메서드를 오버라이드하는 서브클래스는 async 메서드도 함께 정의해야 한다.

```python
# shop/sessions.py, SESSION_ENGINE = "shop.sessions"
from asyncopation.sessions.db import SessionStore as DatabaseSession


class SessionStore(DatabaseSession):
    @classmethod
    def get_model_class(cls):
        from shop.models import ShopSession

        return ShopSession

    def create_model_instance(self, data):
        return self.with_account(super().create_model_instance(data), data)

    async def acreate_model_instance(self, data):
        return self.with_account(await super().acreate_model_instance(data), data)

    def with_account(self, obj, data):
        obj.account_id = data.get("_auth_user_id")
        return obj
```

요청이 끝날 때는 동기 메서드가 [스레드에서](#세션을-스레드에서-저장하는-경우) 세션을 저장한다.
async 메서드는 `await request.session.asave()`와 세션을 읽을 때 쓰인다. 읽기는 모델 매니저의 QuerySet에서 시작하므로 매니저 자체의 `get()`은 호출되지 않는다. QuerySet 클래스에
정의한다([방법](reading-KO.md#count나-get을-오버라이드한-queryset-클래스)).

`create_model_instance()`와 그 async 메서드는 다른 클래스가 아니라 `self.model`의 인스턴스를 돌려줘야 한다.

`await request.session.asave()`는 Django에서처럼 동기 메서드를 쓰지 않는다. [`asave()`](writing-KO.md#save를-오버라이드한-모델) 없이 `save()`를 오버라이드했거나 `save_base()`처럼 그 안의
단계를 오버라이드한 모델은 거부한다.

## 테스트에서

`RollbackTestCase`는 세션도 롤백한다. `self.async_client`는 요청의 세션을 테스트의 트랜잭션에서 저장한다. `rolled_back()`에서는 `asyncopation.testing.AsyncClient`를
쓴다. Django의 클라이언트는 Django의 연결로 저장하므로 거기서 `TransactionEscapeError`를 낸다([테스트](testing-KO.md)).
[직접 만든 엔진](#직접-만드는-세션-엔진), 모델, 시리얼라이저, 리시버가 있어도 여기서는 스레드가 아니라 async 메서드로 저장한다. 다음은 동작하지 않는다.

- **동기 코드가 저장된 세션을 처음 로드하거나 삭제하면** `TransactionEscapeError`를 낸다. Django의 연결에서는 테스트의 세션이 보이지 않기 때문이다. 동기 뷰, 세션에 저장하는 메시지, `CSRF_USE_SESSIONS`, `flush()`가 그렇다.
  `await request.session.aget("cart")`처럼 async 코드가 먼저 세션을 로드하면 동기 코드는 그 내용을 읽고 바꿀 수 있다.
  아직 세션이 없는 방문자는 문제가 없다. 동기 코드가 새 세션을 시작할 수 있고, 그 세션은 async 메서드로 저장된다.
- 엔진이 동기 메서드를 오버라이드하면서 async 메서드를 함께 정의하지 않았거나 `encode()`처럼 async로 된 짝이 없는 것을 오버라이드했다면, 세션을 저장할 때 `TransactionEscapeError`를 낸다.
  `SessionMiddleware.process_response`를 바꿔 넣는 패키지도 그렇다.
- `pre_init`이나 `post_init`의 async 리시버가 있으면 `NotImplementedError`를 낸다.
- 직접 만든 시리얼라이저는 이벤트 루프에서 실행된다. `loads()`에 스레드가 필요하면 세션은 비어 있게 되고, 저장하면 그대로 저장된다.

**이 엔진과 async 뷰를 Django의 `TestCase`로 테스트할 수는 없다.** `self.client.force_login(user)`나 `self.client.session`이 저장한 세션은 Django 연결의 열린 트랜잭션에
있다. async 뷰는 우리 연결에서 세션을 읽으므로 찾지 못하고, 사용자는 익명이 된다. `asyncopation.configure()`를 부르기 전이면 뷰가 `ImproperlyConfigured`를 낸다.

**로그인이 있는 테스트**에는 [`RollbackTestCase`](authentication-KO.md#테스트에서)를 쓴다. 또는 `TransactionTestCase`와 `asyncopation.configure()`, `await self.async_client.aforce_login(user)`, [테스트 페이지](testing-KO.md#transactiontestcase와-함께)의 `pools()`를
쓰거나, 테스트 설정에서 Django의 엔진을 그대로 쓴다. 동기 `self.client`를 쓰면 뷰가 연 풀을 닫는 곳이 없어서 PostgreSQL이 테스트 데이터베이스 삭제를 거부한다.
