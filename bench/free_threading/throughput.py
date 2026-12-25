"""Requests per second of `app.py` on django-bolt, with processes or threads, with and without the GIL.

`/venv/3.14/bin/python -m bench.free_threading.throughput` in the container of the Dockerfile. Five rounds; every
second one runs the configurations backwards. Prints the median, the factor over one thread without the GIL in the
same round (median and range), which other programs on the machine disturb less, and the memory.
"""

from __future__ import annotations

import os
import re
import signal
import statistics
import subprocess
import time
from collections import defaultdict
from pathlib import Path

ROUNDS, WARM_UP, SECONDS, CONNECTIONS, DEADLINE = 5, 1, 3, 64, 60
# Each group has a server of its own, because what a server did before changes its rates: with threads, declared
# queries stay slower after requests that build QuerySets. That is the last cell of the first group.
SERVERS = (
    (
        ("declared", "/list/declared"),
        ("aobjects", "/list/asyncopation"),
        ("declared after aobjects", "/list/declared"),
    ),
    (("django", "/list/django"),),
    (("compute", "/compute/asyncopation"),),
)
CELLS = ("aobjects", "declared", "declared after aobjects", "django", "compute")
CONFIGS = (
    ("3.14", "--processes", 1),
    ("3.14", "--processes", 4),
    ("3.14t", "--workers", 1),
    ("3.14t", "--workers", 4),
    ("3.14t", "--workers", 8),
    ("3.14t", "--processes", 4),
)
REFERENCE = ("3.14t", "--workers", 1)
URL = "http://127.0.0.1:8000"


def wrk(path: str, seconds: int) -> float:
    """Requests per second. wrk measures with the wall clock: when Docker corrects that, it reports a wrong rate and
    takes the requests in flight for timeouts. No request can reach the limit of 60 s here, so that is how to tell."""
    command = ["wrk", "-t2", f"-c{CONNECTIONS}", f"-d{seconds}", f"--timeout={DEADLINE}s"]
    for _ in range(3):
        done = subprocess.run([*command, URL + path], capture_output=True, text=True, check=True)
        if re.search(r"Non-2xx|Socket errors: (?!connect 0, read 0, write 0)", done.stdout):
            raise RuntimeError(done.stdout)
        rate = float(found(r"^Requests/sec: +([\d.]+)", done.stdout))
        if rate and "Socket errors" not in done.stdout:
            return rate
        print(f"again: {path}", flush=True)
    raise RuntimeError(done.stdout)


def found(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.MULTILINE)
    if match is None:
        raise RuntimeError(f"{pattern} is not in: {text}")
    return match.group(1)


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


def stop(server: subprocess.Popen[bytes]) -> None:
    server.terminate()
    try:
        server.wait(timeout=30)
    except subprocess.TimeoutExpired:  # bolt's own threads can take long to end on a busy machine
        print("killed a server that did not end", flush=True)
        os.killpg(server.pid, signal.SIGKILL)  # with its processes, which would keep the port
        server.wait()


def measure(python: str, option: str, number: int) -> dict[str, float]:
    command = [f"/venv/{python}/bin/python", "-m", "django", "runbolt", "--no-admin"]
    threads = [] if option == "--workers" else ["--workers", "1"]
    command += ["--host", "127.0.0.1", option, str(number), *threads]
    measured: dict[str, float] = {}
    for cells in SERVERS:
        server = subprocess.Popen(command, stdout=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + DEADLINE
            while subprocess.run(["curl", "-sf", "-o", "/dev/null", URL + "/ready"]).returncode:
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"no server: {command}")
                time.sleep(0.2)
            for name, path in cells:
                wrk(path, WARM_UP)  # the first one opens the pools
                measured[name] = wrk(path, SECONDS)
            if server.poll() is not None:
                raise RuntimeError(f"the server ended: {command}")
            measured.setdefault("memory", round(memory(server.pid)))
        finally:
            stop(server)
    return measured


def main() -> None:
    rounds: list[dict[tuple[str, str, int], dict[str, float]]] = []
    for turn in range(ROUNDS):
        rounds.append({})
        for config in CONFIGS[:: -1 if turn % 2 else 1]:
            rounds[-1][config] = measure(*config)
            print(turn + 1, *config, rounds[-1][config], flush=True)
    for config in CONFIGS:
        unit = {"--processes": "process", "--workers": "thread"}[config[1]]
        cells = [
            config[0],
            f"{config[2]} {unit}{'' if config[2] == 1 else 'es' if unit == 'process' else 's'}",
        ]
        for name in CELLS:
            rate = statistics.median(one[config][name] for one in rounds)
            factors = [one[config][name] / one[REFERENCE][name] for one in rounds]
            cells.append(
                f"{rate:,.0f}, {statistics.median(factors):.1f}x ({min(factors):.1f}-{max(factors):.1f})"
            )
        cells.append(f"{statistics.median(one[config]['memory'] for one in rounds):.0f} MiB")
        print(f"| {' | '.join(cells)} |")


if __name__ == "__main__":
    main()
