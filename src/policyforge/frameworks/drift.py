"""What a framework update actually changed, and what it costs you.

A catalog bumps version and the honest question is not "what is different"
— a diff answers that and is unreadable — but **"what do I have to go and
look at?"**. Rev 5.1.1 to 5.2.0 touches a few dozen controls out of a
thousand. Somewhere behind those sits a handful of your topics, a smaller
handful of your published documents, and possibly a parameter you decided on
the strength of wording that has since moved. Everything else is unaffected
and should stay unread.

Without that scoping the two available responses are both wrong. Re-generate
the whole document set, and you throw away every hand edit and every review
that ever happened to it. Change nothing, and the documents quietly stop
matching the catalog they cite. What makes the difference is a blast radius
you can trust, which is why this walks all the way through to *documents*
rather than stopping at control identifiers.

The workflow it is built for is the repo-backed one. `etl-oscal` overwrites
the catalog in place; git still holds the version you had. So the default
comparison is the working copy against the committed one, and "slurp up the
update" is two commands with a report in between:

    policyforge etl-oscal
    policyforge drift --controls data/frameworks/nist-800-53-r5/controls.json

**Not every change is worth reading.** A reworded discussion paragraph is
not a new obligation, so changes are separated by what they touch: the
control statement is the requirement and warrants review, while discussion,
title and related-control edits are noted and kept out of the way. Treating
them alike is how a drift report becomes something people skim past.
"""

from __future__ import annotations

import difflib
import re
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path

ADDED = "added"
REMOVED = "removed"
CHANGED = "changed"

#: Fields whose change alters what the organization must *do*. Everything
#: else is editorial: worth recording, not worth re-opening a document over.
#: `description` is an enhancement's requirement text (#369); `statement` and
#: `level` are a nested requirement's (#442).
#:
#: **`mappings` is not one of them, nor editorial (product's ruling on 610).**
#: A mapping says which other catalog's control a requirement corresponds to,
#: not what it requires, so a change to the mappings alone reaches no topic.
#: But the mappings are the crosswalk a later change reaches documents
#: through, so it is a third class: reported on its own line, and failing
#: `--fail-on-change`.
SUBSTANTIVE_FIELDS = (
    "control_statement",
    "description",
    "statement",
    "baseline",
    "enhancements",
    "parameters",
    "level",
    "level_kind",
    "additional_requirements",
)

#: **Every field the catalog schema carries, at every level, and what drift
#: does with it.** 442's invariant was that everything a document can cite or
#: synthesis reads is compared, and nothing else. product's ruling at PR 972
#: (`--fail-on-any-change`: any parsed-catalog difference is red) widens it:
#: every field is compared except the keys, the version stamp and the source
#: address (`UNCOMPARED`), and a field nothing downstream reads is editorial.
#: A field added to the schema is compared by default (`_other_fields`). A field is compared under
#: the report name given, or not compared for the reason given.
#: `tests/test_drift_nested_requirements.py` fails on a schema field missing
#: here, and changes each field to check the classification holds.
COMPARED = "compared"
NOT_COMPARED = "not compared"
FIELDS: dict[str, dict[str, tuple[str, str]]] = {
    "Control": {
        "control_id": (NOT_COMPARED, "the key: a change is a removal and an addition"),
        "title": (COMPARED, "title"),
        "framework": (COMPARED, "framework"),
        "framework_version": (
            NOT_COMPARED,
            "the version the diff is between: read (documents, zardoz) but it changes on "
            "every control at every update, and the report carries both versions",
        ),
        "family": (COMPARED, "family"),  # ssp/narrative.py puts it in the prompt
        "family_abbr": (COMPARED, "family_abbr"),
        "baseline": (COMPARED, "baseline"),
        "control_statement": (COMPARED, "control_statement"),
        "discussion": (COMPARED, "discussion"),
        "enhancements": (COMPARED, "enhancements"),
        "related_controls": (COMPARED, "related_controls"),
        "source_crosswalk": (COMPARED, "mappings"),
        "source_path": (NOT_COMPARED, "where the row came from, not what it requires"),
        "parameter_values": (COMPARED, "parameters"),
        "additional_requirements": (COMPARED, "additional_requirements"),
        "objective_id": (COMPARED, "objective_id"),
        "objective_title": (COMPARED, "objective_title"),
        "objective_statement": (COMPARED, "objective_statement"),
        "factor_type": (COMPARED, "factor_type"),
        "requirements": (COMPARED, "each requirement under its own id"),
    },
    "ControlEnhancement": {
        "enhancement_id": (NOT_COMPARED, "the key: a change is a removal and an addition"),
        "title": (COMPARED, "title"),
        "baseline": (COMPARED, "baseline"),
        "description": (COMPARED, "description"),
        "parameter_values": (COMPARED, "parameters"),
        "additional_requirements": (COMPARED, "additional_requirements"),
        "source_crosswalk": (COMPARED, "mappings"),
    },
    "Requirement": {
        "requirement_id": (NOT_COMPARED, "the key: a change is a removal and an addition"),
        "level": (COMPARED, "level"),
        "statement": (COMPARED, "statement"),
        "level_kind": (COMPARED, "level_kind"),
        "organizational_factors": (COMPARED, "organizational_factors"),
        "system_factors": (COMPARED, "system_factors"),
        "regulatory_factors": (COMPARED, "regulatory_factors"),
        "mappings": (COMPARED, "mappings"),
    },
}


#: The fields no diff compares: each row's key (a changed key is a removal and
#: an addition), the version the diff is between (it changes on every row at
#: every update, and the report carries both versions), and where the row came
#: from (a new edition's address, not what the row says).
UNCOMPARED = frozenset(
    {"control_id", "enhancement_id", "requirement_id", "framework_version", "source_path"}
)

#: The fields each level compares by its own rule, above. Every other field
#: but `UNCOMPARED` goes to `_other_fields`.
_OWN_RULE = {
    "Control": frozenset(
        {
            "control_statement",
            "baseline",
            "enhancements",
            "parameter_values",
            "discussion",
            "title",
            "related_controls",
            "family",
            "source_crosswalk",
            "additional_requirements",
            "requirements",
        }
    ),
    "ControlEnhancement": frozenset(
        {
            "description",
            "baseline",
            "parameter_values",
            "title",
            "source_crosswalk",
            "additional_requirements",
        }
    ),
    "Requirement": frozenset({"statement", "level", "level_kind", "mappings"}),
}


#: The first line of a report whose every change is editorial (product's
#: condition at PR 972, 972/14455).
EDITORIAL_ONLY = "Editorial only: no obligation, mapping or parameter changed."


def _normalize(text: str) -> str:
    """Collapse whitespace so a reflow does not read as a rewrite."""
    return " ".join((text or "").split())


def _plain(value):
    """A field's value as compared by `_other_fields`: whitespace collapsed,
    a list as a sorted tuple and a mapping as sorted pairs, so order and
    reflow are not changes, as they are not for related controls."""
    if value is None:
        return ""
    if isinstance(value, str):
        return _normalize(value)
    if isinstance(value, (list, tuple, set)):
        return tuple(sorted((_plain(v) for v in value), key=repr))
    if isinstance(value, dict):
        return tuple(sorted((str(k), _plain(v)) for k, v in value.items()))
    return value


def _other_fields(level: str, a, b, fields: list[str]) -> None:
    """Every field of `a` and `b` that no rule above compares and that is not
    `UNCOMPARED`, compared by `_plain` and reported under its own name.
    Appends each changed one to `fields`."""
    import dataclasses

    for each in dataclasses.fields(a):
        name = each.name
        if name in UNCOMPARED or name in _OWN_RULE[level]:
            continue
        if _plain(getattr(a, name, None)) != _plain(getattr(b, name, None)):
            fields.append(name)


@dataclass
class ControlChange:
    """One control that arrived, left, or is not what it was."""

    control_id: str
    kind: str
    title: str = ""
    level: str = ""
    #: Which fields differ. Named rather than summarized so a reader can
    #: decide whether this one matters to them.
    fields: list[str] = field(default_factory=list)
    #: A few lines of the statement diff, for changes to the requirement.
    detail: str = ""

    @property
    def substantive(self) -> bool:
        """Whether this changes what the organization has to do."""
        if self.kind in (ADDED, REMOVED):
            return True
        return any(f in SUBSTANTIVE_FIELDS for f in self.fields)

    @property
    def mapping_only(self) -> bool:
        """Whether the mappings moved and nothing the organization must do did."""
        return "mappings" in self.fields and not self.substantive


@dataclass
class Impact:
    """What a changed control reaches."""

    control_id: str
    topics: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    #: The subset of `documents` reached only by the shape of an 800-53 id
    #: in a citation that did not resolve (80's ruling on #418), printed as
    #: such so the citation gets fixed where it is written.
    by_shape: list[str] = field(default_factory=list)
    parameters: list[str] = field(default_factory=list)

    @property
    def reaches_anything(self) -> bool:
        return bool(self.topics or self.documents or self.parameters)


def _statement_diff(old: str, new: str, *, context: int = 1) -> str:
    """The changed lines of a statement, not the whole thing."""
    diff = difflib.unified_diff(
        (old or "").splitlines(),
        (new or "").splitlines(),
        lineterm="",
        n=context,
    )
    body = [line for line in diff if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    shown = body[:6]
    if len(body) > 6:
        shown.append(f"    ... {len(body) - 6} more changed line(s)")
    return "\n".join(f"    {line}" for line in shown)


def _enhancement_ids(control) -> set[str]:
    return {e.enhancement_id for e in getattr(control, "enhancements", [])}


def _parameters_of(control) -> set[str]:
    from policyforge.parameters.ledger import extract_parameters

    return {p.key for p in extract_parameters([control])}


def diff_catalogs(old_controls, new_controls) -> list[ControlChange]:
    """Compare two loads of the same framework."""
    old_by_id = {c.control_id: c for c in old_controls}
    new_by_id = {c.control_id: c for c in new_controls}
    changes: list[ControlChange] = []

    for control_id in sorted(set(new_by_id) - set(old_by_id)):
        control = new_by_id[control_id]
        changes.append(ControlChange(control_id=control_id, kind=ADDED, title=control.title))

    for control_id in sorted(set(old_by_id) - set(new_by_id)):
        control = old_by_id[control_id]
        changes.append(ControlChange(control_id=control_id, kind=REMOVED, title=control.title))

    for control_id in sorted(set(old_by_id) & set(new_by_id)):
        old, new = old_by_id[control_id], new_by_id[control_id]
        fields: list[str] = []
        detail = ""

        if _normalize(old.control_statement) != _normalize(new.control_statement):
            fields.append("control_statement")
            detail = _statement_diff(old.control_statement, new.control_statement)
        if (old.baseline or "") != (new.baseline or ""):
            fields.append("baseline")
            detail = detail or f"    baseline: {old.baseline or 'none'} -> {new.baseline or 'none'}"
        if _enhancement_ids(old) != _enhancement_ids(new):
            fields.append("enhancements")
        if _parameters_of(old) != _parameters_of(new):
            fields.append("parameters")
        if _normalize(old.discussion) != _normalize(new.discussion):
            fields.append("discussion")
        if (old.title or "") != (new.title or ""):
            fields.append("title")
        if sorted(old.related_controls) != sorted(new.related_controls):
            fields.append("related_controls")
        if _normalize(old.family or "") != _normalize(new.family or ""):
            fields.append("family")
        _other_fields("Control", old, new, fields)
        mapped = _carried_changes(old, new, fields)
        detail = f"{detail}\n{mapped}".strip() if detail and mapped else detail or mapped

        if fields:
            changes.append(
                ControlChange(
                    control_id=control_id,
                    kind=CHANGED,
                    title=new.title,
                    fields=fields,
                    detail=detail,
                )
            )
        changes.extend(_enhancement_changes(old, new))
        changes.extend(_requirement_changes(old, new))

    return changes


def _enhancement_changes(old, new) -> list[ControlChange]:
    """Each enhancement of a control present in both loads that arrived, left,
    or is not what it was, under the ENHANCEMENT's own id (#369).

    **Compared this used to be by id alone**, so a reworded enhancement was
    never reported: measured on the shipped catalogs, 0 changes for 1,573
    enhancements across 8 catalogs, including every 800-53 enhancement, AI
    RMF subcategory and HIPAA implementation specification. The id a user
    cites, and the id impact has to reach (#339), is the enhancement's; the
    parent keeps `fields=["enhancements"]` for an add or remove, as a pointer
    (80's ruling on #369).

    **Fields compared** (named so a later narrowing is visible): the
    `description` (the requirement's text) and `title`, whitespace-normalized
    as `control_statement` is; the `baseline` (HIPAA's Required/Addressable);
    and the parameter ids. Since 442, also its mappings, additional
    requirements and parameter values (`_carried_changes`), as at the control
    level; every field's handling is in `FIELDS`.
    """
    old_by_id = {e.enhancement_id: e for e in getattr(old, "enhancements", [])}
    new_by_id = {e.enhancement_id: e for e in getattr(new, "enhancements", [])}
    found: list[ControlChange] = []
    for eid in sorted(set(new_by_id) - set(old_by_id)):
        found.append(ControlChange(control_id=eid, kind=ADDED, title=new_by_id[eid].title))
    for eid in sorted(set(old_by_id) - set(new_by_id)):
        found.append(ControlChange(control_id=eid, kind=REMOVED, title=old_by_id[eid].title))
    for eid in sorted(set(old_by_id) & set(new_by_id)):
        a, b = old_by_id[eid], new_by_id[eid]
        fields: list[str] = []
        detail = ""
        if _normalize(a.description) != _normalize(b.description):
            fields.append("description")
            detail = _statement_diff(a.description, b.description)
        if (a.baseline or "") != (b.baseline or ""):
            fields.append("baseline")
            detail = detail or f"    baseline: {a.baseline or 'none'} -> {b.baseline or 'none'}"
        if set(a.parameter_values or {}) != set(b.parameter_values or {}):
            fields.append("parameters")
        if _normalize(a.title) != _normalize(b.title):
            fields.append("title")
        _other_fields("ControlEnhancement", a, b, fields)
        mapped = _carried_changes(a, b, fields)
        detail = f"{detail}\n{mapped}".strip() if detail and mapped else detail or mapped
        if fields:
            found.append(
                ControlChange(
                    control_id=eid, kind=CHANGED, title=b.title, fields=fields, detail=detail
                )
            )
    return found


def _normalize_mappings(mappings: dict[str, list[str]] | None) -> dict[str, tuple[str, ...]]:
    """Normalize mappings for comparison so order and whitespace don't report."""
    if not mappings:
        return {}
    normalized: dict[str, tuple[str, ...]] = {}
    for source, ids in mappings.items():
        clean_source = " ".join(source.split())
        clean_ids = tuple(sorted({" ".join(i.split()) for i in ids if i and i.strip()}))
        if clean_ids:
            normalized[clean_source] = clean_ids
    return normalized


def _mappings_diff(old_m: dict[str, list[str]] | None, new_m: dict[str, list[str]] | None) -> str:
    """A short summary of mappings added and removed."""
    old_norm = _normalize_mappings(old_m)
    new_norm = _normalize_mappings(new_m)
    lines: list[str] = []
    for source in sorted(set(old_norm) | set(new_norm)):
        o = set(old_norm.get(source, ()))
        n = set(new_norm.get(source, ()))
        if o != n:
            parts = []
            added = sorted(n - o)
            removed = sorted(o - n)
            if added:
                parts.append(f"+{', '.join(added)}")
            if removed:
                parts.append(f"-{', '.join(removed)}")
            lines.append(f"    mappings: {source} ({'; '.join(parts)})")
    return "\n".join(lines)


def _crosswalk_ids(crosswalk: dict | None) -> dict[str, frozenset[str]]:
    """A control's or enhancement's `source_crosswalk` ({source: "AC-2, AC-3"})
    as {source: the set of ids}: order, spacing and the separator don't count
    (b5 on PR 457), as they don't for a requirement's `mappings`."""
    found: dict[str, frozenset[str]] = {}
    for source, written in (crosswalk or {}).items():
        ids = frozenset(" ".join(part.split()) for part in re.split(r"[,;]", str(written)))
        ids = ids - {""}
        if ids:
            found[" ".join(str(source).split())] = ids
    return found


def _carried_changes(a, b, fields: list[str]) -> str:
    """What a control and an enhancement both carry that drift didn't compare
    before 442: their authoritative-source mappings, their additional
    requirements, and their parameter values (only the parameter ids were
    compared). Appends each changed field's report name to `fields`, and
    returns a detail line for the mappings."""
    detail = ""
    old_map, new_map = _crosswalk_ids(a.source_crosswalk), _crosswalk_ids(b.source_crosswalk)
    if old_map != new_map:
        fields.append("mappings")
        detail = "\n".join(
            f"    mappings: {source}: {', '.join(sorted(old_map.get(source, ()))) or 'none'} -> "
            f"{', '.join(sorted(new_map.get(source, ()))) or 'none'}"
            for source in sorted(set(old_map) | set(new_map))
            if old_map.get(source) != new_map.get(source)
        )
    if _normalize(a.additional_requirements or "") != _normalize(b.additional_requirements or ""):
        fields.append("additional_requirements")
    old_values = {k: _normalize(str(v)) for k, v in (a.parameter_values or {}).items()}
    new_values = {k: _normalize(str(v)) for k, v in (b.parameter_values or {}).items()}
    if old_values != new_values and "parameters" not in fields:
        fields.append("parameters")
    return detail


def _requirement_changes(old, new) -> list[ControlChange]:
    """Each requirement of a control present in both loads that arrived, left,
    or is not what it was, under the requirement's own id (#442).

    Derives levels from catalog structure (control.requirements) rather than
    any framework special casing. Compares statement (text diff), level (level
    moves), and authoritative-source mappings.
    """
    old_by_id = {r.requirement_id: r for r in getattr(old, "requirements", [])}
    new_by_id = {r.requirement_id: r for r in getattr(new, "requirements", [])}
    found: list[ControlChange] = []
    for rid in sorted(set(new_by_id) - set(old_by_id)):
        req = new_by_id[rid]
        found.append(
            ControlChange(
                control_id=rid,
                kind=ADDED,
                title=req.level or "",
                level=req.level or "",
            )
        )
    for rid in sorted(set(old_by_id) - set(new_by_id)):
        req = old_by_id[rid]
        found.append(
            ControlChange(
                control_id=rid,
                kind=REMOVED,
                title=req.level or "",
                level=req.level or "",
            )
        )
    for rid in sorted(set(old_by_id) & set(new_by_id)):
        a, b = old_by_id[rid], new_by_id[rid]
        fields: list[str] = []
        detail = ""
        if _normalize(a.statement) != _normalize(b.statement):
            fields.append("statement")
            detail = _statement_diff(a.statement, b.statement)
        if _normalize(a.level) != _normalize(b.level):
            fields.append("level")
            level_diff = f"    level: {a.level or 'none'} -> {b.level or 'none'}"
            detail = f"{detail}\n{level_diff}".strip() if detail else level_diff
        if (a.level_kind or "") != (b.level_kind or ""):
            fields.append("level_kind")
        if _normalize_mappings(a.mappings) != _normalize_mappings(b.mappings):
            fields.append("mappings")
            map_diff = _mappings_diff(a.mappings, b.mappings)
            detail = f"{detail}\n{map_diff}".strip() if detail else map_diff
        _other_fields("Requirement", a, b, fields)
        if fields:
            found.append(
                ControlChange(
                    control_id=rid,
                    kind=CHANGED,
                    title=b.level or "",
                    level=b.level or "",
                    fields=fields,
                    detail=detail,
                )
            )
    return found


def _whole_family(control_id: str) -> str:
    """An 800-53 id's two-letter family (`AC` for `AC-2(3)`), the unit a
    source's family link names (#448)."""
    return control_id.split("-", 1)[0].strip().upper()


#: How a document was reached: through a citation that resolved, or only by
#: the shape of an 800-53 id in one that did not (80's ruling on #418).
RESOLVED = "resolved"
BY_SHAPE = "by id shape"


def documents_citing(
    controls: set[str],
    root: Path,
    *,
    framework: str = "",
    catalog_ids=(),
    crosswalk=None,
    catalogs=None,
    families=None,
    family_links=None,
) -> dict[str, list[str]]:
    """Control id -> the documents whose source tags cite its family.

    `documents_reached` without saying how; see it for the rule.
    """
    reached = documents_reached(
        controls,
        root,
        framework=framework,
        catalog_ids=catalog_ids,
        crosswalk=crosswalk,
        catalogs=catalogs,
        families=families,
        family_links=family_links,
    )
    return {changed: sorted(paths) for changed, paths in reached.items()}


def documents_reached(
    controls: set[str],
    root: Path,
    *,
    framework: str = "",
    catalog_ids=(),
    crosswalk=None,
    catalogs: dict[str, set[str]] | None = None,
    families: dict[str, dict[str, str]] | None = None,
    family_links: dict[str, dict[str, frozenset[str]]] | None = None,
) -> dict[str, dict[str, str]]:
    """Control id -> {document: how it was reached, `RESOLVED` or `BY_SHAPE`}.

    **Through a family link, both ways** (80's ruling on #448, #377's hub
    rule being symmetric): `family_links` (`declared_family_links`) says a
    catalog's id stands for a whole 800-53 family (CSF 2.0's `GV.OC-03 ->
    PT`). A change to any control in that family reaches a document citing
    the id, and a change to the id reaches a document citing any control in
    the family. It never makes two 800-53 controls of one family reach each
    other: that stays #377's control-level rule.

    Walks the content tree rather than the corpus, because the question is
    which *files you maintain* need re-reading, and those are the ones under
    review in a pull request.

    **Document reach, the broader of the two breadths** (`topics.anchoring`,
    80's ruling on #377): a change reaches every document citing the same
    family **in the change's own framework**. A document citing AC-2(3) is
    reached by a change to AC-2(1), because a reader re-checking one part
    of AC-2 has to re-check the control; `Govern 1.3` reaches `Govern 1`
    and every `Govern 1.x`; a Playbook action reaches Playbook citations of
    its subcategory and never the Core's. Missing a document is the
    dangerous direction, so this reaches wider than topic ownership does.

    **Across catalogs, through the 800-53 hub** (80's ruling (ii) on #377):
    every citation stands for 800-53 families, its own if it cites 800-53,
    otherwise those the loaded crosswalk maps it to in full, and a change
    reaches a document whose citation shares one with it. `crosswalk` is
    `build_crosswalk` over the catalogs actually loaded.

    **Each citation is resolved before it is matched** (80's ruling on
    #418), because a citation `check` accepts is one a document really
    writes, and 1d measured four that the first version dropped in silence:

    - a framework-name variant (`[NIST SP 800-53 AC-2(3)]`, `[NIST 800-53
      Rev 5 AC-2(3)]`): the words the tag splitter left on the id are taken
      back into the name, longest first, while the rest still resolves;
    - a statement part (`AC-6(1)(a)`): trailing parts come off until the
      catalog has the id;
    - an id a catalog does not carry, in a catalog whose crosswalk maps
      every id to 800-53's same id (FedRAMP, ARC-AMPE, derived from the
      data, never listed): 800-53's own, as (B) reaches them;
    - an abbreviation naming two loaded catalogs (`NIST`): each of them
      through which this change reaches the cited id.

    **What still does not resolve is reached by 800-53 id shape, for
    documents only, and says so.** Every 800-53-shaped id in its text
    counts by its 800-53 family, the way every document was reached before
    #377, and the document is marked `BY_SHAPE` so drift prints it as
    reached by shape: partial success is allowed only when it is loud, and
    the citation is then fixed where it is written. Topic reach never uses
    this; ownership is not inferred from a shape.

    `catalogs` is `{catalog key: every id it has}` for the catalogs loaded,
    which is what "the catalog has the id" is asked of. Without it only the
    diffed catalog's ids and the crosswalk's are known.
    """
    from policyforge.content.tree import load_content_tree
    from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework
    from policyforge.topics.anchoring import (
        enclosing,
        family_of,
        hubs,
        is_800_53_shaped,
        regulatory_families,
        reverse_index,
        shaped_ids,
    )
    from policyforge.topics.satisfies import (
        CatalogScope,
        named_catalogs,
        parse_citations,
        resolve_framework,
    )

    found: dict[str, dict[str, str]] = {}
    key = normalize_framework(framework) if framework else ""
    if not root.exists() or not key:
        return found
    reverse = reverse_index(crosswalk)
    # The catalogs a citation may name, and the ids each is known to have.
    index: dict[str, set[str]] = {k: set(v) for k, v in (catalogs or {}).items()}
    index.setdefault(key, set()).update(catalog_ids, controls)
    index.setdefault(NIST_ANCHOR, set()).update(crosswalk or {})
    for catalog, requirement_id in reverse:
        index.setdefault(catalog, set()).add(requirement_id)
    identity = {
        catalog
        for catalog in {c for c, _ in reverse}
        if catalog != NIST_ANCHOR
        and all(ids == {rid} for (c, rid), ids in reverse.items() if c == catalog)
    }

    declared = families or {}

    def fam(requirement_id: str, catalog: str) -> set[str]:
        """Its families: by the catalog's declared unit where it declares
        one (a regulatory catalog, 80's ruling on #423), else its grammar."""
        if catalog in declared:
            return regulatory_families(requirement_id, declared[catalog])
        return {family_of(requirement_id, catalog)}

    own: dict[str, set[str]] = {}
    hub: dict[str, set[str]] = {}
    links = family_links or {}
    # By 800-53 family (`AC`): changed 800-53 controls, for citations of a
    # linked id; and changed linked ids, for citations of 800-53 controls.
    in_linked_family: dict[str, set[str]] = {}
    linked_to_family: dict[str, set[str]] = {}
    for changed in controls:
        for family in fam(changed, key):
            own.setdefault(family, set()).add(changed)
        for family in hubs(changed, framework, reverse):
            hub.setdefault(family, set()).add(changed)
        if key == NIST_ANCHOR or key in identity:
            in_linked_family.setdefault(_whole_family(changed), set()).add(changed)
        for whole in links.get(key, {}).get(changed, ()):
            linked_to_family.setdefault(whole, set()).add(changed)

    def known(catalog: str, requirement_id: str) -> bool:
        # A standard cited by its paragraph is not "known" here and needs not
        # be: it falls to the name-as-written reading below, and `reached`
        # resolves it through `fam` (an arm on #423 showed no input tells
        # the two apart).
        return requirement_id in index.get(catalog, ())

    def reached(cited: str, requirement_id: str) -> set[str]:
        hit = set()
        if cited == key:
            for family in fam(requirement_id, cited):
                hit |= own.get(family, set())
        # A cited ancestor has no crosswalk of its own: its standards do.
        stands_for = {requirement_id} | (fam(requirement_id, cited) if cited in declared else set())
        hub_families = set().union(*(hubs(i, cited, reverse) for i in stands_for))
        if not hub_families and cited in identity:
            hub_families = {family_of(requirement_id, NIST_ANCHOR)}
        for family in hub_families:
            hit |= hub.get(family, set())
        # Family links, both ways (#448).
        if cited == NIST_ANCHOR or cited in identity:
            hit |= linked_to_family.get(_whole_family(requirement_id), set())
        for whole in links.get(cited, {}).get(requirement_id, ()):
            hit |= in_linked_family.get(whole, set())
        return hit

    def resolutions(written: str, requirement_id: str) -> list[tuple[str, str]]:
        """(catalog, id) readings of one citation that name a loaded catalog."""
        tokens = requirement_id.split()
        # Longest name first: `NIST 800-53 Rev 5 AC-2(3)` arrives as
        # ("NIST 800-53", "Rev 5 AC-2(3)"), and "Rev" alone would leave "5".
        for taken in range(len(tokens) - 1, -1, -1):
            name = " ".join([written, *tokens[:taken]])
            rest = " ".join(tokens[taken:])
            cited = resolve_framework(name, index) or (
                normalize_framework(name) if normalize_framework(name) in index else ""
            )
            candidates = named_catalogs(name, index) or (
                [cited]
                if cited
                else [c for c, ids in index.items() if resolve_framework(name, {c: ids}) == c]
            )
            readings = [
                (c, enclosing(rest, lambda r, c=c: known(c, r)))
                for c in candidates
                if known(c, enclosing(rest, lambda r, c=c: known(c, r)))
                or (c in identity and is_800_53_shaped(rest))
            ]
            if readings:
                return readings
        # Nothing the catalogs have: the name as written, if it names one.
        cited = resolve_framework(written, index)
        return [(cited, requirement_id)] if cited else []

    # A range's members resolve as each would cited alone (80's 6185 on
    # PR 437): in these ids, through the declared families.
    scope = CatalogScope(index, frozenset(), declared, "drift")
    documents, _ = load_content_tree(root)
    for document in documents:
        # A Procedure's citations are in its frontmatter (536), read back by
        # the one reader `check` and `satisfies` use.
        for written, requirement_id, _, _ in parse_citations(
            document.cited_body, [framework], index, scope
        ):
            readings = resolutions(written, requirement_id)
            hits = set()
            for cited, rid in readings:
                hits |= reached(cited, rid)
            how = RESOLVED
            if not hits and not any(known(c, r) for c, r in readings):
                # Unresolved: 800-53 shape, documents only, marked.
                for shaped in shaped_ids(f"{written} {requirement_id}"):
                    hits |= hub.get(family_of(shaped, NIST_ANCHOR), set())
                    if key == NIST_ANCHOR:
                        hits |= own.get(family_of(shaped, NIST_ANCHOR), set())
                how = BY_SHAPE
            for changed in hits:
                paths = found.setdefault(changed, {})
                if paths.get(document.relative_path) != RESOLVED:
                    paths[document.relative_path] = how
    return found


def assess_impact(
    changes,
    *,
    topics=(),
    content_root=None,
    decisions=None,
    framework: str = "",
    catalog_ids=(),
    crosswalk=None,
    catalogs=None,
    families=None,
    family_links=None,
) -> dict[str, Impact]:
    """Work out what each changed control reaches.

    `framework` is the catalog the changes are in. Topic reach is the one
    rule, `topics.anchoring.topic_keys` (#377): the change's own catalog's
    parent for one topics anchor, and through `crosswalk` for any other, so
    a Playbook change reaches no topic and an 800-171 change reaches the
    topics owning the 800-53 controls NIST maps it to.
    """
    from policyforge.topics.anchoring import topic_keys

    changed_ids = {c.control_id for c in changes}
    impacts = {control_id: Impact(control_id=control_id) for control_id in changed_ids}

    for topic in topics or ():
        # Anchors arrive in catalog spelling (#188), and `topic_keys` returns
        # catalog ids, so they compare as written: one rule, not a second.
        anchors = set(getattr(topic, "nist_controls", []))
        for control_id in changed_ids:
            keys = set(topic_keys(control_id, framework, crosswalk))
            if keys & anchors:
                impacts[control_id].topics.append(topic.name)

    if content_root is not None:
        reached = documents_reached(
            changed_ids,
            Path(content_root),
            framework=framework,
            catalog_ids=catalog_ids,
            crosswalk=crosswalk,
            catalogs=catalogs,
            families=families,
            family_links=family_links,
        )
        for control_id, paths in reached.items():
            impacts[control_id].documents.extend(sorted(paths))
            impacts[control_id].by_shape.extend(
                sorted(p for p, how in paths.items() if how == BY_SHAPE)
            )

    for key in decisions or {}:
        control_id = key.split("/")[0].upper()
        for changed in changed_ids:
            if changed.upper() == control_id:
                impacts[changed].parameters.append(key)

    return impacts


@dataclass
class DriftReport:
    old_version: str = ""
    new_version: str = ""
    changes: list[ControlChange] = field(default_factory=list)
    impacts: dict[str, Impact] = field(default_factory=dict)
    #: How many entries, at any level, carry mappings on each side: a fresh
    #: parse whose crosswalk step hasn't run has none (610).
    old_mapped: int = 0
    new_mapped: int = 0

    @property
    def substantive(self) -> list[ControlChange]:
        return [c for c in self.changes if c.substantive]

    @property
    def editorial(self) -> list[ControlChange]:
        return [c for c in self.changes if not c.substantive and not c.mapping_only]

    @property
    def mapping_only(self) -> list[ControlChange]:
        return [c for c in self.changes if c.mapping_only]

    @property
    def affected_topics(self) -> list[str]:
        return sorted({t for c in self.substantive for t in self.impacts[c.control_id].topics})

    @property
    def affected_documents(self) -> list[str]:
        return sorted({d for c in self.substantive for d in self.impacts[c.control_id].documents})

    @property
    def affected_parameters(self) -> list[str]:
        return sorted({p for c in self.substantive for p in self.impacts[c.control_id].parameters})

    @property
    def needs_review(self) -> bool:
        """What `--fail-on-change` fails on: a substantive change, or a
        mapping that moved, since the mappings are the crosswalk."""
        return bool(self.substantive or self.mapping_only)

    def build_commands(self, build_options: str = "") -> list[str]:
        import shlex

        commands = [
            f"policyforge build{build_options} --topic {shlex.quote(t)}"
            for t in self.affected_topics
        ]
        if len(self.affected_topics) > 1:
            commands.append(
                f"policyforge build{build_options} "
                + " ".join(f"--topic {shlex.quote(t)}" for t in self.affected_topics)
            )
        return commands

    def rows(self, *, detail: bool = False) -> list[dict]:
        """One row per change, classed by 610's ruling: what `format_report`
        prints and `--json` emits (653, 651's rule). Only a substantive change
        has a reach, because only that is what the blast radius counts: a
        mapping that moved reaches no topic, whatever cites its control."""
        rows = []
        for name, changes in (
            ("substantive", self.substantive),
            ("mapping_only", self.mapping_only),
            ("editorial", self.editorial),
        ):
            for change in changes:
                reach = Impact(change.control_id)
                if name == "substantive":
                    reach = self.impacts.get(change.control_id, reach)
                rows.append(
                    {
                        "control_id": change.control_id,
                        "kind": change.kind,
                        "class": name,
                        "fields": list(change.fields),
                        "topics": list(reach.topics),
                        "documents": list(reach.documents),
                        "reached_by_shape": list(reach.by_shape),
                        "parameters": list(reach.parameters),
                        "detail": (change.detail or None)
                        if detail and name != "editorial"
                        else None,
                    }
                )
        return rows

    def as_dict(
        self,
        *,
        build_options: str = "",
        detail: bool = False,
        assessed: dict[str, bool] | None = None,
    ) -> dict:
        """The report as data. `rows` has every change, where the printed
        report stops at its `limit`. `assessed` says whether `topics` and
        `documents` were looked for, since an empty list reads the same either
        way, and `mapped` is what the text's warning about a parse with no
        crosswalk step is read from."""
        rows = self.rows(detail=detail)
        return {
            "old_version": self.old_version,
            "new_version": self.new_version,
            "counts": {
                name: sum(row["class"] == name for row in rows)
                for name in ("substantive", "mapping_only", "editorial")
            },
            "needs_review": self.needs_review,
            "rows": rows,
            "topics": self.affected_topics,
            "documents": self.affected_documents,
            "parameters": self.affected_parameters,
            "build": self.build_commands(build_options=build_options),
            "mapped": {"old": self.old_mapped, "new": self.new_mapped},
            "assessed": assessed or {},
        }

    def as_json(self, *, indent: int = 2, **options) -> str:
        import json as json_mod

        return json_mod.dumps(self.as_dict(**options), indent=indent)

    def format_report(
        self, *, limit: int = 25, detail: bool = False, build_options: str = ""
    ) -> str:
        version = f"{self.old_version or 'previous'} -> {self.new_version or 'current'}"
        if not self.changes:
            return f"No change between {version}. Nothing to review."

        rows = self.rows(detail=detail)
        substantive = [r for r in rows if r["class"] == "substantive"]
        mapped = [r for r in rows if r["class"] == "mapping_only"]
        editorial = [r for r in rows if r["class"] == "editorial"]
        added = [r for r in rows if r["kind"] == ADDED]
        removed = [r for r in rows if r["kind"] == REMOVED]
        changed = [r for r in rows if r["kind"] == CHANGED]
        lines = []
        if not substantive and not mapped:
            # product at PR 972 (972/14455): an editorial-only red from
            # `--fail-on-any-change` says so first, so it is triaged at a
            # glance. An added or removed row is substantive, a moved
            # parameter too, and a moved mapping is mapping-only, so none of
            # them can reach this line.
            lines.append(EDITORIAL_ONLY)
        lines += [
            f"{version}: {len(added)} added, {len(removed)} removed, {len(changed)} changed.",
            f"{len(substantive)} change(s) alter what the organization must do; "
            f"{len(editorial)} are editorial.",
        ]
        if mapped:
            lines.append(
                f"{len(mapped)} mapping-only change(s); the requirement text is unchanged."
            )
            if self.new_mapped == 0 < self.old_mapped:
                lines.append(
                    f"The new catalog carries no mappings and the old one carries "
                    f"{self.old_mapped}: a parse whose crosswalk step hasn't run, not "
                    "a change upstream. Attach the crosswalk to it and compare again "
                    "(`policyforge drift --help` gives the steps)."
                )

        if substantive:
            lines += ["", "Worth reading:"]
            for row in substantive[:limit]:
                what = ", ".join(row["fields"]) or row["kind"]
                reach = []
                if row["topics"]:
                    reach.append(f"topics: {', '.join(row['topics'])}")
                if row["documents"]:
                    reach.append(
                        "docs: "
                        + ", ".join(
                            f"{d} (reached by id shape; citation did not resolve)"
                            if d in row["reached_by_shape"]
                            else d
                            for d in row["documents"]
                        )
                    )
                if row["parameters"]:
                    reach.append(f"parameters: {', '.join(row['parameters'])}")
                lines.append(f"  {row['kind'].upper():7} {row['control_id']}  ({what})")
                if reach:
                    lines.append(f"          {' | '.join(reach)}")
                elif row["kind"] != REMOVED:
                    lines.append("          reaches nothing you have written yet")
                if row["detail"]:
                    lines.append(row["detail"])
            if len(substantive) > limit:
                lines.append(f"  ... and {len(substantive) - limit} more")

        if mapped:
            lines += [
                "",
                f"Mappings only ({len(mapped)}): "
                + ", ".join(r["control_id"] for r in mapped[:limit])
                + (" ..." if len(mapped) > limit else ""),
            ]
            lines += [r["detail"] for r in mapped[:limit] if r["detail"]]
        if editorial:
            lines += [
                "",
                f"Editorial only ({len(editorial)}): "
                + ", ".join(r["control_id"] for r in editorial[:limit])
                + (" ..." if len(editorial) > limit else ""),
            ]

        lines += ["", "Blast radius:"]
        lines.append(
            f"  {len(self.affected_topics)} topic(s): "
            + (", ".join(self.affected_topics) or "none")
        )
        lines.append(
            f"  {len(self.affected_documents)} document(s): "
            + (", ".join(self.affected_documents) or "none")
        )
        lines.append(
            f"  {len(self.affected_parameters)} recorded parameter decision(s): "
            + (", ".join(self.affected_parameters) or "none")
        )
        if self.affected_topics:
            # What `build` skips is what did not change, so naming the topics
            # this reaches is the whole instruction; drift regenerates nothing.
            lines += ["", "Rebuild what this reaches (`build` runs only the steps that changed):"]
            lines += [f"  {cmd}" for cmd in self.build_commands(build_options=build_options)]
        shaped = sorted({d for r in substantive for d in r["reached_by_shape"]})
        if shaped:
            lines += [
                "",
                f"{len(shaped)} of those document(s) were reached only by the shape of an "
                "800-53 id, because a citation in them did not resolve to any loaded "
                "catalog: " + ", ".join(shaped) + ". Fix the citation where it is "
                "written; until then drift can only guess what it means.",
            ]
        if self.affected_documents:
            lines += [
                "",
                "Re-read those documents against the new control text. Regenerating "
                "the whole set would discard every hand edit and every review it has "
                "ever had, which is the more expensive mistake.",
            ]
        return "\n".join(lines)


def read_committed(path: Path, *, revision: str = "HEAD") -> str | None:
    """The committed contents of a tracked file, or None.

    This is what makes "run the ETL, then see what changed" work without
    anybody having to snapshot anything first: the ETL overwrites the
    catalog in place and git is still holding the version you had.

    `path` is read as the rest of the command reads it: relative to the
    working directory, or absolute. It is resolved against the root of the
    repository holding it, because `git show REV:<path>` reads `<path>` from
    the tree's root: an absolute path there names nothing, and a relative one
    named the file only when run from the root (#253). A path in no
    repository returns None.
    """
    from policyforge.child_output import strict_text

    path_obj = Path(path).resolve()
    try:
        toplevel = subprocess.run(  # nosec B603 B607 - fixed argv, git on PATH
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(path_obj.parent),
            capture_output=True,
            timeout=10,
            check=True,
            text=True,
            # A path, so text; decoded by name, not by the console's code page.
            encoding="utf-8",
            errors="replace",
        ).stdout.strip()
        repo_root = Path(toplevel).resolve()
        relative_path = path_obj.relative_to(repo_root).as_posix()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None

    argv = ["git", "show", f"{revision}:{relative_path}"]
    try:
        result = subprocess.run(
            argv, cwd=str(repo_root), capture_output=True, timeout=60, check=False
        )  # nosec B603 B607
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    # DATA: parsed as the committed catalog a drift is measured against.
    # Before #287 a committed `café` read back as `cafÃ©`, and a byte cp1252
    # leaves undefined crashed with an AttributeError on None.
    text = strict_text(result.stdout, site="drift (committed catalog)", argv=argv)
    return text if text.strip() else None


def _controls_from_json(text: str):
    from policyforge.ingest.schema import Control, ControlEnhancement, Requirement, parse_catalog

    # Through the one catalog rule: a committed licensed catalog is an
    # envelope since #459 (b), and `json.loads` alone raised on it here,
    # taking `drift` and the shell's drift skill down for every catalog.
    rows, _ = parse_catalog(text, source="the committed catalog")
    controls = []
    for item in rows:
        item = dict(item)
        enhancements = [ControlEnhancement(**e) for e in item.pop("enhancements", [])]
        requirements = [Requirement(**r) for r in item.pop("requirements", [])]
        controls.append(Control(enhancements=enhancements, requirements=requirements, **item))
    return controls


def load_previous(path: Path, *, revision: str = "HEAD"):
    """The previous version of a catalog, from git."""
    text = read_committed(path, revision=revision)
    return _controls_from_json(text) if text else None


def _catalog_ids(controls) -> set[str]:
    """Every control, enhancement, and requirement id in a catalog."""
    return (
        {c.control_id for c in controls}
        | {e.enhancement_id for c in controls for e in getattr(c, "enhancements", [])}
        | {r.requirement_id for c in controls for r in getattr(c, "requirements", [])}
    )


def _mapped_entries(controls) -> int:
    """Entries at any level that carry a mapping, compared as drift compares them."""
    return sum(
        1
        for c in controls
        for crosswalk in [
            _crosswalk_ids(c.source_crosswalk),
            *(_crosswalk_ids(e.source_crosswalk) for e in getattr(c, "enhancements", [])),
            *(_normalize_mappings(r.mappings) for r in getattr(c, "requirements", [])),
        ]
        if crosswalk
    )


def analyze_drift(
    old_controls,
    new_controls,
    *,
    topics=(),
    content_root=None,
    decisions=None,
    crosswalk=None,
    catalogs=None,
    families=None,
    family_links=None,
) -> DriftReport:
    """`crosswalk` is `build_crosswalk` over every catalog loaded (the drift
    command passes the installation's); by default, the diffed catalog's
    own two versions, so a call with nothing else loaded reaches only
    through the mapping that catalog carries."""
    from policyforge.mapping.crosswalk import build_crosswalk, normalize_framework

    if crosswalk is None:
        crosswalk = build_crosswalk([*(old_controls or []), *(new_controls or [])])
    if families is None:
        # The diffed catalog's declared unit, if it has one (#423).
        from policyforge.topics.anchoring import families_for

        families = families_for([*(old_controls or []), *(new_controls or [])])
    families = {k: dict(v) for k, v in (families or {}).items()}
    for control in [*(old_controls or []), *(new_controls or [])]:
        if getattr(control, "requirements", None):
            key = normalize_framework(control.framework)
            fam_dict = families.setdefault(key, {})
            # A level requirement is in its control's family: the family its
            # catalog declares for the control, if it declares one, so this
            # never overrides a declared rule (ba's carry of 442).
            family = fam_dict.setdefault(control.control_id, control.control_id)
            for req in control.requirements:
                fam_dict.setdefault(req.requirement_id, family)
    if family_links is None:
        # The manifests' links to whole families (#448), as `families` above.
        from policyforge.frameworks.registry import config_or_defaults, declared_family_links

        family_links = declared_family_links(config_or_defaults("family links were read"))
    changes = diff_catalogs(old_controls, new_controls)
    return DriftReport(
        old_version=(old_controls[0].framework_version if old_controls else ""),
        new_version=(new_controls[0].framework_version if new_controls else ""),
        changes=changes,
        old_mapped=_mapped_entries(old_controls or []),
        new_mapped=_mapped_entries(new_controls or []),
        impacts=assess_impact(
            changes,
            topics=topics,
            content_root=content_root,
            decisions=decisions,
            framework=(new_controls or old_controls or [None])[0].framework
            if (new_controls or old_controls)
            else "",
            catalog_ids=_catalog_ids(old_controls or []) | _catalog_ids(new_controls or []),
            crosswalk=crosswalk,
            catalogs=catalogs,
            families=families,
            family_links=family_links,
        ),
    )
