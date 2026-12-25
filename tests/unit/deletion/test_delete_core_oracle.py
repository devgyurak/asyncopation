"""The delete core (ADR-0013 Decision 5) beside Django's `Collector.delete` over the same collect
(no database, `tests/support/deletion/delete_oracle.py`): the same transaction requests, statements
(SQL and parameters) and signals in the same order, and the same result, under seven receiver
scenarios. A `SendSignal` is asked only when a receiver would run, checked per instance and per
signal as `Signal.asend` returns early (review M3, re-review r3): none without receivers, only for
the model that has one, for the spokes once a hub's receiver connected theirs, not for the later
spokes once a spoke's `pre_delete` or `post_delete` receiver disconnected itself, and `post_delete`
alone for a model with only a `post_delete` receiver."""

import pytest

from tests.support.deletion.delete_oracle import (
    SCENARIO_NAMES,
    django_delete,
    identifier_quotes,
    our_delete,
    signal_events,
    signal_senders,
)

CASES = [
    pytest.param("hub-2", "postgresql", id="hub-2"),
    pytest.param("hub-2", "mysql", id="hub-2-mysql"),
    pytest.param("artist-2", "postgresql", id="artist-2"),
    pytest.param("composer-1", "postgresql", id="composer-1"),
    pytest.param("hubs-2-to-5", "postgresql", id="hubs-2-to-5"),
]


# --------------------------------------------------------------------------- against Django
@pytest.mark.parametrize("scenario", SCENARIO_NAMES)
@pytest.mark.parametrize(("case", "variant"), CASES)
def test_delete_core_makes_django_s_requests_in_django_s_order(alias, case, variant, scenario):
    # given
    django = django_delete(case, alias, scenario, variant)
    # when
    ours = our_delete(case, alias, scenario, variant)
    # then
    assert ours.events == django.events


@pytest.mark.parametrize("scenario", SCENARIO_NAMES)
@pytest.mark.parametrize(("case", "variant"), CASES)
def test_delete_core_returns_django_s_counts(alias, case, variant, scenario):
    # given
    django = django_delete(case, alias, scenario, variant)
    # when
    ours = our_delete(case, alias, scenario, variant)
    # then
    assert (ours.result, ours.error) == (django.result, None)


def test_delete_core_leaves_out_a_collected_model_whose_rows_are_gone_like_django(alias):
    # given: the spokes were deleted by someone else between the collect and their DELETE
    rows = [3, 1, 1, 1, 1, 0]
    django = django_delete("hub-2", alias, "no-receivers", answers=rows)
    # when
    ours = our_delete("hub-2", alias, "no-receivers", answers=rows)
    # then
    assert ours.result == django.result == (4, [("catalog.Rim", 3), ("catalog.Hub", 1)])


@pytest.mark.parametrize(
    ("variant", "quote"),
    [pytest.param("postgresql", '"', id="postgresql"), pytest.param("mysql", "`", id="mysql")],
)
def test_delete_core_oracle_compiles_both_sides_on_the_variant_s_backend(alias, variant, quote):
    # given
    django = django_delete("hub-2", alias, "no-receivers", variant)
    # when
    ours = our_delete("hub-2", alias, "no-receivers", variant)
    # then: not only the collect follows the variant, the SQL compiler does too
    assert identifier_quotes(django) == identifier_quotes(ours) == {quote}


# --------------------------------------------------------------------------- readable pins
def test_delete_core_asks_no_send_signal_without_receivers(alias):
    # when
    ours = our_delete("hub-2", alias, "no-receivers")
    # then
    assert signal_events(ours) == []


def test_delete_core_signals_only_the_model_that_has_receivers(alias):
    # when
    ours = our_delete("hub-2", alias, "receivers-for-spokes-only")
    # then: the three spokes, pre_delete and post_delete; never the hub
    assert signal_senders(ours) == {"catalog.Spoke"}
    assert len(signal_events(ours)) == 6


def test_delete_core_signals_receivers_a_receiver_connected_during_the_delete(alias):
    # when: the hub's pre_delete receiver connects the spokes' receivers
    ours = our_delete("hub-2", alias, "hub-receiver-connects-spoke-receivers")
    # then
    assert signal_senders(ours) == {"catalog.Hub", "catalog.Spoke"}
    assert len(signal_events(ours)) == 8


def test_delete_core_stops_signalling_once_the_last_receiver_disconnected(alias):
    # when: the spokes' only receiver disconnects itself at its first call
    ours = our_delete("hub-2", alias, "spoke-receiver-disconnects-itself")
    # then: checked per instance, so the later spokes are not signalled
    assert signal_events(ours) == [("signal", "pre_delete", "catalog.Spoke", 104)]


def test_delete_core_stops_post_delete_once_its_last_receiver_disconnected(alias):
    # when: the spokes' only post_delete receiver disconnects itself at its first call
    ours = our_delete("hub-2", alias, "spoke-post-delete-receiver-disconnects-itself")
    # then: checked per instance (the spokes are deleted in reverse order), so only the first
    assert signal_events(ours) == [("signal", "post_delete", "catalog.Spoke", 106)]


def test_delete_core_sends_post_delete_to_a_post_delete_only_receiver(alias):
    # when: Spoke has a post_delete receiver and no pre_delete one
    ours = our_delete("hub-2", alias, "spoke-post-delete-only")
    # then: post_delete for the three spokes, no pre_delete
    assert signal_events(ours) == [
        ("signal", "post_delete", "catalog.Spoke", 106),
        ("signal", "post_delete", "catalog.Spoke", 105),
        ("signal", "post_delete", "catalog.Spoke", 104),
    ]
