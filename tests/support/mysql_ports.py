"""Driver-ported MySQL pieces next to upstream Django's own (mysqlclient is imported on purpose)."""

from __future__ import annotations

import inspect
import re
from typing import Any


def upstream() -> Any:
    import django.db.backends.mysql.base as base

    return base


def upstream_wrapper_class() -> Any:
    return upstream().DatabaseWrapper


def ported_integrity_codes() -> tuple[int, ...]:
    from asyncopation._django.mysql import CODES_FOR_INTEGRITYERROR

    return tuple(CODES_FOR_INTEGRITYERROR)


def upstream_integrity_codes() -> tuple[int, ...]:
    return tuple(upstream().CursorWrapper.codes_for_integrityerror)


def version_patterns() -> tuple[str, str]:
    from asyncopation._django.mysql import server_version_re

    return server_version_re.pattern, upstream().server_version_re.pattern


def _normalised(text: str) -> str:
    return " ".join(text.split())


def server_data_sql() -> tuple[str, str]:
    """(ported SELECT, the SELECT inside upstream `mysql_server_data`), whitespace-normalised."""
    from asyncopation._django.mysql import MYSQL_SERVER_DATA_SQL

    source = inspect.getsource(upstream_wrapper_class().mysql_server_data.func)
    upstream_sql = re.search(r'"""(.*?)"""', source, re.DOTALL)
    assert upstream_sql is not None
    return _normalised(MYSQL_SERVER_DATA_SQL), _normalised(upstream_sql.group(1))


def isolation_levels() -> tuple[set[str], set[str]]:
    from asyncopation._django.mysql import ISOLATION_LEVELS

    return set(ISOLATION_LEVELS), set(upstream_wrapper_class().isolation_levels)


def quote_pair(name: str) -> tuple[str, str]:
    """(driver `_quote`, Django's `DatabaseOperations.quote_name`)."""
    from django.db.backends.mysql.operations import DatabaseOperations

    from asyncopation.drivers.mysql.connection import _quote

    return _quote(name), DatabaseOperations(None).quote_name(name)


def typecast_time_is_djangos() -> bool:
    from django.db.backends.utils import typecast_time

    from asyncopation._django.mysql import typecast_time as ours

    return ours is typecast_time


def django_conversions_time_decoder_is_typecast_time() -> bool:
    from django.db.backends.utils import typecast_time

    from tests.support.mysql_decoders import shim

    return (
        shim()[_time_key()] is typecast_time
        and upstream().django_conversions[_time_key()] is typecast_time
    )


def _time_key() -> int:
    from asyncmy.constants import FIELD_TYPE

    return FIELD_TYPE.TIME


def version_parse_pair(version: str) -> tuple[Any, Any]:
    """(`parse_server_version`, Django's `mysql_version`) for one ``VERSION()`` string."""
    from asyncopation._django.mysql import parse_server_version
    from tests.support.mysql_drift import real_wrapper
    from tests.support.mysql_wrappers import mysql_info

    return parse_server_version(version), real_wrapper(mysql_info(version=version)).mysql_version


def init_command_pair(
    *, sql_auto_is_null: bool, isolation_level: str | None
) -> tuple[str | None, str | None]:
    """(Django's `init_connection_state` statement, the driver's composed `init_command`).

    Both start from the same ``OPTIONS`` (Django reads ``isolation_level`` in
    ``get_connection_params``, which also applies its ``read committed`` default).
    """
    from unittest import mock

    from tests.support.mysql_driver_drift import (
        build_my_config,
        my_drift_settings,
        real_my_wrapper,
    )
    from tests.support.mysql_wrappers import mysql_info

    settings_dict = my_drift_settings(
        {"isolation_level": isolation_level} if isolation_level else {}
    )
    wrapper = real_my_wrapper(settings_dict)
    wrapper.get_connection_params()
    info = mysql_info()
    wrapper.__dict__["mysql_server_data"] = {
        "version": info.version,
        "sql_mode": info.sql_mode,
        "default_storage_engine": info.default_storage_engine,
        "sql_auto_is_null": sql_auto_is_null,
        "lower_case_table_names": info.lower_case_table_names,
        "has_zoneinfo_database": info.has_zoneinfo_database,
    }
    cursor = mock.MagicMock()
    with mock.patch.object(type(wrapper), "cursor", return_value=cursor):
        wrapper.init_connection_state()
    executed = cursor.__enter__.return_value.execute.call_args
    ours = build_my_config(settings_dict).pooled_kwargs(sql_auto_is_null=sql_auto_is_null)
    return (executed.args[0] if executed else None), ours["init_command"]
