"""The gate a pull request has to pass before anything reaches the wiki.

Everything here is local and offline. That is the point: these are the
mistakes worth catching *before* a publish, and a check that needed
credentials could not run on a fork's pull request, which is exactly where
you want it running.

The failures it looks for are the ones that are invisible in review. A
reviewer reading a diff sees the prose change and not that two files now
claim the same Confluence page, that a link points at a file somebody
renamed, or that a rewrite dropped the `[NIST AC-2 | HIPAA 164.308(a)(3)(i)]`
tag that was the document's only traceability back to the control it
implements. Each of those survives review comfortably and then fails at
publish time, or worse, does not fail at all.

Errors and warnings are separated because they need different answers. Two
documents pointing at one page will publish one over the other and lose
work, so it stops the build. A document with no declared owner is a gap
worth seeing on every run and not worth blocking a merge over — a repo
mid-migration is full of them, and a gate that cannot be satisfied gets
switched off.
"""

from __future__ import annotations

from pathlib import Path

from ..deontic import one_structure_per_text
from ..tree import load_content_tree
from .boundary import _check_secrets, _check_unmarked_licensed_catalogs
from .citations import (
    _check_anchor_gaps,
    _check_citations,
    _check_cited_ids_absent,
    _check_element_citations,
    _check_unanchored,
    _check_uncited,
    _check_unloaded_framework_citations,
    _check_vacated_citations,
    _LoadedCitations,
    _reference_citations,
)
from .obligations import (
    _check_parameter_tokens,
    _check_playbook_obligations,
    _check_requirement_strength,
    _check_unbracketed_organization_defined,
)
from .program import _check_segment_procedures, _check_traceability, _check_traceability_gaps
from .report import ERROR, WARNING, CheckReport, Finding
from .structure import (
    _check_canned_blocks,
    _check_page_claims,
    _check_policies,
    _check_publishable,
    _check_references,
    _check_source_blocks,
    _check_source_fidelity,
    _check_target_alias,
)

# The checks themselves live in one module per family, and `check_tree` runs
# them in the order below; `content.check` is the import path everyone uses.
__all__ = [
    "ERROR",
    "WARNING",
    "CheckRefused",
    "CheckReport",
    "Finding",
    "check_project",
    "check_tree",
]


class CheckRefused(ValueError):
    """Why `check` has nothing to run over, in the words to print."""


def check_project(
    root: Path,
    *,
    config: dict,
    named: bool = False,
    synthesis_dir: Path = Path("output/synthesis"),
    topics_path: Path | None = None,
):
    """`(report, licenses)` for the project, as `check` and the `check` tool report it.

    `named` says the caller passed `root` itself. `licenses` is None when `root`
    is the default tree of a project that hasn't drafted anything yet, where the
    report is empty: an answer, not a refusal. A tree or a registry that was named
    and isn't there is `CheckRefused`.
    """
    if not root.exists():
        if not named and root == Path("docs") and Path("config").is_dir():
            return CheckReport(), None
        raise CheckRefused(
            f"No content directory at {root}. Pass --content-dir, or set "
            "`zardoz.content_dir` in config/config.yaml."
        )

    from policyforge.frameworks.registry import (
        NO_CATALOG_HERE,
        check_licenses,
        public_manifests_where_no_catalog_can_be,
    )
    from policyforge.org.context import org_actors
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, registry_if_readable

    if topics_path is not None and not topics_path.exists():
        raise CheckRefused(f"--topics {topics_path} doesn't exist.")
    registry_file = topics_path or DEFAULT_TOPICS_PATH
    registry, unreadable = registry_if_readable(registry_file)
    registry_error = str(unreadable) if unreadable is not None else ""
    report = check_tree(
        root,
        synthesis_dir=synthesis_dir,
        # The organization's own names, so the Playbook check catches "..., and
        # <Org> will adopt it" for THIS organization (#323). The config also
        # tells the licensed-catalog scan where this project holds licensed
        # content (9b on #10).
        org_actors=org_actors(config),
        config=config,
        registry=registry,
        registry_path=registry_file.as_posix(),
    )
    if registry_error:
        report.findings.append(Finding(registry_file.as_posix(), registry_error))
    # A public manifest at a project's root or above classifies nothing, and says so
    # rather than being silently ignored (product's 799/11310).
    report.findings.extend(
        Finding(found.as_posix(), NO_CATALOG_HERE, severity=WARNING)
        for found in public_manifests_where_no_catalog_can_be(root)
    )

    # Licensed catalog content committed to a repository that has not
    # declared the right to hold it is a license breach, not a lint. It
    # belongs in the same gate as everything else that must not reach a
    # merge, and it needs no credentials to check.
    licenses = check_licenses(config)
    report.licenses = licenses.findings
    return report, licenses


# Each document's structure is read once per call, not once per check that
# reads it (#580): the memo is made for the call and dies with it.
@one_structure_per_text()
def check_tree(
    root: Path,
    *,
    synthesis_dir: Path | None = None,
    org_actors: tuple[str, ...] = (),
    config: dict | None = None,
    registry=None,
    registry_path: str = "config/topics.yaml",
) -> CheckReport:
    """Run every local check over a content tree.

    `config` is the project config, read by the unmarked-licensed-catalog
    scan to classify files as the boundary does; without it that scan sees
    only the default locations.

    `registry` is the topic registry (`topics.registry.Registry`) the Policy
    grouping is checked against (22, part 2); `None` skips those checks, and
    `registry_path` is how its findings name it.

    `org_actors` are the names the organization acts under, from its config
    (`org.context.org_actors`): the Playbook check refuses one opening a
    clause after "NIST suggests ..." (#323). Without them only the generic
    actors are caught.
    """
    documents, problems = load_content_tree(root)
    report = CheckReport(documents=len(documents))

    report.findings.extend(Finding(path, reason) for path, reason in problems)
    report.findings.extend(_check_target_alias(documents))
    report.findings.extend(_check_page_claims(documents))
    report.findings.extend(_check_policies(documents, registry, registry_path))
    report.findings.extend(_check_references(documents, root))
    report.findings.extend(_check_publishable(documents))
    report.findings.extend(_check_uncited(documents))
    report.findings.extend(_check_anchor_gaps(documents, registry, config))
    report.findings.extend(_check_parameter_tokens(documents))
    report.findings.extend(_check_unanchored(documents))
    cited = _LoadedCitations()
    report.findings.extend(_check_unloaded_framework_citations(documents, config, cited))
    report.findings.extend(_check_cited_ids_absent(cited, config))
    report.findings.extend(_check_source_blocks(documents))
    report.findings.extend(_check_canned_blocks(documents))
    report.findings.extend(_check_source_fidelity(documents, config, cited))
    report.findings.extend(_reference_citations(cited))
    report.findings.extend(_check_requirement_strength(documents))
    report.findings.extend(_check_playbook_obligations(documents, org_actors))
    report.findings.extend(_check_vacated_citations(documents))
    report.findings.extend(_check_unmarked_licensed_catalogs(Path.cwd(), config))
    report.findings.extend(_check_secrets(documents))
    report.findings.extend(
        _check_segment_procedures(
            documents, registry=registry, config=config, registry_path=registry_path
        )
    )
    if synthesis_dir is not None:
        report.findings.extend(_check_citations(documents, synthesis_dir))
    report.findings.extend(_check_element_citations(documents, synthesis_dir))
    report.findings.extend(
        _check_unbracketed_organization_defined(documents, synthesis_dir=synthesis_dir, root=root)
    )
    report.findings.extend(_check_traceability(documents))
    report.findings.extend(_check_traceability_gaps(documents, synthesis_dir, config, registry))

    from ..provenance import attribution_summary

    report.attribution = attribution_summary(documents)
    report.files = {doc.relative_path: (doc.path, doc.body) for doc in documents}
    offsets = {doc.relative_path: doc.body_offset for doc in documents}
    for finding in report.findings:
        if finding.line is not None and not finding.line_in_file:
            finding.line += offsets.get(finding.path, 0)
            finding.line_in_file = True
    return report
