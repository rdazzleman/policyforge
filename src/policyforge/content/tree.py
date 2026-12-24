"""Reading a directory of markdown documents into something addressable.

A document on disk is a file; a document in a governance program is a thing
with a tier, an owner and a published location. This module is the mapping
between the two, and it is deliberately tolerant about how much of that a
file actually declares.

Frontmatter is the explicit form:

    ---
    title: Access Control Standard
    tier: standard
    topic: Access Control
    owner: Security Engineering
    confluence:
      space: ENG
      title: Access Control Standard
    ---

Nothing requires it. A file with no frontmatter still resolves: the tier
comes from the directory it sits in (`standards/` -> standard, the layout
`policyforge generate` already writes), the slug from the filename, and the
title from the first H1. That matters because the documents this project has
already generated carry no frontmatter at all, and a content model that only
works for files written after it existed is a migration nobody performs.

Where both are present, frontmatter wins. It is the only place a document
can say something the filesystem cannot express — which published page it
corresponds to, most importantly, since a repo path and a Confluence title
are not the same string and pretending otherwise is how a publish lands on
the wrong page.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.topics.registry import owner_name

#: Directory name -> tier. **The one table** for where a tier's documents
#: live: `check` reads it one way and every writer (`generate`, `pull`)
#: reads it the other, through
#: `TIER_DIRECTORY`. Until #411 this comment said these were "the names
#: `policyforge generate` already writes into"; generate spelled its own
#: directory `f"{tier}s"`, so every generated Policy went to `policys/`,
#: which nothing here reads.
TIER_DIRS = {
    "policies": "policy",
    "standards": "standard",
    "procedures": "procedure",
    # The plans 800-53 programs require by name (450): owned like a Policy,
    # operational like a Procedure, and no topic's, so a tier of their own.
    "plans": "plan",
}

#: Tier -> its directory, for every writer (#411).
TIER_DIRECTORY = {tier: directory for directory, tier in TIER_DIRS.items()}

#: Tiers no topic owns: `TIER_DIRS` gives plans a tier of their own for that reason.
TOPICLESS_TIERS = {"plan"}

#: File names that describe a directory rather than being a document in it.
DIRECTORY_PAGES = {"readme", "index"}

#: Why `is_topicless` said so, in the words a report prints.
NOT_A_TOPIC = "not a governance document (content/tree.py)"

#: Directories an earlier version wrote that no reader here recognizes ->
#: where their documents belong. `check` names them rather than passing
#: them over; until 1.9 `import-confluence` read a predecessor there, so
#: an existing tree's content class was not lost in the move (#411).
LEGACY_TIER_DIRS = {"policys": "policies"}

#: Directories that are never documents. `synthesis/` holds requirement
#: lists the generator consumes rather than anything anyone reads as a
#: document, and dotted directories are this tool's own state.
EXCLUDED_DIRS = {"synthesis", "edits"}

_HEADING_RE = re.compile(r"^#[ \t]+(?P<title>.+?)[ \t]*$", re.MULTILINE)
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\((?P<target>[^)\s]+)(?:[ \t]+\"[^\"]*\")?\)")
_WIKILINK_RE = re.compile(r"\[\[(?P<target>[^\]|]+?)(?:\|[^\]]*)?\]\]")


class ContentError(ValueError):
    """Raised when a file cannot be read as a document.

    Names the path, because the caller's job on catching this is to tell
    somebody which file to go and look at.
    """


@dataclass
class ContentDocument:
    """One markdown file, resolved."""

    path: Path
    #: Path relative to the content root, with forward slashes on every
    #: platform. This is the citation target, so it has to be the string a
    #: reader can paste into a repo URL rather than a Windows-flavored one.
    relative_path: str
    title: str
    body: str
    tier: str = ""
    slug: str = ""
    metadata: dict = field(default_factory=dict)
    #: How many lines of the file come before the body: its front matter and
    #: the blank lines around it. Line N of `body` is line N + this of the file.
    body_offset: int = 0
    #: `text_digest` of the file as `load_content_tree` read it; "" for a
    #: document that was not read from a tree.
    digest: str = ""

    @property
    def cited_body(self) -> str:
        """The body as every reader of its citations reads it (536; product's
        ruling (c), 7592): a Procedure's `traceability:` block put back on the
        headings and steps it was drafted on, at the same line numbers
        (`traceability.citation_text`). Any other document's body, as is."""
        from .traceability import citation_text

        return citation_text(self)

    @property
    def targets(self) -> dict:
        """Every destination this file declares, keyed by kind of store.

        The general spelling is a `targets:` block with one entry per kind:

            targets:
              confluence: {space: SEC, title: Access Review Standard}

        `confluence:` at the top level — the spelling every existing tree
        uses — is an alias for `targets.confluence`, and keeps working. A
        file that carries both is read from the top-level block, and
        `check` reports the two when they disagree, so the alias can never
        silently mean two different pages.
        """
        block = self.metadata.get("targets")
        targets = (
            {str(kind): entry for kind, entry in block.items() if isinstance(entry, dict)}
            if isinstance(block, dict)
            else {}
        )
        legacy = self.metadata.get("confluence")
        if isinstance(legacy, dict):
            targets["confluence"] = legacy
        return targets

    def target(self, kind: str) -> dict:
        """The declared destination of one kind, or {} when there is none."""
        return self.targets.get(kind) or {}

    @property
    def confluence(self) -> dict:
        """The `confluence:` frontmatter block, if this file declares one,
        under either spelling."""
        return self.target("confluence")

    @property
    def space(self) -> str:
        return str(self.confluence.get("space") or "")

    @property
    def page_title(self) -> str:
        """The published page's title, which need not match the document's.

        Falls back to the document title: for a document that has never been
        published, that is the best guess available, and a publish would
        create the page under it.
        """
        return str(self.confluence.get("title") or self.title)

    @property
    def page_id(self) -> str:
        return str(self.confluence.get("page_id") or self.confluence.get("id") or "")

    @property
    def topic(self) -> str:
        return str(self.metadata.get("topic") or "")

    @property
    def owner(self) -> str:
        return owner_name(self.metadata.get("owner"))

    @property
    def segment(self) -> str:
        """The segment slug this document belongs to, or empty if unsegmented (#200)."""
        return str(self.metadata.get("segment") or "")

    @property
    def references(self) -> list[str]:
        """Other documents this one links to, as written.

        Both markdown links and `[[wikilinks]]` are read, since a repo of
        governance documents tends to accumulate both. Anchors and external
        URLs are dropped: the question this answers is "what else should I
        read alongside this?", and an https link to a vendor's docs is not
        an answer to it.
        """
        found: list[str] = []
        for match in _MD_LINK_RE.finditer(self.body):
            target = match.group("target").split("#", 1)[0].strip()
            if target and "://" not in target and target not in found:
                found.append(target)
        for match in _WIKILINK_RE.finditer(self.body):
            target = match.group("target").strip()
            if target and target not in found:
                found.append(target)
        return found


def first_heading(body: str) -> str:
    """The document's first H1, or an empty string when it has none."""
    match = _HEADING_RE.search(body)
    return match.group("title").strip() if match else ""


def _title_from_slug(slug: str) -> str:
    return " ".join(word for word in re.split(r"[-_]+", slug) if word).title()


def _tier_from_path(path: Path, root: Path) -> str:
    """The tier implied by any directory between the root and the file.

    Walks the whole relative path rather than only the immediate parent, so
    that both `standards/access-control.md` and a nested
    `access-control/standards/current.md` resolve.
    """
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = Path(path.name)
    for part in relative.parts[:-1]:
        tier = TIER_DIRS.get(part.lower())
        if tier:
            return tier
    return ""


def is_topicless(doc: ContentDocument) -> bool:
    """Whether this tree says a file is no topic's: a plan, or a README or index
    describing a directory. **The one classification** `zardoz discover` (722) and
    `zardoz sync` (764) read.
    A file's own `topic:` still wins, as frontmatter does everywhere here. `tier`
    rather than the directory, since `tier: plan` makes a plan wherever it sits."""
    if doc.topic:
        return False
    return (
        doc.tier.lower() in TOPICLESS_TIERS
        or Path(doc.relative_path).stem.lower() in DIRECTORY_PAGES
    )


def body_offset(text: str, body: str) -> int:
    """How many lines of `text`, a file as read, come before `body`, the content
    its front matter's parser returned: the file's own tail, stripped."""
    from policyforge.textfile import without_bom

    text = without_bom(text)
    return text[: text.rfind(body)].count("\n") if body else 0


def parse_document(text: str, *, path: Path, root: Path) -> ContentDocument:
    """Resolve one markdown file's text into a document.

    Frontmatter is authoritative where present; everything it omits is
    inferred from the file's location and content.
    """
    from policyforge.textfile import loads_frontmatter, without_bom

    # One leading U+FEFF (UTF-8 BOM) hid the `---` (#424). `loads_frontmatter`
    # drops exactly one, as every reader does; the rule check below reads the
    # same text it reads (b5 on PR 433: dropping one here too dropped two).
    try:
        parsed = loads_frontmatter(text)
    except Exception as exc:  # the YAML parser raises several distinct types
        raise ContentError(f"frontmatter is not valid YAML: {exc}") from exc

    # A file that opens with a horizontal rule and has another one later
    # reads as a frontmatter block whose YAML is a string, a list or only a
    # comment (a heading). python-frontmatter drops a block that isn't a
    # mapping without a word, and the text between the rules went with it:
    # `publish` (and `export-confluence`, until 1.9) sent the page without it (9b, PR
    # 405). Refused by name instead. An empty block is fine.
    from frontmatter.default_handlers import YAMLHandler

    yaml_handler = YAMLHandler()
    text = without_bom(text)  # what `loads_frontmatter` parsed
    try:
        # `detect` matches the opening fence alone; with no closing one,
        # `split` raises, and python-frontmatter itself reads the file as
        # having no frontmatter, so it is all body and nothing is lost.
        block = yaml_handler.split(text)[0] if yaml_handler.detect(text) else ""
    except ValueError:
        block = ""
    if block.strip() and not isinstance(yaml_handler.load(block), dict):
        raise ContentError(
            "the text between the opening `---` and the next one is read as "
            "frontmatter, but it isn't `key: value` pairs, so it would be lost. "
            "If the file opens with a horizontal rule, start it with its heading "
            "instead, or write the rule as `***`."
        )

    metadata = dict(parsed.metadata)
    body = parsed.content
    slug = str(metadata.get("slug") or path.stem)
    title = str(metadata.get("title") or first_heading(body) or _title_from_slug(slug))

    try:
        relative_path = path.relative_to(root).as_posix()
    except ValueError:
        relative_path = path.name

    return ContentDocument(
        path=path,
        relative_path=relative_path,
        title=title,
        body=body,
        tier=str(metadata.get("tier") or _tier_from_path(path, root)),
        slug=slug,
        metadata=metadata,
        body_offset=body_offset(text, body),
    )


def render_document(metadata: dict, body: str) -> str:
    """Serialize frontmatter plus body, the way a file in the tree looks.

    The inverse of `parse_document`, used when a live page is pulled down
    into the tree: the binding back to the page it came from has to be
    written into the file, or the next publish would not know where it goes.

    Keys are emitted in the order given rather than sorted, because a human
    opens this file and `title` belongs above `confluence:`. Empty values
    are dropped so a pulled document does not arrive full of blank fields
    nobody filled in.
    """
    import yaml

    kept = {key: value for key, value in metadata.items() if value not in ("", None, [], {})}
    if not kept:
        return body.rstrip() + "\n"
    front = yaml.safe_dump(kept, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{front}\n---\n\n{body.strip()}\n"


def load_content_tree(
    root: Path, *, excluded: set[str] | None = None
) -> tuple[list[ContentDocument], list[tuple[str, str]]]:
    """Every markdown document under `root`, plus what could not be read.

    Returns `(documents, problems)` rather than raising, for the same reason
    sync does: one file with a broken frontmatter block should cost you that
    file, not the other forty. Problems are `(path, reason)` pairs for the
    caller to report.

    Directories beginning with `.` are skipped wholesale — that is where
    this tool keeps its own state, and a corpus that ingested its own
    snapshot would be answering questions from a copy of itself.
    """
    documents: list[ContentDocument] = []
    problems: list[tuple[str, str]] = []

    for path in document_paths(root, excluded=excluded):
        relative = path.relative_to(root)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            problems.append((relative.as_posix(), f"could not be read: {exc}"))
            continue
        try:
            document = parse_document(text, path=path, root=root)
        except ContentError as exc:
            problems.append((relative.as_posix(), str(exc)))
            continue
        document.digest = text_digest(text)
        documents.append(document)

    return documents, problems


def document_paths(root: Path, *, excluded: set[str] | None = None) -> list[Path]:
    """The files under `root` that are documents, in order; none when it isn't there.

    One walk, so that what `load_content_tree` reads and what a comparison
    against an earlier read looks at can't be two different populations.
    """
    skip = EXCLUDED_DIRS if excluded is None else excluded
    if not root.exists():
        return []
    return [
        path
        for path in sorted(root.rglob("*.md"))
        if not any(
            part.startswith(".") or part.lower() in skip
            for part in path.relative_to(root).parts[:-1]
        )
    ]


def text_digest(text: str) -> str:
    """A document's text as a stamp to compare later.

    Taken over the text `read_text` gives, which reads CRLF as LF, so a
    checkout's line endings don't read as an edit.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_digest(path: Path) -> str:
    """`text_digest` of a file, or "" when it can't be read as text."""
    try:
        return text_digest(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""
