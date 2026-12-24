"""Fail CI when the tests it skipped aren't exactly the ones it expects to (#31).

    python scripts/skip_gate.py <pytest junit xml> [tests/ci_expected_skips.txt]

CI once skipped 15 tests where a local run skipped 2, and nobody could see it:
`pytest -q` names no skip. Twelve were extras missing from the CI lock, one
of them the credential guard, so a green run covered less than it seemed to.
This compares the run's skips with a committed list and fails on any
difference, in both directions:

- **a skip not on the list** is a test CI has stopped running;
- **a listed skip that didn't happen** means the list is stale, so it would
  wave through the next real one.

**Keyed by test function and reason, never by `path:line`.** Parametrized ids
can carry a `file.py:NNN` (the printed-command test's do), and a key built on
one would fail the next edit above that line. So a skip is identified by
its test function (parameters dropped) and its reason with every `*.py:NNN`
removed, and the list gives a COUNT per key. A new skip of an existing kind
still fails, because the count rises.

**`TOOLING_DESELECTED=true`** is for a run that passed `-m "not tooling"` (#581):
the listed skips in files `tests/tooling_files.txt` names didn't run, so they
leave the expected set, and the run says how many. Every other listed skip
must still happen, and any skip not listed still fails, so a pull request's
CI checks its product tests' skips as the push runs do. It is an environment
variable, as pytest's `-m` is `PYTEST_ADDOPTS`, so CI's command line stays the
one its other legs and the public-shape script run.

**A `runner:` line is a skip that depends on what the runner is** (product's
ruling, 1155/19035): its stated reason is a property of the machine, such as
running as root, the operating system, or a filesystem that won't hold a name.
The lab runner's container runs as root and GitHub's doesn't, so the same
test skips on one and runs on the other. Either is accepted, and the log says
which. Such a line still can't skip more than its count, and its test must be
in the run: one that neither skipped nor ran fails, as the list is stale.
Every other line must skip exactly as listed.
"""

from __future__ import annotations

import os
import re
import sys

# The one input is the JUnit report pytest wrote moments earlier, in the same
# CI job or the same `check.py` run, from this repository's own tests: never
# a file from outside. `defusedxml` guards untrusted XML, and would be a new
# dependency to parse our own output, so it isn't used. If this ever reads a
# report it didn't just write, that reasoning stops holding.
# nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
import xml.etree.ElementTree as ET  # nosec B405
from collections import Counter
from pathlib import Path

DEFAULT_LIST = Path(__file__).resolve().parents[1] / "tests" / "ci_expected_skips.txt"
#: The `tooling` mark's files, as `affected_tests.py` reads them (#581).
DEFAULT_TOOLING = Path(__file__).resolve().parents[1] / "tests" / "tooling_files.txt"
DESELECTED = "TOOLING_DESELECTED"
#: The marker after a line's count for a skip that depends on the runner.
RUNNER = "runner:"
_LOCATION = re.compile(r"\S+\.py:\d+\s*")


def key(classname: str, name: str, reason: str) -> str:
    function = name.split("[", 1)[0]
    return f"{classname}::{function} | {_LOCATION.sub('', reason or '').strip()}"


def function(k: str) -> str:
    """A key's test function, `module::function`, without its reason."""
    return k.split(" | ", 1)[0]


def _cases(junit: Path):
    # Our own pytest report (see the import). semgrep honors a suppression
    # only on the offending line, so it sits there, bare.
    tree = ET.parse(junit)  # nosec B314  # nosemgrep
    for case in tree.getroot().iter("testcase"):
        skipped = [c for c in case if c.tag == "skipped" and c.get("type") != "pytest.xfail"]
        xfail = any(c.tag == "skipped" and c.get("type") == "pytest.xfail" for c in case)
        yield case, (skipped[0] if skipped else None), xfail


def skips(junit: Path) -> Counter:
    found = Counter()
    for case, skipped, _ in _cases(junit):
        if skipped is not None:
            found[
                key(case.get("classname", ""), case.get("name", ""), skipped.get("message", ""))
            ] += 1
    return found


def ran(junit: Path) -> Counter:
    """The cases that ran, passed or not, counted by test function. An xfail is
    neither a skip nor a run here."""
    found = Counter()
    for case, skipped, xfail in _cases(junit):
        if skipped is None and not xfail:
            found[function(key(case.get("classname", ""), case.get("name", ""), ""))] += 1
    return found


def _lines(listing: Path):
    for line in listing.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            count, rest = line.split(None, 1)
            rest = rest.strip()
            runner = rest.startswith(RUNNER)
            yield int(count), (rest[len(RUNNER) :].strip() if runner else rest), runner


def expected(listing: Path) -> Counter:
    want = Counter()
    for count, k, _ in _lines(listing):
        want[k] += count
    return want


def runner_dependent(listing: Path) -> set[str]:
    """The keys of the `runner:` lines: skipped or run, either is accepted."""
    return {k for _, k, runner in _lines(listing) if runner}


def tooling_files(path: Path) -> set[str]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def in_tooling(k: str, tooling: set[str]) -> bool:
    """Whether a key's test is in a listed file: its module, `tests.test_x`,
    or a class inside one, `tests.test_x.TestY`, is `tests/test_x.py`."""
    parts = k.split("::", 1)[0].split(".")
    return any("/".join(parts[:i]) + ".py" in tooling for i in range(1, len(parts) + 1))


def main(argv: list[str]) -> int:
    deselected = os.environ.get(DESELECTED) == "true"
    junit = Path(argv[1])
    listing = Path(argv[2]) if len(argv) > 2 else DEFAULT_LIST
    got, want, either = skips(junit), expected(listing), runner_dependent(listing)
    runs = ran(junit)
    if deselected:
        tooling = tooling_files(DEFAULT_TOOLING)
        left = {k: n for k, n in want.items() if in_tooling(k, tooling)}
        want = Counter({k: n for k, n in want.items() if k not in left})
        print(
            f'-m "not tooling": {sum(left.values())} expected skip(s) in tooling files'
            " didn't run, so they aren't expected"
        )
    extra = {k: got[k] - want[k] for k in got if got[k] > want[k]}
    missing = {k: want[k] - got[k] for k in want if want[k] > got[k]}
    print(
        f"{sum(got.values())} skip(s) in this run; {sum(want.values())} expected by {listing.name}"
    )
    for k in sorted(either & set(want)):
        short = missing.get(k, 0)
        took = min(short, runs[function(k)])
        runs[function(k)] -= took
        if short - took:
            missing[k] = short - took
        else:
            missing.pop(k, None)
        said = f"skipped {got[k]}" + (f", ran {took}" if took else "")
        print(f"  RUNNER-DEPENDENT  {said}  {k}")
    for k, n in sorted(extra.items()):
        print(f"  NOT EXPECTED  +{n}  {k}")
    for k, n in sorted(missing.items()):
        note = " (runner-dependent, and it didn't run either)" if k in either else ""
        print(f"  EXPECTED, DIDN'T SKIP  -{n}  {k}{note}")
    if extra or missing:
        print(
            "The skips changed. A new one is a test CI no longer runs: make it run, or add it "
            f"to {listing.name} with its reason. One that stopped skipping: remove it "
            "from the list."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
