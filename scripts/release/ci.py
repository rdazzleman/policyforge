"""What CI said: the run for a commit, its summary, the Python legs, the image
check and the post on the tracking issue.
"""

from __future__ import annotations

import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import release_check

from .engine import FORGEJO_REPO, FORGEJO_URL, Check, Context
from .install import _installed_commit
from .review import _tracking_records
from .seams import _real_forgejo, _real_run

# --- GitHub's results, read through ops' ci-read (#326, #398) ------------------------

#: The private test repo whose release/X.Y.Z carries a candidate to GitHub's
#: Actions, and ops' ci-read workflow, the only holder of the user's read token.
CI_REPO = "policyforge/policyforge-ci"
CI_URL = f"{FORGEJO_URL}/{CI_REPO}.git"
OPS_REPO = "policyforge/ops"
CI_READ_WORKFLOW = "ci-read.yml"

_CI_RUN = re.compile(
    r"^## (?P<name>.+?) #\d+\s+(?P<branch>\S+) (?P<sha>[0-9a-f]{7,40})\s+"
    r"(?P<status>[^/\s]+)/(?P<conclusion>\S+)"
)
_CI_JOB = re.compile(r"^- (?P<mark>[^:]+): (?P<name>.+)$")
#: Forgejo's job log starts each line with the runner's timestamp.
_LOG_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")


def ci_run_for(summary: str, branch: str, candidate: str, workflow: str = "ci") -> dict | None:
    """The newest run of `workflow` in ci-read's summary on `branch` at
    `candidate`, as {status, conclusion, jobs: [(mark, name)]}, or None.
    ci-read prints runs newest first and each run's sha as 8 hex digits, so a
    run matches on the branch, that prefix of the candidate AND the workflow's
    name: one push starts several workflows at the same sha (`macos-wheels`,
    `single-commit export`, `ci`), and only `ci` carries the pytest legs."""
    run = None
    for line in summary.splitlines():
        line = _LOG_STAMP.sub("", line.rstrip())
        header = _CI_RUN.match(line)
        if header:
            if run is not None:
                return run
            if (
                header["name"] == workflow
                and header["branch"] == branch
                and candidate.startswith(header["sha"])
            ):
                run = {"status": header["status"], "conclusion": header["conclusion"], "jobs": []}
            continue
        job = _CI_JOB.match(line)
        if run is not None and job:
            run["jobs"].append((job["mark"].strip(), job["name"].strip()))
    return run


def read_ci_summary(forgejo: Callable, sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Dispatch ops' ci-read, wait for it, and return its job log: the
    summary it prints. None when any of that fails, which a caller reads as
    "not yet", never as a result."""
    status, body, _ = forgejo(
        "POST",
        f"/repos/{OPS_REPO}/actions/workflows/{CI_READ_WORKFLOW}/dispatches",
        {"ref": "main", "inputs": {"runs": "10"}, "return_run_info": True},
    )
    run_id = body.get("id") if status == 201 and isinstance(body, dict) else None
    if not run_id:
        return None
    for _ in range(40):
        status, run, _ = forgejo("GET", f"/repos/{OPS_REPO}/actions/runs/{run_id}", None)
        if (
            status == 200
            and isinstance(run, dict)
            and run.get("status") not in (None, "", "waiting", "running", "blocked")
        ):
            break
        sleep(15)
    else:
        return None
    status, jobs, _ = forgejo("GET", f"/repos/{OPS_REPO}/actions/runs/{run_id}/jobs", None)
    jobs = jobs.get("jobs") if isinstance(jobs, dict) else jobs
    if status != 200 or not jobs:
        return None
    status, text, _ = _real_forgejo(
        "GET", f"/repos/{OPS_REPO}/actions/jobs/{jobs[0]['id']}/logs", None, text=True
    )
    return text if status == 200 and isinstance(text, str) else None


# --- the full suite on the Pythons nothing else tests, before approval (#242) ---------

#: `requires-python` claims >=3.11, and only 3.12 (CI) and 3.14 (the local
#: gates) are tested per change. So each release runs the FULL suite on the
#: rest once, before the user is asked to approve main (80's ruling 3955).
CUT_PYTHONS = ("3.11", "3.13")
#: The extras CI's lock installs (requirements/ci.txt's header; a test holds
#: them equal), installed here FRESH and unhashed: what a user `pip install`ing
#: on that version actually gets (80's ruling 3961, (A)).
CUT_EXTRAS = "dev,mcp,litellm,bedrock,vertex"
PYTHON_RESULTS = ("passed", "FAILED", "install-failed", "did-not-run")
PYTHON_LINE = re.compile(
    r"^Release-python: ([0-9a-f]{40}) release=(\S+) python=(3\.\d+) "
    r"result=(passed|FAILED|install-failed|did-not-run)(?: candidate=([0-9a-f]{40}))?\s*$"
)
#: A red version is a release blocker unless the USER acknowledges it at the
#: cut (3955), on the tracking issue, from their own login only.
ACKNOWLEDGER = "rdazzleman"
PYTHON_ACK_LINE = re.compile(
    r"^Release-python-acknowledged: ([0-9a-f]{40}) release=(\S+) python=(3\.\d+)\s*$"
)


def _python_results(ctx: Context, sha: str) -> dict[str, str]:
    """{version: the latest recorded result} for this release at `sha`."""
    results: dict[str, str] = {}
    for _, _, line in sorted(_tracking_records(ctx)):
        found = PYTHON_LINE.match(line)
        if found and found[2] == ctx.version and found[1] == sha:
            results[found[3]] = found[4]
    return results


def _python_candidates(ctx: Context, sha: str) -> dict[str, tuple[str, str]]:
    """{version: (latest result, the candidate it was read from)} at `sha`; the
    candidate is "" for a record from a local run."""
    latest: dict[str, tuple[str, str]] = {}
    for _, _, line in sorted(_tracking_records(ctx)):
        found = PYTHON_LINE.match(line)
        if found and found[2] == ctx.version and found[1] == sha:
            latest[found[3]] = (found[4], found[5] or "")
    return latest


def _pythons_tested(ctx: Context) -> Check:
    """Every version in CUT_PYTHONS has a record for the approval commit,
    and each passed or was acknowledged by the user. A record for another
    commit is stale: the head moved, so it says nothing about this one."""
    sha = _installed_commit(ctx)
    results = _python_results(ctx, sha) if sha else {}
    acked = {
        found[3]
        for _, _, line in _tracking_records(ctx, only=frozenset({ACKNOWLEDGER}))
        if (found := PYTHON_ACK_LINE.match(line)) and found[2] == ctx.version and found[1] == sha
    }
    ok, measured = bool(sha), []
    # 3.12 and 3.14 have no local run, so a version outside CUT_PYTHONS counts
    # only when GitHub's leg for it was red and recorded (80's ruling on 398).
    extra = [v for v in LEG_PYTHONS if v not in CUT_PYTHONS and v in results]
    for version in (*CUT_PYTHONS, *extra):
        result = results.get(version, "")
        acknowledged = bool(result) and result != "passed" and version in acked
        ok = ok and (result == "passed" or acknowledged)
        measured.append(
            f"Python {version} on {sha[:12] or '?'}: {result or 'no record'}"
            + (" (acknowledged by the user)" if acknowledged else "")
        )
    return Check(ok, measured)


#: Every Python `requires-python` claims has one pytest leg on GitHub's CI. The
#: cut reads all four (#398): the two it would otherwise run locally, and the
#: two (3.12, 3.14) that are only there to show the set is whole and green.
LEG_PYTHONS = ("3.11", "3.12", "3.13", "3.14")


def _leg_job(version: str) -> str:
    return f"pytest (ubuntu-latest, {version})"


def _github_leg_results(ctx: Context, sha: str) -> tuple[dict[str, str], list[str], str]:
    """({version: "passed" or "FAILED"}, lines, candidate) from GitHub's legs.

    EMPTY, never a pass, unless GitHub's run on a candidate holding this
    commit's tree has settled all four legs, so every version runs locally
    when a leg is missing, skipped, still running, or the run unreadable. A red
    leg is different (80's ruling on 398): it was measured on the candidate's
    own commit and tree, and the local runs never re-test 3.12 or 3.14, so a
    local green would stand in for a red it did not measure. A red leg among
    the four, 3.12 and 3.14 included, is a FAILED result for that version and
    blocks, with no local run."""
    if ctx.ci_legs is None:
        return {}, [], ""
    jobs, lines, candidate = ctx.ci_legs(ctx, sha)
    if not jobs:
        return {}, [*lines, "falling back to the local runs on every version"], ""
    marks = {v: jobs.get(_leg_job(v), "missing") for v in LEG_PYTHONS}
    shown = [*lines, *(f"  {_leg_job(v)}: {marks[v]}" for v in LEG_PYTHONS)]
    red = [v for v in LEG_PYTHONS if marks[v] == "FAIL"]
    if red:
        results = dict.fromkeys(red, "FAILED")
        results.update({v: "passed" for v in LEG_PYTHONS if marks[v] == "success"})
        way_out = (
            f"BLOCKED: Python {', '.join(red)} red on GitHub's candidate {candidate[:12]}; "
            "nothing runs locally. The way out: a new candidate run on GitHub where "
            "every leg passes, or the user's acknowledgment on the tracking issue, "
            f"`Release-python-acknowledged: {sha} release={ctx.version} python=<version>`."
        )
        return results, [*shown, way_out], candidate
    unsettled = [v for v in LEG_PYTHONS if marks[v] != "success"]
    if unsettled:
        why = f"the legs can't stand in for the local runs (not settled green: {unsettled})"
        return {}, [*shown, f"{why}: running locally"], ""
    return dict.fromkeys(LEG_PYTHONS, "passed"), shown, candidate


def _real_ci_legs(ctx: Context, sha: str) -> tuple[dict[str, str], list[str], str]:
    """GitHub's jobs for the run on policyforge-ci's release/X.Y.Z, only when
    that candidate's TREE is `sha`'s and the run is on the candidate's own
    commit (ci-read prints each run's sha), with that candidate's commit.
    {} with the reason otherwise."""
    branch = f"release/{ctx.version}"
    ref = f"refs/heads/{branch}"
    tree = ctx.git("rev-parse", f"{sha}^{{tree}}")
    found = (ctx.run(["git", "-C", str(ctx.root), "ls-remote", CI_URL, ref]).stdout or "").split()
    tip = found[0] if found else ""
    if not tree:
        return {}, [f"no tree for the approval commit {sha[:12]}"], ""
    if not tip:
        return {}, [f"{CI_REPO} {branch} is absent: no candidate"], ""
    ctx.run(["git", "-C", str(ctx.root), "fetch", "-q", CI_URL, ref])
    held = ctx.git("rev-parse", f"{tip}^{{tree}}")
    if held != tree:
        return (
            {},
            [
                f"candidate {tip[:12]} holds tree {held[:12] or '?'}, not the approval "
                f"commit's {tree[:12]}"
            ],
            "",
        )
    summary = read_ci_summary(ctx.forgejo)
    if summary is None:
        return {}, ["ci-read could not be read this time"], ""
    run = ci_run_for(summary, branch, tip)
    if run is None:
        return {}, [f"no GitHub run on candidate {tip[:12]} yet"], ""
    if run["status"] != "completed":
        return {}, [f"GitHub's run on candidate {tip[:12]} is {run['status']}, not completed"], ""
    said = f"GitHub's run on candidate {tip[:12]} (tree {tree[:12]}): completed/{run['conclusion']}"
    return {name: mark for mark, name in run["jobs"]}, [said], tip


def _run_pythons(ctx: Context) -> None:
    """Run the full suite on each version without a passed record for the
    approval commit, and post one record per version on the tracking issue.
    The tree goes in as the host's own archive of that commit."""
    sha = _installed_commit(ctx)
    if not sha:
        return
    work = Path(tempfile.mkdtemp())
    tar = work / "tree.tar"
    ctx.run(
        [
            "git",
            "-C",
            str(ctx.root),
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "archive",
            "--format=tar",
            "-o",
            str(tar),
            sha,
        ]
    )
    done = _python_results(ctx, sha)
    recorded = _python_candidates(ctx, sha)
    github, source, candidate = _github_leg_results(ctx, sha)
    for line in source:
        print(f"      {line}")
    for version in (
        *CUT_PYTHONS,
        *(v for v in LEG_PYTHONS if v in github and v not in CUT_PYTHONS),
    ):
        if version in github:
            result = github[version]
            # A re-run of the step on the same candidate adds nothing: the
            # record is already there, and a duplicate FAILED would read as a
            # second failure (b5 on 398).
            # 3.12 and 3.14 are recorded only to supersede an earlier red one.
            only_to_supersede = version not in CUT_PYTHONS and version not in done
            if recorded.get(version) == (result, candidate) or (
                result == "passed" and (done.get(version) == "passed" or only_to_supersede)
            ):
                continue
            shown = "\n".join(f"    {line}" for line in source)
            _post_tracking(
                ctx,
                f"The full suite on Python {version}, read from GitHub's "
                f"`{_leg_job(version)}` leg over a candidate holding the {ctx.version} approval "
                f"commit `{sha}`'s tree, by `scripts/release`: **{result}**.\n\n"
                f"{shown}\n\n"
                f"Release-python: {sha} release={ctx.version} python={version} "
                f"result={result} candidate={candidate}",
            )
            continue
        if done.get(version) == "passed" or "FAILED" in github.values():
            continue
        result, lines = ctx.run_python(version, tar)
        result = result if result in PYTHON_RESULTS else "FAILED"
        shown = "\n".join(f"    {line}" for line in lines[-12:])
        _post_tracking(
            ctx,
            f"The full suite on Python {version} (`python:{version}-slim`, a fresh unhashed "
            f"install of `.[{CUT_EXTRAS}]`) over the {ctx.version} approval commit `{sha}`, "
            f"by `scripts/release`: **{result}**.\n\n{shown}\n\n"
            f"Release-python: {sha} release={ctx.version} python={version} result={result}",
        )


IMAGE_LINE = re.compile(
    r"^Release-image: ([0-9a-f]{40}) release=(\S+) result=(passed|FAILED|did-not-run)\s*$"
)


def _image_checked(ctx: Context) -> Check:
    """The latest image record for the approval commit passed. A record for
    another commit is stale: the head moved, so it says nothing about this one."""
    sha = _installed_commit(ctx)
    result = ""
    for _, _, line in sorted(_tracking_records(ctx)):
        found = IMAGE_LINE.match(line)
        if found and found[2] == ctx.version and found[1] == sha:
            result = found[3]
    return Check(
        bool(sha) and result == "passed",
        [f"runtime image on {sha[:12] or '?'}: {result or 'no record'}"],
    )


def _check_image(ctx: Context) -> None:
    """Check the image built from the approval commit, and post the record."""
    sha = _installed_commit(ctx)
    if not sha:
        return
    result, lines = ctx.run_image(ctx.root, sha)
    shown = "\n".join(f"    {line}" for line in lines)
    _post_tracking(
        ctx,
        f"The runtime image built from the {ctx.version} approval commit `{sha}`, with private "
        f"files planted in its context, by `scripts/release`: **{result}**.\n\n{shown}\n\n"
        f"Release-image: {sha} release={ctx.version} result={result}",
    )


def _post_tracking(ctx: Context, body: str) -> bool:
    """Post `body` on the tracking issue, on whichever forge the run uses."""
    if ctx.forge == "forgejo":
        status, _, _ = ctx.forgejo(
            "POST", f"/repos/{FORGEJO_REPO}/issues/{ctx.tracking}/comments", {"body": body}
        )
        return status == 201
    return (
        ctx.run(
            [
                "gh",
                "api",
                f"repos/{release_check.REPOSITORY}/issues/{ctx.tracking}/comments",
                "-f",
                f"body={body}",
            ]
        ).returncode
        == 0
    )


#: The in-container run. Setup failing (exit 4) is not a test result:
#: did-not-run. The install failing (exit 3) is a finding in itself: a user on
#: that version can't install the release. Any pytest failure exits 1.
_PYTHON_SCRIPT = "\n".join(
    [
        "set -u",
        "exec 2>&1",
        "export DEBIAN_FRONTEND=noninteractive PIP_ROOT_USER_ACTION=ignore",
        'setup() { echo "cut-python: setup failed: $1"; exit 4; }',
        "apt-get update -qq > /dev/null && apt-get install -y -qq --no-install-recommends git "
        "> /dev/null || setup apt",
        "mkdir /work && tar -xf /in/tree.tar -C /work && cd /work || setup tree",
        "git init -q && git add -A && git -c user.name=cut -c user.email=cut@example.invalid "
        "commit -qm 'the tree under test' || setup git",
        f'python -m pip install -e ".[{CUT_EXTRAS}]" > /tmp/pip.log 2>&1 '
        '|| { tail -8 /tmp/pip.log; echo "cut-python: the fresh install failed"; exit 3; }',
        "python --version",
        "python -m pytest -q -rs -n auto -p no:cacheprovider; t=$?",
        'echo "cut-python: pytest exit $t"',
        '[ "$t" = 0 ] || exit 1',
    ]
)


def _python_docker_argv(work: Path, version: str) -> list[str]:
    """The tree's directory read-only at /in and the script, nothing else: no
    `-e`, `--env` or `--env-file`, so no host variable (FORGEJO_TOKEN
    included) reaches the container, as `_docker_argv`."""
    return [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{work}:/in:ro",
        f"python:{version}-slim",
        "bash",
        "-c",
        _PYTHON_SCRIPT,
    ]


def _real_run_python(version: str, tar: Path) -> tuple[str, list[str]]:
    import shutil

    if shutil.which("docker") is None:
        return "did-not-run", ["docker is not on PATH"]
    proc = _real_run(_python_docker_argv(tar.parent, version))
    lines = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-15:]
    lines.append(f"docker exit status: {proc.returncode}")
    result = {0: "passed", 1: "FAILED", 3: "install-failed"}.get(proc.returncode, "did-not-run")
    return result, lines
