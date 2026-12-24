"""`pfq run`, `status`, `withdraw` and `log` (issue 734)."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import daemon, group, policy
from .policy import ADMITTED, RUNNING, WAITING, WITHDRAWN, Job, Rules
from .store import Store, home

#: `pfq run`'s own failures. 124 is `heavy`'s word for a limit passed.
EXIT_REFUSED = 2
EXIT_LIMIT = 124
EXIT_WITHDRAWN = 125
EXIT_CANNOT_EXECUTE = 126
EXIT_NOT_FOUND = 127
#: 128 plus SIGHUP's number, which is what a caller's going means on POSIX.
EXIT_CALLER_GONE = 129

#: How often a client looks for its caller, in seconds.
_CALLER_EVERY = 2.0
#: Product's ruling, 736/10179: what `run` says when what launched it has already gone.
NOTHING_TO_WATCH = (
    "nothing to watch: the caller has already exited; run in the foreground, "
    "or pass --detach --limit <duration> to run unwatched"
)

#: A sample older than this is taken again, in seconds.
_SAMPLE_FRESH = 180

#: How often a running job's CPU is read, in seconds.
_CPU_READ_EVERY = 30.0

#: The key in `pfq.yaml` holding the budgets `pfq lowcpu off` restores.
_LOWCPU_KEY = "lowcpu_restores"

_XDIST_PROBE = "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('xdist') else 1)"


class Refused(Exception):
    """A request the queue won't take, with what to say."""


def _config_path() -> Path:
    named = os.environ.get("PFQ_CONFIG")
    return Path(named) if named else home().parent / "pfq.yaml"


def load_rules() -> Rules:
    """`pfq.yaml` beside the state directory when there is one, else the defaults. A
    file that can't be read refuses: a budget quietly back at its default would run
    more than its owner set."""
    path = _config_path()
    if not path.is_file():
        return Rules()
    # Only here, so a run with no config doesn't pay for the import.
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rules = Rules()
        rules.budgets.update({str(k): int(v) for k, v in (data.get("budgets") or {}).items()})
        if "gate_owners" in data:
            rules.gate_owners = frozenset(str(owner) for owner in data["gate_owners"])
        rules.top_fanout = int(data.get("top_fanout", rules.top_fanout))
        rules.default_workers = int(data.get("default_workers", rules.default_workers))
        if _LOWCPU_KEY in data:
            usual = {str(k): int(v) for k, v in (data[_LOWCPU_KEY] or {}).items()}
            rules.usual_budgets = {**policy.DEFAULT_BUDGETS, **usual}
        cap = (data.get("cpu") or {}).get("max_per_job")
        if cap is not None:
            if type(cap) is not int or cap < 1:
                raise ValueError(f"cpu.max_per_job {cap}: a whole number of cores, at least 1")
            rules.max_per_job = cap
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as err:
        raise Refused(f"{path} can't be read: {err}") from err
    return rules


class LiveRules:
    """`pfq.yaml` as it stands: read again when the file changes or `pfq reload` asks,
    which binds what is admitted from then on and touches nothing running. A file that
    turns unreadable keeps the rules last read, since nobody is there to refuse to, and
    `status` and every new `run` refuse it out loud."""

    def __init__(self, store: Store):
        self.store = store
        self.stamp = self._stamp()
        self.rules = load_rules()

    def _stamp(self) -> tuple:
        try:
            seen = _config_path().stat()
            on_disk = (seen.st_mtime_ns, seen.st_size)
        except OSError:
            on_disk = None
        return on_disk, self.store.meta("reload")

    def __call__(self) -> Rules:
        stamp = self._stamp()
        if stamp != self.stamp:
            self.stamp = stamp
            with contextlib.suppress(Refused):
                self.rules = load_rules()
        return self.rules


def _write_config(path: Path, data: dict) -> None:
    """Moved into place, so a reader sees the old file or the new one."""
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    os.replace(fresh, path)


def lowcpu(turn_on: bool) -> int:
    """`pfq lowcpu on|off`. The budgets it replaces are kept in the file, so a second
    `on` can't lose them and `off` restores what the file said. Nothing running is
    touched. Rewriting the file drops any comment in it."""
    load_rules()  # An unreadable file refuses here, rather than being overwritten.
    import yaml

    path = _config_path()
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    if turn_on == (_LOWCPU_KEY in data):
        print(f"pfq: lowcpu is already {'on' if turn_on else 'off'}")
        return 0
    if turn_on:
        usual = data.get("budgets") or {}
        data[_LOWCPU_KEY] = usual
        data["budgets"] = {**usual, **policy.LOWCPU_BUDGETS}
    else:
        usual = data.pop(_LOWCPU_KEY) or {}
        data.pop("budgets", None)
        if usual:
            data["budgets"] = usual
    _write_config(path, data)
    print(f"pfq: lowcpu {'on' if turn_on else 'off'}: {_budgets_text(load_rules())}")
    return 0


def reload_rules() -> int:
    """`pfq reload`: everyone reads `pfq.yaml` again, and an unreadable one refuses here."""
    rules = load_rules()
    Store().set_meta("reload", str(time.time()))
    print(f"pfq: reloaded: {_budgets_text(rules)}")
    return 0


def _budgets_text(rules: Rules) -> str:
    return ", ".join(f"{name} {value}" for name, value in sorted(rules.budgets.items()))


def _job_python(command: list[str]) -> str | None:
    """The interpreter a pytest command runs under."""
    first = Path(command[0])
    if first.stem.lower().startswith("python"):
        return command[0]
    for name in ("python.exe", "python"):
        beside = first.parent / name
        if first.parent != Path() and beside.exists():
            return str(beside)
    return None


def has_xdist(command: list[str]) -> bool:
    """Whether the job's own python can read `-n`, the console's venv being one that
    can't: pytest there refuses the flag and exits 4."""
    python = _job_python(command)
    if python is None:
        return False
    try:
        return (
            subprocess.run(
                [*group.resolve([python]), "-c", _XDIST_PROBE],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


@dataclass
class RunRequest:
    owner: str
    label: str
    command: list[str]
    job_class: str = "cpu"
    cores: int | None = None
    priority: str = "normal"
    key: str = ""
    max_cost: str | None = None
    limit: float | None = None
    detach: bool = False


def build_job(asked: RunRequest, rules: Rules, fanout: dict[str, int], *, xdist=has_xdist) -> Job:
    """The row for a request, or `Refused`."""
    if asked.priority == "gate" and asked.owner not in rules.gate_owners:
        allowed = ", ".join(sorted(rules.gate_owners))
        raise Refused(f"priority gate is for {allowed}, not {asked.owner}")
    if asked.job_class not in rules.budgets:
        raise Refused(f"no class {asked.job_class}: {', '.join(sorted(rules.budgets))}")
    if asked.job_class == "spend" and not asked.key:
        raise Refused("class spend needs --key, the provider key it spends on")
    command = list(asked.command)
    if asked.max_cost is not None and "--max-cost" not in command:
        command += ["--max-cost", asked.max_cost]
    made = policy.plan(
        command,
        fanout,
        rules,
        has_xdist=xdist,
        cpu_count=os.cpu_count() or 1,
        addopts=os.environ.get("PYTEST_ADDOPTS", ""),
    )
    declared = asked.cores if asked.cores is not None else 1
    if declared < 1:
        raise Refused(f"--cores {declared}: a job weighs at least 1")
    cores = max(declared, made.weight) if asked.job_class == "cpu" else declared
    budget = rules.widest(asked.job_class)
    if cores > budget:
        raise Refused(
            f"{asked.label} weighs {cores} and {asked.job_class}'s budget is {budget}, "
            "so it could never start: lower --cores, or a pytest command's -n"
        )
    if asked.job_class == "cpu" and asked.priority != "gate":
        # What a file's fan-out weighs is the file's: no -n takes it off, so it isn't refused.
        cap = rules.per_job_cap()
        if cores > max(cap, made.weight - (made.workers or 0)):
            raise Refused(
                f"{asked.label} weighs {cores} and a {asked.priority} job may hold {cap} of cpu "
                "(cpu.max_per_job): lower --cores, or a pytest command's -n; --priority gate "
                f"is the only way past it, and that is for {', '.join(sorted(rules.gate_owners))}"
            )
    return Job(
        id=0,
        owner=asked.owner,
        label=asked.label,
        job_class=asked.job_class,
        key=asked.key,
        cores=cores,
        priority=asked.priority,
        files=made.files,
        command=made.command,
        cwd=os.getcwd(),
        workers=made.workers,
        workers_applied=made.applied,
    )


class _Stopped(Exception):
    def __init__(self, code: int, note: str = ""):
        self.code = code
        self.note = note


class _Caller:
    """Whether what asked for the job is still there (product's rulings, 734/10008 and
    734/10048): a stopped tool call can kill the shell and leave this client running on."""

    def __init__(self, pid: int, *, watching: bool = True):
        self.chain = group.callers_of(pid) if watching else []
        self.looked = 0.0

    def check(self, now: float) -> None:
        """Raises `_Stopped` when any of the chain has gone, reading it now and then."""
        if now - self.looked < _CALLER_EVERY:
            return
        self.looked = now
        if not all(group.alive(*caller) for caller in self.chain):
            _say("the caller has gone: ending the job")
            raise _Stopped(EXIT_CALLER_GONE, "caller gone")


def _on_signal(number, _frame) -> None:
    raise _Stopped(128 + number)


def _say(text: str) -> None:
    print(f"pfq: {text}", file=sys.stderr, flush=True)


def _wait_for_admission(
    store: Store, job_id: int, rules: Callable[[], Rules], stopped_at: float, caller: _Caller
) -> str:
    """Polls until the row isn't waiting, and returns its state. Each poll can admit,
    so with the daemon gone a waiter still starts, and it notices a dead client too."""
    began = stopped_at
    last_word = 0.0
    polls = 0
    while True:
        now = time.time()
        caller.check(now)
        store.tick(now, rules())
        job = store.job(job_id)
        if job is None:
            raise Refused(f"job {job_id} has gone from the store")
        if job.state != WAITING:
            return job.state
        polls += 1
        if polls % 25 == 0:
            daemon.housekeep(store, now)
        waited = now - began
        if waited > 2 and now - last_word > 300:
            _say(f"waiting: {_reason(store, job, rules())}")
            last_word = now
        time.sleep(0.2 if waited < 5 else 1.0)


def _reason(store: Store, job: Job, rules: Rules) -> str:
    return policy.why_waiting(
        job,
        store.in_state(WAITING),
        store.in_state(ADMITTED, RUNNING),
        rules,
        store.last_admitted(),
        store.debts(),
        store.fanout(),
    )


def _watch(
    store: Store, job_id: int, running: group.Group, limit: float | None, caller: _Caller
) -> tuple[int, int]:
    """Waits for the command, sampling its group. Returns (exit code, peak). A sample
    every second can miss a process that lives less, so a peak is a lower bound."""
    began = time.time()
    peak = 0
    workers = store.job(job_id).workers
    written: tuple[int, tuple[int, ...]] = (0, ())
    last_write = 0.0
    last_read = 0.0
    while True:
        elapsed = time.time() - began
        try:
            code = running.process.wait(timeout=0.2 if elapsed < 5 else 1.0)
        except subprocess.TimeoutExpired:
            pass
        else:
            with contextlib.suppress(OSError, sqlite3.Error):
                store.cpu_read(job_id, time.time(), running.cpu_seconds())
            return code, peak
        if limit is not None and elapsed > limit:
            _say(f"past --limit {limit:g}s: killing the job")
            raise _Stopped(EXIT_LIMIT)
        caller.check(time.time())
        if time.time() - last_read >= _CPU_READ_EVERY:
            last_read = time.time()
            with contextlib.suppress(OSError, sqlite3.Error):
                store.cpu_read(job_id, last_read, running.cpu_seconds())
        try:
            members = running.members()
        except OSError:
            continue
        peak = max(peak, policy.python_descendants(members, workers))
        state = (peak, tuple(sorted(member.pid for member in members)))
        now = time.time()
        if state[0] != written[0] or (state != written and now - last_write >= 5):
            store.sampled(job_id, *state)
            written, last_write = state, now


def run(asked: RunRequest) -> int:
    """The whole of `pfq run`: exits with the command's own code, unchanged."""
    if asked.detach and asked.limit is None:
        _say("--detach needs --limit <duration>: a detached job is unwatched and ends at it")
        return EXIT_REFUSED
    if os.environ.get("PFQ_JOB_ID"):
        # Already inside an admitted job: waiting would wait on its own budget, and
        # the job object or session it runs in already holds whatever this starts.
        _say(f"inside job {os.environ['PFQ_JOB_ID']}: running with no queue of its own")
        return subprocess.call(group.resolve(asked.command))
    caller = _Caller(os.getpid(), watching=not asked.detach)
    # Seen gone here it is refused; seen alive it is recorded, and its going ends the job.
    if not asked.detach and group.launcher_gone(os.getpid(), caller.chain):
        _say(NOTHING_TO_WATCH)
        return EXIT_REFUSED
    try:
        store = Store()
        rules = LiveRules(store)
        job = build_job(asked, rules(), store.fanout())
    except Refused as err:
        _say(str(err))
        return EXIT_REFUSED

    me = group.info(os.getpid())
    job.client_pid = os.getpid()
    job.client_created = me.created if me else 0.0
    if asked.detach:
        job.detached_limit = asked.limit
    else:
        job.session_pid, job.session_created = group.session_of(os.getpid())
    job.enqueued_at = time.time()
    daemon.ensure_up(store, job.enqueued_at)
    job.id = store.enqueue(job)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _on_signal)
    try:
        if _wait_for_admission(store, job.id, rules, job.enqueued_at, caller) == WITHDRAWN:
            _say(f"{job.owner} {job.label} was withdrawn before it started")
            return EXIT_WITHDRAWN
    except _Stopped as stopped:
        store.withdraw_one(job.id, time.time(), stopped.note or "its client was stopped")
        return stopped.code
    except Refused as err:
        _say(str(err))
        return EXIT_REFUSED
    return _run_admitted(store, store.job(job.id) or job, asked.limit, caller)


def _run_admitted(store: Store, job: Job, limit: float | None, caller: _Caller) -> int:
    env = {**os.environ, "PFQ_JOB_ID": str(job.id)}
    try:
        running = group.Group(job.command, env=env)
    except FileNotFoundError as err:
        return _could_not_start(store, job, EXIT_NOT_FOUND, f"not found: {err}")
    except OSError as err:
        return _could_not_start(store, job, EXIT_CANNOT_EXECUTE, f"can't execute: {err}")
    store.started(job.id, running.pid, running.created, time.time())
    if job.workers_applied:
        _say(f"-n {job.workers_applied} applied")
    peak = 0
    note = ""
    try:
        code, peak = _watch(store, job.id, running, limit, caller)
    except _Stopped as stopped:
        code = stopped.code
        note = stopped.note or "stopped"
    finally:
        reaped = _reap(running)
    store.finish(job.id, time.time(), code, reaped, peak, note=note)
    if reaped:
        _say(f"reaped {len(reaped)} the command left: {', '.join(reaped)}")
    return code


def _could_not_start(store: Store, job: Job, code: int, why: str) -> int:
    _say(f"{job.label}: {why}")
    store.finish(job.id, time.time(), code, (), 0, note=why)
    return code


def _reap(running: group.Group) -> tuple[str, ...]:
    """Kills what is left in the group and says what that was. On Windows the kernel's
    list is exact; a command that has only just exited isn't on it."""
    try:
        left = running.members()
    except OSError:
        left = []
    shown = tuple(member.shown for member in left if member.pid != running.pid)
    running.kill()
    if running.process.poll() is None:
        try:
            running.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _say(f"pid {running.pid} is still there 10 s after the kill")
    running.close()
    return shown


# ---- status


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


@dataclass
class View:
    """Everything `status` prints, read once."""

    running: list[Job]
    waiting: list[Job]
    starts: dict[int, float]
    reasons: dict[int, str]
    flags: dict[int, list[str]]
    debts: dict[str, int]
    sample: dict
    daemon_up: bool
    now: float
    lowcpu: bool = False
    backfilled: frozenset[int] = frozenset()


def _flags(
    job: Job,
    now: float,
    history: list[tuple[str, float]],
    reads: list[tuple[float, float]],
    fanout: dict[str, int],
    used: float,
) -> list[str]:
    found = []
    if policy.overdue(job, now, history):
        found.append("overdue")
    if policy.orphaned(job, now):
        found.append("orphan")
    if policy.excess(job, used):
        found.append(f"over its weight: {used:.1f} cores on {job.cores}")
    if policy.idle_hold(job, reads, fanout):
        found.append("idle-hold")
    return found


def view(store: Store, rules: Rules, now: float) -> View:
    running = store.in_state(ADMITTED, RUNNING)
    waiting = store.in_state(WAITING)
    history = store.history()
    debts, fanout = store.debts(), store.fanout()
    last = store.last_admitted()
    reads = store.cpu_reads()
    used = store.cpu_peaks()
    sample = store.last_sample()
    if sample is None or now - sample["at"] > _SAMPLE_FRESH:
        sample = daemon.take_sample(store, now)
    return View(
        running,
        waiting,
        policy.estimate_starts(waiting, running, rules, last, debts, fanout, history, now),
        {
            job.id: policy.why_waiting(job, waiting, running, rules, last, debts, fanout)
            for job in waiting
        },
        {
            job.id: _flags(job, now, history, reads.get(job.id, []), fanout, used.get(job.id, 0.0))
            for job in running
        },
        debts,
        sample,
        bool(os.environ.get("PFQ_NO_DAEMON")) or daemon.is_up(store, now),
        now,
        rules.lowcpu,
        store.backfilled(),
    )


def _load_text(sample: dict) -> str:
    load = sample.get("load")
    return "?" if load is None else f"{load:.0f}%"


def _strays_text(sample: dict) -> str:
    strays = sample.get("strays")
    return "?" if strays is None else str(len(strays))


def _estimate_text(seen: View, job: Job) -> str:
    start = seen.starts.get(job.id)
    return "?" if start is None else f"~{_age(start)}"


def one_line(seen: View) -> str:
    """The check-in's line, as the spec has it: flags and a dead daemon at the end, so
    an idle line is exactly `pfq: idle, load N%, strays 0`."""
    parts = []
    watched = [job for job in seen.running if job.detached_limit is None]
    detached = [job for job in seen.running if job.detached_limit is not None]
    if watched:
        shown = ", ".join(
            f"{job.owner} {job.label} {job.cores}c {_age(seen.now - (job.started_at or seen.now))}"
            for job in watched
        )
        parts.append(f"{len(watched)} running ({shown})")
    if detached:
        shown = ", ".join(
            f"{job.owner} {job.label} {job.cores}c {_against_limit(job, seen.now)}"
            for job in detached
        )
        parts.append(f"{len(detached)} detached ({shown})")
    if seen.waiting:
        shown = ", ".join(
            f"{job.owner} {job.label}, {_estimate_text(seen, job)}" for job in seen.waiting
        )
        parts.append(f"{len(seen.waiting)} waiting ({shown})")
    head = ", ".join(parts) if parts else "idle"
    line = f"pfq: {head}, load {_load_text(seen.sample)}, strays {_strays_text(seen.sample)}"
    if seen.lowcpu:
        line += ", lowcpu"
    for job in seen.running:
        for flag in seen.flags.get(job.id, ()):
            word = "ORPHAN" if flag == "orphan" else "FLAGGED"
            detail = "" if flag == "orphan" else f" {flag}"
            line += f", {word} {job.owner} {job.label}{detail}"
    return line if seen.daemon_up else f"{line}, daemon down"


def _against_limit(job: Job, now: float) -> str:
    """How long a detached job has run, against what ends it: `4m/100m`."""
    limit = int(job.detached_limit or 0)
    bound = f"{limit // 60}m" if limit % 60 == 0 else f"{limit}s"
    return f"{_age(now - (job.started_at or now))}/{bound}"


def long_status(seen: View) -> str:
    lines = ["running:" if seen.running else "running: none"]
    for job in seen.running:
        age = _age(seen.now - (job.started_at or seen.now))
        flags = "".join(f" [{flag}]" for flag in seen.flags.get(job.id, ()))
        if job.detached_limit is not None:
            flags = f" [detached {_against_limit(job, seen.now)}]{flags}"
        weight = policy.measured_weight(job)
        measured = f" measured {weight}" if weight else ""
        backfilled = " backfilled" if job.id in seen.backfilled else ""
        lines.append(
            f"  {job.owner} {job.label} {job.job_class} {job.cores}c {age} "
            f"pid {job.client_pid}{measured}{backfilled}{flags}"
        )
    lines.append("waiting:" if seen.waiting else "waiting: none")
    order = sorted(seen.waiting, key=lambda job: (seen.starts.get(job.id, 1e18), job.id))
    for position, job in enumerate(order, 1):
        tag = "" if job.detached_limit is None else " [detached]"
        lines.append(
            f"  {position}. {job.owner} {job.label} {job.job_class} {job.cores}c "
            f"pid {job.client_pid}{tag} {_estimate_text(seen, job)}: {seen.reasons[job.id]}"
        )
    for owner, cores in sorted(seen.debts.items()):
        lines.append(f"owed: {policy.behind_others(owner, cores)}")
    strays = seen.sample.get("strays")
    if strays is None:
        lines.append("sweep: unmeasured")
    lines.extend(strays or [])
    free = seen.sample.get("free_bytes")
    pythons = seen.sample.get("pythons")
    lines.append(
        f"machine: load {_load_text(seen.sample)}, "
        f"free {'?' if free is None else f'{free / 2**30:.1f} GiB'}, "
        f"python {'?' if pythons is None else pythons}"
    )
    if seen.lowcpu:
        lines.append("lowcpu: on, `pfq lowcpu off` restores the budgets")
    if not seen.daemon_up:
        lines.append("daemon: down, started by the next `pfq run`")
    return "\n".join(lines)


def _print(text: str) -> None:
    """A piped stdout can be a codepage that can't hold a label."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding))


def status(*, one: bool = False) -> int:
    store = Store()
    seen = view(store, load_rules(), time.time())
    _print(one_line(seen) if one else long_status(seen))
    return 0


def withdraw(owner: str, label: str) -> int:
    """Takes a waiting job out. Exits 1 when there was none: what runs is its owner's."""
    count = Store().withdraw(owner, label, time.time())
    _print(f"pfq: withdrew {count} of {owner} {label}")
    return 0 if count else 1


_SINCE = re.compile(r"(\d+)([smhd])$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def seconds_of(text: str) -> float:
    """`90s`, `45m`, `2h` or `1d` in seconds."""
    matched = _SINCE.match(text)
    if not matched:
        raise Refused(f"{text!r} isn't a time: 90s, 45m, 2h, 1d")
    return int(matched.group(1)) * _UNIT[matched.group(2)]


def log(since: str) -> int:
    """Finished jobs: duration, exit code, the `-n` applied, what was reaped."""
    store = Store()
    for job in store.finished_since(time.time() - seconds_of(since)):
        ended = datetime.fromtimestamp(job.finished_at or 0).strftime("%m-%d %H:%M:%S")
        took = _age((job.finished_at or 0) - job.started_at) if job.started_at is not None else "-"
        cells = [
            ended,
            job.owner,
            job.label,
            f"{job.job_class} {job.cores}c",
            job.state,
            f"took {took}",
            f"exit {'-' if job.exit_code is None else job.exit_code}",
        ]
        if job.workers_applied:
            cells.append(f"-n {job.workers_applied} applied")
        if job.peak:
            cells.append(f"peak {job.peak}")
        if job.reaped:
            cells.append(f"reaped {', '.join(job.reaped)}")
        if job.note:
            cells.append(job.note)
        _print("  ".join(cells))
    return 0
