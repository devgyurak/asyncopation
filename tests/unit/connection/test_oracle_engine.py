"""`engines`: the Oracle engine (prepare, probe from the driver, inject)."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.compile.oracle import OracleCompileWrapper
from asyncopation.compile.server_info import OracleServerInfo, PostgreSQLServerInfo
from asyncopation.connection.engines import FACTORIES
from tests.support.oracle_engine import (
    NO_ORACLE,
    ORACLE_ENGINE,
    is_oracle_driver,
    loads_oracledb,
    oracle_engine,
    prepared_driver,
    probed_wrapper,
)
from tests.support.oracle_fakes import SETTINGS


def test_the_engine_string_is_registered():
    # when
    keys = set(FACTORIES)
    # then
    assert ORACLE_ENGINE in keys


def test_prepare_makes_a_driver_without_connecting():
    # when
    driver = prepared_driver()
    # then
    assert is_oracle_driver(driver)


def test_a_wrong_setting_is_refused_while_preparing():
    # when / then
    with pytest.raises(ImproperlyConfigured, match="use_returning_into"):
        prepared_driver(OPTIONS={"use_returning_into": False})


async def test_the_probe_gives_the_wrapper_what_the_server_told():
    # when
    info, wrapper = await probed_wrapper("19.3.0.0.0")
    # then
    assert info == OracleServerInfo(version=(19, 3, 0, 0, 0), uses_likec=False)
    assert isinstance(wrapper, OracleCompileWrapper)
    assert wrapper.oracle_version == (19, 3, 0, 0, 0)


def test_the_probe_refuses_another_driver():
    # when / then
    with pytest.raises(TypeError, match="OracleServerData"):
        oracle_engine().probe(NO_ORACLE)


def test_the_wrapper_refuses_the_info_of_another_server():
    # when / then
    with pytest.raises(TypeError, match="OracleServerInfo"):
        oracle_engine().inject("default", SETTINGS, PostgreSQLServerInfo(170000))


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        pytest.param("import asyncopation", False, id="package"),
        pytest.param("import asyncopation.connection.engines", False, id="engines"),
        pytest.param("import asyncopation.drivers.mysql", False, id="another driver"),
        pytest.param("import asyncopation.drivers.oracle", True, id="the driver"),
    ],
)
def test_only_the_driver_loads_python_oracledb(statement, expected):
    # when
    loaded = loads_oracledb(statement)
    # then
    assert loaded is expected
