"""The gate a pull request has to pass before anything reaches the wiki.

This is the import path; the checks live in `content/checks/`, one module per
family, and `checks/__init__.py` says what the gate is for. The names here are
the ones a caller or a test imports from this path. A test that patches a check
patches it in the module that calls it, not here: rebinding a name on this
module changes nothing `check_tree` reads.
"""

from __future__ import annotations

from .checks import CheckRefused, check_project, check_tree
from .checks.boundary import _check_unmarked_licensed_catalogs
from .checks.citations import (
    _NIST_800_53_ID_RE,
    _check_citations,
    _check_cited_ids_absent,
    _check_uncited,
    _check_vacated_citations,
    _declared_name_cited,
    _LoadedCitations,
    _tailoring,
)
from .checks.obligations import (
    _mask_brackets,
    unbracketed_organization_defined_sentences,
    unbracketed_pieces,
)
from .checks.program import _check_traceability
from .checks.report import ERROR, WARNING, CheckReport, Finding
from .checks.structure import held_names
from .tree import ContentDocument

__all__ = [
    "ERROR",
    "WARNING",
    "_NIST_800_53_ID_RE",
    "CheckRefused",
    "CheckReport",
    "ContentDocument",
    "Finding",
    "_LoadedCitations",
    "_check_citations",
    "_check_cited_ids_absent",
    "_check_traceability",
    "_check_uncited",
    "_check_unmarked_licensed_catalogs",
    "_check_vacated_citations",
    "_declared_name_cited",
    "_mask_brackets",
    "_tailoring",
    "check_project",
    "check_tree",
    "held_names",
    "unbracketed_organization_defined_sentences",
    "unbracketed_pieces",
]
