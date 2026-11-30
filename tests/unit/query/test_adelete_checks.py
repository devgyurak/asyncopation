"""`aq(qs).adelete()` runs `QuerySet.delete()`'s checks first and raises Django's errors (ADR-0013
Decision 1): a combined query (`NotSupportedError`), a slice, `distinct(*fields)` and
`values()` / `values_list()` (`TypeError`), before any SQL and without a thread hop."""

import pytest

from tests.support.deletion.scripted import REFUSED_DELETES, django_delete_error, our_delete_error


@pytest.mark.parametrize("name", sorted(REFUSED_DELETES))
async def test_adelete_raises_django_s_error_for_a_queryset_delete_refuses(
    no_sql, no_thread_hop, name
):
    # given
    expected = django_delete_error(name)
    # when
    raised = await our_delete_error(name)
    # then
    assert expected is not None
    assert raised == expected
