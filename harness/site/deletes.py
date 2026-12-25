"""The ``authors/<pk>/delete/`` (POST) scenario: delete an author with everything that cascades from it.
``accounts/<pk>/delete/`` is the same for a model whose deletion runs functions of the project (ADR-0023).

JSON body: ``block`` runs the delete inside ``@atomic`` / ``@async_atomic``, ``fail`` raises after it,
``receivers`` connects ``pre_delete`` / ``post_delete`` receivers for the request (their calls are
answered). The answer is ``delete()``'s: the total and the count per model.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from collections.abc import Generator
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import signals
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from asyncopation import adelete, async_atomic
from harness.catalog.models import Account, Author

type Deleted = tuple[int, dict[str, int]]
type Deletable = type[Author] | type[Account]


class DeleteFailed(Exception):
    """Raised after the delete when the request asks for it (``fail``)."""


@contextlib.contextmanager
def _receivers(model: Deletable, deleted_pk: int, connect: bool) -> Generator[list[str]]:
    """The signals sent for this object while inside (none unless ``connect``)."""
    calls: list[str] = []
    if not connect:
        yield calls
        return

    async def record(signal: Any, instance: Any, **kwargs: Any) -> None:
        name = "pre_delete" if signal is signals.pre_delete else "post_delete"
        if instance.pk == deleted_pk:  # another request may delete another object meanwhile
            calls.append(name)

    uid = uuid.uuid4().hex
    signals.pre_delete.connect(record, sender=model, weak=False, dispatch_uid=uid)
    signals.post_delete.connect(record, sender=model, weak=False, dispatch_uid=uid)
    try:
        yield calls
    finally:
        signals.pre_delete.disconnect(sender=model, dispatch_uid=uid)
        signals.post_delete.disconnect(sender=model, dispatch_uid=uid)


def _answer(deleted: Deleted, calls: list[str]) -> JsonResponse:
    total, per_model = deleted
    return JsonResponse({"total": total, "per_model": per_model, "signals": calls})


def _sync_delete(model: Deletable, pk: int, options: dict[str, Any]) -> Deleted:
    def delete() -> Deleted:
        deleted = model.objects.get(pk=pk).delete()
        if options.get("fail"):
            raise DeleteFailed
        return deleted

    return transaction.atomic(delete)() if options.get("block") else delete()


async def _aopt_delete(model: Deletable, pk: int, options: dict[str, Any]) -> Deleted:
    async def delete() -> Deleted:
        deleted = await adelete(await model.aobjects.aget(pk=pk))
        if options.get("fail"):
            raise DeleteFailed
        return deleted

    return await (async_atomic(delete)() if options.get("block") else delete())


@csrf_exempt
def sync_delete_author(request: HttpRequest, pk: int, model: Deletable = Author) -> JsonResponse:
    options = json.loads(request.body)
    with _receivers(model, pk, options.get("receivers", False)) as calls:
        return _answer(_sync_delete(model, pk, options), calls)


@csrf_exempt
async def core_delete_author(
    request: HttpRequest, pk: int, model: Deletable = Author
) -> JsonResponse:
    options = json.loads(request.body)
    with _receivers(model, pk, options.get("receivers", False)) as calls:
        return _answer(await sync_to_async(_sync_delete)(model, pk, options), calls)


@csrf_exempt
async def aopt_delete_author(
    request: HttpRequest, pk: int, model: Deletable = Author
) -> JsonResponse:
    options = json.loads(request.body)
    with _receivers(model, pk, options.get("receivers", False)) as calls:
        return _answer(await _aopt_delete(model, pk, options), calls)
