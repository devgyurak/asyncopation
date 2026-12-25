# Free-threaded Python: measured behaviour

Asynchronous I/O makes waiting cheap; a Python without the GIL lets threads compute at the same time. They solve different problems, so the
question was whether a process with several event loops, one per thread, gets both. Measured on 2026-12-26 with `make bench-free-threading` (Python 3.14, Django 6.1,
PostgreSQL). The numbers compare rows with each other on one machine and say nothing about how fast your application will be.

## Summary

- **It works.** Asyncopation runs on Python 3.14t with the GIL off, one pool per event loop. 960 runs of transactions, rollbacks and races
  from eight threads gave no wrong result and no error.
- **Views that compute in Python gain from threads.** A query and a loop of 40,000 multiplications were answered 2.3 times as often with four threads as with one (1.5-3.4 in the single rounds).
- **QuerySets that are built per request lose.** The list of 20 books was answered half as often with four threads as with one, and a third as often with eight. Django changes
  the class of an object whenever it copies a query, and CPython stops all threads for that ([below](#what-holds-the-threads-up)).
- **[Declared queries](guide/reading.md#queries-that-run-often-declare) do not have that problem.** The same list was answered 1.4 times as often with four threads as with one (0.4-1.9), and not more often with eight.
- **More processes gave more in every column**, with either Python, and need more memory: 344 MiB for four processes against 140 MiB for four threads on 3.14t.

**Recommendation:** run more processes. Threads are for views that compute a lot, or when memory is short, and then with declared queries. Measure again when Django or Python changes.

## Throughput

The API of `bench/free_threading/app.py` on django-bolt 0.14, whose worker threads have an event loop each; 64 connections. Requests per second (median of five rounds), and the factor over one thread
on 3.14t in the same round (median and range). Memory is the proportional set size of all processes of the server.

| Python | Server | 20 books, `aobjects` | 20 books, declared | 20 books, Django's async ORM | A count and a Python loop | Memory |
|---|---|---|---|---|---|---|
| 3.14 | 1 process | 3,214, 1.1x (0.9-2.6) | 6,524, 1.1x (0.9-2.3) | 2,735, 1.7x (1.1-2.0) | 1,123, 1.1x (0.9-2.0) | 100 MiB |
| 3.14 | 4 processes | 11,719, 3.6x (3.0-8.5) | 15,699, 2.4x (2.2-6.3) | 6,500, 3.7x (3.4-6.4) | 3,547, 4.2x (3.3-6.6) | 289 MiB |
| 3.14t | 1 thread | 2,717, 1.0x (1.0-1.0) | 6,283, 1.0x (1.0-1.0) | 1,779, 1.0x (1.0-1.0) | 991, 1.0x (1.0-1.0) | 135 MiB |
| 3.14t | 4 threads | 1,399, 0.5x (0.2-0.5) | 9,106, 1.4x (0.4-1.9) | 1,396, 0.8x (0.1-1.0) | 2,497, 2.3x (1.5-3.4) | 140 MiB |
| 3.14t | 8 threads | 777, 0.3x (0.2-0.5) | 6,838, 1.1x (1.0-2.1) | 1,277, 0.8x (0.5-0.9) | 2,264, 2.1x (1.8-3.3) | 148 MiB |
| 3.14t | 4 processes | 8,272, 3.3x (1.4-3.7) | 13,945, 2.6x (0.9-2.9) | 4,839, 2.8x (1.2-3.0) | 3,286, 3.2x (2.1-4.0) | 344 MiB |

- One round was slow for the rows on 3.14t while other programs were busy; the lowest factors are from it. A range on both sides of 1.0x shows no direction.
- Django's async ORM works in the threads of django-bolt here, not in the event loop, and with Django's own pool.

## What holds the threads up

`bench/free_threading/stages.py`, with the GIL off: operations per second, the median and range of five rounds of half a second each, and the factor of the medians over one thread. The last column is the
number of CPUs that four threads kept busy: near 4 they work, below 1 they mostly wait. The plain loop shows what the machine had to give.

| Stage | 1 thread | 2 threads | 4 threads | 8 threads | CPUs |
|---|---|---|---|---|---|
| plain Python loop | 31,017 (23,151-34,008) | 61,517 (41,883-67,272), 1.98x | 109,063 (61,310-122,364), 3.52x | 161,115 (122,903-217,150), 5.19x | 4.0 |
| execute and fetch (psycopg) | 12,225 (3,025-12,347) | 21,801 (7,794-23,187), 1.78x | 37,766 (8,595-39,127), 3.09x | 58,720 (19,666-62,473), 4.80x | 2.0 |
| change the class of 20 objects | 601,485 (453,197-683,209) | 1,504 (263-25,417), 0.00x | 519 (251-2,388), 0.00x | 846 (584-979), 0.00x | 0.1 |
| read `Model._meta` 50 times | 731,833 (469,605-743,693) | 100,264 (99,297-109,871), 0.14x | 103,777 (79,857-112,007), 0.14x | 73,112 (71,654-106,241), 0.10x | 4.0 |
| 20 model instances (Django) | 27,607 (17,197-28,668) | 18,782 (15,375-23,209), 0.68x | 15,250 (12,791-15,947), 0.55x | 7,334 (5,425-16,795), 0.27x | 3.5 |
| build a QuerySet (Django) | 79,487 (65,581-128,894) | 2,816 (2,066-39,780), 0.04x | 888 (716-24,066), 0.01x | 1,552 (1,365-7,293), 0.02x | 0.2 |
| build and compile to SQL (Django) | 9,303 (5,070-12,566) | 4,461 (3,397-5,906), 0.48x | 2,748 (1,563-2,930), 0.30x | 1,241 (1,196-1,419), 0.13x | 1.1 |
| the same, no class changed | 12,321 (5,916-12,598) | 13,769 (6,472-14,053), 1.12x | 11,513 (7,408-13,924), 0.93x | 6,522 (5,175-7,179), 0.53x | 3.6 |
| whole query, `alist()` | 2,663 (855-2,965) | 3,327 (1,238-3,341), 1.25x | 1,501 (985-1,645), 0.56x | 822 (718-890), 0.31x | 1.2 |
| the same, no class changed | 2,682 (791-2,975) | 4,554 (1,496-4,937), 1.70x | 6,389 (1,650-6,787), 2.38x | 3,672 (3,042-4,853), 1.37x | 3.3 |
| whole query, declared | 4,553 (2,344-4,635) | 7,685 (4,615-8,408), 1.69x | 13,452 (7,053-14,477), 2.95x | 12,950 (6,225-13,389), 2.84x | 2.8 |

- **Changing the class of an object stops every thread.** `object_set_class()` in CPython 3.14.3 calls `_PyEval_StopTheWorld()`. Django 6.1 does it in `Query.clone()` (`django/db/models/sql/query.py`)
  and in `Node.create()` (`django/utils/tree.py`), so at least twice whenever it copies a query. "No class changed" is Django with these two lines replaced, in the process of the
  benchmark only: with eight threads the whole query then ran 3,672 times per second instead of 822.
- **Declared queries** are built and compiled once, so they do neither.
- **Something else remains.** Without the two lines, building and compiling still gains nothing from threads, and creating instances and reading `Model._meta` get slower although the threads keep their CPUs
  busy. That fits the reference counts of objects that all threads share; we did not examine it.
- **The driver does not hold threads up.** Part of its gain is waiting for PostgreSQL at the same time, which it also has with the GIL.

With the GIL on, no stage without I/O was above 1.15x.

## Drivers

| Package | On 3.14t |
|---|---|
| psycopg 3.3.9 | no wheel of `psycopg[binary]`; `psycopg[c]` builds from source (needs a C compiler and `libpq-dev`) and keeps the GIL off |
| asyncmy 0.2.18 | has a wheel and keeps the GIL off when imported; no query was run |
| django-bolt 0.14.0 | has a wheel and keeps the GIL off |

A C extension that does not declare support switches the GIL back on for the process; `sys._is_gil_enabled()` tells.

## Method and limits

- `make db-up && make bench-free-threading` (about 15 minutes) builds a Debian container with Python 3.14.3 and 3.14.3t and the versions of `uv.lock`, creates the database
  `asyncopation_free_threading` on the `postgres` service, and runs `correctness.py`, `stages.py` and `throughput.py`. The models are those of `examples/api_frameworks`.
- Throughput: `wrk` for 3 s per cell after 1 s of warm-up. Every second round runs the rows backwards. `OPTIONS["pool"]` is 10 connections: Asyncopation has a pool of that size per event loop, and Django one
  per process.
- The table of the stages is from a second run of `stages.py` directly after the first: the script had added up the rates of threads that did not start at the same moment, which is corrected.
- Machine: Apple M5 Pro, macOS 27.3.1, Docker with 15 CPUs. `wrk`, the server and PostgreSQL share them with other programs; the load average was between 7 and 25.
- `correctness.py` checks rows, rollbacks, a row that every run changes, exceptions and races. It shows that these runs were right, not that no race exists. CI does not run on 3.14t, and it is not a supported version.
