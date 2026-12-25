"""One result out of several runs of ``bench.run``: the median of every number (the highest error rate), and the
range of the runs.

Usage:
    uv run python -m bench.combine bench/baseline/postgresql.json bench/results/load-A.json bench/results/load-B.json ...

A single run on a machine that does something else too says little. Give ``--configs`` in another order in each
run, so that no config always has the same neighbour in time.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

from bench.run import render

SAME = ("backend", "machine", "duration", "vus", "workers", "connections_per_worker")
RANGES = ("rps", "p95_ms", "load_before")


def combine(runs: list[dict[str, Any]], machine: str | None = None) -> dict[str, Any]:
    """The rows in the order of the first run. A row that is not ``ok`` in every run is no result: the first
    one that is not is kept."""
    metas = [run["meta"] for run in runs]
    if any("timestamp" not in meta for meta in metas):
        raise ValueError("a combined result cannot be combined again")
    if any(meta.get(key) != metas[0].get(key) for meta in metas for key in SAME):
        raise ValueError(f"the runs differ in one of {', '.join(SAME)}")
    tables = [{(r["config"], r["scenario"]): r for r in run["results"]} for run in runs]
    if any(len(table) != len(run["results"]) for table, run in zip(tables, runs, strict=True)):
        raise ValueError("a run has two rows of one config and scenario")
    if any(table.keys() != tables[0].keys() for table in tables):
        raise ValueError("the runs have different rows")
    rows = [_row([table[key] for table in tables]) for key in tables[0]]
    meta = {key: metas[0].get(key) for key in SAME}
    meta |= {"runs": len(runs), "timestamps": [m["timestamp"] for m in metas]}
    meta["commits"] = sorted({m["commit"] for m in metas if m.get("commit")})
    if machine:
        meta["machine"] = machine
    return {"kind": "load", "meta": meta, "results": rows}


def _row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    for row in rows:
        if row["status"] != "ok":
            return row
    for key in RANGES:
        if any(key not in row for row in rows):
            raise ValueError(f"a run without {key}: it is from an older bench.run")
    combined: dict[str, Any] = {key: rows[0][key] for key in ("config", "scenario", "status")}
    for key, value in rows[0].items():
        if isinstance(value, (int, float)):
            combined[key] = statistics.median(row[key] for row in rows)
    combined["error_rate"] = max(row["error_rate"] for row in rows)
    for key in RANGES:
        combined[f"{key}_range"] = [min(r[key] for r in rows), max(r[key] for r in rows)]
    return combined


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("out", type=Path)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument(
        "--machine", help="CPU, RAM, OS, docker resources and what else was running"
    )
    args = parser.parse_args()
    combined = combine([json.loads(path.read_text()) for path in args.runs], args.machine)
    args.out.write_text(json.dumps(combined, indent=2) + "\n")
    print(render(combined["results"]))


if __name__ == "__main__":
    main()
