# Benchmark baselines

`<backend>.json` (e.g. `postgresql.json`) holds the reference result for `bench.compare`.
Baselines are machine-specific: record the machine in `meta.machine` and only replace a
baseline from the same machine class, after a reviewed perf change, following the `perf-bench` skill. The maintainer
decides about an update (`docs/workflow.md`).

The committed files are the median of five runs (`bench.combine`), and [`docs/benchmarks.md`](../../docs/benchmarks.md) and the
README with its translations quote them: update them together. They are from a machine that was not quiet: `rps_range`, `p95_ms_range` and
`load_before_range` show how much the runs differ, and a single run can miss the 10 % threshold of `bench.compare` without a
change in the code. They name no commit: the code was e5f7bee with the changes to `bench.run` of PR #116. `mysql.json` and `mariadb.json` are from before #115 (the order of waiting requests in the pool), so a
comparison with them shows that change too. For a verdict on a change, compare a combined result of several runs.

The in-process micro benchmark (`make bench-micro`) writes `bench/results/micro-<ts>.json` and
stores no baseline: its driver cases (`driver.*` on PostgreSQL, `mysqldriver.*` on MySQL and
MariaDB, chosen by `ASYNCOPATION_DB`) are compared as per-round paired ratios inside one run.
