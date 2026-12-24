"""The sdist and wheel of a release, built from the public snapshot, checked, and
printed for the user to upload.

**Nothing here uploads, submits or pushes.** The upload is the user's own act
with their own PyPI token: this module builds the files, checks them, and
prints the exact `twine upload` line (file paths, no token) and stops.

What it holds, each measured and printed:

- **The files come from P's tree** (the public snapshot `scripts/publish_public.py`
  builds), never from the private release tree: `build_from_tree` is given a
  directory holding P's files and nothing else.
- **No filtered path in either file.** `filtered_reason` reads the rules from
  the snapshot tooling itself (`publish_public.PUBLIC_DROPPED`, and
  `release_check.LICENSED_PATHS`), never a second copy: a path the snapshot
  would remove, a licensed parser's path, or anything under a `tests/` or
  `licensed/` folder at any depth, in the wheel's layout (`policyforge/...`)
  or the sdist's (`policyforge-X.Y.Z/src/policyforge/...`). **It reads names
  and no bytes**: a licensed module's compiled or stub file, or a package folder of its
  name, passes it, which is the shared path rule's own
  stated limit; the content layers are the gate for a copy under another name,
  and a git export of P holds none of those files.
- **The name is `policyforge`** in `pyproject.toml`, and the wheel's and the
  sdist's own metadata say the same name and the version the tag gives.
- **The build runs the environment's `setuptools`** (`requirements/build.txt`
  must be installed on the machine that cuts the release): a machine without
  it fails the step whole, naming the missing module, and nothing is built.
- **`twine check`** passes both files. A machine without twine fails the step
  (it says so and names the install line); a check that did not run is never a pass.
- **The name on PyPI** is re-read at build time: one GET of
  `https://pypi.org/pypi/<name>/json`, nothing about this project in the
  request. A 404 is a free name. A 200 passes only when one of the project's
  URLs there is this repository's own address (`github.com` and the path
  `/<repository>`, with an optional `.git` or trailing `/`; another host, a
  port, userinfo or a longer path does not match). **That is the project's
  own claim, not proof of ownership**: anyone can write any URL into their
  metadata. The proof is PyPI's: it refuses an upload from a token that does
  not own the name, and the user's token does or does not. Any other answer
  is a failure that names what came back.

Every outside effect (building, twine, the name fetch) is a parameter, so the
tests run against stand-ins and no test touches the network.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
import subprocess
import sys
import tarfile
import tomllib
import urllib.parse
import zipfile
from collections.abc import Callable
from pathlib import Path

#: The distribution name this project publishes under.
PYPI_NAME = "policyforge"
PYPI_JSON_URL = "https://pypi.org/pypi/{name}/json"

#: PEP 517's two build hooks, each run in the tree's own directory and in ITS OWN
#: process. The backend is the pinned `setuptools` in the running environment
#: (`requirements/build.txt`), the same one `pip install --no-build-isolation`
#: uses on P: no fetch happens. Two processes because one process running
#: `build_sdist` and then `build_wheel` wrote the wheel into the sdist's staging
#: folder inside the tree and left none in the output (measured with setuptools
#: 84.1.0).
_BUILD_HOOKS = "import sys, setuptools.build_meta as b; getattr(b, sys.argv[1])(sys.argv[2])"
_HOOKS = ("build_sdist", "build_wheel")


def _scripts_on_path() -> None:
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)


def filter_rules() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(`PUBLIC_DROPPED`, `LICENSED_PATHS`): the snapshot tooling's own lists,
    imported when asked for. A lazy import: `publish_public` and
    `release_check` both import this module."""
    _scripts_on_path()
    import publish_public
    import release_check

    return tuple(publish_public.PUBLIC_DROPPED), tuple(release_check.LICENSED_PATHS)


def _key(name: str) -> str:
    """A member name as the licensed-path rule compares it: `\\` as `/`,
    Windows' trailing dots, spaces and `:<stream>` dropped, normalized and
    casefolded (the same reading `release_check.licensed_in_archive` gives)."""
    _scripts_on_path()
    import release_check

    return release_check._path_key(name)


def filtered_reason(name: str, *, sdist: bool = False) -> str:
    """Why a dist member must not ship, or "" when it may. `name` is the
    member's name as the archive stores it; for an sdist the first component
    (`policyforge-X.Y.Z/`) is the archive's own root and is read past."""
    dropped, licensed = filter_rules()
    key = _key(name)
    if sdist:
        key = key.split("/", 1)[1] if "/" in key else ""
    if not key:
        return ""
    parts = key.split("/")
    for folder in ("tests", "licensed"):
        if folder in parts:
            return f"under a `{folder}/` folder"
    for entry in dropped:
        if key == entry or (entry.endswith("/") and key.startswith(entry)):
            return f"removed from the public snapshot (`{entry}`)"
    # A licensed parser's path: `src/policyforge/ingest/<m>.py` in a checkout,
    # `policyforge/ingest/<m>.py` in a wheel. Both forms, at any depth.
    for path in licensed:
        entry = _key(path)
        for form in {entry, entry.removeprefix("src/")}:
            if key == form or key.endswith("/" + form):
                return f"a licensed parser (`{path}`)"
    return ""


def project_name(pyproject_text: str) -> str | None:
    """`[project].name` of a `pyproject.toml`, or None when it has none."""
    try:
        name = tomllib.loads(pyproject_text).get("project", {}).get("name")
    except tomllib.TOMLDecodeError:
        return None
    return name if isinstance(name, str) else None


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def member_names(dist: Path) -> list[str]:
    """Every member name of a wheel (zip) or sdist (tar.gz), in order."""
    if dist.suffix == ".whl":
        with zipfile.ZipFile(dist) as archive:
            return archive.namelist()
    with tarfile.open(dist, mode="r:gz") as archive:
        return archive.getnames()


def _core_metadata(dist: Path) -> dict[str, str]:
    """`Name` and `Version` from the dist's own `METADATA` or `PKG-INFO`."""
    wanted = "METADATA" if dist.suffix == ".whl" else "PKG-INFO"
    text = ""
    if dist.suffix == ".whl":
        with zipfile.ZipFile(dist) as archive:
            for name in archive.namelist():
                if posixpath.basename(name) == wanted and name.count("/") == 1:
                    text = archive.read(name).decode("utf-8", "replace")
                    break
    else:
        with tarfile.open(dist, mode="r:gz") as archive:
            for member in archive.getmembers():
                is_it = member.isfile() and member.name.count("/") == 1
                if is_it and posixpath.basename(member.name) == wanted:
                    handle = archive.extractfile(member)
                    text = handle.read().decode("utf-8", "replace") if handle else ""
                    break
    found: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            break
        field, _, value = line.partition(":")
        if field in ("Name", "Version"):
            found.setdefault(field, value.strip())
    return found


def inspect_dists(dists: list[Path], version: str) -> tuple[bool, list[str]]:
    """The measured findings over the built files: exactly one wheel and one
    sdist, each named for this project and version, each member allowed."""
    wheels = [d for d in dists if d.suffix == ".whl"]
    sdists = [d for d in dists if d.name.endswith(".tar.gz")]
    lines = [f"built: {len(wheels)} wheel(s), {len(sdists)} sdist(s) (must be 1 and 1)"]
    ok = len(wheels) == 1 and len(sdists) == 1 and len(dists) == 2
    for dist in dists:
        is_sdist = dist.name.endswith(".tar.gz")
        names = member_names(dist)
        hits = [(n, why) for n in names if (why := filtered_reason(n, sdist=is_sdist))]
        lines.append(f"{dist.name}: {len(names)} member(s); filtered paths {len(hits)} (must be 0)")
        for name, why in hits[:10]:
            lines.append(f"    {name}: {why}")
        meta = _core_metadata(dist)
        named = _normalized(meta.get("Name", "")) == _normalized(PYPI_NAME)
        versioned = meta.get("Version") == version
        lines.append(
            f"{dist.name}: metadata Name {meta.get('Name')!r} (must be {PYPI_NAME!r}), "
            f"Version {meta.get('Version')!r} (must be {version!r})"
        )
        ok = ok and not hits and named and versioned
    return ok, lines


def build_from_tree(tree: Path, out: Path) -> list[Path]:
    """Build the sdist and the wheel of the project in `tree` into `out`, by
    PEP 517's hooks in a child process whose working directory is `tree`.
    Returns the files written, sorted. Raises `RuntimeError` with the tail of
    the build's output when it fails."""
    out.mkdir(parents=True, exist_ok=True)
    for hook in _HOOKS:
        proc = subprocess.run(
            [sys.executable, "-c", _BUILD_HOOKS, hook, str(out)],
            cwd=tree,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
        if proc.returncode != 0:
            tail = "\n".join(((proc.stdout or "") + (proc.stderr or "")).splitlines()[-15:])
            raise RuntimeError(f"{hook} exited {proc.returncode}:\n{tail}")
    return sorted(p for p in out.iterdir() if p.suffix == ".whl" or p.name.endswith(".tar.gz"))


def real_twine_check(files: list[Path]) -> tuple[int, str]:
    """`python -m twine check <files>`: (exit status, its output). Status 127
    when twine is not installed, said in the output, so a missing tool never
    reads as a pass."""
    probe = subprocess.run(
        [sys.executable, "-c", "import twine"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if probe.returncode != 0:
        return 127, "twine is not installed here; install it (`python -m pip install twine`)"
    proc = subprocess.run(
        [sys.executable, "-m", "twine", "check", *map(str, files)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def real_fetch_pypi(name: str) -> tuple[int, dict | None]:
    """One anonymous GET of PyPI's JSON for `name`: (HTTP status, the parsed
    body or None). The request names the project's NAME and nothing else about
    it; the User-Agent is generic. A network failure raises `OSError`."""
    import urllib.error
    import urllib.request

    url = PYPI_JSON_URL.format(name=name)
    request = urllib.request.Request(url, headers={"User-Agent": "release-tooling"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310  # nosemgrep
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None


def names_repository(url: str, repository: str) -> bool:
    """Whether `url` is the address of `repository` on GitHub: scheme http or
    https, host `github.com` or `www.github.com` with no port and no userinfo,
    and a path of exactly `/<repository>`, with an optional `.git` and
    trailing `/`. A substring test read `<repository>-fork` and
    `evil.example/?r=<repository>` as ours (eng1 on 1044)."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or host not in ("github.com", "www.github.com"):
        return False
    if port is not None or "@" in parts.netloc or parts.query or parts.fragment:
        return False
    path = parts.path.rstrip("/").removesuffix(".git")
    return path.lower() == "/" + repository.lower()


def name_on_pypi(
    fetch: Callable[[str], tuple[int, dict | None]], repository: str
) -> tuple[bool, list[str]]:
    """Whether `PYPI_NAME` may be uploaded to: free (404), or registered with a
    URL that is `repository`'s own address. A URL in the metadata is the
    project's claim, not proof of ownership; PyPI refuses an upload from a
    token that does not own the name."""
    try:
        status, body = fetch(PYPI_NAME)
    except OSError as exc:
        return False, [
            f"PyPI name {PYPI_NAME!r}: could not fetch ({type(exc).__name__}: {exc}); retry"
        ]
    if status == 404:
        return True, [f"PyPI name {PYPI_NAME!r}: 404, the name is free"]
    if status == 200 and isinstance(body, dict):
        info = body.get("info") or {}
        urls = [str(info.get("home_page") or ""), str(info.get("project_url") or "")]
        urls += [str(v) for v in (info.get("project_urls") or {}).values()]
        ours = any(names_repository(u, repository) for u in urls)
        version = info.get("version")
        return ours, [
            f"PyPI name {PYPI_NAME!r}: registered, latest {version!r}; "
            + (
                f"a URL in it is {repository} (its own claim; PyPI checks the token)"
                if ours
                else f"it does not name {repository}: not ours"
            )
        ]
    return False, [f"PyPI name {PYPI_NAME!r}: answered {status}, not 404 and not a project record"]


def upload_line(files: list[Path]) -> str:
    """The exact command the user runs: no token, one quoted path per file."""
    return "twine upload " + " ".join(shlex.quote(str(f)) for f in files)


def run_all(
    tree: Path,
    out: Path,
    version: str,
    *,
    repository: str,
    build: Callable[[Path, Path], list[Path]] = build_from_tree,
    twine: Callable[[list[Path]], tuple[int, str]] = real_twine_check,
    fetch: Callable[[str], tuple[int, dict | None]] = real_fetch_pypi,
) -> tuple[bool, list[str], list[Path]]:
    """Build from `tree`, inspect, `twine check`, read the name; (ok, measured
    lines, the files). The upload line is added only when everything holds."""
    lines: list[str] = []
    pyproject = tree / "pyproject.toml"
    name = project_name(pyproject.read_text(encoding="utf-8")) if pyproject.is_file() else None
    lines.append(f"pyproject.toml [project].name {name!r} (must be {PYPI_NAME!r})")
    ok = name == PYPI_NAME
    try:
        files = build(tree, out)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return False, [*lines, f"the build failed: {exc}"], []
    inspected, said = inspect_dists(files, version)
    lines += said
    ok = ok and inspected
    status, output = twine(files)
    lines.append(f"twine check: exit {status} (must be 0)")
    lines += [f"    {row}" for row in output.splitlines()[:12]]
    ok = ok and status == 0
    free, said = name_on_pypi(fetch, repository)
    lines += said
    ok = ok and free
    if ok:
        lines.append(
            "UPLOAD, yours to run with your own PyPI token (no session uploads): "
            + upload_line(files)
        )
    return ok, lines, files
