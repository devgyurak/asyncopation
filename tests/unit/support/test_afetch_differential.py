"""`state_of` of the `afetch()` differential tells apart what it must compare (no database)."""

import pytest

from tests.support.afetch_differential import state_of, state_samples


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("not-loaded", "loaded-as-none", id="missing-vs-none"),
        pytest.param("fetch-raise-peers", "fetch-peers", id="our-mode"),
        pytest.param("one-shared-peers-list", "a-peers-list-each", id="peers-groups"),
        pytest.param("unprepared", "prepared", id="prefetched-objects-cache"),
    ],
)
def test_state_of_tells_the_two_situations_apart_on_our_side(first, second):
    # given
    samples = state_samples()
    # when
    states = (state_of(samples[first], django=False), state_of(samples[second], django=False))
    # then
    assert states[0] != states[1]


def test_django_s_modes_are_named_as_afetch_must_load_them():
    # given
    samples = state_samples()
    # when
    django = state_of(samples["fetch-peers"], django=True)
    # then: Django's `FETCH_PEERS` object compares with our `FETCH_RAISE_PEERS` one (Decision 3)
    assert django == state_of(samples["fetch-raise-peers"], django=False)


def test_a_mode_afetch_never_loads_in_is_not_renamed_on_django_s_side():
    # given
    samples = state_samples()
    # when
    django = state_of(samples["fetch-raise"], django=True)
    # then: Django's `FETCH_RAISE` stays apart from `FETCH_RAISE_PEERS`
    assert django != state_of(samples["fetch-raise-peers"], django=False)
