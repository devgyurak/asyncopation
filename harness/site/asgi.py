import asyncio
import os

from django.conf import settings
from django.core.asgi import get_asgi_application as get_django_application

from harness.settings import VENDOR

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "harness.settings")

# e2e: tag this process's database sessions so tests (and the diagnostics below) can count them.
# PostgreSQL tags them with an `application_name`, Oracle with the name of the program. MySQL/MariaDB have none: there the process logs
# in as a user of its own (`ASYNCOPATION_DB_USER`, created per test) and the tag is that user.
_APP_NAME = os.environ.get("ASYNCOPATION_APP_NAME")
_TAG_OPTION = {"postgresql": "application_name", "oracle": "program"}.get(VENDOR)
if _APP_NAME and _TAG_OPTION:
    settings.DATABASES["default"].setdefault("OPTIONS", {})[_TAG_OPTION] = _APP_NAME

if os.environ.get("ASYNCOPATION_ASGI_HANDLER") == "django":
    _django_application = get_django_application()  # the benchmark's Django configs
else:
    from asyncopation.asgi import get_asgi_application

    _django_application = get_asgi_application()


async def _pg_session_count() -> int:
    """pg_stat_activity sessions tagged with this process's application name."""
    import psycopg
    from django.db import connections

    cfg = connections["default"].settings_dict
    async with await psycopg.AsyncConnection.connect(
        dbname=cfg["NAME"],
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        host=cfg["HOST"],
        port=cfg["PORT"],
        application_name="asyncopation-diag",
        autocommit=True,
    ) as connection:
        cursor = await connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s", [_APP_NAME]
        )
        row = await cursor.fetchone()
    return int(row[0]) if row else 0


async def _my_session_count() -> int:
    """Processlist sessions of the user this process logs in as (its tag, see above), the
    diagnostic connection excluded. That user has no PROCESS privilege, so the server shows it its
    own sessions only."""
    import asyncmy
    from django.db import connections

    cfg = connections["default"].settings_dict
    schema = "performance_schema" if VENDOR == "mysql" else "information_schema"
    connection = await asyncmy.connect(
        host=cfg["HOST"],
        port=int(cfg["PORT"]),
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        db=cfg["NAME"],
        autocommit=True,
    )
    try:
        async with connection.cursor() as cursor:
            await cursor.execute(
                f"SELECT COUNT(*) FROM {schema}.processlist WHERE user = %s AND id <> CONNECTION_ID()",
                [cfg["USER"]],
            )
            row = await cursor.fetchone()
    finally:
        await connection.ensure_closed()
    return int(row[0]) if row else 0


async def _oracle_session_count() -> int:
    """`v$session` sessions of the program this process says it is. Only the administrator of the test container may
    read that view; it has the same password."""
    import oracledb
    from django.db import connections

    cfg = connections["default"].settings_dict
    async with oracledb.connect_async(
        user="system", password=cfg["PASSWORD"], dsn=cfg["NAME"]
    ) as connection:
        row = await connection.fetchone(
            "SELECT COUNT(*) FROM v$session WHERE program = :1", [_APP_NAME]
        )
    return int(row[0]) if row else 0


async def _session_count() -> int:
    """The server sessions this process has open (e2e diagnostics)."""
    if VENDOR == "postgresql":
        return await _pg_session_count()
    if VENDOR == "oracle":
        return await _oracle_session_count()
    return await _my_session_count()


async def _safe_session_count() -> int:
    """-1 when the diagnostic connection fails: diagnostics must never break the real shutdown."""
    try:
        return await _session_count()
    except Exception:
        return -1


async def _count_after_the_server_reaped_closed_sessions() -> int:
    count = await _safe_session_count()
    for _ in range(40):
        if count == 0:
            break
        await asyncio.sleep(0.1)
        count = await _safe_session_count()
    return count


def _wrap_with_lifespan(app):
    from asyncopation.connection.asgi import LifespanApp

    lifespan_app = LifespanApp(app)

    async def application(scope, receive, send):
        if scope["type"] != "lifespan" or not _APP_NAME:
            await lifespan_app(scope, receive, send)
            return
        state = {"before": -1}

        async def counting_receive():
            message = await receive()
            if message["type"] == "lifespan.shutdown":
                state["before"] = await _safe_session_count()  # the pools are still open here
            return message

        async def report(message):
            if message["type"] == "lifespan.shutdown.complete":
                # close() has finished; print before telling the server, which exits right after
                after = await _count_after_the_server_reaped_closed_sessions()
                # e2e: tests read this line from the server log (sessions before close / after)
                print(
                    f"ASYNCOPATION_DIAG sessions before-close={state['before']} after-shutdown={after}",
                    flush=True,
                )
            await send(message)

        await lifespan_app(scope, counting_receive, report)

    return application


application = _wrap_with_lifespan(_django_application)
