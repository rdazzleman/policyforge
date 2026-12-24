"""Segments: estate parts with declared classes and catalog scopes (#200).

A segment is a declared part of the estate that holds named data classes
and to which a named subset of the program's catalogs applies. Declared
under `program.segments` in config/config.yaml:

    program:
      catalogs: [nist-800-53-r5, hipaa-security-rule, ...]
      segments:
        - slug: cde
          name: Cardholder Data Environment
          classes: [cardholder data]
          catalogs: [nist-800-53-r5, pci-dss]
        - slug: general
          name: General Corporate
          classes: [Public, Internal, Confidential]
          catalogs: [nist-800-53-r5]

No `segments:` declared preserves existing behavior byte for byte.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from policyforge.config import ConfigError


@dataclass(frozen=True)
class Segment:
    """One declared segment of the estate (#200)."""

    slug: str
    name: str
    classes: list[str] = field(default_factory=list)
    catalogs: list[str] = field(default_factory=list)


def parse_segments(config: dict | None) -> list[Segment]:
    """Parse `program.segments` from config dict.

    Returns an empty list when `segments:` is not declared in config.
    A segment's `catalogs` defaults to all of `program.catalogs`.
    """
    if not config or not isinstance(config, dict):
        return []
    program = config.get("program")
    if not program or not isinstance(program, dict):
        return []
    raw_segments = program.get("segments")
    if raw_segments is None:
        return []
    if not isinstance(raw_segments, list):
        raise ConfigError("`program.segments` in config must be a list of segment mappings.")

    default_catalogs: list[str] = []
    prog_catalogs = program.get("catalogs")
    if isinstance(prog_catalogs, list):
        from policyforge.frameworks.pins import entry_names

        # An entry may carry its declared pin (1022): the segment takes its name.
        default_catalogs = entry_names(prog_catalogs)

    segments: list[Segment] = []
    seen_slugs: set[str] = set()

    for index, entry in enumerate(raw_segments, start=1):
        if not isinstance(entry, dict):
            raise ConfigError(f"Segment #{index} in `program.segments` must be a mapping.")
        slug = str(entry.get("slug") or "").strip()
        if not slug:
            raise ConfigError(f"Segment #{index} in `program.segments` is missing `slug`.")
        if slug in seen_slugs:
            raise ConfigError(f"Duplicate segment slug {slug!r} in `program.segments`.")
        seen_slugs.add(slug)

        name = str(entry.get("name") or "").strip()
        if not name:
            raise ConfigError(f"Segment #{index} ({slug!r}) is missing `name`.")

        raw_classes = entry.get("classes") or []
        if not isinstance(raw_classes, list):
            raise ConfigError(f"Segment {slug!r} `classes` must be a list of class names.")
        classes = [str(c).strip() for c in raw_classes if str(c).strip()]

        raw_catalogs = entry.get("catalogs")
        if raw_catalogs is None:
            catalogs = list(default_catalogs)
        elif isinstance(raw_catalogs, list):
            catalogs = [str(c).strip() for c in raw_catalogs if str(c).strip()]
        else:
            raise ConfigError(f"Segment {slug!r} `catalogs` must be a list of catalog names.")

        segments.append(
            Segment(
                slug=slug,
                name=name,
                classes=classes,
                catalogs=catalogs,
            )
        )

    return segments


def get_segment(segments: list[Segment], slug: str) -> Segment | None:
    """Find a segment by slug."""
    for s in segments:
        if s.slug == slug:
            return s
    return None


def segment_framework_keys(segment: Segment, config: dict | None) -> set[str]:
    """The lower-case framework names a control of this segment's catalogs can
    carry: each catalog's id, key and normalized name, or the name as written
    where the registry does not know it. `coverage --segment` (the CLI and
    Zardoz's `/coverage`) keeps the controls whose framework is in this set."""
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.mapping.crosswalk import normalize_framework

    known = catalogs_by_id(config)
    keys: set[str] = set()
    for name in segment.catalogs:
        cat = known.get(name)
        if cat is not None:
            keys.add(cat.id.lower())
            if cat.key:
                keys.add(cat.key.lower())
            if cat.name:
                keys.add(normalize_framework(cat.name).lower())
        else:
            keys.add(name.lower())
            keys.add(normalize_framework(name).lower())
    return keys


def in_segment(framework: str, keys: set[str]) -> bool:
    """Whether a control whose `framework` is this belongs to the segment whose
    `segment_framework_keys` are `keys`: the rule `coverage --segment` keeps
    controls by, so a segment's synthesis and its coverage read one scope."""
    from policyforge.mapping.crosswalk import normalize_framework

    return normalize_framework(framework).lower() in keys or framework.lower() in keys


def reached_catalogs(segment: Segment, frameworks: set[str], config: dict | None) -> frozenset:
    """The catalogs of `segment` that a topic reaches: those its anchors draw at
    least one control from, `frameworks` being those controls' frameworks.
    Named as the segment names them, so two segments compare by config."""
    return frozenset(
        name
        for name in segment.catalogs
        if any(
            in_segment(f, segment_framework_keys(Segment(name, name, [], [name]), config))
            for f in frameworks
        )
    )


def identical_segments(
    segments: list[Segment], frameworks: set[str], config: dict | None
) -> list[tuple[list[str], frozenset]]:
    """Groups of two or more `segments` that would draw a topic from the same
    catalogs (#200; 80's 7412): their catalog sets, restricted to what the
    topic's anchors reach (`frameworks`), are equal, so their Procedures would
    rest on the same requirements. `[(slugs, catalogs)]`, in declaration order."""
    by_set: dict[frozenset, list[str]] = {}
    for segment in segments:
        by_set.setdefault(reached_catalogs(segment, frameworks, config), []).append(segment.slug)
    return [(slugs, cats) for cats, slugs in by_set.items() if len(slugs) > 1]
