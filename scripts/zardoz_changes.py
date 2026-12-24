#!/usr/bin/env python3
"""Which zardoz files changed on the train in the last 24 hours (#583).

    python scripts/zardoz_changes.py                  # in the nightly
    python scripts/zardoz_changes.py --since "3 days ago" --ref release/1.9

The nightly's note on mutation testing. It runs no mutants:
`scripts/mutate_zardoz.py` calls a model on every case, and no model is
reachable from the lab runner (product's ruling on #583). It names each
`src/policyforge/zardoz/` file that changed and the suites a sweep of it
would run, so the day a model is chosen the job already knows its work.

**What changed** is the diff from the ref's newest first-parent commit older
than `--since` to the ref itself, not `git log --since --name-only`: `git log`
lists no files for a merge commit, so a zardoz change that reached the train
by a merge of an older commit would not be named. The diff detects no
renames: with rename detection, a file moved out of `zardoz/` is listed by its
new path alone, and whether it is on depends on the machine's `diff.renames`.
Without it, a file moved out of `zardoz/` is named by its old path, and one
moved within it by both.

**The suites** are read from `mutate_zardoz.TARGETS`, which names the module
each suite's prompt lives in. A changed file that holds none of those
prompts is named with no suite.

A shallow clone is refused (exit 2): the commit from before the window may
not be in it, and a diff from the empty tree would name every file as
changed. The nightly checks out the whole history.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mutate_zardoz import TARGETS

ZARDOZ = "src/policyforge/zardoz/"


def suites_by_file() -> dict[str, list[str]]:
    """{repo path of the module: the suites graded against a prompt in it}."""
    by_file: dict[str, list[str]] = {}
    for suite, (module, _attribute) in TARGETS.items():
        by_file.setdefault(f"src/{module.replace('.', '/')}.py", []).append(suite)
    return by_file


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        input="",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def changed(since: str, ref: str = "HEAD", cwd: Path | None = None) -> tuple[str, list[str]]:
    """(the commit compared with, or "" for none, the files that differ from it in ref)."""
    base = _git("rev-list", "-1", "--first-parent", f"--before={since}", ref, cwd=cwd)
    # With no commit that old, everything on the line is inside the window:
    # compare with the empty tree.
    against = base or _git("hash-object", "-t", "tree", "--stdin", cwd=cwd)
    names = _git("diff", "--no-renames", "--name-only", against, ref, cwd=cwd)
    return base, sorted(names.splitlines())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", default="24 hours ago")
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args(argv)

    if _git("rev-parse", "--is-shallow-repository") == "true":
        print("a shallow clone: the diff would name every file, so nothing was compared")
        return 2
    base, files = changed(args.since, args.ref)
    if base:
        print(f"compared {args.ref} with {base[:12]}, its first-parent commit before {args.since}")
    else:
        print(f"compared {args.ref} with the empty tree: it has no commit before {args.since}")
    zardoz = [name for name in files if name.startswith(ZARDOZ)]
    if not zardoz:
        print("no zardoz files changed, no mutants run")
        return 0
    print("zardoz files changed, no mutants run: no model reachable from the lab runner")
    by_file = suites_by_file()
    for name in zardoz:
        suites = ", ".join(by_file.get(name, [])) or "no suite (no prompt mutate_zardoz.py sweeps)"
        print(f"  {name}: {suites}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
