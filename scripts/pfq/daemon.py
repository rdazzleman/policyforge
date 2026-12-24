"""The housekeeping nobody's own client can do (issue 734).

One process per store, held to one by a lock on a file, started by the first client
that finds no heartbeat. It starts no job and holds none: a job is its client's, so
killing the daemon touches nothing that runs, and a restarted one reads the rows and
goes on. `housekeep` is also what a waiting client calls, so a client that died can't
hold a budget for good with the daemon down as well.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import group, machine
from .policy import ADMITTED, LOST, RUNNING, WAITING, Rules
from .store import Store

#: A heartbeat older than this, in seconds, is a daemon that isn't there.
HEARTBEAT_FRESH = 15

_HEARTBEAT_EVERY = 5
_SAMPLE_EVERY = 60
_LOOP = 1.0

#: A finished job's pids are still in a process list read just before it ended.
_RECENT = 300


def housekeep(store: Store, now: float, *, alive=group.alive, reap=group.reap_lost) -> list[int]:
    """Ends the jobs whose client has died, and notes the sessions that have gone.
    Returns the ids ended. The row is what a dead client can't finish itself; its
    processes are the kernel's to kill on Windows, and `reap`'s on POSIX."""
    ended = []
    for job in store.in_state(WAITING, ADMITTED, RUNNING):
        if not alive(job.client_pid, job.client_created):
            reap(job.root_pid, job.root_created)
            store.finish(job.id, now, None, (), job.peak, state=LOST, note="client gone")
            ended.append(job.id)
        elif job.session_pid and not alive(job.session_pid, job.session_created):
            store.session_gone(job.id, now)
    return ended


def job_pids(store: Store, now: float) -> set[int]:
    """Every pid the queue answers for: the clients, the roots and their members."""
    pids: set[int] = set()
    live = store.in_state(WAITING, ADMITTED, RUNNING)
    for job in [*live, *store.finished_since(now - _RECENT)]:
        pids.update((job.client_pid, job.root_pid), job.members)
    pids.discard(0)
    return pids


def take_sample(store: Store, now: float) -> dict:
    """Measures the machine into the store, and returns the row."""
    measured = machine.sample(lambda: job_pids(store, now))
    store.add_sample(now, measured.load, measured.free_bytes, measured.pythons, measured.strays)
    return store.last_sample() or {}


def _hold_lock(directory: Path):
    """The open lock file, or None when another daemon holds it. The kernel lets go
    when the holder dies, however it dies."""
    handle = (directory / "daemon.lock").open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def serve(store: Store, rules: Callable[[], Rules], *, cycles: int | None = None) -> int:
    """The loop. `rules` is asked on every tick, so `pfq.yaml` binds a daemon that is
    already running. `cycles` is for a test; otherwise it runs until asked to stop."""
    lock = _hold_lock(store.directory)
    if lock is None:
        return 0
    store.set_meta("stop", None)
    store.set_meta("daemon_pid", str(os.getpid()))
    last_beat = last_sample = 0.0
    count = 0
    while True:
        now = time.time()
        if store.meta("stop"):
            store.set_meta("stop", None)
            store.set_meta("heartbeat", None)
            return 0
        if now - last_beat >= _HEARTBEAT_EVERY:
            store.set_meta("heartbeat", str(now))
            last_beat = now
        housekeep(store, now)
        store.tick(now, rules())
        if now - last_sample >= _SAMPLE_EVERY:
            with contextlib.suppress(OSError):
                take_sample(store, now)
            last_sample = now
        count += 1
        if cycles is not None and count >= cycles:
            return 0
        time.sleep(_LOOP)


def is_up(store: Store, now: float) -> bool:
    beat = store.meta("heartbeat")
    return beat is not None and now - float(beat) < HEARTBEAT_FRESH


def _code_root() -> str:
    """What holds this package: the zipapp once installed, `scripts/` in a checkout."""
    return str(Path(__file__).resolve().parents[1])


def ensure_up(store: Store, now: float) -> None:
    """Starts a daemon when there's no heartbeat. A second one started in a race finds
    the lock taken and leaves."""
    if os.environ.get("PFQ_NO_DAEMON") or is_up(store, now):
        return
    directory = store.directory.resolve()
    env = {**os.environ, "PYTHONPATH": _code_root(), "PFQ_HOME": str(directory)}
    env.pop("PFQ_JOB_ID", None)
    if env.get("PFQ_CONFIG"):
        env["PFQ_CONFIG"] = str(Path(env["PFQ_CONFIG"]).resolve())
    group.spawn_detached([sys.executable, "-m", "pfq", "daemon"], env, directory)
    # Marks it started, so the next client in the next five seconds doesn't try too.
    store.set_meta("heartbeat", str(now - HEARTBEAT_FRESH + _HEARTBEAT_EVERY))
