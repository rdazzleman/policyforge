"""A Procedure's citations: out of its body, into its frontmatter.

The user's review of a real 20-topic run (2026-10-10): *"The procedure does
not need line-by-line citations. It should be in another section."* And on
2026-10-25 (486, round 1): *"the traceability section of the procedure
doesn't make any sense to me. maybe this information should be kept in a
separate output document that records traceability across the document
set."* product's ruling (c) on 536 (comment 7592) settles both: **the body
carries no citations, and the Procedure still carries its own**, in a
`traceability:` block in its frontmatter. The program-wide matrix
(`content.matrix`) is computed from the documents, never read back.

**The citations move; they are not dropped** (80's ruling on #22, comment
5944). `trace_procedure` takes every citation that resolves in the run's
`CatalogScope` out of the body and records it in an entry for the section
it sat in, and for the step where the draft tagged a step rather than a
heading. **One reader puts them back**: `citation_text` returns the body
with each entry's tags on its heading line and its steps' tags on their
step lines, so `check`, `satisfies` and `drift` read a Procedure's
citations through the same function, at the lines a person would look at.
A document without the block is read as its body, so a hand-written or
imported Procedure with inline tags reads as it always did.

**The mapping is computed, not written by the model.** The drafting prompt
asks for each requirement's tag on the step or heading that carries it out,
because the tag is the key: a section and a Standard section that cite the
same requirement are the same requirement. Each entry's `standard` names the
Standard sections that cite a requirement the section cites, read with the
one reader `satisfies` and `check` use (`topics.satisfies.parse_citations`).

**A list, not a mapping, and the tags are kept as drafted.** The block is
YAML, and the frontmatter writer sorts a mapping's keys, which would put a
Procedure's sections in alphabetical order; a list keeps the document's.
Two sections may share a heading, so the n-th entry for a heading is the
n-th heading of that name. Tags are compared as citations, not strings
(`content.sources.citation_keys`), but are written as drafted so a reader
sees the tag the step carried.

**A step that is only a citation is taken out, and its tags are the
section's.** A model told to put each tag on the step that carries it out
may instead write the tags as steps of their own after the real ones
(`1. [NIST IR-4(1) | FedRAMP]`; local qwen did, on 536's real-model check).
Once the tag moves, such a step is an empty list item, and recording the
tag against it would point a reader at a step that says nothing. So the
item is removed, the steps after it are numbered as the body now counts
them, and the tag is recorded in the section's `tags` and against no step,
so the one reader puts it on the heading (or on a kept step that also
carried it). No step of the draft claimed it, so code names none. A step
counts as only a citation when, with its tags out, every line of it is
blank or its number (with at most the one stop a tag can leave, `1..`); a
step with anything else in it stays. `generate` says
how many steps it took out, and from where.

**Only a bracket that resolves is moved.** `SOURCE_TAG_RE` matches by shape,
and a role written in that shape (`[Tier 2 Support]`, `[FedRAMP 3PAO]`) is a
placeholder to fill, not a citation. Moving it would delete the sentence's
only statement of who does the step. `is_citation_tag` is the same decision
`generate` already makes when it lists unresolved brackets, so a bracket that
is left behind here is one the run reports there.

**Limit** (product, 7592): a hand edit that renames a section or deletes a
step orphans its entry. `place_citations` says which, `check` reports it,
and `generate` rewrites the block whenever it rewrites the document.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from policyforge.mapping.crosswalk import NIST_ANCHOR

from .tags import SOURCE_TAG_RE, is_citation_tag

#: The frontmatter key holding a Procedure's citations (536; product's 7592).
TRACEABILITY_KEY = "traceability"

#: Where the program's traceability matrix is written (536, part 3).
MATRIX_PATH = "output/traceability.md"

#: The line `generate` writes under a Procedure's Related Standard (536).
POINTER = (
    "Which requirement each step carries out is recorded in this document's "
    f"frontmatter, and across the program in the traceability matrix, `{MATRIX_PATH}`."
)

_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})[ \t]+(?P<title>.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
#: A top-level ordered list item: a step.
_ITEM_RE = re.compile(r"^ {0,3}\d{1,9}[.)](?:[ \t]|$)")
#: A step's first line with nothing after its number but the punctuation a
#: tag can leave (`1. [NIST AC-2].` reads `1..` once the tag is out).
_BARE_ITEM_RE = re.compile(r"^ {0,3}\d{1,9}[.)][ \t]*[.,;:]?[ \t]*$")
#: A step's number, as written.
_ITEM_NUMBER_RE = re.compile(r"^(?P<indent> {0,3})(?P<n>\d{1,9})(?=[.)])")
_RELATED_RE = re.compile(r"^##[ \t]+Related Standards?[ \t]*$", re.IGNORECASE)

#: A tag with the backticks around it, or without. Paired or absent: an
#: unpaired backtick belongs to a code span that holds more than the tag, and
#: removing it would break the span. The whitespace before is taken too, so
#: "Set the limit [NIST AC-7]." reads "Set the limit.".
_TAG_RE = re.compile(
    r"[ \t]*(?:`(?P<ticked>"
    + SOURCE_TAG_RE.pattern
    + r")`|(?P<bare>"
    + SOURCE_TAG_RE.pattern
    + r"))"
)


@dataclass(frozen=True)
class Traced:
    """A Procedure after tracing."""

    #: The body, with no citation that resolves in the run's scope.
    text: str
    #: The frontmatter entries (`TRACEABILITY_KEY`), in document order.
    block: list[dict] = field(default_factory=list)
    #: The step sections no Standard section answers, as titled.
    unmatched: tuple[str, ...] = ()
    #: How many step sections were found.
    sections: int = 0
    #: How many citation tags moved into the block.
    moved: int = 0
    #: (section, how many) for each section that had steps holding nothing
    #: but citations, taken out of the body (see the module docstring).
    tag_only_steps: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class _Unit:
    """A heading and the lines it owns: through the line before the next
    heading at its level or higher, and a `###` also owns the `####` and
    deeper headings beneath it, so a step section's sub-headings are its
    own. `title` is "" for lines before the first heading."""

    title: str
    level: int
    start: int
    end: int


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, title) of every ATX heading outside a code fence."""
    found: list[tuple[int, int, str]] = []
    fence = ""
    for i, line in enumerate(lines):
        marker = _FENCE_RE.match(line)
        if marker:
            if not fence:
                fence = marker.group(1)[0] * 3
            elif marker.group(1).startswith(fence):
                fence = ""
            continue
        if fence:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            found.append((i, len(heading.group("hashes")), heading.group("title")))
    return found


def _units(lines: list[str]) -> list[_Unit]:
    """The body cut into units, the one cut the writer and the reader share."""
    heads = _headings(lines)
    units: list[_Unit] = []
    if not heads or heads[0][0] > 0:
        units.append(_Unit("", 0, 0, heads[0][0] if heads else len(lines)))
    k = 0
    while k < len(heads):
        start, level, title = heads[k]
        reach = max(level, 3)
        j = k + 1
        while j < len(heads) and heads[j][1] > reach:
            j += 1
        end = heads[j][0] if j < len(heads) else len(lines)
        units.append(_Unit(title, level, start, end))
        k = j
    return units


def _step_of(lines: list[str], unit: _Unit) -> list[int]:
    """For each line of `unit`, the step (1-based) it belongs to, 0 if none.

    A step is a top-level ordered list item, counted through the whole unit,
    sub-headings included. It runs until the next item, a heading, or a
    paragraph that starts at the margin after a blank line. A code fence is
    part of the step it opens in."""
    steps: list[int] = []
    count = current = 0
    blank = False
    fence = ""
    for i in range(unit.start, unit.end):
        line = lines[i]
        marker = _FENCE_RE.match(line)
        if fence:
            if marker and marker.group(1).startswith(fence):
                fence = ""
            steps.append(current)
            blank = False
            continue
        if marker:
            fence = marker.group(1)[0] * 3
            if line[0] not in " \t" and blank:
                current = 0
        elif (i == unit.start and unit.level) or _HEADING_RE.match(line):
            current = 0
        elif _ITEM_RE.match(line):
            count += 1
            current = count
        elif line.strip() and line[0] not in " \t" and blank:
            current = 0
        blank = not line.strip()
        steps.append(current)
    return steps


def _clean(title: str) -> str:
    return " ".join(title.split())


#: A `Source:` label as a draft writes one: in any emphasis, the colon inside
#: it or after it, `Sources` too (`**Source:**`, `**Source**:`, `*Sources:*`).
_LABEL = r"(?:\*\*|__|\*|_)?Sources?(?:\*\*|__|\*|_)?[ \t]*:(?:\*\*|__|\*|_)?"
#: What a label's tags can leave behind them: the separators between tags,
#: and the period a sentence ends on (`**Source:** [NIST AC-2].`).
_LEFT = r"(?:[ \t,;|&]|\band\b)*(?:\.[ \t]*)?"
#: The label as a line's whole text, after indentation and a bullet. A step's
#: number is kept, so the mover sees a bare step (`_BARE_ITEM_RE`).
_EMPTY_SOURCE_LINE_RE = re.compile(
    rf"^(?P<item> {{0,3}}\d{{1,9}}[.)])?[ \t]*(?:[-*+][ \t]+)?{_LABEL}{_LEFT}$", re.IGNORECASE
)
#: The label at a line's end, after a separator (` | `, a dash) or a
#: sentence's end, with the separator. Only there does it read as a label:
#: `Open Source:` is a sentence's words.
_EMPTY_SOURCE_END_RE = re.compile(
    rf"(?:[ \t]*\||[ \t]+(?:--?|\u2013|\u2014)|(?<=[.!?;)]))[ \t]*{_LABEL}{_LEFT}$", re.IGNORECASE
)
#: The label alone in parentheses: `Lock it (Source: [NIST AC-7]).`
_EMPTY_SOURCE_PAREN_RE = re.compile(rf"[ \t]*\([ \t]*{_LABEL}{_LEFT}\)", re.IGNORECASE)
#: A table's delimiter row (`|---|:--:|`, `--- | ---`).
_DELIMITER_ROW_RE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")


def _without_empty_source(line: str) -> str:
    """`line` without a `Source:` label its taken tags left with nothing
    after it but the separators between them (#606). A label with anything
    else after it (`**Source:** see step 3`) stays."""
    whole = _EMPTY_SOURCE_LINE_RE.match(line)
    if whole:
        return whole.group("item") or ""
    line = _EMPTY_SOURCE_PAREN_RE.sub("", line)
    return _EMPTY_SOURCE_END_RE.sub("", line)


def _shielded(lines: list[str]) -> set[int]:
    """The lines of a code fence or a table: a label's cleanup never touches
    them, since a `|` there is a cell's edge and code is as written."""
    shielded: set[int] = set()
    fence = ""
    for i, line in enumerate(lines):
        marker = _FENCE_RE.match(line)
        if marker and (not fence or marker.group(1).startswith(fence)):
            fence = "" if fence else marker.group(1)[0] * 3
            shielded.add(i)
        elif fence or line.lstrip(" \t>").startswith("|"):
            shielded.add(i)
    start = 0
    for i in range(len(lines) + 1):
        if i == len(lines) or not lines[i].strip():
            block = range(start, i)
            if any("|" in lines[j] and _DELIMITER_ROW_RE.match(lines[j]) for j in block):
                shielded.update(j for j in block if "|" in lines[j])
            start = i + 1
    return shielded


def _take(text: str, takes) -> tuple[str, list[str]]:
    """`text` without each tag `takes` accepts, and those tags as written.

    On each line a tag was taken from, a `Source:` label left empty goes too
    (`_without_empty_source`), and a line left blank goes as a line, with no
    blank line doubled (`_without_removed`): a blank line left between two
    items makes a loose list. A line nothing was taken from is never
    changed, nor a line of a table or a code fence: callers pass a whole
    Policy draft, and a table row's closing `|` is not a separator."""
    taken: list[str] = []
    parts: list[str] = []
    at: list[int] = []
    end = size = 0
    for match in _TAG_RE.finditer(text):
        tag = match.group("ticked") or match.group("bare")
        kept = text[end : match.start()]
        if takes(tag):
            taken.append(tag)
            at.append(size + len(kept))
        else:
            kept += match.group(0)
        parts.append(kept)
        size += len(kept)
        end = match.end()
    parts.append(text[end:])
    out = "".join(parts)
    if not at:
        return out, taken
    lines = out.split("\n")
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    shielded = _shielded(lines)
    kept: list[str | None] = list(lines)
    for i in {bisect_right(starts, offset) - 1 for offset in at} - shielded:
        line = _without_empty_source(lines[i])
        kept[i] = line if line.strip() else None
    return _without_removed(kept), taken


def strip_tags(text: str, scope) -> tuple[str, list[str]]:
    """`text` without the citations that resolve in `scope`, and those tags.

    The tags are returned as written, in order. Brackets that do not resolve
    stay: see the module docstring. A `Source:` label the tags leave empty
    goes with them (`_take`).
    """
    return _take(text, lambda tag: is_citation_tag(tag, scope))


def strip_tag_shaped(text: str) -> tuple[str, list[str]]:
    """`text` without every span shaped like a framework tag, resolved or not,
    and those spans as written.

    What `strip_tags` leaves: a span that doesn't resolve in the run's
    catalogs (`[NIST AC-99]`, `[HITRUST 01.a]`) is still tag-shaped, and a
    document that carries no inline tags has none of them either. The caller
    names what this took, since none of it was checked against a catalog.
    """
    return _take(text, lambda tag: True)


def _cited(text: str, scope) -> set[tuple[str, str]]:
    """The requirements `text` cites, as `satisfies` resolves them.

    Keyed by the catalog and requirement a citation stands for, so
    `[NIST SC-8]` and `[NIST 800-53 SC-8]` are one requirement. A citation
    that resolves to nothing is kept as written, so two sections that cite
    the same unknown id still meet. **A tailoring's id is keyed as 800-53's**
    (`sources.covered`'s rule): `normalize_tag` writes FedRAMP's IR-4 as
    `[NIST IR-4 | FedRAMP]` in the Standard, and a segment Procedure given
    `[FedRAMP IR-4]` from it (`sources.restrict_tag`) carries out that section.
    """
    from policyforge.topics.satisfies import parse_citations

    from .sources import tailorings

    tailored = tailorings(scope)
    keys: set[tuple[str, str]] = set()
    for framework, requirement_id, _, _ in parse_citations(text, scope.names, scope.index, scope):
        catalog, standing_for = scope.standing_for(framework, requirement_id)
        if standing_for:
            if catalog in tailored:
                catalog = NIST_ANCHOR
            keys.update((catalog, resolved) for resolved in standing_for)
        else:
            keys.add((" ".join(framework.split()).casefold(), requirement_id))
    return keys


def _clean_title(title: str, scope) -> str:
    return _clean(strip_tags(title, scope)[0])


def standard_sections(standard: str, scope) -> list[tuple[str, str]]:
    """(title, text) for each section of a Standard below its title.

    **A section's text is its own, not its children's.** A Standard that
    nests `### 4.2 Access Control` under `## 4. Procedures` is answered by
    4.2, the most specific heading that holds the citation, and not by 4. A
    section title that occurs under two parents is shown with its parent, so
    a reader is never sent to a heading they would find twice. Source blocks
    quote the catalog, not the Standard, and are left out.
    """
    from .sources import blank_source_blocks

    lines = blank_source_blocks(standard).split("\n")
    heads = _headings(lines)
    found: list[tuple[str, str, str]] = []  # (parent, title, text)
    stack: list[tuple[int, str]] = []
    for k, (start, level, title) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        if level < 2:
            stack = []
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        title = _clean_title(title, scope)
        parent = stack[-1][1] if stack else ""
        stack.append((level, title))
        found.append((parent, title, "\n".join(lines[start:end])))
    repeated = {t for _, t, _ in found if sum(1 for _, u, _ in found if u == t) > 1}
    return [
        (f"{parent}: {title}" if parent and title in repeated else title, text)
        for parent, title, text in found
    ]


def trace_procedure(procedure: str, standard: str, scope) -> Traced:
    """`procedure` with every citation moved out of its body into the block.

    `standard` is the Standard's body, without frontmatter. `scope` is the
    run's `CatalogScope` (`cli.generate._run_scope`), the one `generate`
    already reads brackets against.

    The step sections are the `###` sections under "Procedure Steps", or
    every `###` section when the draft has no such heading. Each gets an
    entry, cited or not, so a step section no Standard section answers is
    listed with an empty `standard`; any other section gets one only if it
    carried a citation, so nothing a draft cited is lost.
    """
    lines = procedure.split("\n")
    units = _units(lines)

    in_steps = saw_steps = False
    is_step: list[bool] = []
    for unit in units:
        if unit.level == 2:
            in_steps = unit.title.strip().casefold() == "procedure steps"
            saw_steps = saw_steps or in_steps
        is_step.append(unit.level == 3 and in_steps)
    if not saw_steps:
        is_step = [unit.level == 3 for unit in units]

    cited_sections = [
        (title, _cited(text, scope)) for title, text in standard_sections(standard, scope)
    ]
    out: list[str | None] = list(lines)
    block: list[dict] = []
    unmatched: list[str] = []
    tag_only: list[tuple[str, int]] = []
    moved = 0
    for unit, step_section in zip(units, is_step, strict=True):
        text = "\n".join(lines[unit.start : unit.end])
        steps_of = _step_of(lines, unit)
        tags: list[str] = []
        by_step: dict[int, list[str]] = {}
        for offset, i in enumerate(range(unit.start, unit.end)):
            out[i], taken = strip_tags(lines[i], scope)
            if taken and not out[i].strip():
                # Gone as a line, as in `_take`: a blank one left in a
                # step's list makes it a loose one.
                out[i] = None
            moved += len(taken)
            for tag in taken:
                if tag not in tags:
                    tags.append(tag)
                step = steps_of[offset]
                if step and tag not in by_step.setdefault(step, []):
                    by_step[step].append(tag)
        bare = _bare_steps(out, unit, steps_of, by_step)
        for offset, step in enumerate(steps_of):
            if step in bare and _BARE_ITEM_RE.match(out[unit.start + offset] or ""):
                out[unit.start + offset] = None
        if bare:
            _renumber(out, unit, steps_of, bare)
        if not step_section and not tags:
            continue
        cited = _cited(text, scope)
        named = [title for title, theirs in cited_sections if cited & theirs]
        title = _clean_title(unit.title, scope)
        entry: dict = {"section": title, "standard": named, "tags": tags}
        # A step after a removed one is numbered as the body now counts it.
        kept = {
            n - sum(1 for b in bare if b < n): t
            for n, t in sorted(by_step.items())
            if t and n not in bare
        }
        if kept:
            entry["steps"] = kept
        block.append(entry)
        if bare:
            tag_only.append((title, len(bare)))
        if step_section and not named:
            unmatched.append(title)
    return Traced(
        _without_removed(out),
        block,
        tuple(unmatched),
        sections=sum(is_step),
        moved=moved,
        tag_only_steps=tuple(tag_only),
    )


def _bare_steps(
    out: list[str | None], unit: _Unit, steps_of: list[int], by_step: dict[int, list[str]]
) -> set[int]:
    """The steps of `unit` that held citations and nothing else: once their
    tags are out (`out`), every line of the step is blank or its number."""
    held: dict[int, list[str]] = {}
    for offset, step in enumerate(steps_of):
        if step in by_step:
            held.setdefault(step, []).append(out[unit.start + offset] or "")
    return {
        step
        for step, step_lines in held.items()
        if all(not line.strip() or _BARE_ITEM_RE.match(line) for line in step_lines)
    }


def _renumber(out: list[str | None], unit: _Unit, steps_of: list[int], bare: set[int]) -> None:
    """Number each kept step of `unit` as the body now counts it, where the
    draft numbered it by its count: `3.` after a removed `2.` reads `2.`. A
    number written otherwise (`1.` on every step, a second list starting
    again) renders the same either way and is left as written."""
    seen = 0
    for offset, step in enumerate(steps_of):
        if not step or step == seen:
            continue
        # A step's first line is its item: `_step_of` starts a step nowhere else.
        seen = step
        i = unit.start + offset
        line = out[i]
        if step in bare or line is None:
            continue
        number = _ITEM_NUMBER_RE.match(line)
        if number and int(number.group("n")) == step:
            now = step - sum(1 for b in bare if b < step)
            out[i] = f"{number.group('indent')}{now}{line[number.end() :]}"


def _without_removed(out: list[str | None]) -> str:
    """The body without the removed lines (None), and with no blank line
    doubled where a removed one sat between two."""
    kept: list[str] = []
    after_removed = False
    for line in out:
        if line is None:
            after_removed = True
            continue
        if after_removed and not line.strip() and kept and not kept[-1].strip():
            continue
        after_removed = after_removed and not line.strip()
        kept.append(line)
    return "\n".join(kept)


def with_pointer(text: str, standard_title: str) -> str:
    """`text` with the matrix pointer as the last line of Related Standard.

    Written by code, so every Procedure has it in the same words; a draft
    with no Related Standard is given one naming its Standard. Never twice.
    """
    if POINTER in text:
        return text
    lines = text.rstrip("\n").split("\n")
    heads = _headings(lines)
    at = next((k for k, (i, _, _) in enumerate(heads) if _RELATED_RE.match(lines[i])), None)
    if at is None:
        return (
            "\n".join([*lines, "", "## Related Standard", "", standard_title, "", POINTER]) + "\n"
        )
    end = heads[at + 1][0] if at + 1 < len(heads) else len(lines)
    while end > heads[at][0] + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join([*lines[:end], "", POINTER, "", *lines[end:]]).rstrip("\n") + "\n"


# ---- the one reader ------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    """One entry of a `traceability:` block, as read."""

    section: str
    standard: tuple[str, ...]
    tags: tuple[str, ...]
    steps: tuple[tuple[int, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Placed:
    """A document's citation text, and what of its block found no place."""

    text: str
    #: Whether the document carries a `traceability:` block at all.
    has_block: bool = False
    #: Entries whose heading the body no longer has.
    orphaned: tuple[str, ...] = ()
    #: (section, step) for a step the body's section no longer has.
    missing_steps: tuple[tuple[str, int], ...] = ()
    #: What in the block could not be read, said for `check`.
    problems: tuple[str, ...] = ()


def _strings(value) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return tuple(value)


def read_block(metadata) -> tuple[list[Entry], list[str]]:
    """The entries of a document's `traceability:` block, and what could not
    be read. An entry that can't be read is left out and named, never
    guessed at: `check` reports it, since its citations are then lost to
    every reader."""
    block = metadata.get(TRACEABILITY_KEY) if isinstance(metadata, dict) else None
    if block is None:
        return [], []
    if not isinstance(block, list):
        return [], [f"`{TRACEABILITY_KEY}:` is not a list of sections"]
    entries: list[Entry] = []
    problems: list[str] = []
    for n, raw in enumerate(block, start=1):
        if not isinstance(raw, dict) or not isinstance(raw.get("section"), str):
            problems.append(f"entry {n} of `{TRACEABILITY_KEY}:` has no `section:`")
            continue
        tags = _strings(raw.get("tags", []))
        standard = _strings(raw.get("standard", []))
        steps_raw = raw.get("steps", {}) or {}
        steps: list[tuple[int, tuple[str, ...]]] = []
        ok = tags is not None and standard is not None and isinstance(steps_raw, dict)
        if ok:
            for key, value in steps_raw.items():
                each = _strings(value)
                if isinstance(key, bool) or not isinstance(key, int) or key < 1 or each is None:
                    ok = False
                    break
                steps.append((key, each))
        if not ok:
            problems.append(
                f"entry {n} of `{TRACEABILITY_KEY}:` ({raw['section']!r}) is not "
                "`section`, `standard` and `tags` lists, and `steps` numbered from 1"
            )
            continue
        entries.append(Entry(raw["section"], standard, tags, tuple(sorted(steps))))
    return entries, problems


def place_citations(body: str, metadata) -> Placed:
    """`body` with its block's citations put back where they were drafted.

    Each entry's tags go on its heading's line, and a step's on the line its
    step starts, so a line number read from the result is the file's. An
    entry whose heading is gone is written after the body under its own
    heading, so its citations are still read, and is named in `orphaned`; a
    step the section no longer has puts its tags on the heading and is named
    in `missing_steps`.
    """
    entries, problems = read_block(metadata)
    has_block = isinstance(metadata, dict) and TRACEABILITY_KEY in metadata
    if not entries:
        return Placed(body, has_block, problems=tuple(problems))
    lines = body.split("\n")
    units = _units(lines)
    free: dict[str, list[_Unit]] = {}
    for unit in units:
        free.setdefault(_clean(unit.title), []).append(unit)
    added: dict[int, list[str]] = {}
    orphaned: list[Entry] = []
    missing: list[tuple[str, int]] = []
    for entry in entries:
        queue = free.get(_clean(entry.section))
        if not queue:
            orphaned.append(entry)
            continue
        unit = queue.pop(0)
        steps_of = _step_of(lines, unit)
        starts = [
            unit.start + k
            for k, step in enumerate(steps_of)
            if step and (k == 0 or steps_of[k - 1] != step)
        ]
        on_steps: set[str] = set()
        heading_tags: list[str] = []
        for number, tags in entry.steps:
            if number <= len(starts):
                added.setdefault(starts[number - 1], []).extend(tags)
                on_steps.update(tags)
            else:
                missing.append((entry.section, number))
                heading_tags += [t for t in tags if t not in heading_tags]
        heading_tags += [t for t in entry.tags if t not in on_steps and t not in heading_tags]
        if heading_tags:
            added.setdefault(unit.start, []).extend(heading_tags)
    for i, tags in added.items():
        lines[i] = (lines[i].rstrip() + " " + " ".join(tags)).lstrip()
    text = "\n".join(lines)
    if orphaned:
        tail = []
        for entry in orphaned:
            cited = list(dict.fromkeys([*entry.tags, *(t for _, ts in entry.steps for t in ts)]))
            tail += ["", f"### {entry.section}", "", " ".join(cited)]
        text = text.rstrip("\n") + "\n" + "\n".join(tail) + "\n"
    return Placed(
        text,
        has_block,
        tuple(e.section for e in orphaned),
        tuple(missing),
        tuple(problems),
    )


def citation_text(document) -> str:
    """The text every reader of a document's citations reads (product's
    ruling (c), 7592): its body, with its `traceability:` block's citations
    put back where they were drafted (`place_citations`). A document without
    the block is its body. `document` is anything with `body` and, if it
    has frontmatter, `metadata`.

    A Standard's canned blocks (537) are blanked, line numbers kept: they are
    written by code and cite nothing, but their own text names example tags
    (`[NIST 800-53 AC-2]`), which a reader of citations would take for the
    document's and report as naming a catalog the program does not hold."""
    from .canned import blank_canned_blocks

    return place_citations(
        blank_canned_blocks(document.body), getattr(document, "metadata", None) or {}
    ).text


def body_citations(body: str, scope) -> list[str]:
    """The citations in `body` that resolve in `scope`, as written: what a
    generated Procedure's body must not hold."""
    return [tag for tag in SOURCE_TAG_RE.findall(body) if is_citation_tag(tag, scope)]
