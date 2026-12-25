# Free-threaded Python: measured behaviour

Asynchronous I/O makes waiting cheap; a Python without the GIL lets threads compute at the same time. They solve different problems, so the
question was whether a process with several event loops, one per thread, gets both. Measured on 2026-12-25 and 26 with Python 3.14, Django 6.1 and
PostgreSQL. The numbers compare rows with each other on one busy machine and say nothing about how fast your application will be.

## Summary

- **It works.** Asyncopation runs on Python 3.14t with the GIL off, one pool per event loop. 960 runs of transactions, rollbacks and races
  from eight threads gave no wrong result and no error.
- **[Declared queries](guide/reading.md#queries-that-run-often-declare) gain from threads.** With eight threads a list of 20 books was answered 3.9 times as often as with one, about as
  often as with four processes, and the server used half their memory.
- **QuerySets that are built per request lose.** The same list, built in the view, was answered half as often with eight threads as with one, and less often with Django's own async ORM too. Django changes
  the class of an object whenever it copies a query, and CPython stops all threads for that ([below](#what-holds-the-threads-up)).
- **Recommendation:** run more processes, with either Python, unless nearly all queries of the process are declared. Measure again when Django or Python changes.

## Throughput

The API of `bench/free_threading/app.py` on django-bolt 0.14, whose worker threads have an event loop each; 64 connections. Requests per second, and the factor over one thread on
3.14t in the same round: the median and the range of seven rounds. Memory is the proportional set size of all processes of the server.

| Python | Server | 20 books, `aobjects` | 20 books, declared | 20 books, Django's async ORM | A count and a Python loop | Memory |
|---|---|---|---|---|---|---|
| 3.14 | 1 process | 669, 1.3x (0.2-2.1) | 1,254, 1.4x (0.3-1.9) | 475, 0.9x (0.5-1.4) | 396, 1.0x (0.3-3.8) | 100 MiB |
| 3.14 | 4 processes | 1,941, 2.9x (2.7-4.1) | 4,848, 3.2x (2.1-6.3) | 1,710, 2.9x (1.5-5.4) | 1,304, 3.4x (3.0-14.6) | 293 MiB |
| 3.14t | 1 thread | 617, 1.0x (1.0-1.0) | 1,243, 1.0x (1.0-1.0) | 550, 1.0x (1.0-1.0) | 369, 1.0x (1.0-1.0) | 139 MiB |
| 3.14t | 4 threads | 363, 0.6x (0.2-0.9) | 3,039, 3.0x (1.4-4.4) | 295, 0.6x (0.4-1.0) | 428, 1.3x (0.6-2.6) | 151 MiB |
| 3.14t | 8 threads | 280, 0.5x (0.2-0.8) | 3,745, 3.9x (2.0-5.2) | 320, 0.7x (0.3-0.8) | 290, 0.8x (0.5-2.9) | 183 MiB |
| 3.14t | 4 processes | 2,753, 4.0x (2.8-6.6) | 4,576, 4.2x (2.4-7.3) | 1,919, 3.5x (2.3-6.0) | 1,368, 4.1x (2.8-16.2) | 378 MiB |

- Other programs used the machine, so the rates changed a lot from round to round. Only the factors whose range stays on one side of 1.0x show a direction.
- The last column shows none for threads. Its query is built per request, and the loop (40,000 multiplications) needs free CPUs, which the machine often did not have.
- Django's async ORM works in the threads of django-bolt here, not in the event loop.

## What holds the threads up

`bench/free_threading/stages.py`, with the GIL off: operations per second with one thread, and the factor over it with more, the median and range of three rounds of a second each. The last column is the
number of CPUs that four threads kept busy: near 4 they work, below 1 they mostly wait. The plain loop shows what the machine had to give.

| Stage | 1 thread | 2 threads | 4 threads | 8 threads | CPUs |
|---|---|---|---|---|---|
| plain Python loop | 22,877 (22,372-23,306) | 2.00x (1.30-2.04) | 3.63x (2.95-3.85) | 5.07x (4.46-5.22) | 4.0 |
| execute and fetch (psycopg) | 2,471 (2,067-3,295) | 2.46x (2.29-3.16) | 4.03x (3.61-5.76) | 14.51x (9.71-16.02) | 1.6 |
| change the class of 20 objects | 432,988 (342,240-446,282) | 0.08x (0.08-0.16) | 0.03x (0.02-0.04) | 0.01x (0.01-0.02) | 0.2 |
| read `Model._meta` 50 times | 427,059 (394,499-429,971) | 0.40x (0.38-0.43) | 0.30x (0.28-0.35) | 0.25x (0.21-0.30) | 4.0 |
| 20 model instances (Django) | 23,456 (17,912-23,680) | 0.86x (0.76-1.20) | 0.87x (0.76-0.89) | 0.86x (0.85-1.11) | 4.0 |
| build a QuerySet (Django) | 72,915 (70,956-75,200) | 0.09x (0.08-0.09) | 0.02x (0.02-0.03) | 0.02x (0.02-0.02) | 0.4 |
| build and compile to SQL (Django) | 4,549 (4,033-5,061) | 0.57x (0.55-0.62) | 0.39x (0.38-0.39) | 0.21x (0.20-0.28) | 1.5 |
| the same, no class changed | 6,378 (6,018-6,901) | 1.24x (1.16-1.26) | 1.03x (0.89-1.07) | 0.71x (0.65-0.74) | 3.3 |
| whole query, `alist()` | 1,222 (868-1,271) | 0.92x (0.82-1.28) | 0.69x (0.61-1.05) | 0.51x (0.37-0.80) | 1.6 |
| the same, no class changed | 586 (550-702) | 2.03x (1.73-2.18) | 3.16x (2.93-3.19) | 3.88x (3.50-4.13) | 2.6 |
| whole query, declared | 838 (756-1,035) | 2.04x (1.85-2.27) | 3.99x (2.28-5.17) | 5.28x (5.09-7.31) | 2.1 |

- **Changing the class of an object stops every thread.** `object_set_class()` in CPython 3.14.3 calls `_PyEval_StopTheWorld()`. Django 6.1 does it in `Query.clone()` (`django/db/models/sql/query.py`)
  and in `Node.create()` (`django/utils/tree.py`), so several times per QuerySet method. "No class changed" is Django with these two lines replaced, in the process of the
  benchmark only: the whole query then gains from threads instead of losing.
- **Declared queries** are built and compiled once, so they do neither.
- **Something else remains**: without the two lines, building and compiling still does not gain from threads, and reading `Model._meta` gets slower although the threads keep their CPUs busy. That fits the
  reference counts of objects that all threads share; we did not examine it.
- **The driver does not hold threads up.** It waits for PostgreSQL most of the time, so its factor can be above the number of threads and is not a speed-up of the driver.

With the GIL on, no stage without I/O had a median above 1.14x.

## Drivers

| Package | On 3.14t |
|---|---|
| psycopg 3.3.9 | no wheel of `psycopg[binary]`; `psycopg[c]` builds from source (needs a C compiler and `libpq-dev`) and keeps the GIL off |
| asyncmy 0.2.18 | has a wheel and keeps the GIL off when imported; no query was run |
| django-bolt 0.14.0 | has a wheel and keeps the GIL off |

A C extension that does not declare support switches the GIL back on for the process; `sys._is_gil_enabled()` tells.

## Method and limits

- `make db-up && make bench-free-threading` (about 20 minutes) builds a Debian container with Python 3.14.3 and 3.14.3t and the versions of `uv.lock`, creates the database
  `asyncopation_free_threading` on the `postgres` service, and runs `correctness.py`, `stages.py` and `throughput.py`. The models are those of `examples/api_frameworks`.
- Throughput: `wrk` for 3 s per cell after 1 s of warm-up. Every second round runs the rows backwards. A pool has 10 connections, so a server has 10 per event loop.
- The seven rounds come from three runs of `throughput.py` between 23:58 and 01:11: all rounds that measured every row. No run was complete: mistakes in how the script read the report of `wrk` ended
  two, and a lack of memory the third. The requests and their timing were the same in all of them. The stages and the correctness were measured before, from 23:28.
- Machine: Apple M5 Pro, macOS 27.3.1, Docker with 15 CPUs. `wrk`, the server and PostgreSQL share them with other programs; the load average was between 16 and 67.
- `correctness.py` checks rows, rollbacks, a row that every run changes, exceptions and races. It shows that these runs were right, not that no race exists. CI does not run on 3.14t, and it is not a supported version.
