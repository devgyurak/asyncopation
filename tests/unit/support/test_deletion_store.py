"""The in-memory store that answers the collect core's `Evaluate` requests in the unit tests
(`tests/support/deletion/store.py`): it reads `exact` / `in` / `isnull` lookups on the model's
own table under `AND` / `OR` / `NOT`, returns fresh copies sorted by pk as loaded from the
QuerySet's alias (a proxy QuerySet gets proxy instances of the concrete model's rows), and refuses what it cannot read (a join, another lookup) instead of answering
wrongly."""

import pytest
from django.db.models import Q

from harness.catalog.models import Hub, Rim, Spoke
from tests.support.deletion.models import OwnerProxy, Ticket
from tests.support.deletion.store import (
    HUB_PK,
    UnsupportedFilter,
    classes_and_pks,
    pks_of,
    seeded_store,
    stored,
    where_shape,
)

ALIAS = "store-alias"


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(lambda: Hub.objects.filter(name="hub-2"), [HUB_PK + 2], id="exact"),
        pytest.param(
            lambda: Hub.objects.filter(name__in=["hub-4", "hub-1"]),
            [HUB_PK + 1, HUB_PK + 4],
            id="in",
        ),
        pytest.param(
            lambda: Spoke.objects.filter(hub__in=[HUB_PK, HUB_PK + 1]),
            [100, 101, 102, 103],
            id="related-in",
        ),
        pytest.param(lambda: Spoke.objects.filter(hub__isnull=True), [199], id="isnull"),
        pytest.param(
            lambda: Hub.objects.filter(Q(name="hub-0") | Q(name="hub-5")),
            [HUB_PK, HUB_PK + 5],
            id="or",
        ),
        pytest.param(
            lambda: Hub.objects.exclude(pk__in=[-1, -2, 10, 11, 12, 13]),
            [HUB_PK + 4, HUB_PK + 5],
            id="not",
        ),
        pytest.param(lambda: Hub.objects.filter(pk__in=[]), [], id="nothing"),
    ],
)
def test_store_answers_the_rows_a_filter_selects_in_pk_order(build, expected):
    # given
    store = seeded_store()
    # when
    rows = store.answer(build().using(ALIAS))
    # then
    assert pks_of(rows) == expected


def test_store_answers_fresh_copies_loaded_from_the_queryset_s_alias():
    # given
    store = seeded_store()
    # when
    (row,) = store.answer(Hub.objects.using(ALIAS).filter(name="hub-2"))
    # then
    assert row is not stored(store, Hub, HUB_PK + 2)
    assert (row.pk, row._state.db, row._state.adding) == (HUB_PK + 2, ALIAS, False)


def test_store_answers_no_rows_for_a_model_it_does_not_hold():
    # given
    store = seeded_store()
    # when
    rows = store.answer(Rim.objects.using(ALIAS).filter(pk__in=[10**6]))
    # then
    assert rows == []


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: Rim.objects.filter(spoke__hub__name="hub-2"), id="join"),
        pytest.param(lambda: Hub.objects.filter(pk__gt=0), id="other-lookup"),
    ],
)
def test_store_refuses_a_filter_it_cannot_read(build):
    # given
    store = seeded_store()
    # when / then
    with pytest.raises(UnsupportedFilter):
        store.answer(build().using(ALIAS))


def test_where_shape_ignores_the_order_of_an_in_list():
    # given
    first = Hub.objects.filter(name__in=["hub-1", "hub-2"]).query.where
    second = Hub.objects.filter(name__in=["hub-2", "hub-1"]).query.where
    # when
    shapes = (where_shape(first), where_shape(second))
    # then
    assert shapes[0] == shapes[1]


def test_store_answers_a_proxy_queryset_with_proxy_instances_of_the_concrete_rows():
    # given
    store = seeded_store()
    # when
    rows = store.answer(OwnerProxy.objects.using(ALIAS).filter(code="a"))
    # then
    assert classes_and_pks(rows) == [("OwnerProxy", 1)]


def test_store_answers_a_to_field_relation_by_the_target_value():
    # given
    store = seeded_store()
    # when
    rows = store.answer(Ticket.objects.using(ALIAS).filter(owner__in=["a"]))
    # then
    assert pks_of(rows) == [1, 2]
