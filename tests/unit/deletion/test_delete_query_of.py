"""`delete_query_of` (ADR-0013 Decision 1): the QuerySet `adelete()` collects is Django's delete
query (`_for_write`, no select_for_update / select_related / ordering) without the user's
deferred loading (every collected instance is fully loaded, never lazy-loads) or prefetch lookups,
in `FETCH_RAISE_PEERS`; the user's QuerySet is left as it was."""

from harness.catalog.models import Spoke
from tests.support.deletion.scripted import (
    decorated_spokes,
    delete_query_aliases,
    delete_query_state,
    queryset_state,
)


def test_delete_query_of_clears_what_the_collected_instances_do_not_need():
    # given
    queryset = decorated_spokes()
    # when
    state = delete_query_state(queryset)
    # then
    assert state == (
        (frozenset(), True),  # deferred loading cleared
        (),  # no prefetch lookups
        "FetchRaisePeers",
        True,  # _for_write
        False,  # select_for_update
        False,  # select_related
        (),  # no order_by
        False,  # no default ordering
    )


def test_delete_query_of_asks_the_write_router():
    # given: a QuerySet without `select_for_update()`, which would mark it for write itself
    queryset = Spoke.objects.all()
    # when
    aliases = delete_query_aliases(queryset)
    # then: the collect reads and the deletes share the write alias, as in Django
    assert aliases == ("replica", "primary")


def test_delete_query_of_leaves_the_user_s_queryset_as_it_was():
    # given
    queryset = decorated_spokes()
    before = queryset_state(queryset)
    # when
    delete_query_state(queryset)
    # then
    assert queryset_state(queryset) == before
