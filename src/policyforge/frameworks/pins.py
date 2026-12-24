"""The pin a project declares for a catalog (1022).

**The pin a project wants is a declared fact; the pin a catalog has is its
provenance.** A `program.catalogs` entry is a framework name or a
controls.json path, as before, or a mapping of that `name` and the `pin` the
project wants:

    program:
      catalogs:
        - nist-800-53-r5
        - name: hipaa-security-rule
          pin: 2026-10-01

The catalog's `etl-*` command reads the declared pin as its `--date`
default, and `plan` names that command, on the person's word, when the pin
recorded in the catalog's manifest (`source_ref`) is not the declared one.

**A pin is declared only where the catalog's command takes a date.** The
command is the one the catalog's manifest says made it (its `source:`
names the etl command); a command with a `--date` option fetches by date
(the eCFR catalogs). Any other catalog with a declared pin is refused when the
profile is read, naming why:

* its command takes `--ref`: a revision pinned in the engine's code (800-53,
  800-171, CSF, FedRAMP), and a catalog pinned to a revision refuses a
  different one;
* its command takes neither: it is made from a file the person supplies
  (ARC-AMPE, the AI RMF, a licensed export), not fetched;
* no command made it: the organization's own catalog.

So is a pin on a catalog the project reads from the engine's bundled copy (it
holds none of its own): a fetch never writes into the engine's files.

A pin is a date, `YYYY-MM-DD`, and nothing else (not `latest`: a pin names
one revision). Reading these touches only the config and the manifests on
disk: no fetch.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from pathlib import Path

#: A manifest's `source:` names the command that made the catalog.
_MADE_BY = re.compile(r"via policyforge (etl-[a-z0-9-]+)")

#: The keys a mapping entry may carry.
ENTRY_KEYS = ("name", "pin")

SHAPE = (
    "`program.catalogs` must be a list whose entries are each a framework name or "
    "controls.json path, or a mapping of that `name` and the `pin` the project wants "
    "(a date, YYYY-MM-DD)."
)


class PinError(ValueError):
    """A `program.catalogs` entry of the wrong shape, or a pin its catalog
    can't take. The message names the entry and the rule."""


@dataclass(frozen=True)
class ScopeEntry:
    """One `program.catalogs` entry: the name or path, and its declared pin."""

    name: str
    pin: str | None = None


def _pin_text(value, name: str) -> str:
    """A declared pin as `YYYY-MM-DD`: YAML reads an unquoted date as a date.
    An unquoted timestamp (`2026-10-01T00:00:00Z`), which YAML reads as a
    datetime, is refused like any other value that isn't a date."""
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value.isoformat()
    text = value.strip() if isinstance(value, str) else ""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            datetime.date.fromisoformat(text)
            return text
    except ValueError:
        pass
    shown = value.isoformat() if isinstance(value, datetime.datetime) else value
    raise PinError(
        f"`program.catalogs` declares pin {shown!r} for {name!r}: a pin is a date, "
        "YYYY-MM-DD, naming one revision."
    )


def scope_entries(listed) -> list[ScopeEntry]:
    """Every entry of `program.catalogs`, read strictly: `PinError` names
    the first entry that is neither a non-blank name nor a mapping of a
    non-blank `name` and, optionally, a `pin`. Blank names are refused, as
    `resolve_catalogs` always has."""
    if not isinstance(listed, list) or not listed:
        raise PinError(SHAPE)
    entries = []
    for item in listed:
        if isinstance(item, str) and item.strip():
            entries.append(ScopeEntry(item.strip()))
            continue
        if isinstance(item, dict):
            name = item.get("name")
            extra = sorted(str(key) for key in item if key not in ENTRY_KEYS)
            if isinstance(name, str) and name.strip() and not extra:
                pin = item.get("pin")
                entries.append(
                    ScopeEntry(name.strip(), None if pin is None else _pin_text(pin, name.strip()))
                )
                continue
            if extra:
                raise PinError(f"{SHAPE} An entry carries {', '.join(extra)}.")
        raise PinError(f"{SHAPE} One entry is {item!r}.")
    return entries


def entry_names(listed) -> list[str]:
    """The names of the well-formed entries, skipping the rest: for a reader
    that skips what it can't read (the citation rule, segments), where
    `resolve_catalogs` refuses it."""
    names = []
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict):
            item = item.get("name")
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
    return names


def without_pins(program):
    """`program` as a stamp records it: each `catalogs` entry that is a
    mapping with a name, as its name. A declared pin reaches a stamped output
    only through the catalog its fetch writes, whose digest the stamp already
    holds: declaring one, before the fetch, changes nothing drafted or
    reported, so it marks nothing stale, and an unquoted date (which YAML
    reads as a date) never reaches the hash. A list of names is returned as
    it is, so a project that declares no pin stamps as before; an entry of
    another shape is kept as written (`resolve_catalogs` refuses it)."""
    if not isinstance(program, dict) or not isinstance(program.get("catalogs"), list):
        return program
    listed = [
        item["name"] if isinstance(item, dict) and isinstance(item.get("name"), str) else item
        for item in program["catalogs"]
    ]
    return {**program, "catalogs": listed}


def made_by(manifest: Path) -> str | None:
    """The `etl-*` command a manifest says made its catalog, or None."""
    import yaml

    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    found = _MADE_BY.search(str(data.get("source") or "")) if isinstance(data, dict) else None
    return found.group(1) if found else None


@dataclass(frozen=True)
class DeclaredPin:
    """A pin the project declares, for the catalog directory it names."""

    name: str
    pin: str
    command: str
    directory: Path


def _directory(name: str, config: dict) -> Path | None:
    """The catalog directory an entry names: a framework's, or a path's parent."""
    from policyforge.frameworks.registry import anchored_path, catalogs_by_id

    named = catalogs_by_id(config).get(name)
    if named is not None:
        return named.path
    path = anchored_path(Path(name), config)
    return path.parent if path.suffix == ".json" else None


def _is_bundled(directory: Path) -> bool:
    """Whether a catalog is read from the engine's bundled copy, the fallback
    when the project holds none of its own: no fetch writes there."""
    from policyforge.frameworks.registry import _bundled_catalogs

    bundled = _bundled_catalogs()
    return bundled is not None and directory.resolve().is_relative_to(bundled)


def declared_pins(config: dict | None) -> dict[Path, DeclaredPin]:
    """{resolved catalog directory: its declared pin} for every entry in
    `program.catalogs` that declares one. Empty when none does, or when the
    profile sets no list. `PinError` for an entry of the wrong shape, an
    entry naming no catalog on disk, or a pin its catalog can't take."""
    from policyforge.cli import cli

    program = config.get("program") if isinstance(config, dict) else None
    listed = program.get("catalogs") if isinstance(program, dict) else None
    if not listed:
        return {}
    pins: dict[Path, DeclaredPin] = {}
    for entry in scope_entries(listed):
        if entry.pin is None:
            continue
        said = f"`program.catalogs` declares pin {entry.pin} for {entry.name!r}"
        directory = _directory(entry.name, config)
        if directory is None:
            raise PinError(f"{said}, which names no catalog this project has.")
        if _is_bundled(directory):
            raise PinError(
                f"{said}, which this project reads from the engine's own bundled copy: "
                "its fetch would write into the engine's files. Lay the catalog out in the "
                "project first (`policyforge init --refresh` adds a missing one)."
            )
        command = made_by(directory / "framework.yaml")
        found = cli.commands.get(command) if command else None
        options = {param.name for param in found.params} if found is not None else set()
        if command is None:
            raise PinError(
                f"{said}: no etl command made it, so it is the organization's own catalog "
                "and takes no pin. Remove `pin:` from its entry."
            )
        if found is None:
            raise PinError(
                f"{said}: `{command}`, which made it, is not a command this installation "
                "has, so nothing here fetches it by date. Remove `pin:` from its entry."
            )
        if "date" not in options and "ref" in options:
            raise PinError(
                f"{said}: `{command}` pins its revision in the engine's code, and a catalog "
                "pinned to a revision refuses a different one. Remove `pin:` from its entry."
            )
        if "date" not in options:
            raise PinError(
                f"{said}: `{command}` makes it from a file you supply, not a fetch by date, "
                "so it takes no pin. Remove `pin:` from its entry."
            )
        key = directory.resolve()
        if key in pins and pins[key].pin != entry.pin:
            raise PinError(
                f"{said}, and pin {pins[key].pin} for {pins[key].name!r}, the same catalog."
            )
        pins[key] = DeclaredPin(entry.name, entry.pin, command, directory)
    return pins
