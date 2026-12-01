"""The review helpers of the deletion tests: `statement_shape` (verb and first table of a statement,
`tests/support/deletion/live.py`) on both SQL dialects, and `expected_trace`
(`tests/support/deletion/scripted.py`), which marks only the rows of a PROTECT / RESTRICT relation
as loaded whole in Django's collect trace."""

import pytest

from tests.support.deletion.live import statement_shape
from tests.support.deletion.scripted import (
    WHOLE,
    django_collect,
    expected_trace,
    protect_or_restrict_labels,
    trace_deferrals,
)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        pytest.param(
            'SELECT "catalog_hub"."id" FROM "catalog_hub" WHERE 1',
            ("SELECT", "catalog_hub"),
            id="select",
        ),
        pytest.param(
            "DELETE FROM `catalog_rim` WHERE `id` IN (1)",
            ("DELETE", "catalog_rim"),
            id="delete-mysql",
        ),
        pytest.param(
            "DELETE `catalog_rim` FROM `catalog_rim` INNER JOIN `catalog_spoke`",
            ("DELETE", "catalog_rim"),
            id="delete-join-mysql",
        ),
        pytest.param(
            'UPDATE "catalog_fallback" SET "nulled_id" = NULL',
            ("UPDATE", "catalog_fallback"),
            id="update",
        ),
        pytest.param("BEGIN", ("BEGIN", None), id="begin"),
        pytest.param('SAVEPOINT "s1_x1"', ("SAVEPOINT", None), id="savepoint"),
    ],
)
def test_statement_shape_is_the_verb_and_the_first_table(sql, expected):
    # when
    shape = statement_shape(sql)
    # then
    assert shape == expected


def test_expected_trace_finds_the_protect_relations_of_a_cascade(alias):
    # given: Root -> Branch (CASCADE) -> Pin, Clamp (PROTECT); Root <- Stake (PROTECT)
    django = django_collect("root-pinned-through-cascade", alias)
    # when
    labels = protect_or_restrict_labels(django.trace)
    # then
    assert labels == ["deletion_unit.Pin", "deletion_unit.Clamp", "deletion_unit.Stake"]


@pytest.mark.parametrize(
    ("case", "label"),
    [
        pytest.param("root-pinned-through-cascade", "deletion_unit.Pin", id="protect"),
        pytest.param("gate-latched", "deletion_unit.Latch", id="restrict"),
    ],
)
def test_expected_trace_marks_a_deferred_protect_or_restrict_evaluation_whole(alias, case, label):
    # given: Django defers the pins / latches to `id` (PinNote / LatchNote references them)
    django = django_collect(case, alias)
    # when
    expected = expected_trace(django.trace)
    # then
    assert trace_deferrals(django.trace, label) == [(("id",), False)]
    assert trace_deferrals(expected, label) == [WHOLE]


def test_expected_trace_finds_the_restrict_relation_of_a_gate(alias):
    # given: Gate <- Latch (RESTRICT) <- LatchNote (CASCADE)
    django = django_collect("gate-latched", alias)
    # when
    labels = protect_or_restrict_labels(django.trace)
    # then
    assert labels == ["deletion_unit.Latch"]


def test_expected_trace_keeps_a_cascade_evaluation_as_django_made_it(alias):
    # given
    django = django_collect("hub-2", alias)
    # when
    expected = expected_trace(django.trace)
    # then: Spoke (CASCADE) keeps its deferral
    assert trace_deferrals(expected, "catalog.Spoke") == [(("id",), False)]
