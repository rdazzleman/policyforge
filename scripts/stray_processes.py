#!/usr/bin/env python3
"""The python processes a test run left behind on this machine (#684).

    python scripts/stray_processes.py                  # older than 60 minutes
    python scripts/stray_processes.py --minutes 30 --one-line
    python scripts/stray_processes.py --snapshot FILE  # record what runs now
    python scripts/stray_processes.py --since FILE     # what a run left since

WHY. On 2026-10-28 product counted 56 python processes on the machine every
session shares: one hung xdist worker from the day before and 45 leaked test
stand-ins, their parents gone, some alive for ten hours. Nothing on the team's
path counted processes after a run.

WHAT IS LISTED, with no snapshot: a python process older than `--minutes` whose
command line names a pytest temp directory, a test fake or an xdist worker
(`NAMED`), or whose parent is gone, or whose python parent's is: an orphan's
children are listed with it. A live gate's workers past the age are listed too:
this reports, and a person reads it.

WITH `--since`, for a run started by hand, the age is dropped, since
the run has only just ended. A process is listed when it is not in the snapshot
and its family has lost its root: it or the python above it has a parent that is
gone. That is what a command that has exited leaves. Another session's run in
the same window still has its parent, so it isn't blamed on this one. **The limit
of that:** another session's process started detached during the run looks the
same as this run's leftover, and nothing here can tell them apart.

`KEPT` names the machine's services. Started detached, they have no parent
either (the CI sampler, measured 2026-10-30), so a parent-gone rule alone would
list them at every check-in. A kept command line is exempt from the parent-gone
rule only: a stand-in named in `NAMED` is listed wherever it runs from.

One line each: pid, age, the venv it runs from (its owner), and the first 100
characters of the command. A venv's `python.exe` is a launcher that starts the
real interpreter under the same command line, so a pair counts as one process
and is shown by the launcher.

Exit 0 when nothing is listed, 1 when anything is, and 2 when the list can't be
read. It never says "none" unmeasured: a read that doesn't contain this process
itself is refused as blind, the failure `wmic` had here on 2026-09-29. **It reads
Windows processes only**, the one machine this queue runs on; elsewhere it exits
2 rather than report nothing.

It never kills anything: a command-line pattern names a class, not an owner.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath

#: What a test run's own processes have in their command lines. The last is
#: execnet's `popen_bootstrapline`, an xdist worker's whole command.
NAMED = ("pytest-of-", "stand_in.py", "fake_engine.py", "exec(eval(sys.stdin")

#: The machine's long-running services, which are detached on purpose.
KEPT = (
    re.compile(r"homelab[\\/]ci-queue[\\/]sample_queue\.py", re.IGNORECASE),
    # The server's entry point, not a run from a folder of the console's name.
    re.compile(r"zardoz[-_]console(?:\.exe|\.cli)?\"?\s+serve\b", re.IGNORECASE),
    # The queue's daemon, which its first client starts detached.
    re.compile(r"\bpfq\"?\s+daemon\b", re.IGNORECASE),
)

COMMAND_WIDTH = 100

#: Every process, because telling whether a parent is alive needs them all.
#: The UTF-8 line is so a non-ASCII path isn't read through the console's codepage.
POWERSHELL = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "@(Get-CimInstance Win32_Process | ForEach-Object {[pscustomobject]@{"
    "pid=$_.ProcessId;ppid=$_.ParentProcessId;name=$_.Name;"
    "exe=$_.ExecutablePath;command=$_.CommandLine;"
    "created=$_.CreationDate.ToUniversalTime().ToString('o')}})"
    " | ConvertTo-Json -Compress -Depth 2"
)


class Unreadable(Exception):
    """The process list couldn't be read, which isn't an empty list."""


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    name: str
    exe: str
    command: str
    created: datetime

    @property
    def is_python(self) -> bool:
        return self.name.lower().startswith("python")

    @property
    def identity(self) -> str:
        """A pid is reused, so a snapshot holds the pid and its start."""
        return f"{self.pid} {self.created.isoformat()}"


def parse(printed: str) -> list[Process]:
    """The processes in what `POWERSHELL` printed."""
    try:
        rows = json.loads(printed)
    except ValueError as err:
        raise Unreadable(f"the process list isn't JSON: {err}") from err
    # ConvertTo-Json gives a lone object for a one-item pipeline.
    rows = [rows] if isinstance(rows, dict) else rows
    if not isinstance(rows, list):
        raise Unreadable("the process list isn't a list")
    found = []
    try:
        for row in rows:
            # The system's own processes have no start time or command to read.
            if not row.get("created"):
                continue
            found.append(
                Process(
                    pid=int(row["pid"]),
                    ppid=int(row["ppid"]),
                    name=row.get("name") or "",
                    exe=row.get("exe") or "",
                    command=row.get("command") or "",
                    created=datetime.fromisoformat(row["created"][:26] + "+00:00"),
                )
            )
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise Unreadable(f"the process list has a row it can't read: {err!r}") from err
    return found


def read_processes() -> list[Process]:
    """Every process on this machine, or `Unreadable`."""
    if sys.platform != "win32":
        raise Unreadable(f"this reads Windows processes only, not {sys.platform}")
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", POWERSHELL],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise Unreadable(f"powershell didn't run: {err}") from err
    if done.returncode != 0:
        raise Unreadable(f"powershell exited {done.returncode}")
    found = parse(done.stdout.decode("utf-8", "replace"))
    if os.getpid() not in {process.pid for process in found}:
        raise Unreadable("the list doesn't hold this process, so it is blind")
    return found


def _parent(process: Process, by_pid: dict[int, Process]) -> Process | None:
    """Its parent, unless that pid now belongs to a process started later."""
    parent = by_pid.get(process.ppid)
    if parent is None or parent.pid == process.pid or parent.created > process.created:
        return None
    return parent


def _root(process: Process, by_pid: dict[int, Process]) -> Process:
    """The topmost python above it, through parents that are alive."""
    seen = {process.pid}
    while True:
        parent = _parent(process, by_pid)
        if parent is None or not parent.is_python or parent.pid in seen:
            return process
        seen.add(parent.pid)
        process = parent


def _orphaned(process: Process, by_pid: dict[int, Process]) -> bool:
    """Whether it, or the python above it, has lost its parent, for a process
    that isn't one of the machine's services."""
    root = _root(process, by_pid)
    if any(pattern.search(root.command) for pattern in KEPT):
        return False
    return _parent(root, by_pid) is None


def _named(process: Process) -> bool:
    return any(name in process.command for name in NAMED)


def _one_per_launcher(chosen: list[Process], by_pid: dict[int, Process]) -> list[Process]:
    """Drops an interpreter whose venv launcher is listed with the same command."""
    pids = {process.pid for process in chosen}

    def started_by_listed_launcher(process: Process) -> bool:
        parent = _parent(process, by_pid)
        return parent is not None and parent.pid in pids and parent.command == process.command

    return [process for process in chosen if not started_by_listed_launcher(process)]


def age_minutes(process: Process, now: datetime) -> float:
    return (now - process.created).total_seconds() / 60


def strays(processes: list[Process], now: datetime, minutes: int) -> list[Process]:
    """The python processes older than `minutes` that a test run left."""
    by_pid = {process.pid: process for process in processes}
    chosen = [
        process
        for process in processes
        if process.is_python
        and age_minutes(process, now) > minutes
        and (_named(process) or _orphaned(process, by_pid))
    ]
    return _one_per_launcher(chosen, by_pid)


def left_since(processes: list[Process], snapshot: set[str]) -> list[Process]:
    """The python processes not in `snapshot` whose family has lost its root."""
    by_pid = {process.pid: process for process in processes}
    chosen = [
        process
        for process in processes
        if process.is_python and process.identity not in snapshot and _orphaned(process, by_pid)
    ]
    return _one_per_launcher(chosen, by_pid)


def owner(process: Process) -> str:
    """The venv it runs from: its command's own interpreter, whose `Scripts`
    or `bin` directory sits in the venv. Otherwise the interpreter's directory."""
    command = process.command.strip()
    quoted = re.match(r'"([^"]+)"', command)
    first = quoted.group(1) if quoted else (command.split() or [""])[0]
    path = PureWindowsPath(first)
    if path.parent.name.lower() in ("scripts", "bin") and path.name.lower().startswith("python"):
        return str(path.parent.parent)
    return str(PureWindowsPath(process.exe or first).parent)


def line(process: Process, now: datetime) -> str:
    command = " ".join(process.command.split())[:COMMAND_WIDTH]
    age = round(age_minutes(process, now))
    return f"pid {process.pid} age {age} min {owner(process)}: {command}"


def _say(text: str) -> None:
    """`print`, in what stdout can carry. A Windows pipe is cp1252, and a command
    line can hold a character it lacks; print would raise and lose every line."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding))


def report(listed: list[Process], now: datetime, one_line: bool) -> int:
    """Prints the listed processes, and the exit code they make."""
    lines = [line(process, now) for process in sorted(listed, key=lambda p: p.created)]
    if lines:
        _say("; ".join(lines) if one_line else "\n".join(lines))
    return 1 if lines else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--minutes", type=int, default=60, help="older than this (default 60)")
    parser.add_argument("--one-line", action="store_true", help="join the report into one line")
    parser.add_argument("--snapshot", type=Path, help="write what runs now to this file, and stop")
    parser.add_argument("--since", type=Path, help="list what isn't in this snapshot")
    args = parser.parse_args(argv)
    try:
        processes = read_processes()
    except Unreadable as err:
        print(f"stray_processes: {err}", file=sys.stderr)
        return 2
    if args.snapshot is not None:
        held = "".join(f"{p.identity}\n" for p in processes if p.is_python)
        args.snapshot.write_text(held, encoding="utf-8")
        return 0
    now = datetime.now(UTC)
    if args.since is not None:
        try:
            snapshot = set(args.since.read_text(encoding="utf-8").splitlines())
        except OSError as err:
            print(f"stray_processes: {err}", file=sys.stderr)
            return 2
        return report(left_since(processes, snapshot), now, args.one_line)
    return report(strays(processes, now, args.minutes), now, args.one_line)


if __name__ == "__main__":
    sys.exit(main())
