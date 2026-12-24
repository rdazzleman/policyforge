"""Export HEAD as the PUBLIC tree in a repository of ONE root commit (#323, 806).

    python scripts/single_commit_export.py DEST

WHY. The public repository holds one commit per minor release, each
chained onto the last, and none of the train's history (#115). ba measured
it on PR 358: its main is the root `05da4bb2`, tagged `v1.7.0`. This builds
the STRICTEST public shape: one root commit and no tags, which is what the
public repo held at its first release, before its tag.

WHAT CHANGED IN 806. The public tree no longer carries `tests/` or anything
only the suite needs (the user, 2026-11-01: "remove it from the released
code mirror"). So this exports what a person receives: HEAD's tree minus
`publish_public.PUBLIC_DROPPED`, the one list `publish_public` builds P
from. It no longer runs pytest in the export: the suite is not in it. The
suite proves the export by running against its INSTALL
(`scripts/prove_install.py`), from the private checkout.

WHAT IT BUILDS. A fresh repository at DEST holding exactly one commit, a
root. The tree is fetched, not re-created from files: `git fetch --depth=1`
brings HEAD's tree into DEST, a scratch index takes the dropped paths out,
`commit-tree` records the result as a root commit, and the fetched commit is
then deleted (the shallow marker, FETCH_HEAD and its objects). So line
endings, file modes and `.gitattributes` export rules can't change a byte,
which an archive would. Then it CHECKS, and refuses (exit 2) unless all of
these hold:

- DEST holds exactly the source's files, each with the source's mode and
  object id, except the dropped ones, and none of those is present. The
  expected set is read from the SOURCE with `ls-tree`, a second path to the
  same answer; nothing is written to the source repository;
- DEST carries nothing `publish_guard.SUITE_ONLY` names (a second list, kept
  in the guard on purpose, so a path the exporter forgot to drop is caught);
- DEST has exactly one commit on any ref, and it has no parent;
- DEST has no tags and no remotes;
- DEST's working tree is clean against that commit.

EXIT: 0 the export holds; 2 the export isn't a faithful single commit of the
public tree, or DEST isn't empty.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

#: Fixed so that two exports of one tree are the same commit, and so no
#: identity of whoever runs it is written into the export.
IDENTITY = {
    "GIT_AUTHOR_NAME": "single-commit-export",
    "GIT_AUTHOR_EMAIL": "export@localhost",
    "GIT_COMMITTER_NAME": "single-commit-export",
    "GIT_COMMITTER_EMAIL": "export@localhost",
    "GIT_AUTHOR_DATE": "1970-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "1970-01-01T00:00:00Z",
}
BRANCH = "export"
NULL_OID = "0" * 40


class ExportRefused(RuntimeError):
    """The export isn't the single-commit shape it claims to be."""


def _git(repo: Path, *args: str, env: dict | None = None, stdin: str | None = None) -> str:
    done = subprocess.run(
        # core.autocrlf=false on every call: Git for Windows' system config
        # sets it true, and a checkout under it would write CRLF the tree
        # doesn't have (measured on PR 357's archive runs).
        ["git", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        input=stdin,
        check=False,
    )
    if done.returncode != 0:
        raise ExportRefused(f"git {' '.join(args)} failed in {repo}: {done.stderr.strip()}")
    return done.stdout.strip()


def _dropped(path: str) -> bool:
    """Whether `publish_public` leaves `path` out of P: the one list."""
    import publish_public

    return publish_public._dropped(path)


def _entries(repo: Path, rev: str) -> dict[str, tuple[str, str]]:
    """{path: (mode, object id)} for every file in `rev`'s tree."""
    out = _git(repo, "ls-tree", "-r", "-z", rev)
    found: dict[str, tuple[str, str]] = {}
    for entry in out.split("\0"):
        if not entry.strip():
            continue
        meta, _, path = entry.partition("\t")
        mode, _kind, oid = meta.split()
        found[path] = (mode, oid)
    return found


def _public_tree(dest: Path, fetched: str) -> str:
    """`fetched` with every dropped path taken out, written to `dest`'s objects."""
    env = {**os.environ, "GIT_INDEX_FILE": str(dest / ".git" / "export-index")}
    _git(dest, "read-tree", fetched, env=env)
    gone = [path for path in _entries(dest, fetched) if _dropped(path)]
    if gone:
        # `mode 0` with the null id takes an entry out of the index; paths
        # reach git on stdin, so a few thousand of them can't outgrow argv.
        lines = "".join(f"0 {NULL_OID}\t{path}\0" for path in gone)
        _git(dest, "update-index", "-z", "--index-info", env=env, stdin=lines)
    tree = _git(dest, "write-tree", env=env)
    (dest / ".git" / "export-index").unlink(missing_ok=True)
    return tree


def export(source: Path, dest: Path) -> str:
    """Build the single-commit repository at `dest`; return its commit."""
    if dest.exists() and any(dest.iterdir()):
        raise ExportRefused(f"{dest} exists and isn't empty")
    head = _git(source, "rev-parse", "HEAD")
    want = {path: v for path, v in _entries(source, head).items() if not _dropped(path)}
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", f"--initial-branch={BRANCH}")
    _git(dest, "config", "core.autocrlf", "false")
    _git(dest, "config", "core.logAllRefUpdates", "false")
    # file:// so --depth is honored (a plain local path ignores it).
    _git(dest, "fetch", "-q", "--no-tags", "--depth=1", source.resolve().as_uri(), head)
    tree = _public_tree(dest, _git(dest, "rev-parse", "FETCH_HEAD^{tree}"))
    env = {**os.environ, **IDENTITY}
    root = _git(dest, "commit-tree", tree, "-m", f"single-commit export of {head}", env=env)
    _git(dest, "update-ref", f"refs/heads/{BRANCH}", root)
    # Forget the fetched commit: it carries the source's parent, which is the
    # history this export exists to be without.
    for leftover in ("shallow", "FETCH_HEAD"):
        (dest / ".git" / leftover).unlink(missing_ok=True)
    _git(dest, "reflog", "expire", "--expire=now", "--all")
    _git(dest, "gc", "-q", "--prune=now")
    _git(dest, "checkout", "-q", "-f", BRANCH)
    verify(dest, want)
    return root


def verify(dest: Path, want: dict[str, tuple[str, str]]) -> None:
    """Refuse unless `dest` is one root commit holding exactly `want`."""
    import publish_guard

    problems = []
    have = _entries(dest, "HEAD")
    missing = sorted(set(want) - set(have))
    extra = sorted(set(have) - set(want))
    changed = sorted(path for path in set(want) & set(have) if want[path] != have[path])
    for label, paths in (("missing", missing), ("extra", extra), ("different", changed)):
        if paths:
            problems.append(f"{len(paths)} file(s) {label}: {paths[:5]}")
    suite = sorted(
        path
        for path in have
        if any(
            path == entry or (entry.endswith("/") and path.startswith(entry))
            for entry in publish_guard.SUITE_ONLY
        )
    )
    if suite:
        problems.append(f"it carries the suite: {suite[:5]}")
    commits = _git(dest, "rev-list", "--all").split()
    if len(commits) != 1:
        problems.append(f"it holds {len(commits)} commits, not 1")
    if _git(dest, "rev-list", "--max-parents=0", "HEAD").split() != commits[:1]:
        problems.append("its commit isn't a root")
    tags = _git(dest, "tag", "--list")
    if tags:
        problems.append(f"it has tags: {tags.split()}")
    remotes = _git(dest, "remote")
    if remotes:
        problems.append(f"it has remotes: {remotes.split()}")
    dirty = _git(dest, "status", "--porcelain", "--untracked-files=all")
    if dirty:
        problems.append(f"its working tree differs from the commit: {dirty.splitlines()[:5]}")
    if problems:
        raise ExportRefused("; ".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dest", type=Path, help="an empty or absent directory to build it in")
    args = parser.parse_args(argv)
    source = Path.cwd()
    try:
        root = export(source, args.dest)
    except ExportRefused as exc:
        print(f"single_commit_export: REFUSED: {exc}", file=sys.stderr)
        return 2
    print(f"single_commit_export: {args.dest} holds one root commit {root}, the public tree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
