"""The example's application, and `/diag/`: what left the event loop so far."""

from __future__ import annotations

import json
from typing import Any

from asgiref.sync import SyncToAsync
from django.db.backends.signals import connection_created
from library.asgi import application as example

counts = {"thread_hops": 0, "django_connections": 0}
_call = SyncToAsync.__call__


async def _counted(self: Any, *args: Any, **kwargs: Any) -> Any:
    counts["thread_hops"] += 1
    return await _call(self, *args, **kwargs)


def _connected(**kwargs: Any) -> None:
    counts["django_connections"] += 1


SyncToAsync.__call__ = _counted
connection_created.connect(_connected)


async def application(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] != "http" or scope["path"] != "/diag/":
        await example(scope, receive, send)
        return
    headers = [(b"content-type", b"application/json")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": json.dumps(counts).encode()})
