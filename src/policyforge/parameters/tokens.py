"""Each undecided parameter's identity, carried through drafting (240).

A model drafting a Standard writes `[Account Review Frequency]` where the
catalog says `[Assignment: organization-defined frequency]`. The label is
its own, so after the fact nothing can say which parameter it stands for:
measured on 128 documents, model-written labels matched a catalog label
exactly 39 times in 951 (228). So the identity travels in the text, as the
parameters ledger's own key, written in braces right after the bracket:

    [Account Review Frequency]{AC-2/frequency}

`synthesize` writes each undecided marker that way (`mark_undecided`) and
records the keys it marked in the synthesis frontmatter. The Standard,
Procedure and plan prompts carry the key onto the placeholder they write.
`generate` reads the tokens (`read_tokens`) and reports each parameter by
its key; `check` counts them, as a warning.

**The form is the one today's readers already read right** (80's ruling,
240/6996). The bracket alone is an ordinary placeholder to the role-fill
pass and is no citation to `content.tags.source_tags`; with the key inside
the bracket (`[Label AC-2/frequency]`) it would read as a citation. The
brace must follow the bracket at once, and the key has the ledger key's
shape (`KEY`): a control, a `/`, a slug, in the characters the ledger's keys
use. So `[Label] {AC-2/frequency}`, `[Label]{AC 2}` and `[0]{suffix}` are not
tokens.

**Nothing in code is read** (except a code span holding one token and
nothing else, which is that token written as code): not an inline code
span, a fenced block, or an indented code block (a line indented four columns or more after a blank
line, or after another such line), so a JSON or shell snippet in a
Procedure step is never a token and never edited. The indented rule is
CommonMark's outside lists. Inside a list, a paragraph continued after a
blank line at four columns reads as code here too, so a token there is left
whole and goes unreported: the safe direction, since nothing in it is edited.

**A key the reader doesn't read is reported, never passed in silence**
(80's ruling, 240/7283). The graded run's Procedure wrote all 80 of its
tokens as `` `[Assignment: organization-defined official]`{AC-1/official} ``,
the marker in backticks and the key outside, and the reader passed every key
with no word. So a code span holding one `[Assignment: ...]` or
`[Selection: ...]` marker and nothing else, followed at once by a key brace,
is that token. Any other key-shaped brace outside a fenced or indented block
that isn't read as a token is `unread`, reported with its line: a space
between span and brace, a span holding more than the marker, a brace in its
own span, a bare key in prose. Nothing unread is edited.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

#: The characters in a parameters-ledger key, derived from the keys
#: (`ledger.extract_parameters`): over the shipped catalogs' parameters,
#: every key is letters, digits, `-`, `/` and `.`. A test derives the set
#: again from the catalogs, so a catalog whose keys use another character
#: fails there rather than going unread here.
KEY_CHARS = "A-Za-z0-9./-"

#: A ledger key's shape: `<control>/<slug>`. Every one of the shipped
#: catalogs' 1,197 keys has its `/` (1d on PR 499, measured; a test derives
#: it again), so a brace without one (`{id}`, `{suffix}`) is never a key.
KEY = rf"[A-Za-z0-9.-]+/[{KEY_CHARS}]+"

#: A token: a bracketed label with no bracket or line break inside, then at
#: once a key in braces.
TOKEN_RE = re.compile(rf"\[([^\[\]\n]+)\]\{{({KEY})\}}")

#: A token whose label may hold catalog markers one level deep, each with or
#: without its own key: a nested marker as the ledger scans it since 494,
#: `[Selection: a; [Assignment: x]{AU-6/x}]{AU-6/selection}`. Its inner token
#: is read too (`_read`), by `TOKEN_RE` inside the label. Only a marker may
#: sit inside: a label holding any other bracket (`[A [B] C]{key}`, b5 on
#: PR 499) is no token, and its key is malformed.
#: A markdown link inside a label, `[AU-2a.](#au-2_smt.a)`: text, not a
#: level (515's ruling for the ledger; 1d on PR 499, 7301). AU-2's own
#: marker holds one, and `synthesize` keys it.
#:
#: **Each piece of a label is read one way only** (1d on PR 499): an inner
#: marker takes the key after it whenever one is there, and a link never
#: starts with a marker's word. With the key optional, `{KEY}` after an
#: inner marker could be read as the key or as plain text, and `[Assignment:
#: x](y)` as a marker or as a link, so a label of 22 of them after an
#: unclosed `[` took seconds, doubling with each. Python 3.10 has no atomic
#: groups, so the pieces are made exclusive instead.
_LINK = r"\[(?!(?:Assignment|Selection)\b)[^\[\]\n]*\]\([^()\s]*\)"
_INNER_MARKER = rf"\[(?:Assignment|Selection)\b[^\[\]\n]*\](?:\{{{KEY}\}}|(?!\{{))"
_NESTED_TOKEN_RE = re.compile(rf"\[((?:[^\[\]\n]|{_LINK}|{_INNER_MARKER})+)\]\{{({KEY})\}}")

#: A key immediately after a closing bracket, or after the backticks closing
#: the span the bracket ends (`` `[Assignment: x]`{AC-1/x} ``, 240/7283): what
#: the role-fill pass checks so it never fills the label of a parameter token.
KEY_AFTER_BRACKET_RE = re.compile(rf"`*\{{{KEY}\}}")

#: A catalog marker: what a code span must hold, and nothing else, for the
#: brace right after the span to be its key (240/7283).
_MARKER_RE = re.compile(rf"\[(?:Assignment|Selection)\b(?:[^\[\]\n]|{_LINK})*\]")

#: Any key-shaped brace: what the reader must either read or report.
_KEY_BRACE_RE = re.compile(rf"\{{({KEY})\}}")

#: A key brace after a closing bracket, with spaces or one line break between
#: (b5 on PR 499): what's left of a token a draft didn't write whole, `[Label]
#: {AC-2/frequency}` or a label wrapped over a line. Never a token. Removed and
#: reported by `resolve_tokens` when its key is one the run carries, so no such
#: key stays in a document unreported; any other is reported and left, since
#: the same shape is someone's prose (`[the guide] {docs/README.md}`, 1d on
#: PR 499).
_LOOSE_KEY_RE = re.compile(rf"\]([ \t]*\n?[ \t]*)\{{({KEY})\}}")

#: A brace right after a closing bracket that holds no ledger key: a key the
#: draft composed without its `/` (`{oversight-body}`, measured in the 240
#: evaluation) or a prompt's example copied whole. Reported, never edited:
#: the same shape in someone's prose (`[0]{suffix}`, 1d on PR 499) is theirs.
_SUSPECT_RE = re.compile(r"\]\{([^{}\n]{1,80})\}")

_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
#: An inline code span: a backtick run, then the same run closing it, within
#: one paragraph (no blank line between), as CommonMark reads one. Bounded by
#: the paragraph so a stray backtick can't hide the tokens in later ones.
_CODE_SPAN_RE = re.compile(r"(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)", re.DOTALL)


def _indent(line: str) -> int:
    """The columns a line's leading whitespace takes, a tab to the next stop
    of four, as CommonMark counts them."""
    columns = 0
    for char in line:
        if char == " ":
            columns += 1
        elif char == "\t":
            columns += 4 - columns % 4
        else:
            break
    return columns


class _Code:
    """Every fenced block, indented code block and inline code span in a
    text, merged and sorted, so whether a position is in code is one
    bisection, not a scan: a scan per token over every span was quadratic in
    a long document (4 s at 8,000 spans, measured on the first version). An
    unclosed fence runs to the end, as CommonMark reads it. An indented
    block starts at a line indented four columns or more after a blank line
    (or the start), and runs while lines stay indented or blank."""

    def __init__(self, text: str):
        fences: list[tuple[int, int]] = []
        offset, fence, opened_at = 0, "", 0
        previous_blank, indented = True, False
        for line in text.splitlines(keepends=True):
            opened = _FENCE_RE.match(line)
            blank = not line.strip()
            if fence:
                stripped = line.strip()
                if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                    fences.append((opened_at, offset + len(line)))
                    fence = ""
            elif opened:
                fence, opened_at = opened.group(1), offset
                indented = False
            elif not blank and _indent(line) >= 4 and (previous_blank or indented):
                fences.append((offset, offset + len(line)))
                indented = True
            elif not blank:
                indented = False
            previous_blank = blank
            offset += len(line)
        if fence:
            fences.append((opened_at, len(text)))
        self._block_starts = [start for start, _ in fences]
        self._block_ends = [end for _, end in fences]
        #: Each span holding one marker and nothing else with a key brace
        #: right after it, read as that token (80's ruling, 240/7283).
        self.split: list[Token] = []
        #: Where each token written as a whole code span starts (`` `[Label]{key}` ``):
        #: read as that token, and counted, since it renders as code (80, 240/7668).
        self.whole: set[int] = set()
        # A span holding one token and nothing else is that token, written
        # as code (the 240 evaluation's Standard backticked all 26 of its);
        # it is never a snippet, so it is read (80's ruling, 7025). A span
        # holding anything else stays code.
        spans = []
        for m in _CODE_SPAN_RE.finditer(text):
            inner = m.group(0)[len(m.group(1)) : -len(m.group(1))].strip()
            if _NESTED_TOKEN_RE.fullmatch(inner):
                inside = m.group(0)[len(m.group(1)) : -len(m.group(1))]
                self.whole.add(m.start() + len(m.group(1)) + len(inside) - len(inside.lstrip()))
                continue
            spans.append(m.span())
            brace = _KEY_BRACE_RE.match(text, m.end())
            if brace and _MARKER_RE.fullmatch(inner) and not self.in_block(m.start()):
                self.split.append(Token(inner[1:-1], brace.group(1), m.start(), brace.end()))
        merged: list[list[int]] = []
        for start, end in sorted(fences + spans):
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        self._starts = [start for start, _ in merged]
        self._ends = [end for _, end in merged]

    def __contains__(self, position: int) -> bool:
        import bisect

        index = bisect.bisect_right(self._starts, position) - 1
        return index >= 0 and position < self._ends[index]

    def in_block(self, position: int) -> bool:
        """In a fenced or indented code block, not only an inline span."""
        import bisect

        index = bisect.bisect_right(self._block_starts, position) - 1
        return index >= 0 and position < self._block_ends[index]


@dataclass(frozen=True)
class Token:
    """One `[Label]{key}` in a document."""

    label: str
    key: str
    start: int
    end: int


def read_tokens(text: str) -> list[Token]:
    """Every parameter token in `text` outside code, in document order,
    each split one (a span holding only the marker, the key right after it)
    included."""
    return _read(text, _Code(text))


@dataclass(frozen=True)
class Undecided:
    """The decisions a document has not recorded: `[Label]{key}` tokens, and
    catalog markers (`[Assignment: ...]`, `[Selection: ...]`) with no key."""

    tokens: int
    spans: int

    @property
    def total(self) -> int:
        return self.tokens + self.spans


#: A marker opens `[Assignment:` or `[Selection:`, a parenthetical allowed
#: before the colon (`[Selection (one or more): a; b]`, the catalog's own
#: form): a bracket that only BEGINS with the word (`[Selection criteria](x)`,
#: `[Assignment 1](a.md)`, a bare `[Assignment]`) is a link or a label, not a
#: decision (product's 9437 (c), "beginning `Assignment:` or `Selection:`").
_MARKER_OPEN_RE = re.compile(r"\[(?:Assignment|Selection)(?:\s*\([^()\]]*\))?:")


def _marker_spans(text: str) -> list[tuple[int, int]]:
    """The (start, end) of each outermost catalog marker on a line, brackets
    matched by depth so one that holds a link or a nested marker is a single
    span (`[Selection: a; [Assignment: x]]`). One pass, linear: a stack per
    line, and a marker left open at the line's end is not a span, while a
    complete one inside it still is."""
    done: list[tuple[int, int]] = []
    stack: list[tuple[int, bool]] = []
    for i, char in enumerate(text):
        if char == "\n":
            stack.clear()
        elif char == "[":
            stack.append((i, _MARKER_OPEN_RE.match(text, i) is not None))
        elif char == "]" and stack:
            start, is_marker = stack.pop()
            if is_marker:
                done.append((start, i + 1))
    done.sort()
    outer: list[tuple[int, int]] = []
    reach = 0
    for start, end in done:
        if start >= reach:
            outer.append((start, end))
            reach = end
    return outer


def count_undecided(text: str) -> Undecided:
    """Every undecided decision in `text`: its parameter tokens and its
    catalog-marker spans, outside code and outside source blocks (the quoted
    framework text holds markers that are the framework's, not this
    document's).

    **One counter** (537, product's 9437): the "How to read this document"
    block states this number and `check` reports it, so the two agree by
    construction. A Standard's canned blocks are NOT blanked here: their own
    `[Assignment: ...]` placeholders (a blank scope, owner or exception
    approver) are decisions the organization has not recorded, and count.
    A marker that is the start of a token (`[Assignment: x]{AC-1/x}`) is
    that token and is counted once. A marker with no close on its line is
    not counted: it is no complete decision, and `check` cannot see it
    either."""
    from policyforge.content.sources import blank_source_blocks

    visible = blank_source_blocks(text, canned=False)
    code = _Code(visible)
    tokens = _read(visible, code)
    covered: list[list[int]] = []
    for token in tokens:
        if covered and token.start < covered[-1][1]:
            covered[-1][1] = max(covered[-1][1], token.end)
        else:
            covered.append([token.start, token.end])
    starts = [start for start, _ in covered]
    spans = 0
    for start, _end in _marker_spans(visible):
        if start in code:
            continue
        index = bisect.bisect_right(starts, start) - 1
        if index >= 0 and start < covered[index][1]:
            continue
        spans += 1
    return Undecided(len(tokens), spans)


def _read(text: str, code: _Code) -> list[Token]:
    found = []
    for match in _NESTED_TOKEN_RE.finditer(text):
        if match.start() in code:
            continue
        found.append(Token(match.group(1), match.group(2), match.start(), match.end()))
        # A nested marker's inner token, inside the outer one's label (494).
        offset = match.start(1)
        for inner in TOKEN_RE.finditer(match.group(1)):
            found.append(
                Token(inner.group(1), inner.group(2), offset + inner.start(), offset + inner.end())
            )
    return sorted(found + code.split, key=lambda token: token.start)


def mark_undecided(originals, resolved) -> tuple[list, dict[str, str]]:
    """`resolved` with each marker still in it followed by its ledger key,
    and `{key: the catalog's label}` for every key marked.

    `originals` are the controls before `apply_to_controls`, `resolved` the
    same controls after it, in the same order. The keys are read from the
    originals, over the whole set as `apply_to_controls` reads them: a
    decided parameter is gone from the resolved text, and extracting again
    there would renumber the ones left (`AC-2/selection.2` would become
    `AC-2/selection`). A marker still in the resolved text is undecided.

    One scan per text, with the ledger's own scanner (494), so each marker
    it keys gets its key once, where the ledger reads the marker: a nested
    one's inner blank after its own bracket, the outer after the outer
    bracket. Copies; `resolved` is not changed.
    """
    import copy

    from policyforge.parameters.ledger import _scan_odp_matches, extract_parameters

    keys: dict[tuple[str, str], str] = {}
    labels: dict[str, str] = {}
    for parameter in extract_parameters(originals):
        keys.setdefault((parameter.control_id, parameter.marker), parameter.key)
        labels.setdefault(parameter.key, parameter.label)

    marked: dict[str, str] = {}

    def mark(control_id: str, text: str) -> str:
        # The ledger's own scanner, so a nested marker is the span the ledger
        # keyed (494): the outer key after the outer bracket, the inner key
        # after the inner one (b5's note, 499/7076).
        inserts: list[tuple[int, str]] = []
        for match in _scan_odp_matches(text):
            key = keys.get((control_id, match.marker))
            if key is None:
                continue
            marked.setdefault(key, labels[key])
            inserts.append((match.end, f"{{{key}}}"))
        for end, brace in sorted(inserts, reverse=True):
            text = text[:end] + brace + text[end:]
        return text

    out = []
    for control in resolved:
        clone = copy.deepcopy(control)
        if clone.control_statement:
            clone.control_statement = mark(clone.control_id, clone.control_statement)
        for enhancement in clone.enhancements:
            if enhancement.description:
                enhancement.description = mark(clone.control_id, enhancement.description)
        out.append(clone)
    return out, marked


@dataclass
class TokenReport:
    """What `resolve_tokens` found in one drafted document."""

    text: str
    #: `{key: [labels written for it]}` for each token naming one of the
    #: run's parameters, in document order.
    parameters: dict[str, list[str]] = field(default_factory=dict)
    #: `(label, key)` for each token whose key names none of the run's
    #: parameters. Its key is removed from the text, so the document never
    #: claims an identity the run didn't give it; the bracket left is an
    #: ordinary placeholder.
    unknown: list[tuple[str, str]] = field(default_factory=list)
    #: Each key brace after a bracket that isn't a token (`_LOOSE_KEY_RE`)
    #: and whose key the run carries, in document order, as written. Removed
    #: from the text: a key not on its placeholder is no parameter's identity
    #: the reader can stand behind.
    malformed: list[str] = field(default_factory=list)
    #: Each brace right after a bracket that holds no ledger key
    #: (`_SUSPECT_RE`), in document order, as written. Left in the text.
    suspect: list[str] = field(default_factory=list)
    #: `(line, brace)` for every other key-shaped brace outside a fenced or
    #: indented block that wasn't read as a token, in document order (80's
    #: ruling, 240/7283): never passed in silence, never edited.
    unread: list[tuple[int, str]] = field(default_factory=list)
    #: `(line, key)` for each token written as a whole code span, read as a
    #: token all the same (80's ruling, 240/7668: the drafting prompts' line
    #: asking for plain text doesn't prevent it), in document order.
    in_code: list[tuple[int, str]] = field(default_factory=list)


def resolve_tokens(text: str, known: dict[str, str]) -> TokenReport:
    """Read the tokens in a drafted document against `known`, the run's
    parameters (`{key: catalog label}`, from the synthesis frontmatter).

    Nothing is filled here: a value reaches a document through the ledger
    before synthesis, where the model restates it. A token whose key the run
    doesn't know (invented or garbled) loses its key, and so does a key brace
    after a bracket that isn't a token at all. Nothing in code is touched."""
    report = TokenReport(text=text)
    code = _Code(text)
    tokens = _read(text, code)
    # (start, end, replacement) for each edit, applied in one pass.
    edits: list[tuple[int, int, str]] = []
    for token in tokens:
        if token.key in known:
            report.parameters.setdefault(token.key, [])
            if token.label not in report.parameters[token.key]:
                report.parameters[token.key].append(token.label)
            continue
        report.unknown.append((token.label, token.key))
        # Its brace only, so the token is left as written less its key, and a
        # nested marker's two edits never overlap.
        edits.append((token.end - len(token.key) - 2, token.end, ""))
    token_braces = {token.end for token in tokens}
    reported = set(token_braces)
    for match in _LOOSE_KEY_RE.finditer(text):
        if match.start() in code or match.end() in token_braces:
            continue
        reported.add(match.end())
        if match.group(2) not in known:
            report.suspect.append(match.group(0)[1:].strip())
            continue
        report.malformed.append(match.group(0)[1:])
        edits.append((match.start() + 1, match.end(), ""))
    for match in _SUSPECT_RE.finditer(text):
        if match.start() in code or re.fullmatch(KEY, match.group(1)):
            continue
        report.suspect.append(match.group(0)[1:])
    report.unread = unread_keys(text, code, reported)
    report.in_code = [
        (text.count("\n", 0, token.start) + 1, token.key)
        for token in tokens
        if token.start in code.whole
    ]
    pieces: list[str] = []
    cursor = 0
    for start, end, replacement in sorted(edits):
        pieces += [text[cursor:start], replacement]
        cursor = end
    pieces.append(text[cursor:])
    report.text = "".join(pieces)
    return report


def unread_keys(text: str, code: _Code | None = None, read: set[int] | None = None):
    """`(line, brace)` for each key-shaped brace outside a fenced or indented
    block that ends no token and no brace already reported, in document
    order (240/7283). `generate` and `check` both report them."""
    code = code or _Code(text)
    if read is None:
        read = {token.end for token in _read(text, code)}
    out = []
    for match in _KEY_BRACE_RE.finditer(text):
        if match.end() in read or code.in_block(match.start()):
            continue
        out.append((text.count("\n", 0, match.start()) + 1, match.group(0)))
    return out
