"""How many queries a view of the harness site runs, per execution model (harness/site/views.py)."""

from __future__ import annotations

import inspect
import json
from typing import Any

from asgiref.sync import async_to_sync
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import resolve

from asyncopation.testing import capture_queries
from harness.catalog.models import Book
from tests.support.seeded import in_sync


def _request(path: str, payload: dict[str, Any] | None) -> Any:
    if payload is None:
        return RequestFactory().get(path)
    return RequestFactory().post(path, json.dumps(payload), content_type="application/json")


def _django_queries(path: str, payload: dict[str, Any] | None) -> int:
    match = resolve(path)
    # `async_to_sync` runs the `sync_to_async` calls of a core view in this thread, on this connection.
    view: Any = async_to_sync(match.func) if inspect.iscoroutinefunction(match.func) else match.func
    with CaptureQueriesContext(connection) as captured:
        response = view(_request(path, payload), **match.kwargs)
    assert response.status_code < 400
    return len(captured)


async def queries_per_variant(path: str, *, write: bool = False) -> dict[str, int]:
    """``path`` below `/sync`, `/core` and `/aopt`; ``{pk}`` is a book."""
    pk = await in_sync(lambda: Book.objects.order_by("pk")[0].pk)
    path = path.format(pk=pk)
    payload = {"book": pk, "quantity": 1} if write else None
    counts = {
        prefix: await in_sync(lambda prefix=prefix: _django_queries(f"/{prefix}{path}", payload))
        for prefix in ("sync", "core")
    }
    match = resolve(f"/aopt{path}")
    with capture_queries() as captured:
        response: Any = await match.func(_request(f"/aopt{path}", payload), **match.kwargs)
    assert response.status_code < 400
    return counts | {"aopt": len(captured)}
