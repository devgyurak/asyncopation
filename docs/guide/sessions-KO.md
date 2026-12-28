<!-- i18n: source=docs/guide/sessions.md source-sha256=8cca334ba55a -->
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

[`asyncopation.asgi.get_asgi_application()`](setup-KO.md#구성)을 쓰면 바뀐 세션을 요청이 끝날 때 스레드 없이 저장한다. 동기 뷰 다음에도 그렇다. Django의 핸들러에서도 엔진은
동작하지만, 이 저장은 스레드에서 Django의 연결로 실행된다.

## 알아둘 점

- async 뷰에서는 **`a`가 붙은 메서드를 쓴다**: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]`는 세션을 로드해야
  할 때 `SynchronousOnlyOperation`을 낸다. Django의 엔진도 같다.
- **블록 안에서 저장한 세션은 그 블록에 속한다.** `acycle_key()`, `asave()`, 로그인이 들어 있는 `async_atomic()` 블록이 롤백되면 행은 사라지지만
  `request.session`에는 키가 남아 있다. 그러면 요청이 끝날 때 세션을 저장하다가 상태 400으로 응답한다. Django의 엔진도 같다. 이렇게 롤백한 뒤에는
  `await request.session.aflush()`를 호출한다.
- **클라이언트가 연결을 끊으면** 요청이 취소되고 세션 저장도 함께 취소된다. 행에는 이전 데이터가 남는다.
- **메시지와 `CSRF_USE_SESSIONS`**는 여전히 스레드에서 Django의 연결로 세션을 쓴다.
- `await request.auser()`는 여전히 Django ORM으로 사용자를 읽는다.
- `manage.py clearsessions`는 전과 같이 동작한다. async 코드에서는 `await SessionStore.aclear_expired()`를 쓴다.
- Django의 `cached_db` 엔진은 그대로다.
- 스토어를 바꾸려면 서브클래스를 만든다. 우리 스토어나 Django 스토어의 메서드를 패치하지 않는다. 패치한 `save()`를 `asave()`는 부르지 않는다.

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

async 메서드가 없거나, 상속 목록에서 우리 클래스 뒤에 있는 클래스에 `save()`처럼 우리 클래스가 async로 대신하는 동기 메서드가 있으면 요청이 끝날 때 스레드에서 동기 메서드로 저장하므로, 직접 작성한 코드가 빠지지 않는다. 모델이 [`asave()`](writing-KO.md#save를-오버라이드한-모델) 없이
`save()`를 오버라이드할 때도 그렇다. `await request.session.asave()`는 Django에서처럼 동기 메서드를 쓰지 않으며, 그런 모델은 거부한다.

## 테스트에서

`RollbackTestCase`는 세션도 롤백한다. `self.async_client`는 요청의 세션을 테스트의 트랜잭션에서 저장한다. `rolled_back()`에서는 `asyncopation.testing.AsyncClient`를
쓴다. Django의 클라이언트는 Django의 연결로 저장하므로 거기서 `TransactionEscapeError`를 낸다([테스트](testing-KO.md)).

**이 엔진과 async 뷰를 Django의 `TestCase`로 테스트할 수는 없다.** `self.client.force_login(user)`나 `self.client.session`이 저장한 세션은 Django 연결의 열린 트랜잭션에
있다. async 뷰는 우리 연결에서 세션을 읽으므로 찾지 못하고, 사용자는 익명이 된다. `asyncopation.configure()`를 부르기 전이면 뷰가 `ImproperlyConfigured`를 낸다.

**로그인이 있는 테스트**에는 `TransactionTestCase`와 `asyncopation.configure()`, `await self.async_client.aforce_login(user)`, [테스트 페이지](testing-KO.md#transactiontestcase와-함께)의 `pools()`를
쓰거나, 테스트 설정에서 Django의 엔진을 그대로 쓴다. 동기 `self.client`를 쓰면 뷰가 연 풀을 닫는 곳이 없어서 PostgreSQL이 테스트 데이터베이스 삭제를 거부한다.
`RollbackTestCase`에서는 테스트 클라이언트의 로그인이 Django의 연결에 쓰기 때문에 `TransactionEscapeError`를 낸다.
