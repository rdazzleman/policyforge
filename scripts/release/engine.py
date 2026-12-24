"""What every step group reads: the constants, `Check`, `Step`, `Context` and
`run_steps`, and the helper each group calls (`_all`).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import release_check

REPO_ROOT = Path(__file__).resolve().parents[2]

TRAIN_PREFIX = "release/"
COMMANDS_DOC = "docs/commands.md"
TAP_FORMULA_PATH = "Formula/policyforge.rb"
CONTAINER_IMAGE = release_check.CONTAINER_IMAGE

#: The team's side since 2026-09-27 (CLAUDE.md, "Where work lives"): the
#: milestone, the train, the tracking records, the release PR, main and the
#: tag live on a local Forgejo. What a USER fetches from GitHub is
#: `scripts/publish_public.py`'s (847).
FORGEJO_URL = os.environ.get("FORGEJO_URL", "http://127.0.0.1:3000").rstrip("/")
FORGEJO_REPO = "policyforge/policyforge"
#: The private repository BY URL, never through a remote name (80's ruling
#: (b) on #124). A clone whose remote is `origin` read the tag as absent; and
#: the shared clone's `forgejo` remote carried another account's token in its
#: URL (b5 measured it), so every read and push through it went to a URL
#: holding a credential that wasn't the operator's. The operator's own token
#: goes as a header (`_git_env`), and a URL with userinfo is refused
#: (`userinfo_refusal`).
FORGEJO_REPO_URL = f"{FORGEJO_URL}/{FORGEJO_REPO}.git"
#: Where `_main_merged` puts Forgejo's main, fetched by URL: a ref of the
#: tooling's own, so no remote-tracking ref (and no FETCH_HEAD, which the
#: shared clone's main checkout shares) stands in for it.
FORGEJO_MAIN_REF = "refs/release-tooling/forgejo/main"

#: The licensed-framework parsers that stay private from 1.7 on (the user's
#: decision; #32, #33). Their paths are fixed; everything else that belongs
#: with them is DERIVED from the tree at build time (`licensed_set`).
LICENSED_MODULES = release_check.LICENSED_MODULES
LICENSED_PATHS = release_check.LICENSED_PATHS
LICENSED_DOTTED = frozenset(f"policyforge.ingest.{m}" for m in LICENSED_MODULES)


#: A release is cut on Forgejo alone (#90; the user, to 9b directly on
#: 2026-09-29: "Yes, local first"): the user's merge to main, a tag on
#: Forgejo, and both installs from Forgejo archives. What reaches GitHub is
#: `scripts/publish_public.py`'s, which the user runs from this release's tag;
#: the public mode that did it here, with a second builder of P, was retired
#: (847). These are the steps that stay in the plan as DEFERRED: printed, and
#: named in the `Release-local:` record, never run. `tests/test_release_local.py`
#: runs every step of the plan against recording fakes and fails if one that
#: runs reaches GitHub.
DEFERRED_LOCAL = (
    "public-build",
    "pypi-dists",
    "public-candidate",
    "public-main",
    "publish",
    "release-check",
)
#: Where a local install's source tarball sits in the container: beside the
#: formula in the read-only `/candidate` mount. The HOST fetched it from
#: Forgejo with the operator's token and proved its tree; the container gets
#: the bytes, never the token or a Forgejo URL (80's condition on #90).
LOCAL_SOURCE = "/candidate/source.tar.gz"


CHECK, ACT, WAIT, DEFER = "check", "act", "wait", "defer"


@dataclass
class Check:
    """A gate or postcondition's answer, with the values it compared."""

    ok: bool
    measured: list[str] = field(default_factory=list)


@dataclass
class Step:
    key: str
    title: str
    # CHECK: gate only; ACT: gate, act, postcondition; WAIT: the user acts;
    # DEFER: publish_public.py's step, said and never run (#90)
    kind: str
    gate: Callable[[Context], Check]
    post: Callable[[Context], Check]
    act: Callable[[Context], None] | None = None
    outward: bool = False
    #: One line saying what the step would do, for the dry-run.
    would: str = ""
    #: The key of a LATER outward step this one commits the run to. It is
    #: asked for here, before this step writes anything, and not again when
    #: that step is reached in the same run (policyforge-ba on #348).
    commits_to: str = ""


@dataclass
class Context:
    """Everything a step touches outside Python, injectable for tests."""

    version: str
    root: Path = REPO_ROOT
    #: Runs argv, returns CompletedProcess(returncode, stdout, stderr). Never raises.
    run: Callable[[list[str]], subprocess.CompletedProcess] = None  # type: ignore[assignment]
    #: HTTP status of a URL.
    status_of: Callable[[str], int] = None  # type: ignore[assignment]
    #: sha256 of the bytes a URL serves.
    hash_url: Callable[[str], str] = None  # type: ignore[assignment]
    #: Installs a formula text in a clean container and checks the installed
    #: package's version is this one: (formula, version) -> (ran, ok, lines).
    install: Callable[[str, str], tuple[bool, bool, list[str]]] = None  # type: ignore[assignment]
    #: Runs the full suite on one Python version over a tree archive (#242):
    #: (version, tar) -> (result, lines), result one of PYTHON_RESULTS.
    run_python: Callable[[str, Path], tuple[str, list[str]]] = None  # type: ignore[assignment]
    run_image: Callable[[Path, str], tuple[str, list[str]]] = None  # type: ignore[assignment]
    #: GitHub's pytest legs on the candidate that holds the approval commit's
    #: tree (#398): (ctx, sha) -> ({job name: mark}, lines, candidate commit).
    #: Empty jobs when no completed run on such a candidate could be read;
    #: `lines` say why.
    #: None (a test's default) reads nothing, so every version runs locally.
    ci_legs: Callable[[Context, str], tuple[dict[str, str], list[str], str]] = None  # type: ignore[assignment]
    #: Reads the typed confirmation for an outward step.
    confirm: Callable[[str], str] = input
    #: The private repository's URL (#124): every Forgejo read and push names
    #: it, never a remote. A test points it at a scratch repository.
    forgejo_url: str = FORGEJO_REPO_URL
    #: The release's tracking issue, where the two artifact gates read their records.
    tracking: int | None = None
    #: The site record (`--site <site commit>@<engine tip>`): the website was
    #: checked against the engine commit being released. A string, never read
    #: from the site repository; the `site` step checks its shape and its tip.
    site: str | None = None
    #: The operator's regenerated and reconciled formula (`--formula`), the
    #: base every formula this script writes is edited from (#389). None
    #: means the published formula, which is right only while the lock is
    #: unchanged since the last release.
    formula_path: Path | None = None
    #: Values steps hand to later steps (main's merge SHA, the candidate formula).
    notes: dict[str, str] = field(default_factory=dict)
    #: Where the team-side steps read. `main` passes "forgejo", the only
    #: forge the cut has (847); the "github" branches some steps keep are
    #: reached by tests alone.
    forge: str = "github"
    #: Forgejo's API as the caller's own bot: (method, path, json body or
    #: None) -> (HTTP status, decoded JSON, headers). Injectable for tests,
    #: as `status_of` is. Only called when `forge` is "forgejo".
    forgejo: Callable[[str, str, object], tuple[int, object, dict]] = None  # type: ignore[assignment]
    #: Fetches a Forgejo API path (an archive) to a file as the caller's own
    #: bot: (path, destination) -> HTTP status.
    fetch_archive: Callable[[str, Path], int] = None  # type: ignore[assignment]
    #: Rehearses the cut on HEAD and runs the tests on the result (#120):
    #: (version, root) -> Check. `main` passes `_real_rehearse`; a context
    #: without one fails the changelog step's gate rather than skipping it.
    rehearse: Callable[[str, Path], Check] = None  # type: ignore[assignment]

    @property
    def tag(self) -> str:
        return f"v{self.version}"

    def git(self, *args: str) -> str:
        return (self.run(["git", "-C", str(self.root), *args]).stdout or "").strip()


# --- the engine --------------------------------------------------------------


def run_steps(steps: list[Step], ctx: Context, *, execute: bool, out=print) -> int:
    """Walk the steps in order; the return value is the exit code."""
    confirmed: set[str] = set()
    for index, step in enumerate(steps, 1):
        out(f"\n[{index}/{len(steps)}] {step.key}: {step.title}")
        if step.kind == DEFER:
            # Never gated, acted on or checked: a deferred step touches
            # nothing, and says so rather than disappearing (#90).
            out(f"    DEFERRED: {step.would}")
            continue
        done = step.post(ctx) if step.kind != CHECK else Check(False)
        if done.ok:
            for line in done.measured:
                out(f"    {line}")
            out("    already done; skipping")
            continue

        gate = step.gate(ctx)
        for line in gate.measured:
            out(f"    gate: {line}")
        if not gate.ok:
            out(f"    GATE FAILED at step {index} ({step.key}); nothing was changed by this step")
            return 10 + index

        if step.kind == CHECK:
            out("    holds")
            continue

        if step.kind == WAIT:
            out(f"    WAITING: {step.would}")
            out("    re-run this command once that has happened; the steps before are done")
            return 5

        if not execute:
            out(f"    would: {step.would}")
            out(
                f"\nDRY RUN: reached {index} of {len(steps)} steps; "
                "the rest depend on this one acting."
            )
            for later in steps[index:]:
                out(f"    not reached: {later.key}: {later.title}")
            return 0

        needs = step.commits_to or (step.key if step.outward else "")
        if needs and needs not in confirmed:
            later = next((s for s in steps if s.key == needs), step)
            prompt = f"    type '{needs}' to {later.would}"
            if needs != step.key:
                prompt += f" (asked now: {step.key} writes the cut, and only {needs} commits it)"
            typed = ctx.confirm(prompt + ": ").strip()
            if typed != needs:
                out(f"    not confirmed (typed {typed!r}); stopping before {step.key}")
                return 6
            confirmed.add(needs)

        assert step.act is not None, f"{step.key} is an ACT step with no action"
        step.act(ctx)
        after = step.post(ctx)
        for line in after.measured:
            out(f"    after: {line}")
        if not after.ok:
            out(f"    POSTCONDITION FAILED at step {index} ({step.key})")
            return 40 + index
    out(f"\nRelease {ctx.tag}: all {len(steps)} steps hold.")
    return 0


def _all(*checks: Check) -> Check:
    """Several checks as one gate: every value printed, all must hold."""
    return Check(all(c.ok for c in checks), [line for c in checks for line in c.measured])
