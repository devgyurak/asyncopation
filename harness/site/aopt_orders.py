"""The transaction pieces of the ``/aopt/orders/`` scenario (ADR-0011).

The view is decorated with ``@async_atomic`` (the outermost block); ``ORDER_BLOCK`` is one
module-level ``async_atomic()`` instance shared by every concurrent request (ADR-0011 Decision 5:
open blocks are recorded per task), so each request writes in a savepoint of its own block.
"""

from __future__ import annotations

from functools import partial
from typing import Any

from django.http import HttpResponse, JsonResponse

from asyncopation import async_atomic, on_commit
from harness.catalog.models import Order

ORDER_BLOCK = async_atomic()


async def create_order(payload: dict[str, Any]) -> HttpResponse:
    """Create the order in a savepoint and register the hook that marks the response once the
    transaction committed (the async twin of ``views._create_order``)."""
    from harness.site.views import mark_hooked

    async with ORDER_BLOCK:
        order = await Order.aobjects.acreate(book_id=payload["book"], quantity=payload["quantity"])
    response = JsonResponse({"id": order.pk}, status=201)
    await on_commit(partial(mark_hooked, response))
    return response
