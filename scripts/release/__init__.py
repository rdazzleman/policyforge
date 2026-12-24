"""Cut a release as an ordered list of gated steps, not a remembered procedure.

WHY THIS EXISTS (#255, split from #198). The cut used to be prose in
CONTRIBUTING.md: assemble the changelog, bump the version, merge to main,
tag, update the formula, install it, push it, check it. #198's evidence was
a step skipped because nothing made it come first -- the container install
at 1.6.0 ran only because the user asked. `release_check.py` (#200) made the
skip VISIBLE after the fact; this makes it impossible, because each step
checks the one before it actually happened.

THE CONTRACT, stated once and held by every step:

- **Each step has a GATE that must hold before it acts, and a POSTCONDITION
  checked after.** Both compare values and print them. None reads an exit
  status and calls it a result -- the `cmd; echo; tail` shape
  `release_check.py`'s header records.
- **A step whose postcondition already holds is reported done and skipped**,
  so re-running after an interruption, or after the user's merge to main,
  resumes where the release actually is.
- **`--dry-run` is the default.** It evaluates gates until the first step
  that would ACT, then lists the rest as not reached, "reached k of N". A
  later gate evaluated against a state an earlier step has not produced
  would be a measurement of nothing.
- **An OUTWARD step -- one that changes something outside this clone (a
  push, the tag, a record posted) -- needs `--execute` AND its key typed.** A
  stray invocation cannot cut a release. **`release-pr`'s key is asked
  BEFORE the changelog step writes anything** (policyforge-ba on #348):
  declining it after the cut was written left a dirty tree that stopped
  every re-run at clean-tree. A cut interrupted any other way (a failed
  postcondition, Ctrl-C) still stops there, and clean-tree prints the
  `git restore` that puts it back rather than running it.
- **The train is read from the server** (`git ls-remote`), never from this
  clone's `origin/*` refs, which answer about the last fetch.
- **The script never merges to main.** Final approval to main is the user's,
  on Forgejo, and the branch protection makes it impossible anyway. That step is a WAIT:
  it reports what it is waiting for and exits 5, and a re-run after the
  user's merge continues.

TWO INSTALL TESTS (the user's ruling on #255, relayed by 80), the first of
them BEFORE the user's approval ("Install first", the user to 1d directly,
2026-09-25, #381): the release PR HEAD's archive is installed in a clean
container and the result posted on the tracking issue as a
`Release-install:` record, so the user approves main with it in hand. The
wait refuses a head that moved after the install (the installed SHA is read
from the record, never fetched at the moment of checking), and main's step
then proves its merge tree is that head's, so the install carries across the
merge. Then the tag's archive is installed, the second test.

THE CUT'S OWN RUNS (#578): `export.yml` and `macos-wheels.yml` don't run on
every release/** push. Once the release PR is open, `cut-runs` dispatches
them on the cut branch, and the wait for the user's merge refuses until each
one's latest run at HEAD has succeeded (product's ruling on 578). It refuses
the same way until the install, the runtime image and the Pythons have passed.

THE RUNTIME IMAGE (product's ruling 814/11770): `head-image` builds the image
from the approval commit on this machine, since the lab runner has no Docker,
and posts a `Release-image:` record. The check itself is `mcp_smoke.check_image`.

ON FORGEJO ALONE (#90; the user, to 9b directly, 2026-09-29: "Yes, local
first"): the cut never reaches GitHub. The steps that do, directly or
through a mirror (P, the CI candidate, policyforge-public's main and tag,
the tap, the published-formula check), are `scripts/publish_public.py`'s,
which the user runs after this release's tag; here they are DEFERRED:
printed in the plan, never evaluated, and named in a
`Release-local:` record on the tracking issue. The public mode that ran them
here, with a second builder of P, was retired (847). Both installs run from
Forgejo archives that the HOST fetches with the operator's token and proves
are the commit's tree, blob by blob; the container gets the file, read-only,
and checks its sha256 itself -- never the token or a Forgejo URL. The tag
goes to Forgejo. Needs `--formula` (without it the base formula comes from
GitHub) and `--tracking-issue`; `--forge forgejo` and `--publish local` are
the only values those flags take.

EXIT CODES: 0 done; 5 waiting on the user; 6 an outward step not confirmed;
10+i a failed gate at step i; 40+i a failed postcondition at step i; 2 a
version that is not X.Y.Z. A wrong tree is not a refusal before the steps:
it fails at step 2 (clean-tree), and there is no platform check -- a
Windows host with Docker is what the container steps need.

THE PACKAGE (827): one module per step group, each importing what it reads
from the others: `engine` (`Check`, `Step`, `Context`, `run_steps` and the
constants), `forge`, `cut`, `pr`, `public`, `install`, `ci`, `tap`, `review`,
`website` (the site record and the user's site push), `plan` (the step list),
`seams` (the real callables a `Context` is built with) and `cli` (`main`). Every
top-level name of every module is also a name of the package, so `release.X`
reads as it did when this was one file. Setting one sets it in every module
holding the same object under that name too, so a test's patch of
`release._real_run` reaches the code that calls it, and its undo puts the
original back there; deleting one deletes it there too, and setting it again
puts it back in those modules.

Usage:

    python scripts/release 1.9.0 --formula F --tracking-issue N             # dry-run
    python scripts/release 1.9.0 --formula F --tracking-issue N --execute   # act
"""

from __future__ import annotations

import sys
import types

from . import (
    ci,
    cli,
    cut,
    engine,
    forge,
    install,
    plan,
    pr,
    public,
    review,
    seams,
    tap,
    website,
)

#: In the order they build on each other.
_MODULES = (
    engine,
    forge,
    cut,
    pr,
    public,
    review,
    seams,
    install,
    ci,
    tap,
    website,
    plan,
    cli,
)
_MISSING = object()

for _module in _MODULES:
    for _name, _value in vars(_module).items():
        if _name.startswith("__"):
            continue
        if globals().setdefault(_name, _value) is not _value:
            raise ImportError(f"release.{_module.__name__}.{_name} is not release.{_name}")
del _module, _name, _value


#: The modules a name was deleted from, so setting it again puts it back there.
_DELETED: dict[str, list[types.ModuleType]] = {}


def _holding(name: str, value: object) -> list[types.ModuleType]:
    return [m for m in _MODULES if vars(m).get(name, _MISSING) is value]


class _Package(types.ModuleType):
    """The package, setting a name in each module that reads it as well."""

    def __setattr__(self, name: str, value: object) -> None:
        old = self.__dict__.get(name, _MISSING)
        holders = _DELETED.pop(name, []) if old is _MISSING else _holding(name, old)
        for module in holders:
            setattr(module, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        old = self.__dict__.get(name, _MISSING)
        if old is not _MISSING:
            _DELETED[name] = _holding(name, old)
            for module in _DELETED[name]:
                delattr(module, name)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _Package
