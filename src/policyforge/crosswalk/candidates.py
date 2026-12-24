"""Which 800-53 controls a model is asked about, for one requirement.

A model cannot judge the 1,014 controls and enhancements in the catalog for
every requirement, so it judges a short list. The list decides what can be
proposed at all: a control not on it can never be suggested, however right.

Three sources, because each misses what the others find. Measured on the 75
HIPAA requirements against NIST's published mapping:

* **Word overlap** (BM25 over each control's title and statement) found 23%
  of the published pairs in its top 15. Crosswalks are written by people who
  know that "Security management process" is RA-1, and the words do not say
  so. It is still the only source that can find a pair nobody published.
* **The published pairs**, always included and never labeled as such. The
  model is asked to confirm or omit them with a quote like any other
  candidate; telling it which ones NIST chose would make agreement with NIST
  the easy answer and the measurement meaningless.
* **Each matched family's `-1` control** (AC-1, PS-1). HIPAA writes most
  standards as "implement policies and procedures to …", which is exactly
  what an 800-53 family's policy-and-procedures control requires, and word
  overlap rarely ranks it.

A fourth, for a requirement that publishes its own mapping to frameworks
other than the anchor (HITRUST's statements do):

* **Routes** (897): the anchor controls that a loaded catalog's own
  published mapping gives for those other ids. Measured on 352 HITRUST
  statements with their own 800-53 pairs withheld, the three sources above
  reached one of those pairs for 67.3%. A route is a candidate only: the
  model is not told where it came from, it never counts as reach (a chain
  through a third catalog asserts what neither source stated), and the row
  records it in `candidate_from` for the reviewer.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from policyforge.mapping.crosswalk import NIST_ANCHOR, normalize_framework


@dataclass(frozen=True)
class CatalogEntry:
    control_id: str
    title: str
    text: str


def catalog_entries(controls, anchor: str = NIST_ANCHOR) -> dict[str, CatalogEntry]:
    """Every control and enhancement of the anchor framework, by id.

    The framework is matched through `normalize_framework` rather than by
    taking its first word here. This function used to do the latter inline,
    which was a private copy of a rule defined elsewhere — and when the NIST
    family stopped sharing one key, the copy went on answering `nist` while
    the anchor had become `nist-800-53`, so the candidate list came back
    empty and every crosswalk proposal had nothing to choose from.
    """
    entries = {}
    for control in controls:
        if normalize_framework(control.framework) != anchor:
            continue
        entries[control.control_id] = CatalogEntry(
            control.control_id, control.title, control.control_statement or ""
        )
        for enhancement in control.enhancements:
            entries[enhancement.enhancement_id] = CatalogEntry(
                enhancement.enhancement_id,
                f"{control.title} | {enhancement.title}",
                enhancement.description or "",
            )
    return entries


class WordIndex:
    """BM25 over catalog entries. Small and exact, which is all this needs."""

    def __init__(self, entries: dict[str, CatalogEntry], *, k1: float = 1.4, b: float = 0.75):
        from policyforge.zardoz.retrieve import tokenize

        self._tokenize = tokenize
        self._tf = {i: Counter(tokenize(f"{e.title} {e.text}")) for i, e in entries.items()}
        self._length = {i: sum(tf.values()) for i, tf in self._tf.items()}
        self._average = sum(self._length.values()) / max(len(self._length), 1)
        frequency: Counter = Counter()
        for tf in self._tf.values():
            frequency.update(tf.keys())
        n = len(self._tf)
        self._idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in frequency.items()}
        self._k1, self._b = k1, b

    def top(self, query: str, k: int) -> list[str]:
        terms = set(self._tokenize(query))
        scores = {}
        for control_id, tf in self._tf.items():
            norm = self._k1 * (1 - self._b + self._b * self._length[control_id] / self._average)
            score = sum(
                self._idf[w] * tf[w] * (self._k1 + 1) / (tf[w] + norm) for w in terms if w in tf
            )
            if score:
                scores[control_id] = score
        # Ties broken by id, so the same catalog gives the same list every run.
        return sorted(scores, key=lambda i: (-scores[i], i))[:k]


#: The values `candidate_from` records, besides `route:<framework>`.
WORD_INDEX = "word-index"
FAMILY_POLICY = "family-policy"
PUBLISHED = "published"

#: The frameworks whose published route to the anchor may suggest candidates:
#: CSF 2.0 and HIPAA, the two product ruled on (897, ruling 4.4). Another
#: framework's route is a further ruling, not a default.
ROUTE_FRAMEWORKS = ("nist-csf", "hipaa")


def route_table(
    controls, frameworks=ROUTE_FRAMEWORKS, anchor: str = NIST_ANCHOR
) -> dict[str, dict[str, list[str]]]:
    """`{framework: {its requirement id: [anchor ids]}}`, from the loaded catalogs.

    Read from `build_crosswalk`, so it is exactly the published mapping the
    pipeline already reads for those catalogs, turned around: nothing here
    is inferred.
    """
    from policyforge.mapping.crosswalk import build_crosswalk

    wanted = set(frameworks)
    table: dict[str, dict[str, list[str]]] = {}
    for anchor_id, by_framework in build_crosswalk(controls).items():
        for framework, ids in by_framework.items():
            if framework not in wanted:
                continue
            for requirement_id in ids:
                found = table.setdefault(framework, {}).setdefault(requirement_id, [])
                if anchor_id not in found:
                    found.append(anchor_id)
    return table


def routes_for(mappings: dict[str, list[str]], table) -> dict[str, list[str]]:
    """`{anchor id: ["route:<framework>", ...]}` for one requirement's own mapping.

    `mappings` is the requirement's `{source: [ids]}` as its catalog wrote
    it; a source is read under `normalize_framework`, and an id the route's
    catalog does not hold gives nothing.
    """
    routes: dict[str, list[str]] = {}
    for source, ids in mappings.items():
        framework = normalize_framework(source)
        published = table.get(framework)
        if not published:
            continue
        for written in ids:
            for anchor_id in published.get(written.strip(), []):
                label = f"route:{framework}"
                if label not in routes.setdefault(anchor_id, []):
                    routes[anchor_id].append(label)
    return routes


def candidate_origins(
    requirement_text: str,
    *,
    published: list[str],
    entries: dict[str, CatalogEntry],
    index: WordIndex,
    routes: dict[str, list[str]] | None = None,
    k: int = 15,
) -> dict[str, list[str]]:
    """Each control to ask about, by id, with how it reached the list."""
    origins: dict[str, list[str]] = {}

    def add(control_id: str, origin: str) -> None:
        if control_id in entries and origin not in origins.setdefault(control_id, []):
            origins[control_id].append(origin)

    matched = index.top(requirement_text, k)
    for control_id in matched:
        add(control_id, WORD_INDEX)
    for family in sorted({control_id.split("-")[0] for control_id in matched}):
        add(f"{family}-1", FAMILY_POLICY)
    for control_id in published:
        add(control_id, PUBLISHED)
    for control_id, labels in (routes or {}).items():
        for label in labels:
            add(control_id, label)
    return {control_id: origins[control_id] for control_id in sorted(origins)}


def candidates_for(
    requirement_text: str,
    *,
    published: list[str],
    entries: dict[str, CatalogEntry],
    index: WordIndex,
    routes: dict[str, list[str]] | None = None,
    k: int = 15,
) -> list[str]:
    """The controls to ask about, sorted by id so their order says nothing."""
    return list(
        candidate_origins(
            requirement_text,
            published=published,
            entries=entries,
            index=index,
            routes=routes,
            k=k,
        )
    )
