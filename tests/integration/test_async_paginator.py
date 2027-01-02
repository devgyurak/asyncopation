"""Django's ``AsyncPaginator`` takes the QuerySets of ``aq()`` and ``aobjects``, and answers what ``Paginator``
answers for Django's, with as many queries (#196)."""

import pytest
from django.core.paginator import (
    AsyncPaginator,  # ty: ignore[missing-module-member] - missing from django-types
    Paginator,
    UnorderedObjectListWarning,
)

from asyncopation import SyncEvaluationError, aq
from harness.catalog.models import Book
from tests.support.capture.counts import counted_async
from tests.support.paginated import (
    CASES,
    compared,
    every_page,
    in_a_template,
    queries_of_django_s_queryset,
    viewed,
)


@pytest.mark.parametrize("read", ["loop", "list"])
@pytest.mark.parametrize("name", CASES)
async def test_a_page_answers_as_django_s(async_env, name, read):
    # when
    outcome = await compared(CASES[name], read)
    # then
    assert outcome.ours == outcome.django
    assert outcome.our_queries == outcome.django_queries


async def test_a_page_takes_two_queries(async_env):
    # when
    outcome = await compared(CASES["middle-page"])
    # then: the count and the rows
    assert outcome.our_queries == (("default", 2),)


async def test_orphans_are_on_the_last_page(async_env):
    # when
    outcome = await compared(CASES["orphans-join-the-last-page"])
    # then
    assert outcome.ours == outcome.django
    assert outcome.our_length == 7


@pytest.mark.parametrize("given", [{}, {"page": "2"}, {"page": "x"}, {"page": "999"}])
async def test_the_view_of_the_guide_takes_two_queries(async_env, given):
    # when
    django, ours, queries = await viewed(given)
    # then
    assert ours == django
    assert ours["books"]
    assert queries == (("default", 2),)


@pytest.mark.parametrize("language", ["-ES", "-KO", "-PT"])
@pytest.mark.parametrize("given", [{}, {"page": "2"}])
async def test_the_view_of_a_translation_is_the_same(async_env, given, language):
    # when
    django, ours, queries = await viewed(given, language)
    # then
    assert ours == django
    assert queries == (("default", 2),)


async def test_a_template_loops_over_a_page_that_was_read(async_env):
    # when
    titles, shown = await in_a_template()
    # then: and `has_next`, which an async page does not have, shows nothing
    assert titles
    assert shown == titles


async def test_a_queryset_of_django_is_read_on_django_s_connection(async_env):
    # when
    ours, in_thread = await queries_of_django_s_queryset()
    # then
    assert (ours, in_thread) == ((("default", 0),), (("default", 2),))


async def test_a_loop_over_the_paginator_gives_every_page(async_env):
    # when
    django, ours = await every_page(per_page=4)
    # then
    assert len(django) > 2
    assert ours == django


async def test_a_manager_has_to_become_a_queryset(async_env):
    # given
    paginator = AsyncPaginator(Book.aobjects, 4)
    # when / then
    with pytest.raises(TypeError, match="not subscriptable"):
        await paginator.apage(1)


async def test_the_synchronous_paginator_is_refused_without_a_query(async_env):
    # given
    paginator = Paginator(aq(Book.objects.order_by("pk")), 4)

    async def first_page():
        with pytest.raises(SyncEvaluationError, match="acount"):
            paginator.page(1)

    # when
    _, queries = await counted_async(first_page)
    # then
    assert queries == (("default", 0),)


def test_rows_without_an_order_give_django_s_warning():
    # when / then
    with pytest.warns(UnorderedObjectListWarning, match="unordered object_list"):
        AsyncPaginator(aq(Book.objects.order_by()), 4)
