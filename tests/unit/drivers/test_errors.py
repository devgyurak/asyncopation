"""Driver exception translation.

Unknown ``psycopg.Error`` subclasses map to django's ``Error`` (Django parity); issue #2's
"DatabaseError" wording is satisfied by every DB-API error, which all derive from it.
"""

import asyncio

import asyncmy.errors
import psycopg
import psycopg_pool
import pytest
from django.db import (
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
)

from asyncopation.drivers.errors import map_exception, raise_mapped
from asyncopation.drivers.postgresql.driver import _raise_connect_error
from tests.support.drivers import (
    custom_subclass,
    django_wrapper_class,
    error_pairs_twice,
    instance_of,
    our_mapped_class,
    psycopg_error_classes,
)
from tests.support.error_cycles import (
    CONNECTIONS,
    TRANSLATIONS,
    caused,
    dropped_error_keeps_its_frames,
    foreign_error_of_fail_keeps_its_frames,
    mysql_format_error,
    mysql_open_with_a_failing_pool,
    postgres_open_with_a_failing_pool,
    replacing,
    traced,
    translated,
)


@pytest.mark.parametrize(
    ("driver_exc", "django_exc"),
    [
        pytest.param(psycopg.errors.UniqueViolation, IntegrityError, id="unique"),
        pytest.param(psycopg.errors.NotNullViolation, IntegrityError, id="not-null"),
        pytest.param(psycopg.errors.CheckViolation, IntegrityError, id="check"),
        pytest.param(psycopg.errors.ForeignKeyViolation, IntegrityError, id="foreign-key"),
        pytest.param(psycopg.errors.ExclusionViolation, IntegrityError, id="exclusion"),
        pytest.param(psycopg.errors.SerializationFailure, OperationalError, id="serialization"),
        pytest.param(psycopg.errors.DeadlockDetected, OperationalError, id="deadlock"),
        pytest.param(psycopg.errors.QueryCanceled, OperationalError, id="query-canceled"),
        pytest.param(psycopg.errors.DivisionByZero, DataError, id="data-subclass"),
        pytest.param(psycopg.errors.AdminShutdown, OperationalError, id="operational-subclass"),
        pytest.param(psycopg.errors.SyntaxError, ProgrammingError, id="programming-subclass"),
        pytest.param(psycopg.errors.FeatureNotSupported, NotSupportedError, id="not-supported"),
        pytest.param(psycopg.errors.InternalError_, InternalError, id="internal"),
        pytest.param(psycopg.InterfaceError, InterfaceError, id="interface"),
        pytest.param(psycopg.DatabaseError, DatabaseError, id="database"),
        pytest.param(psycopg.Error, Error, id="base"),
    ],
)
def test_map_exception_returns_most_specific_django_class(driver_exc, django_exc):
    # given
    exc = instance_of(driver_exc, "boom")
    # when
    mapped = map_exception(exc, psycopg)
    # then
    assert type(mapped) is django_exc


def test_map_exception_maps_unknown_subclass_by_its_closest_base():
    # given
    exc = instance_of(custom_subclass(psycopg.IntegrityError), "boom")
    # when
    mapped = map_exception(exc, psycopg)
    # then
    assert type(mapped) is IntegrityError


def test_map_exception_copies_args():
    # given
    exc = psycopg.errors.UniqueViolation("duplicate key", "second")
    # when
    mapped = map_exception(exc, psycopg)
    # then
    assert mapped is not None
    assert mapped.args == ("duplicate key", "second")


@pytest.mark.parametrize(
    "exc",
    [ValueError("x"), KeyError("k"), asyncio.CancelledError(), TimeoutError()],
    ids=["value-error", "key-error", "cancelled", "timeout"],
)
def test_map_exception_ignores_non_driver_exceptions(exc):
    # when
    mapped = map_exception(exc, psycopg)
    # then
    assert mapped is None


def test_raise_mapped_chains_the_driver_exception_as_cause():
    # given
    original = psycopg.errors.UniqueViolation("dup")
    # when / then
    with pytest.raises(IntegrityError) as caught:
        raise_mapped(original, psycopg)
    assert caught.value.__cause__ is original


def test_raise_mapped_reraises_foreign_exception_unchanged():
    # given
    original = ValueError("x")
    # when / then
    with pytest.raises(ValueError, match="x") as caught:
        raise_mapped(original, psycopg)
    assert caught.value is original


def test_raise_mapped_keeps_the_driver_traceback():
    # given
    original = traced(psycopg.errors.DivisionByZero("x"))
    # when
    with pytest.raises(DataError) as caught:
        raise_mapped(original, psycopg)
    # then: the frame the driver failed in is still named
    assert caught.traceback[-1].name == "traced"


@pytest.mark.parametrize("translation", ["psycopg", "psycopg-kept-by-the-library", "asyncmy"])
def test_the_cause_of_a_translated_error_keeps_its_traceback(translation):
    # when
    error = translated(translation)
    # then
    assert isinstance(error.__cause__, (psycopg.Error, asyncmy.errors.Error))
    assert error.__cause__.__traceback__ is not None


def test_an_explicit_cause_of_a_connect_error_keeps_its_traceback():
    # given: psycopg's `raise OperationalError("connection socket closed") from ex`
    cause = OSError("reset")
    original = caused(psycopg.OperationalError("closed"), cause)
    # when
    with pytest.raises(OperationalError):
        _raise_connect_error(original)
    # then
    assert original.__cause__ is cause
    assert cause.__traceback__ is not None


def test_a_connect_error_leaves_the_error_the_caller_handles_alone():
    # given: raised `from None` while the caller handles an error of its own
    own = traced(LookupError("the caller's own"))
    original = replacing(psycopg.OperationalError("down"), own)
    # when
    with pytest.raises(OperationalError):
        _raise_connect_error(original)
    # then
    assert original.__context__ is own
    assert own.__traceback__ is not None


@pytest.mark.parametrize("translation", list(TRANSLATIONS))
def test_a_dropped_translated_error_keeps_no_frame_alive(translation):
    # when: the cyclic GC is off
    kept = dropped_error_keeps_its_frames(translation)
    # then: no reference cycle through the error's traceback
    assert kept is False


@pytest.mark.parametrize("vendor", list(CONNECTIONS))
async def test_a_dropped_error_a_connection_passes_on_keeps_no_frame_alive(vendor):
    # when: the cyclic GC is off
    kept = await foreign_error_of_fail_keeps_its_frames(vendor)
    # then
    assert kept is False


@pytest.mark.parametrize("exc_class", psycopg_error_classes(), ids=lambda c: c.__name__)
def test_mapping_matches_djangos_database_error_wrapper(exc_class):
    # given
    exc = instance_of(exc_class, "boom")
    # when
    ours = our_mapped_class(exc)
    # then
    assert ours is django_wrapper_class(exc)


def test_error_pairs_follow_djangos_order():
    # when
    pairs = error_pairs_twice()
    # then
    assert pairs.django_names == [
        "DataError",
        "OperationalError",
        "IntegrityError",
        "InternalError",
        "ProgrammingError",
        "NotSupportedError",
        "DatabaseError",
        "InterfaceError",
        "Error",
    ]
    assert pairs.dbapi_names == pairs.django_names


def test_error_pairs_are_computed_once_per_module():
    # when
    pairs = error_pairs_twice()
    # then
    assert isinstance(pairs.first, tuple)
    assert pairs.same_object is True


@pytest.mark.parametrize(
    ("raised", "error_type"),
    [
        pytest.param(psycopg_pool.PoolTimeout("t"), OperationalError, id="timeout"),
        pytest.param(ValueError("v"), ValueError, id="foreign"),
        pytest.param(asyncio.CancelledError(), asyncio.CancelledError, id="cancelled"),
    ],
)
async def test_a_postgresql_pool_that_does_not_open_is_closed(raised, error_type):
    # when
    failed = await postgres_open_with_a_failing_pool(raised)
    # then: and the error has its Django class
    assert type(failed.error) is error_type
    assert (failed.pool_closed, failed.usable) == (1, False)


async def test_the_timeout_of_a_postgresql_pool_is_the_cause_with_its_traceback():
    # given
    raised = psycopg_pool.PoolTimeout("t")
    # when
    failed = await postgres_open_with_a_failing_pool(raised)
    # then
    assert failed.error.__cause__ is raised
    assert raised.__traceback__ is not None


async def test_a_mysql_pool_that_cannot_be_created_raises_the_django_error():
    # given
    raised = asyncmy.errors.OperationalError(2003, "down")
    # when
    failed = await mysql_open_with_a_failing_pool(raised)
    # then
    assert type(failed.error) is OperationalError
    assert failed.error.__cause__ is raised
    assert failed.usable is False


def test_a_mysql_error_of_formatting_a_statement_raises_the_django_error():
    # given
    raised = asyncmy.errors.ProgrammingError("nan can not be used with MySQL")
    # when
    error = mysql_format_error(raised)
    # then
    assert type(error) is ProgrammingError
    assert error.__cause__ is raised
