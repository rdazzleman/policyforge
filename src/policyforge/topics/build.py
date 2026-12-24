"""Build the registry `init` writes: the pool, the rule's selection, one file
(22, part 3).

The shipped `config/topics.example.yaml` is the **pool**: every topic the rule
can pick from, each anchored as it is when it is on its own. `select` says
which are on and which fold; this turns that into a registry:

* a **merge** moves the donor's anchors and evidence to the receiver, which
  keeps its owner and accountability and names the donor's owner as a
  contributor in its description;
* a **carry** moves the anchors of an absent area that every organization has
  to the on-topic the table names; the area's other anchors stay out;
* the **role** the `ai` fact declares sets the AI block's anchors: a user of
  AI has Responsible Use of AI hold the categories of the topics it replaces,
  and a builder whose two extras are kept has each take one category from the
  topic it came out of;
* a Policy no remaining topic names is left out.

The output is a plain registry, so everything that reads one reads it.
"""

from __future__ import annotations

import copy
import textwrap
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

from policyforge.topics.convergence import AREAS, BAR, CEILING, UNVERIFIED
from policyforge.topics.rule import Merge, Selection
from policyforge.topics.scope_facts import ScopeFacts

#: (the extra that takes it, the topic it comes out of, the category). 80's
#: ruling R4 (6445): anchored at category level, since anchoring a category
#: claims its subcategories.
CARVES = (
    ("Data for AI Systems", "Third-Party AI & Data Supply Chain", "Map 4"),
    ("Transparency to Affected People", "AI System Inventory & Impact Assessment", "Map 5"),
)


class PoolError(ValueError):
    """The pool doesn't have a topic the rule names: the table and the file
    have drifted, which no organization's facts can fix."""


def _by_name(pool: dict) -> dict[str, dict]:
    return {t["name"]: copy.deepcopy(t) for t in pool.get("topics") or []}


def _absorb(receiver: dict, donor: dict) -> None:
    for key in ("nist_controls", "evidence"):
        have = list(receiver.get(key) or [])
        for item in donor.get(key) or []:
            if item not in have:
                have.append(item)
        receiver[key] = have
    sentence = (
        f"Also covers {donor['name']}: {donor['owner']} contributes, and the owner of "
        "this topic stays accountable."
    )
    description = str(receiver.get("description") or "").strip()
    receiver["description"] = f"{description} {sentence}".strip()


def _apply_merge(topics: dict[str, dict], merge: Merge) -> None:
    if merge.into not in topics:
        raise PoolError(f"{merge.line()} but the pool has no topic {merge.into!r}.")
    for name in merge.donors:
        if name not in topics:
            raise PoolError(f"{merge.line()} but the pool has no topic {name!r}.")
        _absorb(topics[merge.into], topics[name])


def _carve(topics: dict[str, dict], kept: set[str]) -> None:
    for taker, parent, category in CARVES:
        if taker not in kept:
            continue
        if taker not in topics or parent not in topics:
            raise PoolError(f"the pool lacks {taker!r} or {parent!r}.")
        anchors = list(topics[parent].get("nist_controls") or [])
        if category not in anchors:
            raise PoolError(f"{parent!r} doesn't anchor {category!r} in the pool.")
        anchors.remove(category)
        topics[parent]["nist_controls"] = anchors
        topics[taker]["nist_controls"] = [category]


def load_pool() -> dict:
    """The shipped pool as a mapping: `config/topics.example.yaml` as packaged
    (or in the checkout), parsed. Raises RuntimeError where nothing is bundled."""
    from policyforge.scaffold import bundled_root

    text = bundled_root().joinpath("config", "topics.example.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def build_registry(pool: dict, selection: Selection) -> dict:
    """The registry mapping for `selection`, from the pool mapping."""
    topics = _by_name(pool)
    for carry in selection.carries:
        if carry.into not in topics:
            raise PoolError(f"{carry.line()} but the pool has no topic {carry.into!r}.")
        have = list(topics[carry.into].get("nist_controls") or [])
        topics[carry.into]["nist_controls"] = have + [a for a in carry.anchors if a not in have]
    for merge in selection.merges:
        _apply_merge(topics, merge)
    _carve(topics, set(selection.topics))
    chosen = []
    for name in selection.topics:
        if name not in topics:
            raise PoolError(f"the rule selects {name!r}, which the pool doesn't have.")
        chosen.append(topics[name])
    used = {str(t.get("policy") or "").strip().casefold() for t in chosen}
    policies = [
        copy.deepcopy(p)
        for p in pool.get("policies") or []
        if str(p.get("name") or "").strip().casefold() in used
    ]
    result: dict = {"topics": chosen}
    if policies:
        result["policies"] = policies
    return result


#: The declared fact behind each condition the table reads, where the two
#: differ (`handles_phi` is read from `personal_data`).
_FACT_OF = {
    "handles_personal_data": "personal_data",
    "handles_phi": "personal_data",
    "has_assessed_baseline": "baseline",
}


def _declared_fact(facts: ScopeFacts, condition: str) -> str:
    """The fact as the organization wrote it, `own_facilities: false`, or ""
    when nobody declared it: an undeclared fact excludes nothing."""
    name = _FACT_OF.get(condition, condition)
    value = getattr(facts, name)
    if value is None:
        return ""
    return f"{name}: {str(value).lower() if isinstance(value, bool) else value}"


def scope_exclusions(pool: dict, facts: ScopeFacts, selection: Selection) -> dict[str, list[str]]:
    """{declared fact: the anchors of the pool topics it leaves absent}, as
    `render` writes them under `excluded_by_scope:` for `coverage` (936).

    Each area `selection` leaves absent gives its topics' anchors, less those
    the area carries to an on-topic and their enhancements. Direct placements
    already layered onto the pool (`with_placements`) are among them, so an
    off area's placement is excluded the way its `nist_controls` are. A fact
    nobody declared excludes nothing: its controls stay orphaned until it is."""
    from policyforge.topics.anchoring import parent_of
    from policyforge.topics.convergence import BY_ID

    topics = _by_name(pool)
    # A carried anchor takes its enhancements with it, as anchoring does.
    carried = {a for carry in selection.carries for a in carry.anchors}
    found: dict[str, list[str]] = {}
    for area_id, condition in selection.excluded.items():
        fact = _declared_fact(facts, condition)
        if not fact:
            continue
        anchors = found.setdefault(fact, [])
        for name in BY_ID[area_id].topics:
            for anchor in (topics.get(name) or {}).get("nist_controls") or []:
                if anchor in carried or parent_of(anchor, "nist-800-53") in carried:
                    continue
                if anchor not in anchors:
                    anchors.append(anchor)
    return {fact: anchors for fact, anchors in sorted(found.items()) if anchors}


def leaves_an_area_out(facts: ScopeFacts) -> bool:
    """Whether a declared fact leaves an area out: what a registry written
    with no `excluded_by_scope:` can't name (936)."""
    from policyforge.topics.rule import select

    return any(_declared_fact(facts, c) for c in select(facts).excluded.values())


def stale_scope_facts(recorded, facts: ScopeFacts) -> dict[str, str]:
    """{fact as the registry recorded it: what `facts` declare for it now, or
    "" when they no longer declare it}, for each recorded fact that no longer
    holds (80 at 936/13312). `coverage` reads such a fact's controls as
    orphaned: the registry is no longer the organization's declaration."""
    names = {f.name for f in fields(ScopeFacts)}
    stale = {}
    for label in recorded:
        name = label.split(":", 1)[0].strip()
        now = _declared_fact(facts, name) if name in names else ""
        if now != label:
            stale[label] = now
    return dict(sorted(stale.items()))


def declared_exclusions(
    recorded: dict[str, list[str]] | None, facts: ScopeFacts
) -> tuple[dict[str, list[str]] | None, bool, dict[str, str]]:
    """What a registry's `excluded_by_scope:` still excludes under `facts`,
    as `coverage` and `ssp` both read it (936, 980): (the record less its
    stale facts, or None when the registry has none; whether it predates the
    record while a declared fact leaves an area out; the stale facts, as
    `stale_scope_facts` gives them).

    A registry with no record excludes nothing: what a declared fact leaves
    out stays orphaned, the louder reading. A recorded fact the config no
    longer declares, or declares the other way, excludes nothing either."""
    if recorded is None:
        return None, leaves_an_area_out(facts), {}
    stale = stale_scope_facts(recorded, facts)
    return {fact: ids for fact, ids in recorded.items() if fact not in stale}, False, stale


def excluded_areas(facts: ScopeFacts) -> dict[str, list[str]]:
    """{declared fact, as `_declared_fact` writes it: the names of the areas
    it turns off}, in the rule's order (980: an SSP's N/A names its area)."""
    from policyforge.topics.convergence import BY_ID
    from policyforge.topics.rule import select

    found: dict[str, list[str]] = {}
    for area_id, condition in select(facts).excluded.items():
        fact = _declared_fact(facts, condition)
        if fact:
            found.setdefault(fact, []).append(BY_ID[area_id].name)
    return found


#: `config/crosswalks/<framework>-direct-placements.txt`: requirements of a
#: crosswalked catalog no topic's controls reach, placed on a topic by a
#: person (934, 936; 80's ruling at 936/13277).
PLACEMENTS_SUFFIX = "-direct-placements.txt"


class PlacementError(ValueError):
    """A direct-placements line `init` can't apply, named by file and line."""


@dataclass(frozen=True)
class Placement:
    framework: str
    requirement_id: str
    topic: str
    where: str


def load_placements(directory: Path) -> list[Placement]:
    """Every `id|topic|reason` line of the `*-direct-placements.txt` files in
    `directory`, in file and line order; none when it has none. A line that
    isn't three non-empty fields is refused with its file and line, as is the
    same id placed twice in one file."""
    found: list[Placement] = []
    for path in sorted(directory.glob(f"*{PLACEMENTS_SUFFIX}")) if directory.is_dir() else []:
        framework = path.name[: -len(PLACEMENTS_SUFFIX)]
        seen: dict[str, str] = {}
        for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            where = f"{path.name}:{number}"
            fields = [part.strip() for part in line.split("|")]
            if len(fields) != 3 or not all(fields):
                raise PlacementError(
                    f"{where}: a placement is `id|topic|reason`, three fields, none empty."
                )
            requirement_id, topic, _reason = fields
            if requirement_id in seen:
                raise PlacementError(
                    f"{where}: {requirement_id} is placed at {seen[requirement_id]}"
                )
            seen[requirement_id] = where
            found.append(Placement(framework, requirement_id, topic, where))
    return found


def with_placements(pool: dict, placements: list[Placement]) -> dict:
    """The pool with each placement's id added to its topic's anchors, before
    `select` reads it: an on area keeps it, an off area's fact excludes it.
    A topic the pool doesn't have is refused with the line that names it."""
    if not placements:
        return pool
    pool = copy.deepcopy(pool)
    topics = {t["name"]: t for t in pool.get("topics") or []}
    for placement in placements:
        topic = topics.get(placement.topic)
        if topic is None:
            raise PlacementError(
                f"{placement.where}: {placement.topic!r} is not a topic of the pool "
                "(config/topics.example.yaml)."
            )
        anchors = list(topic.get("nist_controls") or [])
        if placement.requirement_id not in anchors:
            anchors.append(placement.requirement_id)
        topic["nist_controls"] = anchors
    return pool


def rests_on_unverified(selection: Selection) -> list[str]:
    """Areas that are on only because of a column not verified: take the
    unverified cells away and they fall under the bar."""
    names: list[str] = []
    for area in AREAS:
        if area.id not in selection.areas_on or area.condition:
            continue
        verified = sum(c.weight for f, c in area.cells.items() if f not in UNVERIFIED)
        if area.score >= BAR > verified:
            names.append(area.name)
    return names


def header(facts: ScopeFacts, selection: Selection) -> str:
    """The comment at the top of a written registry: what it was built from."""
    pairs = [f"{k}={str(v).lower()}" for k, v in facts.declared().items()]
    declared = ", ".join(pairs) or "none declared"
    lines = [
        "# Written by `policyforge init` from the scope facts under `program:` in",
        "# config/config.yaml (22). Edit it freely: it is yours, and `init` never",
        "# overwrites it. To start again, delete it and run `policyforge init`.",
        "#",
        f"# Scope facts: {declared}.",
        f"# {selection.count} topics (the ceiling is {CEILING}).",
    ]
    if selection.undeclared:
        lines.append(
            "# Not declared, so treated as off: "
            + ", ".join(selection.undeclared)
            + ". Declare them to turn their topics on."
        )
    for merge in selection.merges:
        lines.append("# Folded: " + merge.line())
    for carry in selection.carries:
        lines.append("# Carried: " + carry.line())
    if selection.dropped_extras:
        lines.append(
            "# Left out to stay at the ceiling: "
            + ", ".join(selection.dropped_extras)
            + ". Their categories stay with the topics they came out of."
        )
    shaky = rests_on_unverified(selection)
    if shaky:
        lines.append(
            "# Only on if the unverified columns of the table are counted "
            f"({', '.join(UNVERIFIED)}): " + ", ".join(shaky) + "."
        )
    lines.append(
        "# `excluded_by_scope:` at the end lists, under each declared fact, the anchors "
        "of the areas it leaves out; `coverage` reads it. Change a fact, then delete "
        "this file and run `policyforge init` again."
    )
    lines.append("# Run `policyforge coverage` to see what the topics leave unowned.")
    wrapped: list[str] = []
    for line in lines:
        # Long lines wrap under their own `# ` so the header stays a comment.
        wrapped.extend(
            textwrap.wrap(line, width=92, subsequent_indent="#   ", break_long_words=False) or ["#"]
        )
    return "\n".join(wrapped) + "\n\n"


def render(pool: dict, facts: ScopeFacts, selection: Selection) -> str:
    """The text of `config/topics.yaml` for these facts. Its `excluded_by_scope:`
    is always written, empty when no declared fact leaves an area out, so
    `coverage` can tell a registry that excludes nothing from one written
    before the key existed."""
    registry = build_registry(pool, selection)
    registry["excluded_by_scope"] = scope_exclusions(pool, facts, selection)
    body = yaml.safe_dump(
        registry,
        sort_keys=False,
        allow_unicode=True,
        width=96,
        default_flow_style=False,
    )
    return header(facts, selection) + body


__all__ = [
    "CARVES", "PLACEMENTS_SUFFIX", "Placement", "PlacementError", "PoolError", "build_registry",
    "declared_exclusions", "excluded_areas",
    "header", "leaves_an_area_out", "load_placements", "load_pool", "render",
    "rests_on_unverified", "scope_exclusions", "stale_scope_facts", "with_placements",
]  # fmt: skip
