"""pip-audit over every pin a shipped lock carries, whatever its marker (970).

`pip-audit -r <lock>` drops each line whose environment marker is false for
the interpreter it runs on (pip_audit/_dependency_source/requirement.py), so
a Linux 3.12 job audits neither `pywin32 ; sys_platform == 'win32'` nor a
pin that only an older Python resolves to: the gap the 3.10 lock's
soupsieve 2.10 sat in (product's ruling 14362, item 3). This reads the
`name==version` pins itself, markers set aside, and hands pip-audit plain
pins with `--disable-pip --no-deps`, so nothing is resolved or installed and
every line is audited. A name pinned at two versions (one per marker) is
audited at both, in separate passes, since pip-audit refuses a name twice.

It fails whole: a requirement line it cannot read as `name==version` (a URL,
`-e`, a range) is exit 2 naming the line, and so is a lock with no pins,
rather than an audit of what was left.

pip-audit exits 1 both when it finds an advisory and when it cannot finish
(a proxy refusing the advisory service, a bad requirement under
`--strict`), so its exit code alone cannot tell them apart. A pass is an
advisory only when pip-audit exited non-zero and printed its own
`Found N known vulnerabilit...` summary; any other non-zero exit is a pass
that did not finish, and the lock is NOT AUDITED, exit 2. Exit 1 means an
advisory, with every pass finished. pip-audit's own output is printed
above the line naming the lock, either way.

    python scripts/audit_locks.py requirements/runtime.txt [more locks]
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

#: A pin as uv writes it: `name==version`, then a marker after ` ; ` or the
#: line's `\` continuation. Hash lines and `# via` lines are indented.
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==([^\s;\\]+)\s*(?:;|\\|$)")
#: pip-audit's summary when it found something (pip_audit/_cli.py, 2.10.1:
#: `Found {n} known vulnerability|vulnerabilities ... in {m} package(s)`,
#: on stderr). It assumes that wording: if a later pip-audit words it
#: otherwise, an advisory reads as a pass that did not finish, which is
#: still red (exit 2), never clean.
FOUND = re.compile(r"^Found \d+ known vulnerabilit", re.MULTILINE)


class LockError(Exception):
    """A lock this can't audit whole."""


def pins(text: str, lock: str) -> list[tuple[str, str]]:
    """Every `(name, version)` the lock pins, in order, each once."""
    found: list[tuple[str, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line[0].isspace() or line.startswith("#"):
            continue
        match = PIN.match(line)
        if not match:
            raise LockError(f"{lock}:{number}: not a `name==version` pin: {line.strip()}")
        pin = (re.sub(r"[-_.]+", "-", match[1]).lower(), match[2])
        if pin not in found:
            found.append(pin)
    if not found:
        raise LockError(f"{lock}: no pins, so nothing would be audited")
    return found


def passes(found: list[tuple[str, str]]) -> list[list[str]]:
    """The k-th version of each name goes in pass k: each pass names a package once."""
    out: list[list[str]] = []
    seen: dict[str, int] = {}
    for name, version in found:
        k = seen.get(name, 0)
        seen[name] = k + 1
        if k == len(out):
            out.append([])
        out[k].append(f"{name}=={version}")
    return out


def audit(lock: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    """0 clean; 1 an advisory, every pass finished; 2 the lock can't be
    audited whole, or a pass of pip-audit did not finish."""
    name = lock.as_posix()
    try:
        groups = passes(pins(lock.read_text(encoding="utf-8"), name))
    except (OSError, LockError) as error:
        print(f"{name}: NOT AUDITED: {error}")
        return 2
    total = sum(len(group) for group in groups)
    advisory: list[int] = []
    unfinished: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for k, group in enumerate(groups, 1):
            requirements = Path(tmp) / f"pass-{k}.txt"
            requirements.write_text("\n".join(group) + "\n", encoding="utf-8")
            command = [sys.executable, "-m", "pip_audit", "--strict", "--disable-pip"]
            command += ["--no-deps", "--progress-spinner", "off", "-r", str(requirements)]
            result = run(
                command, check=False, capture_output=True, encoding="utf-8", errors="replace"
            )
            sys.stdout.write(result.stdout or "")
            sys.stderr.write(result.stderr or "")
            sys.stdout.flush()
            if result.returncode == 0:
                continue
            if FOUND.search(result.stderr or ""):
                advisory.append(k)
            else:
                unfinished.append(f"pass {k} exit {result.returncode}")
    head = f"{name}: {total} pins, every marker included, {len(groups)} pass(es)"
    if unfinished:
        found = f"; ADVISORY in pass(es) {advisory}" if advisory else ""
        print(
            f"{head}: NOT AUDITED: pip-audit did not finish ({', '.join(unfinished)}; "
            f"its output above){found}"
        )
        return 2
    if advisory:
        print(f"{head}: ADVISORY in pass(es) {advisory} (pip-audit's report above)")
        return 1
    print(f"{head}: clean")
    return 0


def main(argv: Sequence[str]) -> int:
    if not argv:
        print("usage: audit_locks.py LOCK [LOCK ...]", file=sys.stderr)
        return 2
    return max(audit(Path(lock)) for lock in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
