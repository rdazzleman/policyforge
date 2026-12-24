"""A traceable library of a licensed catalog's versions (443, part 1).

The user's request (to 80, 2026-10-11): *"I want a local place where i can
store a traceable version of HITRUST CSF. As I get new versions of the CSF, I
want to store my own copy with change log analysis."* The library is a git
repository of its own, private and never mirrored, laid out as:

    framework.yaml            what the library holds and may hold (below)
    versions/<version>/
      export/<file>           the export as received, byte for byte
      controls.json           what the framework's licensed parser made of it
      provenance.json         where each of those came from
    changes/<old>-to-<new>.md the change log between two versions
    CURRENT                   the version projects build from
    .gitattributes            ending `* -text`: no line-ending conversion (461)

and each version is a commit and a tag, `v<version>`. A project builds from a
version by naming its `controls.json` (`--controls`, or a path in
`program.catalogs`), and every document generated from it records that
version and its export's hash (`catalog_trace`, part 2).

**The root `framework.yaml` is the library's own declaration** (80's ruling
R1 on 443): `license: licensed`, the `parser:` (an `etl-*` command a licensed
plugin provides), and `allow_licensed_in_repo: true`, the repository saying
of itself that it may hold this content. Optional: `export_option:` (the
parser's argument the export fills, `export_path` by default) and
`parser_options:` (fixed arguments, e.g. a GovRAMP `impact_level`).

**Nothing licensed is parsed here.** The public tool asks the plugin for the
framework's parser, as `etl-hitrust` does, and writes what it returns in the
license envelope; a plugin never sees a path it writes to.
"""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess  # nosec B404
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.textfile import replace_bytes

MANIFEST = "framework.yaml"
CURRENT = "CURRENT"
#: The library's own attributes, and the rule it must end with (461): every
#: path stored and checked out as received, with no line-ending conversion.
#: Without it, Git for Windows' default `core.autocrlf=true` stores a CRLF
#: export as LF (so `provenance.json`'s sha256 isn't the blob's) and checks
#: `controls.json` out as CRLF in a clone (so `catalog_trace` finds no version).
ATTRIBUTES = ".gitattributes"
NO_CONVERSION = "* -text"
#: A version is a folder name and a tag: `11.7`, `v11.8-beta`.
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class LibraryError(ValueError):
    """A refusal: said by name, before anything is written."""


@dataclass
class Library:
    root: Path
    parser: str
    export_option: str = "export_path"
    parser_options: dict = field(default_factory=dict)
    manifest: dict = field(default_factory=dict)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607: fixed argv, no shell
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def read_text(path: Path) -> str:
    """A file a person may have saved by hand: Windows PowerShell's `>` writes
    UTF-16, and Notepad can leave a UTF-8 BOM. Anything else that isn't UTF-8
    is said by name."""
    utf16 = path.read_bytes().startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        return path.read_text(encoding="utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError:
        raise LibraryError(
            f"{path} isn't UTF-8 text, so it can't be read. Save it as UTF-8."
        ) from None


def _inside_policyforge(path: Path) -> Path | None:
    """The PolicyForge checkout `path` sits in, if any: a directory at or
    above it holding the package's source or naming it in its pyproject."""
    for directory in (path, *path.parents):
        if (directory / "src" / "policyforge" / "__init__.py").is_file():
            return directory
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file() and re.search(
            r'(?m)^name\s*=\s*"policyforge"\s*$', pyproject.read_text(encoding="utf-8")
        ):
            return directory
    return None


def open_library(root: Path) -> Library:
    """The library at `root`, or a refusal naming what's missing.

    Refused: a path that isn't the top of its own git repository; one inside
    a PolicyForge checkout (licensed content never enters the tool's own
    tree); a root `framework.yaml` that is missing, isn't licensed, names no
    `parser:`, or doesn't declare `allow_licensed_in_repo: true`.
    """
    import yaml

    root = root.resolve()
    if not root.is_dir():
        raise LibraryError(f"{root} is not a directory.")
    checkout = _inside_policyforge(root)
    if checkout is not None:
        raise LibraryError(
            f"{root} is inside a PolicyForge checkout ({checkout}). A library holds licensed "
            "content, which never enters the tool's own tree: keep it in a repository of its own."
        )
    top = _git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise LibraryError(f"{root} is not a git repository. A library is one: `git init` it.")
    if Path(top.stdout.strip()).resolve() != root:
        raise LibraryError(
            f"{root} is inside the git repository {top.stdout.strip()}, not the top of its own. "
            "A library is a repository of its own."
        )
    path = root / MANIFEST
    if not path.is_file():
        raise LibraryError(f"{root} has no {MANIFEST} saying what it holds and may hold.")
    try:
        data = yaml.safe_load(read_text(path)) or {}
    except yaml.YAMLError as exc:
        raise LibraryError(f"{path} could not be read: {exc}") from exc
    if not isinstance(data, dict):
        raise LibraryError(f"{path} is not a mapping.")
    from policyforge.ingest.schema import LICENSE_KEYS

    # Either spelling of the key (1031). Two that disagree are refused, not
    # read one way: the library writes licensed content where the manifest
    # stands, and a manifest that also says otherwise is a mistake to show.
    said = {str(data[key]).strip().lower() for key in LICENSE_KEYS if data.get(key) is not None}
    if len(said) > 1:
        raise LibraryError(
            f"{path} states its license under both spellings of the key, and they "
            "disagree. Keep one: `license: licensed`."
        )
    stated = next(iter(said), "")
    if stated != "licensed":
        raise LibraryError(f"{path} doesn't say `license: licensed`.")
    if data.get("allow_licensed_in_repo") is not True:
        raise LibraryError(
            f"{path} doesn't declare `allow_licensed_in_repo: true`: the library hasn't said it "
            "may hold this content. Add it if your license permits this repository to."
        )
    parser = str(data.get("parser") or "").strip()
    if not parser:
        raise LibraryError(f"{path} names no `parser:` (the `etl-*` command that reads exports).")
    options = data.get("parser_options") or {}
    if not isinstance(options, dict):
        raise LibraryError(f"{path}: `parser_options` is not a mapping.")
    return Library(
        root=root,
        parser=parser,
        export_option=str(data.get("export_option") or "export_path"),
        parser_options=dict(options),
        manifest=data,
    )


def versions(library: Library) -> list[str]:
    folder = library.root / "versions"
    return sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def current(library: Library) -> str | None:
    path = library.root / CURRENT
    return read_text(path).strip() or None if path.is_file() else None


def identity(library: Library) -> str:
    """What the library's `framework.yaml` calls it: `name (id)` when it says
    both (neither is required), otherwise the folder's name."""
    name = str(library.manifest.get("name") or "").strip()
    key = str(library.manifest.get("id") or "").strip()
    if name and key:
        return f"{name} ({key})"
    return name or key or library.root.name


@dataclass
class Version:
    """One version, as `add` recorded it. `recorded` is None when its
    provenance.json is missing or can't be read, which isn't a version with
    nothing in it; `committed` is False for a folder with no file in the last
    commit."""

    name: str
    recorded: dict | None
    committed: bool


def _recorded(folder: Path) -> dict | None:
    try:
        recorded = json.loads((folder / "provenance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return recorded if isinstance(recorded, dict) else None


def _within_a_commit(library: Library, name: str) -> tuple:
    """Where a version goes among those one commit added, which git lists by
    name: by its recorded date, a date it lacks last, then by its numbers, so
    `11.9` comes before `11.10` when two share a second."""
    recorded = _recorded(library.root / "versions" / name) or {}
    added = recorded.get("added")
    numbers = [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", name)]
    return (added is None, str(added), numbers)


def _read_history(library: Library, *args: str) -> str:
    """A read of the commits: nothing in a repository with no commit yet, and
    a refusal when git can't answer in one that has them."""
    done = _git(library.root, *args)
    if done.returncode == 0:
        return done.stdout
    if _git(library.root, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        return ""
    raise LibraryError(f"git {args[0]} failed in {library.root}: {done.stderr.strip()[:300]}")


def _committed_folders(library: Library) -> set[str]:
    """The version folders with a file in the last commit."""
    listed = _read_history(library, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", "versions/")
    return {path.split("/")[1] for path in listed.split("\0") if path.count("/") >= 2}


def _committed_order(library: Library) -> list[str]:
    """The versions in the order commits added their provenance.json, oldest
    first."""
    log = _read_history(
        library,
        "log",
        "--reverse",
        "--no-renames",
        "--diff-filter=A",
        "--name-only",
        "--format=%x01",
        "-z",
        "--",
        "versions/*/provenance.json",
    )
    named: list[str] = []
    for commit in log.split("\x01"):
        paths = [path.strip() for path in commit.split("\0") if path.strip()]
        added = {path.split("/")[1] for path in paths}
        named += sorted(added, key=lambda name: _within_a_commit(library, name))
    return list(dict.fromkeys(reversed(named)))[::-1]


def history(library: Library) -> list[Version]:
    """Every version folder, in the order it was added: by commit, because a
    name sorts `11.10` before `11.9` and `add`'s date is in seconds from a
    clock that can step back. Versions one commit added have only that date
    to go by, and a shallow clone's one commit holds them all, so there a
    clock that stepped back shows. A folder with no provenance.json in any
    commit comes last, by name."""
    held = versions(library)
    ordered = [name for name in _committed_order(library) if name in held]
    others = [name for name in held if name not in ordered]
    committed = _committed_folders(library)
    return [
        Version(name, _recorded(library.root / "versions" / name), name in committed)
        for name in ordered + others
    ]


@dataclass
class ChangeLogs:
    """Each version after the first with the change log `add` wrote for it, or
    None when there is none; and each file in `changes/` that is no version's."""

    steps: list[tuple[str, Path | None]]
    unclaimed: list[Path]


def change_logs(library: Library, order: list[str]) -> ChangeLogs:
    """The change log arriving at each version. It's from whichever earlier
    version was CURRENT at the time, the one before it unless CURRENT was moved
    back by hand, so the nearest earlier version with a file is the one."""
    folder = library.root / "changes"
    steps: list[tuple[str, Path | None]] = []
    claimed = set()
    for position, name in enumerate(order):
        if position == 0:
            continue
        candidates = (folder / f"{old}-to-{name}.md" for old in reversed(order[:position]))
        found = next((path for path in candidates if path.is_file()), None)
        steps.append((name, found))
        claimed.add(found)
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    return ChangeLogs(steps, [path for path in files if path not in claimed])


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


#: What a catalog outside any library records as its library.
NO_LIBRARY = "none"
#: The provenance.json key holding each parse a `library reparse` replaced,
#: oldest first (982 part 3).
PRIOR_PARSES = "prior_parses"


def _parsed_on(recorded: dict) -> str:
    """When the current parse was made: a re-parse's date, else the add's."""
    return str(recorded.get("parsed") or recorded.get("added") or "?")


def parse_of(recorded: dict, digest: str) -> dict | None:
    """Which of a version's parses made a `controls.json` whose sha256 is
    `digest`: `{"parse": <date>, "superseded": False}` for the current one,
    `True` for one a re-parse replaced, None for a parse the provenance
    doesn't record."""
    controls = recorded.get("controls")
    if isinstance(controls, dict) and controls.get("sha256") == digest:
        return {"parse": _parsed_on(recorded), "superseded": False}
    for prior in recorded.get(PRIOR_PARSES) or []:
        if isinstance(prior, dict) and prior.get("sha256") == digest:
            return {"parse": str(prior.get("parsed") or "?"), "superseded": True}
    return None


def _version_record(path: Path) -> dict | None:
    """The provenance of the library version `path` is the catalog of: a
    `controls.json` in `versions/<V>/` beside a readable provenance.json
    naming `<V>`. None for any other file."""
    folder = path.parent
    if path.name != "controls.json" or folder.parent.name != "versions":
        return None
    recorded = _recorded(folder)
    if recorded is None or recorded.get("version") != folder.name:
        return None
    return recorded


def library_key(path: Path) -> tuple[str, str] | None:
    """(version, export sha256) for a library version's catalog, the pair a
    document's trace records of it; None for any other file."""
    recorded = _version_record(path)
    export = recorded.get("export") if recorded is not None else None
    if not isinstance(export, dict) or not export.get("sha256"):
        return None
    return str(recorded["version"]), str(export["sha256"])


def parse_note(path: Path, recorded_sha: str) -> str | None:
    """What a document whose trace recorded `recorded_sha` for the library
    version catalog at `path` was built from, where that isn't the current
    parse (982 part 3): `built from 11.7, parse of <date>, superseded`, or
    that the version records no such parse. None when it is the current
    parse, or `path` isn't a library version's catalog."""
    recorded = _version_record(path)
    if recorded is None:
        return None
    found = parse_of(recorded, recorded_sha)
    version = recorded["version"]
    if found is None:
        return f"built from {version}, from a parse its provenance.json doesn't record"
    if found["superseded"]:
        return f"built from {version}, parse of {found['parse']}, superseded"
    return None


def catalog_trace(path: Path, name: str) -> dict:
    """What a generated document records about one catalog it was drawn from
    (443 part 2, 80's ruling R2): its name, the sha256 of its controls.json,
    and its library version.

    **A library version is claimed only when the file is that version's own:**
    a `controls.json` in a library's `versions/<V>/`, beside a `provenance.json`
    that names `<V>` and this file's sha256. Then `library` holds the version
    and the export's sha256, so the trace runs from the document to the
    version to the raw export. Anywhere else `library` is `none`, and a file
    in a version folder that doesn't match its provenance says why, rather
    than naming a version whose export it wasn't parsed from.

    **A parse a `library reparse` replaced is still that version's** (982
    part 3, 80's ruling 16487): a file whose sha256 is one of the prior
    parses the provenance records is traced to the version with
    `"parse": <date>, "superseded": true`, so it never loses its trace."""
    digest = sha256_of(path)
    entry = {"catalog": name, "sha256": digest, "library": NO_LIBRARY}
    folder = path.parent
    provenance = folder / "provenance.json"
    if path.name != "controls.json" or folder.parent.name != "versions":
        return entry
    if not provenance.is_file():
        return entry
    try:
        recorded = json.loads(provenance.read_text(encoding="utf-8"))
        export_sha = recorded["export"]["sha256"]
        found = parse_of(recorded, digest) if recorded["version"] == folder.name else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        entry["library"] = f"{NO_LIBRARY}: the provenance.json beside it can't be read"
        return entry
    if found is None:
        entry["library"] = (
            f"{NO_LIBRARY}: this controls.json isn't the one version {folder.name} recorded"
        )
        return entry
    entry["library"] = {"version": folder.name, "export_sha256": export_sha}
    if found["superseded"]:
        entry["library"].update(parse=found["parse"], superseded=True)
    return entry


def check_add(library: Library, export: Path, version: str) -> tuple[str, str]:
    """(the export's sha256, the git author), or a refusal: a version that
    isn't a safe folder and tag name, or already exists; an export whose
    content is already a version's; a working tree with other changes in it;
    no git identity to commit as."""
    # A folder and a tag both: git's own rule for the tag refuses `1..2`,
    # `x.lock` and a trailing dot, which Windows would also drop from a
    # folder's name (1d on PR 458).
    if (
        not _VERSION_RE.fullmatch(version)
        or _git(library.root, "check-ref-format", f"refs/tags/v{version}").returncode != 0
    ):
        raise LibraryError(
            f"{version!r} can't name a folder and a tag: use letters, digits, `.`, `_` or `-`, "
            "with no `..`, no trailing `.` and no `.lock` ending."
        )
    # By case-folded name, not by the filesystem: on a case-insensitive one
    # `11.7-A` IS `11.7-a`'s folder, and a tag in packed-refs isn't seen by
    # a path lookup (b5 on PR 458).
    taken = {v.casefold() for v in versions(library)} | {
        t.removeprefix("v").casefold() for t in _git(library.root, "tag", "--list").stdout.split()
    }
    if version.casefold() in taken:
        raise LibraryError(f"Version {version} is already in {library.root} (case ignored).")
    if not export.is_file():
        raise LibraryError(f"{export} is not a file.")
    digest = sha256_of(export)
    for existing in versions(library):
        provenance = library.root / "versions" / existing / "provenance.json"
        if provenance.is_file():
            recorded = json.loads(provenance.read_text(encoding="utf-8"))
            if recorded.get("export", {}).get("sha256") == digest:
                raise LibraryError(
                    f"{export.name} is the same export as version {existing} "
                    f"(sha256 {digest[:12]}), under a new name. Nothing was added."
                )
    status = _git(library.root, "status", "--porcelain")
    if status.returncode != 0 or status.stdout.strip():
        raise LibraryError(
            f"{library.root} has changes not committed. A version is added as one commit of "
            "its own: commit or set them aside first."
        )
    who = _git(library.root, "config", "user.name").stdout.strip()
    if not who:
        raise LibraryError(
            f"{library.root} has no git `user.name`, so there is no one to record as adding "
            "this version. Set it in that repository."
        )
    return digest, who


@dataclass
class Added:
    version: str
    previous: str | None
    folder: Path
    change_log: Path | None
    tag: str
    commit: str
    #: "written" or "extended" when this add put `* -text` into the
    #: library's `.gitattributes`, None when it was already its last rule.
    attributes: str | None = None


def _replace_or_stop(path: Path, data: bytes) -> None:
    """`replace_bytes`, with a failure as a `LibraryError` naming the person's file (857): the
    `OSError` names the new file beside it, which they never made, and `library add` prints a
    `LibraryError` as one line."""
    try:
        replace_bytes(path, data)
    except OSError as exc:
        raise LibraryError(
            f"Couldn't update {path}: {exc.strerror or exc}. It's as it was. "
            f"Free some space or make {path} and {path.parent} writable, then run this again."
        ) from exc


def _ensure_no_conversion(library: Library) -> str | None:
    """Make `* -text` the last rule of the library's `.gitattributes` (461).

    Last, because a later line overrides an earlier one for the same
    attribute: a file ending in `* -text` covers every path whatever it says
    above. Anything else (no file, or a last rule that isn't this one) gets
    the line appended, and the person's own lines are kept. Returns
    "written", "extended" or None. Whether it took effect is measured after
    `git add` (`_check_no_conversion`), not assumed from this reading.

    An existing file is replaced, not written in place (857), so a disk that
    fills leaves the person's bytes as they were. A symlinked `.gitattributes`
    becomes a regular file here, and the file it pointed at keeps its bytes; `replace_bytes`
    names the links it writes through instead."""
    path = library.root / ATTRIBUTES
    if not path.exists():
        path.write_bytes((NO_CONVERSION + "\n").encode("utf-8"))
        return "written"
    data = path.read_bytes()
    rules = [
        line.strip()
        for line in data.decode("utf-8", errors="replace").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if rules and rules[-1].split() == NO_CONVERSION.split():
        return None
    ending = b"" if not data or data.endswith(b"\n") else b"\n"
    _replace_or_stop(path, data + ending + (NO_CONVERSION + "\n").encode("utf-8"))
    return "extended"


def _match_tree_to_stored(library: Library) -> None:
    """Rewrite each tracked file whose bytes aren't the ones git stored.

    `check_add` found the tree clean under the old attributes, so where a
    file differs from its blob it differs only by a conversion: a
    `framework.yaml` written with CRLF and committed under `autocrlf` is LF
    in git. With conversion off, git compares bytes, so that file would read
    as modified and the NEXT add would refuse the library as uncommitted
    (measured: 12 of 30 runs on this machine, because `git status` re-reads
    a file only when its timestamp is ambiguous). Compared byte for byte
    here, since a timestamp check (`git checkout-index`) skips such a file.

    Each rewritten file is staged again: the same blob, but the index's
    recorded size is the old one, and git counts a size change as modified
    without reading the file. `.gitattributes` is skipped: it is the one
    file this add has just changed on purpose.

    Each file is replaced, not written in place (857), so a disk that fills
    leaves the working copy as it was. A tracked symlink is skipped: git stores
    the link's text, so comparing that with the file the link points at finds a
    difference no conversion made, and there's nothing to match."""
    listed = _git(library.root, "ls-files", "-z")
    if listed.returncode != 0:
        raise LibraryError(f"git ls-files failed in {library.root}: {listed.stderr.strip()[:300]}")
    rewritten = []
    for name in filter(None, listed.stdout.split("\0")):
        if name == ATTRIBUTES:
            continue
        stored = subprocess.run(  # nosec B603 B607: fixed argv, no shell
            ["git", "-C", str(library.root), "cat-file", "blob", f":{name}"],
            capture_output=True,
            check=False,
        )
        path = library.root / name
        if path.is_symlink():
            continue
        if stored.returncode == 0 and path.is_file() and path.read_bytes() != stored.stdout:
            _replace_or_stop(path, stored.stdout)
            rewritten.append(name)
    if rewritten:
        done = _git(library.root, "add", "--", *rewritten)
        if done.returncode != 0:
            raise LibraryError(f"git add failed in {library.root}: {done.stderr.strip()[:300]}")


def _check_no_conversion(library: Library, paths: list[str]) -> None:
    """Refuse unless git itself reads `text` as unset on every path being
    added: a nested `.gitattributes` under `versions/` would override the
    root's, and only git's answer covers that."""
    staged = _git(library.root, "ls-files", "-z", "--", *paths).stdout.split("\0")
    staged = [p for p in staged if p]
    answer = _git(library.root, "check-attr", "-z", "text", "--", *staged)
    fields = answer.stdout.split("\0")
    converted = [fields[i] for i in range(0, len(fields) - 2, 3) if fields[i + 2] != "unset"]
    if answer.returncode != 0 or not staged or converted:
        raise LibraryError(
            "Git would convert line endings in "
            + (", ".join(converted[:5]) or "the files being added")
            + f", so the library wouldn't hold them as received. Its {ATTRIBUTES} must leave "
            f"`text` unset ({NO_CONVERSION}) on every path. Nothing was added."
        )


def source_path_of(version: str, export_file: str) -> str:
    """Where a version's rows say they were read from (1046, 80's ruling
    16657): the library's own copy of the export, by its path from the
    library root with forward slashes, so the rows are the same bytes in
    every clone. Never where the export was found: that folder is recorded
    nowhere, and `provenance.json`'s `export` holds only the file's name,
    bytes and sha256."""
    return f"versions/{version}/export/{export_file}"


#: Characters no Windows file name holds (Microsoft's "Naming Files, Paths,
#: and Namespaces"), with `/`, the one POSIX refuses; control characters are
#: checked by code point.
_NOT_IN_A_NAME = frozenset('<>:"/\\|?*')
#: Windows device names, the same source's list. Some Windows versions read
#: these as devices, bare or with an extension; on 10.0.26300 each was an
#: ordinary file but a bare NUL (eng1, 16696 and 16699). Git for Windows
#: refused to index a path with a segment named for one (`con`, `aux.1` and
#: `COM1`, eng1's arm V). A library is cloned on any of these, so all are refused.
_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{port}{n}" for port in ("COM", "LPT") for n in (*"123456789", "¹", "²", "³")}
)


def _reads_as_itself(name: object) -> bool:
    """True when `name` is one file name that Windows and POSIX both read as
    exactly itself, so the path it ends names the same file in every clone
    (eng1's 16689 and 16692 on PR 1048).

    The rule is Windows' naming rules, the stricter of the two: none of
    `<>:"/\\|?*` and no control character (a colon is a drive, `C:a.csv`, or
    a stream, `a.csv:s`; a backslash is a separator); no trailing dot or
    space, which Windows trims, so `a.csv.` and `a.csv ` read `a.csv`; no
    device name before the first dot; and not empty, `.` or `..`. A name that
    differs from a file only by case or is a short (8.3) alias passes here;
    `check_reparse` compares it with the export folder's own listing."""
    if not isinstance(name, str) or name in ("", ".", ".."):
        return False
    if any(ch in _NOT_IN_A_NAME or ord(ch) < 32 for ch in name):
        return False
    if name[-1] in ". ":
        return False
    return name.split(".")[0].rstrip(" ").upper() not in _DEVICE_NAMES


def _names_only_the_library(path: object, version: str) -> bool:
    """True for `versions/<version>/export/<file>` and nothing else: four
    segments split on `/`, the first three exactly `versions`, the version
    and `export`, and the version and the file each a name that reads as
    itself on every system (`_reads_as_itself`). So an absolute path, a
    drive, a UNC share, a backslash, `..`, an empty segment, a subfolder,
    another version and a name Windows would read as another are refused."""
    if not isinstance(path, str):
        return False
    parts = path.split("/")
    return (
        len(parts) == 4
        and parts[:3] == ["versions", version, "export"]
        and _reads_as_itself(parts[1])
        and _reads_as_itself(parts[3])
    )


def _refuse_a_source_path(what: str, path: object, version: str) -> None:
    if not _names_only_the_library(path, version):
        raise LibraryError(
            f"{what} would record `source_path` {path!r}. A version's rows name only the "
            f"library's copy of the export, as versions/{version}/export/<file> from the "
            "library root with forward slashes, the file a name every system reads as "
            "itself, so a version is the same bytes in every clone. Nothing was written."
        )


def _catalog_rows(controls: list, version: str, export_file: str) -> list[dict]:
    """The rows a writer records: each control with `source_path` set to
    the library's copy of the export (`source_path_of`). A guard, not a
    rewrite: one row whose `source_path` names anything else refuses the
    whole write, before the first byte is written (80's ruling 16657)."""
    import dataclasses

    path = source_path_of(version, export_file)
    rows = [{**dataclasses.asdict(c), "source_path": path} for c in controls]
    for row in rows:
        _refuse_a_source_path(
            f"Control {row.get('control_id')} of version {version}",
            row.get("source_path"),
            version,
        )
    return rows


def _refuse_an_empty_parse(library: Library, version: str, controls: list, record: dict) -> None:
    """80's ruling 1045/16576: a parse with no controls is a parser or rules
    mistake, never a parse of an export, so neither writer records one (`add`
    as a version, `reparse` as a version's current catalog). Refused after the
    parser returns and before the first write. Any count above zero is
    accepted, a drop against the prior parse included: provenance records
    both counts."""
    if controls:
        return
    rules = str((record or {}).get("rules") or "").strip()
    named = f"under rules {rules}" if rules else "naming no rules"
    raise LibraryError(
        f"The parser ({library.parser}) returned no controls for version {version}, {named}. "
        "A parse of an export can't be empty: this is a mistake in the parser or its rules, "
        "and the library doesn't record it. Nothing was written."
    )


def add_version(
    library: Library,
    export: Path,
    version: str,
    *,
    parse: Callable[[Path, str], tuple[list, dict]],
    content_root: Path | None,
    now: str,
    tool: dict,
) -> Added:
    """Add `export` as `version`: copy it, parse it through `parse` (the
    plugin call, which returns the controls and what to record about the
    parser), write the catalog in its license envelope and the provenance,
    write the change log against CURRENT, then commit and tag.

    Every refusal comes before the first write (`check_add`, an empty parse,
    1045/16576, and a row naming anything but the library's copy of the
    export, 1046); a parse that fails leaves nothing behind."""

    from policyforge.ingest.schema import LICENSED_MARKER, catalog_json
    from policyforge.textfile import write_text_lf

    digest, who = check_add(library, export, version)
    previous = current(library)
    controls, parser_record = parse(export, version)
    _refuse_an_empty_parse(library, version, controls, parser_record)
    rows = _catalog_rows(controls, version, export.name)

    folder = library.root / "versions" / version
    change_log = (
        library.root / "changes" / f"{previous}-to-{version}.md" if previous is not None else None
    )
    created: list[Path] = []
    # The library's own attributes file, byte for byte, to put back on a
    # failure: a `git checkout` of it would convert its line endings too.
    attributes_path = library.root / ATTRIBUTES
    restore = {attributes_path: attributes_path.read_bytes()} if attributes_path.exists() else {}
    links = {attributes_path: os.readlink(attributes_path)} if attributes_path.is_symlink() else {}
    try:
        # First, before anything is copied: `git add` reads the attributes
        # from the working tree, so the export is stored as received (461).
        attributes = _ensure_no_conversion(library)
        if attributes == "written":
            created.append(library.root / ATTRIBUTES)
        if attributes is not None:
            _match_tree_to_stored(library)
        # Never `exist_ok`: a folder already there is someone else's, so it is
        # refused here, before this call owns anything (b5 on PR 458).
        folder.parent.mkdir(exist_ok=True)
        folder.mkdir()
        created.append(folder)
        (folder / "export").mkdir()
        copied = folder / "export" / export.name
        shutil.copyfile(export, copied)
        if sha256_of(copied) != digest:
            raise LibraryError(f"{copied} doesn't match {export} after the copy.")
        catalog = folder / "controls.json"
        write_text_lf(
            catalog,
            catalog_json(rows, license=LICENSED_MARKER),
        )
        provenance = {
            "version": version,
            "added": now,
            "added_by": who,
            "export": {"file": export.name, "bytes": copied.stat().st_size, "sha256": digest},
            "controls": {
                "file": "controls.json",
                "sha256": sha256_of(catalog),
                "count": len(controls),
            },
            "parser": parser_record,
            "policyforge": tool,
        }
        write_text_lf(folder / "provenance.json", json.dumps(provenance, indent=2) + "\n")
        if change_log is not None:
            from policyforge.ingest.schema import load_controls

            old = load_controls(library.root / "versions" / previous / "controls.json")
            change_log.parent.mkdir(exist_ok=True)
            if change_log.exists():
                raise LibraryError(f"{change_log} is already there.")
            created.append(change_log)
            write_text_lf(
                change_log,
                change_log_text(old, controls, previous, version, content_root=content_root),
            )
        write_text_lf(library.root / CURRENT, version + "\n")
        paths = [str(folder.relative_to(library.root)), CURRENT]
        if change_log is not None:
            paths.append(str(change_log.relative_to(library.root)))
        if attributes is not None:
            paths.append(ATTRIBUTES)
        message = f"Add {library.parser} version {version}" + (
            f" (from {previous})" if previous else ""
        )
        for step in (("add", "--", *paths), ("commit", "-q", "-m", message)):
            if step[0] == "commit":
                _check_no_conversion(library, paths)
            done = _git(library.root, *step)
            if done.returncode != 0:
                raise LibraryError(
                    f"git {step[0]} failed in {library.root}: {done.stderr.strip()[:300]}"
                )
    except BaseException as exc:
        left = _undo(library, created, restore, links)
        if left:
            message = (
                f"{exc} The undo couldn't put back {', '.join(left)}. `git status` in "
                f"{library.root} shows what's left, and it has to go back before adding again."
            )
            raise LibraryError(message.strip()) from exc
        raise
    # Committed: a tag that fails leaves the version in, and says so.
    tagged = _git(library.root, "tag", f"v{version}")
    if tagged.returncode != 0:
        raise LibraryError(
            f"Version {version} is committed, but `git tag v{version}` failed: "
            f"{tagged.stderr.strip()[:300]}"
        )
    commit = _git(library.root, "rev-parse", "HEAD").stdout.strip()
    return Added(version, previous, folder, change_log, f"v{version}", commit, attributes)


@dataclass
class Reparse:
    """What `check_reparse` found: the version's record, the export to parse
    (the kept one, or the one `--export` named) and who commits."""

    version: str
    recorded: dict
    export: Path
    who: str


def check_reparse(library: Library, version: str, export: Path | None = None) -> Reparse:
    """A version to re-parse, or a refusal before anything is written (982
    part 3, 80's ruling 16487): a version the library doesn't hold (by its
    exact name); a provenance.json that can't be read or records no export
    sha256; a recorded export file name that is missing, that the rows
    couldn't carry (`_names_only_the_library`), or that the version's export
    folder, when it has one, doesn't list exactly (1046); a kept export, or
    one `export` names, whose sha256 isn't the
    recorded one; no export kept and none given; a `controls.json` that
    isn't the parse the provenance records (a hand edit, which a re-parse
    would bury); uncommitted changes; no git identity.

    Uncommitted changes are checked first after the version, so a kept export
    deleted from disk is refused as the change it is, not as a library that
    keeps none (eng1's N2 on PR 1045).

    The export is only ever read: a re-parse never writes its bytes, and an
    `export` given from outside isn't copied in."""
    held = versions(library)
    if version not in held:
        close = [name for name in held if name.casefold() == version.casefold()]
        hint = f" It holds {close[0]}, which differs by case." if close else ""
        known = ", ".join(held) or "none"
        raise LibraryError(f"No version {version} in {library.root} (it holds: {known}).{hint}")
    status = _git(library.root, "status", "--porcelain")
    if status.returncode != 0 or status.stdout.strip():
        raise LibraryError(
            f"{library.root} has changes not committed. A re-parse is one commit of its own: "
            "commit or set them aside first."
        )
    folder = library.root / "versions" / version
    recorded = _recorded(folder)
    if recorded is None or recorded.get("version") != version:
        raise LibraryError(
            f"{folder / 'provenance.json'} is missing, can't be read or names another version, "
            "so there is no record of which export this version is."
        )
    export_record = recorded.get("export")
    digest = export_record.get("sha256") if isinstance(export_record, dict) else None
    if not digest:
        raise LibraryError(
            f"Version {version}'s provenance.json records no export sha256, so no file can be "
            "shown to be its export. `library add` records one (export.sha256) for every "
            "version it adds; a version without it has to be added again from its export."
        )
    kept_name = export_record.get("file")
    if not isinstance(kept_name, str) or not kept_name:
        # The rows name the library's copy by this name (1046), so a name taken
        # from wherever --export points would differ by clone (quality's 16682).
        raise LibraryError(
            f"Version {version}'s provenance.json records no export file name (export.file), "
            f"so its rows couldn't name the library's copy of the export, "
            f"versions/{version}/export/<file>, the same in every clone. `library add` records "
            "one for every version it adds; a version without it has to be added again from "
            "its export. Nothing was written."
        )
    # Before the name is joined to any path (a drive or `..` in it would read
    # a file outside the version), and before the parse.
    _refuse_a_source_path(
        f"Version {version}'s recorded export.file {kept_name!r}",
        source_path_of(version, kept_name),
        version,
    )
    export_dir = folder / "export"
    if export_dir.is_dir():
        # A name that differs from the kept file by case, or is its short (8.3)
        # alias, opens it under Windows but names nothing under POSIX: only the
        # folder's own listing tells them apart (eng1's 16692 on PR 1048).
        listed = sorted(os.listdir(export_dir))
        if kept_name not in listed:
            raise LibraryError(
                f"Version {version}'s recorded export.file {kept_name!r} isn't a file in "
                f"{export_dir} by exactly that name (it holds: {', '.join(listed) or 'nothing'}), "
                "so its rows would name a file the library doesn't hold. Nothing was written."
            )
    kept = export_dir / kept_name
    if kept.is_file() and sha256_of(kept) != digest:
        raise LibraryError(
            f"{kept} isn't the export version {version} was added from (its sha256 isn't "
            f"{digest[:12]}, the one recorded). The library's copy changed; it is never "
            "rewritten here."
        )
    if export is not None:
        if not export.is_file():
            raise LibraryError(f"{export} is not a file.")
        if sha256_of(export) != digest:
            raise LibraryError(
                f"{export} isn't the export version {version} was added from: its sha256 isn't "
                f"{digest[:12]}, the one recorded at `library add`."
            )
    elif not kept.is_file():
        raise LibraryError(
            f"Version {version} doesn't keep its export ({folder / 'export'}). Pass "
            f"--export with the file it was added from (sha256 {digest[:12]})."
        )
    controls = recorded.get("controls")
    catalog = folder / "controls.json"
    if not isinstance(controls, dict) or not catalog.is_file():
        raise LibraryError(f"Version {version} has no recorded controls.json to re-parse.")
    if sha256_of(catalog) != controls.get("sha256"):
        raise LibraryError(
            f"{catalog} isn't the parse version {version}'s provenance.json records: it was "
            "changed after it was written. Put it back (`git checkout`) before re-parsing, "
            "so the record of the parse it replaces is true."
        )
    who = _git(library.root, "config", "user.name").stdout.strip()
    if not who:
        raise LibraryError(
            f"{library.root} has no git `user.name`, so there is no one to record as making "
            "this re-parse. Set it in that repository."
        )
    return Reparse(version, recorded, export if export is not None else kept, who)


@dataclass
class Reparsed:
    version: str
    prior_sha256: str
    sha256: str
    rules: str
    commit: str


def reparse_version(
    library: Library,
    version: str,
    *,
    parse: Callable[[Path, str], tuple[list, dict]],
    now: str,
    tool: dict,
    export: Path | None = None,
) -> Reparsed:
    """Re-derive `version`'s `controls.json` from its export with today's
    parser (982 part 3, 80's ruling 16487), and record the parse it replaces.

    The export is theirs and the parse is ours: the export's bytes and the
    version's name and tag never change, and the provenance keeps `version`,
    `added`, `added_by` and `export` as `add` wrote them. What changes is
    `controls` (the new file's sha256 and count), `parser` (with the rules
    it parsed under, which it must name), `policyforge`, and `parsed` and
    `parsed_by`; the replaced parse goes on the end of `prior_parses` with
    its sha256, count, date, parser and tool, so `catalog_trace` still traces
    a document built from it. A parse identical to the current one is
    refused and writes nothing. One commit; no tag moves."""

    from policyforge.ingest.schema import LICENSED_MARKER, catalog_json
    from policyforge.textfile import normalize_newlines

    found = check_reparse(library, version, export)
    recorded = found.recorded
    controls, parser_record = parse(found.export, version)
    _refuse_an_empty_parse(library, version, controls, parser_record)
    rules = str((parser_record or {}).get("rules") or "").strip()
    if not rules:
        raise LibraryError(
            f"The parser ({library.parser}) names no rule identity for this parse, so the "
            "re-parse couldn't record which rules it was made under. A parser whose rules "
            "can change without the export changing has to report them (ParseResult.rules). "
            "Nothing was written."
        )
    # `check_reparse` refused a version that records no export file name.
    export_file = recorded["export"]["file"]
    text = catalog_json(_catalog_rows(controls, version, export_file), license=LICENSED_MARKER)
    # The bytes `add` writes for the same text (`write_text_lf`).
    data = normalize_newlines(text).encode("utf-8")
    new_sha = hashlib.sha256(data).hexdigest()
    folder = library.root / "versions" / version
    catalog, provenance = folder / "controls.json", folder / "provenance.json"
    prior_sha = str(recorded["controls"]["sha256"])
    if new_sha == prior_sha:
        raise LibraryError(
            f"Today's parse of version {version} is identical to its current controls.json "
            f"(sha256 {new_sha[:12]}): nothing to re-parse. Nothing was written."
        )
    prior = {
        "sha256": prior_sha,
        "count": recorded["controls"].get("count"),
        "parsed": _parsed_on(recorded),
        "parsed_by": recorded.get("parsed_by") or recorded.get("added_by"),
        "parser": recorded.get("parser"),
        "policyforge": recorded.get("policyforge"),
        "superseded": now,
    }
    updated = {
        **recorded,
        "controls": {"file": "controls.json", "sha256": new_sha, "count": len(controls)},
        "parser": parser_record,
        "policyforge": tool,
        "parsed": now,
        "parsed_by": found.who,
        PRIOR_PARSES: [*(recorded.get(PRIOR_PARSES) or []), prior],
    }
    before = {path: path.read_bytes() for path in (catalog, provenance)}
    paths = [str(path.relative_to(library.root).as_posix()) for path in before]
    try:
        _replace_or_stop(catalog, data)
        _replace_or_stop(provenance, (json.dumps(updated, indent=2) + "\n").encode("utf-8"))
        message = f"Re-parse {library.parser} version {version} (rules: {rules})"
        for step in (("add", "--", *paths), ("commit", "-q", "-m", message)):
            done = _git(library.root, *step)
            if done.returncode != 0:
                raise LibraryError(
                    f"git {step[0]} failed in {library.root}: {done.stderr.strip()[:300]}"
                )
    except BaseException:
        _git(library.root, "reset", "-q", "--", *paths)
        for path, held in before.items():
            with contextlib.suppress(OSError):
                replace_bytes(path, held)
        raise
    commit = _git(library.root, "rev-parse", "HEAD").stdout.strip()
    return Reparsed(version, prior_sha, new_sha, rules, commit)


def _put_back(path: Path, data: bytes, link: str | None) -> None:
    """`path` as it was before the add: its bytes, or the link it was. What's already as it was
    isn't written, so an add that never changed it needs no room to undo (857)."""
    if link is None:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            replace_bytes(path, data)
        return
    if path.is_symlink() and os.readlink(path) == link:
        return
    # Made beside it and moved over, so a failure leaves what's there.
    beside = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    os.symlink(link, beside)
    try:
        os.replace(beside, path)
    except BaseException:
        beside.unlink(missing_ok=True)
        raise


def _undo(
    library: Library,
    created: list[Path],
    restore: dict[Path, bytes],
    links: dict[Path, str] | None = None,
) -> list[str]:
    """Put the library back as `check_add` found it: **only what this call
    created** is removed (a folder or file already there is never touched,
    b5 on PR 458), each file in `restore` gets its own bytes back (or, if it's
    in `links`, its link), and CURRENT and the index are as committed.

    An add that failed on a full disk runs this on the same full disk, so a
    file in `restore` is replaced, not written in place (857): if there's no
    room, it stays as it is rather than losing its tail, the rest of the undo
    still runs, and the file is in the list this returns, as is anything else
    this couldn't put back."""
    paths = ("versions", "changes", CURRENT, ATTRIBUTES)
    unstaged = _git(library.root, "reset", "-q", "--", *paths)
    for path in reversed(created):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    for folder in (library.root / "changes", library.root / "versions"):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    left = []
    # A full disk refuses git its index lock; what was just removed may have made the room.
    if unstaged.returncode != 0:
        unstaged = _git(library.root, "reset", "-q", "--", *paths)
        if unstaged.returncode != 0:
            left.append(f"the index ({unstaged.stderr.strip()[:200]})")
    for path, data in restore.items():
        try:
            _put_back(path, data, (links or {}).get(path))
        except OSError as exc:
            left.append(f"{path} ({exc.strerror or exc})")
    try:
        if _git(library.root, "ls-files", "--error-unmatch", CURRENT).returncode == 0:
            back = _git(library.root, "checkout", "-q", "--", CURRENT)
            if back.returncode != 0:
                left.append(f"{library.root / CURRENT} ({back.stderr.strip()[:200]})")
        else:
            (library.root / CURRENT).unlink(missing_ok=True)
    except OSError as exc:
        left.append(f"{library.root / CURRENT} ({exc.strerror or exc})")
    return left


def change_log_text(old, new, previous: str, version: str, *, content_root: Path | None) -> str:
    """The change log from `previous` to `version`: what drift reports, each
    item by id (and level), with the documents that cite it. It says what to
    re-read; it never recommends regenerating."""
    from policyforge.frameworks.drift import ADDED, REMOVED, analyze_drift

    report = analyze_drift(old, new, content_root=content_root)
    lines = [
        f"# Changes from {previous} to {version}",
        "",
        f"{len(report.substantive)} change(s) to review, "
        f"{len(report.mapping_only)} mapping-only, {len(report.editorial)} editorial.",
        "",
    ]
    if content_root is None:
        lines += ["No content tree was given, so no document is named below.", ""]

    held = {
        c.control_id: list(c.requirements)
        for side in (old, new)
        for c in side
        if getattr(c, "requirements", None)
    }

    def entry(change) -> str:
        what = change.control_id + (f" ({change.level})" if change.level else "")
        fields = f": {', '.join(change.fields)}" if change.fields else ""
        documents = report.impacts.get(change.control_id)
        cited = ", ".join(documents.documents) if documents and documents.documents else ""
        line = f"- **{what}**{fields}"
        if cited:
            line += f". Cited by: {cited}"
        if change.detail:
            line += "\n" + "\n".join(f"  {row}" for row in change.detail.splitlines())
        if change.kind in (ADDED, REMOVED) and change.control_id in held:
            # A control that arrives or leaves brings or takes its level
            # requirements: each is named, with its level.
            line += "".join(
                f"\n  - {r.requirement_id}" + (f" ({r.level})" if r.level else "")
                for r in held[change.control_id]
            )
        return line

    for title, kind in (("Added", ADDED), ("Removed", REMOVED)):
        found = [c for c in report.changes if c.kind == kind]
        if found:
            lines += [f"## {title}", "", *(entry(c) for c in found), ""]
    changed = [c for c in report.substantive if c.kind not in (ADDED, REMOVED)]
    if changed:
        lines += ["## Changed", "", *(entry(c) for c in changed), ""]
    if report.mapping_only:
        lines += ["## Mappings only", "", *(entry(c) for c in report.mapping_only), ""]
    editorial = [c for c in report.editorial if c.kind not in (ADDED, REMOVED)]
    if editorial:
        lines += ["## Editorial", "", *(entry(c) for c in editorial), ""]
    if not report.changes:
        lines += ["Nothing changed between the two versions.", ""]
    documents = report.affected_documents
    if documents:
        lines += ["## Documents to re-read", "", *(f"- {d}" for d in documents), ""]
    return "\n".join(lines).rstrip() + "\n"
