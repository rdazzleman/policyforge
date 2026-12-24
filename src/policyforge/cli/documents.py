"""The old import path of `generate`, `synthesize` and `ssp`.

The three commands moved to cli/generate.py, cli/synthesize.py and cli/ssp.py, and the
helpers they share to cli/_common.py (823). Every name a test or a sibling module imports from
here is re-exported, so those imports keep working. A patch has to name the module that reads
the name: one set here reaches no command.
"""

from __future__ import annotations

from policyforge.cli._common import (
    _echo_restoration,
    _echo_unapplied,
    _enforce_catalogs,
    _most_restrictive,
    _out_problem,
    _topic_segments,
)
from policyforge.cli.generate import (
    BlocksNotRefreshed,
    _catalog_keys,
    _current_crosswalk,
    _echo_placeholders,
    _existing_document,
    _policy_group,
    _refresh_canned_blocks,
    _registry_cadence_and_scope,
    _registry_policy,
    _standard_digest,
    _write_matrix,
    generate_cmd,
)
from policyforge.cli.ssp import ssp_cmd
from policyforge.cli.synthesize import synthesize_cmd

__all__ = [
    "BlocksNotRefreshed",
    "_catalog_keys",
    "_current_crosswalk",
    "_echo_placeholders",
    "_echo_restoration",
    "_echo_unapplied",
    "_enforce_catalogs",
    "_existing_document",
    "_most_restrictive",
    "_out_problem",
    "_policy_group",
    "_refresh_canned_blocks",
    "_registry_cadence_and_scope",
    "_registry_policy",
    "_standard_digest",
    "_topic_segments",
    "_write_matrix",
    "generate_cmd",
    "ssp_cmd",
    "synthesize_cmd",
]
