"""Throwaway multi-table-inheritance models with an ancestor OFF the primary-key chain, in a private
app registry (review M6 of #22).

``Kid(Base, Extra)``: ``Kid``'s pk is ``base_ptr`` (the parent link to ``Base``); the parent link to
``Extra`` (``extra_ptr``) is a plain one-to-one column. An update of an ``Extra`` field on ``Kid``
makes ``pre_sql_setup`` select ``Extra``'s pk beside ``Kid``'s (``related_ids_index`` points past
column 0) and filter the ``Extra`` UPDATE by that column; an update of a ``Base`` field uses
``Kid``'s pk (column 0). No harness model has a non-pk parent link.

The table names carry a per-run suffix (two checkouts sharing one test database cannot collide);
the live tests create and drop the tables with the schema editor (``create_tables`` /
``drop_tables``), the unit tests only compile.
"""

from __future__ import annotations

import uuid

from django.apps.registry import Apps
from django.db import models

registry = Apps()
LABEL = "update_mti_unit"
SUFFIX = uuid.uuid4().hex[:8]


def table(name: str) -> str:
    """The run's table name of ``name``."""
    return f"asyncop_mti_{name}_{SUFFIX}"


class Base(models.Model):
    """The first parent: ``Kid``'s pk chain."""

    base_id = models.AutoField(primary_key=True)
    title = models.CharField(max_length=20)

    class Meta:
        app_label = LABEL
        apps = registry
        db_table = table("base")

    def __str__(self) -> str:
        return self.title


class Extra(models.Model):
    """The second parent: reached through ``Kid.extra_ptr``, which is not the pk."""

    extra_id = models.AutoField(primary_key=True)
    label = models.CharField(max_length=20)

    class Meta:
        app_label = LABEL
        apps = registry
        db_table = table("extra")

    def __str__(self) -> str:
        return self.label


class Kid(Base, Extra):
    seats = models.IntegerField(default=0)

    class Meta:
        app_label = LABEL
        apps = registry
        db_table = table("kid")

    def __str__(self) -> str:
        return f"{self.title}/{self.label}"


MODELS: tuple[type[models.Model], ...] = (Base, Extra, Kid)
"""In creation order (the parents first)."""
