"""What a published document can be shown against: the assessor's direction.

`addresses` answers "who answers for AC-2". `coverage` answers it in
aggregate. Neither answers the question an assessor actually opens with —
*this document, what does it satisfy?* — and answering it by hand means
reading every citation in the text and following each one through the
crosswalk.

**The evidence is the citations in the document, not the topic's anchors.**
A topic anchor is an intention: somebody wrote down that this team owns
AC-2. A citation in published text is the thing an assessor can be shown. So
a requirement reaches this report only when a document cites it, or cites a
control the crosswalk maps it to, and a requirement the topic anchors while
its documents never mention it is reported apart, under its own heading. That
gap is the most useful line here: it is the difference between what a
program claims and what it has written down.

**Every mapping says where it came from.** A pair from the catalog's own
published crosswalk, a pair the organization reviewed and accepted, and a
pair sitting in an overlay that nobody has looked at yet are three different
strengths of evidence, and an assessor is entitled to tell them apart. The
unreviewed ones are listed and marked rather than hidden: a report that
quietly dropped them would look better than the evidence behind it, which is
the failure this project exists to avoid. Where a pair's relationship is in
`coverage.PARTIAL_RELATIONSHIPS` — `superset` or `intersects` recorded by a
reviewer, or `source-untyped` declared by the catalog's own manifest for a
mapping its source publishes untyped and incomplete (#408) — the control
covers part of the requirement, and it is reported as *in part*, never as
satisfied.

**What counts as a citation here.** The population is
`content/tags.SOURCE_TAG_RE`, shared with `content/check`,
`content/deontic`, `edit/apply` and `frameworks/drift`, so every reader
agrees on what a tag is. It is a shape rather
than a list of framework names: a capitalized name followed by a token
carrying a digit. What it excludes is a bracket with no digit-bearing
identifier — `[Ticketing System]`, `[Assignment: organization-defined ...]`,
`[HIPAA Documentation Review Frequency]` — which are the organizational
placeholders `generate` writes on purpose, not citations.

Deterministic: no model call and no network, like `coverage` and
`addresses`. Requirement identifiers are printed; requirement text and
titles are not, which is the same line the other analyses hold and keeps a
licensed catalog's prose out of a report that gets pasted around.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property

from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework
from policyforge.topics.anchoring import (
    anchor_keys,
    carries,
    enclosing,
    families_for,
    holds_member,
    id_stem,
    item_cited,
    leaf_texts_for,
    listed_items,
    member_readings,
    member_spelling,
    regulatory_families,
    stands_below,
)
from policyforge.topics.coverage import PARTIAL_RELATIONSHIPS

_HEADING_RE = re.compile(r"^#{1,6}\s+(?P<title>.+?)\s*$")

PUBLISHED = "published crosswalk"
REVIEWED = "overlay, reviewed"
UNREVIEWED = "overlay, NOT REVIEWED"

#: Relationships under which the control covers only part of the requirement.
#: `coverage`'s set itself, not a copy of it: the copy here lacked
#: `source-untyped` (#408) and printed NIST's untyped CSF links as satisfied.
PARTIAL = PARTIAL_RELATIONSHIPS

#: A requirement reached through a source's link to a whole 800-53 family
#: (#448): never satisfied, and never a control-level pair.
FAMILY_ROUTE = "family"


@dataclass
class Citation:
    """One requirement named in a document, and where."""

    framework: str
    requirement_id: str
    #: What the tag said after the id, if anything — a baseline ("Moderate,
    #: High"), HIPAA's "Addressable", ARC-AMPE's "AE Mandatory". Kept as
    #: written: it is the framework's own word for how the requirement
    #: applies, and paraphrasing it would be inventing a vocabulary.
    qualifier: str = ""
    sections: list[str] = field(default_factory=list)
    #: How many times this requirement is cited in the document. Distinct
    #: from the row itself, which is one per (framework, id): a control
    #: cited in nine sections is one row and nine occurrences, and the two
    #: answer different questions.
    occurrences: int = 0

    @property
    def key(self) -> tuple[str, str]:
        return (self.framework, self.requirement_id)


@dataclass
class Reached:
    """A requirement reached from a cited control through the crosswalk."""

    framework: str
    requirement_id: str
    via: str
    provenance: str = PUBLISHED
    relationship: str = "unspecified"
    reviewed_by: str = ""
    flags: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    #: `crosswalked` (a control-level pair) or `family` (#448): the source
    #: linked the requirement to a WHOLE 800-53 family, and the document
    #: cites a control in it. `via` is then the family, never a control.
    route: str = "crosswalked"

    @property
    def in_part(self) -> bool:
        # A family link is evidence toward the requirement, never coverage of
        # it (80's ruling on #448), whatever relationship it carries.
        return self.route == FAMILY_ROUTE or self.relationship in PARTIAL

    @property
    def reviewed(self) -> bool:
        return self.provenance == REVIEWED


@dataclass
class DocumentEvidence:
    path: str
    title: str
    tier: str = ""
    topic: str = ""
    cited: list[Citation] = field(default_factory=list)
    reached: list[Reached] = field(default_factory=list)
    #: Anchors of the document's topic that no document of that topic cites.
    anchored_not_cited: list[str] = field(default_factory=list)
    #: Which documents were searched before calling an anchor uncited — the
    #: topic's whole set, or this file alone under `--document`. Printed, so
    #: a topic-level gap is never misread as a file-level one.
    anchored_scope: str = ""
    #: Cited identifiers that match no requirement in any loaded catalog,
    #: deduplicated. `unknown_occurrences` counts every instance.
    unknown: list[str] = field(default_factory=list)
    unknown_occurrences: int = 0

    @property
    def unreviewed(self) -> list[Reached]:
        return [r for r in self.reached if r.provenance == UNREVIEWED]

    @property
    def nist_anchors(self) -> list[str]:
        """The cited NIST ids the crosswalk traversal starts from.

        The crosswalk is NIST-anchored, so a document citing no NIST
        requirement reaches nothing through it however well cited it is.
        Named here because the report has to be able to say that, rather
        than print an empty section a reader will take for an absence of
        coverage.
        """
        return [c.requirement_id for c in self.cited if c.framework == NIST_ANCHOR]

    @property
    def occurrences(self) -> int:
        """Every citation instance in this document, resolved or not.

        The headline denominator. Reported beside the distinct count
        because the two are different questions — "how many citations does
        this document make" against "how many requirements does it name" —
        and a fraction quoted without saying which is not checkable.
        """
        return sum(c.occurrences for c in self.cited) + self.unknown_occurrences

    @property
    def distinct(self) -> int:
        """Unique (framework, requirement id) pairs named in this document."""
        return len(self.cited) + len(self.unknown)


def resolve_framework(written: str, ids=None) -> str:
    """The catalog a citation's framework name points at, or "" if none does.

    Tags abbreviate. The catalogs declare `NIST 800-53`, `HIPAA Security
    Rule` and `ARC-AMPE`, while the convention the synthesis prompt teaches
    by example (`[NIST IA-5 | GovRAMP IA-5]`) writes the short form, and no
    rule anywhere says what the short form of a given name is.

    So an abbreviation resolves when it names exactly one loaded catalog:
    `ARC` reaches `arc-ampe` for the same reason `NIST` reaches `nist`.
    Requiring the declared name would make unknowns of most real tags;
    accepting a prefix that matches two catalogs would silently pick one,
    so an ambiguous one resolves to nothing and is reported. Only at a
    token boundary, so `NIS` is not an abbreviation of anything.

    The uniqueness rule is doing real work rather than being defensive:
    load 800-53 and 800-171 together and a prefix such as `NIST SP` stops
    naming one catalog, which is a citation an assessor genuinely cannot
    follow.

    **`NIST` alone names 800-53** (80's citation form, 5928 on #17, with the
    user: "800-53 ids appear once, under `NIST`"). It is the hub every
    other catalog is crosswalked onto, and the form a Standard's tag now
    writes: `[HITRUST 11.a | NIST IR-1, IR-8 | ARC-AMPE]`. So it resolves
    whatever else is loaded. It never reaches another NIST catalog:
    `[NIST 03.01.01]` names an 800-171 id under 800-53 and stays unknown
    with 800-171 loaded, so adding a catalog still can't turn an unknown
    into evidence.
    """
    index = ids or {}
    name = written.strip().casefold()
    if not name:
        return ""
    if name in index:
        return name
    if name == "nist" and NIST_ANCHOR in index:
        return NIST_ANCHOR
    # `NIST 800-53` and `HIPAA Security Rule` are declared names, which
    # `normalize_framework` maps onto the key the catalogs are filed under.
    narrowed = normalize_framework(written)
    if narrowed in index:
        return narrowed
    matches = {
        k for k in index if k.startswith(name) and not k[len(name) : len(name) + 1].isalnum()
    }
    return matches.pop() if len(matches) == 1 else ""


#: The catalogs a bare `HIPAA` names (80's ruling on #17, comment 6044, built
#: in #420): the Security, Privacy and Breach Notification Rules are one
#: regulation, 45 CFR Part 164, and a section number belongs to exactly one
#: subpart, so `HIPAA 164.502(b)` can't resolve to two catalogs at once.
#: Only the bare name widens: `HIPAA Security Rule 164.502(b)` names the
#: Security Rule and stays unknown. `tests/test_hipaa_anchoring.py` holds the
#: three keys to the shipped catalogs and their id ranges apart.
HIPAA_PART_164 = ("hipaa", "hipaa-privacy", "hipaa-breach")


def named_catalogs(written: str, ids=None) -> list[str]:
    """Every loaded catalog `written` may name: for a bare `HIPAA` the part
    164 catalogs that are loaded, the Security Rule first (whichever of them
    are, so Privacy and Breach Notification alone still answer); otherwise
    the one `resolve_framework` finds. Empty when the name resolves to
    nothing."""
    if written.strip().casefold() == "hipaa":
        loaded = [key for key in HIPAA_PART_164 if key in (ids or {})]
        if loaded:
            return loaded
    catalog = resolve_framework(written, ids)
    return [catalog] if catalog else []


def split_citation(part: str, frameworks: list[str], ids=None, items=None) -> tuple[str, str, str]:
    """One citation's (framework, requirement id, qualifier).

    None of the three can be found by counting words, in either direction.
    Framework names carry spaces — the generator writes `NIST 800-53 IR-1`
    and `HIPAA Security Rule 164.308(a)(6)(i)`, not `NIST IR-1` — so taking
    the first word as the framework leaves `800-53 IR-1` as the identifier.
    Requirement ids carry spaces too: HITRUST builds them as `01.a Level
    1`, so taking the last word fails from the other end. And a tag may end
    in a qualifier, which the synthesis prompt asks for ("Include the
    baseline in the tag when the source control specifies one, e.g.
    `[GovRAMP IA-5 Moderate]`") and whose vocabulary is per-framework and
    open-ended: `IR-4(1) Moderate, High`, `164.310(a)(2)(i) Addressable`,
    `CP-2 AE Mandatory`.

    So neither end is guessed. The framework is split on the names the
    loaded catalogs declare, longest first and only at a word boundary,
    or failing those on a run of words that normalizes to a loaded
    catalog with an id after it (`NIST SP 800-171 03.14.08`);
    then the identifier is the *longest run of words that the catalog
    actually has an id for*, and whatever follows is the qualifier. Asking
    the catalog means there is no vocabulary to keep up to date, and
    HITRUST's `01.a Level 1` resolves whole because the catalog says that
    is one id.

    A citation whose id resolves to nothing is returned entire, with no
    qualifier split off, so it is reported as written rather than as a
    truncation this function invented.

    The id is matched case aside (product's ruling 8424 on #603), and
    returned as written: `ac-2 Moderate` splits as `ac-2` and `Moderate`,
    and `CatalogScope.standing_for` reads `ac-2` as `AC-2`. With `items`
    (`CatalogScope.items`), an item the cited text lists is an id too
    (`topics.anchoring.item_cited`), so `IA-5(f) AE Mandatory` splits as
    `IA-5(f)` and `AE Mandatory`; `IA-5(z) AE Mandatory`, a letter IA-5
    doesn't list, is returned entire.
    """
    lowered = part.casefold()
    # Longest first HERE, not only in `parse_citations`: this docstring says
    # the split is longest-first, and a caller passing names in any other
    # order got the SHORTER one the day a catalog name became a prefix of
    # another -- "NIST AI RMF" of "NIST AI RMF Playbook", whose actions then
    # split as the Core with id "Playbook ..." (#177). Ordering here makes
    # the contract the function's, not every caller's.
    for name in sorted(frameworks, key=len, reverse=True):
        if lowered.startswith(name.casefold()) and part[len(name) : len(name) + 1].isspace():
            framework, rest = name, part[len(name) :].strip()
            break
    else:
        # A name no catalog declares, in a form the normalizer knows: `NIST SP
        # 800-171` for the declared `NIST SP 800-171 Rev 3` (product's ruling
        # 12777 on #911: a tag names the catalog `normalize_framework` keys
        # it to). The normalizer reads past a name -- `NIST SP 800-171
        # 03.14.08` keys to 800-171 too -- so a prefix counts only when its
        # catalog has an id for the words after it, shortest first so the id
        # keeps every word it can. Two words at least: one is the fallback
        # below, which keeps a bare `NIST` 800-53's. A list or range after
        # the name confirms it by its first member and is returned whole, as
        # after a declared name, for `read_citation` to expand (eng5 on PR
        # 914: `NIST SP 800-171 03.14.08, 03.13.08`).
        words = part.split()
        for count in range(2, len(words)):
            name = " ".join(words[:count])
            if normalize_framework(name) not in (ids or {}):
                continue
            rest = " ".join(words[count:])
            found = _leading_id(name, rest, ids, items)
            if found:
                return name, *found
            if _opens_a_list(name, rest, ids, items):
                return name, rest, ""
        framework, _, rest = part.partition(" ")
        rest = rest.strip()

    return framework, *(_leading_id(framework, rest, ids, items) or (rest, ""))


def _leading_id(framework: str, rest: str, ids=None, items=None) -> tuple[str, str] | None:
    """(the longest run of `rest`'s first words that a catalog `framework`
    names has an id or a listed item for, the words after it), or None."""
    words = rest.split()
    known: set[str] = set()
    listed: dict[str, frozenset[str]] = {}
    for catalog in named_catalogs(framework, ids):
        known.update(i.casefold() for i in (ids or {}).get(catalog, ()))
        for i, letters in (items or {}).get(catalog, {}).items():
            listed[i.casefold()] = listed.get(i.casefold(), frozenset()) | letters
    for count in range(len(words), 0, -1):
        candidate = " ".join(words[:count])
        if candidate.casefold() in known or item_cited(listed, candidate.casefold()):
            return candidate, " ".join(words[count:])
    return None


def _opens_a_list(framework: str, rest: str, ids=None, items=None) -> bool:
    """Whether `rest` is a range or comma list whose first member a catalog
    `framework` names has an id for: `03.14.08, 03.13.08`, `AC-2(1), (2)`,
    `SI-4(1)-(3)`. No run of its words is one id, so `_leading_id` can't
    see it; `citation_members` reads the whole."""
    head = member_spelling(rest).split(",")[0].split()
    if not head:
        return False
    named = named_catalogs(framework, ids)
    limit = max((len((ids or {}).get(catalog, ())) for catalog in named), default=0)
    readings = member_readings(head[0], limit)
    first = readings[0][0] if readings else ""
    return bool(first) and _leading_id(framework, first, ids, items) == (first, "")


def citation_members(
    framework: str, text: str, scope: CatalogScope
) -> tuple[list[str], str] | None:
    """(the ids `text` cites, its qualifier), for a range or a comma list
    under one framework, or None (#421, 80's ruling; the comma shorthand
    added by 80 in 6058).

    - A simple range, `164.310(d)(2)(i)-(iv)` or `SI-4(1)-(3)`, is each id
      from one endpoint to the other (`topics.anchoring.member_readings`).
      The separator may be spaced, an en dash or `through`
      (`topics.anchoring.member_spelling`, 80's 6185 and 6197 on PR 437).
    - A comma list, `CP-9(1), (2), (3)`, is each item, a bare `(2)` taking
      the stem of the id before it (`CP-9`); an item may itself be a range,
      `SA-11(1)-(2), (8)-(9)`.
    - **All or nothing:** it resolves only when every member resolves cited
      alone (`scope.standing_for`) **and** the catalog carries it or an id
      beneath it (`topics.anchoring.carries`; 80's 6189 on PR 437). So
      `164.316(b)(2)`, carried through `(b)(2)(i)`-`(iii)`, is a member; an
      invented `164.500(b)(1)(xx)`, which resolves alone as a statement part
      of `164.500`, is not. One member short and it is None, so the
      citation is reported whole.
    - Words after the last item are the qualifier, as `split_citation`
      reads one, unless they hold a member-shaped part (`read_citation`);
      words after any other item mean it isn't a list.

    The ONE place a citation expands into members, called by
    `read_citation`, so `split_citation`'s contract (one id) is unchanged
    for every caller (ag stopped on that, comment 5955 on #421)."""
    items = [item.strip() for item in member_spelling(text).split(",")]
    if any(not item for item in items):
        return None
    tokens: list[str] = []
    qualifier = ""
    for position, item in enumerate(items):
        head, _, tail = item.partition(" ")
        if tail and position != len(items) - 1:
            return None
        qualifier = tail.strip()
        tokens.append(head)
    # No more members than the named catalog has ids: each must be carried,
    # or have an id beneath it, and two members share no id (b5 on PR 437).
    named = named_catalogs(framework, scope.index)
    limit = max((len(scope.index.get(catalog, ())) for catalog in named), default=0)
    if len(tokens) == 1 and member_readings(tokens[0], limit) == [[tokens[0]]]:
        return None  # one plain id: `split_citation`'s, not a list
    readings: list[list[list[str]]] = []
    stem = ""
    for token in tokens:
        if token.startswith("("):
            if not stem:
                return None
            token = stem + token
        options = member_readings(token, limit)
        if not options:
            return None
        readings.append(options)
        stem = id_stem(options[0][0]) or ""
    if not _is_qualifier(framework, qualifier, scope):
        return None  # `CP-9(1)-(3) or (5)`: no qualifier (80's 6197)
    chosen = []
    for options in readings:
        fits = [o for o in options if all(_member(scope, framework, i) for i in o)]
        if not fits:
            return None
        chosen.append(fits[0])
    return [i for option in chosen for i in option], qualifier


def _member(scope: CatalogScope, framework: str, requirement_id: str) -> bool:
    """Whether `requirement_id` can be a range's member (80's 6189 on PR 437)."""
    catalog, standing = scope.standing_for(framework, requirement_id)
    # Spelled as the catalog spells it, so `sa-8(1)-(3)` is carried as
    # `SA-8(1)`-`(3)` (case aside, 8424 on #603).
    spelled = scope._spelled(catalog, requirement_id) if catalog else requirement_id
    return bool(standing) and carries(scope.index.get(catalog, ()), spelled)


#: HHS's markers for a HIPAA implementation specification, written after it:
#: Required and Addressable. A closed convention the source documents, so a
#: qualifier although it looks like a member (80's 6203 on PR 437).
_HIPAA_MARKERS = (" (R)", " (A)")


def _is_qualifier(framework: str, text: str, scope: CatalogScope) -> bool:
    """Whether `text`, after a citation's last member, is its qualifier: it
    holds no member-shaped part (80's 6197), once a HIPAA citation's final
    `(R)` or `(A)` is set aside (6203). `[HIPAA 164.312(a)(2)(iv) (A)]`
    keeps `(A)` as written, as at base; `(B)`, or `(A)` on 800-53, doesn't."""
    if f" {text}".endswith(_HIPAA_MARKERS) and any(
        catalog in HIPAA_PART_164 for catalog in named_catalogs(framework, scope.index)
    ):
        text = text[:-3]
    return not holds_member(text)


def read_citation(part: str, frameworks, scope: CatalogScope) -> tuple[str, str, list[str], str]:
    """One tag part's (framework, id as written, the ids it cites, qualifier).

    `split_citation` reads one id and its qualifier; then (#421):

    - a range or a comma list cites each member (`citation_members`);
    - trailing text that holds another member-shaped part, `(3)`, is never
      a qualifier, whatever joins it (80's 6197 on PR 437): `to (3)`,
      `thru (3)` or an em dash make a range, `and (3)` or `& (3)` a list
      (`topics.anchoring.member_spelling`); words after its last member
      with no member-shaped part are its qualifier, spaced or not (80's
      6201: `CP-9(1) - (3) Moderate` reads as `CP-9(1)-(3) Moderate`).
      Member-shaped parts joined by anything else, `or (3)`, `see (3)`,
      have the whole part cited as written, which resolves to nothing and
      is reported. So it never cites `CP-9(1)` alone;
    - any other trailing text is a qualifier, as `split_citation` reads it:
      `AC-2(3) Moderate, High`, a dash title, `AC-2 - Account Management`
      (6199 dropped 6187's rule that reported it), and HIPAA's final `(R)`
      or `(A)` (6203; `_is_qualifier`).

    The one reading for `parse_citations` and `content.sources`, so the
    report, drift, the tag form and `check` agree about a range."""
    framework, requirement_id, qualifier = split_citation(
        part, frameworks, scope.index, scope.items
    )
    qualifies = bool(qualifier) and _is_qualifier(framework, qualifier, scope)
    if not framework or not requirement_id or qualifies:
        return framework, requirement_id, [requirement_id], qualifier
    written = f"{requirement_id} {qualifier}".strip()
    members = citation_members(framework, written, scope)
    if members:
        ids, rest = members
        return framework, written[: len(written) - len(rest)].strip(), ids, rest
    if qualifier:
        return framework, written, [written], ""
    return framework, requirement_id, [requirement_id], ""


def parse_citations(
    body: str, frameworks=(), ids=None, scope: CatalogScope | None = None
) -> list[tuple[str, str, str, str]]:
    """(framework, requirement id, qualifier, section) for each citation in `body`.

    A tag is `[NIST 800-53 AC-2 | HIPAA Security Rule 164.308(a)(3)(i)]` —
    one or more citations separated by `|`. The pattern matching the tag
    itself is `content/tags.SOURCE_TAG_RE`, which every reader of tags now
    shares: this report has to agree with the checker about what a citation
    *is*, and two regexes would eventually disagree.

    The section is the nearest heading above the citation, so a reader can
    be pointed at the paragraph rather than the file.

    A heading line is scanned for tags like any other, and is its own
    section. Procedures put the tag on the step heading — `### Test the
    contingency plan [NIST CP-4 ... | NIST CP-4(1)-(5)]` — so a scan that
    read a heading only for its title and moved on lost every citation
    carried there. Silently: the requirements were simply absent from the
    report, which is the failure this command exists to catch.

    `scope` is what a range's members are resolved in (#421): pass the
    caller's own, so a member resolves exactly when the caller would
    resolve it cited alone. Without one, `ids` with no declared families.
    """
    from policyforge.content.tags import SOURCE_TAG_RE, known_framework_names, tag_parts

    if scope is None:
        scope = CatalogScope(dict(ids or {}), frozenset(), {}, "")
    ids = scope.index

    # The catalogs loaded, plus every catalog on disk: the ONE list of names
    # the Playbook gate also reads (#340), so a part naming a framework that
    # is not loaded is still that framework's, and is reported unknown rather
    # than inherited by the part before it.
    known = sorted({str(f) for f in frameworks} | known_framework_names(), key=len, reverse=True)
    found: list[tuple[str, str, str, str]] = []
    section = ""
    for line in body.splitlines():
        heading = _HEADING_RE.match(line.strip())
        if heading:
            # Without the tags, which are traceability rather than title.
            section = SOURCE_TAG_RE.sub("", heading.group("title")).strip()
        for tag in SOURCE_TAG_RE.findall(line):
            # One splitter for every reader of a tag's parts, shared with the
            # Playbook gate (#333): a shorthand part inherits the preceding
            # part's framework, and `split_citation` then resolves it -- or
            # returns it whole, so it is reported unresolved like any other.
            parts = tag_parts(tag, known, lambda word: bool(resolve_framework(word, ids)))
            # A framework named alone is a baseline reference only beside a
            # citation (80's ruling 6042 on #17). A tag of nothing else, such
            # as `[NIST 800-53]`, is read as before: an incomplete citation,
            # reported (3512 on #214).
            alone = all(part.baseline for part in parts)
            for part in parts:
                if part.baseline and not alone:
                    continue
                # A range or a comma list cites each member (#421).
                framework, written, cited, qualifier = read_citation(part.citation, known, scope)
                if framework and written:
                    found.extend((framework, i, qualifier, section) for i in cited)
    return found


def _catalog_index(controls) -> dict[str, set[str]]:
    """{normalized framework: every requirement id it holds}."""
    index: dict[str, set[str]] = {}
    for control in controls:
        ids = index.setdefault(normalize_framework(control.framework), set())
        ids.add(control.control_id)
        ids.update(e.enhancement_id for e in control.enhancements)
        ids.update(r.requirement_id for r in control.requirements)
    return index


@dataclass(frozen=True)
class CatalogScope:
    """What a citation is resolved against: one catalog set, built once.

    The ONE resolver for both readers of a bracket (80's ruling on #215):
    this report, and the placeholder reader in `content.tags`, which asks
    whether a bracket is a citation or an unfilled role. Both build a scope
    with `catalog_scope` and ask `standing_for`, so they can't disagree
    about a tag; a short `[NIST SC-8]` resolves for either exactly when 800-53
    is the only NIST catalog in the set.

    `source` says which set it is, for the run to print.
    """

    index: dict[str, set[str]]
    names: frozenset[str]
    #: {catalog key: its declared regulatory families}, `families_for`.
    families: dict[str, dict[str, str]]
    source: str
    #: {catalog key: {id: its text}} for each catalog whose manifest says
    #: `leaf_parts: listed` (#441), `leaf_texts_for`. A family-rule catalog
    #: not in it keeps the residual: any part below one of its leaves stands.
    leaf_texts: dict[str, dict[str, str]] = field(default_factory=dict)
    #: {catalog key: {id: the letters of the items its text lists}}
    #: (`topics.anchoring.listed_items`, #603): what a cited item, `IA-5(f)`
    #: or `AC-2(12)(a)`, is read against. A catalog not in it has no items.
    items: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)

    @cached_property
    def _spellings(self) -> dict[str, dict[str, str]]:
        """{catalog key: {an id case-folded: the id}}, less any two ids that
        differ only in case, which no folded citation can choose between."""
        spellings: dict[str, dict[str, str]] = {}
        for catalog, ids in self.index.items():
            folded = Counter(i.casefold() for i in ids)
            spellings[catalog] = {i.casefold(): i for i in ids if folded[i.casefold()] == 1}
        return spellings

    def _spelled(self, catalog: str, requirement_id: str) -> str:
        """`requirement_id` with its longest prefix that is one of the
        catalog's ids, case aside, spelled as the catalog spells it:
        `ac-2(3)` as `AC-2(3)`, `ac-2(f)` as `AC-2(f)`."""
        spellings = self._spellings.get(catalog, {})
        folded = requirement_id.casefold()
        for end in range(len(requirement_id), 0, -1):
            spelled = spellings.get(folded[:end])
            if spelled is not None:
                return spelled + requirement_id[end:]
        return requirement_id

    def standing_for(self, framework: str, requirement_id: str) -> tuple[str, list[str]]:
        """(the catalog `framework` resolves to, the requirements a citation
        of `requirement_id` stands for there); the list is empty when it
        names nothing in this set.

        Checked against the framework the citation names, not against every
        id in every catalog: `[HIPAA AC-2]` names a real NIST control under
        the wrong framework, and an assessor following it finds nothing. An
        unresolvable framework name gives no catalog, and so nothing.

        **Case aside** (product's ruling 8424 on #603): an id that stands for
        nothing as written is read again spelled as the catalog spells it
        (`_spelled`), so `[NIST ac-2]` is `AC-2` and the AI RMF's
        `GOVERN 1.1` is its `Govern 1.1`.

        **A listed item** (8424, the principle in 8439) stands for the control
        or enhancement that lists it: `IA-5(f)`, `AU-2a`, `AT-2a.` and
        `AC-2(12)(a)` (`topics.anchoring.item_cited`). A letter its text
        doesn't list, `IA-5(z)`, stands for nothing.
        """
        # Usually the one catalog the name resolves to; a bare `HIPAA` is
        # the three of 45 CFR 164, each id found in exactly one (#420).
        named = named_catalogs(framework, self.index)
        if not named:
            return "", []
        found = self._standing(named, requirement_id)
        if found is None:
            for candidate in named:
                spelled = self._spelled(candidate, requirement_id)
                if spelled != requirement_id:
                    found = self._standing([candidate], spelled)
                    if found is not None:
                        break
        return found or (named[0], [])

    def _standing(self, named: list[str], requirement_id: str) -> tuple[str, list[str]] | None:
        """`standing_for` as written, in the catalogs `named`; None when the
        id stands for nothing in any of them."""
        for candidate in named:
            if requirement_id in self.index.get(candidate, ()):
                return candidate, [requirement_id]
            item = item_cited(self.items.get(candidate, {}), requirement_id)
            if item is not None:
                return candidate, [item]
        # A regulatory catalog's requirement cited by a paragraph the
        # catalog does not carry: `[HIPAA Security Rule 164.308(a)(1)]`
        # is the standard `164.308(a)(1)(i)` (80's ruling on #423, one
        # resolution for drift and for this report). Only where the catalog
        # leaves room for it (`stands_below`, 80's 6235 on #438): a part it
        # doesn't list below a paragraph it subdivides is invented, and
        # counting it as evidence is the false-green direction. Below a leaf,
        # a catalog whose manifest says `leaf_parts: listed` has the part
        # read against the leaf's own text (#441); the others keep the
        # residual, an invented part counting, and `leaf_residual` names them.
        for candidate in named:
            texts = self.leaf_texts.get(candidate)
            ids = self.index.get(candidate, ())
            text = (
                None
                if texts is None
                else texts.get(enclosing(requirement_id, ids.__contains__), "")
            )
            if not stands_below(ids, requirement_id, text):
                continue
            found = regulatory_families(requirement_id, self.families.get(candidate, {}))
            if found:
                return candidate, sorted(found)
        return None

    def leaf_residual(self) -> list[str]:
        """The loaded catalogs that keep the leaf residual (#441): each
        declares a family rule, so a part below a carried id can stand, but
        its manifest doesn't say `leaf_parts: listed`, so a part below one of
        its leaves stands whether or not it exists."""
        return sorted(key for key in self.families if key not in self.leaf_texts)

    def cites(self, framework: str, requirement_id: str) -> bool:
        """Whether `framework requirement_id` stands for a requirement here."""
        return bool(self.standing_for(framework, requirement_id)[1])


def catalog_scope(controls, source: str = "the run's catalogs") -> CatalogScope:
    """The scope loaded `controls` define: their ids, names, families and
    listed items."""
    return CatalogScope(
        _catalog_index(controls),
        frozenset(c.framework for c in controls),
        families_for(controls),
        source,
        leaf_texts_for(controls),
        listed_items(controls),
    )


def document_evidence(
    document,
    *,
    controls,
    crosswalk: dict[str, dict[str, list[str]]],
    provenance: dict[tuple[str, str, str], object] | None = None,
    declared_relationships: dict[str, str] | None = None,
    family_links: dict[str, dict[str, frozenset[str]]] | None = None,
) -> DocumentEvidence:
    """What one document can be shown against.

    `family_links` is each catalog's links to whole 800-53 families
    (`declared_family_links`, #448), defaulting to the manifests on disk. A
    document citing a control in a linked family reaches the linked
    requirement by the `family` route: in part, never satisfied.

    `anchored_not_cited` is left empty here and filled by `build_report`,
    which can see the topic's other documents; see its docstring for why
    that question cannot be answered one file at a time.

    `provenance` maps (framework, requirement id, anchor id) to the overlay
    row that accepted the pair, from `crosswalk.overlay.accepted_rows`. A
    pair with no entry came from the catalog's published crosswalk.

    `controls` must be the catalogs as `load_catalogs` returns them, with
    overlays already applied, since the crosswalk is read from them.

    `declared_relationships` is each framework's declared crosswalk relationship
    (`declared_crosswalk_relationships`, #408), which a published pair with
    no overlay row carries, as `relationships_for` gives it to `coverage`.
    It defaults to the manifests on disk.
    """
    if declared_relationships is None:
        declared_relationships = _declared_relationships()
    if family_links is None:
        family_links = _declared_family_links()
    scope = catalog_scope(controls)
    index = scope.index
    evidence = DocumentEvidence(
        path=getattr(document, "relative_path", str(getattr(document, "path", ""))),
        title=document.title,
        tier=getattr(document, "tier", ""),
        topic=getattr(document, "topic", ""),
    )

    cited = _read_cited(document, scope, evidence)
    evidence.cited = sorted(cited.values(), key=lambda c: (c.framework, c.requirement_id))

    anchor_ids = set(evidence.nist_anchors)
    reached: dict[tuple[str, str], Reached] = {}
    for anchor in sorted(anchor_ids):
        sections = next(
            (c.sections for c in evidence.cited if c.key == (NIST_ANCHOR, anchor)),
            [],
        )
        for raw_framework, requirement_ids in sorted(crosswalk.get(anchor, {}).items()):
            framework = normalize_framework(raw_framework)
            for requirement_id in sorted(requirement_ids):
                key = (framework, requirement_id)
                if key in cited or key in reached:
                    continue
                row = (provenance or {}).get((framework, requirement_id, anchor))
                reached[key] = Reached(
                    framework=framework,
                    requirement_id=requirement_id,
                    via=anchor,
                    provenance=_provenance_of(row),
                    relationship=(getattr(row, "relationship", "") if row is not None else "")
                    or declared_relationships.get(framework, "")
                    or "unspecified",
                    reviewed_by=str((getattr(row, "reviewed_by", {}) or {}).get("who", "")),
                    flags=list(getattr(row, "flags", []) or []),
                    sections=list(sections),
                )

    # Family links (#448, 80's ruling): a requirement its source linked to a
    # whole 800-53 family is reached when the document cites a control in
    # that family. Only for a catalog that is loaded, and only where no
    # control-level pair already reached it: a family link adds nothing
    # beside one, and must never stand in for one.
    in_family: dict[str, list[str]] = {}
    for citation in evidence.cited:
        if citation.framework == NIST_ANCHOR:
            sections = in_family.setdefault(citation.requirement_id.split("-")[0].upper(), [])
            sections.extend(s for s in citation.sections if s not in sections)
    for framework, links in sorted(family_links.items()):
        if framework not in index:
            continue
        for requirement_id, families in sorted(links.items()):
            key = (framework, requirement_id)
            hit = sorted(f for f in families if f in in_family)
            if not hit or key in cited or key in reached:
                continue
            reached[key] = Reached(
                framework=framework,
                requirement_id=requirement_id,
                via=", ".join(hit),
                relationship="family",
                sections=[s for f in hit for s in in_family[f]],
                route=FAMILY_ROUTE,
            )
    evidence.reached = sorted(reached.values(), key=lambda r: (r.framework, r.requirement_id))
    return evidence


def _read_cited(
    document, scope: CatalogScope, evidence: DocumentEvidence | None = None
) -> dict[tuple[str, str], Citation]:
    """Each requirement `document` cites, keyed (catalog, id), resolved in
    `scope`; a citation standing for nothing is counted into `evidence`'s
    unknowns as written, where one is given.

    The one reader of a document's citations: `document_evidence` reports
    what it reads, and `cited_anchors` gives `check` and `generate` the
    anchors of it (602), so the three can't disagree about what a document
    cites. `document` is anything with `body` and, if it has frontmatter,
    `metadata`."""
    from policyforge.content.traceability import citation_text

    cited: dict[tuple[str, str], Citation] = {}
    # A Procedure's citations are in its frontmatter (536): read back on the
    # headings and steps they were drafted on, as `check` and `drift` read them.
    for framework, requirement_id, qualifier, section in parse_citations(
        citation_text(document), scope.names, scope.index, scope
    ):
        # Resolved by the scope, the same method the placeholder reader asks
        # (#215). Nothing it stands for lands in `unknown` as written.
        catalog, standing_for = scope.standing_for(framework, requirement_id)
        if not standing_for:
            if evidence is not None:
                label = f"{framework} {requirement_id}"
                evidence.unknown_occurrences += 1
                if label not in evidence.unknown:
                    evidence.unknown.append(label)
            continue
        for resolved in standing_for:
            key = (catalog, resolved)
            citation = cited.setdefault(key, Citation(catalog, resolved, qualifier))
            citation.occurrences += 1
            if section and section not in citation.sections:
                citation.sections.append(section)
    return cited


def _answered_anchors(citations) -> set[str]:
    """The topic anchors `citations` answer for: each cited id of a catalog
    topics anchor, and the control it hangs off. Citing AC-2(3) is
    mentioning AC-2, and citing Govern 1.1 is mentioning Govern 1.
    `coverage` reads the relation the other way round (anchoring AC-2 claims
    AC-2(3)) through the same rule (#318, #377), so a topic that cites
    IR-3(1) and IR-3(3) is not reported as never mentioning IR-3."""
    answered: set[str] = set()
    for citation in citations:
        if _answers_for_an_anchor(citation.framework):
            answered |= anchor_keys(citation.requirement_id, citation.framework)
    return answered


def cited_anchors(document, scope: CatalogScope) -> set[str]:
    """The topic anchors `document` cites, read as `satisfies` reads it.

    The instrument `satisfies` reads, not a second one (product's ruling on
    602, 8376): `_read_cited` is `document_evidence`'s reader, and
    `_answered_anchors` is `build_report`'s rule, so `check` and `generate`
    report the same ids as `satisfies` by construction."""
    return _answered_anchors(_read_cited(document, scope).values())


@dataclass(frozen=True)
class _Tags:
    """Some tags, read as a document body with no frontmatter."""

    body: str


def cited_in(tags, scope: CatalogScope) -> set[tuple[str, str]]:
    """The (catalog, id) of each requirement `tags` cite, resolved in `scope`
    by `_read_cited`, the reader `satisfies` reads a document with: for a
    caller reading one sentence's citations at a time (`coverage
    --by-element`, 175). A tag standing for nothing gives nothing."""
    return set(_read_cited(_Tags("\n".join(tags)), scope))


def topic_anchors(registry) -> dict[str, list[str]]:
    """{topic slug: its anchors, as the registry lists them}."""
    from policyforge.zardoz.corpus import slugify

    return {slugify(topic.name): list(topic.nist_controls) for topic in registry.topics}


def anchor_ids(controls) -> set[str]:
    """Every id in `controls` a topic may anchor: each control, enhancement
    and level requirement id of a catalog topics anchor. A topic's anchor
    outside this set is of a catalog these controls don't hold, so nothing
    drawn from them could answer for it (a HIPAA citation never answers for
    an 800-53 anchor, #335)."""
    return _anchorable(_catalog_index(controls))


def scope_anchor_ids(scope: CatalogScope) -> set[str]:
    """`anchor_ids` of the catalogs `scope` reads citations against: the
    anchors a document read in it could be credited with (`cited_anchors`).
    `generate` looks for no other (602, 8398), so a Security Rule anchor, or
    one no catalog of the run holds, is never warned about on every run."""
    return _anchorable(scope.index)


def _anchorable(index: dict[str, set[str]]) -> set[str]:
    """The ids of `index` (`_catalog_index`'s shape) in a catalog topics anchor."""
    from policyforge.mapping.crosswalk import anchors_a_topic

    return {i for framework, ids in index.items() if anchors_a_topic(framework) for i in ids}


def topic_slug(document, anchors_of) -> str:
    """The slug of the topic in `anchors_of` that `document` belongs to.

    Its frontmatter topic, or its filename: `generate` names the file for
    the topic's slug but writes no `topic:` — that arrives at publish — so a
    name-only match would report nothing for a tree that was just
    generated. A slug in neither is returned as the filename's, and matches
    nothing."""
    from policyforge.zardoz.corpus import slugify

    slug = slugify(getattr(document, "topic", "") or "")
    if slug in anchors_of:
        return slug
    return slugify(getattr(document, "slug", "") or "")


def anchor_gaps(cited_by_document, anchors_of) -> dict[str, tuple[list[str], int]]:
    """{topic slug: (its anchors no document of it cites, sorted; how many
    of its documents were searched)}, from (slug, anchors cited) for each
    document; topics not in `anchors_of` are left out.

    Settled across a topic's documents together, never per file: see
    `build_report`, whose rule this is, and `check`'s (602)."""
    cited: dict[str, set[str]] = {}
    searched: Counter = Counter()
    for slug, anchors in cited_by_document:
        cited.setdefault(slug, set()).update(anchors)
        searched[slug] += 1
    return {
        slug: (sorted(set(anchors_of[slug]) - found), searched[slug])
        for slug, found in cited.items()
        if slug in anchors_of
    }


def searched_scope(count: int) -> str:
    """Which documents were searched before calling an anchor uncited."""
    return f"across this topic's {count} documents" if count > 1 else "in this document alone"


#: What `satisfies` says over a topic's anchors that nothing searched cites,
#: and `check` says the same (602).
ANCHOR_GAP_WHY = (
    "The registry says this topic answers for these; nothing searched "
    "mentions them. This is the gap between what is claimed and what is "
    "written. Citing an enhancement counts as citing its control, so AC-2 "
    "is not listed here when only AC-2(3) is cited."
)


def anchor_gap_heading(missing: list[str], scope: str) -> str:
    """The line `satisfies` heads a topic's uncited anchors with."""
    searched = f" — searched {scope}" if scope else ""
    return f"Anchored by the topic, cited nowhere ({len(missing)}){searched}"


def _anchor_pattern(anchor: str) -> re.Pattern[str]:
    # Whole on both sides: `AC-1` is not in `AC-14`, `PAC-1` or `AC-10`, and
    # `Govern 1.1` is not in `Govern 1.10`. What follows may open an
    # enhancement or a subcategory, `AC-2(1)` or `Govern 1.1`, which
    # mentions its control (`anchor_keys`' rule). Case aside, and a space or
    # hyphen between the parts read as one: a model writes `GOVERN-1.1` for
    # the catalog's `Govern 1.1`.
    parts = [re.escape(p) for p in re.split(r"[\s-]+", anchor.strip()) if p]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s-]+".join(parts) + r"(?!\d)", re.IGNORECASE)


def mentioned_anchors(body: str, anchors) -> set[str]:
    """Which of `anchors` the text `body` mentions, each whole (602).

    How a synthesis is read, where `cited_anchors` reads a document
    (product's ruling on 602, 8376): a synthesis body takes no one form (one
    run writes bracket tags, another `#### NIST 800-53 IA-4` headings and no
    tags), so an anchor counts where its id stands whole in the text, and an
    enhancement or subcategory counts for its control. `body` is the body
    alone: the front matter lists every anchor, so a count over it passes a
    truncated synthesis."""
    return {anchor for anchor in anchors if _anchor_pattern(anchor).search(body)}


def _answers_for_an_anchor(framework: str) -> bool:
    """Whether a citation of `framework` can answer for a topic's anchor (#335).

    A TOPIC-anchor question, so `anchors_a_topic` answers it. This used to
    test `NIST_ANCHOR`, the crosswalk's key, so no AI RMF citation ever
    counted and every AI anchor read as cited nowhere: 19 of 19 on the
    shipped registry's generated Standards. **The Playbook stays out**: its
    ids are the Core's (`Govern 1.1`), so crediting it would let a document
    citing only NIST's suggestions answer for a Core anchor.

    Its own function because this file is also a crosswalk-anchor site, and
    `test_anchor_concepts` guards the two sides function by function here:
    this is the only code in the file allowed to name the topic anchor, and
    the import stays inside it so nothing at module level does.
    """
    from policyforge.mapping.crosswalk import anchors_a_topic

    return anchors_a_topic(framework)


def _declared_relationships() -> dict[str, str]:
    from policyforge.frameworks.registry import (
        config_or_defaults,
        declared_crosswalk_relationships,
    )

    return declared_crosswalk_relationships(config_or_defaults("crosswalk relationships were read"))


def _declared_family_links() -> dict[str, dict[str, frozenset[str]]]:
    from policyforge.frameworks.registry import config_or_defaults, declared_family_links

    return declared_family_links(config_or_defaults("family links were read"))


def build_report(
    documents,
    *,
    controls,
    crosswalk: dict[str, dict[str, list[str]]],
    provenance: dict[tuple[str, str, str], object] | None = None,
    topics=(),
    declared_relationships: dict[str, str] | None = None,
) -> list[DocumentEvidence]:
    """Evidence for each of `documents`, in the order given.

    "Anchored but cited nowhere" is settled across a topic's documents
    together rather than per file. A topic's Policy, Standard and Procedure
    share its anchors between them — the Procedure is usually where a
    control is actually cited — so asking the question of one document at a
    time would report the Policy as missing anchors its own Procedure
    cites, which is noise, and noise in the one section an assessor should
    read first.

    Only documents present in `documents` count as citing. Narrowing to one
    topic therefore still gives that topic a true answer, while `--document`
    on a single file reports against that file alone, which is what naming
    one file asks for.
    """
    from policyforge.zardoz.corpus import slugify

    # Keyed by slug, not by name, and the document is matched on its
    # frontmatter topic *or* its filename (`topic_slug`). See the same
    # fallback in the `satisfies` command.
    anchors_of = {slugify(t.name): list(t.nist_controls) for t in topics}
    if declared_relationships is None:
        declared_relationships = _declared_relationships()
    evidences = []
    keys = []
    for document in documents:
        evidence = document_evidence(
            document,
            controls=controls,
            crosswalk=crosswalk,
            provenance=provenance,
            declared_relationships=declared_relationships,
        )
        evidences.append(evidence)
        keys.append(topic_slug(document, anchors_of))

    gaps = anchor_gaps(
        (
            (slug, _answered_anchors(evidence.cited))
            for evidence, slug in zip(evidences, keys, strict=True)
        ),
        anchors_of,
    )
    for evidence, slug in zip(evidences, keys, strict=True):
        if slug in gaps:
            evidence.anchored_not_cited, count = gaps[slug]
            # Said out loud rather than left to the reader. The same list
            # means two different things depending on how much was searched,
            # and a topic-level gap misread as a file-level one sends
            # somebody to rewrite a Policy that was never the problem.
            evidence.anchored_scope = searched_scope(count)
    return evidences


def _provenance_of(row) -> str:
    """How strong the evidence for one accepted pair is.

    Three cases, and the middle one is why this is not just a truth test on
    `reviewed_by`: `seed_overlay` writes the catalog's published pairs in as
    accepted with `sources: [published]` and no reviewer, because nobody
    reviewed them — they came with the catalog. Those are published-crosswalk
    evidence, exactly as they were before the overlay existed, and calling
    them unreviewed would flag every row of a freshly seeded file.

    What is left is a pair accepted in the file with no reviewer and no
    publisher behind it: a model proposal somebody marked accepted by hand
    rather than through `crosswalk review`. That is the one an assessor
    needs pointed out.
    """
    if row is None:
        return PUBLISHED
    if getattr(row, "reviewed_by", None):
        return REVIEWED
    if "published" in (getattr(row, "sources", None) or []):
        return PUBLISHED
    return UNREVIEWED


def require_one_selection(paths, topics, every: bool) -> None:
    """`satisfies` answers one of three questions. A refusal is a `ValueError` in the
    words to print."""
    if sum(bool(x) for x in (paths, topics, every)) != 1:
        raise ValueError(
            "Choose exactly one of --document, --topic or --all. They are different "
            "questions: one page, one topic's pages, or the whole tree."
        )


def select_documents(documents, root, paths, topics) -> list:
    """The documents a `satisfies` selection names: by path, by topic, else all of them.
    A refusal is a `ValueError` in the words to print."""
    from policyforge.zardoz.corpus import slugify

    if paths:
        wanted = {p.resolve() for p in paths}
        selected = [d for d in documents if d.path.resolve() in wanted]
        missing = wanted - {d.path.resolve() for d in selected}
        if missing:
            raise ValueError(
                "These are not in the content tree at "
                f"{root}: {', '.join(sorted(str(m) for m in missing))}"
            )
        return selected
    if topics:
        # By frontmatter topic *or* by slug: `generate` writes `topic:` since 384,
        # and a file written by hand may carry none.
        wanted = {slugify(name) for name in topics}
        selected = [d for d in documents if slugify(d.topic) in wanted or slugify(d.slug) in wanted]
        if not selected:
            raise ValueError(
                f"No document in {root} belongs to {', '.join(topics)}. "
                "Documents are matched on their frontmatter topic or their filename slug."
            )
        return selected
    if not documents:
        raise ValueError(f"No documents found in {root}.")
    return list(documents)


def selected_documents(
    root,
    *,
    paths=(),
    topics=(),
    every: bool = False,
    on_problem=lambda problem: None,
) -> list:
    """The documents of `root` that `satisfies` was asked about, by exactly one
    of `paths`, `topics` or `every`. `on_problem` is told each file the tree
    couldn't read. A refusal is a `ValueError` in the words to print."""
    from policyforge.content.tree import load_content_tree

    require_one_selection(paths, topics, every)
    if not root.exists():
        raise ValueError(
            f"No content tree at {root}. Generate documents first, or pass --content-dir."
        )
    documents, problems = load_content_tree(root)
    for problem in problems:
        on_problem(problem)
    return select_documents(documents, root, paths, topics)


def documents_evidence(selected: list, controls: list, topics: list) -> list[DocumentEvidence]:
    """`build_report` with the crosswalk and the overlay rows `controls` were loaded with."""
    from policyforge.crosswalk.overlay import accepted_rows, load_overlays
    from policyforge.mapping.crosswalk import build_crosswalk

    return build_report(
        selected,
        controls=controls,
        crosswalk=build_crosswalk(controls),
        # Read again rather than reused from load_catalogs, which applies them
        # and keeps no handle. Cheap, and the alternative is a second return
        # value on a function six commands call.
        provenance=accepted_rows(load_overlays()),
        topics=topics,
    )


def residual_note(controls: list) -> str:
    """Which loaded catalogs still count an invented part below a leaf (#441):
    their manifests don't say `leaf_parts: listed`. Said every run, so a green
    report over them isn't read as checked to the last paragraph. "" for none."""
    residual = catalog_scope(controls).leaf_residual()
    if not residual:
        return ""
    return (
        "Below a paragraph these catalogs don't subdivide, a cited part is not checked "
        "against the regulation's text, so an invented one still counts: "
        + ", ".join(residual)
        + "."
    )


def gate_failure(evidences, *, strict: bool, require_reviewed: bool) -> str:
    """The line `satisfies` prints where `--strict` or `--require-reviewed` fails, else ""."""
    unknown = sum(len(e.unknown) for e in evidences)
    unreviewed = sum(len(e.unreviewed) for e in evidences)
    if strict and unknown:
        return f"{unknown} citation(s) resolve to nothing in the loaded catalogs."
    if require_reviewed and unreviewed:
        return f"{unreviewed} mapping(s) rest on an unreviewed overlay entry."
    return ""


def as_records(evidences: list[DocumentEvidence]) -> list[dict]:
    """The JSON form. A contract once anything scripts it, so field names stay."""
    return [
        {
            "document": e.path,
            "title": e.title,
            "tier": e.tier,
            "topic": e.topic,
            "cited": [
                {
                    "framework": c.framework,
                    "requirement_id": c.requirement_id,
                    "qualifier": c.qualifier,
                    "occurrences": c.occurrences,
                    "sections": c.sections,
                    "route": "cited",
                }
                for c in e.cited
            ],
            "reached": [
                {
                    "framework": r.framework,
                    "requirement_id": r.requirement_id,
                    "route": r.route,
                    "via": r.via,
                    "provenance": r.provenance,
                    "relationship": r.relationship,
                    "in_part": r.in_part,
                    "reviewed_by": r.reviewed_by,
                    "flags": r.flags,
                    "sections": r.sections,
                }
                for r in e.reached
            ],
            "nist_anchors": e.nist_anchors,
            "anchored_not_cited": e.anchored_not_cited,
            "anchored_scope": e.anchored_scope,
            "unknown_citations": e.unknown,
            "unknown_occurrences": e.unknown_occurrences,
            # Both denominators, named. A fraction quoted without saying
            # which one it counts cannot be checked by the person reading it.
            "totals": {
                "citation_occurrences": e.occurrences,
                "distinct_citations": e.distinct,
                "unresolved_occurrences": e.unknown_occurrences,
                "unresolved_distinct": len(e.unknown),
            },
        }
        for e in evidences
    ]


def _by_framework(items) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for item in items:
        grouped.setdefault(item.framework, []).append(item)
    return grouped


#: How many documents a summary names, each way (716).
_SUMMARY_DOCUMENTS = 8
_SUMMARY_UNCITING = 3


def format_summary(evidences: list[DocumentEvidence]) -> str:
    """The totals behind `format_report`, and the documents with the most
    citations resolving to nothing (716). A requirement two documents name
    counts once here, where the report lists it under each."""
    cited = {(c.framework, c.requirement_id) for e in evidences for c in e.cited}
    unknown = {u for e in evidences for u in e.unknown}
    unresolved = sum(e.unknown_occurrences for e in evidences)
    crosswalked = [r for e in evidences for r in e.reached if r.route != FAMILY_ROUTE]
    families = {(r.framework, r.requirement_id) for e in evidences for r in e.reached} - {
        (r.framework, r.requirement_id) for r in crosswalked
    }
    reached = {(r.framework, r.requirement_id) for r in crosswalked}
    in_part = {(r.framework, r.requirement_id) for r in crosswalked if r.in_part}
    unreviewed = {(r.framework, r.requirement_id) for e in evidences for r in e.unreviewed}
    # A topic's uncited anchors are printed under each of its documents.
    anchors = {(e.topic, anchor) for e in evidences for anchor in e.anchored_not_cited}
    unciting = [e.path for e in evidences if not e.cited]
    unanchored = sum(1 for e in evidences if e.cited and not e.nist_anchors)
    lines = [
        f"{len(evidences)} document(s): {sum(e.occurrences for e in evidences)} citation(s) of "
        f"{len(cited) + len(unknown)} distinct requirement(s); {unresolved} resolving to "
        f"nothing ({len(unknown)} distinct).",
        f"  Reached through the crosswalk: {len(reached)} requirement(s), "
        f"{len(in_part)} of them in part for some document.",
        f"  Reached only through a family link, in part: {len(families)} requirement(s).",
    ]
    if unanchored:
        lines.append(
            f"  {unanchored} document(s) cite no NIST 800-53 requirement, so reach nothing "
            "through the crosswalk, which is walked from those."
        )
    if unreviewed:
        lines.append(
            f"  {len(unreviewed)} requirement(s) rest on an overlay row marked accepted by "
            "hand, NOT accepted through `policyforge crosswalk review`."
        )
    if anchors:
        lines.append(f"  Topic anchors nothing in the topic cites: {len(anchors)}.")
    if unciting:
        more = len(unciting) - _SUMMARY_UNCITING
        lines.append(
            f"  Citing no framework requirement: {len(unciting)} document(s): "
            + ", ".join(unciting[:_SUMMARY_UNCITING])
            + (f" and {more} more" if more > 0 else "")
        )
    worst = sorted(
        (e for e in evidences if e.unknown_occurrences), key=lambda e: -e.unknown_occurrences
    )
    if worst:
        lines += ["", "Most citations resolving to nothing:"]
        lines += [f"  {e.unknown_occurrences:>5}  {e.path}" for e in worst[:_SUMMARY_DOCUMENTS]]
        if len(worst) > _SUMMARY_DOCUMENTS:
            lines.append(f"  ... and {len(worst) - _SUMMARY_DOCUMENTS} more document(s)")
    return "\n".join(lines)


def format_report(evidences: list[DocumentEvidence]) -> str:
    lines: list[str] = []
    for evidence in evidences:
        lines.append(f"{evidence.path} — {evidence.title}")
        lines.append("=" * 60)
        if evidence.topic:
            lines.append(f"  topic: {evidence.topic}")
        lines.append(
            f"  {evidence.occurrences} citation(s), "
            f"{evidence.distinct} distinct requirement(s); "
            f"{evidence.unknown_occurrences} resolving to nothing"
        )
        if not evidence.cited:
            lines.append("  Cites no framework requirement. Nothing here is traceable.")
        for framework, citations in sorted(_by_framework(evidence.cited).items()):
            lines.append("")
            lines.append(f"Cited directly — {framework.upper()} ({len(citations)})")
            lines.append("-" * 60)
            for citation in citations:
                where = ", ".join(citation.sections) or "no section heading"
                shown = citation.requirement_id
                if citation.qualifier:
                    shown += f" ({citation.qualifier})"
                lines.append(f"  {shown:<28} {where}")
        crosswalked = [r for r in evidence.reached if r.route != FAMILY_ROUTE]
        for framework, reached in sorted(_by_framework(crosswalked).items()):
            lines.append("")
            lines.append(f"Reached through the crosswalk — {framework.upper()} ({len(reached)})")
            lines.append("-" * 60)
            for item in reached:
                extent = "in part" if item.in_part else "satisfied"
                note = item.provenance
                if item.reviewed_by:
                    note += f" by {item.reviewed_by}"
                if item.relationship != "unspecified":
                    note += f", {item.relationship}"
                if item.flags:
                    note += f", {', '.join(item.flags)}"
                lines.append(f"  {item.requirement_id:<24} {extent:<10} via {item.via}  [{note}]")
        families = [r for r in evidence.reached if r.route == FAMILY_ROUTE]
        for framework, reached in sorted(_by_framework(families).items()):
            # 80's ruling on #448: in part, never satisfied, and saying why.
            lines.append("")
            lines.append(f"Reached through a family link — {framework.upper()} ({len(reached)})")
            lines.append("-" * 60)
            for item in reached:
                lines.append(
                    f"  {item.requirement_id:<24} {'in part':<10} via the {item.via} family  "
                    "[its source linked it to the whole family, not to any control in it]"
                )
        if evidence.cited and not evidence.reached and not evidence.nist_anchors:
            lines.append("")
            lines.append("Reached through the crosswalk — none, and not for want of coverage")
            lines.append("-" * 60)
            lines.append(
                "  The crosswalk is anchored on NIST 800-53, so it is walked from the "
                "NIST requirements a document cites. This one cites none, so there is "
                "nothing to walk from. That is a property of the crosswalk, not a "
                "finding about the document."
            )
        unreviewed = [r for r in evidence.reached if r.provenance == UNREVIEWED]
        if unreviewed:
            lines.append("")
            lines.append(
                f"  {len(unreviewed)} mapping(s) above rest on an overlay row marked "
                "accepted by hand, NOT accepted through `policyforge crosswalk review`. "
                "Nobody has recorded that they checked it. They are shown because hiding "
                "them would make this report look stronger than the evidence behind it. "
                "Put them through review before handing this to an assessor."
            )
        if evidence.anchored_not_cited:
            lines.append("")
            lines.append(anchor_gap_heading(evidence.anchored_not_cited, evidence.anchored_scope))
            lines.append("-" * 60)
            lines.append("  " + ANCHOR_GAP_WHY)
            for index in range(0, len(evidence.anchored_not_cited), 8):
                lines.append("  " + ", ".join(evidence.anchored_not_cited[index : index + 8]))
        if evidence.unknown:
            lines.append("")
            lines.append(f"Cited but unknown to every loaded catalog ({len(evidence.unknown)})")
            lines.append("-" * 60)
            lines.append(
                "  Either mistyped, or from a framework nobody loaded. An assessor "
                "following one of these finds nothing."
            )
            lines.append("  " + ", ".join(evidence.unknown))
        lines.append("")
    return "\n".join(lines)
