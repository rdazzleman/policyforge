"""One Policy, drafted from the Standards that name it (22, part 2b; 80's 5919).

A Policy covers one or more Standards, and each Standard (a topic) names its
parent with `policy:`. The Policy is written from **the Standards**, not from
the syntheses: it states intent and scope, then its body, and ends with a
"Standards under this Policy" section listing each Standard's title and owner
and where its file is. Between them it carries the sections a Policy is
expected to have (474): Roles & Responsibilities, Exceptions and Enforcement.

**Policy Statements are the body** (542; product's ruling (A), 7664): one
`### <Standard title>` per Standard, in the registry's order, and under it
one statement for each `##` section of that Standard that cites a
requirement (`owed_statements`): the section's name in bold, the obligation
in "must" language, the Standard's owner named. The model is given each
section's requirements, and writes the statements. 474's short section per
Standard is gone; the statements are the Standard's place in the Policy.

**What the model writes and what code writes.** The model drafts the prose:
Purpose, Scope, the statements, Exceptions and Enforcement. Code writes the
title, `<organization> <group> Policy`, and the first sentence of Purpose, the
group's registry description (547); each statement's closing citation, the
frameworks its section cites by name and never a control id; Roles &
Responsibilities, from the owners the registry names (a placeholder where one
is not named); and everything a reader will rely on to find the Standards: a
Standard the model left out gets a plain `###` naming it, and the closing
section is assembled from the files. A section the draft wrote that is only a
list of Standards, or is headed as a Standard the Policy doesn't govern, is
dropped and named, so there is one list and it is code's. **What code cannot
do** is write a statement: one the draft did not write is named in the run and
is a gap in the matrix (`content.matrix`), never filled. Nor can it edit a
sentence: a Standard outside the group that the draft's prose names is
reported, not removed (`AssembledPolicy.foreign`), and a statement the model
leads with one section's name but fills with another's content reads as that
section's.

**No control tags.** A Policy is read by the whole organization (80's ruling
on the Procedure, 5904, applied here): every tag-shaped span is removed from
the draft, those that resolve in the run's catalogs and those that don't
(each named in the run), and what a Policy rests on is the Standards it
names, and, for each statement, the frameworks code names.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.llm.base import LLMProvider
from policyforge.llm.prompts import Prompt, register
from policyforge.topics.registry import owner_name

#: Tokens for the Policy: one statement per cited Standard section, so it
#: grows with the sections (see `policy_tokens`).
BASE_TOKENS = 3072
PER_STATEMENT_TOKENS = 256
#: Sections per Standard where they aren't known yet (`build`'s estimate,
#: before the Standards are written). The 25 gpt-6-sol Standards in
#: policyforge-examples 607d8a97 owe 3 to 22 statements each, 213 in all.
ESTIMATED_STATEMENTS_PER_STANDARD = 12

#: The headings code gives the sections it orders or writes (474).
STATEMENTS_HEADING = "Policy Statements"
ROLES_HEADING = "Roles & Responsibilities"
EXCEPTIONS_HEADING = "Exceptions"
ENFORCEMENT_HEADING = "Enforcement"

#: What code writes under a section the draft left out, or could not be given
#: a fact for: a bracketed placeholder in the style of the prompt's own.
OWNER_PLACEHOLDER = "[Policy Owner Title]"
_EXCEPTIONS_PLACEHOLDER = (
    "An exception to this Policy is requested in writing from [Exception Approver Title], "
    "is approved for a stated period, and is recorded."
)
_ENFORCEMENT_PLACEHOLDER = (
    "Failure to follow this Policy may result in [Consequence, per HR policy]."
)

CLOSING_HEADING = "Standards under this Policy"

_POLICY_GROUP_SYSTEM_PROMPT = register(
    Prompt(
        name="generate.policy_group",
        version=3,
        text="""You are a compliance policy drafting engine. \
Draft one information security POLICY for one organization, from the \
Standards that sit under it. A Policy is signed by leadership and read by \
the entire organization; most readers have no compliance background and \
will never see a framework control ID. It states why the organization has \
these rules and who they apply to, and then, as its body, the obligations \
the program commits to: one statement for each section of each Standard \
listed for you. The Standards hold the technical detail.

Rules:
- Output portable, well-formed CommonMark markdown only: a single '#'
  document title, then '##' sections in this exact order: Purpose, Scope,
  Policy Statements, Exceptions, Enforcement.
  No Obsidian-style [[wikilinks]], no vault-relative-only paths.
- Purpose: 1-2 sentences, plain language, on why this policy exists.
- Scope: 1-2 sentences naming who and what it applies to.
- Policy Statements is the body of the Policy. Inside it, write one '###'
  heading for each Standard you are given, in the order given, headed
  exactly by that Standard's title as given. Under each, write one bullet
  for each section listed for that Standard, in the order listed, and no
  other bullets. A Standard listed with no sections gets its heading and no
  bullets.
- Each bullet begins with the section's name in bold, exactly as listed,
  then a colon: `- **Incident handling:** ...`. Then 1-3 sentences stating
  the program-level obligation that section's requirements set, in "must"
  language, naming the Standard's owner (given with the Standard) as the
  role accountable for it. Write it from that section's requirements only,
  at the level leadership commits to: not the thresholds, tools, steps or
  timelines, which the reader finds in the Standard.
- Never merge two sections into one bullet, never split one section into
  two bullets, and never skip a section, however short its requirements.
- Never cite a framework or a control ID, never name a framework in a
  bullet, and never write a citation in square brackets: code adds each
  bullet's framework names.
- Do not write any other section for a Standard: no '##' section per
  Standard and no summary of one. Its statements are its place in the
  Policy.
- Exceptions: 1-2 sentences saying how an exception is requested and
  approved, with the approver as a square-bracket placeholder unless it is
  given to you below.
- Enforcement: one sentence saying that failure to follow the Policy has
  consequences, with the consequence as a square-bracket placeholder.
- Do not write a section listing the Standards, and do not write a section
  for roles and responsibilities: code adds both.
- Never invent a specific fact (a named team, a named contact, a specific
  consequence) that isn't given to you below or in the Standards. Where a
  detail is missing, use a square-bracket placeholder in the same style as
  vendor placeholders, e.g. `[Security Team]` or `[Policy Owner Title]`,
  rather than making one up.
""",
    )
)


@dataclass
class GovernedStandard:
    """One Standard a Policy governs, as found in the content tree."""

    topic: str
    title: str
    owner: str
    #: The file, and its path from the content tree's root (for a link).
    path: Path
    relative: str
    #: Its frontmatter metadata and body.
    metadata: dict = field(default_factory=dict)
    body: str = ""


@dataclass
class PolicyGroup:
    """What `generate --policy` needs: the Policy, and its Standards found."""

    policy: object
    standards: list[GovernedStandard]
    #: Names of the files that would have to be generated first, when a topic
    #: that names the Policy has no Standard yet.
    missing: list[str] = field(default_factory=list)
    #: Standards two files claim, by topic.
    ambiguous: dict[str, list[str]] = field(default_factory=dict)
    #: The titles of the other Standards in the tree, which this Policy does
    #: not govern: a draft that names one is reported.
    others: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OwedStatement:
    """A `##` section of a Standard that cites a requirement: the Policy owes
    it one statement (542; product's ruling (A), 7664)."""

    #: The section's heading, as the Standard writes it, tags taken off.
    section: str
    #: Its requirement passages with every tag taken off: what the model
    #: writes the statement from.
    text: str
    #: Its passages' tags, Playbook tags off, in the order written.
    tags: tuple[str, ...]
    #: The catalogs those tags name, first cited first.
    catalogs: tuple[str, ...]


def owed_statements(body: str, scope) -> list[OwedStatement]:
    """The `##` sections of a Standard's body that cite a requirement, in order.

    **One rule with a Procedure's input** (536, `procedure_input`): a passage
    is a requirement when it holds a citation that resolves in `scope`; a
    Playbook tag is taken off it, and a passage citing only the Playbook is
    none. So a section that cites nothing (ownership, the list of Procedures)
    or only the Playbook owes no statement. Source blocks quote the catalogs
    and are not read. A `###` belongs to the `##` above it, since a statement
    is one per `##` section; one with no `##` above it is a section itself.
    Text under the title, before any section, is no section's.
    """
    from policyforge.content.sources import blank_source_blocks, cited_catalogs
    from policyforge.content.traceability import _clean_title, strip_tag_shaped
    from policyforge.generate.procedure_input import _passages, _requirement

    found: list[tuple[str, list[str], list[str]]] = []
    current: tuple[str, list[str], list[str]] | None = None
    depth = 0
    for kind, level, passage in _passages(blank_source_blocks(body).split("\n")):
        if kind == "heading":
            if level < 2:
                current = None
            elif current is None or level <= depth:
                current, depth = (_clean_title(passage[0], scope), [], []), level
                found.append(current)
            continue
        if current is None:
            continue
        text, kept, _only_playbook, _beyond = _requirement("\n".join(passage), scope, None)
        if kept:
            current[1].append(strip_tag_shaped(text)[0].rstrip())
            current[2].extend(kept)
    out: list[OwedStatement] = []
    for section, texts, tags in found:
        if not tags:
            continue
        catalogs: list[str] = []
        for tag in dict.fromkeys(tags):
            catalogs += [c for c in cited_catalogs(tag, scope) if c not in catalogs]
        out.append(
            OwedStatement(section, "\n".join(texts), tuple(dict.fromkeys(tags)), tuple(catalogs))
        )
    return out


def policy_slug(name: str) -> str:
    """The file stem a Policy is written under: the rule `synthesize` names a
    topic's file by, so a name reads the same on disk everywhere."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class PolicyGroupError(ValueError):
    """Why a Policy can't be drawn from its Standards, in the words to print."""


def load_group(name: str, topics_path: Path | None, content_dir: Path) -> PolicyGroup:
    """The Policy `--policy` names and the Standards under it (22, part 2b).

    Found before any model is built, and refused whole: a Policy drafted over
    a subset of its Standards would read as complete, so a topic that names the
    Policy but has no Standard in the content tree yet (or two) stops the run
    and says which. Below the CLI so the `boundary` tool reads the same group.
    """
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, load_registry

    path = topics_path or DEFAULT_TOPICS_PATH
    if not path.exists():
        raise PolicyGroupError(
            f"--policy reads the Policy and its topics from the registry, and {path} does "
            "not exist. Pass --topics."
        )
    registry = load_registry(path)
    policy = registry.policy(name)
    if policy is None:
        declared = ", ".join(repr(p.name) for p in registry.policies) or "none"
        raise PolicyGroupError(
            f"{path} declares no Policy named {name!r} (it declares: {declared})."
        )
    group = find_standards(registry, policy, content_dir)
    problems: list[str] = []
    if not registry.standards_of(policy.name):
        problems.append(f"No topic in {path} names Policy {policy.name!r}, so it has no Standards.")
    if group.missing:
        problems.append(
            f"Policy {policy.name!r} would be drafted over a subset: these topics name it but "
            "have no Standard in the content tree yet. Generate them first: "
            + ", ".join(group.missing)
        )
    for topic, files in group.ambiguous.items():
        problems.append(
            f"Topic {topic!r} has more than one Standard ({', '.join(files)}), so which one "
            f"Policy {policy.name!r} governs is not decided. Remove or retire all but one."
        )
    if problems:
        raise PolicyGroupError(chr(10).join(problems))
    return group


def find_standards(registry, policy, content_dir: Path) -> PolicyGroup:
    """The Standards whose topics name `policy`, found in `content_dir`.

    **One rule for finding a topic's Standard**, `edit.tree.select_topic_files`
    (22 part 2b, ba on PR 445): a file whose frontmatter says `topic:`, or one
    bound to the page the registry declares for the topic's Standard, which is
    what `pull` writes. Two rules would have `edit-topic` find a file that
    `generate --policy` calls missing. One topic with no Standard in the tree
    is `missing`, and one with two is `ambiguous`: both are named and refused
    by the caller, since drafting a Policy over a subset would read as
    complete.
    """
    from policyforge.content.tree import load_content_tree
    from policyforge.edit.tree import select_topic_files

    documents, _problems = load_content_tree(content_dir)
    standards = [d for d in documents if (d.tier or "").lower() == "standard"]
    by_path = {d.relative_path: d for d in standards}
    group = PolicyGroup(policy=policy, standards=[])
    governed: set[int] = set()
    for topic in registry.standards_of(policy.name):
        selection = select_topic_files(content_dir, topic, tiers={"standard"}, documents=documents)
        if "standard" in selection.ambiguous:
            group.ambiguous[topic.name] = selection.ambiguous["standard"]
            continue
        found = selection.files.get("standard")
        if found is None:
            group.missing.append(topic.name)
            continue
        document = by_path[found.relative]
        governed.add(id(document))
        group.standards.append(
            GovernedStandard(
                topic=topic.name,
                title=document.title,
                owner=owner_name(document.metadata.get("owner")) or topic.owner or "",
                path=document.path,
                relative=document.relative_path,
                metadata=dict(document.metadata),
                body=document.body,
            )
        )
    group.others = [d.title for d in standards if id(d) not in governed and d.title]
    return group


def group_content_class(group: PolicyGroup, config: dict):
    """What the Policy is drawn from, for the boundary check: **the most
    guarded class among its Standards** (the licensing boundary, 22 part 2b).

    A Standard says its own class where it states one (`content_class` or
    `generated_by.content_class`, the more guarded winning, an unreadable
    value counting as licensed), and is classified by where it lives
    otherwise, as `generate` classifies a synthesis written before the class
    traveled. An empty string as the class is refused there, as it is on a
    synthesis, and the refusal comes out of this function; a key with no value
    states nothing. One licensed Standard makes the
    Policy licensed: a Policy that restates it is its restatement."""
    from policyforge.content.provenance import declared_content_class, stamped_class
    from policyforge.llm import boundary

    ranked: list[tuple[int, str, str]] = []
    for standard in group.standards:
        said = declared_content_class(standard.metadata)
        if said:
            klass = stamped_class(said) or boundary.ORG_INTERNAL
            how = "its frontmatter says so"
        else:
            klass = boundary.classify_path(standard.path, config).klass
            how = "classified by where it lives"
        ranked.append((boundary.CONTENT_CLASSES.index(klass), klass, f"{standard.title}: {how}"))
    _rank, klass, why = max(ranked, key=lambda item: item[0])
    return boundary.ContentClassification(
        klass, f"the most guarded of {len(ranked)} Standard(s) under the Policy ({why})"
    )


def policy_tokens(standards: int, statements: int | None = None) -> int:
    """The Policy's token budget: `statements` owed across `standards`, or,
    before the Standards exist, an estimate per Standard."""
    if statements is None:
        statements = ESTIMATED_STATEMENTS_PER_STANDARD * max(standards, 1)
    return BASE_TOKENS + PER_STATEMENT_TOKENS * max(statements, 1)


def render_standards(group: PolicyGroup, scope) -> tuple[str, dict[str, list[OwedStatement]]]:
    """The Standards as the prompt shows them, and each one's owed statements
    by title.

    Each Standard is given as its title, its owner and the sections it owes a
    statement for, by name and in order, each with its requirement passages
    and no tags (`owed_statements`): what a statement is written from, as a
    Procedure is drafted from the same passages (536). Uncited text and
    source blocks, which quote the catalogs, are not given. Nothing is cut:
    a section the model was not shown would get a statement from nothing.
    No line is a markdown heading, so none reads as one to copy: the draft's
    `###` is the title alone.
    """
    parts: list[str] = []
    owed: dict[str, list[OwedStatement]] = {}
    for standard in group.standards:
        sections = owed[standard.title] = owed_statements(standard.body, scope)
        lines = [f"Standard: {standard.title}", f"Owner: {standard.owner or 'not recorded'}"]
        if not sections:
            lines.append("Sections: none cite a requirement, so write no bullets for it.")
        else:
            lines.append("Sections, one bullet each, in this order:")
            lines += [f"{n}. {s.section}" for n, s in enumerate(sections, 1)]
            for s in sections:
                lines += ["", f"Requirements of {s.section!r}:", s.text]
        parts.append("\n".join(lines))
    return "\n\n".join(parts), owed


def _group_prompt(org, group: PolicyGroup, standards_text: str) -> str:
    from policyforge.generate.policy_writer import _render_org

    policy = group.policy
    lines = [
        _render_org(org),
        "",
        f"Policy: {policy.name}",
    ]
    if policy.owner:
        lines.append(
            f"Accountable executive: {policy.owner}. Name this role where the document "
            "must say who answers for the Policy; do not write [Policy Owner] for it."
        )
    if policy.cadence:
        lines.append(f"Review cadence: {policy.cadence}.")
    if policy.description:
        lines.append(f"What it covers: {policy.description}")
    lines += [
        "",
        "The Standards under this Policy, in the order to write their '###' headings:",
        *[f"- {s.title}" for s in group.standards],
        "",
        "Each follows with its owner and its sections, each section with its requirements. "
        "Write one statement per section, at the level of an obligation, not the detail.",
        "",
        standards_text,
        "",
        f"Draft the Policy titled {policy.name!r} per the rules above.",
    ]
    return "\n".join(lines)


def group_drafting_request(
    org, group: PolicyGroup, standards_text: str, statements: int | None = None
) -> tuple[str, str, int]:
    """The (system, prompt, max_tokens) `generate_policy_group` sends, for a
    spend estimate (727)."""
    return (
        _POLICY_GROUP_SYSTEM_PROMPT,
        _group_prompt(org, group, standards_text),
        policy_tokens(len(group.standards), statements),
    )


def generate_policy_group(
    org,
    provider: LLMProvider,
    *,
    group: PolicyGroup,
    standards_text: str,
    statements: int | None = None,
) -> str:
    """The model's draft of one Policy over its Standards. `statements` is
    how many `render_standards` asks for, which sizes the budget."""
    if not group.standards:
        raise ValueError("the Policy has no Standards to be drafted from.")
    from policyforge.generate import document_shape
    from policyforge.llm import effort

    response = effort.call(
        provider,
        effort=effort.DRAFTING,
        system=_POLICY_GROUP_SYSTEM_PROMPT,
        shape=document_shape.flaw,
        prompt=_group_prompt(org, group, standards_text),
        temperature=0.2,
        max_tokens=policy_tokens(len(group.standards), statements),
    )
    return effort.document_text(response, what="Policy")


def _headings(markdown: str) -> list[tuple[int, int, str]]:
    """(line index, level, text) of each ATX heading outside a code fence."""
    found: list[tuple[int, int, str]] = []
    fence = ""
    for index, line in enumerate(markdown.split("\n")):
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = ""
            continue
        if marker:
            fence = marker.group(1)
            continue
        atx = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if atx:
            found.append((index, len(atx.group(1)), atx.group(2).strip()))
    return found


#: A leading number on a heading: `2.`, `2)`, `2.1`, `Section 2:`, `Part II -`, `a)`.
_NUMBERING_RE = re.compile(
    r"^(?:(?:section|part|chapter|article)\s+)?"
    r"(?:\d+(?:\.\d+)*[.):]?|[ivxlc]+[.):]|[a-z][.)])\s+",
    re.IGNORECASE,
)


def _key(text: str) -> str:
    """A heading or title as it is compared: markdown emphasis and a leading
    number taken off, case and spacing folded. A model numbers its sections
    (`## 2. Access Review Standard`) and a title is still that title."""
    text = re.sub(r"[`*_]", "", text)
    text = " ".join(text.split())
    text = _NUMBERING_RE.sub("", text, count=1)
    return text.strip(" :.-").casefold()


def _names(heading: str, title_key: str) -> bool:
    """Whether a heading is this Standard's: its title once numbering is off,
    optionally followed by more words (`... Standard (summary)`), or the
    title without its document type (`## Access Review` for `Access Review
    Standard`): a model heading a Policy section names the subject."""
    key = _key(heading)
    if (
        key == title_key
        or key == title_key + "s"
        or (bool(title_key) and key.startswith(title_key) and not key[len(title_key)].isalnum())
    ):
        return True
    subject = title_key.removesuffix(" standard").strip()
    return bool(subject) and subject != title_key and key in (subject, subject + "s")


_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_ITEM_SPLIT_RE = re.compile(r"\s+[" + chr(0x2014) + chr(0x2013) + r"-]\s+|:\s+")


def _item_names_a_standard(line: str, known: set[str]) -> bool:
    """Whether one list item is a reference to a Standard: its text, before an
    owner or a description (` - IAM`, `: covers vendors`), is a Standard's
    title or ends in `Standard(s)`. `- Access Review Standard owner: IAM` is a
    roles line that mentions one, not a reference to it."""
    match = _LIST_ITEM_RE.match(line)
    text = _LINK_RE.sub(r"\1", match.group(1) if match else line)
    key = _key(_ITEM_SPLIT_RE.split(text, maxsplit=1)[0])
    return key in known or bool(re.search(r"\bstandards?$", key))


_PROTECTED = {"purpose", "scope"}


def _section_end(heads, position: int, total: int) -> int:
    """The line index where the section opened by heads[position] ends."""
    level = heads[position][1]
    for later_index, later_level, _ in heads[position + 1 :]:
        if later_level <= level:
            return later_index
    return total


#: A statement: a list item at the margin whose text opens in bold (542).
_STATEMENT_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+(\*\*|__)(?P<lead>.+?)\1")
_FENCE_LINE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
#: Between a Standard's title and one of its sections, in the run's report and
#: in the matrix: a single right-pointing angle quotation mark.
SECTION_MARK = " \u203a "


def _lead_key(text: str) -> str:
    """A statement's bold lead, or a section's heading, as the two are
    matched: `_key`, with `&` read as `and`."""
    return " ".join(_key(text).replace("&", " and ").split())


def _fenced(lines: list[str]) -> set[int]:
    """The indices of the lines in a code fence, its markers included."""
    inside: set[int] = set()
    fence = ""
    for index, line in enumerate(lines):
        marker = _FENCE_LINE_RE.match(line)
        if fence:
            inside.add(index)
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = ""
        elif marker:
            fence = marker.group(1)
            inside.add(index)
    return inside


@dataclass(frozen=True)
class StandardStatements:
    """A Standard's place in a Policy, as the Policy's text has it."""

    #: The heading that names the Standard, and its line.
    heading: str
    line: int
    #: The line its section ends before.
    end: int
    #: Whether the heading is inside `## Policy Statements`, 542's layout; a
    #: section elsewhere is 474's, one `##` per Standard.
    in_statements: bool
    #: (bold lead as written, its first line, the line after its first
    #: paragraph) of each statement in the section, in order.
    statements: tuple[tuple[str, int, int], ...]


def _statements_span(body: str) -> tuple[int, int] | None:
    """(first line, line it ends before) of `## Policy Statements`."""
    heads = _headings(body)
    total = len(body.split("\n"))
    for position, (index, level, title) in enumerate(heads):
        if level == 2 and _key(title) in _STATEMENT_KEYS:
            return index, _section_end(heads, position, total)
    return None


def read_statements(body: str, titles) -> dict[str, StandardStatements]:
    """Each of `titles` the Policy `body` has a section for, with the
    statements in it: the one reader `assemble_policy` and the matrix
    (`content.matrix`) share.

    A Standard's section is a heading below the title that names it
    (`_names`): the one inside `## Policy Statements` where there is one, else
    the first. A statement is a list item at the margin, outside a code
    fence, whose text opens in bold (`- **Incident handling:** ...`), up to
    the section's end; its first paragraph runs to a blank line, a heading or
    another list item. A list item that does not open in bold is no
    statement: it can't be matched to a section.
    """
    lines = body.split("\n")
    heads = _headings(body)
    span = _statements_span(body)
    fenced = _fenced(lines)
    found: dict[str, StandardStatements] = {}
    for title in titles:
        key = _key(title)
        named = [
            (position, index, heading)
            for position, (index, level, heading) in enumerate(heads)
            if level >= 2 and _names(heading, key)
        ]
        inside = [n for n in named if span and span[0] < n[1] < span[1]]
        if not named:
            continue
        position, index, heading = (inside or named)[0]
        end = _section_end(heads, position, len(lines))
        statements: list[tuple[str, int, int]] = []
        at = index + 1
        while at < end:
            match = None if at in fenced else _STATEMENT_RE.match(lines[at])
            if match is None:
                at += 1
                continue
            stop = at + 1
            while (
                stop < end
                and stop not in fenced
                and lines[stop].strip()
                and not _LIST_ITEM_RE.match(lines[stop])
            ):
                stop += 1
            statements.append((match.group("lead"), at, stop))
            at = stop
        found[title] = StandardStatements(heading, index, end, bool(inside), tuple(statements))
    return found


def _into_statements(body: str, blocks: list[str]) -> str:
    """`body` with `blocks` at the end of its Policy Statements, or in a new
    `## Policy Statements` at its end when it has none."""
    span = _statements_span(body)
    if span is None:
        return body.rstrip() + f"\n\n## {STATEMENTS_HEADING}\n\n" + "\n\n".join(blocks)
    lines = body.split("\n")
    before = "\n".join(lines[: span[1]]).rstrip()
    after = "\n".join(lines[span[1] :]).strip()
    return before + "\n\n" + "\n\n".join(blocks) + (f"\n\n{after}" if after else "")


@dataclass
class AssembledPolicy:
    """The Policy text, and what assembling it changed or found."""

    text: str
    #: Standards the draft gave no section, so one was added.
    omitted: list[str] = field(default_factory=list)
    #: Citations that resolved in scope, and tag-shaped spans that did not, as
    #: written: both are taken out.
    tags_removed: list[str] = field(default_factory=list)
    tags_unresolved: list[str] = field(default_factory=list)
    #: Headings of sections the draft wrote that were a bare list of
    #: Standards: dropped, since code writes the one list.
    lists_dropped: list[str] = field(default_factory=list)
    #: Standards outside the group that the draft's prose names. Reported,
    #: not edited out: a sentence is the author's to fix.
    foreign: list[str] = field(default_factory=list)
    #: Sections code wrote because the draft had none: Exceptions, Enforcement.
    sections_added: list[str] = field(default_factory=list)
    #: The draft had no Policy Statements. Code cannot write commitments the
    #: Standards did not give it, so it is named, not filled.
    statements_missing: bool = False
    #: Standards whose owner is not named: each is a placeholder in Roles.
    owners_unnamed: list[str] = field(default_factory=list)
    #: The draft wrote its own Roles section: replaced by the registry's.
    roles_replaced: bool = False
    #: Statements owed (one per cited Standard section, `owed_statements`)
    #: and how many the draft wrote, each given its frameworks by code.
    statements_owed: int = 0
    statements_written: int = 0
    #: Standard and section (`SECTION_MARK` between) of each owed statement
    #: the draft did not write. Code never writes one: it is named, and the
    #: matrix shows the gap.
    statements_absent: list[str] = field(default_factory=list)
    #: Standard and lead of each statement whose bold lead names no section
    #: the Standard owes one for (a merged or renamed section): kept as
    #: written, with no frameworks.
    statements_unplaced: list[str] = field(default_factory=list)
    #: Standard and heading of each heading two or more of the Standard's
    #: sections share and cite different frameworks on: which section a
    #: statement under it was written for can't be said, so its statements
    #: are kept as written, with no frameworks (1086).
    statements_unattributed: list[str] = field(default_factory=list)


#: Headings a model gives the sections code orders, as `_key` folds them: the
#: word itself, optionally with `policy` in front, and the usual synonyms. A
#: heading is a slot only when its whole key is one of these (a heading that
#: merely begins with one is not) and it is not a Standard's (below), so a
#: Standard titled `Exception Management` is never taken (1d on PR 489).
_ROLES_KEYS = {
    "roles",
    "responsibilities",
    "roles and responsibilities",
    "roles & responsibilities",
}
_EXCEPTIONS_KEYS = {
    "exceptions",
    "exception",
    "policy exceptions",
    "exceptions and exemptions",
    "exceptions and waivers",
    "exemptions",
    "waivers",
}
_ENFORCEMENT_KEYS = {
    "enforcement",
    "policy enforcement",
    "compliance",
    "compliance and enforcement",
    "enforcement and compliance",
    "sanctions",
    "enforcement and sanctions",
    "violations",
    "consequences",
}
_STATEMENT_KEYS = {"policy statements", "policy statement", "statements", "policy commitments"}


def _slot(key: str, headings: dict[str, set[str]]) -> str | None:
    for heading, keys in headings.items():
        if key in keys:
            return heading
    return None


_TAKEN_SLOTS = {
    ROLES_HEADING: _ROLES_KEYS,
    EXCEPTIONS_HEADING: _EXCEPTIONS_KEYS,
    ENFORCEMENT_HEADING: _ENFORCEMENT_KEYS,
}


def _take_sections(body: str, governed: set[str]) -> tuple[str, dict[str, str]]:
    """The body without its Roles, Exceptions and Enforcement sections, and
    the last two as written (code orders them; the model's Roles is code's to
    write). Only a `##` section is taken, only one headed as a slot by name
    (`_slot`), and never one that is a governed Standard's: a `###` inside a
    Standard's own section is that Standard's. Two sections for one slot are
    kept as one, in the order written."""
    taken: dict[str, str] = {}
    while True:
        lines = body.split("\n")
        heads = _headings(body)
        found = None
        for position, (index, level, title) in enumerate(heads):
            if level != 2:
                continue
            if any(_names(title, g) for g in governed):
                continue
            heading = _slot(_key(title), _TAKEN_SLOTS)
            if heading:
                found = (heading, index, _section_end(heads, position, len(lines)))
                break
        if found is None:
            return body.rstrip() + "\n", taken
        heading, index, end = found
        section = "\n".join(lines[index + 1 : end]).strip()
        if heading == ROLES_HEADING:
            taken.setdefault(ROLES_HEADING, "")
        elif section:
            taken[heading] = (
                f"{taken[heading]}\n\n{section}"
                if heading in taken
                else f"## {heading}\n\n{section}"
            )
        body = "\n".join(lines[:index] + lines[end:])


def _roles_section(group: PolicyGroup) -> tuple[str, list[str]]:
    """Roles & Responsibilities, from the registry: who answers for the Policy
    and who owns each Standard, a placeholder where none is named. Code writes
    it, so a role is never one the model invented."""
    accountable = getattr(group.policy, "owner", "") or OWNER_PLACEHOLDER
    lines = [f"- **{accountable}** is accountable for this Policy and its review."]
    unnamed: list[str] = []
    for standard in group.standards:
        if not standard.owner:
            unnamed.append(standard.title)
        lines.append(f"- **{standard.owner or OWNER_PLACEHOLDER}** owns the {standard.title}.")
    return f"## {ROLES_HEADING}\n\n" + "\n".join(lines), unnamed


def policy_title(org_name: str, group_name: str) -> str:
    """`<org.name> <group name> Policy` (#547), or `<group name> Policy` when
    `org_name` is empty."""
    group = group_name.strip()
    if not re.search(r"\bpolicy$", group, re.IGNORECASE):
        group = f"{group} Policy"
    org = org_name.strip()
    return f"{org} {group}" if org else group


#: A line that opens a block other than a paragraph: indented code, a heading,
#: a quote, a table row, a list item, a fence, HTML, or a link or footnote
#: definition. The description is joined only to a paragraph; prefixed to one
#: of these, it would break it (`Desc. ### Objectives` is no heading).
_BLOCK_START_RE = re.compile(
    r"^(?: {4}|\t| {0,3}(?:#{1,6}(?:\s|$)|>|\||[-*+]\s|\d+[.)]\s|`{3}|~{3}|<|\[[^\]]*\]:))"
)
#: A thematic break (`---`, `* * *`, `___`), a block of its own.
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
#: A line that turns the text above it into something other than a paragraph:
#: a setext underline (`===`, `---`, a heading) or a table's delimiter row
#: (`---|---`, `|:--|`). `Desc. Overview` over `---` would be a heading.
_UNDERLINE_RE = re.compile(r"^(?:[ \t]*=+[ \t]*|[-|: \t]*-[-|: \t]*)$")


def _opens_block(lines: list[str], first: int, end: int) -> bool:
    """Whether the text at `lines[first]` is something other than a plain
    paragraph: a `_BLOCK_START_RE` block, a thematic break, or text whose
    lines up to the next blank one hold an `_UNDERLINE_RE` line. When unsure
    it says yes, since a paragraph of its own is safe ahead of anything."""
    if _BLOCK_START_RE.match(lines[first]) or _THEMATIC_BREAK_RE.match(lines[first]):
        return True
    for line in lines[first + 1 : end]:
        if not line.strip():
            return False
        if _UNDERLINE_RE.match(line):
            return True
    return False


def _escaped(sentence: str) -> str:
    """`sentence` with a backslash in front of a leading marker that would
    open a block (`# `, `- `, `> `, `1. ` ...), so it stays a sentence."""
    if not _BLOCK_START_RE.match(sentence):
        return sentence
    numbered = re.match(r"\d+(?=[.)])", sentence)
    cut = numbered.end() if numbered else 0
    return f"{sentence[:cut]}\\{sentence[cut:]}"


def with_purpose_description(markdown: str, description: str) -> str:
    """`markdown` with `description` as the first sentence of its `Purpose`
    section (#547), ahead of the model's text: joined to the section's first
    paragraph when that is plain text, or a paragraph of its own ahead of
    whatever else opens the section (`_opens_block`). A description that
    itself opens with a block marker (`# `, `1. `) is escaped so it stays a
    sentence. The section is the first `##` heading whose first word is
    Purpose (`Purpose and Scope` too). Unchanged when `description` is empty,
    or when the section already opens with it."""
    cleaned = " ".join(description.split())
    if not cleaned:
        return markdown
    sentence = _escaped(cleaned if cleaned[-1] in ".!?" else f"{cleaned}.")
    stem = cleaned.rstrip(".!?").casefold()

    lines = markdown.split("\n")
    heads = _headings(markdown)
    for position, (index, level, title) in enumerate(heads):
        if level == 2 and re.match(r"purpose\b", _key(title)):
            end = _section_end(heads, position, len(lines))
            first = next(
                (i for i in range(index + 1, end) if lines[i].strip()),
                None,
            )
            if first is None:
                lines[index + 1 : index + 1] = ["", sentence]
            elif lines[first].lstrip().casefold().startswith(stem):
                return markdown
            elif _opens_block(lines, first, end):
                lines[first:first] = [sentence, ""]
            else:
                lines[first] = f"{sentence} {lines[first].lstrip()}"
            return "\n".join(lines)

    # No Purpose heading in the draft: open one right below the `# ` title.
    title_idx = next((idx for idx, level, _ in heads if level == 1), None)
    insert_at = (title_idx + 1) if title_idx is not None else 0
    block = (
        ["", "## Purpose", "", sentence]
        if title_idx is not None
        else ["## Purpose", "", sentence, ""]
    )
    lines[insert_at:insert_at] = block
    return "\n".join(lines)


def _governs(title: str) -> str:
    return f"This Policy governs the {title}; its requirements are in that Standard."


def _with_frameworks(
    body: str, group: PolicyGroup, scope, names: dict[str, str]
) -> tuple[str, int, int, list[str], list[str], list[str]]:
    """`body` with each statement given its section's frameworks, and (owed,
    written, absent, unplaced, unattributed) as `AssembledPolicy` names them.

    A statement is matched to the section its bold lead names (`_lead_key`);
    the frameworks are the catalogs that section's own tags name, by
    `names` (the catalogs' `name:`), first cited first, written by code at
    the end of the statement's first paragraph. A statement no section
    matches is kept and named, and given none.

    The heading is all that ties a statement to its section (1086). Where two
    or more sections of one Standard share a heading, the order of the
    statements under it is no evidence of which is which: a model wrote them.
    So the frameworks are written only when those sections cite the same
    ones, in the first section's order; when they differ, no statement under
    that heading is given any, and the heading is named (`unattributed`).
    Written and absent go by statements: one statement for two sections is
    one written and one absent.
    """
    placed = read_statements(body, [s.title for s in group.standards])
    lines = body.split("\n")
    owed_count = written = 0
    absent: list[str] = []
    unplaced: list[str] = []
    unattributed: list[str] = []
    for standard in group.standards:
        owed = owed_statements(standard.body, scope)
        owed_count += len(owed)
        by_lead: dict[str, list[OwedStatement]] = {}
        for item in owed:
            by_lead.setdefault(_lead_key(item.section), []).append(item)
        stated: dict[str, int] = {}
        here = placed.get(standard.title)
        for lead, _start, stop in here.statements if here else ():
            key = _lead_key(lead)
            items = by_lead.get(key)
            if items is None:
                unplaced.append(f"{standard.title}{SECTION_MARK}{lead.strip(' :')}")
                continue
            stated[key] = stated.get(key, 0) + 1
            if len({frozenset(item.catalogs) for item in items}) > 1:
                anchor = f"{standard.title}{SECTION_MARK}{items[0].section}"
                if anchor not in unattributed:
                    unattributed.append(anchor)
                continue
            cited = "; ".join(names.get(c, c) for c in items[0].catalogs)
            if cited:
                lines[stop - 1] = lines[stop - 1].rstrip() + f" *Frameworks: {cited}.*"
        seen: dict[str, int] = {}
        for item in owed:
            key = _lead_key(item.section)
            seen[key] = seen.get(key, 0) + 1
            if seen[key] <= stated.get(key, 0):
                written += 1
            else:
                absent.append(f"{standard.title}{SECTION_MARK}{item.section}")
    return "\n".join(lines), owed_count, written, absent, unplaced, unattributed


def assemble_policy(
    draft: str,
    group: PolicyGroup,
    scope,
    *,
    link_from: Path,
    framework_names: dict[str, str] | None = None,
    org_name: str = "",
) -> AssembledPolicy:
    """The Policy: the draft with code's structure on it.

    - every tag-shaped span is taken out: those that resolve in `scope`, and
      those that don't (`strip_tag_shaped`), both returned as written;
    - the title is `<org_name> <group name> Policy` (`policy_title`), whatever
      the draft's `# ` title was or when it had none (#547);
    - the group's registry description is the first sentence of Purpose
      (`with_purpose_description`); a section is opened for it when the draft
      has no Purpose;
    - a section that is the closing list is dropped, whatever it is headed:
      the exact heading, or any section that is only a list naming Standards.
      Code writes the closing list. So is a section headed as a Standard the
      group doesn't govern, at any level (one outside the group, or one no
      file holds), unless it holds a governed Standard's own section;
    - a Standard has its section when a heading below the title is its title
      (numbering and emphasis ignored, at any level); one with none is given
      a plain `###` under Policy Statements that names it, and so is one
      whose section the draft left empty;
    - each statement under a Standard's section is given its section's
      frameworks (`_with_frameworks`); an owed statement the draft did not
      write is named, never written (542);
    - the closing section lists each Standard by title with its owner and a
      link to its file, relative to `link_from`, the Policy's directory;
    - a Standard outside the group that the remaining prose names is
      returned, so the run can say so.

    `framework_names` maps a catalog to the name a statement gives it; the
    catalogs' own `name:` on disk when not given.
    """
    from urllib.parse import quote

    from policyforge.content.traceability import strip_tag_shaped, strip_tags

    text, removed = strip_tags(draft, scope)
    text, unresolved = strip_tag_shaped(text)
    text = re.sub(r"[ \t]+\n", "\n", text)

    governed = {_key(s.title) for s in group.standards}
    known = governed | {_key(title) for title in group.others}
    dropped: list[str] = []

    # Closing lists the model wrote, whatever they are headed. One at a time:
    # the headings are read again after each cut.
    while True:
        lines = text.split("\n")
        heads = _headings(text)
        cut = None
        for position, (index, level, title) in enumerate(heads):
            if level < 2 or _key(title) in _PROTECTED:
                continue
            if any(_names(title, g) for g in governed):
                continue
            # A section headed as a Standard: one outside the group, or one no
            # file holds (`## Physical Security Standard`). The Policy doesn't
            # govern it, so it has no section here.
            as_standard = any(_names(title, k) for k in known - governed if k) or bool(
                re.search(r"\bstandards?$", _key(title))
            )
            end = _section_end(heads, position, len(lines))
            # A parent (`## Standards`) holding a governed Standard's own
            # section is not cut: its child is the Standard's.
            if any(
                _names(child, g)
                for child_index, _, child in heads[position + 1 :]
                if child_index < end
                for g in governed
            ):
                continue
            body = [line for line in lines[index + 1 : end] if line.strip()]
            exact = _key(title) == _key(CLOSING_HEADING)
            only_list = (
                level == 2 and bool(body) and all(_LIST_ITEM_RE.match(line) for line in body)
            )
            names_standards = only_list and all(
                _item_names_a_standard(line, known) for line in body
            )
            if exact or names_standards or as_standard:
                cut = (index, end, title)
                break
        if cut is None:
            break
        index, end, title = cut
        dropped.append(title)
        text = "\n".join(lines[:index] + lines[end:])

    body = text.rstrip()
    heads = _headings(body)
    if not any(level == 1 for _, level, _ in heads):
        body = f"# {group.policy.name}\n\n{body.lstrip()}"
    from policyforge.generate.segment_procedures import with_title

    body = with_title(body, policy_title(org_name, group.policy.name))
    body = with_purpose_description(body, group.policy.description)
    heads = _headings(body)

    # Standards outside the group that the prose names, before code's own
    # sections and list are added.
    foreign = [
        title
        for title in group.others
        if _key(title) and _key(title) not in governed and _key(title) in _key(body)
    ]

    # Whether the draft wrote Policy Statements, asked before code adds one.
    statements_missing = _statements_span(body) is None
    below_title = [title for _, level, title in heads if level >= 2]
    omitted: list[str] = []
    stubs: list[str] = []
    for standard in group.standards:
        key = _key(standard.title)
        if any(_names(title, key) for title in below_title):
            continue
        omitted.append(standard.title)
        stubs.append(f"### {standard.title}\n\n{_governs(standard.title)}")
    if stubs:
        body = _into_statements(body, stubs)
    # A Standard's section the draft left empty, as it does for one that owes
    # no statement, says what the Policy governs, as code's own section does.
    lines = body.split("\n")
    placed = read_statements(body, [s.title for s in group.standards])
    for title, place in sorted(placed.items(), key=lambda item: -item[1].line):
        if not any(line.strip() for line in lines[place.line + 1 : place.end]):
            lines[place.line + 1 : place.end] = ["", _governs(title), ""]
    body = "\n".join(lines).rstrip()
    if framework_names is None:
        from policyforge.content.matrix import _display_names

        framework_names = _display_names(None)
    body, owed, written, absent, unplaced, unattributed = _with_frameworks(
        body, group, scope, framework_names
    )

    items = []
    for standard in group.standards:
        link = quote(os.path.relpath(standard.path, link_from).replace(os.sep, "/"), safe="/")
        owner = f" \u2014 {standard.owner}" if standard.owner else ""
        items.append(f"- [{standard.title}]({link}){owner}")
    body, taken = _take_sections(body, governed)
    sections_added: list[str] = []
    for heading, placeholder in (
        (EXCEPTIONS_HEADING, _EXCEPTIONS_PLACEHOLDER),
        (ENFORCEMENT_HEADING, _ENFORCEMENT_PLACEHOLDER),
    ):
        if heading not in taken:
            taken[heading] = f"## {heading}\n\n{placeholder}"
            sections_added.append(heading)
    roles_replaced = ROLES_HEADING in taken
    roles, unnamed = _roles_section(group)
    closing = f"## {CLOSING_HEADING}\n\n" + "\n".join(items)
    # The order a Policy reads in: statements and Standards as written, then
    # roles, exceptions, the list of Standards, and enforcement.
    body = "\n\n".join(
        [body.rstrip(), roles, taken[EXCEPTIONS_HEADING], closing, taken[ENFORCEMENT_HEADING]]
    )
    body += "\n"
    return AssembledPolicy(
        text=body,
        omitted=omitted,
        tags_removed=removed,
        tags_unresolved=unresolved,
        lists_dropped=dropped,
        foreign=foreign,
        sections_added=sections_added,
        statements_missing=statements_missing,
        owners_unnamed=unnamed,
        roles_replaced=roles_replaced,
        statements_owed=owed,
        statements_written=written,
        statements_absent=absent,
        statements_unplaced=unplaced,
        statements_unattributed=unattributed,
    )
