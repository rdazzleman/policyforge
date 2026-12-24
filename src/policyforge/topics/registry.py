"""The topic registry: which topics exist, and who owns each one.

A *topic* is a coherent operational process — access review, backup and
restore, vendor risk — that one team can comfortably own end to end. It is
the unit this project generates documentation for, instead of generating one
document per control (300-plus artifacts nobody owns).

Why this is a declared file rather than a CLI argument: without it, a topic
exists only for the duration of one `policyforge synthesize` invocation, and
nothing records who owns it. Once topics are declared, the two questions that
actually sink a compliance program become computable — see `coverage.py`:

* which in-scope controls does **no** topic claim (nobody is doing it), and
* which are claimed by **two** (worse: it looks covered, while both owners
  assume the other has it).

The registry lives in `config/topics.yaml`, which is gitignored for the same
reason `config/config.yaml` is — it names your internal teams. Copy
`config/topics.example.yaml` to start from a reasonable default set.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.topics.anchoring import canonical_anchor

DEFAULT_TOPICS_PATH = Path("config/topics.yaml")

#: What `zardoz discover` writes for an owner nobody has named. Deliberately
#: conspicuous: it has to survive a skim of the file. It isn't a name.
UNASSIGNED = "[UNASSIGNED]"


def _owner_text(value: object) -> str:
    """What an `owner` field holds, as text: "" for a blank, however YAML loaded it."""
    if isinstance(value, list) and len(value) == 1:
        value = f"[{value[0]}]" if str(value[0] or "").strip() else ""
    return str(value or "").strip()


def _no_owner_state(value: object) -> str:
    """How a refusal puts an owner that `owner_name` reads as none, in the file's own terms."""
    return f"still has the owner {UNASSIGNED}" if _owner_text(value) else "is missing `owner`"


def owner_name(value: object) -> str:
    """The name an `owner` field gives, or "" when it gives none: blank, or the placeholder.

    The one reading of "owned". A loaded `Topic` or `Policy` has been through it, and frontmatter
    readers call it, so a new reader can't disagree. Unquoted in YAML the placeholder loads as a
    one-item list, and that is still what somebody meant by it.
    """
    name = _owner_text(value)
    return "" if name.casefold() == UNASSIGNED.casefold() else name


@dataclass
class Topic:
    """One ownable process, and the controls it answers for.

    `nist_controls` are *anchors*, not an exhaustive list: anchoring a
    control also claims its enhancements (see `coverage.py`), so a topic
    doesn't have to enumerate AC-2(1) through AC-2(13) to own AC-2.
    """

    name: str
    owner: str
    nist_controls: list[str] = field(default_factory=list)
    cadence: str = ""
    description: str = ""
    evidence: list[str] = field(default_factory=list)
    #: Where this topic's documents live, so `edit-topic` can change a
    #: topic's Policy, Standard and Procedure together:
    #:     confluence:
    #:       space: ENG
    #:       pages: {standard: "...", policy: "...", procedure: "..."}
    #: Optional — a topic with no published pages simply can't be edited by
    #: title, and says so rather than guessing at one.
    confluence: dict = field(default_factory=dict)
    #: The general form of the same declaration, one block per kind of
    #: store, so a topic can be published to more than one:
    #:     targets:
    #:       confluence: {space: ENG, pages: {...}}
    #: `confluence:` above is an alias for `targets.confluence`, and wins
    #: when both are given.
    targets: dict = field(default_factory=dict)
    #: The Policy this topic's Standard belongs to, by name (22, part 2; 80's
    #: 5919). One value, so a Standard has exactly one parent Policy by
    #: construction. Empty keeps today's behavior: the topic is its own
    #: Policy, and `check` says so.
    policy: str = ""
    #: The segment fan-out for this topic's Procedures (#200):
    #: `[cde, general]` or `["all"]`. Absent/empty = one Procedure.
    procedures: list[str] = field(default_factory=list)
    #: Who this topic's Standard (and its Procedures) applies to, as a phrase
    #: ("all workforce members and contractors"). Optional: a Standard whose
    #: topic and Policy state none writes a placeholder for the person to
    #: fill, and counts it (537). `description` is what the topic covers, not
    #: who it binds, so it is never read as scope.
    scope: str = ""

    def target(self, kind: str) -> dict:
        """Where this topic's documents live in one kind of store, or {}."""
        if kind == "confluence" and self.confluence:
            return self.confluence
        block = self.targets.get(kind) if isinstance(self.targets, dict) else None
        return block if isinstance(block, dict) else {}

    def pages(self, kind: str) -> list[tuple[str, str]]:
        """(tier, page title) for each document published to `kind`, Policy first.

        Ordered Policy -> Standard -> Procedure so a reviewer reads the set
        the way the document hierarchy is meant to be read, rather than in
        whatever order the YAML happened to list them.
        """
        pages = self.target(kind).get("pages") or {}
        order = ("policy", "standard", "procedure")
        ordered = [(tier, pages[tier]) for tier in order if pages.get(tier)]
        ordered += [
            (tier, title) for tier, title in sorted(pages.items()) if tier not in order and title
        ]
        # Each segment Procedure's page (#200, 6990 section 4), at the
        # Procedure's tier: published, pulled and edited as a Procedure is.
        ordered += [("procedure", title) for _slug, title in self.segment_pages(kind)]
        return ordered

    def segment_pages(self, kind: str) -> list[tuple[str, str]]:
        """(segment slug, page title) for each segment Procedure's page in
        `kind`, in the order the registry lists them (#200, 6990 section 4):

            confluence:
              space: ENG
              pages: {standard: "..."}
              procedures: {cde: "...", general: "..."}
        """
        block = self.target(kind).get("procedures")
        if not isinstance(block, dict):
            return []
        return [
            (str(slug), str(title)) for slug, title in block.items() if str(title or "").strip()
        ]

    def confluence_pages(self) -> list[tuple[str, str]]:
        """(tier, page title) for each Confluence page, Policy first."""
        return self.pages("confluence")

    def resolved_procedures(self, declared_segments: list | tuple = ()) -> list[str]:
        """The segment slugs for this topic's Procedures (#200).

        Empty means one Procedure (today's behavior).
        'all' expands to every declared segment's slug.
        """
        if not self.procedures:
            return []
        if self.procedures == ["all"]:
            slugs: list[str] = []
            for s in declared_segments:
                slug = getattr(s, "slug", str(s))
                slugs.append(slug)
            return slugs
        return list(self.procedures)


@dataclass
class Policy:
    """One Policy, covering one or more Standards (22, part 2; 80's 5919).

    A topic names its parent with `policy:`; this block, `policies:` at the
    top of the registry, holds the Policy's own metadata. **The page a Policy
    is published to is declared here**, not on each topic: several topics
    would otherwise claim one page, which `check` rightly refuses.
    """

    name: str
    #: The accountable executive, often not a topic's owner.
    owner: str = ""
    cadence: str = ""
    description: str = ""
    #: As on a topic: `confluence: {space: ENG, pages: {policy: "..."}}` and
    #: the general `targets:` form.
    confluence: dict = field(default_factory=dict)
    targets: dict = field(default_factory=dict)
    #: Who the Policy applies to; a topic under it with no `scope` of its own
    #: reads this one (537).
    scope: str = ""

    def target(self, kind: str) -> dict:
        """Where this Policy lives in one kind of store, or {}."""
        if kind == "confluence" and self.confluence:
            return self.confluence
        block = self.targets.get(kind) if isinstance(self.targets, dict) else None
        return block if isinstance(block, dict) else {}

    def page(self, kind: str) -> tuple[str, str] | None:
        """(container, page title) this Policy publishes to in `kind`, or None.

        The container is the store's own: a Confluence space key, or a wiki
        repository. What two Policies must not share.
        """
        block = self.target(kind)
        title = str((block.get("pages") or {}).get("policy") or block.get("title") or "").strip()
        if not title:
            return None
        container = str(block.get("space") or block.get("repository") or "").strip()
        return container, title


@dataclass
class Registry:
    """The topics, and the Policies they name (22, part 2)."""

    topics: list[Topic] = field(default_factory=list)
    policies: list[Policy] = field(default_factory=list)
    #: {declared fact: anchors of the areas it leaves out}, as `init` wrote
    #: them (936). None where the file has no `excluded_by_scope:`, a registry
    #: written before `init` wrote one: not a measured "nothing excluded".
    excluded_by_scope: dict[str, list[str]] | None = None

    def policy(self, name: str) -> Policy | None:
        key = name.strip().casefold()
        return next((p for p in self.policies if p.name.strip().casefold() == key), None)

    def undeclared_policies(self) -> dict[str, list[str]]:
        """{policy name a topic uses but `policies:` doesn't declare: topics}."""
        declared = {p.name.strip().casefold() for p in self.policies}
        found: dict[str, list[str]] = {}
        for topic in self.topics:
            if topic.policy and topic.policy.strip().casefold() not in declared:
                found.setdefault(topic.policy, []).append(topic.name)
        return found

    def standards_of(self, policy: str) -> list[Topic]:
        """The topics whose Standard belongs to `policy`, in registry order."""
        key = policy.strip().casefold()
        return [t for t in self.topics if t.policy.strip().casefold() == key]


class TopicRegistryError(ValueError):
    """Raised when a registry is malformed.

    Deliberately fatal rather than best-effort: a typo'd control ID or a
    topic missing an owner silently corrupts the coverage report, which is
    the one artifact whose whole job is to be trusted about what's covered.

    `refusal` is the one line a command refuses with (issue 755): `load_registry`
    names the file in it, and the CLI's group prints it. `str()` stays the message
    a reader that carries on quotes in its own sentence. `verdict` is what that line
    says of the file: a registry with no owner for a topic parses, and needs one (761).
    """

    def __init__(
        self, message: str = "", *, refusal: str = "", verdict: str = "does not parse"
    ) -> None:
        super().__init__(message)
        self.refusal = refusal or message
        self.verdict = verdict


_NEEDS_AN_OWNER = "needs an owner"


def _refusal(path: Path, verdict: str, detail: str) -> str:
    """`detail` on one line, whatever the parser wrote, as the refusal's parenthesis."""
    detail = " ".join(detail.split()).rstrip(".")
    return f"{path.as_posix()} {verdict} ({detail}). Fix the file and run again."


def _is_one_value(value) -> bool:
    return not isinstance(value, (list, dict))


def _found(value) -> str:
    """What a refusal says it found: a value as written, a container by its kind."""
    if isinstance(value, list):
        return "a list"
    return "a mapping" if isinstance(value, dict) else repr(value)


def _is_typed_line(item) -> bool:
    """`- Notice log: individuals, media`, which YAML reads as a mapping of one key."""
    return (
        isinstance(item, dict) and len(item) == 1 and all(_is_one_value(v) for v in item.values())
    )


def _evidence_text(item) -> str:
    """An evidence entry's text, a typed line back as `key: value`. `str()` of one put a
    Python dict in the Standard: `{'Notice log': 'individuals, media'}`. This is what YAML
    read, not what was typed, so `_check_evidence_text` refuses what it didn't read as text."""
    if _is_typed_line(item):
        ((key, value),) = item.items()
        return f"{key}:" if value is None else f"{key}: {value}"
    return str(item).strip()


def _read_as(value) -> str:
    """How YAML read a value that isn't text, for a refusal; "" for what still says what
    was typed. A date is the one: `2026-01-31` is the only spelling that reads as one."""
    if isinstance(value, datetime.datetime):
        return "a date and time"
    if isinstance(value, (str, datetime.date)):
        return ""
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    return "nothing" if value is None else "something other than text"


def _check_evidence_text(item, where: str) -> None:
    """An evidence line goes into a Standard as the organization's own words, and YAML has
    made `10:30` into 630 and `yes` into True before this reads it, so `str()` would write
    those. The typed text is gone by here, so the line is refused, not guessed at. A typed
    line's empty value is `- Sign-off:`, which is text."""
    if _is_typed_line(item):
        ((key, value),) = item.items()
        read_as = _read_as(key) or ("" if value is None else _read_as(value))
    else:
        read_as = _read_as(item)
    if read_as:
        raise TopicRegistryError(
            f"{where}: `evidence:` line {_evidence_text(item)!r} was read by YAML as {read_as}, "
            "so it may not say what was typed. Put the line in quotes."
        )


def _check_store(block, where: str, key: str) -> None:
    """One store's declaration, `{space: ENG, pages: {policy: "..."}}`, or a refusal."""
    if not block:
        return
    if not isinstance(block, dict):
        raise TopicRegistryError(
            f"{where}: `{key}:` must be a mapping, such as `space: ENG`, not {_found(block)}."
        )
    for part, value in block.items():
        if part not in ("pages", "procedures"):
            if not _is_one_value(value):
                raise TopicRegistryError(
                    f"{where}: `{key}.{part}:` must be one value, not {_found(value)}."
                )
            continue
        if not value:
            continue
        if not isinstance(value, dict):
            raise TopicRegistryError(
                f"{where}: `{key}.{part}:` must map each name to one title, not {_found(value)}."
            )
        for name, title in value.items():
            if not isinstance(name, str):
                raise TopicRegistryError(f"{where}: `{key}.{part}:` can't name a page {name!r}.")
            if not _is_one_value(title):
                raise TopicRegistryError(
                    f"{where}: `{key}.{part}.{name}:` must be one title, not {_found(title)}."
                )


def _check_shapes(raw: dict, where: str) -> None:
    """Each field of a topic or a Policy holds the shape its dataclass says, or a refusal.

    Refused here, by name (755), since further on a wrong shape is a traceback past
    every caller's handler (`dict(3)`) or, worse, a wrong reading: `nist_controls: AC-2`
    anchored `A`, `C`, `-` and `2`. A field that is falsy stays empty, as the parsers
    read it (`raw.get(key) or []`), so a blank owner keeps its own refusal. So does
    `owner: [UNASSIGNED]`, the placeholder with its quotes left off, which YAML reads
    as a list: an owner `owner_name` reads as none is no owner however it is spelled (761).
    """
    for key in ("name", "owner", "cadence", "description", "policy", "scope"):
        if key == "owner" and not owner_name(raw.get(key)):
            continue
        if raw.get(key) and not _is_one_value(raw[key]):
            raise TopicRegistryError(
                f"{where}: `{key}:` must be one value, not {_found(raw[key])}."
            )
    for key in ("nist_controls", "evidence"):
        value = raw.get(key)
        if value and not isinstance(value, list):
            raise TopicRegistryError(f"{where}: `{key}:` must be a list, not {_found(value)}.")
    for key in ("nist_controls", "evidence", "procedures"):
        value = raw.get(key)
        for item in value if isinstance(value, list) else []:
            if not _is_one_value(item) and not (key == "evidence" and _is_typed_line(item)):
                raise TopicRegistryError(
                    f"{where}: `{key}:` must list one value per entry, not {_found(item)}."
                )
            if key == "evidence":
                _check_evidence_text(item, where)
    _check_store(raw.get("confluence"), where, "confluence")
    targets = raw.get("targets")
    if not targets:
        return
    if not isinstance(targets, dict):
        raise TopicRegistryError(
            f"{where}: `targets:` must map each store's name to its block, not {_found(targets)}."
        )
    for kind, block in targets.items():
        if not isinstance(kind, str):
            raise TopicRegistryError(f"{where}: `targets:` can't name a store {kind!r}.")
        _check_store(block, where, f"targets.{kind}")


def parse_topics(data: dict, *, require_owner: bool = True) -> list[Topic]:
    """Parse and validate a loaded `topics.yaml` structure."""
    if not isinstance(data, dict) or "topics" not in data:
        raise TopicRegistryError(
            "Topic registry must be a mapping with a top-level `topics:` list. "
            "See config/topics.example.yaml."
        )
    raw_topics = data["topics"]
    if not isinstance(raw_topics, list) or not raw_topics:
        raise TopicRegistryError("`topics:` must be a non-empty list.")

    known_fields = {f.name for f in Topic.__dataclass_fields__.values()}
    topics: list[Topic] = []
    seen: set[str] = set()

    for index, raw in enumerate(raw_topics, start=1):
        if not isinstance(raw, dict):
            raise TopicRegistryError(f"Topic #{index} is not a mapping.")

        unknown = sorted(str(key) for key in set(raw) - known_fields)
        if unknown:
            raise TopicRegistryError(
                f"Topic #{index} ({raw.get('name', '?')!r}) has unknown key(s): "
                f"{', '.join(unknown)}. Supported: {', '.join(sorted(known_fields))}."
            )
        _check_shapes(raw, f"Topic #{index}")
        # The test the value is loaded by (`str(... or "").strip()`, below and in
        # `topics`), so a blank that loads as "" is refused: `owner: '   '`.
        if not str(raw.get("name") or "").strip():
            raise TopicRegistryError(
                f"Topic #{index} is missing `name`. Every topic needs exactly "
                "one accountable owner — that is the point of the registry."
            )

        name = str(raw["name"]).strip()
        if require_owner and not owner_name(raw.get("owner")):
            state = _no_owner_state(raw.get("owner"))
            raise TopicRegistryError(
                f"Topic {name!r} {state}. Every topic needs exactly "
                "one accountable owner: name the team.",
                verdict=_NEEDS_AN_OWNER,
            )
        if name.lower() in seen:
            raise TopicRegistryError(f"Duplicate topic name: {name!r}.")
        seen.add(name.lower())

        for anchor in raw.get("nist_controls") or []:
            # An unquoted `164.510` is the number 164.51 to YAML, and `164.500`
            # is 164.5: a regulatory section is spelled like a float (#420).
            # Refused by name, not read as an id nobody has.
            if isinstance(anchor, (int, float)) and not isinstance(anchor, bool):
                raise TopicRegistryError(
                    f"Topic {name!r} anchors {anchor} as a number. YAML reads an unquoted "
                    f'`164.510` as 164.51, so write the id in quotes ("164.510").'
                )
            if not isinstance(anchor, str):
                raise TopicRegistryError(
                    f"Topic {name!r} anchors {anchor!r}, which is not a control id."
                )
        raw_procedures = raw.get("procedures")
        procedures: list[str] = []
        if raw_procedures is not None:
            if isinstance(raw_procedures, str):
                cleaned = raw_procedures.strip()
                procedures = [cleaned] if cleaned else []
            elif isinstance(raw_procedures, list):
                procedures = [str(p).strip() for p in raw_procedures if str(p).strip()]
            else:
                raise TopicRegistryError(
                    f"Topic {name!r}: `procedures:` must be a list of segment slugs or 'all'."
                )

        topics.append(
            Topic(
                name=name,
                owner=owner_name(raw.get("owner")),
                # In each catalog's own spelling, so every reader compares one
                # (#188): `ac-3` here is the catalog's `AC-3`.
                nist_controls=[
                    canonical_anchor(str(c).strip()) for c in raw.get("nist_controls") or []
                ],
                cadence=str(raw.get("cadence") or "").strip(),
                description=str(raw.get("description") or "").strip(),
                evidence=[_evidence_text(e) for e in raw.get("evidence") or []],
                confluence=dict(raw.get("confluence") or {}),
                targets=dict(raw.get("targets") or {}),
                policy=str(raw.get("policy") or "").strip(),
                procedures=procedures,
                scope=str(raw.get("scope") or "").strip(),
            )
        )

    return topics


_POLICY_FIELDS = {"name", "owner", "cadence", "description", "confluence", "targets", "scope"}


def parse_registry(data: dict, *, require_owner: bool = True) -> Registry:
    """Parse a loaded `topics.yaml`: its topics, and its optional `policies:`.

    A registry with no `policies:` block is valid, and so is a topic with no
    `policy:` (22, part 2): existing registries keep working. A name a topic
    uses that the block doesn't declare is not refused here; it is reported
    (`Registry.undeclared_policies`, by `coverage` and `check`), so a half
    migrated registry can still be read and counted.
    """
    topics = parse_topics(data, require_owner=require_owner)
    excluded = _excluded_by_scope(data)
    raw_policies = data.get("policies")
    if raw_policies is None:
        return Registry(topics=topics, excluded_by_scope=excluded)
    if not isinstance(raw_policies, list):
        raise TopicRegistryError("`policies:` must be a list, each entry a mapping with a `name`.")
    policies: list[Policy] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_policies, start=1):
        if not isinstance(raw, dict):
            raise TopicRegistryError(f"Policy #{index} is not a mapping.")
        unknown = sorted(str(key) for key in set(raw) - _POLICY_FIELDS)
        if unknown:
            raise TopicRegistryError(
                f"Policy #{index} ({raw.get('name', '?')!r}) has unknown key(s): "
                f"{', '.join(unknown)}. Supported: {', '.join(sorted(_POLICY_FIELDS))}."
            )
        _check_shapes(raw, f"Policy #{index}")
        if not str(raw.get("name") or "").strip():
            raise TopicRegistryError(
                f"Policy #{index} is missing `name`. A Policy names the executive "
                "accountable for it, who is often not a topic's owner."
            )
        name = str(raw["name"]).strip()
        if require_owner and not owner_name(raw.get("owner")):
            state = _no_owner_state(raw.get("owner"))
            raise TopicRegistryError(
                f"Policy {name!r} {state}. A Policy names the "
                "executive accountable for it: name them.",
                verdict=_NEEDS_AN_OWNER,
            )
        if name.casefold() in seen:
            raise TopicRegistryError(f"Duplicate Policy name: {name!r}.")
        seen.add(name.casefold())
        policies.append(
            Policy(
                name=name,
                owner=owner_name(raw.get("owner")),
                cadence=str(raw.get("cadence") or "").strip(),
                description=str(raw.get("description") or "").strip(),
                confluence=dict(raw.get("confluence") or {}),
                targets=dict(raw.get("targets") or {}),
                scope=str(raw.get("scope") or "").strip(),
            )
        )
    return Registry(topics=topics, policies=policies, excluded_by_scope=excluded)


def _excluded_by_scope(data: dict) -> dict[str, list[str]] | None:
    """The `excluded_by_scope:` mapping `init` writes (936), or None where
    there is none. Each fact names a list of anchor ids."""
    if "excluded_by_scope" not in data:
        return None
    raw = data["excluded_by_scope"]
    if raw is None:
        return {}
    shape = "`excluded_by_scope:` maps each scope fact to a list of anchor ids"
    if not isinstance(raw, dict):
        raise TopicRegistryError(f"{shape}; it is not a mapping.")
    found: dict[str, list[str]] = {}
    for fact, ids in raw.items():
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise TopicRegistryError(f"{shape}; {fact!r} doesn't name a list of ids.")
        found[str(fact)] = [i.strip() for i in ids if i.strip()]
    return found


def load_topics(path: Path = DEFAULT_TOPICS_PATH) -> list[Topic]:
    """Load the topic registry from disk: its topics only."""
    return load_registry(path).topics


def load_registry(path: Path = DEFAULT_TOPICS_PATH, *, require_owner: bool = True) -> Registry:
    """Load the topic registry from disk: its topics and its Policies.

    Under `one_reading` (1005) its YAML is parsed once, and each of the two readings
    (the owners required, and not) built once: a plan read it 48 times."""
    from policyforge.frameworks.registry import copied_once

    return copied_once(
        ("topics", Path(path).resolve(), require_owner),
        lambda: _read_registry(path, require_owner=require_owner),
    )


def _read_registry(path: Path, *, require_owner: bool) -> Registry:
    """`load_registry`, read off the disk: the YAML parsed once under `one_reading`
    (1005) for both readings, the owners required and not, then built."""
    from policyforge.frameworks.registry import copied_once

    data = copied_once(("topics-yaml", Path(path).resolve()), lambda: _registry_yaml(path))
    try:
        return parse_registry(data, require_owner=require_owner)
    except TopicRegistryError as exc:
        exc.refusal = _refusal(path, exc.verdict, str(exc))
        raise
    # `_check_shapes` names the key for each shape it knows. A shape it doesn't is
    # still a registry that doesn't parse, not a traceback (product, 766/10656).
    except (TypeError, ValueError) as exc:
        raise TopicRegistryError(
            f"{path} does not parse: {exc}.", refusal=_refusal(path, "does not parse", str(exc))
        ) from exc


def _registry_yaml(path: Path):
    """The registry file's YAML, parsed, or the refusal saying why it can't be."""
    import yaml

    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy config/topics.example.yaml to {path} and set the "
            "owners to your own teams."
        )
    # A syntax error is a malformed registry like any other, and is raised as
    # one. It used to escape as yaml's own ParserError, which no caller
    # catches — every one of them handles TopicRegistryError — so a single
    # unclosed bracket crashed `policyforge zardoz` at launch, in the code
    # whose comment says a broken registry is not fatal.
    # So is a file that can't be read as text, for the same reason: a registry
    # saved by an editor in a Windows codepage, or a directory named in its
    # place, was a traceback in every caller.
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        byte = f"byte 0x{exc.object[exc.start]:02x} at offset {exc.start}"
        raise TopicRegistryError(
            f"{path} is not UTF-8 text ({byte}); save it as UTF-8.",
            refusal=_refusal(path, "could not be read", f"it is not UTF-8 text: {byte}"),
        ) from exc
    except OSError as exc:
        why = f"can't be opened as a file: {exc.strerror or exc}"
        raise TopicRegistryError(
            f"{path} {why}.", refusal=_refusal(path, "could not be read", f"it {why}")
        ) from exc
    # YAML's constructors raise plain ValueError (`cadence: 2026-13-45` is a date it
    # can't build), and its composer recurses on nesting.
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:

        def at(mark) -> str:
            return f"line {mark.line + 1}, column {mark.column + 1}"

        # Both positions where YAML has both. For an unclosed bracket the
        # problem is only noticed at the end of the file; the line to go and
        # fix is where the bracket was opened, which YAML calls the context.
        problem_mark = getattr(exc, "problem_mark", None)
        context_mark = getattr(exc, "context_mark", None)
        where = f" at {at(problem_mark)}" if problem_mark else ""
        if context_mark and (not problem_mark or context_mark.line != problem_mark.line):
            where += f" (in what starts at {at(context_mark)})"
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        detail = f"line {problem_mark.line + 1}: {problem}" if problem_mark else problem
        if context_mark and (not problem_mark or context_mark.line != problem_mark.line):
            detail += f", in what starts at line {context_mark.line + 1}"
        raise TopicRegistryError(
            f"{path} is not valid YAML{where}: {problem}.",
            refusal=_refusal(path, "does not parse", detail),
        ) from exc
    return data


def registry_if_readable(
    path: Path, *, require_owner: bool = True
) -> tuple[Registry | None, TopicRegistryError | None]:
    """The registry at `path` for a reader that carries on without one (755, 821).

    `(registry, None)` when it parses, `(None, the error)` when the file is there
    and doesn't, `(None, None)` when there is no file, since a project may have
    none. Carrying on past the error is half of 755's rule; the other half is
    saying so, which each caller does in its own words from the error's `refusal`
    or `str()`. A command that needs the registry calls `load_registry` and lets
    the error reach the CLI's group, which refuses with it in one line.
    """
    if not path.exists():
        return None, None
    try:
        return load_registry(path, require_owner=require_owner), None
    except TopicRegistryError as exc:
        return None, exc
