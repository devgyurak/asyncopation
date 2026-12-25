"""Concurrent order creation over HTTP against the harness site (e2e, ADR-0011 Validation): every
variant's view is decorated with ``@atomic`` / ``@async_atomic``, writes in a savepoint of one
module-level instance shared by the requests, and its commit hook sets the ``X-Order-Hooked``
response header.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from tests.support.seeded import in_sync

HOOKED_HEADER = "X-Order-Hooked"


def _hooked(response: Any) -> bool | None:
    """Whether the commit hook marked the response; ``None`` unless the status is 201."""
    if response.status_code != 201:
        return None
    return response.headers.get(HOOKED_HEADER) == "true"


@dataclass(frozen=True)
class Orders:
    statuses: list[int]
    hooked: list[Any]
    distinct_ids: int
    committed: int


def _committed(ids: list[Any]) -> int:
    from harness.catalog.models import Order

    return Order.objects.filter(pk__in=ids).count()


async def post_concurrent_orders(http: Any, prefix: str, book_pk: int, count: int) -> Orders:
    """POST ``count`` orders at once; bodies are parsed only for a 201 (a 500 page is not JSON)."""
    responses = await asyncio.gather(
        *(
            http.post(f"{prefix}/orders/", json={"book": book_pk, "quantity": index + 1})
            for index in range(count)
        )
    )
    bodies = [response.json() if response.status_code == 201 else {} for response in responses]
    ids = [body.get("id") for body in bodies if "id" in body]
    return Orders(
        [response.status_code for response in responses],
        [_hooked(response) for response in responses],
        len(set(ids)),
        await in_sync(lambda: _committed(ids)),
    )


async def post_one_order(http: Any, prefix: str, book_pk: int) -> tuple[int, Any]:
    """POST one order: ``(status, hooked)`` (``hooked`` is ``None`` unless the status is 201)."""
    response = await http.post(f"{prefix}/orders/", json={"book": book_pk, "quantity": 2})
    return response.status_code, _hooked(response)
