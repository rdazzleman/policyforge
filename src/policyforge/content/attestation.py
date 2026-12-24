"""`policyforge attest`: one page per document saying what made it (175 part A).

product's scope at 175/12552, from PLAN-04 of the user's review. The page is
built with no model call and no network, from what is already on disk:

- the document's `generated_by` stamp: the models, provider and catalogs
  that drafted it, never what config names today;
- the ledger rows matching its subject and its prompt hashes, shown only
  when no more match than the stamp's call count: the stamp records no run
  (a row may carry a `run_id`; the stamp has none to match it), so a
  document drafted again from the same prompt matches the earlier
  generation's rows too, and past the count none is shown as this one's;
- the provenance of each catalog it cites (`framework.yaml`'s `source_ref`
  and `content_sha256`), and whether the catalog file still has the sha256
  the stamp recorded;
- `satisfies`: its citations resolved against the loaded catalogs;
- `check`: the citations its synthesis carries that it dropped, and the
  cited statements it weakened;
- `.history`: its versions, and the change since it was generated.

**Refusals.** A document with no stamp is refused ("no provenance stamp")
unless the caller allows it, and then the page's first line says so. A
citation no loaded catalog resolves refuses the page, so an unresolved
citation is never counted as resolved. A missing ledger file is reported as
absent, never as zero calls.

**Nothing licensed on the page:** requirement and catalog ids, counts and
line numbers only. No requirement text and no sentence of the document is
quoted, whatever `standards.quote_licensed` says.
"""

from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass
from pathlib import Path

#: The system card's own words (docs/system-card.md before it moved to
#: zardoz.io/trust): what a generated document is, and is not.
SYSTEM_CARD = (
    "PolicyForge is a drafting aid for an expert, not a substitute for one. "
    "Documents are not evidence of operation."
)

#: What the stamp can and cannot show.
STAMP_LIMITS = (
    "The provenance stamp is a record the tool wrote into the file: a sha256 of "
    "the body as generated, kept in the same local file. It is not tamper-evident. "
    "Anyone who can edit the file can edit the stamp."
)

UNSTAMPED_LINE = (
    "**UNSTAMPED: this document carries no provenance stamp, so nothing on this "
    "page is attested by one.**"
)

DEFAULT_OUT_DIR = Path("output/attestations")

#: The `.history` stream an attestation is recorded under.
ATTESTATION_TIER = "attestation"


class AttestRefusal(ValueError):
    """`attest` will not write this page; the message says why."""


@dataclass(frozen=True)
class Catalog:
    """One catalog the run loaded, with what its manifest says of its source."""

    id: str
    key: str
    path: Path
    sha256: str
    source_ref: str
    content_sha256: str


def loaded_catalogs(controls_paths) -> list[Catalog]:
    """The run's catalogs, each read from its directory's `framework.yaml`."""
    from policyforge.frameworks.registry import load_framework
    from policyforge.ingest.provenance import read_provenance
    from policyforge.library import sha256_of

    found = []
    for path in controls_paths:
        path = Path(path)
        directory = path.parent if path.is_file() else path
        controls = directory / "controls.json"
        if not controls.is_file():
            continue
        try:
            framework = load_framework(directory)
            identifier, key = framework.id, framework.key
        except (OSError, ValueError):
            identifier = key = directory.name
        recorded = read_provenance(directory / "framework.yaml")
        found.append(
            Catalog(
                id=identifier,
                key=key,
                path=controls,
                sha256=sha256_of(controls),
                source_ref=str(recorded.get("source_ref") or ""),
                content_sha256=str(recorded.get("content_sha256") or ""),
            )
        )
    return found


def ledger_rows(stamp: dict, subject: str, records: list | None) -> list | None:
    """This generation's ledger rows: its subject, and a prompt the stamp
    names. None when there is no ledger file to read."""
    if records is None:
        return None
    prompts = set(stamp.get("prompt_shas") or ())
    return [r for r in records if r.subject == subject and r.prompt_sha in prompts]


def _notice(row) -> str:
    """What 888's notice did for this row: licensed content bound for a
    hosted provider is noticed unless `llm.licensed_agreement` declares it."""
    from policyforge.llm import boundary

    if row.content_class != boundary.LICENSED:
        return "not licensed"
    if row.provider_class == boundary.LOCAL:
        return "licensed, local provider (no notice)"
    if row.licensed_agreement:
        return "licensed, declared under llm.licensed_agreement (notice silenced)"
    return "licensed, hosted provider (notice printed)"


def _changed_since_generation(doc, history: list, history_dir: Path, slug: str) -> str:
    """The body's change since the last version `generate` recorded: both read
    as `version_store.document_body` reads a file, without frontmatter or canned
    blocks, the shape a document's versions hold (1020)."""
    from policyforge.content.provenance import EDITED, NO_HASH, UNEDITED, UNSTAMPED, edit_state
    from policyforge.history.version_store import document_body, load_version_content

    text = doc.path.read_text(encoding="utf-8")
    state = edit_state(text)
    if state == UNEDITED:
        return "none: the body's sha256 matches the stamp's"
    if state in (UNSTAMPED, NO_HASH):
        how = "no stamp" if state == UNSTAMPED else "the stamp records no body hash"
        return f"unknown: {how}"
    if state != EDITED:
        raise ValueError(f"unknown edit state {state!r}")
    generated = [r for r in history if r.source == "generate"]
    if not generated:
        return (
            "edited: the body's sha256 differs from the stamp's; no generated version in .history"
        )
    last = generated[-1]
    before = document_body(load_version_content(history_dir, slug, last.version))
    after = document_body(text)
    diff = list(
        difflib.unified_diff(before.strip().splitlines(), after.strip().splitlines(), lineterm="")
    )
    added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    return (
        f"edited: the body's sha256 differs from the stamp's; +{added} -{removed} lines "
        f"against v{last.version}, the last version `generate` recorded"
    )


def page(
    doc,
    *,
    evidence,
    catalogs: list[Catalog],
    records: list | None,
    ledger_path: Path,
    ceilings: dict[str, str],
    synthesis_dir: Path,
    history_dir: Path,
    allow_unstamped: bool = False,
) -> str:
    """The attestation for `doc`, or AttestRefusal.

    `evidence` is `satisfies`' DocumentEvidence for it; `records` the whole
    ledger (None for no file)."""
    from policyforge.content.checks.citations import _check_citations
    from policyforge.content.checks.obligations import _check_requirement_strength
    from policyforge.content.provenance import body_digest, read_generated_by
    from policyforge.history.version_store import load_history, stream_slug

    stamp = read_generated_by(doc.metadata if isinstance(doc.metadata, dict) else {})
    if not stamp and not allow_unstamped:
        raise AttestRefusal(
            f"{doc.relative_path}: no provenance stamp. It was not written by `generate`, "
            "or its `generated_by` block was removed (a page pulled from Confluence "
            "carries none). Pass --allow-unstamped for a page that says so."
        )
    if evidence.unknown:
        raise AttestRefusal(
            f"{doc.relative_path}: {len(evidence.unknown)} citation(s) no loaded catalog "
            f"resolves ({', '.join(evidence.unknown[:5])}). Load their catalogs with "
            "--controls or `program.catalogs`, so no citation is counted as resolved "
            "that wasn't."
        )

    subject = stream_slug(doc.tier, doc.path.stem)
    lines: list[str] = []
    if not stamp:
        lines += [UNSTAMPED_LINE, ""]
    lines += [
        f"# Attestation: {doc.title}",
        "",
        SYSTEM_CARD,
        "",
        STAMP_LIMITS,
        "",
        f"- Document: `{doc.relative_path}` ({doc.tier})",
        f"- Body sha256 today: `{body_digest(doc.path.read_text(encoding='utf-8'))}`"
        + (f", at generation: `{stamp['body_sha256']}`" if stamp.get("body_sha256") else ""),
        "",
        "## Drafted by",
        "",
    ]
    if stamp:
        models = stamp.get("models") or []
        lines += [
            f"- Models: {', '.join(models) if models else 'none recorded (no model call)'}",
            f"- Provider: {stamp.get('provider') or 'not recorded'}"
            f" ({stamp.get('provider_class') or 'class not recorded'})",
            f"- Calls: {stamp.get('calls', 'not recorded')}",
            f"- Content class: {stamp.get('content_class') or 'not recorded'}",
        ]
        if "cost_usd" in stamp:
            lines.append(f"- Cost: ${stamp['cost_usd']}")
        elif "cost_known_usd" in stamp:
            lines.append(
                f"- Cost: ${stamp['cost_known_usd']} known, "
                f"{stamp.get('calls_unpriced', '?')} call(s) unpriced"
            )
    else:
        lines.append("- No stamp: nothing recorded.")

    lines += ["", "## Ledger", ""]
    rows = ledger_rows(stamp, subject, records)
    if rows is None:
        lines.append(
            f"- The ledger file `{ledger_path.as_posix()}` is absent, so no call can be shown."
        )
    elif not rows:
        lines.append(
            f"- No row in `{ledger_path.as_posix()}` for `{subject}` with a prompt the stamp names."
        )
    elif not isinstance(stamp.get("calls"), int) or len(rows) > stamp["calls"]:
        # The stamp records no run and no time (a row's `run_id` has nothing in
        # the stamp to match), so a document drafted again from the same
        # prompt matches the earlier generation's rows too.
        # The stamp's count is the only check; past it, no row is this one's.
        counted = stamp.get("calls", "no")
        lines.append(
            f"- {len(rows)} row(s) in `{ledger_path.as_posix()}` match `{subject}` and a "
            f"prompt the stamp names, against the stamp's {counted} call(s): the stamp "
            "records no run to match them by, so the page cannot tell which are this "
            "generation's, and none is shown."
        )
    else:
        lines.append(
            f"- {len(rows)} row(s) in `{ledger_path.as_posix()}` for `{subject}`, matched by "
            "subject and prompt; the stamp records no run, so they are this generation's "
            "by the stamp's count only:"
        )
        for row in rows:
            ceiling = ceilings.get(row.content_class, "not configured")
            lines.append(
                f"  - {row.model} via {row.provider} ({row.provider_class}); "
                f"content class {row.content_class or 'not recorded'}; "
                f"today's configured ceiling for that class: {ceiling}; {_notice(row)}"
            )

    lines += ["", "## Catalogs", ""]
    # `generate` names a catalog by its manifest's `framework_id`, else by its
    # file (`catalog_trace`), and a citation resolves to the same key.
    recorded = {entry.get("catalog"): entry for entry in stamp.get("catalogs") or []}
    cited_keys = {c.framework for c in evidence.cited}

    def names(catalog: Catalog) -> list[str]:
        return [n for n in (catalog.key, catalog.id, catalog.path.name) if n]

    def stamped(catalog: Catalog) -> dict | None:
        return next((recorded[n] for n in names(catalog) if n in recorded), None)

    shown = [c for c in catalogs if stamped(c) is not None or c.key in cited_keys]
    if stamp.get("catalogs_not_recorded"):
        lines.append(
            "- Inputs that recorded no catalog: "
            + ", ".join(str(n) for n in stamp["catalogs_not_recorded"])
        )
    for catalog in shown:
        at = stamped(catalog)
        if at is None:
            then = "not in the stamp"
        elif at.get("sha256") == catalog.sha256:
            then = "the same file the stamp recorded"
        else:
            then = "changed since generation (sha256 differs from the stamp's)"
        lines.append(
            f"- `{catalog.id}`: source_ref {catalog.source_ref or 'not recorded'}, "
            f"content_sha256 `{catalog.content_sha256 or 'not recorded'}`; {then}"
        )
    loaded = {n for c in catalogs for n in names(c)}
    for name in sorted(str(n) for n in set(recorded) - loaded):
        lines.append(f"- `{name}`: in the stamp, not loaded by this run")
    if not shown and not recorded:
        lines.append("- None cited and none recorded.")

    lines += [
        "",
        "## Citations",
        "",
        f"- Requirements cited and resolved: {len(evidence.cited)} "
        f"({sum(c.occurrences for c in evidence.cited)} occurrence(s))",
        f"- Reached through the crosswalk: {len(evidence.reached)}",
        "- Unresolved: 0",
        "",
        "## Check",
        "",
    ]
    synthesis = synthesis_dir / f"{doc.slug}.md"
    if doc.tier == "policy":
        lines.append("- Dropped citations: not checked for a Policy, which cites none by design")
    elif not synthesis.is_file():
        lines.append(f"- Dropped citations: not checked, no synthesis at `{synthesis.as_posix()}`")
    else:
        dropped = _check_citations([doc], synthesis_dir)
        lines.append(
            "- Citations its synthesis carries: "
            + (
                "all kept"
                if not dropped
                else "the document " + "; ".join(f.message for f in dropped)
            )
        )
    # The line numbers only: the finding's message quotes the sentence.
    weakened = _check_requirement_strength([doc])
    at = ", ".join(str(f.line) for f in weakened if f.line is not None)
    lines.append(
        f"- Cited statements that don't bind: {len(weakened)}" + (f" (lines {at})" if at else "")
    )

    slug = stream_slug(doc.tier, doc.path.stem)
    history = load_history(history_dir, slug)
    sources: dict[str, int] = {}
    for record in history:
        sources[record.source] = sources.get(record.source, 0) + 1
    lines += [
        "",
        "## History",
        "",
        f"- Versions in `{history_dir.as_posix()}`: {len(history)}"
        + (
            " (" + ", ".join(f"{k} {v}" for k, v in sorted(sources.items())) + ")"
            if history
            else ""
        ),
        f"- Changed since generation: {_changed_since_generation(doc, history, history_dir, slug)}",
        "",
    ]
    return "\n".join(lines)


def write(doc, text: str, out_dir: Path, history_dir: Path) -> Path:
    """Write the page under `out_dir/<tier>/<slug>.md` and record its sha256
    in `.history`, as any document's is."""
    from policyforge.history.version_store import record_version, stream_slug
    from policyforge.textfile import write_text_lf

    path = out_dir / doc.tier / f"{doc.slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, text)
    record_version(
        history_dir,
        stream_slug(ATTESTATION_TIER, f"{doc.tier}-{doc.slug}"),
        text,
        source="attest",
        metadata={
            "document": doc.relative_path,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        },
    )
    return path
