"""The release PR and what follows it on the forge: the cut at head, the cut
runs, main's merge, the tag's absence and the formula.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import changelog_fragments
import release_check

from .cut import SERVER_JSON, _dirty_paths, _pins
from .engine import FORGEJO_MAIN_REF, FORGEJO_REPO, Check, Context
from .forge import _release_pr


def _pr_ready(ctx: Context) -> Check:
    return Check(True, ["the cut commit will be pushed and a PR opened against main"])


def _cut_at_head(ctx: Context) -> list[tuple[bool, str]]:
    """Whether HEAD's COMMITTED content is the cut: both versions and
    `server.json`'s X, `## X` in
    the changelog, no fragments left, and nothing uncommitted.

    policyforge-ba on #348: the postcondition used to ask only whether a PR
    sat at HEAD. With the commit refused (a hook, no identity), the push sent
    the train tip, a PR opened there, and "ok" was printed over a tree whose
    bump was still uncommitted, so 9.9.9 could have been tagged on 9.9.8 code.
    This reads HEAD, not the working tree, because HEAD is what gets pushed.
    """

    def show(path: str) -> str:
        return ctx.run(["git", "-C", str(ctx.root), "show", f"HEAD:{path}"]).stdout or ""

    a = re.search(r'^version = "([^"]+)"', show("pyproject.toml"), re.M)
    b = re.search(r'^__version__ = "([^"]+)"', show("src/policyforge/__init__.py"), re.M)
    a, b = (a.group(1) if a else "?"), (b.group(1) if b else "?")
    try:
        served = json.loads(show(SERVER_JSON))
        served = [served["version"], *(package["version"] for package in served["packages"])]
    except (ValueError, KeyError, TypeError):
        served = ["?"]
    section = f"\n## {ctx.version}\n" in "\n" + show("CHANGELOG.md")
    listed = ctx.run(["git", "-C", str(ctx.root), "ls-tree", "--name-only", "HEAD", "changelog.d/"])
    left = [
        name
        for name in (listed.stdout or "").splitlines()
        if name.endswith(".md") and Path(name).name not in changelog_fragments.NOT_A_FRAGMENT
    ]
    dirty = _dirty_paths(ctx)
    pins = _pins(ctx, "HEAD")
    stale = (
        None
        if pins is None
        else [p for p in pins if p.kind == "instruction" and p.version != ctx.version]
    )
    return [
        (
            a == b == ctx.version,
            f"at HEAD: pyproject {a} / __version__ {b} (must both be {ctx.version})",
        ),
        (
            set(served) == {ctx.version},
            f"at HEAD: {SERVER_JSON} {' '.join(served)} (must all be {ctx.version})",
        ),
        (section, f"at HEAD: `## {ctx.version}` in CHANGELOG.md: {section}"),
        (not left, f"at HEAD: fragments left: {len(left)} (must be 0)"),
        (
            stale == [],
            f"at HEAD: install pins not at v{ctx.version}: "
            + ("unknown, git grep failed" if stale is None else str(len(stale))),
        ),
        (not dirty, f"uncommitted changes: {len(dirty)} (must be 0: the cut is committed)"),
    ]


def _pr_open(ctx: Context) -> Check:
    pr = _release_pr(ctx)
    head = ctx.git("rev-parse", "HEAD")
    at_head = bool(pr) and (pr.get("state") == "MERGED" or pr.get("headRefOid") == head)
    content = _cut_at_head(ctx)
    measured = [
        f"release PR: {'#' + str(pr['number']) + ' ' + pr['state'] if pr else 'none'}, "
        f"at HEAD {head[:12]}: {at_head}",
        *(line for _, line in content),
    ]
    if ctx.notes.get("release-pr"):
        measured.append(ctx.notes["release-pr"])
    return Check(at_head and all(ok for ok, _ in content), measured)


def _open_pr(ctx: Context) -> None:
    """Commit, push, open, and STOP at the first that fails (policyforge-ba
    on #348): a refused commit followed by a push sends the train tip under
    the release's name. What failed is left for the postcondition to print."""
    branch = f"9b/release-{ctx.version}"
    if ctx.forge == "forgejo":
        body = (
            f"The {ctx.version} cut, prepared by scripts/release. "
            "Merging it is the user's approval."
        )
        for argv in (
            ["git", "-C", str(ctx.root), "commit", "-am", f"Release {ctx.version}"],
            ["git", "-C", str(ctx.root), "push", ctx.forgejo_url, f"HEAD:refs/heads/{branch}"],
        ):
            proc = ctx.run(argv)
            if proc.returncode != 0:
                said = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
                ctx.notes["release-pr"] = (
                    f"`{' '.join(argv[3:5])}` exited {proc.returncode}, so nothing after it ran"
                    + (f": {said[-1]}" if said else "")
                )
                return
        status, _, _ = ctx.forgejo(
            "POST",
            f"/repos/{FORGEJO_REPO}/pulls",
            {"base": "main", "head": branch, "title": f"Release {ctx.version}", "body": body},
        )
        if status != 201:
            ctx.notes["release-pr"] = f"opening the PR on Forgejo answered HTTP {status}"
        return
    for argv in (
        ["git", "-C", str(ctx.root), "commit", "-am", f"Release {ctx.version}"],
        ["git", "-C", str(ctx.root), "push", "origin", f"HEAD:refs/heads/{branch}"],
        [
            "gh",
            "pr",
            "create",
            "--repo",
            release_check.REPOSITORY,
            "--base",
            "main",
            "--head",
            branch,
            "--title",
            f"Release {ctx.version}",
            "--body",
            f"The {ctx.version} cut, prepared by scripts/release. "
            "Merging it is the user's approval.",
        ],
    ):
        proc = ctx.run(argv)
        if proc.returncode != 0:
            said = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
            what = " ".join(argv[3:5] if argv[0] == "git" else argv[:3])
            ctx.notes["release-pr"] = (
                f"`{what}` exited {proc.returncode}, so nothing after it ran"
                + (f": {said[-1]}" if said else "")
            )
            return


#: The workflows the cut runs, by forge (#578). They left the release/** push
#: trigger because the export and the wheels are what ships, not what a gate
#: batch merges. macos-wheels.yml's job is skipped on github.com (its header:
#: Forgejo only), so a GitHub run of it would check nothing.
CUT_WORKFLOWS = {"forgejo": ("export.yml", "macos-wheels.yml"), "github": ("export.yml",)}


def _cut_runs_title(forge: str) -> str:
    return f"dispatch {' and '.join(CUT_WORKFLOWS[forge])} on the cut branch"


def _cut_runs_would(forge: str) -> str:
    return (
        f"dispatch {' and '.join(CUT_WORKFLOWS[forge])} on the cut branch, each one that "
        "has no run at HEAD yet; the user's merge waits for each to succeed"
    )


def _cut_runs(ctx: Context) -> tuple[str, dict[str, dict] | None]:
    """HEAD, and each cut workflow's LATEST run at HEAD, by any event:
    {workflow: {"id", "status", "url"}}, with "status" "success" only for a
    completed, successful run. A workflow with no run at HEAD is absent.
    None when the runs couldn't be read, which no caller takes for "none".

    Forgejo's list is filtered by `head_sha` and checked again here, run by
    run: an unknown query parameter is dropped silently (as an unknown
    milestone name is), and then every run would be listed."""
    head = ctx.git("rev-parse", "HEAD")
    wanted = CUT_WORKFLOWS[ctx.forge]
    listed: list[dict] = []
    if ctx.forge == "forgejo":
        seen = 0
        for page in range(1, 200):
            status, body, _ = ctx.forgejo(
                "GET",
                f"/repos/{FORGEJO_REPO}/actions/runs?head_sha={head}&limit=50&page={page}",
                None,
            )
            batch = body.get("workflow_runs") if status == 200 and isinstance(body, dict) else None
            if not isinstance(batch, list):
                return head, None
            # Forgejo's `status` is the result once a run completes:
            # "success", "failure", "canceled", "skipped".
            listed.extend(
                {
                    "workflow": r.get("workflow_id"),
                    "id": r.get("id"),
                    "status": r.get("status"),
                    "url": r.get("html_url", ""),
                }
                for r in batch
                if r.get("commit_sha") == head and r.get("workflow_id") in wanted
            )
            seen += len(batch)
            total = body.get("total_count")
            if not batch or (isinstance(total, int) and seen >= total):
                break
    else:
        for workflow in wanted:
            proc = ctx.run(
                [
                    "gh",
                    "run",
                    "list",
                    "--repo",
                    release_check.REPOSITORY,
                    "--workflow",
                    workflow,
                    "--commit",
                    head,
                    "--json",
                    "databaseId,headSha,status,conclusion,url",
                    "--limit",
                    "100",
                ]
            )
            try:
                runs = json.loads(proc.stdout or "[]") if proc.returncode == 0 else None
            except ValueError:
                runs = None
            if not isinstance(runs, list):
                return head, None
            listed.extend(
                {
                    "workflow": workflow,
                    "id": r.get("databaseId"),
                    # GitHub keeps the result in `conclusion` once `status` is "completed".
                    "status": r.get("conclusion")
                    if r.get("status") == "completed"
                    else r.get("status"),
                    "url": r.get("url", ""),
                }
                for r in runs
                if r.get("headSha") == head
            )
    latest: dict[str, dict] = {}
    for run in listed:
        if isinstance(run["id"], int) and run["id"] > latest.get(run["workflow"], {}).get("id", -1):
            latest[run["workflow"]] = run
    return head, latest


def _cut_runs_dispatched(ctx: Context) -> Check:
    """cut-runs' postcondition: each cut workflow has a run at HEAD, of any
    result. Whether they succeeded is the wait's question, not this one."""
    head, runs = _cut_runs(ctx)
    measured = [
        f"{workflow} at HEAD {head[:12]}: "
        + (
            "the runs could not be read"
            if runs is None
            else f"run {runs[workflow]['id']}, {runs[workflow]['status']}"
            if workflow in runs
            else "no run"
        )
        for workflow in CUT_WORKFLOWS[ctx.forge]
    ]
    if ctx.notes.get("cut-runs"):
        measured.append(ctx.notes["cut-runs"])
    return Check(runs is not None and all(w in runs for w in CUT_WORKFLOWS[ctx.forge]), measured)


def _dispatch_cut_runs(ctx: Context) -> None:
    """Dispatch each cut workflow that has no run at HEAD on the cut branch,
    so a resumed cut dispatches only what's missing. A refused dispatch is
    noted and the next is still tried. The postcondition then fails, naming
    it, and a re-run tries it again. Unreadable runs dispatch nothing: a
    second run of each is worse than a stop."""
    branch = f"9b/release-{ctx.version}"
    _, runs = _cut_runs(ctx)
    if runs is None:
        ctx.notes["cut-runs"] = "the runs at HEAD could not be read, so nothing was dispatched"
        return
    refused = []
    for workflow in CUT_WORKFLOWS[ctx.forge]:
        if workflow in runs:
            continue
        if ctx.forge == "forgejo":
            status, _, _ = ctx.forgejo(
                "POST",
                f"/repos/{FORGEJO_REPO}/actions/workflows/{workflow}/dispatches",
                {"ref": branch},
            )
            if status not in (201, 204):
                refused.append(f"dispatching {workflow} on {branch} answered HTTP {status}")
        else:
            argv = ["gh", "workflow", "run", workflow, "--repo", release_check.REPOSITORY]
            proc = ctx.run([*argv, "--ref", branch])
            if proc.returncode != 0:
                said = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
                refused.append(
                    f"`gh workflow run {workflow}` exited {proc.returncode}"
                    + (f": {said[-1]}" if said else "")
                )
    if refused:
        ctx.notes["cut-runs"] = "; ".join(refused)


def _cut_runs_succeeded(ctx: Context) -> Check:
    """Part of the wait's gate (product's ruling on 578): each cut workflow's
    latest run at HEAD succeeded, as the install and the Pythons must have.
    Anything else, a red run, one still running or none, refuses and names
    the run."""
    head, runs = _cut_runs(ctx)
    measured = []
    for workflow in CUT_WORKFLOWS[ctx.forge]:
        run = (runs or {}).get(workflow)
        if runs is None:
            said = "the runs could not be read"
        elif run is None:
            said = "no run (cut-runs dispatches it)"
        else:
            said = f"run {run['id']}, {run['status']} {run['url']}".rstrip()
        must = "" if run and run["status"] == "success" else " (must be success)"
        measured.append(f"{workflow} at HEAD {head[:12]}: {said}{must}")
    ok = runs is not None and all(
        (runs.get(w) or {}).get("status") == "success" for w in CUT_WORKFLOWS[ctx.forge]
    )
    return Check(ok, measured)


def _pr_still_open(ctx: Context) -> Check:
    """The wait's gate: there is a release PR to wait FOR.

    policyforge-ba on #348: if the only release PR was closed unmerged (at
    HEAD, so release-pr counts as done), the wait said "waiting" forever.
    Safe, but silent. Now it stops and says the PR is closed."""
    pr = _release_pr(ctx)
    state = pr.get("state", "") if pr else ""
    return Check(
        state == "OPEN",
        [
            f"release PR: {'#' + str(pr['number']) + ' ' + state if pr else 'none'} "
            "(must be OPEN to wait for; a CLOSED one will never be merged: "
            "reopen it, or close the cut and start again)"
        ],
    )


def _main_merged(ctx: Context) -> Check:
    pr = _release_pr(ctx)
    merge = (pr.get("mergeCommit") or {}).get("oid", "") if pr else ""
    if not merge:
        return Check(False, [f"release PR merged into main: {'no' if pr else 'no PR'}"])
    if ctx.forge == "forgejo":
        remote, main = "Forgejo", FORGEJO_MAIN_REF
        ctx.run(
            ["git", "-C", str(ctx.root), "fetch", "-q", ctx.forgejo_url, f"+refs/heads/main:{main}"]
        )
    else:
        remote, main = "origin", "origin/main"
        ctx.run(["git", "-C", str(ctx.root), "fetch", "-q", "origin", "main"])
    on_main = (
        ctx.run(["git", "-C", str(ctx.root), "merge-base", "--is-ancestor", merge, main]).returncode
        == 0
    )
    # Against the cut commit THIS script made (local HEAD, which survives
    # the exit-5 re-run), never against the PR's head as fetched now: that
    # value passes by construction if anything was pushed to the release
    # branch after step 5 (policyforge-9b on #348, the --match-head-commit
    # failure the charge names).
    cut = ctx.git("rev-parse", "HEAD")
    head_is_cut = pr.get("headRefOid") == cut
    same_tree = ctx.git("rev-parse", f"{merge}^{{tree}}") == ctx.git("rev-parse", f"{cut}^{{tree}}")
    ok = on_main and head_is_cut and same_tree
    if ok:
        ctx.notes["main_sha"] = merge
    return Check(
        ok,
        [
            f"merge commit {merge[:12]} on {remote}/main: {on_main}",
            f"the PR's head {str(pr.get('headRefOid'))[:12]} is the cut commit {cut[:12]}: "
            f"{head_is_cut}",
            f"the merge's tree equals the cut commit's: {same_tree}",
        ],
    )


def _tag_remote(ctx: Context) -> str:
    """Where the tag lives: Forgejo, by URL (#90, #124)."""
    return ctx.forgejo_url


def _no_tag(ctx: Context) -> Check:
    local = ctx.git("tag", "--list", ctx.tag)
    remote = (
        ctx.run(
            ["git", "-C", str(ctx.root), "ls-remote", "--tags", _tag_remote(ctx), ctx.tag]
        ).stdout
        or ""
    ).strip()
    return Check(
        not local and not remote,
        [f"tag {ctx.tag}: local {bool(local)}, remote {bool(remote)} (both must be absent)"],
    )


def _base_formula(ctx: Context) -> str:
    """The formula this cut edits: `--formula` if given, else the published one.

    CONTRIBUTING's release step regenerates the resource stanzas with
    `brew update-python-resources` and reconciles each to the lock. This is
    how that file reaches the script, instead of being published to the
    tap before the release to get read (#389)."""
    if ctx.formula_path is not None:
        return ctx.formula_path.read_text(encoding="utf-8")
    return release_check.fetch_formula()


def _formula(ctx: Context, url: str, sha: str) -> str:
    """The published formula with its source `url`, `sha256` and `homepage` set.

    `homepage` from the one `OWNER` constant, as `url` is (80's ruling on
    #348): the published formula still names the old owner there, and
    `brew info` shows it to users (policyforge-9b)."""
    # LF once, here: every pattern below anchors on "\n", and on a CRLF
    # formula the version line would silently not be added, failing step 8
    # exactly as #391 did (policyforge-b5 on #392; the live formula is LF).
    text = _base_formula(ctx).replace("\r\n", "\n")
    text = re.sub(
        r'^(\s*homepage ")[^"]+(")',
        rf"\g<1>{release_check.CANONICAL_HOMEPAGE}\g<2>",
        text,
        count=1,
        flags=re.M,
    )
    text = re.sub(r'^(\s*url ")[^"]+(")', rf"\g<1>{url}\g<2>", text, count=1, flags=re.M)
    # A commit archive carries no version, so the formula declares one (#391).
    # Homebrew takes a formula's version from its url; from `v1.6.1.tar.gz`
    # that is 1.6.1, but from `archive/<sha>.tar.gz` there is none. Homebrew
    # 4.6 guessed one ("stable 3", from the SHA's last digit) and installed;
    # 7.0.6 refuses: "invalid attribute for formula ...: version (nil)"
    # (policyforge-9b, at the 1.6.1 cut). Only for a commit archive: beside a
    # tag url an explicit version is one `brew audit --strict` calls redundant.
    text = re.sub(r'^\s*version "[^"]*"\n', "", text, flags=re.M)
    # A local release's `file://` tarball carries no version either (#90).
    if _COMMIT_ARCHIVE_RE.search(url) or url.startswith("file://"):
        text = re.sub(
            r'^(\s*url "[^"]+"\n)', rf'\g<1>  version "{ctx.version}"\n', text, count=1, flags=re.M
        )
    return re.sub(r'^(  sha256 ")[0-9a-f]{64}(")', rf"\g<1>{sha}\g<2>", text, count=1, flags=re.M)


#: A GitHub archive of a commit, not of a tag: `/archive/<40 hex>.tar.gz`.
_COMMIT_ARCHIVE_RE = re.compile(r"/archive/[0-9a-f]{40}\.tar\.gz$")
