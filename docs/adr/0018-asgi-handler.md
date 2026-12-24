# ADR-0018: An ASGI handler that starts a thread only when a request needs one

- Status: Proposed
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - decided on 2026-12-24 that the handler and the middlewares go into 0.1.0 (#119).
  Acceptance of this text, and of Decision 4 in particular (a call goes to a thread through Django's own adapter), is
  to be confirmed by the maintainer
- Architect review: not run; reviewed with the code in the PR
- Clarifies: [ADR-0004](0004-lifecycle-and-registry.md) Decision 7 (`LifespanApp` wraps this handler as it wraps Django's)
  and [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decision 4 (no async copies of Django's functions: here
  Django's synchronous methods are called, not copied). The marks in those ADRs are added when this one is Accepted.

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

## Decision
Option C.

1. **Entry point.** `asyncopation.asgi.get_asgi_application()` in the place of Django's. Projects that keep Django's lose
   nothing but the speed.
2. **Middlewares.** While `load_middleware()` runs, the paths of eight middlewares of Django are replaced by subclasses
   that call the same `process_request` and `process_response` on the event loop: Security, Common, CSRF, XFrameOptions,
   ContentSecurityPolicy, Session, Authentication and Message. `load_middleware()` is Django's and imports the classes
   (this package has no dynamic import, A101); the setting is put back before it returns. A subclass written by the
   project has another path and stays what it is. What may block still goes to the thread:
   - CSRF: the check of a method other than GET, HEAD, OPTIONS and TRACE (it reads the form and may call the failure view);
     everything with `CSRF_USE_SESSIONS`;
   - Session: `process_response` when the session was modified or `SESSION_SAVE_EVERY_REQUEST` is set;
   - Message: `process_response` when messages were added or read, or the storage has its own `update()`.
3. **Signals and `close()`.** `ASGIHandler.handle` is ported. The receivers Django connects itself are not called when
   there is nothing for them to do; `response.close()` then only closes the request and resets the URLconf. All of these
   must hold, otherwise Django's own path runs, with every receiver, in the thread:
   - no connection of Django's was opened and none ran a statement in the request, in any of its tasks or threads
     (`connection_created` and a statement wrapper set a mark that they share through a context variable);
   - only Django's own receivers are connected to the signal;
   - no cache that was used has a `close()` of its own;
   - the response is not streaming, its `close()` is not overridden or replaced, it has nothing else to close, and the
     request has no uploaded file.
4. **How a call goes to the thread.** Through `BaseHandler.adapt_method_mode()`, the method with which Django's handler
   wraps every synchronous middleware, in one function (`_django.threads.as_django_runs_it`). It is a thread hop of
   Django's, started from our code. Non-negotiable 1 (no thread hops in `src/`) is about our queries, which gain none; the
   guards A101 and A102 are unchanged and no exception is added to them. Without it a synchronous part would have to run
   on the event loop, or every request would have to keep its thread.
5. **Not covered.** Middlewares of the project or of a package, and Django's others (locale, GZip, cache, ...), run as
   under Django: one of them that is synchronous or a plain `MiddlewareMixin` starts the thread again.

## Consequences
+ An async view that only uses Asyncopation is served without a thread.
+ `check --deploy` gives the same answers.
- `handle` is ported and the methods called on the loop are pinned: a Django upgrade that makes one of them block must be
  noticed there.
- During `load_middleware()` a middleware that reads `settings.MIDDLEWARE` in its `__init__` sees our paths, and so would
  another thread. A handler is created once, when the server imports `asgi.py`.
- An application that is itself served inside asgiref's `ThreadSensitiveContext` or `async_to_sync` shares one thread
  among its requests. A connection of Django's that an earlier request left open there is then not checked for its age at
  the start of a request, only at the end of a request that uses it.
- With `DJANGO_ALLOW_ASYNC_UNSAFE` a connection opened on the event loop is treated as under Django.

## Validation
- `tests/unit/asgi`: every request (bodies, uploads, errors, disconnects, streaming, sessions, messages, CSRF) gives the
  messages, the receivers, the closers and the thread or loop they ran on of Django's handler, with and without the
  middlewares; the number of thread calls for each condition above; a new project's settings and `check --deploy` in a
  process of its own.
- `tests/unit/django_drift`: the AST of what is ported and of every method called on the loop.
- `tests/e2e`: the harness site is served by this handler.
