"""A Standard's citation form and its source blocks (#17, part 2a).

The user's review of a real 20-topic run asked for two things a Standard
didn't do (80's comments 5902 and 5928 on #17, ruled in 6048):

* **One short tag per requirement**, in the form the user confirmed:
  `[HITRUST 11.a, 11.c | NIST IR-1, IR-8 | ARC-AMPE]`. 800-53's ids appear
  once, under `NIST`. A tailoring of 800-53 (ARC-AMPE, FedRAMP, GovRAMP) is
  named as a baseline, and keeps an id of its own only where the tag doesn't
  already cite that id under `NIST`, e.g. `ARC-AMPE RA-5(11)` beside `NIST
  RA-5`. Other frameworks keep their own ids. `normalize_tag`.
* **The source wording under the summary**, for an auditor: one collapsible
  block per framework under a section, listing each requirement the
  section's tags cite first in the document with the catalog's own text
  (944: a requirement is quoted once, and a later tag citing it is bare).
  `add_source_blocks`.

Both run after the model call, deterministically, from the run's catalogs:
the model never restates source text, so a quote can't be a paraphrase, and
no licensed text is sent to a model at this step. Licensed text is quoted
too, unless the organization sets `standards.quote_licensed: false` (the
user's ruling on 902, reversing the opt-in of 80's 6048).

**Source text is never read as the organization's obligations.** It says
"The organization shall ...", and a block carries no tag, so `deontic` would
read it as uncited obligations. Each block is marked
(`SOURCE_BLOCK_OPEN`), and `blank_source_blocks` blanks it, line for line,
for every reader that analyses sentences. A block whose close was lost is
not blanked, and `check` names it (`unclosed_source_blocks`).

**A quote must be the catalog's text, byte for byte** (#17 part 2b, 80's
6048). `check` re-reads every block against the catalogs on disk
(`fidelity_findings`): a quote that differs, an id the catalog doesn't hold,
a title or baseline the catalog doesn't carry, a count that disagrees with
the entries, an unlicensed entry without its quote, or any line that isn't
a shape `_block` writes (1d on PR 431) is an ERROR. A block is plain
markdown a person can edit, so the marker alone proves nothing about what it
quotes; this is what does.

Confluence gets each block as its `expand` macro, titled with the block's
summary (`export.confluence_exporter`), and `pull` turns that macro back
into a block (`export.confluence_importer`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework

#: The opening line of a source block, the one structural marker `check` and
#: `deontic` skip. An attribute rather than a class, so no renderer styles it.
SOURCE_BLOCK_OPEN = '<details data-policyforge="source">'
SOURCE_BLOCK_CLOSE = "</details>"

#: The name 800-53 is cited under (5928): `NIST IR-1`.
NIST_NAME = "NIST"

#: A block's summary line: `<summary>Source: NIST 800-53 (2)</summary>`.
SUMMARY_RE = re.compile(r"^<summary>(?P<title>Source: (?P<name>.+) \((?P<count>\d+)\))</summary>$")

_HEADING_RE = re.compile(r"^#{1,6}\s")
_FENCE_RE = re.compile(r"^(`{3,})")


def _source_blocks(
    text: str,
) -> tuple[list[tuple[int, int]], list[int], dict[int, tuple[int, int | None]]]:
    """(the (open, close) line indexes of each closed source block, the
    line index of each open that has no close, and for an open a fence had a
    part in, (the fence's line index, the `</details>` it read as code) by the
    open's). The second is None when that fence is the one the search ran off
    the end inside, as in `canned._blocks`.

    **A block ends at its own close, and only there** (1d on PR 430). The
    search for it stops at a heading or at another source-block open, so
    one deleted `</details>` leaves THAT block open rather than reaching to
    the next block's close and swallowing every section between them,
    which would hide their obligations from `deontic`. The assumption the
    bound makes: a source block holds no heading and no block open outside
    a fence. `add_source_blocks` fences every quote, and a fenced line is
    never read as a heading, so quoted text starting with `#` can't end a
    block early. A fence is backticks here, as `_fenced` writes one: a line
    of tildes in a block is a stray line and holds nothing open.
    """
    lines = text.split("\n")
    spans: list[tuple[int, int]] = []
    unclosed: list[int] = []
    held_open: dict[int, tuple[int, int | None]] = {}
    i = 0
    outer = ""  # a fence the document itself opened: no block starts inside it
    while i < len(lines):
        stripped = lines[i].strip()
        if outer:
            if re.fullmatch(rf"`{{{len(outer)},}}", stripped):
                outer = ""
            i += 1
            continue
        opened = _FENCE_RE.match(stripped)
        if opened:
            # A block written inside a code example is an example, not a
            # block (b5 on PR 431): it was exported as a placeholder token.
            outer = opened.group(1)
            i += 1
            continue
        if lines[i].rstrip() != SOURCE_BLOCK_OPEN:
            i += 1
            continue
        fence = ""
        fence_at = 0
        read_as_code = None
        close = None
        for j in range(i + 1, len(lines)):
            stripped = lines[j].strip()
            if fence:
                if re.fullmatch(rf"`{{{len(fence)},}}", stripped):
                    fence = ""
                elif stripped == SOURCE_BLOCK_CLOSE and read_as_code is None:
                    read_as_code = (fence_at, j)
                continue
            opened = _FENCE_RE.match(stripped)
            if opened:
                fence = opened.group(1)
                fence_at = j
            elif stripped == SOURCE_BLOCK_CLOSE:
                close = j
                break
            elif _HEADING_RE.match(lines[j]) or stripped == SOURCE_BLOCK_OPEN:
                break
        if close is None:
            unclosed.append(i)
            if read_as_code and not (fence and fence_at == read_as_code[0]):
                held_open[i] = read_as_code
            elif fence:
                held_open[i] = (fence_at, None)
            i += 1
        else:
            spans.append((i, close))
            i = close + 1
    return spans, unclosed, held_open


def blank_source_blocks(text: str, *, canned: bool = True) -> str:
    """`text` with every closed source block's lines emptied, line numbers
    kept, so a reader that analyses sentences never reads quoted source
    text. An unclosed block is left as it is: its quote is then read as
    prose, the loud direction, and `check` names it.

    A Standard's canned front and back matter (`content.canned`, 537) is
    blanked the same way, since it is written by code and holds no sentence
    of the organization's, and every reader that blanks source blocks must
    skip it too. `canned=False` leaves it: the one reader that counts the
    placeholders those blocks carry (`parameters.tokens.count_undecided`)."""
    spans = _source_blocks(text)[0]
    if canned:
        from .canned import blank_canned_blocks

        text = blank_canned_blocks(text)
    if not spans:
        return text
    lines = text.split("\n")
    for start, end in spans:
        for k in range(start, end + 1):
            lines[k] = ""
    return "\n".join(lines)


def source_block_spans(text: str) -> list[tuple[int, int]]:
    """The (open, close) line indexes of each closed source block."""
    return _source_blocks(text)[0]


def has_source_blocks(text: str) -> bool:
    return bool(_source_blocks(text)[0])


def unclosed_source_blocks(text: str) -> list[int]:
    """The 1-based line of each source-block open with no close of its own."""
    return [i + 1 for i in _source_blocks(text)[1]]


def fence_held_source_blocks(text: str) -> dict[int, tuple[int, int | None]]:
    """{the 1-based line of an unclosed block's open: (the 1-based line of the
    code fence, of the `</details>` it read as code)}, the second None when
    the search ran off the end inside that fence, which is never closed. A
    block with no `</details>` in a fence, whose search ended at a heading or
    a block open, isn't here, whatever fence comes later."""
    return {
        i + 1: (fence + 1, None if close is None else close + 1)
        for i, (fence, close) in _source_blocks(text)[2].items()
    }


def tailorings(scope) -> frozenset[str]:
    """The catalogs in `scope` that tailor 800-53: every id 800-53-shaped.

    Measured over the bundled catalogs: ARC-AMPE (402 ids) and FedRAMP (85)
    hold nothing else, and every other catalog holds no such id. No manifest
    says which catalogs are tailorings, so their ids say it.
    """
    from policyforge.topics.anchoring import is_800_53_shaped

    return frozenset(
        key
        for key, ids in scope.index.items()
        if key != NIST_ANCHOR and ids and all(is_800_53_shaped(i) for i in ids)
    )


@dataclass(frozen=True)
class _Cited:
    written: str  # the framework name as the tag wrote it
    catalog: str  # the catalog it resolves to, "" if none
    id: str  # "" for a baseline reference
    qualifier: str = ""
    #: The ids this citation stands for in its catalog (`standing_for`).
    standing: tuple[str, ...] = ()


def _names(scope) -> list[str]:
    from policyforge.content.tags import known_framework_names

    return sorted({str(n) for n in scope.names} | known_framework_names(), key=len, reverse=True)


def _resolved(tag: str, scope) -> list[_Cited] | None:
    """Each part of `tag`, resolved in `scope`; None if any citation in it
    resolves to nothing, so the caller leaves the tag as written."""
    from policyforge.content.tags import tag_parts
    from policyforge.topics.satisfies import read_citation, resolve_framework

    names = _names(scope)
    out: list[_Cited] = []
    for part in tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index))):
        if part.baseline:
            out.append(_Cited(part.framework, resolve_framework(part.framework, scope.index), ""))
            continue
        # A range or a comma list is kept as written in the tag, standing for
        # each member (#421).
        framework, requirement_id, cited, qualifier = read_citation(part.citation, names, scope)
        catalog, standing = "", []
        for member in cited:
            catalog, each = scope.standing_for(framework, member)
            if not each:
                return None
            standing += [i for i in each if i not in standing]
        if not standing:
            return None
        out.append(_Cited(framework, catalog, requirement_id, qualifier, tuple(standing)))
    return out


def _entry(cited: _Cited) -> str:
    return f"{cited.id} {cited.qualifier}".strip()


def _render_group(name: str, entries: list[str]) -> str:
    if not entries:
        return name
    # Joined by commas only when every entry reads back as its own citation
    # (`content.tags._comma_citations`): it opens with an id-shaped token.
    if all(any(ch.isdigit() for ch in e.split()[0]) and not e.startswith("(") for e in entries):
        return f"{name} {', '.join(entries)}"
    return " | ".join(f"{name} {e}" for e in entries)


def normalize_tag(tag: str, scope) -> str:
    """`tag` in the confirmed citation form (5928 on #17, 80's 6048 Q1).

    - Every 800-53 id is listed once, under `NIST`.
    - A tailoring's id is dropped when the tag cites the same id under
      `NIST`, and kept when it doesn't; a tailoring left with no ids is
      written bare, as a baseline.
    - Other frameworks keep their ids, under the name the tag wrote.
    - Groups with ids come first (other frameworks, then `NIST`, then
      tailorings), and bare names last, so the tag still opens with a name
      and an id and `content.tags.SOURCE_TAG_RE` still reads it.

    A tag with any citation that doesn't resolve is returned as written, so
    `check` reports it as the model wrote it. Never drops a citation: every
    citation of the input is in the output, or is a tailoring id whose 800-53
    twin is (`covered`).

    **It does drop a dropped id's qualifier text** (b5 on PR 430, measured
    over the committed corpus: 1,471 of 4,296 rewritten tags). 1,458 are
    `AE Mandatory` on an ARC-AMPE id whose 800-53 twin is cited, which is
    the catalog's `baseline` field: the source block at the id's first
    citation shows it on that id's ARC-AMPE entry, `RA-5 (AE Mandatory)` (80's 6075 on PR 430).
    13 are notes, such as a parameter value, that no catalog field holds,
    so no block shows them.
    """
    cited = _resolved(tag, scope)
    if cited is None or not any(c.id for c in cited):
        return tag
    tailored = tailorings(scope)
    nist: list[str] = []
    others: dict[str, tuple[str, list[str]]] = {}
    tails: dict[str, tuple[str, list[str]]] = {}
    for c in cited:
        if c.catalog == NIST_ANCHOR and c.id and _entry(c) not in nist:
            nist.append(_entry(c))
    nist_ids = {c.id for c in cited if c.catalog == NIST_ANCHOR}
    for c in cited:
        if c.catalog == NIST_ANCHOR:
            continue
        groups = tails if c.catalog in tailored else others
        _, entries = groups.setdefault(c.catalog or c.written, (c.written, []))
        keep = c.id and not (c.catalog in tailored and c.id in nist_ids)
        if keep and _entry(c) not in entries:
            entries.append(_entry(c))
    with_ids = [g for g in others.values() if g[1]]
    with_ids += [(NIST_NAME, nist)] if nist else []
    with_ids += [g for g in tails.values() if g[1]]
    bare = [g for g in (*others.values(), *tails.values()) if not g[1]]
    return "[" + " | ".join(_render_group(n, e) for n, e in (*with_ids, *bare)) + "]"


def normalize_tags(text: str, scope) -> str:
    """Every source tag in `text` in the confirmed form (`normalize_tag`)."""
    from policyforge.content.tags import SOURCE_TAG_RE

    return SOURCE_TAG_RE.sub(lambda m: normalize_tag(m.group(0), scope), text)


def restrict_tag(tag: str, scope, keep) -> str | None:
    """`tag` with only the citations of catalogs `keep(catalog)` accepts, in
    the confirmed form, or None when no citation is left (536, default 3: a
    segment Procedure is drafted from the Standard's requirements with the
    tag parts outside the segment removed).

    Each part is read in `scope` alone, so a part that resolves to nothing
    is left out rather than taking the whole tag with it. **A tailoring
    written bare is given back its ids**: `normalize_tag` writes
    `[NIST IR-4 | FedRAMP]` for FedRAMP's IR-4 when 800-53's twin is cited,
    so for a segment that holds FedRAMP and not 800-53 the tag becomes
    `[FedRAMP IR-4]`, each NIST id of the tag the tailoring holds.
    """
    return split_tag(tag, scope, keep)[0]


def split_tag(tag: str, scope, keep) -> tuple[str | None, list[str]]:
    """(`restrict_tag(tag, scope, keep)`, the parts of `tag` it leaves out).

    A part left out is one citing a catalog `keep` rejects, a baseline
    reference to one, or a part that resolves to nothing, as written. A NIST
    part whose ids a kept tailoring written bare gives back (`[NIST IR-4 |
    FedRAMP]` for a FedRAMP segment) is not left out: the tailoring holds
    800-53's requirement as its own. So an empty list means the passage's
    words are the segment's own requirement; anything in it means they may
    say what a catalog outside the segment said (536, product's ruling (c)
    on 7626).
    """
    from policyforge.content.tags import tag_parts
    from policyforge.topics.satisfies import read_citation, resolve_framework

    names = _names(scope)
    parts = tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index)))
    nist_ids: list[str] = []
    kept: list[str] = []
    bare: list[tuple[str, str]] = []  # (written, catalog) of a kept baseline part
    left_out: list[str] = []
    nist_left_out: list[tuple[str, list[str]]] = []  # (written, ids) of a NIST part
    for part in parts:
        if part.baseline:
            catalog = resolve_framework(part.framework, scope.index)
            if catalog and keep(catalog):
                bare.append((part.framework, catalog))
            else:
                left_out.append(part.framework)
            continue
        framework, _requirement_id, cited, _ = read_citation(part.citation, names, scope)
        catalog = ""
        for member in cited:
            catalog, standing = scope.standing_for(framework, member)
            if not standing:
                catalog = ""
                break
        if catalog == NIST_ANCHOR:
            nist_ids += [i for i in cited if i not in nist_ids]
        if catalog and keep(catalog):
            kept.append(part.citation)
        elif catalog == NIST_ANCHOR:
            nist_left_out.append((part.citation, list(cited)))
        else:
            left_out.append(part.citation)
    cited_parts = list(kept)
    baselines: list[str] = []
    given_back: set[str] = set()
    for written, catalog in bare:
        if keep(NIST_ANCHOR) and nist_ids:
            # Its ids stand under NIST, as `normalize_tag` wrote it.
            baselines.append(written)
            continue
        held = scope.index.get(catalog, ())
        cited_parts += [f"{written} {i}" for i in nist_ids if i in held]
        given_back.update(i for i in nist_ids if i in held)
    left_out += [written for written, ids in nist_left_out if not set(ids) <= given_back]
    if not cited_parts:
        return None, left_out
    return normalize_tag("[" + " | ".join([*cited_parts, *baselines]) + "]", scope), left_out


# ---- comparing citations, not tag strings -------------------------------------


def citation_keys(tag: str, scope) -> set[tuple[str, str]]:
    """(catalog, id) for each citation in `tag`. A citation that resolves to
    nothing is keyed by its text as written, `("", "XYZ 1.1")`, so it still
    compares; a baseline reference cites nothing and has no key.

    The unit `check` and grounding compare a document with its synthesis by,
    since `normalize_tag` rewrites the tag's text and keeps its citations."""
    from policyforge.content.tags import tag_parts
    from policyforge.topics.satisfies import read_citation, resolve_framework

    names = _names(scope)
    keys: set[tuple[str, str]] = set()
    for part in tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index))):
        if part.baseline:
            continue
        framework, requirement_id, cited, _ = read_citation(part.citation, names, scope)
        if cited != [requirement_id]:
            # A range or a comma list: each member's key (#421).
            keys.update((scope.standing_for(framework, i)[0], i) for i in cited)
            continue
        catalog, standing = scope.standing_for(framework, requirement_id)
        keys.add((catalog, requirement_id) if standing else ("", part.citation))
    return keys


#: A qualifier that is an element's number (`frameworks.elements.label`):
#: exactly `#` and a number, so `# 2` and `#2 Moderate` are not one.
_ELEMENT_NUMBER = re.compile(r"#([1-9][0-9]*)")


def element_citations(tag: str, scope) -> set[tuple[str, str, int]]:
    """(catalog, requirement id, element number) for each citation in `tag`
    written with an element's label, `[HITRUST 01.a Level 1 #2]` (983/15402).
    The label reads as its statement's id with the qualifier `#2`
    (`read_citation`), so `citation_keys` already counts it as citing the
    statement; this reads the number. A citation whose id stands for nothing
    in `scope`, a range or a list has none."""
    from policyforge.content.tags import tag_parts
    from policyforge.topics.satisfies import read_citation, resolve_framework

    names = _names(scope)
    found: set[tuple[str, str, int]] = set()
    for part in tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index))):
        if part.baseline:
            continue
        framework, requirement_id, cited, qualifier = read_citation(part.citation, names, scope)
        number = _ELEMENT_NUMBER.fullmatch(qualifier or "")
        if not number or cited != [requirement_id]:
            continue
        catalog, standing = scope.standing_for(framework, requirement_id)
        if standing:
            # Keyed by the id the catalog holds (eng4 on PR 998): a label
            # written in another case, `x.1 level 1 #3`, names the same
            # element, and keyed as written it named none.
            held = standing[0] if len(standing) == 1 else requirement_id
            found.add((catalog, held, int(number.group(1))))
    return found


def cited_catalogs(tag: str, scope) -> list[str]:
    """The catalogs `tag` names, in the order written, each once: a
    citation's catalog, and a baseline reference's (`ARC-AMPE` in `[NIST IR-1
    | ARC-AMPE]`), which `citation_keys` gives no key, read as the catalog
    its name resolves to (`resolve_framework`; `| HIPAA` is the `hipaa`
    catalog, the Security Rule). A part that resolves to nothing names no
    catalog (542: a Policy statement's citation names the frameworks, never
    one the tag did not)."""
    from policyforge.content.tags import tag_parts
    from policyforge.topics.satisfies import read_citation, resolve_framework

    names = _names(scope)
    found: list[str] = []
    for part in tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index))):
        if part.baseline:
            catalogs = [resolve_framework(part.framework, scope.index)]
        else:
            framework, requirement_id, cited, _ = read_citation(part.citation, names, scope)
            catalogs = []
            for rid in cited or [requirement_id]:
                catalog, standing = scope.standing_for(framework, rid)
                catalogs.append(catalog if standing else "")
        for catalog in catalogs:
            if catalog and catalog not in found:
                found.append(catalog)
    return found


def covered(key: tuple[str, str], present: set[tuple[str, str]], tailored) -> bool:
    """Whether `present` carries `key`: itself, or, for a tailoring's id,
    the same id under 800-53 (the id `normalize_tag` dropped for it)."""
    catalog, requirement_id = key
    return key in present or (catalog in tailored and (NIST_ANCHOR, requirement_id) in present)


# ---- source blocks --------------------------------------------------------------


@dataclass(frozen=True)
class _Source:
    title: str
    text: str
    #: The catalog's baseline for this id (`AE Mandatory` on every ARC-AMPE
    #: control); shown for a tailoring's entry (80's 6075 on PR 430).
    baseline: str = ""
    #: `(number, text)` of each accepted element of a statement (983): the
    #: organization's breakdown, not the catalog's, listed beneath the
    #: statement's own entry.
    elements: tuple[tuple[int, str], ...] = ()


@dataclass
class SourceIndex:
    """The run's catalogs as a block reads them: each requirement's title and
    text by (catalog, id), each catalog's display name, and which are
    licensed. `reference` holds the level statements the declared scope does
    not count (982, `frameworks.levels.reference_index`): never quoted, and a
    block that quotes one is refused by name, not as an id no catalog holds."""

    entries: dict[tuple[str, str], _Source] = field(default_factory=dict)
    display: dict[str, str] = field(default_factory=dict)
    licensed: frozenset[str] = frozenset()
    reference: dict = field(default_factory=dict)


def source_index_of(frameworks) -> SourceIndex:
    """`source_index` over discovered `frameworks` (`frameworks.registry`),
    each read from its controls.json, with a catalog that doesn't declare
    itself public counted licensed, as the registry reads a manifest (fail
    closed). What `generate` quotes from, and what `check` holds a quote to.
    Read whole and narrowed by `source_index` to the config's level scope
    (982), so a reference statement stays known. Each statement with an
    accepted, unchanged set in `config/elements/` carries its elements (983)."""
    from policyforge.frameworks.elements import attach_configured
    from policyforge.frameworks.levels import config_scopes
    from policyforge.ingest.schema import load_controls

    controls: list = []
    licensed: set[str] = set()
    for framework in frameworks:
        rows = load_controls(framework.controls_path)
        controls += rows
        if not framework.redistributable:
            licensed |= {normalize_framework(c.framework) for c in rows}
    attach_configured(controls)
    return source_index(controls, licensed, config_scopes())


def _with_parameters(text: str, item) -> str:
    lines = [text.strip()] if text.strip() else []
    values = getattr(item, "parameter_values", None) or {}
    if values:
        lines.append("Parameter values: " + "; ".join(f"{k}: {v}" for k, v in values.items()))
    extra = (getattr(item, "additional_requirements", "") or "").strip()
    if extra:
        lines.append(extra)
    return "\n\n".join(lines)


def source_index(controls, licensed_keys=(), scopes=None) -> SourceIndex:
    """Index `controls` for `add_source_blocks`. `licensed_keys` are the
    catalog keys (`normalize_framework`) whose text is licensed. A per-level
    control's statements are indexed as `scopes` count them (`{}` when None:
    every maturity statement, no overlay; 982), and the rest are `reference`."""
    from policyforge.frameworks.levels import in_scope_requirements, reference_index

    scopes = {} if scopes is None else scopes
    index = SourceIndex(licensed=frozenset(licensed_keys))
    index.reference = reference_index(list(controls), scopes)
    for control in controls:
        key = normalize_framework(control.framework)
        index.display.setdefault(key, control.framework)
        index.entries.setdefault(
            (key, control.control_id),
            _Source(
                control.title,
                _with_parameters(control.control_statement, control),
                (control.baseline or "").strip(),
            ),
        )
        for enhancement in control.enhancements:
            index.entries.setdefault(
                (key, enhancement.enhancement_id),
                _Source(
                    enhancement.title,
                    _with_parameters(enhancement.description, enhancement),
                    (enhancement.baseline or "").strip(),
                ),
            )
        for requirement in in_scope_requirements(control, scopes):
            index.entries.setdefault(
                (key, requirement.requirement_id),
                _Source(
                    control.title,
                    requirement.statement.strip(),
                    elements=tuple(
                        (element.number, element.text)
                        for element in getattr(requirement, "elements", ()) or ()
                    ),
                ),
            )
    return index


#: Emphasized with `*`, the form markdownify writes, so a block pulled back
#: from Confluence keeps the note byte for byte (mdformat keeps either). The
#: `_` spelling 2a wrote is still read (`_LICENSED_NOTES`).
_LICENSED_NOTE = (
    "*Licensed source text is not quoted here. Set `standards.quote_licensed: true` "
    "in config to include it.*"
)
_LICENSED_NOTES = frozenset({_LICENSED_NOTE, "_" + _LICENSED_NOTE[1:-1] + "_"})

#: The line that opens a statement's elements (983, product's 15402): what
#: follows is the organization's breakdown, not the catalog's text. Each
#: element is `**<statement id> #<n>**`, the label `check` reads a citation by,
#: followed by its text in a fence where the statement is quoted. The line
#: written now first, then the spelling written before 1.9 (1031), still read
#: in a Standard no `generate` or `build` has rewritten since.
_ELEMENTS_NOTES = (
    "*Elements (the organization's breakdown):*",
    "*Elements (the organisation's breakdown):*",
)
_ELEMENTS_NOTE = _ELEMENTS_NOTES[0]


def _fenced(text: str) -> list[str]:
    """`text` as a fenced block, verbatim. A fence, not a blockquote: the
    provenance stamp runs mdformat over the whole document, and mdformat
    renumbers a quoted `a. 1. 2.` list and re-nests its lines, so a
    blockquote's text stops being the catalog's (measured). A fenced block
    is the one construct it keeps byte for byte. The fence is longer than
    any run of backticks in the text."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", *(line.rstrip() for line in text.splitlines()), fence]


def _element_label(requirement_id: str, number: int) -> str:
    """`frameworks.elements.label`, imported late as `sources` imports
    nothing from `frameworks` at module level."""
    from policyforge.frameworks.elements import label

    return label(requirement_id, number)


def _block(
    catalog: str, ids: list[str], sources: SourceIndex, quote_licensed: bool, tailoring: bool
) -> str:
    name = sources.display.get(catalog, catalog)
    quote = quote_licensed or catalog not in sources.licensed
    lines = [SOURCE_BLOCK_OPEN, f"<summary>Source: {name} ({len(ids)})</summary>", ""]
    if not quote:
        lines += [_LICENSED_NOTE, ""]
    for requirement_id in ids:
        source = sources.entries.get((catalog, requirement_id))
        title = f" {source.title}" if source and source.title else ""
        # A tailoring's baseline, which the tag rewrite drops with its id (80's
        # 6075 on PR 430): `RA-5 (AE Mandatory)`, whether CMS requires it here.
        baseline = f" ({source.baseline})" if tailoring and source and source.baseline else ""
        lines += [f"**{requirement_id}{baseline}**{title}", ""]
        if quote and source and source.text:
            lines += [*_fenced(source.text), ""]
        if source and source.elements:
            lines += [_ELEMENTS_NOTE, ""]
            for number, text in source.elements:
                lines += [f"**{_element_label(requirement_id, number)}**", ""]
                if quote and text:
                    lines += [*_fenced(text), ""]
    lines.append(SOURCE_BLOCK_CLOSE)
    return "\n".join(lines)


def _section_ids(text: str, scope, sources: SourceIndex) -> dict[str, list[str]]:
    """{catalog: ids} each section's tags cite, in order of first citation.

    A tailoring's text is listed where its tag names it, for each 800-53 id
    of that tag the tailoring holds with different text (an ARC-AMPE
    parameter value) or with a baseline (`AE Mandatory`, which the tag
    rewrite dropped; 80's 6075), and for any id of its own (5928)."""
    from policyforge.content.tags import SOURCE_TAG_RE

    tailored = tailorings(scope)
    found: dict[str, list[str]] = {}

    def add(catalog: str, requirement_id: str) -> None:
        ids = found.setdefault(catalog, [])
        if requirement_id not in ids:
            ids.append(requirement_id)

    for tag in SOURCE_TAG_RE.findall(text):
        cited = _resolved(tag, scope)
        if not cited:
            continue
        nist_ids = [i for c in cited if c.catalog == NIST_ANCHOR for i in c.standing]
        for c in cited:
            for requirement_id in c.standing:
                add(c.catalog, requirement_id)
            if c.catalog in tailored:
                for requirement_id in nist_ids:
                    own = sources.entries.get((c.catalog, requirement_id))
                    hub = sources.entries.get((NIST_ANCHOR, requirement_id))
                    # Listed where its text differs, and wherever it has a
                    # baseline, so the qualifier the tag dropped is kept here.
                    if own and (hub is None or own.text != hub.text or own.baseline):
                        add(c.catalog, requirement_id)
    return {catalog: ids for catalog, ids in found.items() if ids}


def add_source_blocks(
    text: str, sources: SourceIndex, scope, *, quote_licensed: bool = True
) -> tuple[str, int]:
    """`text` with a source block per cited framework at the end of each
    section (a heading and what follows it, up to the next heading), and the
    number of blocks added. A section citing nothing gets none, and text
    that already has source blocks is returned unchanged.

    **Each requirement is listed once in the document, in the block of the
    section that cites it first** (product's ruling on 944): a later section
    citing it again has the bare tag, and a section whose every citation was
    listed before gets no block. Keyed by (catalog, id), so a tailoring's
    entry for an 800-53 id is its own requirement, as `_section_ids` lists it."""
    if has_source_blocks(text):
        return text, 0
    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines) if _HEADING_RE.match(line)]
    bounds = list(zip([0, *starts], [*starts, len(lines)], strict=True))
    out: list[str] = []
    added = 0
    listed: set[tuple[str, str]] = set()
    for start, end in bounds:
        section = lines[start:end]
        while section and not section[-1].strip():
            section = section[:-1]
        fresh: dict[str, list[str]] = {}
        for catalog, ids in _section_ids("\n".join(section), scope, sources).items():
            new = [i for i in ids if (catalog, i) not in listed]
            listed.update((catalog, i) for i in new)
            if new:
                fresh[catalog] = new
        blocks = [
            _block(catalog, ids, sources, quote_licensed, catalog in tailorings(scope))
            for catalog, ids in fresh.items()
        ]
        trailing = lines[start + len(section) : end]
        out += section
        if blocks:
            out += ["", "\n\n".join(blocks)]
            added += len(blocks)
        out += trailing if trailing else ([""] if blocks and end < len(lines) else [])
    return "\n".join(out), added


def rebuild_source_blocks(
    text: str, sources: SourceIndex, scope, *, quote_licensed: bool = True
) -> tuple[str, list[str]]:
    """(`text` with each closed source block written again from its own ids
    under today's `quote_licensed`, the names of the blocks left as they
    were). Product's ruling (a) on 902: a block keeps its ids, in its order,
    and only the quoting and the catalog's text change. Rebuilding from the
    body's tags instead would take back every id `drop_unworded_mapped_ids`
    took off a line, which 618 keeps in the block.

    **An id a block before it already lists is taken out** (product's ruling
    on 944: each requirement is quoted once, at its first citation), and a
    block left with no id is removed, with the blank line before it. A
    Standard written before 944 quotes a control once per section citing it;
    rebuilt, it quotes it once. The first block keeps the id, so a block's
    ids stay in their order and none is lost from the document.

    A block is left as it is when its name is not exactly one catalog's
    display name in `sources`, since its ids could then be read against the
    wrong catalog; its ids then take nothing out of a later block. Everything
    outside the blocks is kept byte for byte, but for a removed block's blank
    line."""
    by_name: dict[str, list[str]] = {}
    for key, shown in sources.display.items():
        by_name.setdefault(shown, []).append(key)
    tailored = tailorings(scope)
    lines = text.split("\n")
    left: list[str] = []
    listed: set[tuple[str, str]] = set()
    rebuilt: list[tuple[int, int, str | None]] = []  # (start, end, block) in order
    for (start, end), block in zip(
        source_block_spans(text), parse_source_blocks(text), strict=True
    ):
        keys = by_name.get(block.name, [])
        if len(keys) != 1:
            left.append(block.name or f"line {block.line}")
            continue
        ids: list[str] = []
        for entry in block.entries:
            if (keys[0], entry.id) not in listed:
                listed.add((keys[0], entry.id))
                ids.append(entry.id)
        written = (
            _block(keys[0], ids, sources, quote_licensed, keys[0] in tailored) if ids else None
        )
        rebuilt.append((start, end, written))
    for start, end, written in reversed(rebuilt):
        if written is not None:
            lines[start : end + 1] = written.split("\n")
            continue
        if start > 0 and not lines[start - 1].strip():
            start -= 1
        del lines[start : end + 1]
    return "\n".join(lines), left


# ---- a mapped id on another framework's words (618) ---------------------------

#: The fewest content words of the text a tag closes that must be a mapped
#: id's own for the id to stay on that tag. **2 is a measured choice, not a
#: principle** (618, product's rulings 8443 and 8458). Measured with every
#: `data/frameworks` catalog on the Standards generate runs wrote (the three
#: example corpora's `standards/*.md`, 156 files after removing duplicates,
#: and the deontic fixture's 83): 171 HIPAA citations sit beside an 800-53
#: or tailoring id. At 2 the pass takes 74 off and keeps 97, and eng1 read
#: each by hand. Of the 74, all but two are the 800-53 or ARC-AMPE control's
#: wording (`test_a_known_lost_keep`). Of the 97, all but three are HIPAA's
#: wording (`test_a_known_wrong_keep`). It takes off all 19 of product's run.
MAPPED_WORDS_TO_KEEP = 2

#: Words that say nothing about which catalog a line came from: function
#: words, the deontic verbs, and the nouns every catalog's text uses.
_COMMON_WORDS = frozenset(
    {
        *("the", "and", "for", "that", "with", "this", "are", "any", "all", "its", "from"),
        *("into", "such", "each", "which", "shall", "must", "will", "been", "have", "has"),
        *("not", "under", "other", "than", "their", "them", "they", "who", "whom", "when"),
        *("where", "within", "without", "upon", "also", "only", "may", "can", "should"),
        *("would", "organization", "organizational", "organizations", "system", "systems"),
        "information",
    }
)

_RULE_RE = re.compile(r"^ {0,3}(?:-{3,}|_{3,}|\*{3,})\s*$")
#: A bold label such as `**Source:**`: the draft's words, no catalog's.
_LABEL_RE = re.compile(r"\*\*[A-Za-z ]+:\*\*")


def _stem(word: str) -> str:
    """`word` with a plural or third-person `-s` taken off, and nothing else
    folded (618, product's ruling 8458): `policies` -> `policy`, `addresses`
    -> `address`, `breaches` -> `breach`, `updates` -> `update`, `purposes`
    -> `purpose`; `identifying` and `identified` stay as they are. Left
    whole: `ss`, `us` and `is` endings (`access`, `status`, `analysis`), and
    a stem under three letters (`was`). Not every plural meets its singular.
    Among those that don't: a `-ches` or `-shes` word whose singular ends in
    `e` (`caches` -> `cach`), a `-ses` word whose singular ends in `s`
    (`statuses` -> `statuse`, `analyses` -> `analyse`), and an `-ies` word
    whose singular ends in `ie` (`cookies` -> `cooky`)."""
    if word.endswith("ies") and len(word) >= 5:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) >= 4:
        return word[:-1]
    return word


def _content_words(text: str) -> set[str]:
    """`text`'s words of three letters or more, lowercased and stemmed
    (`_stem`), less `_COMMON_WORDS`."""
    words: set[str] = set()
    for word in re.findall(r"[a-z]{3,}", text.lower()):
        word = _stem(word)
        if word not in _COMMON_WORDS:
            words.add(word)
    return words


def _closed_text(before: str) -> str:
    """The text a tag closes, from `before` (everything since the tag before
    it): what follows the last heading or rule line in it, with bold labels
    out. So the first entry of a References list closes nothing, and its
    heading's words are no line's."""
    lines = before.split("\n")
    for k in range(len(lines) - 1, -1, -1):
        if _HEADING_RE.match(lines[k]) or _RULE_RE.match(lines[k]):
            lines = lines[k + 1 :]
            break
    return _LABEL_RE.sub(" ", "\n".join(lines))


def drop_unworded_mapped_ids(text: str, sources: SourceIndex, scope) -> tuple[str, list[str]]:
    """`text` with each mapped id taken off a tag whose text is not its
    catalog's wording, and each citation taken off, as written, once for
    every tag it was taken off.

    **A mapped id stays on a line only when the line's words are its own
    catalog's words** (618, product's ruling 8443). A model drafting from a
    crosswalk writes the mapped id on every line of the 800-53 control it
    maps to: `[HIPAA 164.312(d) | NIST IA-4]` on "Select identifiers that
    uniquely identify the entity", which is IA-4's text and not 164.312(d)'s.

    For each tag that cites an 800-53 or tailoring id beside an id Y of
    another catalog, Y's score is the number of the closed text's content
    words (`_content_words`) that are in Y's catalog text and in no text of
    the 800-53 and tailoring ids on that tag. Y stays at
    `MAPPED_WORDS_TO_KEEP` or more; below it, Y is taken off that tag, and
    the rest is written in the confirmed form (`normalize_tag`). Each id is
    scored alone, so two mapped ids on one tag don't vouch for each other.

    Run after `add_source_blocks`, whose blocks list every id the tags
    cited, each at its first citation (944): the id taken off a line is
    still cited in the document's blocks, at the control level, and `check`
    counts it there (8443, point 3).

    Left as written:

    - a tag no 800-53 or tailoring id shares (a lone id): the score can't
      judge it, and taking it off would leave the line uncited (8443,
      point 2);
    - a tag closing no content words, such as an entry of a References list;
    - an id whose text `sources` doesn't hold, which can't be scored;
    - a tag with a citation that resolves to nothing (`_resolved`).

    The closed text runs from the end of the tag before it, or from the line
    after the last heading or rule between them, to the tag (`_closed_text`).
    Source blocks are never read, and nothing in them is changed.

    **The limit** (8458): the score counts one word at a time, so it can't
    tell a phrase of the mapped text from the hub's text that uses the same
    words. HIPAA's "policies and procedures to address security incidents"
    loses `164.308(a)(6)(i)` beside IR-1, whose statements have "addresses",
    "incident", "policies" and "procedures", so only "security" is HIPAA's
    alone. CP-2's "protected from unauthorized disclosure" keeps
    `164.308(a)(7)` on "establish" and on "protected", which HIPAA uses in
    "electronic protected health information". The hub's words are its
    statement alone: a control's discussion isn't subtracted, so a mapped id
    can stay on a line that uses the discussion's words (AC-1's review line).
    See `MAPPED_WORDS_TO_KEEP` for the measured rates.
    """
    from policyforge.content.tags import SOURCE_TAG_RE, tag_parts
    from policyforge.topics.satisfies import resolve_framework

    tailored = tailorings(scope)
    names = _names(scope)
    dropped: list[str] = []

    def catalog_text(cited: _Cited) -> str:
        return " ".join(
            sources.entries[(cited.catalog, i)].text
            for i in cited.standing
            if (cited.catalog, i) in sources.entries
        )

    def judged(tag: str, closed: str) -> str:
        cited = _resolved(tag, scope)
        if not cited:
            return tag
        hub = [c for c in cited if c.catalog == NIST_ANCHOR or c.catalog in tailored]
        words = _content_words(closed)
        if not any(c.id for c in hub) or not words:
            return tag
        hub_words = _content_words(" ".join(catalog_text(c) for c in hub))
        parts = tag_parts(tag, names, lambda w: bool(resolve_framework(w, scope.index)))
        kept: list[str] = []
        gone: list[str] = []
        for part, c in zip(parts, cited, strict=True):
            own = catalog_text(c) if c.id and c not in hub else ""
            score = len(words & (_content_words(own) - hub_words))
            if own and score < MAPPED_WORDS_TO_KEEP:
                gone.append(part.citation)
            else:
                kept.append(part.citation)
        if not gone:
            return tag
        dropped.extend(gone)
        return normalize_tag("[" + " | ".join(kept) + "]", scope)

    def rewritten(lines: list[str]) -> list[str]:
        if not lines:
            return []
        region = "\n".join(lines)
        out: list[str] = []
        start = 0
        for m in SOURCE_TAG_RE.finditer(region):
            before = region[start : m.start()]
            out += [before, judged(m.group(0), _closed_text(before))]
            start = m.end()
        out.append(region[start:])
        return "".join(out).split("\n")

    lines = text.split("\n")
    out: list[str] = []
    at = 0
    for start, end in source_block_spans(text):
        out += rewritten(lines[at:start]) + lines[start : end + 1]
        at = end + 1
    out += rewritten(lines[at:])
    return "\n".join(out), dropped


# ---- fidelity: a quote is the catalog's text (#17 part 2b) ---------------------

_ENTRY_RE = re.compile(r"^\*\*(?P<label>[^*]+)\*\*(?: (?P<title>.*))?$")


@dataclass
class _Element:
    line: int  # 1-based
    number: int
    quote: str | None  # None when the element quotes nothing


@dataclass
class _Entry:
    line: int  # 1-based
    id: str
    baseline: str
    title: str
    quote: str | None  # None when the entry quotes nothing (licensed, not opted in)
    #: The elements listed beneath it after `_ELEMENTS_NOTE` (983); None
    #: when the note isn't there.
    elements: list[_Element] | None = None


@dataclass
class _Parsed:
    line: int  # 1-based, the open line
    name: str
    count: int | None
    entries: list[_Entry] = field(default_factory=list)
    #: The block carries `_LICENSED_NOTE`, so an entry may quote nothing.
    licensed_note: bool = False
    #: 1-based lines that are none of the shapes `_block` writes.
    stray: list[int] = field(default_factory=list)


def _split_label(label: str) -> tuple[str, str]:
    """`RA-5 (AE Mandatory)` -> ("RA-5", "AE Mandatory"); `AC-2(1)` -> ("AC-2(1)", "")."""
    if label.endswith(")") and " (" in label:
        at = label.rindex(" (")
        return label[:at], label[at + 2 : -1]
    return label, ""


def _fence_end(lines: list[str], at: int, end: int) -> int:
    """The index of the line closing the fence opened at `at`, or `end`."""
    fence = _FENCE_RE.match(lines[at].strip()).group(1)
    for k in range(at + 1, end):
        if re.fullmatch(rf"`{{{len(fence)},}}", lines[k].strip()):
            return k
    return end


def parse_source_blocks(text: str) -> list[_Parsed]:
    """Each closed source block of `text`, read by the grammar `_block`
    writes, and nothing looser (1d on PR 431): a summary line; then blank
    lines, at most the licensed note, and entries, each an `**<id>**
    <title>` line followed by at most one fenced quote. **Any other line is
    `stray`**, a fence included whole: a block is blanked for `deontic`, so
    text there that nothing checks could hide an obligation."""
    lines = text.split("\n")
    blocks: list[_Parsed] = []
    for start, end in source_block_spans(text):
        summary = SUMMARY_RE.match(lines[start + 1].strip()) if start + 1 < end else None
        block = _Parsed(
            start + 1,
            summary.group("name") if summary else "",
            int(summary.group("count")) if summary else None,
        )
        i = start + 2 if summary else start + 1
        while i < end:
            stripped = lines[i].strip()
            if not stripped:
                i += 1
                continue
            if stripped in _LICENSED_NOTES:
                block.licensed_note = True
                i += 1
                continue
            entry = _ENTRY_RE.match(stripped)
            if not entry:
                if _FENCE_RE.match(stripped):
                    close = _fence_end(lines, i, end)
                    block.stray += list(range(i + 1, min(close, end - 1) + 2))
                    i = close + 1
                else:
                    block.stray.append(i + 1)
                    i += 1
                continue
            requirement_id, baseline = _split_label(entry.group("label"))
            quote, following = _quote_after(lines, i, end)
            parsed = _Entry(i + 1, requirement_id, baseline, entry.group("title") or "", quote)
            j = _next_line(lines, following, end)
            if j < end and lines[j].strip() in _ELEMENTS_NOTES:
                # 983: each element names this entry's id, and no other line
                # is read as one, so an element can't sit under another
                # statement, or outside the list, unreported.
                parsed.elements = []
                following = j + 1
                while (k := _next_line(lines, following, end)) < end:
                    element = _ELEMENT_LINE_RE.fullmatch(lines[k].strip())
                    if not element or element.group("id") != requirement_id:
                        break
                    text, following = _quote_after(lines, k, end)
                    parsed.elements.append(_Element(k + 1, int(element.group("n")), text))
            block.entries.append(parsed)
            i = following
        blocks.append(block)
    return blocks


#: An element's line, `**<statement id> #<n>**` and nothing after it (983).
_ELEMENT_LINE_RE = re.compile(r"\*\*(?P<id>[^*]+) #(?P<n>[1-9][0-9]*)\*\*")


def _next_line(lines: list[str], at: int, end: int) -> int:
    """The index of the first line from `at` that isn't blank, or `end`."""
    while at < end and not lines[at].strip():
        at += 1
    return at


def _quote_after(lines: list[str], at: int, end: int) -> tuple[str | None, int]:
    """(the fenced quote following line `at`, or None; the index after it)."""
    j = _next_line(lines, at + 1, end)
    if j < end and _FENCE_RE.match(lines[j].strip()):
        close = _fence_end(lines, j, end)
        return "\n".join(lines[j + 1 : close]), close + 1
    return None, at + 1


def _as_quoted(text: str) -> str:
    """The catalog's text as `_fenced` writes it: each line right-stripped."""
    return "\n".join(line.rstrip() for line in text.splitlines())


def fidelity_findings(
    text: str,
    sources: SourceIndex,
    *,
    titles: dict | None = None,
    reference: set | None = None,
) -> list[tuple[int, str, bool]]:
    """(line, message, is_error) for each way a source block of `text`
    disagrees with the catalogs in `sources`. A block naming a catalog that
    isn't there is a warning: its quotes can't be checked here, which is
    said, not passed. Its shape (stray lines, the count) is checked anyway.

    An entry quoting a statement the declared scope does not process (982)
    is no row here: it goes in `reference`, when given, as `(catalog key,
    requirement id, level, level kind)`, and `check` counts those per
    document (15047). Without `reference` it is a row, an error.

    The one row that prints text is a title that differs. `titles`, when given, gets
    that row's (line, message) as the key and, as the value, the two titles as the
    message holds them and whether the catalog is licensed."""
    by_name = {name: key for key, name in sources.display.items()}
    found: list[tuple[int, str, bool]] = []
    for block in parse_source_blocks(text):
        # The block's shape first, whatever its catalog (1d on PR 431): a
        # name no catalog has, or no summary at all, must not let a stray
        # line ride on a warning.
        for line in block.stray:
            found.append((line, "source block holds a line no catalog wrote", True))
        if not block.name:
            found.append(
                (block.line, "source block has no `Source: <catalog> (<n>)` summary", True)
            )
            continue
        if block.count != len(block.entries):
            found.append(
                (
                    block.line,
                    f"source block for {block.name} says {block.count} and lists "
                    f"{len(block.entries)}",
                    True,
                )
            )
        catalog = by_name.get(block.name)
        if catalog is None:
            found.append(
                (
                    block.line,
                    f"source block quotes {block.name}, which no catalog on disk is, "
                    "so its quotes weren't checked",
                    False,
                )
            )
            continue
        for entry in block.entries:
            source = sources.entries.get((catalog, entry.id))
            where = f"{block.name} {entry.id}"
            if source is None and (catalog, entry.id) in sources.reference:
                # 982: the catalog holds it, and the scope does not count it.
                name, requirement = sources.reference[(catalog, entry.id)]
                if reference is not None:
                    reference.add(
                        (
                            catalog,
                            requirement.requirement_id,
                            requirement.level,
                            requirement.level_kind,
                        )
                    )
                    continue
                from policyforge.frameworks.levels import reference_note

                found.append((entry.line, reference_note(name, catalog, requirement), True))
                continue
            if source is None:
                found.append(
                    (
                        entry.line,
                        f"source block quotes {where}, which its catalog doesn't hold",
                        True,
                    )
                )
                continue
            if entry.baseline and entry.baseline != source.baseline:
                found.append(
                    (
                        entry.line,
                        f"source block labels {where} ({entry.baseline}), and the catalog "
                        f"says {source.baseline or 'no baseline'}",
                        True,
                    )
                )
            # Whitespace-collapsed: the markdown formatter collapses internal
            # runs of whitespace (ARC-AMPE CM-6(1)'s title carries two spaces,
            # #503), and 800-53 SA-4(7)'s own title ends in a space (b5 on PR 431).
            if " ".join(entry.title.split()) != " ".join(source.title.split()):
                message = (
                    f"source block titles {where} {entry.title!r}, and the catalog "
                    f"says {source.title!r}"
                )
                found.append((entry.line, message, True))
                if titles is not None:
                    titles[entry.line, message] = (
                        (repr(entry.title), repr(source.title)),
                        catalog in sources.licensed,
                    )
            # The note excuses a missing quote only for a catalog that IS
            # licensed; on a public one it would hide a deleted quote (b5).
            excused = block.licensed_note and catalog in sources.licensed
            if entry.quote is None and source.text and not excused:
                found.append((entry.line, f"source block lists {where} without its quote", True))
            if entry.quote is not None and entry.quote != _as_quoted(source.text):
                found.append(
                    (entry.line, f"source block's quote of {where} isn't the catalog's text", True)
                )
            found += _element_findings(entry, source, where, excused)
    return found


def _element_findings(entry: _Entry, source: _Source, where: str, excused: bool) -> list:
    """(line, message, is_error) for each way the elements `entry` lists
    disagree with the accepted set its statement carries (983): the same
    numbers in the same order, each quoted as `_block` writes it.

    A statement listed without its elements is a warning, not an error: a
    Standard generated before the set was accepted holds none, and `generate`
    or `build` writes them into one not edited since it was generated."""
    breakdown = "elements (the organization's breakdown)"
    have = dict(source.elements)
    if entry.elements is None:
        if not have:
            return []
        message = (
            f"source block lists {where} without its {len(have)} {breakdown}; "
            "`generate` or `build` writes them into a Standard not edited since"
        )
        return [(entry.line, message, False)]
    if not have:
        message = f"source block lists {breakdown} of {where}, which has none accepted in use"
        return [(entry.line, message, True)]
    found: list[tuple[int, str, bool]] = []
    listed = [element.number for element in entry.elements]
    if listed != list(have):
        found.append(
            (
                entry.line,
                f"source block lists {len(listed)} {breakdown} of {where} "
                f"({', '.join(f'#{n}' for n in listed) or 'none'}), and {len(have)} are "
                f"accepted ({', '.join(f'#{n}' for n in have)})",
                True,
            )
        )
    for element in entry.elements:
        text = have.get(element.number)
        if text is None:
            continue
        named = f"{where} #{element.number}"
        if element.quote is None and text and not excused:
            found.append((element.line, f"source block lists {named} without its text", True))
        if element.quote is not None and element.quote != _as_quoted(text):
            found.append(
                (element.line, f"source block's quote of {named} isn't the accepted text", True)
            )
    return found
