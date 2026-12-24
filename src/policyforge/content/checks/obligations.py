"""Checks on what documents oblige: requirement strength, the Playbook's
suggestions, parameter tokens and unbracketed organization-defined values."""

from __future__ import annotations

import re
from pathlib import Path

from ..deontic import (
    NONE,
    playbook_obligations,
    playbook_tagged_headings,
    unresolved_playbook_parts,
    weakened_citations,
)
from ..tree import ContentDocument, body_offset
from .citations import _BINDING_TIERS
from .report import WARNING, Finding, _at_line


def _check_requirement_strength(documents: list[ContentDocument]) -> list[Finding]:
    """A cited requirement that does not bind.

    Warnings rather than errors: the source controls are written in
    obligation language, so rendering one as "teams should consider" or as
    a bare statement of fact promises less than the framework the citation
    claims to satisfy — but whether that is wrong is a judgment about the
    document, not a breach of a rule, and blocking a publish over it would
    be the wrong trade. See `content/deontic.py` for why only *cited*
    sentences are reported.

    **In a Procedure, a cited step with no modality is not reported** (80's
    ruling on #412, after #363): "Security Operations distributes the plan"
    carries out an obligation the Standard above it states, which is how a
    step is meant to read. **A step that says "should" or "may" still is**,
    in a Procedure as in a Standard: it weakens a mandated requirement. The
    same sentence with no modality in a Standard is still reported too.
    """
    findings: list[Finding] = []
    for doc in documents:
        if doc.tier not in _BINDING_TIERS:
            continue
        for statement in weakened_citations(doc.cited_body):
            # A Procedure step is an instruction carrying out an obligation
            # the Standard above it states (#363): "Security Operations
            # distributes the plan" is how a step is meant to read, so a
            # cited step with no modality is not "a requirement stated as
            # fact" there (80's ruling on #412; 266 such warnings over the
            # 45 generated Procedures). A step weakened to "should" or "may"
            # is still reported, in every tier.
            if doc.tier == "procedure" and statement.modality == NONE:
                continue
            how = (
                f"as a {statement.modality}"
                if statement.modality != NONE
                else "as a statement of fact, with no obligation"
            )
            findings.append(
                _at_line(
                    doc.relative_path,
                    statement.line,
                    ("heading " if statement.heading else "") + f"states a cited requirement {how} "
                    f'— "{statement.text[:70]}"',
                    WARNING,
                    quoted=(statement.text[:70],),
                )
            )
    return findings


def _check_playbook_obligations(
    documents: list[ContentDocument], org_actors: tuple[str, ...] = ()
) -> list[Finding]:
    """A sentence citing only the NIST AI RMF Playbook, not framed as NIST's (#300).

    **An error, not a warning** (80's ruling). The sibling checks warn so that
    a tree mid-migration is not blocked, but this one cannot be tripped by an
    unmapped document: only by one that cites the Playbook and turns its
    voluntary suggestion into an obligation -- asserting what NIST withheld,
    which the project's own ruling forbids. Every tier, since the claim is
    wrong wherever it is made.
    """
    findings: list[Finding] = []
    for doc in documents:
        for statement in playbook_obligations(doc.cited_body, org_actors):
            findings.append(
                _at_line(
                    doc.relative_path,
                    statement.line,
                    "cites the NIST AI RMF Playbook, which is "
                    "voluntary, but is not framed as NIST's -- make NIST or the Playbook its "
                    'subject ("NIST suggests ..."), never "NIST requires", '
                    "and state any requirement the organization adopts in its own sentence "
                    f'without the Playbook tag — "{statement.text[:70]}"',
                    quoted=(statement.text[:70],),
                )
            )
        for line, heading in playbook_tagged_headings(doc.cited_body):
            findings.append(
                _at_line(
                    doc.relative_path,
                    line,
                    "a heading cites the NIST AI RMF Playbook, which makes every "
                    "step beneath it read as NIST's instruction -- put the Playbook citation "
                    f'on a "NIST suggests ..." sentence inside the section — "{heading[:70]}"',
                    quoted=(heading[:70],),
                )
            )
        # An invented shorthand id, on its own terms (#340, 80's ruling (a)).
        for line, citation in unresolved_playbook_parts(doc.cited_body):
            findings.append(
                _at_line(
                    doc.relative_path,
                    line,
                    f"`{citation}` -- no such NIST AI RMF Playbook subcategory "
                    "or action. A part of a Playbook tag that names no framework on disk "
                    "inherits the Playbook, so its id must be one the Playbook publishes; if "
                    "it cites another framework, name it in full, or add that catalog.",
                    cited=(citation,),
                )
            )
    return findings


def _check_parameter_tokens(documents: list[ContentDocument]) -> list[Finding]:
    """A document that carries undecided parameters, `[Label]{key}` (240).

    **A warning, never an error** (80's ruling, 240/6996): a token marks a
    decision nobody has made, which a published page should show rather
    than hide, so it never blocks a publish. `--strict` makes it blocking for
    a repository that wants every value decided first. One finding per
    document, counting its tokens and naming its parameters by ledger key,
    and one more for a document holding a key brace the reader couldn't take
    as a token's, naming each by line (240/7283), so no key passes in silence.

    **A Standard that holds canned blocks (537) reports the one number its
    "How to read this document" block states**, with the split: `N undecided:
    a tokens, b spans`, where a span is an `[Assignment: ...]` or
    `[Selection: ...]` (the blocks' own placeholders included). The count is
    `parameters.tokens.count_undecided`, the function that wrote the block's
    number, so the two agree unless a person edited one. Every other document
    keeps the token-only line below.
    """
    from policyforge.content import canned
    from policyforge.parameters.tokens import count_undecided, read_tokens, unread_keys

    findings: list[Finding] = []
    for doc in documents:
        unread = unread_keys(doc.body)
        if unread:
            # A key the reader didn't take as a token's is reported, never
            # passed in silence (80's ruling, 240/7283).
            shown = ", ".join(f"line {line} {brace}" for line, brace in unread[:8])
            findings.append(
                Finding(
                    doc.relative_path,
                    f"{len(unread)} key brace(s) not read as a parameter placeholder: {shown}"
                    + (f" and {len(unread) - 8} more" if len(unread) > 8 else "")
                    + ". Write each as `[Label]{key}`, the key right after the bracket",
                    WARNING,
                    line=unread[0][0] if len(unread) == 1 else None,
                )
            )
        tokens = read_tokens(doc.body)
        if canned.has_canned_blocks(doc.body):
            undecided = count_undecided(doc.body)
            if not undecided.total:
                continue
            split = (
                f"{undecided.total} undecided: {canned.plural(undecided.tokens, 'token')}, "
                f"{canned.plural(undecided.spans, 'span')}"
            )
            # The placeholders `policyforge parameters` cannot decide: the
            # block's own, filled in the registry or `config.yaml`. Named here
            # as the block's paragraph names them, so a reader of this line
            # does not look for a ledger key that does not exist.
            origin = canned.origin_note(canned.origin_of(doc.body))
            if origin:
                split += f"; {origin}"
            keys = list(dict.fromkeys(token.key for token in tokens))
            if keys:
                shown = ", ".join(keys[:8]) + (
                    f" and {len(keys) - 8} more" if len(keys) > 8 else ""
                )
                split += (
                    f"; parameter(s): {shown}. Record a value for each in the parameters "
                    "ledger, then re-run `synthesize` and regenerate"
                )
            findings.append(Finding(doc.relative_path, split, WARNING))
            continue
        if not tokens:
            continue
        keys = list(dict.fromkeys(token.key for token in tokens))
        shown = ", ".join(keys[:8]) + (f" and {len(keys) - 8} more" if len(keys) > 8 else "")
        findings.append(
            Finding(
                doc.relative_path,
                f"{len(tokens)} undecided parameter placeholder(s), for {len(keys)} "
                f"parameter(s): {shown}. Record a value for each in the parameters "
                "ledger, then re-run `synthesize` and regenerate",
                WARNING,
            )
        )
    return findings


_INNERMOST_BRACKET_RE = re.compile(r"\[[^\[\]]*\]")


def _mask_brackets(text: str) -> str:
    """`text` with every closed `[...]` span blanked to spaces, nesting handled
    (innermost first), length and newlines kept so offsets and line numbers
    still point into the original.

    A `[` that is never closed stays visible: it is prose, and hiding the
    rest of its sentence would under-report. (Applied to a sentence, after the
    split; `_whole_markers` puts back together a marker the split cut.)
    """

    def blank(match: re.Match) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    while True:
        masked = _INNERMOST_BRACKET_RE.sub(blank, text)
        if masked == text:
            return text
        text = masked


def _blank_fenced_code_blocks(text: str) -> str:
    """Blank out lines inside fenced code blocks while preserving newlines and line numbers."""
    lines = text.splitlines(keepends=True)
    in_fence = False
    fence_char = ""
    result: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not in_fence:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = True
                fence_char = stripped[:3]
                result.append("\n" if line.endswith("\n") else "")
                continue
            result.append(line)
        else:
            if stripped.startswith(fence_char):
                in_fence = False
                result.append("\n" if line.endswith("\n") else "")
                continue
            result.append("\n" if line.endswith("\n") else "")
    return "".join(result)


_HEADING_LINE_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*#{1,6}[ \t]")


_TABLE_ROW_LINE_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*\|")


_LIST_ITEM_LINE_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:[-*+]|\d{1,9}[.)])[ \t]+")


_THEMATIC_BREAK_LINE_RE = re.compile(
    r"^[ \t]{0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
)


def _blocks(text: str) -> list[tuple[int, str]]:
    """Yield `(offset, block_text)` for each markdown block in `text`.

    A sentence never crosses a markdown block boundary (#562): the unit is first
    a block (a list item, a paragraph, a table row, a heading), and sentence
    splitting runs inside the block. Continuation lines (soft line breaks) stay
    in the block they continue; character offsets are preserved so sentence
    positions map back to line numbers.
    """
    blocks: list[tuple[int, str]] = []
    lines = text.splitlines(keepends=True)
    current_lines: list[str] = []
    current_start = 0
    offset = 0

    def flush() -> None:
        nonlocal current_lines
        if current_lines:
            blocks.append((current_start, "".join(current_lines)))
            current_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped or _THEMATIC_BREAK_LINE_RE.match(line):
            flush()
        elif _HEADING_LINE_RE.match(line) or _TABLE_ROW_LINE_RE.match(line):
            flush()
            blocks.append((offset, line))
        elif _LIST_ITEM_LINE_RE.match(line):
            flush()
            current_start = offset
            current_lines = [line]
        else:
            if not current_lines:
                current_start = offset
            current_lines.append(line)
        offset += len(line)

    flush()
    return blocks


def _whole_markers(block: str, pieces: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """`pieces` (the sentences of `block`), with any marker the split cut in two
    put back: a piece that leaves a `[` open is joined to the pieces after it
    up to the one that closes it, as the sentence it really is. A `[` that no
    later piece in the block closes is left alone, as prose."""
    merged: list[tuple[int, str]] = []
    i = 0
    while i < len(pieces):
        offset, text = pieces[i]
        if "[" in _mask_brackets(text):
            for j in range(i + 1, len(pieces)):
                end = pieces[j][0] + len(pieces[j][1])
                joined = block[offset:end]
                if "[" not in _mask_brackets(joined):
                    offset, text = offset, joined
                    i = j
                    break
        merged.append((offset, text))
        i += 1
    return merged


_ORGANIZATION_DEFINED_RE = re.compile(r"\borgani[zs]ation-defined\b", re.IGNORECASE)


def unbracketed_organization_defined_sentences(text: str) -> list[tuple[int, str]]:
    """`(line, sentence)` for each sentence that holds 'organization-defined'
    outside every `[...]` (#502, part 1).

    Fenced code blocks and catalog source blocks are skipped. A bracketed
    marker, with or without its `{key}`, is a decision still to make and is
    said so by its brackets; the same words in plain prose read as finished.
    """
    clean, pieces = unbracketed_pieces(text)
    matches: list[tuple[int, str]] = []
    for start, piece in pieces:
        content = start + (len(piece) - len(piece.lstrip()))
        matches.append((clean[:content].count("\n") + 1, " ".join(piece.split())))
    return matches


def unbracketed_pieces(text: str) -> tuple[str, list[tuple[int, str]]]:
    """`(clean, [(offset, sentence)])`: the sentences of `text` that hold
    'organization-defined' outside every bracket, each at its offset in `clean`,
    which is `text` with code blocks and source blocks emptied (an offset into
    it is a line and a column of `text`, not an offset into `text`). One reader
    for the check and for the restore (#502, part 2b), so the two cannot
    disagree about what a sentence is."""
    from ..deontic import _sentences
    from ..sources import blank_source_blocks

    clean = blank_source_blocks(_blank_fenced_code_blocks(text))
    found: list[tuple[int, str]] = []
    for block_offset, block in _blocks(clean):
        for offset, piece in _whole_markers(block, _sentences(block)):
            if _ORGANIZATION_DEFINED_RE.search(_mask_brackets(piece)):
                found.append((block_offset + offset, piece))
    return clean, found


def _unbracketed_finding(
    path: str, matches: list[tuple[int, str]], *, offset: int | None = None
) -> Finding:
    """`offset` is given for a file outside the tree's documents, which
    `check_tree` holds no offset for."""
    count = len(matches)
    noun, verb = ("sentence", "contains") if count == 1 else ("sentences", "contain")
    lines = [f"{count} {noun} {verb} unbracketed 'organization-defined':"]
    quoted = []
    for line_no, sentence in matches:
        shown = sentence[:70] + "..." if len(sentence) > 70 else sentence
        lines.append(f'  line {line_no}: "{shown}"')
        quoted.append(shown)
    line = matches[0][0] if count == 1 else None
    if line is None or offset is None:
        return Finding(path, "\n".join(lines), WARNING, line=line, quoted=tuple(quoted))
    return Finding(
        path,
        "\n".join(lines),
        WARNING,
        line=line + offset,
        line_in_file=True,
        quoted=tuple(quoted),
    )


def _check_unbracketed_organization_defined(
    documents: list[ContentDocument],
    *,
    synthesis_dir: Path | None = None,
    root: Path | None = None,
) -> list[Finding]:
    """A Standard, Procedure or synthesis containing 'organization-defined <words>'
    outside of any [...] bracket (#502, Part 1; 80's 7167).

    A per-document warning (never an error), reporting the count of such sentences,
    each listed with its line.
    """
    from policyforge.textfile import loads_frontmatter

    findings: list[Finding] = []
    checked_paths: set[Path] = set()

    for doc in documents:
        if (doc.tier or "").lower() not in ("standard", "procedure", "synthesis"):
            continue
        checked_paths.add(doc.path.resolve())
        matches = unbracketed_organization_defined_sentences(doc.body)
        if matches:
            findings.append(_unbracketed_finding(doc.relative_path, matches))

    if synthesis_dir is not None and synthesis_dir.is_dir():
        for path in sorted(synthesis_dir.glob("*.md")):
            if path.resolve() in checked_paths:
                continue
            try:
                # The body only: the frontmatter is data (catalogs, owners), not prose.
                raw = path.read_text(encoding="utf-8")
                text = loads_frontmatter(raw).content
            except (OSError, UnicodeDecodeError):
                continue
            matches = unbracketed_organization_defined_sentences(text)
            if matches:
                rel_path = (
                    path.relative_to(root).as_posix()
                    if root is not None and path.is_relative_to(root)
                    else f"{synthesis_dir.name}/{path.name}"
                )
                finding = _unbracketed_finding(rel_path, matches, offset=body_offset(raw, text))
                finding.file = path
                findings.append(finding)

    return findings
