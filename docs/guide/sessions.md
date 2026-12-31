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

With [`asyncopation.asgi.get_asgi_application()`](setup.md#configure), a changed session is saved at the end of the request without a thread, also after a synchronous view, unless
[something of your project](#when-the-session-is-saved-in-a-thread) takes part in it. Under Django's
handler the engine works too, but this save runs in a thread, on Django's connection.

## What to know

- **Use the methods with an `a`** in async views: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]` raises
  `SynchronousOnlyOperation` when it has to load the session, as with Django's engine.
- **What `await request.session.asave()` writes in a block belongs to the block**, but a rollback does not change `request.session`. It keeps your changes, and the end of the request
  saves them again, as it saves what `aset()` changed. If the block gave the session a new key, with
  `acycle_key()` or the [login](authentication.md) of a visitor, the row of that key is gone, and a save at the end of the request answers with status 400. Both are so with Django's
  engine and `transaction.atomic()`: [open the session again](#after-a-rollback). In an `async_atomic()` block Django's engine raises `TransactionEscapeError` when it saves.
- **A client that disconnects** cancels the request, and with it a save of the session that is not committed yet. The row then keeps its old data. A save in a thread goes on, as with Django's
  engine.
- **Signals.** In `await request.session.asave()` the receivers of the session model run as in every [`asave()`](writing.md):
  - a synchronous one of `pre_save` or `post_save` on Django's connection, outside of the transaction of the save. A write with Django's ORM raises
    `TransactionEscapeError`, and an `on_commit()` of Django does not wait for the session. An async one that queries the same database with Asyncopation raises `ConcurrentQueryError`.
  - `pre_init` and `post_init` are sent while the instance is made, before that transaction, also when a session is read or deleted. A synchronous receiver runs on the event loop, where a query
    with Django's ORM raises `SynchronousOnlyOperation`. An async one raises `NotImplementedError`: use Django's engine if your project has such a receiver.
- **Messages and `CSRF_USE_SESSIONS`** still use the session in a thread, on Django's connection.
- `await request.auser()` reads the user with Django's ORM, unless the user logged in with the [authentication backend of Asyncopation](authentication.md).
- `manage.py clearsessions` works as before. In async code: `await SessionStore.aclear_expired()`.
- Django's `cached_db` engine stays as it is.
- Subclass the store to change it, do not patch its methods or those of Django's: a patched `save()` is not called by `asave()`.

## After a rollback

To go back to the session as it is stored, open it again. That brings back its data and its key only: after a login in the block, `request.user` and `request.auser()` still give the
user who logged in. Changes from before the block that were not saved are lost too: save them with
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

## When the session is saved in a thread

Only a session that is Django's in every part is saved without a thread. As with Django's engine, a thread saves it when your project has

- a session engine of its own, also a subclass of this one, a session model of its own, or a manager of its own on Django's `Session`;
- a `SESSION_SERIALIZER` other than Django's default;
- a receiver of `pre_save`, `post_save`, `pre_init` or `post_init` for the session model, also one that is connected for all models;
- a package that replaces `SessionMiddleware.process_response`, to trace it for example.

With this engine or a subclass of it, reads and `await request.session.asave()` in your views still run on Asyncopation's connections. A serializer of your own runs on the event loop there, as with Django's async methods: if its
`loads()` fails, for example because it queries the database, the session is empty, and an `asave()` stores it so.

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

At the end of a request the synchronous methods save the session, [in a thread](#when-the-session-is-saved-in-a-thread).
Your async methods are used by `await request.session.asave()` and by reads. These start from the QuerySet of the model's manager: a `get()` of the manager itself is not called, so
define it on the QuerySet class ([how](reading.md#queryset-classes-with-their-own-count-or-get)).

`create_model_instance()` and its async twin return an instance of `self.model`, not of another class.

`await request.session.asave()` does not use your synchronous methods, as in Django, and refuses a model that overrides `save()` without an [`asave()`](writing.md#models-that-override-save),
or a step of it such as `save_base()`.

## In tests

`RollbackTestCase` rolls sessions back too. Its `self.async_client` saves the session of a request in the transaction of the test. With `rolled_back()` use
`asyncopation.testing.AsyncClient`, because Django's client saves on Django's connection, which raises `TransactionEscapeError` there ([testing](testing.md)).
[Your own engine](#a-session-engine-of-your-own), a model, a serializer or a receiver does not send the session to a thread here: it is saved with the async methods. A few things cannot work there:

- **Synchronous code that is the first to load a stored session, or that deletes one**, raises `TransactionEscapeError`, because Django's connection does not see the sessions of the test: a synchronous view, messages in the
  session, `CSRF_USE_SESSIONS`, or `flush()`. If async code loads the session before, for example with `await request.session.aget("cart")`, synchronous code can read and change what it loaded.
  A visitor without a session is no problem: synchronous code can start one, and it is saved with the async methods.
- An engine that overrides a synchronous method without the async one beside it, or something that has no async one, such as `encode()`, raises `TransactionEscapeError` when the session is saved.
  So does a package that replaces `SessionMiddleware.process_response`.
- An async receiver of `pre_init` or `post_init` raises `NotImplementedError`.
- A serializer of your own runs on the event loop. If its `loads()` needs a thread, the session is empty, and a save stores it so.

**Django's `TestCase` does not work with this engine and async views.** The session that `self.client.force_login(user)` or `self.client.session` saves is in the open
transaction of Django's connection. An async view reads it on ours and does not find it: the user is anonymous. Before `asyncopation.configure()` the view raises
`ImproperlyConfigured`.

**Tests with a login** use [`RollbackTestCase`](authentication.md#in-tests), or `TransactionTestCase` with `asyncopation.configure()`, `await self.async_client.aforce_login(user)` and the `pools()` of the
[testing page](testing.md#with-transactiontestcase), or Django's engine in the settings of the tests. With the synchronous `self.client` nobody closes the pool that the
view opened, and PostgreSQL then refuses to drop the test database.
