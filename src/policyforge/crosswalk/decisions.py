"""A reviewer's decisions on an overlay, written in a file (`crosswalk review --decisions`).

Every change a reviewer can make to the organization's own overlay is an
entry here: `accept` or `reject` a pair, `add` a pair nobody proposed, or
`repoint` a pair to another control. A file is checked whole before any of
it is applied, so it is applied whole or not at all.

**A decided row is re-decided only on request (930).** An entry naming a row
that needs no review (one a person decided, or one the source published and
nobody flagged) is skipped unless the caller passes `re_decide`. Then the
row's earlier decision is kept on it under `superseded`, oldest first, and
the new one is signed. Withdrawing an accepted pair is `reject` under
`re_decide`. Nothing that reads `status` or `relationship` reads
`superseded`.

**A pair a person adds is ours, never the source's (955).** It is written
with `sources: [person]` and `proposed_by: {person: <who>}`, accepted and
signed. A `repoint` is that, plus the old row rejected, in one step. A row
the source published keeps its `sources` and `proposed_by`: it is never
re-pointed in place.

**A requirement the overlay does not list yet** keeps the catalog's own
mapping, and listing it replaces that mapping with its accepted rows
(`apply_overlays`). So before anything is decided there, its published pairs
are written as accepted `sources: [published]` rows, as `crosswalk seed`
writes them. Without that, adding one pair would silently drop the rest.

`load_decisions` reads and checks; `apply_decisions` changes the overlay it
is given and returns what it changed. A caller that wants a plan and no
write passes a copy (`copy.deepcopy`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from policyforge.crosswalk.overlay import (
    ACCEPTED,
    REJECTED,
    RELATIONSHIPS,
    MappingRow,
    Overlay,
    OverlayError,
    printable,
)

ACCEPT = "accept"
REJECT = "reject"
ADD = "add"
REPOINT = "repoint"
VERBS = (ACCEPT, REJECT, ADD, REPOINT)

#: Only for the pairs a source publishes untyped (#408); a person who adds a
#: pair is no source, so cannot state it.
SOURCE_ONLY_RELATIONSHIP = "source-untyped"

KEYS = frozenset({"requirement", "control", "decision", "relationship", "why", "to"})


class DecisionsError(OverlayError):
    """A decisions file that cannot be applied; the message names every bad entry.

    An `OverlayError`, so every surface that prints an overlay refusal as a
    message (the CLI, Zardoz's `refusal_types()`) prints this one too."""


@dataclass(frozen=True)
class Decision:
    index: int
    requirement: str
    control: str
    decision: str
    relationship: str = ""
    why: str = ""
    #: The control a `repoint` moves the pair to.
    to: str = ""


@dataclass(frozen=True)
class Change:
    """One row as a decision left it.

    `action` is `accepted`, `rejected`, `added`, or `seeded` (a published pair
    written when its requirement was first listed). `before` is the row's
    `{status, relationship}` before the change, or None for a new row.
    """

    requirement: str
    control: str
    action: str
    before: dict[str, str] | None
    after: dict[str, str]
    #: The file entry that made it (`Decision.index`); 0 for a seeded row.
    entry: int = 0
    #: True when it overturned a decided row (`re_decide`).
    redecided: bool = False


@dataclass
class Applied:
    changes: list[Change] = field(default_factory=list)
    #: (requirement, control) of entries naming a decided row without `re_decide`.
    skipped: list[tuple[str, str]] = field(default_factory=list)
    #: Entries applied: a `repoint` is one decision and two changes.
    decided: int = 0
    #: Requirements first listed by this file, with how many published pairs each got.
    listed: dict[str, int] = field(default_factory=dict)


def _load_yaml(path: Path):
    """The file's entries, every plain scalar as written, and each entry's node."""
    import yaml

    class AsWritten(yaml.SafeLoader):
        """Every plain scalar is the text as written, except YAML's null.

        Under `safe_load` an unquoted `requirement: 164.400` is the float
        164.4, and no pair has that id. Under `BaseLoader` a `why: null`, as
        `yaml.safe_dump` writes a missing reason, is the text "null" and was
        recorded as the rationale (quality, 7927). So only the null resolver
        is kept: `null`, `Null`, `NULL`, `~` and an empty value are absent,
        and a quoted `"null"` stays text."""

    AsWritten.yaml_implicit_resolvers = {
        first: [(tag, rx) for tag, rx in resolvers if tag == "tag:yaml.org,2002:null"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    try:
        # What `yaml.load` does, in two steps, so each entry's node is kept
        # for `_repeated_keys`. AsWritten is a SafeLoader, so a python tag is
        # still refused.
        loader = AsWritten(path.read_text(encoding="utf-8"))
        try:
            document = loader.get_single_node()
            raw = loader.construct_document(document) if document is not None else None
        finally:
            loader.dispose()
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise DecisionsError(f"{path}: could not read YAML ({exc}).") from exc
    if not isinstance(raw, list) or not raw:
        raise DecisionsError(f"{path}: must be a non-empty YAML list of decision entries.")
    return raw, document.value


def _repeated_keys(node) -> list[tuple[str, list[int]]]:
    """The keys a mapping node names more than once, with each one's line.

    Read from the node, because the constructed dict keeps only the last
    value of a repeated key (b5, 7981): `decision: accept` then
    `decision: reject` in one entry recorded a reject. Keys are compared
    as resolved, so a quoted `"null"` and a bare `null` differ."""
    import yaml

    if not isinstance(node, yaml.MappingNode):
        return []
    lines: dict[tuple[str, str], list[int]] = {}
    for key_node, _ in node.value:
        if isinstance(key_node, yaml.ScalarNode):
            lines.setdefault((key_node.tag, key_node.value), []).append(
                key_node.start_mark.line + 1
            )
    return [(value, at) for (_, value), at in lines.items() if len(at) > 1]


class _Rows:
    """The overlay's rows by pair, and the published pairs of requirements it does not list.

    The second are the rows a first decision on such a requirement writes
    (the module docstring says why); until then they are only looked at.
    """

    def __init__(self, overlay: Overlay, controls, controls_given: bool | None = None):
        from policyforge.crosswalk.overlay import _requirement_targets

        self.overlay = overlay
        self.controls = controls
        self.controls_given = controls_given
        self.targets = _requirement_targets(controls, overlay.framework) if controls else {}
        self._seeded: Overlay | None = None

    def load_remedy(self) -> str:
        """What to do when the overlay's framework is not among the loaded catalogs.

        A name that reads like a loaded catalog whose ids the overlay lists
        is a misnamed `framework:` line, not an unloaded catalog: loading
        more changes nothing there, so the overlay check's own refusal is
        given instead (955, eng4 at PR 960). Otherwise the remedy follows
        where the catalogs came from: `--controls` takes exactly the files
        given and never reads `program.catalogs` (quality at PR 960), so
        each path is told its own; a caller that does not say gets both."""
        from policyforge.crosswalk.overlay import _check_framework_is_loaded

        if self.controls:
            try:
                _check_framework_is_loaded(self.controls, self.overlay)
            except OverlayError as exc:
                return str(exc)
        if self.controls_given:
            return (
                "add its catalog file to --controls, which takes only the files "
                "given and does not read `program.catalogs`"
            )
        if self.controls_given is False:
            return "list it under `program.catalogs` in config/config.yaml, or pass --controls"
        return (
            "list it under `program.catalogs` in config/config.yaml, or, where "
            "--controls is given, add its catalog file there"
        )

    def published(self, requirement: str) -> list[MappingRow]:
        if requirement in self.overlay.requirements or requirement not in self.targets:
            return []
        if self._seeded is None:
            from policyforge.crosswalk.overlay import seed_overlay

            self._seeded = seed_overlay(self.controls, self.overlay.framework, self.overlay.anchor)
        return self._seeded.requirements.get(requirement, [])

    def rows(self, requirement: str) -> list[MappingRow]:
        if requirement in self.overlay.requirements:
            return self.overlay.requirements[requirement]
        return self.published(requirement)

    def find(self, requirement: str, control: str) -> MappingRow | None:
        return next((r for r in self.rows(requirement) if r.control == control), None)

    def anchor_ids(self) -> set[str]:
        from policyforge.mapping.crosswalk import normalize_framework

        ids: set[str] = set()
        for control in self.controls or []:
            if normalize_framework(control.framework) == self.overlay.anchor:
                ids.add(control.control_id)
                ids.update(e.enhancement_id for e in control.enhancements)
        return ids


def _decided(row: MappingRow) -> bool:
    """Decided: a person signed it, or the source published it and nothing flagged it."""
    return not row.needs_review


def load_decisions(
    path: Path,
    overlay: Overlay,
    *,
    controls=None,
    controls_given: bool | None = None,
    re_decide: bool = False,
) -> list[Decision]:
    """The entries of `path`, checked against `overlay`; raises naming every bad one.

    `controls` are the loaded catalogs: `add` and `repoint` need them to know
    the requirement and the control exist, and to find a requirement's
    published pairs. Without them those two verbs are refused.
    `controls_given` says whether they came from `--controls` (True) or from
    `program.catalogs` (False), so that refusal names the remedy for that
    path; None names both.
    """
    raw, nodes = _load_yaml(path)
    rows = _Rows(overlay, controls, controls_given)
    anchor_ids: set[str] | None = None
    errors: list[str] = []
    parsed: list[Decision] = []
    #: Each pair an entry decides or creates, and the entry that named it first.
    first_named: dict[tuple[str, str], int] = {}
    where = overlay.path or "the overlay"

    def claim(index: int, label: str, pair: tuple[str, str]) -> None:
        if pair in first_named:
            # Two decisions on one pair: which one stands would be the file's
            # order, not anyone's decision.
            errors.append(
                f"entry {index} ({label}): pair is already decided by entry {first_named[pair]}"
            )
        else:
            first_named[pair] = index

    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            errors.append(f"entry {index}: expected a mapping, got {type(item).__name__}")
            continue
        for key, at in _repeated_keys(nodes[index - 1]):
            # Which one stands would be the file's order, as for a pair named twice.
            errors.append(
                f"entry {index}: {key!r} is given {len(at)} times (lines {', '.join(map(str, at))})"
            )
        # repr, so a key carrying an escape is shown escaped (b5, 7981), and a
        # null key (`~:`) is named rather than failing the join.
        unknown_keys = sorted(repr(key) for key in set(item) - KEYS)
        if unknown_keys:
            errors.append(f"entry {index}: unknown key(s): {', '.join(unknown_keys)}")
        # A null is an absent value, refused below where the key is required.
        not_text = sorted(
            key
            for key in KEYS & set(item)
            if item[key] is not None and not isinstance(item[key], str)
        )
        if not_text:
            errors.append(f"entry {index}: {', '.join(not_text)} must be a single value")
            continue

        req_id = printable(item.get("requirement") or "")
        ctrl_id = printable(item.get("control") or "").upper()
        to_id = printable(item.get("to") or "").upper()
        label = f"{req_id or '?'} -> {ctrl_id or '?'}"
        raw_decision = item.get("decision")
        decision = str(raw_decision).strip() if raw_decision is not None else ""
        raw_rel = item.get("relationship")
        rel = str(raw_rel).strip() if raw_rel is not None else ""
        raw_why = item.get("why")
        why = printable(raw_why) if raw_why is not None and str(raw_why).strip() else ""

        if decision not in VERBS:
            errors.append(
                f"entry {index} ({label}): decision {raw_decision!r} must be "
                + ", ".join(repr(v) for v in VERBS[:-1])
                + f" or {VERBS[-1]!r}"
            )
        if rel and rel not in RELATIONSHIPS:
            errors.append(
                f"entry {index} ({label}): relationship {raw_rel!r} is not one of "
                f"{', '.join(RELATIONSHIPS)}"
            )
        if to_id and decision != REPOINT:
            errors.append(f"entry {index} ({label}): 'to' is for a repoint only")

        if not req_id or not ctrl_id:
            errors.append(f"entry {index} ({label}): needs both 'requirement' and 'control'")
        elif decision in (ADD, REPOINT):
            new = ctrl_id if decision == ADD else to_id
            if decision == REPOINT and not to_id:
                errors.append(f"entry {index} ({label}): a repoint needs 'to', the new control")
            if not rel:
                errors.append(f"entry {index} ({label}): {decision} needs a 'relationship'")
            elif rel == SOURCE_ONLY_RELATIONSHIP:
                errors.append(
                    f"entry {index} ({label}): {SOURCE_ONLY_RELATIONSHIP!r} is what a source "
                    "says of its own pairs; give the relationship you are stating"
                )
            if not why:
                errors.append(f"entry {index} ({label}): {decision} needs a 'why'")
            if controls is None or not rows.targets:
                errors.append(
                    f"entry {index} ({label}): {decision} needs the {overlay.framework!r} "
                    f"catalog loaded, to know the requirement; {rows.load_remedy()}"
                )
            elif req_id not in rows.targets:
                errors.append(
                    f"entry {index} ({label}): the loaded {overlay.framework!r} catalog "
                    f"does not hold {req_id}"
                )
            if decision == REPOINT:
                old = rows.find(req_id, ctrl_id)
                if old is None:
                    errors.append(f"entry {index} ({label}): pair is not in {where}")
                else:
                    claim(index, label, (req_id, ctrl_id))
                    if old.status != ACCEPTED and _decided(old):
                        # A decided reject reaches nothing: there is no
                        # mapping to move, only a new one to add.
                        errors.append(
                            f"entry {index} ({label}): the pair is {old.status}; nothing to "
                            "repoint (add the new pair instead)"
                        )
                if to_id == ctrl_id:
                    errors.append(f"entry {index} ({label}): 'to' is the control it already names")
                    new = ""
            if new:
                if anchor_ids is None:
                    anchor_ids = rows.anchor_ids()
                if not anchor_ids:
                    errors.append(
                        f"entry {index} ({label}): the {overlay.anchor} catalog is not loaded, "
                        f"so {new} cannot be checked"
                    )
                elif new not in anchor_ids:
                    errors.append(
                        f"entry {index} ({label}): {new} is not a control the "
                        f"{overlay.anchor} catalog holds"
                    )
                if rows.find(req_id, new) is not None:
                    errors.append(
                        f"entry {index} ({req_id} -> {new}): pair is already in {where} or "
                        "published for it; decide that row instead"
                    )
                claim(index, label, (req_id, new))
        else:
            row = rows.find(req_id, ctrl_id)
            if row is None:
                errors.append(f"entry {index} ({label}): pair is not in {where}")
            else:
                claim(index, label, (req_id, ctrl_id))
                if re_decide and _decided(row) and not why:
                    errors.append(
                        f"entry {index} ({label}): re-deciding a decided row needs a 'why'"
                    )

        parsed.append(Decision(index, req_id, ctrl_id, decision, rel, why, to_id))

    if errors:
        joined = "\n  ".join(errors)
        raise DecisionsError(
            f"{path}: {len(errors)} invalid decision entry(s); nothing changed:\n  {joined}"
        )
    return parsed


def _state(row: MappingRow) -> dict[str, str]:
    return {"status": row.status, "relationship": row.relationship}


def _supersede(row: MappingRow) -> None:
    """Keep the decision `row` holds on it before a new one replaces it (930)."""
    earlier: dict = _state(row)
    if row.reviewed_by:
        earlier["reviewed_by"] = dict(row.reviewed_by)
    if row.rationale:
        earlier["rationale"] = row.rationale
    row.superseded.append(earlier)


def apply_decisions(
    overlay: Overlay,
    decisions: list[Decision],
    *,
    controls=None,
    who: str,
    today: str,
    re_decide: bool = False,
) -> Applied:
    """Apply checked `decisions` to `overlay` in place; what changed, and what was skipped.

    `decisions` come from `load_decisions` on this overlay with the same
    `re_decide`. A pending row is decided exactly as the interactive review
    decides it, so the two write the same bytes.
    """
    import copy

    rows = _Rows(overlay, controls)
    applied = Applied()
    signature = {"who": who, "date": today}

    def listed(requirement: str) -> list[MappingRow]:
        if requirement not in overlay.requirements:
            seeded = [copy.deepcopy(r) for r in rows.published(requirement)]
            overlay.requirements[requirement] = seeded
            applied.listed[requirement] = len(seeded)
            for row in seeded:
                applied.changes.append(
                    Change(requirement, row.control, "seeded", None, _state(row))
                )
        return overlay.requirements[requirement]

    def decide(
        entry: int, requirement: str, row: MappingRow, verdict: str, rel: str, why: str
    ) -> None:
        before = _state(row)
        redecided = _decided(row)
        if redecided:
            _supersede(row)
        if verdict == ACCEPT:
            row.relationship = rel or row.proposed_relationship or row.relationship
        row.status = ACCEPTED if verdict == ACCEPT else REJECTED
        row.flags = []
        row.proposed_relationship = ""
        if why:
            row.rationale = why
        row.reviewed_by = dict(signature)
        action = "accepted" if verdict == ACCEPT else "rejected"
        applied.changes.append(
            Change(requirement, row.control, action, before, _state(row), entry, redecided)
        )

    def add(entry: int, requirement: str, control: str, rel: str, why: str) -> None:
        row = MappingRow(
            control=control,
            relationship=rel,
            status=ACCEPTED,
            sources=["person"],
            rationale=why,
            proposed_by={"person": who},
            reviewed_by=dict(signature),
        )
        listed(requirement).append(row)
        applied.changes.append(Change(requirement, control, "added", None, _state(row), entry))

    for entry in decisions:
        if entry.decision == ADD:
            add(entry.index, entry.requirement, entry.control, entry.relationship, entry.why)
            applied.decided += 1
            continue
        row = rows.find(entry.requirement, entry.control)
        if row is None:
            raise DecisionsError(
                f"entry {entry.index}: {entry.requirement} -> {entry.control} is not in the "
                "overlay; check it with load_decisions first"
            )
        if _decided(row) and not re_decide:
            applied.skipped.append((entry.requirement, entry.control))
            continue
        # The row as listed, so a published pair of an unlisted requirement is
        # decided on the overlay, not on the look-up copy.
        row = next(r for r in listed(entry.requirement) if r.control == entry.control)
        if entry.decision == REPOINT:
            decide(entry.index, entry.requirement, row, REJECT, "", entry.why)
            add(entry.index, entry.requirement, entry.to, entry.relationship, entry.why)
        else:
            decide(
                entry.index, entry.requirement, row, entry.decision, entry.relationship, entry.why
            )
        applied.decided += 1
    return applied
