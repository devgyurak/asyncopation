"""Load benchmark orchestrator: WSGI+sync vs ASGI+core async vs ASGI+Asyncopation.

    uv run python -m bench.run --configs wsgi,asgi-core,asgi-core-pool,asyncopation \
        --scenarios single,gather,nplus1,write --duration 10s --vus 50 --workers 4

Per (config, scenario): start the server, wait for /ready/, probe the endpoint (configs that
cannot serve it yet are reported as unavailable), run k6 (native binary if on PATH, otherwise
the docker compose `k6` service) while sampling DB connections and server RSS.

The servers get `bench.db.bench_env()`: the bench database and the default account
(`ASYNCOPATION_DB_USER=asyncopation`, whatever the shell exports). Django's documentation says to
disable persistent connections under ASGI and to use a pool instead
(https://docs.djangoproject.com/en/6.1/ref/databases/), so there are two configs of Django's async ORM:

- `wsgi`: persistent connections (`CONN_MAX_AGE=600`), one per thread;
- `asgi-core`: a new connection per request (`CONN_MAX_AGE=0`, Django's default), without a limit;
- `asgi-core-pool`: Django's own connection pool, on PostgreSQL and Oracle (Django has none for MySQL);
- `asyncopation`: its pool, and its ASGI handler (ADR-0018). The other ASGI configs keep Django's
  (`ASYNCOPATION_ASGI_HANDLER=django`);
- `asyncopation-django-asgi`: `asyncopation` with Django's ASGI handler, which says how much of a difference is
  the handler. Not one of the default configs.

`--connections` is the limit per worker process of every config but `asgi-core`: the threads of `wsgi`, the size
of the pools.

`asgi-core` uses up the ports of the machine: every closed connection keeps its local port for 30 s on macOS and
60 s on Linux (TIME_WAIT), and macOS has 16384 of them. So the runner waits that long after each of its rows,
and its rate times `--duration` has to stay below that number: with 10 s up to about 1600 requests per second on macOS.
Above it requests fail, and the row says so.

A row in which more than 0.1 % of the requests failed is reported as `failed-requests`, not `ok`: a request
that fails early is fast, so its latency says nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psutil

from bench.db import BENCH_DB, BENCH_DB_USER, ROOT, bench_env, ensure_bench_db, refuse_proxy

RESULTS = ROOT / "bench/results"
MAX_ERROR_RATE = 0.001
WSGI_CONN_MAX_AGE = 600
POOLED = {"asgi-core-pool", "asyncopation", "asyncopation-django-asgi"}
_CORE = [
    "uvicorn",
    "harness.site.asgi:application",
    "--workers",
    "{workers}",
    "--host",
    "{host}",
    "--port",
    "{port}",
    "--no-access-log",
    "--lifespan",
    "off",
]
_OURS = [*_CORE[:-1], "on"]  # LifespanApp opens the pools at startup
CONFIGS = {
    "wsgi": ("/sync", ["gunicorn", "harness.site.wsgi:application", "--workers", "{workers}",
                       "--worker-class", "gthread", "--threads", "{connections}", "--bind", "{host}:{port}", "--log-level", "warning"]),
    "asgi-core": ("/core", _CORE),
    "asgi-core-pool": ("/core", _CORE),
    "asyncopation": ("/aopt", _OURS),
    "asyncopation-django-asgi": ("/aopt", _OURS),
}  # fmt: skip
# (method, path) used to probe availability and to warm up each scenario.
PROBES = {
    "single": ("GET", "/book/{pk}/"),
    "gather": ("GET", "/dashboard/"),
    "nplus1": ("GET", "/books-with-authors/"),
    "write": ("POST", "/orders/"),
}


def server_env(config: str, connections: int) -> dict[str, str]:
    """The environment of one config's server (see the module docstring)."""
    env = bench_env(
        conn_max_age=WSGI_CONN_MAX_AGE if config == "wsgi" else 0,
        pool_size=connections if config in POOLED else None,
    )
    # The Django configs measure Django's ASGI handler too, not ours (ADR-0018).
    return env | {"ASYNCOPATION_ASGI_HANDLER": "ours" if config == "asyncopation" else "django"}


def server_command(
    config: str, *, host: str, port: int, workers: int, connections: int
) -> list[str]:
    template = CONFIGS[config][1]
    return [
        part.format(host=host, port=port, workers=workers, connections=connections)
        for part in template
    ]


def unavailable(config: str, vendor: str) -> str | None:
    """Why this config cannot run on this backend."""
    if config == "asgi-core-pool" and vendor in ("mysql", "mariadb"):
        return "Django has no connection pool for MySQL / MariaDB"
    return None


def cool_down(config: str, system: str = sys.platform) -> int:
    """Seconds until the ports of the connections this config opened are free again."""
    if config != "asgi-core":
        return 0
    return 32 if system == "darwin" else 62


def k6_result(returncode: int | None, summary: Path) -> dict[str, Any]:
    """The status and the numbers of a finished k6 run."""
    if returncode not in (0, 99) or not summary.exists():  # 99 = thresholds crossed, still valid
        return {"status": "error", "reason": f"k6 exited with {returncode}, see its output"}
    return outcome(parse_summary(summary))


def outcome(measured: dict[str, float]) -> dict[str, Any]:
    if measured["error_rate"] > MAX_ERROR_RATE:
        reason = f"{measured['error_rate']:.2%} of the requests failed, see the server log"
        return {"status": "failed-requests", "reason": reason, **measured}
    return {"status": "ok", **measured}


@dataclass
class Samples:
    connections: list[int] = field(default_factory=list)
    rss_mb: list[float] = field(default_factory=list)


class ConnectionCounter:
    """Counts server connections to the bench DB over one long-lived monitoring connection."""

    def __init__(self, vendor: str) -> None:
        self.vendor = vendor
        self.conn: Any = None

    async def __aenter__(self) -> ConnectionCounter:
        if self.vendor == "postgresql":
            import psycopg

            self.conn = await psycopg.AsyncConnection.connect(
                host="127.0.0.1", port=25432, user="asyncopation", password="asyncopation",
                dbname="asyncopation", autocommit=True,
            )  # fmt: skip
        elif self.vendor == "oracle":
            import oracledb
            from django.db import connections

            from harness.oracle_listener import admin_login

            # Only the administrator sees the sessions.
            self.conn = await oracledb.connect_async(
                **admin_login(), dsn=connections.settings["default"]["NAME"]
            )
        else:
            import asyncmy

            port = 23306 if self.vendor == "mysql" else 23307
            self.conn = await asyncmy.connect(
                host="127.0.0.1",
                port=port,
                user="asyncopation",
                password="asyncopation",
                autocommit=True,
            )
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.vendor in ("postgresql", "oracle"):
            await self.conn.close()
        else:
            self.conn.close()

    async def count(self) -> int:
        if self.vendor == "postgresql":
            cur = await self.conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                [BENCH_DB],
            )
            row = await cur.fetchone()
        elif self.vendor == "oracle":
            row = await self.conn.fetchone(
                "SELECT COUNT(*) FROM v$session WHERE username = :1", [BENCH_DB_USER.upper()]
            )
        else:
            # MySQL 8.4 deprecates information_schema.processlist; MariaDB ships with
            # performance_schema off.
            schema = "performance_schema" if self.vendor == "mysql" else "information_schema"
            async with self.conn.cursor() as cur:
                await cur.execute(
                    f"SELECT COUNT(*) FROM {schema}.processlist "
                    "WHERE db = %s AND id <> CONNECTION_ID()",
                    [BENCH_DB],
                )
                row = await cur.fetchone()
        return int(row[0]) if row else 0


def tree_rss_mb(pid: int) -> float:
    with contextlib.suppress(psutil.NoSuchProcess):
        proc = psutil.Process(pid)
        procs = [proc, *proc.children(recursive=True)]
        return sum(p.memory_info().rss for p in procs if p.is_running()) / 2**20
    return 0.0


async def sample(vendor: str, pid: int, samples: Samples, stop: asyncio.Event) -> None:
    async with ConnectionCounter(vendor) as counter:
        while not stop.is_set():
            samples.connections.append(await counter.count())
            samples.rss_mb.append(tree_rss_mb(pid))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=0.25)


async def wait_healthy(url: str, proc: asyncio.subprocess.Process, within: float = 30) -> None:
    async with httpx.AsyncClient() as client, asyncio.timeout(within):
        while True:
            if proc.returncode is not None:
                raise RuntimeError(f"server exited with {proc.returncode}")
            with contextlib.suppress(httpx.TransportError):
                if (await client.get(f"{url}/ready/")).status_code == 200:
                    return
            await asyncio.sleep(0.2)


async def warm_up(
    method: str, url: str, payload: dict[str, int], requests: int = 200, concurrency: int = 10
) -> None:
    """Prime worker processes, DB connections and caches before measuring."""
    async with httpx.AsyncClient() as client:
        for _ in range(requests // concurrency):
            await asyncio.gather(
                *(client.request(method, url, json=payload) for _ in range(concurrency))
            )


def k6_command(env: dict[str, str], summary: Path) -> list[str]:
    script_args = ["run", "--quiet", "--summary-export"]
    flags = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    if shutil.which("k6"):
        return ["k6", *script_args, str(summary), *flags, str(ROOT / "bench/k6/scenarios.js")]
    return [
        "docker", "compose", "--profile", "bench", "run", "--rm",
        "--user", f"{os.getuid()}:{os.getgid()}",  # on Linux the user of the image cannot write to results/
        "k6",
        *script_args, f"/results/{summary.name}", *flags, "/scripts/scenarios.js",
    ]  # fmt: skip


def parse_summary(path: Path) -> dict[str, float]:
    metrics = json.loads(path.read_text())["metrics"]
    duration = metrics["http_req_duration"]
    failed = metrics.get("http_req_failed", {})
    return {
        "p50_ms": duration["med"],
        "p95_ms": duration["p(95)"],
        "p99_ms": duration["p(99)"],
        "rps": metrics["http_reqs"]["rate"],
        "error_rate": failed.get("value", failed.get("rate", 0.0)),
    }


async def run_one(
    config: str, scenario: str, args: argparse.Namespace, pk_range: tuple[int, int]
) -> dict[str, Any]:
    if reason := unavailable(config, args.vendor):
        return {"config": config, "scenario": scenario, "status": "unavailable", "reason": reason}
    prefix = CONFIGS[config][0]
    host = "127.0.0.1" if shutil.which("k6") else "0.0.0.0"  # docker k6 must reach the host
    cmd = server_command(
        config, host=host, port=args.port, workers=args.workers, connections=args.connections
    )
    base = f"http://127.0.0.1:{args.port}"
    log_path = RESULTS / f"server-{config}-{scenario}-{dt.datetime.now():%H%M%S}.log"
    log = log_path.open("w")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        *cmd,
        cwd=ROOT,
        env=server_env(config, args.connections),
        stdout=log,
        stderr=log,
    )
    row: dict[str, Any] = {
        "config": config,
        "scenario": scenario,
        "server_log": log_path.name,
        "load_before": round(os.getloadavg()[0], 1),
    }
    try:
        try:
            await wait_healthy(base, proc)
        except (RuntimeError, TimeoutError) as exc:  # keep the other rows of the run
            return row | {"status": "error", "reason": f"server did not start: {exc}"}
        method, path = PROBES[scenario]
        url = base + prefix + path.format(pk=pk_range[0])
        payload = {"book": pk_range[0], "quantity": 1}
        try:
            async with httpx.AsyncClient() as client:
                status = (await client.request(method, url, json=payload)).status_code
            if status >= 400:
                return row | {"status": "unavailable", "reason": f"probe returned HTTP {status}"}
            await warm_up(method, url, payload)
        except httpx.TransportError as exc:
            return row | {"status": "error", "reason": f"the server did not answer: {exc!r}"}
        summary = RESULTS / f"k6-{config}-{scenario}-{dt.datetime.now():%H%M%S}.json"
        target = base if shutil.which("k6") else f"http://host.docker.internal:{args.port}"
        env = {
            "BASE_URL": target, "PREFIX": prefix, "SCENARIO": scenario, "VUS": str(args.vus),
            "DURATION": args.duration, "BOOK_MIN": str(pk_range[0]), "BOOK_MAX": str(pk_range[1]),
        }  # fmt: skip
        samples, stop = Samples(), asyncio.Event()
        sampler = asyncio.create_task(sample(args.vendor, proc.pid, samples, stop))
        k6 = await asyncio.create_subprocess_exec(*k6_command(env, summary), cwd=ROOT)
        await k6.wait()
        stop.set()
        await sampler
        result = k6_result(k6.returncode, summary)
        if result["status"] == "error":
            return row | result
        return row | {
            **result,
            "db_conn_peak": max(samples.connections, default=0),
            "db_conn_avg": statistics.fmean(samples.connections) if samples.connections else 0,
            "rss_peak_mb": max(samples.rss_mb, default=0.0),
        }
    finally:
        with contextlib.suppress(ProcessLookupError):  # it may have ended by itself
            proc.terminate()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=10)
        if proc.returncode is None:
            proc.kill()
        log.close()


def book_pk_range() -> tuple[int, int]:
    os.environ.update(
        {
            "ASYNCOPATION_DB_NAME": BENCH_DB,
            "ASYNCOPATION_DB_USER": BENCH_DB_USER,
            "DJANGO_SETTINGS_MODULE": "harness.settings",
        }
    )
    import django

    django.setup()
    from django.db import connections
    from django.db.models import Max, Min

    from harness.catalog.models import Book

    agg = Book.objects.aggregate(lo=Min("pk"), hi=Max("pk"))
    connections.close_all()  # the sampler counts the connections of the server only
    return int(agg["lo"]), int(agg["hi"])


def render(rows: list[dict[str, Any]]) -> str:
    head = "| config | scenario | status | p50 ms | p95 ms | p99 ms | req/s | errors | DB conn peak | RSS MB |"
    lines = [head, "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] != "ok":
            lines.append(
                f"| {r['config']} | {r['scenario']} | {r['status']}: {r.get('reason', '')} |||||||"
            )
            continue
        lines.append(
            f"| {r['config']} | {r['scenario']} | ok | {r['p50_ms']:.1f} | {r['p95_ms']:.1f} | {r['p99_ms']:.1f} "
            f"| {r['rps']:.0f} | {r['error_rate']:.2%} | {r['db_conn_peak']} | {r['rss_peak_mb']:.0f} |"
        )
    return "\n".join(lines)


async def main_async(args: argparse.Namespace, pk_range: tuple[int, int]) -> list[dict[str, Any]]:
    rows = []
    for config in args.configs.split(","):
        for scenario in args.scenarios.split(","):
            print(f"-> {config} / {scenario}", file=sys.stderr)
            rows.append(await run_one(config, scenario, args, pk_range))
            await asyncio.sleep(cool_down(config))
    return rows


def listener(vendor: str) -> contextlib.AbstractContextManager[None]:
    """Oracle's listener learns once a minute how many sessions have ended. `asgi-core` opens so many that it would refuse
    most of them, and then those of the next config."""
    if vendor != "oracle":
        return contextlib.nullcontext()
    from harness.oracle_listener import informed_listener

    return informed_listener()


def commit() -> str | None:
    """The commit that is measured, with ``+`` when files of it are changed."""
    git = ["git", "describe", "--always", "--abbrev=10", "--exclude=*", "--dirty=+"]
    done = subprocess.run(git, cwd=ROOT, capture_output=True, text=True, check=False)
    return done.stdout.strip() or None


def positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{number} is less than 1")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--configs", default="wsgi,asgi-core,asgi-core-pool,asyncopation")
    parser.add_argument("--scenarios", default="single,gather,nplus1,write")
    parser.add_argument("--duration", default="10s")
    parser.add_argument("--vus", type=int, default=50)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--connections",
        type=positive,
        default=10,
        help="limit per worker process: the threads of wsgi, the size of the pools",
    )
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--skip-seed", action="store_true")
    args = parser.parse_args()
    refuse_proxy()
    args.vendor = os.environ.get("ASYNCOPATION_DB", "postgresql")
    RESULTS.mkdir(exist_ok=True)
    if not args.skip_seed:
        ensure_bench_db()
    pk_range = book_pk_range()
    with listener(args.vendor):  # it can fail at its end: the results are written before
        rows = asyncio.run(main_async(args, pk_range))
        payload = {
            "kind": "load",
            "meta": {
                "timestamp": dt.datetime.now(dt.UTC).isoformat(),
                "commit": commit(),
                "backend": args.vendor,
                "machine": f"{platform.system()} {platform.machine()} cpus={os.cpu_count()}",
                "duration": args.duration,
                "vus": args.vus,
                "workers": args.workers,
                "connections_per_worker": args.connections,
            },
            "results": rows,
        }
        out = RESULTS / f"load-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
        out.write_text(json.dumps(payload, indent=2))
    print(render(rows))
    print(f"\nwritten: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
