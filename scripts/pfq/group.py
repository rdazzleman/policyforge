"""A job's processes: one group, whatever they do to their parents (issue 734).

On Windows a job object. The command starts suspended, joins the object, and only
then runs, so nothing it spawns can get out ahead of the object. The object is set
to kill everything in it when its last handle closes, and the client holds the only
handle, so a client killed outright takes its job with it: the kernel does that
reaping, with no process of ours left to do it. Windows has no such thing as a
parent-gone leftover here: `members` is the kernel's list, not a guess from
command lines.

On POSIX a session: `members` scans `/proc`, and a killed client leaves its job for
the daemon to kill. A process that calls `setsid` itself gets out of that one; CI
runs these cases on Linux, and the queue itself runs on the one Windows machine.

`python_descendants` needs each member's parent and image, so `Member` carries them.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Member:
    pid: int
    ppid: int
    exe: str
    #: When it started, in a form only ever compared with itself: a pid is reused.
    created: float

    @property
    def shown(self) -> str:
        name = self.exe.replace("\\", "/").rsplit("/", 1)[-1]
        return f"{self.pid} {name}"


#: What a command's launcher looks like on the way up to the session.
_SHELLS = frozenset(
    {
        "bash", "sh", "dash", "zsh", "cmd", "powershell", "pwsh", "conhost", "timeout", "env",
        "mintty", "python", "python3", "pythonw", "git-bash",
    }
)  # fmt: skip


#: Where a walk up ends: what runs the machine rather than a session, whose restart
#: says nothing about who asked for a job.
_MACHINE_ROOTS = frozenset(
    {"explorer", "services", "wininit", "winlogon", "svchost", "csrss", "smss", "system",
     "init", "systemd", "launchd"}
)  # fmt: skip

#: A console's host or a terminal stands on its own: outliving what opened it says nothing
#: about the job under it.
_TERMINALS = frozenset({"conhost", "mintty", "git-bash"})

#: What runs a command and goes, by name. `_runs_and_goes` has the rest of them.
_LAUNCHERS = _SHELLS - _TERMINALS

#: A row of Git bash's `ps -l`: an optional status letter, PID, PPID, PGID, WINPID.
_MSYS_ROW = re.compile(r"^\s*[A-Z]?\s+(\d+)\s+(\d+)\s+\d+\s+(\d+)\s", re.MULTILINE)


def _stem(member: Member) -> str:
    return Path(member.exe.replace("\\", "/")).stem.lower()


def _of_git_bash(member: Member) -> bool:
    """Whether `member` is one of Git bash's own programs, the `ps.exe` being beside it.
    A member whose program can't be read (another user's, on Linux) has nothing beside it."""
    return bool(member.exe) and Path(member.exe).with_name("ps.exe").is_file()


def _runs_and_goes(member: Member) -> bool:
    """Whether `member` is there to run a command, so that its living says nothing of who
    asked. By rule for Git bash's own and not by name: `nohup`, `nice` and `stdbuf` each stay
    alive over what they run with their own parent gone, and so does whatever is next."""
    stem = _stem(member)
    return stem in _LAUNCHERS or (stem not in _TERMINALS and _of_git_bash(member))


def msys_parent_pid(listing: str, pid: int) -> int | None:
    """The Windows pid `ps -l`'s `listing` has as the parent of Windows pid `pid`."""
    rows = [tuple(map(int, row)) for row in _MSYS_ROW.findall(listing)]
    mine = next((row for row in rows if row[2] == pid), None)
    if mine is None:
        return None
    return next((row[2] for row in rows if row[0] == mine[1]), None)


def _msys_parent(member: Member, row_of: Member | None = None) -> Member | None:
    """What Git bash's own table has over `member`, or over `row_of` by the `ps` beside
    `member`. A bash that runs a script forks, and the fork execs the script's bash and
    exits, so to Windows the script's bash has a dead parent and a kill that follows
    Windows' links never reaches it. The `ps` beside it reads the same table, which still
    holds the link. Off Windows there is no such table, and a member whose program
    can't be read (another user's, on Linux) has no `ps` beside it."""
    if os.name != "nt" or not member.exe:
        return None
    ps = Path(member.exe).with_name("ps.exe")
    if not ps.is_file():
        return None
    # `stdbuf` leaves its LD_PRELOAD in the environment, and under it `ps` prints nothing.
    env = {name: value for name, value in os.environ.items() if name != "LD_PRELOAD"}
    try:
        listing = subprocess.run(
            [str(ps), "-el"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = msys_parent_pid(listing, (row_of or member).pid)
    return None if found is None else info(found)


def _parent_of(member: Member, below: Member | None = None) -> Member | None:
    """What stands over `member`, or None where the chain ends. A parent younger than its
    child is a reused pid. `below` is what `member` runs, if that is known: where Git bash
    has started a Windows program, `member` is a stand-in with no row in its table (`env`,
    a `bash` that exec'd, a fork), and the row is the program's. So the program's row says
    what is over them both. It says PPID 1 once what started it has exited."""
    parent = info(member.ppid)
    if parent is None or parent.created > member.created:
        parent = _msys_parent(member)
    if parent is None and below is not None:
        parent = _msys_parent(member, below)
    if parent is None or parent.pid == member.pid or parent.created > member.created:
        return None
    return parent


def session_of(pid: int) -> tuple[int, float]:
    """(pid, created) of the first process above `pid` that isn't a shell or a python:
    the session that asked. (0, 0) when the chain breaks first, which says nothing
    about whether the session is alive."""
    seen = {pid}
    below = None
    current = info(pid)
    while current is not None:
        parent = _parent_of(current, below)
        if parent is None or parent.pid in seen:
            return 0, 0.0
        seen.add(parent.pid)
        if _stem(parent) not in _SHELLS and not _runs_and_goes(parent):
            return parent.pid, parent.created
        below, current = current, parent
    return 0, 0.0


def callers_of(pid: int) -> list[tuple[int, float]]:
    """(pid, created) of every process alive above `pid` (product's ruling, 734/10048), up
    to one it can't read or the machine's own. Only what is alive now is recorded, so a
    fork that has already exited is passed over and not missed. The chain ends where it
    breaks, so a chain broken at the start watches nothing, and `launcher_gone` reads it."""
    found: list[tuple[int, float]] = []
    seen = {pid}
    below = None
    current = info(pid)
    while current is not None:
        parent = _parent_of(current, below)
        if parent is None or parent.pid in seen or _stem(parent) in _MACHINE_ROOTS:
            break
        seen.add(parent.pid)
        found.append((parent.pid, parent.created))
        below, current = current, parent
    return found


def launcher_gone(pid: int, callers: list[tuple[int, float]]) -> bool:
    """Whether what launched a command has already exited, by the `callers_of` it left:
    then there is nothing to watch (product's ruling, 736/10179).

    On POSIX such a chain is empty, an orphan's parent being the machine's own. On Windows
    it isn't: `... &` as a script's last line leaves a live Git bash fork over the client,
    with its own parent gone, and the table says PPID 1 of what it runs. `nohup ... &` leaves
    a live `nohup` the same way. So the mark is the top of the chain, one of `_runs_and_goes`
    with nothing over it. A shell that `docker exec` started, or a shell that is pid 1, has
    nothing over it either and says so, with a parent of 0, so it is a caller.

    Three live callers read as gone, which is one reason this refuses and doesn't kill: the
    line says what to do. A client that `docker exec` started directly, or that is pid 1,
    has an empty chain. A live shell whose opener has exited is at the top of its chain. And
    so is any chain Git bash's `ps` can't be read for.
    """
    if not callers:
        return True
    top = info(callers[-1][0])
    if top is None:
        return True
    if not _runs_and_goes(top) or top.ppid == 0:
        return False
    return _parent_of(top, info(callers[-2][0] if len(callers) > 1 else pid)) is None


def alive(pid: int, created: float) -> bool:
    """Whether the process started then is still running."""
    if not pid:
        return False
    found = info(pid)
    return found is not None and found.created == created


def resolve(command: Sequence[str]) -> list[str]:
    """`command` as this platform can start it. On Windows, Git bash used to run these
    for `heavy`: CreateProcess can't start an extensionless script, so bash does."""
    argv = list(command)
    if os.name != "nt":
        return argv
    found = shutil.which(argv[0])
    if found:
        return [found, *argv[1:]]
    path = Path(argv[0])
    if path.is_file() and not path.suffix:
        return [_bash(), path.as_posix(), *argv[1:]]
    return argv


def _bash() -> str:
    """Git's bash, where a bare `bash` can be WSL's."""
    named = os.environ.get("PFQ_BASH")
    if named:
        return named
    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    return str(git_bash) if git_bash.exists() else (shutil.which("bash") or "bash")


if sys.platform == "win32":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    _CREATE_SUSPENDED = 0x00000004
    _CREATE_NEW_PROCESS_GROUP = 0x00000200
    _KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_BASIC_ACCOUNTING = 1
    _JOB_BASIC_PROCESS_ID_LIST = 3
    _JOB_EXTENDED_LIMIT_INFORMATION = 9
    _QUERY_LIMITED = 0x1000
    _STILL_ACTIVE = 259
    _MOST_LISTED = 4096

    class _BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in "abcdef"]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _ProcessIdList(ctypes.Structure):
        _fields_ = [
            ("Assigned", wintypes.DWORD),
            ("Listed", wintypes.DWORD),
            ("Ids", ctypes.c_size_t * _MOST_LISTED),
        ]

    class _Accounting(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    class _BasicInformation(ctypes.Structure):
        _fields_ = [
            ("ExitStatus", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("AffinityMask", ctypes.c_void_p),
            ("BasePriority", ctypes.c_void_p),
            ("UniqueProcessId", ctypes.c_void_p),
            ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ]

    _kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.c_void_p] * 4))
    _kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    _ntdll.NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
    )

    def info(pid: int) -> Member | None:
        """The running process of that pid, or None. A process that has exited can
        still be opened while someone holds a handle to it, so its exit code is read."""
        handle = _kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            if code.value != _STILL_ACTIVE:
                return None
            basic = _BasicInformation()
            if _ntdll.NtQueryInformationProcess(
                handle, 0, ctypes.byref(basic), ctypes.sizeof(basic), None
            ):
                return None
            size = wintypes.DWORD(1024)
            image = ctypes.create_unicode_buffer(size.value)
            if not _kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                return None
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if not _kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            # A float as the store will hold it: a FILETIME is past 2^53, and an exact
            # int would never equal the value read back from a REAL column.
            return Member(
                pid,
                int(basic.InheritedFromUniqueProcessId or 0),
                image.value,
                float(times[0].value),
            )
        finally:
            _kernel32.CloseHandle(handle)

    class Group:
        """A command running in its own job object."""

        def __init__(self, command: Sequence[str], env: dict[str, str] | None = None):
            self._job = _kernel32.CreateJobObjectW(None, None)
            if not self._job:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = _ExtendedLimit()
            limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            if not _kernel32.SetInformationJobObject(
                self._job,
                _JOB_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            self.process = subprocess.Popen(
                resolve(command),
                env=env,
                creationflags=_CREATE_SUSPENDED | _CREATE_NEW_PROCESS_GROUP,
            )
            handle = int(self.process._handle)  # type: ignore[attr-defined]
            if not _kernel32.AssignProcessToJobObject(self._job, handle):
                error = ctypes.WinError(ctypes.get_last_error())
                self.process.kill()
                self.process.wait()
                raise error
            if _ntdll.NtResumeProcess(handle):
                self.kill()
                self.process.wait()
                raise OSError("the suspended command couldn't be resumed")
            self.pid = self.process.pid
            found = info(self.pid)
            self.created = found.created if found else 0.0

        def members(self) -> list[Member]:
            """Everything alive in the group, as the kernel lists it."""
            listed = _ProcessIdList()
            if not _kernel32.QueryInformationJobObject(
                self._job,
                _JOB_BASIC_PROCESS_ID_LIST,
                ctypes.byref(listed),
                ctypes.sizeof(listed),
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            found = (info(int(listed.Ids[at])) for at in range(listed.Listed))
            return [member for member in found if member is not None]

        def cpu_seconds(self) -> float:
            """CPU the group has used, exited members included: the kernel keeps the total."""
            used = _Accounting()
            if not _kernel32.QueryInformationJobObject(
                self._job,
                _JOB_BASIC_ACCOUNTING,
                ctypes.byref(used),
                ctypes.sizeof(used),
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return (used.TotalUserTime + used.TotalKernelTime) / 1e7

        def kill(self) -> None:
            _kernel32.TerminateJobObject(self._job, 1)

        def close(self) -> None:
            if self._job:
                _kernel32.CloseHandle(self._job)
                self._job = None

    def _spawn_flags() -> list[int]:
        """Detached and out of any job this client runs in, then, where that job forbids
        leaving it, just detached: a daemon killed with its job is started again on use."""
        detached = 0x00000008 | _CREATE_NEW_PROCESS_GROUP
        return [detached | 0x01000000, detached]

    def reap_lost(job_pid: int, created: float) -> None:
        """Nothing to do: the client's death closed the job object and killed its members."""

else:

    def info(pid: int) -> Member | None:
        """The running process of that pid, or None. A zombie has stopped running."""
        fields = _stat(pid)
        if fields is None or fields[0] == "Z":
            return None
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            exe = ""
        return Member(pid, int(fields[1]), exe, float(fields[19]))

    def _stat(pid: int) -> list[str] | None:
        """`/proc/<pid>/stat`, from the state on: a process name can hold anything."""
        try:
            text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return text.rsplit(")", 1)[1].split()

    class Group:
        """A command running as the leader of its own session."""

        def __init__(self, command: Sequence[str], env: dict[str, str] | None = None):
            self.process = subprocess.Popen(resolve(command), env=env, start_new_session=True)
            self.pid = self.process.pid
            found = info(self.pid)
            self.created = found.created if found else 0.0

        def members(self) -> list[Member]:
            """Everything alive in the session."""
            found = []
            for entry in Path("/proc").iterdir():
                if entry.name.isdigit():
                    fields = _stat(int(entry.name))
                    if fields is not None and fields[0] != "Z" and int(fields[3]) == self.pid:
                        member = info(int(entry.name))
                        if member is not None:
                            found.append(member)
            return found

        def cpu_seconds(self) -> float:
            """CPU the group has used, with what its members have waited for. A member that
            exited unwaited is gone from this, so it reads low."""
            ticks = 0
            for member in self.members():
                fields = _stat(member.pid)
                if fields is not None:
                    ticks += sum(int(fields[at]) for at in (11, 12, 13, 14))
            return ticks / os.sysconf("SC_CLK_TCK")

        def kill(self) -> None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)

        def close(self) -> None:
            pass

    def _spawn_flags() -> list[int]:
        return [0]

    def reap_lost(job_pid: int, created: float) -> None:
        """Kills the session of a job whose client died, if that is still the session."""
        if alive(job_pid, created):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(job_pid, signal.SIGKILL)


def spawn_detached(command: Sequence[str], env: dict[str, str] | None, cwd: Path) -> None:
    """Starts a process that outlives this one, reading and writing nothing, in `cwd`:
    it would otherwise hold its starter's directory open for as long as it lives."""
    for flags in _spawn_flags():
        try:
            subprocess.Popen(
                list(command),
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
                creationflags=flags,
            )
            return
        except PermissionError:
            continue
