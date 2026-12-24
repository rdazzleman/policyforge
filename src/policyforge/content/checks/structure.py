"""Checks on how documents fit together: the Policy grouping, page claims, links,
publishability, and the source and canned blocks."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from ..tree import LEGACY_TIER_DIRS, ContentDocument
from .report import ERROR, WARNING, Finding, _at_line


def held_names(topics, policies, documents) -> set[str]:
    """What a `policy:` or `topic:` value can resolve against: a topic or Policy in the
    registry, or a document in the tree by title or slug. A value naming none of them is
    the document's words and not an identifier (product's 721/10809 and 10934)."""
    names = {topic.name for topic in topics}
    names.update(topic.policy for topic in topics if topic.policy)
    names.update(policy.name for policy in policies)
    names.update(doc.title for doc in documents)
    names.update(doc.slug for doc in documents)
    return {name.strip().casefold() for name in names if name}


def _a_value_resolving_to_nothing(value: str, held: set[str]) -> dict:
    """The fields of a finding whose message shows `value` as `repr` does."""
    if not value or value.strip().casefold() in held:
        return {}
    return {"quoted": (repr(value),)}


def _check_policies(
    documents: list[ContentDocument], registry, registry_path: str
) -> list[Finding]:
    """The Policy grouping holds together (22, part 2; 80's 5919).

    - **Error:** a Standard whose `policy:` names no declared Policy. It
      would publish under a parent nobody described.
    - **Error:** two Policies the registry sends to one page, as two files
      are refused for one page above: the second would overwrite the first.
    - **Warning:** a declared Policy no Standard names (nothing to publish).
    - **Warning:** a topic with no `policy:`, which keeps today's behavior
      (it is its own Policy, named after the topic) and is said to.
    - **Warning:** a topic that names a Policy and also declares a Policy
      page of its own. The page belongs on the Policy (80's 5919): topics
      sharing a Policy would otherwise each claim it. Its page still takes
      part in the claims above, so two topics, or a topic and a Policy,
      sending one page is an error.

    `registry` is `topics.registry.Registry`, or None when there is no
    registry to check against (nothing is reported, since nothing is known).
    """
    if registry is None:
        return []
    findings: list[Finding] = []
    declared = {p.name.strip().casefold() for p in registry.policies}
    named: set[str] = set()

    by_topic = {t.name.strip().casefold(): t for t in registry.topics}
    held = held_names(registry.topics, registry.policies, documents)
    for doc in documents:
        if (doc.tier or "").lower() != "standard":
            continue
        parent = str(doc.metadata.get("policy") or "").strip()
        # A Standard drifts from its topic when the registry moves it, or when
        # it was generated before it had a parent (ba on PR 439): said, so a
        # stale "no parent Policy" is not silent.
        topic = by_topic.get(str(doc.metadata.get("topic") or "").strip().casefold())
        own_words = _a_value_resolving_to_nothing(parent, held)
        if topic is not None and topic.policy and parent.casefold() != topic.policy.casefold():
            says = f"names Policy {parent!r}" if parent else "names no Policy"
            findings.append(
                Finding(
                    doc.relative_path,
                    f"its `policy:` {says}, but topic {topic.name!r} names {topic.policy!r} "
                    f"in {registry_path}; regenerate it",
                    WARNING,
                    **own_words,
                )
            )
        if not parent:
            continue
        named.add(parent.casefold())
        if parent.casefold() not in declared:
            findings.append(
                Finding(
                    doc.relative_path,
                    f"its `policy:` names {parent!r}, which {registry_path} doesn't declare "
                    "under `policies:`",
                    **own_words,
                )
            )

    claims: dict[tuple[str, str, str], str] = {}
    for policy in registry.policies:
        for kind in ("confluence", *sorted(k for k in policy.targets if k != "confluence")):
            page = policy.page(kind)
            if page is None:
                continue
            key = (kind, page[0].lower(), page[1].lower())
            first = claims.get(key)
            if first is not None:
                place = f"{page[0]}/{page[1]!r}" if page[0] else f"{page[1]!r}"
                findings.append(
                    Finding(
                        registry_path,
                        f"Policy {policy.name!r} publishes to {place}, which {first} "
                        "already claims — one of them would silently overwrite the other",
                    )
                )
                continue
            claims[key] = f"Policy {policy.name!r}"

    for topic in registry.topics:
        for kind in ("confluence", *sorted(k for k in topic.targets if k != "confluence")):
            pages = dict(topic.pages(kind))
            title = str(pages.get("policy") or "").strip()
            if not title:
                continue
            block = topic.target(kind)
            container = str(block.get("space") or block.get("repository") or "").strip()
            key = (kind, container.lower(), title.lower())
            first = claims.get(key)
            place = f"{container}/{title!r}" if container else f"{title!r}"
            if first is not None:
                findings.append(
                    Finding(
                        registry_path,
                        f"topic {topic.name!r} publishes its Policy to {place}, which "
                        f"{first} already claims — one of them would silently overwrite "
                        "the other",
                    )
                )
            else:
                claims[key] = f"topic {topic.name!r}"
            if topic.policy:
                findings.append(
                    Finding(
                        registry_path,
                        f"topic {topic.name!r} declares a Policy page ({place}) and names "
                        f"Policy {topic.policy!r}; declare the page on the Policy, under "
                        "`policies:`, so topics sharing it don't each claim it",
                        WARNING,
                    )
                )
        if topic.policy:
            named.add(topic.policy.casefold())
        else:
            findings.append(
                Finding(
                    registry_path,
                    f"topic {topic.name!r} names no `policy:`, so it is its own Policy, "
                    "named after the topic",
                    WARNING,
                )
            )
    for policy in registry.policies:
        if policy.name.strip().casefold() not in named:
            findings.append(
                Finding(
                    registry_path,
                    f"Policy {policy.name!r} is declared but no topic or Standard names it",
                    WARNING,
                )
            )
    return findings


def _check_page_claims(documents: list[ContentDocument]) -> list[Finding]:
    """No two files may publish to the same page.

    Left alone this is silent data loss: both documents publish, the second
    overwrites the first, and the repo still contains two files that each
    look like the source of truth for that page. Whichever one happened to
    run second wins, which is not a rule anybody chose.
    """
    claims: dict[tuple[str, str, str], str] = {}
    findings: list[Finding] = []
    for doc in documents:
        # Keyed by kind as well as by place and title, because a page is only
        # the same page within one store: `SEC/Access Review` in Confluence
        # and `Access Review` on a wiki are two destinations, and a tree
        # publishing to both would otherwise report a collision that is not
        # one. Within a kind the rule is unchanged.
        for kind, target in (doc.targets or {}).items():
            if not isinstance(target, dict):
                continue
            where = str(target.get("space") or target.get("repository") or "")
            title = str(target.get("title") or doc.title or "")
            if not title:
                continue
            # A wiki block may name no repository, taking it from config; two
            # such files still collide with each other, so they key on the
            # empty location together rather than being skipped.
            if kind == "confluence" and not where:
                continue
            key = (kind, where.lower(), title.lower())
            first = claims.get(key)
            if first is not None:
                place = f"{where}/{title!r}" if where else f"{title!r}"
                findings.append(
                    Finding(
                        doc.relative_path,
                        f"publishes to {place}, which {first} already claims — one of "
                        "them would silently overwrite the other",
                    )
                )
                continue
            claims[key] = doc.relative_path
    return findings


def _check_references(documents: list[ContentDocument], root: Path) -> list[Finding]:
    """Every local link must point at a file that exists.

    A renamed document leaves working prose behind a broken link, and in a
    governance set the links are load-bearing: a Standard pointing at its
    Procedure is how a reader gets from the requirement to the steps.
    """
    findings: list[Finding] = []
    for doc in documents:
        for reference in doc.references:
            # A target these report resolves to nothing, so it is the document's
            # words, whichever form it took (product's 721/10809 and 10813).
            # Wikilinks name a title rather than a path; resolve those
            # against the set of document titles instead of the filesystem.
            if reference.endswith(".md"):
                target = (doc.path.parent / reference).resolve()
                if not target.exists():
                    findings.append(
                        Finding(
                            doc.relative_path,
                            f"links to {reference!r}, which does not exist",
                            quoted=(repr(reference),),
                        )
                    )
            elif not any(
                other.title.lower() == reference.lower() or other.slug.lower() == reference.lower()
                for other in documents
            ):
                findings.append(
                    Finding(
                        doc.relative_path,
                        f"links to [[{reference}]], which matches no document",
                        WARNING,
                        quoted=(f"[[{reference}]]",),
                    )
                )
    return findings


def _check_target_alias(documents: list[ContentDocument]) -> list[Finding]:
    """`confluence:` at the top level and `targets.confluence` must agree.

    The top-level block is the older spelling and is read as the alias of
    the newer one. A file carrying both with different contents would
    publish to whichever the reader happened to prefer, which is a page
    nobody chose; reported rather than resolved.
    """
    findings: list[Finding] = []
    for doc in documents:
        legacy = doc.metadata.get("confluence")
        general = doc.metadata.get("targets")
        if not isinstance(legacy, dict) or not isinstance(general, dict):
            continue
        inner = general.get("confluence")
        if isinstance(inner, dict) and inner != legacy:
            findings.append(
                Finding(
                    doc.relative_path,
                    "declares `confluence:` and `targets.confluence:` with different "
                    "contents — keep one, or make them agree",
                )
            )
    return findings


def _check_publishable(documents: list[ContentDocument]) -> list[Finding]:
    findings: list[Finding] = []
    for doc in documents:
        block = doc.confluence
        if block and not doc.space:
            findings.append(
                Finding(
                    doc.relative_path,
                    "declares a `confluence:` block with no `space:`, so it cannot be "
                    "published anywhere",
                )
            )
        if not doc.tier:
            legacy = next(
                (
                    part
                    for part in PurePosixPath(doc.relative_path).parts[:-1]
                    if part.lower() in LEGACY_TIER_DIRS
                ),
                None,
            )
            findings.append(
                Finding(
                    doc.relative_path,
                    # A directory an earlier `generate` wrote (#411): say where
                    # it belongs, not only that it is unrecognized.
                    f"is under {legacy}/, where `generate` wrote Policies before #411 — "
                    f"move it to {LEGACY_TIER_DIRS[legacy.lower()]}/"
                    if legacy
                    else "has no tier — put it under policies/, standards/ or procedures/, "
                    "or set `tier:` in its frontmatter",
                    WARNING,
                )
            )
        if not doc.owner:
            findings.append(
                Finding(
                    doc.relative_path,
                    "has no owner, so an answer drawn from it cannot say who is accountable",
                    WARNING,
                )
            )
    return findings


def _held_open_by_fence(
    doc: ContentDocument, kind: str, close: str, block: int, fence: int, read_as_code: int | None
) -> Finding:
    """A block left open with a code fence in the way (723): the advice names the
    fence, since the block's own close may well be there, read as code. It points
    at the fence. **Its numbers are the file's**, not the body's as most messages
    count: a line number is all that finds a fence, and a closing fence put under
    the wrong line can swallow the block's open and silence this very finding.

    `read_as_code` is the close the fence read, when that fence paired with a later
    fence line. "Never closed" isn't true of it, and what was measured is a close
    inside a fence: a closed example holding the same line reads the same, so the
    advice gives both ways out."""
    block += doc.body_offset
    fence += doc.body_offset
    if read_as_code is not None:
        return Finding(
            doc.relative_path,
            f"the code fence opened at line {fence} reads the `{close}` at line "
            f"{read_as_code + doc.body_offset} as code, so the {kind} block that starts at line "
            f"{block} has no close; if that line is the block's close, close the fence before "
            f"it, otherwise put the block's `{close}` back",
            WARNING,
            line=fence,
            line_in_file=True,
        )
    return Finding(
        doc.relative_path,
        f"the code fence opened at line {fence} is never closed, so the {kind} block that "
        f"starts at line {block} runs to the end of the document; close the fence",
        WARNING,
        line=fence,
        line_in_file=True,
    )


def _check_source_blocks(documents: list[ContentDocument]) -> list[Finding]:
    """A Standard's source block that lost its `</details>` (#17), or that a code
    fence holds open.

    Its quoted text is then read as the document's own sentences
    (`content.sources.blank_source_blocks` leaves it, the loud direction),
    and the page renders everything after it inside the block."""
    from ..sources import SOURCE_BLOCK_CLOSE, fence_held_source_blocks, unclosed_source_blocks

    findings: list[Finding] = []
    for doc in documents:
        unclosed = unclosed_source_blocks(doc.body)
        held = fence_held_source_blocks(doc.body) if unclosed else {}
        for line in unclosed:
            if line in held:
                findings.append(
                    _held_open_by_fence(doc, "source", SOURCE_BLOCK_CLOSE, line, *held[line])
                )
                continue
            findings.append(
                Finding(
                    doc.relative_path,
                    f"source block opened at line {line} is not closed, so its quoted text is "
                    "read as the document's own",
                    WARNING,
                    line=line,
                )
            )
    return findings


def _check_canned_blocks(documents: list[ContentDocument]) -> list[Finding]:
    """A Standard's canned blocks (537): one that lost its `</div>`, one a code
    fence holds open, and a "How to read this document" block whose number is not
    the document's.

    A block ends at its own `</div>` or not at all: the search for the close
    stops at a second heading, a raw `<div` or the next canned block
    (`content.canned._blocks`), so a lost close leaves that one block open and
    never reaches over the text that follows. An open block is read as the
    document's own text (`content.canned.blank_canned_blocks` leaves it, the
    loud direction), `policyforge build` does not rewrite it, and the page
    renders what follows inside it. The number is compared with
    `count_undecided`, the function that wrote it, so a difference means the
    document changed after the block was written; `policyforge build` writes
    the block again. A block a person reworded to state no number is not
    compared: there is nothing it claims."""
    from policyforge.content import canned
    from policyforge.parameters.tokens import count_undecided

    findings: list[Finding] = []
    for doc in documents:
        unclosed = canned.unclosed_canned_blocks(doc.body)
        held = canned.fence_held_canned_blocks(doc.body) if unclosed else {}
        for line in unclosed:
            if line in held:
                findings.append(_held_open_by_fence(doc, "canned", canned.CLOSE, line, *held[line]))
                continue
            findings.append(
                Finding(
                    doc.relative_path,
                    f"canned block opened at line {line} has no `</div>` before the next "
                    "heading, `<div` or canned block, so it is read as the document's own text "
                    "and `policyforge build` does not rewrite it; put its `</div>` back",
                    WARNING,
                    line=line,
                )
            )
        spans = [s for s in canned.canned_spans(doc.body) if s.name == canned.READING]
        if not spans:
            continue
        lines = doc.body.split("\n")
        stated = canned.stated_undecided("\n".join(lines[spans[0].start : spans[0].end + 1]))
        actual = count_undecided(doc.body).total
        if stated is not None and stated != actual:
            findings.append(
                Finding(
                    doc.relative_path,
                    f"the 'How to read this document' block states {stated} undecided "
                    f"placeholder(s) and the document has {actual}; `policyforge build` "
                    "writes the block again",
                    WARNING,
                )
            )
    return findings


def _check_source_fidelity(
    documents: list[ContentDocument], config: dict | None = None, cited=None
) -> list[Finding]:
    """Every quote in a Standard's source blocks is its catalog's text (#17,
    part 2b; 80's 6048: a mis-quote is an ERROR).

    Read against every catalog on disk (`content.sources.fidelity_findings`):
    a block is markdown anyone can edit, so the marker that keeps `deontic`
    from reading a quote as an obligation proves nothing about what the quote
    says. A block naming a catalog that isn't on this machine is a warning,
    since it can't be checked here. The index is built only when some
    document has a block. A quote of a reference-only statement (982) goes
    in `cited.reference`, when given, for `check`'s one line per document
    (15047)."""
    from policyforge.frameworks.registry import catalogs_by_id

    from ..sources import fidelity_findings, has_source_blocks, source_index_of

    with_blocks = [doc for doc in documents if has_source_blocks(doc.body)]
    if not with_blocks:
        return []
    sources = source_index_of(f for f in catalogs_by_id(config).values() if f.has_controls)
    findings: list[Finding] = []
    for doc in with_blocks:
        titles: dict[tuple[int, str], tuple[tuple[str, ...], bool]] = {}
        held = cited.reference.setdefault(doc.relative_path, set()) if cited is not None else None
        for line, message, error in fidelity_findings(
            doc.body, sources, titles=titles, reference=held
        ):
            finding = _at_line(doc.relative_path, line, message, ERROR if error else WARNING)
            quoted, licensed = titles.get((line, message), ((), False))
            finding.quoted = quoted
            finding.licensed_source = licensed
            findings.append(finding)
    return findings
