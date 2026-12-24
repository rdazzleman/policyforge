"""Build a NIST 800-53 System Security Plan as a spreadsheet workbook.

Format: `.xlsx`. Despite the name, this is not a Microsoft-proprietary
format and needs no Excel license — it's the open ISO/IEC 29500 (ECMA-376)
standard, written here by `openpyxl` in pure Python, and LibreOffice Calc
opens and edits it natively. It's preferred over `.ods` only because the
same file also opens unmodified in Excel and Google Sheets, and over `.csv`
because a `.csv` can't carry the dropdowns, frozen headers and per-sheet
structure that make a control table usable.

Everything here is deliberately conservative about which spreadsheet
features it uses — plain cell values, column widths, freeze panes,
autofilter, list validation bound to a named range, simple cross-sheet
formulas, and one formula-rule conditional fill. No pivot tables or rich
text, which are where Excel/LibreOffice fidelity actually diverges.

**Every cell filled from input is written as text** (`_as_text`, `_put`,
`_text_row`), never left to openpyxl, which stores any string beginning with
`=` as a formula (#218, CR-13). The CIS Summary's `=IF` cells and its one
`=COUNTIFS` count are the only formulas, and the only cells built by
`_formula`.

Structure, and where it comes from:

* **System Information** — the plan elements NIST SP 800-18 expects of an
  SSP (system identification, FIPS 199 categorization, owner, authorizing
  official, operational status, environment, interconnections).
* **Control Implementation** — one row per control: NIST's verbatim control
  text alongside the implementation status, control origination, responsible
  role and implementation narrative that the organization supplies. Its
  Scope column says whether the organization's declared scope excludes the
  control (980): one a scope fact excludes is written N/A, naming the fact,
  and an N/A set on an in-scope row is filled to flag it, never refused.
* **Control Enhancements** — one row per enhancement, since enhancements are
  separately selected by baseline and separately assessed.
* **CIS Summary** — the checkbox matrix FedRAMP's SSP Appendix J "CIS
  Worksheet" uses. Its cells are formulas derived from the Control
  Implementation sheet rather than a second place to type a status, so the
  two can't drift apart.
* **Reference** — the controlled vocabularies (which also back the
  dropdowns), their definitions, and the provenance of the control data.

The status and origination vocabularies are FedRAMP's, taken from its
published SSP Appendix J CIS/CRM workbook template, because those are the
values an assessor expects to see and they're a superset of what a purely
internal SSP needs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from policyforge.generate.policy_writer import OrgContext
from policyforge.ingest.schema import Control, replace_row
from policyforge.parameters.ledger import Decision, Parameter, build_report, extract_parameters
from policyforge.ssp.narrative import DRAFT_PREFIX, NO_DOCUMENT, SystemProfile
from policyforge.topics.registry import Topic

# FedRAMP SSP Appendix J, "CIS Worksheet" — Implementation Status columns.
IMPLEMENTATION_STATUS = (
    "Implemented",
    "Partially Implemented",
    "Planned",
    "Alternative Implementation",
    "N/A",
)
# FedRAMP SSP Appendix J, "CIS Worksheet" — Control Origination columns.
CONTROL_ORIGINATION = (
    "Service Provider Corporate",
    "Service Provider System Specific",
    "Service Provider Hybrid (Corporate and System Specific)",
    "Configured by Customer (Customer System Specific)",
    "Provided by Customer (Customer System Specific)",
    "Shared (Service Provider and Customer Responsibility)",
    "Inherited from Pre-Existing Authorization",
)
REVIEW_STATUS = ("Not reviewed", "Reviewed", "Needs rework")

STATUS_DEFINITIONS = {
    "Implemented": "The control is fully implemented and operating as described.",
    "Partially Implemented": "The control is partly in place; remaining work belongs in the POA&M.",
    "Planned": "The control is not yet in place; there is a documented plan and date.",
    "Alternative Implementation": (
        "A compensating control is used instead; describe it and why it is equivalent."
    ),
    "N/A": (
        "The control does not apply to this system. The Scope column says what supports "
        "an N/A; an N/A whose Scope is in scope needs its reason in the narrative."
    ),
}

SHEET_SYSTEM = "System Information"
SHEET_CONTROLS = "Control Implementation"
SHEET_ENHANCEMENTS = "Control Enhancements"
SHEET_CIS = "CIS Summary"
SHEET_REFERENCE = "Reference"

#: Column A's text on the Reference sheet's row that carries the workbook's
#: `generated_by` header (984), its JSON in column B. `policyforge plan`
#: reads it back with `read_stamp`.
STAMP_LABEL = "PolicyForge generated_by"
#: The header's key for `cells_digest` at the time it was written.
CELLS_SHA256 = "cells_sha256"

#: The Scope column's text for a row no declared scope fact excludes (980).
IN_SCOPE = "in scope"

_HEADER_FILL = "FF1F3864"
_SUBHEADER_FILL = "FFD9E2F3"
#: The fill on an N/A whose Scope is in scope: flagged, not refused (980).
_UNSUPPORTED_NA_FILL = "FFF8CBAD"
_WRAP_WIDTH = 70


def select_for_baseline(controls: list[Control], baseline: str) -> list[Control]:
    """Narrow a catalog to one 800-53 baseline (Low/Moderate/High).

    Enhancements are selected independently of their parent control, because
    the baselines select them independently: AC-2 is in Low but AC-2(1) is
    not, so a Low SSP that inherited every enhancement of every in-baseline
    control would overstate its own scope. A control is kept when the
    baseline names the control itself, and it keeps only those of its
    enhancements the baseline also names.
    """

    selected: list[Control] = []
    for control in controls:
        if baseline.lower() not in (control.baseline or "").lower():
            continue
        narrowed = replace_row(
            control,
            enhancements=[
                e for e in control.enhancements if baseline.lower() in (e.baseline or "").lower()
            ],
        )
        selected.append(narrowed)
    return selected


@dataclass
class SSPBuildResult:
    path: Path
    control_count: int
    enhancement_count: int
    narrative_count: int
    decided_count: int = 0
    #: {declared fact: the rows it writes N/A, controls and enhancements} (980).
    excluded_by_scope: dict[str, list[str]] = field(default_factory=dict)
    undecided_count: int = 0
    contested: dict[str, list[str]] = field(default_factory=dict)


#: First characters a spreadsheet reads as the start of a formula when a cell
#: is typed, edited or pasted: `=`, and `+ - @` which Excel and LibreOffice
#: also evaluate, plus a leading tab or line break, which some apps strip
#: before reading what follows (#218, CR-13). A line feed is one too: a
#: carriage return is written as one (#230), so a text that began with CR
#: still begins with a line break.
_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r", "\n")


def _as_text(cell, value):
    """Put `value` in `cell` as TEXT, never as a formula (#218, CR-13).

    openpyxl stores any string beginning with `=` as a formula, and every
    string this writer puts in a cell comes from a catalog, the system profile,
    a crosswalk or a drafted narrative, none of which is a formula. So the
    type is set, not inferred: the cell is a string cell, and a text that
    begins with one of `_FORMULA_LEADS` also carries the quote-prefix style,
    so a user editing the cell later doesn't turn it into a formula either.
    The text is written as given, except that every CR and CRLF becomes LF
    (#230): openpyxl writes a CR raw and XML reads it back as LF, so a CRLF
    came back as two line breaks; writing LF makes what's read back what was
    meant. A non-string value (none is written today) keeps the type openpyxl
    gives it, so a number stays a number.
    """
    if isinstance(value, str):
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    cell.value = value
    if isinstance(value, str) and value:
        cell.data_type = "s"
        if value.startswith(_FORMULA_LEADS):
            cell.quotePrefix = True
    return cell


def _text_row(worksheet, values) -> list:
    """`values` as cells to `append`, each written by `_as_text`."""
    from openpyxl.cell.cell import Cell

    return [_as_text(Cell(worksheet), value) for value in values]


def _put(worksheet, ref: str, value) -> None:
    """`worksheet[ref] = value`, as text (`_as_text`)."""
    _as_text(worksheet[ref], value)


def _formula(worksheet, formula: str):
    """A cell the writer means as a formula: the CIS Summary's `=IF(...)`
    cells and its `=COUNTIFS(...)` count, which are this module's own text,
    built from its own sheet names and vocabularies. The only formulas in the
    workbook (#218)."""
    from openpyxl.cell.cell import Cell

    cell = Cell(worksheet, value=formula)
    if cell.data_type != "f":
        raise ValueError(f"not a formula: {formula!r}")
    return cell


def _style_header(worksheet, row: int, columns: int) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill

    fill = PatternFill("solid", fgColor=_HEADER_FILL)
    for column in range(1, columns + 1):
        cell = worksheet.cell(row=row, column=column)
        cell.fill = fill
        cell.font = Font(bold=True, color="FFFFFFFF")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    worksheet.row_dimensions[row].height = 30


def _set_widths(worksheet, widths: dict[str, int]) -> None:
    for column, width in widths.items():
        worksheet.column_dimensions[column].width = width


def _wrap(worksheet, columns: list[str], first_row: int, last_row: int) -> None:
    from openpyxl.styles import Alignment

    alignment = Alignment(vertical="top", wrap_text=True)
    for column in columns:
        for row in range(first_row, last_row + 1):
            worksheet[f"{column}{row}"].alignment = alignment


def _add_list_validation(worksheet, cell_range: str, source_range: str) -> None:
    """Bind a dropdown to a range on the Reference sheet.

    A range reference is used rather than an inline comma-joined list
    because several origination values contain commas and parentheses, which
    inline list formulas quote inconsistently between Excel and LibreOffice.
    """
    from openpyxl.worksheet.datavalidation import DataValidation

    validation = DataValidation(type="list", formula1=source_range, allow_blank=True)
    validation.error = "Pick a value from the list."
    validation.errorTitle = "Invalid entry"
    worksheet.add_data_validation(validation)
    validation.add(cell_range)


def _build_reference_sheet(worksheet, catalog_version: str, generated: str) -> None:
    _put(worksheet, "A1", "Implementation Status")
    _put(worksheet, "B1", "Definition")
    _put(worksheet, "D1", "Control Origination")
    _put(worksheet, "F1", "Review Status")
    for row, status in enumerate(IMPLEMENTATION_STATUS, start=2):
        _put(worksheet, f"A{row}", status)
        _put(worksheet, f"B{row}", STATUS_DEFINITIONS[status])
    for row, origination in enumerate(CONTROL_ORIGINATION, start=2):
        _put(worksheet, f"D{row}", origination)
    for row, review in enumerate(REVIEW_STATUS, start=2):
        _put(worksheet, f"F{row}", review)

    notes_row = max(len(IMPLEMENTATION_STATUS), len(CONTROL_ORIGINATION), len(REVIEW_STATUS)) + 4
    _put(worksheet, f"A{notes_row}", "Provenance")
    _put(worksheet, f"A{notes_row + 1}", "Control catalog")
    _put(worksheet, f"B{notes_row + 1}", f"NIST SP 800-53 {catalog_version} (OSCAL, public domain)")
    _put(worksheet, f"A{notes_row + 2}", "Catalog source")
    _put(worksheet, f"B{notes_row + 2}", "https://github.com/usnistgov/oscal-content")
    _put(worksheet, f"A{notes_row + 3}", "Status/origination vocabulary")
    _put(worksheet, f"B{notes_row + 3}", "FedRAMP SSP Appendix J CIS/CRM Workbook")
    _put(worksheet, f"A{notes_row + 4}", "Plan elements")
    _put(worksheet, f"B{notes_row + 4}", "NIST SP 800-18 Rev. 1")
    _put(worksheet, f"A{notes_row + 5}", "Generated")
    _put(worksheet, f"B{notes_row + 5}", generated)
    _put(worksheet, f"A{notes_row + 7}", "Note")
    _put(
        worksheet,
        f"B{notes_row + 7}",
        (
            "Control text is reproduced verbatim from the NIST catalog. Implementation "
            f"narratives marked '{DRAFT_PREFIX}' are machine-drafted scaffolds and must be "
            "reviewed and corrected by the system owner before this plan is relied upon. "
            "Each is drafted from the organization's Standard and Procedure sections that "
            f"cite the control; one also marked '{NO_DOCUMENT}' had none to draw on and was "
            "drafted from the control text alone."
        ),
    )
    _put(
        worksheet,
        f"B{notes_row + 8}",
        (
            "The CIS Summary sheet is derived by formula from the Control Implementation "
            "sheet — set status and origination there, not on that sheet."
        ),
    )

    _style_header(worksheet, 1, 6)
    _set_widths(worksheet, {"A": 34, "B": 70, "C": 3, "D": 52, "E": 3, "F": 16})
    _wrap(worksheet, ["B"], 2, notes_row + 8)


def _build_system_sheet(worksheet, system: SystemProfile, org: OrgContext) -> None:
    _put(worksheet, "A1", "System Security Plan")
    _put(worksheet, "B1", system.name or "[System Name]")
    _style_header(worksheet, 1, 2)

    rows = [
        ("Organization", org.name or "[Organization Name]"),
        ("System Name", system.name),
        ("System Identifier", system.identifier),
        ("System Type", system.system_type),
        ("Operational Status", system.operational_status),
        ("", ""),
        ("FIPS 199 — Confidentiality", system.confidentiality),
        ("FIPS 199 — Integrity", system.integrity),
        ("FIPS 199 — Availability", system.availability),
        ("Overall Categorization", system.overall_categorization),
        ("", ""),
        ("System Owner", system.owner),
        ("Authorizing Official", system.authorizing_official),
        ("System Security Officer", system.security_officer),
        ("", ""),
        ("System Description / Purpose", system.description),
        ("System Environment", system.environment),
        ("System Interconnections", system.interconnections),
        (
            "Applicable Laws and Regulations",
            "; ".join(system.laws_and_regulations),
        ),
    ]

    from openpyxl.styles import Font

    for index, (label, value) in enumerate(rows, start=3):
        if not label:
            continue
        _put(worksheet, f"A{index}", label)
        worksheet[f"A{index}"].font = Font(bold=True)
        # An empty field becomes a visible placeholder rather than a blank
        # cell, so what still needs filling in is obvious at a glance.
        _put(worksheet, f"B{index}", value or f"[{label}]")

    _set_widths(worksheet, {"A": 34, "B": 90})
    _wrap(worksheet, ["B"], 3, len(rows) + 3)


def _crosswalk_frameworks(
    controls: list[Control], crosswalk: dict[str, dict[str, list[str]]]
) -> list[str]:
    """Frameworks that actually map to at least one control in scope, so the
    workbook doesn't carry empty columns for frameworks that aren't loaded."""
    frameworks: list[str] = []
    ids = {c.control_id for c in controls}
    for control_id, mappings in crosswalk.items():
        if control_id not in ids:
            continue
        for framework in mappings:
            if framework not in frameworks:
                frameworks.append(framework)
    return sorted(frameworks)


def _parameters_in(text: str, control: Control) -> list[Parameter]:
    """The parameters of `control` whose marker is in `text`, in the order the
    text reaches them.

    Keys come from the control's WHOLE extraction (statement and enhancements
    together), because that is what the ledger and `apply_to_controls` key by:
    extracting an enhancement alone restarts the ordinals of parameters that
    slug alike, and 24 of 637 enhancement parameters in the shipped 800-53
    catalog then read another parameter's decision (1d on PR 492). A marker the
    control repeats is one parameter, so it shows in every text that holds it.
    """
    found = [p for p in extract_parameters([control]) if p.marker in text]
    return sorted(found, key=lambda p: text.index(p.marker))


def _format_odp_values(parameters: list[Parameter], decisions: dict[str, Decision]) -> str:
    """Format one cell of Organization-Defined Values.

    One line per parameter: `<label>: <decided value>` from the ledger, or
    `<label>: [undecided]` when the ledger has no decision. Blank only when
    there are no parameters.
    """
    if not parameters:
        return ""
    lines = []
    for parameter in parameters:
        decision = decisions.get(parameter.key)
        value = decision.value if decision is not None and decision.decided else None

        if value is not None:
            lines.append(f"{parameter.label}: {value}")
        else:
            lines.append(f"{parameter.label}: [undecided]")
    return "\n".join(lines)


def resolve_responsible_roles(
    controls: list[Control],
    topics: list[Topic] | None = None,
    vacated: dict | None = None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Resolve Responsible Role for each control and enhancement from topics,
    through `coverage`'s own claim resolution (394, part 2).

    `vacated` is the declared vacated paragraphs, as `coverage` is given them:
    a paragraph a court vacated binds nobody, so `coverage` leaves it out and
    so does its owner here (measured on a 39-topic registry: without it, 16
    vacated HIPAA Privacy Rule paragraphs were the only rows whose owner
    differed from `coverage`'s).

    Returns (roles, contested) where:
    - roles maps requirement_id to the owner string (or "" if orphaned).
    - contested maps requirement_id to the list of claiming topic names.
      A contested cell names each distinct owner once, in claim order: two
      topics with one owner are still contested, and the run says so.
    """
    if not topics:
        return {}, {}
    from policyforge.topics.coverage import analyze_coverage

    report = analyze_coverage(topics, controls, vacated=vacated)
    owner_of = {t.name: t.owner for t in topics}
    roles: dict[str, str] = {}
    for req_id, topic_name in report.covered.items():
        roles[req_id] = owner_of.get(topic_name, "")
    for req_id, topic_names in report.contested.items():
        owners = dict.fromkeys(owner_of[t] for t in topic_names if owner_of.get(t))
        roles[req_id] = "; ".join(owners)
    return roles, report.contested


def scope_exclusions(
    controls: list[Control],
    topics: list[Topic] | None,
    excluded: dict[str, list[str]] | None,
    vacated: dict | None = None,
) -> dict[str, str]:
    """{control or enhancement id: the declared fact that excludes it} (980),
    as `coverage` reads it: `excluded` is the registry's `excluded_by_scope:`
    less its stale facts (`topics.build.declared_exclusions`), and an id it
    names, or an enhancement of one, is excluded only when no owned topic
    claims it, so an anchor an area carries (PE-17) stays in scope."""
    if not topics or not excluded:
        return {}
    from policyforge.topics.coverage import analyze_coverage

    report = analyze_coverage(topics, controls, vacated=vacated, excluded=excluded)
    return {i: fact for fact, ids in report.excluded_by_scope.items() for i in ids}


def _scope_cell(requirement_id: str, excluded: dict[str, str]) -> str:
    fact = excluded.get(requirement_id)
    return f"excluded by {fact}" if fact else IN_SCOPE


def scope_reason(fact: str, areas: list[str] | None = None) -> str:
    """The Implementation Description of a row `fact` excludes: the fact in
    the words `coverage` prints it in, and the areas it turns off (980)."""
    names = list(areas or [])
    if not names:
        return f"Excluded by the organization's scope: {fact}."
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    verb = "area is" if len(names) == 1 else "areas are"
    return f"Excluded by the organization's scope: {fact} (the {joined} {verb} off)."


def _flag_unsupported_na(worksheet, status: str, scope: str, last_row: int) -> None:
    """Fill an N/A whose Scope is in scope: an N/A a person sets is flagged,
    never refused (980, the 888 pattern: inform and record)."""
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill

    worksheet.conditional_formatting.add(
        f"{status}2:{status}{last_row}",
        FormulaRule(
            formula=[f'AND(${status}2="N/A",${scope}2="{IN_SCOPE}")'],
            fill=PatternFill("solid", fgColor=_UNSUPPORTED_NA_FILL, bgColor=_UNSUPPORTED_NA_FILL),
        ),
    )


def _na_in_scope(sheet: str, status: str, scope: str, last_row: int) -> str:
    """`COUNTIFS` of the rows of `sheet` whose status is N/A and whose Scope
    is in scope. The range runs to row 2 at least, so an empty sheet's range
    is its one data row, never the header."""
    last = max(last_row, 2)

    def column(letter: str) -> str:
        return f"'{sheet}'!${letter}$2:${letter}${last}"

    return f'COUNTIFS({column(status)},"N/A",{column(scope)},"{IN_SCOPE}")'


def _build_controls_sheet(
    worksheet,
    controls: list[Control],
    narratives: dict[str, str],
    crosswalk: dict[str, dict[str, list[str]]],
    frameworks: list[str],
    decisions: dict[str, Decision] | None = None,
    roles: dict[str, str] | None = None,
    excluded: dict[str, str] | None = None,
    areas: dict[str, list[str]] | None = None,
) -> None:
    decisions = decisions or {}
    roles = roles or {}
    excluded = excluded or {}
    areas = areas or {}
    headers = [
        "Control ID",
        "Control Name",
        "Family",
        "Baseline",
        "Control Description (NIST, verbatim)",
        "Enhancements",
        "Implementation Status",
        "Control Origination",
        "Responsible Role",
        "Implementation Description",
        "Review Status",
        "Related Controls",
        "Organization-Defined Values",
        "Scope",
    ] + [f"Maps to: {name.upper()}" for name in frameworks]

    worksheet.append(_text_row(worksheet, headers))
    _style_header(worksheet, 1, len(headers))

    for control in controls:
        mappings = crosswalk.get(control.control_id, {})
        odp_cell = _format_odp_values(
            _parameters_in(control.control_statement or "", control), decisions
        )
        fact = excluded.get(control.control_id)
        narrative = narratives.get(control.control_id, "")

        row = [
            control.control_id,
            control.title,
            control.family or "",
            control.baseline or "",
            control.control_statement,
            ", ".join(e.enhancement_id for e in control.enhancements),
            "N/A" if fact else "",
            "",
            roles.get(control.control_id, ""),
            scope_reason(fact, areas.get(fact)) if fact else narrative,
            REVIEW_STATUS[0] if narrative and not fact else "",
            ", ".join(control.related_controls),
            odp_cell,
            _scope_cell(control.control_id, excluded),
        ] + [", ".join(mappings.get(name, [])) for name in frameworks]
        worksheet.append(_text_row(worksheet, row))

    last_row = worksheet.max_row
    _set_widths(
        worksheet,
        {
            "A": 12,
            "B": 34,
            "C": 22,
            "D": 20,
            "E": _WRAP_WIDTH,
            "F": 26,
            "G": 22,
            "H": 30,
            "I": 22,
            "J": _WRAP_WIDTH,
            "K": 14,
            "L": 26,
            "M": _WRAP_WIDTH,
            "N": 30,
        },
    )
    _wrap(worksheet, ["E", "F", "J", "L", "M", "N"], 2, last_row)
    worksheet.freeze_panes = "C2"
    worksheet.auto_filter.ref = f"A1:{worksheet.cell(1, len(headers)).column_letter}{last_row}"

    if last_row > 1:
        _add_list_validation(worksheet, f"G2:G{last_row}", f"'{SHEET_REFERENCE}'!$A$2:$A$6")
        _add_list_validation(worksheet, f"H2:H{last_row}", f"'{SHEET_REFERENCE}'!$D$2:$D$8")
        _add_list_validation(worksheet, f"K2:K{last_row}", f"'{SHEET_REFERENCE}'!$F$2:$F$4")
        _flag_unsupported_na(worksheet, "G", "N", last_row)


def _build_enhancements_sheet(
    worksheet,
    controls: list[Control],
    decisions: dict[str, Decision] | None = None,
    roles: dict[str, str] | None = None,
    excluded: dict[str, str] | None = None,
    areas: dict[str, list[str]] | None = None,
) -> None:
    decisions = decisions or {}
    roles = roles or {}
    excluded = excluded or {}
    areas = areas or {}
    headers = [
        "Control ID",
        "Enhancement ID",
        "Enhancement Name",
        "Baseline",
        "Enhancement Description (NIST, verbatim)",
        "Implementation Status",
        "Control Origination",
        "Responsible Role",
        "Implementation Description",
        "Review Status",
        "Organization-Defined Values",
        "Scope",
    ]
    worksheet.append(_text_row(worksheet, headers))
    _style_header(worksheet, 1, len(headers))

    for control in controls:
        for enhancement in control.enhancements:
            odp_cell = _format_odp_values(
                _parameters_in(enhancement.description or "", control), decisions
            )
            fact = excluded.get(enhancement.enhancement_id)

            worksheet.append(
                _text_row(
                    worksheet,
                    [
                        control.control_id,
                        enhancement.enhancement_id,
                        enhancement.title,
                        enhancement.baseline or "",
                        enhancement.description,
                        "N/A" if fact else "",
                        "",
                        roles.get(enhancement.enhancement_id, ""),
                        scope_reason(fact, areas.get(fact)) if fact else "",
                        "",
                        odp_cell,
                        _scope_cell(enhancement.enhancement_id, excluded),
                    ],
                )
            )

    last_row = worksheet.max_row
    _set_widths(
        worksheet,
        {
            "A": 12,
            "B": 16,
            "C": 38,
            "D": 20,
            "E": _WRAP_WIDTH,
            "F": 22,
            "G": 30,
            "H": 22,
            "I": _WRAP_WIDTH,
            "J": 14,
            "K": _WRAP_WIDTH,
            "L": 30,
        },
    )
    _wrap(worksheet, ["E", "I", "K", "L"], 2, last_row)
    worksheet.freeze_panes = "C2"
    worksheet.auto_filter.ref = f"A1:L{last_row}"

    if last_row > 1:
        _add_list_validation(worksheet, f"F2:F{last_row}", f"'{SHEET_REFERENCE}'!$A$2:$A$6")
        _add_list_validation(worksheet, f"G2:G{last_row}", f"'{SHEET_REFERENCE}'!$D$2:$D$8")
        _add_list_validation(worksheet, f"J2:J{last_row}", f"'{SHEET_REFERENCE}'!$F$2:$F$4")
        _flag_unsupported_na(worksheet, "F", "L", last_row)


def _build_cis_sheet(worksheet, controls: list[Control]) -> None:
    """FedRAMP-style CIS matrix, derived by formula from the controls sheet."""
    _put(worksheet, "A1", "Control Implementation Summary")
    _put(
        worksheet,
        "B1",
        (
            "Derived from the Control Implementation sheet — do not edit; "
            "change status and origination there."
        ),
    )
    # Live, so an N/A a person sets later on an in-scope row is counted (980).
    enhancements = sum(len(c.enhancements) for c in controls)
    worksheet.append(
        [
            *_text_row(worksheet, ["N/A without a scope fact"]),
            _formula(
                worksheet,
                f"={_na_in_scope(SHEET_CONTROLS, 'G', 'N', len(controls) + 1)}"
                f"+{_na_in_scope(SHEET_ENHANCEMENTS, 'F', 'L', enhancements + 1)}",
            ),
        ]
    )

    headers = ["Control ID", *IMPLEMENTATION_STATUS, *CONTROL_ORIGINATION]
    worksheet.append(_text_row(worksheet, headers))
    header_row = worksheet.max_row
    _style_header(worksheet, header_row, len(headers))

    for index, control in enumerate(controls):
        source_row = index + 2  # Control Implementation data starts at row 2.
        row = _text_row(worksheet, [control.control_id])
        for status in IMPLEMENTATION_STATUS:
            row.append(
                _formula(worksheet, f'=IF(\'{SHEET_CONTROLS}\'!$G{source_row}="{status}","X","")')
            )
        for origination in CONTROL_ORIGINATION:
            row.append(
                _formula(
                    worksheet, f'=IF(\'{SHEET_CONTROLS}\'!$H{source_row}="{origination}","X","")'
                )
            )
        worksheet.append(row)

    last_row = worksheet.max_row
    _set_widths(worksheet, {"A": 12})
    for column in range(2, len(headers) + 1):
        letter = worksheet.cell(header_row, column).column_letter
        worksheet.column_dimensions[letter].width = 16
    worksheet.freeze_panes = f"B{header_row + 1}"
    if last_row > header_row:
        worksheet.auto_filter.ref = (
            f"A{header_row}:{worksheet.cell(header_row, len(headers)).column_letter}{last_row}"
        )


def build_ssp_workbook(
    controls: list[Control],
    *,
    system: SystemProfile,
    org: OrgContext,
    out_path: Path,
    crosswalk: dict[str, dict[str, list[str]]] | None = None,
    narratives: dict[str, str] | None = None,
    catalog_version: str = "Rev 5",
    generated: str = "",
    decisions: dict[str, Decision] | None = None,
    topics: list[Topic] | None = None,
    vacated: dict | None = None,
    excluded: dict[str, str] | None = None,
    excluded_areas: dict[str, list[str]] | None = None,
    generated_by: dict | None = None,
) -> SSPBuildResult:
    """Write the SSP workbook and return what went into it.

    `excluded` is `scope_exclusions`: {id: the declared fact that excludes
    it}. Each such row stays in its sheet, written N/A with the fact as its
    Implementation Description and in its Scope column, and `excluded_areas`
    (`topics.build.excluded_areas`) names the areas each fact turns off
    (980). None, or empty, writes every row in scope, as before.

    `generated_by` is the run's header (`reports._header`): given, it goes on
    the Reference sheet's last row with `cells_digest` of every other cell
    added, so `read_stamp` can tell the inputs it was made from and whether
    anyone has changed a cell since (984)."""
    from openpyxl import Workbook

    decisions = decisions or {}
    report = build_report(controls, decisions)
    roles, contested = resolve_responsible_roles(controls, topics, vacated)

    crosswalk = crosswalk or {}
    narratives = narratives or {}
    excluded = excluded or {}
    excluded_areas = excluded_areas or {}
    frameworks = _crosswalk_frameworks(controls, crosswalk)

    workbook = Workbook()
    system_sheet = workbook.active
    system_sheet.title = SHEET_SYSTEM
    _build_system_sheet(system_sheet, system, org)

    _build_controls_sheet(
        workbook.create_sheet(SHEET_CONTROLS),
        controls,
        narratives,
        crosswalk,
        frameworks,
        decisions=decisions,
        roles=roles,
        excluded=excluded,
        areas=excluded_areas,
    )
    _build_enhancements_sheet(
        workbook.create_sheet(SHEET_ENHANCEMENTS),
        controls,
        decisions=decisions,
        roles=roles,
        excluded=excluded,
        areas=excluded_areas,
    )
    _build_cis_sheet(workbook.create_sheet(SHEET_CIS), controls)
    _build_reference_sheet(workbook.create_sheet(SHEET_REFERENCE), catalog_version, generated)
    if generated_by is not None:
        reference = workbook[SHEET_REFERENCE]
        row = reference.max_row + 2
        header = {**generated_by, CELLS_SHA256: cells_digest(workbook)}
        _put(reference, f"A{row}", STAMP_LABEL)
        _put(reference, f"B{row}", json.dumps(header, sort_keys=True))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(out_path)

    in_sheets = {c.control_id for c in controls} | {
        e.enhancement_id for c in controls for e in c.enhancements
    }
    by_fact: dict[str, list[str]] = {}
    for requirement_id, fact in excluded.items():
        if requirement_id in in_sheets:
            by_fact.setdefault(fact, []).append(requirement_id)

    return SSPBuildResult(
        path=out_path,
        control_count=len(controls),
        enhancement_count=sum(len(c.enhancements) for c in controls),
        narrative_count=sum(1 for v in narratives.values() if v),
        decided_count=len(report.decided),
        undecided_count=len(report.undecided),
        contested=contested,
        excluded_by_scope=by_fact,
    )


def _stamp_row(worksheet) -> int | None:
    for row in worksheet.iter_rows(min_col=1, max_col=1):
        if row[0].value == STAMP_LABEL:
            return row[0].row
    return None


def cells_digest(workbook) -> str:
    """sha256 over the value of every cell of every sheet, each named by its
    sheet and coordinate, less the Reference sheet's stamp row. A value typed,
    changed or cleared changes it; formatting, validation, comments and a
    sheet's order do not. An empty string counts as an empty cell, as a
    spreadsheet saves one."""
    from policyforge.content.inputs import digest

    cells = []
    for worksheet in workbook.worksheets:
        skip = _stamp_row(worksheet) if worksheet.title == SHEET_REFERENCE else None
        for row in worksheet.iter_rows():
            for cell in row:
                if cell.row == skip or cell.value is None or cell.value == "":
                    continue
                cells.append(
                    [worksheet.title, cell.coordinate, type(cell.value).__name__, str(cell.value)]
                )
    return digest(sorted(cells))


def read_stamp(path: Path) -> tuple[dict, bool] | None:
    """(the workbook's `generated_by` header, whether a cell has changed since
    it was written), or None where the file is missing, isn't a workbook, or
    carries no header: each a workbook that is built again (984)."""
    import zipfile

    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = load_workbook(Path(path))
    except (OSError, zipfile.BadZipFile, InvalidFileException, KeyError, ValueError):
        return None
    if SHEET_REFERENCE not in workbook.sheetnames:
        return None
    reference = workbook[SHEET_REFERENCE]
    row = _stamp_row(reference)
    if row is None:
        return None
    try:
        header = json.loads(str(reference.cell(row=row, column=2).value))
    except ValueError:
        return None
    if not isinstance(header, dict) or not isinstance(header.get(CELLS_SHA256), str):
        return None
    return header, header[CELLS_SHA256] != cells_digest(workbook)
