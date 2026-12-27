"""Fields of the harness models that depend on the database."""

from __future__ import annotations

from typing import Any

from django.db import models

from harness.settings import VENDOR


class ShortJSONField(models.JSONField):
    """JSON in a text column of up to 2000 characters. Oracle has it in an NCLOB otherwise, which it refuses in a `DISTINCT`,
    a `GROUP BY` and a `UNION`: Django selects every column there, so no such query of the model would work."""

    def db_type(self, connection: Any) -> str:
        return "NVARCHAR2(2000)"

    def db_check(self, connection: Any) -> None:
        """No `IS JSON`: python-oracledb gives such a column as a dict, which Django turns off for an NCLOB only."""
        return


def comparable_text() -> models.Field:
    """The same for a `TextField`. `Comment.body` and `FieldZoo.text` stay in an NCLOB."""
    return models.CharField(max_length=2000) if VENDOR == "oracle" else models.TextField()


def comparable_json(**kwargs: Any) -> models.JSONField:
    """A `JSONField` whose model can be used in every query on every database."""
    return ShortJSONField(**kwargs) if VENDOR == "oracle" else models.JSONField(**kwargs)
