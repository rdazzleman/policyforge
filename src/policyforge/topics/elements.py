"""Each element of a framework, as the Standards state it (`coverage --by-element`, 175).

`coverage` answers whether a topic owns a requirement; `satisfies` answers
what one document cites. Neither says whether the program's Standards
*bind* the organization to each requirement a framework states, which is the
question an assessor walking a framework's list asks. This does, element by
element.

**An element is a requirement as `crosswalk.propose.requirements_of` yields
it**, the unit an overlay maps (897): each row, each of its enhancements
(HIPAA's implementation specifications) and, for a catalog stated per level,
each requirement statement in place of its row. Each one is exactly one of:

- **bound**: a Standard sentence citing it binds (`content.deontic`: an
  obligation or a prohibition);
- **cited but weak**: Standard sentences cite it and none binds: a
  "should", a "may", a statement of fact, or an imperative, which `deontic`
  never counts as binding (604);
- **uncited**: no Standard sentence cites it;
- **scoped out** by `frameworks.scoping`, with why, by the rule `coverage`
  counts with (`coverage.scoped_out_levels`);
- **vacated**: text a court vacated, which `requirements_of` does not yield.

So the five sum to the framework's element count. A citation is resolved as
`satisfies` resolves it (`satisfies.cited_in`): a part the catalog doesn't
carry stands for the element enclosing it, or for nothing, and never for an
element of its own. A cited id that is no element (a per-level catalog's row,
`01.a`, whose statements are its elements) is named and counted in none.

**A framework none of whose rows carries an element below it** is named as
"no elements published" and not counted: its rows are all it publishes, and
splitting their text into elements would invent them. **A framework stating
outcomes or suggestions** (`crosswalk.overlay.NON_BINDING_FRAMEWORKS`) is
named and not classified: none of its text binds, so a sentence that doesn't
bind is the right rendering of it, not a weak one.

**Names keying alike are one framework**, as a citation resolves them
(`normalize_framework`; its first-word fallback files `Synthetic Rows` and
`Synthetic Levels` under one key), and the report names the collision on its
own line before counting them together (80 on PR 916): a silent merge would
hide whose rows are whose.

Only Standards are read, with their source blocks blanked (`deontic.analyze`).
Ids, counts and line numbers only: no requirement text and no sentence of a
document, so a licensed catalog's words never reach the report. No model call
and no network.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from policyforge.mapping.crosswalk import normalize_framework

#: Ids listed per class without `--show-all`, as `coverage` lists its own.
SHOWN = 12


@dataclass
class FrameworkElements:
    """One framework's elements, by class."""

    #: As its catalog names it.
    framework: str
    #: The key its citations resolve under (`normalize_framework`).
    key: str = ""
    #: Every loaded name keying to `key`, `framework` first, where there are
    #: two or more: the collision the report names before counting them.
    keyed_alike: list[str] = field(default_factory=list)
    total: int = 0
    bound: list[str] = field(default_factory=list)
    weak: list[str] = field(default_factory=list)
    uncited: list[str] = field(default_factory=list)
    #: (id, why) for each element `frameworks.scoping` leaves out.
    scoped_out: list[tuple[str, str]] = field(default_factory=list)
    vacated: list[str] = field(default_factory=list)
    #: {weak element id: "path:line"}, the first Standard sentence citing it,
    #: so a reader can be pointed at the sentence to strengthen.
    weak_at: dict[str, str] = field(default_factory=dict)
    #: Cited ids of this catalog that are no element: counted in none.
    not_elements: list[str] = field(default_factory=list)
    #: False where no row carries an element below it: nothing is counted.
    published: bool = True
    #: False for a framework stating outcomes or suggestions: not classified.
    binding: bool = True


@dataclass
class ElementReport:
    content_dir: str
    #: How many Standards were read.
    standards: int
    frameworks: list[FrameworkElements] = field(default_factory=list)


def element_report(
    controls,
    documents,
    *,
    content_dir: str = "",
    scopes: dict | None = None,
    vacated: dict | None = None,
) -> ElementReport:
    """Each loaded framework's elements, classified by the Standards among
    `documents` (`content.tree.ContentDocument`s).

    `scopes` is `coverage.level_scopes` and `vacated` is
    `frameworks.vacated.declared_vacated`, each defaulting to config and the
    manifests on disk. A declared scope naming no loaded per-level framework
    is refused, as `coverage` refuses it (`ScopingError`)."""
    from policyforge.content.deontic import analyze
    from policyforge.crosswalk.overlay import NON_BINDING_FRAMEWORKS
    from policyforge.crosswalk.propose import requirements_of
    from policyforge.frameworks.registry import config_or_defaults
    from policyforge.topics.coverage import (
        level_scopes,
        refuse_unmatched_scopes,
        scoped_out_levels,
    )
    from policyforge.topics.satisfies import catalog_scope, cited_in

    if scopes is None:
        scopes = level_scopes(config_or_defaults("level scoping was read"))
    if vacated is None:
        from policyforge.frameworks.vacated import declared_vacated

        vacated = declared_vacated(config_or_defaults("vacated paragraphs were read"))

    rows: dict[str, list] = {}
    for control in controls:
        rows.setdefault(normalize_framework(control.framework), []).append(control)
    refuse_unmatched_scopes(
        scopes, {key for key, held in rows.items() if any(c.requirements for c in held)}
    )
    scoped_out = scoped_out_levels(controls, scopes)

    scope = catalog_scope(controls)
    standards = [d for d in documents if d.tier == "standard"]
    #: {(catalog, id): whether a sentence citing it binds}
    binds: dict[tuple[str, str], bool] = {}
    first_weak: dict[tuple[str, str], str] = {}
    for document in standards:
        for statement in analyze(document.body):
            if not statement.citations:
                continue
            for key in cited_in(statement.citations, scope):
                if statement.binds:
                    binds[key] = True
                    continue
                binds.setdefault(key, False)
                first_weak.setdefault(
                    key,
                    f"{document.relative_path}:{statement.line + document.body_offset}",
                )

    report = ElementReport(content_dir=content_dir, standards=len(standards))
    for key, held in sorted(rows.items()):
        # One framework per key, as a citation resolves it: names keying alike
        # are one framework, named as its first row names it, with each name's
        # elements counted (`requirements_of` takes one name, case-folded).
        spelled = {c.framework.casefold(): c.framework for c in reversed(held)}
        names = list(dict.fromkeys(c.framework.casefold() for c in held))
        found = FrameworkElements(framework=held[0].framework, key=key)
        if len(names) > 1:
            found.keyed_alike = [spelled[n] for n in names]
        report.frameworks.append(found)
        if key in NON_BINDING_FRAMEWORKS:
            found.binding = False
            continue
        if not any(c.enhancements or c.requirements for c in held):
            found.published = False
            continue
        every = [r.requirement_id for n in names for r in requirements_of(held, n, vacated={})]
        kept = {r.requirement_id for n in names for r in requirements_of(held, n, vacated=vacated)}
        found.total = len(every)
        for rid in every:
            cited = binds.get((key, rid))
            if rid not in kept:
                found.vacated.append(rid)
            elif (key, rid) in scoped_out:
                found.scoped_out.append((rid, scoped_out[(key, rid)]))
            elif cited is True:
                found.bound.append(rid)
            elif cited is False:
                found.weak.append(rid)
                found.weak_at[rid] = first_weak[(key, rid)]
            else:
                found.uncited.append(rid)
        elements = set(every)
        found.not_elements = sorted(
            rid for catalog, rid in binds if catalog == key and rid not in elements
        )
    return report


def _ids(ids: list[str], show_all: bool) -> str:
    shown = ids if show_all else ids[:SHOWN]
    more = len(ids) - len(shown)
    return ", ".join(shown) + (f" ... and {more} more (--show-all)" if more else "")


def format_elements(report: ElementReport, *, show_all: bool = False) -> str:
    """The report as text: counts per framework, then the ids that need work."""
    lines = [
        f"Elements as the Standards state them: {report.standards} Standard(s) read in "
        f"{report.content_dir}. Bound: a Standard sentence citing it binds. Cited but weak: "
        "cited, and no citing sentence binds. Uncited: no Standard sentence cites it.",
    ]
    for found in report.frameworks:
        lines.append("")
        if found.keyed_alike:
            lines.append(
                f"{', '.join(found.keyed_alike)} key alike as {found.key!r}, so their "
                f"citations resolve as one framework; counted together as {found.framework}."
            )
        if not found.binding:
            lines.append(
                f"{found.framework}: states outcomes or suggestions, not obligations; "
                "not classified."
            )
            continue
        if not found.published:
            lines.append(
                f"{found.framework}: no elements published (no row carries one below it); "
                "not counted."
            )
            continue
        counts = (
            f"bound {len(found.bound)}, cited but weak {len(found.weak)}, "
            f"uncited {len(found.uncited)}"
        )
        if found.scoped_out:
            counts += f", scoped out {len(found.scoped_out)}"
        if found.vacated:
            counts += f", vacated {len(found.vacated)}"
        lines.append(f"{found.framework}: {found.total} element(s): {counts}.")
        if found.weak:
            lines.append("  Cited but weak, each with the first sentence citing it:")
            shown = found.weak if show_all else found.weak[:SHOWN]
            lines.extend(f"    {rid}  {found.weak_at[rid]}" for rid in shown)
            if len(shown) < len(found.weak):
                lines.append(f"    ... and {len(found.weak) - len(shown)} more (--show-all)")
        if found.uncited:
            lines.append(f"  Uncited: {_ids(found.uncited, show_all)}")
        if found.scoped_out:
            why = [f"{rid} ({reason})" for rid, reason in found.scoped_out]
            lines.append(f"  Scoped out by frameworks.scoping: {_ids(why, show_all)}")
        if found.vacated:
            lines.append(f"  Vacated, not classified: {_ids(found.vacated, show_all)}")
        if found.not_elements:
            lines.append(
                f"  Cited, and no element (its elements are below it), so counted in none: "
                f"{_ids(found.not_elements, show_all)}"
            )
    return "\n".join(lines)
