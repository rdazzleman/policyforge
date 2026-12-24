"""Put a rephrased placeholder back (#502, part 2b; 80's 7423 and 7442).

A model sometimes condenses `[Assignment: organization-defined frequency]{AC-2/frequency}`
into the plain words "organization-defined frequency". The sentence then reads as
finished, `check` and `generate` see nothing undecided, and the person who must
decide the value is never told. After the model, in `synthesize` and in `generate`
for a Standard or a Procedure, this puts the bracket and the key back where it can
be done **without guessing**, and says what it left.

**The rule is strict, because a wrong key is an assertion and prose is only a gap.**
A phrase `organization-defined <words>` is restored only when exactly one parameter
among the candidates has a label whose words are, in order and one after the other,
the words that follow "organization-defined" (case- and number-insensitive; a
parenthetical qualifier on the label is not required). "A notification" against a
label "system use notification" does not match: it stays prose, reported.

**Candidates** are the undecided parameters the document's source carried
(`parameters`, `{key: label}`) whose control is cited:
- `line` (a synthesis or a Standard): the controls cited on the phrase's line; where the
  line cites none, those cited in its paragraph. A line that cites controls is never
  widened: a key from a control it does not cite would be a guess.
- `document` (a Procedure): every control the document cites, because its citations sit
  in a closing list, not beside the sentences.

Nothing here calls a model, and a restored document restores to itself (idempotent).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_PHRASE_RE = re.compile(r"\borgani[zs]ation-defined\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")
_GROUP_RE = re.compile(r"\[([^\[\]\n]+)\]")
_PARENTHETICAL_RE = re.compile(r"\s*\([^)]*\)")
_BLOCK_SEPARATOR_RE = re.compile(r"\n[ \t]*\n")
_GAP_RE = re.compile(r"[\s,]+")

LINE = "line"
DOCUMENT = "document"


@dataclass
class Restored:
    line: int
    key: str
    label: str


@dataclass
class Reported:
    line: int
    sentence: str
    #: "none" (no candidate's label matches) or "several" (more than one does).
    kind: str
    #: The labels that matched ("several"), or the candidates' labels ("none").
    candidates: list[str] = field(default_factory=list)


@dataclass
class Restoration:
    text: str
    restored: list[Restored] = field(default_factory=list)
    reported: list[Reported] = field(default_factory=list)

    def summary(self) -> str:
        return f"restored {len(self.restored)}; reported {len(self.reported)}"


def _singular(word: str) -> str:
    """A crude, symmetric singular: both sides of a comparison go through it, so
    'policies' and 'policy' agree and nothing else is asserted."""
    word = word.lower()
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _label_words(label: str) -> list[str]:
    """The words of a catalog label: any 'organization-defined' prefix and any
    parenthetical qualifier ('attributes (as required)') dropped."""
    bare = _PHRASE_RE.sub("", _PARENTHETICAL_RE.sub("", label))
    return [_singular(w) for w in _WORD_RE.findall(bare)]


def _tags(region: str) -> list[str]:
    """The citation tags in `region`: bracketed groups that are not a
    placeholder (`[Assignment: ...]`, `[Selection ...]`), a token's label or a link."""
    tags = []
    for match in _GROUP_RE.finditer(region):
        after = region[match.end() : match.end() + 1]
        if match.group(1).lstrip().startswith(("Assignment", "Selection")) or after in ("(", "{"):
            continue
        tags.append(match.group(1))
    return tags


def _cites(tags: list[str], control_id: str) -> bool:
    """Whether a tag names `control_id` (an enhancement `AC-2(1)` cites its
    control `AC-2`; `AC-20` does not cite `AC-2`)."""
    pattern = re.compile(
        r"(?<![A-Za-z0-9.])" + re.escape(control_id) + r"(?:\(\w+\))*(?![A-Za-z0-9.\-])"
    )
    return any(pattern.search(tag) for tag in tags)


def _following(piece: str, position: int, count: int) -> tuple[list[str], int]:
    """Up to `count` words after `position` in `piece`, each one right after the
    last (only whitespace or commas between), and where the last one ends. The
    words are read from `piece` as written, so a bracketed span in the way is a
    gap that is not whitespace, and ends the run."""
    words: list[str] = []
    end = position
    while len(words) < count:
        gap = _GAP_RE.match(piece, end)
        if gap is None:
            break
        word = _WORD_RE.match(piece, gap.end())
        if word is None:
            break
        words.append(_singular(word.group(0)))
        end = word.end()
    return words, end


def _line_bounds(text: str, position: int) -> tuple[int, int]:
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    return start, len(text) if end == -1 else end


def _paragraph_bounds(text: str, position: int) -> tuple[int, int]:
    before = [m.end() for m in _BLOCK_SEPARATOR_RE.finditer(text, 0, position)]
    start = before[-1] if before else 0
    after = _BLOCK_SEPARATOR_RE.search(text, position)
    return start, after.start() if after else len(text)


def restore_unbracketed(text: str, parameters: dict[str, str], *, scope: str) -> Restoration:
    """`text` with each rephrased placeholder put back where exactly one candidate
    parameter matches, and what it left. `parameters` is `{ledger key: catalog
    label}`; `scope` is `LINE` or `DOCUMENT` (see the module docstring)."""
    from policyforge.content.check import _mask_brackets, unbracketed_pieces

    if scope not in (LINE, DOCUMENT):
        raise ValueError(f"scope must be {LINE!r} or {DOCUMENT!r}, not {scope!r}")
    result = Restoration(text)
    clean, pieces = unbracketed_pieces(text)
    originals = text.split("\n")
    starts = [0]
    for line in originals[:-1]:
        starts.append(starts[-1] + len(line) + 1)

    def original_offset(clean_offset: int) -> int:
        line_index = clean.count("\n", 0, clean_offset)
        column = clean_offset - (clean.rfind("\n", 0, clean_offset) + 1)
        return starts[line_index] + column

    labels = {key: _label_words(label) for key, label in parameters.items()}
    edits: list[tuple[int, int, str]] = []
    for piece_start, piece in pieces:
        masked = _mask_brackets(piece)
        for phrase in _PHRASE_RE.finditer(masked):
            here = original_offset(piece_start + phrase.start())
            line_no = text.count("\n", 0, here) + 1
            # Candidates: the controls the phrase's line cites, else its paragraph's
            # (a line that cites any is never widened), or every control cited.
            if scope == DOCUMENT:
                tags = _tags(text)
            else:
                lo, hi = _line_bounds(text, here)
                tags = _tags(text[lo:hi])
                if not tags:
                    lo, hi = _paragraph_bounds(text, here)
                    tags = _tags(text[lo:hi])
            candidates = {
                key: words
                for key, words in labels.items()
                if words and _cites(tags, key.split("/", 1)[0])
            }
            matched = []
            for key, words in candidates.items():
                found, _ = _following(piece, phrase.end(), len(words))
                if found == words:
                    matched.append(key)
            sentence = " ".join(piece.split())
            if len(matched) == 1:
                key = matched[0]
                # The span to replace: 'organization-defined' and the label's words.
                _, end = _following(piece, phrase.end(), len(labels[key]))
                edits.append(
                    (
                        here,
                        original_offset(piece_start + end),
                        f"[Assignment: organization-defined {parameters[key]}]{{{key}}}",
                    )
                )
                result.restored.append(Restored(line_no, key, parameters[key]))
            elif matched:
                result.reported.append(
                    Reported(line_no, sentence, "several", [parameters[k] for k in matched])
                )
            else:
                result.reported.append(
                    Reported(line_no, sentence, "none", [parameters[k] for k in candidates])
                )
    out = text
    for start, end, replacement in sorted(edits, reverse=True):
        out = out[:start] + replacement + out[end:]
    result.text = out
    return result
