"""Checks on the licensing boundary: unmarked licensed catalogs, and secrets."""

from __future__ import annotations

from pathlib import Path

from ..tree import ContentDocument
from .report import WARNING, Finding, _at_line

#: Directories the unmarked-catalog scan never enters: version control,
#: environments, caches, and `local_content/`, where a licensed catalog
#: belongs and is read as licensed.
_SKIP_DIRS = frozenset({"local_content", "node_modules", "__pycache__", "venv", "env"})


def _check_unmarked_licensed_catalogs(project: Path, config: dict | None) -> list[Finding]:
    """A licensed BYOC catalog saved outside local_content/ before #459 (b)
    (80's ruling): warned, naming the file. Only files named `controls.json`,
    the name the ETLs document, are read: a scan of every JSON file would
    flag this project's own test fixtures.

    `config` is the project's, because it is what makes a location licensed
    (`frameworks.search_paths` and the manifests there): classified without
    it, a catalog the user's own configuration holds as licensed would be
    told its boundary settings had not been applied (9b on #10)."""
    from policyforge.llm.boundary import UNMARKED_WARNING, unmarked_licensed_catalog

    findings: list[Finding] = []
    for relative in project_catalog_files(project):
        if unmarked_licensed_catalog(relative, config):
            findings.append(Finding(str(relative), UNMARKED_WARNING, WARNING))
    return findings


def project_catalog_files(project: Path) -> list[Path]:
    """Each `controls.json` under `project` that the unmarked-catalog scan
    reads, relative to `project`, in walk order. `check --out` records the
    same list (984), so what the plan compares is what this scan reads."""
    import os

    found: list[Path] = []
    for directory, subdirs, files in os.walk(project):
        subdirs[:] = [d for d in subdirs if not d.startswith(".") and d not in _SKIP_DIRS]
        if "controls.json" in files:
            found.append((Path(directory) / "controls.json").relative_to(project))
    return found


def _check_secrets(documents: list[ContentDocument]) -> list[Finding]:
    """Generated documents must not carry credentials (#139)."""
    from policyforge.secrets import scan_document

    findings: list[Finding] = []
    for doc in documents:
        for secret in scan_document(doc):
            findings.append(
                _at_line(
                    secret.path,
                    secret.line,
                    f"{secret.kind} ({secret.prefix}...)",
                    WARNING,
                    line_in_file=True,
                )
            )
    return findings
