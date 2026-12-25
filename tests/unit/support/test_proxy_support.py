"""The pure helpers of the proxy measurement scenarios (tests/support/proxy.py, issue #89)."""

import pytest
from django.db import connections

from bench.db import refuse_proxy
from harness.settings import DIRECT_PORT
from tests.support.drivers import admin
from tests.support.harness_settings import HarnessDatabase, harness_database
from tests.support.proxy import (
    POOL_COUNTERS,
    RECORDED_PGBOUNCER,
    classify_rows,
    dockerfile_pgbouncer_version,
    outcome_name,
    pool_counters_of,
    pool_delta,
    recorded_versions_missing_from_the_record,
)
from tests.support.proxy_exclusions import (
    exclusion_table_mismatches,
    marked_tests,
    suite_modules,
    synthetic_module,
)

ZEROS = dict.fromkeys(POOL_COUNTERS, 0)


@pytest.mark.parametrize(
    ("error", "rows", "expected"),
    [
        pytest.param(None, [(1,)], "correct", id="as-expected"),
        pytest.param(None, [(2000,)], "wrong:[(2000,)]", id="other-rows"),
        pytest.param(None, [], "wrong:[]", id="no-rows"),
        pytest.param(LookupError("x"), [(1,)], "LookupError", id="error-wins"),
    ],
)
def test_classify_rows_names_the_outcome(error, rows, expected):
    # when
    outcome = classify_rows(error, rows, [(1,)])
    # then
    assert outcome == expected


def test_outcome_name_is_ok_without_an_error_and_the_class_name_with_one():
    # when
    names = (outcome_name(None), outcome_name(ValueError("x")))
    # then
    assert names == ("ok", "ValueError")


def test_pool_counters_of_reads_the_matching_pool_row():
    # given
    pools = [
        {"database": "other", "user": "u", **dict.fromkeys(POOL_COUNTERS, 9)},
        {"database": "db", "user": "u", **dict.fromkeys(POOL_COUNTERS, 2)},
        {"database": "db", "user": "someone", **dict.fromkeys(POOL_COUNTERS, 7)},
    ]
    # when
    counters = pool_counters_of(pools, "db", "u")
    # then
    assert counters == dict.fromkeys(POOL_COUNTERS, 2)


def test_pool_counters_of_is_zero_without_a_pool_row():
    # when
    counters = pool_counters_of([], "db", "u")
    # then
    assert counters == ZEROS


def test_pool_delta_subtracts_per_counter():
    # given
    before = {**ZEROS, "cl_active": 1, "sv_idle": 2}
    after = {**ZEROS, "cl_active": 5, "sv_active": 3}
    # when
    delta = pool_delta(after, before)
    # then
    assert delta == {**ZEROS, "cl_active": 4, "sv_active": 3, "sv_idle": -2}


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param({}, HarnessDatabase(25432, None, None, 25432), id="unset"),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "pgbouncer-session"},
            HarnessDatabase(25433, None, "pgbouncer-session", 25432),
            id="session",
        ),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "pgbouncer-transaction"},
            HarnessDatabase(25434, True, "pgbouncer-transaction", 25432),
            id="transaction",
        ),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "proxysql", "ASYNCOPATION_DB": "mysql"},
            HarnessDatabase(23316, None, "proxysql", 23306),
            id="proxysql-mysql",
        ),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "proxysql", "ASYNCOPATION_DB": "mariadb"},
            HarnessDatabase(23317, None, "proxysql", 23307),
            id="proxysql-mariadb",
        ),
    ],
)
def test_harness_settings_select_the_proxy_port_and_its_settings(env, expected):
    # when
    resolved = harness_database(**env)
    # then
    assert resolved == expected


@pytest.mark.parametrize(
    ("env", "message"),
    [
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "pgbouncer-statement"},
            "ASYNCOPATION_DB_PROXY must be one of",
            id="unknown-proxy",
        ),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "pgbouncer-session", "ASYNCOPATION_DB": "mysql"},
            "needs ASYNCOPATION_DB=postgresql",
            id="not-postgresql",
        ),
        pytest.param(
            {"ASYNCOPATION_DB_PROXY": "proxysql"},
            "needs ASYNCOPATION_DB=mysql or mariadb",
            id="not-mysql",
        ),
    ],
)
def test_harness_settings_refuse_a_proxy_they_cannot_use(env, message):
    # when
    resolved = harness_database(**env)
    # then
    assert message in (resolved.error or "")


def test_benchmarks_refuse_to_run_through_a_proxy(monkeypatch):
    # given
    monkeypatch.setenv("ASYNCOPATION_DB_PROXY", "pgbouncer-session")
    # when / then
    with pytest.raises(SystemExit, match="unset ASYNCOPATION_DB_PROXY"):
        refuse_proxy()


def test_benchmarks_run_without_a_proxy(monkeypatch):
    # given
    monkeypatch.delenv("ASYNCOPATION_DB_PROXY", raising=False)
    # when
    outcome = refuse_proxy()
    # then
    assert outcome is None


PROXY_PORT = 25434  # what harness.settings gives the alias behind pgbouncer-transaction


def test_server_side_helpers_connect_to_the_database_port_behind_a_proxy(monkeypatch):
    # given: the alias goes through a proxy (its port is the proxy's)
    monkeypatch.setattr(admin, "PROXY", "pgbouncer-transaction")
    monkeypatch.setitem(connections["default"].settings_dict, "PORT", PROXY_PORT)
    # when
    params = admin.direct_connection_params()
    # then
    assert (params["port"], params["dbname"]) == (
        DIRECT_PORT,
        connections["default"].settings_dict["NAME"],
    )


def test_server_side_helpers_use_the_alias_port_without_a_proxy(monkeypatch):
    # given: a port that is not the database's own, to tell the two apart
    monkeypatch.setattr(admin, "PROXY", None)
    monkeypatch.setitem(connections["default"].settings_dict, "PORT", PROXY_PORT)
    # when
    params = admin.direct_connection_params("postgres")
    # then
    assert (params["port"], params["dbname"]) == (PROXY_PORT, "postgres")


def test_the_exclusion_table_lists_exactly_the_marked_tests_of_the_proxy_subset():
    # when: docs/proxy-measurements.md against the decorators of the PROXY_TESTS modules
    mismatches = exclusion_table_mismatches()
    # then
    assert mismatches == {}


def test_the_exclusion_check_sees_markers_and_parametrized_marks():
    # when
    marked = marked_tests(suite_modules())
    # then: a plain decorator and a `pytest.param(..., marks=...)` case are both found
    assert (
        "drivers/test_postgresql_stream.py",
        "test_no_cursor_is_open_on_a_fresh_connection",
    ) in marked["NEEDS_SERVER_SIDE_CURSORS"]
    assert (
        "drivers/test_postgresql_cancellation.py",
        "test_cancelled_open_stream_discards_the_connection[autocommit-withhold]",
    ) in marked["CLIENT_OWNS_BACKEND"]


SYNTHETIC_MODULE = """
import pytest
from tests.support.backends import CLIENT_OWNS_BACKEND, NEEDS_SERVER_SIDE_CURSORS

@NEEDS_SERVER_SIDE_CURSORS
async def test_listed():
    pass

@pytest.mark.parametrize("x", [pytest.param(1, id="one", marks=[CLIENT_OWNS_BACKEND])])
async def test_param(x):
    pass
"""
SYNTHETIC_RECORD = (
    "| `NEEDS_SERVER_SIDE_CURSORS` | t | r | `drivers/test_x.py`: `test_listed` |\n"
    "| `CLIENT_OWNS_BACKEND` | t | r | `drivers/test_x.py`: `test_param[one]` |\n"
)


def test_the_exclusion_check_accepts_a_matching_table(tmp_path):
    # given
    module = synthetic_module(tmp_path, SYNTHETIC_MODULE)
    # when
    mismatches = exclusion_table_mismatches([module], SYNTHETIC_RECORD, base=tmp_path)
    # then: a list of marks in pytest.param is understood too
    assert mismatches == {}


def test_the_exclusion_check_reports_a_marked_test_missing_from_the_table(tmp_path):
    # given
    module = synthetic_module(
        tmp_path, SYNTHETIC_MODULE + "\n@NEEDS_SERVER_SIDE_CURSORS\ndef test_new():\n    pass\n"
    )
    # when
    mismatches = exclusion_table_mismatches([module], SYNTHETIC_RECORD, base=tmp_path)
    # then
    assert mismatches == {"NEEDS_SERVER_SIDE_CURSORS": ([("drivers/test_x.py", "test_new")], [])}


def test_the_exclusion_check_reports_a_listed_test_that_is_not_marked(tmp_path):
    # given
    module = synthetic_module(tmp_path, SYNTHETIC_MODULE)
    record = SYNTHETIC_RECORD.replace("`test_listed` |", "`test_listed`, `test_gone` |")
    # when
    mismatches = exclusion_table_mismatches([module], record, base=tmp_path)
    # then
    assert mismatches == {"NEEDS_SERVER_SIDE_CURSORS": ([], [("drivers/test_x.py", "test_gone")])}


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param("pytestmark = NEEDS_SERVER_SIDE_CURSORS\n", id="module-pytestmark"),
        pytest.param(
            "class TestX:\n    @NEEDS_SERVER_SIDE_CURSORS\n    def test_m(self):\n        pass\n",
            id="class-method",
        ),
        pytest.param(
            "from tests.support import backends\n@backends.NEEDS_SERVER_SIDE_CURSORS\n"
            "def test_a():\n    pass\n",
            id="attribute",
        ),
        pytest.param(
            "from tests.support.backends import NEEDS_SERVER_SIDE_CURSORS as N\n",
            id="import-alias",
        ),
        pytest.param(
            "@pytest.mark.parametrize('y', [pytest.param(2, marks=CLIENT_OWNS_BACKEND)])\n"
            "def test_b(y):\n    pass\n",
            id="param-without-id",
        ),
    ],
)
def test_the_exclusion_check_reports_marker_uses_it_does_not_understand(tmp_path, extra):
    # given
    module = synthetic_module(tmp_path, SYNTHETIC_MODULE + "\n" + extra)
    # when
    mismatches = exclusion_table_mismatches([module], SYNTHETIC_RECORD, base=tmp_path)
    # then
    assert list(mismatches) == ["unrecognised"]


def test_the_dockerfile_builds_the_recorded_pgbouncer():
    # when: a Dockerfile bump alone would leave the record's version stale
    built = dockerfile_pgbouncer_version()
    # then
    assert built == RECORDED_PGBOUNCER


def test_the_record_states_the_recorded_versions():
    # when: docs/proxy-measurements.md (Setup) against the constants the version tests use
    missing = recorded_versions_missing_from_the_record()
    # then
    assert missing == []
