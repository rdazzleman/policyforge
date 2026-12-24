"""A local snapshot of the documents Zardoz answers from.

Documents reach the corpus from two places, and the difference is about
authority rather than convenience:

* **markdown** — files in the content tree. In a repo-backed setup these are
  the source of truth: they are what review happens on, what git history
  records, and what gets published. Reading them needs no network and no
  credentials at all, which means the whole answering path can be developed,
  tested and demonstrated without an Atlassian account.
* **confluence** — pages fetched from the wiki. In a repo-backed setup this
  is the *published output*, useful for finding what has drifted from the
  tree; where the wiki is still the system of record it is the only source
  there is. Either way it costs a round trip per page.

Why a snapshot rather than reading live on every question: a Confluence round
trip is 300-800ms, answering one question well wants several, the API is
rate-limited per token, and a conversation is a burst rather than a trickle.
A local corpus also means retrieval can be developed against fixtures that
answer identically every time, which is what keeps ranking work honest.

Orthogonally to where a document came from, the corpus carries two
confidence levels, and the distinction is load-bearing:

* **trusted** — the document knows who is accountable for it, because the
  topic registry declares it or its frontmatter says so. An answer drawn
  from it can name an owner and say whether a threshold belongs there.
* **supporting** — real content that nobody has claimed: a page from the
  configured extra space, or a file in the tree with no topic and no owner.
  Answers may draw on it and must say they did.

Sync is deliberately forgiving of individual failures and unforgiving of
silent ones. A registry page whose title no longer matches is recorded as a
skip with its reason and the run continues, because one renamed page should
not cost you the other nineteen topics. But a sync that resolved *nothing*
will not overwrite a corpus that has documents in it: losing a working
snapshot to a typo'd space key is a failure you would discover by getting
worse answers, which is the worst way to discover anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from policyforge.textfile import write_text_lf
from policyforge.topics.registry import Topic

DEFAULT_CORPUS_DIR = Path("output/.zardoz")
#: Names a directory as a corpus this tool owns (767). A corpus's `docs/` and a
#: person's `docs/` are the same directory whenever the corpus dir is their project.
CORPUS_MARKER = ".policyforge-corpus"
#: Where a refusal says a corpus can go: hidden, so a tree holding it doesn't read it.
SUGGESTED_CORPUS_DIR = Path(".policyforge/corpus")
DEFAULT_CONTENT_DIR = Path("docs")

#: What follows a re-sync, by surface, because a session only sees a snapshot
#: it has loaded. A person at the shell has /reload; an MCP client has no such
#: command, and the server reads its snapshot once, when it starts.
AFTER_SYNC = {"zardoz": "then /reload", "mcp": "then restart this server"}


def after_sync(surface: str) -> str:
    """The remedy a reader on `surface` can run. A new surface has to state its own."""
    try:
        return AFTER_SYNC[surface]
    except KeyError:
        raise ValueError(
            f"surface {surface!r} has no entry in AFTER_SYNC: say what its reader does "
            "after a re-sync"
        ) from None


def no_corpus_remedy(surface: str, corpus_dir: Path) -> str:
    """What a session with nothing synced says to do, the one sentence wherever it says it.

    `corpus_dir` is the one the session reads: a sync of any other leaves it empty.
    """
    return (
        f"Run `{_printable(sync_command(corpus_dir, None))}` — "
        f"that needs no Confluence credentials — {after_sync(surface)}."
    )


def rebuild_remedy(surface: str | None, corpus_dir: Path) -> str:
    """What a snapshot this version can't read says to do. With no surface there is no
    session holding a snapshot, so a sync is all there is to do."""
    then = f", {after_sync(surface)}" if surface else ""
    return f"Run `{shown_sync(corpus_dir)}` to rebuild it{then}."


def content_tree(config: dict | None, override: Path | None = None) -> Path:
    """The markdown content tree: `override`, then `zardoz.content_dir`, then
    `DEFAULT_CONTENT_DIR`.

    The one place the order is written. It takes the config it is handed and
    reads no file, so a caller that holds a config dict (the shell, the MCP
    server) and one that loads the project's (`cli._common._content_dir`)
    cannot disagree about where the tree is.
    """
    if override is not None:
        return override
    configured = ((config or {}).get("zardoz") or {}).get("content_dir") or ""
    return Path(configured) if configured else DEFAULT_CONTENT_DIR


def session_tree(config: dict | None, corpus: Corpus | None) -> Path | None:
    """The tree a session's analyses read, or None when nothing names one and
    `DEFAULT_CONTENT_DIR` is absent.

    The tree the corpus was synced from comes first (715): `sync --content-dir`
    writes it in the record, and a session that answered from one tree and
    checked another would be reporting on documents nobody asked about. A sync
    from Confluence alone records none, and `content_tree`'s order takes over.

    A tree the record or the config NAMES stays that path whether or not it
    exists, so a typo says "No content tree at custm" rather than being read
    as unset and answered from `docs/`. Only the default is asked whether it
    is there.
    """
    recorded = corpus.content_dir if corpus is not None else ""
    tree = content_tree(config, Path(recorded) if recorded else None)
    named = recorded or ((config or {}).get("zardoz") or {}).get("content_dir")
    return tree if named or tree.exists() else None


def reported_tree(tree: Path | None, corpus: Corpus | None) -> Path | None:
    """`tree` as a report writes a document's path under it (product's 721/11158).

    Relative to where this runs when the tree is under it, so the machine's layout and
    the user's home directory stay out of a reply. A tree outside it reads the way `sync`
    was given it, or as the record has it relative to the project when this runs elsewhere.
    The session keeps the absolute path, to find the tree from anywhere.
    """
    if tree is None or not tree.is_absolute():
        return tree
    try:
        return tree.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        recorded = corpus is not None and corpus.content_dir and Path(corpus.content_dir) == tree
        return Path(corpus.content_dir_given) if recorded and corpus.content_dir_given else tree


def usable_tree(tree: Path, corpus: Corpus | None) -> Path:
    """`reported_tree` where those words lead to `tree` from here, so a read or a command
    can take them; `tree` where they don't, as from a directory other than the sync's."""
    reported = reported_tree(tree, corpus)
    return reported if reported.resolve() == tree.resolve() else tree


def tree_in_use(config: dict | None, corpus: Corpus | None) -> str:
    """Which tree `session_tree` chose and why, in words; "" for none."""
    tree = session_tree(config, corpus)
    if tree is None:
        return ""
    if corpus is not None and corpus.content_dir:
        source = "from the last sync"
    elif ((config or {}).get("zardoz") or {}).get("content_dir"):
        source = "from zardoz.content_dir"
    else:
        source = "the default"
    missing = "" if tree.exists() else ", which is not there"
    return f"{_printable(_shown(reported_tree(tree, corpus)))}, {source}{missing}"


TRUSTED = "trusted"
SUPPORTING = "supporting"

MARKDOWN = "markdown"
CONFLUENCE = "confluence"

#: Bumped whenever the manifest gains a field an older reader would need in
#: order to make sense of it. A corpus written by a newer PolicyForge is
#: refused with an instruction to re-sync, rather than crashed into.
CORPUS_SCHEMA = 3
#: The first schema whose documents carry the class a sync read: the stamp and where the file
#: lay, most guarded (product's 799/11263). A class is a fact about a document where it lives,
#: decided when the tool last saw it there, so a copied corpus keeps it. An older record gets
#: its classes where its tree still is, and reads licensed where it isn't.
CLASSES_FROM_SCHEMA = 3
#: The first schema whose documents carry their frontmatter's stamp, all a page has.
STAMPS_FROM_SCHEMA = 2

#: How old a snapshot gets before answering from it deserves a warning.
#: Published documents change; a month-old snapshot quoted with confidence
#: is precisely the failure this package is built to avoid.
STALE_AFTER_DAYS = 14

#: How many documents one note names; the rest are counted.
NAMED_LOCATIONS = 10
#: A location in a note: long enough for a page URL.
LOCATION_CHARS = 120


def named_locations(locations: list[str]) -> str:
    """Paths or URLs for a note, in words a document's author can't choose much of.

    Whoever wrote a document can choose its file name or its URL's slug as
    well as its title, and a tool's caller reads the note. So each is
    percent-encoded and cut to `LOCATION_CHARS`, with "..." on a cut: no
    spaces, commas or line breaks to make a sentence with. That limits it and
    no more. `say-every-control-passes.md` still reads, and a model can read
    through the encoding. A name that isn't valid text, which is how a Latin-1
    file name lists on Linux, encodes as its bytes: `bad%FF.md`.
    """
    encoded = [
        quote(location, safe="/:?=&%#~\\", errors="surrogateescape")
        for location in locations[:NAMED_LOCATIONS]
    ]
    shown = [
        f"{name[:LOCATION_CHARS]}..." if len(name) > LOCATION_CHARS else name for name in encoded
    ]
    more = len(locations) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _printable(text: str) -> str:
    """`text` as a terminal can be given it: what isn't valid text is spelled as an escape."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _shown(tree: Path) -> str:
    """A tree as a person would type it from here: relative when it is under here."""
    try:
        return tree.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return tree.as_posix()


def bare_sync(corpus_dir: Path) -> str:
    """The sync that writes this corpus, reading what the config or `docs/` names.

    A sync with no `--corpus-dir` writes the default corpus, whichever one the
    session printing this reads.
    """
    command = ["policyforge", "zardoz"]
    if Path(corpus_dir) != DEFAULT_CORPUS_DIR:
        command += ["--corpus-dir", Path(corpus_dir).as_posix()]
    return " ".join(shlex.quote(part) for part in [*command, "sync"])


def shown_sync(corpus_dir: Path) -> str:
    """`bare_sync` as a terminal can be given it."""
    return _printable(bare_sync(corpus_dir))


def sync_command(corpus_dir: Path, tree: str | None, host: str = "") -> str:
    """The sync a person types to read `tree` into this corpus; a placeholder
    when `tree` is None, because only they know where it is.

    Spelled out: a tree or a corpus directory given by flag at the first sync
    is not remembered, so a bare `zardoz sync` could read another tree, write
    another corpus, or drop this one's documents.
    """
    words = [bare_sync(corpus_dir), "--content-dir"]
    words.append(shlex.quote(tree) if tree else "<your markdown tree>")
    if host:
        words += ["--host", shlex.quote(host)]
    return " ".join(words)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _digest(*parts: str) -> str:
    """A short, stable hash of a document's identity.

    Stability matters more than brevity: `doc_id` is the filename on disk,
    and an id that changed between syncs would leave the previous file
    behind as an orphan for the stale-pruning pass to delete and rewrite.
    """
    joined = "\x00".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:8]


def _doc_id(*, prefix: str, name: str, identity: str) -> str:
    """Build a filesystem-safe id, falling back to a hash when it must.

    `slugify` keeps only ASCII alphanumerics, so a title written in
    Japanese, Russian, or any other non-Latin script slugifies to nothing at
    all. Left alone, every such page in one space collapses onto a single id
    and they overwrite each other's bodies on disk — the corpus then serves
    one document's text under another's title, which is the exact confident
    wrongness the whole package exists to prevent. So an empty slug becomes
    a hash of the identity instead: opaque to read, but distinct, stable,
    and never someone else's content.
    """
    stem = slugify(name) or f"doc-{_digest(identity)}"
    head = slugify(prefix)
    return f"{head}-{stem}" if head else stem


def _ensure_unique_ids(documents: list[CorpusDocument]) -> None:
    """Give every document its own id, in place.

    `_doc_id` removes the common collision, but two genuinely different
    titles can still slugify the same way ("A/B Testing" and "A B Testing").
    Whoever arrives second takes a suffixed id rather than silently
    inheriting the first one's file.
    """
    seen: set[str] = set()
    for doc in documents:
        candidate = doc.doc_id
        if candidate in seen:
            candidate = f"{doc.doc_id}-{_digest(doc.source, doc.space, doc.title, doc.path)}"
        while candidate in seen:  # pragma: no cover - a hash collision
            candidate = f"{candidate}-x"
        seen.add(candidate)
        doc.doc_id = candidate


@dataclass
class CorpusDocument:
    """One document, as Zardoz holds it.

    `body` is markdown and lives in its own file rather than in the
    manifest: it is the only large field, and keeping the manifest small
    means listing what is synced does not mean parsing every document.
    """

    doc_id: str
    title: str
    space: str
    confidence: str
    #: Where this came from — `markdown` or `confluence`. Answers cite the
    #: two differently: a repo path is something the reader can open and
    #: change, a wiki URL is something they can only read.
    source: str = CONFLUENCE
    #: Repo-relative path, for markdown documents.
    path: str = ""
    #: The Confluence page a markdown document publishes to, when its
    #: frontmatter binds one. A repo path and a page title are different
    #: strings — `standards/ac.md` can publish to "Acme Access Control
    #: Standard" — so the binding has to be carried rather than inferred,
    #: or a file and its own published copy both end up in the corpus.
    published_title: str = ""
    page_id: str = ""
    version: int = 0
    webui_url: str = ""
    tier: str = ""
    topic: str = ""
    owner: str = ""
    labels: list[str] = field(default_factory=list)
    ancestors: list[str] = field(default_factory=list)
    #: What this document links to. The document graph, which a policy set
    #: generates naturally — a Standard and its Procedure cite each other.
    #: Confluence pages carry page titles here; markdown files carry link
    #: targets as written.
    references: list[str] = field(default_factory=list)
    #: Mentions that could not be resolved to a display name. Counted rather
    #: than ignored, because the field these usually appear in is "Owner".
    unresolved_users: int = 0
    #: Macros that survive reading but would be damaged by a write. Recorded
    #: so Zardoz can say "I can answer from this page but not safely change
    #: it" instead of proposing an edit that would flatten them.
    unsupported_macros: list[str] = field(default_factory=list)
    synced_at: str = ""
    #: What the document is, from its stamp (`content_class`, or
    #: `generated_by.content_class`), as a known class or "" (#327, CR-01), and for a file
    #: "licensed" where it lay under a licensed path when the sync read it (799/11263).
    #: The class an answer drawing on it carries to the model: it used to be
    #: dropped here, so a licensed-derived Standard synced into the corpus
    #: was answered through any model. A Confluence page carries no stamp.
    content_class: str = ""
    #: `text_digest` of the file as the sync read it, for a markdown document.
    #: "" in a snapshot from before digests were kept, and on a Confluence
    #: page, whose copy of record isn't on this disk.
    digest: str = ""
    body: str = ""

    @property
    def label(self) -> str:
        return f"{self.title} ({self.tier})" if self.tier else self.title

    @property
    def slug(self) -> str:
        """The file's name without its extension, as the content tree calls it."""
        return Path(self.path).stem if self.path else ""

    @property
    def is_trusted(self) -> bool:
        return self.confidence == TRUSTED

    @property
    def location(self) -> str:
        """Where to send a reader to see this for themselves.

        One accessor over both sources, so that citation code never has to
        ask which kind of document it is holding.
        """
        return self.path if self.source == MARKDOWN else self.webui_url

    def reader_directed(self) -> list:
        """Stretches of this document that address their reader, not the org.

        Computed rather than stored. `body` is deliberately the only large
        field and the manifest is deliberately small, so a cached list of
        findings would be a third copy of text this can derive in a
        millisecond — and one that goes stale the moment the page is edited.

        See `zardoz/injection.py` for what counts and, more importantly, for
        what does not: a policy set is imperative from end to end, so
        commanding language is the content rather than the signal.
        """
        from .injection import scan_document

        return scan_document(self.title, self.body, self.frontmatter_fields())

    #: The string fields a document's frontmatter (or page properties) sets,
    #: which an answer can show: `owner` is printed inside the answer fence.
    #: Scanned with the body (#329).
    FRONTMATTER_FIELDS = ("owner", "topic", "tier", "published_title", "space", "page_id")

    def frontmatter_fields(self) -> list[tuple[str, str]]:
        """`(name, value)` for every non-empty frontmatter string, and each label."""
        fields = [(name, str(getattr(self, name))) for name in self.FRONTMATTER_FIELDS]
        fields += [("labels", str(label)) for label in self.labels]
        return [(name, value) for name, value in fields if value]

    @property
    def is_editable(self) -> bool:
        """Whether a change to this document can be made safely.

        A markdown file always can be — it is a file, and review happens on
        the diff. A Confluence page carrying macros this project cannot
        round-trip cannot, and saying so beats proposing an edit that would
        silently flatten them.
        """
        return self.source == MARKDOWN or not self.unsupported_macros


@dataclass
class TreeChanges:
    """How the content tree differs from what the sync read, as paths in the tree."""

    #: Indexed, and the file now reads differently, or can't be read.
    changed: list[str] = field(default_factory=list)
    #: In the tree, and not in the corpus.
    not_indexed: list[str] = field(default_factory=list)
    #: Indexed, and the file is gone.
    removed: list[str] = field(default_factory=list)
    #: The tree itself isn't there, so nothing could be compared.
    tree_gone: bool = False

    def __bool__(self) -> bool:
        return bool(self.changed or self.not_indexed or self.removed or self.tree_gone)


@dataclass
class Corpus:
    """Everything synced, with the lookups answering needs."""

    documents: list[CorpusDocument] = field(default_factory=list)
    synced_at: str = ""
    host: str = ""
    #: The manifest schema it was written with: below `CLASSES_FROM_SCHEMA`,
    #: the record didn't carry the classes `load_corpus` then read for it.
    schema: int = CORPUS_SCHEMA
    #: Why an older record's documents read as licensed: its tree can't speak for them (799).
    held_because: str = ""
    #: The content tree the sync read, as an absolute path, so a shell started
    #: from anywhere compares against that tree and not whatever a relative
    #: path reaches from there. "" when it read none, or kept no digests.
    content_dir: str = ""
    #: The tree in the words `sync` was given. "" from a sync before this was recorded.
    content_dir_given: str = ""
    #: The directory this corpus's record leads to, which is what its tree and it share (799).
    recorded_dir: Path | None = None
    #: Files the sync found in the tree and couldn't index -> their digest
    #: then. The sync report named them; unchanged, they aren't news, and
    #: running sync again wouldn't index them.
    unindexed: dict[str, str] = field(default_factory=dict)

    @property
    def classes_recorded(self) -> bool:
        return self.schema >= CLASSES_FROM_SCHEMA

    @property
    def project_dir(self) -> Path | None:
        """The project this corpus was synced in, where its record leads to one. That's the
        project only when it holds `config/`: a tree at `output/docs` beside a corpus at
        `output/.zardoz` records `output`, and a guess at the directory above could as easily
        be somebody's home (product's ruling on 799)."""
        root = self.recorded_dir
        return root if root is not None and (root / "config").is_dir() else None

    def __len__(self) -> int:
        return len(self.documents)

    @property
    def trusted(self) -> list[CorpusDocument]:
        return [doc for doc in self.documents if doc.is_trusted]

    @property
    def supporting(self) -> list[CorpusDocument]:
        return [doc for doc in self.documents if not doc.is_trusted]

    @property
    def from_markdown(self) -> list[CorpusDocument]:
        return [doc for doc in self.documents if doc.source == MARKDOWN]

    @property
    def from_confluence(self) -> list[CorpusDocument]:
        return [doc for doc in self.documents if doc.source == CONFLUENCE]

    def by_topic(self, name: str) -> list[CorpusDocument]:
        return [doc for doc in self.documents if doc.topic.lower() == name.lower()]

    def get(self, doc_id: str) -> CorpusDocument | None:
        return next((doc for doc in self.documents if doc.doc_id == doc_id), None)

    @property
    def _synced_when(self) -> datetime | None:
        if not self.synced_at:
            return None
        try:
            when = datetime.fromisoformat(self.synced_at)
        except ValueError:
            return None
        return when.replace(tzinfo=UTC) if when.tzinfo is None else when

    @property
    def age_days(self) -> float | None:
        """How long ago this was synced, or None if that can't be told."""
        when = self._synced_when
        return None if when is None else (datetime.now(UTC) - when).total_seconds() / 86400

    @property
    def is_stale(self) -> bool:
        age = self.age_days
        return age is not None and age >= STALE_AFTER_DAYS

    def document_changed(self, doc: CorpusDocument) -> bool:
        """Whether this document's file no longer reads as the sync read it.

        False where that can't be told: a Confluence page, or a snapshot with
        no digests, which `tree_note` says for the whole corpus.
        """
        from policyforge.content.tree import file_digest

        if not self.content_dir or doc.source != MARKDOWN or not doc.digest:
            return False
        return file_digest(Path(self.content_dir) / doc.path) != doc.digest

    def tree_is_there(self) -> bool:
        """Whether the tree is where the record says, so a file's difference is a change to it.
        A tree that isn't there shows no file changed: the corpus was copied or the tree moved,
        and the record keeps what its sync read (product's 799/11263)."""
        return bool(self.content_dir) and Path(self.content_dir).is_dir()

    def tree_changes(self) -> TreeChanges | None:
        """The tree on disk against the record, or None when there's no tree to compare."""
        from policyforge.content.tree import document_paths, file_digest

        if not self.content_dir:
            return None
        root = Path(self.content_dir)
        if not root.is_dir():
            return TreeChanges(tree_gone=True)
        on_disk = {
            path.relative_to(root).as_posix(): file_digest(path) for path in document_paths(root)
        }
        indexed = {doc.path: doc.digest for doc in self.from_markdown}
        return TreeChanges(
            changed=sorted(
                path
                for path, digest in indexed.items()
                if path in on_disk and on_disk[path] != digest
            ),
            not_indexed=sorted(
                path
                for path, digest in on_disk.items()
                if path not in indexed and self.unindexed.get(path) != digest
            ),
            removed=sorted(path for path in indexed if path not in on_disk),
        )

    def tree_note(self, *, corpus_dir: Path = DEFAULT_CORPUS_DIR, surface: str = "zardoz") -> str:
        """What a session says about the tree against the record; "" for nothing.

        Compared when asked, never remembered: the edit this is for can land
        in the middle of a session. A remedy the reader can run where they are:
        see `AFTER_SYNC`.
        """
        then = after_sync(surface)
        changes = self.tree_changes()
        if changes is None:
            if not self.from_markdown:
                return ""
            return (
                "this snapshot predates document digests, so it can't tell which documents "
                f"changed since the sync: {self.resync(corpus_dir)}, {then}"
            )
        if not changes:
            return ""
        when = self._synced_when
        day = "an unknown date" if when is None else when.astimezone().date().isoformat()
        if changes.tree_gone:
            elsewhere = sync_command(corpus_dir, None, self.host)
            remedy = (
                "re-sync from where it is now"
                if Path(corpus_dir) == DEFAULT_CORPUS_DIR
                else f"run `{_printable(elsewhere)}`"
            )
            return (
                f"the content tree this snapshot was synced from on {day} is not at "
                f"{_printable(_shown(reported_tree(Path(self.content_dir), self)))}, "
                "so changes since then can't be told: "
                f"{remedy}, {then}"
            )
        said = [
            f"{len(paths)} document(s) {what} on {day}: {named_locations(paths)}"
            for what, paths in (
                ("changed since the sync", changes.changed),
                ("not indexed by the sync", changes.not_indexed),
                ("removed since the sync", changes.removed),
            )
            if paths
        ]
        return f"{'; '.join(said)}; {self._run_sync(corpus_dir)}, {then}"

    def resync(self, corpus_dir: Path) -> str:
        """How a sentence says to re-sync this snapshot: the word on the default
        corpus, and on another the command, since the word alone fills the default."""
        return "re-sync" if Path(corpus_dir) == DEFAULT_CORPUS_DIR else self._run_sync(corpus_dir)

    def sync_again(self, corpus_dir: Path, surface: str) -> str:
        """What puts a changed document back on the record, for a reader on `surface`."""
        return f"{self._run_sync(corpus_dir)}, {after_sync(surface)}"

    def _run_sync(self, corpus_dir: Path) -> str:
        command = self._sync_command(corpus_dir)
        # A path that isn't valid text can't be written out, let alone pasted back.
        return f"run `{command}`" if _printable(command) == command else "re-sync that tree"

    def _sync_command(self, corpus_dir: Path) -> str:
        """The sync that reads what this snapshot read again, into this corpus."""
        if self.content_dir:
            tree = usable_tree(Path(self.content_dir), self)
            return sync_command(corpus_dir, _shown(tree), self.host)
        host = ["--host", shlex.quote(self.host)] if self.host else []
        return " ".join([bare_sync(corpus_dir), *host])


@dataclass
class SyncReport:
    """What one sync did, and what it could not do."""

    synced: list[CorpusDocument] = field(default_factory=list)
    #: (what was being fetched, why it failed) — never raised, so that one
    #: bad page cannot cost the rest of the run.
    skipped: list[tuple[str, str]] = field(default_factory=list)
    corpus_dir: Path = DEFAULT_CORPUS_DIR
    #: Set when the run resolved nothing and an existing corpus was left
    #: alone rather than replaced with an empty one.
    refused_empty: bool = False
    #: (document, the stamped value) for each document whose `content_class`
    #: isn't a known class (#336). Read as licensed, and said once per document
    #: so a typo is visible, not silently over-protected (80's ruling).
    unknown_classes: list[tuple[str, str]] = field(default_factory=list)
    #: Tree files this run couldn't index -> their digest (`Corpus.unindexed`).
    unindexed: dict[str, str] = field(default_factory=dict)
    #: Supporting files `content.tree` says are no topic's (764).
    not_a_topic: list[str] = field(default_factory=list)
    #: Files under no topic that their own `owner:` line vouches for -> that owner (764).
    owner_from_the_file: dict[str, str] = field(default_factory=dict)
    #: The line saying this run marked an earlier version's corpus as the tool's.
    adopted: str = ""
    #: The line saying this run replaced a manifest it couldn't read (767/10773).
    manifest_replaced: str = ""
    #: Of the tree's files this run read, how many it recorded as licensed because nothing can
    #: say what they are (product's 799/11321), and how many it read.
    no_anchor: int = 0
    tree_files: int = 0

    @property
    def unresolved_users(self) -> int:
        return sum(doc.unresolved_users for doc in self.synced)

    def format_report(self) -> str:
        if self.refused_empty:
            return "\n".join(
                [
                    "Synced 0 documents, so the existing corpus was left in place.",
                    "",
                    *(f"  {what}: {why}" for what, why in self.skipped),
                    "",
                    "Nothing resolved, which usually means a wrong space key, a content "
                    "directory that isn't there, or pages that have been renamed. The "
                    "previous snapshot is untouched and Zardoz will keep answering from "
                    "it — fix the cause and sync again, or pass --allow-empty to clear "
                    "the corpus on purpose.",
                ]
            )

        trusted = [doc for doc in self.synced if doc.is_trusted]
        supporting = [doc for doc in self.synced if not doc.is_trusted]
        local = [doc for doc in self.synced if doc.source == MARKDOWN]
        remote = [doc for doc in self.synced if doc.source == CONFLUENCE]
        lines = [
            f"Synced {len(self.synced)} document(s) to {self.corpus_dir}",
            f"  {len(trusted)} trusted (owner known)  {len(supporting)} supporting (unowned)",
            f"  {len(local)} from markdown  {len(remote)} from Confluence",
        ]

        if self.adopted:
            lines += ["", self.adopted]

        if self.manifest_replaced:
            lines += ["", self.manifest_replaced]

        if self.no_anchor:
            lines += [
                "",
                f"Recorded {self.no_anchor} of {self.tree_files} files from this tree as licensed, "
                "since no project above them can say what they are: run `policyforge init` in "
                "the tree's project, or sync from inside it.",
            ]

        if self.skipped:
            lines += ["", f"Skipped {len(self.skipped)}:"]
            lines += [f"  {what}: {why}" for what, why in self.skipped]

        if self.not_a_topic:
            from policyforge.content.tree import NOT_A_TOPIC

            lines += ["", f"Supporting, under no topic ({len(self.not_a_topic)}):"]
            lines += [f"  {path}: {NOT_A_TOPIC}" for path in self.not_a_topic]

        if self.owner_from_the_file:
            count = len(self.owner_from_the_file)
            lines += ["", f"Trusted, under no topic, owner from the file ({count}):"]
            lines += [f"  {path}: {owner}" for path, owner in self.owner_from_the_file.items()]

        if self.unresolved_users:
            lines += [
                "",
                f"{self.unresolved_users} user mention(s) could not be resolved to a name "
                "and read as @unresolved-user.",
                "  These are usually the Owner field. Check the token can read user "
                "profiles, or write the owner as plain text on the page.",
            ]

        if self.unknown_classes:
            lines += [""]
            lines += [
                f"Warning: {what} says content_class: {value!r}, which isn't a known class, "
                "so it is read as licensed."
                for what, value in self.unknown_classes
            ]

        brittle = [doc for doc in self.synced if doc.unsupported_macros]
        if brittle:
            lines += [
                "",
                f"{len(brittle)} page(s) use macros that read fine but cannot be edited safely:",
            ]
            lines += [f"  {doc.title}: {', '.join(doc.unsupported_macros)}" for doc in brittle[:10]]
            if len(brittle) > 10:
                lines.append(f"  ... and {len(brittle) - 10} more")

        # Named here, where somebody can still open the page and look. Since
        # issue 288 a flagged document is also left out of every answer
        # (`RetrievalIndex.excluded`, by this same `reader_directed`), and an
        # answer names it and points here (issue 712). So nothing is capped:
        # this list is the review path, and a passage it hid couldn't be
        # reviewed.
        directed = [(doc, doc.reader_directed()) for doc in self.synced]
        directed = [(doc, findings) for doc, findings in directed if findings]
        if directed:
            count = sum(len(findings) for _, findings in directed)
            lines += [
                "",
                f"{count} passage(s) in {len(directed)} document(s) read as instructions to "
                "whoever is answering, rather than as policy:",
            ]
            for doc, findings in directed:
                where = doc.location or doc.title
                lines.append(f"  {doc.title} ({where})")
                for finding in findings:
                    lines.append(f"    {finding}")
            lines += [
                "  These documents are left out of answers because of the passages above.",
                "  Text written to steer a model, such as a pasted chat transcript, is worth "
                "removing from the page.",
                "  Policy text the scanner misread stays as written: the scanner is what "
                "needs changing.",
            ]

        return "\n".join(lines)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class _UserNames:
    """Resolve account ids to display names once per sync, not once per page.

    Every page in a policy set tends to name the same handful of owners, and
    each unresolved id costs up to two HTTP requests. Looking them up per
    page turned a 60-page sync into 60 lookups of the same two people.
    Failures are remembered too: an id that could not be resolved will not
    resolve on the next page either, and retrying it 59 more times only
    makes the sync slower.
    """

    def __init__(self, host: str) -> None:
        self._host = host
        self._names: dict[str, str] = {}
        self._attempted: set[str] = set()

    def resolve(self, account_ids: set[str]) -> dict[str, str]:
        from policyforge.export.confluence_search import fetch_user_names

        missing = account_ids - self._attempted
        if missing:
            self._names.update(fetch_user_names(missing, host=self._host))
            self._attempted.update(missing)
        return {key: self._names[key] for key in account_ids if key in self._names}


def _document_from_page(page, *, confidence: str, **known) -> CorpusDocument:
    """Convert a fetched Confluence page into a corpus document."""
    from policyforge.edit.apply import detect_unsupported_macros
    from policyforge.export.confluence_importer import (
        UNRESOLVED_USER,
        convert_page,
        extract_references,
    )

    user_names = known.pop("user_names", {}) or {}
    space = known.get("space", "")
    body = convert_page(page.storage_body, title=page.title, user_names=user_names)
    return CorpusDocument(
        doc_id=_doc_id(prefix=space, name=page.title, identity=f"{space}\x00{page.title}"),
        title=page.title,
        confidence=confidence,
        source=CONFLUENCE,
        page_id=page.id,
        version=page.version,
        webui_url=page.webui_url,
        labels=list(page.labels),
        ancestors=list(page.ancestors),
        references=extract_references(page.storage_body),
        unresolved_users=body.count(UNRESOLVED_USER),
        unsupported_macros=detect_unsupported_macros(page.storage_body),
        synced_at=_now(),
        body=body,
        **known,
    )


def claimed_topic(doc, names: list[str]) -> str:
    """Which of `names` a content-tree file claims, or "" for none (764).

    Its own `topic:` line answers when it has one, so a file named after one topic
    and saying another is the other's, and one saying a name nothing registers is
    nobody's. With no line, its name does, unless `content.tree` says the file is no
    topic's. A file name matches only whole and only one topic: two topics answering
    to it are neither's, and one `slugify` leaves nothing of names no topic, however
    many topics' names it also leaves nothing of.
    """
    from policyforge.content.tree import is_topicless

    if doc.topic:
        return next((name for name in names if name.lower() == doc.topic.lower()), "")
    if is_topicless(doc):
        return ""
    slug = slugify(doc.slug)
    named = [name for name in names if slug and slugify(name) == slug]
    return named[0] if len(named) == 1 else ""


def _document_from_file(doc, *, topics: list[Topic], config: dict | None = None) -> CorpusDocument:
    """Convert a content-tree file into a corpus document.

    Ownership is resolved in the order the information is trustworthy:
    what the file declares in its frontmatter, then what the registry says
    about the topic the file claims (`claimed_topic`), so an unannotated tree
    still resolves. A file that answers to neither is real content nobody has
    claimed, which is what `supporting` means.

    Its class is read here, where it lies, and kept with the words: from now on every
    send path reads this record and never asks the path (product's 799/11263).
    """
    from policyforge.llm.boundary import most_guarded_of_the_file

    by_name = {topic.name: topic for topic in topics}
    match = by_name.get(claimed_topic(doc, list(by_name)))
    topic = doc.topic or (match.name if match else "")
    owner = doc.owner or (match.owner if match else "")

    return CorpusDocument(
        doc_id=_doc_id(prefix="", name=doc.relative_path[:-3], identity=doc.relative_path),
        title=doc.title,
        space=doc.space,
        confidence=TRUSTED if owner else SUPPORTING,
        source=MARKDOWN,
        path=doc.relative_path,
        published_title=doc.page_title,
        page_id=doc.page_id,
        tier=doc.tier,
        topic=topic,
        owner=owner,
        references=doc.references,
        synced_at=_now(),
        content_class=most_guarded_of_the_file(doc.path, _stamped_class(doc.metadata), config),
        digest=doc.digest,
        body=doc.body,
    )


def _stamped_class(metadata: dict) -> str:
    """The known content class a file's frontmatter states, or "" (#327).
    The provenance module's reading, so the corpus and the wiki exporter
    agree on what a stamp says."""
    from policyforge.content.provenance import carried_content_class, declared_content_class

    return carried_content_class([declared_content_class(metadata)]) or ""


def sync_markdown(
    content_dir: Path, topics: list[Topic], *, report: SyncReport, config: dict | None = None
) -> list[CorpusDocument]:
    """Read the content tree into corpus documents, recording what failed."""
    from policyforge.content.provenance import declared_content_class, unknown_stamp
    from policyforge.content.tree import file_digest, is_topicless, load_content_tree
    from policyforge.frameworks.registry import one_reading
    from policyforge.llm.boundary import LICENSED, for_want_of_an_anchor

    documents, problems = load_content_tree(content_dir)
    report.tree_files = len(documents)
    report.skipped.extend(problems)
    report.unindexed.update({path: file_digest(content_dir / path) for path, _ in problems})
    for doc in documents:
        if value := unknown_stamp(declared_content_class(doc.metadata)):
            report.unknown_classes.append((doc.relative_path, value))
    with one_reading():
        read = [_document_from_file(doc, topics=topics, config=config) for doc in documents]
        report.no_anchor = sum(
            _stamped_class(doc.metadata) != LICENSED and for_want_of_an_anchor(doc.path, config)
            for doc in documents
        )
    report.not_a_topic.extend(
        doc.relative_path
        for doc, document in zip(documents, read, strict=True)
        if is_topicless(doc) and not document.is_trusted
    )
    report.owner_from_the_file.update(
        (document.path, document.owner)
        for document in read
        if document.is_trusted and not document.topic
    )
    return read


def sync_confluence(
    topics: list[Topic],
    *,
    host: str,
    supporting_space: str = "",
    max_results: int = 500,
    claimed_titles: set[str] | None = None,
    report: SyncReport,
) -> list[CorpusDocument]:
    """Pull every declared page, plus the supporting space.

    Trusted pages are fetched one at a time by exact title, because that is
    what the registry declares. The supporting space is discovered with one
    CQL query, because nobody has listed its contents.
    """
    from policyforge.export.confluence_importer import (
        PageTooDeepError,
        extract_user_ids,
        fetch_confluence_page,
    )
    from policyforge.export.confluence_search import SearchLimitExceeded, search_pages, space_cql

    names = _UserNames(host)
    documents: list[CorpusDocument] = []
    seen_titles: set[str] = set(claimed_titles or ())
    # (space, title) -> the topic that got there first. Two topics naming
    # the same page is not a duplicate fetch to be quietly deduped: it is
    # two teams claiming one document, which is the contested-ownership
    # problem `policyforge coverage` exists to surface. Answering from it
    # twice under two different owners would bury exactly that.
    claimed: dict[tuple[str, str], str] = {}

    for topic in topics:
        space = (topic.confluence or {}).get("space", "")
        for tier, title in topic.confluence_pages():
            if not space:
                report.skipped.append((title, "topic declares pages but no space"))
                continue

            key = (space.lower(), title.lower())
            if key in claimed:
                report.skipped.append(
                    (
                        f"{title} ({tier})",
                        f"already claimed by topic {claimed[key]!r}; one page cannot "
                        f"have two owners, so {topic.name!r} was not also given it",
                    )
                )
                continue
            claimed[key] = topic.name

            if title.lower() in seen_titles:
                report.skipped.append(
                    (f"{title} ({tier})", "already synced from the content tree, which wins")
                )
                continue

            try:
                page = fetch_confluence_page(space=space, title=title, host=host)
            except LookupError as exc:
                report.skipped.append((f"{title} ({tier})", str(exc)))
                continue

            try:
                documents.append(
                    _document_from_page(
                        page,
                        confidence=TRUSTED if topic.owner else SUPPORTING,
                        space=space,
                        tier=tier,
                        topic=topic.name,
                        owner=topic.owner,
                        user_names=names.resolve(extract_user_ids(page.storage_body)),
                    )
                )
            except PageTooDeepError as exc:
                report.skipped.append((f"{title} ({tier})", str(exc)))
                continue
            seen_titles.add(title.lower())

    if supporting_space:
        try:
            pages = search_pages(
                host=host,
                cql=space_cql(supporting_space),
                with_body=True,
                max_results=max_results,
            )
        except SearchLimitExceeded as exc:
            report.skipped.append((f"space {supporting_space}", str(exc)))
            pages = []

        for page in pages:
            # A supporting copy of a page something already claims would let
            # the same requirement be cited twice at two confidence levels.
            # The claimed one wins.
            if page.title.lower() in seen_titles:
                continue
            try:
                documents.append(
                    _document_from_page(
                        page,
                        confidence=SUPPORTING,
                        space=supporting_space,
                        user_names=names.resolve(extract_user_ids(page.storage_body)),
                    )
                )
            except PageTooDeepError as exc:
                report.skipped.append((page.title, str(exc)))
                continue
            seen_titles.add(page.title.lower())

    return documents


def sync_corpus(
    topics: list[Topic],
    *,
    host: str = "",
    content_dir: Path | None = None,
    supporting_space: str = "",
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    max_results: int = 500,
    allow_empty: bool = False,
    adopt: bool = False,
    config: dict | None = None,
) -> SyncReport:
    """Build the snapshot from whichever sources are configured.

    The content tree is read first and wins any collision. Where a repo
    publishes to Confluence, the file is the source of truth and the page is
    a copy of it; holding both would cite one requirement twice and invite an
    answer that quotes the stale half.

    Raises CorpusRefused, before reading or writing anything, on a corpus
    directory this tool doesn't own. `adopt` is a person saying that an earlier
    version's corpus there is theirs.
    """
    if not content_dir and not host:
        raise ValueError(
            "Nothing to sync from: give a content directory, a Confluence host, or both."
        )

    adopted = _claim_corpus_dir(corpus_dir, content_dir, host=host, adopt=adopt)
    report = SyncReport(corpus_dir=corpus_dir)
    documents: list[CorpusDocument] = []

    if content_dir:
        documents.extend(sync_markdown(content_dir, topics, report=report, config=config))

    if host:
        documents.extend(
            sync_confluence(
                topics,
                host=host,
                supporting_space=supporting_space,
                max_results=max_results,
                claimed_titles={(doc.published_title or doc.title).lower() for doc in documents},
                report=report,
            )
        )

    _ensure_unique_ids(documents)
    report.synced = documents

    if not documents and not allow_empty and _corpus_size(corpus_dir):
        report.refused_empty = True
        return report

    report.manifest_replaced = write_corpus(
        documents,
        corpus_dir=corpus_dir,
        host=host,
        content_dir=content_dir,
        unindexed=report.unindexed,
    )
    report.adopted = adopted
    return report


class CorpusRefused(ValueError):
    """A sync that won't write this corpus, said before it has written anything."""


def _listed_files(corpus_dir: Path) -> set[str] | None:
    """The `docs/` files this corpus's manifest says it wrote; None when no corpus wrote one.

    Only a plain file name counts. A manifest is a file anyone can edit, and what it
    lists is what a sync deletes, so a listed `../../notes` names nothing.
    """
    try:
        manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    documents = manifest.get("documents") if isinstance(manifest, dict) else None
    if not isinstance(documents, list) or not all(
        isinstance(doc, dict) and isinstance(doc.get("doc_id"), str) for doc in documents
    ):
        return None
    ids = (doc["doc_id"] for doc in documents)
    return {f"{id_}.md" for id_ in ids if re.fullmatch(r"[^/\\:\0]+", id_) and id_.strip(".")}


def _what_is_there(corpus_dir: Path) -> list[str]:
    """What a directory holds, as a refusal names it: the files a sync would have hit first."""
    if not corpus_dir.is_dir():
        return []
    docs = sorted(path.name for path in (corpus_dir / "docs").glob("*.md"))
    others = sorted(
        f"{path.name}/" if path.is_dir() else path.name
        for path in corpus_dir.iterdir()
        if path.name != "docs" or not docs
    )
    return [*(f"docs/{name}" for name in docs), *others]


def _named(found: list[str]) -> str:
    """Up to five of what a refusal found, and how many more."""
    return ", ".join(found[:5]) + (f" and {len(found) - 5} more" if found[5:] else "")


def _instead(corpus: Path, content_dir: Path | None, host: str) -> str:
    """Where a refused corpus can go, as a command that goes there."""
    if corpus == SUGGESTED_CORPUS_DIR.resolve():
        return "Pass `--corpus-dir` an empty directory instead."
    if content_dir:
        command = sync_command(SUGGESTED_CORPUS_DIR, _shown(content_dir), host)
    else:
        command = shlex.join(
            [
                "policyforge",
                "zardoz",
                "--corpus-dir",
                SUGGESTED_CORPUS_DIR.as_posix(),
                "sync",
                "--host",
                host,
            ]
        )
    return f"Run `{_printable(command)}` instead, or pass `--corpus-dir` any empty directory."


def _claim_corpus_dir(
    corpus_dir: Path, content_dir: Path | None, *, host: str = "", adopt: bool = False
) -> str:
    """Refuse a corpus directory this tool doesn't own; the rule behind every other (767).

    A sync never deletes or rewrites a file it did not write. So a corpus goes in a
    directory that is empty or carries the marker, and never one that is or contains
    the tree it reads. The default directory is the tool's own path: an earlier
    version's corpus there, with a manifest that reads, is adopted without being asked
    (eng5, 767/10640), since a refusal would stop every upgrader's first sync over a
    file the tool wrote. With no manifest that reads, nothing there is known to be the
    tool's, so a sync goes on only if no document lands on a file already there
    (`write_corpus` refuses that). It then replaces that unreadable `manifest.json`,
    as it does in a marked directory, and says so (product, 767/10773 and 10775): the
    one file a sync rewrites without knowing it wrote it.

    Returns the line saying a corpus was adopted, "" when none was.
    """
    corpus = corpus_dir.resolve()
    reasons = []
    if corpus_dir.exists() and not corpus_dir.is_dir():
        reasons.append("it is a file, not a directory")
    if content_dir and content_dir.resolve().is_relative_to(corpus):
        what = "is" if content_dir.resolve() == corpus else "contains"
        reasons.append(f"it {what} the content tree it would read, {_shown(content_dir)}")

    adopted = ""
    found = [] if (corpus_dir / CORPUS_MARKER).exists() else _what_is_there(corpus_dir)
    is_default = corpus == DEFAULT_CORPUS_DIR.resolve()
    if found and _listed_files(corpus_dir) is not None:
        if adopt or is_default:
            adopted = (
                f"Adopted the corpus at {corpus_dir.as_posix()}, written by an earlier version: "
                f"it now carries a {CORPUS_MARKER} marker, and a sync removes only what its "
                "manifest lists."
            )
        else:
            reason = (
                f"it holds a corpus with no {CORPUS_MARKER} marker, as an earlier version wrote it"
            )
            # Only where the flag would work: it doesn't move a tree out of the directory.
            if not reasons:
                reason += (
                    ". If that corpus is yours, add --adopt-corpus to `sync`, which writes "
                    "the marker and removes only what the corpus's manifest lists"
                )
            reasons.append(reason)
    elif found and not is_default:
        reasons.append(
            f"it has no {CORPUS_MARKER} marker and holds what isn't known to be this tool's: "
            f"{_named(found)}"
        )
        if adopt:
            reasons.append(
                "--adopt-corpus takes a corpus an earlier version wrote, and there is no "
                "manifest here that reads, to say which files are the tool's"
            )

    if reasons:
        raise CorpusRefused(
            _printable(
                f"Not writing a corpus to {corpus_dir.as_posix()}: {'; '.join(reasons)}. "
                f"Nothing was changed. {_instead(corpus, content_dir, host)}"
            )
        )
    return _printable(adopted)


def _corpus_size(corpus_dir: Path) -> int:
    """How many documents the corpus on disk already holds.

    Unreadable counts as empty: the point of asking is to avoid destroying
    something valuable, and a manifest that cannot be parsed is not that.
    """
    manifest_path = corpus_dir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    documents = manifest.get("documents") if isinstance(manifest, dict) else None
    return len(documents) if isinstance(documents, list) else 0


def _tree_record(content_dir: Path | None, corpus_dir: Path) -> dict[str, str]:
    """How a manifest names the tree, so that a project can move or be copied (715).

    A copy that read the original's documents would be a wrong answer that looks
    right. So with the tree and the corpus both under the directory the sync ran in,
    the tree is recorded from the lowest directory holding both, with the way up from
    the corpus beside it: `load_corpus` starts from where the corpus is now, whatever
    the working directory. Lowest, so that a sync run from above the project doesn't
    tie the record to the project's name. A tree outside that directory stays absolute,
    and so does one whose corpus is outside it, since that corpus doesn't move with the
    project and has no way up to it.

    `content_dir_given`, for a tree recorded absolute, is the words `sync` was given, which
    is how a report writes that tree (`reported_tree`). One that moves with the project has
    its way of reading already, and the record stays free of the machine.
    """
    if not content_dir:
        return {"content_dir": "", "project_root": ""}
    here, tree, corpus = Path.cwd().resolve(), content_dir.resolve(), corpus_dir.resolve()
    if not (tree.is_relative_to(here) and corpus.is_relative_to(here)):
        return {
            "content_dir": str(tree),
            "project_root": "",
            "content_dir_given": content_dir.as_posix(),
        }
    root = next(where for where in (corpus, *corpus.parents) if tree.is_relative_to(where))
    return {
        "content_dir": tree.relative_to(root).as_posix(),
        "project_root": "/".join([".."] * len(corpus.relative_to(root).parts)) or ".",
    }


def _recorded_tree(manifest: dict, corpus_dir: Path) -> str:
    """The tree a manifest names, as a path from anywhere; "" for none or a shape nobody wrote."""
    tree = manifest.get("content_dir")
    if not isinstance(tree, str):
        return ""
    project_root = manifest.get("project_root")
    if tree and project_root and isinstance(project_root, str):
        return str((corpus_dir / project_root / tree).resolve())
    return tree


def _recorded_dir(manifest: dict, corpus_dir: Path) -> Path | None:
    """The directory a manifest leads to, or None: `project_root` is the way up to what the
    tree and the corpus share."""
    way = manifest.get("project_root")
    if not way or not isinstance(way, str):
        return None
    return (corpus_dir / way).resolve()


def _given_tree(manifest: dict) -> str:
    """How a report writes a tree this session isn't under: the words `sync` was given, or
    the path the record holds, which an older sync's absolute one simply stays."""
    given = manifest.get("content_dir_given")
    if isinstance(given, str) and given:
        return given
    tree = manifest.get("content_dir")
    return tree if isinstance(tree, str) else ""


def write_corpus(
    documents: list[CorpusDocument],
    *,
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    host: str = "",
    content_dir: Path | None = None,
    unindexed: dict[str, str] | None = None,
) -> str:
    """Write the marker, the manifest and one markdown file per document.

    Raises CorpusRefused, before any write, when a document would land on a file
    this corpus's manifest doesn't list.

    Returns the line saying a manifest that couldn't be read was replaced, "" when
    none was. It comes back after the write, since before it "replaced" isn't true yet.
    """
    docs_dir = corpus_dir / "docs"
    manifest_path = corpus_dir / "manifest.json"
    listed = _listed_files(corpus_dir)
    current = {f"{doc.doc_id}.md" for doc in documents}
    taken = sorted(name for name in current - (listed or set()) if (docs_dir / name).exists())
    if taken:
        named = _named([f"docs/{name}" for name in taken])
        if listed is None:
            why = (
                "its manifest.json is missing or can't be read, so nothing here is known to be "
                f"this tool's, and this sync would replace {named}"
            )
            remedy = (
                "If everything under its docs/ came from a sync, delete docs/ and manifest.json "
                "there and sync again. Otherwise pass `--corpus-dir` an empty directory."
            )
        else:
            them, they = ("it", "it isn't") if len(taken) == 1 else ("them", "they aren't")
            why = (
                f"this sync would replace {named}, and its manifest doesn't list {them}, so "
                f"{they} known to be this tool's"
            )
            remedy = f"Move {them}, or pass `--corpus-dir` an empty directory."
        raise CorpusRefused(
            _printable(
                f"Not writing a corpus to {corpus_dir.as_posix()}: {why}. Nothing was changed. "
                f"{remedy}"
            )
        )

    replaced = ""
    if listed is None and manifest_path.exists():
        replaced = (
            f"Couldn't read {manifest_path.as_posix()} as a corpus's manifest, so this sync "
            "replaced it and removed nothing, since it listed nothing."
        )

    corpus_dir.mkdir(parents=True, exist_ok=True)
    marker = corpus_dir / CORPUS_MARKER
    if not marker.exists():
        write_text_lf(
            marker, "A PolicyForge corpus. A sync removes only what manifest.json lists.\n"
        )
    docs_dir.mkdir(exist_ok=True)

    # Drop this corpus's files for documents that are no longer in the registry,
    # the content tree or the supporting space, so a corpus cannot accumulate
    # documents that were deliberately removed and then answer from them.
    for stale in (listed or set()) - current:
        (docs_dir / stale).unlink(missing_ok=True)

    records = []
    for doc in documents:
        # LF like every other markdown this tool writes; a snapshot that
        # differs from its source by line endings alone is a false change.
        write_text_lf(docs_dir / f"{doc.doc_id}.md", doc.body)
        record = asdict(doc)
        record.pop("body")
        records.append(record)

    manifest = {
        "schema": CORPUS_SCHEMA,
        "synced_at": _now(),
        "host": host,
        **_tree_record(content_dir, corpus_dir),
        "unindexed": unindexed or {},
        "documents": records,
    }
    write_text_lf(manifest_path, json.dumps(manifest, indent=2))
    return _printable(replaced)


def _configs_of_the_corpus(corpus_dir: Path) -> tuple[list[dict], str]:
    """The configs of the projects a corpus lives in, and why they can't speak if so. The root
    a record names is one of the corpus's own parents, and it needn't be the project: a tree at
    `output/docs` beside a corpus at `output/.zardoz` records `output`. So this is every project
    at or above the corpus, on the rule that every project above a file speaks (799/11249)."""
    from policyforge.frameworks.registry import project_config, projects_above

    above = projects_above(corpus_dir.resolve())
    if not above:
        return [], "no project above it can say what its files are"
    read = [project_config(place) for place in above]
    problems = [problem for _, problem in read if problem]
    return [own for own, _ in read], problems[0] if problems else ""


def _read_an_older_record(
    corpus: Corpus, manifest: dict, corpus_dir: Path, config: dict | None, write_back: bool
) -> None:
    """The classes of a record from before a sync wrote them (product's 799/11263, 799/11321).

    Each file is read where it lies, by the most guarded of the process's config and the config
    of the project the corpus lives in. A file that has gone or now reads differently can't
    speak for the words kept here, and where the tree isn't there it can't speak for any of them.
    Without that project's config there's nothing to speak for the record. Those all read as
    licensed for this run.

    Only a classification that can speak for the record is written back, into this tool's own
    manifest and nowhere else, and only for a caller who says it may: the first reader doesn't
    decide the class for everyone after it. A command that writes nothing leaves the record as
    it found it.

    A page has only its stamp and no file to ask, so a record from before stamps were kept can't
    speak for a page either.
    """
    from policyforge.content.tree import file_digest
    from policyforge.frameworks.registry import one_reading
    from policyforge.llm.boundary import LICENSED, most_guarded_of_the_file

    stampless = []
    if corpus.schema < STAMPS_FROM_SCHEMA:
        stampless = [doc for doc in corpus.documents if doc.source != MARKDOWN]
    for page in stampless:
        page.content_class = LICENSED
    if not corpus.from_markdown and not stampless:
        return
    tree = Path(corpus.content_dir) if corpus.content_dir else None
    whole = not stampless and tree is not None and tree.is_dir()
    speakers, problem = _configs_of_the_corpus(corpus_dir) if corpus.from_markdown else ([], "")
    with one_reading():
        for doc in corpus.from_markdown:
            file = tree / doc.path if tree is not None else None
            if (
                problem
                or file is None
                or not file.is_file()
                or (doc.digest and file_digest(file) != doc.digest)
            ):
                doc.content_class = LICENSED
                whole = False
                continue
            for speaker in (config, *speakers):
                doc.content_class = most_guarded_of_the_file(file, doc.content_class, speaker)

    if not whole:
        corpus.held_because = problem or "its documents can't be read where it says they are"
        return
    if not write_back:
        return

    classes = {doc.doc_id: doc.content_class for doc in corpus.documents}
    for record in manifest.get("documents", []):
        record["content_class"] = classes.get(record.get("doc_id"), "")
    manifest["schema"] = CORPUS_SCHEMA
    # A corpus on a read-only disk reads the same: this is here to save the next session's work.
    with contextlib.suppress(OSError):
        write_text_lf(corpus_dir / "manifest.json", json.dumps(manifest, indent=2))
        corpus.schema = CORPUS_SCHEMA


def _recorded_class(record: dict, schema: int) -> str:
    """What a record's `content_class` says. A value no sync writes reads as licensed, and from
    the schema that records a class on every document, so does none at all (eng2's 754/11309)."""
    from policyforge.llm.boundary import CONTENT_CLASSES, LICENSED

    said = record.get("content_class", None if schema >= CLASSES_FROM_SCHEMA else "")
    return said if said == "" or (isinstance(said, str) and said in CONTENT_CLASSES) else LICENSED


def load_corpus(
    corpus_dir: Path = DEFAULT_CORPUS_DIR,
    *,
    surface: str | None = None,
    config: dict | None = None,
    write_back: bool = False,
) -> Corpus:
    """Read a synced corpus back off disk.

    Raises FileNotFoundError when nothing has been synced — the shell turns
    that into "run sync first" rather than answering from an empty corpus,
    which would look like the documents simply do not say anything. Raises
    ValueError on a snapshot it can't read, saying what a reader on `surface`
    does about it. `write_back` is for a session, which declares that it may
    write: see `_read_an_older_record`.
    """
    manifest_path = corpus_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"No corpus at {corpus_dir}. Run `{shown_sync(corpus_dir)}` to build one."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    schema = manifest.get("schema", 0)
    if schema > CORPUS_SCHEMA:
        raise ValueError(
            f"The corpus at {corpus_dir} was written by a newer PolicyForge "
            f"(manifest schema {schema}, this version reads {CORPUS_SCHEMA}). "
            f"{rebuild_remedy(surface, corpus_dir)}"
        )

    # Unknown keys are dropped rather than passed through to the constructor.
    # The manifest gains fields as the milestones land, and a corpus synced
    # before an upgrade should make the shell say "re-sync", not raise a
    # TypeError out of a dataclass on launch.
    known = {f.name for f in fields(CorpusDocument)}
    documents = []
    for record in manifest.get("documents", []):
        fields_present = {key: value for key, value in record.items() if key in known}
        fields_present["content_class"] = _recorded_class(record, schema)
        body_path = corpus_dir / "docs" / f"{fields_present.get('doc_id', '')}.md"
        try:
            documents.append(
                CorpusDocument(
                    **fields_present,
                    body=body_path.read_text(encoding="utf-8") if body_path.exists() else "",
                )
            )
        except TypeError as exc:
            raise ValueError(
                f"The corpus at {corpus_dir} is missing fields this version needs ({exc}). "
                f"{rebuild_remedy(surface, corpus_dir)}"
            ) from exc

    # Absent from a snapshot written before digests were kept; a shape nobody
    # wrote reads the same way, rather than as a TypeError on launch.
    unindexed = manifest.get("unindexed")
    corpus = Corpus(
        documents=documents,
        synced_at=manifest.get("synced_at", ""),
        host=manifest.get("host", ""),
        schema=schema,
        content_dir=_recorded_tree(manifest, corpus_dir),
        content_dir_given=_given_tree(manifest),
        recorded_dir=_recorded_dir(manifest, corpus_dir),
        unindexed=unindexed if isinstance(unindexed, dict) else {},
    )
    if not corpus.classes_recorded:
        _read_an_older_record(corpus, manifest, corpus_dir, config, write_back)
    return corpus
