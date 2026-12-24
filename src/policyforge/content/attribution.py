"""Does a line tagged with an element state that element? (1010)

`check` counts an element cited when some line of the document carries its
label, `[HITRUST 01.a Level 1 #2]` (983/15402). Whether that line states the
element is not read there, and cannot be (618: `check` cannot know what a
line means, only what it says). A tag on a line about account types, for an
element about the quarterly review, is counted cited, and no statement of the
document states the review. A citation is a claim about the source and must
be true (983/15667), so this is a measure of its own.

**The measure, not a repair, and never a gate.** Each element tag on a line is
put to the engine's `entail` judge: does the text up to the tag (the premise)
state the element's text (the hypothesis)? The premise is the sentence the
tag trails and the sentences before it in its item (its list item or
paragraph, wrapped lines included) that carry no citation of their own
(`tagged_lines`). A quote or a fenced block inside a list item is part of the
item's one statement to `content.deontic`, so it joins that premise, the
fence's content included. From the verdicts come two figures, per document
and per run (every document measured together):

- *misattributed tags*: element tags whose premise the judge says does not
  state the element, over the element tags judged;
- *stated nowhere*: elements tagged at least once, every tag judged, and no
  tag whose premise states them. 897's rule counts these unrepresented, so
  they are reported beside the elements the document doesn't tag anywhere
  (*uncited*, `check`'s count, read as `check` reads it).

A verdict is a model's opinion. It is reported beside `check`, never inside
it, and moves no exit code (`content/grounding.py` draws the same line).

**What a report may carry: labels, paths, line numbers and counts.** The
element text is the organization's breakdown, for a licensed catalog
licensed-derived text, and the line is the organization's Standard. Neither
is put in a `Measured` or a report, and nor is the judge's reason, which can
quote both. The judge is sent both, so `scripts/element_attribution.py`
allows only a judge on this machine.

**An element tag the measure does not judge is counted, never dropped.** A
tag on no statement `content.deontic` reads (`unplaced`), a label naming no
element in use (`nameless`, which `check` reports) and a judgment that failed
(`unjudged`) each have their own count. A claim that is never examined looks
exactly like a claim that passed (`entail/base.py`), so the figures name how
many tags they rest on.

An element tag is one `sources.element_citations` reads an element from,
which is how `check`'s element rule reads them. A label on a requirement id
the catalog in scope doesn't have reads as none. So it is in none of these
counts, and `check`'s element rule doesn't name it either.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

#: The judge said the line states the element.
STATES = "states"
#: The judge said it does not: `neutral` or `contradicted`.
NOT_STATED = "not stated"
#: No verdict: the judgment raised.
UNJUDGED = "unjudged"


@dataclass(frozen=True)
class TaggedLine:
    """One tagged statement of a document and the element tags it carries.

    `text` is what the judge is sent as the premise: the statement the tags
    trail, after the uncited sentences before it in its item (an item of
    several sentences and one tag claims all of them), its citations removed.
    It never leaves this object for a report.
    """

    path: str
    #: The file's line number, for a reader with the file open.
    line: int
    text: str
    #: `(catalog key, requirement id, element number)` for each element tag.
    tags: tuple[tuple[str, str, int], ...]


@dataclass(frozen=True)
class Judged:
    """One element tag on one line, and the judge's verdict on it."""

    path: str
    line: int
    catalog: str
    requirement_id: str
    number: int
    verdict: str

    @property
    def label(self) -> str:
        from policyforge.frameworks.elements import label

        return label(self.requirement_id, self.number)

    @property
    def key(self) -> str:
        """`path:line label`: how a hand reading names the same tag."""
        return f"{self.path}:{self.line} {self.label}"


@dataclass
class Measured:
    """One document's figures, or a run's. Labels and counts only."""

    documents: int = 0
    judged: list[Judged] = field(default_factory=list)
    #: Element tags on no statement the measure reads.
    unplaced: int = 0
    #: Element tags whose label names no element in use (`check` names them).
    nameless: int = 0
    #: Labels of elements tagged, every tag judged, no tag on a stating line.
    stated_nowhere: list[str] = field(default_factory=list)
    #: Labels of elements tagged, none on a stating line, some tag unjudged.
    undecided: list[str] = field(default_factory=list)
    #: Labels of elements of a measured statement the document doesn't tag
    #: anywhere, as `check`'s element rule reads its tags.
    uncited: list[str] = field(default_factory=list)
    #: `{exception type: count}` of the judgments that raised.
    failed: Counter = field(default_factory=Counter)

    @property
    def tags(self) -> int:
        return len(self.judged)

    @property
    def counted(self) -> Counter:
        return Counter(j.verdict for j in self.judged)

    @property
    def misattributed(self) -> int:
        return self.counted[NOT_STATED]

    @property
    def unjudged(self) -> int:
        return self.counted[UNJUDGED]

    @property
    def lines(self) -> int:
        return len({(j.path, j.line) for j in self.judged})

    @property
    def misattributed_lines(self) -> int:
        return len({(j.path, j.line) for j in self.judged if j.verdict == NOT_STATED})

    def add(self, other: Measured) -> None:
        self.documents += other.documents
        self.judged += other.judged
        self.unplaced += other.unplaced
        self.nameless += other.nameless
        self.stated_nowhere += other.stated_nowhere
        self.undecided += other.undecided
        self.uncited += other.uncited
        self.failed.update(other.failed)

    def as_dict(self) -> dict:
        decided = self.tags - self.unjudged
        return {
            "documents": self.documents,
            "element_tags": self.tags,
            "tagged_lines": self.lines,
            "judged": decided,
            "misattributed_tags": self.misattributed,
            "misattributed_rate": round(self.misattributed / decided, 4) if decided else None,
            "misattributed_lines": self.misattributed_lines,
            "unjudged": self.unjudged,
            "failed": dict(sorted(self.failed.items())),
            "unplaced": self.unplaced,
            "nameless": self.nameless,
            "stated_nowhere": sorted(self.stated_nowhere),
            "undecided": sorted(self.undecided),
            "uncited": sorted(self.uncited),
            "tags": [{"tag": j.key, "verdict": j.verdict} for j in self.judged],
        }


def _element_tags(text: str, scope) -> list[tuple[str, str, int]]:
    """Each element tag in `text`, as `check` reads one, in the order written."""
    from policyforge.content.sources import element_citations
    from policyforge.content.tags import source_tags

    found: list[tuple[str, str, int]] = []
    for tag in source_tags(text):
        found += sorted(element_citations(tag, scope))
    return found


def _block_starts(body: str) -> frozenset[int]:
    """The lines (1-based) on which a block begins, read from markdown-it's
    CommonMark tokens as `deontic` reads its blocks: each paragraph, list
    item, heading, quote, code block and break. Where a list item or a
    paragraph begins is CommonMark's to say, not a pattern's: `2026. ` opening
    a wrapped line continues its paragraph (only a `1.` can interrupt one),
    while `2.` after `1.` is the list's next item. A table is not a block of
    its own to CommonMark, so its rows are one paragraph. A start inside one
    of `deontic`'s statements parts nothing (`tagged_lines`)."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(body)
    return frozenset(token.map[0] + 1 for token in tokens if token.block and token.map)


def tagged_lines(doc, scope) -> tuple[list[TaggedLine], int]:
    """The statements of `doc` that carry an element tag, and how many element
    tags its body has on no statement.

    Statements are `content.deontic`'s, binding or not, and its headings: a
    tag on a sentence that states no duty is still a claim that the sentence
    states the element. A statement is credited with the tags `deontic` gives
    it, which includes a citation trailing it on the next line, and its
    premise takes in the uncited sentences before it in its item (its list
    item, or its paragraph), wrapped lines included, since a tag at the end
    of `A. B.` is read as citing both. Where an item begins is CommonMark's
    reading, through markdown-it as `deontic` reads its blocks
    (`_block_starts`): a new paragraph, list item or heading starts one, and
    a wrapped line, a lazy one included, does not. A table is one paragraph,
    as CommonMark reads it, so a row's premise can take in rows above it: a
    limit, not a reading of what a row claims. The premise is parted only
    between `deontic`'s statements, and `deontic` reads a quote or a fenced
    block inside a list item, blank line before it or not, as part of the
    item's statement: a tag after one has the item's text before it as its
    premise, the fence's content included. A limit too. A second paragraph
    or a nested list inside the item parts the premise only where `deontic`
    ends the sentence above it: inside an item, a paragraph ending in an
    abbreviation such as `U.S.` runs into the next one's statement, and so
    joins its premise. Read from the
    body every citation reader reads (`cited_body`), source blocks blanked, as
    `check` reads it. The tags of the whole body are counted as well, so a tag
    on no statement shows as `unplaced` rather than as nothing.
    """
    from policyforge.content.deontic import analyze, heading_statements

    body = doc.cited_body
    found: list[TaggedLine] = []
    placed: Counter = Counter()
    # The uncited sentences of the current item since its last citation: a tag
    # trailing `A. B. [tag]` claims the item's `A. B.`, where `deontic` gives
    # it to `B.` alone. `A. [t1] B. [t2]` stays two claims (1010, eng4's 15991).
    # A statement's line is where its sentence starts, so the premise is
    # emptied when a block begins on any line after the last statement's, up
    # to and including this one's (eng4's 16010 and 16042). A heading is a
    # block, and so is whatever follows it. A block inside one statement parts
    # nothing: a quote or a fence in a list item is in the item's (eng5's 16056).
    starts = _block_starts(body)
    before: list[str] = []
    last_line = None
    for statement in sorted(analyze(body) + heading_statements(body), key=lambda s: s.line):
        if last_line is None or not starts.isdisjoint(range(last_line + 1, statement.line + 1)):
            before = []
        last_line = statement.line
        tags: list[tuple[str, str, int]] = []
        for tag in statement.citations or ():
            tags += _element_tags(tag, scope)
        if statement.heading:
            tags = _element_tags(statement.text, scope)
        if not tags:
            if statement.citations:
                before = []
            else:
                before.append(statement.text)
            continue
        placed.update(tags)
        text = statement.text
        if not statement.heading and before:
            text = " ".join([*before, text])
        before = []
        if statement.heading:
            from policyforge.content.tags import source_tags

            for tag in source_tags(text):
                text = text.replace(tag, " ")
            text = " ".join(text.split())
        found.append(
            TaggedLine(
                path=doc.relative_path,
                line=statement.line + doc.body_offset,
                text=text,
                tags=tuple(tags),
            )
        )
    every = Counter(_element_tags(_blanked(body), scope))
    return found, sum((every - placed).values())


def _blanked(body: str) -> str:
    """`body` with its source blocks emptied, as `deontic.analyze` reads it."""
    from policyforge.content.sources import blank_source_blocks

    return blank_source_blocks(body)


def _verdict(entailer, premise: str, hypothesis: str, failed: Counter) -> str:
    """The judge's verdict. A judgment that raises is `UNJUDGED`, and its
    exception's type, never its message (which can quote what was sent), is
    counted in `failed`."""
    try:
        said = entailer.entails(premise, hypothesis)
    except Exception as exc:  # noqa: BLE001 - a failed judgment is counted, never read as one
        failed[type(exc).__name__] += 1
        return UNJUDGED
    return STATES if said.supports else NOT_STATED


def measure_document(doc, scope, in_use, entailer, expected=None) -> Measured:
    """`doc`'s figures, one judge call per element tag that names an element.

    `in_use` is `frameworks.elements.configured_elements()`, what `check`
    reads. `expected` is the `(catalog, requirement id)` pairs whose elements
    count as uncited when the document tags them nowhere: `check`'s, the statements the
    synthesis carries, when the caller has one; else the statements the
    document tags an element of.
    """
    from policyforge.frameworks.elements import label

    lines, unplaced = tagged_lines(doc, scope)
    result = Measured(documents=1, unplaced=unplaced)
    for line in lines:
        for catalog, rid, number in line.tags:
            have = in_use.sets.get((catalog, rid)) or ()
            element = next((e for e in have if e.number == number), None)
            if element is None:
                result.nameless += 1
                continue
            result.judged.append(
                Judged(
                    path=line.path,
                    line=line.line,
                    catalog=catalog,
                    requirement_id=rid,
                    number=number,
                    verdict=_verdict(entailer, line.text, element.text, result.failed),
                )
            )
    by_element: dict[tuple[str, str, int], list[str]] = {}
    for judged in result.judged:
        by_element.setdefault((judged.catalog, judged.requirement_id, judged.number), []).append(
            judged.verdict
        )
    for (_, rid, number), verdicts in sorted(by_element.items()):
        if STATES in verdicts:
            continue
        (result.undecided if UNJUDGED in verdicts else result.stated_nowhere).append(
            label(rid, number)
        )
    statements = (
        set(expected)
        if expected is not None
        else {(j.catalog, j.requirement_id) for j in result.judged}
    )
    # Cited as `check`'s element rule reads it (`_check_element_citations`'s
    # `written`): every tag in the body, on a statement or not. A tag on no
    # statement is counted `unplaced`, and its element is not uncited.
    from policyforge.content.sources import element_citations
    from policyforge.content.tags import source_tags

    tagged = {k for t in source_tags(doc.cited_body) for k in element_citations(t, scope)}
    for catalog, rid in sorted(statements):
        for element in in_use.sets.get((catalog, rid)) or ():
            if (catalog, rid, element.number) not in tagged:
                result.uncited.append(label(rid, element.number))
    return result


def expected_statements(doc, synthesis_dir: Path | None, scope) -> set | None:
    """The statements `check` holds `doc` to for its elements: those its
    synthesis cites, read as `_check_element_citations` reads them. None with
    no synthesis directory or no synthesis for `doc`."""
    from policyforge.content.sources import citation_keys
    from policyforge.content.tags import source_tags

    if synthesis_dir is None:
        return None
    source = synthesis_dir / f"{doc.slug}.md"
    if not source.exists():
        return None
    text = source.read_text(encoding="utf-8")
    return {key for tag in source_tags(text) for key in citation_keys(tag, scope)}


def agreement(judged: list[Judged], hand: dict[str, str]) -> dict:
    """The judge's verdicts against a hand reading, tag by tag, by key.

    `hand` maps `Judged.key` to `states` or `not stated`. Only tags both
    sides decided are compared; a tag only one side has, or one the judge
    left unjudged, is listed by key and is not in the rate.
    """
    mine = {j.key: j.verdict for j in judged}
    both = [k for k in mine if k in hand and mine[k] != UNJUDGED]
    disagree = sorted(k for k in both if mine[k] != hand[k])
    return {
        "compared": len(both),
        "agreed": len(both) - len(disagree),
        "rate": round((len(both) - len(disagree)) / len(both), 4) if both else None,
        "disagreements": [{"tag": k, "judge": mine[k], "hand": hand[k]} for k in disagree],
        "judge_only": sorted(k for k in mine if k not in hand),
        "hand_only": sorted(k for k in hand if k not in mine),
        "unjudged": sorted(k for k in mine if mine[k] == UNJUDGED and k in hand),
    }


def sheet(doc, scope, in_use) -> list[str]:
    """The keys of `doc`'s element tags that name an element, in the order
    written: a hand reader's sheet, labels and line numbers only. No judge."""
    from policyforge.frameworks.elements import label

    keys: list[str] = []
    for line in tagged_lines(doc, scope)[0]:
        for catalog, rid, number in line.tags:
            if any(e.number == number for e in in_use.sets.get((catalog, rid)) or ()):
                keys.append(f"{line.path}:{line.line} {label(rid, number)}")
    return keys


def judge_class(doc, in_use, config: dict | None) -> tuple[str, str]:
    """`(class, reason)` of what the judge is sent for `doc`: its lines and the
    elements in use, the most guarded of the document's stamp and each
    breakdown's catalog (`classify_path`; a breakdown of a licensed catalog is
    licensed-derived text). A breakdown whose catalog isn't found on disk
    reads as licensed, the guarded direction."""
    from policyforge.content.provenance import declared_content_class, stamped_class
    from policyforge.frameworks.levels import normalize_framework
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.llm.boundary import classify_path
    from policyforge.llm.boundary.classes import CONTENT_CLASSES, LICENSED, ORG_INTERNAL

    said: list[tuple[str, str]] = []
    stamped = stamped_class(declared_content_class(doc.metadata))
    said.append(
        (stamped or ORG_INTERNAL, f"{doc.relative_path}'s stamp" if stamped else doc.relative_path)
    )
    catalogs = {
        normalize_framework(f.name): f for f in catalogs_by_id(config).values() if f.has_controls
    }
    for key in sorted(in_use.frameworks):
        found = catalogs.get(key)
        if found is None:
            said.append((LICENSED, f"no catalog on disk for the breakdown of {key}"))
            continue
        klass = classify_path(found.controls_path, config)
        said.append((klass.klass, f"the breakdown of {key}: {klass.reason}"))
    return max(said, key=lambda pair: CONTENT_CLASSES.index(pair[0]))
