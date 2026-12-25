# Free-threaded Python: measured behaviour

Asynchronous I/O makes waiting cheap; a Python without the GIL lets threads compute at the same time. They solve different problems, so the
question was whether a process with several event loops, one per thread, gets both. Measured on 2026-12-25 with `make bench-free-threading`
(PostgreSQL); the numbers compare rows with each other on one machine and say nothing about how fast your application will be.

## Summary

- **It works.** Asyncopation runs on Python 3.14t with the GIL off, one pool per event loop. 960 runs of transactions, rollbacks and races
  from eight threads gave no wrong result and no error.
- **It does not pay off for ordinary database requests yet.** Four threads answered fewer list requests than one (790 against 1,160 per second; 1,036 against
  1,589 in an earlier run), four processes more than five times as many.
  The driver scales; building the query, compiling the SQL and creating the model instances get slower with every thread.
- **It helps when a request computes a lot in Python itself.** With one query and a loop of 40,000 multiplications, four threads answered 2.3 times the requests of one process with the
  GIL. Four processes still answered more, with about twice the memory.
- **Recommendation:** run more processes, with either Python. This is a statement about Django 6.1 and Python 3.14; measure again when they change.

## Throughput

The API of `bench/free_threading/app.py` on django-bolt 0.14, whose worker threads have an event loop each; 64 connections. Requests per second: the median of three rounds with their
range, and the p99. Memory is the proportional set size of all processes of the server after the run.

| Python | Server | 20 books with `aobjects` | 20 books with Django's async ORM | One query and a Python loop | Memory |
|---|---|---|---|---|---|
| 3.14 | 1 process | 1,282 (1,126-1,423), p99 67 ms | 1,002 (927-1,062), p99 94 ms | 658 (658-666), p99 141 ms | 99 MiB |
| 3.14 | 4 processes | 6,582 (1,358-6,679), p99 19 ms | 4,186 (3,766-4,756), p99 32 ms | 2,375 (2,044-2,812), p99 86 ms | 289 MiB |
| 3.14t | 1 thread | 1,160 (1,016-1,521), p99 83 ms | 1,077 (988-1,243), p99 81 ms | 512 (260-522), p99 221 ms | 136 MiB |
| 3.14t | 4 threads | 790 (786-1,082), p99 128 ms | 1,064 (765-1,161), p99 108 ms | 1,514 (623-1,620), p99 73 ms | 155 MiB |
| 3.14t | 8 threads | 699 (655-787), p99 216 ms | 1,021 (981-1,041), p99 122 ms | 1,714 (915-1,724), p99 82 ms | 154 MiB |
| 3.14t | 4 processes | 7,022 (5,223-8,196), p99 25 ms | 4,372 (3,265-4,601), p99 30 ms | 2,972 (2,130-3,017), p99 47 ms | 346 MiB |

The ranges are wide, and single rounds were far off (1,358 for four processes): other programs used the machine. Differences below about a third mean nothing here.

## Where the threads hold each other up

`bench/free_threading/stages.py`, operations per second with the GIL off, the median of three rounds. In brackets the factor over one thread: 8 would be perfect with eight threads.

| Stage | 1 thread | 2 threads | 4 threads | 8 threads |
|---|---|---|---|---|
| plain Python loop | 24,395 | 24,924 (1.02x) | 43,670 (1.79x) | 76,262 (3.13x) |
| execute and fetch (psycopg) | 5,389 | 10,995 (2.04x) | 22,691 (4.21x) | 46,853 (8.69x) |
| read `Model._meta` 50 times | 474,152 | 169,571 (0.36x) | 91,405 (0.19x) | 96,882 (0.20x) |
| build a QuerySet (Django) | 47,899 | 34,582 (0.72x) | 22,546 (0.47x) | 4,932 (0.10x) |
| build and compile to SQL (Django) | 10,632 | 3,364 (0.32x) | 1,773 (0.17x) | 1,169 (0.11x) |
| 20 model instances (Django) | 21,862 | 14,612 (0.67x) | 7,894 (0.36x) | 4,773 (0.22x) |
| whole query (`alist()`) | 1,481 | 1,468 (0.99x) | 1,178 (0.80x) | 781 (0.53x) |

With the GIL on, every stage without I/O stayed between 0.86x and 1.10x.

Merely reading `Model._meta` from several threads is slower than from one, although nobody changes it. The likely reason is Python's reference counting: every use of an object that
another thread created updates a counter that all threads share, and the CPU cores pass that memory back and forth. Django keeps one `_meta`, one set of fields and one manager per model for the
process, and uses them in every query. We did not profile it further. Asyncopation compiles with Django's compiler and builds Django's instances, so it inherits this.

## Drivers

| Package | On 3.14t |
|---|---|
| psycopg 3.3.11 | no wheel of `psycopg[binary]`; `psycopg[c]` builds from source (needs a C compiler and `libpq-dev`) and keeps the GIL off |
| asyncmy 0.2 | builds and keeps the GIL off when imported; no query was run |
| django-bolt 0.14 | has a wheel and keeps the GIL off |

A C extension that does not declare support switches the GIL back on for the process; `sys._is_gil_enabled()` tells.

## Method and limits

- `make db-up && make bench-free-threading` (about nine minutes) builds a Debian container with both Pythons (3.14.3, the versions are in `bench/free_threading/Dockerfile`), creates the database
  `asyncopation_free_threading` on the `postgres` service, and runs `correctness.py`, `stages.py` and `throughput.py`. The code is the library of `examples/api_frameworks`.
- The rounds of the throughput run alternate their order, so that a slow phase of the machine does not always meet the same row.
- Machine: Apple M5 Pro, macOS 27.3.1, Docker with 15 CPUs. The load generator (`wrk`), the server and PostgreSQL share them, and security software was busy during the runs.
- `correctness.py` shows that these runs were right, not that no race exists. CI does not run on 3.14t, and it is not a supported version.
