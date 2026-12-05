"""The error of a drain that the MySQL/MariaDB driver gave up while the task was being cancelled
(ADR-0003 Decision 5 (c), amended 2026-12-01) is a disconnect-class `OperationalError`."""

from django.db import OperationalError

from asyncopation.drivers.mysql.errors import _DrainAbandoned, is_disconnect


def test_an_abandoned_drain_is_an_operational_error():
    # when
    error = _DrainAbandoned("gave up")
    # then
    assert isinstance(error, OperationalError)


def test_an_abandoned_drain_counts_as_a_lost_connection():
    # when
    lost = is_disconnect(_DrainAbandoned("gave up"))
    # then
    assert lost is True
