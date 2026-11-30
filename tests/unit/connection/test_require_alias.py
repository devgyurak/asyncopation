"""`lifecycle.require_alias`: the alias check of `ensure_driver` without opening anything
(ADR-0011 Decision 10, used by `on_commit`)."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.connection import configure
from tests.support.transaction.unit_alias import both_errors, require_alias_error


async def test_require_alias_raises_the_error_of_ensure_driver_for_an_unknown_alias(configured):
    # when
    required, ensured = await both_errors("missing")
    # then
    assert required == ensured
    assert required is not None
    assert required[0] is ImproperlyConfigured


async def test_require_alias_raises_the_error_of_ensure_driver_before_configure(fake):
    # when
    required, ensured = await both_errors("default")
    # then
    assert required == ensured
    assert required is not None
    assert required[0] is ImproperlyConfigured


async def test_require_alias_raises_the_error_of_ensure_driver_for_an_unsupported_engine(fake):
    # given
    fake.use_unsupported_engine("other")
    configure()
    # when
    required, ensured = await both_errors("other")
    # then
    assert required == ensured
    assert required is not None


async def test_require_alias_raises_the_error_of_ensure_driver_for_a_broken_alias(fake):
    # given
    fake.add_broken_alias("broken", ImportError("No module named 'psycopg'"))
    configure()
    # when
    required, ensured = await both_errors("broken")
    # then
    assert required == ensured
    assert required is not None


@pytest.mark.parametrize("alias", ["default", "other"])
def test_require_alias_accepts_a_configured_alias(configured, alias):
    # when
    error = require_alias_error(alias)
    # then
    assert error is None


def test_require_alias_opens_nothing(configured):
    # when
    require_alias_error("default")
    # then
    assert (configured.recorder.open_attempts, configured.recorder.built) == (0, [])
