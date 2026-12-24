"""The formula's resources against the lock, and the check that what a user
installs is what was released (which `scripts/publish_public.py` runs after
it publishes the tap; 847).
"""

from __future__ import annotations

import sys

import release_check

from .engine import Check, Context
from .pr import _base_formula


def _resources_match_lock(ctx: Context) -> Check:
    """The lock decides (CONTRIBUTING): every formula resource pinned as the lock pins it.

    **Checked before the cut is written, not after the tag** (#389).
    `_formula` rewrites only `url`, `sha256`, `homepage` and `version`, so
    every install this script runs uses the base formula's resource pins.
    Checked after the tag, a runtime-dependency change would have been
    installed against the previous release's pins, approved, and tagged
    before anything said so. It sits before `changelog`, so a mismatch
    refuses before the release PR exists (policyforge-ba on #419).

    What is read is the base formula, `--formula` if given, else the
    published one (`_base_formula`), or the candidate once one exists,
    which carries the same pins. The output names which."""
    formula = ctx.notes.get("candidate_formula") or _base_formula(ctx)
    source = (
        "the candidate formula"
        if ctx.notes.get("candidate_formula")
        else (f"--formula {ctx.formula_path}" if ctx.formula_path else "the published formula")
    )
    have = release_check.formula_resources(formula)
    pins = release_check.lock_pins((ctx.root / release_check.LOCK).read_text(encoding="utf-8"))
    mismatched = sorted(n for n in set(have) & set(pins) if have[n] != pins[n])
    unlocked = sorted(set(have) - set(pins))
    return Check(
        bool(have) and not mismatched and not unlocked,
        [
            f"formula resources {len(have)} (must be > 0), lock pins {len(pins)}",
            f"read from {source}",
            f"version mismatches with {release_check.LOCK}: {mismatched or 'none'}",
            f"in the formula and in no lock: {unlocked or 'none'}",
            *(
                []
                if not (mismatched or unlocked)
                else [
                    "regenerate the formula's resource stanzas from the lock before cutting: "
                    "the install would otherwise test pins nobody is releasing (#389). "
                    "Run `brew update-python-resources`, reconcile every resource to the "
                    "lock (CONTRIBUTING), and pass that file with --formula PATH"
                ]
            ),
        ],
    )


def _release_check_passes(ctx: Context) -> Check:
    code = ctx.run(_release_check_argv(ctx)).returncode
    return Check(code == 0, [f"release_check.py --version {ctx.version}: exit {code} (must be 0)"])


def _release_check_argv(ctx: Context) -> list[str]:
    # `--version`, not a positional: the 1.6.1 cut passed it positionally,
    # argparse exited 2 on the usage error, and the final check never ran
    # (#415). The test parses this argv with release_check's own parser.
    return [
        sys.executable,
        str(ctx.root / "scripts" / "release_check.py"),
        "--version",
        ctx.version,
    ]
