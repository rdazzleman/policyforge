"""The program's traceability matrix (536, part 3).

The user (2026-10-25, 486 round 1): *"one large file for the entire policy
set. traceability isn't that important at a one-topic level, it's only
important across the entire program."* product's P2 as amended (7575) and
ruling (c) (7592): one file, `output/traceability.md`, one row per cited
requirement across every topic; `build` writes it, `generate` keeps it
current, and `check` reports its gaps.

**Computed, never read back** (default 4). `check` recomputes the rows from
the documents and never opens the file. The file names every document it
was computed from with the sha256 of its body, as `generate` stamps it
(`body_sha256`), so a stale copy is recognizable (7592's addition to
default 5). `generate` writes the whole file, not only its own topic's rows:
a file whose rows were computed at different times would name documents in
its header that some of its rows were not computed from.

**A row is one requirement of one topic.** The requirement is a citation key
(`sources.citation_keys`, read in every catalog on disk), a tailoring's id
keyed as 800-53's (`sources.covered`'s rule), so `[FedRAMP IR-4]` in a
synthesis and `[NIST IR-4 | FedRAMP]` in the Standard are one row. The rows
are every key the topic's synthesis, Standard or Procedures cite (default 1),
less the NIST AI RMF Playbook's: its suggestions are the Standard's to state
and are never given to a Procedure (`procedure_input`), so a Playbook row
could only ever read as a gap. A citation that resolves to nothing is a row
as written, so it is seen.

**Columns.** The Standard sections whose own text cites the requirement
(`traceability.standard_sections`); each Procedure of the topic, one per
segment where the topic fans out, as "section (steps n, m)", read through the
one reader (`traceability.read_block`); and the Policy statement for the
Standard section that cites it, as "Policy: Standard \u203a section" (542, ruling
(A)), read as `assemble_policy` reads it (`policy_group.read_statements`,
`owed_statements`). A requirement no section of the Standard cites has no
statement to name, and its Policy cell is empty: the Standard's gap is the
one to close. A Policy written before 542, whose section for the Standard
sits outside Policy Statements and holds no statement, is named by that
section on every row of the topic, as before.

**Gaps are rows.** A tier that should carry a requirement and doesn't reads
**gap**, and `check` reports each (`Gap`):

- *Standard*: the synthesis or a Procedure cites it, and no section of the
  topic's Standard does.
- *Procedure*: the Standard cites it, and no step of the Procedure carries it
  out; for a segment's Procedure, only the Standard's parts in its segment's
  catalogs (default 3: `procedure_input`'s `owed`), whether the words were
  the Standard's or its segment synthesis's (ruling (c)).
- *Policy*: a Standard section cites it, and the Policy that names the
  Standard has no statement for that section; the cell names the section
  missing one.

**A tier missing for a whole topic is one gap, not one per row**: a topic
with no Standard, a topic whose Standard has no Procedure, and a topic no
Policy names. Every row of the topic reads **gap** in that column; `check`
says it once.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from .traceability import MATRIX_PATH

GAP = "**gap**"

#: Where `write_program` writes unless told otherwise, relative to the
#: working directory. The suite points it at a throwaway file.
DEFAULT_PATH = Path(MATRIX_PATH)

#: The catalog key the Playbook's citations resolve to.
_PLAYBOOK_KEY = "nist-ai-rmf-playbook"
_TRACEABILITY_HEADING_RE = re.compile(r"^##[ \t]+Traceability[ \t]*$", re.IGNORECASE)
_LEGACY_LINE_RE = re.compile(r"^[-*][ \t]+\*\*(?P<section>.+?)\*\*:")

STANDARD, PROCEDURE, POLICY = "Standard", "Procedure", "Policy"


@dataclass(frozen=True)
class Gap:
    """A tier that should carry a requirement of a topic and doesn't."""

    topic: str
    #: The requirement as shown, or "" for a topic-wide gap (the Policy's).
    requirement: str
    tier: str
    #: The document that should carry it, or the topic's nearest one.
    path: str
    #: What is missing, said for `check`.
    detail: str
    #: The words of `detail` that are another document's own, and that document.
    quoted: tuple[str, ...] = ()
    quoted_from: str = ""


@dataclass(frozen=True)
class Row:
    requirement: str
    topic: str
    standard: str
    procedure: str
    policy: str


@dataclass
class Matrix:
    rows: list[Row] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    #: (relative path, sha256 of its body) of every document read.
    documents: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Topic:
    name: str
    synthesis: set = field(default_factory=set)
    synthesis_path: str = ""
    standards: list = field(default_factory=list)
    procedures: list = field(default_factory=list)


def _natural(text: str) -> list:
    return [int(p) if p.isdigit() else p.casefold() for p in re.split(r"(\d+)", text)]


def _unsure(have: int, need: int) -> str:
    """Where a Policy has some statements under a heading but fewer than the
    Standard sections it heads (1086), how many of each, said for the gap:
    which section is missing can't be said. "" when the count says which
    (none written, or one for each)."""
    if not 0 < have < need:
        return ""
    plural = "statement" if have == 1 else "statements"
    return f"{have} {plural} for the {need} Standard sections"


def _joined(values) -> str:
    return "; ".join(dict.fromkeys(values))


def _cell(value: str) -> str:
    """`value` as a table cell: a `|` would end the cell, a newline the row."""
    return " ".join(value.replace("|", "\\|").split())


def _keys(tags, scope, tailored) -> set[tuple[str, str]]:
    from policyforge.mapping.crosswalk import NIST_ANCHOR

    from .sources import citation_keys

    keys: set[tuple[str, str]] = set()
    for tag in tags:
        for catalog, rid in citation_keys(tag, scope):
            if catalog == _PLAYBOOK_KEY:
                continue
            keys.add((NIST_ANCHOR if catalog in tailored else catalog, rid))
    return keys


def _text_keys(text: str, scope, tailored) -> set[tuple[str, str]]:
    from .tags import source_tags

    return _keys(source_tags(text), scope, tailored)


def procedure_entries(doc, scope) -> list[tuple[str, tuple[str, ...], dict[int, tuple[str, ...]]]]:
    """(section, every tag, {step: its tags}) for each section of a Procedure.

    From its `traceability:` block where it has one. A Procedure without one
    is read from its body: a 1.8 Procedure's `## Traceability` list, one line
    per section, or tags inline where a person wrote them."""
    from .traceability import TRACEABILITY_KEY, read_block, trace_procedure

    if isinstance(doc.metadata, dict) and TRACEABILITY_KEY in doc.metadata:
        entries, _problems = read_block(doc.metadata)
        return [(e.section, e.tags, dict(e.steps)) for e in entries]
    out = []
    lines = doc.body.split("\n")
    legacy = next((i for i, line in enumerate(lines) if _TRACEABILITY_HEADING_RE.match(line)), None)
    if legacy is not None:
        from .tags import source_tags

        end = next(
            (i for i in range(legacy + 1, len(lines)) if re.match(r"^#{1,2}[ \t]", lines[i])),
            len(lines),
        )
        for line in lines[legacy + 1 : end]:
            found = _LEGACY_LINE_RE.match(line)
            if found:
                out.append((found.group("section"), tuple(source_tags(line)), {}))
        lines = lines[:legacy] + lines[end:]
    for entry in trace_procedure("\n".join(lines), "", scope).block:
        steps = {int(n): tuple(t) for n, t in (entry.get("steps") or {}).items()}
        out.append((entry["section"], tuple(entry["tags"]), steps))
    return out


def _display_names(config) -> dict[str, str]:
    from policyforge.frameworks.registry import catalogs_by_id

    try:
        known = catalogs_by_id(config)
    except Exception:  # noqa: BLE001 - names are for display; a key reads as itself
        return {}
    return {fw.key: fw.name for fw in known.values() if fw.key and fw.name}


def compute(documents, *, synthesis_dir: Path | None = None, config: dict | None = None) -> Matrix:
    """The matrix of `documents` (`content.tree.load_content_tree`), with the
    topic syntheses in `synthesis_dir` where it exists."""
    from policyforge.generate.policy_group import SECTION_MARK, owed_statements, read_statements
    from policyforge.generate.policy_group import _lead_key as lead_key
    from policyforge.generate.procedure_input import procedure_input
    from policyforge.segments import in_segment, parse_segments, segment_framework_keys

    from .provenance import body_digest
    from .sources import tailorings
    from .tags import disk_scope
    from .traceability import standard_sections

    scope = disk_scope()
    tailored = tailorings(scope)
    names = _display_names(config)
    segments = {s.slug: s for s in parse_segments(config)}
    topics: dict[str, _Topic] = {}

    def topic(name: str) -> _Topic:
        return topics.setdefault(name.casefold(), _Topic(name))

    matrix = Matrix()
    for doc in sorted(documents, key=lambda d: d.relative_path):
        matrix.documents.append((doc.relative_path, body_digest(doc.body)))
        if not doc.topic:
            continue
        if doc.tier == "standard":
            topic(doc.topic).standards.append(doc)
        elif doc.tier == "procedure":
            topic(doc.topic).procedures.append(doc)
    if synthesis_dir is not None and synthesis_dir.is_dir():
        from policyforge.textfile import loads_frontmatter

        for path in sorted(synthesis_dir.glob("*.md")):
            try:
                parsed = loads_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            name = str(parsed.metadata.get("topic") or "")
            if not name or parsed.metadata.get("segment"):
                continue
            held = topic(name)
            held.synthesis |= _text_keys(parsed.content, scope, tailored)
            held.synthesis_path = held.synthesis_path or path.as_posix()

    policies = [d for d in sorted(documents, key=lambda d: d.relative_path) if d.tier == "policy"]

    def shown(key: tuple[str, str]) -> str:
        catalog, rid = key
        return f"{names.get(catalog, catalog)} {rid}" if catalog else rid

    for held in topics.values():
        sections: dict[tuple[str, str], list[str]] = {}
        # A Policy that names the topic's Standard; 474's section for it,
        # which answers for every row; and, in 542's layout, each row's
        # statements and the statements owed and missing.
        named = False
        legacy: list[str] = []
        statements: dict[tuple[str, str], list[str]] = {}
        unstated: dict[tuple[str, str], list[tuple[object, str, str, str, str]]] = {}
        for standard in held.standards:
            for title, text in standard_sections(standard.body, scope):
                for key in _text_keys(text, scope, tailored):
                    sections.setdefault(key, []).append(title)
            owed = owed_statements(standard.body, scope)
            for doc in policies:
                place = read_statements(doc.body, [standard.title]).get(standard.title)
                if place is None:
                    continue
                named = True
                if not place.in_statements and not place.statements:
                    legacy.append(f"{doc.title}: {place.heading}")
                    continue
                # By heading, how many statements the Policy has and how many
                # sections the Standard owes one for (1086). A section is
                # stated only when its heading has a statement for each of
                # the sections it heads: with fewer, which section is missing
                # can't be said, so each is a gap that says so.
                written: dict[str, int] = {}
                for lead, _start, _stop in place.statements:
                    written[lead_key(lead)] = written.get(lead_key(lead), 0) + 1
                heads: dict[str, int] = {}
                for item in owed:
                    heads[lead_key(item.section)] = heads.get(lead_key(item.section), 0) + 1
                for item in owed:
                    anchor = f"{standard.title}{SECTION_MARK}{item.section}"
                    have = written.get(lead_key(item.section), 0)
                    need = heads[lead_key(item.section)]
                    stated = have >= need
                    unsure = _unsure(have, need)
                    for key in _keys(item.tags, scope, tailored):
                        statements.setdefault(key, []).append(
                            f"{doc.title}: {anchor}"
                            if stated
                            else f"{GAP} ({anchor}: {unsure}, so which is missing can't be said)"
                            if unsure
                            else f"{GAP} ({anchor})"
                        )
                        if not stated:
                            unstated.setdefault(key, []).append(
                                (doc, anchor, item.section, standard.relative_path, unsure)
                            )
        standard_keys = set(sections)

        carried: dict[tuple[str, str], list[str]] = {}
        expected: list[tuple[object, set]] = []
        for proc in held.procedures:
            label = f"{proc.segment}: " if proc.segment else ""
            mine: set = set()
            for section, tags, steps in procedure_entries(proc, scope):
                on_steps: dict[tuple[str, str], list[int]] = {}
                for number, step_tags in sorted(steps.items()):
                    for key in _keys(step_tags, scope, tailored):
                        on_steps.setdefault(key, []).append(number)
                for key in _keys(tags, scope, tailored) | set(on_steps):
                    mine.add(key)
                    numbers = on_steps.get(key, [])
                    where = (
                        f" (step{'s' * (len(numbers) > 1)} {', '.join(map(str, numbers))})"
                        if numbers
                        else ""
                    )
                    carried.setdefault(key, []).append(f"{label}{section}{where}")
            seg = segments.get(proc.segment) if proc.segment else None
            if proc.segment and seg is None:
                # Not a segment config declares: `check` reports that (b), and
                # what this Procedure should carry can't be said.
                continue
            if seg is not None:
                keep = partial(in_segment, keys=segment_framework_keys(seg, config))
                want: set = set()
                for standard in held.standards:
                    # What the segment owes is the Standard's in-segment
                    # parts, whichever synthesis gave the words (ruling (c)).
                    given = procedure_input(standard.body, scope, keep=keep)
                    want |= _keys(given.owed, scope, tailored)
            else:
                want = set(standard_keys)
            expected.append((proc, want - mine))

        population = held.synthesis | standard_keys | set(carried)
        standard_path = held.standards[0].relative_path if held.standards else ""
        nearest = (
            standard_path
            or held.synthesis_path
            or (held.procedures[0].relative_path if held.procedures else "")
        )
        missing_by_proc: dict[tuple[str, str], list] = {}
        for proc, missing in expected:
            for key in missing:
                missing_by_proc.setdefault(key, []).append(proc)

        for key in sorted(population, key=lambda k: _natural(shown(k))):
            requirement = shown(key)
            standard_cell = _joined(sections.get(key, []))
            if not standard_cell:
                standard_cell = GAP
                if held.standards:
                    matrix.gaps.append(
                        Gap(
                            held.name,
                            requirement,
                            STANDARD,
                            standard_path,
                            "no section of the topic's Standard cites it",
                        )
                    )
            procedure_cell = [*dict.fromkeys(carried.get(key, []))]
            if key in standard_keys and not held.procedures:
                procedure_cell.append(GAP)
            for proc in missing_by_proc.get(key, []):
                which = f" (segment {proc.segment!r})" if proc.segment else ""
                procedure_cell.append(f"{GAP}{which}")
                matrix.gaps.append(
                    Gap(
                        held.name,
                        requirement,
                        PROCEDURE,
                        proc.relative_path,
                        f"no step of its Procedure{which} carries it out",
                    )
                )
            for doc, anchor, section, standard_path_named, unsure in unstated.get(key, []):
                matrix.gaps.append(
                    Gap(
                        held.name,
                        requirement,
                        POLICY,
                        doc.relative_path,
                        f"its Policy has {unsure} headed {anchor!r}, so which of them it has"
                        " no statement for can't be said: give each section its own heading"
                        if unsure
                        else f"its Policy has no statement for the Standard section {anchor!r}",
                        (section,),
                        standard_path_named,
                    )
                )
            matrix.rows.append(
                Row(
                    requirement,
                    held.name,
                    standard_cell,
                    _joined(procedure_cell),
                    _joined([*legacy, *statements.get(key, [])]) if named else GAP,
                )
            )
        # A tier missing for the whole topic is one gap, not one per row: every
        # row of the topic reads **gap** in its column already.
        if population and not held.standards:
            matrix.gaps.append(Gap(held.name, "", STANDARD, nearest, "the topic has no Standard"))
        if standard_keys and not held.procedures:
            matrix.gaps.append(Gap(held.name, "", PROCEDURE, nearest, "the topic has no Procedure"))
        if population and not named:
            matrix.gaps.append(
                Gap(
                    held.name,
                    "",
                    POLICY,
                    nearest,
                    "no Policy has a section headed by its Standard's title"
                    if held.standards
                    else "the topic has no Standard for a Policy to name",
                )
            )
    matrix.rows.sort(key=lambda r: (_natural(r.requirement), r.topic.casefold()))
    return matrix


@dataclass(frozen=True)
class LeftOut:
    """A Procedure entry `citing_sections` gives no text for (1081): its
    heading is in the body more than once and its citations (`keys`, as
    `compute` keys a row) don't say which section is meant."""

    path: str
    section: str
    keys: frozenset

    def __str__(self) -> str:
        cites = ", ".join(rid for _, rid in sorted(self.keys))
        return (
            f"{self.path}: the section {self.section!r} is in the body more than once and "
            f"its citations ({cites}) don't say which, so it is left out"
        )


@dataclass(frozen=True)
class Citing:
    """A section of a Standard or a Procedure that cites a requirement, with
    its own text (624: what `ssp` drafts a control's narrative from)."""

    tier: str
    document: str
    path: str
    section: str
    text: str


def citing_sections(
    documents, *, left_out: list[LeftOut] | None = None
) -> dict[tuple[str, str], list[Citing]]:
    """Every requirement the Standards and Procedures of `documents` cite, keyed
    as `compute` keys a row, with the sections that cite it: the matrix's
    Standard and Procedure columns, with each section's text where those name
    it. Read by the readers `compute` uses, so a section here is one the
    matrix names. Source blocks quote the catalog, not the organization, and
    are blanked, as in a Standard.

    **A passage is the text of the section that holds the citation** (1081).
    A Procedure section is found again by its heading (`_procedure_unit`);
    one whose heading is not in the body (a 1.8 `## Traceability` line naming
    a section by another title) has no text to give and is left out; that list
    is read as entries, never as a section of its own. Where
    the heading is in the body more than once, the section whose own
    citations (read line by line, as `trace_procedure` read the entry's) are
    the entry's is taken, each once, in order; where none is
    (a `traceability:` block naming a heading the body holds twice), the
    passage is left out, never guessed, and named in `left_out` when given."""
    from .sources import blank_source_blocks, tailorings
    from .tags import disk_scope
    from .traceability import TRACEABILITY_KEY, _clean_title, _units, standard_sections, strip_tags

    scope = disk_scope()
    tailored = tailorings(scope)
    found: dict[tuple[str, str], list[Citing]] = {}
    for doc in sorted(documents, key=lambda d: d.relative_path):
        if doc.tier == "standard":
            for title, text in standard_sections(doc.body, scope):
                for key in _text_keys(text, scope, tailored):
                    found.setdefault(key, []).append(
                        Citing(STANDARD, doc.title, doc.relative_path, title, text.strip())
                    )
        elif doc.tier == "procedure":
            raw = doc.body.split("\n")
            lines = blank_source_blocks(doc.body).split("\n")
            # A 1.8 `## Traceability` list is no section (`procedure_entries`).
            legacy = None
            if not (isinstance(doc.metadata, dict) and TRACEABILITY_KEY in doc.metadata):
                legacy = next(
                    (i for i, x in enumerate(raw) if _TRACEABILITY_HEADING_RE.match(x)), None
                )
            units: dict[str, list[tuple[frozenset, str]]] = {}
            for unit in _units(lines):
                if unit.level and unit.start != legacy:
                    title = _clean_title(unit.title, scope)
                    # Its own citations, read as `trace_procedure` reads them.
                    tags = [
                        t for i in range(unit.start, unit.end) for t in strip_tags(raw[i], scope)[1]
                    ]
                    own = frozenset(_keys(tags, scope, tailored))
                    text = "\n".join(lines[unit.start : unit.end]).strip()
                    units.setdefault(title, []).append((own, text))
            taken: set[tuple[str, int]] = set()
            for section, tags, steps in procedure_entries(doc, scope):
                keys = _keys(tags, scope, tailored)
                for step_tags in steps.values():
                    keys |= _keys(step_tags, scope, tailored)
                text = _procedure_unit(units.get(section, []), section, keys, taken)
                if text is None:
                    if keys and left_out is not None:
                        left_out.append(LeftOut(doc.relative_path, section, frozenset(keys)))
                    continue
                if not text:
                    continue
                for key in keys:
                    found.setdefault(key, []).append(
                        Citing(PROCEDURE, doc.title, doc.relative_path, section, text)
                    )
    return found


def _procedure_unit(
    candidates: list[tuple[frozenset, str]], section: str, keys: set, taken: set
) -> str | None:
    """The text of the Procedure section an entry names (`citing_sections`):
    "" when the body has no section of that heading, None when it has more
    than one and the entry's citations (`keys`) don't say which. Of several,
    the first not yet `taken` whose own citations are the entry's: an entry
    read from the body carries exactly its section's. One whose citations are
    those of a section already taken gives that section again."""
    if len(candidates) <= 1:
        return candidates[0][1] if candidates else ""
    for n, (own, text) in enumerate(candidates):
        if (section, n) not in taken and own == keys:
            taken.add((section, n))
            return text
    # The same section and citations again (a 1.8 list line and the body's
    # own tags): that section, not a guess (eng5, 17223).
    for own, text in candidates:
        if own == keys:
            return text
    return None


def citing_controls(documents, *, left_out: list[LeftOut] | None = None) -> dict[str, list[Citing]]:
    """`citing_sections`' 800-53 rows, by control id: what `ssp` drafts a
    narrative from. A tailoring's citation (`[NIST AC-2 | FedRAMP]`) is its
    800-53 row, as the matrix reads it."""
    from policyforge.mapping.crosswalk import NIST_ANCHOR

    return {
        rid: found
        for (catalog, rid), found in citing_sections(documents, left_out=left_out).items()
        if catalog == NIST_ANCHOR
    }


def unplaced_controls(left_out: list[LeftOut]) -> set[str]:
    """The 800-53 control ids `left_out`'s entries cite, read as
    `citing_controls` reads a citation: the controls `ssp` can't draft from
    those entries (1081)."""
    from policyforge.mapping.crosswalk import NIST_ANCHOR

    return {rid for item in left_out for catalog, rid in item.keys if catalog == NIST_ANCHOR}


def render(matrix: Matrix) -> str:
    """The file `build` and `generate` write."""
    lines = [
        "# Traceability matrix",
        "",
        "Each requirement the program's documents cite, by topic: the Standard section "
        "that states it, the Procedure steps that carry it out, and the Policy statement "
        f"above that section. A tier that should carry a requirement and doesn't reads {GAP}, and "
        "`policyforge check` reports it.",
        "",
        f"Written by `policyforge build` and `generate` to `{MATRIX_PATH}`, from the "
        "documents listed below as they stood. Nothing reads this file back: `check` "
        "computes the matrix again. A document whose body no longer has the sha256 "
        "listed here has changed since.",
        "",
        "## Computed from",
        "",
        "| Document | body_sha256 |",
        "|---|---|",
        *(f"| {_cell(path)} | `{digest}` |" for path, digest in matrix.documents),
        "",
        "## Requirements",
        "",
    ]
    if not matrix.rows:
        lines.append("No document cites a requirement.")
    else:
        lines += [
            "| Requirement | Topic | Standard section | Procedure | Policy |",
            "|---|---|---|---|---|",
            *(
                "| "
                + " | ".join(
                    _cell(v) for v in (r.requirement, r.topic, r.standard, r.procedure, r.policy)
                )
                + " |"
                for r in matrix.rows
            ),
        ]
    return "\n".join(lines) + "\n"


def write(matrix: Matrix, path: Path, inputs: dict[str, str] | None = None) -> Path:
    """The file, with `inputs` as its header's last line where given (984)."""
    from policyforge.reports import stamped_markdown
    from policyforge.textfile import write_text_lf

    path.parent.mkdir(parents=True, exist_ok=True)
    text = render(matrix)
    if inputs is not None:
        text = stamped_markdown(text, "traceability", inputs)
    return write_text_lf(path, text)


def traceability_inputs(
    content_root: Path, synthesis_dir: Path | None, config: dict | None
) -> dict[str, str]:
    """What the traceability matrix records and `plan` compares (984): the
    content tree, the syntheses, every catalog on disk (a row's requirement
    is a citation key read in each), and the rest `reports.report_inputs`
    takes for every report."""
    from policyforge.reports import catalogs_on_disk_digest, report_inputs

    config = config or {}
    found = report_inputs(
        "traceability",
        config=config,
        files={"content": content_root, "synthesis": synthesis_dir},
    )
    found["catalogs-on-disk"] = catalogs_on_disk_digest(config)
    return dict(sorted(found.items()))


def write_program(
    content_root: Path, synthesis_dir: Path | None, config: dict | None, path: Path | None = None
) -> tuple[Path, Matrix]:
    """Compute the matrix of the content tree at `content_root` and write it
    (to `DEFAULT_PATH` unless `path` says otherwise), stamped with what it
    was computed from (`traceability_inputs`). What `build` and `generate`
    call."""
    from .tree import load_content_tree

    documents, _problems = load_content_tree(content_root)
    matrix = compute(documents, synthesis_dir=synthesis_dir, config=config)
    inputs = traceability_inputs(content_root, synthesis_dir, config)
    return write(matrix, Path(path or DEFAULT_PATH), inputs), matrix


def summary(matrix: Matrix) -> str:
    """One line for a command's output."""
    by_tier: dict[str, int] = {}
    for gap in matrix.gaps:
        by_tier[gap.tier] = by_tier.get(gap.tier, 0) + 1
    gaps = ", ".join(f"{n} {tier}" for tier, n in sorted(by_tier.items()))
    if not matrix.rows and not gaps:
        return "0 requirement row(s); nothing to check"
    if not gaps:
        return f"{len(matrix.rows)} requirement row(s), no gaps"
    return f"{len(matrix.rows)} requirement row(s); gaps: {gaps}, listed by `policyforge check`"
