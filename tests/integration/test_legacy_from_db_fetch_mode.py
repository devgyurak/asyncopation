"""Instances of a model whose `from_db()` override does not accept `fetch_mode` (deprecated in
Django 6.1) keep the raising fetch mode through `aq()` / `Model.aobjects` (#81, ADR-0006 Decision
4): Django binds such an override without the mode and leaves its instances in `FETCH_ONE`, so a
lazy access would raise `SynchronousOnlyOperation` instead of `FieldFetchBlocked`. The rows match
the sync ORM; the fetch mode deliberately does not."""

import pytest

from asyncopation import aq
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.deprecations import differential_allowing_warnings, evaluation_recording
from tests.support.engine.stages import (
    access_error,
    blocked_access,
    cached_flags,
    cached_related,
    fetch_mode_names,
    peer_shape,
    related_objects,
)
from tests.support.legacy_models import (
    BookOfLegacyAuthor,
    BookOfLegacyNoneAuthor,
    LegacyFromDbBook,
    LegacyNoneBook,
)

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
        pytest.param(lambda: LegacyNoneBook.objects.order_by("pk"), id="root-none"),
        pytest.param(
            lambda: BookOfLegacyNoneAuthor.objects.select_related("author").order_by("pk"),
            id="select-related-none",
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


# -- FETCH_RAISE_PEERS, the mode aq() / aobjects apply (#15, ADR-0006 Decision 4 and Validation) --

_ROOTS = [
    pytest.param(lambda: aq(LegacyFromDbBook.objects.order_by("pk")[:2]).alist(), id="aq"),
    pytest.param(lambda: LegacyFromDbBook.aobjects.order_by("pk")[:2].alist(), id="aobjects"),
]
_TWO_LEVELS = [
    pytest.param(
        lambda: aq(
            BookOfLegacyAuthor.objects.select_related("author__publisher")
            .filter(author__publisher__isnull=False)
            .order_by("pk")[:2]
        ).alist(),
        id="aq",
    ),
    pytest.param(
        lambda: (
            BookOfLegacyAuthor.aobjects.select_related("author__publisher")
            .filter(author__publisher__isnull=False)
            .order_by("pk")[:2]
            .alist()
        ),
        id="aobjects",
    ),
]
_LEVELS = [
    pytest.param(("author",), id="select-related"),
    pytest.param(("author", "publisher"), id="nested-select-related"),
]
_NONE_ROOTS = [
    pytest.param(lambda: aq(LegacyNoneBook.objects.order_by("pk")[:2]).alist(), id="aq"),
    pytest.param(lambda: LegacyNoneBook.aobjects.order_by("pk")[:2].alist(), id="aobjects"),
]
_NONE_RELATED = [
    pytest.param(
        lambda: aq(
            BookOfLegacyNoneAuthor.objects.select_related("author").order_by("pk")[:2]
        ).alist(),
        id="aq",
    ),
    pytest.param(
        lambda: BookOfLegacyNoneAuthor.aobjects.select_related("author").order_by("pk")[:2].alist(),
        id="aobjects",
    ),
]


@pytest.mark.parametrize("evaluate", _ROOTS)
async def test_legacy_from_db_rows_are_fetch_raise_peers(async_env, evaluate):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then
    assert set(fetch_mode_names(rows)) == {"FetchRaisePeers"}


@pytest.mark.parametrize("evaluate", _ROOTS)
async def test_legacy_from_db_rows_share_one_peers_list(async_env, evaluate):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then
    assert peer_shape(rows) == (1, 2, True)


@pytest.mark.parametrize("path", _LEVELS)
@pytest.mark.parametrize("evaluate", _TWO_LEVELS)
async def test_select_related_legacy_from_db_objects_are_fetch_raise_peers(
    async_env, evaluate, path
):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then
    assert set(fetch_mode_names(rows, *path)) == {"FetchRaisePeers"}


@pytest.mark.parametrize("path", _LEVELS)
@pytest.mark.parametrize("evaluate", _TWO_LEVELS)
async def test_select_related_legacy_from_db_objects_share_their_level_s_peers_list(
    async_env, evaluate, path
):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then
    assert peer_shape(related_objects(rows, *path)) == (1, 2, True)


@pytest.mark.parametrize(
    ("evaluate", "path", "attribute"),
    [
        pytest.param(
            lambda: aq(LegacyFromDbBook.objects.defer("title").order_by("pk")[:1]).alist(),
            (),
            "title",
            id="aq-root-deferred-field",
        ),
        pytest.param(
            lambda: (
                BookOfLegacyAuthor.aobjects.select_related("author")
                .filter(author__publisher__isnull=False)
                .order_by("pk")[:1]
                .alist()
            ),
            ("author",),
            "publisher",
            id="aobjects-select-related-relation",
        ),
    ],
)
async def test_a_blocked_access_of_a_legacy_from_db_object_names_afetch(
    async_env, evaluate, path, attribute
):
    # given
    rows, _caught = await evaluation_recording(evaluate)
    # when
    access = blocked_access(related_objects(rows, *path), attribute)
    # then
    assert access == (
        "FieldFetchBlocked",
        (f'Load it first with: await afetch(instance, "{attribute}")',),
    )


@pytest.mark.parametrize("evaluate", _NONE_ROOTS)
async def test_the_none_a_legacy_from_db_returns_is_passed_through(async_env, evaluate):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then: a None is no peer (Django's FETCH_PEERS raises TypeError here)
    assert rows == [None, None]


@pytest.mark.parametrize("evaluate", _NONE_RELATED)
async def test_a_none_select_related_legacy_from_db_is_cached_as_none(async_env, evaluate):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then: cached (not merely missing) as None
    assert cached_flags(rows, "author") == [True, True]
    assert cached_related(rows, "author") == [None, None]


@pytest.mark.parametrize("evaluate", _NONE_RELATED)
async def test_the_rows_over_a_none_select_related_level_stay_peers(async_env, evaluate):
    # when
    rows, _caught = await evaluation_recording(evaluate)
    # then
    assert peer_shape(rows) == (1, 2, True)
