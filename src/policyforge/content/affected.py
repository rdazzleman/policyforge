"""Which built documents a crosswalk change touches (955). No model call.

The user (2026-11-10): *"build a mapping activity in the tool that would allow
you to change the proposed mappnigs, then generate a proposal for document
changes"*. This module answers the second half's first question: given the
overlays as they stand, which topics now reach a requirement they did not,
or no longer reach one they did, and which documents and sections that is.

**The two sides.** *Before* is what each topic's synthesis recorded when
`synthesize` wrote it: `reached:` in its front matter, each requirement the
crosswalk brought in with the 800-53 ids it came through
(`SynthesisTopic.routes`). *Now* is the same reach worked out again by the
same code (`synthesis.merge.build_synthesis_topic`) over the loaded catalogs,
with the overlays applied as `load_catalogs` applies them, as `synthesize`
reads it (902 part 3): the catalogs, the enhancements an anchor claims, and
the ids another topic anchors directly.

**Per topic, by requirement** (catalog key, id as the crosswalk names it):

- *gained*: reached now, not recorded;
- *lost*: recorded, not reached now;
- *re-anchored*: reached on both sides, through other 800-53 ids.

That is the *recorded reach* baseline. A synthesis written before `reached:`
was has none, and its topic is compared against what its written Standards
and Procedures cite, the *citations only* baseline (product's ruling, 13936):
a citation is not a record of reach, so those rows are never called gained or
lost, but *reached now, not cited in the built document* and *cited, no
longer reached*. Only citations reach is about are compared: a loaded
catalog's, not 800-53's, and not the topic's own anchor on a catalog it
anchors whole. Each topic names its baseline. A topic with neither a record
nor a written document is not itemized, and is listed with why; so is a
synthesis whose front matter can't be read. A recorded requirement of a
catalog not loaded now is left out of the comparison, since its reach now was
not worked out (eng5, 956/13946): the topic is listed as not compared for
that catalog, and the rest of its record is compared as usual.

A requirement lost, or cited and no longer reached, that no topic reaches now
is *unreached*, and named as that. A segment's synthesis (`segment:`) is not
compared on its own; its Procedure is listed with its topic's documents. A
registry topic with no synthesis has nothing built from a crosswalk to compare.

**Documents** are the topic's synthesis and each document `topic_documents`
finds written in the content tree. **Sections** are those of the topic's
Standards and Procedures whose citations key to a requirement lost,
re-anchored, or cited and no longer reached (`matrix.citing_sections`, the
matrix's own reader); a gained requirement is cited nowhere yet, so it names
none.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

#: The synthesis front-matter key `synthesize` records the reach under.
REACHED_KEY = "reached"

Key = tuple[str, str]
Routes = dict[Key, list[str]]


def reached_record(routes: Routes) -> list[dict]:
    """`SynthesisTopic.routes` as `synthesize` writes it into the front matter:
    ids only, sorted, so two runs with one reach write one record."""
    return [
        {"catalog": catalog, "id": rid, "via": list(via)}
        for (catalog, rid), via in sorted(routes.items())
    ]


def read_reached(metadata) -> Routes | None:
    """The reach a synthesis recorded, or None when it records none (written
    before 955). A record that isn't the shape `reached_record` writes is a
    ValueError: a hand-edited record read as "nothing reached" would report
    every requirement gained."""
    if not isinstance(metadata, dict) or REACHED_KEY not in metadata:
        return None
    record = metadata[REACHED_KEY]
    if record is None:
        record = []
    if not isinstance(record, list):
        raise ValueError(f"`{REACHED_KEY}:` is not a list")
    routes: Routes = {}
    for entry in record:
        if not (
            isinstance(entry, dict)
            and isinstance(entry.get("catalog"), str)
            and isinstance(entry.get("id"), str)
            and isinstance(entry.get("via"), list)
            and all(isinstance(v, str) for v in entry["via"])
        ):
            raise ValueError(f"`{REACHED_KEY}:` holds an entry that is not catalog, id and via")
        routes[(entry["catalog"], entry["id"])] = list(entry["via"])
    return routes


def reach_now(topics, controls, crosswalk: dict | None = None) -> dict[str, Routes]:
    """{topic name: its routes} for every topic in `topics` (the whole
    registry), as `synthesize --topic-name` works each out: the crosswalk over
    `controls` (`build_crosswalk`, unless one is given), the enhancements each
    anchor claims, less the ids another topic of the registry anchors."""
    from policyforge.frameworks.registry import config_or_defaults
    from policyforge.frameworks.vacated import declared_vacated
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.synthesis.merge import build_synthesis_topic
    from policyforge.topics.coverage import enhancement_children, level_scopes

    live = build_crosswalk(controls) if crosswalk is None else crosswalk
    children = enhancement_children(controls)
    vacated = declared_vacated(config_or_defaults("vacated paragraphs were read"))
    scopes = level_scopes(config_or_defaults("level scoping was read"))
    reach: dict[str, Routes] = {}
    for topic in topics:
        claimed = frozenset(a for t in topics if t is not topic for a in t.nist_controls)
        built = build_synthesis_topic(
            topic.name,
            list(topic.nist_controls),
            controls,
            live,
            vacated=vacated,
            scopes=scopes,
            children=children,
            claimed_elsewhere=claimed,
        )
        reach[topic.name] = built.routes
    return reach


#: A topic's baseline: its synthesis recorded what it reached, and is compared exactly.
RECORDED = "recorded reach"
#: A topic's baseline: its synthesis records no reach (written before 955), so the
#: reach now is compared against what its written documents cite (product, 13936).
CITATIONS = "citations only"


@dataclass
class TopicChange:
    topic: str
    synthesis: str
    baseline: str = RECORDED
    # Against a recorded reach:
    gained: Routes = field(default_factory=dict)
    lost: Routes = field(default_factory=dict)
    #: {requirement: (the 800-53 ids recorded, the ids now)}
    re_anchored: dict[Key, tuple[list[str], list[str]]] = field(default_factory=dict)
    # Against citations only. A citation is not a record of reach, so these are
    # never called gained or lost (product, 13936):
    #: reached now, not cited in the built documents
    not_cited: Routes = field(default_factory=dict)
    #: cited in the built documents, no longer reached
    no_longer_reached: list[Key] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(
            self.gained or self.lost or self.re_anchored or self.not_cited or self.no_longer_reached
        )

    @property
    def gone(self) -> list[Key]:
        """What a document may cite that the topic does not reach now."""
        return [*self.lost, *self.no_longer_reached]


@dataclass
class Report:
    #: Topics whose reach changed, in registry order.
    topics: list[TopicChange] = field(default_factory=list)
    #: [{"topic", "tier", "path", "sections"}] for each document of a changed topic.
    documents: list[dict] = field(default_factory=list)
    #: {requirement a topic lost, or cited and no longer reaches, that no topic
    #: reaches now: those topics}
    unreached: dict[Key, list[str]] = field(default_factory=dict)
    #: [{"topic", "synthesis", "why"}] for each synthesis that could not be compared.
    not_itemized: list[dict] = field(default_factory=list)


def compare(before: Routes, now: Routes, topic: str, synthesis: str) -> TopicChange:
    """One topic's change, from its recorded routes to its routes now."""
    change = TopicChange(topic, synthesis)
    for key, via in now.items():
        if key not in before:
            change.gained[key] = list(via)
        elif sorted(before[key]) != sorted(via):
            change.re_anchored[key] = (list(before[key]), list(via))
    for key, via in before.items():
        if key not in now:
            change.lost[key] = list(via)
    return change


def compare_citations(cited: set[Key], now: Routes, topic: str, synthesis: str) -> TopicChange:
    """One topic's reach now against what its written documents cite."""
    change = TopicChange(topic, synthesis, baseline=CITATIONS)
    change.not_cited = {key: list(via) for key, via in now.items() if key not in cited}
    change.no_longer_reached = sorted(key for key in cited if key not in now)
    return change


def _syntheses(synthesis_dir: Path) -> list[tuple[Path, dict | None, str]]:
    """(path, front matter, why it can't be read) for each synthesis file."""
    from policyforge.textfile import loads_frontmatter

    found: list[tuple[Path, dict | None, str]] = []
    if not synthesis_dir.is_dir():
        return found
    for path in sorted(synthesis_dir.glob("*.md")):
        try:
            parsed = loads_frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            found.append((path, None, f"its front matter can't be read ({exc})"))
            continue
        metadata = parsed.metadata if isinstance(parsed.metadata, dict) else {}
        found.append((path, metadata, ""))
    return found


def _comparable(key: Key, topic, catalogs: set[str]) -> bool:
    """Whether a citation names something reach is about: a requirement of a
    loaded catalog other than 800-53 (`routes` never holds an 800-53 id), and
    not one of the topic's own anchors on a catalog it anchors whole (CSF, the
    AI RMF), which no crosswalk brought in."""
    from policyforge.mapping.crosswalk import CROSSWALKED_ANCHORS, NIST_ANCHOR, TOPIC_ANCHORS

    catalog, rid = key
    if catalog == NIST_ANCHOR or catalog not in catalogs:
        return False
    if catalog in TOPIC_ANCHORS and catalog not in CROSSWALKED_ANCHORS:
        return rid not in topic.nist_controls
    return True


def affected(
    topics, now: dict[str, Routes], synthesis_dir: Path, sources, catalogs: set[str]
) -> Report:
    """The report: each synthesis in `synthesis_dir` of a topic in `topics`
    compared with `now` (`reach_now`), and the written documents of each topic
    that changed, from `sources` (`topics.bundles.DocumentSources`).
    `catalogs` is the loaded catalogs' keys (`normalize_framework`): a
    citation of another is not compared."""
    from policyforge.topics.bundles import topic_documents

    report = Report()
    by_name = {t.name.casefold(): t for t in topics}
    citing: dict = {}
    if sources.tree:
        from policyforge.content.matrix import citing_sections

        citing = citing_sections(sources.tree)
    written: dict[str, list] = {}

    def documents_of(topic) -> list:
        if topic.name not in written:
            written[topic.name] = [d for d in topic_documents(topic, sources) if d.written]
        return written[topic.name]

    def cited_by(topic) -> set[Key]:
        paths = {where for d in documents_of(topic) for where in d.written_in}
        return {
            key
            for key, found in citing.items()
            if _comparable(key, topic, catalogs)
            and any(sources.path_of(c.path) in paths for c in found)
        }

    changes: dict[str, TopicChange] = {}
    for path, metadata, unreadable in _syntheses(synthesis_dir):
        shown = path.as_posix()
        if metadata is None:
            report.not_itemized.append({"topic": "", "synthesis": shown, "why": unreadable})
            continue
        name = str(metadata.get("topic") or "")
        if not name or metadata.get("segment"):
            continue
        topic = by_name.get(name.casefold())
        if topic is None:
            report.not_itemized.append(
                {"topic": name, "synthesis": shown, "why": "no topic of this name in the registry"}
            )
            continue
        try:
            before = read_reached(metadata)
        except ValueError as exc:
            report.not_itemized.append({"topic": topic.name, "synthesis": shown, "why": str(exc)})
            continue
        reach = now.get(topic.name, {})
        if before is not None:
            unloaded = sorted({catalog for catalog, _ in before if catalog not in catalogs})
            if unloaded:
                before = {key: via for key, via in before.items() if key[0] in catalogs}
                report.not_itemized.append(
                    {
                        "topic": topic.name,
                        "synthesis": shown,
                        "why": f"its recorded reach in {', '.join(unloaded)} is not compared: "
                        f"{'that catalog is' if len(unloaded) == 1 else 'those catalogs are'} "
                        "not loaded",
                    }
                )
            change = compare(before, reach, topic.name, shown)
        elif documents_of(topic):
            change = compare_citations(cited_by(topic), reach, topic.name, shown)
        else:
            report.not_itemized.append(
                {
                    "topic": topic.name,
                    "synthesis": shown,
                    "why": f"written before syntheses recorded `{REACHED_KEY}:`, and no "
                    "document of the topic is written to compare citations against",
                }
            )
            continue
        if change.changed:
            changes[topic.name] = change

    report.topics = [changes[t.name] for t in topics if t.name in changes]
    reached_now = {key for routes in now.values() for key in routes}
    for change in report.topics:
        for key in change.gone:
            if key not in reached_now:
                report.unreached.setdefault(key, []).append(change.topic)

    for change in report.topics:
        report.documents.append(
            {"topic": change.topic, "tier": "synthesis", "path": change.synthesis, "sections": []}
        )
        cited = [*change.gone, *change.re_anchored]
        for document in documents_of(by_name[change.topic.casefold()]):
            for where in document.written_in:
                sections = sorted(
                    {
                        found.section
                        for key in cited
                        for found in citing.get(key, [])
                        if sources.path_of(found.path) == where
                    }
                )
                report.documents.append(
                    {
                        "topic": change.topic,
                        "tier": document.tier,
                        "path": where,
                        "sections": sections,
                    }
                )
    return report


def _requirement(key: Key, via: list[str] | None = None) -> dict:
    entry = {"catalog": key[0], "id": key[1]}
    if via is not None:
        entry["via"] = list(via)
    return entry


def _topic_json(change: TopicChange) -> dict:
    entry = {"topic": change.topic, "synthesis": change.synthesis, "baseline": change.baseline}
    if change.baseline == RECORDED:
        entry["gained"] = [_requirement(k, v) for k, v in sorted(change.gained.items())]
        entry["lost"] = [_requirement(k, v) for k, v in sorted(change.lost.items())]
        entry["re_anchored"] = [
            {"catalog": k[0], "id": k[1], "was": was, "now": is_now}
            for k, (was, is_now) in sorted(change.re_anchored.items())
        ]
    else:
        entry["reached_now_not_cited"] = [
            _requirement(k, v) for k, v in sorted(change.not_cited.items())
        ]
        entry["cited_no_longer_reached"] = [_requirement(k) for k in change.no_longer_reached]
    return entry


def as_json(report: Report, *, before, now) -> dict:
    """The report for `--json`. `before` and `now` say what was compared: the
    synthesis directory read, and the catalogs and overlays the reach now is
    worked out over. Each topic names its baseline."""
    return {
        "compared": {"before": before, "now": now},
        "documents": report.documents,
        "topics": [_topic_json(change) for change in report.topics],
        "unreached": [
            {"catalog": k[0], "id": k[1], "topics": topics}
            for k, topics in sorted(report.unreached.items())
        ],
        "not_itemized": report.not_itemized,
    }


def render(report: Report) -> list[str]:
    """The report as lines, for a person at a terminal."""

    def named(key: Key) -> str:
        return f"{key[0]} {key[1]}"

    lines: list[str] = []
    if not report.topics:
        lines.append("No built document is touched: every compared topic reaches what it recorded.")
    for change in report.topics:
        lines.append(f"{change.topic} ({change.synthesis}), baseline: {change.baseline}")
        for key, via in sorted(change.gained.items()):
            lines.append(f"  gained  {named(key)}  via {', '.join(via)}")
        for key, via in sorted(change.lost.items()):
            lines.append(f"  lost    {named(key)}  was via {', '.join(via)}")
        for key, (was, is_now) in sorted(change.re_anchored.items()):
            lines.append(f"  re-anchored  {named(key)}  {', '.join(was)} -> {', '.join(is_now)}")
        for key, via in sorted(change.not_cited.items()):
            lines.append(
                f"  reached now, not cited in the built document  {named(key)}  "
                f"via {', '.join(via)}"
            )
        for key in change.no_longer_reached:
            lines.append(f"  cited, no longer reached  {named(key)}")
        for document in report.documents:
            if document["topic"] == change.topic and document["tier"] != "synthesis":
                where = f"{document['tier']}: {document['path']}"
                if document["sections"]:
                    where += f" ({'; '.join(document['sections'])})"
                lines.append(f"  document  {where}")
    for key, topics in sorted(report.unreached.items()):
        lines.append(f"Unreached: {named(key)} ({', '.join(topics)}); no topic reaches it now.")
    for entry in report.not_itemized:
        who = f"{entry['topic']} " if entry["topic"] else ""
        lines.append(f"Not compared: {who}({entry['synthesis']}): {entry['why']}.")
    return lines
