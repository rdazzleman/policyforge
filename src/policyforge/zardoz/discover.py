"""Proposing a topic registry from a space or a content tree nobody has cataloged.

The registry is the spine of everything downstream — coverage, synthesis,
ownership, `edit-topic`, the trusted half of the corpus — and writing one by
hand for an existing wiki means reading sixty pages and deciding which
belong together. That is a tedious afternoon, and it is the barrier between
"we have a Confluence space" and any of this being useful.

Most of the grouping is already written down, just not as data. A governance
space names its pages by convention (*Access Control Policy*, *Access
Control Standard*), nests them under a parent, labels them, and cites the
same control family throughout a related set. Those signals are exact, they
are free, and they group the great majority of a real space without a model
being involved at all.

The LLM is used only for the residue — the pages the conventions did not
reach. That ordering matters for cost and for trust: a proposal you can
check is one where most rows have a reason you can point at, and "these two
pages share a title stem and cite AC-2" is a better reason than "a model
thought so".

**Ownership is never guessed.** Every proposed topic gets `[UNASSIGNED]`.
Nothing in a document reliably says which team is accountable for it —
authorship is not ownership, and the last person to edit a page is usually
neither — and a wrong owner in a compliance artifact is worse than a blank
one, because a blank one gets filled in and a wrong one gets believed.

**A content tree says more than a space does (722).** A file can name its
topic and its tier outright, and `synthesize` names a topic's files after it,
so `group_tree_files` reads those before it falls back on a title. Titles in a
real tree don't line up: "Brindlecove Health, Inc. Asset Management Procedure" and
"Asset Management Standard: Brindlecove Health, Inc." are one topic. A tree's
proposal carries no `confluence:` block, because `zardoz sync` finds a file's
topic by the file's `topic:` or its name, and a page lookup would name pages
that don't exist.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from policyforge.llm.prompts import Prompt, register
from policyforge.topics.registry import UNASSIGNED

from .retrieve import _NIST_ID_RE

#: Tier words stripped from a page title to find the subject underneath, so
#: that "Access Control Policy" and "Access Control Standard" land together.
_TIER_WORDS = {
    "policy": "policy",
    "policies": "policy",
    "standard": "standard",
    "standards": "standard",
    "procedure": "procedure",
    "procedures": "procedure",
    "sop": "procedure",
    "runbook": "procedure",
    "guideline": "standard",
    "guidelines": "standard",
}

#: Words that carry no subject and would otherwise become the topic name.
_NOISE_WORDS = """
    the a an and or of for to in on at is are our your their this that
    v1 v2 draft final wip copy new old
    """
_NOISE = frozenset(_NOISE_WORDS.split())

#: What holds a title's word together beyond letters, marks and digits, in any script.
_WORD_JOINERS = "&/'\u2019"

#: Why the proposal's owners are blank, by what it was read from. A file can
#: declare an `owner:`, so a tree's report can't say that nothing in it does.
_OWNERS_LEFT_BLANK = {
    "page": "Nothing in a page reliably says which team is accountable for it, and a "
    "wrong owner in a compliance artifact is worse than a blank one — a blank one gets "
    "filled in.",
    "file": "A file's own `owner:` isn't copied here, and `zardoz sync` still reads it. "
    "A wrong owner in a compliance artifact is worse than a blank one — a blank one gets "
    "filled in.",
}

#: The same, as `render_registry`'s header says it.
_REGISTRY_OWNERS = {
    "page": f"# Every owner is {UNASSIGNED}: nothing in a page reliably says which\n"
    "# team is accountable for it, and guessing one into a compliance\n",
    "file": f"# Every owner is {UNASSIGNED}: a file's own `owner:` isn't copied here,\n"
    "# and guessing one into a compliance\n",
}


@dataclass
class ProposedTopic:
    """One candidate topic, with the evidence that produced it."""

    name: str
    pages: list[tuple[str, str]] = field(default_factory=list)
    nist_controls: list[str] = field(default_factory=list)
    space: str = ""
    #: Why these pages were grouped, in a form a reviewer can check.
    evidence: str = ""
    #: Pages that found their tier held, as `(tier, page)`, so not in `pages`.
    taken: list[tuple[str, str]] = field(default_factory=list)

    @property
    def owner(self) -> str:
        return UNASSIGNED

    def as_yaml_block(self) -> dict:
        block = {
            "name": self.name,
            "owner": UNASSIGNED,
            "nist_controls": self.nist_controls,
        }
        # No space means the pages are a content tree's files (722).
        if self.pages and self.space:
            block["confluence"] = {
                "space": self.space,
                "pages": dict(self.pages),
            }
        return block


@dataclass
class DiscoveryReport:
    topics: list[ProposedTopic] = field(default_factory=list)
    #: Pages no signal could place. Listed rather than forced into a topic:
    #: a wrong grouping is harder to spot than an absent one.
    unplaced: list[str] = field(default_factory=list)
    pages_seen: int = 0
    #: What the proposal was read from, in the report's words: "page" or "file".
    unit: str = "page"
    #: Files that couldn't be read, as `(path, why)`. A proposal from the rest
    #: looks complete, so it says what it didn't see.
    unread: list[tuple[str, str]] = field(default_factory=list)
    #: Unplaced files the boundary keeps from the configured model: a ceiling
    #: `llm.boundary` tightened (licensed content is sent, with its notice).
    kept_from_model: list[str] = field(default_factory=list)
    #: Why an unplaced file is unplaced, where something more than "nothing placed it"
    #: is known.
    unplaced_why: dict[str, str] = field(default_factory=dict)
    #: Proposed files `zardoz sync` won't put under their topic, as `(path, line)`:
    #: the frontmatter line that would.
    needs_topic: list[tuple[str, str]] = field(default_factory=list)
    #: What the model placed under a topic already proposed, as `(page or file, topic)`.
    merged: list[tuple[str, str]] = field(default_factory=list)

    def format_report(self) -> str:
        unit = self.unit
        lines = [f"Proposed {len(self.topics)} topic(s) from {self.pages_seen} {unit}(s):", ""]
        width = max((len(t.name) for t in self.topics), default=0)
        for topic in self.topics:
            tiers = ", ".join(tier for tier, _ in topic.pages if tier) or "no tier"
            anchors = ", ".join(topic.nist_controls[:4]) or "no citations found"
            lines.append(f"  {topic.name.ljust(width)}  {UNASSIGNED}  [{tiers}]  {anchors}")
            if topic.evidence:
                lines.append(f"  {' ' * width}  ({topic.evidence})")

        if self.unplaced:
            lines += ["", f"{len(self.unplaced)} {unit}(s) no convention placed:"]
            lines += [
                f"  {title}: {self.unplaced_why[title]}"
                if title in self.unplaced_why
                else f"  {title}"
                for title in self.unplaced[:20]
            ]
            if len(self.unplaced) > 20:
                lines.append(f"  ... and {len(self.unplaced) - 20} more")

        if self.merged:
            lines += [
                "",
                f"{len(self.merged)} {unit}(s) the model placed under a topic already proposed, "
                "so they joined it:",
            ]
            lines += [f"  {placed} -> {name}" for placed, name in self.merged]

        taken = [(topic, tier, page) for topic in self.topics for tier, page in topic.taken]
        if taken:
            lines += ["", f"{len(taken)} {unit}(s) not placed: the tier is taken:"]
            lines += [
                f"  {page} ({tier} of {topic.name} is already {dict(topic.pages)[tier]}); "
                "make it its own topic, or merge the pages"
                for topic, tier, page in taken
            ]

        if self.kept_from_model:
            lines += [
                "",
                f"{len(self.kept_from_model)} of those the boundary keeps from the "
                "configured model, so it wasn't asked about them:",
            ]
            lines += [f"  {path}" for path in self.kept_from_model]

        if self.needs_topic:
            lines += [
                "",
                "`zardoz sync` trusts a file by its own `topic:` or its name, never by this "
                f"proposal. To reach their topics, {len(self.needs_topic)} file(s) need this "
                "line in their frontmatter, replacing any `topic:` already there:",
            ]
            lines += [f"  {path}  {line}" for path, line in self.needs_topic]

        if self.unread:
            lines += ["", f"{len(self.unread)} file(s) could not be read, and aren't in this:"]
            lines += [f"  {path}: {why}" for path, why in self.unread]

        lines += ["", f"Every owner is {UNASSIGNED}. {_OWNERS_LEFT_BLANK[unit]}"]
        return "\n".join(lines)


def _title_words(title: str) -> list[str]:
    """A title's words: `Contr\u00f4le` is one, and a dash or an underscore is none."""
    return "".join(
        char if char in _WORD_JOINERS or unicodedata.category(char)[0] in "LMN" else " "
        for char in title
    ).split()


def split_title(title: str) -> tuple[str, str]:
    """Split a page title into `(subject, tier)`.

    "Access Control Standard" -> ("Access Control", "standard"). A title with
    no tier word yields an empty tier, which is what marks it as a page the
    naming convention did not reach.
    """
    words = _title_words(title)
    if not words:
        return title.strip(), ""

    tier = ""
    kept: list[str] = []
    for word in words:
        mapped = _TIER_WORDS.get(word.lower())
        if mapped and not tier:
            tier = mapped
            continue
        kept.append(word)

    subject = " ".join(w for w in kept if w.lower() not in _NOISE).strip()
    return (subject or title.strip()), tier


def _anchor_controls(bodies: list[str]) -> list[str]:
    """The controls a group of pages cites, as the ids a topic would anchor.

    Each citation becomes the control it hangs off, by the one rule topics
    use (`topics.anchoring`, #377): `AC-2(1)` proposes `AC-2`, `Govern 1.1`
    proposes `Govern 1`, and a Playbook action proposes nothing, because a
    topic owns nothing in the Playbook. Ordered by how often they appear, so
    the anchors a reviewer sees first are the ones the pages are about.

    **Two readings, because the rule reads the framework.** An 800-53 id is
    recognizable by its shape anywhere on a page: in `[NIST 800-53 AC-2]`,
    in the house shorthand `[NIST AC-2]`, and in a sentence naming `AC-2`
    with no tag. So 800-53 is read from the whole text, as it always was.
    Every other catalog's ids are recognizable only by the tag that names
    the catalog (`Govern 1.1` is the AI RMF Core or the Playbook depending
    on it), so those are read from tags. Reading only 800-53 shapes is why
    an AI governance page proposed no anchor at all (#345).
    """
    from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework
    from policyforge.topics.anchoring import anchor_keys, parent_of
    from policyforge.topics.satisfies import parse_citations

    counts: Counter = Counter()
    for body in bodies:
        cited = [("NIST 800-53", m.group(1).upper()) for m in _NIST_ID_RE.finditer(body)]
        cited += [
            (framework, requirement_id)
            for framework, requirement_id, _, _ in parse_citations(body)
            if normalize_framework(framework) != NIST_ANCHOR
        ]
        for framework, requirement_id in cited:
            if anchor_keys(requirement_id, framework):
                counts[parent_of(requirement_id, framework) or requirement_id] += 1
    return [control for control, _ in counts.most_common()]


def _place(topic: ProposedTopic, pages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Add `pages` to `topic`, one to a tier, and return those that went in. `pages:` holds
    one page to a tier and every reader is written to that: a key such as `standard-2` is
    a tier none of them knows, so `check` passed an invented citation (768/10715). A tree
    writes no `pages:`, and the files it groups by `topic:` or by name don't come here, so
    a tree's topic can hold two of a tier. A file only the model can place does, and one
    with a tier, which takes a slug of only `-` and `_`, is held to this as a page is."""
    placed = []
    for tier, page in pages:
        if tier and any(tier == held for held, _ in topic.pages):
            topic.taken.append((tier, page))
        else:
            topic.pages.append((tier, page))
            placed.append((tier, page))
    return placed


def group_by_convention(pages) -> tuple[list[ProposedTopic], list]:
    """Group pages by the naming convention their titles already follow.

    Returns `(topics, leftovers)`. A subject with a tiered page is a topic; a
    page whose title carries no tier word is left for the caller to place
    another way, because "Laptop Encryption" alone is as likely to be a
    runbook somebody filed here as a governance document. Two subjects `parse_topics`
    would refuse as one name, the same when lowercased, are one topic, under the first
    spelling; a slug would make one of `R&D` and `R D`, and of any two names in a script it
    drops, and say nothing.
    """
    by_subject: dict[str, list] = {}
    names: dict[str, str] = {}
    leftovers = []
    for page in pages:
        subject, tier = split_title(page.title)
        if not tier:
            leftovers.append(page)
            continue
        key = subject.strip().lower()
        names.setdefault(key, subject)
        by_subject.setdefault(key, []).append((tier, page))

    topics = []
    for key, entries in sorted(by_subject.items(), key=lambda item: names[item[0]]):
        subject = names[key]
        topic = ProposedTopic(name=subject)
        placed = _place(topic, [(tier, page.title) for tier, page in entries])
        bodies = {page.title: page.storage_body for _, page in entries}
        topic.nist_controls = _anchor_controls([bodies[title] for _, title in placed])
        topic.evidence = f"{len(placed)} page(s) sharing the title stem {subject!r}"
        topics.append(topic)
    return topics, leftovers


_CLUSTER_TASK = """You group Confluence page titles into candidate \
information-security topics.

A topic is a coherent operational process that one team could own end to end
— access review, backup and restore, vendor risk. It is not a control
family, and it is not one document.
"""

#: Said two ways, because the two get asked of different models.
#:
#: A provider that can be held to `CLUSTER_SCHEMA` is *going* to emit JSON
#: whatever the prompt says, so asking it for one-topic-per-line would leave
#: it obeying a grammar while reading an instruction that contradicts it.
#: One that cannot is still working from the line format it has always used.
_CLUSTER_LINES = """
Return one topic per line, in exactly this format and nothing else:

Topic Name: Page Title One | Page Title Two
"""

_CLUSTER_JSON = """
Return a topic per entry, each with the exact page titles that belong to it.
"""

_CLUSTER_RULES = """
Rules:
1. Use only the titles given. Never invent a page, and never split or
   reword a title.
2. Every title appears at most once, under one topic.
3. Leave a title out entirely if it does not belong with anything. A page
   that is genuinely on its own is a normal outcome and better than a topic
   invented to hold it.
4. Name the topic after the process, not the document. "Access Review", not
   "Access Review Standard".
5. Prefer fewer, broader topics. Around 25 is the ceiling for a whole
   organization, so a space of forty pages should not yield forty topics."""

#: Registered separately, because they are two prompts. A fingerprint over
#: the shared rules alone would report no change when the half that differs
#: between them changed, which is the only half a reader would be surprised
#: by.
CLUSTER_SYSTEM_PROMPT = register(
    Prompt(
        name="zardoz.cluster.lines",
        version=1,
        text=_CLUSTER_TASK + _CLUSTER_LINES + _CLUSTER_RULES,
    )
)
CLUSTER_SYSTEM_PROMPT_JSON = register(
    Prompt(
        name="zardoz.cluster.json",
        version=1,
        text=_CLUSTER_TASK + _CLUSTER_JSON + _CLUSTER_RULES,
    )
)

#: What the line format was asking for, said in a way a title cannot break.
#:
#: A page called "Access Review: Quarterly" or "Backup | Restore" is not
#: exotic in a Confluence space, and under the line format it parses as a
#: topic name or as two titles. Both failures are silent — a dropped page
#: looks exactly like a page the model chose to leave out, which rule 3
#: makes a normal outcome. Here a title is one array element and the
#: delimiter question does not arise.
CLUSTER_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "topic_clusters",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "topics": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "titles": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["name", "titles"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["topics"],
            "additionalProperties": False,
        },
    },
}


def _parse_clusters(text: str, titles: set[str]) -> list[tuple[str, list[str]]]:
    """Read the model's groupings back, keeping only real page titles.

    A title the model invented or reworded is dropped rather than trusted:
    the whole file is about to be turned into page lookups, and a title that
    does not exist becomes a skip nobody can explain later.

    Both shapes are read here rather than in two functions, because which
    one arrives is a property of the provider and not of the caller, and a
    schema-constrained model that answers in prose anyway — or a prose model
    that volunteers JSON — should not be a crash either way.
    """
    lookup = {title.lower(): title for title in titles}

    def keep(name: str, members) -> tuple[str, list[str]] | None:
        found = [
            lookup[str(m).strip().lower()] for m in members if str(m).strip().lower() in lookup
        ]
        name = name.strip().lstrip("-*0123456789. ").strip()
        return (name, found) if name and found else None

    parsed = _as_json(text)
    if parsed is not None:
        entries = []
        for topic in parsed.get("topics") or []:
            if not isinstance(topic, dict):
                continue
            kept = keep(str(topic.get("name", "")), topic.get("titles") or [])
            if kept:
                entries.append(kept)
        return entries

    clusters: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        kept = keep(name, rest.split("|"))
        if kept:
            clusters.append(kept)
    return clusters


def _as_json(text: str) -> dict | None:
    """The reply as an object, or None if it plainly isn't one."""
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def cluster_leftovers(pages, provider) -> tuple[list[ProposedTopic], list]:
    """Ask a model to group the pages no convention reached."""
    if not pages or provider is None:
        return [], list(pages)

    from policyforge.llm import effort
    from policyforge.llm._inline_thinking import ReasoningBudgetExhausted
    from policyforge.llm.base import EmptyReply, TruncatedResponse

    by_title = {page.title: page for page in pages}
    shaped = effort.accepts_schema(provider)
    try:
        response = effort.call_shaped(
            provider,
            schema=CLUSTER_SCHEMA,
            effort=effort.CLUSTERING,
            system=CLUSTER_SYSTEM_PROMPT_JSON if shaped else CLUSTER_SYSTEM_PROMPT,
            prompt="TITLES\n\n" + "\n".join(sorted(by_title)) + "\n\nGroup these into topics.",
            temperature=0.0,
            max_tokens=1500,
        )
    except (ReasoningBudgetExhausted, TruncatedResponse, EmptyReply) as exc:
        exc.args = (
            f"{exc} Use another model, or pass --no-llm to get the convention groups "
            "with no model.",
        )
        raise

    topics: list[ProposedTopic] = []
    placed: set[str] = set()
    for name, members in _parse_clusters(response.text, set(by_title)):
        chosen = [by_title[title] for title in members if title not in placed]
        if not chosen:
            continue
        placed.update(page.title for page in chosen)
        topics.append(
            ProposedTopic(
                name=name,
                pages=[("standard", page.title) for page in chosen],
                nist_controls=_anchor_controls([page.storage_body for page in chosen]),
                evidence="grouped by the model; no title convention applied",
            )
        )

    return topics, [page for page in pages if page.title not in placed]


def _cited_text(doc) -> str:
    """What a file itself cites: its citations as every reader reads them
    (`cited_body`), without the catalog text its source blocks quote, whose
    cross-references are the catalog's and not this document's."""
    from policyforge.content.sources import blank_source_blocks

    return blank_source_blocks(doc.cited_body)


def _topic_key(name: str) -> str:
    """What makes two names one topic. `parse_topics` refuses two names the same when
    lowercased, and a name with no letter `slugify` keeps has an empty slug, so the
    lowercased name stands in for it: no two names it refuses get two keys."""
    from .corpus import slugify

    return slugify(name) or name.strip().lower()


def _merge_model_groups(topics, groups, *, text_of, unit: str) -> list[tuple[str, str]]:
    """Add the model's groups to `topics`; a group named after a topic already here joins
    it, files and anchors, keeping the first spelling. Returns what joined, as
    `(page or file, topic)`.

    `parse_topics` refuses two names the same when lowercased, and a proposal it refuses
    leaves every file in a tree untrusted at `sync`; `sync` reads a name by its slug, so
    two names with one slug are one topic to it. A topic of the very name goes first,
    since two can share a slug. A page whose tier the topic holds doesn't join (`_place`).
    """
    by_name = {topic.name.strip().lower(): topic for topic in topics}
    by_key: dict[str, ProposedTopic] = {}
    for topic in topics:
        by_key.setdefault(_topic_key(topic.name), topic)
    merged = []
    for group in groups:
        same = by_name.get(group.name.strip().lower()) or by_key.get(_topic_key(group.name))
        pages, group.pages = group.pages, []
        if same is None:
            placed = _place(group, pages)
            if group.taken:
                group.nist_controls = _anchor_controls([text_of(page) for _, page in placed])
            by_name[group.name.strip().lower()] = by_key[_topic_key(group.name)] = group
            topics.append(group)
            continue
        placed = _place(same, pages)
        if not placed:
            continue
        merged += [(page, same.name) for _, page in placed]
        joined = ", ".join(page for _, page in same.pages)
        same.evidence = f"{len(same.pages)} {unit}(s): {joined}; grouped by the model"
        same.nist_controls = _anchor_controls([text_of(page) for _, page in same.pages])
    return merged


def _sync_reaches(doc, name: str) -> bool:
    """Whether `zardoz sync` puts a file under the topic `name`: its own reading. One name
    asks all of it, since proposals sharing a slug were merged (`_topic_key`)."""
    from .corpus import claimed_topic

    return claimed_topic(doc, [name]) == name


def _topic_line(name: str) -> str:
    """`topic: <name>` as frontmatter reads it: a name with a colon in it needs quotes."""
    import yaml

    return yaml.safe_dump({"topic": name}, allow_unicode=True, width=1_000_000).strip()


def group_tree_files(documents) -> tuple[list[ProposedTopic], list]:
    """Group a content tree's files by what they say about themselves.

    Returns `(topics, leftovers)`. A file's topic, strongest signal first: its
    own `topic:`; its name when a tier directory or `tier:` says it's a
    governance document, the name `zardoz sync` matches a topic by; the title
    convention `group_by_convention` reads. A file with none of those is left
    for the caller, as a page with no tier word is.
    """
    from policyforge.content.tree import _title_from_slug

    groups: dict[str, list] = {}
    names: dict[str, str] = {}
    leftovers = []
    for doc in documents:
        subject, worded = split_title(doc.title)
        # A blank `topic:` says nothing, and a blank name is one the registry refuses.
        declared = doc.topic if doc.topic.strip() else ""
        name = declared or (_title_from_slug(doc.slug) if doc.tier else subject if worded else "")
        if not name:
            leftovers.append(doc)
            continue
        key = _topic_key(name)
        groups.setdefault(key, []).append((doc.tier or worded, doc))
        # A declared name wins over one spelled from a file name.
        if declared or key not in names:
            names[key] = name

    topics = []
    for key, entries in groups.items():
        paths = [doc.relative_path for _, doc in entries]
        topics.append(
            ProposedTopic(
                name=names[key],
                pages=[(tier, doc.relative_path) for tier, doc in entries],
                nist_controls=_anchor_controls([_cited_text(doc) for _, doc in entries]),
                evidence=f"{len(paths)} file(s): {', '.join(paths)}",
            )
        )
    return topics, leftovers


@dataclass
class _TreePage:
    """A leftover file, as `cluster_leftovers` reads a page."""

    title: str
    storage_body: str
    doc: object


def _tree_pages(documents) -> list[_TreePage]:
    """Each file under a title of its own: `cluster_leftovers` keys on the title,
    and two files in a tree can share one, as two pages in a space can't."""
    counts = Counter(doc.title for doc in documents)
    return [
        _TreePage(
            title=doc.title if counts[doc.title] == 1 else f"{doc.title} ({doc.relative_path})",
            storage_body=_cited_text(doc),
            doc=doc,
        )
        for doc in documents
    ]


def discover_tree_topics(
    documents, *, provider=None, send_class=None, unread=()
) -> DiscoveryReport:
    """Propose a registry from a content tree's files.

    `send_class` gives a leftover file's content class when the model may be told
    about it, and None when it may not: `cluster_leftovers` sends titles, and a
    title is the file's text. With no `send_class` nothing is sent, so a caller who
    forgets the boundary doesn't get past it. The ledger row carries the most guarded
    class among the files sent, which is what marks a licensed title sent under a
    declared agreement.

    A file `content.tree` says is no topic's is listed, not grouped and not sent.
    """
    from policyforge.content.tree import NOT_A_TOPIC, is_topicless
    from policyforge.llm import ledger
    from policyforge.llm.boundary import CONTENT_CLASSES

    topicless = [doc for doc in documents if is_topicless(doc)]
    topics, leftovers = group_tree_files([doc for doc in documents if not is_topicless(doc)])

    sendable, kept, classes = [], [], []
    if provider is not None:
        for doc in leftovers:
            klass = send_class(doc) if send_class is not None else None
            if klass is None:
                kept.append(doc)
            else:
                sendable.append(doc)
                classes.append(klass)
    pages = _tree_pages(sendable)
    by_title = {page.title: page.doc for page in pages}

    content_class = max(classes, key=CONTENT_CLASSES.index, default=None)
    with ledger.about("discover/leftover-titles", site="discover", content_class=content_class):
        clustered, _ = cluster_leftovers(pages, provider)
    by_path = {doc.relative_path: doc for doc in documents}
    placed = set()
    for topic in clustered:
        files = [by_title[title] for _, title in topic.pages]
        paths = [doc.relative_path for doc in files]
        placed.update(paths)
        topic.pages = [(doc.tier, doc.relative_path) for doc in files]
        topic.evidence = f"{topic.evidence}: {', '.join(paths)}"
    merged = _merge_model_groups(
        topics, clustered, text_of=lambda path: _cited_text(by_path[path]), unit="file"
    )

    return DiscoveryReport(
        topics=sorted(topics, key=lambda t: t.name.lower()),
        unplaced=sorted(
            doc.relative_path for doc in [*leftovers, *topicless] if doc.relative_path not in placed
        ),
        pages_seen=len(documents),
        unit="file",
        unread=list(unread),
        kept_from_model=sorted(doc.relative_path for doc in kept),
        unplaced_why={doc.relative_path: NOT_A_TOPIC for doc in topicless},
        merged=merged,
        needs_topic=sorted(
            {
                (path, _topic_line(topic.name))
                for topic in topics
                for _, path in topic.pages
                if not _sync_reaches(by_path[path], topic.name)
            }
        ),
    )


def discover_topics(pages, *, space: str, provider=None) -> DiscoveryReport:
    """Propose a registry from a space's pages."""
    topics, leftovers = group_by_convention(pages)
    clustered, unplaced = cluster_leftovers(leftovers, provider)
    bodies = {page.title: page.storage_body for page in pages}
    merged = _merge_model_groups(topics, clustered, text_of=bodies.__getitem__, unit="page")

    for topic in topics:
        topic.space = space

    return DiscoveryReport(
        topics=sorted(topics, key=lambda t: t.name.lower()),
        unplaced=sorted(page.title for page in unplaced),
        pages_seen=len(pages),
        merged=merged,
    )


def render_registry(report: DiscoveryReport) -> str:
    """The proposal as a `topics.yaml` somebody can edit and rename."""
    import yaml

    header = (
        "# Proposed by `policyforge zardoz discover`. Not usable as-is.\n"
        "#\n"
        f"{_REGISTRY_OWNERS[report.unit]}"
        "# artifact is worse than leaving it blank. Set them, check the\n"
        "# groupings and the anchor controls, then rename this to topics.yaml.\n"
        "#\n"
        "# `policyforge coverage` will tell you what no owned topic claims and what\n"
        "# two topics claim once you have.\n\n"
    )
    body = yaml.safe_dump(
        {"topics": [topic.as_yaml_block() for topic in report.topics]},
        sort_keys=False,
        allow_unicode=True,
    )
    return header + body
