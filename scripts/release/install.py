"""The installs in a clean container: the head, the archive, the local
release, the tag, and the container's install script.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import tempfile
from pathlib import Path

import release_check

from .engine import (
    CONTAINER_IMAGE,
    DEFERRED_LOCAL,
    FORGEJO_REPO,
    LOCAL_SOURCE,
    Check,
    Context,
    _all,
)
from .forge import _release_pr
from .pr import _formula, _tag_remote
from .review import _ignored, _tracking_records
from .seams import _real_run


def _released_commit(ctx: Context) -> str:
    """What the tag names: main's merge commit (#90; the cut builds no P)."""
    return ctx.notes.get("main_sha", "")


def _installed_commit(ctx: Context) -> str:
    """What the approval install installs: the cut commit (#90), whose tree
    Forgejo main gets exactly."""
    return ctx.git("rev-parse", "HEAD")


#: The install record, a tracking-issue comment's LAST line, as the other
#: artifact gates' records are: which commit was installed, for which
#: release, and how it went. Persistent because the script exits at the
#: user's approval (5) and is re-run after it, and the tag needs to know.
INSTALL_LINE = re.compile(
    r"^Release-install: ([0-9a-f]{40}) release=(\S+) result=(passed|FAILED|did-not-run|refused)\s*$"
)


def _install_record(ctx: Context) -> tuple[str, str]:
    """(sha, result) of the LATEST install record for this release, or ("", "")."""
    found = [
        (created, position, match.group(1), match.group(3))
        for created, position, line in _tracking_records(ctx)
        if (match := INSTALL_LINE.match(line)) and match.group(2) == ctx.version
    ]
    if not found:
        return "", ""
    _, _, sha, result = max(found)
    return sha, result


def _head_installed(ctx: Context) -> Check:
    """The release PR's head passed a clean-container install, and is still
    the head (#381, the user's "Install first").

    **The installed SHA comes from the install record, never from a fetch
    at the moment of checking** (the charge's --match-head-commit rule): it
    is compared with the PR's head as it is now and with the cut commit
    this script made. If the head moved after the install, the install is
    of a commit nobody is being asked to approve, so it is STALE.
    """
    if not ctx.tracking:
        return Check(False, ["no --tracking-issue given, so there is no install record to read"])
    sha, result = _install_record(ctx)
    pr = _release_pr(ctx)
    head = pr.get("headRefOid", "") if pr else ""
    cut = ctx.git("rev-parse", "HEAD")
    measured = [
        f"install record for {ctx.version} on #{ctx.tracking}: "
        f"{sha[:12] or 'none'} {result or ''}".rstrip(),
        f"release PR head now {head[:12] or '-'}, cut commit {cut[:12] or '-'}",
    ]
    if sha and head and sha != head:
        measured.append(
            f"STALE: the install was of {sha[:12]}, and the PR head is now {head[:12]}; "
            "whatever moved the head must be installed before anyone is asked to approve it"
        )
    measured += _ignored(ctx, INSTALL_LINE)
    return Check(bool(sha) and result == "passed" and sha == head == cut, measured)


def _install_head(ctx: Context) -> None:
    """Install the cut commit from its Forgejo archive (#90), then post the
    record on the tracking issue, where the user reads it before approving
    the main merge. The released tree IS the cut: Forgejo main gets exactly it."""
    sha = _installed_commit(ctx)
    if not sha:
        # An install of nothing would post a record naming an empty SHA, so
        # nothing runs.
        ctx.notes["head install"] = "refused: no cut commit to install"
        return
    url = f"Forgejo's archive of {sha[:12]}, fetched and tree-proved by the host"
    _install_local(ctx, sha, sha, "head install")
    said = ctx.notes.get("head install", "did not run")
    result = {"passed": "passed", "FAILED": "FAILED", "did not run": "did-not-run"}.get(
        said, "refused"
    )
    body = (
        f"Container install of the {ctx.version} release PR head `{sha}` "
        f"({url}), by `scripts/release`: **{said}**.\n\n"
        f"Release-install: {sha} release={ctx.version} result={result}"
    )
    if ctx.forge == "forgejo":
        status, _, _ = ctx.forgejo(
            "POST", f"/repos/{FORGEJO_REPO}/issues/{ctx.tracking}/comments", {"body": body}
        )
        failed = status != 201
    else:
        failed = (
            ctx.run(
                [
                    "gh",
                    "api",
                    f"repos/{release_check.REPOSITORY}/issues/{ctx.tracking}/comments",
                    "-f",
                    f"body={body}",
                ]
            ).returncode
            != 0
        )
    if failed:
        ctx.notes["head install"] = f"{said}, but the record was not posted to #{ctx.tracking}"


def _install_check(ctx: Context, url: str, note: str) -> Check:
    if ctx.notes.get(note):
        return Check(ctx.notes[note] == "passed", [f"{note}: {ctx.notes[note]}"])
    return Check(False, [f"{note}: not yet run"])


def _install(ctx: Context, url: str, note: str) -> None:
    """Install the formula for a served archive at `url`. Not a step of this
    cut, whose installs are `_install_local`'s: `publish_public.py` calls it
    for GitHub's own tag archive."""
    formula = _formula(ctx, url, ctx.hash_url(url))
    if not release_check.names_canonical_owner(release_check.source_url_in_formula(formula)):
        ctx.notes[note] = "refused: the formula's url does not name the canonical owner"
        return
    if not release_check.names_canonical_homepage(release_check.homepage_in_formula(formula)):
        ctx.notes[note] = "refused: the formula's homepage does not name the canonical owner"
        return
    ran, ok, lines = ctx.install(formula, ctx.version)
    for line in lines[-6:]:
        print(f"      | {line}")
    ctx.notes[note] = "passed" if ran and ok else ("did not run" if not ran else "FAILED")
    if note == "candidate install":
        ctx.notes["candidate_formula"] = formula


def _git_blob_id(data: bytes) -> str:
    """The id git gives `data` as a blob. It IS SHA-1 over this header and the
    bytes, by git's own definition: an identity to compare with `ls-tree`,
    not a security hash, so `usedforsecurity=False`."""
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _counted(paths: list[str]) -> str:
    """A count with a sample: "3 differing" once read as three files when it
    was 489 of 680, because only the first three were printed (#158)."""
    return f"{len(paths)} {paths[:3]}" if paths else "none"


def _archive_is_tree(ctx: Context, tarball: Path, commit: str) -> tuple[bool, list[str]]:
    """Whether `tarball` holds exactly `commit`'s tree: every tracked file's git
    blob hash and mode, computed from the tar's own bytes, against
    `git ls-tree -r`, and no file the tree doesn't have (#90).

    The proof a local install rests on: the URL it came from is not evidence
    of what it holds. Measured on #90 (1945) against Forgejo's archive of
    a82e211: 699 of 699 files, 0 differing. Directories are the tar's own
    entries and carry nothing, so they are counted, not compared.

    **Every member sits under ONE top-level directory**, the archive's
    prefix, and is compared with its prefix stripped. Stripping a first
    component without checking it would let a second top-level directory
    holding an identical copy pass as "no extra file" (1d on #96); a file at
    the top level, with no prefix, would have been skipped outright. Both are
    refused, and so is a path the tar holds twice (which copy an extractor
    keeps is its choice, not the proof's). `ls-tree -z`, so a path git would
    quote is read as itself (1d)."""
    import tarfile

    listing = ctx.run(["git", "-C", str(ctx.root), "ls-tree", "-r", "-z", commit])
    tree: dict[str, tuple[str, str]] = {}
    for entry in (listing.stdout or "").split("\0"):
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and path:
            tree[path] = (parts[0], parts[2])
    got: dict[str, tuple[str, str]] = {}
    odd: list[str] = []
    prefixes: set[str] = set()
    twice: list[str] = []
    try:
        with tarfile.open(tarball, "r:gz") as tar:
            for member in tar.getmembers():
                top, slash, path = member.name.partition("/")
                prefixes.add(top)
                path = path.rstrip("/")
                if member.isdir():
                    continue
                if not slash or not path:
                    odd.append(member.name)  # a non-directory outside any prefix
                    continue
                if path in got:
                    twice.append(path)
                if member.issym():
                    data, mode = member.linkname.encode(), "120000"
                elif member.isfile():
                    handle = tar.extractfile(member)
                    data = handle.read() if handle else b""
                    mode = "100755" if member.mode & 0o111 else "100644"
                else:
                    odd.append(member.name)
                    continue
                got[path] = (mode, _git_blob_id(data))
    except (OSError, tarfile.TarError) as error:
        return False, [f"the archive could not be read: {error}"]
    missing = sorted(set(tree) - set(got))
    extra = sorted(set(got) - set(tree))
    differ = sorted(p for p in set(tree) & set(got) if tree[p] != got[p])
    one_prefix = len(prefixes) == 1
    ok = bool(tree) and one_prefix and not (missing or extra or differ or odd or twice)
    return ok, [
        f"archive against {commit[:12]}'s tree: {len(got)} file(s) against {len(tree)} "
        f"(must be equal and > 0)",
        f"top-level directories {sorted(prefixes)[:3]} (must be exactly one)",
        f"missing {_counted(missing)}, extra {_counted(extra)}, "
        f"differing {_counted(differ)}, held twice {_counted(twice)}, "
        f"not a file or link under the prefix {_counted(odd)}",
    ]


def _forgejo_archive(ctx: Context, ref: str, commit: str) -> tuple[Path | None, str, list[str]]:
    """Forgejo's archive of `ref`, fetched by the host as the operator's bot,
    proved to be `commit`'s tree: (file, its sha256, measured lines). The
    file is None when either fails, so nothing unproved is installed."""
    dest = Path(tempfile.mkdtemp()) / "source.tar.gz"
    status = ctx.fetch_archive(f"/repos/{FORGEJO_REPO}/archive/{ref}.tar.gz", dest)
    lines = [f"Forgejo archive of {ref}: HTTP {status} (must be 200)"]
    if status != 200 or not dest.is_file():
        return None, "", lines
    ok, proof = _archive_is_tree(ctx, dest, commit)
    lines += proof
    if not ok:
        return None, "", lines
    return dest, hashlib.sha256(dest.read_bytes()).hexdigest(), lines


def _install_local(ctx: Context, ref: str, commit: str, note: str) -> None:
    """A local release's install (#90): the tarball the host proved, handed to
    the container as a read-only file, `url` pointing at it. The formula's
    sha256 is the host's hash of those bytes, and the container checks it
    again itself (Homebrew 4.6.20 only warns on a mismatched file: #90, 1945)."""
    source, digest, lines = _forgejo_archive(ctx, ref, commit)
    for line in lines:
        print(f"      {line}")
    if source is None:
        ctx.notes[note] = f"refused: the Forgejo archive of {ref} is not {commit[:12]}'s tree"
        return
    formula = _formula(ctx, f"file://{LOCAL_SOURCE}", digest)
    if not release_check.names_canonical_homepage(release_check.homepage_in_formula(formula)):
        ctx.notes[note] = "refused: the formula's homepage does not name the canonical owner"
        return
    ran, ok, out = ctx.install(formula, ctx.version, source)
    for line in out[-6:]:
        print(f"      | {line}")
    ctx.notes[note] = "passed" if ran and ok else ("did not run" if not ran else "FAILED")
    if note == "candidate install":
        ctx.notes["candidate_formula"] = formula


def _install_candidate_local(ctx: Context) -> None:
    """The second install of a local release: the TAG's Forgejo archive,
    proved to be the tree of main's merge commit, which the tag must name."""
    _install_local(ctx, ctx.tag, _released_commit(ctx), "candidate install")


def _head_install_ready(ctx: Context) -> Check:
    """Before installing: a record to write to, the PR open AT the cut commit
    (not at something pushed after it), and `--formula`, since without it the
    base formula is fetched from GitHub. The archive itself is fetched and
    proved at install time."""
    pr = _release_pr(ctx)
    head = pr.get("headRefOid", "") if pr else ""
    cut = ctx.git("rev-parse", "HEAD")
    return _all(
        Check(
            bool(ctx.tracking),
            [f"tracking issue: {'#' + str(ctx.tracking) if ctx.tracking else 'none'}"],
        ),
        Check(
            bool(pr) and pr.get("state") == "OPEN" and head == cut,
            [
                f"release PR {'#' + str(pr['number']) if pr else 'none'} head {head[:12] or '-'} "
                f"is the cut commit {cut[:12]}: {head == cut}"
            ],
        ),
        Check(
            ctx.formula_path is not None,
            [f"--formula: {ctx.formula_path or 'none (a local release needs one)'}"],
        ),
    )


#: The release's record on the tracking issue (#90): the commit the Forgejo
#: tag names, its tree, and the steps left to `scripts/publish_public.py`,
#: which reads it and refuses a tag whose tree has moved since.
LOCAL_LINE = re.compile(
    r"^Release-local: ([0-9a-f]{40}) release=(\S+) tree=([0-9a-f]{40}) deferred=(\S+)\s*$"
)


def _local_recorded(ctx: Context) -> Check:
    main = _released_commit(ctx)
    tree = ctx.git("rev-parse", f"{main}^{{tree}}") if main else ""
    found = [
        m
        for _, _, line in _tracking_records(ctx)
        if (m := LOCAL_LINE.match(line)) and m.group(2) == ctx.version
    ]
    ok = any(m.group(1) == main and m.group(3) == tree for m in found)
    return Check(
        ok,
        [
            f"local release record for {ctx.version} on #{ctx.tracking}: "
            f"{', '.join(m.group(1)[:12] for m in found) or 'none'} "
            f"(must name {main[:12] or '?'}, tree {tree[:12] or '?'})",
        ],
    )


def _record_local(ctx: Context) -> None:
    main = _released_commit(ctx)
    tree = ctx.git("rev-parse", f"{main}^{{tree}}")
    body = (
        f"**{ctx.tag} is released locally** by `scripts/release`: "
        f"Forgejo `main` is `{main}`, the tag `{ctx.tag}` on Forgejo names it, and both "
        "installs passed from Forgejo archives the host proved against the tree.\n\n"
        "**Not done by this script; `scripts/publish_public.py` does them, run by the "
        "user:** "
        + ", ".join(f"`{k}`" for k in DEFERRED_LOCAL)
        + ". It starts from this tag's tree, and refuses if the tag has moved.\n\n"
        # 80's two conditions on #96 (1966).
        f"**Also waiting on the public release (#95):** the docs' install pins name "
        f"`{release_check.REPOSITORY}@{ctx.tag}`, which GitHub doesn't hold until then. "
        "Neither local install used them.\n\n"
        "**What the installs reached:** this script asked GitHub nothing. Homebrew inside "
        "the install container read GitHub and PyPI anonymously, as a user's install "
        "would.\n\n"
        f"Release-local: {main} release={ctx.version} tree={tree} "
        f"deferred={','.join(DEFERRED_LOCAL)}"
    )
    ctx.forgejo("POST", f"/repos/{FORGEJO_REPO}/issues/{ctx.tracking}/comments", {"body": body})


def _tagged(ctx: Context) -> Check:
    remote = (
        ctx.run(
            ["git", "-C", str(ctx.root), "ls-remote", "--tags", _tag_remote(ctx), f"{ctx.tag}^{{}}"]
        ).stdout
        or ""
    ).split()
    target = remote[0] if remote else ""
    # No GitHub Release: that is publish_public.py's (#90).
    main = _released_commit(ctx)
    return Check(
        bool(target) and target == main,
        [
            f"tag {ctx.tag} on Forgejo -> {target[:12] or '-'} (must be main's merge commit "
            f"{main[:12] or '?'})"
        ],
    )


def _tag(ctx: Context) -> None:
    main = _released_commit(ctx)
    ctx.run(
        ["git", "-C", str(ctx.root), "tag", "-a", ctx.tag, main, "-m", f"Release {ctx.version}"]
    )
    ctx.run(["git", "-C", str(ctx.root), "push", _tag_remote(ctx), f"refs/tags/{ctx.tag}"])


def _install_script(version: str, source_sha: str = "") -> str:
    """The container's `&&` chain, ending with the installed package's version.

    **The version is the one check that reads the artifact itself**
    (policyforge-ba on #348): an install of the wrong commit passes every
    other line here. When this was written `policyforge --version` didn't
    exist (it does since #219, printing the installed metadata), so it asks
    the formula's virtualenv for `policyforge.__version__`, the string step 6
    bumps, which is the artifact this check is about. `test "$(...)" = X`
    fails on a wrong version and on no output alike. PROBE MEASURED on #348
    against the published 1.6.0 formula in this image, on its Homebrew
    4.6.20: it read 1.6.0, the arm expecting 9.9.9 failed. The chain now
    updates Homebrew first (#391), so it measures the Homebrew a user
    installs with, not the one the image happens to ship.

    **And right after the install, `release_check.version_step`** (#232):
    `policyforge --version` must print exactly this version with nothing on
    stderr, so a skew between the installed metadata and that same
    `__version__` is caught before the user approves the main merge, not
    after the publish. It is the step `release_check` runs, not a retyped
    copy. For a release older than 1.8.0 the chain echoes
    `release_check.VERSION_NOT_RUN` instead, never a silent gap.
    """
    step = release_check.version_step(version)
    version_check = step[1] if step else f"echo {shlex.quote(release_check.VERSION_NOT_RUN)}"
    python = '"$(brew --prefix local/candidate/policyforge)/libexec/bin/python"'
    read = "import policyforge, sys; sys.stdout.write(policyforge.__version__)"
    # A local release's tarball (#90), checked by the container itself before
    # Homebrew sees it: Homebrew 4.6.20 only WARNS on a `file://` checksum
    # mismatch and installs anyway (measured on #90, 1945).
    source = [f'echo "{source_sha}  {LOCAL_SOURCE}" | sha256sum -c -'] if source_sha else []
    return " && ".join(
        [
            *source,
            # The Homebrew a user has, not the image's: `homebrew/brew:latest`
            # still ships 4.6.20, and whether a run auto-updated decided whether
            # a formula with no version installed or was refused (#391: 1d's
            # run stayed on 4.6.20 and passed, 9b's updated to 7.0.6 and failed).
            "brew update --quiet",
            'echo "HOMEBREW: $(brew --version | head -1)"',
            "brew tap-new --no-git local/candidate",
            "cp /candidate/policyforge.rb "
            '"$(brew --repository)/Library/Taps/local/homebrew-candidate/Formula/"',
            "brew install --build-from-source local/candidate/policyforge",
            version_check,
            "brew test local/candidate/policyforge",
            "brew audit --strict local/candidate/policyforge",
            "mkdir -p /tmp/pf",
            # release_check's pinned smoke test, not retyped: `frameworks` in an
            # empty directory exits 1 by design, so `init` must come first.
            *(
                command
                for name, command in release_check.INSTALL_STEPS
                if name in ("init", "frameworks")
            ),
            *SEAM_CHECKS,
            f'test "$({python} -c \'{read}\')" = "{version}"',
        ]
    )


#: The public tool without the private parsers (#32, #33): each licensed ETL
#: command, run with no arguments, exits NON-ZERO, says it needs the plugin and
#: how to ask for it (`SEAM_CONTACT`), names no removed command, and prints no
#: traceback. This is the plugin seam's contract, checked in the install every
#: approval rests on: an install of a tree still carrying the parsers could not
#: see it broken. (command, its real arguments.) Real arguments, in a git
#: directory ignoring `local_content/`, so the licensed-write guard passes and
#: the PLUGIN lookup is what answers: with no arguments Click refuses the
#: missing option first and the seam is never reached (measured on #36; this
#: PR's first version made exactly that no-argument check). Until 1.9 the
#: HITRUST and GovRAMP messages also named `generate-parser`, and the seam ran
#: its `--help`; the command was removed in 1.9 (393), and its stub's message
#: is checked by the CLI census tests, not here.
SEAM_COMMANDS = (
    ("etl-hitrust", "--export seam.csv --out local_content/hitrust/controls.json"),
    ("etl-govramp", "--export seam.csv --out local_content/govramp/controls.json"),
    ("etl-soc2-tsc", "--criteria seam.txt --out local_content/soc2-tsc/controls.json"),
)
#: What the public command prints when no plugin is installed, as grep reads
#: it. The words around it are `plugins.py`'s to change: #50 renamed the
#: "licensed-parsers plugin" to the "licensed-framework plugin", and a check
#: grepping the old name would have refused every install at the cut. A test
#: runs the REAL command with no plugin and requires this in its output, so
#: the two cannot drift apart silently again (9b, reviewing #50).
SEAM_REFUSAL = "needs the licensed-"
#: How the refusal says to ask for the plugin (`plugins.PLUGIN_CONTACT`): the
#: one next step every user without it has.
SEAM_CONTACT = "info@zardoz.io"
SEAM_CHECKS = (
    "cd /tmp/pf && git init -q . && printf 'local_content/\\n' > .gitignore "
    "&& printf 'a,b\\n1,2\\n' > seam.csv && printf 'CC1.1 x\\n' > seam.txt",
    *(
        f"cd /tmp/pf && {{ policyforge {command} {args} > /tmp/seam.out 2>&1; test $? -ne 0; }} "
        f"&& grep -q '{SEAM_REFUSAL}' /tmp/seam.out "
        f"&& grep -q '{SEAM_CONTACT}' /tmp/seam.out "
        "&& ! grep -q Traceback /tmp/seam.out "
        "&& ! grep -q generate-parser /tmp/seam.out "
        f"&& test ! -e {args.split('--out ')[1]}"
        for command, args in SEAM_COMMANDS
    ),
)


def _docker_argv(work: Path, script: str) -> list[str]:
    """The container run: the work directory read-only at /candidate and the
    chain, nothing else. No `-e`, `--env` or `--env-file`, so no host variable
    (the operator's FORGEJO_TOKEN included) reaches the container (80's
    condition on #90); `test_release_local` inspects this argv for it."""
    return [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{work}:/candidate:ro",
        CONTAINER_IMAGE,
        "bash",
        "-lc",
        script,
    ]


def _real_install(
    formula: str, version: str, source: Path | None = None
) -> tuple[bool, bool, list[str]]:
    """Install a local formula in a clean container through a throwaway tap.

    **Measured on #255, not assumed:** in the `homebrew/brew` image
    (Homebrew 4.6.20), `brew install --formula /path/policyforge.rb` is
    refused with advice to `brew tap-new`, while the same file copied into a
    tap made with `brew tap-new --no-git local/candidate` resolves. So the
    formula goes into that throwaway tap. Same `&&` chain and the same
    could-it-start probe as `release_check.run_install_check`.
    """
    import shutil

    if shutil.which("docker") is None:
        return False, False, ["docker is not on PATH"]
    probe = _real_run(["docker", "run", "--rm", CONTAINER_IMAGE, "true"])
    if probe.returncode != 0:
        return False, False, [f"could not start {CONTAINER_IMAGE}"]
    work = Path(tempfile.mkdtemp())
    (work / "policyforge.rb").write_text(formula, encoding="utf-8", newline="\n")
    digest = ""
    if source is not None:
        # The bytes the host proved, copied beside the formula (#90).
        data = source.read_bytes()
        (work / Path(LOCAL_SOURCE).name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
    script = _install_script(version, digest)
    proc = _real_run(_docker_argv(work, script))
    lines = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-12:]
    lines.append(f"docker exit status: {proc.returncode}")
    return True, proc.returncode == 0, lines
