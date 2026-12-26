"""``setup()`` with an Oracle alias: the driver, the probe and the compile-only wrapper on a server (ADR-0004, ADR-0024)."""

import pytest
from django.db import DatabaseError

import asyncopation
from asyncopation import aq
from asyncopation.compile.oracle import OracleCompileWrapper
from asyncopation.connection.lifecycle import compile_wrapper
from harness.catalog.models import Tag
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


async def test_a_query_reaches_the_server():
    # given
    asyncopation.configure()
    # when / then: this schema has no tables of the project
    with pytest.raises(DatabaseError, match="ORA-00942"):
        await aq(Tag.objects.filter(name="a")).alist()
    await asyncopation.close()
