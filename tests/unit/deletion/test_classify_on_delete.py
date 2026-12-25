"""`classify_on_delete` (ADR-0013 Decision 6): Django's handlers by identity, `SET(...)` by its
closure's shape (module, qualified name, `deconstruct()`) without calling it, and anything else
(a custom function, a look-alike of `SET` from another module) as unknown."""

import pytest

from asyncopation._django.deletion import OnDelete, classify_on_delete
from tests.support.deletion import lookalike
from tests.support.deletion.handlers import models


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        pytest.param(models.CASCADE, OnDelete.CASCADE, id="cascade"),
        pytest.param(models.PROTECT, OnDelete.PROTECT, id="protect"),
        pytest.param(models.RESTRICT, OnDelete.RESTRICT, id="restrict"),
        pytest.param(models.SET_NULL, OnDelete.SET_NULL, id="set-null"),
        pytest.param(models.SET_DEFAULT, OnDelete.SET_DEFAULT, id="set-default"),
        pytest.param(models.DO_NOTHING, OnDelete.SKIP, id="do-nothing"),
        pytest.param(models.DB_CASCADE, OnDelete.SKIP, id="db-cascade"),
        pytest.param(models.DB_SET_NULL, OnDelete.SKIP, id="db-set-null"),
        pytest.param(models.DB_SET_DEFAULT, OnDelete.SKIP, id="db-set-default"),
        pytest.param(
            models.SET(lookalike.sentinel_value), OnDelete.SET_CALLABLE, id="set-callable"
        ),
        pytest.param(lookalike.custom_handler, OnDelete.UNKNOWN, id="custom-function"),
        pytest.param(lookalike.SET(5), OnDelete.UNKNOWN, id="set-look-alike"),
    ],
)
def test_classify_on_delete_recognises_the_handler(handler, expected):
    # when
    kind, _value = classify_on_delete(handler)
    # then
    assert kind is expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(5, id="int"),
        pytest.param(None, id="none"),
        pytest.param("sentinel", id="str"),
    ],
)
def test_classify_on_delete_reads_the_value_of_set_from_deconstruct(value):
    # when
    classified = classify_on_delete(models.SET(value))
    # then
    assert classified == (OnDelete.SET_VALUE, value)


def test_classify_on_delete_never_calls_a_set_callable():
    # given
    calls = []
    handler = models.SET(calls.append)
    # when
    kind, _value = classify_on_delete(handler)
    # then
    assert kind is OnDelete.SET_CALLABLE
    assert calls == []
