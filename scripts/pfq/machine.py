"""What the machine is doing, measured (issue 734).

The stray rules are `stray_processes.py`'s and stay in that one file, which goes
into the zipapp beside this package: this adds the second question, a pytest the
queue never admitted. An unmeasured figure is `None` and prints as `?`, never as 0.
"""

from __future__ import annotations

import ctypes
import shlex
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath

import stray_processes
from stray_processes import Process, Unreadable

#: What a pytest process has in its command line, xdist's workers being the last.
_PYTEST = ("-m pytest", "pytest.exe", "py.test", "exec(eval(sys.stdin")

#: The interpreter's flags that take the next word as their value, `-m` and `-c` aside.
_TAKES_A_VALUE = ("-X", "-W")

#: How long the load is read across, in seconds.
_LOAD_WINDOW = 0.5


@dataclass(frozen=True)
class Sample:
    load: float | None
    free_bytes: int | None
    pythons: int | None
    #: The sweep's lines, each naming a pid; None when it couldn't read.
    strays: list[str] | None


def runs_the_queue(process: Process) -> bool:
    """Whether a python process is `pfq` itself: a client, whatever its job's command says,
    from before its row exists, and its venv launcher, which has no row at all (757).

    Read from the command line, and only its start: the first word after the interpreter's
    flags is `-m pfq` or a path named `pfq`. A pytest that merely mentions either isn't this.
    The words are read one at a time and never past that one, so a quote the job's own command
    leaves open doesn't count. It assumes nobody names their own script `pfq`. A client hung
    after its job ended reads as the queue's too, since nothing in a command line says
    otherwise.
    """
    if not process.is_python:
        return False
    lexer = shlex.shlex(process.command, posix=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = iter(lexer)
    try:
        next(words, None)
        word = next(words, None)
        while word is not None and word.startswith("-"):
            if word == "-m":
                return next(words, None) == "pfq"
            if word == "-c":
                return False
            if word in _TAKES_A_VALUE:
                next(words, None)
            word = next(words, None)
    except ValueError:
        return False
    return word is not None and PureWindowsPath(word.strip('"')).name.lower() == "pfq"


def _in_the_queue(process: Process, held: set[int], by_pid: dict[int, Process]) -> bool:
    """Whether a process, or anything above it, is a job's or the queue's own."""
    seen = {process.pid}
    current: Process | None = process
    while current is not None:
        if current.pid in held or runs_the_queue(current):
            return True
        current = stray_processes._parent(current, by_pid)
        if current is not None and current.pid in seen:
            return False
        if current is not None:
            seen.add(current.pid)
    return False


def outside_queue(processes: list[Process], job_pids: Iterable[int]) -> list[Process]:
    """The pytest runs with no job above them, one line per run: its topmost python."""
    held = set(job_pids)
    by_pid = {process.pid: process for process in processes}

    roots: dict[int, Process] = {}
    for process in processes:
        if not process.is_python or not any(mark in process.command for mark in _PYTEST):
            continue
        if not _in_the_queue(process, held, by_pid):
            root = stray_processes._root(process, by_pid)
            roots[root.pid] = root
    return stray_processes._one_per_launcher(list(roots.values()), by_pid)


def sweep(
    job_pids, *, now: datetime | None = None, read=None
) -> tuple[int | None, list[str] | None]:
    """(python count, the sweep's lines): what the stray rules list and what runs
    outside the queue. `job_pids` is called after the read, so a job started while it
    read can't be reported as outside: its row is there by then."""
    moment = now or datetime.now(UTC)
    try:
        processes = (read or stray_processes.read_processes)()
    except Unreadable:
        return None, None
    held = job_pids()
    by_pid = {process.pid: process for process in processes}
    pythons = len(
        [
            process
            for process in processes
            if process.is_python
            and not (
                (parent := stray_processes._parent(process, by_pid)) is not None
                and parent.is_python
                and parent.command == process.command
            )
        ]
    )
    lines: dict[int, str] = {}
    for process in outside_queue(processes, held):
        lines[process.pid] = f"outside the queue: {stray_processes.line(process, moment)}"
    for process in stray_processes.strays(processes, moment, 60):
        if not _in_the_queue(process, held, by_pid):
            lines.setdefault(process.pid, f"stray: {stray_processes.line(process, moment)}")
    return pythons, list(lines.values())


if sys.platform == "win32":

    def _cpu_times() -> tuple[int, int]:
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(  # type: ignore[attr-defined]
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            raise OSError("GetSystemTimes failed")
        # The kernel's figure includes its idle time.
        return idle.value, kernel.value + user.value

    def free_memory() -> int | None:
        class _Status(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total", ctypes.c_ulonglong),
                ("available", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("available_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended", ctypes.c_ulonglong),
            ]

        status = _Status()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(  # type: ignore[attr-defined]
            ctypes.byref(status)
        ):
            return None
        return status.available

else:

    def _cpu_times() -> tuple[int, int]:
        first = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()
        values = [int(value) for value in first[1:]]
        return values[3] + values[4], sum(values[:8])

    def free_memory() -> int | None:
        try:
            for row in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                if row.startswith("MemAvailable:"):
                    return int(row.split()[1]) * 1024
        except OSError:
            pass
        return None


def cpu_load() -> float | None:
    """The whole machine's busy percent across half a second."""
    try:
        idle_before, total_before = _cpu_times()
        time.sleep(_LOAD_WINDOW)
        idle_after, total_after = _cpu_times()
    except OSError:
        return None
    total = total_after - total_before
    return None if total <= 0 else 100.0 * (1 - (idle_after - idle_before) / total)


def sample(job_pids) -> Sample:
    pythons, strays = sweep(job_pids)
    return Sample(cpu_load(), free_memory(), pythons, strays)
