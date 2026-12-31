<!-- i18n: source=docs/guide/authentication.md source-sha256=9a125bc5420b -->
# 인증

Django는 요청한 사용자와 그 권한을 자체 ORM으로 읽는다. 그래서 이를 쓰는 비동기 뷰에는 스레드와 두 번째 데이터베이스 연결이 필요하고, `async_atomic()` 안에서 로그인하면
`TransactionEscapeError`가 난다. 이 백엔드는 같은 쿼리를 Asyncopation의 연결에서 실행한다.

```python
# settings.py
AUTHENTICATION_BACKENDS = [
    "asyncopation.auth.backends.ModelBackend",
    "django.contrib.auth.backends.ModelBackend",  # 이미 있는 세션용, 아래 참고
]
SESSION_ENGINE = "asyncopation.sessions.db"
```

[세션 엔진](sessions-KO.md)도 함께 설정한다. 요청은 사용자보다 세션을 먼저 읽는다. `INSTALLED_APPS`에는 `"asyncopation"`과 `"django.contrib.auth"`가 있어야 하고,
`MIDDLEWARE`의 Django 미들웨어는 그대로 둔다.

```python
from asyncopation.auth import alogin
from django.contrib.auth import aauthenticate, alogout


async def sign_in(request):
    user = await aauthenticate(
        request, username=request.POST["name"], password=request.POST["password"]
    )
    if user is None:
        return JsonResponse({"error": "wrong name or password"}, status=401)
    await alogin(request, user)
    return JsonResponse({"user": user.username})


async def books_to_edit(request):
    user = await request.auser()
    if not await user.ahas_perm("shop.change_book"):
        raise PermissionDenied
    return JsonResponse({"books": await Book.aobjects.acount()})


async def sign_out(request):
    await alogout(request)
    return JsonResponse({})
```

Asyncopation에서 가져오는 것은 `alogin()`뿐이다. Django의 `alogin()`도 동작하지만 `last_login`을 Django의 연결로 쓴다. 나머지는 모두 Django의 함수이고, 설정에 있는 백엔드를 호출한다.
동기 뷰, `authenticate()`, 관리자 페이지는 전과 똑같이 실행된다.

## 이미 있는 세션

세션에는 로그인할 때 쓴 백엔드의 경로가 들어 있고, Django는 그 백엔드가 `AUTHENTICATION_BACKENDS`에 없으면 사용자를 로그아웃시킨다. 그러니 위처럼 Django의 항목을 우리 것 뒤에 남겨 둔다.
새 로그인은 우리 백엔드를 쓰고, 로그인해 있던 사용자는 그대로 유지된다. 둘 다 있는 동안에는 틀린 비밀번호를 두 번 검사한다. 두 번째 검사는 Django의 백엔드가
스레드에서 Django의 연결로 한다.

나중에 Django의 항목을 지우면, 백엔드를 바꾸기 전에 마지막으로 로그인한 사용자는 로그아웃된다. 세션은 저장할 때마다 수명이 늘어나므로, 언제부터 하나도 남지 않는다고 말할 수 있는 날짜가 없다. 로그아웃시키지 않고
옮기려면 둘 다 있는 동안 미들웨어나 모든 사용자가 들르는 뷰에서 항목을 바꿔 쓴다.

```python
async def move_session(request):
    if (
        await request.session.aget("_auth_user_backend")
        == "django.contrib.auth.backends.ModelBackend"
    ):
        await request.session.aset("_auth_user_backend", "asyncopation.auth.backends.ModelBackend")
```

그때까지 세션은 로그인할 때의 백엔드를 쓴다. Django의 백엔드로 로그인한 사용자의 `await request.auser()`는 여전히 스레드에서 실행된다. 되돌아갈 때도 같다. 우리 항목을 Django의 항목 뒤에 남겨 둔다.

## 알아 둘 점

- **`request.user`가 아니라 `await request.auser()`를 쓴다.** 비동기 뷰에서 `request.user`는 `SynchronousOnlyOperation`을 낸다. `auser()`를 부른 뒤에도 그렇다. 둘의 캐시가 따로이기 때문이다.
- **비밀번호 해시는 스레드에서 계산한다.** 해시 하나에 수백 밀리초의 계산이 필요해서, 그러지 않으면 다른 요청이 모두 기다린다. 그 스레드에서 쿼리는 실행되지 않는다. 오래된 해시를 새로 만드는 일도
  스레드에서 한다. Django는 이때 이벤트 루프를 막는다.
- **블록 안의 `aauthenticate()`** 는 해시를 계산하는 동안 블록의 연결을 붙잡는다. `async_atomic()` 전에 호출한다.
- **`last_login`** 은 `user_logged_in`의 리시버가 모두 끝난 뒤 마지막에 쓴다. 리시버가 예외를 내면 쓰지 않는다. 동기 리시버는 스레드에서 실행되고, 거기서 Django ORM으로 쓰는 것은 열려 있는 블록에
  속하지 않는다. 블록 안이라면 [`TransactionEscapeError`](transactions-KO.md)가 난다.
- **롤백된 블록 안의 로그인**은 취소되지만 `request.session`에는 그 키가 남는다. [세션을 다시 연다](sessions-KO.md#롤백한-뒤).
- **`@login_required`와, 동기 함수를 받은 `@user_passes_test`** 는 비동기 뷰에서도 검사를 스레드에서 호출한다. `@permission_required`는 그렇지 않다. 대신 뷰 안에서 `await request.auser()`로 확인한다.
- **사용자의 외래 키**는 Asyncopation이 읽은 다른 객체와 마찬가지로 접근할 때 자동으로 읽히지 않는다. `await afetch(user, "company")`를 쓴다.
- `RemoteUserBackend`, `with_perm()`, `acreate_user()`는 Django의 것 그대로다. `with_perm()`은 `await aq(backend.with_perm("shop.change_book")).alist()`로 우리 연결에서 실행할 수 있다.

## 직접 만든 사용자 모델이나 백엔드

- 사용자는 `AUTH_USER_MODEL`의 기본 매니저로 찾는다. 매니저에 직접 만든 `aget_by_natural_key()`가 있으면 그것을 부르고, 사용자 모델에 직접 만든 `acheck_password()`가 있어도 그것을 부른다.
  그 메서드가 `super()`를 부르면 오래된 해시를 Django가 이벤트 루프에서 새로 만든다. 모델이 [`AsyncModel`](writing-KO.md#asyncmodel-django의-이름-그대로)이 아니고 직접 만든 `asave()`도 없으면 자체 연결로 저장하므로, 블록 안에서는 `TransactionEscapeError`가 난다. 그런 코드는 [백엔드에 둔다](#비밀번호-검사에-동작-더하기).
- [`asave()`](writing-KO.md#save를-오버라이드한-모델) 없이 `save()`만 오버라이드한 사용자 모델은 `aauthenticate()`와 `alogin()`이 거부한다. 로그인이 사용자를 저장하기 때문이다. `manage.py check`가
  알려 준다(`asyncopation.W003`).
- Django는 `USERNAME_FIELD`가 유일하지 않은 것을 자체 백엔드일 때만 오류로 알린다. 우리 백엔드만 쓰거나 Django의 것과 함께 쓰면 같은 오류(`auth.E003`)가 나오고, Django의 경고(`auth.W004`)도 함께 나온다. 목록에 하위 클래스나 다른 백엔드가 있으면 경고만 나온다.
- `user_can_authenticate()`, `_get_user_permissions()`, `_get_group_permissions()`를 바꾸려면 백엔드의 하위 클래스를 만든다. 뒤의 둘은 QuerySet을 반환한다.
- **사용자를 거부하는 백엔드는 혼자 적는다.** Django는 한 백엔드가 거부하면 다음 백엔드에 묻는다. 그래서 `MembersOnly` 뒤에 `ModelBackend`가 있으면 `MembersOnly`가 거부한 사용자도 로그인된다. 하위 클래스는 경로가
  다르므로, 바꾸기 전 클래스로 로그인한 세션은 끝난다.

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend


class MembersOnly(ModelBackend):
    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and user.is_member
```

### 비밀번호 검사에 동작 더하기

예를 들어 로그인 실패를 세려면 사용자 모델의 `acheck_password()`가 아니라 백엔드 하위 클래스의 `aauthenticate()`를 오버라이드한다. 그러면 해시는 스레드에서 계산되고 Asyncopation의 연결로 저장된다.

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend
from django.contrib.auth import get_user_model
from django.views.decorators.debug import sensitive_variables


class CountsFailures(ModelBackend):
    @sensitive_variables("password")
    async def aauthenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(get_user_model().USERNAME_FIELD)
        user = await super().aauthenticate(request, username=username, password=password, **kwargs)
        if user is None and username is not None and password is not None:
            await LoginFailure.aobjects.acreate(username=username)
        return user
```

admin과 동기 뷰는 `authenticate()`를 호출한다. 그쪽도 세려면 그 메서드도 오버라이드한다.

## 테스트에서

`RollbackTestCase`에서, 그리고 `rolled_back()` 안의 `asyncopation.testing.AsyncClient`에서는 로그인도 롤백된다.

```python
from asyncopation import aq
from asyncopation.testing import RollbackTestCase
from django.contrib.auth import get_user_model


class EditTests(RollbackTestCase):
    async def test_only_with_permission(self):
        user = await aq(get_user_model().objects).acreate(username="ann")
        await self.async_client.aforce_login(user)
        response = await self.async_client.get("/books/edit/")
        self.assertEqual(response.status_code, 403)
```

`acreate_user()`는 Django의 연결로 쓰기 때문에 거기서 `TransactionEscapeError`를 낸다. 비밀번호가 있는 사용자는 `acreate(username="ann", password=make_password("secret"))`로 만들고
`await self.async_client.alogin(username="ann", password="secret")`로 로그인한다.

이런 테스트의 설정에는 우리 백엔드만 적는다. 비밀번호가 틀리면 Django는 자체 백엔드에도 묻는데, 그 백엔드는 테스트의 사용자를 보지 못하고 `TransactionEscapeWarning`을 낸다.
