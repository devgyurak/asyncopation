"""Cases and outcome probes for the values() / values_list() differential tests (#13)."""

from __future__ import annotations

from typing import Any

from django.db.models import QuerySet

from harness.settings import VENDOR
from tests.support.differential import Outcome
from tests.support.strategies import ProjectionKind, project

PG_FIELD_ZOO_FIELDS = ["hstore", "nullable_hstore", "hstore_list", "citext", "citext_list"]


def pg_field_zoo(kind: ProjectionKind, *fields: str) -> QuerySet[Any]:
    """PgFieldZoo (hstore, citext; `harness.pgcatalog`, installed on PostgreSQL only) projected
    as `kind`, in pk order. The model is looked up lazily: importing it elsewhere fails."""
    from django.apps import apps

    return project(apps.get_model("pgcatalog", "PgFieldZoo").objects.order_by("pk"), (kind, fields))


def _holds_none(node: Any) -> bool:
    if node == "NoneType":  # snapshot_value(None) is ("NoneType", None)
        return True
    # Django reads the NULL of a text column as `""` there: `("str", "")`, or `(name, "str", "")` in a dict.
    if VENDOR == "oracle" and isinstance(node, tuple) and node[-2:] == ("str", ""):
        return True
    return isinstance(node, tuple) and any(_holds_none(item) for item in node)


def rows_with_none(outcome: Outcome) -> int:
    """How many rows of a list outcome hold at least one None value (a NULL join, say)."""
    return sum(_holds_none(row) for row in outcome.rows)
