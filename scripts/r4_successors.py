"""Write `src/policyforge/ingest/nist_r4_successors.json` from NIST's two pinned files (935).

    python scripts/r4_successors.py [--oscal PATH] [--appendix-j PATH]

Without a path, each file is fetched from NIST's own URL: the OSCAL Rev 5
catalog from `oscal_loader.CATALOG_URL`, the Appendix J mapping from
`nist_r4_successors.APPENDIX_J_URL`. Either way a file whose SHA-256 is not
the pinned one is refused before anything is written. The table is written
sorted, with LF line ends, so a re-run on the same files changes no byte.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from policyforge.ingest import nist_r4_successors as successors  # noqa: E402
from policyforge.ingest.oscal_loader import CATALOG_URL  # noqa: E402


def _read(path: str | None, url: str) -> bytes:
    if path:
        return Path(path).read_bytes()
    import requests

    response = requests.get(url, timeout=120)
    response.raise_for_status()
    return response.content


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--oscal", help="a local copy of NIST's OSCAL Rev 5 catalog")
    parser.add_argument("--appendix-j", help="a local copy of NIST's Appendix J mapping")
    args = parser.parse_args(argv)
    try:
        data = successors.build(
            _read(args.oscal, CATALOG_URL),
            _read(args.appendix_j, successors.APPENDIX_J_URL),
        )
    except successors.SuccessorError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    successors.TABLE.write_bytes(text.encode("utf-8"))
    print(f"wrote {len(data['successors'])} ids to {successors.TABLE.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
