"""Who runs next, and what a job weighs (issue 734).

Everything here is a pure function over rows with the clock passed in, so a hand
case is written without a process, a sleep or a store.

**Order inside a queue.** Priority, then the owner admitted least recently, then
the owner's oldest job. The first job in that order that doesn't fit is the head. It
keeps its place, and the jobs behind it that fit what is free start ahead of it, since
holding them left the cores idle (757). What has overtaken the head may hold only what
its width leaves, so a run of small jobs can't starve it: once what came before it ends,
it has room. A backfill can still take cores the head was about to reach, so the head
can start later than it would have with the cores kept idle. The jobs never counted as
the head are one blocked by a fan-out file and one wider than the budget, since no amount
of room would start them.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath

PRIORITIES = ("gate", "normal", "probe")

#: The budgets when `pfq.yaml` names none. `spend`'s is per provider key.
DEFAULT_BUDGETS = {"cpu": 8, "gpu": 1, "spend": 1, "merge": 1}

#: Who may ask for `gate` (the spec, section 3). `--owner` is a word the caller
#: types, not a credential, so this keeps honest sessions honest and no more.
GATE_OWNERS = frozenset({"release", "quality"})

#: The files that spawn pytest, and the floor of their weight: a measure can raise
#: it and never lower it (product's ruling, 734/10000). A `-n 0` run of one measures
#: 1, which is true, and the floor is what the file does under xdist and beside its
#: twin. Measured on 2026-10-31: three sessions on `test_affected_tests.py` at `-n 4`
#: held the box at 96 percent.
SEEDED_FANOUT = {"test_affected_tests.py": 6, "test_tooling_mark.py": 6}

#: At this fan-out a file is in the top tier: two jobs naming it never run together.
TOP_FANOUT = 4

#: `-n` when a pytest job doesn't say.
DEFAULT_WORKERS = 2

#: Above this share of the cpu budget a job has to be `gate` (product's ruling, 757/10531).
#: `cpu.max_per_job` in `pfq.yaml` moves it.
MOST_OF_THE_BUDGET = 2

#: A running `cpu` job using under this share of what it holds, over `IDLE_WINDOW` seconds,
#: is flagged and never killed (product's ruling, 757/10531).
IDLE_SHARE = 0.25
IDLE_WINDOW = 300
#: A stretch between two CPU reads shorter than this says nothing about cores used: the
#: readings' own grain and a process starting up are most of what it holds.
RATE_MIN_SECONDS = 5

#: The budgets `pfq lowcpu on` writes (product's ruling, 734/10008).
LOWCPU_BUDGETS = {"cpu": 2, "gpu": 1, "spend": 1}

#: A running job is flagged this long past its label's p95, in seconds.
OVERDUE_GRACE = 600

#: The flag for a label with no history, in seconds.
OVERDUE_NO_HISTORY = 3600

#: A label run fewer times than this has no p95 worth reading.
FEWEST_FOR_P95 = 3

#: A session gone this long lists its job as an orphan, in seconds.
ORPHAN_AFTER = 600

#: The estimate for a label with no history, in seconds.
UNKNOWN_DURATION = 120

WAITING, ADMITTED, RUNNING = "waiting", "admitted", "running"
DONE, WITHDRAWN, LOST = "done", "withdrawn", "lost"


@dataclass
class Job:
    """One row of the queue."""

    id: int
    owner: str
    label: str
    job_class: str = "cpu"
    key: str = ""
    cores: int = 1
    priority: str = "normal"
    #: The test files its pytest command names, by file name: a worktree's copy
    #: of a file fans out as the shared clone's does.
    files: tuple[str, ...] = ()
    state: str = WAITING
    command: tuple[str, ...] = ()
    cwd: str = ""
    workers: int | None = None
    #: The `-n` pfq gave it, as given; empty when the job's own stands.
    workers_applied: str = ""
    client_pid: int = 0
    client_created: float = 0.0
    session_pid: int = 0
    session_created: float = 0.0
    session_gone_at: float | None = None
    root_pid: int = 0
    root_created: float = 0.0
    enqueued_at: float = 0.0
    admitted_at: float | None = None
    admit_seq: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    #: The processes the job left, as "pid name", each reaped at its end.
    reaped: tuple[str, ...] = ()
    #: Live members at the last sample, so the sweep knows them with their parent gone.
    members: tuple[int, ...] = ()
    #: Most python descendants seen at once, the job's root not counted.
    peak: int = 0
    note: str = ""
    #: `--detach`'s limit in seconds: nothing watches its caller, and this ends it.
    detached_limit: float | None = None

    def queue(self) -> tuple[str, str]:
        """The queue it waits in. Only `spend` has more than one per class."""
        return (self.job_class, self.key if self.job_class == "spend" else "")


@dataclass(frozen=True)
class Admission:
    #: As `fitted` made it, so its `cores` is what it counts for against the budget.
    job: Job
    #: The owners this admission counts one off the debt of.
    repays: tuple[str, ...] = ()
    #: It started ahead of a job that didn't fit.
    backfilled: bool = False


@dataclass
class Rules:
    """What `pfq.yaml` can change."""

    budgets: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_BUDGETS))
    gate_owners: frozenset[str] = GATE_OWNERS
    top_fanout: int = TOP_FANOUT
    default_workers: int = DEFAULT_WORKERS
    #: While LOW-CPU is on, the budgets it will restore; None when it is off.
    usual_budgets: dict[str, int] | None = None
    #: `cpu.max_per_job`; None for half the budget.
    max_per_job: int | None = None

    @property
    def lowcpu(self) -> bool:
        return self.usual_budgets is not None

    def widest(self, job_class: str) -> int:
        """The most a job of that class can ever be given. LOW-CPU ends, so a job wider
        than its budget is `fitted` to it or waits it out, where one wider than this could
        never start."""
        return (self.usual_budgets or self.budgets).get(job_class, 1)

    def per_job_cap(self) -> int:
        """The most of the cpu budget a job short of `gate` may hold. Half of `widest`, so
        LOW-CPU, which ends, makes a job wait and doesn't refuse it."""
        if self.max_per_job is not None:
            return self.max_per_job
        return max(1, self.widest("cpu") // MOST_OF_THE_BUDGET)


def _with_floors(fanout: dict[str, int]) -> dict[str, int]:
    """Each file's fan-out: the higher of its seed and its measure."""
    merged = {**SEEDED_FANOUT, **fanout}
    return {name: max(value, SEEDED_FANOUT.get(name, 0)) for name, value in merged.items()}


def top_files(fanout: dict[str, int], rules: Rules) -> frozenset[str]:
    """The files no two running jobs may share, floors included."""
    weights = _with_floors(fanout)
    return frozenset(name for name, value in weights.items() if value >= rules.top_fanout)


def _fanout_blocker(job: Job, held: Iterable[Job], top: frozenset[str]) -> tuple[Job, str] | None:
    """The running job holding one of `job`'s top-tier files, and the file."""
    for other in held:
        for name in job.files:
            if name in top and name in other.files:
                return other, name
    return None


def _owed(job: Job, debts: dict[str, int]) -> int:
    """What its owner owes that this job answers for: only `cpu` runs up a debt."""
    return debts.get(job.owner, 0) if job.job_class == "cpu" else 0


def behind_others(owner: str, count: int) -> str:
    return f"{owner} goes behind others for {count} more admission{'' if count == 1 else 's'}"


def repay(debts: dict[str, int], admission: Admission) -> None:
    """Takes `admission` off `debts`, in place."""
    for owner in admission.repays:
        debts[owner] -= 1
        if debts[owner] < 1:
            del debts[owner]


def _next_up(
    waiting: list[Job],
    held: list[Job],
    last: dict[str, int],
    top: frozenset[str],
    rules: Rules,
    debts: dict[str, int],
) -> Job | None:
    """The next job in a queue's order, of those a fan-out file doesn't block and the
    budget can hold. Within a priority an owner in debt goes behind those who aren't."""
    free = [
        job
        for job in waiting
        if _fanout_blocker(job, held, top) is None and fitted(job, rules) is not None
    ]
    if not free:
        return None
    best = min(PRIORITIES.index(job.priority) for job in free)
    tier = [job for job in free if PRIORITIES.index(job.priority) == best]
    return min(tier, key=lambda job: (_owed(job, debts) > 0, last.get(job.owner, -1), job.id))


def fitted(job: Job, rules: Rules) -> Job | None:
    """`job` as it can start under its budget (product's ruling, 734/10048): as it is when
    it fits; a pytest job with fewer workers when that is enough; None when only a wider
    budget will start it. What its workers don't explain, a fan-out file or `--cores`
    above them, no `-n` can take off."""
    budget = rules.budgets.get(job.job_class, 1)
    if job.cores <= budget:
        return job
    if job.job_class != "cpu" or job.workers is None:
        return None
    rest = job.cores - job.workers
    workers = budget - rest
    if workers < 0 or budget < 1:
        return None
    return replace(
        job,
        cores=budget,
        command=with_workers(job.command, workers),
        workers=workers,
        workers_applied=str(workers),
    )


def _overtaken_by(head: Job, held: list[Job]) -> int:
    """The cores held in `head`'s queue by jobs that came after it."""
    return sum(job.cores for job in held if job.queue() == head.queue() and job.id > head.id)


def admit(
    waiting: list[Job],
    running: list[Job],
    rules: Rules,
    last_admitted: dict[tuple[str, str], dict[str, int]],
    debts: dict[str, int],
    fanout: dict[str, int],
) -> list[Admission]:
    """The jobs to start now, in the order they start.

    `running` holds what is admitted or running, its `cores` being the weight it was
    admitted at. `last_admitted` is {queue: {owner: sequence of its last admission}}.

    A debt never adds to a job's weight: that turned a past overrun into idle cores (757).
    It is repaid by waiting. Each admission counts one off every owner in debt with a job
    in the line, its own owner included, so an owner goes behind others for as many
    admissions as it owes, and with nobody to go behind it just runs.

    The first job in the order that doesn't fit is the head (757). A job behind it starts
    when it fits what is free and what came after the head still holds no more than the
    head's width leaves of the budget.
    """
    top = top_files(fanout, rules)
    held = list(running)
    debts = dict(debts)
    pending = sorted(waiting, key=lambda job: job.id)
    chosen: list[Admission] = []
    counter = max((s for seen in last_admitted.values() for s in seen.values()), default=0)
    for queue in dict.fromkeys(job.queue() for job in pending):
        last = dict(last_admitted.get(queue, {}))
        budget = rules.budgets.get(queue[0], 1)
        passed: list[Job] = []
        while True:
            in_queue = [job for job in pending if job.queue() == queue]
            job = _next_up(
                [other for other in in_queue if other not in passed],
                held,
                last,
                top,
                rules,
                debts,
            )
            if job is None:
                break
            fit = fitted(job, rules) or job
            used = sum(other.cores for other in held if other.queue() == queue)
            if used + fit.cores > budget or (
                passed and _overtaken_by(passed[0], held) + fit.cores > budget - passed[0].cores
            ):
                passed.append(job)
                continue
            counter += 1
            last[job.owner] = counter
            admission = Admission(
                fit, tuple(sorted({o.owner for o in in_queue if _owed(o, debts)})), bool(passed)
            )
            repay(debts, admission)
            pending.remove(job)
            held.append(fit)
            chosen.append(admission)
    return chosen


def _goes_first(
    job: Job,
    waiting: list[Job],
    running: list[Job],
    rules: Rules,
    last_admitted: dict[tuple[str, str], dict[str, int]],
    debts: dict[str, int],
    fanout: dict[str, int],
) -> str:
    """What holds a job that would fit, or "" when nothing does: `admit` starts a queue in
    its order, and past a head that doesn't fit only while the head's width stays free of
    what came after it (757). A snapshot, so a job the next admission starts says that."""
    first = _next_up(
        [other for other in waiting if other.queue() == job.queue()],
        running,
        last_admitted.get(job.queue(), {}),
        top_files(fanout, rules),
        rules,
        debts,
    )
    if first is None or first.id == job.id:
        return ""
    needs = (fitted(first, rules) or first).cores
    said = f"{first.owner} {first.label} goes first (needs {needs})"
    budget = rules.budgets.get(job.job_class, 1)
    if sum(other.cores for other in running if other.queue() == job.queue()) + needs > budget:
        ahead = _overtaken_by(first, running)
        if ahead + (fitted(job, rules) or job).cores > budget - needs:
            return f"{said}: later jobs hold {ahead} of the {budget - needs} its width leaves"
        return f"backfills past {first.owner} {first.label} (needs {needs})"
    if first.priority != job.priority:
        return f"{said}: priority {first.priority}"
    owed = _owed(job, debts)
    if owed and not _owed(first, debts):
        return f"{said}: {behind_others(job.owner, owed)}"
    own = sum(1 for other in running if other.owner == job.owner)
    return f"{said}: round-robin by owner" + (f"; {job.owner} has {own} running" if own else "")


def why_waiting(
    job: Job,
    waiting: list[Job],
    running: list[Job],
    rules: Rules,
    last_admitted: dict[tuple[str, str], dict[str, int]],
    debts: dict[str, int],
    fanout: dict[str, int],
) -> str:
    """Why a waiting job isn't running, for `status`."""
    blocker = _fanout_blocker(job, running, top_files(fanout, rules))
    if blocker is not None:
        other, name = blocker
        return f"same fan-out file {name}: {other.owner} {other.label}"
    budget = rules.budgets.get(job.job_class, 1)
    used = sum(other.cores for other in running if other.queue() == job.queue())
    fit = fitted(job, rules)
    weight = (fit or job).cores
    free = budget - used
    why = f"needs {weight} of {job.job_class}, {free} free"
    if rules.lowcpu and job.job_class in LOWCPU_BUDGETS:
        why = f"{why}, lowcpu"
    if fit is None:
        return why
    if weight > free:
        first = _next_up(
            [other for other in waiting if other.queue() == job.queue()],
            running,
            last_admitted.get(job.queue(), {}),
            top_files(fanout, rules),
            rules,
            debts,
        )
        if first is not None and first.id == job.id:
            return f"{why}; head: starts when {weight} free"
        return why
    ahead = _goes_first(job, waiting, running, rules, last_admitted, debts, fanout)
    return f"{why}; {ahead}" if ahead else why


# ---- a pytest command


def _pytest_at(argv: list[str]) -> int | None:
    """Where pytest's own arguments start in `argv`, when `argv` itself runs pytest.
    A pytest behind `bash -c` or `timeout` isn't seen, so it gets no `-n` and counts
    only for the `--cores` it declares: the measured peak still flags it."""
    if not argv:
        return None
    program = PurePosixPath(argv[0].replace("\\", "/")).stem.lower()
    if program in ("pytest", "py.test"):
        return 1
    if not program.startswith("python"):
        return None
    at = 1
    while at < len(argv) - 1:
        if argv[at] == "-m":
            return at + 2 if argv[at + 1] == "pytest" else None
        if argv[at] in ("-X", "-W"):
            at += 2
        elif argv[at].startswith("-") and argv[at] != "-c":
            at += 1
        else:
            return None
    return None


_SHORT_WORKERS = re.compile(r"-n=?(\d+|auto|logical)$")

#: The only arguments that leave a run whole, so that its peak speaks for the file.
#: A list of what is allowed, since a list of what narrows teaches from whatever it
#: misses (`-kfoo`, `--maxfail=1`, `-m "not slow"`).
_WHOLE_FLAGS = frozenset(
    {"-q", "-qq", "-v", "-vv", "-s", "--quiet", "--verbose", "--no-header", "--no-summary"}
)
_WHOLE_WITH_VALUE = frozenset({"-n", "--numprocesses", "-W", "-p", "--tb"})
_WHOLE_JOINED = re.compile(r"(-n=?|--numprocesses=|-W|-p|--tb=)\S+$")


def _said_workers(args: list[str]) -> str | None:
    """The value of the job's own `-n`, when it gives one."""
    for at, arg in enumerate(args):
        if arg in ("-n", "--numprocesses"):
            return args[at + 1] if at + 1 < len(args) else ""
        if arg.startswith("--numprocesses="):
            return arg.split("=", 1)[1]
        short = _SHORT_WORKERS.match(arg)
        if short:
            return short.group(1)
    return None


def with_workers(command: Iterable[str], workers: int) -> tuple[str, ...]:
    """A pytest `command` with `-n` set to `workers`, whatever it said before. On the
    command line it also beats a `-n` in `PYTEST_ADDOPTS`, which pytest reads first."""
    argv = list(command)
    at = _pytest_at(argv) or len(argv)
    kept: list[str] = []
    skip = False
    for arg in argv[at:]:
        if skip:
            skip = False
        elif arg in ("-n", "--numprocesses"):
            skip = True
        elif not (arg.startswith("--numprocesses=") or _SHORT_WORKERS.match(arg)):
            kept.append(arg)
    return (*argv[:at], "-n", str(workers), *kept)


def _no_xdist(args: list[str]) -> bool:
    return "-pno:xdist" in args or any(
        args[at] == "-p" and args[at + 1] == "no:xdist" for at in range(len(args) - 1)
    )


def named_files(args: list[str]) -> tuple[str, ...]:
    """The test files named in pytest's arguments, by file name, each once."""
    found: dict[str, None] = {}
    for arg in args:
        path = arg.split("::", 1)[0].replace("\\", "/")
        if path.endswith(".py") and not arg.startswith("-"):
            found[PurePosixPath(path).name] = None
    return tuple(found)


def _worker_count(said: str, cpu_count: int) -> int:
    if said.isdigit():
        return int(said)
    return cpu_count if said in ("auto", "logical") else 0


def fanout_of(files: Iterable[str], fanout: dict[str, int]) -> int:
    """The most any of `files` spawns, floors included."""
    weights = _with_floors(fanout)
    return max((weights.get(name, 0) for name in files), default=0)


@dataclass(frozen=True)
class Plan:
    """What `pfq run` makes of a command."""

    command: tuple[str, ...]
    files: tuple[str, ...] = ()
    #: The pytest workers it runs with; None when it isn't pytest.
    workers: int | None = None
    #: The `-n` pfq gave it, as given; empty when it gave none.
    applied: str = ""
    #: Its weight from the command alone, 0 when it isn't pytest.
    weight: int = 0


def plan(
    command: list[str],
    fanout: dict[str, int],
    rules: Rules,
    *,
    has_xdist,
    cpu_count: int,
    addopts: str = "",
) -> Plan:
    """The command as it will run, and what it weighs: the xdist workers plus the
    fan-out its files are known for (the spec's addition). A pytest job with no `-n`
    gets the default, and a top-tier file gets `-n 0`, since workers on such a file
    are what held the box at 96 percent. Nothing is added to a pytest that has no
    xdist to read it: it would refuse the flag and exit 4."""
    at = _pytest_at(command)
    if at is None:
        return Plan(tuple(command))
    args = command[at:]
    files = named_files(args)
    said = _said_workers(args)
    if said is None:
        said = _said_workers(addopts.split())
    applied = ""
    if said is None and not _no_xdist(args):
        wanted = 0 if set(files) & top_files(fanout, rules) else rules.default_workers
        if has_xdist(command):
            applied = str(wanted)
            command = [*command[:at], "-n", applied, *args]
            said = applied
    workers = _worker_count(said or "", cpu_count)
    return Plan(tuple(command), files, workers, applied, max(1, workers + fanout_of(files, fanout)))


def _is_whole(args: list[str]) -> bool:
    """Whether pytest's arguments are one file and nothing that could select from it."""
    at = 0
    while at < len(args):
        arg = args[at]
        if arg in _WHOLE_WITH_VALUE:
            at += 2
            continue
        whole = (
            arg in _WHOLE_FLAGS
            or _WHOLE_JOINED.match(arg)
            or (arg.endswith(".py") and not arg.startswith("-"))
        )
        if not whole:
            return False
        at += 1
    return True


def fanout_measure(job: Job, used: float) -> tuple[str, int] | None:
    """(file, fan-out) from a finished job, when pytest is known to have run one whole
    file to its end. A job naming several can't say which spawned what, a job selecting
    from its file says nothing of the rest, and a run that stopped at an error (exit 2
    and up) ran nothing to measure. `PYTEST_ADDOPTS` isn't in the row, so a selection
    there can pass; it can only read low, and a low reading lowers nothing.

    The fan-out is the cores it burned past its workers, `used` being what `excess` reads
    (product's ruling, 763/10585), so a test's sleeping clients weigh nothing. pytest at
    `-n 0` works in its own process, so that counts as the one worker it is; a test's child
    it waits on reads one low there."""
    if len(job.files) != 1 or job.workers is None or job.exit_code not in (0, 1):
        return None
    at = _pytest_at(list(job.command))
    if at is None or not _is_whole(list(job.command[at:])):
        return None
    return job.files[0], max(0, round(used - max(job.workers, 1)))


def excess(job: Job, used: float) -> int:
    """The cores it used past those it declared, `used` being the most it used between two
    CPU reads, to the nearest core. CPU and never a count of processes (product's ruling,
    763/10582): a process asleep costs the machine nothing, and the budget is cores. The debt
    and the over-weight flag both read this, so they can't disagree."""
    return max(0, round(used - job.cores))


def idle_hold(job: Job, reads: Sequence[tuple[float, float]], fanout: dict[str, int]) -> bool:
    """Whether a running job has used under `IDLE_SHARE` of what it holds for the last
    `IDLE_WINDOW`, from its client's (time, CPU seconds) reads. CPU time and not a count of
    processes, since one sleeping process on 4 is exactly a quarter by count. A file's fan-out
    floor comes off what it holds: its owner can't requeue that away. Only a watched job
    declaring 2 cores or more (product's ruling, 763/10579): a detached one is bounded by its
    limit and is reported as detached and nothing else. Only what the reads rise by counts: on
    POSIX a member gone from the group takes its CPU out of the total, and that isn't idling."""
    if job.job_class != "cpu" or job.detached_limit is not None or job.cores < 2 or not reads:
        return False
    last_at = reads[-1][0]
    earlier = [read for read in reads if read[0] <= last_at - IDLE_WINDOW]
    if not earlier:
        return False
    then_at = earlier[-1][0]
    stretch = [read for read in reads if read[0] >= then_at]
    used = sum(max(0, after[1] - before[1]) for before, after in itertools.pairwise(stretch))
    held = max(1, job.cores - fanout_of(job.files, fanout))
    return used < IDLE_SHARE * held * (last_at - then_at)


# ---- time


def nearest_rank(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def history_of(label: str, history: list[tuple[str, float]]) -> list[float]:
    """The durations to read for `label`: its own, or those of labels sharing its last
    word, since `701-arm` has run once and `arm` many times."""
    own = [seconds for name, seconds in history if name == label]
    if own:
        return own
    word = label.rsplit("-", 1)[-1]
    return [seconds for name, seconds in history if name.rsplit("-", 1)[-1] == word]


def expected_duration(label: str, history: list[tuple[str, float]]) -> float:
    durations = history_of(label, history)
    return nearest_rank(durations, 50) if durations else UNKNOWN_DURATION


def overdue(job: Job, now: float, history: list[tuple[str, float]]) -> bool:
    """Whether a running job is past its label's p95 plus ten minutes. Flagged and
    never killed: only its owner knows whether it has hung."""
    if job.started_at is None:
        return False
    durations = history_of(job.label, history)
    allowed = (
        nearest_rank(durations, 95) + OVERDUE_GRACE
        if len(durations) >= FEWEST_FOR_P95
        else OVERDUE_NO_HISTORY
    )
    return now - job.started_at > allowed


def orphaned(job: Job, now: float) -> bool:
    """Whether the session that asked for it has been gone ten minutes."""
    return job.session_gone_at is not None and now - job.session_gone_at >= ORPHAN_AFTER


def estimate_starts(
    waiting: list[Job],
    running: list[Job],
    rules: Rules,
    last_admitted: dict[tuple[str, str], dict[str, int]],
    debts: dict[str, int],
    fanout: dict[str, int],
    history: list[tuple[str, float]],
    now: float,
) -> dict[int, float]:
    """{job id: seconds until it starts}, by running `admit` itself forward over the
    labels' median durations, so the estimate can't disagree with the policy."""
    active = [
        (
            max(
                (job.started_at or now) + expected_duration(job.label, history),
                now + 30,
            ),
            job,
        )
        for job in running
    ]
    pending = list(waiting)
    last = {queue: dict(seen) for queue, seen in last_admitted.items()}
    debts = dict(debts)
    starts: dict[int, float] = {}
    clock = now
    while pending:
        chosen = admit(pending, [job for _, job in active], rules, last, debts, fanout)
        for admission in chosen:
            job = admission.job
            starts[job.id] = clock - now
            pending = [other for other in pending if other.id != job.id]
            repay(debts, admission)
            counter = max((s for seen in last.values() for s in seen.values()), default=0)
            last.setdefault(job.queue(), {})[job.owner] = counter + 1
            ends = clock + expected_duration(job.label, history)
            active.append((ends, job))
        if not pending or not active:
            break
        clock = min(ends for ends, _ in active)
        active = [(ends, job) for ends, job in active if ends > clock]
    return starts


def python_descendants(members: Iterable, workers: int | None = None) -> int:
    """The python processes a job's weight counts, a venv's launcher and the interpreter
    it starts being one. Each of `members` has `pid`, `ppid`, `exe`.

    What waits on its workers isn't weight (757). With `workers` known the command is
    pytest itself, so the python at the top is its controller, and everything under that
    counts: a worker, and whatever a test started.
    At `-n 0` that leaves only what a test started. With `workers` None the command is
    anything else, so nothing says which process does the work. It is read from the
    shape: a python with one python child is waiting on it, so a script running pytest
    counts for the workers, and the python at the end of such a chain is the one working.
    A worker waiting on a test's child looks the same to this, so it can read low there.
    """
    everyone = {m.pid: m for m in members}
    pythons = {pid: m for pid, m in everyone.items() if _is_python(m.exe)}

    def one_process(pid: int) -> int:
        """The launcher, when `pid` is the interpreter it started."""
        parent = pythons.get(pythons[pid].ppid)
        return parent.pid if parent is not None and _is_venv_launcher(parent.exe) else pid

    def python_above(pid: int) -> int | None:
        """The nearest python above, through a shell that started it."""
        seen = {pid}
        above = everyone.get(everyone[pid].ppid)
        while above is not None and above.pid not in seen:
            if above.pid in pythons:
                return one_process(above.pid)
            seen.add(above.pid)
            above = everyone.get(above.ppid)
        return None

    processes = {one_process(pid) for pid in pythons}
    under: dict[int | None, list[int]] = {}
    for pid in processes:
        under.setdefault(python_above(pid), []).append(pid)
    tops = under.get(None, [])
    if len(tops) != 1:
        # None, or several started side by side, and each of those is working.
        return len(processes)
    if workers is not None:
        return len(processes) - 1
    waiting = 0
    at = tops[0]
    while len(under.get(at, ())) == 1:
        at = under[at][0]
        waiting += 1
    return len(processes) - waiting - (1 if under.get(at) else 0)


def measured_weight(job: Job) -> int:
    """What `status` says a job measures. Its `peak`, but for pytest at `-n 0`: that works in
    its own process, which `peak` leaves out."""
    return max(job.peak, 1) if job.workers == 0 and job.root_pid else job.peak


def _is_python(exe: str) -> bool:
    return PurePosixPath(exe.replace("\\", "/")).name.lower().startswith("python")


def _is_venv_launcher(exe: str) -> bool:
    """A Windows venv's `Scripts\\python.exe`, which starts the interpreter as a child.
    A POSIX venv's `bin/python` is the interpreter, so a python under it is a real one."""
    parent = PurePosixPath(exe.replace("\\", "/")).parent.name.lower()
    return _is_python(exe) and parent == "scripts"
