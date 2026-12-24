"""Run the private suite against an INSTALL of the public tree (806).

    python scripts/prove_install.py EXPORT [--venv DIR] [--no-deps] -- PYTEST_ARGS...

WHY. The public snapshot ships without `tests/`. What a person receives is
the exported tree, so the proof that it works is the private suite run
against that tree INSTALLED, not against this checkout's `src/`: a catalog
the export dropped by mistake fails the tests that read the installed bundle.
Product's ruling on 806 (806/11333): install the export into a
clean environment, run the suite against the installed package, print
`policyforge.__file__`, and assert it is under the export's install.

WHAT IT DOES.
1. Makes a fresh virtualenv at `--venv` (default: next to EXPORT), refusing
   one that already holds files, and an EXPORT that has been built in before
   (a leftover `build/` or `*.egg-info` would install files it no longer has).
2. Installs the hashed lock (`requirements/ci.txt`) and the hashed build
   requirements into it, wheels only, as ci.yml does, unless `--no-deps`
   (the caller has already put the dependencies there).
3. Installs EXPORT into it, NOT editable: `pip install --no-deps
   --no-build-isolation EXPORT`.
4. Asks that interpreter, isolated (`-I`, from a directory that is neither
   this checkout nor the export) where `policyforge` comes from, PRINTS it,
   and refuses unless it is inside the virtualenv and outside this
   checkout's `src/` and the export.
5. Runs `python -m pytest PYTEST_ARGS` in this checkout, with that
   interpreter, its scripts directory first on `PATH`, `PYTHONPATH` dropped,
   and `POLICYFORGE_PROVE_INSTALL` set to the installed directory.
   `tests/conftest.py` then refuses any run where `policyforge` resolves
   anywhere else (`scripts/tree_guard.py`), so a stale editable install
   cannot answer for the export.

WHAT IT CANNOT SEE. Tests that read this checkout's own tree by path
(`tests/fixtures`, and any scanner that names `src/` itself) still read the
checkout; they prove the checkout, not the export. A scanner that reads
through `tests/_source.py` follows the import, so it reads the install.

Nor does it see a test whose CHILD process is pointed at this checkout's
`src/`. `PYTHONPATH` beats site-packages, this script drops it for pytest
itself, and these tests set it again for the child they start, so the child
runs the checkout's code under the install's interpreter. Nothing refuses
them: the guard is in `conftest.py`, and only a child that runs pytest meets
it. They are `test_doctor`, `test_dotenv_providers`,
`test_escalation_isolation`, `test_fresh_corpus`, `test_litellm_map`,
`test_package_main`, `test_refusal_exit_shape`, `test_registry_usage_error`
and `test_sync_claims_topic`. So a green run says the suite passed against the
install, not that every test ran the install's code. `test_library`,
`test_names_stdout_cant_carry` and `test_zardoz_discover` take the path from
`policyforge.__file__` and so do follow the install; that is the shape to move
the others to.

So it does not claim a missing MODULE. `__main__.py` taken out of an install still
passes the four files that run `-m policyforge` (315 passed; eng3's measurement,
PR 837 comment 11567), for that reason. The claim is a missing catalog.

A test that shells out to a `policyforge` console script finds the
virtualenv's own only because `suite_env` puts the virtualenv's scripts
directory first on `PATH`; a virtualenv's interpreter does not add it.

EXIT: pytest's code when it ran; 2 when the install could not be made or
did not resolve where it must, before any test ran.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tree_guard import PROVE_INSTALL_ENV

REPO_ROOT = Path(__file__).resolve().parent.parent


class NotProven(RuntimeError):
    """The install did not come out as the export's, so no test should run."""


def venv_python(venv_dir: Path) -> Path:
    """The interpreter inside `venv_dir`, on either platform's layout."""
    for candidate in (venv_dir / "Scripts" / "python.exe", venv_dir / "bin" / "python"):
        if candidate.exists():
            return candidate
    raise NotProven(f"no interpreter found in {venv_dir}")


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None) -> str:
    done = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if done.returncode != 0:
        tail = (done.stdout + done.stderr).strip().splitlines()[-8:]
        raise NotProven(f"{' '.join(cmd[:4])} ... failed ({done.returncode}): " + " | ".join(tail))
    return done.stdout.strip()


def resolved_install(python: Path, neutral: Path) -> Path:
    """Where `python`, isolated and run from `neutral`, imports `policyforge` from."""
    out = _run(
        [str(python), "-I", "-c", "import policyforge; print(policyforge.__file__)"], cwd=neutral
    )
    return Path(out.splitlines()[-1]).resolve()


def check_resolution(origin: Path, venv_dir: Path, export: Path, root: Path) -> None:
    """Refuse unless `origin` is the virtualenv's copy and neither tree's source."""
    venv_dir, export, root = venv_dir.resolve(), export.resolve(), root.resolve()
    inside = _under(origin, venv_dir)
    in_checkout_src = _under(origin, root / "src")
    in_export = _under(origin, export)
    if not inside or in_checkout_src or in_export:
        raise NotProven(
            f"policyforge.__file__ is {origin}: not the install in {venv_dir} "
            f"(inside the venv {inside}, in this checkout's src {in_checkout_src}, "
            f"in the export {in_export})"
        )


def _under(path: Path, ancestor: Path) -> bool:
    try:
        path.relative_to(ancestor)
    except ValueError:
        return False
    return True


def install(export: Path, venv_dir: Path, *, deps: bool, root: Path = REPO_ROOT) -> Path:
    """Make the clean environment with `export` installed in it; return its python."""
    if venv_dir.exists() and any(venv_dir.iterdir()):
        raise NotProven(f"{venv_dir} exists and isn't empty")
    # pip builds a directory in place and setuptools leaves `build/` behind; a
    # second build reuses it, so a file the export has since lost would still
    # be installed. Refuse rather than prove a tree that is not the export's.
    traces = (export / "build", *export.glob("*.egg-info"), *export.glob("src/*.egg-info"))
    left = [p for p in traces if p.exists()]
    if left:
        raise NotProven(
            f"{export} has been built in before ({', '.join(p.name for p in left)}): "
            "a stale build/ can install files the export no longer has; export it afresh"
        )
    venv.EnvBuilder(with_pip=True, clear=False).create(venv_dir)
    python = venv_python(venv_dir)
    pip = [str(python), "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    if deps:
        for lock in ("requirements/ci.txt", "requirements/build.txt"):
            _run([*pip, "--require-hashes", "--only-binary", ":all:", "-r", str(root / lock)])
    _run([*pip, "--no-deps", "--no-build-isolation", str(export)])
    return python


def suite_env(python: Path, origin: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """The environment the suite runs in.

    The install is named for the tree guard; `PYTHONPATH` is dropped (a path
    ahead of the install would shadow it); and the virtualenv's scripts
    directory goes FIRST on `PATH`. A virtualenv's interpreter does not add its
    own, so without this `shutil.which("policyforge")` answers with whatever
    console script the caller's `PATH` holds, such as this checkout's editable
    install, and a test that shells out to it compares against the checkout.
    """
    env = {**(os.environ if environ is None else environ), PROVE_INSTALL_ENV: str(origin.parent)}
    env.pop("PYTHONPATH", None)
    env["PATH"] = os.pathsep.join([str(python.parent), *filter(None, [env.get("PATH")])])
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export", type=Path, help="the exported public tree to install")
    parser.add_argument("--venv", type=Path, help="where to make the environment")
    parser.add_argument(
        "--no-deps",
        action="store_true",
        help="skip the lock: the caller put the dependencies in the environment",
    )
    # Everything after the first `--` is pytest's. argparse's REMAINDER would
    # also swallow `--venv` and `--no-deps` written before the dashes, so the
    # split is made here, before argparse sees the line.
    argv = sys.argv[1:] if argv is None else list(argv)
    own, pytest_args = (
        (argv[: argv.index("--")], argv[argv.index("--") + 1 :]) if "--" in argv else (argv, [])
    )
    args = parser.parse_args(own)
    export = args.export.resolve()
    venv_dir = (args.venv or export.parent / f"{export.name}-venv").resolve()
    try:
        python = install(export, venv_dir, deps=not args.no_deps)
        origin = resolved_install(python, venv_dir)
        print(f"prove_install: policyforge.__file__ = {origin}", flush=True)
        check_resolution(origin, venv_dir, export, REPO_ROOT)
    except NotProven as exc:
        print(f"prove_install: NOT PROVEN: {exc}", file=sys.stderr)
        return 2
    return subprocess.run(
        [str(python), "-m", "pytest", *pytest_args],
        cwd=REPO_ROOT,
        env=suite_env(python, origin),
        check=False,
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
