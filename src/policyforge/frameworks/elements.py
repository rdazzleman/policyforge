"""The organization's own breakdown of a requirement statement into elements.

A statement in a per-level catalog (HITRUST's, for one) is one paragraph, and
an assessor tests it part by part. The breakdown is **ours**, never the
framework's (the user's word, 983): a model proposes it, a person reviews and
signs it, and it is stored in `config/elements/<framework>.yaml`, the
organization's file, read everywhere as the organization's decomposition. The
framework's own evaluative elements are a different thing, which no catalog
the engine reads states; nothing here is shown as them.

The project doesn't assert what its sources withheld, so an element is meant
to be a clause of the statement's own text. **The guard checks words against
the element's own spans, not meaning** (`guard`); what it checks is refused,
naming the word, and what it can't check is the reviewer's:

- each element quotes the statement in `spans`, one or more fragments copied
  from it, each of whole words and holding at least one content word (a
  shared head and one item of the list it governs is two fragments). A
  fragment the statement doesn't hold that way is refused;
- every content word of an element's text occurs in **its own spans**, give
  or take an inflection ("specifies" for "specify"). A word its spans lack is
  refused, so an actor, an object, a frequency, a modal or a negation taken
  from another sentence of the statement is refused like a word from nowhere.
  "and" and "or" are content. A force-bearing word (below) is held only as
  written, never through another word's ending: "noted" doesn't supply
  "not", nor "willing" "will";
- every force-bearing word its spans quote is in its text, as written: a
  negation (the closed class whole, "nowhere" and "nil" among them), a
  modal auxiliary (central or marginal, "ought" and "need" among them), a
  quantifier (the closed class whole, "few", "much",
  "several", "dual", "half" among them), a bound (below) or a number
  ("not", "should", "all", "1.5"). Dropping one its spans quote ("Users
  must" quoting "Users must not") is refused. A number is read whole: "1.5"
  is one number, not "1" and "5". A number spelled out is read by its
  shape, cardinal, ordinal or plural ("sixty", "fifteenth", "hundreds"),
  not from a list of a few;
- a word that bounds an obligation stays in the element it bounds
  (`BOUND_WORDS`, `BOUND_PHRASES`: negation, "prohibited" and its kind,
  exception, condition and limit, "but"). This is checked against **the pieces
  an element's spans overlap**, not only against what its spans quote. A piece
  is a stretch of the statement ended by ". ", "; ", ": ", "! " or "? "
  outside a bracket: a mark inside "[...]" sits in a parameter and ends
  nothing ("[Selection: 90 days; one year]"). A bound in such a piece that the
  element's spans leave out is refused, whether the spans skip it ("Users
  must" and "share passwords" from "Users must not share passwords") or stop
  short of it ("Access is revoked" from "Access is revoked unless renewed").
  The one exception is a split: a bound outside the stretch the element quotes
  in that piece, quoted by another element in a fragment that shares none of
  that stretch. A bound inside the stretch is never excused, whoever else
  quotes it. A piece ending in a colon is a lead-in ("Users must not:" and
  then a list): its bounds bind every piece after it, to the end of the
  statement, so an element quoting any later piece quotes the lead-in's bounds
  itself, with no split excuse. A parameter's colon ("[Assignment: ...]") ends
  no piece, so it makes no lead-in;
- listed, not refused: each other word its spans quote that its text leaves
  out (a frequency, say, or force carried as vocabulary: "required", "have
  to", "always"), the other content words of the pieces an element's
  spans overlap that its spans leave out ("when", "where", "before" and
  "after" among them), and the statement's content words no span holds.

What a word check cannot see is the reviewer's, and `elements review` shows
each element with its spans for that: the element's words rearranged within
its spans ("B approves A" quoting "A approves B"); a span borrowed from
another sentence to supply a word; and a split from a stop-short once
another element quotes the bound clause in a fragment of its own
("Access is revoked" passes beside "unless renewed", and beside an element
quoting "Access is revoked" and "unless renewed" as two fragments, though
neither "unless renewed" is an obligation of its own).
The pieces are punctuation, not grammar: a full stop after an abbreviation
("i.e. ", "C.F.R. ") ends a piece, a bound in a later sentence that limits
an earlier one ("Logs are kept. This does not apply to test systems.") is
not carried back, and a lead-in binds to the end of the statement even
where its list ended sooner, so an element quoting a later sentence alone
is refused there and the statement is broken down more coarsely.

A set is used only once a person has accepted it (`ACCEPTED`, signed
`reviewed_by`), and only while the statement is the one reviewed: each set
records the statement's sha256, so a new catalog revision that changes a
statement leaves its elements stale and unused (`attach` names them).

`Requirement.elements` is filled by `attach`, never stored in a catalog: like
`Control.loaded_from` it is not a dataclass field, so no writer of a catalog
sees it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from policyforge.ingest.schema import Requirement

PROPOSED = "proposed"
ACCEPTED = "accepted"
REJECTED = "rejected"
STATUSES = (PROPOSED, ACCEPTED, REJECTED)

#: Where an organization's breakdowns live, one file per framework, keyed by
#: requirement id. For a licensed catalog the file holds licensed-derived text
#: and belongs in the organization's private repository, like the overlay.
DEFAULT_ELEMENTS_DIR = Path("config") / "elements"

HEADER = (
    "# The organization's own breakdown of each requirement statement into elements:\n"
    "# proposed by a model, reviewed and signed by a person, and used only once accepted\n"
    "# and only while the statement's sha256 matches. Not the framework's own\n"
    "# evaluative elements. Written by `policyforge elements`. An element's number is\n"
    "# never given to another: to remove an element by hand, add its number to\n"
    "# `retired`. `next` is the next number to give.\n"
)

#: Function words: an element may use them whether or not its spans do.
#: Deliberately short. Modals ("must", "should", "may"), negations ("not",
#: "no", "never"), quantifiers ("all", "each", "any", "least"), numbers, and
#: "and" and "or" are NOT here: each changes what an obligation demands, so an
#: element that adds one is refused like any other word.
FUNCTION_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "from",
        "with",
        "into",
        "onto",
        "as",
        "is",
        "are",
        "be",
        "been",
        "being",
        "was",
        "were",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "their",
        "they",
        "them",
        "which",
        "who",
        "whom",
        "whose",
        "there",
        "such",
        "than",
        "then",
        "also",
        "including",
        "include",
        "includes",
    ]
)

#: Words that carry an obligation's force: an element may not drop one its
#: spans quote. Negations, modals and quantifiers; every number is one too,
#: in figures or spelled out (`_is_force`, `_SPELLED_NUMBER`).
#: The negations are the closed class whole: "not", "without" and the
#: negative words ("no", "none", "nothing", "nobody", "nowhere", "never",
#: "neither", "nor"); "nil", "naught" and "nought" are zero's other names.
#: The modals are the auxiliaries whole: the central nine ("must" to
#: "would") and the marginal "ought", "need" and "dare". "Used to" is left
#: out: in a requirement "used" is the verb. Dropping "need" as a main verb
#: is refused too, which is strict on the safe side.
#: The quantifiers are the closed class whole: the determiners of amount
#: ("few", "much", "several", "enough"), the comparatives and superlatives
#: ("fewer", "least"), the multiplicatives ("single", "dual", "twice") and
#: the fractions ("half", "halves").
#: The bounds (`BOUND_WORDS`) are force words too.
#: Force carried as other vocabulary ("required", "mandatory", "have to",
#: "always") is not here: dropping it changes an obligation's mood, not its
#: reach, and is listed as unsaid, not refused (product's ruling, 983).
_FORCE = """not no never nor neither none nothing nobody nowhere without
    nil naught nought
    must shall should may might can could will would ought need dare
    all any each every some both either only
    few fewer fewest little less least many much more most several multiple
    numerous enough minimum maximum
    single sole dual double triple quadruple couple once twice thrice
    half halves"""

#: Words that bound an obligation, by product's rulings on 983: a word that
#: bounds an obligation stays in the element it bounds, since an element that
#: drops one states a wider or reversed obligation than the source. The
#: class, closed by principle and not by meaning:
#: - negation by form: "not" (contractions included), "without", "no",
#:   "none", "nothing", "nobody", "nowhere", "never", "neither", "nor";
#: - negation by word: "prohibited", "forbidden", "disallowed", "prevented",
#:   "barred", "restricted from", and the negative frequency adverbs
#:   "seldom", "rarely", "hardly";
#: - exception: "except", "excepting", "excluding", "other than";
#: - condition and limit: "unless", "until", "if", "provided", "only";
#: - "but".
#: "when", "where", "before" and "after" are not here: they open a condition
#: as often as they mark time, and dropping one is listed for the reviewer.
#: "nil", "naught" and "nought" are zero's other names, quantities like
#: "zero", and stay force words only.
BOUND_WORDS = frozenset(
    """not no never nor neither none nothing nobody nowhere without
    prohibited forbidden disallowed prevented barred seldom rarely hardly
    except excepting excluding unless until if provided only but""".split()  # noqa: SIM905
)
#: The bounds written as two words, read as one ("than" and "from" are
#: function words on their own).
BOUND_PHRASES = ("other than", "restricted from")

FORCE_WORDS = frozenset(_FORCE.split()) | BOUND_WORDS

#: A number spelled out, read by its shape: the words every English number
#: is built from, the -teens and -tys formed from their stems, each with its
#: ordinal ("seventh", "fifteenth", "sixtieth", "hundredth"), and the
#: irregular ordinals. Plurals ("hundreds", "sixties") are matched through
#: `_bases`; "twenty-five" is read as "twenty" and "five", split at its hyphen.
_SPELLED_NUMBER = re.compile(
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    r"|(?:thir|four|fif|six|seven|eigh|nine)teen"
    r"|(?:twen|thir|for|fif|six|seven|eigh|nine)ty"
    r"|hundred|thousand|million|billion|trillion|dozen)(?:th)?"
    r"|(?:twen|thir|for|fif|six|seven|eigh|nine)tieth"
    r"|first|second|third|fifth|eighth|ninth|twelfth"
)


class ElementsError(ValueError):
    """A breakdown file that can't be read as written, or an accepted set the
    guard refuses (the file was edited outside `elements review`)."""


@dataclass(frozen=True)
class Element:
    """One element. `number` is its identity within its statement (983/15417):
    ours, not the framework's numbering, kept when its text is edited, and
    never given to another element. A set's elements are in the statement's
    order, so after a re-proposal the numbers need not ascend."""

    number: int
    text: str
    spans: tuple[str, ...]


@dataclass
class ElementSet:
    requirement_id: str
    statement_sha256: str
    elements: tuple[Element, ...]
    status: str = PROPOSED
    #: The model (and version) that proposed the set, or the person who wrote it.
    proposed_by: str = ""
    #: The person who accepted or rejected it; None while proposed.
    reviewed_by: str | None = None
    #: The numbers of elements withdrawn from the statement's set, which no
    #: element takes again (983/15417). A citation of one is a warning naming it.
    retired: tuple[int, ...] = ()
    #: The next number to give (the file's `next`): every number below it has
    #: been given and is an element or retired. Raised on construction to one
    #: past the highest number listed.
    next_number: int = 0

    def __post_init__(self) -> None:
        self.next_number = self.numbers_given() + 1

    def numbers_given(self) -> int:
        """The highest number this set has given, to an element or retired."""
        listed = [e.number for e in self.elements] + list(self.retired)
        return max([self.next_number - 1, *listed, 0])


@dataclass
class ElementStore:
    framework: str
    sets: dict[str, ElementSet] = field(default_factory=dict)
    path: Path | None = None


@dataclass(frozen=True)
class GuardResult:
    #: `(element number, word)` for each content word its own spans lack.
    added: tuple[tuple[int, str], ...] = ()
    #: `(element number, word)` for each force-bearing word its spans quote
    #: and its text leaves out.
    dropped: tuple[tuple[int, str], ...] = ()
    #: `(element number, fragment)` for each span fragment the statement
    #: doesn't hold as whole words with a content word, and `(number, "")`
    #: for an element with no span or no text.
    bad_spans: tuple[tuple[int, str], ...] = ()
    #: `(element number, words)`: the content words of the sentences its
    #: spans sit in that its spans leave out. Listed, not refused.
    narrowed: tuple[tuple[int, tuple[str, ...]], ...] = ()
    #: The statement's content words no span holds, in the statement's order.
    uncovered: tuple[str, ...] = ()
    #: `(element number, words)`: the words its spans quote that its text
    #: leaves out and that carry no force (those are `dropped`). Listed, not
    #: refused.
    unsaid: tuple[tuple[int, tuple[str, ...]], ...] = ()
    #: `(element number, bound)` for each bound (`BOUND_WORDS`,
    #: `BOUND_PHRASES`) in a sentence its spans sit in that the element
    #: doesn't quote, where the bound lies within its quoted stretch of that
    #: sentence or no other element quotes it.
    unbound: tuple[tuple[int, str], ...] = ()

    @property
    def refused(self) -> bool:
        return bool(self.added or self.dropped or self.bad_spans or self.unbound)

    def reasons(self) -> list[str]:
        out = [f"element {n} adds {w!r}, which its spans don't say" for n, w in self.added]
        out += [f"element {n} drops {w!r}, which its spans say" for n, w in self.dropped]
        out += [
            f"element {n} leaves out {w!r}, which bounds the sentence its spans sit in"
            for n, w in self.unbound
        ]
        for n, fragment in self.bad_spans:
            if fragment:
                out.append(
                    f"element {n} quotes {fragment!r}, which the statement doesn't hold "
                    "as whole words with a content word"
                )
            else:
                out.append(f"element {n} has no text or quotes no span of the statement")
        return out


def statement_sha256(statement: str) -> str:
    return hashlib.sha256(statement.encode("utf-8")).hexdigest()


#: A number is read whole ("1.5", "99.9", "1,000"); a word is a run of letters.
_WORD = re.compile(r"[^\W\d_]+|\d+(?:[.,]\d+)*")
#: Contracted negations, read as "not" so it isn't lost at the apostrophe.
_CONTRACTED = (
    (re.compile(r"\bcan['\u2019]t\b", re.I), "can not"),
    (re.compile(r"\bwon['\u2019]t\b", re.I), "will not"),
    (re.compile(r"\bshan['\u2019]t\b", re.I), "shall not"),
    (re.compile(r"\bcannot\b", re.I), "can not"),
    (re.compile(r"n['\u2019]t\b", re.I), " not"),
)


def _words(text: str) -> list[str]:
    """Letters or numbers, split at hyphens, slashes and apostrophes, so
    "non-repudiation" and "review/update" read as their parts."""
    for pattern, replacement in _CONTRACTED:
        text = pattern.sub(replacement, text)
    return [w for w in _WORD.findall(text) if len(w) > 1 or w.isdigit()]


#: Where a bound stands in a normalized statement: a bound word or phrase
#: as a whole word (a hyphen ends a word, so "no-one" holds "no"), or a
#: contracted negation ("don't", "cannot").
_BOUND = re.compile(
    r"(?<![\w'\u2019])(?:"
    + "|".join(
        [p.replace(" ", r"\s+") for p in BOUND_PHRASES] + sorted(BOUND_WORDS, key=len, reverse=True)
    )
    + r")(?!\w)"
    + r"|\w+n['\u2019]t\b|\bcannot\b"
)
_PHRASE = re.compile(
    r"(?<![\w'\u2019])(?:" + "|".join(p.replace(" ", r"\s+") for p in BOUND_PHRASES) + r")(?!\w)"
)


def _phrases(text: str) -> set[str]:
    """The two-word bounds a text holds, as written ("other than")."""
    return {" ".join(m.group().split()) for m in _PHRASE.finditer(_normal(text))}


def _within(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= start and end <= b for a, b in ranges)


def _is_force(word: str) -> bool:
    if word[0].isdigit() or word.casefold() in FORCE_WORDS:
        return True
    return any(_SPELLED_NUMBER.fullmatch(base) for base in _bases(word))


def _content(text: str) -> list[str]:
    return [w for w in _words(text) if w.casefold() not in FUNCTION_WORDS]


#: Inflectional endings only: "specifies" is "specify", "controlled" is
#: "control". A derivation is a different word ("consideration" is not
#: "considers"): rewording a statement's noun as a verb is the reviewer's to
#: accept by editing the element into the statement's own words.
_ENDINGS = (
    ("ies", "y"),
    ("ied", "y"),
    ("es", ""),
    ("s", ""),
    ("ed", ""),
    ("ed", "e"),
    ("d", ""),
    ("ing", ""),
    ("ing", "e"),
)


def _bases(word: str) -> set[str]:
    w = word.casefold()
    out = {w}
    for ending, added in _ENDINGS:
        if w.endswith(ending) and len(w) - len(ending) + len(added) >= 3:
            out.add(w[: -len(ending)] + added)
    for base in list(out):
        if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in "aeiou":
            out.add(base[:-1])  # "controll" (from "controlled") is "control"
    return out


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _held_at(fragment: str, normal: str) -> list[int]:
    """Where `fragment` stands in `normal` as whole words: the start of each
    occurrence not inside a longer word at either end."""
    needle = _normal(fragment)
    if not needle:
        return []
    found = []
    start = normal.find(needle)
    while start != -1:
        end = start + len(needle)
        before = normal[start - 1] if start else " "
        after = normal[end] if end < len(normal) else " "
        if not (before.isalnum() or after.isalnum()):
            found.append(start)
        start = normal.find(needle, start + 1)
    return found


#: Where one piece ends and the next begins: a full stop, semicolon, colon,
#: question or exclamation mark followed by space ("1.5" has none).
_SENTENCE_END = re.compile(r"(?<=[.;:!?])\s+")


def _sentences(normal: str) -> list[tuple[int, int]]:
    """The statement's pieces. A mark inside an open bracket ends none: it
    sits in a parameter ("[Selection: 90 days; one year]"), and the piece
    runs on past the "]". Brackets nest, a "]" with no "[" open is ignored,
    and a "[" never closed runs the piece to the end."""
    spans, start, depth, read = [], 0, 0, 0
    for match in _SENTENCE_END.finditer(normal):
        for char in normal[read : match.start()]:
            if char == "[":
                depth += 1
            elif char == "]" and depth:
                depth -= 1
        read = match.start()
        if depth:
            continue
        spans.append((start, match.start()))
        start = match.end()
    spans.append((start, len(normal)))
    return spans


def _is_lead_in(normal: str, start: int, end: int) -> bool:
    """A piece ending in a colon introduces what follows it ("Users must not:"
    and then a list). No piece ends inside a bracket, so a parameter's colon
    ("[Assignment: ...]") is never a lead-in."""
    return normal[start:end].endswith(":")


def _has(word: str, bases: set[str]) -> bool:
    return bool(_bases(word) & bases)


def guard(statement: str, elements: tuple[Element, ...] | list[Element]) -> GuardResult:
    """The no-inference guard on one statement's elements (see the module)."""
    normal = _normal(statement)
    sentences = _sentences(normal)
    bounds = [(m.start(), m.end(), " ".join(m.group().split())) for m in _BOUND.finditer(normal)]
    leads = [i for i, (s, e) in enumerate(sentences) if _is_lead_in(normal, s, e)]
    # Where each element's spans stand in the statement, as (start, end).
    quoted_at = [
        [
            (a, a + len(_normal(f)))
            for f in element.spans
            if _content(f)
            for a in _held_at(f, normal)
        ]
        for element in elements
    ]
    added: list[tuple[int, str]] = []
    dropped: list[tuple[int, str]] = []
    bad: list[tuple[int, str]] = []
    narrowed: list[tuple[int, tuple[str, ...]]] = []
    unsaid: list[tuple[int, tuple[str, ...]]] = []
    unbound: list[tuple[int, str]] = []
    covered: set[str] = set()
    for index, element in enumerate(elements):
        if not element.text.strip() or not element.spans:
            bad.append((element.number, ""))
        # Every word's bases, for coverage; a word with no force matches
        # through the bases of words with none, and a force word only as
        # written, so "noted" can't supply "not" nor "willing" "will".
        own: set[str] = set()
        own_plain: set[str] = set()
        own_force: set[str] = set()
        quoted: list[str] = []
        touched: set[int] = set()
        span_phrases: set[str] = set()
        for fragment in element.spans:
            at = _held_at(fragment, normal)
            if not at or not _content(fragment):
                bad.append((element.number, fragment))
                continue
            span_phrases |= _phrases(fragment)
            for word in _content(fragment):
                own |= _bases(word)
                if _is_force(word):
                    own_force.add(word.casefold())
                else:
                    own_plain |= _bases(word)
                quoted.append(word)
            width = len(_normal(fragment))
            # Every piece the fragment overlaps, not only the one it starts in.
            touched |= {
                i for i, (s, e) in enumerate(sentences) for a in at if a < e and a + width > s
            }
        text_plain: set[str] = set()
        text_force: set[str] = set()
        for word in _content(element.text):
            if _is_force(word):
                text_force.add(word.casefold())
                held = word.casefold() in own_force
            else:
                text_plain |= _bases(word)
                held = _has(word, own_plain)
            if not held and (element.number, word) not in added:
                added.append((element.number, word))
        quiet: list[str] = []
        for word in quoted:
            pair = (element.number, word)
            if _is_force(word):
                if word.casefold() not in text_force and pair not in dropped:
                    dropped.append(pair)
                continue
            if _has(word, text_plain):
                continue
            if word not in quiet:
                quiet.append(word)
        text_phrases = _phrases(element.text)
        added += [(element.number, p) for p in sorted(text_phrases - span_phrases)]
        dropped += [(element.number, p) for p in sorted(span_phrases - text_phrases)]
        if quiet:
            unsaid.append((element.number, tuple(quiet)))
        # A bound in a piece its spans sit in stays in this element unless it
        # lies outside the stretch this element quotes there and another
        # element quotes it in a fragment sharing none of that stretch (a
        # split where each clause keeps its own bound).
        mine = quoted_at[index]
        others = [r for j, rs in enumerate(quoted_at) if j != index for r in rs]
        # A lead-in binds every piece after it, so an element quoting a later
        # piece quotes the lead-in's bounds itself: no split excuse there.
        led = {j for j in leads for i in touched if j < i}
        for j in sorted(led):
            s, e = sentences[j]
            for start, end, word in bounds:
                pair = (element.number, word)
                if s <= start < e and not _within(start, end, mine) and pair not in unbound:
                    unbound.append(pair)
        for i in sorted(touched - led):
            s, e = sentences[i]
            here = [(max(a, s), min(b, e)) for a, b in mine if a < e and b > s]
            low, high = min(a for a, _ in here), max(b for _, b in here)
            # Only a quote that shares none of this element's stretch excuses,
            # and none can hold a bound inside the stretch.
            apart = [(a, b) for a, b in others if b <= low or a >= high]
            for start, end, word in bounds:
                if not s <= start < e or _within(start, end, mine):
                    continue
                if _within(start, end, apart):
                    continue
                if (element.number, word) not in unbound:
                    unbound.append((element.number, word))
        left: list[str] = []
        for i in sorted(touched):
            s, e = sentences[i]
            for word in _content(normal[s:e]):
                if not _has(word, own) and word not in left:
                    left.append(word)
        if left:
            narrowed.append((element.number, tuple(left)))
        covered |= own
    uncovered: list[str] = []
    for word in _content(statement):
        if not _has(word, covered) and word not in uncovered:
            uncovered.append(word)
    return GuardResult(
        added=tuple(added),
        dropped=tuple(dropped),
        bad_spans=tuple(bad),
        narrowed=tuple(narrowed),
        uncovered=tuple(uncovered),
        unsaid=tuple(unsaid),
        unbound=tuple(unbound),
    )


def framework_slug(framework: str) -> str:
    """The file name a framework's breakdown is kept under, as the overlay's."""
    return re.sub(r"[^a-z0-9]+", "-", framework.lower()).strip("-")


def default_path(framework: str) -> Path:
    return DEFAULT_ELEMENTS_DIR / f"{framework_slug(framework)}.yaml"


def _text(value, where: str) -> str:
    if not isinstance(value, str):
        raise ElementsError(f"{where}: expected text, found {type(value).__name__}.")
    return value


def _element(raw, position: int, where: str) -> Element:
    """The element at `position` (from 1) in its list: numbered by its own
    `number` where it has one, else by `position` (a file written before
    numbers were kept; `_numbered` takes all or none)."""
    if not isinstance(raw, dict):
        raise ElementsError(f"{where}: element {position} is not a mapping with text and spans.")
    number = raw.get("number", position)
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ElementsError(f"{where}: element {position}'s number is not a whole number from 1.")
    unknown = sorted(set(raw) - {"number", "text", "spans"})
    if unknown:
        raise ElementsError(f"{where}: element {number} has unknown keys: {', '.join(unknown)}.")
    spans = raw.get("spans")
    if isinstance(spans, str):
        spans = [spans]
    if not isinstance(spans, list) or not spans:
        raise ElementsError(f"{where}: element {number} quotes no span of the statement.")
    return Element(
        number,
        _text(raw.get("text"), f"{where}, element {number}"),
        tuple(_text(s, f"{where}, element {number}, span") for s in spans),
    )


def parse_store(text: str, *, source: object = "the elements file") -> ElementStore:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ElementsError(f"{source} is not YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("framework"), str):
        raise ElementsError(f"{source}: expected a mapping with `framework` and `statements`.")
    statements = data.get("statements") or {}
    if not isinstance(statements, dict):
        raise ElementsError(f"{source}: `statements` is not a mapping keyed by requirement id.")
    store = ElementStore(data["framework"])
    for rid, raw in statements.items():
        where = f"{source}, {rid}"
        if not isinstance(raw, dict):
            raise ElementsError(f"{where}: not a mapping.")
        status = raw.get("status", PROPOSED)
        if status not in STATUSES:
            raise ElementsError(f"{where}: status {status!r} is not one of {', '.join(STATUSES)}.")
        reviewed_by = raw.get("reviewed_by")
        if status != PROPOSED and not (isinstance(reviewed_by, str) and reviewed_by.strip()):
            raise ElementsError(f"{where}: {status} with no `reviewed_by`: a person signs it.")
        sha = raw.get("statement_sha256")
        if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
            raise ElementsError(f"{where}: `statement_sha256` is not a sha256.")
        elements = raw.get("elements") or []
        if not isinstance(elements, list):
            raise ElementsError(f"{where}: `elements` is not a list.")
        if status == ACCEPTED and not elements:
            raise ElementsError(
                f"{where}: accepted with no elements. A statement kept whole is rejected, "
                "and then measured as the whole statement."
            )
        store.sets[str(rid)] = ElementSet(
            str(rid),
            sha,
            _numbered(elements, where),
            status=status,
            proposed_by=str(raw.get("proposed_by") or ""),
            reviewed_by=reviewed_by if status != PROPOSED else None,
            retired=_retired(raw.get("retired"), where),
        )
        store.sets[str(rid)].next_number = _given(store.sets[str(rid)], raw.get("next"), where)
    return store


def _given(entry: ElementSet, raw, where: str) -> int:
    """The set's `next`, checked against its numbers: every number below it
    is an element or retired. A number dropped by hand without being retired
    is refused, naming it, rather than given to the next new element. With
    no `next`, the bound is one past the highest number listed, so a file
    read by position (which has no gaps) is read as before."""
    listed = [e.number for e in entry.elements]
    taken = sorted(set(listed) & set(entry.retired))
    if taken:
        raise ElementsError(
            f"{where}: element number(s) {_hashes(taken)} are retired, "
            "and a retired number is never given to another element."
        )
    numbers = set(listed) | set(entry.retired)
    if raw is None:
        bound = max(numbers, default=0) + 1
    elif isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ElementsError(f"{where}: `next` is not a whole number from 1.")
    else:
        bound = raw
        above = sorted(n for n in numbers if n >= bound)
        if above:
            raise ElementsError(
                f"{where}: number(s) {_hashes(above)} are not below `next` ({bound}), "
                "the next number to give."
            )
    missing = [n for n in range(1, bound) if n not in numbers]
    if missing:
        raise ElementsError(
            f"{where}: number(s) {_hashes(missing)} were given and are neither an element nor "
            "retired. Add them to `retired`: a number is never given to another element."
        )
    return bound


def _hashes(numbers) -> str:
    """The numbers in order, a run of three or more as one range (`#2, #4 to #9`),
    so a `next` far above the elements is named in a line, not hundreds."""
    ordered = sorted(set(numbers))
    parts: list[str] = []
    start = 0
    while start < len(ordered):
        end = start
        while end + 1 < len(ordered) and ordered[end + 1] == ordered[end] + 1:
            end += 1
        if end - start >= 2:
            parts.append(f"#{ordered[start]} to #{ordered[end]}")
        else:
            parts.extend(f"#{n}" for n in ordered[start : end + 1])
        start = end + 1
    return ", ".join(parts)


def _numbered(elements: list, where: str) -> tuple[Element, ...]:
    """Each element read, every one numbered or none (983/15417): a list
    with some numbered and some not can't say which number a bare one has."""
    numbered = [isinstance(e, dict) and "number" in e for e in elements]
    if any(numbered) and not all(numbered):
        raise ElementsError(
            f"{where}: some elements have a `number` and some don't. Give each its number."
        )
    out = tuple(_element(e, n, where) for n, e in enumerate(elements, start=1))
    seen = [e.number for e in out]
    repeated = sorted({n for n in seen if seen.count(n) > 1})
    if repeated:
        raise ElementsError(
            f"{where}: element number(s) {', '.join(f'#{n}' for n in repeated)} are given to "
            "more than one element."
        )
    return out


def _retired(raw, where: str) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(
        isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in raw
    ):
        raise ElementsError(f"{where}: `retired` is not a list of whole numbers from 1.")
    repeated = sorted({n for n in raw if raw.count(n) > 1})
    if repeated:
        raise ElementsError(f"{where}: `retired` lists {_hashes(repeated)} more than once.")
    return tuple(sorted(raw))


def carry_numbers(previous: ElementSet | None, proposed: ElementSet) -> ElementSet:
    """`proposed`, numbered against the set it replaces (983/15417).

    An element whose text, or else whose spans, are an element's of
    `previous` keeps that element's number, each number once and in the
    statement's order. Any other element takes the next number `previous`
    has not given (its `next`, its retired numbers and its elements all
    counted). Every number of `previous` not kept is retired, so no later
    element takes it. With no `previous`, the proposal is kept as numbered.

    `previous` may be a proposal never accepted, which no document can have
    cited; its numbers not kept are retired all the same. That leaves gaps,
    never a reuse, and keeps one rule."""
    if previous is None:
        return proposed
    free = {e.number: e for e in previous.elements}

    def match(element: Element, key) -> int | None:
        for number, old in free.items():
            if key(old) == key(element):
                return number
        return None

    kept: dict[int, int] = {}  # position in `proposed` -> number kept
    for key in (lambda e: " ".join(e.text.casefold().split()), lambda e: e.spans):
        for position, element in enumerate(proposed.elements):
            if position in kept:
                continue
            number = match(element, key)
            if number is not None:
                kept[position] = number
                del free[number]
    following = previous.numbers_given() + 1
    elements = []
    for position, element in enumerate(proposed.elements):
        number = kept.get(position)
        if number is None:
            number, following = following, following + 1
        elements.append(Element(number, element.text, element.spans))
    return ElementSet(
        proposed.requirement_id,
        proposed.statement_sha256,
        tuple(elements),
        status=proposed.status,
        proposed_by=proposed.proposed_by,
        reviewed_by=proposed.reviewed_by,
        retired=tuple(sorted(set(previous.retired) | set(free))),
        next_number=following,
    )


def load_store(path: Path) -> ElementStore:
    store = parse_store(Path(path).read_text(encoding="utf-8"), source=path)
    store.path = Path(path)
    return store


def dump_store(store: ElementStore) -> str:
    statements = {}
    for rid, entry in store.sets.items():
        row: dict = {
            "statement_sha256": entry.statement_sha256,
            "status": entry.status,
            "proposed_by": entry.proposed_by,
        }
        if entry.reviewed_by is not None:
            row["reviewed_by"] = entry.reviewed_by
        row["elements"] = [
            {"number": e.number, "text": e.text, "spans": list(e.spans)} for e in entry.elements
        ]
        if entry.retired:
            row["retired"] = list(entry.retired)
        row["next"] = entry.numbers_given() + 1
        statements[rid] = row
    body = yaml.safe_dump(
        {"framework": store.framework, "statements": statements},
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
    return HEADER + body


@dataclass
class AttachReport:
    attached: list[str] = field(default_factory=list)
    #: Sets whose statement has changed since they were written.
    stale: list[str] = field(default_factory=list)
    #: Sets still awaiting a person's decision.
    unreviewed: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    #: Sets naming no statement among the controls given.
    unknown: list[str] = field(default_factory=list)


def _plan(controls, store: ElementStore):
    """What `attach` would assign from `store`: `(ready, report, refused)`, with
    nothing assigned yet."""
    from policyforge.frameworks.levels import normalize_framework

    want = normalize_framework(store.framework)
    report = AttachReport()
    seen: set[str] = set()
    refused: list[str] = []
    ready: list[tuple[Requirement, tuple[Element, ...]]] = []
    for control in controls:
        if normalize_framework(control.framework) != want:
            continue
        for requirement in control.requirements:
            entry = store.sets.get(requirement.requirement_id)
            if entry is None:
                continue
            seen.add(requirement.requirement_id)
            if entry.statement_sha256 != statement_sha256(requirement.statement):
                report.stale.append(requirement.requirement_id)
            elif entry.status == PROPOSED:
                report.unreviewed.append(requirement.requirement_id)
            elif entry.status == REJECTED:
                report.rejected.append(requirement.requirement_id)
            else:
                verdict = guard(requirement.statement, entry.elements)
                if verdict.refused:
                    refused.append(f"{requirement.requirement_id}: {'; '.join(verdict.reasons())}")
                    continue
                ready.append((requirement, entry.elements))
                report.attached.append(requirement.requirement_id)
    report.unknown = sorted(set(store.sets) - seen)
    return ready, report, refused


def _refusal(store: ElementStore, refused: list[str]) -> ElementsError:
    where = store.path or "the elements file"
    return ElementsError(
        f"{where}: {len(refused)} accepted set(s) fail the guard, so none is used. "
        "Review them again (`policyforge elements review`):\n  " + "\n  ".join(refused)
    )


def attach(controls, store: ElementStore) -> AttachReport:
    """Fill `Requirement.elements` on `controls` from `store`'s accepted sets
    whose statement is unchanged, and report the rest.

    Only the framework the store names is read. An accepted set the guard
    refuses fails the whole call (`ElementsError`), naming each: the file was
    changed after review, and a consumer must not draw from it."""
    return attach_stores(controls, [store])[0]


def load_stores(directory: Path = DEFAULT_ELEMENTS_DIR) -> list[ElementStore]:
    """Every breakdown in `directory`, `.yaml` and `.yml` alike, in name order, as
    `crosswalk.overlay.load_overlays` reads the overlays: a missing directory is
    none, and two files for one framework are refused rather than read in name
    order, where the later would quietly replace the earlier's sets."""
    from policyforge.frameworks.levels import normalize_framework

    directory = Path(directory)
    if not directory.is_dir():
        return []
    paths = sorted(p for p in directory.iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())
    stores = [load_store(p) for p in paths]
    first: dict[str, ElementStore] = {}
    for store in stores:
        key = normalize_framework(store.framework)
        if key in first:
            raise ElementsError(
                f"{first[key].path} and {store.path} both break down {store.framework!r}. "
                "Keep one file per framework."
            )
        first[key] = store
    return stores


def attach_stores(controls, stores) -> list[AttachReport]:
    """`attach` for each of `stores`, one report each, in order. All or nothing:
    an accepted set the guard refuses in any store fails the call, naming each,
    before a statement is given elements from any store."""
    plans = [_plan(controls, store) for store in stores]
    failed = [
        _refusal(store, refused)
        for store, (_, _, refused) in zip(stores, plans, strict=True)
        if refused
    ]
    if failed:
        raise ElementsError("\n".join(str(e) for e in failed))
    for ready, _, _ in plans:
        for requirement, elements in ready:
            requirement.elements = elements
    return [report for _, report, _ in plans]


def attach_configured(controls, directory: Path = DEFAULT_ELEMENTS_DIR) -> list[AttachReport]:
    """Give `controls` the accepted elements of every breakdown in `directory`
    (`config/elements/`): what the commands that read a catalog call, so a
    consumer sees a statement's elements without asking for them. No file is
    no change: a catalog with no breakdown has no elements."""
    return attach_stores(controls, load_stores(directory))


def label(requirement_id: str, number: int) -> str:
    """An element's label, as a Standard cites it and `check` names it
    (983/15402): the statement's id as the catalog writes it, then ` #` and our
    number, `01.a Level 1 #2`. `#` is no catalog's numbering, so the label is
    never read as the framework's, and a citation of it reads as its
    statement's id with the qualifier `#2` (`topics.satisfies.read_citation`),
    so it cites the statement too."""
    return f"{requirement_id} #{number}"


def set_digest(elements) -> str:
    """The sha256 of a set's elements in order, each its number, text and
    spans: what a synthesis records for a statement it was asked to address by
    element (`SYNTHESIS_KEY`), and what `check` compares with the set in use
    now. A number is the label a Standard cites, so a renumbering changes it."""
    from policyforge.content.inputs import digest

    return digest([{"number": e.number, "text": e.text, "spans": list(e.spans)} for e in elements])


#: The synthesis front-matter key `check` reads to grade an uncited element:
#: `{catalog key: {requirement id: set_digest}}`, the sets the synthesis was
#: asked to address by element. A Standard whose synthesis records the set in
#: use gets an uncited element as an error; one whose synthesis records no
#: digest for it, or another one, gets a warning until it is synthesized again
#: (983/15402). `synthesize` writes it (`synthesis_record`) for the sets its
#: prompt listed; a synthesis made before then records none.
SYNTHESIS_KEY = "elements"


def synthesis_record(controls) -> dict[str, dict[str, str]]:
    """`{catalog key: {requirement id: set_digest}}` for each requirement of
    `controls` with elements: what a synthesis whose prompt listed them
    records under `SYNTHESIS_KEY`. Empty when none has any."""
    from policyforge.frameworks.levels import normalize_framework

    record: dict[str, dict[str, str]] = {}
    for control in controls:
        for requirement in control.requirements:
            if requirement.elements:
                record.setdefault(normalize_framework(control.framework), {})[
                    requirement.requirement_id
                ] = set_digest(requirement.elements)
    return record


@dataclass
class InUse:
    #: The catalog keys (`normalize_framework`) a breakdown file names.
    frameworks: frozenset[str] = frozenset()
    #: `{(catalog key, requirement id): elements}` for each statement with an
    #: accepted, unchanged set that passes the guard.
    sets: dict[tuple[str, str], tuple[Element, ...]] = field(default_factory=dict)
    #: `{(catalog key, requirement id): numbers}` withdrawn from each set in
    #: `sets` (`ElementSet.retired`), for the warning that names a cited one.
    retired: dict[tuple[str, str], tuple[int, ...]] = field(default_factory=dict)


def configured_elements(
    config: dict | None = None, directory: Path = DEFAULT_ELEMENTS_DIR
) -> InUse:
    """The accepted elements of every breakdown in `directory`, over every
    catalog on disk (`frameworks.registry.controls_on_disk`), for `check`.
    With no breakdown file nothing is read and nothing is in use, so a project
    with none is checked as before. A set the guard refuses raises
    `ElementsError`, as `attach_configured` does."""
    from policyforge.frameworks.levels import normalize_framework
    from policyforge.frameworks.registry import config_or_defaults, controls_on_disk

    stores = load_stores(directory)
    if not stores:
        return InUse()
    named = {normalize_framework(store.framework) for store in stores}
    if config is None:
        config = config_or_defaults("catalogs were read for their elements")
    controls = [c for c in controls_on_disk(config) if normalize_framework(c.framework) in named]
    attach_stores(controls, stores)
    sets = {
        (normalize_framework(c.framework), r.requirement_id): r.elements
        for c in controls
        for r in c.requirements
        if r.elements
    }
    retired = {
        (normalize_framework(store.framework), rid): entry.retired
        for store in stores
        for rid, entry in store.sets.items()
        if entry.retired and (normalize_framework(store.framework), rid) in sets
    }
    return InUse(frozenset(named), sets, retired)
