"""Checks across the program: segment Procedures and traceability."""

from __future__ import annotations

import re
from pathlib import Path

from ..tree import ContentDocument
from .report import ERROR, WARNING, Finding, _at_line
from .structure import _a_value_resolving_to_nothing, held_names

#: How `traceability.read_block` names the section of an entry it can't read.
_SECTION_IN_A_PROBLEM = re.compile(r"\((.+)\) is not `section`")


def _check_segment_procedures(
    documents: list[ContentDocument],
    registry=None,
    config: dict | None = None,
    registry_path: str = "config/topics.yaml",
) -> list[Finding]:
    """Segment Procedure declarations, coverage and scoping (#200; 80's ruling).

    Four errors, no warnings:
    (a) a topic that declares `procedures:` must have one Procedure file per
        declared segment, and the error names the missing segment;
    (b) a Procedure whose `segment:` is not declared in config;
    (c) a segment Procedure citing a catalog outside its segment (the #479 rule,
        segment-scoped);
    (d) a segment Procedure (its `segment:`, or a `<topic>--<segment>` file name)
        whose topic does not fan out to that declared segment (80's 7479).
    """
    from policyforge.content.tags import known_framework_names, source_tags, tag_parts
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.mapping.crosswalk import normalize_framework
    from policyforge.segments import parse_segments
    from policyforge.topics.satisfies import named_catalogs, split_citation
    from policyforge.zardoz.corpus import slugify

    declared_segments = parse_segments(config)
    segments_by_slug = {s.slug: s for s in declared_segments}
    findings: list[Finding] = []

    procedure_docs: list[ContentDocument] = [
        d for d in documents if (d.tier or "").lower() == "procedure"
    ]

    # (b) A Procedure whose `segment:` is not declared in config
    for doc in procedure_docs:
        seg_slug = doc.segment
        if seg_slug and seg_slug not in segments_by_slug:
            findings.append(
                Finding(
                    doc.relative_path,
                    f"declares segment {seg_slug!r}, which is not declared in config "
                    "under `program.segments:`",
                    ERROR,
                    quoted=(repr(seg_slug),),
                )
            )

    # (a) A topic that declares `procedures:` must have one Procedure file per declared segment
    if registry is not None and getattr(registry, "topics", None):
        for topic in registry.topics:
            needed_slugs = topic.resolved_procedures(declared_segments)
            if not needed_slugs:
                continue
            topic_slug = slugify(topic.name)
            for seg_slug in needed_slugs:
                found = any(
                    (
                        doc.segment == seg_slug
                        and (
                            slugify(doc.topic) == topic_slug
                            or doc.slug == f"{topic_slug}--{seg_slug}"
                            or doc.slug == topic_slug
                        )
                    )
                    or doc.relative_path == f"procedures/{topic_slug}--{seg_slug}.md"
                    for doc in procedure_docs
                )
                if not found:
                    findings.append(
                        Finding(
                            registry_path,
                            f"topic {topic.name!r} declares Procedure segment {seg_slug!r}, but "
                            f"procedures/{topic_slug}--{seg_slug}.md does not exist",
                            ERROR,
                        )
                    )

    # (d) A segment Procedure whose topic does not fan out to its segment (80's
    # 7479): left on disk after `procedures:` was narrowed, it reads as a current
    # document of a fan-out that no longer exists. A segment config doesn't
    # declare is (b)'s, not this one's too.
    if registry is not None and getattr(registry, "topics", None):
        topics_by_slug = {slugify(t.name): t for t in registry.topics}
        for doc in procedure_docs:
            stem_topic, dashes, stem_segment = (doc.slug or "").rpartition("--")
            seg_slug = doc.segment or (stem_segment if dashes else "")
            if not seg_slug or seg_slug not in segments_by_slug:
                continue
            topic = topics_by_slug.get(slugify(doc.topic) if doc.topic else stem_topic)
            if topic is None or seg_slug in topic.resolved_procedures(declared_segments):
                continue
            findings.append(
                Finding(
                    doc.relative_path,
                    f"{doc.relative_path} is segment {seg_slug!r}'s Procedure, but topic "
                    f"{topic.name!r} does not fan out to it; delete the file, or add the "
                    "segment back to `procedures:`",
                    ERROR,
                )
            )

    # (c) A segment Procedure citing a catalog outside its segment
    all_catalogs = catalogs_by_id(config)
    known_fws = known_framework_names()

    def index_of(cats) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for cat in cats:
            found[cat.id] = set()
            if cat.key:
                found[cat.key] = set()
            if cat.name:
                found[normalize_framework(cat.name)] = set()
        return found

    # Every catalog on disk: what a name must resolve to before (c) calls it a
    # catalog the segment lacks. A placeholder like `[Organization-Defined IR-1
    # Official]` reads as a tag whose "framework" is no catalog at all (9b on
    # PR 524); that is not a citation outside the segment.
    every_index = index_of(all_catalogs.values())
    # ... and every catalog any segment names, for one the registry doesn't know
    # (a bring-your-own catalog declared only in config).
    for declared in declared_segments:
        for cat_name in declared.catalogs:
            if cat_name not in all_catalogs:
                every_index[cat_name.lower()] = set()
                every_index[normalize_framework(cat_name)] = set()
    for doc in procedure_docs:
        seg_slug = doc.segment
        if not seg_slug or seg_slug not in segments_by_slug:
            continue
        seg = segments_by_slug[seg_slug]
        seg_index = index_of(all_catalogs[name] for name in seg.catalogs if name in all_catalogs)
        for cat_name in seg.catalogs:
            if cat_name not in all_catalogs:
                seg_index[cat_name.lower()] = set()
                seg_index[normalize_framework(cat_name)] = set()

        segment_holds = ", ".join(sorted(seg.catalogs))
        lines = doc.cited_body.splitlines()
        seen_on_line: set[tuple[int, str]] = set()
        for line_no, line in enumerate(lines, start=1):
            tags = source_tags(line)
            for tag in tags:
                parts = tag_parts(tag, known_fws)
                for part in parts:
                    fw, _, _ = split_citation(part.citation, known_fws)
                    if not fw or (line_no, fw) in seen_on_line:
                        continue
                    if named_catalogs(fw, every_index) and not named_catalogs(fw, seg_index):
                        seen_on_line.add((line_no, fw))
                        findings.append(
                            _at_line(
                                doc.relative_path,
                                line_no,
                                f"cites framework {fw!r}, which is outside segment "
                                f"{seg.slug!r}'s catalogs (segment holds: {segment_holds})",
                            )
                        )

    return findings


def _check_traceability(documents: list[ContentDocument]) -> list[Finding]:
    """A Procedure's `traceability:` block against its body (536; product's
    ruling (c), 7592).

    - **Error**: a Procedure with the block whose body still cites a
      requirement. The body carries no citations; one there is read twice
      over or not at all, depending on the reader.
    - **Error**: an entry of the block that can't be read. Its citations are
      lost to `check`, `satisfies` and `drift` alike.
    - **Warning**: an entry whose section the body no longer has, or a step
      its section no longer has (a hand edit). Its citations are still read,
      after the body or on the section's heading, and the next `generate`
      writes the block again.

    A Procedure without the block (hand-written, imported, or from 1.8) is
    read as its body, as it always was, and is not checked here.
    """
    from ..tags import disk_scope
    from ..traceability import TRACEABILITY_KEY, body_citations, place_citations

    scope = None
    findings: list[Finding] = []
    for doc in documents:
        if doc.tier != "procedure" or not isinstance(doc.metadata, dict):
            continue
        if TRACEABILITY_KEY not in doc.metadata:
            continue
        scope = scope or disk_scope()
        cited = body_citations(doc.body, scope)
        if cited:
            shown = ", ".join(dict.fromkeys(cited))
            findings.append(
                Finding(
                    doc.relative_path,
                    f"has a `{TRACEABILITY_KEY}:` block and its body still cites {shown}. "
                    "A Procedure's citations are kept in the block, not the body: move each "
                    "into the entry for its section, or run `generate` again.",
                    ERROR,
                    cited=tuple(dict.fromkeys(tag.strip("[]") for tag in cited)),
                )
            )
        placed = place_citations(doc.body, doc.metadata)
        for problem in placed.problems:
            named = _SECTION_IN_A_PROBLEM.search(problem)
            findings.append(
                Finding(
                    doc.relative_path,
                    f"{problem}; its citations are not read.",
                    ERROR,
                    quoted=(named.group(1),) if named else (),
                )
            )
        for section in placed.orphaned:
            findings.append(
                Finding(
                    doc.relative_path,
                    f"`{TRACEABILITY_KEY}:` has an entry for section {section!r}, which the "
                    "body no longer has. Rename the entry to the section's heading, or run "
                    "`generate` again.",
                    WARNING,
                    quoted=(repr(section),),
                )
            )
        for section, step in placed.missing_steps:
            findings.append(
                Finding(
                    doc.relative_path,
                    f"`{TRACEABILITY_KEY}:` records step {step} of section {section!r}, which "
                    "has fewer steps now; its citations are read on the section's heading.",
                    WARNING,
                    quoted=(repr(section),),
                )
            )
    return findings


def _check_traceability_gaps(
    documents: list[ContentDocument], synthesis_dir: Path | None, config: dict | None, registry=None
) -> list[Finding]:
    """Each gap of the program's traceability matrix, as a warning naming
    the topic, the requirement and the tier that doesn't carry it (536,
    default 4). The matrix is computed here from the documents, never read
    from `output/traceability.md`."""
    from ..matrix import compute

    matrix = compute(documents, synthesis_dir=synthesis_dir, config=config)
    findings: list[Finding] = []
    held = held_names(
        registry.topics if registry else (), registry.policies if registry else (), documents
    )
    for gap in matrix.gaps:
        what = f"{gap.requirement}: " if gap.requirement else ""
        own_words = _a_value_resolving_to_nothing(gap.topic, held)
        findings.append(
            Finding(
                gap.path or f"topic {gap.topic!r}",
                f"traceability gap ({gap.tier}), topic {gap.topic!r}: {what}{gap.detail}.",
                WARNING,
                quoted=(*own_words.get("quoted", ()), *gap.quoted),
                quoted_from=gap.quoted_from,
            )
        )
    return findings
