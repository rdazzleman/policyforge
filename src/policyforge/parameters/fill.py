"""Write decided values into documents already drafted (240 part 2).

A Standard drafted before a decision was made carries the parameter's
token, `[Account Review Frequency]{AC-2/frequency}`. Once the ledger holds a
value for `AC-2/frequency`, `parameters --fill` writes that value where the
token stands, by key, with no model call. A decision reaches new drafts the
other way, through the ledger before synthesis; the fill applies the same
decision to what is already on disk.

**The destructive direction is a misattributed key** (80's ruling,
240/6996): a token whose key names the wrong parameter would put a real
decision in a sentence that asks for something else. So nothing is written
until the plan has been shown: each substitution with its sentence as it
reads now and as it would read, per document (`plan_fill`), and only
`--apply` writes it (`written_text`).

**What is filled.** Each token the reader reads (`tokens._read`) whose key
the ledger has decided: the whole token, label and key, is replaced by the
value. A split token (`` `[Assignment: x]`{AC-1/x} ``) and a token written
as the only thing in a code span (`` `[Label]{AC-1/x}` ``) are replaced with
their backticks, since a decided value is prose. A nested marker decided as
a whole is replaced whole, its inner tokens with it; an undecided outer
marker keeps its token while a decided inner one is filled inside it, as
`apply_to_controls` fills catalog text. Nothing in code is touched, nothing
in the frontmatter is read, and nothing the reader didn't read (`unread`) is
edited. A value is written on one line, its whitespace runs folded to one
space, so a multi-line YAML value can't break a list item or a table row.

**The stamp** (80's ruling, 240/7546). A document whose body is what
`generate` wrote (`UNEDITED`) has its `body_sha256` recorded again after the
fill: the fill is the tool's write, and `build` must not hold the tool's own
output as hand-edited, and the document is written as `generate` writes one,
LF endings and no byte-order mark. Any other document (`EDITED`, `NO_HASH`,
`UNSTAMPED`) is changed only where a token is filled: its stamp, frontmatter,
line endings (CRLF from a `core.autocrlf` checkout, 1d on PR 554) and any
byte-order mark are left byte for byte, so `build` keeps holding it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from policyforge.content.provenance import BODY_SHA256, UNEDITED, edit_state
from policyforge.parameters.tokens import _CODE_SPAN_RE, Token, _Code, _read, unread_keys

#: Where a sentence ends inside a line: a stop, then whitespace.
_SENTENCE_END = re.compile(r"[.!?](?=\s)")
#: The longest sentence shown whole; longer ones are cut around the token.
_SHOWN = 240


@dataclass(frozen=True)
class Substitution:
    """One token the fill replaces."""

    key: str
    label: str
    value: str
    #: The document line the token is on, 1-based, frontmatter counted.
    line: int
    #: The token's sentence as it reads now, and as it would read filled.
    before: str
    after: str


@dataclass
class FillPlan:
    """What the fill would do to one document."""

    #: The document as `Path.read_text` reads it: every line ending folded to
    #: LF. What the reader, the plan and the history see.
    text: str
    #: `edit_state` of `text`: which branch the stamp falls in.
    state: str
    substitutions: list[Substitution] = field(default_factory=list)
    #: `{key: [labels]}` for each token left because its key isn't decided.
    undecided: dict[str, list[str]] = field(default_factory=dict)
    #: `(line, brace)` for each key-shaped brace the reader didn't read: not
    #: filled, and never passed in silence (240/7283).
    unread: list[tuple[int, str]] = field(default_factory=list)
    #: `text` with the values written in; the stamp as it was.
    filled: str = ""
    #: The document as written on disk, line endings kept.
    raw: str = ""
    #: `(start, end, value)` for each replacement, as offsets into `text`.
    edits: list[tuple[int, int, str]] = field(default_factory=list)


def _body_start(text: str) -> int:
    """Where the body begins: after the frontmatter block, as the one
    frontmatter reader (`textfile.loads_frontmatter`) splits it."""
    from policyforge.textfile import frontmatter_body

    return len(text) - len(frontmatter_body(text))


def _span_of(text: str, token: Token) -> tuple[int, int]:
    """The text a filled token replaces: the token, and the code span around
    it when the span holds that token and nothing else."""
    opening = re.search(r"(`+)[ ]*\Z", text[: token.start])
    if opening:
        span = _CODE_SPAN_RE.match(text, opening.start())
        closing = re.match(rf"[ ]*{opening.group(1)}(?!`)", text[token.end :])
        if span and closing and span.end() == token.end + closing.end():
            return span.start(), span.end()
    return token.start, token.end


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence holding `text[start:end]`, within its line."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    begin = line_start
    for stop in _SENTENCE_END.finditer(text, line_start, start):
        begin = stop.end()
    after = _SENTENCE_END.search(text, end, line_end)
    return begin, after.end() if after else line_end


def _shown(sentence: str, start: int, end: int) -> str:
    """`sentence`, cut to about `_SHOWN` characters around `[start, end)`."""
    if len(sentence) <= _SHOWN:
        return sentence.strip()
    margin = max((_SHOWN - (end - start)) // 2, 20)
    left, right = max(start - margin, 0), min(end + margin, len(sentence))
    return (
        ("..." if left else "")
        + sentence[left:right].strip()
        + ("..." if right < len(sentence) else "")
    )


def plan_fill(raw: str, decisions: dict) -> FillPlan:
    """What filling `raw`, a document as written on disk, from `decisions`
    (`load_ledger`'s) would write.

    Reads the body only, and writes nothing: `filled` is the text the plan
    shows, with the stamp as it was, read with LF endings."""
    from policyforge.textfile import normalize_newlines

    text = normalize_newlines(raw)
    plan = FillPlan(text=text, state=edit_state(text), filled=text, raw=raw)
    offset = _body_start(text)
    body = text[offset:]
    code = _Code(body)
    tokens = sorted(_read(body, code), key=lambda t: (t.start, -t.end))
    lines_before = text.count("\n", 0, offset)
    edits: list[tuple[int, int, str]] = []
    covered = -1
    for token in tokens:
        if token.start < covered:
            # Inside a nested marker filled whole: gone with it, so neither
            # filled nor left undecided.
            continue
        decision = decisions.get(token.key)
        if decision is None or not decision.decided:
            labels = plan.undecided.setdefault(token.key, [])
            if token.label not in labels:
                labels.append(token.label)
            continue
        value = " ".join(decision.value.split())
        start, end = _span_of(body, token)
        covered = end
        edits.append((start, end, value))
        begin, finish = _sentence(body, start, end)
        sentence = body[begin:finish]
        filled = sentence[: start - begin] + value + sentence[end - begin :]
        plan.substitutions.append(
            Substitution(
                key=token.key,
                label=token.label,
                value=value,
                line=lines_before + body.count("\n", 0, start) + 1,
                before=_shown(sentence, start - begin, end - begin),
                after=_shown(filled, start - begin, start - begin + len(value)),
            )
        )
    plan.unread = [(lines_before + line, brace) for line, brace in unread_keys(body, code)]
    pieces, cursor = [], 0
    for start, end, value in edits:
        pieces += [body[cursor:start], value]
        cursor = end
    pieces.append(body[cursor:])
    plan.filled = text[:offset] + "".join(pieces)
    plan.edits = [(offset + start, offset + end, value) for start, end, value in edits]
    return plan


def _raw_offsets(raw: str) -> list[int]:
    """For each position in `raw`'s LF reading (`normalize_newlines`), and
    its end, the position in `raw`: a CRLF pair or a bare CR is one LF."""
    offsets, i = [], 0
    while i < len(raw):
        offsets.append(i)
        i += 2 if raw.startswith("\r\n", i) else 1
    offsets.append(len(raw))
    return offsets


def written_text(plan: FillPlan) -> str:
    """The text `--apply` writes for `plan`, to be written as it is. An
    `UNEDITED` document: the filled text with the body hash recorded again,
    LF endings, as `generate` writes. Any other: the document as written on
    disk with only each filled token's text replaced, so everything else,
    the stamp, its line endings and any byte-order mark, is left byte for byte."""
    from policyforge.textfile import normalize_newlines

    if plan.substitutions and plan.state == UNEDITED:
        from policyforge.content.provenance import read_generated_by, stamp_with_body_hash
        from policyforge.textfile import loads_frontmatter

        stamp = dict(read_generated_by(loads_frontmatter(plan.text).metadata))
        stamp.pop(BODY_SHA256, None)
        return normalize_newlines(stamp_with_body_hash(plan.filled, stamp))
    raw = plan.raw or plan.text
    offsets = _raw_offsets(raw)
    if len(offsets) != len(plan.text) + 1:
        raise ValueError("the document's LF reading doesn't match the plan's text")
    pieces, cursor = [], 0
    for start, end, value in plan.edits:
        pieces += [raw[cursor : offsets[start]], value]
        cursor = offsets[end]
    pieces.append(raw[cursor:])
    return "".join(pieces)
