"""The one reader of a per-level catalog's requirement statements (982).

HITRUST states each control once per level: its native maturity ladder
(Level 1, 2, 3) and, beside it, levels named for another authority or a
segment (Level FedRAMP, Level CMS, ...), HITRUST's republication of
requirements it did not write. Product's ruling on 982, on the user's word:
the engine processes the native statements only. An overlay level stays in
the catalog as reference (`etl` writes it, `frameworks drift` compares it)
and is never counted, drafted, quoted, mapped, listed or drawn unless the
organization declares it under `frameworks.scoping.<framework>.overlays`.

The native statements are the ladder and the framework's own add-on levels
(`ADDON`, 982 part 2, on the user's word at 982/15025): a level published
for a segment or an organizational or system factor, which the parser names
as such. So a per-level framework with no declared block is read at
`UNDECLARED`, `LevelScope()`: every maturity statement, every add-on and no
overlay. Before 982 it was read as every level. A declared block narrows the
maturity ladder, narrows the add-ons when it lists them under `addons`, and
turns overlays on by name, as #283 has always done.

`processing_view` is how the engine reads a catalog: each per-level control
narrowed to the statements its scope counts. `cli._common.load_catalogs` and
the engine's other loads return it, so a consumer downstream of a load walks
`control.requirements` and sees only those. `coverage` counts through the
same classification (`_scoped_requirements`) so it can also name what it
leaves out. `tests/test_level_reader.py` holds that every catalog load in
`src/` goes through here or is declared whole-catalog with its reason.
"""

from __future__ import annotations

from dataclasses import dataclass

from policyforge.ingest.schema import ADDON, MATURITY, Control, Requirement, replace_row
from policyforge.mapping.crosswalk import normalize_framework


class ScopingError(ValueError):
    """`frameworks.scoping` in config cannot be applied as written (#283): an
    unknown overlay, a maturity that is not a level, or a key naming no loaded
    per-level framework. A `ValueError`, so existing handlers still catch it;
    its own type so the CLI and the shell can show it as a refusal, with its
    message, and not as a traceback (1d on #461)."""


@dataclass(frozen=True)
class LevelScope:
    """Which levels of a per-level framework apply to this organization, as
    its config declares them (80's ruling on #283). Organization-wide: the
    levels follow from its own scoping answers, not from a topic.

    `maturity` is the level it is assessed at: per reference, the highest
    maturity statement AT OR BELOW it is counted, since the maturity levels
    are alternatives. `overlays` are switched on by name and are additive.
    `maturity` None means undeclared, so every maturity level is counted.
    `addons` None means undeclared, so every add-on level is counted; a
    tuple, even an empty one, counts the add-ons it names and no other.
    A framework with no entry reads as `UNDECLARED` (982): every maturity
    level, every add-on and no overlay, the overlays being reference only."""

    maturity: int | None = None
    overlays: tuple[str, ...] = ()
    addons: tuple[str, ...] | None = None


def level_scopes(config: dict | None = None) -> dict[str, LevelScope]:
    """`frameworks.scoping` in config: {framework key: its LevelScope}.

    For example, `frameworks: {scoping: {hitrust: {maturity: 2, addons: [...],
    overlays: [...]}}}`. A maturity that is not a positive integer is refused,
    naming it. `frameworks_config` has refused a shape that doesn't read like
    that one (805). A bare `addons:`, like a bare `overlays:`, says nothing:
    every add-on counts. `addons: []` counts none."""
    from policyforge.config import _value_in_a_line
    from policyforge.frameworks.registry import frameworks_config

    scopes: dict[str, LevelScope] = {}
    for name, block in (frameworks_config(config).get("scoping") or {}).items():
        block = block or {}
        maturity = block.get("maturity")
        if maturity is not None and (
            isinstance(maturity, bool) or not isinstance(maturity, int) or maturity < 1
        ):
            raise ScopingError(
                f"frameworks.scoping.{name}.maturity must be a level number (1, 2, 3 ...), "
                f"not {_value_in_a_line(maturity)}."
            )
        overlays = tuple(str(o) for o in (block.get("overlays") or ()))
        listed = block.get("addons")
        addons = None if listed is None else tuple(str(a) for a in listed)
        scopes[normalize_framework(str(name))] = LevelScope(maturity, overlays, addons)
    return scopes


def _label_key(label: str) -> str:
    """A level label as matching reads it (80's ruling on #283): whitespace
    normalized, case folded, and a leading "Level" dropped, so a declared
    `hipaa` matches the export's `Level  HIPAA`."""
    words = label.split()
    if words and words[0].casefold() == "level":
        words = words[1:]
    return " ".join(words).casefold()


def _maturity_number(label: str) -> int | None:
    key = _label_key(label)
    return int(key) if key.isdigit() else None


#: Why a declared scope leaves a requirement out, as `FrameworkCoverage.
#: scoped_out` keys them and the report prints them, in this order. The
#: first is the one that shrinks the population of REFERENCES (1d on #461).
NO_STATEMENT_AT_OR_BELOW = "reference not counted: no statement at or below the declared level"
ABOVE_DECLARED = "above the declared maturity level"
SUPERSEDED = "a higher statement at or below the declared level is counted instead"
UNNUMBERED = "maturity label is not a level number"
OVERLAY_NOT_DECLARED = "overlay not declared"
ADDON_NOT_DECLARED = "add-on not declared"
SCOPED_OUT_KINDS = (
    NO_STATEMENT_AT_OR_BELOW,
    ABOVE_DECLARED,
    SUPERSEDED,
    UNNUMBERED,
    ADDON_NOT_DECLARED,
    OVERLAY_NOT_DECLARED,
)


#: The two keys that name non-numbered levels, and what a label under each is.
_LEVEL_KEYS = {"overlays": "an overlay level", "addons": "an add-on level"}


def _declared_keys(
    framework: str,
    listed: tuple[str, ...],
    field: str,
    own: dict[str, str],
    other: dict[str, str],
    refuse_unknown: bool,
) -> set[str]:
    """The match keys of the levels declared under `field`, each checked
    against the catalog's labels of its kind (`own`) and of the other kind
    (`other`): one of the other kind is refused naming its key, one of
    neither is refused naming the nearest of its own kind."""
    import difflib

    (other_field,) = set(_LEVEL_KEYS) - {field}
    keys: set[str] = set()
    for declared in listed:
        key = _label_key(declared)
        if refuse_unknown and field == "addons" and not own:
            # A catalog with no add-on level at all may be one read before
            # add-ons had a kind (eng1 on 986): it records them as overlays, and
            # naming one under `overlays` instead would turn a native level on as
            # a republished one. The one place the old catalog is visible.
            raise ScopingError(
                f"frameworks.scoping.{framework}.addons: {declared!r}, but the loaded "
                f"{framework} catalog records no add-on level. A catalog read by an earlier "
                "release records its add-ons as overlays: read it again with its ETL "
                "command (etl-hitrust for HITRUST), then map. A framework with no add-on "
                "levels takes no addons list."
            )
        if refuse_unknown and key not in own and key in other:
            raise ScopingError(
                f"frameworks.scoping.{framework}.{field}: {other[key]!r} is "
                f"{_LEVEL_KEYS[other_field]} in the loaded {framework} catalog; name it under "
                f"frameworks.scoping.{framework}.{other_field}."
            )
        if refuse_unknown and key not in own:
            nearest = difflib.get_close_matches(key, list(own), n=3, cutoff=0.5)
            shown = ", ".join(repr(own[k]) for k in nearest) or "none close"
            raise ScopingError(
                f"frameworks.scoping.{framework}.{field}: {declared!r} is not "
                f"{_LEVEL_KEYS[field]} in the loaded {framework} catalog (nearest: {shown})."
            )
        keys.add(key)
    return keys


def _scoped_requirements(
    controls: list[Control], framework: str, scope: LevelScope, *, refuse_unknown: bool = True
) -> tuple[list[str], dict[str, str], dict[str, list[tuple[str, str]]]]:
    """The requirement ids of `controls` that `scope` counts; the ones
    counted at a lower maturity level than declared, with why; and every
    other requirement, by the kind of reason it is not counted, with why.

    Each requirement lands in exactly one of `counted` and the scoped-out
    kinds, so the two together are the catalog's whole requirement set:
    nothing a scope leaves out goes unnamed (80's ruling on #5).

    Overlays and add-ons are matched against the catalog's OWN labels of
    their kind; one that matches none is refused, naming the nearest labels
    it has, because a misspelt one would otherwise count nothing, silently.
    One declared under the other kind's key is refused, naming the key it
    belongs under: the overlays key turns a republished level on, and the
    add-ons key narrows native ones, so neither may stand for the other.
    `refuse_unknown`
    False skips that refusal, for one control read alone, whose own labels are
    not the catalog's (`in_scope_requirements`; `processing_view` refuses
    against the whole catalog first)."""
    overlay_labels = {
        _label_key(r.level): r.level
        for c in controls
        for r in c.requirements
        if r.level_kind not in (MATURITY, ADDON)
    }
    addon_labels = {
        _label_key(r.level): r.level
        for c in controls
        for r in c.requirements
        if r.level_kind == ADDON
    }
    wanted = _declared_keys(
        framework, scope.overlays, "overlays", overlay_labels, addon_labels, refuse_unknown
    )
    addons = (
        None
        if scope.addons is None
        else _declared_keys(
            framework, scope.addons, "addons", addon_labels, overlay_labels, refuse_unknown
        )
    )

    counted: list[str] = []
    stood_in: dict[str, str] = {}
    scoped_out: dict[str, list[tuple[str, str]]] = {}

    def leave_out(kind: str, requirement_id: str, why: str) -> None:
        scoped_out.setdefault(kind, []).append((requirement_id, why))

    for control in controls:
        maturity = [r for r in control.requirements if r.level_kind == MATURITY]
        if scope.maturity is None:
            # No maturity declared: every maturity statement counts, as with
            # no scope at all, numbered or not. Only overlays are scoped.
            counted.extend(r.requirement_id for r in maturity)
        else:
            numbered: list[tuple[int, Requirement]] = []
            for r in maturity:
                n = _maturity_number(r.level)
                if n is None:
                    leave_out(
                        UNNUMBERED,
                        r.requirement_id,
                        f"{r.level!r} cannot be placed against Level {scope.maturity}",
                    )
                else:
                    numbered.append((n, r))
            eligible = [(n, r) for n, r in numbered if n <= scope.maturity]
            chosen = None
            if eligible:
                level, chosen = max(eligible, key=lambda pair: pair[0])
                counted.append(chosen.requirement_id)
                if level < scope.maturity:
                    stood_in[chosen.requirement_id] = (
                        f"{chosen.level}: no Level {scope.maturity} statement for "
                        f"{control.control_id}"
                    )
            for n, r in numbered:
                if r is chosen:
                    continue
                if chosen is None:
                    leave_out(
                        NO_STATEMENT_AT_OR_BELOW,
                        r.requirement_id,
                        f"{r.level}: {control.control_id} has no statement at or below "
                        f"Level {scope.maturity}",
                    )
                elif n > scope.maturity:
                    leave_out(ABOVE_DECLARED, r.requirement_id, f"{r.level}")
                else:
                    leave_out(
                        SUPERSEDED,
                        r.requirement_id,
                        f"{r.level}: {chosen.level} is counted for {control.control_id}",
                    )
        for r in control.requirements:
            if r.level_kind == MATURITY:
                continue
            if r.level_kind == ADDON:
                if addons is None or _label_key(r.level) in addons:
                    counted.append(r.requirement_id)
                else:
                    leave_out(ADDON_NOT_DECLARED, r.requirement_id, r.level)
            elif _label_key(r.level) in wanted:
                counted.append(r.requirement_id)
            else:
                leave_out(OVERLAY_NOT_DECLARED, r.requirement_id, r.level)
    return counted, stood_in, scoped_out


def scoped_out_levels(
    controls: list[Control], scopes: dict[str, LevelScope]
) -> dict[tuple[str, str], str]:
    """`{(framework key, requirement id): why}` for every level requirement
    `scopes` leave out, by the rule `coverage` counts with. A framework
    with no entry in `scopes` reads as `UNDECLARED` (982), so its overlays
    are left out as `OVERLAY_NOT_DECLARED` and its add-ons are counted.

    For synthesis (#416): a level statement coverage does not count is not
    sent to the model either, so the two never disagree about which levels
    apply.

    A scope key naming no loaded per-level framework is NOT refused here
    (9b on PR 419): `synthesize` loads the catalogs a run lists, a subset by
    design, so a key for a catalog left out of this run is not a typo.
    `coverage` counts every loaded catalog and still refuses one."""
    by_framework: dict[str, list[Control]] = {}
    for control in controls:
        if control.requirements:
            by_framework.setdefault(normalize_framework(control.framework), []).append(control)
    out: dict[tuple[str, str], str] = {}
    for framework, scoped in by_framework.items():
        _, _, scoped_out = _scoped_requirements(scoped, framework, scope_for(scopes, framework))
        for kind, pairs in scoped_out.items():
            for requirement_id, why in pairs:
                out[(framework, requirement_id)] = f"{kind}: {why}"
    return out


def refuse_unmatched_scopes(scopes: dict[str, LevelScope], per_level: set[str]) -> None:
    """Refuse a declared key that names no loaded per-level framework (1d
    on #461): `hitrust` normalizes to `hitrust`, but the importer writes
    `HITRUST-CSF`, so the scope was skipped in silence and the report then
    told the user who declared it that nothing was declared. With no
    per-level framework loaded at all there is no level line to mislead,
    so a declaration is simply unused. `per_level` is the loaded per-level
    framework keys."""
    unmatched = sorted(set(scopes) - per_level)
    if unmatched and per_level:
        raise ScopingError(
            f"frameworks.scoping names {', '.join(unmatched)}, which is not a loaded "
            f"per-level framework; the loaded ones are {', '.join(sorted(per_level))}. "
            "Use that key."
        )


#: What a per-level framework with no `frameworks.scoping` block is read at
#: (982): every maturity statement, every add-on, no overlay.
UNDECLARED = LevelScope()


def config_scopes() -> dict[str, LevelScope]:
    """`level_scopes` of the config on disk, read as coverage reads it: a
    config that cannot be read is named in a warning and read as `{}`."""
    from policyforge.frameworks.registry import config_or_defaults

    return level_scopes(config_or_defaults("level scoping was read"))


def scoping_record(scopes: dict[str, LevelScope]) -> dict:
    """`scopes` as `map` stamps them beside `crosswalk.json` (982/15052): the
    stored crosswalk is the processing view, so it is current only while the
    declared scoping is the one it was built under. Canonical: keyed and
    listed in order, so the same declaration records the same way."""
    return {
        key: {
            "maturity": scope.maturity,
            "addons": None if scope.addons is None else sorted(scope.addons),
            "overlays": sorted(scope.overlays),
        }
        for key, scope in sorted(scopes.items())
    }


def reference_crosswalk(
    crosswalk: dict[str, dict[str, list[str]]],
    reference: dict[tuple[str, str], tuple[str, Requirement]],
) -> dict[str, dict[str, list[str]]]:
    """The rows of `crosswalk` (built from whole catalogs) that name a
    statement in `reference` (`reference_index`): what `map` writes to
    `crosswalk.reference.json`, beside the processing view (982/15052)."""
    out: dict[str, dict[str, list[str]]] = {}
    for anchor, by_framework in crosswalk.items():
        for framework, ids in by_framework.items():
            held = [i for i in ids if (framework, i) in reference]
            if held:
                out.setdefault(anchor, {})[framework] = held
    return out


def scope_for(scopes: dict[str, LevelScope], framework: str) -> LevelScope:
    """`framework`'s declared scope, or `UNDECLARED`. `framework` is a
    `normalize_framework` key, as `level_scopes` files them."""
    return scopes.get(framework, UNDECLARED)


def in_scope_requirements(control: Control, scopes: dict[str, LevelScope]) -> list[Requirement]:
    """The statements of `control` its framework's scope counts, in the
    catalog's order: the requirement statements the engine processes.

    `scopes` is `level_scopes(config)`; `{}` reads every per-level framework
    at `UNDECLARED`. A declared overlay is matched by label, not refused here:
    one control's labels are not its catalog's, and `processing_view`
    refuses a misspelt overlay against the catalog."""
    if not control.requirements:
        return []
    framework = normalize_framework(control.framework)
    counted, _, _ = _scoped_requirements(
        [control], framework, scope_for(scopes, framework), refuse_unknown=False
    )
    kept = set(counted)
    return [r for r in control.requirements if r.requirement_id in kept]


def reference_requirements(control: Control, scopes: dict[str, LevelScope]) -> list[Requirement]:
    """The statements of `control` its scope does not count: stored for
    reference, never processed. With `in_scope_requirements`, every statement
    the catalog holds, each in exactly one."""
    kept = {id(r) for r in in_scope_requirements(control, scopes)}
    return [r for r in control.requirements if id(r) not in kept]


def processing_view(controls: list[Control], scopes: dict[str, LevelScope]) -> list[Control]:
    """`controls` as the engine processes them: each per-level control
    narrowed to `in_scope_requirements`, every other control as it is.

    A narrowed control is a copy carrying the original's `loaded_from`, so
    its catalog's license travels with it; a control that loses nothing is
    the same object. A declared overlay naming no level of its loaded catalog
    is refused (`ScopingError`), as `coverage` refuses it; a scope key naming
    no loaded catalog is not, since a command may load a subset."""
    by_framework: dict[str, list[Control]] = {}
    for control in controls:
        if control.requirements:
            by_framework.setdefault(normalize_framework(control.framework), []).append(control)
    for framework, rows in by_framework.items():
        if framework in scopes:
            _scoped_requirements(rows, framework, scopes[framework])
    out: list[Control] = []
    for control in controls:
        if not control.requirements:
            out.append(control)
            continue
        kept = in_scope_requirements(control, scopes)
        if len(kept) == len(control.requirements):
            out.append(control)
            continue
        out.append(replace_row(control, requirements=kept))
    return out


def reference_index(
    controls: list[Control], scopes: dict[str, LevelScope]
) -> dict[tuple[str, str], tuple[str, Requirement]]:
    """`{(framework key, requirement id): (catalog name, statement)}` for
    every statement `controls` hold that `scopes` do not count. Read from
    WHOLE catalogs: a known id stays known (982), so a reader can say an id
    is reference only rather than that no catalog holds it."""
    out: dict[tuple[str, str], tuple[str, Requirement]] = {}
    for control in controls:
        key = normalize_framework(control.framework)
        for r in reference_requirements(control, scopes):
            out.setdefault((key, r.requirement_id), (control.framework, r))
    return out


def reference_note(catalog: str, key: str, requirement: Requirement) -> str:
    """What every reader says of a statement its scope does not count, in
    one wording: an overlay is turned on by name; an add-on is left out by
    the declared add-ons list; a maturity statement is left out by the
    declared maturity level."""
    said = f"{catalog} {requirement.requirement_id} is a {requirement.level} statement"
    if requirement.level_kind == MATURITY:
        return (
            f"{said}, which frameworks.scoping.{key}.maturity leaves out, so it is reference only"
        )
    if requirement.level_kind == ADDON:
        return (
            f"{said}, an add-on level frameworks.scoping.{key}.addons does not list, so it is "
            f"reference only: add {requirement.level!r} there to process it"
        )
    return (
        f"{said}, which is reference only: declare {requirement.level!r} under "
        f"frameworks.scoping.{key}.overlays to process it"
    )
