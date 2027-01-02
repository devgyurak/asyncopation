"""Helpers for the `FETCH_RAISE_PEERS` unit tests (ADR-0010 Decision 1; no database: unit tests
run under pytest-django's database blocker, so a fetch that queried would raise `RuntimeError`)."""

from __future__ import annotations

import copy
import pickle
import pickletools
from collections.abc import Callable
from typing import Any

import pytest
from django.apps.registry import Apps
from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types
from django.db import models

from asyncopation._django import query as dq
from harness.catalog.models import Author, AuthorProfile, Book, Comment, Restaurant

# A reverse one-to-one whose accessor (`passport`) differs from its related query name, which
# Django's message uses; private registry, no table.
_registry = Apps()


def _meta() -> type:
    return type("Meta", (), {"app_label": "fetch_modes_unit", "apps": _registry})


class Traveller(models.Model):
    Meta = _meta()

    def __str__(self) -> str:
        return f"traveller {self.pk}"


class Passport(models.Model):
    traveller = models.OneToOneField(
        Traveller,
        on_delete=models.CASCADE,
        related_name="passport",
        related_query_name="travel_document",
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"passport {self.pk}"


def _saved(instance: Any, mode: Any) -> Any:
    """``instance`` as if loaded from the database in ``mode`` (no relation cached)."""
    instance._state.adding = False
    instance._state.db = "default"
    instance._state.fetch_mode = mode
    return instance


def _book(mode: Any) -> Book:
    return _saved(Book(pk=1, title="t", author_id=2), mode)


def _book_with_deferred_title(mode: Any) -> Book:
    book = _book(mode)
    del book.__dict__["title"]
    return book


def _book_with_deferred_author_id(mode: Any) -> Book:
    book = _book(mode)
    del book.__dict__["author_id"]
    return book


def _profile(mode: Any) -> AuthorProfile:
    return _saved(AuthorProfile(pk=7, author_id=2), mode)


def _traveller(mode: Any) -> Traveller:
    return _saved(Traveller(pk=8), mode)


def _author(mode: Any) -> Author:
    return _saved(Author(pk=2, name="a"), mode)


def _comment(mode: Any) -> Comment:
    return _saved(Comment(pk=3, content_type_id=4, object_id=5), mode)


def _restaurant_with_deferred_parent_field(mode: Any) -> Restaurant:
    restaurant = _saved(Restaurant(pk=6, place_ptr_id=6), mode)
    del restaurant.__dict__["name"]
    return restaurant


# (instance builder, attribute that needs a fetch): one per Django fetcher, and a deferred field of
# an MTI parent (the forward one-to-one parent link `place_ptr` is covered by `Restaurant.place_ptr`).
FETCHERS = [
    pytest.param(_book, "author", id="forward-fk"),
    pytest.param(_profile, "author", id="forward-one-to-one"),
    pytest.param(_restaurant_with_deferred_parent_field, "place_ptr", id="mti-parent-link"),
    pytest.param(_author, "profile", id="reverse-one-to-one"),
    pytest.param(_traveller, "passport", id="reverse-one-to-one-with-a-related-query-name"),
    pytest.param(_comment, "target", id="generic-foreign-key"),
    pytest.param(_book_with_deferred_title, "title", id="deferred-field"),
    pytest.param(_book_with_deferred_author_id, "author_id", id="deferred-fk-attname"),
    pytest.param(_restaurant_with_deferred_parent_field, "name", id="deferred-parent-field"),
]


def blocked_error(build: Callable[[Any], Any], name: str, mode: Any) -> FieldFetchBlocked:
    """The `FieldFetchBlocked` that reading ``name`` raises on an instance in ``mode``."""
    instance = build(mode)
    with pytest.raises(FieldFetchBlocked) as caught:
        getattr(instance, name)
    return caught.value


def message_and_notes(error: BaseException) -> tuple[str, list[str]]:
    return str(error), list(getattr(error, "__notes__", []))


def pickle_globals(obj: Any) -> list[str]:
    """The ``module name`` pairs a protocol 2 pickle of ``obj`` references (``GLOBAL`` opcodes)."""
    return [
        str(arg)
        for opcode, arg, _ in pickletools.genops(pickle.dumps(obj, protocol=2))
        if opcode.name == "GLOBAL"
    ]


def round_tripped(obj: Any) -> Any:
    return pickle.loads(pickle.dumps(obj))


def unpickled_instance_mode(mode: Any) -> Any:
    """The fetch mode of a pickled and unpickled `Book` loaded in ``mode`` with a peers list."""
    book = _book(mode)
    dq.set_peers(book, [])
    return round_tripped(book)._state.fetch_mode


def unpickled_queryset_mode(mode: Any) -> Any:
    """The fetch mode of a pickled and unpickled QuerySet in ``mode`` (its cache is filled first:
    pickling an unevaluated QuerySet evaluates it)."""
    queryset = Book.objects.all().fetch_mode(mode)  # ty: ignore[missing-attribute] - missing from django-types
    dq.set_cached_result(queryset, [])
    return dq.queryset_fetch_mode(round_tripped(queryset))


COPIES = [
    pytest.param(copy.copy, id="copy"),
    pytest.param(copy.deepcopy, id="deepcopy"),
    pytest.param(round_tripped, id="pickle"),
]
