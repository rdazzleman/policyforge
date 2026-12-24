"""Where framework content lives, and who is allowed to hold a copy of it.

Some of the catalogs this project maps between are public-domain government
works and some are licensed. That is not a detail of packaging — it decides
which repository a file may sit in, and getting it wrong is a license
breach rather than a bug.

The arrangement this supports has two repositories with different rights:

* **This one** is open, Apache-licensed, and may hold only content anyone
  may redistribute: NIST 800-53, FedRAMP, ARC-AMPE, the HIPAA Security Rule.
  A HITRUST CSF export must never be committed here, and `local_content/` is
  gitignored precisely so an accidental copy cannot be.
* **The organization's own repository** — private, holding its `docs/` tree,
  its `topics.yaml`, its config — very often *may* hold that same HITRUST
  export, because its own MyCSF license permits internal use. Telling that
  organization to keep its licensed catalog outside its own private repo,
  when the license allows it, is a restriction this project has no standing
  to impose and which makes CI harder for no benefit.

So the rule cannot be "licensed content never goes in a repo". It has to be
"licensed content never goes in a repo that has not said it may hold it",
and that is a decision only the repository owner can make. They make it once,
in config:

    frameworks:
      allow_licensed_in_repo: true    # our MyCSF license permits this

This project's own config does not set it, so `policyforge check` fails here
the moment licensed content is committed — while the same command passes in
a repository whose owner has declared the right. The mechanism is a declared
permission rather than a path convention, because a path convention is a
thing you can forget and a failing check is not.

**What is not decided here.** Whether a *generated document* citing
`[HITRUST 01.c]` may be redistributed is a question about identifiers,
paraphrase and fair use that depends on the license and the jurisdiction,
and this tool has no business answering it. What it can do is tell you which
of your documents drew on licensed material — see `derived_from` — so the
question is asked about the right files by someone qualified to answer it.
"""

from __future__ import annotations

import copy
import hashlib
import io
import os

# Used for exactly one thing: asking git whether a path is tracked.
import subprocess  # nosec B404
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from policyforge.ingest.schema import CatalogFile

T = TypeVar("T")

#: Filename declaring what a framework directory holds and under what terms.
MANIFEST_NAME = "framework.yaml"

#: Searched in order when config names none. `data/frameworks` is what ships
#: with this project; `frameworks/` is where a consuming repository would
#: naturally put its own, next to its `docs/`.
DEFAULT_SEARCH_PATHS = ("data/frameworks", "frameworks", "local_content")

PUBLIC_DOMAIN = "public-domain"
LICENSED = "licensed"
#: A catalog with no manifest and no mark in its file. Not a license a manifest can declare.
UNMARKED = "unmarked"


@dataclass
class Framework:
    """One catalog on disk, and the terms it came with."""

    id: str
    path: Path
    name: str = ""
    version: str = ""
    #: `public-domain` or `licensed`. Anything a manifest does not declare is
    #: treated as licensed: assuming content is freely redistributable
    #: because nobody said otherwise is the failure mode with consequences.
    license: str = LICENSED
    source: str = ""
    notes: str = ""
    #: The framework key the catalog DECLARES (#295), e.g. `nist-800-53`, from
    #: `framework_id:` in its manifest: the identity citations, crosswalks,
    #: coverage and `/satisfies` all key it by. Not the manifest's `id:`,
    #: which names the directory (`nist-800-53-r5`). It wins over keying from the prose name;
    #: empty when the manifest has none. The manifest field is not called
    #: `key:` because gitleaks' generic-api-key rule reads `key: <long token>`
    #: as a secret (it flagged `cfr-170-315-onc-certification`).
    key: str = ""
    #: True when a manifest was found. Without one there is nothing to go on
    #: but the directory's location, so the framework is reported as
    #: undeclared rather than assumed safe.
    declared: bool = False
    #: The unit the regulation names as a requirement, for document reach
    #: (80's ruling on #423): `section`, `criterion` or `structure`. Empty for
    #: a catalog whose ids have a grammar in `topics.anchoring` or no nesting.
    family: str = ""
    #: {id: the id whose family it belongs to}, where the catalog's structure
    #: and the regulation disagree, each with its reason in the manifest.
    family_overrides: dict = field(default_factory=dict)
    #: Ids nested in the catalog for structure only: each is its own family.
    structure_only: tuple = ()
    #: The relationship every pair of this catalog's PUBLISHED crosswalk
    #: has, when its source declares it (#408): CSF 2.0's is
    #: `source-untyped`. Empty for a catalog that declares none, whose
    #: published pairs read as they always have.
    crosswalk_relationship: str = ""
    #: Who published that crosswalk, for a report's wording (#449): CSF 2.0's
    #: is `NIST OLIR 186`. Empty when undeclared.
    crosswalk_source: str = ""
    #: `family_links:` as the manifest writes it (#449): a source's link from
    #: one of this catalog's ids to a WHOLE family of another catalog, never
    #: to a control in it. Read by `declared_family_links` (#448).
    family_links: dict = field(default_factory=dict)
    #: `leaf_parts:` (#441): `listed` when a part cited below one of the
    #: catalog's leaves stands only if the leaf's text lists it; empty when
    #: the catalog keeps the residual (any part below a leaf stands).
    leaf_parts: str = ""
    #: `leaf_parts_measured:` what the setting rests on: the measurement,
    #: with where and when it was taken. A switch with none is refused.
    leaf_parts_measured: str = ""
    #: `citation_names:` the names a citation may give this catalog after a
    #: bare `NIST` label (#538, product's ruling 7778): `800-53` and
    #: `SP 800-53 Rev. 5` for SP 800-53, `CSF 2.0` for the CSF. Declared, so
    #: nothing is inferred from the display name in either direction. Empty
    #: for a catalog that declares none, which no bare `NIST` part can cite.
    citation_names: tuple = ()
    #: `tailors:` the id of the catalog this one tailors (product's ruling
    #: 8424 on #603): FedRAMP's is `nist-800-53-r5`. A cited id the tailoring
    #: doesn't carry is looked for there, so `check` can say whether it is
    #: invented or only untailored. Empty for a catalog that tailors none.
    tailors: str = ""
    #: Why a manifest that exists grants nothing, when PyYAML's two safe
    #: loaders read it differently (80's ruling on #580). Empty otherwise.
    refused: str = ""

    @property
    def redistributable(self) -> bool:
        return self.license == PUBLIC_DOMAIN

    @property
    def controls_path(self) -> Path:
        return self.path / "controls.json"

    @property
    def has_controls(self) -> bool:
        return self.controls_path.exists()


@cache
def _manifest_loader() -> type:
    """The faster of PyYAML's two safe loaders, chosen once (#580): libyaml's
    `CSafeLoader` where PyYAML was built with it, else the pure-Python
    `SafeLoader`. Both have the same constructor and resolver. `check` reads
    each shipped manifest many times a call: in a project `init` laid out, a
    one-document `check_tree` took 1.09 s with the pure-Python loader and
    0.56 s with libyaml's."""
    import yaml

    return getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@cache
def _bundled_catalogs() -> Path | None:
    """The package's own catalog directory, resolved, or None when this
    install has none."""
    try:
        from policyforge.scaffold import bundled_root

        return Path(str(bundled_root().joinpath("frameworks"))).resolve()
    except (RuntimeError, ModuleNotFoundError, OSError):
        return None


@cache
def _shipped_manifests() -> frozenset[str]:
    """The sha256 of each manifest this install ships, hashed once per
    process from the package's own catalog directory."""
    bundled = _bundled_catalogs()
    if bundled is None:
        return frozenset()
    return frozenset(
        hashlib.sha256(path.read_bytes()).hexdigest() for path in bundled.glob(f"*/{MANIFEST_NAME}")
    )


def _readers(raw: bytes) -> tuple[type, ...]:
    """The loaders a manifest of these bytes is read with (80's rulings on
    #580): what a manifest grants must not depend on whether this install's
    PyYAML has libyaml. A manifest whose bytes are exactly those of one this
    install ships is read by the faster loader alone, wherever it sits
    (`init` copies them into a project's `data/frameworks/`), because
    `test_both_loaders_read_every_bundled_manifest_the_same` holds the two
    equal on every manifest this tree ships. Any other, a shipped one changed
    by one byte included, is read by both, and must read the same."""
    import yaml

    fast = _manifest_loader()
    if fast is yaml.SafeLoader or hashlib.sha256(raw).hexdigest() in _shipped_manifests():
        return (fast,)
    return (fast, yaml.SafeLoader)


def _parse(loader_class: type, text: str) -> object:
    """What `yaml.safe_load` does, with `loader_class`."""
    loader = loader_class(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _manifest(directory: Path) -> tuple[dict, str]:
    """(what `directory`'s manifest says, why it was refused).

    `({}, "")` when there is no manifest, or when no loader reads it.
    `({}, <why>)` when the loaders read it differently: one reads it and
    another refuses it, or they read different values.

    Under `one_reading`, each manifest is parsed once and every caller gets
    its own copy: a plan asked this 8,776 times of a few dozen manifests
    (1005).
    """
    return copied_once(("manifest-reading", directory), lambda: _manifest_read(directory))


def _manifest_read(directory: Path) -> tuple[dict, str]:
    """`_manifest`, read off the disk."""
    import yaml

    manifest = directory / MANIFEST_NAME
    if not manifest.exists():
        return {}, ""
    raw = manifest.read_bytes()
    # Decoded as `read_text` decodes: strict UTF-8, universal newlines.
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").read()
    readings: list[tuple[type, object]] = []
    for loader_class in _readers(raw):
        try:
            readings.append((loader_class, _parse(loader_class, text)))
        except yaml.YAMLError as exc:
            readings.append((loader_class, exc))
    # repr, not ==: 1, 1.0 and True are == and are different readings, and
    # a NaN is not == to itself.
    outcomes = {None if isinstance(read, yaml.YAMLError) else repr(read) for _, read in readings}
    if len(outcomes) > 1:
        return {}, _disagreement(readings)
    data = readings[0][1]
    return (data if isinstance(data, dict) else {}), ""


def _disagreement(readings: list[tuple[type, object]]) -> str:
    """Why a manifest the two loaders read differently grants nothing."""
    import yaml

    def name(loader_class: type) -> str:
        return "the pure-Python reader" if loader_class is yaml.SafeLoader else "libyaml"

    reading = [c for c, r in readings if not isinstance(r, yaml.YAMLError)]
    refusing = [(c, r) for c, r in readings if isinstance(r, yaml.YAMLError)]
    if refusing:
        # Two loaders that disagree: one reads it and the other refuses it.
        (refuser, error), *_ = refusing
        how = f"{name(reading[0])} reads it; {name(refuser)} refuses it, {type(error).__name__}"
    else:
        how = "they read it to different values"
    return (
        f"{MANIFEST_NAME} refused: PyYAML's two safe loaders disagree on it ({how}). "
        "Often the cause is a tab, a byte-order mark or a NEL character."
    )


def _read_manifest(directory: Path) -> dict:
    return _manifest(directory)[0]


def load_framework(directory: Path) -> Framework:
    """Read one framework directory, declared or not."""
    from policyforge.ingest.schema import envelope_license

    data, refused = _manifest(directory)
    # Either spelling of the key, read as an envelope is (1031): a manifest
    # is public only when every license it states is public, so one whose two
    # keys disagree reads licensed, whichever comes first.
    license = envelope_license(data).strip().lower()
    return Framework(
        id=str(data.get("id") or directory.name),
        path=directory,
        name=str(data.get("name") or directory.name),
        version=str(data.get("version") or ""),
        license=PUBLIC_DOMAIN if license == PUBLIC_DOMAIN else LICENSED,
        source=str(data.get("source") or ""),
        notes=str(data.get("notes") or ""),
        key=str(data.get("framework_id") or "").strip(),
        declared=bool(data),
        family=str(data.get("family") or "").strip(),
        family_overrides={str(k): str(v) for k, v in (data.get("family_overrides") or {}).items()},
        structure_only=tuple(str(i) for i in (data.get("structure_only") or ())),
        crosswalk_relationship=str(data.get("crosswalk_relationship") or "").strip(),
        crosswalk_source=str(data.get("crosswalk_source") or "").strip(),
        family_links=dict(data.get("family_links") or {}),
        leaf_parts=str(data.get("leaf_parts") or "").strip(),
        leaf_parts_measured=" ".join(str(data.get("leaf_parts_measured") or "").split()),
        citation_names=tuple(
            " ".join(str(n).split()) for n in (data.get("citation_names") or ()) if str(n).strip()
        ),
        tailors=str(data.get("tailors") or "").strip(),
        refused=refused,
    )


def frameworks_config(config: dict | None = None) -> dict:
    """Normalize the `frameworks:` block, which has had two shapes.

    The first shape was a list of `{id, source, path}` entries. It was
    documented for a long time and read by nothing, so config files in the
    wild contain it — and a version that crashed on them would break every
    existing install at once. The paths it names are carried over as search
    roots, which is the only part of it that was ever actionable.

    `allow_licensed_in_repo` did not exist in that shape, so it stays off.
    Defaulting a permission to on because an old config could not express it
    is exactly backwards.

    Any other shape raises (805), for a config that came by a route other than
    `load_config`, which refuses the same thing naming the file. Reading it as no
    block would read every catalog it meant to name as the project's own words.
    """
    from policyforge.config import FrameworksBlockError, frameworks_block_problem

    raw = (config or {}).get("frameworks")
    # The anchor is `anchored_config`'s, on a session's copy. In a file it's an unknown key.
    problem = frameworks_block_problem(
        {key: value for key, value in raw.items() if key != _ANCHOR_KEY}
        if isinstance(raw, dict)
        else raw
    )
    if problem:
        raise FrameworksBlockError(problem)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        extra: list[str] = []
        for entry in raw:
            if isinstance(entry, dict) and entry.get("path"):
                parent = str(Path(str(entry["path"])).parent)
                if parent and parent not in extra:
                    extra.append(parent)
        return {"search_paths": [*DEFAULT_SEARCH_PATHS, *extra]} if extra else {}
    return {}


#: Where a session started outside its project keeps that project (799): what the
#: relative search paths read against. `anchored_config` sets it on the session's copy.
_ANCHOR_KEY = "anchored_at"


def anchored_config(config: dict | None, root: Path) -> dict:
    """`config`, with its relative search paths read against the project at `root`.

    A document's class doesn't depend on where the process was started, and the search
    paths are what says a location is licensed, so they can't go on meaning the working
    directory for a session that is reading another directory's documents (799)."""
    block = {**frameworks_config(config), _ANCHOR_KEY: str(root)}
    return {**(config or {}), "frameworks": block}


def _from_here(path: Path) -> Path:
    """`path` as this process reaches it, relative where it can be, so what names a catalog
    reads the same on every surface; another drive has no relative way there."""
    try:
        return Path(os.path.relpath(path))
    except ValueError:
        return path


def search_paths(config: dict | None = None) -> list[Path]:
    block = frameworks_config(config)
    configured = block.get("search_paths")
    if isinstance(configured, list) and configured:
        paths = [Path(str(entry)) for entry in configured]
    else:
        paths = [Path(entry) for entry in DEFAULT_SEARCH_PATHS]
    return [anchored_path(path, config) for path in paths]


def anchored_path(path: Path, config: dict | None = None) -> Path:
    """A relative path the project's config names, as this session reaches it."""
    anchor = frameworks_config(config).get(_ANCHOR_KEY)
    if not anchor or path.is_absolute():
        return path
    return _from_here(Path(str(anchor)) / path)


def projects_above(path: Path) -> list[Path]:
    """Every directory at or above `path` holding `config/`, nearest first: the projects a
    file lives in, which is a fact about the file and not about this process (799)."""
    return [place for place in (path, *path.parents) if (place / "config").is_dir()]


@lru_cache(maxsize=16)
def _read_project_config(path: Path, _modified: int, _size: int) -> tuple[dict, str]:
    """A project's config file as data, and what is wrong with it if it can't be read. Keyed by
    the file's time and size, since a sync asks once per document.

    A mapping holding none of this tool's top-level keys is another tool's file, not a typo'd
    config of ours: it says nothing about licensing, and a person isn't sent to fix a file that
    isn't ours. A process that loads it as its own config still gets the usage error from
    `load_config` (product's 860/12149)."""
    import yaml

    from policyforge.config import (
        CONFIG_KEYS,
        frameworks_block_problem,
        read_config_yaml,
        read_renamed_keys,
        renamed_key_problem,
        unknown_key_problem,
    )

    try:
        # As `load_config` reads it: an unquoted impossible date is a YAMLError (1022).
        loaded = read_config_yaml(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as exc:
        return {}, f"{path} can't be read as a project config ({type(exc).__name__})"
    if loaded is None:
        return {}, ""
    if not isinstance(loaded, dict):
        return {}, f"{path} can't be read as a project config (its top level isn't a mapping)"
    # As `load_config` reads it, and before the test for our own keys, so a file
    # holding only the name before 1.9 is still ours (1031).
    problem = renamed_key_problem(loaded)
    if problem:
        return {}, f"{path}: {problem}"
    read_renamed_keys(loaded, path)
    problem = frameworks_block_problem(loaded.get("frameworks"))
    if not problem and any(key in CONFIG_KEYS for key in loaded):
        problem = unknown_key_problem(loaded)
    if problem:
        return {}, f"{path}: {problem}"
    return loaded, ""


def project_config(place: Path) -> tuple[dict, str]:
    """What the project at `place` says in its own `config/config.yaml`, its relative paths read
    against it, and why it can't be read if so: a document's class is read from the project it
    lives in, whatever config this process loaded (product's 799/11259). A project with no file
    takes the default search paths there."""
    path = place / "config" / "config.yaml"
    try:
        stat = path.stat()
    except FileNotFoundError:
        return anchored_config({}, place), ""
    except OSError as exc:
        return {}, f"{path} can't be read as a project config ({type(exc).__name__})"
    own, problem = _read_project_config(path, stat.st_mtime_ns, stat.st_size)
    return anchored_config(own, place), problem


def reading_of_the_process(config: dict | None, path: Path) -> dict | None:
    """`config` as far as it can speak for `path`: all of it over a file under where its relative
    paths read, and elsewhere only the search paths that cover the file, since a client's
    `search_paths: [vendor]` means the client's `vendor` and nothing under another project
    (product's 799/11259), and a project's `../shared` means that directory (eng2's 754/11309).
    None where it can say nothing."""
    block = frameworks_config(config)
    anchor = block.get(_ANCHOR_KEY)
    base = Path(str(anchor)).resolve() if anchor else Path.cwd().resolve()
    if path.is_relative_to(base):
        return config or {}
    configured = block.get("search_paths")
    if not isinstance(configured, list):
        return None
    named = [entry for entry in configured if path.is_relative_to((base / str(entry)).resolve())]
    if not named:
        return None
    return {**(config or {}), "frameworks": {**block, "search_paths": named}}


def no_anchor_for(path: Path, config: dict | None = None) -> bool:
    """Whether `path` is under no project and not under where this process reads from, so that
    nothing can say it is the organization's own (product's 799/11321)."""
    resolved = path.resolve()
    if projects_above(resolved):
        return False
    anchor = frameworks_config(config).get(_ANCHOR_KEY)
    return not resolved.is_relative_to(
        Path(str(anchor)).resolve() if anchor else Path.cwd().resolve()
    )


def holds_a_project(place: Path, path: Path) -> bool:
    """Whether `place`, a directory above `path`, is at or above the nearest project of `path`.
    A manifest describes the catalog directory it sits in, and a catalog is something a project
    holds, never something that holds a project: a public claim from there never reaches a
    project's own documents (product's 799/11310)."""
    above = projects_above(path)
    return bool(above) and above[0].is_relative_to(place.resolve())


#: What `check` and `doctor` say of a public manifest that classifies nothing (799/11310).
NO_CATALOG_HERE = (
    "declares itself public domain at or above the project's root, where no catalog can be, so "
    "it classifies nothing: move it into the catalog's own directory"
)


def public_manifests_where_no_catalog_can_be(start: Path) -> list[Path]:
    """Each manifest declaring itself public at the nearest project of `start` or above it."""
    above = projects_above(start.resolve())
    if not above:
        return []
    found = []
    for place in (above[0], *above[0].parents):
        if not (place / MANIFEST_NAME).is_file():
            continue
        try:
            if load_framework(place).redistributable:
                found.append(place / MANIFEST_NAME)
        except (OSError, ValueError, TypeError, AttributeError):
            # One that can't be read grants nothing, so it's no mistake of this kind.
            continue
    return found


_one_reading: ContextVar[dict | None] = ContextVar("policyforge_one_reading", default=None)


@contextmanager
def one_reading(*, joining: bool = False) -> Iterator[None]:
    """While this runs, what the class of a file reads off the disk is read once. For a caller
    asking of a whole tree: a person with 3,000 files shouldn't pay for every search path 3,000
    times over (product's 799/11321). The memo dies with the block, so nothing goes stale.

    `joining=True` reads into the memo already open, when one is: a plan inside a plan
    (`plan` around `build`'s own, 1005) reads each input once in all, not once in each."""
    if joining and _one_reading.get() is not None:
        yield
        return
    token = _one_reading.set({})
    try:
        yield
    finally:
        _one_reading.reset(token)


def once(key: object, read: Callable[[], T]) -> T:
    """`read()`, kept under `key` while `one_reading` runs and asked every time otherwise."""
    seen = _one_reading.get()
    if seen is None:
        return read()
    if key not in seen:
        seen[key] = read()
    return seen[key]


def copied_once(key: object, read: Callable[[], T]) -> T:
    """`once`, for a reading its callers may change: each caller gets its own deep copy of what
    the memo keeps, and outside `one_reading` the reading itself, uncopied."""
    if _one_reading.get() is None:
        return read()
    return copy.deepcopy(once(key, read))


def resolved_once(path: Path) -> Path:
    """`path.resolve()`, under `once`: asking the disk where a catalog is, per file and per
    catalog, was most of what a re-sync cost (profiled on 1,000 files, 799/11321)."""
    return once(("resolved", path), path.resolve)


def discover(
    config: dict | None = None,
    *,
    roots: list[Path] | None = None,
    assume_written: Path | None = None,
) -> list[Framework]:
    """Every framework directory found under the search paths.

    A directory counts if it holds a `controls.json` or a manifest — the two
    things that make it a framework rather than somewhere a framework will
    eventually go.

    `assume_written` is a file about to be written, treated as present: the
    world as it will be once a catalog lands there (#459). The boundary asks
    this before a licensed ETL writes, because whether a directory is a
    framework, and which of two same-named ones wins, depends on files that
    do not exist yet.
    """
    if roots is None and assume_written is None:
        places = search_paths(config)
        return list(once(("discover", *places), lambda: _found_under(places, None)))
    pending = assume_written.resolve() if assume_written is not None else None
    return _found_under(roots if roots is not None else search_paths(config), pending)


def _found_under(roots: list[Path], pending: Path | None) -> list[Framework]:
    found: dict[str, Framework] = {}
    for root in roots:
        directories = sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else []
        if (
            pending is not None
            and pending.parent.parent == root.resolve()
            and all(d.resolve() != pending.parent for d in directories)
        ):
            directories = sorted([*directories, pending.parent])
        for directory in directories:
            becomes_catalog = (
                pending is not None
                and pending.name == "controls.json"
                and directory.resolve() == pending.parent
            )
            if (
                not becomes_catalog
                and not (directory / "controls.json").exists()
                and not (directory / MANIFEST_NAME).exists()
            ):
                continue
            framework = load_framework(directory)
            # First search path wins, so a repository can shadow a bundled
            # catalog with its own newer export without deleting anything.
            found.setdefault(framework.id, framework)
    return list(found.values())


class FrameworkKeyWarning(UserWarning):
    """A declared framework key that prose keying would not have produced,
    or two catalogs declaring one name with different keys (#295)."""


def config_or_defaults(what: str, category: type[Warning] = UserWarning) -> dict:
    """This project's config, or `{}` -- the default search paths -- if it
    cannot be read. The ONE copy of that fallback (1d on #346).

    **A lookup doesn't fail on a config file it can't read** (1d on #344).
    Keying a framework name runs under commands that never read config themselves,
    like `map`, so a config that does not parse must not become their
    traceback. (`check` does read config, since #329, and still raises on a
    malformed one; this fallback does not change that.) It is named in one
    warning of `category`, saying `what` was read from the default search
    paths and the bundled catalogs instead. A missing config is ordinary and
    silent. A mapping that parsed and has the wrong shape does raise: a
    `frameworks:` block of the wrong shape (805), or a top-level key no code
    reads (860). Either may be saying where catalogs live, so the defaults
    would be a wrong answer about them rather than a missing one. A top-level
    list, a scalar or an empty file says nothing about where they live, and
    warns like the file that doesn't parse.
    """
    import warnings

    import yaml

    from policyforge.config import ConfigShapeError, load_config, resolve_config_path

    try:
        return load_config()
    except FileNotFoundError:
        return {}
    except ConfigShapeError:
        raise
    except (yaml.YAMLError, OSError, UnicodeDecodeError, ValueError) as exc:
        warnings.warn(
            category(
                f"{resolve_config_path()} could not be read ({type(exc).__name__}), so {what} "
                "from the default search paths and the bundled catalogs only."
            ),
            stacklevel=4,
        )
        return {}


def _catalog_roots(config: dict | None) -> list[Path]:
    """The search paths, then the bundled catalogs: every place a catalog
    this project can cite may live, wherever the command runs. A
    repository's own copy shadows the bundled one exactly as `discover`
    lets it."""
    roots = list(search_paths(config))
    try:
        from policyforge.scaffold import bundled_root

        bundled = Path(str(bundled_root().joinpath("frameworks")))
        if bundled.is_dir():
            roots.append(bundled)
    except (RuntimeError, ModuleNotFoundError, OSError):
        pass
    return roots


def _catalog_names(
    config: dict | None, roots: list[Path] | None
) -> Iterator[tuple[Path, Framework, list[str]]]:
    """Each catalog on disk, with every name it goes by: the ONE walk (#340, #295).

    The manifest's `name` (when a manifest declares one) and each
    `framework` string its `controls.json` rows carry (`NIST 800-53` there,
    `NIST SP 800-53 Rev 5` in the manifest), for every catalog under
    `roots` -- by default the search paths, then the bundled root. A
    directory reached twice is read once, the first time. Rows that cannot
    be read cost the row names, not the manifest's.

    `known_framework_names` and `declared_keys` both read catalogs through
    this, so the names a tag part is matched against and the names a key is
    declared for cannot drift apart (9b on #346).
    """

    seen: set[Path] = set()
    for root in roots if roots is not None else _catalog_roots(config):
        if not root.is_dir():
            continue
        for directory in sorted(p for p in root.iterdir() if p.is_dir()):
            resolved = directory.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            framework = load_framework(directory)
            names = {framework.name} if framework.declared else set()
            if framework.has_controls:
                names.update(_row_names(framework.controls_path, resolved))
            yield directory, framework, sorted(n for n in names if n.strip())


#: The `framework` strings each catalog's rows carry, by the catalog's
#: directory resolved, read in one call of a command that walks the catalogs,
#: or None outside one (80's ruling 8186 on #580). `build` on a segmented
#: project walked them hundreds of times a call, parsing every
#: `controls.json` each time. The memo lives exactly as long as the call,
#: never module-level or on disk, so a catalog edited between two calls is
#: read as it then stands.
_rows_read: ContextVar[dict[Path, frozenset[str]] | None] = ContextVar(
    "policyforge_catalog_rows", default=None
)


@contextmanager
def one_read_per_catalog() -> Iterator[None]:
    """Within this, `_catalog_names` parses each `controls.json` once (#580).
    A call inside another joins it, so the `synthesize` and `generate` that
    `build` runs parse nothing `build` has. Only for a command that writes no
    catalog: rows read before a write would stand for the file after it."""
    if _rows_read.get() is not None:
        yield
        return
    token = _rows_read.set({})
    try:
        yield
    finally:
        _rows_read.reset(token)


def _row_names(controls_path: Path, catalog: Path) -> frozenset[str]:
    """`_read_row_names(controls_path)`: once per `catalog` (its directory,
    resolved) inside `one_read_per_catalog` or `one_reading` (a plan, 1005), and
    afresh outside both. Each memo open is filled: a plan's probes each open their
    own `one_read_per_catalog` and find the rows in the plan's, and a `build` that
    planned under its own finds there what its plan read."""
    memo = _rows_read.get()
    if memo is not None and catalog in memo:
        return memo[catalog]
    names = once(("row-names", catalog), lambda: _read_row_names(controls_path))
    if memo is not None:
        memo[catalog] = names
    return names


def _read_row_names(controls_path: Path) -> frozenset[str]:
    """Each `framework` string `controls_path`'s rows carry; none when they
    can't be read."""
    try:
        from policyforge.ingest.schema import read_catalog

        rows, _ = read_catalog(controls_path)
    except (OSError, ValueError):
        return frozenset()
    return frozenset(str(r.get("framework") or "") for r in rows if isinstance(r, dict))


def known_framework_names(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> frozenset[str]:
    """Every framework name a catalog on disk goes by (#340).

    See `_catalog_names` for which names and which catalogs: a catalog a
    user brings, under `frameworks/` or `local_content/`, is known as surely
    as a shipped one. Derived from the catalogs, never typed.

    The ONE list of names both readers of a tag's parts use (80's ruling on
    #340): the Playbook gate, to tell a part naming another framework from a
    shorthand part that inherits, and `satisfies`, which adds the catalogs it
    has loaded.
    """
    return frozenset(n for _, _, names in _catalog_names(config, roots) for n in names)


def known_requirement_index(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, set[str]]:
    """{normalized framework: every requirement id its catalogs hold}, for
    every catalog on disk (#189).

    The same walk as `known_framework_names` (`_catalog_names`), so the ids a
    tag is resolved against come from the catalogs its names came from, and
    the same index shape as `topics.satisfies._catalog_index`, the citation
    checker's: control ids, enhancement ids and requirement ids, filed under
    each row's normalized `framework`. A catalog whose rows can't be read
    contributes no ids, so a tag naming it resolves to nothing and is
    reported, the loud direction.
    """
    from policyforge.mapping.crosswalk import normalize_framework

    index: dict[str, set[str]] = {}
    for control in controls_on_disk(config, roots=roots):
        ids = index.setdefault(normalize_framework(control.framework), set())
        ids.add(control.control_id)
        ids.update(e.enhancement_id for e in control.enhancements)
        ids.update(r.requirement_id for r in control.requirements)
    return index


def catalogs_by_id(config: dict | None = None) -> dict[str, Framework]:
    """{framework id: the catalog} for every catalog a citation can name: the
    search paths, then the bundled catalogs (`_catalog_roots`), the first
    directory with an id winning as in `discover`, except that a catalog
    with controls.json wins over an earlier directory with NO controls.json
    (#417): `init`'s README-only stub, or a manifest-only directory. That
    last case differs from `discover`, which keeps a manifest-only directory
    first. Between two directories without controls, the first still wins.
    Where `generate` finds the catalogs its synthesis records in
    `derived_from` (#215)."""
    found: dict[str, Framework] = {}
    for _, framework, _ in _catalog_names(config, None):
        existing = found.get(framework.id)
        if existing is None or (not existing.has_controls and framework.has_controls):
            found[framework.id] = framework
    return found


def catalog_ids_by_name(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, str]:
    """{every name a catalog on disk goes by: its id}, by the same walk as
    `known_framework_names` (`_catalog_names`), the first catalog with a name
    keeping it. How a row's `framework` string (`HIPAA Security Rule`) reaches
    the id a person names the catalog by (`hipaa-security-rule`)."""
    found: dict[str, str] = {}
    for _, framework, names in _catalog_names(config, roots):
        for name in names:
            found.setdefault(name, framework.id)
    return found


def catalog_license(source: CatalogFile) -> tuple[str, Framework]:
    """(the license of the catalog a file holds, the directory it sits in), from the
    manifest beside the file and the file's own envelope, the stricter winning
    (product's ruling, 718/10010). Never from the framework a row names: a licensed
    tailoring's rows name 800-53. With neither, `UNMARKED`: the caller reads it as
    strictly as licensed and doesn't call it that, since nothing says so. An envelope with
    no mark, or a null, empty or blank one, states nothing. A manifest that is there and
    can't be read, was refused or declares nothing is licensed, whatever the file says, as
    `Framework.license` reads what a manifest doesn't declare."""
    from policyforge.ingest.schema import is_licensed

    directory = source.path.parent
    try:
        framework = load_framework(directory)
    except (OSError, ValueError, AttributeError, TypeError):
        return LICENSED, Framework(id=directory.name, path=directory)
    stated = (source.license or "").strip()
    if (is_licensed(source.license) and (stated or framework.declared)) or (
        not framework.declared and (directory / MANIFEST_NAME).exists()
    ):
        return LICENSED, framework
    if framework.declared:
        return (PUBLIC_DOMAIN if framework.redistributable else LICENSED), framework
    return (PUBLIC_DOMAIN if stated else UNMARKED), framework


def controls_on_disk(config: dict | None = None, *, roots: list[Path] | None = None) -> list:
    """Every control of every catalog on disk, by the same walk as
    `known_framework_names` (`_catalog_names`). What a bracket is resolved
    against when no run's catalog set is known (#215). A catalog whose rows
    can't be read contributes none, so a tag naming it is reported, the loud
    direction."""
    from policyforge.ingest.schema import load_controls

    controls: list = []
    for _, framework, _ in _catalog_names(config, roots):
        if not framework.has_controls:
            continue
        try:
            controls.extend(load_controls(framework.controls_path))
        except (OSError, ValueError):
            continue
    return controls


def _shipped_buckets() -> dict[str, str]:
    """{first word: the shipped catalog name it comes from}: `nist`, `hipaa`...

    These are the buckets prose keying's first-word fallback fills: every
    "NIST ..." name nobody pinned keys to `nist`, which is the collision
    #295 exists to end. Derived from the bundled catalogs, never typed, and
    read whatever roots the caller passed, because which catalogs ship does
    not depend on where a command looks for others (80's ruling on #295).
    Every name a shipped catalog goes by counts, the rows' as well as the
    manifest's; the first name in sorted order is the one reported.
    """
    try:
        from policyforge.scaffold import bundled_root

        bundled = Path(str(bundled_root().joinpath("frameworks")))
    except (RuntimeError, ModuleNotFoundError, OSError):
        return {}
    buckets: dict[str, str] = {}
    for name in sorted(n for _, _, names in _catalog_names(None, [bundled]) for n in names):
        buckets.setdefault(name.lower().split()[0], name)
    return buckets


def _declarations(
    config: dict | None, roots: list[Path] | None
) -> tuple[dict[str, tuple[str, Path]], list[tuple[str, str, Path, str]]]:
    """({normal name: (declared key, directory)}, [names whose prose key differs]).

    Two catalogs declaring one name with different keys raise a
    `FrameworkKeyWarning` naming both, wherever keys are read: that is an
    ambiguity in what is on disk, and the first root's declaration is kept.
    """
    import warnings

    from policyforge.mapping.crosswalk import prose_framework_key

    found: dict[str, tuple[str, Path]] = {}
    differing: list[tuple[str, str, Path, str]] = []
    for directory, framework, names in _catalog_names(config, roots):
        if not framework.key:
            continue
        for name in names:
            normal = " ".join(name.lower().split())
            if normal in found:
                if found[normal][0] != framework.key:
                    warnings.warn(
                        FrameworkKeyWarning(
                            f"{name!r} is declared as {found[normal][0]!r} by "
                            f"{found[normal][1]} and as {framework.key!r} by {directory}; "
                            f"keeping {found[normal][0]!r}"
                        ),
                        stacklevel=3,
                    )
                continue
            found[normal] = (framework.key, directory)
            prose = prose_framework_key(name)
            if prose != framework.key:
                differing.append((name, framework.key, directory, prose))
    return found, differing


def declared_family_rules(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, Framework]:
    """{framework key: its manifest} for every catalog declaring a `family:`
    (80's ruling on #423). The same walk as `declared_keys`, so a catalog a
    user brings declares its unit exactly as a shipped one does."""
    from policyforge.mapping.crosswalk import normalize_framework

    rules: dict[str, Framework] = {}
    for _, framework, names in _catalog_names(config, roots):
        if not framework.family:
            continue
        for key in {framework.key, *(normalize_framework(n) for n in names)} - {""}:
            rules.setdefault(key, framework)
    return rules


#: The values `leaf_parts:` takes (#441).
LEAF_PARTS = ("listed",)


def declared_leaf_checks(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, Framework]:
    """{framework key: its manifest} for every catalog whose manifest says
    `leaf_parts: listed` (#441): a part cited below one of its leaves stands
    only when the leaf's text lists it (`topics.anchoring.lists_part`).

    Refused, naming the manifest: a value that isn't one of `LEAF_PARTS`
    (a misspelling would leave the residual on, the unsafe direction, while
    reading as switched on), and a switch with no `leaf_parts_measured:`
    (no switch without a number behind it, 441's done-when). The same walk
    as `declared_family_rules`."""
    from policyforge.mapping.crosswalk import normalize_framework

    found: dict[str, Framework] = {}
    for _, framework, names in _catalog_names(config, roots):
        if not framework.leaf_parts:
            continue
        where = framework.path / MANIFEST_NAME
        if framework.leaf_parts not in LEAF_PARTS:
            raise ValueError(
                f"{where}: leaf_parts: {framework.leaf_parts!r} is not one of "
                f"{', '.join(LEAF_PARTS)}; leave it out to keep the residual."
            )
        if not framework.leaf_parts_measured:
            raise ValueError(
                f"{where}: leaf_parts: {framework.leaf_parts} has no leaf_parts_measured:, "
                "the measurement it rests on."
            )
        for key in {framework.key, *(normalize_framework(n) for n in names)} - {""}:
            found.setdefault(key, framework)
    return found


def declared_crosswalk_relationships(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, str]:
    """{framework key: the relationship its published crosswalk declares} (#408).

    A value that is not a relationship is refused, naming the manifest: coverage
    reads anything outside `PARTIAL_RELATIONSHIPS` as full, so a misspelled
    `source-untyped` would count every pair as covered, the unsafe direction.
    """
    from policyforge.crosswalk.overlay import RELATIONSHIPS
    from policyforge.mapping.crosswalk import normalize_framework

    found: dict[str, str] = {}
    for _, framework, names in _catalog_names(config, roots):
        if not framework.crosswalk_relationship:
            continue
        if framework.crosswalk_relationship not in RELATIONSHIPS:
            raise ValueError(
                f"{framework.path / MANIFEST_NAME}: crosswalk_relationship "
                f"{framework.crosswalk_relationship!r} is not one of {', '.join(RELATIONSHIPS)}."
            )
        for key in {framework.key, *(normalize_framework(n) for n in names)} - {""}:
            found.setdefault(key, framework.crosswalk_relationship)
    return found


def declared_crosswalk_sources(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, str]:
    """{framework key: who published its crosswalk}, as its manifest says (#449)."""
    from policyforge.mapping.crosswalk import normalize_framework

    found: dict[str, str] = {}
    for _, framework, names in _catalog_names(config, roots):
        if not framework.crosswalk_source:
            continue
        for key in {framework.key, *(normalize_framework(n) for n in names)} - {""}:
            found.setdefault(key, framework.crosswalk_source)
    return found


def declared_family_links(
    config: dict | None = None, *, roots: list[Path] | None = None
) -> dict[str, dict[str, frozenset[str]]]:
    """{framework key: {its id: the 800-53 families its source links it to}}
    (#448, 80's ruling 2 on #408): CSF 2.0's `GV.OC-03 -> PT`,
    `PR.IR-03 -> CP, IR`. A family link names a WHOLE family, never a
    control, so no reader may count it as a control covered.

    Refused, naming the manifest, when it is not `relationship: family`
    into 800-53: the hub it is matched through is 800-53's, and a link read
    into another catalog would reach the wrong documents in silence.
    """
    from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework

    found: dict[str, dict[str, frozenset[str]]] = {}
    for _, framework, names in _catalog_names(config, roots):
        block = framework.family_links
        if not block:
            continue
        relationship = str(block.get("relationship") or "")
        target = normalize_framework(str(block.get("framework") or ""))
        if relationship != "family" or target != NIST_ANCHOR:
            raise ValueError(
                f"{framework.path / MANIFEST_NAME}: family_links must be "
                f"`relationship: family` into {NIST_ANCHOR}, not {relationship!r} into "
                f"{target!r}."
            )
        links = {
            str(source_id): frozenset(str(f).strip().upper() for f in (families or ()))
            for source_id, families in (block.get("links") or {}).items()
        }
        for key in {framework.key, *(normalize_framework(n) for n in names)} - {""}:
            found.setdefault(key, links)
    return found


def declared_keys(config: dict | None = None, *, roots: list[Path] | None = None) -> dict[str, str]:
    """{name, whitespace-collapsed and lower-cased: declared key} (#295).

    **Every name a catalog goes by** (`_catalog_names`) is mapped to the
    `framework_id:` its `framework.yaml` declares; a catalog declaring none
    is skipped. The first root that declares a name wins, as in `discover`,
    and two catalogs declaring one name differently are warned about.

    A declared key that differs from the name's prose key is NOT warned
    about here, because this runs under every command that keys a name; see
    `key_collisions`, which the commands that make and inspect declarations
    print (80's ruling on #347).

    Read from the directories rather than registered when a catalog is
    loaded, so that keying a name does not depend on what was loaded first
    (80's condition on #295): a citation parsed before any catalog is read
    still gets the declared key.
    """
    found, _ = _declarations(config, roots)
    return {name: key for name, (key, _) in found.items()}


def key_collisions(
    config: dict | None = None,
    *,
    roots: list[Path] | None = None,
    directory: Path | None = None,
) -> list[str]:
    """Each declaration whose name, keyed by prose alone, lands on a KNOWN key.

    Then citations written before the declaration were filed under that
    other key, which is worth a person's attention. Every deliberate
    declaration differs from its name's first word -- "Acme Security
    Baseline" declared `acme-baseline` prose-keys to `acme` -- so a
    difference alone says nothing, and is not reported.

    A prose key is known if it is (1) a key another catalog declares, (2) an
    alias target, or (3) the first word of a shipped catalog's name -- the
    shared fallback bucket, `nist` above all, that #295 exists to empty (80's
    rulings on #347). Each is reported as a fact, naming which of the three
    made the key known, for the user to judge.

    **Shown only where a declaration is made or inspected**: the BYOC
    importers and `policyforge frameworks`. Not on every command that loads
    catalogs (80). `directory`, when given, limits the report to that
    catalog -- the one an importer just declared -- and reads its parent
    directory ahead of the search paths, since it may lie outside them.
    """
    import warnings

    from policyforge.mapping.crosswalk import FRAMEWORK_ALIASES

    if directory is not None and roots is None:
        # The catalog just written may sit outside the search paths.
        roots = [directory.parent, *_catalog_roots(config)]
    with warnings.catch_warnings():
        # Conflicts are warned about where keys are read; not twice here.
        warnings.simplefilter("ignore", FrameworkKeyWarning)
        found, differing = _declarations(config, roots)

    known: dict[str, str] = {}
    for key, source in sorted(found.values(), key=lambda item: (item[0], str(item[1]))):
        known.setdefault(key, f"the key {source} declares")
    for _, target in FRAMEWORK_ALIASES:
        known.setdefault(target, "a key the built-in alias table assigns")
    for word, name in _shipped_buckets().items():
        known.setdefault(word, f"the first word of shipped catalog {name!r}")

    wanted = directory.resolve() if directory is not None else None
    facts = []
    for name, key, where, prose in differing:
        if prose not in known or (wanted is not None and where.resolve() != wanted):
            continue
        facts.append(
            f"{where} declares {key!r} for {name!r}; its prose would key to {prose!r}, "
            f"{known[prose]}. Citations written before this declaration were filed "
            f"under {prose!r}."
        )
    return facts


def name_splits(config: dict | None = None, *, roots: list[Path] | None = None) -> list[str]:
    """Each catalog whose names key to more than one framework (product's
    ruling 12777 on #911).

    A catalog has ONE key, which its manifest's `name`, its `framework_id:`
    and the `framework` its rows carry all normalize to. Citations are filed
    under the rows' key (`topics.satisfies._catalog_index`), so where the
    names part, a tag written with the manifest's name can resolve to nothing
    with the catalog loaded. Stated as a fact where declarations are
    inspected, beside `key_collisions`: a catalog the user brought is theirs
    to declare, and refusing it would stop every command that loads it.
    """
    import warnings

    from policyforge.mapping.crosswalk import normalize_framework

    facts = []
    with warnings.catch_warnings():
        # Conflicts are warned about where keys are read; not twice here.
        warnings.simplefilter("ignore", FrameworkKeyWarning)
        for directory, framework, names in _catalog_names(config, roots):
            keyed = {repr(name): normalize_framework(name) for name in names}
            if framework.key:
                keyed["its framework_id"] = framework.key
            if len(set(keyed.values())) > 1:
                parts = ", ".join(f"{name} to {key!r}" for name, key in keyed.items())
                facts.append(
                    f"{directory}'s names key to more than one framework: {parts}. "
                    "A tag written with a name its rows don't carry may resolve to "
                    "nothing; declare one `framework_id:` in its framework.yaml."
                )
    return facts


def is_tracked(path: Path) -> bool | None:
    """Whether git tracks anything under `path`.

    Tracked is the precise question, not "is it gitignored": a file can be
    absent from .gitignore and still untracked, and only a tracked file gets
    pushed. Returns None when git cannot answer — no repository, no git
    binary — so a caller can say "unknown" instead of implying safety.
    """
    try:
        # Fixed argv and no shell; the only variable part is a path the
        # caller already has. `git` resolves from PATH on purpose, since
        # pinning an absolute path would break every platform but one.
        # Bytes: only emptiness is read, so nothing is decoded and nothing
        # can fail to decode (#287).
        result = subprocess.run(  # nosec B603 B607
            ["git", "ls-files", "--", str(path)],
            capture_output=True,
            # Under `policyforge mcp` this process's stdin is the protocol's pipe,
            # and a git inheriting it ran to the timeout on Windows.
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return bool(result.stdout.strip())


def is_ignored(path: Path) -> bool | None:
    """Whether git would ignore `path`, so writing there cannot commit it.

    The counterpart to `is_tracked`, and the question to ask *before* a
    write rather than after. "May this repository hold licensed content"
    has a cheaper answer than the config flag when the destination is
    gitignored: a file git will never stage cannot be redistributed by
    accident, whatever the repository has or has not declared.

    Returns None when git cannot answer — no repository, no git binary — so
    a caller can refuse rather than assume. `git check-ignore` exits 0 when
    the path *is* ignored, 1 when it is not, and something else on error,
    which is why the return code is read in three ways rather than two.
    """
    try:
        # Fixed argv and no shell; the only variable part is a path the
        # caller already has.
        # Bytes: `-q` prints nothing and only the return code is read (#287).
        result = subprocess.run(  # nosec B603 B607
            ["git", "check-ignore", "-q", "--no-index", str(path)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


@dataclass
class LicenseFinding:
    framework: Framework
    message: str
    severity: str = "error"


@dataclass
class LicenseReport:
    frameworks: list[Framework] = field(default_factory=list)
    findings: list[LicenseFinding] = field(default_factory=list)
    allowed: bool = False

    @property
    def errors(self) -> list[LicenseFinding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def format_report(self) -> str:
        lines = [f"{len(self.frameworks)} framework(s):"]
        width = max((len(f.id) for f in self.frameworks), default=0)
        for framework in self.frameworks:
            terms = "public domain" if framework.redistributable else "LICENSED"
            declared = "" if framework.declared else "  (undeclared)"
            lines.append(f"  {framework.id.ljust(width)}  {terms}{declared}  {framework.path}")

        if self.findings:
            lines.append("")
            for finding in self.findings:
                mark = "ERROR" if finding.severity == "error" else "warn "
                lines.append(f"  {mark}  {finding.framework.id}: {finding.message}")
        return "\n".join(lines)


#: `frameworks` on a directory with no catalogs. Naming `init` first: from an
#: installed package (Homebrew, pipx) this is what a new user sees before laying
#: out a project.
NO_FRAMEWORKS = (
    "No frameworks found in this directory. Every command reads "
    "data/frameworks/ relative to where it runs. Start a project with "
    "`policyforge init`, fetch 800-53 with `policyforge etl-oscal`, or point "
    "`frameworks.search_paths` at your own catalogs."
)


def framework_records(config: dict | None = None) -> dict:
    """What `frameworks` prints, as data: `frameworks --json` and the `frameworks` tool.

    Each catalog's own license position, never its content. `ok` is what the
    command's exit status says about the license findings.
    """
    report = check_licenses(config)
    return {
        "frameworks": [
            {
                "id": framework.id,
                "name": framework.name,
                "version": framework.version,
                "license": framework.license,
                "key": framework.key,
                "declared": framework.declared,
                "path": framework.path.as_posix(),
            }
            for framework in report.frameworks
        ],
        "findings": [
            {"framework": f.framework.id, "kind": f.severity, "message": f.message}
            for f in report.findings
        ],
        "key_facts": key_collisions(config) + name_splits(config),
        "allow_licensed_in_repo": report.allowed,
        "ok": report.ok,
        "folders": catalog_folders(config, report.frameworks),
    }


#: A folder's state in `catalog_folders` (1023).
PARSED, README_ONLY, MISSING = "parsed", "readme-only", "missing"


def catalog_folders(
    config: dict | None = None, frameworks: list[Framework] | None = None
) -> list[dict]:
    """Every catalog folder `init` lays out, public and bring-your-own, with
    its state (1023): what the console's Frameworks page draws, so it can
    name a licensed catalog the project hasn't parsed without fetching it.

    The folders are `scaffold.BUNDLED_CATALOGS` and `scaffold.BYOC_CATALOGS`,
    in that order. A folder is

    * `parsed` when a catalog with a `controls.json` under the search paths
      (`discover`, the `frameworks` listing's own walk) is the folder's: its
      id or declared key is the folder's name, or its key is the key of the
      framework whose README the folder holds (`plugins.FRAMEWORK_README`;
      SOC 2's catalog keys as `aicpa-tsc`). A licensed catalog is written
      where its owner says, under `local_content/` by default, so the folder
      is matched by identity, not by path. Its id, name, version, license,
      key and pin come with it: `source_ref` and `content_sha256` as
      `ingest.provenance.read_provenance` reads them from its manifest, as
      text, None where it records none or can't be read;
    * `readme-only` when no catalog is the folder's and its README is there
      under a search path: the folder, its kind, its path and the README's,
      and nothing else, so nothing of a licensed catalog's content (ids,
      titles, text, counts) is in it;
    * `missing` when neither is: the folder, its kind, and the path `init`
      would lay it out at under the first search path.

    Read from disk only: no model, no fetch."""
    import yaml

    from policyforge.ingest.provenance import read_provenance
    from policyforge.mapping.crosswalk import prose_framework_key
    from policyforge.plugins import FRAMEWORK_README, LICENSED_FRAMEWORK_NAMES
    from policyforge.scaffold import BUNDLED_CATALOGS, BYOC_CATALOGS

    places = search_paths(config)
    catalogs = frameworks if frameworks is not None else discover(config)
    rows: list[dict] = []
    laid_out = [(n, "bundled") for n in BUNDLED_CATALOGS] + [
        (n, "bring-your-own") for n in BYOC_CATALOGS
    ]
    for folder, kind in laid_out:
        names = {folder} | {
            prose_framework_key(LICENSED_FRAMEWORK_NAMES[command])
            for command, directory in FRAMEWORK_README.items()
            if directory == folder and command in LICENSED_FRAMEWORK_NAMES
        }
        catalog = next(
            (c for c in catalogs if c.has_controls and (c.id in names or c.key in names)), None
        )
        readme = next(
            (p / folder / "README.md" for p in places if (p / folder / "README.md").is_file()),
            None,
        )
        row: dict = {"folder": folder, "kind": kind}
        if catalog is not None:
            try:
                recorded = read_provenance(catalog.path / "framework.yaml")
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                recorded = {}  # listed without a manifest it can read: no pin
            row.update(
                state=PARSED,
                path=catalog.path.as_posix(),
                readme=readme.as_posix() if readme is not None else None,
                id=catalog.id,
                name=catalog.name,
                version=catalog.version,
                license=catalog.license,
                key=catalog.key,
                pin={
                    "source_ref": _scalar(recorded.get("source_ref")),
                    "content_sha256": _scalar(recorded.get("content_sha256")),
                },
            )
        elif readme is not None:
            row.update(state=README_ONLY, path=readme.parent.as_posix(), readme=readme.as_posix())
        else:
            where = places[0] / folder if places else Path(folder)
            row.update(state=MISSING, path=where.as_posix())
        rows.append(row)
    return rows


def _scalar(value) -> str | None:
    """A manifest's pin field as text: None where it is absent or not a scalar."""
    if value is None or isinstance(value, (dict, list)):
        return None
    return str(value).strip() or None


def check_licenses(config: dict | None = None, *, roots: list[Path] | None = None) -> LicenseReport:
    """Verify no licensed catalog is committed without the right to hold it."""
    allowed = bool(frameworks_config(config).get("allow_licensed_in_repo"))
    frameworks = discover(config, roots=roots)
    report = LicenseReport(frameworks=frameworks, allowed=allowed)

    for framework in frameworks:
        if framework.redistributable:
            continue

        tracked = is_tracked(framework.path)
        if tracked and not allowed:
            report.findings.append(
                LicenseFinding(
                    framework,
                    f"licensed content at {framework.path} is committed to this "
                    "repository, which has not declared the right to hold it. Either "
                    "remove it and keep it untracked, or set "
                    "`frameworks.allow_licensed_in_repo: true` if your license "
                    "permits your repository to carry it.",
                )
            )
        elif tracked is None:
            report.findings.append(
                LicenseFinding(
                    framework,
                    "could not ask git whether this is committed, so its license "
                    "position is unverified here.",
                    severity="warning",
                )
            )
        if framework.refused:
            report.findings.append(
                LicenseFinding(
                    framework,
                    f"{framework.refused} Until they agree, it is treated as licensed.",
                    severity="warning",
                )
            )
        elif not framework.declared:
            report.findings.append(
                LicenseFinding(
                    framework,
                    f"has no {MANIFEST_NAME}, so it is treated as licensed. Add one "
                    "declaring its terms.",
                    severity="warning",
                )
            )

    return report


def derived_from(controls_paths: list[Path], config: dict | None = None) -> list[Framework]:
    """Which discovered frameworks a set of `--controls` inputs came from.

    The question worth asking about a generated document is not whether the
    tool is careful but whether *this file* drew on licensed material. This
    answers it for the inputs of a run, so the redistribution question gets
    asked about the right documents.
    """
    resolved = {path.resolve() for path in controls_paths}
    return [
        framework for framework in discover(config) if framework.controls_path.resolve() in resolved
    ]
