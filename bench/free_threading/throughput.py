"""Requests per second of `app.py` on django-bolt, with processes or threads, with and without the GIL.

`/venv/3.14/bin/python -m bench.free_threading.throughput` in the container of the Dockerfile. Five rounds; every
second one runs the configurations backwards. Prints the median, the range, the p99 and the memory.
"""

from __future__ import annotations

import re
import statistics
import subprocess
import time
from collections import defaultdict
from pathlib import Path

ROUNDS, WARM_UP, SECONDS, CONNECTIONS, DEADLINE = 5, 1, 3, 64, 60
PATHS = ("/list/asyncopation", "/list/declared", "/list/django", "/compute/asyncopation")
CONFIGS = (
    ("3.14", "--processes", 1),
    ("3.14", "--processes", 4),
    ("3.14t", "--workers", 1),
    ("3.14t", "--workers", 4),
    ("3.14t", "--workers", 8),
    ("3.14t", "--processes", 4),
)
URL = "http://127.0.0.1:8000"


def wrk(path: str, seconds: int) -> str:
    """The report of wrk. It measures with the wall clock and counts the requests in flight as timeouts when Docker
    sets the clock back, so its limit is longer than the run: a timeout is always such a jump, and not an error."""
    command = ["wrk", "-t2", f"-c{CONNECTIONS}", f"-d{seconds}", f"--timeout={DEADLINE}s"]
    done = subprocess.run(
        [*command, "--latency", URL + path], capture_output=True, text=True, check=True
    )
    if re.search(r"Non-2xx|Socket errors: (?!connect 0, read 0, write 0)", done.stdout):
        raise RuntimeError(done.stdout)
    return done.stdout


def found(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.MULTILINE)
    if match is None:
        raise RuntimeError(f"{pattern} is not in: {text}")
    return match.group(1)


def milliseconds(text: str) -> float:
    number, unit = found(r"^([\d.]+)", text), found(r"([a-z]+)$", text)
    return float(number) * {"us": 0.001, "ms": 1, "s": 1000}[unit]


def memory(root: int) -> float:
    """The proportional set size of the server and its children in MiB (shared pages count once)."""
    children = defaultdict(list)
    for stat in Path("/proc").glob("[0-9]*/stat"):
        fields = stat.read_text().rsplit(")", 1)[1].split()
        children[int(fields[1])].append(int(stat.parent.name))
    total, pending = 0, [root]
    while pending:
        pid = pending.pop()
        pending += children[pid]
        rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
        total += int(found(r"^Pss:\s+(\d+)", rollup))
    return total / 1024


def measure(python: str, option: str, number: int) -> dict[str, tuple[float, float]]:
    command = [
        f"/venv/{python}/bin/python",
        "-m",
        "django",
        "runbolt",
        "--no-admin",
        "--host",
        "127.0.0.1",
    ]
    threads = [] if option == "--workers" else ["--workers", "1"]
    server = subprocess.Popen(
        [*command, option, str(number), *threads],
        stdout=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + DEADLINE
    try:
        while subprocess.run(["curl", "-sf", "-o", "/dev/null", URL + "/ready"]).returncode:
            if server.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"no server: {command}")
            time.sleep(0.2)
        wrk(PATHS[0], WARM_UP)  # opens the pools
        measured = {}
        for path in PATHS:
            wrk(path, WARM_UP)
            text = wrk(path, SECONDS)
            rate = float(found(r"Requests/sec:\s+([\d.]+)", text))
            p99 = milliseconds(found(r"^ +99% +(\S+)$", text))
            measured[path] = (rate, p99)
        measured["memory"] = (memory(server.pid), 0)
        return measured
    finally:
        server.terminate()
        server.wait(timeout=30)


def main() -> None:
    results = defaultdict(list)
    for turn in range(ROUNDS):
        for config in CONFIGS[:: -1 if turn % 2 else 1]:
            measured = measure(*config)
            print(turn + 1, *config, {k: round(v) for k, (v, _) in measured.items()}, flush=True)
            for key, value in measured.items():
                results[config, key].append(value)
    for config in CONFIGS:
        cells = []
        for path in PATHS:
            rates, p99 = zip(*results[config, path], strict=True)
            cells.append(
                f"{statistics.median(rates):,.0f} ({min(rates):,.0f}-{max(rates):,.0f}), p99 {statistics.median(p99):.0f} ms"
            )
        used = statistics.median(value for value, _ in results[config, "memory"])
        print(
            f"| {config[0]} | {config[1][2:]} {config[2]} | {' | '.join(cells)} | {used:.0f} MiB |"
        )


if __name__ == "__main__":
    main()
