# Sessions

Django's database sessions (`django.contrib.sessions.backends.db`) are read and written with Django's ORM. An async view that uses them needs a thread
and a second database connection, also when all its other queries run on Asyncopation. This engine keeps them on Asyncopation's connections:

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

`"django.contrib.sessions"` stays in `INSTALLED_APPS` and Django's `SessionMiddleware` in `MIDDLEWARE`. The table, the rows and the cookies are Django's:
sessions that exist go on, and you can go back to Django's engine at any time. Synchronous views and the admin read the session as before, on Django's connection.

With [`asyncopation.asgi.get_asgi_application()`](setup.md#configure), a changed session is saved at the end of the request without a thread, also after a synchronous view. Under Django's
handler the engine works too, but this save runs in a thread, on Django's connection.

## What to know

- **Use the methods with an `a`** in async views: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]` raises
  `SynchronousOnlyOperation` when it has to load the session, as with Django's engine.
- **A session that is saved in a block belongs to it**, but a rollback does not change `request.session`. It keeps the changes and saves them at the end of the
  request. After an `acycle_key()` or a [login](authentication.md) it also keeps the new key, whose row is gone, and the answer has status 400. Both are so with Django's
  engine: [open the session again](#after-a-rollback).
- **A client that disconnects** cancels the request, and with it a save of the session that is not committed yet. The row then keeps its old data.
- **Signals.** Has the session model a synchronous receiver of `pre_save` or `post_save`, or any receiver of `pre_init` or `post_init`, also one that is connected for all models, the
  session is saved in a thread at the end of the request, so that the receiver runs in the transaction of the save. In `await request.session.asave()` it runs as in every [`asave()`](writing.md): on
  Django's connection, outside of the transaction, and a write with Django's ORM raises `TransactionEscapeError`.
- **Messages and `CSRF_USE_SESSIONS`** still use the session in a thread, on Django's connection.
- `await request.auser()` reads the user with Django's ORM, unless the user logged in with the [authentication backend of Asyncopation](authentication.md).
- `manage.py clearsessions` works as before. In async code: `await SessionStore.aclear_expired()`.
- Django's `cached_db` engine stays as it is.
- Subclass the store to change it, do not patch its methods or those of Django's: a patched `save()` is not called by `asave()`.

## After a rollback

To go back to the session as it is stored, open it again. Changes from before the block that were not saved are lost too: save them with
`await request.session.asave()` before the block.

```python
key = request.session.session_key
try:
    async with async_atomic():
        await request.session.acycle_key()
        await place_order(request)
except OutOfStock:
    request.session = type(request.session)(key)
    request.session.accessed = True  # the response may depend on it: `Vary: Cookie`
```

## A session engine of your own

A subclass that overrides a synchronous method needs the async one beside it:

```python
# shop/sessions.py, with SESSION_ENGINE = "shop.sessions"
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

The end of the request saves the session in a thread, with the synchronous methods, when it could otherwise leave out something of yours or block:

- a class overrides a synchronous method and does not define the async one itself, or it is behind ours in the bases and our class has that async method;
- a class overrides a method that has no async one, such as `get_session_cookie_age()` or `encode()`;
- the model overrides `save()` without an [`asave()`](writing.md#models-that-override-save), or a step of it such as `save_base()`;
- `get_model_class()` queries the database.

`create_model_instance()` and its async twin return an instance of `self.model`, not of another class.

`await request.session.asave()` does not use your synchronous methods, as in Django, and refuses such a model.

## In tests

`RollbackTestCase` rolls sessions back too. Its `self.async_client` saves the session of a request in the transaction of the test. With `rolled_back()` use
`asyncopation.testing.AsyncClient`, because Django's client saves on Django's connection, which raises `TransactionEscapeError` there ([testing](testing.md)).
A session that would be saved in a thread because of [your own engine](#a-session-engine-of-your-own) raises it too. Because of a signal it is not saved in a thread here: the receivers run
as in every `asave()`. An async receiver of `pre_init` or `post_init` cannot, and raises `RuntimeError`.

**Django's `TestCase` does not work with this engine and async views.** The session that `self.client.force_login(user)` or `self.client.session` saves is in the open
transaction of Django's connection. An async view reads it on ours and does not find it: the user is anonymous. Before `asyncopation.configure()` the view raises
`ImproperlyConfigured`.

**Tests with a login** use [`RollbackTestCase`](authentication.md#in-tests), or `TransactionTestCase` with `asyncopation.configure()`, `await self.async_client.aforce_login(user)` and the `pools()` of the
[testing page](testing.md#with-transactiontestcase), or Django's engine in the settings of the tests. With the synchronous `self.client` nobody closes the pool that the
view opened, and PostgreSQL then refuses to drop the test database.
