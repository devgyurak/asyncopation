# Benchmarks

One Django site, four ways to run its ORM, measured on 2026-12-24 with `make bench` (Oracle on 2026-12-27). The numbers are for comparing the
configs with each other on one machine; they do not say how fast your application will be.

## Summary

Throughput of Asyncopation as a multiple of the other configs: the lowest and highest of the four scenarios, medians of five runs. For
Oracle they are the medians of the ratios inside each run, because every run had another machine.

| Database | Django's async ORM with its pool | Django's async ORM | WSGI, synchronous ORM |
|---|---|---|---|
| PostgreSQL | 1.8-2.6 | 3.3-7.8 | 1.3-2.0 |
| MySQL | Django has none | 3.9-10.8 | 1.0-1.9 |
| MariaDB | Django has none | 4.6-11.5 | 1.4-2.2 |
| Oracle ([on other machines](#oracle)) | 1.9-2.6 | 17-30 | 0.9-1.0 |

- **PostgreSQL, against Django's async ORM with Django's own pool** (the set-up Django recommends under ASGI): more in every one of the five runs. Our ORM and
  driver give 1.2-1.4 times of it, our [ASGI handler](guide/setup.md) the rest ([below](#the-orm-and-the-asgi-handler)); single runs differ more than that.
- **The site has no middlewares.** That is the best case for the handler: a synchronous middleware, or one that is a plain
  `MiddlewareMixin`, starts Django's thread per request again. Then expect the ORM's share only.
- **Against Django's async ORM without a pool:** the multiple contains the cost of a new connection per request. Django has no pool for MySQL and MariaDB.
  Our handler is part of it too; its share was measured on PostgreSQL only.
- **Against WSGI:** faster here, except [on Oracle](#oracle), but do not move to ASGI for it. The multiple needs a site without synchronous middlewares, and it depends on the machine: on a GitHub runner with 4 CPUs
  (one run on PostgreSQL, before we had the handler) WSGI had 1.4-1.6 times *our* throughput. On MySQL the p95 of WSGI was lower for every scenario but `single` (before #115).
  Asynchronous code is for requests that wait: for other services, for long-lived connections, for many clients. These requests are short, and the database is on the same machine.
- **MySQL and MariaDB, waiting for a connection:** a request that waits for the pool is no longer overtaken by later ones (#115). Measured on its own, with only `asyncopation`, that took the
  median p95 of `gather` from 39 to 25 ms on MySQL and from 33 to 20 ms on MariaDB, and of `nplus1` from 44 to 32 and from 44 to 27 ms (six runs per side on MySQL, ten before and five after on MariaDB).
  In pairs of runs with `write` alone it went from 19 to 15 ms (ten pairs) and from 23 to 17 ms (twelve). In the runs with all four scenarios the p95 of `write` went up on MySQL and down on MariaDB: its runs differ too much
  to say. Throughput did not change clearly.

## Configs

| Config | Server | ORM | Database connections |
|---|---|---|---|
| `wsgi` | gunicorn, 4 workers of 10 threads | synchronous | persistent, one per thread |
| `asgi-core` | uvicorn, 4 workers | Django's `a*` methods | a new one per request (Django's default), no limit |
| `asgi-core-pool` | uvicorn, 4 workers | Django's `a*` methods | Django's pool, at most 10 per worker (PostgreSQL and Oracle) |
| `asyncopation` | uvicorn, 4 workers, our ASGI handler | Asyncopation | its pool, at most 10 per worker |

| Scenario | Request |
|---|---|
| `single` | one row by primary key |
| `gather` | three independent queries: `asyncio.gather()` in the ASGI configs. Only Asyncopation runs them at the same time: Django's async ORM and `wsgi` run them one after the other |
| `nplus1` | 20 books and their authors in two queries (`prefetch_related()`, or `afetch()` on the first book) |
| `write` | an insert in a savepoint in a transaction, with a commit hook. Django has no asynchronous transactions, so `asgi-core` and `asgi-core-pool` run it as synchronous code in a thread |

## Method

- k6 1.8.3 in Docker with 50 virtual users and no pause between requests, 10 s per row after a warm-up of 200 requests.
  `asgi-core` rows are followed by a pause of 32 s, until their ports are free again.
- Five runs, each with the configs in another order. A number is the **median of the five runs**, and the range is
  the lowest and highest run. No request failed. On PostgreSQL one of the five was measured again and the first result dropped; that one was better for
  Asyncopation than the one that is in the tables.
- Machine: Apple M5 Pro (15 cores), 24 GiB RAM, macOS 27.3.1. The servers, k6 and the databases (PostgreSQL 17, MySQL 8.4,
  MariaDB 11.8 in Docker) shared it. The databases keep their data in memory and do not wait for the disk (`fsync` off), so `write` is
  faster than on a real server. Do not compare the databases with each other.
- Python 3.13, Django 6.1.3, psycopg 3.3.9, asyncmy 0.2.18, mysqlclient 2.3.2, uvicorn 0.54 (uvloop, httptools), gunicorn 27.0.
- **The machine was not quiet.** Other software was running, and the load average before a row was between 7 and 60 on 15 cores. That is why
  the ranges are wide: do not read anything into a difference that is smaller than they are.
- Not measured: a database across a network, more than one machine, third-party pools in front of Django.

## PostgreSQL

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 3923 | 2145-4202 | 12 | 26 | 20-71 | 32 | 40 | 273 |
| `single` | `asgi-core` | 1014 | 930-1212 | 48 | 77 | 58-87 | 100 | 46 | 339 |
| `single` | `asgi-core-pool` | 3080 | 2279-3577 | 16 | 23 | 20-32 | 27 | 40 | 342 |
| `single` | `asyncopation` | 7906 | 5535-9139 | 6 | 11 | 8-16 | 12 | 36 | 331 |
| `gather` | `wsgi` | 2583 | 1862-2777 | 18 | 32 | 32-60 | 39 | 40 | 272 |
| `gather` | `asgi-core` | 875 | 280-989 | 56 | 98 | 81-288 | 119 | 44 | 333 |
| `gather` | `asgi-core-pool` | 2039 | 1298-2064 | 23 | 40 | 34-61 | 51 | 40 | 337 |
| `gather` | `asyncopation` | 3894 | 3352-4316 | 11 | 24 | 16-30 | 27 | 40 | 331 |
| `nplus1` | `wsgi` | 2469 | 1119-2816 | 18 | 42 | 30-122 | 54 | 40 | 275 |
| `nplus1` | `asgi-core` | 1006 | 411-1061 | 49 | 79 | 67-272 | 100 | 49 | 342 |
| `nplus1` | `asgi-core-pool` | 1787 | 1362-2217 | 26 | 41 | 38-55 | 50 | 40 | 341 |
| `nplus1` | `asyncopation` | 3297 | 2977-3496 | 13 | 24 | 20-34 | 26 | 38 | 332 |
| `write` | `wsgi` | 2434 | 1566-2654 | 18 | 47 | 33-72 | 57 | 39 | 272 |
| `write` | `asgi-core` | 1006 | 236-1044 | 50 | 76 | 68-1113 | 99 | 48 | 335 |
| `write` | `asgi-core-pool` | 1994 | 1637-2265 | 22 | 39 | 33-85 | 45 | 40 | 338 |
| `write` | `asyncopation` | 4270 | 3925-4554 | 10 | 22 | 16-27 | 24 | 36 | 330 |

## MySQL

From before the pool served waiting requests in order (#115): the p95 and p99 of `asyncopation` are higher here than they are now
([Summary](#summary)). The same goes for MariaDB. The machine was too busy to measure both again.

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 4158 | 3586-4657 | 11 | 25 | 20-28 | 30 | 40 | 320 |
| `single` | `asgi-core` | 711 | 419-1168 | 70 | 107 | 74-191 | 131 | 49 | 446 |
| `single` | `asyncopation` | 7703 | 6417-9291 | 5 | 12 | 9-18 | 16 | 35 | 328 |
| `gather` | `wsgi` | 2933 | 2405-3410 | 15 | 31 | 25-40 | 37 | 40 | 319 |
| `gather` | `asgi-core` | 683 | 473-1027 | 69 | 115 | 68-170 | 141 | 43 | 393 |
| `gather` | `asyncopation` | 3653 | 1673-4653 | 10 | 41 | 32-89 | 52 | 40 | 326 |
| `nplus1` | `wsgi` | 2680 | 1921-3121 | 17 | 33 | 27-50 | 40 | 40 | 321 |
| `nplus1` | `asgi-core` | 778 | 379-1012 | 62 | 97 | 68-240 | 112 | 46 | 430 |
| `nplus1` | `asyncopation` | 2998 | 1077-3730 | 13 | 44 | 37-114 | 82 | 36 | 320 |
| `write` | `wsgi` | 3116 | 2234-3667 | 14 | 27 | 21-40 | 33 | 40 | 317 |
| `write` | `asgi-core` | 661 | 594-926 | 73 | 104 | 73-153 | 126 | 44 | 476 |
| `write` | `asyncopation` | 3065 | 1784-5687 | 12 | 39 | 14-62 | 57 | 36 | 288 |

## MariaDB

From before #115, as the table for MySQL.

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 3938 | 3400-4165 | 12 | 26 | 23-31 | 32 | 40 | 320 |
| `single` | `asgi-core` | 753 | 504-900 | 63 | 101 | 82-143 | 133 | 41 | 436 |
| `single` | `asyncopation` | 8630 | 4218-9230 | 5 | 14 | 14-25 | 28 | 35 | 331 |
| `gather` | `wsgi` | 2638 | 2434-3392 | 14 | 36 | 26-54 | 47 | 39 | 319 |
| `gather` | `asgi-core` | 654 | 546-688 | 72 | 122 | 111-141 | 164 | 43 | 450 |
| `gather` | `asyncopation` | 4251 | 2083-4873 | 10 | 31 | 23-79 | 49 | 40 | 329 |
| `nplus1` | `wsgi` | 2234 | 1861-3131 | 19 | 41 | 32-58 | 52 | 40 | 322 |
| `nplus1` | `asgi-core` | 680 | 307-825 | 70 | 111 | 85-260 | 134 | 44 | 418 |
| `nplus1` | `asyncopation` | 3098 | 2642-3547 | 13 | 39 | 33-52 | 72 | 37 | 332 |
| `write` | `wsgi` | 2583 | 1421-3651 | 17 | 32 | 25-95 | 43 | 40 | 320 |
| `write` | `asgi-core` | 588 | 260-731 | 76 | 128 | 113-324 | 160 | 48 | 428 |
| `write` | `asyncopation` | 4297 | 3270-5053 | 9 | 23 | 17-35 | 31 | 34 | 329 |

## Oracle

Measured on 2026-12-27, and **not on the machine above**: five runs, each on a GitHub runner of its own (4 CPUs, 16 GB) with Oracle Database Free 23 in
Docker, which uses at most two CPUs. The servers, k6 and the database shared those 4 CPUs. Do not compare the numbers with the other tables.
Python 3.13, Django 6.1.4, python-oracledb 26.2.0; the pause after an `asgi-core` row was 62 s.
The runs recorded the commit `a8496d42d1` of a temporary branch: the `c3f2a68482` in the file plus the workflow that started them. The ratios in
the file (`rps_ratios_of_asyncopation`) were calculated from the single runs, not by `bench.combine`.

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 2072 | 2003-3131 | 16 | 55 | 36-73 | 69 | 38 | 321 |
| `single` | `asgi-core` | 87 | 66-103 | 562 | 690 | 577-906 | 1293 | 7 | 385 |
| `single` | `asgi-core-pool` | 833 | 623-1018 | 55 | 100 | 80-166 | 134 | 40 | 373 |
| `single` | `asyncopation` | 2424 | 1993-3178 | 16 | 42 | 27-52 | 57 | 37 | 363 |
| `gather` | `wsgi` | 1389 | 1057-1600 | 29 | 92 | 55-100 | 106 | 35 | 319 |
| `gather` | `asgi-core` | 43 | 36-54 | 1140 | 1283 | 1039-1771 | 2168 | 7 | 379 |
| `gather` | `asgi-core-pool` | 496 | 372-605 | 95 | 156 | 136-208 | 236 | 40 | 373 |
| `gather` | `asyncopation` | 1020 | 990-1472 | 34 | 70 | 54-89 | 95 | 40 | 362 |
| `nplus1` | `wsgi` | 827 | 614-1043 | 40 | 133 | 92-195 | 154 | 37 | 324 |
| `nplus1` | `asgi-core` | 46 | 39-53 | 1050 | 1196 | 1040-1665 | 1994 | 7 | 383 |
| `nplus1` | `asgi-core-pool` | 463 | 312-550 | 94 | 169 | 147-255 | 226 | 40 | 373 |
| `nplus1` | `asyncopation` | 956 | 768-1063 | 51 | 83 | 74-123 | 118 | 39 | 364 |
| `write` | `wsgi` | 1531 | 1150-1744 | 22 | 76 | 65-99 | 128 | 37 | 319 |
| `write` | `asgi-core` | 84 | 73-100 | 570 | 764 | 593-810 | 1563 | 10 | 377 |
| `write` | `asgi-core-pool` | 723 | 561-886 | 59 | 127 | 88-141 | 166 | 40 | 373 |
| `write` | `asyncopation` | 1304 | 1152-1801 | 31 | 63 | 61-136 | 91 | 37 | 362 |

Throughput of `asyncopation` as a multiple of the others: median and range of the ratios inside each run, which had one machine for all configs.

| Scenario | `asgi-core-pool` | `asgi-core` | `wsgi` |
|---|---|---|---|
| `single` | 2.6 (2.4-3.8) | 30 (23-36) | 0.97 (0.97-1.21) |
| `gather` | 2.2 (1.7-3.0) | 28 (19-34) | 0.92 (0.73-0.95) |
| `nplus1` | 1.9 (1.8-2.5) | 20 (18-22) | 1.00 (0.93-1.29) |
| `write` | 1.9 (1.6-2.3) | 17 (14-21) | 0.99 (0.75-1.18) |

- **Against Django's async ORM with its own pool:** more in every run. As on PostgreSQL, a part of it is our ASGI handler; it was not measured apart.
- **Against WSGI: no faster**, and slower in `gather` in every run. The median p95 was lower. On these 4 CPUs WSGI did better on PostgreSQL too ([Summary](#summary)).
- **`asgi-core` opens a connection per request**, and Oracle takes long for that: do not use it without a pool. The multiple says that, and nothing about the ORM.
  In a first attempt Oracle's listener even refused 75-96 % of its requests, because it learns once a minute how many sessions have ended. For these
  runs the benchmark told it five times a second, for all configs.

`DB connections` is the median over the runs of the highest number of connections, sampled every 250 ms. `Memory` is the
resident memory of all processes of the server.

## The ORM and the ASGI handler

`asyncopation` differs from `asgi-core-pool` in two things. The config `asyncopation-django-asgi` has our ORM and Django's
handler, so it separates them. PostgreSQL, another five runs, each with the three configs in another order; requests per second and p95:

| Scenario | `asgi-core-pool` | `asyncopation-django-asgi` | `asyncopation` | ORM and driver | Handler |
|---|---|---|---|---|---|
| `single` | 3289 / 22 ms | 4267 / 19 ms | 7778 / 11 ms | 1.30 (0.80-1.43) | 1.66 (1.48-3.03) |
| `gather` | 2152 / 36 ms | 2870 / 23 ms | 4002 / 18 ms | 1.41 (1.20-1.48) | 1.34 (1.25-1.79) |
| `nplus1` | 1774 / 45 ms | 2440 / 33 ms | 3173 / 25 ms | 1.20 (1.16-1.61) | 1.28 (0.90-1.79) |
| `write` | 2201 / 38 ms | 2723 / 27 ms | 4094 / 20 ms | 1.23 (1.06-1.36) | 1.46 (1.25-2.40) |

The last two columns are the median and range of the ratios inside each run: the second config against the first, and the third
against the second.

## Requests that wait for something else

The scenarios above only talk to the database. Many asynchronous views also wait for another service, so this measures what becomes of the connections
meanwhile: 50 requests at once, each with one query, one second of `asyncio.sleep()` in the place of the other service, and one more query; three times in
one process. `make bench-external-wait`, measured on 2026-12-26 on PostgreSQL; median and range of three runs, the seconds of a run being the median of its three times.
The row with 50 is from a second call with `--connections 50`, in which `asgi-core` took 1.10 s and `asyncopation` 1.04 s:

| Config | DB connections (peak) | Seconds for 50 requests |
|---|---|---|
| `asgi-core` | 50 (50-50) | 1.09 (1.09-1.09) |
| `asgi-core-pool`, at most 10 | 10 (10-10) | 5.05 (5.05-5.05) |
| `asgi-core-pool`, at most 50 | 50 (50-50) | 1.06 (1.05-1.06) |
| `asyncopation`, at most 10 | 10 (9-10) | 1.03 (1.02-1.04) |

- **Django keeps a request's connection until the request ends**, also while the view waits. Without a pool that is a connection per request. With a
  pool of 10, ten requests hold all of them for a second and the other forty wait: five rounds of one second. With a pool of 50 nobody waits, and it holds 50.
- **Asyncopation borrows a connection for each query** and gives it back before the wait, so 10 connections serve 50 requests without those rounds.
- **Its pool grows towards its limit too.** It had opened 5-6 connections after the first 50 requests and 9-10 after the third 50 (10 also with a limit of 50): a pool grows while
  queries wait for it, and closes connections only after minutes without use. Plan the database for `max_size` ([setup](guide/setup.md#connection-pools)).
- **This is not a speed-up over Django with enough connections.** Without a pool, or with one of 50, Django took 0.02-0.06 s longer in the same call. In that are also our ASGI handler and
  Django's opening and closing of connections; the parts were not measured. The difference is the number of connections.
- **This is the best case for Asyncopation:** short queries, a long wait and no transaction. Without the wait, expect a difference like that of the tables above, and an
  `async_atomic` block around the wait keeps its connection too.
- Not measured: closing Django's connection by hand before the wait, and PgBouncer in transaction mode in front of Django without its pool, which should share the server's
  connections between the waiting requests as well (the 50 connections to PgBouncer remain).
- One process on the machine [above](#method), with a load average of 5 to 7, without a server or a network between client and Django. `wsgi` is not in it: there a waiting
  request keeps a thread.

## Pool size

The default `max_size` is 10 per worker process and database. This is `make bench BENCH_ARGS="--configs asyncopation --connections N"` with three sizes
(4 workers, so up to 20, 40 and 80 connections), in requests per second and p95. Medians of five runs on PostgreSQL and four on MySQL and MariaDB (five for 20 on MySQL). The
MySQL and MariaDB runs are from before the pool served waiting requests in order (#115), so their p95 is higher than it is now:

| Database | Scenario | 5 | 10 (default) | 20 |
|---|---|---|---|---|
| PostgreSQL | `single` | 7769 / 10 ms | 7669 / 12 ms | 7986 / 9 ms |
| PostgreSQL | `gather` | 3671 / 20 ms | 3736 / 26 ms | 4216 / 19 ms |
| PostgreSQL | `write` | 4149 / 19 ms | 4447 / 22 ms | 4324 / 18 ms |
| MySQL | `single` | 7847 / 17 ms | 8320 / 11 ms | 8322 / 11 ms |
| MySQL | `gather` | 3928 / 32 ms | 4184 / 32 ms | 4327 / 27 ms |
| MySQL | `write` | 4200 / 27 ms | 5088 / 19 ms | 5380 / 17 ms |
| MariaDB | `single` | 6995 / 19 ms | 7757 / 12 ms | 7816 / 10 ms |
| MariaDB | `gather` | 2813 / 45 ms | 3753 / 33 ms | 3939 / 24 ms |
| MariaDB | `write` | 3147 / 43 ms | 4043 / 26 ms | 4337 / 18 ms |

- **PostgreSQL:** the size hardly matters here; the runs of one size differ more than the sizes do.
- **MySQL and MariaDB:** 5 is too small for 12 clients per worker, most clearly for `write`. From 10 to 20 there is a little more throughput and a shorter tail.
- **10 stays the default.** 20 would double the connections a server has to accept, for at most 13 % more throughput. With 4 workers that is 80
  of the 100 connections PostgreSQL allows by default. Raise it if requests wait for a connection
  ([setup](guide/setup.md)).
- `min_size` (1) was not measured. It decides how many connections an idle process keeps, not how many a busy one can use.

## Cost of the drivers

`make bench-micro` compares the driver layer with direct calls of the client library, as CPU time per operation in
interleaved rounds. The ranges are over all cases (statement, result size, number of tasks) in two runs per database, on a busy
machine and before #115:

| Driver | Against | CPU time |
|---|---|---|
| PostgreSQL | `pool.connection()` of psycopg's pool | 0.84-1.27 times |
| PostgreSQL | `pool.getconn()`, without the context manager | 0.91-1.22 times |
| MySQL, MariaDB | asyncmy and its pool | 0.93-1.61 times, mostly 1.1-1.45 |

Without a server (the statement answers at once), the MySQL driver took 4-6 µs per query (the lowest and highest run) and the direct call 0.4-0.6 µs.
In the lowest run 3.6 µs lie between them. About 2 µs of that are two `asyncio.timeout()` blocks, one around taking a connection and one around
its reset when it goes back; the rest is the reset itself, formatting and encoding the statement, and the context manager.
Serving waiting requests in order (#115) came later and adds about 0.3 µs. The PostgreSQL driver adds 0.7-0.8 µs in all.

With one client and no HTTP, `adelete()` of an author with 120 dependent rows takes about 1.1-1.3 times the CPU of Django's.

## Run it yourself

```bash
make db-up
ASYNCOPATION_DB=postgresql make bench   # or mysql, mariadb, oracle (make oracle-up); writes bench/results/load-<time>.json
uv run python -m bench.combine combined.json bench/results/load-A.json bench/results/load-B.json
make bench-external-wait                # PostgreSQL, one minute; prints the table (BENCH_ARGS="--connections 50" for the larger pool)
```

The data behind the first three tables is in [`bench/baseline/`](../bench/baseline/README.md), and that of Oracle, the handler and the pool size in
[`bench/report/`](../bench/report/) (medians and ranges). The single runs, the driver costs, the requests that wait, the figures for #115 and the run on the GitHub runner are not in the repository.
