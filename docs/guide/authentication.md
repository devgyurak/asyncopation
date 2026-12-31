# Authentication

Django reads the user of a request, and the permissions of a user, with its own ORM. An async view that asks for them needs a thread and a second database
connection, and a login inside `async_atomic()` raises `TransactionEscapeError`. This backend runs the same queries on Asyncopation's connections:

```python
# settings.py
AUTHENTICATION_BACKENDS = [
    "asyncopation.auth.backends.ModelBackend",
    "django.contrib.auth.backends.ModelBackend",  # for the sessions that exist, see below
]
SESSION_ENGINE = "asyncopation.sessions.db"
```

The [session engine](sessions.md) belongs to it: a request reads its session before its user. `"asyncopation"` and `"django.contrib.auth"` are in `INSTALLED_APPS`,
and Django's middlewares stay in `MIDDLEWARE`.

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

Only `alogin()` is imported from Asyncopation. Django's works too, but writes `last_login` on Django's connection. Everything else is Django's function, which calls the backend of the setting.
Synchronous views, `authenticate()` and the admin run as before.

## Sessions that exist

A session names the backend of its login, and Django logs a user out whose backend is no longer in `AUTHENTICATION_BACKENDS`. So keep Django's entry, as above, behind ours: new logins get
ours, and who is logged in stays so. While both are listed, a wrong password is checked twice, the second time by Django's
backend: in a thread and on its connection.

Removing Django's entry later logs those users out whose last login was before the switch. A session lives on with each save, so there is no date after which none is left. To move the sessions instead,
rewrite the entry while both are listed, in a middleware or in a view that every user visits:

```python
async def move_session(request):
    if (
        await request.session.aget("_auth_user_backend")
        == "django.contrib.auth.backends.ModelBackend"
    ):
        await request.session.aset("_auth_user_backend", "asyncopation.auth.backends.ModelBackend")
```

A session keeps the backend of its login until then: `await request.auser()` of a user who logged in with Django's still runs in a thread. The way back is the same: keep our entry behind Django's.

## What to know

- **`await request.auser()`**, not `request.user`. The latter raises `SynchronousOnlyOperation` in an async view, also after `auser()`: each has a cache of its own.
- **Passwords are hashed in a thread**, because a hash is some tenths of a second of work, for which every other request would wait. No query runs there. An outdated hash is made again in a thread as
  well, where Django blocks the event loop.
- **`aauthenticate()` in a block** holds the connection of the block for the time of the hash. Call it before `async_atomic()`.
- **`last_login`** is written last, after the receivers of `user_logged_in`. When one of them raises, it is not written. A synchronous receiver runs in a thread, and what it writes with Django's ORM is
  not part of an open block: there it raises [`TransactionEscapeError`](transactions.md).
- **A login in a block that is rolled back** is undone, but `request.session` still has its key: [open the session again](sessions.md#after-a-rollback).
- **`@login_required` and `@user_passes_test` with a synchronous function** call their test in a thread, also on an async view. `@permission_required` does not. Ask `await request.auser()` in the view instead.
- **A foreign key of the user** is not loaded on access, as on every object that Asyncopation loads: `await afetch(user, "company")`.
- `RemoteUserBackend`, `with_perm()` and `acreate_user()` stay with Django. `await aq(backend.with_perm("shop.change_book")).alist()` runs the second on our connection.

## A user model or backend of your own

- The user is looked up with the default manager of `AUTH_USER_MODEL`. An `aget_by_natural_key()` of your manager is called, and so is an `acheck_password()` of your user model. When that one calls `super()`, Django
  makes an outdated hash again on the event loop. It saves it on its own connection, which raises `TransactionEscapeError` in a block, unless the model is an
  [`AsyncModel`](writing.md#asyncmodel-djangos-spelling) or has an `asave()` of its own. Put such code [into the backend](#code-around-the-check-of-a-password) instead.
- A user model that overrides `save()` without an [`asave()`](writing.md#models-that-override-save) is refused by `aauthenticate()` and `alogin()`, because a login saves the user. `manage.py check` says so
  (`asyncopation.W003`).
- Django reports a `USERNAME_FIELD` that is not unique as an error only for its own backend. With ours, alone or with Django's, it is the same error (`auth.E003`), beside Django's warning (`auth.W004`). With a subclass or another backend in the list there is only the warning.
- Subclass the backend to change `user_can_authenticate()`, `_get_user_permissions()` or `_get_group_permissions()`; the last two return a QuerySet.
- **A backend that refuses users is listed alone.** Django asks the next backend when one says no, so a `ModelBackend` behind `MembersOnly` lets in whom `MembersOnly` refuses. A subclass has a path of its
  own, so the sessions of the class that it replaces end.

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend


class MembersOnly(ModelBackend):
    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and user.is_member
```

### Code around the check of a password

To count failed logins, for example, override `aauthenticate()` in a subclass of the backend, not `acheck_password()` in the user model. The hash then stays in a thread and is saved on Asyncopation's connection:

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

The admin and synchronous views call `authenticate()`: override that one too if they are to count.

## In tests

In a `RollbackTestCase`, and with `asyncopation.testing.AsyncClient` in `rolled_back()`, a login is rolled back too:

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

`acreate_user()` writes on Django's connection and raises `TransactionEscapeError` there. For a user with a password: `acreate(username="ann", password=make_password("secret"))`, and
`await self.async_client.alogin(username="ann", password="secret")`.

List our backend alone in the settings of such tests. After a wrong password Django asks its own backend too, which does not see the users of the test and gives a
`TransactionEscapeWarning`.
