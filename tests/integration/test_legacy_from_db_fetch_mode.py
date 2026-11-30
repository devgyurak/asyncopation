"""Instances of a model whose `from_db()` override does not accept `fetch_mode` (deprecated in
Django 6.1) keep the raising fetch mode through `aq()` / `Model.aobjects` (#81, ADR-0006 Decision
4): Django binds such an override without the mode and leaves its instances in `FETCH_ONE`, so a
lazy access would raise `SynchronousOnlyOperation` instead of `FieldFetchBlocked`. The rows match
the sync ORM; the fetch mode deliberately does not."""

import pytest

from asyncopation import aq
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.deprecations import differential_allowing_warnings, evaluation_recording
from tests.support.engine.stages import access_error
from tests.support.legacy_models import BookOfLegacyAuthor, LegacyFromDbBook

pytestmark = XFAIL_UNTIL_ASYNCMY


@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(
            lambda: aq(LegacyFromDbBook.objects.defer("title").order_by("pk")[:1]).alist(), id="aq"
        ),
        pytest.param(
            lambda: LegacyFromDbBook.aobjects.defer("title").order_by("pk")[:1].alist(),
            id="aobjects",
        ),
    ],
)
async def test_deferred_access_of_a_from_db_override_without_fetch_mode_is_blocked(
    async_env, evaluate
):
    # given
    rows, _caught = await evaluation_recording(evaluate)
    # when
    error = access_error(rows, "title")
    # then
    assert error == "FieldFetchBlocked"


@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(
            lambda: aq(
                BookOfLegacyAuthor.objects.select_related("author")
                .filter(author__publisher__isnull=False)
                .order_by("pk")[:1]
            ).alist(),
            id="aq",
        ),
        pytest.param(
            lambda: (
                BookOfLegacyAuthor.aobjects.select_related("author")
                .filter(author__publisher__isnull=False)
                .order_by("pk")[:1]
                .alist()
            ),
            id="aobjects",
        ),
    ],
)
async def test_unloaded_relation_of_a_select_related_from_db_override_is_blocked(
    async_env, evaluate
):
    # given: the author is loaded through select_related, its publisher is not
    rows, _caught = await evaluation_recording(evaluate)
    # when
    error = access_error([rows[0].author], "publisher")
    # then
    assert error == "FieldFetchBlocked"


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(
            lambda _pk: aq(LegacyFromDbBook.objects.defer("title").order_by("pk")).afirst(),
            id="aq-afirst",
        ),
        pytest.param(
            lambda _pk: LegacyFromDbBook.aobjects.defer("title").order_by("pk").afirst(),
            id="aobjects-afirst",
        ),
        pytest.param(
            lambda pk: aq(LegacyFromDbBook.objects.defer("title")).aget(pk=pk), id="aq-aget"
        ),
        pytest.param(
            lambda pk: LegacyFromDbBook.aobjects.defer("title").aget(pk=pk), id="aobjects-aget"
        ),
    ],
)
async def test_single_read_of_a_from_db_override_without_fetch_mode_blocks_deferred_access(
    async_env, book_pk, read
):
    # given
    row, _caught = await evaluation_recording(lambda: read(book_pk))
    # when
    error = access_error([row], "title")
    # then
    assert error == "FieldFetchBlocked"


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: LegacyFromDbBook.objects.order_by("pk"), id="root"),
        pytest.param(
            lambda: BookOfLegacyAuthor.objects.select_related("author__publisher").order_by("pk"),
            id="nested-select-related",
        ),
    ],
)
async def test_rows_of_a_from_db_override_without_fetch_mode_match_sync(async_env, build):
    # when
    warned = await differential_allowing_warnings(build)
    # then
    assert warned.async_warnings == warned.sync_warnings
    assert len(warned.result.sync_outcome.rows) > 0
    assert warned.result.async_outcome == warned.result.sync_outcome
