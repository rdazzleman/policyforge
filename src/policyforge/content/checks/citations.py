"""Checks on what documents cite: tags against the synthesis and the catalogs,
uncited and unanchored text, and vacated paragraphs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..tags import source_tags
from ..tree import ContentDocument
from .report import ERROR, WARNING, Finding, _at_line


def _check_citations(documents: list[ContentDocument], synthesis_dir: Path) -> list[Finding]:
    """Framework tags in the synthesis must survive into the document.

    The generated document is prose written from a synthesis; the synthesis
    is the requirement list with its provenance attached. A tag that exists
    in one and not the other means the traceability an assessor needs was
    dropped somewhere between them, which is a compliance defect rather than
    a formatting one — and it is invisible in a diff of the prose.

    **Compared by citation, not by tag text** (#17). `generate` rewrites a
    Standard's tags into the confirmed form (`content.sources
    .normalize_tag`), so `[NIST 800-53 IR-1 | ARC-AMPE IR-1]` arrives as
    `[NIST IR-1 | ARC-AMPE]`: different text, the same citations. Each side
    is read into (catalog, id) pairs against every catalog on disk, and a
    tailoring's id counts as kept when its 800-53 twin is (`covered`).

    **An entry of a source block counts as present** (618, product's ruling
    8443, point 3), in this rule only. `generate` takes a mapped id off a
    line that is not its catalog's wording once a block lists it, at the
    id's first citation in the document (944;
    `content.sources.drop_unworded_mapped_ids`), so the block is where that
    id is cited, at the control level. A block names its catalog by the
    name `normalize_framework` keys it from.
    """
    from policyforge.content.sources import (
        citation_keys,
        covered,
        parse_source_blocks,
        tailorings,
    )
    from policyforge.content.tags import disk_scope, source_tags
    from policyforge.mapping.crosswalk import normalize_framework

    if not synthesis_dir.exists():
        return []
    scope = disk_scope()
    tailored = tailorings(scope)

    def keys(text: str) -> set[tuple[str, str]]:
        return {key for tag in source_tags(text) for key in citation_keys(tag, scope)}

    def listed(text: str) -> set[tuple[str, str]]:
        return {
            (normalize_framework(block.name), entry.id)
            for block in parse_source_blocks(text)
            if block.name
            for entry in block.entries
        }

    findings: list[Finding] = []
    for doc in documents:
        # A Policy drops framework/control citations by design: "that
        # traceability lives in the Standard" (`policy_writer`'s docstring). Once
        # `check` could read a generated Policy as one (#411), this rule was
        # still warning on the citations it deliberately leaves out.
        if doc.tier == "policy":
            continue
        source = synthesis_dir / f"{doc.slug}.md"
        if not source.exists():
            continue
        expected = keys(source.read_text(encoding="utf-8"))
        present = keys(doc.cited_body) | listed(doc.cited_body)
        missing = sorted(
            f"{catalog} {rid}" if catalog else rid
            for catalog, rid in expected
            if not covered((catalog, rid), present, tailored)
        )
        if missing:
            shown = ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")
            findings.append(
                Finding(
                    doc.relative_path,
                    f"is missing {len(missing)} citation(s) its synthesis carries: {shown}",
                    WARNING,
                    cited=tuple(missing[:5]),
                )
            )
    return findings


def _check_element_citations(
    documents: list[ContentDocument], synthesis_dir: Path | None
) -> list[Finding]:
    """A statement with accepted elements is cited element by element (983).

    A statement the organization broke down (`config/elements/`, accepted and
    unchanged; `frameworks.elements`) is cited when the document cites each
    of its elements by label, `[HITRUST 01.a Level 1 #2]` (983/15402). Whether
    the line carrying a label states that element is not read here (618):
    `content/attribution.py` measures that, apart from `check` (1010). For each
    such statement the synthesis carries, the document is named with the
    elements it doesn't cite, by label. Citing the statement alone cites none
    of them. A statement with no accepted set is measured whole, by
    `_check_citations`, as before. A source block's entries don't count here,
    unlike `_check_citations`'s: the block lists every element of a statement
    it lists, so counting it would pass every document.

    **Graded by the synthesis** (15402): an error where the synthesis records
    the set in use (`frameworks.elements.SYNTHESIS_KEY`), a warning where it
    records none or another one, since that synthesis was never asked for
    them. A Policy cites nothing by design and is skipped.

    A label naming no element in use, `#4` of a statement whose elements are
    #1 to #3, or any number of a statement whose framework has a breakdown and
    whose statement has no accepted set in use, is named too: an error and a
    warning. A number withdrawn from the statement's set (`ElementSet.retired`)
    is a warning naming it (983/15417): it named an element once. With no
    breakdown file the rule reads nothing and reports nothing, so a project
    with none is checked as before.
    """
    from policyforge.content.sources import citation_keys, element_citations
    from policyforge.content.tags import disk_scope, source_tags
    from policyforge.frameworks.elements import (
        SYNTHESIS_KEY,
        configured_elements,
        label,
        set_digest,
    )
    from policyforge.textfile import loads_frontmatter

    in_use = configured_elements()
    if not in_use.frameworks:
        return []
    scope = disk_scope()
    findings: list[Finding] = []
    for doc in documents:
        if doc.tier == "policy":
            continue
        written = {
            key for tag in source_tags(doc.cited_body) for key in element_citations(tag, scope)
        }
        for catalog, rid, number in sorted(written):
            if catalog not in in_use.frameworks:
                continue
            have = in_use.sets.get((catalog, rid))
            if have and any(e.number == number for e in have):
                continue
            shown = label(rid, number)
            withdrawn = number in in_use.retired.get((catalog, rid), ())
            if withdrawn:
                message = (
                    f"cites {shown}, an element withdrawn from {catalog} {rid}'s breakdown; "
                    "its number names no element now and is never given to another"
                )
            elif have:
                message = (
                    f"cites {shown}, which names no element: {catalog} {rid} has "
                    f"{len(have)} elements (the organization's breakdown), "
                    f"{', '.join(f'#{e.number}' for e in have)}"
                )
            else:
                message = (
                    f"cites {shown}, but {catalog} {rid} has no accepted elements "
                    "(the organization's breakdown) in use, so the number names nothing"
                )
            grade = ERROR if have and not withdrawn else WARNING
            findings.append(Finding(doc.relative_path, message, grade, cited=(shown,)))
        if synthesis_dir is None:
            continue
        source = synthesis_dir / f"{doc.slug}.md"
        if not source.exists():
            continue
        text = source.read_text(encoding="utf-8")
        expected = {key for tag in source_tags(text) for key in citation_keys(tag, scope)}
        recorded = loads_frontmatter(text).metadata.get(SYNTHESIS_KEY)
        recorded = recorded if isinstance(recorded, dict) else {}
        for catalog, rid in sorted(expected):
            have = in_use.sets.get((catalog, rid))
            if not have:
                continue
            cited = {n for c, r, n in written if (c, r) == (catalog, rid)}
            missed = [label(rid, e.number) for e in have if e.number not in cited]
            if not missed:
                continue
            asked = recorded.get(catalog)
            asked = isinstance(asked, dict) and asked.get(rid) == set_digest(have)
            message = (
                f"cites {len(have) - len(missed)} of {len(have)} elements (the organization's "
                f"breakdown) of {catalog} {rid}; not cited: {', '.join(missed)}"
            )
            if not asked:
                message += (
                    " (a warning: its synthesis was made before this set was accepted; "
                    "synthesize it again and they are errors)"
                )
            findings.append(
                Finding(
                    doc.relative_path,
                    message,
                    ERROR if asked else WARNING,
                    cited=tuple(missed),
                )
            )
    return findings


#: Tiers whose sentences are supposed to bind. A Policy states principles
#: and may legitimately say "should"; a Standard is what an assessor asks
#: for evidence against, and a Procedure is a set of steps somebody
#: follows.
_BINDING_TIERS = frozenset({"standard", "procedure"})


def _check_uncited(documents: list[ContentDocument]) -> list[Finding]:
    """A Standard or Procedure that cites no framework requirement at all.

    The tag is the whole traceability story: it is how a document says
    which control it answers for, and how `satisfies`, `drift` and the
    edit path find it. A Standard with no tag anywhere is not a document
    with weak traceability, it is a document with none — and the two ways
    that happens are both worth seeing. Either the generation was cut off
    part-way, or the citations were written and then lost in an edit.

    **Tier-scoped, and the scoping is the whole check.** A Policy states
    what the organization intends and cites nothing by design: in the
    bundled 20-topic starter set all nineteen Policies carry no tag, so an
    unscoped version of this rule would report nineteen documents that are
    exactly as they should be, and a check that is wrong nineteen times out
    of twenty-one gets switched off in a week. Scoped to Standards and
    Procedures it reports two documents in that same set, and both are real:
    one Standard truncated mid-sentence at 1,066 bytes, and one full-length
    Procedure whose tags are simply absent. Found by policyforge-b5 while
    reconciling the citation measurement.

    A warning rather than an error, for the reason the tier and owner rules
    are warnings: a hand-written Standard that has not been mapped to a
    framework yet is a normal thing to have in a tree mid-migration, and a
    gate that cannot be satisfied gets turned off rather than fixed.
    """
    findings: list[Finding] = []
    for doc in documents:
        if doc.tier not in _BINDING_TIERS or source_tags(doc.cited_body):
            continue
        findings.append(
            Finding(
                doc.relative_path,
                f"is a {doc.tier} that cites no framework requirement, so nothing "
                "traces it back to a control — check whether it was cut short or "
                "whether its citations were dropped",
                WARNING,
            )
        )
    return findings


def _check_anchor_gaps(
    documents: list[ContentDocument], registry, config: dict | None
) -> list[Finding]:
    """A topic's anchors that none of its Standards and Procedures cites
    (602), in the words `satisfies` prints them.

    A model that drops controls leaves a Standard that reads whole and
    misses part of its topic; `satisfies` showed the gap, and `check`, the
    command the help says to run before publishing, didn't. Read with
    `satisfies`' own instrument (`cited_anchors`), so the ids are the same.

    **Settled across the topic, said once** (product's ruling on 602,
    8376): a Procedure not citing what its Standard cites is the tiers
    working as designed, so the topic's Standards and Procedures are
    searched together, and the gap is reported on the topic's Standard, or
    on its Procedure when it has none, never the same ids on two documents.
    Policies are skipped, as `_check_uncited` skips them: they cite nothing
    by design. A warning, as `_check_uncited` is one.

    **Only the anchors the program's catalogs hold** (product's ruling on
    602, 8384): a topic's anchor is looked for when its catalog is one of
    `_program_catalogs`, the set `generate` drafts from (it reads the
    catalogs `synthesize` drew from `program.catalogs`). 800-53 is on disk
    in every project, and a HIPAA citation never answers for an 800-53
    anchor (#335), so against every catalog on disk a HIPAA-only program
    would be warned on every topic, every run. A topic none of whose anchors
    the program holds gets nothing from this rule. Whether a bracket is a
    citation is still read against every catalog on disk (`disk_scope`), as
    `check`'s other rules read it.

    `registry` is `topics.registry.Registry`, or None, and then nothing is
    reported, since no topic's anchors are known.
    """
    if registry is None:
        return []
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.ingest.schema import load_controls
    from policyforge.topics.satisfies import (
        ANCHOR_GAP_WHY,
        anchor_gap_heading,
        anchor_gaps,
        anchor_ids,
        cited_anchors,
        searched_scope,
        topic_anchors,
        topic_slug,
    )

    from ..tags import disk_scope

    anchors_of = topic_anchors(registry)
    binding = [
        (doc, topic_slug(doc, anchors_of))
        for doc in sorted(documents, key=lambda d: d.relative_path)
        if doc.tier in _BINDING_TIERS
    ]
    if not any(slug in anchors_of for _, slug in binding):
        return []
    loaded, _unresolved = _program_catalogs(config, catalogs_by_id(config))
    held = anchor_ids(
        control
        for catalog in loaded.values()
        if catalog.has_controls
        for control in load_controls(catalog.controls_path)
    )
    anchors_of = {
        slug: kept
        for slug, anchors in anchors_of.items()
        if (kept := [a for a in anchors if a in held])
    }
    binding = [(doc, slug) for doc, slug in binding if slug in anchors_of]
    if not binding:
        return []
    scope = disk_scope()
    gaps = anchor_gaps(((slug, cited_anchors(doc, scope)) for doc, slug in binding), anchors_of)
    findings: list[Finding] = []
    for slug, (missing, count) in gaps.items():
        if not missing:
            continue
        # The Standard first, then the Procedure; by path within a tier.
        doc = min((d for d, s in binding if s == slug), key=lambda d: d.tier != "standard")
        findings.append(
            Finding(
                doc.relative_path,
                f"{anchor_gap_heading(missing, searched_scope(count))}: {', '.join(missing)}. "
                + ANCHOR_GAP_WHY,
                WARNING,
            )
        )
    return findings


#: What a bare `NIST` part's id begins with when it cites SP 800-53 (#538,
#: product's rulings 7658 and 7778): a control id, two letters, a hyphen and
#: digits, case-folded. Read with `match` on what follows `NIST` or one of
#: 800-53's declared `citation_names`, so it is a prefix: whatever follows the
#: id (an enhancement, a statement part, a baseline word, a list) is the tag
#: grammar's business, not this check's, and `[NIST SI-6 High]` is an 800-53
#: citation. Assumes every 800-53 family id is two letters, as Rev 5's twenty
#: are, and that no other NIST framework's ids start with two letters and a
#: hyphen (CSF's `PR.AA-01` and 800-171's `3.1.1` don't). Whether the cited
#: control exists in the loaded revision is `_check_cited_ids_absent`'s rule
#: (#603), not this one.
_NIST_800_53_ID_RE = re.compile(r"[A-Z]{2}-[0-9]+(?![0-9])", re.IGNORECASE)


def _program_catalogs(config: dict | None, all_catalogs: dict) -> tuple[dict, list[str]]:
    """({id: catalog} the program has loaded, the `program.catalogs`
    entries that name nothing on disk): `program.catalogs` in config when
    set, each a framework id of `all_catalogs` (`catalogs_by_id`) or a path
    to a controls.json, else every catalog on disk that has controls (#479).
    Read by the citation rule and the anchor-gap rule alike, so the two
    can't disagree about what the program holds."""
    from policyforge.frameworks.registry import load_framework

    program = config.get("program") if isinstance(config, dict) else None
    configured = program.get("catalogs") if isinstance(program, dict) else None
    if not (configured and isinstance(configured, list)):
        return {cat_id: f for cat_id, f in all_catalogs.items() if f.has_controls}, []
    loaded_by_id: dict = {}
    unresolved: list[str] = []
    from policyforge.frameworks.pins import entry_names

    for name in entry_names(configured):
        cat = all_catalogs.get(name)
        if cat is not None and cat.has_controls:
            loaded_by_id[cat.id] = cat
        elif Path(name).is_file():
            fw = load_framework(Path(name).parent)
            loaded_by_id[fw.id or name] = fw
        else:
            unresolved.append(name)
    return loaded_by_id, unresolved


def _names_a_catalog(written: str, names: set[str]) -> bool:
    """Whether `written` is a catalog's name or the words one starts with, at a token
    boundary as `resolve_framework` reads a shorthand. Two catalogs answering still counts:
    `HITRUST` is a framework's name, whichever of them it means (product's 721/10809)."""
    name = written.strip().casefold()
    return bool(name) and any(
        known.startswith(name) and not known[len(name) : len(name) + 1].isalnum() for known in names
    )


def _loaded_catalog_names(loaded_by_id: dict) -> set[str]:
    """Every name a loaded catalog goes by: its manifest `name` and each
    `framework` string its `controls.json` rows carry, as `_catalog_names`
    reads them."""
    from policyforge.ingest.schema import read_catalog

    names: set[str] = set()
    for f in loaded_by_id.values():
        if f.name:
            names.add(f.name)
        if f.has_controls:
            try:
                rows, _ = read_catalog(f.controls_path)
                names.update(
                    str(r.get("framework") or "").strip()
                    for r in rows
                    if isinstance(r, dict) and str(r.get("framework") or "").strip()
                )
            except (OSError, ValueError):
                pass
    return names


def _declared_name_cited(words: list[str], catalogs):
    """The catalog, of `catalogs`, whose declared `citation_names` entry is
    the longest prefix of `words` (the part's words after `NIST`), compared
    case-folded and word by word, so `SP` alone or `800` names nothing and
    `800-53A` isn't `800-53`. On a tie the first catalog given wins. Returns
    (catalog, the words left: its id, possibly none), or (None, `words`)
    when no catalog's name is one."""
    folded = [w.casefold() for w in words]
    best, best_len = None, 0
    for f in catalogs:
        for name in f.citation_names:
            declared = name.casefold().split()
            if len(declared) > best_len and folded[: len(declared)] == declared:
                best, best_len = f, len(declared)
    return best, words[best_len:]


@dataclass
class _LoadedCitations:
    """What `_check_unloaded_framework_citations` read as citations of a
    loaded catalog, for `_check_cited_ids_absent` (#603): the loaded
    catalogs, and each part as (path, line, the part as written, the catalog
    the bare-`NIST` rule attributed it to or None, the words after that
    catalog's name)."""

    catalogs: list = field(default_factory=list)
    parts: list[tuple[str, int, str, object, str]] = field(default_factory=list)
    #: Per document, each statement the declared scope does not process that
    #: it cites in a tag or quotes in a source block (982, 15047): `(catalog
    #: key, requirement id, level, level kind)`. `_reference_citations` makes
    #: them one warning per document.
    reference: dict[str, set[tuple[str, str, str, str]]] = field(default_factory=dict)


def _reference_citations(cited: _LoadedCitations) -> list[Finding]:
    """One warning per document that cites or quotes a reference-only
    statement (product's ruling, 982/15047), with its count.

    A document written before 982 cites the overlay levels every Standard
    then drew on. That is a document to regenerate, not a malformed one, so
    it is a warning, which `check --strict` makes an error. A synthesis
    written after 982, under the scoping still declared, holds no such
    statement, so a document drafted from it is given none. One written
    before 982, or under a scoping since narrowed (eng1 at 985/15096), still
    holds them, and `generate` sends
    what the synthesis file holds: `build` re-runs such a synthesis when the
    stored crosswalk it was written against has changed, but `generate` given
    it directly drafts from it as it stands (eng1 at 985/15085), saying so first
    in one line (`reference_statements_cited`, product's 982/15086)."""
    from policyforge.ingest.schema import OVERLAY

    findings: list[Finding] = []
    for path, held in sorted(cited.reference.items()):
        if not held:
            continue
        levels = {(key, level) for key, _, level, _ in held}
        overlay = all(kind == OVERLAY for _, _, _, kind in held)
        statements = "statement" if len(held) == 1 else "statements"
        kind = "overlay level" if overlay else "level"
        kinds = kind if len(levels) == 1 else f"{kind}s"
        findings.append(
            Finding(
                path,
                f"cites {len(held)} reference-level {statements} on {len(levels)} {kinds}; "
                "regenerate, or declare the levels that apply",
                WARNING,
            )
        )
    return findings


def reference_statements_cited(
    text: str, config: dict | None = None
) -> set[tuple[str, str, str, str]]:
    """The reference-only statements `text`'s tags cite, each `(catalog key,
    requirement id, level, level kind)`, read as `check` reads a Standard's
    tags against the program's catalogs and the declared scoping (product's
    ruling 982/15086, for `generate` reading a synthesis).

    Tags only: a source block is `check`'s other way to quote a statement,
    and a synthesis holds none (none of 933's 25 does; `generate` writes them
    into the document). A config whose scoping can't be read gives the empty
    set here; `check` reports that error itself."""
    path = "synthesis"
    doc = ContentDocument(path=Path(path), relative_path=path, title="", body=text, tier="standard")
    cited = _LoadedCitations()
    _check_unloaded_framework_citations([doc], config, cited)
    _check_cited_ids_absent(cited, config)
    return cited.reference.get(path, set())


def _check_unloaded_framework_citations(
    documents: list[ContentDocument],
    config: dict | None = None,
    into: _LoadedCitations | None = None,
) -> list[Finding]:
    """A citation to a framework the program has not loaded (#479, #538).

    A citation to a catalog that isn't loaded is a fabricated claim about a
    source (the project does not assert what its sources withheld), and is
    reported as an ERROR.

    Derives the allowed set of catalogs from the program's loaded set
    (`program.catalogs` in config when set, else every catalog on disk that
    has controls), never from a constant.

    Case differences (`[Arc-Ampe PE-1]` vs `ARC-AMPE`) pass because framework
    resolution is case-insensitive. Punctuation differences
    (`[HIPAA-Security-Rule 164.308(a)(1)]` vs `HIPAA Security Rule`) fail
    because punctuation is identity-bearing in catalog identifiers.

    Applies to Standards, and to a Procedure that has a `traceability:` block,
    its citations read from the block (`ContentDocument.cited_body`, 536). A
    Procedure without the block (hand-written, imported, or from 1.8) isn't
    checked here, as before 536: its body tags were never read by this check.

    **What it reads, and what it cannot** (b5, measured on probes). It reads a
    tag as `content.tags.source_tags` and `tag_parts` do, so it flags a tag
    part that OPENS with a framework name the program does not hold. It
    does not flag: a tag `source_tags` does not read (a lower-case label,
    `[hitrust 11.a]`); a later part of a merged tag, because the tag grammar
    reads a part that names no framework on disk as a shorthand id of the part
    before it (`[NIST AC-2 | HITRUST 11.a]`), which is the grammar's rule and
    not this check's to override; or a label written with a slash
    (`ISO/IEC 27001`). The framework named in a finding is the first word the
    grammar can split off, so the finding also quotes the citation as written.

    **A citation under a bare `NIST` label** (#538, product's ruling 7778):
    for a part whose first word is `NIST` (`[NIST CSF PR.AA-01]`,
    `[NIST 800-53]`, and `[NIST 800-53 AC-2]`, which the grammar splits as
    `NIST 800-53`), the words after it are matched against the
    `citation_names` declared by every catalog the tool knows, loaded or not
    (the bundled ones and the search paths', `catalogs_by_id`, and any
    loaded by path), longest first and word by word (`_declared_name_cited`;
    product's ruling 7813). A name that matches is the citation's catalog:
    the words left are its id, possibly none, and if that catalog isn't
    loaded the part is reported. So a shorter loaded name can't claim a
    longer unloaded one's citation (`AI RMF` the Playbook's). After one of
    800-53's names, or with no name at all, an id that begins with an
    800-53 control id (`_NIST_800_53_ID_RE`) cites 800-53 when 800-53 is
    loaded; 800-53's name with no id is a citation to it. Anything else is
    reported as an unloaded framework. **Limit:** a catalog the tool has
    never seen declares nothing, so a citation by its name falls to the
    800-53 rule like any other. A later item in a list under one `NIST` label
    (`[NIST AC-2, PR.AA-01]`) is read as `NIST` alone, as before: the first
    item decides.

    A `program.catalogs` entry that names nothing on disk is one error of its
    own, and the per-citation findings are not made against a set that is
    empty because of it: every citation in the tree would otherwise read as
    unloaded.

    `into`, when given, collects every part this rule reads as citing a
    loaded catalog, for `_check_cited_ids_absent` to look its id up in (#603).
    A bare-`NIST` part keeps the catalog this rule attributed it to, and a
    later part of its tag (`[NIST CSF PR.AA-01, PR.AA-02]`) keeps the same
    one: the grammar hands that part on as `NIST PR.AA-02`, which on its own
    would read as 800-53.
    """
    from policyforge.content.tags import known_framework_names, source_tags, tag_parts
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework
    from policyforge.topics.satisfies import named_catalogs, split_citation

    all_catalogs = catalogs_by_id(config)
    loaded_by_id, unresolved = _program_catalogs(config, all_catalogs)

    loaded_catalog_names = _loaded_catalog_names(loaded_by_id)
    loaded_index: dict[str, set[str]] = {}
    for cat_id, f in loaded_by_id.items():
        loaded_index[cat_id] = set()
        if f.key:
            loaded_index[f.key] = set()
        if f.name:
            loaded_index[normalize_framework(f.name)] = set()
    for cat_name in loaded_catalog_names:
        loaded_index[normalize_framework(cat_name)] = set()

    loaded_names = sorted(loaded_by_id.keys())
    program_holds = ", ".join(loaded_names)

    known = known_framework_names() | loaded_catalog_names
    #: Every name a catalog on disk goes by, loaded or not, as a tag's is compared.
    catalog_names = {name.casefold() for name in known}
    for cat_id, catalog in all_catalogs.items():
        catalog_names.update(n.casefold() for n in (cat_id, catalog.key, catalog.name) if n)
    #: Whether SP 800-53, the catalog an 800-53 control id cites, is loaded:
    #: by the key it declares, since `NIST` alone resolves to whichever one
    #: NIST catalog is loaded.
    loaded_800_53 = next((f for f in loaded_by_id.values() if f.key == NIST_ANCHOR), None)
    holds_800_53 = loaded_800_53 is not None
    #: Every catalog whose declared names a bare `NIST` citation is read by,
    #: the loaded ones first so that a loaded copy wins a tie.
    loaded_ids = {id(f) for f in loaded_by_id.values()}
    citable = list(loaded_by_id.values()) + [
        f for f in all_catalogs.values() if id(f) not in loaded_ids
    ]
    findings: list[Finding] = []

    if unresolved:
        findings.append(
            Finding(
                "config/config.yaml",
                "`program.catalogs` names "
                + ", ".join(repr(name) for name in unresolved)
                + ", which is not a catalog on disk or a controls.json path"
                + (
                    "; no catalog is left, so no citation was checked"
                    if not loaded_by_id
                    else f"; the rest were used (program holds: {program_holds})"
                ),
                ERROR,
            )
        )
        if not loaded_by_id:
            return findings
    if into is not None:
        into.catalogs = list(loaded_by_id.values())

    from ..traceability import TRACEABILITY_KEY

    for doc in documents:
        tier = (doc.tier or "").lower()
        if tier == "procedure":
            if not (isinstance(doc.metadata, dict) and TRACEABILITY_KEY in doc.metadata):
                continue
        elif tier != "standard":
            continue
        for line_no, line in enumerate(doc.cited_body.splitlines(), start=1):
            tags = source_tags(line)
            if not tags:
                continue
            seen_on_line: set[str] = set()
            for tag in tags:
                parts = tag_parts(tag, known)
                #: The catalog the tag's last bare-`NIST` part was read as.
                nist_catalog = None
                for part in parts:
                    fw, _, _ = split_citation(part.citation, known)
                    if not fw:
                        continue
                    words = part.citation.split()
                    catalog, after = None, part.citation
                    if words[0].casefold() == "nist" and not part.inherited:
                        named, rest = _declared_name_cited(words[1:], citable)
                        if named is not None and named.key != NIST_ANCHOR:
                            is_loaded = id(named) in loaded_ids
                            nist_catalog = named
                        else:
                            is_loaded = bool(
                                holds_800_53
                                and (
                                    (named is not None and not rest)
                                    or _NIST_800_53_ID_RE.match(" ".join(rest))
                                )
                            )
                            nist_catalog = loaded_800_53
                        catalog, after = nist_catalog, " ".join(rest)
                    else:
                        is_loaded = bool(named_catalogs(fw, loaded_index))
                        if words[0].casefold() == "nist" and nist_catalog is not None:
                            # The grammar hands the label on whole: a later
                            # part of `[NIST 800-53 SC-17, SC-12]` arrives as
                            # `NIST 800-53 SC-12`, so its name comes off too.
                            # One naming another catalog, the `800-53 AC-2` of
                            # `[NIST CSF PR.AA-01, 800-53 AC-2]`, is looked in
                            # that catalog; the grammar has named it as `fw`,
                            # so it is collected only when that one is loaded.
                            again, rest = _declared_name_cited(words[1:], citable)
                            if again is None:
                                catalog, after = nist_catalog, " ".join(words[1:])
                            else:
                                catalog, after = again, " ".join(rest)
                    if is_loaded and into is not None and after:
                        into.parts.append(
                            (doc.relative_path, line_no, part.citation, catalog, after)
                        )
                    # One finding per framework a line names, but every part
                    # still read: `[NIST PR.AA-01] [NIST AC-27]` with CSF not
                    # loaded holds an 800-53 citation `into` wants (#603).
                    if not is_loaded and fw not in seen_on_line:
                        seen_on_line.add(fw)
                        named = f"{fw!r} (as {part.citation!r})"
                        # A name no catalog goes by is a word of the document's, and the
                        # bracket with it (product's 721/10809).
                        a_framework = _names_a_catalog(fw, catalog_names)
                        findings.append(
                            _at_line(
                                doc.relative_path,
                                line_no,
                                f"cites framework {named}, "
                                "which is not one of the program's loaded catalogs "
                                f"(program holds: {program_holds})",
                                quoted=() if a_framework else (named,),
                                cited=(part.citation,) if a_framework else (),
                            )
                        )
    return findings


@dataclass
class _Tailoring:
    """A loaded catalog whose manifest says `tailors:` (product's ruling 8424
    on #603), and the catalog it tailors, for `_check_cited_ids_absent`."""

    #: The name the tailoring's own controls carry, as the messages give it:
    #: `FedRAMP`.
    name: str
    #: The ids it tailors: each control and enhancement carrying the
    #: tailoring's own values or guidance (8439). FedRAMP's 79; the six
    #: parents its ETL emits only to hold a tailored enhancement aren't
    #: among them (`ingest.fedramp`: "FedRAMP says nothing about AC-6").
    tailored: frozenset[str]
    #: Whether any of its rows carries a baseline.
    baselined: bool
    #: The tailored catalog's scope, its controls' name, and its own name.
    base: object
    base_carried: str
    base_shown: str


def _tailoring(f, rows, base, base_rows) -> _Tailoring:
    from policyforge.topics.satisfies import catalog_scope

    items = [(c.control_id, c) for c in rows]
    items += [(e.enhancement_id, e) for c in rows for e in c.enhancements]
    return _Tailoring(
        name=rows[0].framework,
        tailored=frozenset(i for i, x in items if x.parameter_values or x.additional_requirements),
        baselined=any(x.baseline for _, x in items),
        base=catalog_scope(base_rows),
        base_carried=base_rows[0].framework,
        base_shown=base.name or base.key or base.id,
    )


def _check_cited_ids_absent(cited: _LoadedCitations, config: dict | None = None) -> list[Finding]:
    """A citation of a loaded catalog whose id that catalog doesn't hold (#603).

    `[NIST AC-27]` with SP 800-53 Rev 5 loaded names a control the revision
    doesn't have: an ERROR, `line 3: AC-27 is not in NIST SP 800-53 Rev 5
    (cited as 'NIST AC-27')`, naming only the catalog it was looked in
    (product's ruling 8424). A citation of a framework the program hasn't
    loaded is `_check_unloaded_framework_citations`' finding, not this one's,
    so `[HITRUST 11.a]` with no HITRUST catalog gets the 479 message alone.
    The documents are that rule's: Standards, and Procedures with a
    `traceability:` block. One finding per catalog, id and line.

    **Which catalog** is the 479 rule's reading (`into`): a bare-`NIST` part
    is the catalog its declared name or its 800-53 id makes it, and a later
    part of the same tag keeps that catalog. A part of any other framework is
    looked up as written, which covers `[NIST AC-2 | HITRUST 11.a]` with
    HITRUST loaded: the tag grammar knows the name then, and hands the part on
    as `HITRUST 11.a`. With HITRUST not loaded it hands it on as
    `NIST HITRUST 11.a`, an 800-53 part, and `HITRUST 11.a` is no id there.

    **Whether the id stands there** is satisfies' resolver
    (`CatalogScope.standing_for`), asked under the name the catalog's controls
    carry, so an enhancement, a range's members, a statement part, a listed
    item (`IA-5(f)`, `AC-2a.`) and a trailing baseline word read as
    `satisfies` reads them, case aside in both (8424).

    **A catalog that tailors another** (`tailors:` in its manifest, FedRAMP's
    `nist-800-53-r5`; 8424, 8439) has an id it doesn't tailor looked for in
    the one it tailors, loaded or not. One that isn't there either is an
    ERROR naming that catalog: `AC-27 is not in NIST SP 800-53 Rev 5, which
    FedRAMP tailors`. One that is there is a WARNING, since the tailoring
    can't say whether the program's framework requires it: `CA-7(3) is not
    among the 79 controls FedRAMP tailors; the FedRAMP catalog carries no
    baseline, ...`. The count is the tailored rows' (`_Tailoring.tailored`),
    and the baseline clause is said only when no row carries one. A
    `tailors:` naming a catalog not on disk with a `controls.json` is an
    ERROR of its own, and that catalog's ids are checked as any other's.

    A loaded catalog with no `controls.json` has no ids to look in, and
    nothing cited from it is checked. One whose `controls.json` can't be read
    is an ERROR of its own, naming it, since every id cited from it would
    otherwise pass unchecked.
    """
    if not cited.parts:
        return []
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.ingest.schema import load_controls
    from policyforge.topics.satisfies import catalog_scope, parse_citations

    findings: list[Finding] = []

    def rows_of(f) -> list | None:
        try:
            return load_controls(f.controls_path)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            findings.append(
                Finding(
                    str(f.controls_path),
                    f"catalog {f.name or f.key or f.id}: its controls.json can't be read "
                    f"({type(exc).__name__}: {exc}), so no id cited from it was checked",
                    ERROR,
                )
            )
            return None

    controls: list = []
    #: The framework name a catalog's controls carry, which `parse_citations`
    #: resolves to that catalog and no other.
    carried: dict[int, str] = {}
    shown: dict[str, str] = {}
    tailorings: dict[str, _Tailoring] = {}
    on_disk = None
    for f in cited.catalogs:
        if not f.has_controls:
            continue
        rows = rows_of(f)
        if rows is None:
            continue
        controls.extend(rows)
        if rows:
            carried[id(f)] = rows[0].framework
        shown[f.key or f.id] = f.name or f.key or f.id
        if not (f.tailors and rows):
            continue
        if on_disk is None:
            on_disk = catalogs_by_id(config)
        base = on_disk.get(f.tailors)
        if base is None or not base.has_controls:
            findings.append(
                Finding(
                    str(f.path / "framework.yaml"),
                    f"catalog {f.name or f.key or f.id} tailors {f.tailors!r}, which is not "
                    "on disk with a controls.json, so its ids were checked against it alone",
                    ERROR,
                )
            )
            continue
        base_rows = rows_of(base)
        if base_rows:
            tailorings[f.key or f.id] = _tailoring(f, rows, base, base_rows)
    scope = catalog_scope(controls)
    # 982: the catalogs are read whole, so a level statement the declared
    # scope does not count still stands (a known id stays known) and is
    # refused here by name, as reference only.
    from policyforge.frameworks.levels import ScopingError, level_scopes, reference_index

    try:
        reference = reference_index(controls, level_scopes(config))
    except ScopingError as exc:
        findings.append(Finding("config", str(exc), ERROR))
        reference = {}

    def finding(path: str, line_no: int, written: str, key: str, requirement_id: str) -> Finding:
        cited_as = f"cited as {written!r}"
        words = (requirement_id, written)
        tailoring = tailorings.get(key)
        if tailoring is None:
            text = f"{requirement_id} is not in {shown.get(key, key)} ({cited_as})"
            return _at_line(path, line_no, text, cited=words)
        name, base = tailoring.name, tailoring.base_shown
        if not tailoring.base.standing_for(tailoring.base_carried, requirement_id)[1]:
            text = f"{requirement_id} is not in {base}, which {name} tailors ({cited_as})"
            return _at_line(path, line_no, text, cited=words)
        why = f"; the {name} catalog carries no baseline, so" if not tailoring.baselined else ", so"
        text = (
            f"{requirement_id} is not among the {len(tailoring.tailored)} controls {name} "
            f"tailors{why} the project cannot confirm {name} requires it "
            f"(it is in {base}; {cited_as})"
        )
        return _at_line(path, line_no, text, WARNING, cited=words)

    reported: set[tuple[str, int, str, str]] = set()
    for path, line_no, written, catalog, after in cited.parts:
        name = carried.get(id(catalog)) if catalog is not None else None
        text = f"[{name} {after}]" if name else f"[{written}]"
        for framework, requirement_id, _, _ in parse_citations(
            text, scope.names, scope.index, scope
        ):
            key, standing = scope.standing_for(framework, requirement_id)
            if not key or (path, line_no, key, requirement_id) in reported:
                continue
            held = [reference[(key, s)] for s in standing if (key, s) in reference]
            if held:
                # 15047: counted per document, not refused per tag.
                reported.add((path, line_no, key, requirement_id))
                for _, requirement in held:
                    cited.reference.setdefault(path, set()).add(
                        (key, requirement.requirement_id, requirement.level, requirement.level_kind)
                    )
                continue
            tailoring = tailorings.get(key)
            if standing and (tailoring is None or set(standing) <= tailoring.tailored):
                continue
            reported.add((path, line_no, key, requirement_id))
            findings.append(finding(path, line_no, written, key, requirement_id))
    return findings


def _check_unanchored(documents: list[ContentDocument]) -> list[Finding]:
    """An obligation that binds while citing nothing, beside ones that cite.

    **A fact, and the half of #196 that may reach an exit code.** No model is
    consulted: either the sentence carries a tag or it does not, and the
    answer is the same twice. The companion judgment — whether a *cited*
    obligation is actually carried by the requirements it cites — is a
    model's opinion and is deliberately **not** a `Finding`, because
    `--strict` promotes warnings to a failing exit and that would put a
    verdict which can differ between runs behind the same number as a
    malformed document.

    Scoped by section rather than by document: a Standard's own enforcement
    clause binds, cites nothing, and is correct. See
    `content/grounding.unanchored` for why that scoping is the whole check.

    A warning rather than an error, matching `_check_uncited` and
    `_check_requirement_strength`: a tree mid-migration legitimately has
    documents whose citations are not all in place yet, and a gate that
    cannot be satisfied gets turned off rather than fixed.
    """
    from ..grounding import unanchored

    findings: list[Finding] = []
    for doc in documents:
        if doc.tier not in _BINDING_TIERS:
            continue
        for finding in unanchored(doc.body):
            findings.append(
                _at_line(
                    doc.relative_path,
                    finding.claim.line,
                    (
                        "heading states an obligation but cites nothing"
                        if finding.claim.heading
                        else "binds but cites nothing"
                    )
                    + ", in a section "
                    f'that cites — "{finding.claim.text[:70]}"',
                    WARNING,
                    quoted=(finding.claim.text[:70],),
                )
            )
    return findings


def _check_vacated_citations(
    documents: list[ContentDocument], vacated=None, scope=None
) -> list[Finding]:
    """A citation to text a court vacated that the catalog's source still
    prints (80's ruling on #409), named with the judgment.

    **Warns on text that exists only because of the vacated rule** (80, on
    #409): the `vacated` kind, and a `vacated-revision` id the pre-rule text
    does not have at all (`164.502(g)(5)(i)(A)(1)`), which is pointed at its
    root's pre-rule wording. Any other `vacated-revision` citation is VALID
    and is not flagged: the paragraph binds, in its pre-rule wording, which
    the catalog quotes and generation uses.

    A warning, not an error: this is the project's reading of the judgment,
    not legal advice, and a document may cite vacated text on purpose, to say
    it no longer applies.

    Citations are read in `scope` (every catalog on disk by default), so a
    range or a list of vacated paragraphs warns for each member (b5 on PR
    437): without catalogs, `164.502(a)(5)(iii)(A)(1)-(3)` expands to nothing.
    """
    from policyforge.topics.satisfies import parse_citations

    if vacated is None:
        from policyforge.frameworks.registry import config_or_defaults
        from policyforge.frameworks.vacated import declared_vacated

        vacated = declared_vacated(config_or_defaults("vacated paragraphs were read"))
    if not vacated:
        return []
    from policyforge.frameworks.vacated import VACATED
    from policyforge.mapping.crosswalk import normalize_framework

    if scope is None:
        from policyforge.content.tags import disk_scope

        scope = disk_scope()
    findings: list[Finding] = []
    for doc in documents:
        for framework, requirement_id, _, section in parse_citations(
            doc.cited_body, scope.names, scope.index, scope
        ):
            status = vacated.get(normalize_framework(framework))
            if status is None:
                continue
            where = f" (in {section!r})" if section else ""
            if status.status(requirement_id) == VACATED:
                message = (
                    f"cites {framework} {requirement_id}{where}, text vacated by "
                    f"{status.judgment}. eCFR still prints it, but it binds nobody; see the "
                    "catalog's README."
                )
            elif requirement_id in status.added_under_revision:
                root = status.added_under_revision[requirement_id]
                message = (
                    f"cites {framework} {requirement_id}{where}, text added by the vacated 2024 "
                    f"rule ({status.judgment}); the binding text is {root}'s pre-rule wording, "
                    "quoted in the catalog's framework.yaml."
                )
            else:
                continue
            findings.append(
                Finding(
                    doc.relative_path,
                    message,
                    WARNING,
                    quoted=(repr(section),) if section else (),
                )
            )
    return findings
