# Benchmarks

One Django site, four ways to run its ORM, measured on 2026-12-24 with `make bench`. The numbers are for comparing the
configs with each other on one machine; they do not say how fast your application will be.

## Summary

- **PostgreSQL, against Django's async ORM with Django's own pool** (the set-up Django recommends under ASGI): about the
  same. Asyncopation had more throughput in all five runs for `write` (8-30 % more) and in four of five for `gather`,
  less in four of five for `nplus1` (4-8 % less), and `single` went either way.
- **MySQL and MariaDB, against Django's async ORM:** about 2-8 times the throughput in single runs. Django has no pool
  for these databases, so this contains the cost of a new connection per request.
- **Against WSGI with the synchronous ORM:** no general gain. WSGI was often as fast or faster, most clearly for `nplus1` on
  every database. Asynchronous code is for requests that wait (other services, long-lived connections, many clients);
  these requests are short, and the database is on the same machine. On a GitHub runner with 4 CPUs (one run, PostgreSQL) WSGI had
  1.3-1.6 times the throughput of Asyncopation; the comparison with Django's pool looked the same as here.
- **`gather` and `nplus1` on MySQL and MariaDB have a long tail:** p95 is higher than with WSGI in 8 and in 10 of 10 runs. The
  probable cause is that the asyncmy pool can hand a free connection to a new request before one that is already waiting (#115).

## Configs

| Config | Server | ORM | Database connections |
|---|---|---|---|
| `wsgi` | gunicorn, 4 workers of 10 threads | synchronous | persistent, one per thread |
| `asgi-core` | uvicorn, 4 workers | Django's `a*` methods | a new one per request (Django's default), no limit |
| `asgi-core-pool` | uvicorn, 4 workers | Django's `a*` methods | Django's pool, at most 10 per worker (PostgreSQL only) |
| `asyncopation` | uvicorn, 4 workers | Asyncopation | its pool, at most 10 per worker |

| Scenario | Request |
|---|---|
| `single` | one row by primary key |
| `gather` | three independent queries: `asyncio.gather()` in the ASGI configs. Only Asyncopation runs them at the same time: Django's async ORM and `wsgi` run them one after the other |
| `nplus1` | 20 books and their authors in two queries (`prefetch_related()`, or `afetch()` on the first book) |
| `write` | an insert in a savepoint in a transaction, with a commit hook |

## Method

- k6 1.8.3 in Docker with 50 virtual users and no pause between requests, 10 s per row after a warm-up of 200 requests.
  `asgi-core` rows are followed by a pause of 32 s, until their ports are free again.
- Five runs, each with the configs in another order. A number is the **median of the five runs**, and the range is
  the lowest and highest run. No request failed.
- Machine: Apple M5 Pro (15 cores), 24 GiB RAM, macOS 27.3.1. The servers, k6 and the databases (PostgreSQL 17, MySQL 8.4,
  MariaDB 11.8 in Docker) shared it. The databases keep their data in memory and do not wait for the disk (`fsync` off), so `write` is
  faster than on a real server. Do not compare the databases with each other.
- Python 3.13, Django 6.1.3, psycopg 3.3.9, asyncmy 0.2.18, mysqlclient 2.3.2, uvicorn 0.54 (uvloop, httptools), gunicorn 27.0.
- **The machine was not quiet.** Other software was running, and the load average before a row was between 10 and 94 on 15 cores. That is why
  the ranges are wide: do not read anything into a difference that is smaller than they are.
- Not measured: a database across a network, more than one machine, third-party pools in front of Django.

## PostgreSQL

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 3261 | 2710-4100 | 14 | 26 | 22-38 | 37 | 40 | 273 |
| `single` | `asgi-core` | 982 | 542-1237 | 49 | 82 | 72-168 | 111 | 48 | 327 |
| `single` | `asgi-core-pool` | 2908 | 2560-3831 | 14 | 28 | 19-36 | 32 | 40 | 338 |
| `single` | `asyncopation` | 2996 | 2074-4740 | 16 | 24 | 16-52 | 30 | 40 | 334 |
| `gather` | `wsgi` | 2260 | 1940-2886 | 19 | 39 | 28-50 | 52 | 40 | 272 |
| `gather` | `asgi-core` | 740 | 454-1060 | 53 | 122 | 80-206 | 157 | 46 | 330 |
| `gather` | `asgi-core-pool` | 1890 | 1331-2470 | 27 | 43 | 38-70 | 48 | 40 | 336 |
| `gather` | `asyncopation` | 2150 | 1719-2923 | 23 | 30 | 20-55 | 36 | 40 | 332 |
| `nplus1` | `wsgi` | 2136 | 1715-2760 | 18 | 52 | 30-66 | 67 | 40 | 275 |
| `nplus1` | `asgi-core` | 851 | 601-1130 | 56 | 87 | 65-160 | 111 | 51 | 313 |
| `nplus1` | `asgi-core-pool` | 1883 | 1565-2452 | 25 | 45 | 43-52 | 56 | 40 | 339 |
| `nplus1` | `asyncopation` | 1730 | 1498-2338 | 27 | 46 | 32-79 | 58 | 38 | 299 |
| `write` | `wsgi` | 2125 | 1746-2766 | 19 | 44 | 27-59 | 62 | 40 | 273 |
| `write` | `asgi-core` | 897 | 801-1067 | 54 | 86 | 81-92 | 107 | 49 | 324 |
| `write` | `asgi-core-pool` | 2144 | 1501-2596 | 21 | 40 | 29-71 | 45 | 40 | 335 |
| `write` | `asyncopation` | 2311 | 1952-2942 | 20 | 31 | 26-38 | 36 | 40 | 333 |

## MySQL

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 3416 | 3060-4441 | 14 | 24 | 19-32 | 33 | 40 | 300 |
| `single` | `asgi-core` | 742 | 641-989 | 66 | 100 | 92-134 | 129 | 50 | 446 |
| `single` | `asyncopation` | 4190 | 3330-4555 | 10 | 25 | 19-30 | 36 | 39 | 335 |
| `gather` | `wsgi` | 2477 | 2013-3135 | 15 | 42 | 28-50 | 60 | 39 | 318 |
| `gather` | `asgi-core` | 691 | 602-893 | 57 | 87 | 80-147 | 191 | 43 | 449 |
| `gather` | `asyncopation` | 2346 | 2264-2583 | 11 | 88 | 41-109 | 101 | 40 | 331 |
| `nplus1` | `wsgi` | 2267 | 1622-2905 | 16 | 40 | 35-65 | 47 | 39 | 318 |
| `nplus1` | `asgi-core` | 739 | 658-848 | 63 | 109 | 82-118 | 134 | 51 | 439 |
| `nplus1` | `asyncopation` | 2022 | 1906-2170 | 20 | 55 | 42-67 | 81 | 39 | 333 |
| `write` | `wsgi` | 2669 | 2249-3313 | 15 | 34 | 29-49 | 47 | 40 | 319 |
| `write` | `asgi-core` | 814 | 639-901 | 60 | 83 | 77-107 | 98 | 44 | 425 |
| `write` | `asyncopation` | 2914 | 2593-3040 | 15 | 33 | 28-42 | 48 | 40 | 330 |

## MariaDB

| Scenario | Config | req/s | range | p50 ms | p95 ms | range | p99 ms | DB connections (peak) | Memory MB |
|---|---|---|---|---|---|---|---|---|---|
| `single` | `wsgi` | 3247 | 3083-4433 | 12 | 27 | 23-35 | 41 | 39 | 320 |
| `single` | `asgi-core` | 732 | 609-916 | 65 | 115 | 93-121 | 151 | 45 | 476 |
| `single` | `asyncopation` | 4024 | 2312-4852 | 10 | 27 | 18-49 | 37 | 39 | 338 |
| `gather` | `wsgi` | 2438 | 2317-3259 | 17 | 35 | 29-41 | 45 | 40 | 319 |
| `gather` | `asgi-core` | 629 | 412-758 | 76 | 130 | 108-201 | 157 | 44 | 378 |
| `gather` | `asyncopation` | 2403 | 1380-3006 | 13 | 58 | 46-120 | 72 | 37 | 330 |
| `nplus1` | `wsgi` | 2203 | 2062-2987 | 19 | 41 | 28-48 | 57 | 40 | 320 |
| `nplus1` | `asgi-core` | 599 | 454-819 | 81 | 138 | 92-201 | 173 | 44 | 421 |
| `nplus1` | `asyncopation` | 2027 | 1696-2567 | 17 | 57 | 34-201 | 107 | 37 | 336 |
| `write` | `wsgi` | 2690 | 2422-3605 | 14 | 38 | 29-43 | 58 | 39 | 318 |
| `write` | `asgi-core` | 592 | 360-849 | 81 | 134 | 90-245 | 163 | 44 | 402 |
| `write` | `asyncopation` | 2455 | 1350-3568 | 16 | 46 | 29-99 | 77 | 37 | 330 |

`DB connections` is the median over the runs of the highest number of connections, sampled every 250 ms. `Memory` is the
resident memory of all processes of the server.

## Cost of the drivers

`make bench-micro` compares the driver layer with direct calls of the client library, as CPU time per operation in
interleaved rounds (two runs per database):

| Driver | Against | CPU time |
|---|---|---|
| PostgreSQL | `pool.connection()` of psycopg's pool | 0.92-1.08 times |
| PostgreSQL | `pool.getconn()`, without the context manager | 0.95-1.14 times |
| MySQL, MariaDB | asyncmy and its pool | mostly 1.1-1.45 times |

Without a server (the statement answers at once), the MySQL driver takes about 3.5 µs per query and the direct call 0.3 µs.
Of the 3.2 µs between them, about 2 µs are two `asyncio.timeout()` blocks, one around taking a connection and one around
its reset when it goes back; the rest is the reset itself, formatting and encoding the statement, and the context manager.
On a busy machine the same measurement gave 5.5 µs. The PostgreSQL driver adds 0.6-0.8 µs in the same way.

With one client and no HTTP, `adelete()` of an author with 120 dependent rows takes 1.26-1.29 times the CPU of Django's.

## Run it yourself

```bash
make db-up
ASYNCOPATION_DB=postgresql make bench   # or mysql, mariadb; writes bench/results/load-<time>.json
uv run python -m bench.combine combined.json bench/results/load-A.json bench/results/load-B.json
```

The data behind the tables is in [`bench/baseline/`](../bench/baseline/README.md).
