"""The steps that write the release commit: the train's tree, the changelog,
the version, the install pins and the commands doc.
"""

from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import changelog_fragments
import release_check

from .engine import COMMANDS_DOC, TRAIN_PREFIX, Check, Context
from .forge import _release_pr, _server_answer, _versions

#: What steps 5 and 6 and commands-doc write. A dirty tree made only of
#: these is an interrupted cut, and clean-tree says how to put it back.
CUT_PATHS = (
    "CHANGELOG.md",
    "changelog.d/",
    "docs/commands.md",
    "pyproject.toml",
    "server.json",
    "src/policyforge/__init__.py",
)

#: The MCP registry's description of the server, at the public snapshot's
#: root. It names the release twice: its own `version` and its PyPI
#: package's. The bump moves both with the other two.
SERVER_JSON = "server.json"


def _server_versions(ctx: Context) -> list[str]:
    """`server.json`'s `version` and each package's, in that order, or
    `["?"]` when the file is missing or isn't the shape the bump writes."""
    try:
        data = json.loads((ctx.root / SERVER_JSON).read_text(encoding="utf-8"))
        return [data["version"], *(package["version"] for package in data["packages"])]
    except (OSError, ValueError, KeyError, TypeError):
        return ["?"]


def _dirty_paths(ctx: Context) -> list[str]:
    """Paths `git status --porcelain` names, read unstripped: its first column
    is significant, and `ctx.git` strips the output."""
    out = ctx.run(["git", "-C", str(ctx.root), "status", "--porcelain"]).stdout or ""
    return [line[3:] for line in out.splitlines() if line.strip()]


def _train_branches(ctx: Context) -> tuple[str, ...]:
    """The names this version's train may have, as `train-final` already reads
    them (#109): `release/X.Y.Z`, and for X.Y.0 also `release/X.Y`, the name the
    1.7 train had. A patch release has only its own name, so 1.7.1 never cuts
    from `release/1.7`."""
    full = f"{TRAIN_PREFIX}{ctx.version}"
    if ctx.version.endswith(".0"):
        return (full, f"{TRAIN_PREFIX}{ctx.version[:-2]}")
    return (full,)


def _train_tips(ctx: Context, branches: tuple[str, ...]) -> tuple[dict[str, str], Check | None]:
    """{name: tip} for each train name the server holds, or a refusal: a name
    the server didn't ANSWER for (it may exist at another commit, ba on #168),
    or both names present at different commits."""
    answers = {b: _server_answer(ctx, b) for b in branches}
    unanswered = [b for b, (answered, _) in answers.items() if not answered]
    if unanswered:
        return {}, Check(
            False,
            [f'the server didn\'t answer for {", ".join(unanswered)}: no answer is not "absent"'],
        )
    tips = {b: tip for b, (_, tip) in answers.items() if tip}
    if len(set(tips.values())) > 1:
        named = " and ".join(f"{b} at {t[:12]}" for b, t in tips.items())
        return {}, Check(False, [f"ambiguous train on server: {named}"])
    return tips, None


def _train_tree(ctx: Context) -> Check:
    # THIS version's train, not any train (policyforge-b5 on #348): with a
    # prefix test, `release.py 1.7.0` on a release/1.6.1 checkout passed
    # here and cut 1.7.0 from 1.6.1's code, and notes-measured, reading
    # release/1.7.0's tip, could not see it. The names are exact (#109).
    branches = _train_branches(ctx)
    branch = ctx.git("rev-parse", "--abbrev-ref", "HEAD")
    head = ctx.git("rev-parse", "HEAD")
    valid_tips, refused = _train_tips(ctx, branches)
    if refused:
        return refused

    train = branch if branch in branches else branches[0]
    remote = valid_tips.get(train, "")
    cut = _release_pr(ctx).get("headRefOid", "")
    dirty = _dirty_paths(ctx)

    ok = branch in branches and head in {remote, cut} - {""} and not dirty
    expected_branches = " or ".join(repr(b) for b in branches)
    measured = [
        f"branch {branch!r} (must be {expected_branches})",
        f"HEAD {head[:12]}: origin/{train} ON THE SERVER {remote[:12] or '-'}, "
        f"release PR head {cut[:12] or '-'} (must be one)",
        f"uncommitted changes: {len(dirty)} (must be 0)",
    ]
    if dirty and all(path.startswith(CUT_PATHS) for path in dirty):
        # Those steps wrote these and the run stopped before release-pr
        # committed them (a failed postcondition, a failed commit, Ctrl-C).
        # Said, not done: discarding a working tree is the operator's call.
        measured.append(
            "these are only the cut's own files, from an interrupted run; to start "
            "the cut again: git restore --source=HEAD --staged --worktree -- " + " ".join(CUT_PATHS)
        )
    return Check(ok, measured)


def _fragments_ready(ctx: Context) -> Check:
    found = changelog_fragments.fragments(ctx.root / "changelog.d")
    problems = changelog_fragments.check(ctx.root / "changelog.d")
    return Check(
        bool(found) and not problems,
        [
            f"fragments: {len(found)} (must be > 0)",
            f"fragment problems: {len(problems)} (must be 0)",
        ],
    )


def _changelog_cut(ctx: Context) -> Check:
    left = changelog_fragments.fragments(ctx.root / "changelog.d")
    text = (ctx.root / "CHANGELOG.md").read_text(encoding="utf-8")
    has = f"\n## {ctx.version}\n" in "\n" + text
    return Check(
        has and not left,
        [f"`## {ctx.version}` in CHANGELOG.md: {has}", f"fragments left: {len(left)}"],
    )


def _rehearsed(ctx: Context) -> Check:
    """The tree's tests pass once it is cut (#120). #118's test read a fragment
    by name, passed on every train gate, and failed only on the release PR,
    the first tree without fragments. So before the cut assembles them, the
    same cut is rehearsed on HEAD in a throwaway worktree and the suite runs
    there (`scripts/cut_rehearsal.py`; a pass is remembered per tree)."""
    if ctx.rehearse is None:
        return Check(False, ["cut rehearsal: NOT RUN (this context has no rehearse)"])
    return ctx.rehearse(ctx.version, ctx.root)


def _real_rehearse(version: str, root: Path) -> Check:
    import cut_rehearsal

    lines: list[str] = []
    ok = cut_rehearsal.rehearse(version, root=root, out=lines.append)
    said = [line for text in lines for line in text.splitlines() if line.startswith("cut ")]
    return Check(ok, said[-6:] or ["cut rehearsal: said nothing"])


def _assemble(ctx: Context) -> None:
    changelog_fragments.main(["--version", ctx.version])


def _bump_ready(ctx: Context) -> Check:
    a, b = _versions(ctx)
    served = _server_versions(ctx)
    return Check(
        a == b and set(served) == {a},
        [
            f"pyproject {a} / __version__ {b} / {SERVER_JSON} {' '.join(served)} "
            "(must agree before bumping)"
        ],
    )


def _bumped(ctx: Context) -> Check:
    a, b = _versions(ctx)
    served = _server_versions(ctx)
    return Check(
        a == b == ctx.version and set(served) == {ctx.version},
        [
            f"pyproject {a} / __version__ {b} / {SERVER_JSON} {' '.join(served)} "
            f"(must all be {ctx.version})"
        ],
    )


def _bump(ctx: Context) -> None:
    for path, pattern in (
        (ctx.root / "pyproject.toml", r'^(version = ")[^"]+(")'),
        (ctx.root / "src" / "policyforge" / "__init__.py", r'^(__version__ = ")[^"]+(")'),
    ):
        text = path.read_text(encoding="utf-8")
        path.write_text(
            re.sub(pattern, rf"\g<1>{ctx.version}\g<2>", text, count=1, flags=re.M),
            encoding="utf-8",
            newline="\n",
        )
    # Rewritten whole, in the layout `tests/test_server_json.py` holds the
    # committed file to, so the bump's diff is the version lines alone.
    path = ctx.root / SERVER_JSON
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = ctx.version
    for package in data["packages"]:
        package["version"] = ctx.version
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


# --- the install pins (#413) --------------------------------------------------
#
# README tells a user without Homebrew to run
# `pipx install git+https://github.com/<owner>/policyforge@vX.Y.Z`. The 1.6.1
# cut moved nothing there, so the released README installed 1.6.0 (5b; 80's
# ruling on #413: the pins stay, and the cut moves them). The population is
# DERIVED, every pin in every tracked text file, and CLASSIFIED rather than
# filtered, so a pin in a new file is rewritten or refused, never skipped:
#
#     instruction   INSTALL_DOCS      rewritten to this release
#     history       CHANGELOG.md      what a past release said; never touched
#     test          under tests/      fixtures; never touched
#     unclassified  anywhere else     REFUSED, naming the file
#
# **Instructions are declared, not inferred** (policyforge-b5 on #430). A
# pin elsewhere may be a record, not a command: "epoch 24 installed
# ...@v1.6.0" in docs/measurements/epochs.md must not become the new release, and a
# conserved count cannot see that over-replacement (#252's shape). So a
# pin outside these files stops the cut until someone says which it is.

#: The files whose pins ARE install instructions (80's sweep on #413).
INSTALL_DOCS = frozenset({"README.md"})

#: A pin of `<owner>/policyforge` at a release, as an install command writes
#: it. The owner is captured so a pin naming the redirect's old owner is
#: refused rather than moved (CLAUDE.md: a redirect is not a reference).
#:
#: **Case-insensitive** (policyforge-ba on #430): GitHub resolves
#: `rdazzleman/PolicyForge` as this repository, so a case-sensitive match
#: skipped a pin that installs. The `v` is captured apart, because a tag
#: IS case-sensitive: `@V1.6.0` names no tag, and is refused, not moved.
#:
#: The version includes a pre-release suffix (`1.7.0rc1`, `1.7.0-rc.1`), so
#: one is rewritten whole rather than skipped or half-moved (policyforge-b5
#: on #430). It ends on a letter or digit, so a sentence's full stop after
#: the pin is not part of it.
_PIN_RE = re.compile(
    r"([A-Za-z0-9_.-]+)/policyforge(?:\.git)?@(v)"
    r"(\d+\.\d+\.\d+(?:-?[A-Za-z](?:[0-9A-Za-z.]*[0-9A-Za-z])?)?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
#: The same shape for `git grep -E`, which finds the lines `_PIN_RE` reads.
_PIN_ERE = r"[A-Za-z0-9_.-]+/policyforge(\.git)?@v[0-9]+\.[0-9]+\.[0-9]+"


@dataclass(frozen=True)
class Pin:
    path: str
    line: int
    owner: str
    version: str
    #: The tag's `v` as written; `V` names no tag (git tags are case-sensitive).
    marker: str = "v"

    @property
    def kind(self) -> str:
        if self.path == "CHANGELOG.md":
            return "history"
        if self.path.startswith("tests/"):
            return "test"
        if self.path in INSTALL_DOCS:
            return "instruction"
        return "unclassified"

    @property
    def canonical(self) -> bool:
        return f"{self.owner}/policyforge".lower() == release_check.REPOSITORY.lower()

    def __str__(self) -> str:
        return f"{self.path}:{self.line} {self.owner}/policyforge@v{self.version}"


def _pins(ctx: Context, at: str = "") -> list[Pin] | None:
    """Every pin in every tracked text file, in the working tree or at `at`
    (a commit). None when `git grep` fails: no answer is not zero pins."""
    argv = ["git", "-C", str(ctx.root), "grep", "-n", "-I", "-i", "-E", _PIN_ERE]
    if at:
        argv.append(at)
    out = ctx.run(argv)
    if out.returncode not in (0, 1):  # 1 is "no match"; anything else, no answer
        return None
    found = []
    for row in (out.stdout or "").splitlines():
        if at:
            row = row[len(at) + 1 :]  # `HEAD:path:line:text`
        path, number, text = row.split(":", 2)
        for match in _PIN_RE.finditer(text):
            found.append(Pin(path, int(number), match.group(1), match.group(3), match.group(2)))
    return found


def _pin_lines(pins: list[Pin]) -> list[str]:
    by_kind = {
        kind: [p for p in pins if p.kind == kind]
        for kind in ("instruction", "history", "test", "unclassified")
    }
    return [f"install pins: {', '.join(f'{k} {len(v)}' for k, v in by_kind.items())}"]


def _pins_ready(ctx: Context) -> Check:
    pins = _pins(ctx)
    if pins is None:
        return Check(False, ["git grep failed, so the pins are unknown (not zero)"])
    instructions = [p for p in pins if p.kind == "instruction"]
    foreign = [p for p in instructions if not p.canonical]
    untagged = [p for p in instructions if p.marker != "v"]
    unclassified = [p for p in pins if p.kind == "unclassified"]
    ctx.notes["pins"] = str(len(instructions))
    return Check(
        not foreign and not untagged and not unclassified,
        [
            *_pin_lines(pins),
            *(f"names another owner, rewrite it by hand first: {p}" for p in foreign),
            *(
                f"`@V` names no tag (tags are case-sensitive), fix it by hand: {p}"
                for p in untagged
            ),
            *(
                f"a pin outside INSTALL_DOCS, instruction or record? Declare the file, "
                f"or keep it out of the tree: {p}"
                for p in unclassified
            ),
        ],
    )


def _pins_current(ctx: Context) -> Check:
    pins = _pins(ctx)
    if pins is None:
        return Check(False, ["git grep failed, so the pins are unknown (not current)"])
    instructions = [p for p in pins if p.kind == "instruction"]
    stale = [p for p in instructions if p.version != ctx.version or not p.canonical]
    # Conservation: the step moves pins, it never loses one. Known only after
    # the gate has counted them in this run.
    before = ctx.notes.get("pins")
    kept = before is None or int(before) == len(instructions)
    return Check(
        not stale and kept,
        [
            *_pin_lines(pins),
            *(f"not at v{ctx.version}: {p}" for p in stale),
            *([] if kept else [f"instruction pins {before} before, {len(instructions)} after"]),
        ],
    )


def _repin(ctx: Context) -> None:
    pins = _pins(ctx) or []
    for path in sorted({p.path for p in pins if p.kind == "instruction" and p.canonical}):
        file = ctx.root / path
        text = file.read_text(encoding="utf-8")
        text = _PIN_RE.sub(
            lambda m: (
                m.group(0)[: m.start(3) - m.start(0)]
                + ctx.version
                + m.group(0)[m.end(3) - m.start(0) :]
                if f"{m.group(1)}/policyforge".lower() == release_check.REPOSITORY.lower()
                and m.group(2) == "v"
                else m.group(0)
            ),
            text,
        )
        file.write_text(text, encoding="utf-8", newline="\n")


def _run_commands_doc(ctx: Context, dest: Path) -> subprocess.CompletedProcess:
    """`ctx.root`'s own script, in a process of its own: the tree being cut
    answers, not the code running this step, and the release needs neither
    click nor the product to start."""
    script = ctx.root / "scripts" / "commands_doc.py"
    return ctx.run([sys.executable, str(script), "--out", str(dest)])


def _fresh_commands_doc(ctx: Context) -> tuple[bytes | None, str]:
    """What the script wrote, read back; with nothing written, what it said."""
    with tempfile.TemporaryDirectory(prefix="commands-doc-") as tmp:
        dest = Path(tmp) / "commands.md"
        ran = _run_commands_doc(ctx, dest)
        if dest.is_file():
            return dest.read_bytes(), ""
    return None, f"{ran.stdout}{ran.stderr}".strip()[-300:]


def _committed_commands_doc(ctx: Context) -> bytes | None:
    path = ctx.root / COMMANDS_DOC
    return path.read_bytes() if path.is_file() else None


def _commands_doc_ready(ctx: Context) -> Check:
    """Generation works; the diff is said here because a postcondition that
    doesn't hold prints nothing before the action."""
    fresh, said = _fresh_commands_doc(ctx)
    if fresh is None:
        return Check(False, [f"{COMMANDS_DOC} can't be generated: {said}"])
    committed = _committed_commands_doc(ctx)
    if committed is None:
        return Check(True, [f"{COMMANDS_DOC} does not exist; generation works"])
    if committed == fresh:
        return Check(True, [f"{COMMANDS_DOC} equals a fresh generation"])
    diff = list(
        difflib.unified_diff(
            committed.decode("utf-8", errors="replace").splitlines(),
            fresh.decode("utf-8", errors="replace").splitlines(),
            lineterm="",
            n=0,
        )
    )[2:]  # the two header lines, which a content line can look like
    if not diff:
        return Check(
            True, [f"{COMMANDS_DOC} differs from a fresh generation only in its line ends"]
        )
    added = sum(line.startswith("+") for line in diff)
    removed = sum(line.startswith("-") for line in diff)
    return Check(
        True, [f"{COMMANDS_DOC} differs from a fresh generation: {added} added, {removed} removed"]
    )


def _commands_doc_current(ctx: Context) -> Check:
    fresh, said = _fresh_commands_doc(ctx)
    if fresh is None:
        return Check(False, [f"{COMMANDS_DOC} can't be generated: {said}"])
    equal = _committed_commands_doc(ctx) == fresh
    named = fresh.startswith(f"Generated at release {ctx.version} ".encode())
    return Check(
        equal and named,
        [
            f"{COMMANDS_DOC} equals a fresh generation: {equal}",
            f"its first line names release {ctx.version}: {named}",
        ],
    )


def _generate_commands_doc(ctx: Context) -> None:
    _run_commands_doc(ctx, ctx.root / COMMANDS_DOC)
    # release-pr commits with -am, which would leave behind a file git doesn't track.
    ctx.run(["git", "-C", str(ctx.root), "add", "--", COMMANDS_DOC])
