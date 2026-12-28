# ADR-0026: Authentication and database sessions on our connections

- Status: Accepted
- Date: 2026-12-28
- Deciders: maintainer (@devgyurak), 2026-12-28: all decisions as recommended, and the thread of Decision 3 as a further
  exception to non-negotiable 1, because a hash is work for the CPU
- Architect review: APPROVE WITH CHANGES (2026-12-28, required changes applied)
- Amends: [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decisions 1 and 4 (async methods ported on top of cores),
  [ADR-0016](0016-django-connection-guard.md) Consequences (`alogin()` and session saves no longer need the way out),
  [ADR-0018](0018-asgi-handler.md) Decision 2 (a session of our store is saved on the event loop),
  [ADR-0025](0025-test-rollback.md) Consequences (logins in tests that roll back)
- Amended: 2026-12-28 (#159, PR #171) - Decision 4 (the test client), Decision 6 (what a rollback leaves in the request, and the remedy), Decision 7 (only a session that is Django's in every part is saved on the event loop; the middleware is async only; an async receiver of a new instance is refused), Consequences (which sessions need no thread, and which save a disconnect cancels), Validation (custom models, managers, serializers and receivers, a synchronous middleware); found in the reviews of PR #171; approved by: maintainer (@devgyurak), 2026-12-28 (confirmed in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)
- Amended: 2026-12-28 (#159, PR #173) - Decision 4 (when and where our receiver takes the place of Django's; no write after an error or a cancel), Decision 5 (an `acheck_password()` that calls `super()`), Validation (the measurement); approved by: maintainer (@devgyurak), 2026-12-28 (confirmed in the session that wrote PR #173); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)
- Amended: 2026-12-29 (#159, PR #173) - Decision 4 (another login inside the call is not left to it), Decision 5 (an `AsyncModel` whose `acheck_password()` calls `super()`), Validation (the same; whose frames of an error report the tests are about); found in the review of PR #173; approved by: maintainer (@devgyurak), 2026-12-29 (confirmed in the session that wrote PR #173); architect verdict: APPROVE WITH CHANGES (2026-12-29, required changes applied)
- Amended: 2026-12-28 (#159, PR #171) - Decisions 1 and 4 (in a test that rolls back, synchronous code that loads or deletes a session is refused), Decision 6 (Django's store in a block), Decision 7 (a manager on Django's `Session`), Validation (the same); found in the third review of PR #171; approved by: maintainer (@devgyurak), 2026-12-29 (confirmed in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)

## Context
Issue #159. The ASGI handler runs Django's middlewares on the event loop (ADR-0018), but the user and the session of a
request are still read with Django's ORM: `ModelBackend.aget_user()` and the `a*` methods of the `db` session store go
through `sync_to_async`. So a request of a logged-in user starts a thread and holds a second database connection.
Inside `async_atomic()`, and in every test with `RollbackTestCase`, Django's `alogin()` raises
`TransactionEscapeError`, because it writes on that other connection.

Read in Django 6.1.4:

| Call | What Django does |
|---|---|
| `aget_user()`, `aauthenticate()`, `ahas_perm()` and its relatives of `ModelBackend` | queries with `aget()` / `async for`: a thread |
| `acheck_password()` | checks in a thread of a pool (`sync_to_async(..., thread_sensitive=False)`). An outdated hash is made again **on the event loop** (`self.set_password()` in the setter) and saved with `self.asave()` |
| `SessionStore.asave()` | `sync_to_async` around `transaction.atomic()` |
| `SessionMiddleware.process_response` | `session.save()`, synchronous |
| `alogin()` | sends `user_logged_in`; its receiver `update_last_login` is synchronous and calls `user.save()`: a thread and Django's connection |
| `aget_user(request)` | uses the backend whose path is in the session, and only when that path is in `AUTHENTICATION_BACKENDS` |

A check of a password with Django's default hasher (PBKDF2, 1,500,000 rounds) took about 0.4 s on a (busy) laptop.

## Options
### Option A - leave it to Django
+ No code, no risk. - A thread and a second connection for most requests of an application with logins. Logins inside a
transaction or a rolled back test need `allow_django_connection()`, and in such a test they fail even then: Django does not see the user.

### Option B - a backend and a session engine that the project names in its settings
+ Django's own extension points; the project chooses, and can go back. Django's checks and the admin keep working. - Two settings.

### Option C - our handler replaces Django's backend and store, as it does with the middlewares (ADR-0018)
+ Nothing to set. - Security-relevant classes would change without the project asking for it, and only behind our handler: `aauthenticate()` in
a management command or a test would take another path than in the server.

## Decision
Option B, in two pull requests: sessions with the middleware (Decisions 1, 6 and 7), then authentication.

1. **Settings.**

   ```python
   AUTHENTICATION_BACKENDS = [
       "asyncopation.auth.backends.ModelBackend",
       "django.contrib.auth.backends.ModelBackend",  # for the sessions that exist; see Decision 2
   ]
   SESSION_ENGINE = "asyncopation.sessions.db"
   ```

   Both classes are subclasses of Django's. Their synchronous methods are Django's, for the admin and synchronous views (*amended 2026-12-28 (#159, PR #171): but for the refusal of Decision 4*). Their async methods send the same queries on
   our connections. Rows, cookies and session data do not change: the store is named `SessionStore`, since the salt of the signature contains the name, and permissions are kept
   under Django's cache names, so that a second backend asks nothing again. The path of the backend is stored in every session, so it must not change later.
2. **Sessions that exist stay logged in while both backends are listed.** A session names the backend of its login, and Django logs a user out whose backend is no longer in the
   setting. The same holds for the way back. The expiry of a session moves with each save, so there is no date after which no old session is left: the guide says that
   removing the second entry logs its users out, and how to rewrite the entry in the session instead. While both are listed, a failed login is checked twice. That tells an attacker nothing: a missing
   user costs two hashes as well.
3. **Passwords are hashed in a thread.** Code in `src/` asks for this thread, which non-negotiable 1 forbids. **The maintainer allowed it on 2026-12-28 as an exception; the list stays closed for others.**
   `aauthenticate()` reads the user on our connection and gives the check to Django's public `acheck_password()`. A hash that is outdated is made again in the thread of the request
   (`_django.threads`, ADR-0018 Decision 4), where Django blocks the event loop. No query runs in either. Both calls are in one module of `_django`, with an import contract and a guard; A101 and A102 do not change.
   The alternatives: (b) leave `aauthenticate()` to Django: no exception, but a password login keeps the second connection and fails in tests that roll back; (c) the project passes a function that hashes: each project writes
   code that is relevant for security; (d) a package of its own for the backend; (e) hash on the event loop: every other request waits for 0.4 s.
4. **`asyncopation.auth.alogin()`** does what Django's does, and writes `last_login` on our connection. It calls Django's function. For the time of this call Django's receiver `update_last_login` leaves the write to us:
   - *Amended 2026-12-28 (#159, PR #173): `alogin()` looks for Django's receiver at each call and puts ours in its place, at the same position in the list and with the same `dispatch_uid`. (Before, `AppConfig.ready()` did it, which changed the order of the receivers for every login.)
     When the project has disconnected Django's receiver or put its own there, nothing is exchanged.* Without `alogin()` of ours around it, also in a synchronous `login()`, it calls Django's.
   - `alogin()` puts an object into the Context that the receiver fills with the user and the time. Only when it was filled is the row written, after the other receivers. When the call ends, the object is
     void, so that a later login in a task that was started meanwhile is not lost.
     *Amended 2026-12-28 (#159, PR #173): when a receiver raises, or the call is cancelled, `last_login` is not written. After a cancel the thread goes on with the receivers of this login: then ours writes nothing either.*
     *Amended 2026-12-29 (#159, PR #173): only the login of this call is left to it, known by its request and its user. Another one in the same Context, of a receiver or of a task that was started meanwhile, goes to Django's receiver.*
   - The receiver is synchronous, so `asend()` still starts the thread of the request. The second connection is gone.

   Django's own `alogin()` keeps working, with its connection. `alogout()` needs nothing of ours. For tests, `RollbackTestCase` gets an async client whose `alogin()` and `aforce_login()` do the same.
   *Amended 2026-12-28 (#159, PR #171): its handler
   loads our middlewares, since Django's saves the session of a request on Django's connection; `asyncopation.testing.AsyncClient` is the same client for `rolled_back()`. It comes with the sessions.*
   *Amended 2026-12-28 (#159, PR #171): in a test that rolls back, a synchronous load or `delete()` of a session of our store raises `TransactionEscapeError`, not only a warning. Django's connection does not see the row,
   and Django's store takes that for an answer: the request would go on with a new session, or a logout would leave the row there. What async code loaded before can be used. `allow_django_connection()` permits it.*
5. **Custom users.** Queries go through `_default_manager`, looked up at each use. A manager with an `aget_by_natural_key()` of its own is called as it is, and so is a user model with an `acheck_password()` of its own. The hooks
   `user_can_authenticate()`, `_get_user_permissions()` and `_get_group_permissions()` are respected. A user model that overrides `save()` without an `asave()` is refused by `aauthenticate()` and `alogin()` at their start, not only when a hash is
   outdated, and a system check reports it. A second check restores Django's error for a `USERNAME_FIELD` that is not unique, which Django lowers to a warning when the backend is not its own.
   *Amended 2026-12-28 (#159, PR #173): an `acheck_password()` of the project that calls `super()` ends in Django's, with an outdated hash made on the event loop and saved on Django's connection; the guide says so, and shows a subclass of the backend for such code.*
   *Amended 2026-12-29 (#159, PR #173): Django saves it with the `asave()` of the model, so an `AsyncModel` (ADR-0019) saves it on our connection. The hash is made on the event loop there too.*
6. **Sessions and transactions.** `asave()` of the store is a block of its own, and a savepoint inside an open `async_atomic()`, as with Django's synchronous store. When a block in which the session got a new key is rolled back, the row of that
   key is gone, but `request.session` still has it, and saving it at the end of the request answers with status 400, as with Django's store. *Amended 2026-12-28 (#159, PR #171): the remedy below; not every login gives a new key, `aset()`
   alone writes nothing in the block, and opening the session again brings back its data and key, not the user that `alogin()` put on the request.* The guide says so, with the remedy: open the session again with the key it had before
   the block, `request.session = type(request.session)(key)`. (`aflush()`, the remedy of the first version, would delete a session that is valid again after the rollback.)
   *Amended 2026-12-28 (#159, PR #171): status 400 is what Django's store gives with `transaction.atomic()`. In an `async_atomic()` block it raises `TransactionEscapeError` when it saves.*
7. **The middleware.** With our store, the session middleware of our handler saves on the event loop. `process_response` is ported in Django's order: whether the session is empty, then its expiry, which may load it, then the save, below status 500, then the key,
   which the save may have changed. `UpdateError` becomes `SessionInterrupted`. With another engine it does what it does today, also with a subclass of our store that overrides a synchronous method without
   its async twin (`create_model_instance()`, for example), which the async path would skip.
   *Amended 2026-12-28 (#159, PR #171): the other way round: it saves on the event loop only when nothing of the project takes part. The store is ours itself and not a subclass, the model and the serializer
   are Django's, no receiver of `pre_init`, `post_init`, `pre_save` or `post_save` is connected, and `process_response` is Django's. A receiver of the last two belongs in the transaction of Django's save, one of the first two
   in its thread. In our test client the thread may not write: there a model, a serializer or a receiver of the project does not count, and every subclass whose synchronous overrides have an async twin is saved with its async methods.
   One with an override without a twin raises `TransactionEscapeError`. An engine that overrides
   what the middleware asks every session, such as `is_empty()`, is asked in the thread. The middleware is async only, so that a synchronous middleware behind it does not move the save to the thread. A read, an `asave()` or a delete with an async receiver of
   `pre_init` or `post_init` raises `NotImplementedError`: Django calls it with `async_to_sync`, which cannot run on the event loop.* *Amended 2026-12-28 (#159, PR #171): a manager that a project puts on Django's `Session` takes part too.* Messages and `CSRF_USE_SESSIONS` stay in the thread.
8. **Not included:** `cached_db` (most cache backends block; Django's keeps working), `RemoteUserBackend`, `with_perm()` (it returns a QuerySet: `aq(...)` runs it), and `acreate_user()`.
9. **Layers.** `asyncopation.auth` and `asyncopation.sessions` lie between `testing` and `query` and do not know each other. What does no I/O, and the receiver, is in `_django`. `import asyncopation.auth` imports no model.

## Consequences
+ `await request.auser()`, permissions and a changed session need no thread and no second connection. *Amended 2026-12-28 (#159, PR #171): a changed session only when nothing of the project takes part in it (Decision 7).*
+ Logins work in `async_atomic()` and in tests that roll back.
- A login still needs threads, for its hash and for synchronous receivers. So does `@login_required` on an async view: Django calls its test in the thread.
- `request.user` in an async view stays synchronous and raises, also after `await request.auser()`: the two have a cache each. Use what `auser()` returns.
- A client that disconnects cancels the save of its session, which is then rolled back. In a thread it went on. *Amended 2026-12-28 (#159, PR #171): and still does, for a session that is saved in one.*
- A lazy foreign key of the user raises `FieldFetchBlocked`, as for every object that we load.
- `aauthenticate()` in a block holds the connection for the time of the hash.
- Ported code that is relevant for security has to be compared with Django's at each upgrade (ledger, drift tests).

## Validation
- Differential tests against Django's backend and store on every database: users (missing, inactive, unusable password, outdated hash), permissions
  (user, group, superuser, inactive, object, two backends), sessions (expired, deleted meanwhile, taken key also inside a block, tampered data, empty), with the same queries, errors and signals.
- Security: the key changes at login, another user's session is not reused, the session hash and its fallback keys; a missing user costs as many hashes as an existing one; no password in a traceback
  (`sensitive_variables` on every coroutine that has it). *Amended 2026-12-29 (#159, PR #173): in the frames of our code. Django's own show it when a hasher fails, with or without us.*
- `await request.auser()` and a changed session start no thread and open no connection of Django's; an outdated hash is not made on the event loop.
- `alogin()`: `asyncopation` before and after auth in `INSTALLED_APPS`, and without auth; a receiver that was disconnected; a synchronous login; a task that outlives the call; a block that is rolled back; `aforce_login()` in `RollbackTestCase`. *Amended 2026-12-29 (#159, PR #173): another login inside the call.*
- The middleware: a session that was not loaded (`SESSION_SAVE_EVERY_REQUEST`, `modified = True`), a subclass with synchronous overrides only, a cancel during the save, a session deleted meanwhile.
  *Amended 2026-12-28 (#159, PR #171): a model of the project, its manager's `get()`, a serializer that needs a thread, receivers that raise after `on_commit()`, a synchronous middleware on both sides, and what the next request reads with the cookie; in a test that rolls back, synchronous code that loads or deletes a session.*
- Sessions made by Django are read by us and the other way round.
- Requests per second and connections of a logged-in request, before and after.
  *Amended 2026-12-28 (#159, PR #173): measured in one process, PostgreSQL, 10 requests at a time, best of 6: `await request.auser()` 517 requests per second with Django's handler, store and backend, 2613 with ours;
  with the permissions of the user 380 and 1048. Django opened a connection for each request (its default, `CONN_MAX_AGE = 0`), ours stayed with those of the pool.*
