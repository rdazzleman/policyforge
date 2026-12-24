"""Repair a Standard's Playbook sentences, or refuse to hand it back (#301).

A Standard for an AI topic carries one "NIST suggests ..." sentence per Core
subcategory its topic anchors, citing the Playbook actions it summarizes.
Measured on production models (#301), a first draft can fail that in two
ways a reader cannot see without the check: a sentence the Playbook gate
refuses (sonnet paraphrased NIST's "will need to be ... decommissioned" as
"must be decommissioned"), and a subcategory with no sentence at all (glm
left out Map 5.1). **80's ruling: regenerate what fails, with bounded
retries, and if it still fails, refuse loudly rather than write a document
that `policyforge check` will reject.**

**Generic over the gate.** A problem is whatever the gate reports --
`deontic.playbook_obligations` and `deontic.playbook_tagged_headings` -- plus
a subcategory with no sentence or the wrong action count. Nothing here
re-implements a gate rule, so a rule added to the gate (#337, #340, #341)
becomes something this repairs without a change here.

**What it changes, and what it cannot.** The unit is the sentence (80's
ruling on 900). A failing sentence on a line of the subcategory's own
Playbook text is replaced with the line; one sharing its line with anything
else (the organization's "must" beside it) is replaced where it stands,
with the subcategory's own sentences beside it (quoted action text, a
non-binding Playbook-only sentence) folded into it, and the organization's
sentences on the line keep their bytes (80's ruling at 900/12613). In place, a failing
sentence must be whole on its line, cite that subcategory alone, in a tag
on the line, and its removal must leave every requirement; a sentence that
runs onto the next line is never attempted. Anything else is left and
reported. A missing sentence is
appended under one closing section, not placed beside related text. A
Playbook tag on a heading is removed from the heading without a model call,
since the rule is simply that headings carry none. Every other line of the
draft is returned byte-for-byte, except the failing lines a subcategory's
repair removes (below).

**One framed sentence per subcategory** (80's ruling on 892). The unit is
a cited subcategory and the lines of it the gate fails; the Standard keeps
one framed sentence for it and none of those lines. If the subcategory
still has a passing framed sentence once its failing lines are gone (a
lead-in above bullets that quote NIST's actions as imperatives, qwen's
Inventory shape), the lines are removed and no request is sent. If not,
its first problem is redrafted and its other failing lines removed, or,
on a line holding more, their failing sentences. Several failing sentences
for one subcategory on one line become one framed sentence. A line goes,
or is rewritten whole, only when it cites that subcategory alone, every
sentence starting on it ends on it, and every sentence on it is the
subcategory's own Playbook text: its failing sentence, a sentence citing
only the Playbook that does not bind, or words quoted verbatim from one of
its actions (qwen quotes an action's first sentences ahead of the tagged
one). Any other sentence, the organization's own, keeps the line, and the
removals taken together leave every requirement (a sentence that binds or
cites another source) as many times as the draft holds it. A line that is
not a Playbook problem stays, and conservation still guards every cited
obligation. The refusal says, per problem, how many requests ran or why
none did.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

#: Tries per failing subcategory, the first included. Bounded so a model
#: that cannot write the sentence costs a known number of calls.
REPAIR_ATTEMPTS = 3
#: One sentence, never a document. Room for a reasoning model to think
#: before answering; a reply that needs more is not a sentence.
REPAIR_TOKENS = 2048
#: Where appended sentences go, when a subcategory had none.
MISSING_SECTION = "## NIST AI RMF Playbook suggestions"
#: How the refusal begins a problem's note when no request was sent for it.
_SKIPPED = "not attempted: "

_PLAYBOOK_PART = re.compile(r"NIST AI RMF Playbook ([A-Za-z]+ \d+\.\d+) Action (\d+)")
_AMONG = re.compile(r"among its (\d+) actions? for ([A-Za-z]+ \d+\.\d+)")
_TAG = re.compile(r"\[[^\[\]]*\]")


class PlaybookRepairFailed(ValueError):
    """The Standard still fails its Playbook check after bounded repair.

    **The message says what was tried, per problem, from the run** (889): it
    said "after 3 attempt(s) each" when every problem had been skipped and no
    request sent. `notes` runs beside `problems`; `requests` is the number of
    repair requests that were actually sent.
    """

    def __init__(
        self,
        problems: list[PlaybookProblem],
        notes: list[str] | None = None,
        requests: int = 0,
    ):
        self.problems = problems
        notes = list(notes or [])
        self.notes = notes + [""] * (len(problems) - len(notes))
        self.requests = requests
        lines = "\n".join(
            f"  - {p.describe()}" + (f" [{note}]" if note else "")
            for p, note in zip(problems, self.notes, strict=False)
        )
        super().__init__(
            f"Refusing to write this Standard: {len(problems)} Playbook problem(s) remain; "
            f"{requests} repair request(s) sent.\n{lines}\n"
            "  `policyforge check` would reject it. Regenerate, or draft with a model "
            "that writes these sentences as NIST's suggestions."
        )


@dataclass(frozen=True)
class PlaybookProblem:
    kind: str  # "obligation", "heading", "missing", "count", "lost"
    subcategory: str
    line: int | None = None
    text: str = ""

    def describe(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return {
            "obligation": f"{where}{self.subcategory}: not framed as NIST's -- {self.text[:90]}",
            "heading": f"{where}a heading carries a Playbook tag",
            "missing": f"{self.subcategory}: no Playbook sentence",
            "count": f"{where}{self.subcategory}: {self.text}",
            "lost": f"{where}the repair would remove a cited obligation -- {self.text[:90]}",
        }[self.kind]


def _actions_cited(texts: list[str]) -> set[tuple[str, str]]:
    """(subcategory, action) for every Playbook action `texts` cite: each tag
    read through the gate's own splitter (`deontic.playbook_references`), so
    a comma list's later ids count here as `check` counts them (ba on PR
    893), plus any written out in full outside a tag."""
    from policyforge.content.deontic import playbook_references

    refs = [r for text in texts for tag in _TAG.findall(text) for r in playbook_references(tag)]
    return {(m.group(1), m.group(2)) for t in [*texts, *refs] for m in _PLAYBOOK_PART.finditer(t)}


def _subcategories_cited(parts: list[str]) -> set[str]:
    # Every match, not the first: a merged tag, or a whole line, can name
    # several subcategories, and reading only the first made a line mixing
    # two look safe to replace (caught by the mixed-line test).
    return {sub for sub, _ in _actions_cited(parts)}


def playbook_problems(
    document: str, entries: list[dict], org_actors: tuple[str, ...] = ()
) -> list[PlaybookProblem]:
    """Everything wrong with `document`'s Playbook sentences, for `entries`
    (the `TopicContext.playbook` block it was drafted from)."""
    from policyforge.content import deontic

    problems: list[PlaybookProblem] = []
    for line, text in deontic.playbook_tagged_headings(document):
        problems.append(PlaybookProblem("heading", "", line, text))
    for statement in deontic.playbook_obligations(document, org_actors):
        subs = _subcategories_cited(list(statement.citations)) or {""}
        for sub in sorted(subs):
            problems.append(PlaybookProblem("obligation", sub, statement.line, statement.text))

    expected = {e["subcategory"]: len(e["actions"]) for e in entries}
    seen: dict[str, int] = {}
    for statement in deontic.analyze(document):
        if not statement.cites_the_playbook:
            continue
        for sub in _subcategories_cited(list(statement.citations)):
            seen.setdefault(sub, statement.line)
        for count, sub in _AMONG.findall(statement.text):
            if sub in expected and int(count) != expected[sub]:
                problems.append(
                    PlaybookProblem(
                        "count",
                        sub,
                        statement.line,
                        f"says {count} actions, NIST lists {expected[sub]}",
                    )
                )
    for sub in expected:
        if sub not in seen:
            problems.append(PlaybookProblem("missing", sub))
    return problems


def _entry(entries: list[dict], sub: str) -> dict | None:
    return next((e for e in entries if e["subcategory"] == sub), None)


def _acceptable(candidate: str, entry: dict, org_actors: tuple[str, ...]) -> bool:
    """The candidate is one line, passes the gate, cites only this
    subcategory's real actions, and states NIST's count."""
    from policyforge.content import deontic

    if not candidate or "\n" in candidate.strip():
        return False
    text = candidate.strip() + "\n"
    if deontic.playbook_obligations(text, org_actors) or deontic.playbook_tagged_headings(text):
        return False
    ids = {a["id"] for a in entry["actions"]}
    cited = {f"{sub} Action {n}" for sub, n in _actions_cited([text])}
    if not cited or not cited <= ids:
        return False
    return any(
        sub == entry["subcategory"] and int(n) == len(entry["actions"])
        for n, sub in _AMONG.findall(text)
    )


def _draft_sentence(provider, entry: dict, failed: str) -> str:
    from policyforge.generate.policy_writer import (
        PLAYBOOK_MERGED_TAG_EXAMPLE,
        PLAYBOOK_SENTENCE_FORM,
        TopicContext,
        _render_playbook,
    )
    from policyforge.llm import effort

    block = _render_playbook(TopicContext(playbook=[entry]))
    system = (
        "Write exactly ONE sentence, on one line, and nothing else: no heading, "
        "no list marker, no commentary. It presents NIST's voluntary suggestions "
        f'in this form: "{PLAYBOOK_SENTENCE_FORM}", with N the number of actions '
        "given. NIST is the subject. Restate only what the cited actions say, in "
        'NIST\'s words where you can; never "must", "shall", "will", "is required '
        'to" or any obligation, and never the organization as the one acting. '
        "Cite every action you draw on with its tag; several may share one tag, "
        f"separated by |, but every part names the framework in full: "
        f"{PLAYBOOK_MERGED_TAG_EXAMPLE}."
    )
    prompt = f"{block}\n\n" + (
        f"This sentence was refused, so do not repeat its wording:\n{failed}\n\n" if failed else ""
    )
    prompt += "Write the one sentence."
    response = effort.call(
        provider, system=system, prompt=prompt, temperature=0.2, max_tokens=REPAIR_TOKENS
    )
    return (getattr(response, "text", "") or "").strip()


#: A line's indentation and list marker (`- `, `* `, `1. `), kept on repair.
_MARKER_RE = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?")
# A line that starts a block of its own, so no sentence runs on into it: a
# list item, a heading, a quote, a table row, or a blank line.
_SOURCE_LABEL = re.compile(r"^\s*sources?:", re.IGNORECASE)
_BLOCK_START = re.compile(r"[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]|#|>|\||$)")


def _words(text: str) -> str:
    """Text as compared for "is this the whole line": no citation tags, no
    markdown emphasis or backticks, no list marker, whitespace collapsed."""
    text = _TAG.sub(" ", text)
    text = re.sub(r"\*\*|__|\*|`", "", text)
    return " ".join(_MARKER_RE.sub("", text.strip()).split())


def _requirements(document: str, flagged: set[str]) -> Counter[str]:
    """The words of every sentence in `document` a removal must not take, by
    how many times the draft holds each: one that binds (an organizational
    "must", tagged or not) or cites a source other than the Playbook. A
    flagged Playbook problem is not one."""
    from policyforge.content import deontic

    return Counter(
        _words(s.text)
        for s in deontic.analyze(document)
        if (s.binds or (s.cited and not s.cites_only_the_playbook))
        and _words(s.text) not in flagged
    )


def _without(document: str, removed: set[int]) -> str:
    return "\n".join(line for i, line in enumerate(document.split("\n")) if i not in removed)


def _spans(line: str) -> list[tuple[int, int]]:
    """Where each sentence on `line` starts and ends, divided as `analyze`
    divides them: a citation opening a piece goes with the sentence before
    it, where the full stop left it ("... to the workforce. [NIST AI RMF
    Playbook Govern 1.1]"), with any punctuation right after it. The line's
    indentation and list marker are no sentence's."""
    from policyforge.content import deontic

    marker = _MARKER_RE.match(line).end()
    spans: list[list[int]] = []
    for offset, piece in deontic._sentences(line[marker:]):
        begin = marker + offset + len(piece) - len(piece.lstrip())
        end = marker + offset + len(piece.rstrip())
        while spans and (tag := deontic._CITATION_RE.match(line, begin, end)):
            begin = tag.end()
            while begin < end and line[begin] in ".;:|":
                begin += 1
            spans[-1][1] = begin
            while begin < end and line[begin] in " \t.;:|":
                begin += 1
        if begin < end:
            spans.append([begin, end])
    return [(begin, end) for begin, end in spans]


def _said(text: str) -> str:
    """`_words` without its punctuation, so a sentence read off a line and
    the same sentence as `analyze` states it compare equal: `analyze` leaves
    a peeled citation's full stop behind it, and strips what follows."""
    return " ".join(re.sub(r"[.;:|]", " ", _words(text)).split())


def _flagged_on(document: str, problems: list[PlaybookProblem], number: int, sub: str) -> set[str]:
    """`_said` of each of `sub`'s failing sentences that starts on line
    `number`. A wrong count's problem names the count, not the sentence, so
    that sentence is read off the line."""
    from policyforge.content import deontic

    mine = [p for p in problems if p.line == number and p.subcategory == sub]
    found = {_said(p.text) for p in mine if p.kind == "obligation"}
    if any(p.kind == "count" for p in mine):
        found |= {
            _said(s.text)
            for s in deontic.analyze(document)
            if s.line == number and any(cited == sub for _, cited in _AMONG.findall(s.text))
        }
    return found


def _in_place(
    lines: list[str],
    index: int,
    flagged: set[str],
    sub: str,
    own: set[str],
    actions: list[str],
) -> tuple[list[tuple[int, int]], str | None]:
    """Where on line `index` the failing sentences `flagged` are, with the
    subcategory's other own sentences there, to be rewritten or removed with
    the organization's sentences left as they are (80's ruling on 900: the
    Playbook rule's unit is the sentence), or why they can't be:

    - each failing one is whole on the line ("a sentence runs onto the next
      line" when the line's last sentence goes on below);
    - each failing one cites only `sub`, in a tag of its own on the line;
    - none is the line's last sentence while the next line holds only
      citations, which `analyze` credits to whatever sentence ends the line.

    Own, as for a whole line (80's rulings on 892 and 900/12613): a sentence
    citing only `sub`'s Playbook that does not bind (`own`, by `_said`), or
    words found verbatim, case aside, in one of `actions`. They go only with
    a failing sentence on the same line: NIST's words left untagged beside
    the organization's would read as its own.
    """
    from policyforge.content import deontic

    line = lines[index]
    spans = _spans(line)
    said = [_said(line[begin:end]) for begin, end in spans]
    found = [span for span, s in zip(spans, said, strict=True) if s in flagged]
    for text in sorted(flagged - set(said)):
        if said and text.startswith(said[-1] + " "):
            return [], "a sentence runs onto the next line"
        return [], "the sentence is not whole on its line"
    if not found:
        return [], None
    for begin, end in found:
        parts = [
            part
            for tag in deontic._CITATION_RE.findall(line[begin:end])
            for part in deontic._parts(tag)
        ]
        if not parts or not all(deontic._is_playbook(part) for part in parts):
            return [], "the sentence's citation is not on its line"
        if _subcategories_cited([line[begin:end]]) - {sub}:
            return [], "the sentence mixes subcategories"
    for span, s in zip(spans, said, strict=True):
        words = _words(line[span[0] : span[1]]).lower()
        if span not in found and (s in own or any(words in action for action in actions)):
            found.append(span)
    found.sort()
    if found[-1] == spans[-1] and index + 1 < len(lines) and _only_citations(lines[index + 1]):
        return [], "the line's citations continue on the next line"
    return found, None


def _rewrite(line: str, spans: list[tuple[int, int]], sentence: str) -> str:
    """`line` with the first of `spans` replaced by `sentence` (removed when
    it is empty) and the others removed, each removal taking the space that
    divided it from its neighbor. Every other byte of the line is kept."""
    marker = _MARKER_RE.match(line).end()
    out = line
    for i, (begin, end) in reversed(list(enumerate(sorted(spans)))):
        if i == 0 and sentence:
            out = out[:begin] + sentence + out[end:]
            continue
        if begin > marker:
            while begin > marker and out[begin - 1] in " \t":
                begin -= 1
        else:
            while end < len(out) and out[end] in " \t":
                end += 1
        out = out[:begin] + out[end:]
    return out


def _edited(document: str, edits: dict[int, str]) -> str:
    """`document` with the lines in `edits` (by index) as they now read."""
    lines = document.split("\n")
    for index, line in edits.items():
        lines[index] = line
    return "\n".join(lines)


def _sentences_in_place(
    document: str,
    problems: list[PlaybookProblem],
    index: int,
    entry: dict,
    requirements: Counter[str],
    removed: set[int],
) -> tuple[list[tuple[int, int]], str | None]:
    """`_in_place` for `entry`'s failing sentences on line `index`, and,
    with them and its own sentences there gone and the lines `removed`
    going, every requirement still held. A sentence put in their place
    takes nothing away, so this is known before any request is sent."""
    from policyforge.content import deontic

    sub = entry["subcategory"]
    lines = document.split("\n")
    flagged = _flagged_on(document, problems, index + 1, sub)
    own = {
        _said(s.text)
        for s in deontic.analyze(document)
        if s.line == index + 1
        and s.cites_only_the_playbook
        and not s.binds
        and _subcategories_cited([s.text, *s.citations]) <= {sub}
    }
    actions = [" ".join(a["text"].split()).lower() for a in entry["actions"]]
    spans, why = _in_place(lines, index, flagged, sub, own, actions)
    if not spans:
        return [], why
    rest = _rewrite(lines[index], spans, "")
    if not rest[_MARKER_RE.match(rest).end() :].strip():
        return [], None  # the line is all theirs: the line's own reason stands
    if not _holds_requirements(_without(_edited(document, {index: rest}), removed), requirements):
        return [], "the line carries a requirement"
    return spans, None


def _holds_requirements(after: str, requirements: Counter[str]) -> bool:
    """Whether `after` holds every one of `requirements` as many times."""
    from policyforge.content import deontic

    held = Counter(_words(s.text) for s in deontic.analyze(after))
    return all(held[words] >= n for words, n in requirements.items())


def _keeps_requirements(document: str, removed: set[int], requirements: Counter[str]) -> bool:
    """Whether taking the lines `removed` out of `document` (or rewriting
    them, which takes out what they held) leaves every one of
    `requirements` as many times as the draft holds it.

    **Replacing a line replaces everything on it** (1d on #359): with a
    Playbook sentence and "The owner must review access quarterly [NIST
    800-53 AC-2]." on one line, a line-level repair deleted the AC-2
    requirement and returned success. Read by `analyze` on both sides, so a
    sentence running on from the line before counts. **Checked on the union
    of the removals, with counts** (1d on PR 894): line by line, against a
    set, the same "must" on two removed bullets let each removal see the
    other copy, and both went.
    """
    return _holds_requirements(_without(document, removed), requirements)


def _why_kept(
    document: str,
    index: int,
    entry: dict,
    problems: list[PlaybookProblem],
    requirements: Counter[str],
    removed: set[int],
) -> str | None:
    """Why line `index` may not be removed or rewritten whole, with the lines
    `removed` already going; None when it may. A line that may not can still
    have its failing sentences repaired in place (`_sentences_in_place`, 80's
    ruling on 900). Only the subcategory's own
    Playbook text goes with a line (80's ruling on 892):

    - it cites `entry`'s subcategory alone;
    - every sentence that starts on it ends on it, or a rewrite would leave
      the rest of that sentence behind. Only a line that continues the
      block counts as the rest (`_BLOCK_START`): `analyze` reads a sentence
      on across a citation-only line into the next bullet, and the next
      bullet is its own;
    - every sentence on it is the subcategory's own: a failing Playbook
      sentence on that line, a sentence citing only the Playbook that does
      not bind, or words found verbatim (case aside) in one of `entry`'s
      actions, as qwen quotes an action's first sentences ahead of the tagged
      one. Anything else ("The CISO is responsible for ...", "Inventory
      records are kept in ServiceNow.") is the organization's, and keeps the
      line (1d and ba on PR 894);
    - taken out with `removed`, it leaves every requirement
      (`_keeps_requirements`).
    """
    from policyforge.content import deontic

    sub = entry["subcategory"]
    lines = document.split("\n")
    line = lines[index]
    if _subcategories_cited([line]) - {sub}:
        return "the line mixes subcategories"
    words = _words(line)
    starting = [s for s in deontic.analyze(document) if s.line == index + 1]
    after = index + 1
    if after < len(lines) and _only_citations(lines[after]):
        after += 1
    continues = after < len(lines) and not _BLOCK_START.match(lines[after])
    if continues and any(_words(s.text) not in words for s in starting):
        return "a sentence runs onto the next line"
    own = {_words(s.text) for s in starting if s.cites_only_the_playbook and not s.binds}
    own |= {_words(p.text) for p in problems if p.line == index + 1 and p.subcategory == sub}
    actions = [" ".join(a["text"].split()).lower() for a in entry["actions"]]
    for _, piece in deontic._sentences(words):
        piece = " ".join(piece.split())
        # A statement of its own may run on into the citation line below,
        # which goes with this one ("Document item 0. Source:").
        mine = any(o == piece or o.startswith(piece + " ") for o in own)
        if not mine and not any(piece.lower() in action for action in actions):
            return "the line carries another sentence"
    if not _keeps_requirements(document, removed | {index}, requirements):
        return "the line carries a requirement"
    return None


def _lost_obligations(before: str, after: str, *, flagged: set[str]) -> list[PlaybookProblem]:
    """**Conservation** (80's ruling on #359): every cited obligation in the
    draft that the gate did not flag is still in the repaired Standard.

    A repair may replace only the failing sentence's own text. The isolation
    check in `repair_standard` is meant to guarantee that; this checks the
    result, so a repair path added later cannot delete a requirement and
    report success either. The unit is a statement's words (citations, list
    markers and emphasis set aside), read by `analyze` on both sides.

    **The exemption is the flagged STATEMENT, by its words, never its line.**
    Keyed by line, it exempted exactly 1d's case: the 800-53 obligation
    sharing the flagged sentence's line went unchecked (caught by the
    conservation test with isolation switched off).
    """
    from policyforge.content import deontic

    kept = {_words(s.text) for s in deontic.analyze(after)}
    return [
        PlaybookProblem("lost", "", s.line, s.text)
        for s in deontic.analyze(before)
        if s.cited and s.binds and _words(s.text) not in flagged and _words(s.text) not in kept
    ]


def _only_citations(line: str) -> bool:
    """Whether `line` holds tags and nothing else, in the forms qwen writes
    them on the line below a bullet: bare, in backticks, or after a
    "**Source:**" label."""
    rest = _SOURCE_LABEL.sub("", re.sub(r"[`*]", "", _TAG.sub("", line)))
    return bool(_TAG.search(line)) and not rest.strip(" \t.;:|")


def _has_framed_sentence(document: str, sub: str, org_actors: tuple[str, ...]) -> bool:
    """Whether `document` holds a sentence framed as NIST's that cites
    `sub`: the one sentence the subcategory keeps (80's ruling on 892)."""
    from policyforge.content import deontic

    return any(
        sub in _subcategories_cited([s.text, *s.citations])
        and deontic.framed_as_nists(s.text, s.citations, org_actors)
        for s in deontic.analyze(document)
    )


def _own_citation_line(lines: list[str], index: int, going: set[int]) -> bool:
    """Whether the line below `index` holds only citations and serves that
    line alone, so it goes with it. A "**Source:**" line under two bullets
    cites both (qwen's Governance draw 1 after 889): when the nearest line
    above `index` not already `going` is text with no tag of its own, it may
    lean on the same citation line, which then stays."""
    if not (index + 1 < len(lines) and _only_citations(lines[index + 1])):
        return False
    above = index - 1
    while above in going:
        above -= 1
    if above < 0:
        return True
    line = lines[above]
    return not line.strip() or line.lstrip().startswith("#") or bool(_TAG.search(line))


def _strip_playbook_tags(heading: str) -> str:
    def keep(match: re.Match) -> str:
        parts = [p.strip() for p in match.group(0)[1:-1].split("|")]
        kept = [p for p in parts if not p.startswith("NIST AI RMF Playbook")]
        return f"[{' | '.join(kept)}]" if kept else ""

    return re.sub(r"\s{2,}", " ", _TAG.sub(keep, heading)).rstrip()


def _failing_lines(
    document: str,
    problems: list[PlaybookProblem],
    entry: dict,
    requirements: Counter[str],
    kept: dict[int, str],
    edits: dict[int, str],
    *,
    removed: set[int],
    skip: int | None = None,
) -> set[int]:
    """The indices of `entry`'s subcategory's failing lines that can go (80's
    ruling on 892): each asserted what NIST withheld. A line goes when
    `_why_kept` finds nothing, read with `removed` and the lines already
    taken here going too. When it finds something, the failing sentences go
    from the line instead and the rest of it stays (80's ruling on 900),
    the line as it then reads put in `edits` by index; when they can't,
    the line is left, why recorded in `kept` by its line number. A following
    line of only citations goes with a removed line. `skip` is a line number
    left out, the one a repair rewrites."""
    sub = entry["subcategory"]
    lines = document.split("\n")
    out: set[int] = set()
    seen: set[int] = set()
    for problem in problems:
        if (
            problem.subcategory != sub
            or problem.kind not in {"obligation", "count"}
            or not problem.line
            or problem.line == skip
            or problem.line in seen
            or problem.line - 1 in out
        ):
            continue
        seen.add(problem.line)
        index = problem.line - 1
        current = _edited(document, edits)
        why = _why_kept(current, index, entry, problems, requirements, removed | out)
        if not why:
            out.add(index)
            if _own_citation_line(lines, index, removed | out):
                out.add(index + 1)
            continue
        spans, here = _sentences_in_place(
            current, problems, index, entry, requirements, removed | out
        )
        if not spans:
            kept[problem.line] = here or why
            continue
        edits[index] = _rewrite(current.split("\n")[index], spans, "")
    return out


def repair_standard(
    document: str, entries: list[dict], provider, org_actors: tuple[str, ...] = ()
) -> str:
    """`document` with its Playbook problems repaired, or `PlaybookRepairFailed`."""
    problems = playbook_problems(document, entries, org_actors)
    if not problems:
        return document

    lines = document.split("\n")
    appended: list[str] = []
    unrepaired: list[PlaybookProblem] = []

    for problem in [p for p in problems if p.kind == "heading"]:
        lines[problem.line - 1] = _strip_playbook_tags(lines[problem.line - 1])

    # One repair per subcategory: its first problem. A later failing line for
    # the same subcategory is not redrafted; once the repair is made, it is
    # removed (`_failing_lines`).
    targets: dict[str, PlaybookProblem] = {}
    for problem in problems:
        if problem.kind != "heading":
            targets.setdefault(problem.subcategory, problem)
    # What was done for each target, as the refusal reports it (889).
    outcome: dict[str, str] = {}
    repaired_subs: set[str] = set()
    requests = 0
    # A repaired subcategory's other failing lines (892): the indices removed,
    # and by draft line number why one was left.
    dropped: set[int] = set()
    kept: dict[int, str] = {}
    # Lines whose failing sentences were rewritten or removed in place (80's
    # ruling on 900), by index, as they now read.
    edits: dict[int, str] = {}
    flagged = {_words(p.text) for p in problems if p.kind == "obligation"}
    requirements = _requirements(document, flagged)

    for sub, problem in targets.items():
        entry = _entry(entries, sub)
        if entry is None:
            outcome[sub] = f"{_SKIPPED}no Playbook entry for this subcategory"
            unrepaired.append(problem)
            continue
        # A subcategory that keeps a passing framed sentence once its failing
        # lines are gone (a lead-in above failing bullets) needs no request:
        # the lines go and nothing is drafted (80's ruling on 892). A clean
        # gate is not enough: a line citing the subcategory beside 800-53 is
        # no Playbook problem, so the framed sentence is checked for (ba on
        # PR 894).
        if problem.line:
            trial = dict(edits)
            removable = _failing_lines(
                document, problems, entry, requirements, {}, trial, removed=dropped
            )
            rest = _without(_edited(document, trial), dropped | removable)
            if (
                (removable or trial != edits)
                and _has_framed_sentence(rest, sub, org_actors)
                and not any(
                    p.subcategory == sub for p in playbook_problems(rest, entries, org_actors)
                )
            ):
                outcome[sub] = "removed"
                repaired_subs.add(sub)
                dropped |= removable
                edits = trial
                continue
        index = problem.line - 1 if problem.line else None
        why = None
        spans: list[tuple[int, int]] = []
        if index is not None:
            current = _edited(document, edits)
            why = _why_kept(current, index, entry, problems, requirements, dropped)
            if why:
                # The line holds more than the subcategory's own text: its
                # failing sentences are repaired where they stand instead.
                spans, here = _sentences_in_place(
                    current, problems, index, entry, requirements, dropped
                )
                why = None if spans else (here or why)
        if why:
            outcome[sub] = f"{_SKIPPED}{why}"
            unrepaired.append(problem)
            continue
        # The line as it now reads: an earlier subcategory's failing sentences
        # may already have gone from it in place (1d and ba on PR 904).
        line = edits.get(index, lines[index]) if index is not None else ""
        if spans:
            line = _edited(document, edits).split("\n")[index]
            failed = " ".join(line[begin:end] for begin, end in spans)
        else:
            failed = line.strip()
        sentence = ""
        tries = 0
        for _ in range(REPAIR_ATTEMPTS):
            tries += 1
            requests += 1
            candidate = _draft_sentence(provider, entry, failed)
            if _acceptable(candidate, entry, org_actors):
                sentence = candidate
                break
            failed = candidate or failed
        if not sentence:
            outcome[sub] = f"{tries} repair attempt(s), none passed the check"
            unrepaired.append(problem)
            continue
        outcome[sub] = "repaired"
        repaired_subs.add(sub)
        if index is None:
            appended.append(sentence)
        elif spans:
            # The framed sentence takes the failing one's place; the rest of
            # the line is as drafted.
            edits[index] = _rewrite(_edited(document, edits).split("\n")[index], spans, sentence)
            dropped |= _failing_lines(
                _edited(document, edits),
                problems,
                entry,
                requirements,
                kept,
                edits,
                removed=dropped,
                skip=problem.line,
            )
        else:
            # The line's own indentation and list marker are kept: a list
            # item stays a list item (1d on #359).
            marker = _MARKER_RE.match(line)
            lines[index] = (marker.group(0) if marker else "") + sentence
            # The redraft replaces the line whole, in-place edits included.
            edits.pop(index, None)
            if _own_citation_line(lines, index, dropped):
                lines[index + 1] = ""
            dropped |= _failing_lines(
                _edited(document, edits),
                problems,
                entry,
                requirements,
                kept,
                edits,
                removed=dropped | {index},
                skip=problem.line,
            )

    for index, line in edits.items():
        lines[index] = line
    if appended:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", MISSING_SECTION]
        for sentence in appended:
            lines += ["", sentence]
        lines.append("")
    # Removed lines leave no gap, and the refusal still names the draft's own
    # line numbers: `origin` maps each line of the result back to it.
    drafted = len(document.split("\n"))
    out: list[str] = []
    origin: list[int | None] = []
    for index, line in enumerate(lines):
        if index in dropped:
            continue
        if not line.strip() and out and not out[-1].strip() and index - 1 in dropped:
            continue  # a removed paragraph's second blank line
        out.append(line)
        origin.append(index + 1 if index < drafted else None)
    repaired = "\n".join(out)

    def draft_line(problem: PlaybookProblem) -> PlaybookProblem:
        if not problem.line or problem.line > len(origin) or origin[problem.line - 1] is None:
            return problem
        return replace(problem, line=origin[problem.line - 1])

    def note(problem: PlaybookProblem) -> str:
        target = targets.get(problem.subcategory)
        if target is None:
            return "found after the repair"
        done = outcome[problem.subcategory]
        if done == "removed":
            return "found after the subcategory's failing lines were removed"
        if problem.line in kept and problem.subcategory in repaired_subs:
            where = f"line {target.line}"
            return f"{_SKIPPED}not removed after the repair at {where} ({kept[problem.line]})"
        if problem.line != target.line or problem.subcategory in repaired_subs:
            where = f"line {target.line}" if target.line else MISSING_SECTION
            if done.startswith(_SKIPPED):
                # The one repair was never sent: "tried" would claim a request.
                why = done.removeprefix(_SKIPPED)
                return (
                    f"{_SKIPPED}one repair per subcategory,"
                    f" and {where} was not attempted either ({why})"
                )
            done = "made" if problem.subcategory in repaired_subs else "tried"
            return f"{_SKIPPED}one repair per subcategory, {done} at {where}"
        return done

    remaining = [draft_line(p) for p in playbook_problems(repaired, entries, org_actors)]
    if remaining or unrepaired:
        left = remaining or unrepaired
        raise PlaybookRepairFailed(left, [note(p) for p in left], requests)
    lost = _lost_obligations(document, repaired, flagged=flagged)
    if lost:
        raise PlaybookRepairFailed(lost, requests=requests)
    return repaired
