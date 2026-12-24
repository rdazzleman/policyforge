"""The two questions people actually ask, answered from data already held.

`coverage.py` answers the program-wide question — how much of a baseline
has an owner — which is the question the person running the program asks.
Two other people ask narrower questions constantly, and neither was
answerable without reading the whole coverage report and filtering it by
hand:

* **A team lead: "what am I accountable for?"** Not the 300-row table. The
  topics their team owns, the requirements those topics answer for, the
  documents they are expected to keep current, and the cadence they are
  expected to keep them on.
* **An assessor: "show me where you address this."** They name a
  requirement — often not a NIST one — and want the document. Today that
  means reading the registry, following the crosswalk by hand, and
  guessing which page covers it.

Both are set arithmetic over the registry, the catalogs and the crosswalk.
No model is involved, nothing here can be wrong in an interesting way, and
the answers are exactly as good as the registry is.

**Every claim says how it was reached.** That is the part worth care. A
requirement can be owned because a topic anchored it directly, because its
parent control was anchored and enhancements are inherited, or because it is
reachable through the crosswalk from an anchored NIST control. Those are
three different strengths of claim, and collapsing them would let a topic
that anchored AC-2 appear to have deliberately addressed a HITRUST
requirement nobody has ever read. An assessor is entitled to know which of
the three they are being shown, so `Route` travels with every answer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.mapping.crosswalk import normalize_framework
from policyforge.topics.anchoring import anchor_keys
from policyforge.topics.registry import UNASSIGNED, Topic

#: Anchored by name. The strongest claim: somebody wrote this control id
#: into the registry against this topic.
DIRECT = "direct"
#: Claimed because the parent control was anchored. Real, and weaker —
#: nobody named this enhancement, they named the control it hangs off.
INHERITED = "inherited"
#: Reached from an anchored NIST control through the framework crosswalk.
#: The weakest: it says the requirements are equivalent according to a
#: published mapping, not that anyone wrote this requirement down.
CROSSWALKED = "crosswalked"

#: How each route should be described to somebody who did not build this.
ROUTE_NOTES = {
    DIRECT: "anchored directly by this topic",
    INHERITED: (
        "inherited — the parent is anchored, and anchoring an item claims what "
        "sits beneath it: a control's enhancements, or an AI RMF category's "
        "subcategories"
    ),
    CROSSWALKED: (
        "reached through the published crosswalk from an anchored NIST control, "
        "not written down as this requirement"
    ),
}


@dataclass
class OwnedRequirement:
    """One requirement a topic answers for, and how strongly."""

    requirement_id: str
    topic: str
    owner: str
    route: str = DIRECT
    #: For a crosswalked requirement, the NIST control it was reached from.
    #: Empty otherwise. Carried because "we cover 164.308(a)(1)(i) via RA-1"
    #: is checkable and "we cover it" is not.
    via: str = ""

    @property
    def note(self) -> str:
        return ROUTE_NOTES.get(self.route, "")


#: A page the registry declares and nothing was found for (605). The
#: declaration says where `publish` will put the page, not that anybody has
#: written it, and a fresh `init` declares a page for every tier.
NOT_YET_WRITTEN = "declared, not yet written"

_TIER_ORDER = ("policy", "standard", "procedure")


@dataclass(frozen=True)
class TopicDocument:
    """One of a topic's documents, resolved against what exists (605).

    `written_in` is where it is written down: paths in the content tree, or
    the Confluence page the synced corpus holds. Empty means the registry
    declares the page and neither holds it. `title` is the declared page
    title, "" for a file at a tier the registry declares no page for.
    """

    topic: str
    #: The tier, or `procedure (<segment>)` for a segment Procedure.
    tier: str
    title: str = ""
    written_in: tuple[str, ...] = ()

    @property
    def written(self) -> bool:
        return bool(self.written_in)

    @property
    def shown(self) -> str:
        if self.written:
            return ", ".join(self.written_in)
        return f"{NOT_YET_WRITTEN}: {self.title}"


@dataclass
class DocumentSources:
    """Where a topic's documents are looked for: the content tree, then the
    synced corpus's Confluence pages (605).

    Only the corpus's Confluence pages are read. A markdown file it holds is
    a copy of one the tree held at the last sync, and the tree itself says
    whether the file is still there.
    """

    #: Where the tree is read, as the caller names it, so a path reads the way it
    #: was typed: `docs` shows `docs/standards/x.md`. None when there is no tree to read.
    content_dir: Path | None = None
    #: The tree's documents, loaded once for every topic resolved.
    tree: list = field(default_factory=list)
    corpus: object | None = None
    #: Why no corpus was read, when one was there and could not be.
    corpus_note: str = ""
    #: How a report writes `content_dir`, where that isn't how it was named. None is as named.
    shown: Path | None = None
    #: How a tree file's tier key reads, given its files, on a surface that keeps some of
    #: their words back (`zardoz.skills._document_sources`). None is the key as selected.
    label: Callable[[str, list[Path]], str] | None = None

    @classmethod
    def load(
        cls, content_dir: Path | None, *, corpus=None, corpus_note: str = ""
    ) -> DocumentSources:
        from policyforge.content.tree import load_content_tree

        tree = load_content_tree(content_dir)[0] if content_dir is not None else []
        return cls(content_dir, tree, corpus, corpus_note)

    def path_of(self, relative: str) -> str:
        return (Path(self.shown or self.content_dir or ".") / relative).as_posix()

    @property
    def searched(self) -> str:
        """What a "not yet written" was looked for in, for the line under it."""
        if self.content_dir is None:
            tree = "no content tree"
        elif self.content_dir.is_dir():
            tree = f"{(self.shown or self.content_dir).as_posix()}/"
        else:
            tree = f"{(self.shown or self.content_dir).as_posix()}/ (absent)"
        if self.corpus is not None:
            synced = (getattr(self.corpus, "synced_at", "") or "")[:10] or "at an unknown time"
            corpus = f"the corpus synced {synced}"
        else:
            corpus = self.corpus_note or "no synced corpus"
        return f"Searched: {tree}; {corpus}."


def topic_documents(topic: Topic, sources: DocumentSources) -> list[TopicDocument]:
    """The topic's documents: each page it declares, and each file it has (605).

    A declared page is written down when the content tree holds the topic's
    file for its tier (`select_topic_files`: `topic:` in the frontmatter, or
    bound to the declared page), else when the synced corpus holds that
    Confluence page. A file in the tree is written down whether or not the
    registry declares a page for its tier (product's ruling, 8416). A tier
    with neither is not listed.
    """
    from policyforge.edit.tree import base_tier, select_topic_files

    pages = topic.confluence_pages()
    segments = topic.segment_pages("confluence")
    keys = [tier for tier, _ in pages[: len(pages) - len(segments)]]
    keys += [f"procedure ({slug})" for slug, _ in segments]
    declared = dict(zip(keys, (title for _, title in pages), strict=True))

    found: dict[str, tuple[str, ...]] = {}
    files: dict[str, list[Path]] = {}
    if sources.tree:
        selection = select_topic_files(sources.content_dir, topic, documents=sources.tree)
        for key, tree_file in selection.files.items():
            found[key] = (sources.path_of(tree_file.relative),)
            files[key] = [tree_file.path]
        for key, relatives in selection.ambiguous.items():
            found[key] = tuple(sources.path_of(relative) for relative in relatives)
            files[key] = [Path(sources.content_dir) / relative for relative in relatives]
    if sources.corpus is not None:
        from policyforge.zardoz.corpus import CONFLUENCE

        synced = [d for d in sources.corpus.by_topic(topic.name) if d.source == CONFLUENCE]
        for key, title in declared.items():
            if key in found:
                continue
            page = next((d for d in synced if d.title.casefold() == title.casefold()), None)
            if page is not None:
                where = page.webui_url or f'Confluence page "{page.title}"'
                found[key] = (f"{where} (synced {page.synced_at[:10] or 'at an unknown time'})",)

    documents = [
        TopicDocument(topic.name, key, title, found.get(key, ())) for key, title in declared.items()
    ]
    # A declared key is the registry's word, whatever file answers it. The rest are the
    # file's own, and stay separate keys here so two of them can't collapse into one label.
    documents += [
        TopicDocument(
            topic.name, sources.label(key, files[key]) if sources.label else key, "", where
        )
        for key, where in found.items()
        if key not in declared
    ]

    def rank(document: TopicDocument) -> int:
        tier = base_tier(document.tier)
        return _TIER_ORDER.index(tier) if tier in _TIER_ORDER else len(_TIER_ORDER)

    return sorted(documents, key=rank)


@dataclass
class TopicsView:
    """The topic registry: topics, owners, anchors and declared pages (614).

    Shared by `_cmd_topics` in the Zardoz shell (and through it the MCP `topics`
    tool) and `policyforge topics` in the CLI.
    """

    topics: list[Topic]
    sources: DocumentSources = field(default_factory=DocumentSources)

    def render(self) -> str:
        if not self.topics:
            return (
                "No topic registry loaded. Copy config/topics.example.yaml to "
                "config/topics.yaml and set the owners to your own teams."
            )

        name_width = max(len(topic.name) for topic in self.topics)
        owner_display = [topic.owner if topic.owner else "(no owner)" for topic in self.topics]
        owner_width = max(len(od) for od in owner_display)
        lines = [f"{len(self.topics)} topics:", ""]
        unpublished = 0
        searched = False
        unowned = 0
        for topic, od in zip(self.topics, owner_display, strict=True):
            if not topic.owner:
                unowned += 1
            documents = topic_documents(topic, self.sources)
            if documents:
                where = ", ".join(
                    f"{d.tier}: {'written' if d.written else 'not yet written'}" for d in documents
                )
                searched = searched or not all(d.written for d in documents)
            else:
                where = "no pages declared"
                unpublished += 1
            lines.append(f"  {topic.name.ljust(name_width)}  {od.ljust(owner_width)}  [{where}]")
        if unpublished:
            lines += [
                "",
                f"  {unpublished} topic(s) declare no Confluence pages and have nothing "
                "written down, so there is nothing to read for them.",
            ]
        if unpublished or searched:
            lines += ["", f"  {self.sources.searched}"]
        if unowned:
            plural = "topic has" if unowned == 1 else "topics have"
            lines += [
                "",
                f"  {unowned} {plural} no owner; `build`, `generate --policy`, "
                "`generate --document`, `synthesize --topic-name` and `ssp` refuse this "
                "registry until every owner is set, and `check` and `doctor` fail on it",
            ]
        return "\n".join(lines)

    def as_records(self) -> list[dict]:
        records = []
        for topic in self.topics:
            documents = topic_documents(topic, self.sources)
            records.append(
                {
                    "name": topic.name,
                    "owner": topic.owner,
                    "anchors": list(topic.nist_controls),
                    "cadence": topic.cadence,
                    "description": topic.description,
                    "documents": [
                        {
                            "tier": d.tier,
                            "title": d.title,
                            "written": d.written,
                            "written_in": list(d.written_in),
                        }
                        for d in documents
                    ],
                }
            )
        return records


def topics_view(topics: list[Topic], sources: DocumentSources | None = None) -> TopicsView:
    return TopicsView(topics=topics, sources=sources if sources is not None else DocumentSources())


@dataclass
class TeamBundle:
    """Everything one owner answers for."""

    owner: str
    topics: list[Topic] = field(default_factory=list)
    requirements: list[OwnedRequirement] = field(default_factory=list)
    #: framework -> requirement ids this owner's topics reach.
    frameworks: dict[str, list[str]] = field(default_factory=dict)
    #: Every owner the registry does name, for the case where this one is
    #: not among them. Carried on the bundle rather than looked up by the
    #: caller so that both callers — the CLI and the shell — answer the
    #: same way.
    known_owners: list[str] = field(default_factory=list)
    #: Every document of every topic owned, resolved against `sources` (605).
    documents: list[TopicDocument] = field(default_factory=list)
    sources: DocumentSources = field(default_factory=DocumentSources)

    @property
    def exists(self) -> bool:
        """Whether any topic names this owner.

        A bundle for an owner nobody has heard of is empty, and that is a
        different fact from an owner who owns topics with no controls.
        """
        return bool(self.topics)

    @property
    def undocumented_topics(self) -> list[str]:
        """Topics with nothing written down, declared pages or not.

        Worth naming separately: a topic with requirements and no document
        is a commitment nobody can read, and it is invisible in a coverage
        report because coverage counts controls, not pages.
        """
        written = {d.topic for d in self.documents if d.written}
        return sorted(t.name for t in self.topics if t.name not in written)

    def render(self) -> str:
        if not self.exists:
            # The owners are listed rather than a command named. This
            # message is rendered by both the CLI's `bundle` and the
            # shell's `/team`, so any command it named would be wrong in
            # one of them — and the previous text named `policyforge
            # topics`, which exists in neither. An answer beats a remedy.
            if self.known_owners:
                owners = "\n".join(f"  {name}" for name in self.known_owners)
                return (
                    f"No topic in the registry is owned by {self.owner!r}. "
                    f"The registry names these owners:\n{owners}\n"
                    f"A freshly discovered registry assigns every topic to "
                    f"{UNASSIGNED} until somebody edits it."
                )
            return (
                f"No topic in the registry is owned by {self.owner!r}, and the "
                f"registry names no owners at all — it is empty, or every topic "
                f"is still {UNASSIGNED}."
            )

        direct = [r for r in self.requirements if r.route == DIRECT]
        inherited = [r for r in self.requirements if r.route == INHERITED]

        lines = [
            f"{self.owner} owns {len(self.topics)} topic(s) "
            f"and answers for {len(self.requirements)} requirement(s).",
            "",
        ]
        for topic in self.topics:
            owned = [r for r in self.requirements if r.topic == topic.name]
            documents = [d for d in self.documents if d.topic == topic.name]
            lines.append(f"  {topic.name} — {len(owned)} requirement(s)")
            if topic.cadence:
                lines.append(f"      review cadence: {topic.cadence}")
            if documents:
                lines += [f"      {d.tier}: {d.shown}" for d in documents]
            else:
                lines.append("      nothing written down, and no page declared")
        lines += [
            "",
            f"{len(direct)} anchored directly, {len(inherited)} inherited from an anchored "
            "parent (a control, or an AI RMF category).",
        ]

        if self.frameworks:
            lines += ["", "Reachable through the crosswalk:"]
            for framework, ids in sorted(self.frameworks.items()):
                lines.append(f"  {framework}: {len(ids)} requirement(s)")
            lines.append(
                "  These are equivalences from a published mapping, not requirements "
                "anybody wrote against. Read them as leads, not as coverage."
            )

        if self.undocumented_topics:
            lines += [
                "",
                f"{len(self.undocumented_topics)} topic(s) with nothing written down: "
                + ", ".join(self.undocumented_topics),
                "  A requirement owned with nothing written down is a commitment nobody can read.",
            ]
        if self.undocumented_topics or not all(d.written for d in self.documents):
            lines += ["", self.sources.searched]
        return "\n".join(lines)


@dataclass(frozen=True)
class RequirementMember:
    """One level below a citation listed rather than reported (718)."""

    requirement_id: str
    #: Its title, when a public catalog has an entry for it. Any other catalog's
    #: never: the title is the catalog's text (product's ruling, 718).
    title: str = ""
    #: How many loaded ids extend it.
    part_count: int = 0

    def render(self) -> str:
        line = " ".join(filter(None, (self.requirement_id, self.title)))
        if self.part_count:
            line += f" ({self.part_count} part{'' if self.part_count == 1 else 's'})"
        return line

    def as_dict(self) -> dict:
        row: dict = {"id": self.requirement_id}
        if self.title:
            row["title"] = self.title
        if self.part_count:
            row["parts"] = self.part_count
        return row


@dataclass
class RequirementView:
    """Who answers for one requirement, and where it is written down."""

    requirement_id: str
    claims: list[OwnedRequirement] = field(default_factory=list)
    #: The documents of every claiming topic, resolved against `sources` (605).
    documents: list[TopicDocument] = field(default_factory=list)
    sources: DocumentSources = field(default_factory=DocumentSources)
    #: True when the id matched nothing in any catalog and no id extends it —
    #: a typo, or a framework that was never loaded. Different from "nobody
    #: owns it".
    unknown: bool = False
    #: The catalog spellings, as "<id> (<framework>)", when the typed id
    #: casefolds onto more than one of them (#213). None is picked: every
    #: candidate is listed and the reader names one exactly.
    ambiguous: list[str] = field(default_factory=list)
    #: One view per loaded requirement extending a citation with no entry of
    #: its own (718), at most `MOST_PARTS_REPORTED` of them: the citation itself
    #: claims nothing.
    parts: list[RequirementView] = field(default_factory=list)
    #: A citation with more parts than that is listed instead: how many, the
    #: catalogs they come from, and the level below it. Its parts aren't looked
    #: up, so `owned` and `contested` say nothing about them.
    part_count: int = 0
    catalogs: list[str] = field(default_factory=list)
    #: Which of `catalogs` are licensed, so their rows give identifiers only.
    licensed_catalogs: list[str] = field(default_factory=list)
    #: Which of `catalogs` say nothing of their license, and give identifiers only too.
    unmarked_catalogs: list[str] = field(default_factory=list)
    members: list[RequirementMember] = field(default_factory=list)
    #: Topics that anchor this requirement and have no owner, so they claim nothing (761).
    ownerless: list[str] = field(default_factory=list)
    #: `frameworks.levels.reference_note` when the id is a level statement
    #: the declared scope does not count (982): known, and not processed.
    reference: str = ""

    @property
    def owned(self) -> bool:
        return bool(self.claims) or any(part.owned for part in self.parts)

    @property
    def contested(self) -> bool:
        return len({c.topic for c in self.claims}) > 1 or any(p.contested for p in self.parts)

    @property
    def _names_the_search(self) -> bool:
        """Whether the answer depends on where documents were looked for: an owned
        requirement with a page declared and not written, or with no page at all."""
        return self.owned and not (self.documents and all(d.written for d in self.documents))

    def as_dict(self, *, searched: bool = True) -> dict:
        """What `render` says, as data: `addresses --json` and the `addresses` tool
        (product's 9871 on 718's shapes). A citation answered with at most
        `MOST_PARTS_REPORTED` parts holds `parts`, more than that `members` and
        `catalogs`, a typo `unknown`, a spelling that casefolds onto two `ambiguous`;
        an id with an entry holds `claims` and `documents`, and no claims is the gap
        `render` calls a gap. `searched` is `render`'s."""
        said: dict = {"requirement": self.requirement_id}
        if self.ambiguous:
            return {**said, "ambiguous": list(self.ambiguous)}
        if self.members:
            return {
                **said,
                "part_count": self.part_count,
                "members": [member.as_dict() for member in self.members],
                "catalogs": list(self.catalogs),
                "licensed_catalogs": list(self.licensed_catalogs),
                "unmarked_catalogs": list(self.unmarked_catalogs),
            }
        if self.parts:
            said["parts"] = [part.as_dict(searched=False) for part in self.parts]
            if any(part._names_the_search for part in self.parts):
                said["searched"] = self.sources.searched
            return said
        if self.reference:
            return {**said, "reference_only": self.reference}
        if self.unknown:
            return {**said, "unknown": True}
        said["claims"] = [
            {
                "topic": claim.topic,
                "owner": claim.owner,
                "route": claim.route,
                "note": claim.note,
                "via": claim.via,
            }
            for claim in self.claims
        ]
        said["documents"] = [
            {
                "topic": document.topic,
                "tier": document.tier,
                "title": document.title,
                "written_in": list(document.written_in),
            }
            for document in self.documents
        ]
        said["contested"] = self.contested
        if searched and self._names_the_search:
            said["searched"] = self.sources.searched
        return said

    def render(self, *, searched: bool = True) -> str:
        """The report. `searched=False` leaves out the line saying where documents
        were looked for, which a citation's parts share and say once."""
        if self.ambiguous:
            return (
                f"{self.requirement_id} matches more than one requirement id that differ "
                f"only by letter case: {', '.join(self.ambiguous)}. Name one exactly as "
                f"its catalog spells it."
            )
        if self.members:
            count = len(self.members)
            lines = [
                f"{self.requirement_id}: {self.part_count} parts across "
                f"{', '.join(self.catalogs)}; {count} next-level "
                f"member{'' if count == 1 else 's'}:"
            ]
            if self.licensed_catalogs:
                named = ", ".join(f"`{catalog}`" for catalog in self.licensed_catalogs)
                verb = "is" if len(self.licensed_catalogs) == 1 else "are"
                lines.append(f"{named} {verb} licensed: identifiers only")
            if self.unmarked_catalogs:
                named = ", ".join(f"`{catalog}`" for catalog in self.unmarked_catalogs)
                one = len(self.unmarked_catalogs) == 1
                lines.append(
                    f"{named} {'has' if one else 'have'} no license mark: identifiers only "
                    f"(mark {'it' if one else 'each'} `public-domain` in its envelope "
                    "to print titles)"
                )
            lines += [f"  {member.render()}" for member in self.members]
            return "\n".join(lines)
        if self.parts:
            count = len(self.parts)
            lines = [
                f"{self.requirement_id} has no text of its own in the catalog; "
                f"its {count} part{'' if count == 1 else 's'}:"
            ]
            for part in self.parts:
                lines += ["", part.render(searched=False)]
            if any(part._names_the_search for part in self.parts):
                lines += ["", self.sources.searched]
            return "\n".join(lines)
        if self.reference:
            return f"{self.reference}."
        if self.unknown:
            return (
                f"{self.requirement_id} is not in any loaded catalog. Either it is "
                f"mistyped, or the framework it belongs to has not been loaded — "
                f"`policyforge coverage` lists which catalogs are in play."
            )
        if not self.owned and self.ownerless:
            one = len(self.ownerless) == 1
            return (
                f"Nobody answers for {self.requirement_id}: {', '.join(self.ownerless)} "
                f"{'anchors' if one else 'anchor'} it and {'has' if one else 'have'} no owner. "
                f"Name the team in the registry."
            )
        if not self.owned:
            return (
                f"Nothing in the registry answers for {self.requirement_id}. "
                f"That is a real gap, not a lookup failure: no topic anchors it, "
                f"and no topic anchors a control the crosswalk maps it to."
            )

        lines = [f"{self.requirement_id}"]
        for claim in self.claims:
            via = f" via {claim.via}" if claim.via else ""
            lines.append(f"  {claim.topic} — owned by {claim.owner}{via}")
            lines.append(f"      {claim.note}")
        if self.ownerless:
            lines.append(f"  Also anchored, with no owner: {', '.join(self.ownerless)}")
        written = [d for d in self.documents if d.written]
        declared = [d for d in self.documents if not d.written]
        if written:
            lines += ["", "Written down in:"]
            lines += [f"  {d.tier}: {d.shown}  ({d.topic})" for d in written]
        if declared:
            lines += ["", f"{NOT_YET_WRITTEN.capitalize()}:"]
            lines += [f"  {d.tier}: {d.title}  ({d.topic})" for d in declared]
        if not written:
            lines += [
                "",
                "Nothing is written down for it yet. The requirement has an owner and "
                "nothing an assessor can be shown.",
            ]
        if searched and self._names_the_search:
            lines.append(self.sources.searched)
        if self.contested:
            lines += [
                "",
                "More than one topic claims this. That is a registry problem — "
                "two teams each believing the other has it is how a requirement "
                "goes unmet.",
            ]
        return "\n".join(lines)


def _requirement_ids(controls) -> list[str]:
    return list(_frameworks_of(controls))


def _spellings_of(typed: str, controls) -> list[tuple[str, str]]:
    """Every (catalog spelling, framework) whose id casefolds to `typed`'s, in
    catalog order and each once (#213). Over the same ids the lookups read
    (`_frameworks_of`: control and enhancement ids), so folding case widens
    what matches, never which ids are looked at."""
    folded = typed.casefold()
    found: dict[tuple[str, str], None] = {}
    for control in controls:
        for requirement_id in (
            control.control_id,
            *(e.enhancement_id for e in control.enhancements),
        ):
            if requirement_id.casefold() == folded:
                found.setdefault((requirement_id, control.framework), None)
    return list(found)


#: What may follow a citation in an id that extends it, each seen in the bundled
#: catalogs: `164.308(a)(4)(i)`, `170.315(a)`, `GV.OC`, `AC-2`, `Measure 2.1`.
#: The boundary is what keeps `164.30` off `164.308` and `AC-2` off `AC-20`.
_PART_SEPARATORS = frozenset("(.- ")

#: Past this many parts a citation lists the level below it instead of reporting
#: each part (product's ruling, 718): the count alone decides.
MOST_PARTS_REPORTED = 12


def requirement_resolves(typed: str, controls) -> bool:
    """Whether `typed` is a requirement in `controls`, its own entry or the parent of some.
    What `requirement_view` reads as known, so `addresses` and a tool's marker can't differ."""
    return bool(_spellings_of(typed, controls) or _parts_of(typed, controls))


def citation_resolves(written: str, controls, scope=None) -> bool:
    """Whether what a document wrote in a bracket is an identifier (product's 721/10570):
    an id `requirement_resolves` knows, or a tag every part of which names a loaded
    framework and such an id, with nothing after it. Anything else is the document's words.
    """
    from policyforge.topics.satisfies import catalog_scope, parse_citations

    written = written.strip()
    if requirement_resolves(written, controls):
        return True
    if "[" in written or "]" in written:
        return False
    scope = scope or catalog_scope(controls)
    parts = parse_citations(f"[{written}]", scope.names, scope.index, scope)
    return bool(parts) and all(
        not qualifier
        and scope.standing_for(framework, requirement_id)[0]
        and requirement_resolves(requirement_id, controls)
        for framework, requirement_id, qualifier, _ in parts
    )


def _parts_of(typed: str, controls) -> list[str]:
    """Every id extending `typed`, in catalog order and each once (718), compared
    as `_spellings_of` compares and over the same ids."""
    folded = typed.casefold()
    found: dict[str, None] = {}
    for control in controls if folded else ():
        for requirement_id in (
            control.control_id,
            *(e.enhancement_id for e in control.enhancements),
        ):
            candidate = requirement_id.casefold()
            if (
                candidate.startswith(folded)
                and candidate[len(folded) : len(folded) + 1] in _PART_SEPARATORS
            ):
                found.setdefault(requirement_id, None)
    return list(found)


def _member_of(part: str, length: int) -> str:
    """`part` as far as the level after its first `length` characters: one separator
    and what it opens. `164` takes `164.308` from `164.308(a)(1)`, `164.308` takes
    `164.308(a)`, and `AC` takes `AC-2` from `AC-2(1)`."""
    end = length
    while part[end : end + 1] and part[end] in _PART_SEPARATORS:
        end += 1
    if part[end - 1] == "(":
        closing = part.find(")", end)
        end = closing + 1 if closing >= 0 else len(part)
    while part[end : end + 1] and part[end] not in _PART_SEPARATORS:
        end += 1
    return part[:end]


def _source_of(control, ids: dict[str, str]) -> tuple[str, str]:
    """(the name a row's catalog goes by here, its license). By its id when it has a
    manifest, or when its directory is the catalog its rows name. Otherwise by the name
    its rows carry, unless that is another catalog's: saying `nist-800-53-r5` is licensed
    of a tailoring whose rows name 800-53 would be false of NIST, so the file is named."""
    from policyforge.frameworks.registry import UNMARKED, catalog_license

    known = ids.get(control.framework)
    source = control.loaded_from
    if source is None:
        return known or control.framework, UNMARKED
    license, framework = catalog_license(source)
    if framework.declared or known == framework.id:
        return framework.id, license
    return control.framework if known is None else "/".join(source.path.parts[-2:]), license


def _members_of(parts: list[str], length: int, public_rows) -> list[RequirementMember]:
    """The level below a citation `length` characters long, from its `parts`, in the
    order they first appear. An id compares as `_parts_of` compares it. Titles come
    from `public_rows` alone, so an id a licensed catalog also holds keeps the public
    title, and one only a licensed catalog holds has none."""
    titles: dict[str, str] = {}
    for control in public_rows:
        titles.setdefault(control.control_id.casefold(), control.title)
        for enhancement in control.enhancements:
            titles.setdefault(enhancement.enhancement_id.casefold(), enhancement.title)
    spellings: dict[str, str] = {}
    counts: dict[str, int] = {}
    for part in parts:
        member = _member_of(part, length)
        key = member.casefold()
        spellings.setdefault(key, member)
        counts[key] = counts.get(key, 0) + (part.casefold() != key)
    return [
        RequirementMember(spelling, titles.get(key, ""), counts[key])
        for key, spelling in spellings.items()
    ]


def _list_members(view: RequirementView, parts: list[str], length: int, controls) -> None:
    """Fill `view` with the listing of `parts`. Whether a row's title may print is the
    license of the catalog it was loaded from (product's ruling, 718/10010), never looked
    up by the framework it names. Catalogs are named in the order `controls` gives them;
    `program addresses` passes the topic-anchoring ones first, then the rest."""
    from policyforge.frameworks.registry import (
        LICENSED,
        PUBLIC_DOMAIN,
        UNMARKED,
        catalog_ids_by_name,
        config_or_defaults,
    )

    ids = catalog_ids_by_name(config_or_defaults("catalog ids were read"))
    wanted = set(parts)
    sources: dict[tuple, tuple[str, str]] = {}
    held: dict[str, dict[str, None]] = {PUBLIC_DOMAIN: {}, LICENSED: {}, UNMARKED: {}}
    catalogs: dict[str, None] = {}
    public_rows = []
    for control in controls:
        if wanted.isdisjoint(
            (control.control_id, *(e.enhancement_id for e in control.enhancements))
        ):
            continue
        key = (control.loaded_from, control.framework)
        if key not in sources:
            sources[key] = _source_of(control, ids)
        name, license = sources[key]
        catalogs.setdefault(name)
        held[license].setdefault(name)
        if license == PUBLIC_DOMAIN:
            public_rows.append(control)
    view.part_count = len(parts)
    view.catalogs = list(catalogs)
    view.licensed_catalogs = list(held[LICENSED])
    view.unmarked_catalogs = list(held[UNMARKED])
    view.members = _members_of(parts, length, public_rows)


def _frameworks_of(controls) -> dict[str, str]:
    """{requirement id: its catalog's framework}, in catalog order. The parent
    rule reads the framework (#377); the ids of the catalogs topics anchor do
    not collide, so one map serves them all."""
    frameworks: dict[str, str] = {}
    for control in controls:
        frameworks[control.control_id] = control.framework
        for enhancement in control.enhancements:
            frameworks[enhancement.enhancement_id] = control.framework
    return frameworks


def _claims_for(
    topics: list[Topic],
    requirement_id: str,
    *,
    catalog: dict[str, str],
    of_the_ownerless: bool = False,
) -> list[OwnedRequirement]:
    """Direct and inherited claims on one NIST requirement.

    A direct claim beats an inherited one, matching `coverage.py`: a
    specifically-anchored enhancement can sit with a different team than its
    parent without either being reported as contested.
    """
    keys = anchor_keys(requirement_id, catalog.get(requirement_id, ""))
    direct, inherited = [], []
    for topic in topics:
        if not topic.owner and not of_the_ownerless:
            continue
        if topic.owner and of_the_ownerless:
            continue
        anchors = [a for a in topic.nist_controls if a in catalog]
        if requirement_id in anchors:
            direct.append(OwnedRequirement(requirement_id, topic.name, topic.owner, route=DIRECT))
        elif keys & set(anchors):
            inherited.append(
                OwnedRequirement(requirement_id, topic.name, topic.owner, route=INHERITED)
            )
    return direct or inherited


def _ownerless_for(
    topics: list[Topic],
    requirement_id: str,
    *,
    catalog: dict[str, str],
) -> list[str]:
    """The topics `_claims_for` would name for a requirement if they had an owner."""
    claims = _claims_for(topics, requirement_id, catalog=catalog, of_the_ownerless=True)
    return [claim.topic for claim in claims]


def team_bundle(
    topics: list[Topic],
    nist_controls: list,
    owner: str,
    *,
    crosswalk: dict[str, dict[str, list[str]]] | None = None,
    sources: DocumentSources | None = None,
) -> TeamBundle:
    """Everything `owner` answers for, as one artifact.

    Owner matching is exact but case-insensitive and whitespace-tolerant.
    Not fuzzy: a bundle is the thing a team lead acts on, and quietly
    matching "Security" to "Security Engineering" would hand somebody
    another team's obligations.

    Each topic's documents are resolved against `sources` (605). Without
    them nothing is found, and the render says nothing was searched.
    """
    wanted = owner.strip().casefold()
    mine = [t for t in topics if t.owner.strip().casefold() == wanted]
    bundle = TeamBundle(
        owner=owner.strip(),
        topics=sorted(mine, key=lambda t: t.name),
        known_owners=sorted({t.owner.strip() for t in topics if t.owner.strip()}),
        sources=sources or DocumentSources(),
    )
    if not mine:
        return bundle
    bundle.documents = [d for t in bundle.topics for d in topic_documents(t, bundle.sources)]

    catalog = _frameworks_of(nist_controls)
    for requirement_id in catalog:
        for claim in _claims_for(mine, requirement_id, catalog=catalog):
            bundle.requirements.append(claim)

    if crosswalk:
        owned_ids = {r.requirement_id for r in bundle.requirements}
        reachable: dict[str, set[str]] = {}
        for nist_id in owned_ids:
            for framework, equivalent in crosswalk.get(nist_id, {}).items():
                reachable.setdefault(normalize_framework(framework), set()).update(equivalent)
        bundle.frameworks = {f: sorted(ids) for f, ids in sorted(reachable.items())}

    return bundle


def requirement_view(
    topics: list[Topic],
    nist_controls: list,
    requirement_id: str,
    *,
    other_controls: list | None = None,
    crosswalk: dict[str, dict[str, list[str]]] | None = None,
    sources: DocumentSources | None = None,
    reference: dict | None = None,
) -> RequirementView:
    """Who answers for `requirement_id`, whichever framework it belongs to.

    `reference` is `frameworks.levels.reference_index` of the whole
    catalogs, the controls given being as the engine processes them (982):
    an id no given control holds that names a reference statement is
    answered as that, not as unknown.

    The assessor's direction of travel. They name a HIPAA or HITRUST
    citation; this resolves it through the crosswalk to the NIST controls
    the registry is anchored on, and reports the topic, the owner and the
    pages — saying, for each, whether the claim is direct, inherited or
    merely crosswalked.

    **The typed id is matched case-insensitively** (80's ruling on #213):
    `ac-2`, `AC-2` and `Ac-2` all find `AC-2`, comparing `casefold()` on
    both sides, never upper-casing either, because HIPAA ids carry lower
    case of their own (`164.308(a)(1)(ii)(A)`). The view then reports the
    catalog's own spelling, never the typed one. If the typed id casefolds
    onto more than one spelling, none is picked: `ambiguous` lists them all.
    Measured when this was written: no two of the 3,481 ids in the bundled
    catalogs differ only by case, so only a catalog of the organization's
    own can make that happen.

    **A citation with no entry of its own resolves to its parts** (product's
    ruling, 718): `164.308(a)(4)` has no row in the HIPAA catalog and its
    `(i)` and `(ii)(A)` to `(C)` do, so `parts` holds a view of each, and the
    citation's own id takes its spelling from them when they agree on one. With
    more than `MOST_PARTS_REPORTED` parts, `members` lists the level below it
    instead, and `part_count` and `catalogs` say what is there: `164` has 993 parts
    and 32 members. A row gives its title only when the catalog it was loaded from is
    public; `licensed_catalogs` and `unmarked_catalogs` name the rest, whose rows give
    identifiers and counts. An id with an entry reports that entry and never its parts, so
    `AC-2` isn't answered with its enhancements. With neither an entry nor a part,
    the id is `unknown`.

    The pages are resolved against `sources` (605): "Written down in" lists
    what exists, and a declared page with nothing behind it is listed as
    declared, not yet written.
    """
    typed = requirement_id.strip()
    spellings = _spellings_of(typed, [*nist_controls, *(other_controls or [])])
    if len({spelling for spelling, _ in spellings}) > 1:
        return RequirementView(
            requirement_id=typed,
            ambiguous=[f"{spelling} ({framework})" for spelling, framework in spellings],
        )
    wanted = spellings[0][0] if spellings else typed
    view = RequirementView(requirement_id=wanted, sources=sources or DocumentSources())
    catalog = _frameworks_of(nist_controls)

    if wanted in catalog:
        view.claims = _claims_for(topics, wanted, catalog=catalog)
        view.ownerless = _ownerless_for(topics, wanted, catalog=catalog)
    else:
        other_ids = set(_requirement_ids(other_controls or []))
        if wanted not in other_ids:
            controls = [*nist_controls, *(other_controls or [])]
            parts = _parts_of(typed, controls)
            view.unknown = not requirement_resolves(typed, controls)
            if view.unknown and reference:
                from policyforge.frameworks.levels import reference_note

                held = [
                    (key, name, r)
                    for (key, rid), (name, r) in reference.items()
                    if rid.casefold() == typed.casefold()
                ]
                if held:
                    key, name, r = held[0]
                    return RequirementView(
                        requirement_id=r.requirement_id, reference=reference_note(name, key, r)
                    )
            if len(parts) > MOST_PARTS_REPORTED:
                _list_members(view, parts, len(typed), controls)
            else:
                view.parts = [
                    requirement_view(
                        topics,
                        nist_controls,
                        part,
                        other_controls=other_controls,
                        crosswalk=crosswalk,
                        sources=view.sources,
                    )
                    for part in parts
                ]
            spelled = {part[: len(typed)] for part in parts}
            if len(spelled) == 1 and (only := spelled.pop()).casefold() == typed.casefold():
                view.requirement_id = only
            return view
        # A non-NIST requirement: find the NIST controls it is equivalent to,
        # then ask who owns those. The crosswalk is keyed NIST-first, so this
        # is a reverse lookup and every hit is explicitly marked as such.
        for nist_id, mapped in (crosswalk or {}).items():
            for equivalent in mapped.values():
                if wanted in equivalent and nist_id in catalog:
                    view.ownerless += _ownerless_for(topics, nist_id, catalog=catalog)
                    for claim in _claims_for(topics, nist_id, catalog=catalog):
                        view.claims.append(
                            OwnedRequirement(
                                requirement_id=wanted,
                                topic=claim.topic,
                                owner=claim.owner,
                                route=CROSSWALKED,
                                via=nist_id,
                            )
                        )
                    break

    view.ownerless = list(dict.fromkeys(view.ownerless))
    by_topic = {t.name: t for t in topics}
    for name in dict.fromkeys(claim.topic for claim in view.claims):
        if (topic := by_topic.get(name)) is not None:
            view.documents += topic_documents(topic, view.sources)
    return view
