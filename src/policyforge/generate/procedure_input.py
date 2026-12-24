"""What a Procedure is drafted from: its Standard's requirements (536).

product's ruling P2 on 486 (comment 7553): *"the Procedure is drafted from
the Standard's requirement bullets (which carry the tags), not from the
synthesis again, so every Procedure step traces to a Standard section by
construction and 'no matching section' cannot arise."* Until 536 the
Standard and the Procedure were drafted independently from one synthesis,
and 20 of the Incident Response Procedure's 83 sections matched no section
of its Standard.

**A requirement is a passage that cites.** A list item or paragraph of the
Standard is given to the model, under its section's heading, when it holds
a citation that resolves in the run's catalogs. What cites nothing is not a
requirement the Procedure carries out: the parent-Policy sentence, the
ownership paragraph, the list of Procedures `generate` writes, and the
source blocks, which quote the catalogs rather than state the Standard.

**The Playbook is left out by never giving it** (80's ruling on #301,
`policy_writer._render_playbook`): a passage whose only citations are the
NIST AI RMF Playbook's is NIST's suggestion, and a Playbook tag is taken off
a passage that also cites a requirement.

**A segment's Procedure is given its segment's requirements** (536, default
3): each tag keeps only the parts of catalogs in the segment
(`content.sources.restrict_tag`), and a passage left with no tag is not
given. The Standard is one per topic, so this is the one place a segment's
scope narrows what its Procedure carries out.

**A passage that also cites a catalog outside the segment gives its words
from the segment's synthesis** (product's ruling (c) on 7626, comment 7631):
a synthesis merges two catalogs' requirements into one passage under one
tag, so narrowing the tag alone would put the other catalog's words under a
citation that never said them. Under the same Standard heading, the
Procedure is given instead the requirements of the segment's own synthesis
that cite the passage's in-segment parts; the heading stays the trace
anchor. An in-segment part no requirement of that synthesis cites is given
nothing and counted (`unmatched`), never filled from the passage.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: A list item at the margin, bulleted or numbered.
_ITEM_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})[ \t]+(?P<title>.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class ProcedureInput:
    """The requirements a Procedure is drafted from, and what was left out."""

    #: The text the model is given: headings, then each requirement passage.
    text: str
    #: Requirement passages given.
    requirements: int = 0
    #: Passages left out as citing only the Playbook.
    playbook: int = 0
    #: Passages left out as citing nothing in the segment.
    outside: int = 0
    #: Passages that also cite a catalog outside the segment, given as the
    #: segment synthesis's requirements instead (ruling (c)).
    replaced: int = 0
    #: The in-segment tags of every passage given or replaced: what the
    #: segment's Procedure owes, whatever words it was given for them.
    owed: tuple[str, ...] = ()
    #: In-segment requirements (catalog, id) of a replaced passage that no
    #: requirement of the segment's synthesis cites, so nothing carries them.
    unmatched: frozenset = frozenset()


def _without(text: str, tag: str) -> str:
    """`text` without `tag` and the space before it, and its backticks if
    it has a pair."""
    return re.sub(r"[ \t]*(`?)" + re.escape(tag) + r"\1", "", text)


def _passages(lines: list[str]) -> list[tuple[str, int, list[str]]]:
    """("heading" or "text", heading level, lines) in order: each heading,
    and each list item or paragraph with its continuation lines. Lines in a
    code fence stay with the passage the fence opens in."""
    out: list[tuple[str, int, list[str]]] = []
    current: list[str] | None = None
    fence = ""
    for line in lines:
        marker = _FENCE_RE.match(line)
        if fence:
            if current is not None:
                current.append(line)
            if marker and marker.group(1).startswith(fence):
                fence = ""
            continue
        if marker:
            fence = marker.group(1)[0] * 3
        heading = None if marker else _HEADING_RE.match(line)
        if heading:
            out.append(("heading", len(heading.group("hashes")), [heading.group("title")]))
            current = None
        elif not line.strip():
            current = None
        elif current is not None and (line[0] in " \t" or not _ITEM_RE.match(line)):
            current.append(line)
        else:
            current = [line]
            out.append(("text", 0, current))
    return out


def _requirement(text: str, scope, keep) -> tuple[str, list[str], bool, bool]:
    """(`text` with its Playbook tags taken off and every other tag narrowed
    to `keep`, those tags, whether only the Playbook was cited, whether a tag
    cites outside `keep`). `keep` None narrows nothing."""
    from policyforge.content.deontic import cites_playbook
    from policyforge.content.sources import split_tag
    from policyforge.content.tags import SOURCE_TAG_RE, is_citation_tag

    tags = [t for t in SOURCE_TAG_RE.findall(text) if is_citation_tag(t, scope)]
    kept: list[str] = []
    only_playbook = bool(tags)
    outside = False
    for tag in dict.fromkeys(tags):
        if cites_playbook(tag):
            text = _without(text, tag)
            continue
        only_playbook = False
        if keep is not None:
            narrowed, left_out = split_tag(tag, scope, keep)
            outside = outside or bool(left_out)
            if narrowed is None:
                text = _without(text, tag)
                continue
            text = text.replace(tag, narrowed)
            tag = narrowed
        kept.append(tag)
    return text, kept, only_playbook, outside


def procedure_input(standard: str, scope, *, keep=None, synthesis: str = "") -> ProcedureInput:
    """The Standard's requirements, by section, as the Procedure prompt is given them.

    `standard` is the Standard's body, without frontmatter. `scope` is the
    run's `CatalogScope`, the one the Procedure's brackets are read against.
    `keep(catalog)`, for a segment's Procedure, says whether a catalog is the
    segment's (`segments.in_segment`); None keeps every catalog, and
    `synthesis` is not read. `synthesis`, for a segment's Procedure, is the
    body of that segment's synthesis: the words given for a passage that also
    cites a catalog outside the segment. Without it such a passage's
    in-segment parts are all `unmatched`, and none of its words are given.
    """
    from policyforge.content.sources import blank_source_blocks
    from policyforge.content.tags import disk_scope
    from policyforge.content.traceability import _cited

    lines = blank_source_blocks(standard).split("\n")
    out: list[str] = []
    pending: list[str] = []
    given = playbook = outside = replaced = 0
    owed: list[str] = []
    unmatched: set = set()
    whole = disk_scope() if keep is not None else scope
    # The segment synthesis's requirements, each with what it cites, keyed
    # as a Procedure step is traced to a Standard section (`_cited`).
    own: list[tuple[str, set]] = []
    if keep is not None:
        for kind, _level, passage in _passages(blank_source_blocks(synthesis).split("\n")):
            if kind != "text":
                continue
            text, kept, _only_playbook, beyond = _requirement("\n".join(passage), whole, keep)
            if kept and not beyond:
                own.append((text, _cited(" ".join(kept), whole)))
    taken: set[int] = set()  # synthesis requirements given under this heading
    for kind, level, passage in _passages(lines):
        if kind == "heading":
            # The title is the Standard's, named to the model separately.
            pending = (
                [] if level < 2 else [*(h for h in pending if h[1] < level), (passage[0], level)]
            )
            taken = set()
            continue
        text, kept, only_playbook, beyond = _requirement("\n".join(passage), whole, keep)
        if not kept:
            if only_playbook:
                playbook += 1
            elif beyond:
                outside += 1
            continue
        owed += kept
        texts = [text]
        if beyond:
            # Ruling (c): the passage's words may be another catalog's; the
            # segment synthesis's requirements for its in-segment parts stand
            # in for them under the same heading.
            wanted = _cited(" ".join(kept), whole)
            found = [i for i, (_t, cites) in enumerate(own) if cites & wanted]
            unmatched |= wanted - set().union(*(own[i][1] for i in found))
            texts = [own[i][0] for i in found if i not in taken]
            taken.update(found)
            replaced += 1
            if not texts:
                continue
        if pending:
            for title, depth in pending:
                out += ["", f"{'#' * depth} {title}"]
            out.append("")
        pending = []
        out += texts
        given += 1
    return ProcedureInput(
        "\n".join(out).strip() + "\n",
        given,
        playbook,
        outside,
        replaced,
        tuple(owed),
        frozenset(unmatched),
    )
