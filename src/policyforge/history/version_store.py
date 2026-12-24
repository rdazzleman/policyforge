"""Local version history for generated documents — a lightweight, offline
changelog of every markdown snapshot this tool has produced (or imported
from Confluence) for a given document over time.

This is NOT a replacement for your org's actual system of record —
Confluence's own page version history, git history if you commit output/
somewhere private, or a GRC platform. Treat it as a local,
tool-side audit trail: "what did this Standard actually say two synthesis
runs ago, and what changed." It exists because those other systems only
see what got *published*; this also captures drafts you regenerated but
never pushed, and — via `export/confluence_importer.py` writing into the
same stream with `source="confluence-import"` — lets you diff the last
thing this tool generated against whatever is actually live right now.

Snapshots for one document ("slug", e.g. "standard/authenticator-mgmt")
live under `history_dir/<slug>/`: `v{N}.md` (full content), `v{N}.diff`
(unified diff against v{N-1}), and `index.jsonl` (one JSON line per
version — number, timestamp, content hash, diff stats, source, and any
caller-supplied metadata).
"""

from __future__ import annotations

import dataclasses
import difflib
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from policyforge.textfile import normalize_newlines, write_text_lf


@dataclass
class VersionRecord:
    version: int
    timestamp: str
    content_hash: str
    source: str
    lines_added: int
    lines_removed: int
    metadata: dict = field(default_factory=dict)


#: What an edited synthesis file is recorded as when `build --rebuild` or
#: `parameters --fill` replaces it (680): the file is neither of the document
#: tiers, and a tier-less stream is one `history --tier` cannot open.
SYNTHESIS_TIER = "synthesis"

#: The first part of every slug an engine writer records under. `history
#: --tier` offers these. `parameters --fill` lowercases a frontmatter tier and
#: refuses one still outside them, so a stream outside them is one written
#: before this version (680).
HISTORY_TIERS = ("standard", "policy", "procedure", "plan", SYNTHESIS_TIER, "confluence")


def stream_slug(tier: str, stem: str) -> str:
    """The name of a document's history stream, `<tier>/<stem>`: the one
    spelling every writer records under and `history --tier --name` opens
    (680). Writers differ in where they take `tier` and `stem` from; none
    spells the join itself. The tier is lowercased, as the engine compares
    tiers (`content/check.py`): a frontmatter's `Policy` is the `policy`
    stream, not a stream of its own."""
    return f"{tier.lower()}/{stem}"


def is_older_shape(slug: str) -> bool:
    """True for a slug written before this version: no tier part (`build
    --rebuild` once recorded a replaced edit under the topic's stem) or a
    first part that is not in `HISTORY_TIERS` (`parameters --fill` once
    recorded `document/<stem>`, and a frontmatter's own spelling,
    `Policy/<stem>`)."""
    parts = slug.split("/")
    return len(parts) != 2 or parts[0] not in HISTORY_TIERS


def _slug_dir(history_dir: Path, slug: str) -> Path:
    """`history_dir / slug`, refusing a slug that would leave the store.

    The CLI checks `--name` before it gets here (`_checked_slug`), but that
    protects the CLI only. Zardoz's `/history` builds the slug from arguments
    a model fills in and reached this unchecked (found by policyforge-ba), so
    the store checks for itself. It checks traversal rather than the CLI's
    slug grammar: the `confluence/` stream is keyed by page titles through a
    different slugify, and refusing those here would break writes that are
    not a traversal.
    """
    parts = slug.replace("\\", "/").split("/")
    if (
        slug.startswith(("/", "\\"))
        or Path(slug).is_absolute()
        or any(part in {".", ".."} or ":" in part for part in parts)
    ):
        raise ValueError(
            f"{slug!r} is not a document in the history store: a slug is "
            "'<tier>/<name>', and this one would resolve outside it."
        )
    return history_dir / slug


def _index_path(history_dir: Path, slug: str) -> Path:
    return _slug_dir(history_dir, slug) / "index.jsonl"


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]


def load_history(history_dir: Path, slug: str) -> list[VersionRecord]:
    """Every recorded version for `slug`, oldest first. Empty list if
    nothing's been recorded yet."""
    index_path = _index_path(history_dir, slug)
    if not index_path.exists():
        return []
    records = []
    for line in index_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(VersionRecord(**json.loads(line)))
    return records


def load_version_content(history_dir: Path, slug: str, version: int) -> str:
    path = _slug_dir(history_dir, slug) / f"v{version}.md"
    if not path.exists():
        raise FileNotFoundError(f"No recorded v{version} for {slug!r} in {history_dir}.")
    return path.read_text(encoding="utf-8")


def record_version(
    history_dir: Path,
    slug: str,
    content: str,
    *,
    source: str,
    metadata: dict | None = None,
) -> VersionRecord | None:
    """Snapshot `content` as the next version of `slug`, unless it's
    byte-identical to the current latest version — regenerating the same
    output shouldn't pad the history with no-op entries, so this returns
    None and writes nothing in that case.

    `source` should say what produced this version, e.g. "generate" or
    "confluence-import", so history readers can tell a fresh draft apart
    from an imported/reconciled one.

    Line endings are folded to LF before hashing, as `write_text_lf` folds
    them for the stored copy (`\\r\\n` and a bare `\\r` alike), so a CRLF twin
    of the latest version is the same version.

    A history written before that holds a hash of the unfolded text, which no
    folded text matches. Rather than record one more phantom version on its
    next write, a hash mismatch is checked against the stored latest copy,
    which was always written with LF and reads back folded: equal text
    records nothing. The old hash stays in the index as written.
    """
    content = normalize_newlines(content)
    history = load_history(history_dir, slug)
    new_hash = _content_hash(content)

    if history and history[-1].content_hash == new_hash:
        return None

    previous_version = history[-1].version if history else 0
    previous_content = load_version_content(history_dir, slug, previous_version) if history else ""
    if history and previous_content == content:
        return None

    diff_lines = list(
        difflib.unified_diff(
            previous_content.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"v{previous_version}",
            tofile=f"v{previous_version + 1}",
        )
    )
    lines_added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    lines_removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

    version_number = previous_version + 1
    record = VersionRecord(
        version=version_number,
        timestamp=datetime.now(UTC).isoformat(),
        content_hash=new_hash,
        source=source,
        lines_added=lines_added,
        lines_removed=lines_removed,
        metadata=metadata or {},
    )

    slug_dir = _slug_dir(history_dir, slug)
    slug_dir.mkdir(parents=True, exist_ok=True)
    # The stored copy is what `history --diff` compares against later, and
    # a CRLF copy of an LF document diffs on every line.
    write_text_lf(slug_dir / f"v{version_number}.md", content)
    write_text_lf(slug_dir / f"v{version_number}.diff", "".join(diff_lines))
    with _index_path(history_dir, slug).open("a", encoding="utf-8") as f:
        f.write(json.dumps(dataclasses.asdict(record)) + "\n")

    return record


#: The metadata key a version of a document tier states its shape under, and
#: the one shape it states (1020): the file's body, as `document_body` reads
#: it back from the file.
SHAPE = "shape"
BODY_SHAPE = "body"
#: Set on the first version of a stream recorded in the body's shape after
#: versions recorded otherwise: its difference from the version before
#: includes how the earlier record differed from the file (1020).
RESHAPED = "reshaped"


def document_body(text: str) -> str:
    """What a version of a document tier holds (1020): `text`, a document
    file as written, read as its readers read it. That is everything after
    its frontmatter and the blank lines below it, without its canned blocks
    (`content.canned`: written from config and the registry, and replaced by
    every build), with LF line endings. A text with no frontmatter, or one
    whose opening fence is never closed, is all body.

    So the history of a Standard, Policy, Procedure or plan is the file's
    body however the file was written (`generate`, `edit-body`, `parameters
    --fill`), and a diff between two versions is a change to that body. The
    synthesis, Confluence and attestation streams hold what their writers
    give them, whole."""
    from policyforge.content.canned import strip_canned_blocks
    from policyforge.textfile import frontmatter_body

    text = normalize_newlines(text)
    try:
        body = frontmatter_body(text)
    except ValueError:
        body = text
    if len(body) != len(text):
        body = body.lstrip("\n")
    return strip_canned_blocks(body)


def record_document(
    history_dir: Path,
    slug: str,
    text: str,
    *,
    source: str,
    metadata: dict | None = None,
) -> VersionRecord | None:
    """`record_version` of a document file's text, in the shape every version
    of a document tier holds: its body (`document_body`), stated in the
    version's metadata. The first such version after versions recorded
    otherwise (before 1020, `generate` recorded the model's draft) also says
    that it is where the shape changed (`RESHAPED`). The older versions are
    left as they were recorded."""
    stated = {**(metadata or {}), SHAPE: BODY_SHAPE}
    history = load_history(history_dir, slug)
    if history and (history[-1].metadata or {}).get(SHAPE) != BODY_SHAPE:
        stated[RESHAPED] = True
    return record_version(history_dir, slug, document_body(text), source=source, metadata=stated)


def record_written(
    history_dir: Path,
    slug: str,
    path: Path,
    *,
    source: str,
    metadata: dict | None = None,
) -> VersionRecord | None:
    """`record_document` of the file at `path` as it is now: read back after
    it is written, so the version is what the writer wrote, after every
    normalization it made on the way to the file."""
    text = Path(path).read_text(encoding="utf-8")
    return record_document(history_dir, slug, text, source=source, metadata=metadata)


def next_version(history_dir: Path, slug: str, content: str) -> int:
    """The version number `record_version` gives `content` if it is called
    now: the latest's when `content` is that version again (nothing is
    recorded), else one more, and 1 for a slug with no history. For a caller
    that writes the number into the document before recording it (537)."""
    content = normalize_newlines(content)
    history = load_history(history_dir, slug)
    if not history:
        return 1
    latest = history[-1]
    if latest.content_hash == _content_hash(content):
        return latest.version
    if load_version_content(history_dir, slug, latest.version) == content:
        return latest.version
    return latest.version + 1


def diff_versions(history_dir: Path, slug: str, v1: int, v2: int) -> str:
    """Unified diff between two already-recorded versions of `slug`."""
    content1 = load_version_content(history_dir, slug, v1)
    content2 = load_version_content(history_dir, slug, v2)
    return "".join(
        difflib.unified_diff(
            content1.splitlines(keepends=True),
            content2.splitlines(keepends=True),
            fromfile=f"v{v1}",
            tofile=f"v{v2}",
        )
    )


@dataclass
class StreamSummary:
    """One stream in the store: its slug, how many versions, and the UTC date
    of the latest."""

    slug: str
    versions: int
    latest_date: str


def parse_since(value: str) -> datetime:
    """An ISO date or timestamp as an aware datetime; a date, or a time with no
    offset, is read as UTC, the zone every recorded timestamp is written in.
    Raises ValueError for anything else."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def list_streams(
    history_dir: Path,
    *,
    tier: str | None = None,
    name: str | None = None,
    since: datetime | None = None,
) -> list[StreamSummary]:
    """Every stream under `history_dir` (a directory holding an `index.jsonl`),
    sorted by slug; `tier` matches the slug's first part, `name` its last, and
    `since` keeps the streams whose latest version is on or after it.

    Found by walking for the index, not by assuming `<tier>/<name>`: a stream
    recorded under any other shape (`build --rebuild` records a replaced edit
    under the topic's stem alone) is still in the store, and a listing that
    skipped it would answer "what has history" with less than there is.
    """
    streams: list[StreamSummary] = []
    if not history_dir.is_dir():
        return streams
    for index_path in history_dir.rglob("index.jsonl"):
        parts = index_path.parent.relative_to(history_dir).parts
        if not parts or any(part.startswith(".") for part in parts):
            continue
        if tier is not None and (len(parts) < 2 or parts[0] != tier):
            continue
        if name is not None and parts[-1] != name:
            continue
        slug = "/".join(parts)
        records = load_history(history_dir, slug)
        if not records:
            continue
        latest = records[-1].timestamp
        if since is not None and parse_since(latest) < since:
            continue
        streams.append(StreamSummary(slug=slug, versions=len(records), latest_date=latest[:10]))
    return sorted(streams, key=lambda s: s.slug)


@dataclass
class StreamListing:
    """The streams in a store, as `history` with no document lists them (653)."""

    streams: list[StreamSummary]

    def rows(self) -> list[dict]:
        return [
            {
                "slug": s.slug,
                "versions": s.versions,
                "latest_date": s.latest_date,
                "older_shape": is_older_shape(s.slug),
            }
            for s in self.streams
        ]

    def as_json(self, indent: int = 2) -> str:
        return json.dumps({"streams": self.rows()}, indent=indent)

    def format_text(self) -> str:
        rows = self.rows()
        width = max((len(row["slug"]) for row in rows), default=0)
        lines = []
        for row in rows:
            count = row["versions"]
            versions = f"{count} version{'' if count == 1 else 's'}"
            older = "  (older version: open it with --stream)" if row["older_shape"] else ""
            lines.append(
                f"{row['slug'].ljust(width)}  {versions}  latest {row['latest_date']}{older}"
            )
        return "\n".join(lines)


def _version_row(record: VersionRecord) -> dict:
    """One version as `history` shows it. `asked` is what the version's plan or
    edit was asked to do, None where nobody asked, and "" for a plan recording
    no instruction, whose `asked:` line prints empty; `summary` is that, or the
    line counts the listing prints where there is nothing else to say."""
    metadata = record.metadata or {}
    plan = metadata.get("plan") or {}
    asked = plan.get("instruction", "") if plan else metadata.get("instruction") or None
    counts = f"+{record.lines_added}/-{record.lines_removed}"
    return {
        "number": record.version,
        "when": record.timestamp,
        "who": record.source,
        "summary": asked or counts,
        "lines_added": record.lines_added,
        "lines_removed": record.lines_removed,
        "content_hash": record.content_hash,
        "asked": asked,
        "steps": plan.get("steps") or [],
        "risks": plan.get("risks") or [],
        "out_of_scope": plan.get("out_of_scope") or [],
        # Where a stream's versions start holding the file's body (1020).
        "reshaped": metadata.get(RESHAPED) is True,
    }


@dataclass
class HistoryReport:
    """One document's versions, as `history` prints them and as `--json` emits
    them (653, 651's rule): the text is rendered from these rows."""

    stream: str
    records: list[VersionRecord]

    def rows(self) -> list[dict]:
        return [_version_row(record) for record in self.records]

    def as_json(self, indent: int = 2) -> str:
        return json.dumps({"stream": self.stream, "versions": self.rows()}, indent=indent)

    def format_text(self) -> str:
        lines = []
        for row in self.rows():
            lines.append(
                f"v{row['number']}  {row['when']}  {row['who']:<22} "
                f"+{row['lines_added']}/-{row['lines_removed']}  {row['content_hash']}"
            )
            if row["reshaped"]:
                lines.append(
                    "        note: the first version recorded as the file's body; its "
                    f"difference from v{row['number'] - 1} includes how the earlier "
                    "record differed from the file"
                )
            if row["asked"] is not None:
                lines.append(f"        asked: {row['asked']}")
            for step in row["steps"]:
                lines.append(
                    f"        - [{step.get('kind')}] {step.get('target')}: {step.get('summary')}"
                )
            for risk in row["risks"]:
                lines.append(f"        ! flagged: {risk}")
            for skipped in row["out_of_scope"]:
                lines.append(f"        ~ not done: {skipped}")
        return "\n".join(lines)
