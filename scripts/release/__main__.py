"""`python scripts/release X.Y.Z`: the cut, run as a directory.

Run that way, the package's own directory can be first on the path, where its
modules would import as top-level ones (`cli`, `plan`). `scripts/` goes there
instead, so `release` imports as the package and its siblings
(`release_check`, `changelog_fragments`, `mcp_smoke`) as they always have.
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

import release  # noqa: E402

sys.exit(release.main(sys.argv[1:]))
