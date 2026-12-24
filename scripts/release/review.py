"""The tracking records: the post-zero reviews, the milestone's zero and the
notes' re-measure.
"""

from __future__ import annotations

import json
import re

import release_check

from .cut import _train_branches, _train_tips
from .engine import FORGEJO_REPO, Check, Context
from .forge import _fj_list, _fj_milestone, pick_milestone

# --- the two artifact gates (80's ruling on #348) ------------------------------
#
# The script cannot do the #226 re-measure or the post-zero review, but it can
# refuse to pass until each has left an ARTIFACT. Both are read from the
# release's tracking issue (`--tracking-issue N`), each as the LAST non-empty
# line of a comment -- the verdict-line rule, so quoting one in a discussion
# does not create one. Every session posts as the same GitHub account, so the
# handle in the line is the identity, as it is for `reviewer=`. `--execute`
# cannot satisfy either; only the comment can.

#: One per reviewer, posted after the milestone reached zero: product (80),
#: measurement (b5) and quality (1d) each review. b5 took the third seat from
#: the retired market account, 5b, by product's ruling on #1071.
REVIEW_LINE = re.compile(r"^Post-zero-review: (\S+) reviewer=policyforge-(\w+)\s*$")
POST_ZERO_REVIEWERS = ("80", "b5", "1d")

#: The #226 re-measure of every figure in the notes, naming the train SHA it
#: was done at. It must be the current train tip: a figure is a fact about a
#: moment, and only one taken after the last merge may ship.
MEASURE_LINE = re.compile(
    r"^Notes-measured-SHA: ([0-9a-f]{40}) release=(\S+) reviewer=policyforge-(\w+)\s*$"
)


#: The GitHub logins whose comments on the tracking issue count as records
#: (80's ruling on #383): the account every session posts as, and the user's.
#: By LOGIN, an identity, not by `author_association`, which is a role any
#: future collaborator would hold. The repository is public: without this,
#: a stranger's later "Release-install: <head> release=X result=passed"
#: overrode a real FAILED and opened the approval wait and the tag
#: (policyforge-ba and policyforge-b5 on #383, separately).
RECORD_AUTHORS = frozenset({"rdazzlebot", "rdazzleman"})

#: The same rule on Forgejo, where each session posts as its own bot: five of
#: the team's accounts and the user's own login, each measured to exist there
#: (#7). `rdazzlebot` has no account on Forgejo, so it is not listed; nor is
#: the retired 5b, so it cannot write a release record (#1071).
FORGEJO_RECORD_AUTHORS = frozenset(
    {"rdazzleman", *(f"policyforge-{h}" for h in ("80", "1d", "9b", "ba", "b5"))}
)


def _tracking_records(
    ctx: Context, only: frozenset[str] | None = None
) -> list[tuple[str, int, str]]:
    """(created_at, position, last non-empty line) for every comment on the
    tracking issue by a `RECORD_AUTHORS` login, in the order GitHub lists them.
    `only` narrows the logins further (#242: an acknowledgment counts only
    from the user's own login), and leaves the ignored-records note alone.

    `position` breaks a same-second tie by comment order, never by the line's
    text, which put "passed" after "FAILED" (ba on #383). Comments by anyone
    else are not records: they are ignored, and kept in `ctx.notes` so each
    gate can say it ignored them (`_ignored`)."""
    if not ctx.tracking:
        return []
    if ctx.forge == "forgejo":
        # issues/N/comments returns every plain comment in one answer; it
        # ignores `limit` and `page` (measured on #7), so it is read once.
        status, body, _ = ctx.forgejo(
            "GET", f"/repos/{FORGEJO_REPO}/issues/{ctx.tracking}/comments", None
        )
        comments = body if status == 200 and isinstance(body, list) else []
        out = "\n".join(
            json.dumps([c.get("created_at"), c.get("body"), (c.get("user") or {}).get("login")])
            for c in comments
        )
        authors = FORGEJO_RECORD_AUTHORS if only is None else FORGEJO_RECORD_AUTHORS & only
    else:
        out = ctx.run(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{release_check.REPOSITORY}/issues/{ctx.tracking}/comments",
                "--jq",
                ".[] | [.created_at, .body, .user.login] | @json",
            ]
        ).stdout
        authors = RECORD_AUTHORS if only is None else RECORD_AUTHORS & only
    records: list[tuple[str, int, str]] = []
    ignored: list[list[str]] = []
    for position, line in enumerate((out or "").splitlines()):
        try:
            created, body, login = json.loads(line)
        except ValueError:
            continue
        lines = [x.strip() for x in (body or "").splitlines() if x.strip()]
        if not lines:
            continue
        if login in authors:
            records.append((created, position, lines[-1]))
        else:
            ignored.append([str(login), lines[-1]])
    if only is None:
        ctx.notes["ignored records"] = json.dumps(ignored)
    return records


def _ignored(ctx: Context, pattern: re.Pattern[str]) -> list[str]:
    """A measured line for each record-shaped line `pattern` matches that was
    posted by someone outside `RECORD_AUTHORS`: said, not silently dropped."""
    ignored = json.loads(ctx.notes.get("ignored records") or "[]")
    return [
        f"IGNORED a record by {login} (not in {sorted(RECORD_AUTHORS)}): {line[:80]}"
        for login, line in ignored
        if pattern.match(line)
    ]


def _milestone_zero_at(ctx: Context) -> str:
    """When the milestone reached zero: the latest `closed_at` among its issues."""
    if ctx.forge == "forgejo":
        milestone, _ = _fj_milestone(ctx)
        if milestone is None:
            return ""
        closed = _fj_list(
            ctx,
            f"/repos/{FORGEJO_REPO}/issues?state=closed&type=issues&milestones={milestone['id']}",
        )
        stamps = [i["closed_at"] for i in closed or [] if i.get("closed_at")]
        return max(stamps) if stamps else ""
    repo = release_check.REPOSITORY
    milestones = ctx.run(["gh", "api", f"repos/{repo}/milestones?state=all&per_page=100"]).stdout
    milestone, _ = pick_milestone(json.loads(milestones or "[]"), ctx.version)
    if milestone is None:
        return ""
    number = milestone["number"]
    out = ctx.run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{repo}/issues?milestone={number}&state=closed&per_page=100",
            "--jq",
            ".[] | select(.pull_request|not) | .closed_at",
        ]
    ).stdout
    stamps = [s.strip() for s in (out or "").splitlines() if s.strip()]
    return max(stamps) if stamps else ""


def _post_zero_reviewed(ctx: Context) -> Check:
    if not ctx.tracking:
        return Check(False, ["no --tracking-issue given, so there is no record to read"])
    zero_at = _milestone_zero_at(ctx)
    after = {
        match.group(2)
        for created, _position, line in _tracking_records(ctx)
        if (match := REVIEW_LINE.match(line))
        and match.group(1) == ctx.version
        and zero_at
        and created > zero_at
    }
    missing = [h for h in POST_ZERO_REVIEWERS if h not in after]
    return Check(
        bool(zero_at) and not missing,
        [
            f"milestone {ctx.version} reached zero at {zero_at or '?'}",
            f"post-zero reviews on #{ctx.tracking} after it: {sorted(after) or 'none'}",
            f"missing (each posts `Post-zero-review: {ctx.version} reviewer=policyforge-<handle>` "
            f"as a comment's last line): {missing or 'none'}",
            *_ignored(ctx, REVIEW_LINE),
        ],
    )


def _notes_measured(ctx: Context) -> Check:
    if not ctx.tracking:
        return Check(False, ["no --tracking-issue given, so there is no record to read"])

    branches = _train_branches(ctx)
    valid_tips, refused = _train_tips(ctx, branches)
    if refused:
        return refused

    train = next(iter(valid_tips.keys())) if valid_tips else branches[0]
    tip = valid_tips.get(train, "")

    measured = [
        (created, position, match.group(1))
        for created, position, line in _tracking_records(ctx)
        if (match := MEASURE_LINE.match(line)) and match.group(2) == ctx.version
    ]
    latest = max(measured)[2] if measured else ""
    return Check(
        bool(tip) and latest == tip,
        [
            f"train tip origin/{train} ON THE SERVER: {tip[:12] or '?'}",
            f"latest `Notes-measured-SHA:` for {ctx.version} on #{ctx.tracking}: "
            f"{latest[:12] or 'none'} "
            "(must be the tip: a measurement before the last merge may be stale)",
            *_ignored(ctx, MEASURE_LINE),
        ],
    )
