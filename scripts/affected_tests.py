#!/usr/bin/env python3
"""Run the tests a change affects, for carriers and readers (#291, #579).

    python scripts/affected_tests.py               the affected tests
    python scripts/affected_tests.py --list        only say what would run
    python scripts/affected_tests.py --scanners    include codebase scanners

The testing-by-role rule asks a carrier or reader for the tests a change
touches, the tests that reach the changed modules, and the must-fail arm.
This makes the selection mechanical.

**Which tests reach the changed code** comes from pytest-testmon's data,
recorded by the batch gate's full run on the tree that became the tip
(`check.py --record-selection`, 80's ruling (a) on #291). That data is a
snapshot outside git, named by the tree it was recorded on, because squash
merges give the tip a new commit but the same tree. This script copies the
newest snapshot whose tree is an ancestor's of HEAD into this worktree and
lets testmon select. Data older than the branch only selects more: a file
changed since then changes the fingerprints of the tests that ran it, and a
test the data has never seen is always selected (1d measured both on #291:
five merged fixes replayed, every failing test selected).

**testmon sees only Python.** It fingerprints code through coverage, so a
changed catalog, lock, README or config selects nothing, though tests read
them (ba and b5 on PR 303 each measured a data change that breaks a test
selecting none). So every changed file that isn't Python adds the tests
naming its path, its file name or a directory under the top level. A changed
file no test names fails the run, unless `--accept-unmapped REASON` says why.

**No usable data falls back, never to nothing.** Missing, unreadable, or
recorded on no ancestor of HEAD: it falls back to the import graph, read by
`ast` (`fallback`), and its summary line says why. An empty selection while
the branch changes Python is a failure, not a pass, whichever chose it:
testmon itself exits 0 on it (measured), and the graph selects nothing for a
`tests/conftest.py` change or a new module nothing imports yet. Tests the
data rule adds for a non-Python file in the same branch don't rescue it:
they don't test the Python.

**The import graph** is static: a test is selected when it imports a changed
module, or a `src/` or `scripts/` module that imports one, at any depth.
Imports are read anywhere in a file, a function's included; a relative one
is resolved against the file's package; importing `a.b.c` counts as reaching
`a` and `a.b` too, because Python runs their `__init__`. It does not see a
module reached by `importlib`, by a path, or in a subprocess, so it also
selects `tests/test_<stem>.py` for each changed module by name. A test file
it can't parse is selected. A test listed in `tests/tooling_files.txt` goes
through `scripts/` only: it counts a module it imports itself or a script
imports, and never one that another `src/` module imports. testmon's data,
when present, is the better answer, because it records what ran.

**CI's full suite is where the scanners run** (#579). A local run does not
include the codebase scanner pass by default; `--scanners` adds it back on
request (for a change under tests/ that edits a scanner's own target).

**Team tooling tests leave a run unless the branch touches the tooling**
(#581, #633). The test files listed in `tests/tooling_files.txt` carry the
`tooling` mark: tests of code outside `src/policyforge/`, the principle the
list states. A branch runs with `-m "not tooling"` unless it changes
something under `scripts/` or `.github/`, `pyproject.toml`, the list itself
or a listed file, a `src/` module that a listed file imports, itself or
through `scripts/`, so a file listed by mistake can't hide a product change
from its own test (product's rulings on #581, #731: `src/`'s own imports are
not a listed file's reach, or nearly any two PRs can complete a path to
nearly any module), or a non-Python file
that a listed file names by its path, or by its file name when no other
tracked file has that name, so a lock or formula change runs the tooling
tests covering it (#633; a middle directory's name, or a `README.md` or
`controls.json` that many directories hold, is a word, not a read). Without the mark the
summary names each cause. With it, every run and the count take `-m`, and
the summary prints `tooling deselected: N files` and names them: the listed
files testmon selected, and those the data rule or `--scanners` named. The
import graph never selects one with the mark on, because a listed file it
reaches is a cause. CI's pull-request run asks the same question with
`--tooling-check`: the same rule, the same list. The marked files run in
full on CI's push runs (the gate batch, the train) and at cut time.

**Workers:** `-n <workers>`, `check.py`'s own default and validator, so the
two cannot differ: `min(6, os.cpu_count())`, or `--workers N|auto` (#556).

**Over 500 tests** (#579): a selection over `LIMIT` tests is refused, and the
`pfq` command to run instead is printed, carrying the arguments given plus
`--over-500`. `--over-500` is how a run says it is inside the queue, so the
printed command passes it. The count is pytest's own
collection; a collection that fails stops the run rather than counting less.

CI on a pull request runs the full suite, less the `tooling` mark unless
the PR changes a tooling path; the push runs (the gate batch, the train) run
all of it. Name what this printed in your verdict.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

# `check.py`'s worker rule, so the gate and this script cannot differ (#556).
from check import _workers_arg, default_workers

REPO_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = Path(r"C:\policyforge-local\testmon")
DATA = ".testmondata"
#: How many ancestors, newest first, are searched for a snapshot.
DEPTH = 300
#: A codebase scanner reads the tree's files rather than importing what it
#: checks, so import- or coverage-based selection can't see it. `_source.` is the
#: shared index of the package's source, which some of them now read and walk nothing.
_SCANNER = re.compile(r"ast\.parse|ast\.walk|rglob\(|ls-files|\b_source\.")
#: Over this many selected tests, a run goes through `pfq` (#579).
LIMIT = 500
#: The `tooling` mark's files, one place for this script and its test (#581).
TOOLING_LIST = "tests/tooling_files.txt"
#: A change to these runs the tooling tests: `scripts/` holds `check.py`,
#: `release.py` and the rest; `.github/` the workflows (#581).
TOOLING_DIRS = ("scripts/", ".github/")
TOOLING_PATHS = frozenset({"pyproject.toml", TOOLING_LIST})


def tooling_files(root: Path) -> set[str]:
    """The test files `TOOLING_LIST` names, or empty when there is no list."""
    path = root / TOOLING_LIST
    if not path.is_file():
        return set()
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def tooling_reasons(root: Path, files: list[str], tooling: set[str]) -> list[str]:
    """Why a branch keeps the tooling tests, one line per cause; none means
    `-m "not tooling"`. A changed tooling path is one. Failing that, a
    changed `src/` module that a listed file imports, directly or through
    `scripts/` as `fallback` reads it, is one, naming the listed file
    (product's ruling on #581), so a file listed by mistake can't hide a
    product change from its own test. Failing that or alongside it, a changed
    non-Python file that a listed file reads is one, so a lock or formula
    change runs the tooling tests that read it (#633). A listed test reads
    the file when its text names the file's path, or its file name when no
    other tracked file (`git ls-files`) carries that name; a middle
    directory's name is not a read (product's rulings on #633): every test
    says `policyforge`, so `.claude/skills/policyforge/SKILL.md` would keep
    all of them, and a test writing a `controls.json` fixture in a temp repo
    names a word every catalog shares. The graph is read only when no path
    already decided it, once for the branch and then per module for the
    names; the tracked files once; the tests' text, once per changed
    non-Python file."""
    paths = [f for f in files if touches_tooling([f], tooling)]
    if paths:
        return ["tooling paths changed: " + ", ".join(paths)]
    reasons: list[str] = []
    modules = [f for f in files if f.startswith("src/") and f.endswith(".py")]
    if modules and tooling and (tooling & set(fallback(root, modules))):
        reasons.extend(
            f"changed module {f} is imported by listed {t}"
            for f in modules
            for t in sorted(tooling & set(fallback(root, [f])))
        )
    data_files = [f for f in files if not f.endswith(".py")]
    if data_files and tooling:
        tracked = tracked_files(root)
        named = Counter(path.rpartition("/")[2] for path in tracked)
        for f in data_files:
            others = named[f.rpartition("/")[2]] - (f in tracked)
            read = data_tests(root, [f], directories=False, file_name=not others)[0]
            reasons.extend(
                f"changed {f} is read by listed {t}" for t in sorted(tooling & set(read))
            )
    return reasons


def tracked_files(root: Path) -> set[str]:
    """Every path `git ls-files` tracks, `/`-separated."""
    return {path for path in _git("ls-files", "-z", root=root).split("\0") if path}


def tooling_check(root: Path, base: str) -> int:
    """CI's half of the mark (#581): print `deselect=true` when
    `tooling_reasons` finds no cause and `deselect=false` when it finds one,
    one line for ci.yml to append to `$GITHUB_OUTPUT`; the causes, or that
    there were none, go to stderr, for the job's log. Untracked files count
    as changes here too, which can only select more."""
    reasons = tooling_reasons(root, changed(root, base), tooling_files(root))
    for line in reasons:
        print(line, file=sys.stderr)
    if not reasons:
        print(
            "no tooling path changed, and no listed file imports a changed module:"
            ' pytest gets -m "not tooling"',
            file=sys.stderr,
        )
    print(f"deselect={'false' if reasons else 'true'}")
    return 0


def touches_tooling(files: list[str], tooling: set[str]) -> bool:
    """Whether a changed path (repo-relative, `/`-separated, as `changed`
    gives them) is tooling: by directory, or by exact path, never by a
    file's name alone (`src/policyforge/content/check.py` is not)."""
    return any(f.startswith(TOOLING_DIRS) or f in TOOLING_PATHS or f in tooling for f in files)


def module_imports(path: Path, package: str | None = None) -> set[str] | None:
    """The modules `path` imports, anywhere in it, or None when it can't be
    parsed. A relative import resolves against `package`, the file's own;
    without one it is skipped, never read as a top-level name. `from m import
    n` gives `m` and `m.n`, since `n` may be a submodule."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except (SyntaxError, ValueError, OSError):
        return None
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".") if package else []
                if node.level > len(parts):
                    continue
                base = ".".join(parts[: len(parts) - node.level + 1])
                mod = f"{base}.{node.module}" if node.module else base
            else:
                mod = node.module
            imports.add(mod)
            imports.update(f"{mod}.{alias.name}" for alias in node.names)
    return imports


def _reaches(imports: set[str], targets: set[str]) -> bool:
    """Importing `a.b.c` runs `a` and `a.b` first, so every prefix counts."""
    for name in imports:
        parts = name.split(".")
        if any(".".join(parts[:i]) in targets for i in range(1, len(parts) + 1)):
            return True
    return False


def _src_module(rel: str) -> tuple[str, str]:
    """(dotted name, package) of a `src/` file."""
    dotted = rel[len("src/") : -len(".py")].replace("/", ".")
    if dotted.endswith(".__init__"):
        dotted = dotted.removesuffix(".__init__")
        return dotted, dotted
    return dotted, dotted.rpartition(".")[0]


def _git(*args: str, root: Path) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return done.stdout


def scanners(root: Path) -> list[str]:
    """Every test file that scans the codebase, sorted."""
    found = sorted(
        f"tests/{path.name}"
        for path in (root / "tests").glob("test_*.py")
        if _SCANNER.search(path.read_text(encoding="utf-8", errors="replace"))
    )
    if not found:
        raise SystemExit(
            "affected_tests: no scanner found under tests/; the pattern stopped matching"
        )
    return found


def snapshot_for(root: Path, snapshots: Path, depth: int = DEPTH) -> tuple[Path, str] | None:
    """The snapshot recorded on the newest ancestor's tree, and that
    ancestor's commit, or None.

    Every ancestor, not only first parents (issue 311): a carry branch keeps
    ag's commit as its first parent and merges the tip in as the second, so a
    first-parent walk followed ag's old side and never reached the tip's
    snapshot. `git log` lists ancestors newest first by commit date, so the
    first match is the newest snapshot on either side of a merge."""
    if not snapshots.is_dir():
        return None
    have = {path.name[: -len(DATA)]: path for path in snapshots.glob(f"*{DATA}")}
    if not have:
        return None
    lines = _git("log", f"-{depth}", "--format=%H %T", "HEAD", root=root)
    for line in lines.splitlines():
        commit, tree = line.split()
        if tree in have:
            return have[tree], commit
    return None


def readable(path: Path) -> bool:
    """Whether `path` is a testmon database with recorded tests in it."""
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        return db.execute("select count(*) from test_execution").fetchone()[0] > 0
    except sqlite3.Error:
        return False
    finally:
        db.close()


def changed(root: Path, base: str) -> list[str]:
    """Files this branch changes against its merge-base with `base`, plus any
    uncommitted change and any untracked file (a new test not yet added is
    still a change; ba on PR 303)."""
    try:
        _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", root=root)
    except subprocess.CalledProcessError:
        raise SystemExit(
            f"affected_tests: no ref {base!r} here. Fetch the train, or pass --base <ref>."
        ) from None
    point = _git("merge-base", base, "HEAD", root=root).strip()
    names = set(_git("diff", "--name-only", point, root=root).split())
    names |= set(_git("ls-files", "--others", "--exclude-standard", root=root).split())
    return sorted(names)


#: Changed files no test is expected to name: release notes and this
#: repository's own housekeeping.
_UNTESTED = re.compile(r"^(changelog\.d/|\.gitignore$|\.gitattributes$)")


def data_tests(
    root: Path, files: list[str], *, directories: bool = True, file_name: bool = True
) -> tuple[list[str], list[str]]:
    """The tests that name each changed file that isn't Python, and the files
    no test names.

    testmon sees only what coverage sees, which is Python: a changed catalog,
    README or config selects nothing, though tests read them (ba on PR 303:
    one control dropped from ARC-AMPE fails 3 of `test_catalog_readme_counts`'
    8, and testmon selected 0). So such a file adds every test file whose text
    names its path, its file name, or a directory under the top level (a test
    that globs `data/frameworks` names `frameworks`). Selecting too much costs
    time; selecting nothing for a data change is the failure this exists for.
    `directories=False` drops the last of those and `file_name=False` the
    file name, for `tooling_reasons` (#633)."""
    corpus = {
        f"tests/{path.name}": path.read_text(encoding="utf-8", errors="replace")
        for path in (root / "tests").glob("test_*.py")
    }
    tests: set[str] = set()
    unmapped: list[str] = []
    for f in files:
        if f.endswith(".py") or _UNTESTED.match(f):
            continue
        parts = f.split("/")
        names = {
            f,
            *(parts[-1:] if file_name else ()),
            *(parts[1:-1] if directories else ()),
        }
        hits = {name for name, text in corpus.items() if any(n in text for n in names)}
        tests |= hits
        if not hits:
            unmapped.append(f)
    return sorted(tests), unmapped


def fallback(root: Path, files: list[str]) -> list[str]:
    """The targeted set by the import graph (the module docstring says what
    it sees and doesn't): the changed test files, `tests/test_<stem>.py` for
    each changed module, and every test file that imports a changed module
    directly or through `src/` or `scripts/`, except that a listed test goes
    through `scripts/` only (#731): a path through `src/` is an accident of
    how the product's modules import each other, and it would make the mark's
    answer depend on them. The tests naming changed non-Python files are added
    by `main`, whichever way the rest is chosen."""
    tests: set[str] = {
        f for f in files if re.fullmatch(r"tests/test_[^/]*\.py", f) and (root / f).exists()
    }
    target_modules: set[str] = set()

    for f in files:
        if f.startswith("src/") and f.endswith(".py"):
            target_modules.add(_src_module(f)[0])
            stem = Path(f).stem
            if stem != "__init__":
                candidate = f"tests/test_{stem}.py"
                if (root / candidate).exists():
                    tests.add(candidate)
        elif f.startswith("scripts/") and f.endswith(".py"):
            # A package's file (`scripts/release/plan.py`) is reached through
            # the package, which is what its importers name.
            stem = f.split("/")[1].removesuffix(".py")
            target_modules.add(stem)
            target_modules.add(f"scripts.{stem}")
            candidate = f"tests/test_{stem}.py"
            if (root / candidate).exists():
                tests.add(candidate)

    if not target_modules:
        return sorted(tests)

    # Each src/ and scripts/ file: the names it would add, and what it imports.
    product: list[tuple[set[str], set[str]]] = []
    for p in sorted((root / "src").rglob("*.py")):
        dotted, package = _src_module(p.relative_to(root).as_posix())
        product.append(({dotted}, module_imports(p, package) or set()))
    tools: list[tuple[set[str], set[str]]] = []
    for p in sorted((root / "scripts").glob("*.py")):
        tools.append(({p.stem, f"scripts.{p.stem}"}, module_imports(p) or set()))
    # A package under scripts/ (`release`, `pfq`) imports what any of its
    # modules does.
    for init in sorted((root / "scripts").glob("*/__init__.py")):
        pkg = init.parent.name
        imports = set().union(*(module_imports(p, pkg) or set() for p in init.parent.glob("*.py")))
        tools.append(({pkg, f"scripts.{pkg}"}, imports))

    through_tools = _grown(target_modules, tools)
    through_all = _grown(target_modules, product + tools)
    listed = tooling_files(root)

    for p in sorted((root / "tests").glob("test_*.py")):
        rel = f"tests/{p.name}"
        imports = module_imports(p)
        if imports is None or _reaches(imports, through_tools if rel in listed else through_all):
            tests.add(rel)

    return sorted(tests)


def _grown(targets: set[str], code: list[tuple[set[str], set[str]]]) -> set[str]:
    """`targets`, plus the names of every file in `code` that imports one, at
    any depth."""
    grown = set(targets)
    grew = True
    while grew:
        grew = False
        for names, imports in code:
            if not names <= grown and _reaches(imports, grown):
                grown |= names
                grew = True
    return grown


def _pytest(*args: str, root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def count_tests(root: Path, files: list[str], mark: tuple[str, ...] = ()) -> int:
    """The number of test items in `files`, collected by pytest with `mark`."""
    if not files:
        return 0
    done = _pytest("-q", "--co", *mark, "-p", "no:testmon", *files, root=root)
    if done.returncode not in (0, 5):
        raise SystemExit(f"affected_tests: counting the selection failed:\n{done.stdout[-2000:]}")
    return sum("::" in line for line in done.stdout.splitlines())


def selected(root: Path, mark: tuple[str, ...] = ()) -> list[str]:
    """The test ids testmon would run here, from its data in this worktree."""
    done = _pytest("-q", "--co", *mark, "--testmon", "tests/", root=root)
    if done.returncode not in (0, 5):
        raise SystemExit(f"affected_tests: testmon's collection failed:\n{done.stdout[-2000:]}")
    return [line for line in done.stdout.splitlines() if "::" in line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base", default="fj/release/1.8", help="the branch this one targets")
    parser.add_argument("--snapshots", type=Path, default=SNAPSHOTS)
    parser.add_argument("--list", action="store_true", help="say what would run; run nothing")
    parser.add_argument(
        "--fallback", action="store_true", help="ignore testmon data: the import graph"
    )
    parser.add_argument(
        "--scanners",
        action="store_true",
        help="include the codebase scanner test files (CI runs the full suite)",
    )
    parser.add_argument(
        "--workers",
        type=_workers_arg,
        default=None,
        metavar="N|auto",
        help=f"pytest's -n (default {default_workers()}, check.py's)",
    )
    parser.add_argument(
        "--over-500",
        action="store_true",
        help=f"run although over {LIMIT} tests are selected: say so only inside pfq",
    )
    parser.add_argument(
        "--accept-unmapped",
        metavar="REASON",
        help="carry on although a changed non-Python file is named by no test, saying why",
    )
    parser.add_argument(
        "--tooling-check",
        action="store_true",
        help="print deselect=true|false for CI (whether to pass -m 'not tooling'); run nothing",
    )
    args = parser.parse_args(argv)
    root = REPO_ROOT
    if args.tooling_check:
        return tooling_check(root, args.base)
    # coverage's default core on 3.14 is sysmon, which warns that it can't
    # record the per-test contexts testmon attributes by (ba on PR 303).
    os.environ.setdefault("COVERAGE_CORE", "ctrace")

    workers = args.workers if args.workers is not None else default_workers()
    files = changed(root, args.base)
    python_changed = any(f.endswith(".py") for f in files)
    scan = scanners(root) if args.scanners else []
    data, unmapped = data_tests(root, files)
    tooling = tooling_files(root)
    reasons = tooling_reasons(root, files, tooling)
    mark: tuple[str, ...] = () if reasons else ("-m", "not tooling")
    # Listed files a selection loses to the mark, named in the summary.
    dropped: list[str] = []
    if unmapped and not args.accept_unmapped:
        print("affected_tests: no test names these changed files, so nothing would test them:")
        for f in unmapped:
            print(f"  {f}")
        print("Name the tests that read them and run those, or --accept-unmapped REASON.")
        return 1

    found = None if args.fallback else snapshot_for(root, args.snapshots)
    usable = found is not None and readable(found[0])

    if usable:
        snapshot, commit = found
        shutil.copyfile(snapshot, root / DATA)
        # Collected without the mark, and the listed files' ids taken out,
        # so the summary can name them; the run passes the mark, which drops
        # the same ids, since test_tooling_mark holds the marked set equal
        # to the list.
        chosen = selected(root)
        if mark:
            dropped = sorted({c.split("::")[0] for c in chosen} & tooling)
            chosen = [c for c in chosen if c.split("::")[0] not in tooling]
        source = f"testmon data recorded on {commit[:8]} ({snapshot.name[:12]})"
        if not chosen and python_changed:
            print(f"affected_tests: {source} selects NOTHING, and the branch changes Python.")
            if dropped:
                print(f'Only tooling tests run it, left out by -m "not tooling": {dropped}')
            print("An empty selection isn't a pass. Run the targeted set by hand: --fallback")
            return 1
        chosen_files = sorted({c.split("::")[0] for c in chosen})
        source_kind = "testmon"
        run = ["--testmon", "tests/"] if chosen else []
    else:
        why = (
            "--fallback given"
            if args.fallback
            else "no snapshot recorded on an ancestor of HEAD"
            if found is None
            else f"{found[0]} is unreadable or empty"
        )
        # With the mark on, this holds no listed file: one the graph
        # reaches would have been a cause in `tooling_reasons`.
        chosen = fallback(root, files)
        if not chosen and python_changed:
            print(
                "affected_tests: the import graph selects NOTHING, and the branch changes Python."
            )
            print("An empty selection isn't a pass. Name the tests that cover it and run those.")
            return 1
        chosen_files = chosen
        source_kind = f"import-graph ({why})"
        run = chosen

    if mark:
        dropped = sorted(set(dropped) | (tooling & (set(data) | set(scan))))
        data = [f for f in data if f not in tooling]
        scan = [f for f in scan if f not in tooling]
        print('tooling: deselected (-m "not tooling"), the branch touches no tooling')
        print(f"tooling deselected: {len(dropped)} files" + "".join(f"\n  {f}" for f in dropped))
    else:
        print("tooling: diff touches tooling, passing no -m")
        for line in reasons:
            print(f"  {line}")
    print(f"workers: {workers}")
    print(f"affected: {len(chosen_files)} test files from {source_kind}")
    if data:
        print(f"data: {len(data)} test files name the changed non-Python files")
    if unmapped:
        print(f"UNMAPPED, accepted ({args.accept_unmapped}): {', '.join(unmapped)}")
    if args.scanners:
        print(f"scanners: {len(scan)} files (--scanners requested)")

    all_files = sorted(set(chosen_files) | set(data) | set(scan))
    if args.list:
        for item in [*chosen, *data, *scan] if usable else all_files:
            print(f"  {item}")
        return 0

    if not all_files and not run:
        return 0

    if usable:
        extra_files = sorted((set(data) | set(scan)) - set(chosen_files))
        total_tests = len(chosen) + count_tests(root, extra_files, mark)
    else:
        total_tests = count_tests(root, all_files, mark)
    if total_tests > LIMIT and not args.over_500:
        given = sys.argv[1:] if argv is None else argv
        print(f"affected_tests: refusing to run {total_tests} tests (> {LIMIT}) outside pfq.")
        print("Run it through pfq, passing --over-500 to say it is inside:")
        print(
            "  pfq run --owner <handle> --label affected --class cpu --cores 4 -- "
            "python scripts/affected_tests.py " + shlex.join([*given, "--over-500"])
        )
        return 1

    status = 0
    if usable:
        if run:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-rs", "-n", workers, *mark, *run],
                cwd=root,
            )
            status = status or done.returncode
        unselected = sorted((set(scan) | set(data)) - set(chosen_files))
        if unselected:
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-rs",
                    "-n",
                    workers,
                    *mark,
                    "-p",
                    "no:testmon",
                    *unselected,
                ],
                cwd=root,
            )
            status = status or done.returncode
    else:
        if all_files:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-rs", "-n", workers, *mark, *all_files],
                cwd=root,
            )
            status = status or done.returncode

    return status


if __name__ == "__main__":
    raise SystemExit(main())
