from hypothesis import given

from tests.support.content_types import precache
from tests.support.related_managers import (
    RelatedChainSpec,
    chain_model_queryset,
    chain_of,
    isolated_cache_states,
    related_chain_specs,
)


def test_isolated_content_type_cache_starts_empty_and_restores_the_previous_cache():
    # when
    inside, after = isolated_cache_states(precache)
    # then
    assert inside == {}
    assert after == {"default": {("catalog", "author"), 7}}


def test_isolated_content_type_cache_restores_the_previous_cache_when_the_block_raises():
    # when
    _inside, after = isolated_cache_states(precache, fail=True)
    # then
    assert after == {"default": {("catalog", "author"), 7}}


@given(spec=related_chain_specs())
def test_related_chain_specs_order_by_pk_last(spec: RelatedChainSpec):
    # when
    qs = chain_of(spec)(chain_model_queryset(spec.subject))
    # then: building also resolved every filter and ordering (a FieldError would raise)
    assert qs.query.order_by[-1] == "pk"
