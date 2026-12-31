"""``setup()`` with an Oracle alias: the driver, the probe and the compile-only wrapper on a server (ADR-0004, ADR-0024)."""

import pytest

import asyncopation
from asyncopation.compile.oracle import OracleCompileWrapper
from asyncopation.connection.lifecycle import compile_wrapper
from tests.support.oracle_live import django_version

pytestmark = pytest.mark.usefixtures("table")  # lets Django connect too


async def test_setup_asks_the_server_what_django_asks():
    # given
    asyncopation.configure()
    await asyncopation.setup()
    # when
    wrapper = compile_wrapper("default")
    # then
    assert isinstance(wrapper, OracleCompileWrapper)
    assert (wrapper.oracle_version, wrapper.operators) == await django_version()
    await asyncopation.close()
