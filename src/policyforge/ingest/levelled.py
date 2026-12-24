"""The assembler under its name before 1.9; it is `policyforge.ingest.leveled`
from 1.9 (1031), and this name is read for this release only.

The licensed plugin imports the assembler by the old name, private names
included, so this module is not a copy: importing it hands back the
`leveled` module object itself, and a monkeypatch through either name
reaches both. Importing it warns once per process (`DeprecationWarning`,
which Python shows a plugin's own tests and hides from a person running the
engine, who has nothing to rename).

`FRAMEWORK` is imported by name as well, not only through the module: the
publish guard reads each licensed module's `FRAMEWORK` from history and
follows a `from ... import FRAMEWORK` to the literal, and this file is the
old path's last version.
"""

from __future__ import annotations

import sys
import warnings

from policyforge.ingest import leveled
from policyforge.ingest.leveled import FRAMEWORK  # noqa: F401  (followed by the publish guard)

warnings.warn(
    # spelling held: the module's name before 1.9, read for this release only (1031)
    "`policyforge.ingest.levelled` is read as `policyforge.ingest.leveled`, its name "
    "from 1.9. Import the new name: the old one is read for this release only.",
    DeprecationWarning,
    stacklevel=2,
)

sys.modules[__name__] = leveled
