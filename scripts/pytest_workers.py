#!/usr/bin/env python3
"""How many pytest-xdist workers a CI job starts (#577).

    python scripts/pytest_workers.py                  # in a CI step
    python scripts/pytest_workers.py --root <dir> --nproc 12

Prints `nproc=.. mem_limit=.. workers=..` and, when `GITHUB_ENV` is set (in a
workflow step), appends `PYTEST_WORKERS=<workers>` to it, so the job's later
steps run `pytest -n "$PYTEST_WORKERS"`.

WHY. `-n auto` starts one worker per core and looks at nothing else. The lab
runner's job containers are memory-limited, and with a worker per core,
workers were lost in jobs 9572 and 9600 (to the cgroup's OOM killer, by
release's read) and in runs 1600 and 1606, on tests that pass alone. This
script read their limit as 4 GiB (`/sys/fs/cgroup/memory.max`, run 1612),
not the 8 GiB the spec assumed, so the lab runner gets 5 workers.

THE RULE:

    workers = max(2, min(nproc, floor(memory_limit / 0.75 GiB)))

**0.75 GiB a worker (`WORKER_BUDGET`) is product's ruling on #577, from
evidence, not a measured peak.** Under `-n auto` the suite ran 12 workers
inside those 4 GiB and lost one only now and then (runs 1483 to 1606): about
330 MB a worker, the kills coming from the largest worker's peaks. The first
budget, 1.5 GiB, was a guess that gave 2 workers and a 350 s suite (run
1612). A worker killed at 5 raises the budget to 1.0 GiB (4 workers), with
the run named. At the floor of 2 workers, memory is not checked at all.

**The memory limit** is the smallest of:

- the cgroup limit on this process: v2 `memory.max` and v1
  `memory.limit_in_bytes`, at the process's own cgroup (from
  `/proc/self/cgroup`) and every ancestor up to the mount (inside a
  container, `/sys/fs/cgroup/memory.max` itself). `max` means no limit.
- the host's `MemTotal` (`/proc/meminfo`), or, where there is no `/proc`
  (macOS), the physical memory `os.sysconf` reports.

The smallest, rather than "the cgroup limit when one is set": cgroup v1
writes "no limit" as a number near 2**63, and a limit above the host's
memory limits nothing. On Windows neither source exists, so `mem_limit` is
`unknown` and the count is `max(2, nproc)`.

**nproc** is the number of cores this process may run on
(`os.sched_getaffinity`, what `nproc` and xdist's `-n auto` count on Linux),
else `os.cpu_count()`. A cgroup CPU quota is not counted, and `-n auto` did
not count one either.

`--root` reads `/proc` and `/sys/fs/cgroup` under another directory, so the
rule can be called with any inputs: a tree given there is read alone, with
no fallback to this machine's memory.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

GIB = 2**30

#: Memory each worker is budgeted (see the module docstring for what it assumes).
WORKER_BUDGET = 3 * GIB // 4

#: The fewest workers, whatever the memory.
MINIMUM = 2


def workers(nproc: int, memory_limit: int | None) -> int:
    """The worker count for `nproc` cores and `memory_limit` bytes (None: unknown)."""
    if memory_limit is None:
        return max(MINIMUM, nproc)
    return max(MINIMUM, min(nproc, memory_limit // WORKER_BUDGET))


def _ancestors(path: str) -> list[str]:
    """`/a/b` as `["a/b", "a", ""]`: a cgroup and each one above it."""
    parts = [part for part in path.split("/") if part]
    return ["/".join(parts[:cut]) for cut in range(len(parts), -1, -1)]


def cgroup_limit(root: Path) -> tuple[int, str] | None:
    """The smallest cgroup memory limit on this process, and the file it
    came from; None when no level sets one."""
    paths = {"v2": "/", "v1": "/"}
    try:
        lines = (root / "proc" / "self" / "cgroup").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if line.count(":") < 2:
            continue
        _, controllers, path = line.split(":", 2)
        if controllers == "":
            paths["v2"] = path
        elif "memory" in controllers.split(","):
            paths["v1"] = path
    found: list[tuple[int, Path]] = []
    for version, mount, name in (
        ("v2", root / "sys" / "fs" / "cgroup", "memory.max"),
        ("v1", root / "sys" / "fs" / "cgroup" / "memory", "memory.limit_in_bytes"),
    ):
        for cgroup in _ancestors(paths[version]):
            file = mount / cgroup / name
            try:
                value = file.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if value.isdigit():
                found.append((int(value), file))
    if not found:
        return None
    value, file = min(found, key=lambda item: item[0])
    return value, "/" + file.relative_to(root).as_posix()


def host_memory(root: Path) -> tuple[int, str] | None:
    """The host's memory in bytes and where it was read; None when unknown."""
    try:
        for line in (root / "proc" / "meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024, "MemTotal"
    except OSError:
        pass
    if root == Path("/") and hasattr(os, "sysconf"):
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"), "sysconf"
        except (ValueError, OSError):
            pass
    return None


def memory_limit(root: Path) -> tuple[int, str] | None:
    """The smallest of the cgroup limit and the host's memory."""
    sources = [source for source in (cgroup_limit(root), host_memory(root)) if source]
    return min(sources, key=lambda item: item[0]) if sources else None


def cpu_count() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("/"),
        help="read /proc and /sys/fs/cgroup under this directory",
    )
    parser.add_argument("--nproc", type=int, help="the core count to use instead of this machine's")
    args = parser.parse_args(argv)
    nproc = args.nproc if args.nproc is not None else cpu_count()
    limit = memory_limit(args.root)
    count = workers(nproc, None if limit is None else limit[0])
    if limit is None:
        print(f"nproc={nproc} mem_limit=unknown workers={count}")
    else:
        size, source = limit
        print(f"nproc={nproc} mem_limit={size / GIB:.2f}GiB workers={count} (memory from {source})")
    env_file = os.environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as handle:
            handle.write(f"PYTEST_WORKERS={count}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
