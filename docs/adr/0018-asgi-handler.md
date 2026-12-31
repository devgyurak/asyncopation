# ADR-0018: An ASGI handler that starts a thread only when a request needs one

- Status: Accepted
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - decided on 2026-12-24 that the handler and the middlewares go into 0.1.0 (#119).
  On the same day the maintainer allowed the thread hop of Decision 4 as an exception to non-negotiable 1. Acceptance of
  the rest of this text was given by the maintainer on 2026-12-25
- Architect review: not run; reviewed with the code in the PR
- Clarifies: [ADR-0004](0004-lifecycle-and-registry.md) Decision 7 (`LifespanApp` wraps this handler as it wraps Django's)
  and [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decision 4 (no async copies of Django's functions: here
  the synchronous methods of Django's middlewares are called, not copied; ported are `ASGIHandler.handle`, `MiddlewareMixin.__acall__` and
  `HttpResponseBase.close` without its signal). The marks in those ADRs were added when this one was accepted (2026-12-25).
- Amended: 2026-12-26 (#105, PR #149) - Decision 4 (asgiref 3.14 was read as well); no decision changes; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE (architect review 2026-12-26)
- Amended: 2026-12-28 (#159, PR #171) - Decision 2 (a session of our own store is saved on the event loop); decided by [ADR-0026](0026-authentication-and-sessions.md) Decision 7; approved by: maintainer (@devgyurak), 2026-12-28 (approval of ADR-0026 in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0026, 2026-12-28, required changes applied)
- Amended: 2026-12-28 (#159, PR #171) - Option C, Decision 2 and Consequences (how our paths reach `load_middleware()`; which sessions are saved on the event loop, a session middleware that is async only, and the thread for an engine with an `is_empty()` of its own; found in the review of PR #171); the decision itself does not change; approved by: maintainer (@devgyurak), 2026-12-28 (confirmed in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)

## Context
Our queries need no thread, but the request around them does. Django's `ASGIHandler` gives every request a thread of its
own (`ThreadSensitiveContext`) and uses it at least twice: for the receivers of `request_started` and for
`response.close()`, which sends `request_finished`. Those receivers close the connections and caches that synchronous
code opened. A view that only uses Asyncopation has none.

`MiddlewareMixin.__acall__` adds up to two calls per middleware, although most of Django's middlewares only read and
write headers. One call that is left brings the thread back, so changing only the handler, or only some of the
middlewares, gains nothing.

Measured without a server and a database (one process, a view that returns a constant, CPU time per request, a busy
machine): Django's handler with the seven middlewares of a new project 3.4 ms, two threads started per request; this
handler 0.3 ms, none.

## Options
### Option A - leave it to Django
+ No code. - The largest cost of a small async request stays, and WSGI stays faster.

### Option B - our own middleware classes, which the project writes into `MIDDLEWARE`
+ Explicit. - Django's security checks look for its own dotted paths: `check --deploy` would report missing middlewares
and silently skip the checks that depend on them. Eight settings to change, and to change back.

### Option C - a handler that replaces Django's own classes while it loads them
+ One changed import in `asgi.py`; the settings and the checks stay. - The setting is replaced for the moment of loading.
  *Amended 2026-12-28 (#159, PR #171): by an equal list that answers Django's `load_middleware()` of our handlers with our paths, told by the calling
  frame, and everybody else with what the project wrote.*

## Decision
Option C.

1. **Entry point.** `asyncopation.asgi.get_asgi_application()` in the place of Django's. Projects that keep Django's lose
   nothing but the speed.
2. **Middlewares.** While `load_middleware()` runs, the paths of eight middlewares of Django are replaced by subclasses
   that call the same `process_request` and `process_response` on the event loop: Security, Common, CSRF, XFrameOptions,
   ContentSecurityPolicy, Session, Authentication and Message. `load_middleware()` is Django's and imports the classes
   (this package has no dynamic import, A101); the setting is put back before it returns. A subclass written by the
   project has another path and stays what it is. What may block still goes to the thread:
   - CSRF: the check of a method other than GET, HEAD, OPTIONS and TRACE (it reads the form and may call the failure view),
     unless the view is `csrf_exempt`; everything with `CSRF_USE_SESSIONS`. `process_view` stays a synchronous method, because
     packages wrap the methods of middlewares in synchronous functions: the handler's `adapt_method_mode` recognises ours by
     identity, and a wrapped one goes to the thread as under Django;
   - Session: `process_response` when the session was modified or `SESSION_SAVE_EVERY_REQUEST` is set; `process_request` when
     the engine's `__init__` is not Django's.
     *Amended 2026-12-28 (#159, PR #171): a session of `asyncopation.sessions.db` is saved on the event loop, in a port of `process_response`, unless
     the engine, the model or its manager, the serializer or a receiver is the project's, or a package wrapped the method; the middleware is async only, and `process_response` runs in the thread for an engine with an `is_empty()` of its own ([ADR-0026](0026-authentication-and-sessions.md) Decision 7);*
   - Message: `process_response` when messages were added or read; both methods when the storage is not one of Django's.
3. **Signals and `close()`.** `ASGIHandler.handle` is ported. The receivers Django connects itself are not called when
   there is nothing for them to do; `response.close()` then only closes the request and resets the URLconf. All of these
   must hold, otherwise Django's own path runs, with every receiver, in the thread:
   - no synchronous code ran in the thread of the request. Django's connections belong to a thread and its receivers look
     only at those of this one, so a thread that was never started has none. Watching for connections instead was tried and
     missed one whose `connect()` failed half-way, which kept a place in Django's pool;
   - only Django's own receivers are connected to the signal;
   - no cache that was used has a `close()` of its own;
   - the response is not streaming, its `close()` is not overridden or replaced, it has nothing else to close, and the
     request has no file on disk (an upload, or a body larger than `FILE_UPLOAD_MAX_MEMORY_SIZE`).

   The sender of both signals is Django's `ASGIHandler`, for receivers that are connected for that class.
4. **How a call goes to the thread.** Through `BaseHandler.adapt_method_mode()`, the method with which Django's handler
   wraps every synchronous middleware, in one function (`_django.threads.as_django_runs_it`), the only one that makes
   calls. What it returns is asgiref's `sync_to_async(function, thread_sensitive=True)`: **this is a thread hop in `src/`,
   which non-negotiable 1 forbids. The maintainer allowed it on 2026-12-24 as an exception; the list stays closed for
   others.** The guards A101 and A102 are unchanged, and do not see it, because the import is Django's. The reasons to allow it: Django's handler makes the same hop for the same calls, this one only leaves some
   of them out; none of our queries goes through it; without it a synchronous part would have to run on the event loop,
   or every request would have to keep its thread. The alternative was to publish the handler as a package of its own.
   It is confined: only `_django.handler` and `_django.middleware` may import `_django.threads` (import-linter), and no
   other file may name `adapt_method_mode` (guard A106). `AGENTS.md`, `docs/architecture.md` (Invariants) and
   `.agents/rules/architecture.md` list it with the other exceptions.

   The same module asks whether the request has a thread, by reading what `SyncToAsync.__call__` reads, from the objects that
   `adapt_method_mode()` returns for two functions which are never called (a second use of that method, which starts no
   thread). It does so only with the asgiref series that were read (3.13; *amended 2026-12-26 (#105, PR #149)*: and 3.14, since 0.1.1) and only when the attributes are there. With another
   asgiref every request runs Django's path: right, but with a thread. The drift test fails when the project's own asgiref
   changes, so that the new one is read.
5. **Not covered.** Middlewares of the project or of a package, and Django's others (locale, GZip, cache, ...), run as
   under Django: one of them that is synchronous or a plain `MiddlewareMixin` starts the thread again.

## Consequences
+ An async view that only uses Asyncopation is served without a thread.
+ `check --deploy` gives the same answers.
- `handle` is ported and the methods called on the loop are pinned: a Django upgrade that makes one of them block must be
  noticed there.
- During `load_middleware()` a middleware that reads `settings.MIDDLEWARE` in its `__init__` sees our paths, and so do a
  package that hooks `load_middleware` and another thread. A handler is created once, when the server imports `asgi.py`. If
  two are created at once in two threads, the setting ends as the project wrote it, but one of them may have loaded Django's
  classes: it is slower, not wrong.
  *Amended 2026-12-28 (#159, PR #171): neither is so any more. Everybody reads what the project wrote, and a handler that finds the setting put back by another starts
  again before it makes a middleware, ten times at most. Then it warns and takes Django's classes. For the test client of ADR-0026, Django's session middleware would be wrong and not only slower.*
- A request that needs its thread for one thing makes the same calls into it as under Django for the signals and
  `response.close()`.
- An application that is itself served inside asgiref's `ThreadSensitiveContext` or `async_to_sync` shares one thread among
  its requests. All of them then run Django's path, and gain only the middlewares.
- With `DJANGO_ALLOW_ASYNC_UNSAFE` a connection opened on the event loop is treated as under Django.

## Validation
- `tests/unit/asgi`: requests with bodies, uploads, errors, disconnects, streaming, sessions, messages and CSRF tokens give
  the messages, the receivers, the closers and the thread or loop they ran on of Django's handler, with and without the
  middlewares, and with a synchronous one among them; the number of thread calls for each condition above; middlewares
  whose methods a package wrapped; hosts that share a thread; a new project's settings and `check --deploy` in a process of
  its own.
- `tests/unit/django_drift`: the AST of what is ported and of every method called on the loop.
- `tests/e2e`: the harness site is served by this handler.
