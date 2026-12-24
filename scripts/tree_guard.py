"""Refuse to gate code that is not the tree the gate was run from.

The development install is editable: `pip install -e .` writes the absolute
path of *that* checkout's `src/` into the virtualenv, and every interpreter
from that virtualenv imports `policyforge` from there. That is the right
behavior in the checkout it was made from and a silent lie in any other.
Run `scripts/check.py` or a bare `pytest` inside a git worktree, and the
tests import the main checkout's source while reporting on the worktree's
tests: a branch's changes are never loaded, and the run says all-pass for
code it did not see.

Four sessions accepted such a pass on the same day before one of them
noticed. The fix for the run is `PYTHONPATH=<tree>/src`, which puts the
tree's source ahead of the pinned path; the fix for the trap is here — a
run whose `policyforge` resolves outside the tree it was invoked from stops
with a non-zero exit and says what to type, rather than passing quietly.

Shared by `scripts/check.py` and `tests/conftest.py`, since pytest is what
people reach for between full gates and so is the path most likely to lie.
Deliberately not a fix for the virtualenv or the `.pth`: the editable
install is correct for the checkout it was made in, and the guard is the
deliverable.

ONE NAMED EXCEPTION (806). The public snapshot ships without `tests/`, so
the private suite proves the public tree by running against an INSTALL of
it (`scripts/prove_install.py`): the checkout's tests, the export's code.
That is the opposite of what this guard stops, so it is spelled out and
narrow. `POLICYFORGE_PROVE_INSTALL` names the directory the install put
`policyforge` in; the run then REQUIRES `policyforge` to resolve under that
directory, and a run that resolves anywhere else, this checkout's `src/`
included, is refused exactly as before. The variable cannot name this
checkout's `src/`, and a name wide enough to contain it (the checkout's
root, its parent, the drive) does not let that source through either: the
exception is for a different tree, never a way to switch the guard off.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

#: Set by `scripts/prove_install.py` to the installed `policyforge` directory.
PROVE_INSTALL_ENV = "POLICYFORGE_PROVE_INSTALL"


def resolved_origin(name: str = "policyforge") -> Path | None:
    """Where `name` would be imported from in this interpreter, or None.

    `find_spec` rather than an import: the answer is wanted before anything
    from the package has been loaded, and resolving a top-level name
    imports nothing.
    """
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).resolve()


def foreign_source(
    origin: Path | None,
    root: Path,
    *,
    invocation: str,
    install: str | None = None,
) -> str | None:
    """The refusal to print when `origin` is not under `root/src`, else None.

    `invocation` is how the caller was run (`python scripts/check.py`,
    `pytest`), so the message can say exactly what to type instead.

    `install` is `POLICYFORGE_PROVE_INSTALL`'s value (806): when set, the run
    must resolve `policyforge` under THAT directory instead, and nowhere else.
    """
    root = root.resolve()
    if install:
        return _foreign_install(origin, root, Path(install).resolve(), invocation)
    expected = root / "src"
    if origin is not None and _is_under(origin, expected):
        return None

    found = str(origin) if origin is not None else "nowhere (policyforge is not importable)"
    src = str(expected)
    return (
        f"Refusing to run: `policyforge` resolves to\n"
        f"    {found}\n"
        f"but this run was started from\n"
        f"    {root}\n"
        f"so the checks would gate code that is not this tree. This happens in a git\n"
        f"worktree: the editable install pins the checkout it was made from. Put this\n"
        f"tree's source first on the path and run again:\n"
        f"    PYTHONPATH={src} {invocation}\n"
        f'    $env:PYTHONPATH = "{src}"; {invocation}        (PowerShell)\n'
    )


def _foreign_install(origin: Path | None, root: Path, install: Path, invocation: str) -> str | None:
    found = str(origin) if origin is not None else "nowhere (policyforge is not importable)"
    if _is_under(install, root / "src"):
        return (
            f"Refusing to run: {PROVE_INSTALL_ENV} names\n    {install}\n"
            f"which is this checkout's own src/. The variable is for proving an INSTALL of a\n"
            f"different tree (scripts/prove_install.py); for this tree, unset it.\n"
        )
    # A name wide enough to contain `src/` (this checkout's root, its parent, the
    # drive) still must not let this tree's own source answer for the install.
    own = origin is not None and _is_under(origin, root / "src")
    if origin is not None and _is_under(origin, install) and not own:
        return None
    return (
        f"Refusing to run: {PROVE_INSTALL_ENV} says this run proves the install at\n"
        f"    {install}\n"
        f"but `policyforge` resolves to\n"
        f"    {found}\n"
        + ("which is this checkout's own src/, whatever the variable names, so " if own else "so ")
        + f"the suite would not be running against that install. Run it with the\n"
        f"interpreter the install was made into, from `{invocation}`.\n"
    )


def install_from_env(environ: dict[str, str] | None = None) -> str | None:
    """`POLICYFORGE_PROVE_INSTALL`, or None when unset or empty."""
    return (environ if environ is not None else os.environ).get(PROVE_INSTALL_ENV) or None


def _is_under(path: Path, ancestor: Path) -> bool:
    try:
        path.relative_to(ancestor)
    except ValueError:
        return False
    return True
