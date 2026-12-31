"""Django's own connection inside an open block: writes raise, reads warn (ADR-0016)."""

from types import SimpleNamespace
from unittest import mock

import pytest
from psycopg import sql

from asyncopation import TransactionEscapeError, TransactionEscapeWarning
from asyncopation.connection import django_guard, registry
from asyncopation.connection.statements import statement_kind, table_read
from tests.support.django_guard import (
    READ,
    WRITE,
    django_runs,
    error_raised_while_allowed,
    open_before_and_after_its_loop_closed,
    permission_as_a_decorator,
    permission_used_twice,
    permissions_left_after_a_use,
    the_line_that_awaits_a_read,
    wrappers_after,
    wrappers_after_configure,
    wrappers_of_a_copy,
)


@pytest.mark.parametrize(
    ("statement", "kind"),
    [
        ('SELECT "t"."id" FROM "t"', "read"),
        ("  (SELECT 1) UNION (SELECT 2)", "read"),
        ("WITH q AS (SELECT 1) SELECT * FROM q", "read"),
        ("EXPLAIN SELECT 1", "read"),
        ("SHOW TABLES", "read"),
        ("/* tag */ SELECT 1", "read"),
        ("-- UPDATE t SET n = 1\nSELECT 1", "read"),
        ("SELECT 'it''s FOR UPDATE'", "read"),
        ("SELECT 'it\\'s FOR UPDATE'", "read"),
        ('SELECT "into", `for update` FROM t', "read"),
        ("SELECT REPLACE(n, 'a', 'b'), SUBSTRING(n FOR 3) FROM t", "read"),
        (b"SELECT 1", "read"),
        ("EXPLAIN ANALYZE SELECT 1", "read"),
        ("EXPLAIN (ANALYZE true) SELECT 1", "read"),
        ("ANALYZE SELECT 1", "read"),
        ("ANALYZE FORMAT=JSON SELECT 1", "read"),
        ("SET STATEMENT max_statement_time=1 FOR SELECT 1", "read"),
        ("SET x = 1; SELECT 1", "read"),
        ("SELECT ';'; ", "read"),
        ("select 1", "read"),
        ("TABLE t", "read"),
        ("SHOW CREATE TABLE t", "read"),
        ("EXPLAIN SELECT created, refreshed FROM t", "read"),
        ("explain analyze create table u as select 1", "write"),
        ("SELECT refresh, execute FROM t", "read"),
        ("WITH q AS (UPDATE t\nSET n = 1 RETURNING n) SELECT * FROM q", "write"),
        ("EXPLAIN ANALYZE CREATE TABLE u AS SELECT * FROM t", "write"),
        ("EXPLAIN (ANALYZE) REFRESH MATERIALIZED VIEW v", "write"),
        ("EXPLAIN ANALYZE EXECUTE stored_write", "write"),
        (sql.SQL("SELECT {}").format(sql.Identifier("n")), "read"),
        ('SELECT "t"."id" FROM "t" FOR UPDATE', "write"),
        ('SELECT "t"."id" FROM "t" LIMIT 1 FOR NO KEY UPDATE OF "t" NOWAIT', "write"),
        ("select 1 from t for share", "write"),
        ("SELECT 1 FROM t FOR KEY SHARE", "write"),
        ("SELECT 1 FROM t LOCK IN SHARE MODE", "write"),
        ("SELECT * INTO u FROM t", "write"),
        ("WITH q AS (DELETE FROM t RETURNING n) SELECT * FROM q", "write"),
        ('WITH q AS (UPDATE "t" SET n = 1 RETURNING n) SELECT * FROM q', "write"),
        ("EXPLAIN ANALYZE INSERT INTO t VALUES (1)", "write"),
        ('INSERT INTO "t" ("n") VALUES (%s)', "write"),
        ("UPDATE t SET n = 1", "write"),
        ("DELETE FROM t", "write"),
        ("REPLACE INTO t VALUES (1)", "write"),
        ("ALTER TABLE t ADD COLUMN m int", "write"),
        ("LOCK TABLE t", "write"),
        ("CALL p()", "write"),
        ("", "write"),
        (object(), "write"),
        ("ANALYZE TABLE t", "write"),
        ("ANALYZE t", "write"),
        ("ANALYZE SELECT 1 FROM t FOR UPDATE", "write"),
        ("SET STATEMENT max_statement_time=1 FOR INSERT INTO t VALUES (1)", "write"),
        ("WITH q AS (SELECT 1) DELETE t FROM t JOIN q", "write"),
        ("BEGIN; UPDATE t SET n = 1; COMMIT", "write"),
        ("SELECT 1; DROP TABLE t", "write"),
        ('SAVEPOINT "s1"', "control"),
        ('ROLLBACK TO SAVEPOINT "s1"', "control"),
        ('RELEASE SAVEPOINT "s1"', "control"),
        ("SET CONSTRAINTS ALL IMMEDIATE", "control"),
        ("ALTER SESSION SET NLS_SORT = 'BINARY'", "control"),
        ("/* mine */ alter\nsession set current_schema = other", "control"),
        ("ALTER SESSION SET x = 1; DELETE FROM t", "write"),
        ("ALTER SYSTEM SET x = 1", "write"),
        ("ALTER TABLE session ADD n int", "write"),
    ],
)
def test_a_statement_is_judged_by_what_it_does(statement, kind):
    # when
    judged = statement_kind(statement)
    # then
    assert judged == kind


@pytest.mark.parametrize(
    ("statement", "table"),
    [
        ('SELECT 1 FROM "auth_user" WHERE x', '"auth_user"'),
        ("SELECT 1 FROM `auth_user`", "`auth_user`"),
        ("SELECT 1 FROM public.t", "public.t"),
        ("TABLE t", "t"),
        ('SELECT 1 FROM "shop_pg_orders"', '"shop_pg_orders"'),
        ("SELECT EXTRACT(YEAR FROM NOW()) FROM t", "t"),
        ("SELECT * FROM unnest (%s)", ""),
        ("SELECT 1 FROM performance_schema.data_locks", ""),
        ("SELECT VERSION()", ""),
        ("SELECT oid FROM pg_type", ""),
        ("SELECT 1 FROM information_schema.tables", ""),
        ("SELECT 1 FROM DUAL WHERE x", ""),
        ("SELECT 1 FROM dual_use", "dual_use"),
        ("SELECT 1 FROM dual_use, t", "dual_use"),
        ("SELECT 1 FROM DUAL WHERE EXISTS (SELECT 1 FROM t)", "t"),
        ("SELECT 1 FROM DUAL WHERE EXISTS (SELECT 1 FROM DUAL)", ""),
        ("SELECT 1 FROM DUAL, t", "t"),
        ("SELECT 1 FROM DUAL d,t", "t"),
        ("SELECT 1 FROM DUAL CROSS JOIN t", "t"),
        ("SELECT 1 FROM DUAL d LEFT OUTER JOIN t ON 1 = 1", "t"),
        ("SELECT 1 FROM DUAL d NATURAL LEFT OUTER JOIN t", "t"),
        ("SELECT 1 FROM DUAL, DUAL d2, t", "t"),
        # Much white space has to stay cheap: this case took minutes with a pattern that goes back over it.
        pytest.param(f"SELECT 1 FROM DUAL{' ' * 500_000}", "", id="dual-before-much-white-space"),
    ],
)
def test_the_table_of_a_read_is_its_first_one(statement, table):
    # when
    named = table_read(statement)
    # then
    assert named == table


@pytest.mark.parametrize(("engine", "count"), [("postgresql", 1), ("mysql", 0), ("oracle", 0)])
def test_a_table_named_dual_is_one_of_the_project_on_postgresql_only(
    engine, count, recwarn, monkeypatch
):
    # given: `alias` is all that the guard may read of the connection (ADR-0016 Decision 1)
    connection = SimpleNamespace(alias="default")
    config = SimpleNamespace(engine_name=f"django.db.backends.{engine}")
    monkeypatch.setattr(registry, "_configs", {"default": config})
    # when
    with django_guard.as_if_in_a_block(["default"]):
        django_guard._checked(
            mock.Mock(), "SELECT x FROM dual", None, False, {"connection": connection}
        )
    # then
    assert len(recwarn) == count


@pytest.mark.parametrize(
    "place",
    [
        "in the block",
        "in a savepoint",
        "in a child task",
        "after it was allowed",
        "after overlapping uses",
        "after a write-back of the permission",
        "in a task that outlives the permission",
        "in a test",
        "in another Context during a test",
        "between the tests of a class",
    ],
)
async def test_a_write_in_an_open_block_raises_and_is_not_sent(django_sqlite, execenv, place):
    # when
    ran = await django_runs(WRITE, place)
    # then
    assert (ran.error, ran.rows) == (TransactionEscapeError, 0)


@pytest.mark.parametrize(
    "place",
    [
        "before a block",
        "after the block",
        "in a task that outlives the block",
        "in a task beside the block",
        "allowed",
        "allowed beside a use that ended",
        "allowed in a test",
        "after a test",
        "after a class of tests",
    ],
)
async def test_a_write_anywhere_else_runs(django_sqlite, execenv, place):
    # when
    ran = await django_runs(WRITE, place)
    # then
    assert (ran.error, ran.warnings, ran.rows) == (None, [], 1)


async def test_the_error_names_what_can_have_opened_the_transaction():
    # when
    message = django_guard._WHERE
    # then
    assert "async_atomic" in message
    assert "adelete()" in message
    assert "rolled_back()" in message
    assert "RollbackTestCase" in message


@pytest.mark.parametrize("place", ["in the block", "in a test", "between the tests of a class"])
async def test_a_write_to_another_database_runs(django_sqlite, execenv, place):
    # when
    ran = await django_runs(WRITE, place, alias="other")
    # then
    assert (ran.error, ran.warnings, ran.rows) == (None, [], 1)


@pytest.mark.parametrize("place", ["in the block", "in a test"])
async def test_a_read_in_an_open_block_warns_and_runs(django_sqlite, execenv, place):
    # when
    ran = await django_runs(READ, place)
    # then: the warning names the table and the line of the caller
    assert (ran.error, len(ran.warnings)) == (None, 1)
    assert 'read "t" inside an open transaction' in ran.warnings[0]
    assert ran.file.endswith("tests/support/django_guard.py")


@pytest.mark.parametrize("place", ["after the block", "allowed"])
async def test_a_read_anywhere_else_is_silent(django_sqlite, execenv, place):
    # when
    ran = await django_runs(READ, place)
    # then
    assert (ran.error, ran.warnings) == (None, [])


@pytest.mark.parametrize("statement", ["BEGIN", "SELECT 1"])
async def test_what_touches_no_table_is_silent_in_an_open_block(django_sqlite, execenv, statement):
    # when
    ran = await django_runs(statement, "in the block")
    # then
    assert (ran.error, ran.warnings) == (None, [])


@pytest.mark.parametrize("steps", ["connect", "reconnect"])
def test_the_check_is_first_in_the_list_once_and_stays_after_a_user_s_wrapper(django_sqlite, steps):
    # when: the connection is opened inside an `execute_wrapper()` block, whose exit pops the last entry
    during, after = wrappers_after(steps)
    # then
    assert during == ["_checked", "user_s"]
    assert after == ["_checked"]


def test_a_copy_of_a_connection_is_checked_too(django_sqlite):
    # when
    names = wrappers_of_a_copy()
    # then
    assert names == ["_checked"]


async def test_the_warning_as_an_error_reaches_the_await_that_caused_it(django_sqlite, execenv):
    # when / then
    with pytest.raises(TransactionEscapeWarning, match='read "t"'):
        await the_line_that_awaits_a_read(READ)


def test_a_block_whose_loop_was_closed_is_not_open(execenv):
    # when
    before, after = open_before_and_after_its_loop_closed()
    # then
    assert (before, after) == (True, False)


def test_a_permission_leaves_nothing_in_the_context():
    # when
    left = permissions_left_after_a_use()
    # then
    assert left == 0


def test_configure_has_django_s_connections_checked(django_sqlite, fake):
    # when
    names = wrappers_after_configure()
    # then
    assert names == ["_checked"]


@pytest.mark.parametrize(
    ("raised", "parent"),
    [(TransactionEscapeError, RuntimeError), (TransactionEscapeWarning, RuntimeWarning)],
)
def test_the_error_and_the_warning_are_runtime_ones(raised, parent):
    # when
    parents = raised.__mro__
    # then: no DatabaseError, which a retry loop would swallow
    assert parent in parents


def test_a_permission_is_no_decorator():
    # when / then: around an `async def` it would end before the coroutine runs
    with pytest.raises(TypeError, match="not a decorator"):
        permission_as_a_decorator()


def test_a_permission_is_used_once():
    # when / then
    with pytest.raises(RuntimeError, match="again for each"):
        permission_used_twice()


def test_a_permission_hides_no_error():
    # when / then
    with pytest.raises(ValueError, match="inside"):
        error_raised_while_allowed()
