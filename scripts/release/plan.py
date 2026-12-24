"""The cut's steps, in order."""

from __future__ import annotations

from .ci import CI_REPO, _check_image, _image_checked, _pythons_tested, _run_pythons
from .cut import (
    _assemble,
    _bump,
    _bump_ready,
    _bumped,
    _changelog_cut,
    _commands_doc_current,
    _commands_doc_ready,
    _fragments_ready,
    _generate_commands_doc,
    _pins_current,
    _pins_ready,
    _rehearsed,
    _repin,
    _train_tree,
)
from .engine import (
    ACT,
    CHECK,
    DEFER,
    DEFERRED_LOCAL,
    WAIT,
    Check,
    Context,
    Step,
    _all,
)
from .forge import _milestone_open
from .install import (
    _head_install_ready,
    _head_installed,
    _install_candidate_local,
    _install_check,
    _install_head,
    _local_recorded,
    _record_local,
    _tag,
    _tagged,
)
from .pr import (
    _cut_runs_dispatched,
    _cut_runs_succeeded,
    _cut_runs_title,
    _cut_runs_would,
    _dispatch_cut_runs,
    _main_merged,
    _no_tag,
    _open_pr,
    _pr_open,
    _pr_ready,
    _pr_still_open,
)
from .review import _notes_measured, _post_zero_reviewed
from .tap import _resources_match_lock
from .website import _site_checked, _site_push


def steps() -> list[Step]:
    """The cut, in order. The order is the point: nothing here is optional.

    A release is cut on Forgejo alone (#90): the installs and the tag read
    and write Forgejo, and each step `scripts/publish_public.py` owns
    (`DEFERRED_LOCAL`) stays in the plan as a DEFER that names it (847).
    None of them runs where it is listed: publish_public runs them, in its
    own order, after this cut's tag. A final step records the release, and
    what it left, on the tracking issue."""
    plan = _base_steps()
    keys = [s.key for s in plan]
    at = keys.index("head-install")
    plan[at:at] = [
        _deferred_step(
            "public-build",
            "build the public commit P from the tag's tree, guarded, on no server "
            "(its public-build)",
        ),
        _deferred_step(
            "pypi-dists",
            "build the PyPI sdist and wheel from P, check them, and print the `twine upload` "
            "line for the user to run; nothing is uploaded (its pypi-dists)",
        ),
        _deferred_step(
            "public-candidate",
            f"push a candidate with the release tree to {CI_REPO} and read GitHub's jobs "
            "on it (its ci-candidate and ci-result)",
        ),
    ]
    main_at = [s.key for s in plan].index("main") + 1
    plan[main_at:main_at] = [
        _deferred_step(
            "public-main",
            "put P on policyforge/policyforge-public main and tag it, after the user approves "
            "that P; its mirror carries them to GitHub (its public-main and public-tag)",
        )
    ]
    plan += [
        _deferred_step(
            "publish",
            "commit the formula to policyforge/homebrew-tap, whose mirror carries it to GitHub "
            "(its tap-commit and tap-mirrored)",
        ),
        _deferred_step(
            "release-check", "what a user installs is what was released (its release-check)"
        ),
        Step(
            "site-push",
            "print the user's push of the checked site commit, to run once publish_public.py "
            "has put this version on the tap and the mirror and the PyPI upload line has been run; "
            "nothing here pushes it",
            CHECK,
            _site_push,
            _site_push,
        ),
        Step(
            "local-record",
            "record the local release and what it deferred on the tracking issue",
            ACT,
            lambda c: _install_check(c, "", "candidate install"),
            _local_recorded,
            _record_local,
            outward=True,
            would="post the Release-local record naming the tag's commit, its tree and the "
            "deferred steps",
        ),
    ]
    assert [s.key for s in plan if s.kind == DEFER] == list(DEFERRED_LOCAL)
    return plan


def _deferred_step(key: str, title: str) -> Step:
    """A step of `scripts/publish_public.py`'s, named here and never run here."""
    return Step(
        key,
        title,
        DEFER,
        _deferred,
        _deferred,
        would=f"by scripts/publish_public.py, which the user runs from this release's tag: {title}",
    )


def _deferred(ctx: Context) -> Check:
    return Check(False, ["deferred: never evaluated"])


def _base_steps() -> list[Step]:
    return [
        Step("train-final", "the train is the release", CHECK, _milestone_open, _milestone_open),
        Step(
            "clean-tree",
            "standing on the pushed train, nothing uncommitted",
            CHECK,
            _train_tree,
            _train_tree,
        ),
        Step(
            "post-zero-review",
            "80, b5 and 1d each reviewed after the milestone reached zero",
            CHECK,
            _post_zero_reviewed,
            _post_zero_reviewed,
        ),
        Step(
            "notes-measured",
            "the #226 re-measure names the current train tip",
            CHECK,
            _notes_measured,
            _notes_measured,
        ),
        Step(
            "resources",
            "the formula's resources are the lock's, before anything installs with them",
            CHECK,
            _resources_match_lock,
            _resources_match_lock,
        ),
        Step(
            "changelog",
            "assemble changelog.d/ into `## X.Y.Z`",
            ACT,
            lambda c: _all(_fragments_ready(c), _rehearsed(c)),
            _changelog_cut,
            _assemble,
            would="assemble the fragments into CHANGELOG.md and remove them",
            commits_to="release-pr",
        ),
        Step(
            "version",
            "bump pyproject and __version__ together",
            ACT,
            _bump_ready,
            _bumped,
            _bump,
            would="set both version strings",
            commits_to="release-pr",
        ),
        Step(
            "install-pins",
            "point every install pin at this release (#413)",
            ACT,
            _pins_ready,
            _pins_current,
            _repin,
            would="rewrite each `<owner>/policyforge@vX.Y.Z` in the docs to this release",
            commits_to="release-pr",
        ),
        Step(
            "commands-doc",
            "generate docs/commands.md from click help (#629)",
            ACT,
            _commands_doc_ready,
            _commands_doc_current,
            _generate_commands_doc,
            would="generate docs/commands.md from click help",
            commits_to="release-pr",
        ),
        Step(
            "release-pr",
            "the cut, as a PR against main",
            ACT,
            _pr_ready,
            _pr_open,
            _open_pr,
            outward=True,
            would="commit, push the cut branch and open a PR against main",
        ),
        Step(
            "cut-runs",
            _cut_runs_title("forgejo"),
            ACT,
            _pr_open,
            _cut_runs_dispatched,
            _dispatch_cut_runs,
            # Outward: a dispatch starts runs on the server, outside this clone.
            outward=True,
            would=_cut_runs_would("forgejo"),
        ),
        Step(
            "head-install",
            "install the release PR's head from its Forgejo archive, before approval",
            ACT,
            _head_install_ready,
            _head_installed,
            _install_head,
            outward=True,
            would=(
                "fetch the head's archive from Forgejo, prove it is the cut's tree, install it "
                "with Homebrew in a container from that file, and post the result on the "
                "tracking issue"
            ),
        ),
        Step(
            "head-image",
            "the runtime image answers and holds nothing private, before approval",
            ACT,
            _head_installed,
            _image_checked,
            _check_image,
            outward=True,
            would=(
                "build the runtime image from the approval commit with private files planted in "
                "its context (run this invocation through the machine's queue, pfq), search it "
                "for them, run an MCP client against it, and post the record on the tracking issue"
            ),
        ),
        Step(
            "head-pythons",
            "the full suite on Python 3.11 and 3.13, before approval",
            ACT,
            _head_installed,
            _pythons_tested,
            _run_pythons,
            outward=True,
            would=(
                "run the full suite on the approval commit in python:3.11 and 3.13-slim "
                "containers, each a fresh unhashed install (run this invocation through the "
                "machine's queue, pfq), and post one record per version on the tracking issue"
            ),
        ),
        Step(
            "site",
            "the website was checked against the engine commit being released (--site)",
            CHECK,
            _site_checked,
            _site_checked,
        ),
        Step(
            "main",
            "the user merges the release PR, with the install result in hand",
            WAIT,
            lambda c: _all(
                _pr_still_open(c),
                _head_installed(c),
                _image_checked(c),
                _pythons_tested(c),
                _cut_runs_succeeded(c),
            ),
            _main_merged,
            would="the user's approval and merge of the release PR on Forgejo",
        ),
        Step(
            "tag",
            "tag main's merge commit on Forgejo",
            ACT,
            lambda c: _all(_head_installed(c), _site_checked(c), _no_tag(c)),
            _tagged,
            _tag,
            outward=True,
            would="create the annotated tag on main's merge commit and push it to Forgejo",
        ),
        Step(
            "candidate-install",
            "install the tag's Forgejo archive, the second install",
            ACT,
            _tagged,
            lambda c: _install_check(c, "", "candidate install"),
            _install_candidate_local,
            would=(
                "fetch the tag's archive from Forgejo, prove it is main's tree, and install it "
                "with Homebrew in a container from that file"
            ),
        ),
    ]
