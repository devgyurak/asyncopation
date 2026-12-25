"""`/diag` of the django-bolt server: Django's connections so far, and the pools (one per worker loop)."""

from __future__ import annotations

from typing import Any

from django.db.backends.signals import connection_created
from django_bolt import BoltAPI

from asyncopation.connection import registry

api = BoltAPI()
counts = {"django_connections": 0}


def _connected(**kwargs: Any) -> None:
    counts["django_connections"] += 1


connection_created.connect(_connected)


@api.get("/diag")
async def diag() -> dict[str, int]:
    return {**counts, "pools": len(registry._entries)}
