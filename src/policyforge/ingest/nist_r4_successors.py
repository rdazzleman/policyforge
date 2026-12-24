"""NIST's Rev 5 successor for each SP 800-53 Rev 4 id that Rev 5 does not carry (935).

A mapping written against Rev 4 names ids Rev 5 dropped: an enhancement
withdrawn into its base (`AC-2(10)`), a control moved to a new family
(`SA-12(1)` to `SR-5`), or one of Rev 4's Appendix J privacy controls
(`AR-3`, `UL-2`), which Rev 5 spread over PT, PM and others. Before this
table they reached nothing and `crosswalk check` reported each as an
unknown control.

**Two NIST sources, both pinned by our SHA-256:**

1. NIST's OSCAL Rev 5 catalog (`oscal_loader.CATALOG_URL`). It keeps every
   withdrawn control, and each carries an `incorporated-into` or `moved-to`
   link to its successor. 180 of the 182 withdrawn controls have one.
   `SC-19` and `CP-10(3)` have no link, and `SA-12` links to the SR family,
   not to a control. Those three are listed with no successor.
2. NIST's Appendix J mapping, `sp800-53r4-appj-to-r5-comparison.xlsx`. It
   holds one row per Rev 4 privacy control, naming "the controls that in
   NIST's determination most directly address" it. `AR-7` names none.
   The sheet maps base controls only. An Appendix J enhancement, such as
   `DI-1(1)`, is not in it and gets no successor here.

**What a successor pair means.** NIST states no relationship. The Appendix
J sheet itself says very few of its controls moved whole. So every pair this
table gives reads as `source-untyped` (in part), whether there is one
successor or several (product's ruling on 935).

The table is `nist_r4_successors.json` beside this module, written by
`scripts/r4_successors.py` from the two pinned files. Tests re-derive the
Appendix J half from the pinned workbook in `tests/fixtures/`. They check
the OSCAL half against NIST's comparison workbook, a third NIST file that
gives the same successors as text.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import re
from pathlib import Path

TABLE = Path(__file__).with_name("nist_r4_successors.json")

#: Our SHA-256 of the OSCAL Rev 5 catalog at `oscal_loader.OSCAL_REF`,
#: 10,448,237 bytes (the size `oscal_loader` records). First fetched 2026-11-08
#: (eng2, on 935) at `v1.5.0`; moved to `v1.6.0` 2026-11-15 (eng2, on 962).
OSCAL_SHA256 = "64ca6b4161de51ab6af098a7d101d326f14c95e1abf721396cd8a049e8115eeb"

APPENDIX_J_URL = (
    "https://csrc.nist.gov/files/pubs/sp/800/53/r5/upd1/final/docs/"
    "sp800-53r4-appj-to-r5-comparison.xlsx"
)
#: Our SHA-256 of that file, fetched 2026-11-08 (eng2, on 935).
APPENDIX_J_SHA256 = "d6307e5ca1e74863efb0c3fc086f757d431157de76c6e6e664cdf50754f3bf75"

#: The pinned files' extents, exact both ways because the files are pinned:
#: (ids, ids with at least one successor, pairs).
OSCAL_EXTENT = (182, 179, 199)
APPENDIX_J_EXTENT = (26, 25, 54)

OSCAL = "oscal"
APPENDIX_J = "appendix-j"
_SUCCESSOR_RELS = ("incorporated-into", "moved-to")
#: A Rev 5 id followed by its title, as the Appendix J sheet writes each one.
_APPENDIX_J_ID = re.compile(r"\b([A-Z]{2}-\d+(?:\(\d+\))?):")


class SuccessorError(ValueError):
    """A source file is not the pinned one, or is not shaped as it was."""


def _require(raw: bytes, pinned: str, what: str) -> None:
    actual = hashlib.sha256(raw).hexdigest()
    if actual != pinned:
        raise SuccessorError(
            f"{what} has SHA-256 {actual}, not the pinned {pinned}. Read the change "
            "before re-pinning."
        )


def oscal_id(written: str) -> str:
    """An OSCAL id or link target in 800-53's own spelling.

    `ac-2.10` -> `AC-2(10)`; `#ac-2_smt.k` (a statement part) -> `AC-2`;
    `#sr` (a family) -> `SR`, which has no hyphen and is not a control.
    """
    base, _, enhancement = written.lstrip("#").split("_")[0].partition(".")
    return base.upper() + (f"({enhancement})" if enhancement else "")


def _extent(found: dict[str, dict], pinned: tuple[int, int, int], what: str) -> None:
    measured = (
        len(found),
        sum(1 for e in found.values() if e["to"]),
        sum(len(e["to"]) for e in found.values()),
    )
    if measured != pinned:
        raise SuccessorError(
            f"{what}: parsed {measured} (ids, ids with a successor, pairs); the pinned "
            f"file holds {pinned}. Refusing."
        )


def parse_oscal(raw: bytes) -> dict[str, dict]:
    """{withdrawn id: {"to": [Rev 5 ids], "source": "oscal"[, "note"]}} from the catalog."""
    _require(raw, OSCAL_SHA256, "NIST's OSCAL Rev 5 catalog")
    catalog = json.loads(raw)["catalog"]

    def walk(items):
        for item in items:
            yield item
            yield from walk(item.get("controls") or [])

    found: dict[str, dict] = {}
    for group in catalog["groups"]:
        for control in walk(group.get("controls") or []):
            props = control.get("props") or []
            if not any(p["name"] == "status" and p["value"] == "withdrawn" for p in props):
                continue
            targets = [
                oscal_id(link["href"])
                for link in control.get("links") or []
                if link.get("rel") in _SUCCESSOR_RELS
            ]
            entry: dict = {"to": sorted({t for t in targets if "-" in t}), "source": OSCAL}
            families = sorted({t for t in targets if "-" not in t})
            if families:
                entry["note"] = f"incorporated into the {', '.join(families)} family"
            elif not targets:
                entry["note"] = "NIST's catalog links it to no successor"
            found[oscal_id(control["id"])] = entry
    _extent(found, OSCAL_EXTENT, "NIST's OSCAL Rev 5 catalog")
    return found


def parse_appendix_j(raw: bytes) -> dict[str, dict]:
    """{Appendix J id: {"to": [Rev 5 ids], "source": "appendix-j"[, "note"]}}."""
    import openpyxl

    _require(raw, APPENDIX_J_SHA256, "NIST's Appendix J to Rev 5 mapping")
    rows = list(
        openpyxl.load_workbook(io.BytesIO(raw), read_only=True)
        .worksheets[0]
        .iter_rows(values_only=True)
    )
    found: dict[str, dict] = {}
    for row in rows[1:]:
        if not row or row[0] is None:
            continue
        written = " ".join(str(row[0]).split())
        control = written.split(":")[0]
        if not re.fullmatch(r"[A-Z]{2}-\d+", control):
            raise SuccessorError(f"Appendix J row {written!r} does not start with a control id.")
        if control in found:
            raise SuccessorError(f"{control} appears twice in the Appendix J mapping.")
        text = " ".join(str(row[1] or "").split())
        to = list(dict.fromkeys(_APPENDIX_J_ID.findall(text)))
        entry: dict = {"to": sorted(to), "source": APPENDIX_J}
        if not to:
            entry["note"] = text
        found[control] = entry
    _extent(found, APPENDIX_J_EXTENT, "NIST's Appendix J to Rev 5 mapping")
    return found


def build(oscal_raw: bytes, appendix_j_raw: bytes) -> dict:
    """The table as `nist_r4_successors.json` holds it."""
    oscal, appendix_j = parse_oscal(oscal_raw), parse_appendix_j(appendix_j_raw)
    both = sorted(set(oscal) & set(appendix_j))
    if both:
        raise SuccessorError(f"Both sources list {', '.join(both)}; expected disjoint ids.")
    return {
        "sources": {
            OSCAL: {"sha256": OSCAL_SHA256},
            APPENDIX_J: {"url": APPENDIX_J_URL, "sha256": APPENDIX_J_SHA256},
        },
        "successors": dict(sorted({**oscal, **appendix_j}.items())),
    }


@functools.lru_cache(maxsize=1)
def _entries() -> dict[str, dict]:
    return json.loads(TABLE.read_text("utf-8"))["successors"]


@functools.lru_cache(maxsize=1)
def table() -> dict[str, tuple[str, ...]]:
    """{Rev 4 id Rev 5 does not carry: its Rev 5 successors}; empty where NIST names none."""
    return {rid: tuple(entry["to"]) for rid, entry in _entries().items()}


def note(control: str) -> str | None:
    """What NIST says of `control` where it names no Rev 5 control for it, as the table keeps it.

    `SA-12`: incorporated into the SR family; `AR-7`: the Appendix J sheet's
    own text. None for an id the table does not list, or one with a successor.
    """
    return _entries().get(control, {}).get("note")


def successors(control: str) -> tuple[str, ...] | None:
    """`control`'s Rev 5 successors; None when the table does not list it.

    An id the table lists with no successor gives `()`: NIST names one but
    maps it to no Rev 5 control, so it stays unreached and named.
    """
    return table().get(control)
