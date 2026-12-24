"""The queue's state: one sqlite file every client and the daemon open (issue 734).

A row outlives whoever wrote it, so a daemon killed mid-run has nothing to rebuild:
a waiter's client is still polling its row and a running job's client still holds
its process group.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import policy
from .policy import ADMITTED, DONE, LOST, RUNNING, WAITING, WITHDRAWN, Job, Rules

#: A version adds tables only, so a client still running the last one reads this file as
#: it always did: it sets the number back, and the next new client runs these again.
#: `fanout` and `debts` are that client's: what they hold was counted in processes. What is
#: measured in cores is `fanout_cores` and `debts_cores`, which start empty, so every file
#: starts again from its seed and nobody owes anything (product's ruling, 763/10585, 10594).
SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL, label TEXT NOT NULL, job_class TEXT NOT NULL, key TEXT NOT NULL,
    cores INTEGER NOT NULL, priority TEXT NOT NULL, files TEXT NOT NULL,
    state TEXT NOT NULL, command TEXT NOT NULL, cwd TEXT NOT NULL,
    workers INTEGER, workers_applied TEXT NOT NULL,
    client_pid INTEGER NOT NULL, client_created REAL NOT NULL,
    session_pid INTEGER NOT NULL, session_created REAL NOT NULL, session_gone_at REAL,
    root_pid INTEGER NOT NULL, root_created REAL NOT NULL,
    enqueued_at REAL NOT NULL, admitted_at REAL, admit_seq INTEGER NOT NULL,
    started_at REAL, finished_at REAL, exit_code INTEGER,
    reaped TEXT NOT NULL, members TEXT NOT NULL, peak INTEGER NOT NULL, note TEXT NOT NULL,
    detached_limit REAL
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs (state);
CREATE TABLE IF NOT EXISTS fanout (
    file TEXT PRIMARY KEY, value INTEGER NOT NULL, runs INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS debts (owner TEXT PRIMARY KEY, cores INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS samples (
    at REAL PRIMARY KEY, load REAL, free_bytes INTEGER, pythons INTEGER, strays TEXT
);
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cpu_reads (
    job_id INTEGER NOT NULL, at REAL NOT NULL, seconds REAL NOT NULL, PRIMARY KEY (job_id, at)
);
CREATE TABLE IF NOT EXISTS backfilled (job_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS fanout_cores (
    file TEXT PRIMARY KEY, value INTEGER NOT NULL, runs INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS debts_cores (owner TEXT PRIMARY KEY, cores INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS cpu_peaks (job_id INTEGER PRIMARY KEY, cores REAL NOT NULL);
"""

_JSON_TUPLES = ("files", "command", "reaped", "members")
_COLUMNS = [
    "owner",
    "label",
    "job_class",
    "key",
    "cores",
    "priority",
    "files",
    "state",
    "command",
    "cwd",
    "workers",
    "workers_applied",
    "client_pid",
    "client_created",
    "session_pid",
    "session_created",
    "session_gone_at",
    "root_pid",
    "root_created",
    "enqueued_at",
    "admitted_at",
    "admit_seq",
    "started_at",
    "finished_at",
    "exit_code",
    "reaped",
    "members",
    "peak",
    "note",
    "detached_limit",
]

#: How long a sample is kept, in seconds.
SAMPLES_KEPT = 14 * 24 * 3600
#: How long a client waits to change the journal, in seconds, as long as `connect`'s timeout.
_JOURNAL_WAIT = 30.0


def home() -> Path:
    """Where the state lives. `PFQ_HOME` is how a test stays off the machine's queue."""
    named = os.environ.get("PFQ_HOME")
    if named:
        return Path(named)
    if os.name == "nt":
        return Path(r"C:\policyforge-local\pfq")
    return Path.home() / ".pfq"


def _row_to_job(row: sqlite3.Row) -> Job:
    values = dict(row)
    for name in _JSON_TUPLES:
        values[name] = tuple(json.loads(values[name]))
    return Job(**values)


def _write_ahead(db: sqlite3.Connection) -> None:
    """SQLite doesn't wait on this pragma: while another connection holds a write it says
    locked at once, whatever `timeout` says. Two clients on a new store meet that, and the
    loser died before its job started (case 7's intermittent red, 763/10675, 10680)."""
    deadline = time.monotonic() + _JOURNAL_WAIT
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


class Store:
    def __init__(self, directory: Path | None = None):
        self.directory = directory or home()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.directory / "pfq.db", timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        _write_ahead(self.db)
        self.db.execute("PRAGMA synchronous=NORMAL")
        if self.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            with self.transaction():
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # ---- jobs

    def enqueue(self, job: Job) -> int:
        values = {name: getattr(job, name) for name in _COLUMNS}
        for name in _JSON_TUPLES:
            values[name] = json.dumps(list(values[name]))
        marks = ", ".join(f":{name}" for name in _COLUMNS)
        cursor = self.db.execute(
            f"INSERT INTO jobs ({', '.join(_COLUMNS)}) VALUES ({marks})",
            values,
        )
        return int(cursor.lastrowid or 0)

    def job(self, job_id: int) -> Job | None:
        row = self.db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def in_state(self, *states: str) -> list[Job]:
        marks = ", ".join("?" for _ in states)
        rows = self.db.execute(
            f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY id",
            states,
        ).fetchall()
        return [_row_to_job(row) for row in rows]

    def finished_since(self, since: float) -> list[Job]:
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE state IN (?, ?, ?) AND COALESCE(finished_at, 0) >= ? "
            "ORDER BY finished_at, id",
            (DONE, WITHDRAWN, LOST, since),
        ).fetchall()
        return [_row_to_job(row) for row in rows]

    def history(self, limit: int = 2000) -> list[tuple[str, float]]:
        """(label, seconds) of the jobs that ran to their end, newest first."""
        rows = self.db.execute(
            "SELECT label, finished_at - started_at FROM jobs WHERE state = ? AND "
            "started_at IS NOT NULL AND finished_at IS NOT NULL ORDER BY id DESC LIMIT ?",
            (DONE, limit),
        ).fetchall()
        return [(row[0], float(row[1])) for row in rows]

    def fanout(self) -> dict[str, int]:
        return {row[0]: row[1] for row in self.db.execute("SELECT file, value FROM fanout_cores")}

    def debts(self) -> dict[str, int]:
        return {row[0]: row[1] for row in self.db.execute("SELECT owner, cores FROM debts_cores")}

    def last_admitted(self) -> dict[tuple[str, str], dict[str, int]]:
        """{queue: {owner: the sequence of its last admission}}, from the rows."""
        found: dict[tuple[str, str], dict[str, int]] = {}
        rows = self.db.execute(
            "SELECT job_class, key, owner, MAX(admit_seq) FROM jobs WHERE admit_seq > 0 "
            "GROUP BY job_class, key, owner"
        ).fetchall()
        for job_class, key, owner, sequence in rows:
            queue = (job_class, key if job_class == "spend" else "")
            seen = found.setdefault(queue, {})
            seen[owner] = max(seen.get(owner, 0), sequence)
        return found

    def tick(self, now: float, rules: Rules) -> list[int]:
        """Admits what has room, and returns the ids admitted. Anyone may call it: it
        is one transaction over the rows, and costs no write when nothing is admitted."""
        if not self._admissions(rules):
            return []
        with self.transaction():
            chosen = self._admissions(rules)
            sequence = max(
                (s for seen in self.last_admitted().values() for s in seen.values()), default=0
            )
            for admission in chosen:
                sequence += 1
                self.db.execute(
                    "UPDATE jobs SET state = ?, cores = ?, admitted_at = ?, admit_seq = ?, "
                    "command = ?, workers = ?, workers_applied = ? WHERE id = ?",
                    (
                        ADMITTED,
                        admission.job.cores,
                        now,
                        sequence,
                        json.dumps(list(admission.job.command)),
                        admission.job.workers,
                        admission.job.workers_applied,
                        admission.job.id,
                    ),
                )
                if admission.backfilled:
                    self.db.execute("INSERT INTO backfilled VALUES (?)", (admission.job.id,))
                for owner in admission.repays:
                    self.db.execute(
                        "UPDATE debts_cores SET cores = cores - 1 WHERE owner = ?", (owner,)
                    )
                self.db.execute("DELETE FROM debts_cores WHERE cores < 1")
        return [admission.job.id for admission in chosen]

    def backfilled(self) -> frozenset[int]:
        """The live jobs that started ahead of one that didn't fit."""
        rows = self.db.execute("SELECT job_id FROM backfilled")
        return frozenset(row["job_id"] for row in rows)

    def _admissions(self, rules: Rules) -> list[policy.Admission]:
        waiting = self.in_state(WAITING)
        if not waiting:
            return []
        return policy.admit(
            waiting,
            self.in_state(ADMITTED, RUNNING),
            rules,
            self.last_admitted(),
            self.debts(),
            self.fanout(),
        )

    def started(self, job_id: int, root_pid: int, root_created: float, now: float) -> None:
        self.db.execute(
            "UPDATE jobs SET state = ?, root_pid = ?, root_created = ?, started_at = ? "
            "WHERE id = ?",
            (RUNNING, root_pid, root_created, now, job_id),
        )

    def sampled(self, job_id: int, peak: int, members: tuple[int, ...]) -> None:
        self.db.execute(
            "UPDATE jobs SET peak = MAX(peak, ?), members = ? WHERE id = ?",
            (peak, json.dumps(list(members)), job_id),
        )

    def cpu_read(self, job_id: int, at: float, seconds: float) -> None:
        """A running job's CPU so far, kept for as long as `policy.idle_hold` looks back, and
        the most cores it has used between two reads, kept until it ends."""
        with self.transaction():
            before = self.db.execute(
                "SELECT at, seconds FROM cpu_reads WHERE job_id = ? AND at < ? "
                "ORDER BY at DESC LIMIT 1",
                (job_id, at),
            ).fetchone()
            if before is not None and at - before[0] >= policy.RATE_MIN_SECONDS:
                self.db.execute(
                    "INSERT INTO cpu_peaks VALUES (?, ?) "
                    "ON CONFLICT (job_id) DO UPDATE SET cores = MAX(cores, excluded.cores)",
                    (job_id, (seconds - before[1]) / (at - before[0])),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO cpu_reads VALUES (?, ?, ?)", (job_id, at, seconds)
            )
            self.db.execute(
                "DELETE FROM cpu_reads WHERE job_id = ? AND at < ?",
                (job_id, at - 2 * policy.IDLE_WINDOW),
            )

    def cpu_peaks(self) -> dict[int, float]:
        """{job id: the most cores it has used between two CPU reads}, for what is running."""
        return {row[0]: row[1] for row in self.db.execute("SELECT job_id, cores FROM cpu_peaks")}

    def cpu_reads(self) -> dict[int, list[tuple[float, float]]]:
        """{job id: its (time, CPU seconds) reads, oldest first}."""
        found: dict[int, list[tuple[float, float]]] = {}
        rows = self.db.execute("SELECT job_id, at, seconds FROM cpu_reads ORDER BY job_id, at")
        for job_id, at, seconds in rows:
            found.setdefault(job_id, []).append((at, seconds))
        return found

    def finish(
        self,
        job_id: int,
        now: float,
        exit_code: int | None,
        reaped: tuple[str, ...],
        peak: int,
        *,
        state: str = DONE,
        note: str = "",
    ) -> None:
        """Ends a job: the row, then what it teaches the fan-out table and its owner's
        next admission. Both are sampled, so what falls between samples goes unseen and
        both can only err low."""
        with self.transaction():
            used = self.cpu_peaks().get(job_id, 0.0)
            self.db.execute(
                "UPDATE jobs SET state = ?, finished_at = ?, exit_code = ?, reaped = ?, "
                "peak = MAX(peak, ?), members = '[]', note = ? WHERE id = ?",
                (state, now, exit_code, json.dumps(list(reaped)), peak, note, job_id),
            )
            self.db.execute("DELETE FROM cpu_reads WHERE job_id = ?", (job_id,))
            self.db.execute("DELETE FROM cpu_peaks WHERE job_id = ?", (job_id,))
            self.db.execute("DELETE FROM backfilled WHERE job_id = ?", (job_id,))
            job = self.job(job_id)
            if job is None or job.job_class != "cpu" or job.started_at is None:
                return
            measured = policy.fanout_measure(job, used)
            if measured is not None:
                self._learn_fanout(*measured)
            over = policy.excess(job, used)
            if over:
                self.db.execute(
                    "INSERT INTO debts_cores (owner, cores) VALUES (?, ?) "
                    "ON CONFLICT (owner) DO UPDATE SET cores = cores + excluded.cores",
                    (job.owner, over),
                )

    def _learn_fanout(self, name: str, value: int) -> None:
        """The most seen stands. A seed isn't in this table: it is a floor the policy
        reads under whatever is here, so a seeded file's row says what was measured."""
        row = self.db.execute("SELECT value FROM fanout_cores WHERE file = ?", (name,)).fetchone()
        if row is None:
            if value:
                self.db.execute("INSERT INTO fanout_cores VALUES (?, ?, 1)", (name, value))
            return
        self.db.execute(
            "UPDATE fanout_cores SET value = MAX(value, ?), runs = runs + 1 WHERE file = ?",
            (value, name),
        )

    def withdraw(self, owner: str, label: str, now: float) -> int:
        """Takes the owner's waiters of that label out, and says how many."""
        cursor = self.db.execute(
            "UPDATE jobs SET state = ?, finished_at = ? WHERE state = ? AND owner = ? "
            "AND label = ?",
            (WITHDRAWN, now, WAITING, owner, label),
        )
        return cursor.rowcount

    def withdraw_one(self, job_id: int, now: float, note: str) -> None:
        """A client stopped while it waited takes its own row out."""
        self.db.execute(
            "UPDATE jobs SET state = ?, finished_at = ?, note = ? WHERE id = ? AND state IN (?, ?)",
            (WITHDRAWN, now, note, job_id, WAITING, ADMITTED),
        )

    def session_gone(self, job_id: int, now: float) -> None:
        self.db.execute(
            "UPDATE jobs SET session_gone_at = COALESCE(session_gone_at, ?) WHERE id = ?",
            (now, job_id),
        )

    # ---- the machine

    def add_sample(
        self,
        now: float,
        load: float | None,
        free_bytes: int | None,
        pythons: int | None,
        strays: list[str] | None,
    ) -> None:
        """`strays` None means the sweep couldn't read, which isn't none found."""
        encoded = None if strays is None else json.dumps(strays)
        self.db.execute(
            "INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?, ?)",
            (now, load, free_bytes, pythons, encoded),
        )
        self.db.execute("DELETE FROM samples WHERE at < ?", (now - SAMPLES_KEPT,))

    def last_sample(self) -> dict | None:
        row = self.db.execute("SELECT * FROM samples ORDER BY at DESC LIMIT 1").fetchone()
        if row is None:
            return None
        found = dict(row)
        found["strays"] = None if found["strays"] is None else json.loads(found["strays"])
        return found

    def meta(self, name: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_meta(self, name: str, value: str | None) -> None:
        if value is None:
            self.db.execute("DELETE FROM meta WHERE name = ?", (name,))
        else:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, value))
