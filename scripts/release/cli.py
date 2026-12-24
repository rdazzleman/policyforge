"""Cut a release as an ordered list of gated steps, not a remembered procedure.

The command line: `main`. Its first docstring line is the package's, since
`main` describes itself with this module's.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import mcp_smoke
import release_check

from .ci import _real_ci_legs, _real_run_python
from .cut import _real_rehearse
from .engine import DEFER, Context, run_steps
from .install import _real_install
from .plan import steps
from .seams import _real_fetch_archive, _real_forgejo, _real_run, _real_status, userinfo_refusal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="the version to cut, e.g. 1.6.1")
    parser.add_argument("--execute", action="store_true", help="act; without it, a dry run")
    parser.add_argument(
        "--tracking-issue",
        type=int,
        help="the issue holding the post-zero reviews and the notes re-measure",
    )
    parser.add_argument(
        "--formula",
        type=Path,
        help="the regenerated, lock-reconciled formula to cut from (default: the published one)",
    )
    parser.add_argument(
        "--site",
        help=(
            "<site commit>@<engine tip>, each a full 40-hex sha: the website was checked "
            "against the engine commit being released (the release PR's head). The cut "
            "will not tag without it, and prints the site push for you after the publish "
            "steps, to run after publish_public.py has put the version on the tap and the "
            "mirror and you have run the PyPI upload line it printed"
        ),
    )
    parser.add_argument(
        "--forge",
        choices=("forgejo",),
        default="forgejo",
        help=(
            "where the cut reads and writes: the milestone, the train, the tracking records, "
            "the release PR, main, the tag and both installs. Forgejo is the only one."
        ),
    )
    parser.add_argument(
        "--publish",
        default="local",
        help=(
            "local, the only mode: the release is cut, tagged and installed on Forgejo. "
            "What reaches GitHub is scripts/publish_public.py's."
        ),
    )
    args = parser.parse_args(argv)
    if args.publish != "local":
        parser.error(
            f"--publish {args.publish}: retired; the public release is "
            "scripts/publish_public.py's, run from this release's tag"
        )
    if args.site is not None and release_check.parse_site_record(args.site) is None:
        parser.error(f"--site {args.site!r}: not <site commit>@<engine tip>, each a 40-hex sha")
    if args.formula is not None and not args.formula.is_file():
        parser.error(f"--formula {args.formula}: no such file")
    # Each refused here rather than at the step: without --formula the base
    # formula is fetched from GitHub, which this release never asks.
    missing = [
        flag
        for flag, given in (
            ("--formula", args.formula is not None),
            ("--tracking-issue", args.tracking_issue is not None),
        )
        if not given
    ]
    if missing:
        parser.error(f"release needs {', '.join(missing)}")
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        print(f"release: {args.version!r} is not X.Y.Z")
        return 2
    ctx = Context(
        version=args.version,
        run=_real_run,
        status_of=_real_status,
        hash_url=release_check.hash_of,
        install=_real_install,
        run_python=_real_run_python,
        run_image=mcp_smoke.check_image,
        ci_legs=_real_ci_legs,
        tracking=args.tracking_issue,
        site=args.site,
        formula_path=args.formula,
        forge=args.forge,
        forgejo=_real_forgejo,
        fetch_archive=_real_fetch_archive,
        rehearse=_real_rehearse,
    )
    if not os.environ.get("FORGEJO_TOKEN", "").strip():
        print("release: Forgejo needs FORGEJO_TOKEN (your own bot's token)")
        return 2
    if why := userinfo_refusal(ctx.forgejo_url):
        print(f"release: FORGEJO_URL is {why}")
        return 2
    print(f"release {ctx.tag}: {'EXECUTE' if args.execute else 'DRY RUN (nothing will change)'}")
    plan = steps()
    print(
        "Forgejo only (#90). Left to scripts/publish_public.py: "
        + ", ".join(s.key for s in plan if s.kind == DEFER)
    )
    if not args.execute:
        # The whole order first: a dry run stops at the first step that would
        # act, so without this it would never show what comes after (#381).
        print("\nThe cut, in order:")
        for index, step in enumerate(plan, 1):
            kind = step.kind + (", outward" if step.outward else "")
            print(f"  {index:>2}. {step.key}: {step.title} [{kind}]")
    return run_steps(plan, ctx, execute=args.execute)
