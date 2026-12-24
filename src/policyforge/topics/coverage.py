"""Coverage and ownership analysis over the topic registry.

Answers the two questions that sink a compliance program, both of which are
set arithmetic once topics are declared — no LLM involved:

* **Orphaned** — an in-scope control no owned topic claims. Nobody is doing it, and
  nobody knows nobody is doing it.
* **Contested** — an in-scope control two or more topics claim. This is the
  worse failure of the two: on paper it looks covered, while each owner
  assumes the other has it. Ambiguous ownership is precisely what the "one
  topic, one team" model exists to prevent, so it should be a report you run
  rather than a discovery you make during an assessment.

**Claim resolution.** Anchoring a control claims that control *and* its
enhancements, so a topic needn't enumerate AC-2(1)..AC-2(13) to own AC-2. A
topic may also anchor an enhancement directly, and a direct claim beats an
inherited one — that's how AC-2(1) can sit with a different team than AC-2
without either becoming contested.

**Other frameworks come along for free.** Topics anchor NIST controls, but
the crosswalk means a claimed NIST control also accounts for the HIPAA (or
FedRAMP, or HITRUST) requirements mapped to it. `framework_coverage`
reports, per framework, which requirements are reachable from some topic and
which aren't — the same orphan question asked from the assessor's side.

**Reached is not the same as covered.** Where an organization's crosswalk
overlay records how a pair relates, a requirement reached only through
controls recorded as `superset` (the requirement asks for more than the
control does) or `intersects` is reported apart, as reached in part. It may
be fully met by several such controls together, and it may not; no single
owned control is recorded as covering it, and that is a question for a
person, not a count to fold into "covered". A pair with no recorded
relationship counts as reaching the requirement, which is what every pair
did before relationships were recorded.

**Excluded by scope is not orphaned.** A control no topic claims because a
scope fact the organization declared turns its area off (`own_facilities:
false` and the PE family) is reported under that fact, and so is a framework
requirement every control it maps to is excluded that way (936). It is the
organization's declaration, visible, and changing the fact brings it back.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from policyforge.frameworks.vacated import VACATED
from policyforge.ingest.schema import ADDON, Control
from policyforge.mapping.crosswalk import normalize_framework
from policyforge.topics.anchoring import parent_of
from policyforge.topics.registry import Topic

#: A link its source published untyped and declared incomplete; see
#: `crosswalk.overlay.RELATIONSHIPS` for its meaning (#408).
SOURCE_UNTYPED = "source-untyped"
#: Relationships under which one control covers only part of a requirement.
PARTIAL_RELATIONSHIPS = frozenset({"superset", "intersects", SOURCE_UNTYPED})


def reaches_in_full(
    framework: str,
    requirement_id: str,
    nist_id: str,
    relationships: dict[tuple[str, str, str], str],
) -> bool:
    """Whether owning `nist_id` accounts for all of `requirement_id`.

    **The one reading of "partial"** (#185; 80's condition on #377). A pair
    with no recorded relationship reaches in full, which is what every pair
    did before relationships were recorded; one in `PARTIAL_RELATIONSHIPS`
    (`superset` or `intersects` from a reviewer, `source-untyped` from a
    catalog's manifest, #408) reaches only in part, and whether that is enough
    is a person's call. `/coverage` and every reach through the crosswalk ask
    this, so none of them reads the relationship table a second way.
    """
    return relationships.get((framework, requirement_id, nist_id)) not in PARTIAL_RELATIONSHIPS


@dataclass
class FrameworkCoverage:
    """How much of one non-NIST framework the topics reach, via the crosswalk."""

    framework: str
    covered: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    #: Reached only through owned controls recorded as covering part of the
    #: requirement: a relationship in `PARTIAL_RELATIONSHIPS` (`superset`,
    #: `intersects`, or a catalog's declared `source-untyped`).
    partial: list[str] = field(default_factory=list)
    #: True when the framework is counted per LEVEL requirement ("01.a
    #: Level 1") rather than per control -- HITRUST, whose crosswalk is
    #: published per level (#282). The report says so, because the unit is
    #: what the number means.
    per_level: bool = False
    #: When the framework's published links are `source-untyped` (#408): the
    #: requirements its source links to no 800-53 control at all. The source
    #: declares its mapping incomplete, so these are "not mapped by the
    #: source", never "no 800-53 equivalent". None for every other framework.
    unmapped_by_source: list[str] | None = None
    #: Who published that mapping, as the catalog's manifest names it
    #: (`crosswalk_source:`), for the report's wording. Empty when undeclared.
    source_name: str = ""
    #: Its source's links to WHOLE 800-53 families (#448): {its id: the
    #: families}. Named in the report, never counted: a family link covers no
    #: control (80's ruling on #408). Empty for a framework with none.
    family_links: dict[str, list[str]] = field(default_factory=dict)
    #: For a per-level framework: the level scoping it was counted under, as
    #: the report prints it (#283), or "" when none is declared and the
    #: framework is read at `UNDECLARED`: every maturity level, no overlay (982).
    scoping: str = ""
    #: {requirement counted: why}, where a reference had no statement at the
    #: declared maturity level and a lower one stood in (80's ruling on #283).
    stood_in: dict[str, str] = field(default_factory=dict)
    #: {kind: [(requirement not counted, why)]}: every requirement a declared
    #: scope leaves out, so that `total` plus these is the catalog's whole
    #: requirement count (80's ruling on #5: anything scoped out is named).
    #: Pairs, not a mapping: two requirements can share an id (a real
    #: export has six), and each is one requirement to account for.
    #: Undeclared, it holds the overlays left out (`OVERLAY_NOT_DECLARED`, 982).
    scoped_out: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: For a per-level framework: {add-on level: its statements counted}, the
    #: framework's own levels beside the ladder (982 part 2), so the report
    #: can name the add-ons in play and the key that narrows them. Empty when
    #: the catalog names no add-on level, or the scope lists none.
    addons_counted: dict[str, int] = field(default_factory=dict)
    #: HITRUST only: {level label: requirements at it} for every label at the
    #: report's 36-character level-name width (#27). Whether each was cut
    #: can't be told from the catalog, since a real name can be that long;
    #: named here so a user declaring a level sees the name as it is written
    #: (80's ruling on #27, comment 415). Empty for every other framework.
    levels_at_cut_width: dict[str, int] = field(default_factory=dict)
    #: Requirements in `uncovered` that a proposed overlay row, not yet
    #: reviewed, links to an owned control: accepting it would reach them
    #: (897). A subset of `uncovered`, so nothing is counted twice, and
    #: never reach: a proposal is nobody's decision.
    awaiting_review: list[str] = field(default_factory=list)
    #: {requirement in `uncovered`: the declared facts} where every control
    #: the crosswalk maps it to is excluded by a scope fact (936). A subset of
    #: `uncovered`, like `awaiting_review`, so the total is unchanged.
    excluded_by_scope: dict[str, list[str]] = field(default_factory=dict)
    #: Requirements in `covered` or `partial` reached only through NIST's Rev 4
    #: successor table (935): the source named a Rev 4 id Rev 5 dropped, and an
    #: owned control is NIST's successor for it. The route is `r4-successor`;
    #: such a pair reads `source-untyped`, so these are in `partial` unless an
    #: accepted overlay row says otherwise.
    r4_successor: list[str] = field(default_factory=list)
    #: Requirements an owned topic anchors directly, by their own id, in a
    #: catalog still measured through its crosswalk (`CROSSWALKED_ANCHORS`,
    #: HITRUST; 934): the `registry-direct` route. Each is in `covered`, so
    #: nothing is counted twice; listed here so the route is named.
    registry_direct: list[str] = field(default_factory=list)
    #: {requirement in `registry_direct`: the owned topics anchoring it,
    #: sorted} (978), so a reader can place each by its topic without reading
    #: the registry. Its keys are `registry_direct`'s; an unowned topic's
    #: anchor reaches nothing, so it names nothing here either.
    registry_direct_by: dict[str, list[str]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.covered) + len(self.partial) + len(self.uncovered)


# ---- scoping a per-level framework to the levels that apply (#283) ----------
# The reader moved to `frameworks.levels` (982), which every consumer of a
# per-level catalog reads through; these names stay importable from here.
from policyforge.frameworks.levels import (  # noqa: E402, F401
    ABOVE_DECLARED,
    NO_STATEMENT_AT_OR_BELOW,
    OVERLAY_NOT_DECLARED,
    SCOPED_OUT_KINDS,
    SUPERSEDED,
    UNDECLARED,
    UNNUMBERED,
    LevelScope,
    ScopingError,
    _label_key,
    _maturity_number,
    _scoped_requirements,
    level_scopes,
    refuse_unmatched_scopes,
    scope_for,
    scoped_out_levels,
)


def _describe(scope: LevelScope) -> str:
    maturity = (
        f"maturity Level {scope.maturity} (the highest statement at or below it, per reference)"
        if scope.maturity is not None
        else "every maturity level (none declared)"
    )
    overlays = f"overlays {', '.join(scope.overlays)}" if scope.overlays else "no overlays"
    if scope.addons is None:
        return f"{maturity}; {overlays}"
    addons = f"add-ons {', '.join(scope.addons)}" if scope.addons else "no add-ons"
    return f"{maturity}; {addons}; {overlays}"


@dataclass
class SetAside:
    """Paragraphs a court vacated, left out of the denominator and named."""

    #: The judgment's short name, `Purl v. HHS`.
    judgment: str
    ids: list[str] = field(default_factory=list)


@dataclass
class CoverageReport:
    scope: str
    in_scope: list[str] = field(default_factory=list)
    #: requirement id -> the single topic that owns it
    covered: dict[str, str] = field(default_factory=dict)
    #: in-scope ids no owned topic claims
    orphaned: list[str] = field(default_factory=list)
    #: declared fact ("own_facilities: false") -> in-scope ids no owned topic
    #: claims because that fact turns their area off (936). Not in `orphaned`;
    #: `in_scope` is covered, contested, orphaned and these.
    excluded_by_scope: dict[str, list[str]] = field(default_factory=dict)
    #: The registry has no `excluded_by_scope:` while a declared fact leaves
    #: an area out: it was written before `init` wrote one, so what the fact
    #: excludes reads as orphaned, which is not a measured zero (936).
    registry_predates_scope_exclusions: bool = False
    #: fact as the registry recorded it -> what config.yaml declares for it
    #: now ("" when nothing): the record no longer holds, so its controls read
    #: as orphaned, not excluded (80 at 936/13312).
    stale_scope_facts: dict[str, str] = field(default_factory=dict)
    #: topics with no owner, whose anchors claim nothing
    unowned_topics: list[str] = field(default_factory=list)
    #: requirement id -> the competing topic names
    contested: dict[str, list[str]] = field(default_factory=dict)
    #: topic name -> anchors that match no control in the catalog (typos)
    unknown_anchors: dict[str, list[str]] = field(default_factory=dict)
    #: topic name -> anchors that are real controls but outside the current
    #: scope. Not an error: the PM and PT families sit in no baseline at all,
    #: and a topic legitimately anchors High-only controls while you analyze
    #: Moderate.
    out_of_scope_anchors: dict[str, list[str]] = field(default_factory=dict)
    #: owner -> number of in-scope requirements they answer for
    by_owner: dict[str, int] = field(default_factory=dict)
    #: topic name -> number of in-scope requirements it claims
    by_topic: dict[str, int] = field(default_factory=dict)
    framework_coverage: list[FrameworkCoverage] = field(default_factory=list)
    #: framework name -> the paragraphs a court vacated that are NOT in
    #: `in_scope` (#420, 80's ruling): text that binds nobody can't be work
    #: left undone. Read from the same `frameworks.vacated` manifests
    #: generation reads, so the two can't disagree about what is dropped.
    vacated: dict[str, SetAside] = field(default_factory=dict)
    #: topic name -> anchors that are text a court vacated. Named as that, not
    #: as "out of scope", which would give the reason no scope excludes them
    #: (1d on #420).
    vacated_anchors: dict[str, list[str]] = field(default_factory=dict)
    #: Policy name -> the topics that name it, where no `policies:` entry
    #: declares it (22, part 2; 80's 5919). Empty when no declared set was
    #: given, which is "not asked", not "all declared".
    undeclared_policies: dict[str, list[str]] = field(default_factory=dict)

    @property
    def is_clean(self) -> bool:
        """True when every in-scope control has exactly one owner and every
        anchor resolves."""
        return not (self.orphaned or self.contested or self.unknown_anchors)


def adopted_frameworks(topics, controls) -> set[str]:
    """Framework keys this registry actually anchors identifiers from.

    **"The catalogs a registry anchors" and "the catalogs a registry
    *could* anchor" read the same and are not.** `anchors_a_topic` answers
    the second -- membership in `TOPIC_ANCHORS` -- and using it as the
    coverage scope was correct only while every bundled catalog was either
    always-anchored (800-53) or never-anchorable (HIPAA, the CFR pair).

    The AI RMF is the first that is **anchorable but optional**, and there
    the two diverge with a bill attached: a customer who does no AI
    upgrades, gains 91 requirements in their denominator, and loses six
    points for work they never took on. Measured, not predicted -- 80
    stripped the AI topics out of the example registry and got 1105 in
    scope, 291 orphaned, against 1014 and 200 before.

    **Our own example registry is what hid it**, because it anchors the AI
    RMF and therefore looks fine.

    Adoption is per *catalog*, not per identifier: anchoring one AI RMF id
    brings all 91 into scope. Anything finer would make coverage
    unfalsifiable, since a registry would only ever be measured against
    what it had already claimed.

    A catalog still measured through its crosswalk (HITRUST, 934) is never
    adopted here: anchoring one of its requirements adds a route on its own
    row, not its catalog to this denominator.
    """
    from policyforge.mapping.crosswalk import measured_by_ownership

    anchored = {a for topic in topics for a in topic.nist_controls}
    adopted = set()
    for control in controls:
        if not measured_by_ownership(control.framework):
            continue
        identifiers = {control.control_id} | {e.enhancement_id for e in control.enhancements}
        if identifiers & anchored:
            adopted.add(normalize_framework(control.framework))
    return adopted


def split_by_adoption(topics, controls):
    """`(in scope, bundled but unadopted, reachable via the crosswalk)`.

    The middle one exists so an unadopted catalog is **named rather than
    silently absent** -- 80's condition on the ruling, and the same move
    `_zero_row_reasons` already makes for a zero row. Excluding a catalog
    from the denominator is right; making it invisible is not, or the
    exclusion becomes a place for a framework to hide.
    """
    from policyforge.mapping.crosswalk import measured_by_ownership

    adopted = adopted_frameworks(topics, controls)

    # **Adoption only ever NARROWS.** If a registry adopts nothing, the
    # scope is everything anchorable, not nothing.
    #
    # Found by the suite rather than by thinking: a test registry anchoring
    # `ZZ-9` against a catalog of `AC-2` adopts no catalog, because its one
    # anchor is a typo. Without this line the report became "no topic
    # anchors any catalog on disk" -- which silently converts *you have a
    # typo* into *you have no registry*, and `unknown_anchors` exists
    # precisely to say the first.
    #
    # The empty-registry case lands the same way and should: somebody with
    # no topics yet wants to see everything as orphaned, not 0 of 0.
    #
    # This cannot reintroduce the defect the narrowing exists for, because
    # that case -- a real 800-53 registry meeting a newly bundled AI RMF --
    # adopts 800-53 and is never empty.
    if not adopted:
        adopted = {
            normalize_framework(c.framework) for c in controls if measured_by_ownership(c.framework)
        }

    in_scope, unadopted, reachable = [], [], []
    for control in controls:
        if not measured_by_ownership(control.framework):
            reachable.append(control)
        elif normalize_framework(control.framework) in adopted:
            in_scope.append(control)
        else:
            unadopted.append(control)
    return in_scope, unadopted, reachable


def unadopted_note(unadopted) -> list[str]:
    """Report lines naming catalogs that are bundled, anchorable, and
    anchored by nothing."""
    if not unadopted:
        return []
    by_framework: dict[str, int] = {}
    for control in unadopted:
        count = 1 + len(control.enhancements)
        by_framework[control.framework] = by_framework.get(control.framework, 0) + count
    lines = [
        "",
        "Bundled, anchorable, and not adopted",
        "-" * 60,
        "  These are excluded from the numbers above, because a catalog no",
        "  topic anchors is not a gap in your program -- it is a framework",
        "  you have not taken on. Anchoring any one of its identifiers brings",
        "  the whole catalog into scope.",
    ]
    for name, count in sorted(by_framework.items()):
        lines.append(f"  {name}: {count} requirements, anchored by no topic")
    return lines


def scope_label(controls, baseline: str | None = None) -> str:
    """What the coverage denominator actually contained, named.

    **A percentage whose denominator can change without the reader being
    told is not a measurement.** When the AI RMF became anchorable the
    program headline fell 80.3% -> 73.7% with the numerator unchanged
    at 814: ninety-one requirements arrived that a topic *could* own and
    none yet does. That is real information and it is indistinguishable,
    from the number alone, from work having been lost.

    The same arithmetic with the opposite meaning caused a live defect
    once already -- every installed catalog was being counted as
    anchorable, so requirements no topic could ever anchor were orphans
    by construction and installing a catalog lowered the score. That was
    wrong and was fixed. This is right and still needs saying, because a
    reader cannot tell the two apart by looking at the percentage.

    So the scope line names the catalogs, and a changed denominator is
    visible in the report rather than inferred from a number moving.
    """
    names = sorted({c.framework for c in controls})
    listed = ", ".join(names) if names else "no anchorable catalog"
    return f"{baseline} baseline ({listed})" if baseline else f"all controls ({listed})"


def _in_scope_pairs(controls: list[Control]) -> list[tuple[str, str]]:
    """(id, framework) for every control and enhancement: the parent rule
    reads the framework (#377), so the id alone is not enough."""
    pairs: list[tuple[str, str]] = []
    for control in controls:
        pairs.append((control.control_id, control.framework))
        pairs.extend((e.enhancement_id, control.framework) for e in control.enhancements)
    return pairs


def enhancement_children(controls: list[Control]) -> dict[str, list[str]]:
    """The ids each id of `controls` is the parent of (`parent_of`): what
    anchoring a control also claims. `analyze_coverage` counts them as the
    anchor's and `build_synthesis_topic` follows their crosswalk rows, so the
    two read one reach (902 part 3; 80's ruling at 12893)."""
    children: dict[str, list[str]] = {}
    for requirement_id, framework in _in_scope_pairs(controls):
        parent = parent_of(requirement_id, framework)
        if parent:
            children.setdefault(parent, []).append(requirement_id)
    return children


def _in_scope_ids(controls: list[Control]) -> list[str]:
    ids: list[str] = []
    for control in controls:
        ids.append(control.control_id)
        ids.extend(e.enhancement_id for e in control.enhancements)
    return ids


def analyze_coverage(
    topics: list[Topic],
    nist_controls: list[Control],
    *,
    catalog: list[Control] | None = None,
    scope: str = "all controls",
    other_controls: list[Control] | None = None,
    crosswalk: dict[str, dict[str, list[str]]] | None = None,
    relationships: dict[tuple[str, str, str], str] | None = None,
    crosswalk_sources: dict[str, str] | None = None,
    scopes: dict[str, LevelScope] | None = None,
    vacated: dict | None = None,
    declared_policies: set[str] | None = None,
    proposed: dict[str, dict[str, set[str]]] | None = None,
    excluded: dict[str, list[str]] | None = None,
) -> CoverageReport:
    """Compute ownership coverage of `nist_controls` by `topics`.

    `nist_controls` should already be narrowed to whatever scope you care
    about — a baseline, say — since "orphaned" is only meaningful relative to
    a defined scope. Pass the full, unfiltered catalog as `catalog` so an
    anchor that's merely out of scope can be told apart from one that's a
    typo; without it, every anchor outside the scope looks like a bad ID.

    `relationships` maps (framework, requirement id, NIST id) to the
    relationship an organization recorded for that pair — see
    `crosswalk.overlay.relationships_for`.

    `crosswalk_sources` names who published each framework's mapping, by
    framework key (`registry.declared_crosswalk_sources`, #408). It is read
    from the manifests on disk only when a `source-untyped` framework is in
    the report, so no other report pays for it.

    `vacated` is `frameworks.vacated.declared_vacated`: paragraphs a court
    vacated (`VACATED`, text the rule added) are not requirements, so they
    leave the denominator and are named in `report.vacated` (80's ruling on
    #420, as on #409 for generation). A `vacated-revision` paragraph stays:
    the pre-rule wording binds again. **The caller passes it** -- reading
    the manifests costs about 0.15 s, which no report that has none should
    pay -- and `None` sets nothing aside. Both callers in `src` pass it, and
    `tests/test_hipaa_anchoring.py` fails a call that does not.

    `proposed` is `crosswalk.overlay.awaiting_review`: overlay rows still to
    be decided. They are named per framework (`awaiting_review`) and reach
    nothing.

    `excluded` is the registry's `excluded_by_scope:` as `init` wrote it
    (`topics.build.scope_exclusions`): {declared fact: anchors of the areas
    it leaves out}. An in-scope id it names, or an enhancement of one, that no
    owned topic claims goes to `excluded_by_scope` under its fact instead of
    `orphaned`; one a topic claims is owned as any other. An id of a
    crosswalked catalog it names (a direct placement on an off area) is
    excluded on that catalog's row.
    """
    report = CoverageReport(scope=scope)
    if declared_policies is not None:
        known = {name.strip().casefold() for name in declared_policies}
        for topic in topics:
            if topic.policy and topic.policy.strip().casefold() not in known:
                report.undeclared_policies.setdefault(topic.policy, []).append(topic.name)
    report.in_scope = []
    for requirement_id, framework in _in_scope_pairs(nist_controls):
        status = (vacated or {}).get(normalize_framework(framework))
        if status is not None and status.status(requirement_id) == VACATED:
            aside = report.vacated.setdefault(
                framework, SetAside(status.judgment.split(",")[0].strip())
            )
            aside.ids.append(requirement_id)
        else:
            report.in_scope.append(requirement_id)
    in_scope = set(report.in_scope)
    set_aside = {i for aside in report.vacated.values() for i in aside.ids}
    # With no catalog given, the ids of `nist_controls` themselves, vacated
    # ones included: an anchor a court vacated is named as that, not as an
    # id the catalog doesn't have (a caller that passes no `catalog`).
    catalog_ids = set(_in_scope_ids(catalog if catalog is not None else nist_controls))

    direct: dict[str, list[str]] = {}
    inherited: dict[str, list[str]] = {}
    children = enhancement_children(nist_controls)
    # Requirements of a catalog still measured through its crosswalk, which
    # a topic may anchor beside it (HITRUST, 934): reached on that catalog's
    # own row as `registry-direct`, never counted in this denominator.
    direct_anchorable = _direct_anchorable(other_controls or [])
    # {framework: {requirement: the owned topics anchoring it}} (978).
    registry_direct: dict[str, dict[str, set[str]]] = {}

    for topic in topics:
        for anchor in topic.nist_controls:
            if anchor not in catalog_ids:
                if anchor in direct_anchorable:
                    if topic.owner:
                        by_id = registry_direct.setdefault(direct_anchorable[anchor], {})
                        by_id.setdefault(anchor, set()).add(topic.name)
                    continue
                report.unknown_anchors.setdefault(topic.name, []).append(anchor)
                continue
            if anchor not in in_scope:
                if anchor in set_aside:
                    report.vacated_anchors.setdefault(topic.name, []).append(anchor)
                else:
                    report.out_of_scope_anchors.setdefault(topic.name, []).append(anchor)
                continue
            if not topic.owner:
                continue
            direct.setdefault(anchor, []).append(topic.name)
            # Anchoring a control also claims its enhancements.
            for child in children.get(anchor, []):
                inherited.setdefault(child, []).append(topic.name)

    # {in-scope id: its fact}, and {catalog key: {direct-anchorable id: its
    # fact}}, from what `init` wrote. An excluded anchor takes its
    # enhancements, as anchoring it would have.
    fact_of: dict[str, str] = {}
    excluded_direct: dict[str, dict[str, str]] = {}
    for fact, anchors in sorted((excluded or {}).items()):
        for anchor in anchors:
            if anchor in in_scope:
                for i in (anchor, *children.get(anchor, [])):
                    fact_of.setdefault(i, fact)
            elif anchor in direct_anchorable:
                excluded_direct.setdefault(direct_anchorable[anchor], {}).setdefault(anchor, fact)

    owner_of = {t.name: t.owner for t in topics}
    for requirement_id in report.in_scope:
        # A direct claim beats an inherited one, so a specifically-anchored
        # enhancement can sit with a different team than its parent without
        # either being reported as contested.
        claimants = direct.get(requirement_id) or inherited.get(requirement_id) or []
        unique = sorted(set(claimants))
        fact = fact_of.get(requirement_id)
        if not unique and fact:
            report.excluded_by_scope.setdefault(fact, []).append(requirement_id)
        elif not unique:
            report.orphaned.append(requirement_id)
        elif len(unique) == 1:
            report.covered[requirement_id] = unique[0]
            report.by_topic[unique[0]] = report.by_topic.get(unique[0], 0) + 1
            owner = owner_of[unique[0]]
            report.by_owner[owner] = report.by_owner.get(owner, 0) + 1
        else:
            report.contested[requirement_id] = unique

    for topic in topics:
        report.by_topic.setdefault(topic.name, 0)
        if topic.owner:
            report.by_owner.setdefault(topic.owner, 0)
        else:
            report.unowned_topics.append(topic.name)

    if other_controls and crosswalk:
        report.framework_coverage = _framework_coverage(
            other_controls,
            crosswalk,
            owned=set(report.covered) | set(report.contested),
            relationships=relationships or {},
            crosswalk_sources=crosswalk_sources,
            scopes=scopes,
            proposed=proposed,
            excluded={i: fact for fact, ids in report.excluded_by_scope.items() for i in ids},
            registry_direct=registry_direct,
            excluded_direct=excluded_direct,
        )

    return report


def _direct_anchorable(controls: list[Control]) -> dict[str, str]:
    """{id a topic may anchor directly: its catalog key}, over the catalogs
    in `CROSSWALKED_ANCHORS` (934): each level requirement id of a per-level
    catalog, as its crosswalk and overlay name them; each control and
    enhancement id of any other."""
    from policyforge.mapping.crosswalk import CROSSWALKED_ANCHORS

    found: dict[str, str] = {}
    for control in controls:
        key = normalize_framework(control.framework)
        if key not in CROSSWALKED_ANCHORS:
            continue
        if control.requirements:
            found.update(dict.fromkeys((r.requirement_id for r in control.requirements), key))
        else:
            found.update(dict.fromkeys(_in_scope_ids([control]), key))
    return found


def _framework_coverage(
    other_controls: list[Control],
    crosswalk: dict[str, dict[str, list[str]]],
    *,
    owned: set[str],
    relationships: dict[tuple[str, str, str], str],
    crosswalk_sources: dict[str, str] | None = None,
    family_links: dict[str, dict[str, frozenset[str]]] | None = None,
    scopes: dict[str, LevelScope] | None = None,
    proposed: dict[str, dict[str, set[str]]] | None = None,
    excluded: dict[str, str] | None = None,
    registry_direct: dict[str, dict[str, set[str]]] | None = None,
    excluded_direct: dict[str, dict[str, str]] | None = None,
) -> list[FrameworkCoverage]:
    """Which non-NIST requirements are reachable from an owned NIST control.

    `family_links` (`declared_family_links`, #448) are named on their
    framework and counted in nothing; they default to the manifests.
    `excluded` is {in-scope id no topic claims: the fact that excludes it}.

    `registry_direct` is {framework: {requirement an owned topic anchors
    directly: the names of the owned topics anchoring it}} (934, 978): each
    is reached in full, and named on its row with its topics.
    `excluded_direct` is {framework: {requirement placed directly on an area
    a fact leaves out: that fact}} (936): the placement is one more route,
    excluded like a control."""
    if family_links is None:
        from policyforge.frameworks.registry import config_or_defaults, declared_family_links

        family_links = declared_family_links(config_or_defaults("family links were read"))
    reachable: dict[str, set[str]] = {}
    in_part: dict[str, set[str]] = {}
    from policyforge.mapping.crosswalk import successor_pairs

    through_successors = successor_pairs(other_controls)
    # Read from the same table as `reaches_in_full`, so both callers agree. A
    # pair that is untyped only because NIST's successor table gave it (935)
    # says nothing about how the framework's own source published its mapping.
    untyped = {
        key[0]
        for key, rel in relationships.items()
        if rel == SOURCE_UNTYPED and key not in through_successors
    }
    if untyped and crosswalk_sources is None:
        from policyforge.frameworks.registry import (
            config_or_defaults,
            declared_crosswalk_sources,
        )

        crosswalk_sources = declared_crosswalk_sources(
            config_or_defaults("crosswalk sources were read")
        )
    linked: dict[str, set[str]] = {}
    #: {framework: {requirement id: the NIST ids it maps to}}
    maps_to: dict[str, dict[str, set[str]]] = {}
    for nist_id, mapped in crosswalk.items():
        for framework, equivalent_ids in mapped.items():
            linked.setdefault(framework, set()).update(equivalent_ids)
            for requirement_id in equivalent_ids:
                maps_to.setdefault(framework, {}).setdefault(requirement_id, set()).add(nist_id)
    # {framework: requirements} some owned pair reaches other than through a successor.
    named_route: dict[str, set[str]] = {}
    successor_route: dict[str, set[str]] = {}
    for nist_id in owned:
        for framework, equivalent_ids in crosswalk.get(nist_id, {}).items():
            for requirement_id in equivalent_ids:
                route = (
                    successor_route
                    if (framework, requirement_id, nist_id) in through_successors
                    else named_route
                )
                route.setdefault(framework, set()).add(requirement_id)
                if reaches_in_full(framework, requirement_id, nist_id, relationships):
                    reachable.setdefault(framework, set()).add(requirement_id)
                else:
                    in_part.setdefault(framework, set()).add(requirement_id)

    # **Counted in the unit the crosswalk records.** A control carrying level
    # requirements (HITRUST) is counted per requirement, every level the
    # catalog carries, because `build_crosswalk` records its mappings under
    # "01.a Level 1", never under "01.a". Listing the control id instead made
    # the two id spaces disjoint and HITRUST read 0 whatever the topics owned
    # (#282). Not rolled up to the control: that would claim a mapping for
    # levels that never had one -- `_requirement_sources`' own reasoning, and
    # the ruling that the project does not assert what its sources withheld
    # (80, on #282). Which levels APPLY to an organization is scoping (#283).
    if scopes is None:
        from policyforge.frameworks.registry import config_or_defaults

        scopes = level_scopes(config_or_defaults("level scoping was read"))
    by_framework: dict[str, list[str]] = {}
    per_level: set[str] = set()
    # A declared scope (#283) picks which level requirements count; with
    # none, a per-level framework is read at `UNDECLARED` (982): every
    # maturity statement, no overlay, and the report names what it left out.
    scoped: dict[str, list[Control]] = {}
    for control in other_controls:
        framework = normalize_framework(control.framework)
        ids = by_framework.setdefault(framework, [])
        if control.requirements:
            per_level.add(framework)
            scoped.setdefault(framework, []).append(control)
        else:
            ids.append(control.control_id)
            ids.extend(e.enhancement_id for e in control.enhancements)
    refuse_unmatched_scopes(scopes, per_level)
    # The level rules are public (`leveled`, #32 part 2), so this needs no
    # plugin: the field is measured for every HITRUST catalog, whether or not
    # the parser that wrote it is installed. It was an optional import of the
    # HITRUST parser, which would have gone silently empty once the parser
    # moved (1d on #34).
    from policyforge.ingest import leveled

    at_cut_width: dict[str, Counter] = {}
    for control in other_controls:
        if normalize_framework(control.framework) == normalize_framework(leveled.FRAMEWORK):
            for r in control.requirements:
                if leveled.level_may_be_truncated(r.level):
                    at_cut_width.setdefault(normalize_framework(control.framework), Counter())[
                        r.level
                    ] += 1
    stood_in: dict[str, dict[str, str]] = {}
    scoped_out: dict[str, dict[str, list[tuple[str, str]]]] = {}
    addons_counted: dict[str, Counter] = {}
    for framework, controls in scoped.items():
        counted, stood_in[framework], scoped_out[framework] = _scoped_requirements(
            controls, framework, scope_for(scopes, framework)
        )
        by_framework[framework].extend(counted)
        kept = set(counted)
        addons_counted[framework] = Counter(
            r.level
            for c in controls
            for r in c.requirements
            if r.level_kind == ADDON and r.requirement_id in kept
        )

    coverage: list[FrameworkCoverage] = []
    for framework, requirement_ids in sorted(by_framework.items()):
        direct_by = (registry_direct or {}).get(framework, {})
        direct = set(direct_by)
        hit = reachable.get(framework, set()) | direct
        part = in_part.get(framework, set()) - hit
        pending = {
            rid for rid, controls in (proposed or {}).get(framework, {}).items() if controls & owned
        }
        # Excluded only when EVERY route to it is: each control it maps to,
        # and a direct placement on an area left out. One orphaned or out of
        # scope leaves it unreached for a reason no fact gives.
        placed = (excluded_direct or {}).get(framework, {})
        by_fact = {}
        for rid in set(maps_to.get(framework, {})) | set(placed):
            nist_ids = maps_to.get(framework, {}).get(rid, set())
            if nist_ids <= (excluded or {}).keys():
                facts = {(excluded or {})[n] for n in nist_ids}
                by_fact[rid] = sorted(facts | ({placed[rid]} if rid in placed else set()))
        coverage.append(
            FrameworkCoverage(
                framework=framework,
                covered=sorted(r for r in requirement_ids if r in hit),
                partial=sorted(r for r in requirement_ids if r in part),
                uncovered=sorted(r for r in requirement_ids if r not in hit and r not in part),
                per_level=framework in per_level,
                unmapped_by_source=(
                    sorted(r for r in requirement_ids if r not in linked.get(framework, set()))
                    if framework in untyped
                    else None
                ),
                source_name=(crosswalk_sources or {}).get(framework, "")
                if framework in untyped
                else "",
                family_links={
                    requirement_id: sorted(families)
                    for requirement_id, families in sorted(family_links.get(framework, {}).items())
                },
                scoping=_describe(scopes[framework]) if framework in scopes else "",
                stood_in=stood_in.get(framework, {}),
                addons_counted=dict(sorted(addons_counted.get(framework, Counter()).items())),
                scoped_out={
                    kind: sorted(scoped_out[framework][kind])
                    for kind in SCOPED_OUT_KINDS
                    if kind in scoped_out.get(framework, {})
                },
                levels_at_cut_width=dict(sorted(at_cut_width.get(framework, {}).items())),
                awaiting_review=sorted(
                    r for r in requirement_ids if r in pending and r not in hit and r not in part
                ),
                excluded_by_scope={
                    r: by_fact[r]
                    for r in sorted(requirement_ids)
                    if r in by_fact and r not in hit and r not in part
                },
                r4_successor=sorted(
                    r
                    for r in requirement_ids
                    if r in successor_route.get(framework, set())
                    and r not in named_route.get(framework, set())
                    and r not in direct
                ),
                registry_direct=sorted(r for r in requirement_ids if r in direct),
                registry_direct_by={
                    r: sorted(direct_by[r]) for r in sorted(requirement_ids) if r in direct
                },
            )
        )
    return coverage


def owned_share(report: CoverageReport) -> str:
    """The owned share as the report prints it, " (50%)"; "" with nothing in scope."""
    total = len(report.in_scope)
    return f" ({len(report.covered) / total:.0%})" if total else ""


def format_report(report: CoverageReport, *, show_all: bool = False) -> str:
    """Render the report for a terminal."""
    lines: list[str] = []
    total = len(report.in_scope)
    owned = len(report.covered)
    lines.append(f"Coverage — scope: {report.scope}")
    lines.append("=" * 60)
    lines.append(f"  In scope        {total}")
    lines.append(f"  Owned           {owned}{owned_share(report)}")
    lines.append(f"  Orphaned        {len(report.orphaned)}")
    lines.append(f"  Contested       {len(report.contested)}")
    excluded = sum(len(ids) for ids in report.excluded_by_scope.values())
    if excluded:
        lines.append(f"  Excluded        {excluded} (by declared scope facts)")
    if report.registry_predates_scope_exclusions:
        lines.append(
            "  This registry predates scope exclusions, so what a declared fact leaves out "
            "reads as orphaned: delete it and run `policyforge init` again to have them named."
        )
    for recorded, now in report.stale_scope_facts.items():
        declared = f"says `{now}`" if now else f"no longer declares `{recorded.split(':')[0]}`"
        lines.append(
            f"  This registry was rendered with `{recorded}` and config/config.yaml {declared}, "
            "so what that fact left out reads as orphaned: delete config/topics.yaml and run "
            "`policyforge init` again."
        )
    for framework, aside in sorted(report.vacated.items()):
        lines.append(
            f"  {len(aside.ids)} vacated paragraph(s) of {framework} not counted ({aside.judgment})"
        )

    if report.unknown_anchors:
        lines.append("")
        lines.append("Unknown anchors — these control IDs don't exist in the catalog")
        lines.append("-" * 60)
        for topic, anchors in sorted(report.unknown_anchors.items()):
            lines.append(f"  {topic}: {', '.join(anchors)}")

    if report.undeclared_policies:
        lines.append("")
        lines.append("Policies a topic names but `policies:` doesn't declare")
        lines.append("-" * 60)
        for policy, topics in sorted(report.undeclared_policies.items()):
            lines.append(f"  {policy}: {', '.join(topics)}")

    if report.vacated_anchors:
        lines.append("")
        lines.append("Anchored but vacated — a court vacated this text; it binds nobody")
        lines.append("-" * 60)
        for topic, anchors in sorted(report.vacated_anchors.items()):
            lines.append(f"  {topic}: {', '.join(anchors)}")

    if report.out_of_scope_anchors:
        total_out = sum(len(a) for a in report.out_of_scope_anchors.values())
        lines.append("")
        lines.append(
            f"Anchored but out of scope ({total_out}) — real controls this scope doesn't include"
        )
        lines.append("-" * 60)
        for topic, anchors in sorted(report.out_of_scope_anchors.items()):
            shown = anchors if show_all else anchors[:10]
            suffix = "" if len(shown) == len(anchors) else f", +{len(anchors) - len(shown)} more"
            lines.append(f"  {topic}: {', '.join(shown)}{suffix}")

    if report.contested:
        lines.append("")
        lines.append("Contested — more than one topic claims these")
        lines.append("-" * 60)
        for requirement_id, topics in sorted(report.contested.items()):
            lines.append(f"  {requirement_id:<12} {' | '.join(topics)}")

    if report.unowned_topics:
        lines.append("")
        lines.append("No owner, so what these anchor counts as orphaned")
        lines.append("-" * 60)
        lines.extend(f"  {name}" for name in report.unowned_topics)

    if report.orphaned:
        lines.append("")
        lines.append("Orphaned — no owned topic claims these")
        lines.append("-" * 60)
        shown = report.orphaned if show_all else report.orphaned[:40]
        for index in range(0, len(shown), 8):
            lines.append("  " + ", ".join(shown[index : index + 8]))
        if len(shown) < len(report.orphaned):
            lines.append(f"  ... and {len(report.orphaned) - len(shown)} more (--show-all)")

    if report.excluded_by_scope:
        lines.append("")
        lines.append("Excluded by scope — a fact under `program:` leaves these out")
        lines.append("-" * 60)
        for fact, ids in sorted(report.excluded_by_scope.items()):
            shown = ids if show_all else ids[:16]
            suffix = "" if len(shown) == len(ids) else f", +{len(ids) - len(shown)} more"
            lines.append(f"  {fact} ({len(ids)}): {', '.join(shown)}{suffix}")
        lines.append(
            "  To bring them back in scope, change the fact in config/config.yaml, then delete "
            "config/topics.yaml and run `policyforge init` again."
        )

    if report.by_owner:
        lines.append("")
        lines.append("Requirements owned, by team")
        lines.append("-" * 60)
        for owner, count in sorted(report.by_owner.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"  {count:>4}  {owner}")

    for framework in report.framework_coverage:
        lines.append("")
        lines.append(f"{framework.framework.upper()} reachable via the crosswalk")
        lines.append("-" * 60)
        if framework.registry_direct:
            lines.append(
                f"  {len(framework.covered)} of {framework.total} requirements map to an "
                "owned NIST control or are anchored by an owned topic"
            )
            # 934: the route named, so a direct anchor never reads as a mapping.
            lines.append(
                f"  {len(framework.registry_direct)} of those are anchored by an owned topic "
                "directly (registry-direct):"
            )
            if show_all:
                # 978: in full, each beside the owned topics anchoring it.
                for requirement in framework.registry_direct:
                    by = ", ".join(framework.registry_direct_by.get(requirement, []))
                    lines.append(f"    {requirement}: {by}")
            else:
                shown = framework.registry_direct[:12]
                for index in range(0, len(shown), 4):
                    lines.append("    " + ", ".join(shown[index : index + 4]))
                more = len(framework.registry_direct) - len(shown)
                if more:
                    lines.append(f"    ... and {more} more (--show-all)")
        else:
            lines.append(
                f"  {len(framework.covered)} of {framework.total} requirements map to an "
                "owned NIST control"
            )
        if framework.per_level and framework.scoping:
            # 80's ruling on #283: say what was counted, and which lower
            # level stood in where a reference had none at the declared one.
            lines.append(
                f"  counted per level requirement at {framework.scoping} "
                "(frameworks.scoping in config)"
            )
            if framework.stood_in:
                lines.append(
                    f"  {len(framework.stood_in)} reference(s) have no statement at the "
                    "declared maturity level, so a lower one is counted:"
                )
                shown = sorted(framework.stood_in.items())
                shown = shown if show_all else shown[:12]
                for requirement_id, why in shown:
                    lines.append(f"    {requirement_id}  ({why})")
                if len(shown) < len(framework.stood_in):
                    lines.append(
                        f"    ... and {len(framework.stood_in) - len(shown)} more (--show-all)"
                    )
            # 80's ruling on #5: anything the scope leaves out is named, so a
            # reader can tell "scoped out" from "never there".
            left_out = sum(len(ids) for ids in framework.scoped_out.values())
            if left_out:
                lines.append(
                    f"  {left_out} requirement(s) are scoped out and not counted; with the "
                    f"{framework.total} counted, that is all {framework.total + left_out} "
                    "in the catalog:"
                )
                for kind, pairs in framework.scoped_out.items():
                    lines.append(f"    {len(pairs)} {kind}:")
                    shown = pairs if show_all else pairs[:12]
                    for requirement_id, why in shown:
                        lines.append(f"      {requirement_id}  ({why})")
                    if len(shown) < len(pairs):
                        lines.append(f"      ... and {len(pairs) - len(shown)} more (--show-all)")
        elif framework.per_level and framework.scoped_out.get(OVERLAY_NOT_DECLARED):
            # 80's ruling on 982, on the user's word: undeclared, only the
            # native maturity statements count; the overlays are reference,
            # named in one line and listed by level under --show-all.
            reference = framework.scoped_out[OVERLAY_NOT_DECLARED]
            by_level: dict[str, list[str]] = {}
            for requirement_id, level in reference:
                by_level.setdefault(level, []).append(requirement_id)
            lines.append(
                "  counted per maturity statement (every maturity level, none declared), "
                "the unit HITRUST publishes its mappings in"
            )
            lines.append(
                f"  {len(reference)} statements on {len(by_level)} overlay levels are "
                "reference only (declare any that apply under frameworks.scoping)"
            )
            if show_all:
                for level, ids in sorted(by_level.items()):
                    lines.append(f"    {level} ({len(ids)}): {', '.join(sorted(ids))}")
        elif framework.per_level:
            lines.append(
                "  counted per level requirement (all levels in the catalog), the unit "
                "HITRUST publishes its mappings in"
            )
            lines.append(
                "  No level scoping is declared, so every level counts, including levels "
                "that may not apply to you. Declare yours under frameworks.scoping in config."
            )
        if framework.per_level and framework.addons_counted:
            # 982 part 2 (the user's word at 982/15025): the framework's own
            # add-ons are native and counted; the report names the ones in
            # play and the key that narrows them.
            statements = sum(framework.addons_counted.values())
            lines.append(
                f"  {statements} of those counted are on {len(framework.addons_counted)} add-on "
                f"level(s), the framework's own beside the ladder: "
                f"{', '.join(f'{level} ({n})' for level, n in framework.addons_counted.items())}"
                f" (narrow them under frameworks.scoping.{framework.framework}.addons)"
            )
        if framework.partial:
            lines.append(
                f"  {len(framework.partial)} more are reached only in part — no owned control "
                "is recorded as covering all of the requirement:"
            )
            shown = framework.partial if show_all else framework.partial[:12]
            for index in range(0, len(shown), 4):
                lines.append("    " + ", ".join(shown[index : index + 4]))
            if len(shown) < len(framework.partial):
                lines.append(f"    ... and {len(framework.partial) - len(shown)} more (--show-all)")
        if framework.r4_successor:
            # Product's ruling on 935: the route is named, and NIST states no
            # relationship for a successor.
            lines.append(
                f"  {len(framework.r4_successor)} of those reached are reached only by "
                "r4-successor: the source names a Rev 4 id Rev 5 dropped, and an owned "
                "control is NIST's Rev 5 successor for it (untyped, so in part):"
            )
            shown = framework.r4_successor if show_all else framework.r4_successor[:12]
            for index in range(0, len(shown), 4):
                lines.append("    " + ", ".join(shown[index : index + 4]))
            if len(shown) < len(framework.r4_successor):
                lines.append(
                    f"    ... and {len(framework.r4_successor) - len(shown)} more (--show-all)"
                )
        if framework.unmapped_by_source is not None:
            # Generic wording, the source named from the manifest (80, on #449).
            source = (
                f"{framework.source_name} (the source of this crosswalk)"
                if framework.source_name
                else "the source of this crosswalk"
            )
            lines.append(
                f"  {source[0].upper()}{source[1:]} publishes this mapping untyped and "
                "declares it incomplete, so every link counts as partial."
            )
            if framework.unmapped_by_source:
                lines.append(
                    f"  {len(framework.unmapped_by_source)} of the requirements not reached "
                    f"are not mapped by {source}, which is not the same as having no "
                    "800-53 equivalent."
                )
        if framework.family_links:
            # 80's ruling on #448: named, with the source, and never counted.
            pairs = "; ".join(
                f"{rid} -> {', '.join(families)}"
                for rid, families in framework.family_links.items()
            )
            n = sum(len(families) for families in framework.family_links.values())
            by = f" in {framework.source_name}" if framework.source_name else ""
            lines.append(
                f"  {n} family-level link(s){by} ({pairs}) are shown in `satisfies` and "
                "reach documents in `drift`, but never count as coverage."
            )
        if framework.awaiting_review:
            lines.append(
                f"  {len(framework.awaiting_review)} of the requirements not reached have a "
                "proposed overlay row to an owned control, awaiting review; none counts until "
                "it is accepted (`policyforge crosswalk review`)."
            )
        if framework.excluded_by_scope:
            lines.append(
                f"  {len(framework.excluded_by_scope)} of the requirements not reached would "
                "be reached only through controls or direct placements a declared scope fact "
                "excludes:"
            )
            grouped: dict[str, list[str]] = {}
            for requirement_id, facts in framework.excluded_by_scope.items():
                grouped.setdefault(" and ".join(facts), []).append(requirement_id)
            for facts, ids in sorted(grouped.items()):
                shown = ids if show_all else ids[:8]
                suffix = "" if len(shown) == len(ids) else f", +{len(ids) - len(shown)} more"
                lines.append(f"    {facts} ({len(ids)}): {', '.join(shown)}{suffix}")
        if framework.uncovered:
            shown = framework.uncovered if show_all else framework.uncovered[:12]
            lines.append("  Not reached:")
            for index in range(0, len(shown), 4):
                lines.append("    " + ", ".join(shown[index : index + 4]))
            if len(shown) < len(framework.uncovered):
                lines.append(
                    f"    ... and {len(framework.uncovered) - len(shown)} more (--show-all)"
                )

    return "\n".join(lines)
