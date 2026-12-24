"""Anchors for the in-scope 800-53 controls no topic owns (897, product's
ruling 5 at 897/12543): `policyforge topics anchor --fill`.

A registry with a catalog in scope owns every in-scope control. `init` writes
a registry once and never rewrites an edited one, so a control it left
unowned stays unowned until someone anchors it. This places each one by a
rule, in order:

- **override:** a control whose family reads wrongly for its subject goes to
  the area named in `OVERRIDES`, when the registry has a topic of that area;
- **(i) parent:** the topic that owns its parent control;
- **(ii) family:** the owned topic anchoring most of its family, ties to the
  first in the registry;
- **(iii) area:** the convergence area whose 800-53 cell names the family:
  its own topic, else the topic it folds into (`merge_into`).

An enhancement whose parent is placed is claimed through the parent's anchor
(coverage's parent rule), so it gets no anchor of its own. Every anchor
written is printed with the step that placed it.
"""

from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass, field, replace

from policyforge.mapping.crosswalk import NIST_ANCHOR
from policyforge.topics.anchoring import is_800_53_shaped, parent_of
from policyforge.topics.convergence import AREAS, BY_ID, Area
from policyforge.topics.registry import Topic

#: Controls placed by subject rather than by family, keyed by 800-53 id to a
#: convergence area (product's ruling 5): the privacy program (PM-20 to
#: PM-26), de-identification (SI-19) and privacy impact assessment (RA-8) to
#: Privacy, and supply chain operations security (SR-7) to supplier risk.
#: Public code: 800-53 ids only.
OVERRIDES: dict[str, str] = {
    **{f"PM-{n}": "privacy" for n in range(20, 27)},
    "SI-19": "privacy",
    "RA-8": "privacy",
    "SR-7": "supplier",
}

#: A fold that moves more in-scope controls than this into another area's
#: topic prints a warning naming the scope fact that would give them their own.
FOLD_WARNING = 10


class FillError(ValueError):
    """The registry can't be edited in place; nothing was written."""


@dataclass(frozen=True)
class Placement:
    """One anchor to write, and why it goes where it goes."""

    control: str
    topic: str
    #: "override", "parent", "family", "area" or "fold".
    step: str
    detail: str
    #: In-scope enhancements, unowned before, that this anchor now claims.
    reached: tuple[str, ...] = ()
    #: For "fold": the area whose topic the registry lacks.
    area: str = ""


@dataclass
class FillPlan:
    placements: list[Placement] = field(default_factory=list)
    #: Unowned 800-53 ids no step could place, and why.
    unplaced: dict[str, str] = field(default_factory=dict)
    #: Unowned ids of other anchorable catalogs, which this rule doesn't place.
    other: list[str] = field(default_factory=list)

    def additions(self) -> dict[str, list[str]]:
        """Each topic's new anchors, in the order they were placed."""
        out: dict[str, list[str]] = {}
        for placement in self.placements:
            out.setdefault(placement.topic, []).append(placement.control)
        return out

    def folds(self) -> dict[str, int]:
        """In-scope controls moved by each area's fold, enhancements included."""
        counts: Counter[str] = Counter()
        for placement in self.placements:
            if placement.step == "fold":
                counts[placement.area] += 1 + len(placement.reached)
        return dict(counts)

    def warnings(self) -> list[str]:
        lines = []
        for area_id, count in self.folds().items():
            if count <= FOLD_WARNING:
                continue
            area = BY_ID[area_id]
            why = f"the registry has no {area.topics[0]}"
            if area.condition:
                why += f", which `init` writes when the scope fact `{area.condition}` is true"
            lines.append(
                f"Warning: {count} in-scope controls of {area.name} folded into "
                f"{area.merge_into}: {why}."
            )
        return lines

    def render(self) -> str:
        reached = sum(len(p.reached) for p in self.placements)
        lines = [
            f"{len(self.placements)} anchor(s) to write, claiming {reached} "
            "enhancement(s) through them:"
        ]
        for p in self.placements:
            also = f" (+{len(p.reached)} enhancement(s))" if p.reached else ""
            lines.append(f"  {p.control} -> {p.topic}  [{p.step}: {p.detail}]{also}")
        if self.unplaced:
            lines.append(f"{len(self.unplaced)} left for a person to anchor:")
            lines.extend(f"  {control}: {why}" for control, why in self.unplaced.items())
        if self.other:
            shown = ", ".join(self.other[:10]) + (" ..." if len(self.other) > 10 else "")
            lines.append(
                f"{len(self.other)} unowned id(s) of other catalogs, which this rule "
                f"doesn't place: {shown}"
            )
        lines.extend(self.warnings())
        return "\n".join(lines)


def _family(control: str) -> str:
    return control.split("-", 1)[0].upper()


def _cell_families(area: Area) -> set[str]:
    """The families an area's 800-53 cell names. A control in the cell
    (remote access's AC-17) is not a family."""
    tokens = (t.strip() for t in area.cells["800-53"].text.split(","))
    return {t.upper() for t in tokens if t and "-" not in t}


def plan_fill(topics: list[Topic], orphaned: list[str]) -> FillPlan:
    """Where each unowned id in `orphaned` goes, in `orphaned`'s order.

    `orphaned` is coverage's: the in-scope ids no owned topic claims. Only an
    owned topic takes an anchor, since an ownerless one claims nothing.
    """
    plan = FillPlan()
    owned = [t for t in topics if t.owner]
    names = {t.name for t in owned}
    owner_of: dict[str, str] = {}
    families: dict[str, Counter[str]] = {}
    for topic in owned:
        families[topic.name] = Counter(
            _family(a) for a in topic.nist_controls if is_800_53_shaped(a)
        )
        for anchor in topic.nist_controls:
            owner_of.setdefault(anchor, topic.name)

    def area_topic(area: Area) -> str:
        return next((name for name in area.topics if name in names), "")

    def place(control: str) -> Placement | None:
        area_id = OVERRIDES.get(control)
        if area_id and (topic := area_topic(BY_ID[area_id])):
            return Placement(control, topic, "override", BY_ID[area_id].name)
        parent = parent_of(control, NIST_ANCHOR)
        if parent and parent in owner_of:
            return Placement(control, owner_of[parent], "parent", f"owns {parent}")
        family = _family(control)
        best, count = "", 0
        for topic in owned:
            if families[topic.name][family] > count:
                best, count = topic.name, families[topic.name][family]
        if best:
            return Placement(control, best, "family", f"{count} of its anchors are {family}")
        for area in AREAS:
            if family not in _cell_families(area):
                continue
            if topic := area_topic(area):
                return Placement(control, topic, "area", area.name)
            if area.merge_into in names:
                return Placement(
                    control,
                    area.merge_into,
                    "fold",
                    f"{area.name} folds into it",
                    area=area.id,
                )
        return None

    ours = [c for c in orphaned if is_800_53_shaped(c)]
    plan.other = [c for c in orphaned if not is_800_53_shaped(c)]
    unowned = set(ours)
    # Controls before their enhancements, so a placed control claims them.
    bases = [c for c in ours if parent_of(c, NIST_ANCHOR) not in unowned]
    children: dict[str, list[str]] = {}
    for control in ours:
        parent = parent_of(control, NIST_ANCHOR)
        if parent in unowned:
            children.setdefault(parent, []).append(control)
    for control in bases:
        placement = place(control)
        if placement is None:
            plan.unplaced[control] = (
                f"no owned topic anchors the {_family(control)} family, and no "
                "convergence area naming it has a topic in the registry"
            )
            plan.unplaced.update(
                (child, f"its control {control} is unplaced") for child in children.get(control, [])
            )
            continue
        plan.placements.append(replace(placement, reached=tuple(children.get(control, ()))))
    return plan


def add_anchors(text: str, additions: dict[str, list[str]]) -> str:
    """`text` with each topic's `nist_controls` list extended by `additions`.

    The edit is made in the text, so comments, order and quoting stay as the
    person wrote them; CRLF line endings come back as LF. It reads the list's
    own position from the YAML, needs a block list (`- AC-1` per line) with at
    least one entry, and then reads the result back: a registry whose topics
    differ from the old ones in anything but the anchors added is refused
    whole.
    """
    return edit_anchors(text, additions, {})


def _plain(control: str) -> str:
    """`control` as a list item YAML reads back as that string: plain where it
    does (`AC-1`), else single-quoted (`'164.510'`, which plain is a number)."""
    import yaml

    try:
        if yaml.safe_load(control) == control:
            return control
    except yaml.YAMLError:
        pass
    return "'" + control.replace("'", "''") + "'"


def edit_anchors(text: str, additions: dict[str, list[str]], removals: dict[str, list[str]]) -> str:
    """`text` with each topic's `nist_controls` list less its `removals` and
    then extended by its `additions` (1028; `add_anchors` is the additions
    alone).

    Made in the text as `add_anchors` is. A removal deletes the line of each
    entry that names the id, in its canonical spelling (`ac-3` is `AC-3`),
    and needs that entry on a line of its own; an id the topic doesn't anchor
    is refused, and so is a removal that would leave the topic with no
    anchor. An added id is written plain where YAML reads it back as itself,
    else quoted. The result is read back like `add_anchors`'s: refused whole
    when the topics differ in anything but the anchors changed.
    """
    import yaml

    from policyforge.topics.anchoring import canonical_anchor

    def same(value) -> str:
        return canonical_anchor(str(value).strip())

    text = text.replace("\r\n", "\n")
    root = yaml.compose(text)
    topics_node = None
    if isinstance(root, yaml.MappingNode):
        topics_node = next((v for k, v in root.value if k.value == "topics"), None)
    if not isinstance(topics_node, yaml.SequenceNode):
        raise FillError("the registry has no `topics:` list to add anchors to")
    lines = text.split("\n")
    inserts: dict[int, list[str]] = {}
    deleted: set[int] = set()
    found = set()
    for item in topics_node.value:
        if not isinstance(item, yaml.MappingNode):
            continue
        fields = {k.value: v for k, v in item.value}
        name = getattr(fields.get("name"), "value", None)
        if name not in additions and name not in removals:
            continue
        found.add(name)
        seq = fields.get("nist_controls")
        if not isinstance(seq, yaml.SequenceNode) or seq.flow_style or not seq.value:
            raise FillError(
                f"{name}'s nist_controls isn't a block list with an anchor in it; write "
                "its anchors one per line (`- AC-1`) and run again"
            )
        first, last = seq.value[0], seq.value[-1]
        prefix = lines[first.start_mark.line][: first.start_mark.column]
        if prefix.strip() != "-" or last.end_mark.line != last.start_mark.line:
            raise FillError(
                f"{name}'s nist_controls isn't written one anchor per line (`- AC-1`); "
                "write it that way and run again"
            )
        gone = {same(control) for control in removals.get(name, ())}
        for wanted in sorted(gone):
            entries = [e for e in seq.value if same(e.value) == wanted]
            if not entries:
                raise FillError(f"{name} doesn't anchor {wanted}")
            for entry in entries:
                line = lines[entry.start_mark.line]
                if (
                    line[: entry.start_mark.column].strip() != "-"
                    or entry.end_mark.line != entry.start_mark.line
                    or line[entry.end_mark.column :].strip()[:1] not in ("", "#")
                ):
                    raise FillError(
                        f"{name}'s {wanted} isn't on a line of its own (`- {wanted}`); "
                        "write it that way and run again"
                    )
                deleted.add(entry.start_mark.line)
        if not additions.get(name) and all(same(e.value) in gone for e in seq.value):
            raise FillError(f"removing {', '.join(sorted(gone))} would leave {name} no anchor")
        if additions.get(name):
            inserts[last.end_mark.line] = [prefix + _plain(c) for c in additions[name]]
    missing = (set(additions) | set(removals)) - found
    if missing:
        raise FillError(f"no topic named {', '.join(sorted(missing))} in the registry")
    out = []
    for index, line in enumerate(lines):
        if index not in deleted:
            out.append(line)
        out.extend(inserts.get(index, ()))
    result = "\n".join(out)

    expected = copy.deepcopy(yaml.safe_load(text))
    for topic in expected["topics"]:
        if not isinstance(topic, dict):
            continue
        name = topic.get("name")
        if name in additions or name in removals:
            gone = {same(control) for control in removals.get(name, ())}
            kept = [c for c in topic["nist_controls"] if same(c) not in gone]
            topic["nist_controls"] = [*kept, *additions.get(name, ())]
    if yaml.safe_load(result) != expected:
        raise FillError(
            "the registry could not be edited in place without changing more than its "
            "anchors; nothing was written"
        )
    return result
