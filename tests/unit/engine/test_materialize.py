"""`materialize` builds the same results as Django's own iterables from the same fixed rows."""

import pytest

from tests.support.deprecations import build_recording, categories
from tests.support.engine.catalog import known_author
from tests.support.engine.stages import (
    WEAK_REF_NONE,
    access_error,
    attribute_values,
    blocked_access,
    cached_flags,
    cached_related,
    django_materialized,
    fetch_mode_names,
    installs_ported_populate,
    materialize_error,
    materialized,
    none_flags,
    peer_shape,
    related_objects,
    same_object_flags,
    snapshots,
)

CASES = [
    "book_all",
    "book_select_related_author",
    "book_annotated",
    "book_only_title",
    "author_select_related_publisher",
    "values",
    "values_list",
    "values_list_flat",
    "values_list_named",
    "author_books",
    "author_books_select_related",
    "author_books_only_title",
    "category_select_related_grandparent",
    "place_select_related_restaurant",
    "restaurant_all",
    "restaurant_select_related_owner",
]


@pytest.mark.parametrize("name", CASES)
def test_materialize_equals_the_django_iterable_on_the_same_rows(alias, name):
    # when
    ours, django = snapshots(name, alias)
    # then
    assert ours == django


@pytest.mark.parametrize(
    ("name", "count"),
    [("book_all", 3), ("values", 2), ("values_list_flat", 2), ("values_list_named", 2)],
)
def test_materialize_returns_one_item_per_row(alias, name, count):
    # when
    result = materialized(name, alias)
    # then
    assert len(result) == count


def test_materialize_sets_annotation_columns_on_the_instances(alias):
    # when
    result = materialized("book_annotated", alias)
    # then
    assert attribute_values(result, "double_pages") == [240, 0, 1998]


def test_materialize_populates_select_related_objects(alias):
    # when
    result = materialized("book_select_related_author", alias)
    # then
    assert attribute_values(attribute_values(result, "author"), "name") == ["ann", "bob", "ann"]


def test_materialize_caches_a_null_select_related_as_none(alias):
    # when
    result = materialized("author_select_related_publisher", alias)
    # then
    assert none_flags(attribute_values(result, "publisher")) == [False, True]
    assert "publisher" in result[1]._state.fields_cache


def test_materialize_caches_a_null_parent_and_a_null_grandparent_as_none(alias):
    # when
    result = materialized("category_select_related_grandparent", alias)
    parents = cached_related(result, "parent")
    # then: the root has no parent, the child of the root no grandparent (loaded as None)
    assert none_flags(parents) == [False, False, True]
    assert none_flags(cached_related(parents[:2], "parent")) == [False, True]
    assert cached_flags(result, "parent") == [True, True, True]
    assert cached_flags(parents[:2], "parent") == [True, True]


def test_materialize_populates_a_multi_table_child_from_its_parent(alias):
    # when
    result = materialized("place_select_related_restaurant", alias)
    # then
    assert none_flags(cached_related(result, "restaurant")) == [False, True]
    assert cached_flags(result, "restaurant") == [True, True]
    assert result[0].restaurant.serves_pizza is True
    assert result[0].restaurant.name == "place-1"


def test_materialize_populates_the_parent_foreign_key_of_a_multi_table_child(alias):
    # when
    result = materialized("restaurant_select_related_owner", alias)
    owners = cached_related(result, "owner")
    # then
    assert none_flags(owners) == [False, True]
    assert cached_flags(result, "owner") == [True, True]
    assert owners[0].name == "ann"


def test_materialize_applies_field_converters(alias):
    # when
    result = materialized("book_all", alias)
    # then
    assert attribute_values(result, "metadata") == [{"k": 1}, {}, [1, 2]]


def test_materialize_shares_one_peer_list_under_fetch_peers(alias):
    # when
    ours, django = (
        peer_shape(materialized("book_peers", alias)),
        peer_shape(django_materialized("book_peers", alias)),
    )
    # then
    assert ours == django == (1, 3, True)


def test_materialize_shares_one_peer_list_under_fetch_raise_peers(alias):
    # when
    ours, django = (
        peer_shape(materialized("book_raise_peers", alias)),
        peer_shape(django_materialized("book_raise_peers", alias)),
    )
    # then
    assert ours == django == (1, 3, True)


def test_materialize_blocks_deferred_access_under_fetch_raise_peers(alias):
    # when
    ours = access_error(materialized("book_only_raise_peers", alias), "price")
    django = access_error(django_materialized("book_only_raise_peers", alias), "price")
    # then
    assert ours == django == "FieldFetchBlocked"


def test_materialize_has_no_peers_under_the_default_fetch_mode(alias):
    # when
    shape = peer_shape(materialized("book_all", alias))
    # then
    assert shape == peer_shape(django_materialized("book_all", alias))
    assert shape == (1, 0, False)


def test_materialize_blocks_deferred_access_under_fetch_raise(alias):
    # when
    ours = access_error(materialized("book_only_raise", alias), "price")
    django = access_error(django_materialized("book_only_raise", alias), "price")
    # then
    assert ours == django == "FieldFetchBlocked"


def test_materialize_keeps_loaded_fields_readable_under_fetch_raise(alias):
    # when
    result = materialized("book_only_raise", alias)
    # then
    assert attribute_values(result, "title") == ["alpha", "beta"]


def test_materialize_sets_the_known_related_object_of_a_related_manager_queryset(alias):
    # when
    result = materialized("author_books", alias)
    # then
    assert same_object_flags(cached_related(result, "author"), known_author(alias)) == [
        True,
        False,
        True,
    ]


def test_materialize_leaves_the_relation_uncached_for_rows_of_another_parent(alias):
    # when
    result = materialized("author_books", alias)
    # then
    assert none_flags(cached_related(result, "author")) == [False, True, False]


def test_materialize_prefers_the_select_related_object_over_the_known_related_object(alias):
    # when
    result = materialized("author_books_select_related", alias)
    # then
    assert same_object_flags(cached_related(result, "author"), known_author(alias)) == [False] * 3
    assert attribute_values(cached_related(result, "author"), "name") == ["ann", "bob", "ann"]


def test_materialize_skips_the_known_related_object_when_the_fk_attname_is_deferred(alias):
    # when
    result = materialized("author_books_only_title", alias)
    # then
    assert none_flags(cached_related(result, "author")) == [True, True]


def test_materialize_blocks_deferred_access_of_a_from_db_override_without_fetch_mode(alias):
    # given: Django binds such a from_db() without the mode, so its instances stay FETCH_ONE (#81)
    result, _caught = build_recording(lambda: materialized("legacy_book_deferred_raise", alias))
    # when
    error = access_error(result, "title")
    # then
    assert error == "FieldFetchBlocked"


def test_materialize_gives_every_root_instance_of_a_legacy_from_db_the_queryset_mode(alias):
    # when
    result, _caught = build_recording(lambda: materialized("legacy_book_deferred_raise", alias))
    # then
    assert fetch_mode_names(result) == ["FetchRaise", "FetchRaise"]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(("author",), id="select-related"),
        pytest.param(("author", "publisher"), id="nested-select-related"),
    ],
)
def test_materialize_gives_select_related_legacy_from_db_instances_the_queryset_mode(alias, path):
    # when
    result, _caught = build_recording(lambda: materialized("legacy_related_raise", alias))
    # then
    assert fetch_mode_names(result, *path) == ["FetchRaise"]


@pytest.mark.parametrize(
    ("name", "path"),
    [
        pytest.param("legacy_book_deferred_raise", (), id="root"),
        pytest.param("legacy_related_raise", ("author",), id="select-related"),
        pytest.param("legacy_related_raise", ("author", "publisher"), id="nested-select-related"),
    ],
)
def test_django_leaves_legacy_from_db_instances_in_fetch_one(alias, name, path):
    # when: the reference the materializer deliberately departs from (ADR-0006 Decision 4)
    result, _caught = build_recording(lambda: django_materialized(name, alias))
    # then
    assert set(fetch_mode_names(result, *path)) == {"FetchOne"}


def test_django_keeps_the_queryset_mode_of_its_own_from_db(alias):
    # when: the control: the root model of the case has Django's own from_db()
    result, _caught = build_recording(lambda: django_materialized("legacy_related_raise", alias))
    # then
    assert fetch_mode_names(result) == ["FetchRaise"]


def test_materialize_replaces_a_fetch_mode_a_legacy_from_db_sets_itself(alias):
    # when: the override sets FETCH_PEERS; the QuerySet's raising mode wins
    result, _caught = build_recording(lambda: materialized("legacy_self_mode_raise", alias))
    # then
    assert fetch_mode_names(result) == ["FetchRaise", "FetchRaise"]


def test_materialize_passes_through_the_none_a_legacy_from_db_returns(alias):
    # when
    ours, _caught = build_recording(lambda: materialized("legacy_none_raise", alias))
    django, _django_caught = build_recording(
        lambda: django_materialized("legacy_none_raise", alias)
    )
    # then
    assert ours == django == [None, None]


@pytest.mark.parametrize(
    ("name", "count"),
    [
        pytest.param("legacy_book_deferred_raise", 1, id="root-two-rows"),
        pytest.param("legacy_related_raise", 2, id="two-select-related-levels"),
    ],
)
def test_materialize_warns_like_django_for_a_legacy_from_db(alias, name, count):
    # when
    _ours, ours_caught = build_recording(lambda: materialized(name, alias))
    _django, django_caught = build_recording(lambda: django_materialized(name, alias))
    # then: once per binding (the root, each select_related level), not once per row
    assert ours_caught == django_caught
    assert categories(ours_caught) == ("RemovedInDjango2028Warning",) * count


@pytest.mark.parametrize(
    ("name", "path"),
    [
        pytest.param("legacy_book_peers", (), id="root"),
        pytest.param("legacy_related_peers", ("author",), id="select-related"),
    ],
)
def test_materialize_keeps_fetch_peers_on_legacy_from_db_instances(alias, name, path):
    # when
    result, _caught = build_recording(lambda: materialized(name, alias))
    # then
    assert set(fetch_mode_names(result, *path)) == {"FetchPeers"}


def test_materialize_shares_one_peer_list_across_select_related_legacy_instances_like_django(
    alias,
):
    # when
    ours, _caught = build_recording(
        lambda: peer_shape(related_objects(materialized("legacy_related_peers", alias), "author"))
    )
    django, _django_caught = build_recording(
        lambda: peer_shape(
            related_objects(django_materialized("legacy_related_peers", alias), "author")
        )
    )
    # then
    assert ours == django == (1, 2, True)


def test_materialize_shares_one_peer_list_across_legacy_from_db_instances_like_django(alias):
    # when
    ours, _caught = build_recording(lambda: peer_shape(materialized("legacy_book_peers", alias)))
    django, _django_caught = build_recording(
        lambda: peer_shape(django_materialized("legacy_book_peers", alias))
    )
    # then
    assert ours == django == (1, 2, True)


# -- legacy from_db() overrides in FETCH_RAISE_PEERS (#15, ADR-0006 Decision 4 / Validation) -------


@pytest.mark.parametrize(
    ("name", "path"),
    [
        pytest.param("legacy_book_raise_peers", (), id="root"),
        pytest.param("legacy_related_raise_peers", ("author",), id="select-related"),
        pytest.param(
            "legacy_related_raise_peers", ("author", "publisher"), id="nested-select-related"
        ),
    ],
)
def test_materialize_gives_legacy_from_db_instances_fetch_raise_peers(alias, name, path):
    # when
    result, _caught = build_recording(lambda: materialized(name, alias))
    # then
    assert set(fetch_mode_names(result, *path)) == {"FetchRaisePeers"}


@pytest.mark.parametrize(
    ("name", "path"),
    [
        pytest.param("legacy_book_raise_peers", (), id="root"),
        pytest.param("legacy_related_raise_peers", ("author",), id="select-related"),
        pytest.param(
            "legacy_related_raise_peers", ("author", "publisher"), id="nested-select-related"
        ),
    ],
)
def test_materialize_shares_one_peers_list_per_level_of_legacy_from_db_instances(alias, name, path):
    # when
    shape, _caught = build_recording(
        lambda: peer_shape(related_objects(materialized(name, alias), *path))
    )
    # then
    assert shape == (1, 2, True)


@pytest.mark.parametrize(
    ("name", "path", "attribute"),
    [
        pytest.param("legacy_book_raise_peers", (), "title", id="root-deferred-field"),
        pytest.param(
            "legacy_related_level1_raise_peers", ("author",), "publisher", id="select-related"
        ),
        pytest.param(
            "legacy_related_level2_deferred_raise_peers",
            ("author", "publisher"),
            "name",
            id="nested-select-related-deferred-field",
        ),
    ],
)
def test_a_blocked_access_of_a_legacy_from_db_instance_names_afetch(alias, name, path, attribute):
    # when
    result, _caught = build_recording(lambda: related_objects(materialized(name, alias), *path))
    # then
    assert blocked_access(result, attribute) == (
        "FieldFetchBlocked",
        (f'Load it first with: await afetch(instance, "{attribute}")',),
    )


def test_materialize_passes_through_the_none_a_legacy_from_db_returns_in_fetch_raise_peers(alias):
    # when
    result, _caught = build_recording(lambda: materialized("legacy_none_raise_peers", alias))
    # then: like FETCH_RAISE; a None is no peer
    assert result == [None, None]


@pytest.mark.parametrize("name", ["legacy_none_related_raise_peers", "legacy_none_related_raise"])
def test_materialize_caches_the_none_a_select_related_legacy_from_db_returns(alias, name):
    # when
    result, _caught = build_recording(lambda: materialized(name, alias))
    # then: cached (not merely missing) as None
    assert cached_flags(result, "author") == [True, True]
    assert cached_related(result, "author") == [None, None]


def test_a_none_select_related_legacy_from_db_matches_django_in_fetch_raise(alias):
    # when
    (ours, django), _caught = build_recording(lambda: snapshots("legacy_none_related_raise", alias))
    # then
    assert ours == django


@pytest.mark.parametrize(
    "name", ["legacy_none_related_raise_peers", "current_none_related_raise_peers"]
)
def test_the_roots_over_a_none_select_related_level_still_share_their_peers_list(alias, name):
    # when
    shape, _caught = build_recording(lambda: peer_shape(materialized(name, alias)))
    # then
    assert shape == (1, 2, True)


@pytest.mark.parametrize("name", ["legacy_none_peers", "legacy_none_related_peers"])
def test_django_fetch_peers_fails_on_a_none_from_db(alias, name):
    # when: Django's iterable and populator add the None to the peers list (`weak_ref(None)`)
    error, _caught = build_recording(
        lambda: materialize_error(lambda: django_materialized(name, alias))
    )
    # then: the deliberate difference above (ADR-0006 Decision 4)
    assert error == WEAK_REF_NONE


def test_materialize_passes_through_the_none_a_current_from_db_returns_at_the_root(alias):
    # when: the root guard applies to every from_db() result
    result, _caught = build_recording(lambda: materialized("current_none_raise_peers", alias))
    # then
    assert result == [None, None]


def test_materialize_caches_the_none_a_current_from_db_returns_at_a_select_related_level(alias):
    # when: every populator of a model that overrides from_db() gets the guard
    result, _caught = build_recording(
        lambda: materialized("current_none_related_raise_peers", alias)
    )
    # then
    assert cached_flags(result, "author") == [True, True]
    assert cached_related(result, "author") == [None, None]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("legacy_related_raise_peers", True, id="deprecated-override"),
        pytest.param("current_none_related_raise_peers", True, id="current-override"),
        pytest.param("book_select_related_author", False, id="no-override"),
    ],
)
def test_only_the_populators_of_a_from_db_override_get_the_ported_populate(alias, name, expected):
    # when
    installed, _caught = build_recording(lambda: installs_ported_populate(name, alias))
    # then: models without an override keep Django's populate
    assert installed is expected
