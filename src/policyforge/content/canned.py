"""A Standard's canned front and back matter (537, product's wording in 9355).

A Standard opened on a title and a model-written paragraph and ended on a
source block; nothing said what a Standard is here, which frameworks it maps,
how to read a tag or a placeholder, who reviews it or what sits around it.
Six blocks say it, **written by code from config, the registry and the
`generated_by` stamp, never by the model**: deterministic, free, and the same
shape in every Standard.

    top, after the title (and the parent-Policy sentence):
        about          what a Standard is, who owns it, when it is reviewed
        frameworks     the stamp's catalogs, one row each, in the stamp's order
        reading        placeholders (counted), sources, tags
    bottom, after the last section:
        related        the Policy, the Procedure(s), the traceability matrix
        exceptions     `org.exceptions.process`, or who approves one
        control        owner, version, how and when it was generated, inputs

**Each block is marked**, as a source block is:

    <div data-policyforge="canned:about">

    ## About this Standard

    ...

    </div>

and everything that reads a Standard for its sentences, citations or
placeholders skips it (`sources.blank_source_blocks` blanks a canned block as
it blanks a source block), `body_digest` leaves it out of the hash that tells
an edit from what `generate` wrote, and `build` writes a fresh one over a
Standard it holds (`refresh`). A person's edit inside a block is therefore
never held, and never kept: the next `build` replaces it.

**A block never reaches past its own content.** It holds one heading, its
own, and no line that opens or closes a `<div`: `render` demotes any heading
in config text to bold and escapes any such line at any indent (outside a
code fence, where the text is code and stays as written; in an indented
code block the escape shows). So the search for a block's `</div>`
(`_blocks`) ends, leaving the block UNCLOSED, at a second heading, a raw
`<div`, or another canned open: a block whose close was lost is never
stretched over the body that follows it to the person's own `</div>`, which
`refresh` would then replace. It is not skipped: `check` names it and `build`
leaves it as it is, the loud direction.

**On a page a block is a pair of `anchor` macros** (`anchor_name`), written by
`confluence_exporter` and read back into the marker lines by
`confluence_importer`, since nothing says a server keeps a `data-*` div. An
anchor renders nothing, so the page reads the same. The rest of the round trip
holds a block to the rule above: `pull` keeps the file's block (`keep_blocks`)
and names one that differs on the page (`differing_blocks`),
`publish` and `wiki-drift` don't read a page as moved for what differs inside
a block the file holds (`Publisher.same_outside_canned`), and `edit-topic` takes the blocks
out before the model sees the page and puts them back (`restore_blocks`). A
server dropping the anchors leaves the text as the page's own, which `pull`
says: nothing here has run against a real Confluence.

**What the wording takes from where.** Each fact has one source: the
organization's name and exception text from `org:`, the topic's owner, review
cadence, scope and Policy from the registry (a topic's `scope`, else its
Policy's; a phrase that finishes "It applies to ..."), the catalogs, models,
inputs digest, engine version and date from the stamp, the Procedures and
Policy from the files on disk (a line says "not yet generated" until the file
exists), the Version from the history store, and what a licensed catalog's
text is doing in the document from the document's own source blocks. Where a source is
empty the sentence keeps an `[Assignment: ...]` placeholder, and `count_undecided`
counts it with the document's tokens: **one counter** (`parameters.tokens`), used for the "How
to read this document" number and by `check`, so they agree by construction.
`policyforge parameters` records the tokens and not these: the paragraph and
`check` say which key a placeholder comes from (`Origin`).

**Assumptions the wording makes, stated so they are not found later:**

- A topic whose registry entry and Policy state no `scope` keeps
  `[Assignment: who this Standard applies to]`, and the Standard is a draft
  under `check --strict` until the registry states one.
- A block's search for its close follows ATX headings (`## x`), which
  `generate` writes and `mdformat` rewrites setext into; a setext heading
  written by hand in the body after a block whose close was lost does not end
  the search, the next raw `<div`, ATX heading or canned open does.
- A date placeholder (`last review date`, `next review date`) is not placed
  by the sentence naming where a placeholder comes from: it appears with an
  empty cadence (which that sentence names) or where the stamp lost its date.
- A manifest declares no kind. A catalog's role is `tailoring` when its
  manifest says `tailors:`, `baseline` when a tailoring of it is among the
  document's own catalogs, and `catalog` otherwise: regulation and guidance
  are not told apart.
- A cadence is dated only where it is a closed phrase (annual, semi-annual,
  quarterly, monthly): `continuous`, `per-release` and anything else is shown
  as written and has no next-review date.
- A catalog the stamp names that is not on disk is shown as `catalog`,
  `as loaded`, and treated as licensed (a manifest that cannot be read grants
  nothing), and the sentence says it is treated so, not that it is.
"""

from __future__ import annotations

import calendar
import datetime
import functools
import os
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

ABOUT = "about"
FRAMEWORKS = "frameworks"
READING = "reading"
RELATED = "related"
EXCEPTIONS = "exceptions"
CONTROL = "control"

#: The blocks above the first section, and below the last, in order.
FRONT = (ABOUT, FRAMEWORKS, READING)
BACK = (RELATED, EXCEPTIONS, CONTROL)

CLOSE = "</div>"
_OPEN_RE = re.compile(r'^<div data-policyforge="canned:(?P<name>[a-z][a-z-]*)">$')
#: A backtick fence's info string holds no backtick (CommonMark): a line that
#: opens with three and has another later is a code span, not a fence.
_FENCE_RE = re.compile(r"^(`{3,}(?=[^`]*$)|~{3,})")
#: What a block's own content never holds (see the module docstring): an ATX
#: heading past its own, and a line that starts or ends a `<div`. **At any
#: indent**: `_blocks` closes at a `</div>` whatever its indent (a block is
#: ours, written at column 0), so `_contain` has to escape one at any indent
#: too, in a list item as well as in a paragraph. One predicate for both.
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
_RAW_DIV_RE = re.compile(r"^\s*</?div(?=[\s/>]|$)", re.IGNORECASE)
#: What a sentence after the title can't start with: a heading or a fence, and
#: the line under a heading written with one.
_NOT_A_SENTENCE_RE = re.compile(r"^\s{0,3}(?:#{1,6}(?:\s|$)|`{3,}|~{3,})")
_UNDERLINE_RE = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")

#: What a sentence says where its source is empty. Each is a bracket the
#: counter reads, so an open decision is counted wherever it sits.
SCOPE_PLACEHOLDER = "[Assignment: who this Standard applies to]"
APPROVER_PLACEHOLDER = "[Assignment: exception approver]"
OWNER_PLACEHOLDER = "[Assignment: topic owner]"
CADENCE_PLACEHOLDER = "[Assignment: review cadence]"
LAST_REVIEW_PLACEHOLDER = "[Assignment: last review date]"
NEXT_REVIEW_PLACEHOLDER = "[Assignment: next review date]"

#: What a catalog the stamp names is called where nothing better is known.
UNKNOWN_REVISION = "as loaded"
NO_ORGANIZATION = "the organization"

#: The key `generate` stamps the date it wrote the document under.
GENERATED_ON = "generated_on"


def today() -> str:
    """The date `generate` stamps, as ISO. One function so a test can fix it."""
    return datetime.date.today().isoformat()


def open_line(name: str) -> str:
    return f'<div data-policyforge="canned:{name}">'


# ---- finding the blocks ---------------------------------------------------------


@dataclass(frozen=True)
class CannedSpan:
    """One closed block: its name and the (open, close) line indexes."""

    name: str
    start: int
    end: int


def _closes_fence(line: str, fence: str) -> bool:
    return len(line) >= len(fence) and set(line) == {fence[0]}


def _blocks(text: str) -> tuple[list[CannedSpan], list[int], dict[int, tuple[int, int | None]]]:
    """(each closed canned block, the line index of each open with no close,
    and for an open a fence had a part in, (the fence's line index, the
    `</div>` it read as code) by the open's). The second is None when that
    fence is the one the search ran off the end inside: the fence is then
    measured as never closed. A fence that read a `</div>` and paired with a
    later fence line comes first, since what follows that pairing is out of
    step: a good later fence's closer reads as an opener.

    A block ends at its own `</div>`, and only there, and the search for it
    ends at anything the block's own content never holds: **a second heading**
    (the block's own is its first; `render` demotes any heading in config
    text), **a raw `<div`** (escaped likewise) and another canned open. Past
    one of them the block is UNCLOSED, so a lost close leaves THAT block open
    and `check` names it, rather than stretching the block over the body that
    follows to the person's own `</div>` and replacing everything between.
    Fences of backticks or tildes are followed: a block written inside a code
    example is an example, and a heading, `<div` or `</div>` inside a fence in
    a block is code and ends nothing, so a fence never closed takes the search
    to the end of the document, past the block's own `</div>` if it has one."""
    lines = text.split("\n")
    spans: list[CannedSpan] = []
    unclosed: list[int] = []
    held_open: dict[int, tuple[int, int | None]] = {}
    i = 0
    outer = ""
    while i < len(lines):
        stripped = lines[i].strip()
        if outer:
            if _closes_fence(stripped, outer):
                outer = ""
            i += 1
            continue
        opened = _FENCE_RE.match(stripped)
        if opened:
            outer = opened.group(1)
            i += 1
            continue
        found = _OPEN_RE.match(lines[i].rstrip())
        if not found:
            i += 1
            continue
        fence = ""
        fence_at = 0
        read_as_code = None
        headed = False
        close = None
        for j in range(i + 1, len(lines)):
            inner = lines[j].strip()
            if fence:
                if _closes_fence(inner, fence):
                    fence = ""
                elif inner == CLOSE and read_as_code is None:
                    read_as_code = (fence_at, j)
                continue
            started = _FENCE_RE.match(inner)
            if started:
                fence = started.group(1)
                fence_at = j
            elif inner == CLOSE:
                close = j
                break
            elif _RAW_DIV_RE.match(lines[j]):
                break
            elif _HEADING_RE.match(lines[j]):
                if headed:
                    break
                headed = True
        if close is None:
            unclosed.append(i)
            if read_as_code and not (fence and fence_at == read_as_code[0]):
                held_open[i] = read_as_code
            elif fence:
                held_open[i] = (fence_at, None)
            i += 1
        else:
            spans.append(CannedSpan(found.group("name"), i, close))
            i = close + 1
    return spans, unclosed, held_open


def canned_spans(text: str) -> list[CannedSpan]:
    """Each closed canned block in `text`, in document order."""
    return _blocks(text)[0]


def has_canned_blocks(text: str) -> bool:
    return bool(_blocks(text)[0])


def unclosed_canned_blocks(text: str) -> list[int]:
    """The 1-based line of each canned-block open with no close of its own."""
    return [i + 1 for i in _blocks(text)[1]]


def fence_held_canned_blocks(text: str) -> dict[int, tuple[int, int | None]]:
    """{the 1-based line of an unclosed block's open: (the 1-based line of the
    code fence, of the `</div>` it read as code)}, the second None when the
    search ran off the end inside that fence, which is never closed. A block
    with no `</div>` in a fence, whose search ended at a heading or a `<div`,
    isn't here, whatever fence comes later."""
    return {
        i + 1: (fence + 1, None if close is None else close + 1)
        for i, (fence, close) in _blocks(text)[2].items()
    }


def blank_canned_blocks(text: str) -> str:
    """`text` with every closed canned block's lines emptied, line numbers
    kept, as `sources.blank_source_blocks` blanks a source block. An unclosed
    block is left as it is, and `check` names it."""
    spans = canned_spans(text)
    if not spans:
        return text
    lines = text.split("\n")
    for span in spans:
        for k in range(span.start, span.end + 1):
            lines[k] = ""
    return "\n".join(lines)


def strip_canned_blocks(text: str, *, only: Collection[str] | None = None) -> str:
    """`text` without its canned blocks: each block's lines and the one blank
    line written after it, so a document with blocks reads, once they are
    taken out, as the document did before they were put in. Unchanged where
    there are none. With `only`, the blocks of those names and no others."""
    spans = [s for s in canned_spans(text) if only is None or s.name in only]
    if not spans:
        return text
    lines = text.split("\n")
    for span in reversed(spans):
        end = span.end + 1
        if end < len(lines) and not lines[end].strip():
            end += 1
        del lines[span.start : end]
    return "\n".join(lines)


def anchor_name(name: str, *, end: bool = False) -> str:
    """The name of the Confluence `anchor` macro that stands for a block's
    open, or with `end` for its close (see the module docstring)."""
    return f"policyforge-canned-{name}" + ("-end" if end else "")


def marker_lines(text: str) -> list[tuple[int, str, bool]]:
    """(line index, block name, whether it is the close) for each marker line
    of a block this module writes, in document order: both lines of a closed
    block, and the open of an unclosed one. A block of any other name isn't
    this module's to carry and is left out."""
    spans, unclosed, _ = _blocks(text)
    lines = text.split("\n")
    marks = [
        (line, span.name, line == span.end)
        for span in spans
        if span.name in _NAMES
        for line in (span.start, span.end)
    ]
    for line in unclosed:
        found = _OPEN_RE.match(lines[line].rstrip())
        if found and found.group("name") in _NAMES:
            marks.append((line, found.group("name"), False))
    return sorted(marks)


def held_blocks(text: str) -> frozenset[str]:
    """The names of the closed blocks `text` holds that `build` writes. Only
    these are written again from the file, so only these may differ on a page
    with nothing lost: a block the file lacks would leave the page with
    whatever was typed in it."""
    return frozenset(span.name for span in canned_spans(text) if span.name in _NAMES)


def block_texts(text: str) -> list[tuple[str, str]]:
    """(name, the block's lines as written) for each closed block."""
    lines = text.split("\n")
    return [(s.name, "\n".join(lines[s.start : s.end + 1])) for s in canned_spans(text)]


def keep_blocks(pulled: str, held: str) -> str:
    """`pulled` with each closed block `build` writes replaced by `held`'s block
    of the same name, and nothing else touched. What such a block says comes
    from `build`, so a page's copy of it, edited there or only reformatted, never
    enters the file. A block of another name is the page's like any other text."""
    kept = {name: text for name, text in block_texts(held) if name in _NAMES}
    return _replace(pulled, canned_spans(pulled), kept) if kept else pulled


def lost_blocks(pulled: str, held: str) -> list[str]:
    """The names of the closed blocks `held` has and `pulled` doesn't."""
    found = {span.name for span in canned_spans(pulled)}
    return [span.name for span in canned_spans(held) if span.name not in found]


def differing_blocks(
    ours: Iterable[tuple[str, str]], theirs: Iterable[tuple[str, str]]
) -> list[str]:
    """The names, in `ours`' order, of the blocks `ours` and `theirs` both have
    with other words, or more than once on one side. A block only `ours` has is
    `lost_blocks`' to name."""
    grouped: tuple[dict[str, list[str]], dict[str, list[str]]] = ({}, {})
    for side, blocks in zip(grouped, (ours, theirs), strict=True):
        for name, text in blocks:
            side.setdefault(name, []).append(text)
    mine, page = grouped
    return [name for name in mine if name in page and mine[name] != page[name]]


def restore_blocks(revised: str, original: str) -> str:
    """`revised`, a revision of `original` made with its blocks taken out
    (`strip_canned_blocks`), with those blocks put back exactly as `original`
    has them: the top ones after the title and the sentence `original` holds
    between the title and its first block, or the paragraph standing there now
    if the revision reworded it, all others at the end. So a block a person
    moved by hand goes back to its place, and the diff shows it."""
    blocks = block_texts(original)
    if not blocks:
        return revised
    held = original.split("\n")
    first = canned_spans(original)[0].start
    lines = revised.split("\n")
    sentence = ""
    if _sentence_in(held[_title_end(held) + 1 : first]):
        sentence = _sentence_in(lines[_title_end(lines) + 1 :])
    pos = _front_position(lines, sentence)
    head = "\n".join(lines[:pos]).rstrip("\n")
    tail = "\n".join(lines[pos:]).strip("\n")
    front = [text for name, text in blocks if name in FRONT]
    back = [text for name, text in blocks if name not in FRONT]
    parts = [p for p in (head, "\n\n".join(front), tail, "\n\n".join(back)) if p]
    return "\n\n".join(parts) + original[len(original.rstrip("\n")) :]


# ---- the facts a block is written from -------------------------------------------


@dataclass(frozen=True)
class Catalog:
    """One row of the frameworks table."""

    name: str
    revision: str = UNKNOWN_REVISION
    role: str = "catalog"
    licensed: bool = True
    #: False for a catalog the stamp names that no manifest on disk answers
    #: for: its license is not known, and it is treated as licensed.
    resolved: bool = True
    #: The keys this catalog's source blocks are filed under
    #: (`normalize_framework` of its controls' own framework names), and
    #: whether THIS document holds a source block under one of them that
    #: quotes text. **Read from the document**, not from the config that
    #: wrote it: a Standard a person edited keeps the quotes it was written
    #: with, whatever `standards.quote_licensed` says today.
    keys: frozenset[str] = frozenset()
    quoted: bool = False


@dataclass(frozen=True)
class Related:
    """A document around the Standard: its title and its path from the
    Standard's directory, or an empty path while it is not written."""

    title: str
    path: str = ""


@dataclass(frozen=True)
class Facts:
    organization: str = ""
    topic: str = ""
    policy: str = ""
    owner: str = ""
    cadence: str = ""
    scope: str = ""
    #: One entry per Procedure; the title of the one a topic with no segments
    #: has is read from its file where it exists.
    procedures: tuple[Related, ...] = ()
    policy_path: str = ""
    traceability_path: str = ""
    catalogs: tuple[Catalog, ...] = ()
    generated_on: str = ""
    engine: str = ""
    models: tuple[str, ...] = ()
    inputs: str = ""
    version: int = 1
    exception_process: str = ""
    exception_approver: str = ""
    #: The catalogs the stamp records, as it records them: a Standard written
    #: before they were traced names none, which the table says.
    catalogs_recorded: bool = True


@dataclass(frozen=True)
class Origin:
    """Where the placeholders in a Standard's canned blocks are filled, which
    is not `policyforge parameters` (that records the `[Label]{key}` tokens):
    how many there are, the keys of the topic registry they come from, and
    the keys of the config. Read from the blocks as they stand, by `origin_of`,
    so the paragraph and `check` say the same thing. Neither names a path: the
    registry may be `--topics`'s and the config `POLICYFORGE_CONFIG`'s."""

    count: int = 0
    registry: tuple[str, ...] = ()
    config: tuple[str, ...] = ()


#: A Standard whose blocks hold none of those placeholders.
NO_ORIGIN = Origin()

#: (placeholder, the file it is filled in, the key there), in the order the
#: sentence names them.
_ORIGINS = (
    (SCOPE_PLACEHOLDER, "registry", "scope"),
    (OWNER_PLACEHOLDER, "registry", "owner"),
    (CADENCE_PLACEHOLDER, "registry", "cadence"),
    (APPROVER_PLACEHOLDER, "config", "org.exceptions.approver"),
)


def origin_of(document: str) -> Origin:
    """The `Origin` of the canned placeholders `document` holds: those in its
    closed canned blocks other than the "How to read" block, which holds none
    of its own."""
    lines = document.split("\n")
    text = "\n".join(
        "\n".join(lines[span.start : span.end + 1])
        for span in canned_spans(document)
        if span.name != READING
    )
    count = 0
    registry: list[str] = []
    config: list[str] = []
    for placeholder, where, key in _ORIGINS:
        found = text.count(placeholder)
        if found:
            count += found
            (registry if where == "registry" else config).append(key)
    return Origin(count, tuple(registry), tuple(config))


def origin_note(origin: Origin) -> str:
    """The sentence (no final stop) saying where `origin.count` of a
    Standard's placeholders are filled, or "" where none are canned."""
    if not origin.count:
        return ""
    where = []
    if origin.registry:
        keys = ", ".join(f"`{key}`" for key in origin.registry)
        where.append(f"the topic registry ({keys})")
    if origin.config:
        keys = ", ".join(f"`{key}`" for key in origin.config)
        where.append(f"the config ({keys})")
    verb = "comes" if origin.count == 1 else "come"
    return (
        f"{origin.count} of these {verb} from {' and '.join(where)}, "
        "not from `policyforge parameters`"
    )


# ---- words ----------------------------------------------------------------------


def lower_topic(name: str) -> str:
    """A topic's name in running prose: each part lower case unless it already
    shows capitals past its own first letter (`AI`, `IAM`, `iOS`, `GitHub`),
    which are acronyms or proper nouns. A part is a run between spaces or
    hyphens: `Incident Response` is `incident response`, `Third-Party AI &
    Data Supply Chain` is `third-party AI & data supply chain`. A name that is
    one proper noun in plain capitals cannot be told from a common word and
    is lower-cased."""

    def part(p: str) -> str:
        return p if any(c.isupper() for c in p[1:]) else p.lower()

    return " ".join("-".join(part(p) for p in word.split("-")) for word in name.split())


@dataclass(frozen=True)
class Cadence:
    phrase: str  # the adverb the sentence uses
    months: int | None  # how far the next review is, None where no date follows


_CADENCES = {
    "annual": Cadence("annually", 12),
    "annually": Cadence("annually", 12),
    "yearly": Cadence("annually", 12),
    "semi-annual": Cadence("semi-annually", 6),
    "semi-annually": Cadence("semi-annually", 6),
    "semiannual": Cadence("semi-annually", 6),
    "quarterly": Cadence("quarterly", 3),
    "monthly": Cadence("monthly", 1),
    "continuous": Cadence("continuously", None),
    "continuously": Cadence("continuously", None),
    "per-release": Cadence("with each release", None),
}


def parse_cadence(text: str) -> Cadence | None:
    """The registry's cadence as a sentence word and a number of months, or
    None where the registry gives none. A cadence outside the closed list is
    quoted as written and carries no date: `per-vendor, reviewed annually` is
    a rule about vendors, and dating this document by it would be a guess."""
    written = text.strip()
    if not written:
        return None
    known = _CADENCES.get(written.casefold())
    return known or Cadence(f'on the cadence "{written}"', None)


def add_months(iso: str, months: int) -> str:
    """`iso` (YYYY-MM-DD) plus `months`, the day clamped to the month's end."""
    day = datetime.date.fromisoformat(iso)
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1])).isoformat()


def _valid_date(iso: str) -> bool:
    try:
        datetime.date.fromisoformat(iso)
    except ValueError:
        return False
    return True


def _cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ").strip()


def plural(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _org(facts: Facts) -> str:
    return facts.organization.strip() or NO_ORGANIZATION


def _procedure_phrase(facts: Facts) -> str:
    procedures = facts.procedures
    if len(procedures) > 1:
        return f"the {len(procedures)} Procedures listed under Related documents"
    if procedures and procedures[0].title:
        return procedures[0].title
    return f"the Procedure for {lower_topic(facts.topic)}"


def _review_dates(facts: Facts) -> tuple[str, str, Cadence | None]:
    """(last review, next review, the cadence), each a date or its
    placeholder. Both dates are the stamp's date and that date plus the
    cadence; with no date recorded, or no cadence that dates, the placeholder
    stands."""
    cadence = parse_cadence(facts.cadence)
    dated = facts.generated_on if _valid_date(facts.generated_on) else ""
    last = dated or LAST_REVIEW_PLACEHOLDER
    if dated and cadence is not None and cadence.months is not None:
        return last, add_months(dated, cadence.months), cadence
    return last, NEXT_REVIEW_PLACEHOLDER, cadence


# ---- the six blocks ---------------------------------------------------------------


def _about(facts: Facts) -> str:
    org = _org(facts)
    last, following, cadence = _review_dates(facts)
    topic = lower_topic(facts.topic) or "this topic"
    policy = facts.policy.strip()
    # With no Policy the sentence under the title already says so.
    if policy:
        from policyforge.generate.policy_writer import parent_policy_name

        implements = f"It implements the {parent_policy_name(policy)} and is carried out"
    else:
        implements = "It is carried out"
    scope = facts.scope.strip() or SCOPE_PLACEHOLDER
    # A scope is a phrase that finishes "It applies to ...", and one written as
    # a sentence keeps its own stop rather than gaining a second.
    applies = scope if scope.endswith((".", "!", "?")) else scope + "."
    owner = facts.owner.strip() or OWNER_PLACEHOLDER
    if cadence is None:
        review = (
            f"Reviewed {CADENCE_PLACEHOLDER}; last reviewed {last}, next review due {following}."
        )
    elif cadence.months is None:
        review = f"Reviewed {cadence.phrase}; last reviewed {last}."
    else:
        review = f"Reviewed {cadence.phrase}; last reviewed {last}, next review due {following}."
    return "\n\n".join(
        [
            "## About this Standard",
            f"This Standard sets out the requirements {org} must meet for {topic}. "
            f"{implements} through {_procedure_phrase(facts)}. "
            f"It applies to {applies}",
            f"Owner: {owner}. {review}",
        ]
    )


def _frameworks(facts: Facts) -> str:
    parts = [
        "## Frameworks mapped in",
        "The requirements below are drawn from the following frameworks, as recorded when "
        "this document was generated. A tag such as `[NIST 800-53 AC-2]` names the framework "
        "and the control a requirement comes from; one requirement may cite several.",
    ]
    if facts.catalogs:
        rows = ["| Framework | Revision | Role in this document |", "|---|---|---|"]
        rows += [
            f"| {_cell(c.name)} | {_cell(c.revision)} | {_cell(c.role)} |" for c in facts.catalogs
        ]
        parts.append("\n".join(rows))
    elif not facts.catalogs_recorded:
        parts.append(
            "The catalogs this document was drawn from were not recorded when it was generated."
        )
    org = _org(facts)
    sentences = []
    for c in facts.catalogs:
        if not c.licensed:
            continue
        # What the sentence says is what the document holds (`Catalog.quoted`,
        # read from its source blocks), never what the config says today.
        if not c.resolved and c.quoted:
            sentences.append(
                f"{c.name} is not a catalog PolicyForge holds here, so it is treated as "
                "licensed, and text from it is quoted in this document: do not redistribute "
                "this document outside the organization."
            )
        elif not c.resolved:
            # Not known to be licensed, so it is not said to be: it is
            # treated so, and nothing of its text is shown.
            sentences.append(
                f"{c.name} is not a catalog PolicyForge holds here, so it is treated as "
                "licensed: its requirements are cited by identifier only; the text is not "
                "reproduced here."
            )
        elif c.quoted:
            sentences.append(
                f"{c.name} is licensed content, quoted here under {org}'s own license; "
                "do not redistribute this document outside the organization."
            )
        else:
            sentences.append(
                f"{c.name} is licensed content. Its requirements are cited by identifier "
                "only; the text is not reproduced here."
            )
    if sentences:
        parts.append(" ".join(sentences))
    return "\n\n".join(parts)


#: The number the "How to read" block states, read back by `check`: the
#: sentence written now first, then the spelling written before 1.9 (1031),
#: still read in a document no `build` has rewritten since.
UNDECIDED_NONE_FORMS = (
    "This document has no undecided placeholders; every organization-defined value has "
    "been recorded.",
    "This document has no undecided placeholders; every organisation-defined value has "
    "been recorded.",
)
UNDECIDED_NONE = UNDECIDED_NONE_FORMS[0]
_COUNT_RE = re.compile(r"This document has (\d+) such placeholders?\.")


def stated_undecided(block: str) -> int | None:
    """The number of undecided placeholders a "How to read" block states, or
    None where it states none (a person's edit, or not that block)."""
    if any(form in block for form in UNDECIDED_NONE_FORMS):
        return 0
    found = _COUNT_RE.search(block)
    return int(found.group(1)) if found else None


def _reading(facts: Facts, undecided: int, origin: Origin = NO_ORIGIN) -> str:
    org = _org(facts)
    if undecided == 0:
        placeholders = f"**Placeholders.** {UNDECIDED_NONE}"
    else:
        count = plural(undecided, "such placeholder")
        placeholders = (
            "**Placeholders.** Text in square brackets beginning `Assignment:` or "
            "`Selection:`, or a bracketed label followed by a key in braces, is a decision "
            f"{org} has not yet recorded. This document has {count}. "
            "Record decisions with `policyforge parameters` and regenerate; a document with "
            "placeholders is a draft."
        )
        # A reader sent to a command that cannot fill the blank is misled: the
        # placeholders the blocks hold are filled where their source is.
        if origin.count:
            placeholders += f" {origin_note(origin)}."
    return "\n\n".join(
        [
            "## How to read this document",
            placeholders,
            "**Sources.** A collapsible block headed *Source* quotes the framework text a "
            "requirement was drawn from, so a reader can check the requirement against its "
            "origin without leaving the page.",
            "**Tags.** A tag in square brackets after a requirement, such as "
            "`[HIPAA 164.308(a)(1)(ii)(D)]`, is a citation to the framework above, not an "
            "instruction.",
        ]
    )


def _related(facts: Facts) -> str:
    lines = []
    policy = facts.policy.strip()
    if not policy:
        lines.append("- Policy: none; this Standard has no parent Policy")
    else:
        from policyforge.generate.policy_writer import parent_policy_name

        where = facts.policy_path or "not yet generated; run `policyforge generate --tier policy`"
        lines.append(f"- Policy: {parent_policy_name(policy)} ({where})")
    if facts.procedures:
        for each in facts.procedures:
            where = each.path or "not yet generated; run `policyforge generate --tier procedure`"
            # A title that can't be read from the file is the topic's, not a
            # blank in front of the path.
            title = each.title or f"Procedure for {lower_topic(facts.topic) or 'this topic'}"
            lines.append(f"- Procedure: {title} ({where})")
    else:
        lines.append("- Procedure: not yet generated; run `policyforge generate --tier procedure`")
    lines.append(
        f"- Traceability: {facts.traceability_path}"
        if facts.traceability_path
        else "- Traceability: not yet built; run `policyforge build`"
    )
    return "\n\n".join(["## Related documents", "\n".join(lines)])


def _escaped(line: str) -> str:
    bare = line.lstrip()
    return line[: len(line) - len(bare)] + "\\" + bare


def escape_div_lines(markdown: str) -> str:
    """`markdown` with each line that starts or ends a `<div` escaped, as
    `_contain` escapes one, so it reads as text. A fence's lines stay, and
    `_blocks` follows fences the same way."""
    out: list[str] = []
    fence = ""
    for line in markdown.split("\n"):
        stripped = line.strip()
        opened = _FENCE_RE.match(stripped)
        if fence:
            if _closes_fence(stripped, fence):
                fence = ""
        elif opened:
            fence = opened.group(1)
        elif _RAW_DIV_RE.match(line):
            line = _escaped(line)
        out.append(line)
    return "\n".join(out)


def _contain(markdown: str) -> str:
    """A block's markdown (after `mdformat`, so setext headings are ATX, and a
    fence is backticks unless its info string holds one, which keeps tildes)
    with what config text could do to the block's bounds undone, outside a
    code fence: a heading past the block's own (its
    first line) becomes a bold line, and a line that starts or ends a `<div`
    is escaped with a backslash so it reads as text. Inside a fence the text
    is code and stays exactly as written; `_blocks` follows fences the same
    way, so a `</div>` or a `# comment` in a code example ends nothing."""
    out: list[str] = []
    fence = ""
    for index, line in enumerate(markdown.split("\n")):
        stripped = line.strip()
        opened = _FENCE_RE.match(stripped)
        if fence:
            if _closes_fence(stripped, fence):
                fence = ""
        elif opened:
            fence = opened.group(1)
        elif _RAW_DIV_RE.match(line):
            line = _escaped(line)
        elif index and _HEADING_RE.match(line):
            line = f"**{line.lstrip().lstrip('#').strip()}**" if line.strip("# \t") else ""
        out.append(line)
    return "\n".join(out)


def _exceptions(facts: Facts) -> str:
    process = facts.exception_process.strip()
    if process:
        body = process
    else:
        approver = facts.exception_approver.strip() or APPROVER_PLACEHOLDER
        body = (
            f"Requests for an exception to this Standard are made to {approver}, who records "
            "the business reason, the compensating controls and the review date. An exception "
            "that is not recorded has not been granted."
        )
    return "\n\n".join(["## Exceptions", body])


def _control(facts: Facts) -> str:
    last, following, cadence = _review_dates(facts)
    models = ", ".join(facts.models) or "no model"
    made = f"PolicyForge {facts.engine}".strip() + f" using {models}"
    generated = (
        f"{facts.generated_on} by {made}" if facts.generated_on else f"{made} (date not recorded)"
    )
    if cadence is not None and cadence.months is None:
        following = f"not dated; reviewed {cadence.phrase}"
    rows = [
        ("Owner", facts.owner.strip() or OWNER_PLACEHOLDER),
        ("Version", f"v{facts.version}"),
        ("Generated", generated),
        ("Inputs", facts.inputs[:12] or "not recorded"),
        ("Last review", last),
        ("Next review", following),
    ]
    table = ["| | |", "|---|---|"] + [f"| {_cell(k)} | {_cell(v)} |" for k, v in rows]
    return "\n\n".join(["## Document control", "\n".join(table)])


def _normalized(markdown: str) -> str:
    """The block as the whole document will hold it after `stamp_document`'s
    mdformat pass, so what is written here is what is read back and a block
    compared with a fresh one differs only where the facts do. The newline is
    for an unclosed fence: without one mdformat writes the close on the end of
    the code's last line, where it closes nothing, and the block's own `</div>`
    reads as code."""
    import mdformat

    return mdformat.text(markdown + "\n", extensions={"gfm"}).strip("\n")


def render(name: str, facts: Facts, undecided: int = 0, origin: Origin = NO_ORIGIN) -> str:
    """One block, markers included. `undecided` and `origin` are read by
    `reading` only."""
    body = {
        ABOUT: lambda: _about(facts),
        FRAMEWORKS: lambda: _frameworks(facts),
        READING: lambda: _reading(facts, undecided, origin),
        RELATED: lambda: _related(facts),
        EXCEPTIONS: lambda: _exceptions(facts),
        CONTROL: lambda: _control(facts),
    }[name]()
    return f"{open_line(name)}\n\n{_contain(_normalized(body))}\n\n{CLOSE}"


# ---- putting them in --------------------------------------------------------------


def _title_end(lines: list[str]) -> int:
    """The line index of the document's title (first level-one heading outside
    a fence, `# Title` or underlined with `===`), or -1."""
    fence = ""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if fence:
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        opened = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if opened:
            fence = opened.group(1)
            continue
        if re.match(r"^\s{0,3}#(?:\s|$)", line):
            return index
        if re.match(r"^\s{0,3}#{2,6}(?:\s|$)", line):
            return -1
        if stripped and index + 1 < len(lines) and re.match(r"^\s{0,3}=+\s*$", lines[index + 1]):
            return index + 1
    return -1


def _sentence_in(between: list[str]) -> str:
    """The first line of `between` when it opens a paragraph, else "". A
    section, a code fence or a raw `<div` is no sentence: `_front_position`
    would step past its first paragraph and split it from what follows."""
    index = next((i for i, line in enumerate(between) if line.strip()), None)
    if index is None:
        return ""
    line = between[index]
    underlined = index + 1 < len(between) and _UNDERLINE_RE.match(between[index + 1])
    if underlined or _NOT_A_SENTENCE_RE.match(line) or _RAW_DIV_RE.match(line):
        return ""
    return line.strip()


def _front_position(lines: list[str], sentence: str) -> int:
    """Where the top blocks go: after the title, and after the parent-Policy
    sentence when it is the paragraph that follows it."""
    pos = _title_end(lines) + 1
    probe = pos
    while probe < len(lines) and not lines[probe].strip():
        probe += 1
    if sentence and probe < len(lines) and lines[probe].strip() == sentence:
        pos = probe + 1
        while pos < len(lines) and lines[pos].strip():
            pos += 1
    return pos


def _assemble(document: str, blocks: dict[str, str], sentence: str) -> str:
    lines = document.split("\n")
    pos = _front_position(lines, sentence)
    head = "\n".join(lines[:pos]).rstrip("\n")
    tail = "\n".join(lines[pos:]).strip("\n")
    front = "\n\n".join(blocks[n] for n in FRONT if n in blocks)
    back = "\n\n".join(blocks[n] for n in BACK if n in blocks)
    parts = [p for p in (head, front, tail, back) if p]
    return "\n\n".join(parts)


def apply(document: str, facts: Facts, *, parent_sentence: str = "") -> str:
    """`document` with the six blocks put in: the top three after the title
    (and the parent-Policy sentence, `parent_sentence`), the bottom three at
    the end. The "How to read" number is `count_undecided` of the document as
    it will read, the other blocks' own placeholders included, found in two
    passes since that block holds no placeholder of its own."""
    from policyforge.parameters.tokens import count_undecided

    blocks = {name: render(name, facts) for name in FRONT + BACK if name != READING}
    blocks[READING] = render(READING, facts, 0)
    counted = _assemble(document, blocks, parent_sentence)
    blocks[READING] = render(READING, facts, count_undecided(counted).total, origin_of(counted))
    return _assemble(document, blocks, parent_sentence)


def refresh(document: str, facts: Facts) -> str:
    """`document` with each canned block it holds replaced by a fresh one,
    in place, and nothing else touched. A block the document lacks is not
    added: a Standard written before the blocks, or one a person took them
    out of, gets them from `generate`."""
    from policyforge.parameters.tokens import count_undecided

    spans = canned_spans(document)
    if not spans:
        return document
    held = {s.name for s in spans}
    fresh = {name: render(name, facts) for name in held if name != READING and name in _NAMES}
    if READING in held:
        fresh[READING] = render(READING, facts, 0)
    counted = _replace(document, spans, fresh)
    if READING in held:
        fresh[READING] = render(READING, facts, count_undecided(counted).total, origin_of(counted))
    return _replace(document, spans, fresh)


_NAMES = frozenset(FRONT + BACK)


def _replace(document: str, spans: list[CannedSpan], fresh: dict[str, str]) -> str:
    lines = document.split("\n")
    for span in reversed(spans):
        if span.name in fresh:
            lines[span.start : span.end + 1] = fresh[span.name].split("\n")
    return "\n".join(lines)


def stale_blocks(document: str, facts: Facts) -> list[str]:
    """The names of the blocks `document` holds that differ from a fresh one,
    in document order."""
    fresh = refresh(document, facts)
    if fresh == document:
        return []
    old = canned_spans(document)
    new = canned_spans(fresh)
    lines, new_lines = document.split("\n"), fresh.split("\n")
    return [
        a.name
        for a, b in zip(old, new, strict=True)
        if lines[a.start : a.end + 1] != new_lines[b.start : b.end + 1]
    ]


# ---- reading the facts from the project -------------------------------------------


@functools.lru_cache(maxsize=32)
def _keys_in(path: str, mtime_ns: int, size: int) -> frozenset[str]:
    """The keys a catalog file's controls file their source blocks under, as
    `sources.source_index_of` reads them. Cached by file state, so a `build`
    over many Standards reads a licensed catalog once."""
    from policyforge.ingest.schema import read_catalog
    from policyforge.mapping.crosswalk import normalize_framework

    rows, _license = read_catalog(Path(path))
    return frozenset(
        normalize_framework(str(row.get("framework") or ""))
        for row in rows
        if isinstance(row, dict)
    )


def _filed_under(framework) -> frozenset[str]:
    """The keys a licensed catalog's source blocks may be filed under: those
    its controls give, and its declared key and its name's. The second two
    are the fallback where the file can't be read, so a block that quotes the
    catalog is still attributed to it (the direction that says "do not
    redistribute")."""
    from policyforge.mapping.crosswalk import normalize_framework

    declared = {framework.key, normalize_framework(framework.name) if framework.name else ""}
    keys = {key for key in declared if key}
    path = framework.controls_path
    try:
        state = path.stat()
        keys |= _keys_in(str(path), state.st_mtime_ns, state.st_size)
    except (OSError, ValueError):
        pass
    return frozenset(keys)


def _quoting_keys(body: str) -> frozenset[str]:
    """The catalog keys `body` holds a source block under that quotes text:
    an entry with a fenced quote, which a licensed catalog's block has only
    where `standards.quote_licensed` was on when it was written."""
    from policyforge.content.sources import parse_source_blocks
    from policyforge.mapping.crosswalk import normalize_framework

    return frozenset(
        normalize_framework(block.name)
        for block in parse_source_blocks(body)
        if block.name and any(entry.quote is not None for entry in block.entries)
    )


def _catalog_rows(
    recorded, config: dict | None, quoting: frozenset[str] = frozenset()
) -> tuple[Catalog, ...]:
    """The stamp's catalogs, one row each, in the stamp's order and no other.
    The revision is the library version the stamp recorded where it recorded
    one, else the manifest's; the license and role are the manifest's. A
    catalog is a `baseline` only where a tailoring of it is among THIS
    document's catalogs: one that merely sits on disk says nothing about it.
    `quoting` is `_quoting_keys` of the document: a licensed catalog is
    `quoted` where one of its keys is in it."""
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.mapping.crosswalk import normalize_framework

    found = catalogs_by_id(config)
    by_name: dict[str, object] = {}
    for framework in found.values():
        for name in (framework.key, framework.id, framework.path.name):
            if name:
                by_name.setdefault(name, framework)
    named: list[tuple[str, str, object]] = []
    for entry in recorded or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("catalog") or "").strip()
        if not name:
            continue
        library = entry.get("library")
        recorded_version = str(library.get("version") or "") if isinstance(library, dict) else ""
        named.append((name, recorded_version, by_name.get(name)))
    tailored = {f.tailors for _n, _v, f in named if f is not None and f.tailors}
    rows: list[Catalog] = []
    for name, recorded_version, framework in named:
        if framework is None:
            # Filed under the key its name gives, which is the one a block it
            # was drawn from would have (`normalize_framework` of the name).
            keys = frozenset({normalize_framework(name)})
            rows.append(
                Catalog(
                    name,
                    recorded_version or UNKNOWN_REVISION,
                    resolved=False,
                    keys=keys,
                    quoted=bool(keys & quoting),
                )
            )
            continue
        if framework.tailors:
            role = "tailoring"
        elif framework.id in tailored:
            role = "baseline"
        else:
            role = "catalog"
        licensed = not framework.redistributable
        keys = _filed_under(framework) if licensed else frozenset()
        rows.append(
            Catalog(
                framework.name or name,
                recorded_version or framework.version.strip() or UNKNOWN_REVISION,
                role,
                licensed,
                keys=keys,
                quoted=bool(keys & quoting),
            )
        )
    return tuple(rows)


def _title_of(path: Path) -> str:
    """The first `# ` heading of a document on disk, or ""."""
    from policyforge.textfile import loads_frontmatter

    try:
        body = loads_frontmatter(path.read_text(encoding="utf-8")).content
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    for line in body.split("\n"):
        if re.match(r"^#\s+\S", line):
            return line[1:].strip()
    return ""


def _relative(target: Path, start: Path) -> str:
    return os.path.relpath(target, start).replace(os.sep, "/")


def standard_facts(
    *,
    config: dict | None,
    topic: str,
    owner: str,
    cadence: str,
    policy: str,
    stamp: dict,
    standard_dir: Path,
    content_dir: Path,
    stem: str,
    segments=(),
    version: int = 1,
    matrix_pending: bool = False,
    scope: str = "",
    body: str = "",
) -> Facts:
    """The facts a Standard's blocks are written from. `stamp` is the
    document's `generated_by` block (or the pieces of it `generate` has made
    by then): its catalogs, models, inputs digest, date and engine version.
    Paths are from `standard_dir`, where the Standard sits. `matrix_pending`
    is for `generate`, which writes the traceability matrix right after the
    Standard: the block points at it though the file is not there yet.
    `scope` is the registry's, the topic's else its Policy's. `body` is the
    Standard's text as it stands, whose source blocks say whether a licensed
    catalog's text is quoted in it."""
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.generate.policy_group import policy_slug
    from policyforge.generate.segment_procedures import (
        segment_file_name,
        segment_procedure_title,
    )

    config = config or {}
    org = config.get("org") if isinstance(config.get("org"), dict) else {}
    exceptions = org.get("exceptions") if isinstance(org.get("exceptions"), dict) else {}

    def text(value) -> str:
        return value.strip() if isinstance(value, str) else ""

    procedures_dir = content_dir / TIER_DIRECTORY["procedure"]
    if segments:
        procedures = tuple(
            Related(
                segment_procedure_title(topic, each.name),
                _relative(procedures_dir / segment_file_name(stem, each.slug), standard_dir)
                if (procedures_dir / segment_file_name(stem, each.slug)).is_file()
                else "",
            )
            for each in segments
        )
    else:
        single = procedures_dir / f"{stem}.md"
        procedures = (
            (Related(_title_of(single), _relative(single, standard_dir)),)
            if single.is_file()
            else ()
        )
    policy_file = content_dir / TIER_DIRECTORY["policy"] / f"{policy_slug(policy)}.md"
    from policyforge.content import matrix as program_matrix

    # Where `build` and `generate` write it, read at the call: the file the
    # block points at is the one that was written.
    matrix = Path(program_matrix.DEFAULT_PATH)
    inputs = stamp.get("inputs") if isinstance(stamp.get("inputs"), dict) else {}
    models = stamp.get("models")
    return Facts(
        organization=text(org.get("name")),
        topic=topic,
        policy=policy,
        owner=owner,
        cadence=cadence,
        scope=scope,
        procedures=procedures,
        policy_path=_relative(policy_file, standard_dir)
        if policy.strip() and policy_file.is_file()
        else "",
        traceability_path=_relative(matrix, standard_dir)
        if matrix_pending or matrix.is_file()
        else "",
        catalogs=_catalog_rows(stamp.get("catalogs"), config, _quoting_keys(body)),
        generated_on=str(stamp.get(GENERATED_ON) or ""),
        engine=str(inputs.get("code") or ""),
        models=tuple(str(m) for m in models) if isinstance(models, list) else (),
        inputs=str(stamp.get("inputs_sha256") or ""),
        version=version,
        exception_process=text(exceptions.get("process")),
        exception_approver=text(exceptions.get("approver")),
        catalogs_recorded=bool(stamp.get("catalogs")),
    )
