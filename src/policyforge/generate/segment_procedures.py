"""A topic's segment Procedures, as its Standard names them (#200 PR 2).

A topic that declares `procedures:` in the registry fans out to one
Procedure per segment, each drafted from that segment's own synthesis (80's
7412). The Standard stays one per topic, and names its Procedures in a
closing section written by code, not the model, as a Policy's "Standards
under this Policy" is (474): what a reader uses to find the Procedures must
be what is on disk, under the names `generate` gives them.
"""

from __future__ import annotations

import re

#: The Standard's closing section (80's spec, 6990 section 2).
PROCEDURES_HEADING = "Procedures under this Standard"

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t#]*$")


def fan_out_input(segments) -> list[dict]:
    """A topic's fan-out as its Standard records it among its inputs (1d on
    PR 531): each segment's slug and name, in the topic's order, which are what
    "Procedures under this Standard" is written from."""
    return [{"slug": s.slug, "name": s.name} for s in segments]


def segment_file_name(stem: str, slug: str) -> str:
    """`<topic-slug>--<segment-slug>.md` (6990 section 4): the double hyphen
    keeps the topic's slug readable from the stem."""
    return f"{stem}--{slug}.md"


def segment_procedure_title(topic: str, segment_name: str) -> str:
    """`<Topic> Procedure (<Segment name>)` (6990 section 4)."""
    return f"{topic} Procedure ({segment_name})"


def with_procedures_section(markdown: str, entries: list[tuple[str, str]]) -> tuple[str, bool]:
    """`markdown` ending in the "Procedures under this Standard" section that
    lists `entries` (`(title, link)`, in order), and whether the draft had
    written a section under that heading of its own, which is dropped: the
    list is the registry's, never the model's. A heading inside a code fence
    is text, not a heading."""
    lines = markdown.rstrip("\n").split("\n")
    fence = ""
    start = end = None
    for index, line in enumerate(lines):
        opened = _FENCE_RE.match(line)
        if fence:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        atx = _ATX_RE.match(line)
        if not atx:
            continue
        level, title = len(atx.group(1)), (atx.group(2) or "").strip()
        if start is not None and level <= 2:
            end = index
            break
        if start is None and level == 2 and title.casefold() == PROCEDURES_HEADING.casefold():
            start = index
    dropped = start is not None
    if dropped:
        lines = lines[:start] + lines[end if end is not None else len(lines) :]
    body = "\n".join(lines).rstrip()
    items = "\n".join(f"- [{title}]({link})" for title, link in entries)
    return f"{body}\n\n## {PROCEDURES_HEADING}\n\n{items}\n", dropped


def with_title(markdown: str, title: str) -> str:
    """`markdown` with its title (the first level-one heading outside a code
    fence, `# Title` or underlined with `===`) replaced by `title`, or with
    `# title` put first where it has none."""
    lines = markdown.split("\n")
    fence = ""
    for index, line in enumerate(lines):
        opened = _FENCE_RE.match(line)
        if fence:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        atx = _ATX_RE.match(line)
        if atx and len(atx.group(1)) == 1:
            lines[index] = f"# {title}"
            return "\n".join(lines)
        if atx:
            break
        if (
            line.strip()
            and index + 1 < len(lines)
            and re.match(r"^ {0,3}=+[ \t]*$", lines[index + 1])
        ):
            lines[index : index + 2] = [f"# {title}"]
            return "\n".join(lines)
    return f"# {title}\n\n{markdown.lstrip()}"
