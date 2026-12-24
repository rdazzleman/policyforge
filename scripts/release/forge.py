"""What the forge answers: the version, the milestone, the server's tip and
answers, and the release PR.
"""

from __future__ import annotations

import json
import re

import release_check

from .engine import FORGEJO_REPO, Check, Context

# --- the steps ---------------------------------------------------------------


def _versions(ctx: Context) -> tuple[str, str]:
    pyproject = (ctx.root / "pyproject.toml").read_text(encoding="utf-8")
    init = (ctx.root / "src" / "policyforge" / "__init__.py").read_text(encoding="utf-8")
    a = re.search(r'^version = "([^"]+)"', pyproject, re.M)
    b = re.search(r'^__version__ = "([^"]+)"', init, re.M)
    return (a.group(1) if a else "?", b.group(1) if b else "?")


def _fj_list(ctx: Context, path: str) -> list | None:
    """Every item of a paged Forgejo list, or None if any page did not answer.

    Paged to exhaustion (an empty page ends it): the filtered issues list
    honors `limit`/`page`, measured on #7, so one page would be a sample."""
    items: list = []
    joiner = "&" if "?" in path else "?"
    for page in range(1, 1000):
        status, batch, _ = ctx.forgejo("GET", f"{path}{joiner}limit=50&page={page}", None)
        if status != 200 or not isinstance(batch, list):
            return None
        if not batch:
            break
        items.extend(batch)
    return items


def milestone_titles(version: str) -> tuple[str, ...]:
    """The milestone titles a version may be cut from (80's ruling on #28).

    `X.Y.0` is cut from the milestone titled `X.Y.0` or `X.Y`: the team's
    milestones carry the short title (`1.7`), and releases are cut as
    X.Y.Z. A patch, `X.Y.Z` with Z > 0, only from its exact title, so
    `1.7.1` never reaches `1.7`."""
    major, minor, patch = version.split(".")
    return (version, f"{major}.{minor}") if patch == "0" else (version,)


def pick_milestone(milestones: list, version: str) -> tuple[dict | None, str]:
    """(the one milestone `version` resolves to, "") or (None, why not).

    Exactly one: a version that finds both titles (`1.7.0` and `1.7`) is
    refused, naming both, rather than one being picked (9b on #28)."""
    titles = milestone_titles(version)
    found = [m for m in milestones if m.get("title") in titles]
    if len(found) == 1:
        return found[0], ""
    named = " or ".join(repr(t) for t in titles)
    if not found:
        return None, f"no milestone titled {named}"
    return None, (
        f"{len(found)} milestones match {version}: "
        f"{', '.join(repr(m.get('title')) for m in found)}; exactly one may"
    )


def _fj_milestone(ctx: Context) -> tuple[dict | None, str]:
    """The milestone `ctx.version` resolves to, by `pick_milestone`. By id
    afterwards, never by name in a filter: `issues?milestones=<a name that
    does not exist>` IGNORES the filter and returned all 14 open issues
    (measured on #7), so a typo would read as a population, not as nothing."""
    milestones = _fj_list(ctx, f"/repos/{FORGEJO_REPO}/milestones?state=all")
    if milestones is None:
        # Not "no milestone titled ...": an unanswered list says nothing
        # about which milestones exist (ba on #28).
        return None, "the milestone list did not answer"
    return pick_milestone(milestones, ctx.version)


def _milestone_open(ctx: Context) -> Check:
    """Open issues on the version's milestone, by REST, confirmed by search.

    Two instruments because `gh issue list --milestone` returned a false 0 for
    1.6.1 while 19 were open (CLAUDE.md), and zero is the value that lets a
    release out.

    **On Forgejo the second instrument is the milestone object**, and it is
    not an issue count: its `open_issues` counts open PULL REQUESTS too
    (measured on #7: 7 = 6 issues + 1 PR). So the gate is the issues list
    at zero, and the object must RECONCILE with issues plus PRs; a
    disagreement means one of the two did not see the whole population.
    """
    if ctx.forge == "forgejo":
        milestone, why = _fj_milestone(ctx)
        if milestone is None:
            return Check(False, [f"{why} on Forgejo"])
        base = f"/repos/{FORGEJO_REPO}/issues?state=open&milestones={milestone['id']}"
        issues = _fj_list(ctx, f"{base}&type=issues")
        pulls = _fj_list(ctx, f"{base}&type=pulls")
        if issues is None or pulls is None:
            return Check(False, ["the milestone's issue or pull list did not answer"])
        # DISTINCT numbers, not counts (ba on #28): a list read page by page
        # can skip an item and repeat another, and a skip in one list with a
        # repeat in the other leaves the COUNT unchanged while an issue goes
        # unseen. A repeat means the read was not a snapshot, so it refuses.
        numbers = [i["number"] for i in issues] + [p["number"] for p in pulls]
        repeats = sorted({n for n in numbers if numbers.count(n) > 1})
        if repeats:
            return Check(
                False,
                [
                    f"the milestone's lists repeat {', '.join(f'#{n}' for n in repeats)}: "
                    "not one snapshot, so no count from them is trusted. Re-run."
                ],
            )
        counted = milestone.get("open_issues")
        reconciles = counted == len(set(numbers))
        named = ", ".join(f"#{p['number']}" for p in pulls) or "none"
        return Check(
            not issues and reconciles,
            [
                f"{ctx.version} is cut from milestone {milestone.get('title')!r}",
                f"open issues on {ctx.version}: {len(issues)} (must be 0)"
                + (f": {', '.join('#' + str(i['number']) for i in issues)}" if issues else ""),
                f"open PRs on {ctx.version}: {len(pulls)} ({named})",
                f"milestone object open_issues {counted} = issues + PRs "
                f"{len(issues) + len(pulls)}: {reconciles}",
            ],
        )
    repo = release_check.REPOSITORY
    milestones = ctx.run(["gh", "api", f"repos/{repo}/milestones?state=all&per_page=100"]).stdout
    milestone, why = pick_milestone(json.loads(milestones or "[]"), ctx.version)
    if milestone is None:
        return Check(False, [why])
    number, title = milestone["number"], milestone.get("title")
    rest = ctx.run(
        [
            "gh",
            "api",
            f"repos/{repo}/issues?milestone={number}&state=open&per_page=100",
            "--jq",
            "[.[]|select(.pull_request|not)]|length",
        ]
    ).stdout.strip()
    search = ctx.run(
        [
            "gh",
            "api",
            "-X",
            "GET",
            "search/issues",
            "-f",
            # The RESOLVED title: the search names a milestone by its text,
            # so `1.7.0` must search `milestone:"1.7"` when that is its title.
            f'q=repo:{repo} is:issue is:open milestone:"{title}"',
            "--jq",
            ".total_count",
        ]
    ).stdout.strip()
    ok = rest == "0" and search == "0"
    return Check(
        ok,
        [
            f"open issues on {ctx.version}: REST {rest or '?'}, search {search or '?'} "
            "(both must be 0)"
        ],
    )


def _server_tip(ctx: Context, branch: str) -> str:
    """`branch`'s tip ON THE SERVER, never this clone's `origin/<branch>` ref.

    policyforge-ba on #348, measured with a second clone: nothing here fetched
    the train, so a gate reading `origin/release/X` answered about whenever
    this clone last fetched. After a late merge pushed from elsewhere,
    clean-tree AND notes-measured both passed on the stale tip, the second on
    exactly the stale measurement it exists to refuse. `ls-remote` asks the
    server every time. No answer is "", which fails every gate that reads it.

    On Forgejo, the branch API asks the server the same question, and needs
    no git credentials to do it.
    """
    return _server_answer(ctx, branch)[1]


def _server_answer(ctx: Context, branch: str) -> tuple[bool, str]:
    """(answered, tip) for `branch` ON THE SERVER. `answered` is False when the
    server couldn't be asked (a failed `ls-remote`, a Forgejo error), which is
    NOT the same as the branch being absent (`(True, "")`). ba measured on #168
    that folding the two together let a failed lookup of one train name hide a
    real ambiguity between the two names (#109)."""
    if ctx.forge == "forgejo":
        import urllib.parse

        status, body, _ = ctx.forgejo(
            "GET", f"/repos/{FORGEJO_REPO}/branches/{urllib.parse.quote(branch, safe='')}", None
        )
        if status == 404:
            return True, ""
        sha = ((body or {}).get("commit") or {}).get("id", "") if status == 200 else ""
        ok = status == 200 and bool(re.fullmatch(r"[0-9a-f]{40}", sha or ""))
        return ok, sha if ok else ""
    out = ctx.run(["git", "-C", str(ctx.root), "ls-remote", "origin", f"refs/heads/{branch}"])
    if out.returncode != 0:
        return False, ""
    for line in (out.stdout or "").splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/heads/{branch}" and re.fullmatch(r"[0-9a-f]{40}", sha):
            return True, sha
    return True, ""


def _release_pr(ctx: Context) -> dict:
    if ctx.forge == "forgejo":
        # The same selection as below, on Forgejo's list: by the branch
        # `_open_pr` pushes and the exact title, MERGED then OPEN. Mapped
        # into the shape `gh` returns, so every gate reading it is unchanged.
        pulls = _fj_list(ctx, f"/repos/{FORGEJO_REPO}/pulls?state=all") or []
        mine = [
            p
            for p in pulls
            if (p.get("base") or {}).get("ref") == "main"
            and (p.get("head") or {}).get("ref") == f"9b/release-{ctx.version}"
            and p.get("title", "") == f"Release {ctx.version}"
        ]
        shaped = [
            {
                "number": p.get("number"),
                "state": "MERGED"
                if p.get("merged")
                else "OPEN"
                if p.get("state") == "open"
                else "CLOSED",
                "headRefOid": (p.get("head") or {}).get("sha", ""),
                "mergeCommit": {"oid": p.get("merge_commit_sha")} if p.get("merged") else None,
                "title": p.get("title", ""),
            }
            for p in mine
        ]
        rank = {"MERGED": 0, "OPEN": 1}
        shaped.sort(key=lambda p: rank.get(p["state"], 2))
        return shaped[0] if shaped else {}
    out = ctx.run(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            release_check.REPOSITORY,
            "--base",
            "main",
            "--state",
            "all",
            # By the branch `_open_pr` pushes, not `--search`: search is an
            # index, and it missed a PR created a moment earlier, at the 1.6.1
            # cut (policyforge-9b on #380). `--head` filters the list itself.
            "--head",
            f"9b/release-{ctx.version}",
            "--json",
            "number,state,headRefOid,mergeCommit,title",
        ]
    ).stdout
    # The exact title `_open_pr` writes: a prefix took "Release 1.6.10" for
    # 1.6.1. Then MERGED, then OPEN, before a closed first attempt, whatever
    # order `gh` lists them in (policyforge-b5 on #348).
    prs = [p for p in json.loads(out or "[]") if p.get("title", "") == f"Release {ctx.version}"]
    rank = {"MERGED": 0, "OPEN": 1}
    prs.sort(key=lambda p: rank.get(p.get("state", ""), 2))
    return prs[0] if prs else {}
