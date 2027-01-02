"""Database connections while requests wait for something that is not the database.

    make bench-external-wait        # = uv run python -m bench.external_wait

``--requests`` requests at once; each runs one query, waits ``--wait`` seconds (``asyncio.sleep()`` in the place of a
call to another service) and runs one more query. When all are done the same number follows, ``--bursts`` times: a
pool grows while queries wait for it and keeps what it opened, so one burst on a new pool would show fewer
connections than a running server has. Measured: the most connections PostgreSQL had open, and the seconds until the
last request of a burst was finished (Django closes or returns its connection as part of that).

The configs are those of ``bench.run``: ``asgi-core`` (Django's async ORM, a connection per request), ``asgi-core-pool``
(with Django's own pool) and ``asyncopation``. Both pools have at most ``--connections`` connections. Every
measurement runs in a process of its own, which calls the ASGI application directly: no server and no network
between the client and Django. ``asyncopation`` runs with its own ASGI handler, the others with Django's. PostgreSQL
only, because Django has a pool for no other of our databases.

This is the case Asyncopation is made for: short queries, a long wait and no transaction around it. An ``async_atomic``
block keeps its connection during the wait, as Django does.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any

import httpx

from bench.db import BENCH_DB, ROOT, ensure_bench_db, refuse_proxy
from bench.run import server_env

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

CONFIGS = {"asgi-core": "/core/", "asgi-core-pool": "/core/", "asyncopation": "/aopt/"}
APP_NAME = "asyncopation-external-wait"
SAMPLE_EVERY = 0.02
SETTLE = 0.1  # a connection may still be opening or closing when the last request is finished


# ------------------------------------------------------------------ the site
async def core(request: HttpRequest) -> HttpResponse:
    from django.http import HttpResponse

    from harness.catalog.models import Book

    await Book.objects.acount()
    await asyncio.sleep(float(request.GET["wait"]))  # ty: ignore[invalid-argument-type] - QueryDict's stub allows a list
    return HttpResponse(str(await Book.objects.acount()))


async def aopt(request: HttpRequest) -> HttpResponse:
    from django.http import HttpResponse

    from harness.catalog.models import Book

    await Book.aobjects.acount()
    await asyncio.sleep(float(request.GET["wait"]))  # ty: ignore[invalid-argument-type] - QueryDict's stub allows a list
    return HttpResponse(str(await Book.aobjects.acount()))


# ------------------------------------------------------------------ one measurement (child process)
async def _sample(connection: Any, app_name: str, counts: list[int]) -> None:
    query = "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s"
    while True:
        cursor = await connection.execute(query, [app_name])
        counts.append((await cursor.fetchone())[0])
        await asyncio.sleep(SAMPLE_EVERY)


async def _measure(
    app: Any, config: str, requests: int, wait: float, bursts: int
) -> dict[str, Any]:
    import psycopg
    from django.db import connections

    import asyncopation

    if config == "asyncopation":
        await asyncopation.setup()  # what LifespanApp does when a server starts
    path = CONFIGS[config]
    db = connections["default"].settings_dict
    counts: list[int] = []
    peaks: list[int] = []
    seconds: list[float] = []
    transport = httpx.ASGITransport(app=app)
    async with (
        await psycopg.AsyncConnection.connect(
            host=db["HOST"], port=db["PORT"], user=db["USER"], password=db["PASSWORD"],
            dbname=db["NAME"], autocommit=True,
        ) as observer,
        httpx.AsyncClient(transport=transport, base_url="http://bench", timeout=None) as client,
    ):  # fmt: skip
        # Opens the pool of the configs that have one, so that no config pays for it below.
        (await client.get(path, params={"wait": 0})).raise_for_status()
        await asyncio.sleep(SETTLE)
        sampler = asyncio.create_task(_sample(observer, db["OPTIONS"]["application_name"], counts))
        for _ in range(bursts):
            started = time.perf_counter()
            responses = await asyncio.gather(
                *(client.get(path, params={"wait": wait}) for _ in range(requests))
            )
            seconds.append(time.perf_counter() - started)
            for response in responses:
                response.raise_for_status()
            await asyncio.sleep(SETTLE)
            if sampler.done():
                sampler.result()  # its error, not that of an empty list
            peaks.append(max(counts))
        sampler.cancel()
        await asyncio.wait([sampler])
        if not sampler.cancelled():
            sampler.result()  # it failed: the peak it saw so far is no result
    await asyncopation.close()
    return {"connections": max(peaks), "seconds": statistics.median(seconds), "peaks": peaks}


def _child(config: str, requests: int, wait: float, bursts: int) -> None:
    import django
    from django.conf import settings
    from django.urls import path

    settings.DATABASES["default"].setdefault("OPTIONS", {})["application_name"] = (
        f"{APP_NAME}-{os.getpid()}"
    )
    django.setup()
    settings.ROOT_URLCONF = (path("core/", core), path("aopt/", aopt))
    if config == "asyncopation":
        from asyncopation.asgi import get_asgi_application
    else:
        from django.core.asgi import get_asgi_application
    result = asyncio.run(_measure(get_asgi_application(), config, requests, wait, bursts))
    print(json.dumps(result))


# ------------------------------------------------------------------ all of them
def measure(
    config: str,
    *,
    requests: int,
    wait: float,
    bursts: int,
    connections: int,
    database: str = BENCH_DB,
) -> dict[str, Any]:
    command = [sys.executable, "-m", "bench.external_wait", "--child", config]
    command += ["--requests", str(requests), "--wait", str(wait), "--bursts", str(bursts)]
    env = server_env(config, connections) | {"ASYNCOPATION_DB_NAME": database}
    done = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True, check=True)
    return json.loads(done.stdout.splitlines()[-1])


def in_order(run: int) -> list[str]:
    """The configs, starting with another one in every run."""
    names = list(CONFIGS)
    first = run % len(names)
    return names[first:] + names[:first]


def render(results: dict[str, list[dict[str, Any]]]) -> str:
    """Median (lowest-highest) of the runs."""
    lines = ["| config | connections (peak) | seconds per burst |", "|---|---|---|"]
    for config, runs in results.items():
        peaks = [run["connections"] for run in runs]
        seconds = [run["seconds"] for run in runs]
        lines.append(
            f"| {config} | {statistics.median(peaks):g} ({min(peaks)}-{max(peaks)}) "
            f"| {statistics.median(seconds):.2f} ({min(seconds):.2f}-{max(seconds):.2f}) |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--requests", type=int, default=50, help="requests at the same time")
    parser.add_argument("--wait", type=float, default=1.0, help="seconds between the two queries")
    parser.add_argument("--connections", type=int, default=10, help="largest size of the pools")
    parser.add_argument("--bursts", type=int, default=3, help="times, in one process")
    parser.add_argument("--runs", type=int, default=3, help="processes per config")
    parser.add_argument("--child", choices=CONFIGS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        _child(args.child, args.requests, args.wait, args.bursts)
        return
    refuse_proxy()
    if os.environ.get("ASYNCOPATION_DB", "postgresql") != "postgresql":
        raise SystemExit("PostgreSQL only: Django has no pool for MySQL and MariaDB")
    ensure_bench_db()
    results: dict[str, list[dict[str, Any]]] = {config: [] for config in CONFIGS}
    for run in range(args.runs):
        for config in in_order(run):
            result = measure(
                config,
                requests=args.requests,
                wait=args.wait,
                bursts=args.bursts,
                connections=args.connections,
            )
            results[config].append(result)
            print(
                f"run {run + 1} {config}: {result['peaks']} connections at most so far, "
                f"after each burst, {result['seconds']:.2f} s"
            )
    print(
        f"\n{args.requests} requests at once, {args.wait:g} s between two queries, {args.bursts} times, ",
        end="",
    )
    print(f"pools of at most {args.connections}; median (range) of {args.runs} runs\n")
    print(render(results))


if __name__ == "__main__":
    main()
