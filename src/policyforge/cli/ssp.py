"""`ssp`: the System Security Plan spreadsheet, its narratives drafted with a model."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _content_dir,
    _echo_unapplied,
    _enforce_catalogs,
    _most_restrictive,
    _unanchored,
    _with_standard_class,
    budgeted,
    configured_baseline,
    controls_option,
    load_catalogs,
    load_config,
    max_cost_option,
    resolve_catalogs,
    say,
    spend_run,
)
from policyforge.org.context import load_org_profile
from policyforge.reports import generated_header


def _announce_narratives(
    plan: str | None, *, count: int, batch: bool, yes: bool, excluded: int = 0
) -> None:
    """What `ssp` says before its provider is built: the count, the plan, and
    the confirmation `--yes` skips. A function of its own, taking `yes`, so the
    walk `unattended_by` is checked by reads its guard (820). `excluded` is the
    controls a declared scope fact excludes, which are written N/A and not
    drafted (980)."""
    say(
        f"Drafting implementation narratives for {count} controls — "
        f"that is {count} requests to your configured LLM provider."
        + (f" {excluded} excluded by scope, not drafted." if excluded else "")
        + (" Submitted together as one batch, at half the price." if batch else "")
    )
    if plan:
        say(plan)
    if not yes:
        click.confirm("Continue?", abort=True)


def ssp_inputs(
    config: dict,
    controls_paths,
    *,
    parameters_path: Path,
    topics_path: Path,
    content_root: Path | None,
    baseline: str | None,
    system_name: str | None,
    narratives: bool,
) -> dict[str, str]:
    """What one `ssp` run reads, as `reports.report_inputs` records it (984):
    the config less `llm` and `budget`, each catalog, the overlays, the
    parameters ledger, the topic registry, and with narratives the content
    tree they are drafted from and the model that drafts them, by name.
    `baseline` is the one the run uses, the flag's or the config's;
    `system_name` is the flag as given, the config's being in the config's
    hash."""
    from policyforge.reports import report_inputs

    args = {"baseline": baseline, "system_name": system_name, "narratives": narratives}
    if narratives:
        args["model"] = str((config.get("llm") or {}).get("model") or "")
    return report_inputs(
        "ssp",
        config=config,
        catalogs=controls_paths,
        files={
            "parameters": parameters_path,
            "topics": topics_path,
            "content": content_root if narratives else None,
        },
        args=args,
    )


#: The key beside the header's own where the workbook records the `ssp`
#: arguments that built it, so `plan` builds it again the same way (984).
ARGV = "argv"


def ssp_argv(
    controls_paths,
    *,
    baseline: str | None,
    system_name: str | None,
    narratives: bool | None,
    parameters_path: Path,
    topics_path: Path,
    content_dir: Path | None,
    out: Path,
) -> list[str]:
    """The `ssp` arguments, as given, that build this workbook again: the
    options that change what it holds, and `--out`. Not `--batch`, `--yes`
    or `--max-cost`, which change how a run is paid for, not what it
    writes. `narratives` is the flag as given: None records neither, so the
    workbook follows `system.narratives` as `--baseline` left out follows
    `system.overall_categorization` (1019)."""
    argv = ["ssp"]
    for path in controls_paths:
        argv += ["--controls", Path(path).as_posix()]
    if baseline:
        argv += ["--baseline", baseline]
    if system_name:
        argv += ["--system-name", system_name]
    if narratives is not None:
        argv.append("--narratives" if narratives else "--no-narratives")
    argv += ["--parameters", Path(parameters_path).as_posix()]
    argv += ["--topics", Path(topics_path).as_posix()]
    if content_dir is not None:
        argv += ["--content-dir", Path(content_dir).as_posix()]
    return [*argv, "--out", Path(out).as_posix()]


def _declared_scope(config: dict, registry, scoped, vacated) -> tuple[dict, dict]:
    """({id: the declared fact that excludes it}, {fact: the areas it turns
    off}) for `scoped`, from the registry's `excluded_by_scope:` read as
    `coverage` reads it (980): the same reader, so a record that predates the
    key, or a fact the config no longer declares, excludes nothing, and the
    run says so in `coverage`'s words. No registry, no exclusions."""
    if registry is None or not registry.topics:
        return {}, {}
    from policyforge.ssp.workbook import scope_exclusions
    from policyforge.topics.build import declared_exclusions, excluded_areas
    from policyforge.topics.scope_facts import ScopeFactError, load_scope_facts

    try:
        facts = load_scope_facts(config)
    except ScopeFactError as exc:
        raise click.UsageError(str(exc)) from exc
    record, predates, stale = declared_exclusions(registry.excluded_by_scope, facts)
    if predates:
        say(
            "This registry predates scope exclusions, so nothing a declared fact leaves out "
            "is written N/A: delete it and run `policyforge init` again to have them named."
        )
    for recorded, now in stale.items():
        declared = f"says `{now}`" if now else f"no longer declares `{recorded.split(':')[0]}`"
        say(
            f"This registry was rendered with `{recorded}` and config/config.yaml {declared}, "
            "so what that fact left out is written in scope: delete config/topics.yaml and run "
            "`policyforge init` again."
        )
    return scope_exclusions(scoped, registry.topics, record, vacated), excluded_areas(facts)


#: The key under `system:` that says whether `ssp` drafts narratives when
#: neither `--narratives` nor `--no-narratives` is given (1019). `plan` reads
#: it through `narratives_on` as `ssp` does, so the command and the plan agree.
NARRATIVES_KEY = "narratives"

NARRATIVES_NEED_A_BASELINE = (
    "Drafting narratives requires a baseline: set `system.overall_categorization` in "
    "config or pass --baseline."
)


def declared_narratives(config: dict) -> bool | None:
    """`system.narratives` as declared: True, False, or None where it is not."""
    system = config.get("system")
    value = system.get(NARRATIVES_KEY) if isinstance(system, dict) else None
    if value is None:
        return None
    if not isinstance(value, bool):
        raise click.UsageError(f"system.narratives is {value!r}, and it is true or false.")
    return value


def narratives_on(config: dict, given: bool | None) -> bool:
    """Whether a run drafts narratives: the flag as given, else
    `system.narratives`, else on, as `ssp` always has. The key is read even
    under a flag, so a value that is not true or false refuses either way."""
    declared = declared_narratives(config)
    if given is not None:
        return given
    return True if declared is None else declared


def default_out(system_name: str | None) -> Path:
    """Where `ssp` writes a workbook given no `--out`: `output/ssp/<system-slug>-ssp.xlsx`."""
    slug = re.sub(r"[^a-z0-9]+", "-", (system_name or "system").lower()).strip("-")
    return Path("output/ssp") / f"{slug}-ssp.xlsx"


def _org_and_system(config: dict, system_name: str | None):
    """The organization and the system an SSP is about, from config, with
    `--system-name` over `system.name`. A key under `system:` that names no
    plan element refuses; `system.narratives` is the run's, not the system's."""
    from dataclasses import fields as dataclasses_fields

    from policyforge.generate.policy_writer import OrgContext
    from policyforge.ssp.narrative import SystemProfile

    org_cfg = config.get("org", {})
    profile = load_org_profile(config)
    org = OrgContext(
        name=org_cfg.get("name", ""),
        industry=org_cfg.get("industry", ""),
        vendors=profile.unkeyed_vendors,
        profile=profile,
    )
    if profile.unknown:
        say(
            "WARNING: config names roles this version does not know: "
            + ", ".join(profile.unknown)
            + " — run `policyforge roles` for the list. They were ignored."
        )
    system_cfg = dict(config.get("system", {}) or {})
    system_cfg.pop(NARRATIVES_KEY, None)
    if system_name:
        system_cfg["name"] = system_name
    known = {f.name for f in dataclasses_fields(SystemProfile)}
    unknown = sorted(set(system_cfg) - known)
    if unknown:
        raise click.UsageError(
            f"Unknown key(s) under `system:` in config.yaml: {', '.join(unknown)}. "
            f"Supported: {', '.join(sorted([*known, NARRATIVES_KEY]))}."
        )
    return org, SystemProfile(**system_cfg)


def _registry_of(topics_path: Path):
    """The topic registry Responsible Role is filled from, or None, said once."""
    if not topics_path.exists():
        say(f"Topic registry not found ({topics_path}) — Responsible Role left blank.")
        return None
    from policyforge.topics.registry import load_registry

    return load_registry(topics_path)


def _anchorable(all_controls) -> list:
    """The controls of the catalogs a topic may anchor (the B-site, not the
    crosswalk anchor); none refuses."""
    from policyforge.mapping.crosswalk import (
        CROSSWALKED_ANCHORS,
        TOPIC_ANCHORS,
        measured_by_ownership,
    )

    nist_controls = [c for c in all_controls if measured_by_ownership(c.framework)]
    if not nist_controls:
        owned_by_anchoring = ", ".join(sorted(TOPIC_ANCHORS - CROSSWALKED_ANCHORS))
        raise click.UsageError(
            "None of the --controls files contain a catalog a topic can anchor. "
            f"Topics anchor identifiers from: {owned_by_anchoring}. "
            "Populate one first -- `policyforge etl-oscal` for 800-53."
        )
    return nist_controls


@dataclass
class _Drafting:
    """The controls a run writes and the ones it drafts narratives for."""

    scoped: list
    vacated: object
    excluded: dict
    areas: dict
    #: The controls a narrative is drafted for: in the baseline, not excluded.
    drafting: list
    #: The same, with the ledger's decided parameter values put in.
    narrative_controls: list


def _drafting(config: dict, registry, nist_controls, baseline: str | None, decisions) -> _Drafting:
    from policyforge.frameworks.registry import config_or_defaults
    from policyforge.frameworks.vacated import declared_vacated
    from policyforge.parameters.ledger import apply_to_controls
    from policyforge.ssp.workbook import select_for_baseline

    scoped = select_for_baseline(nist_controls, baseline) if baseline else nist_controls
    if not scoped:
        raise click.UsageError(
            f"No controls matched the {baseline!r} baseline. Was the catalog loaded with "
            "baseline profiles (see `policyforge etl-oscal`)?"
        )
    # The vacated paragraphs `coverage` is given, so Responsible Role
    # resolves as `coverage` does (394, part 2), and so does the scope.
    vacated = declared_vacated(config_or_defaults("vacated paragraphs were read"))
    # A control a declared scope fact excludes is written N/A, naming the
    # fact, and is neither planned nor drafted (980).
    excluded, areas = _declared_scope(config, registry, scoped, vacated)
    drafting = [c for c in scoped if c.control_id not in excluded]
    narrative_controls = drafting
    if decisions:
        applied = apply_to_controls(scoped, decisions)
        narrative_controls = [c for c in applied[0] if c.control_id not in excluded]
        _echo_unapplied(applied)
    return _Drafting(scoped, vacated, excluded, areas, drafting, narrative_controls)


def _narrative_sources(content_root: Path, drafting) -> dict:
    """{control id: the Standard and Procedure sections that cite it}, as the
    traceability matrix reads them (624): each narrative's documents."""
    from policyforge.content.matrix import citing_controls, unplaced_controls
    from policyforge.content.tree import load_content_tree
    from policyforge.ssp.narrative import NO_DOCUMENT

    documents, problems = load_content_tree(content_root)
    # A document that doesn't parse cites nothing here, so its controls
    # would read as having no implementing document: name it first.
    for path, reason in problems:
        say(f"Could not read {path}: {reason}")
    left_out: list = []
    citing = citing_controls(documents, left_out=left_out)
    # A section the citation can't be placed in is not drafted from (1081).
    for line in left_out:
        say(f"Not drafted from: {line}.")
    sources = {c.control_id: citing.get(c.control_id, []) for c in drafting}
    sourced = sum(1 for found in sources.values() if found)
    unread = (
        f" {len(problems)} document(s) could not be read (above), so nothing they cite is counted."
        if problems
        else ""
    )
    # Cited, but not where a text can be given: said, as an unread document is.
    unplaced = unplaced_controls(left_out)
    only_there = sum(1 for rid, found in sources.items() if not found and rid in unplaced)
    not_placed = (
        f" {len(left_out)} cited Procedure section(s) are not drafted from (above), so "
        f"{only_there} control(s) cited only there are drafted from the control text, "
        f"marked {NO_DOCUMENT}, too."
        if left_out
        else ""
    )
    say(
        f"Implementing documents in {content_root}: {sourced} of {len(drafting)} controls "
        "are cited by a Standard or Procedure section, and their narratives are drafted "
        "from those sections; the rest are drafted from the control text, marked "
        f"{NO_DOCUMENT}.{unread}{not_placed}"
    )
    return sources


def narrative_input_tokens(narrative_controls, org, system, sources: dict) -> int:
    """The prompt tokens of the narratives' requests, one per control, each
    its own prompt with the system prompt (`spend.input_tokens_of`)."""
    from policyforge.llm import spend
    from policyforge.ssp.narrative import _SYSTEM_PROMPT, _narrative_prompt

    return sum(
        spend.input_tokens_of(
            _SYSTEM_PROMPT, *_narrative_prompt(c, org, system, sources[c.control_id])
        )
        for c in narrative_controls
    )


def narrative_estimate(
    config: dict,
    controls_paths,
    *,
    baseline: str | None,
    parameters_path: Path,
    topics_path: Path,
    content_root: Path,
    system_name: str | None,
) -> tuple[int, int]:
    """(requests, prompt tokens): what `ssp` with narratives hands its spend
    plan before it asks to continue, from the same steps in the same order
    (1019), so `plan` prices the step by `ssp`'s own figure. `controls_paths`
    are resolved and `baseline` is the run's. No provider is built and
    nothing leaves the machine; a refusal `ssp` would make is raised as it
    would raise it."""
    from policyforge.parameters.ledger import load_ledger

    org, system = _org_and_system(config, system_name)
    decisions = load_ledger(parameters_path)
    registry = _registry_of(topics_path)
    nist_controls = _anchorable(load_catalogs(controls_paths, whole=True))
    if baseline is None:
        raise click.UsageError(NARRATIVES_NEED_A_BASELINE)
    scope = _drafting(config, registry, nist_controls, baseline, decisions)
    sources = _narrative_sources(content_root, scope.drafting)
    return len(scope.drafting), narrative_input_tokens(
        scope.narrative_controls, org, system, sources
    )


@declares(calls_model=True, writes=("output",), interactive=True, unattended_by=("--yes",))
@cli.command("ssp")
@controls_option(
    "Path to a controls.json. Repeatable - pass the NIST 800-53 file plus any "
    "other framework whose mappings you want shown as crosswalk columns."
)
@click.option(
    "--baseline",
    type=click.Choice(["low", "moderate", "high"], case_sensitive=False),
    default=None,
    help="Limit the plan to one NIST baseline. Controls and enhancements are "
    "selected independently, matching NIST's own profiles. "
    "Default: system.overall_categorization in config.",
)
@click.option(
    "--system-name", default=None, help="System name (overrides config.yaml's system.name)."
)
@click.option(
    "--narratives/--no-narratives",
    default=None,
    help="Draft implementation descriptions with the configured LLM (one request per "
    "control). --no-narratives builds the workbook with those cells left empty. "
    "Default: system.narratives in config, else on.",
)
@click.option(
    "--parameters",
    "parameters_path",
    default=Path("config/parameters.yaml"),
    type=click.Path(path_type=Path),
    help="Path to an organization parameters ledger (YAML). A missing file is "
    "fine - undecided parameters stay as [Assignment: ...] placeholders.",
)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Path to an organization topic registry (YAML) to fill Responsible Role from.",
)
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Your Standards and Procedures, so each narrative is drafted from the sections "
    "that cite its control. Defaults to `zardoz.content_dir`, else docs/.",
)
@click.option(
    "--batch",
    is_flag=True,
    help="Submit the narratives as one batch, at half the price, instead of one "
    "request at a time. The run then waits for the queue rather than for the "
    "model, so use it when nobody is watching. Anthropic provider only.",
)
@click.option(
    "--yes", is_flag=True, help="Skip the confirmation prompt before making LLM requests."
)
@click.option(
    "--out",
    default=None,
    type=click.Path(path_type=Path),
    help="Where to write the workbook (default: output/ssp/<system-slug>-ssp.xlsx).",
)
@max_cost_option
def ssp_cmd(
    controls_paths,
    baseline: str | None,
    system_name: str | None,
    narratives: bool | None,
    parameters_path: Path,
    topics_path: Path,
    content_dir: Path | None,
    batch: bool,
    yes: bool,
    out: Path | None,
    max_cost: float | None,
):
    """Build a NIST 800-53 System Security Plan as a spreadsheet workbook.

    Writes .xlsx - an open ISO standard that LibreOffice Calc opens and edits
    natively, so no Excel license is needed. Control text is copied verbatim
    from the catalog; only the implementation narratives are LLM-drafted, each
    from the Standard and Procedure sections that cite its control, and those
    are marked as drafts requiring review. See ssp/workbook.py.
    """
    import datetime

    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.ssp.narrative import draft_implementation_narrative
    from policyforge.ssp.workbook import build_ssp_workbook

    config = budgeted(load_config(), max_cost)
    # As given, for the workbook's record of how to build it again (984).
    given = {
        "controls_paths": tuple(controls_paths),
        "baseline": baseline,
        "narratives": narratives,
    }
    narratives = narratives_on(config, narratives)
    org, system = _org_and_system(config, system_name)

    # Decided parameter values go in before synthesis and drafting, not after.
    # Load the parameters ledger before anything is written; duplicate keys
    # raise LedgerError immediately.
    from policyforge.parameters.ledger import load_ledger

    decisions = load_ledger(parameters_path)

    # Topic registry for Responsible Role resolution.
    # A missing registry file leaves Responsible Role blank and says so once;
    # it does not fail the build.
    registry = _registry_of(topics_path)
    topics = registry.topics if registry is not None else []

    # Checked before the catalogs are read, like `synthesize`. This path was
    # missed on the grounds that it works from synthesis output, which is
    # simply wrong: `ssp` takes `--controls` and drafts one narrative per
    # control from the control text itself. It is also the highest-volume
    # model path in the project, so an unguarded run against a licensed
    # GovRAMP or HITRUST catalog would send several hundred requests of it
    # rather than one.
    controls_paths = resolve_catalogs(controls_paths)
    content_class = None
    content_reason = ""
    if narratives:
        classified = _enforce_catalogs(
            controls_paths,
            config,
            hint=("Or pass --no-narratives, which builds the workbook with no model calls at all."),
        )
        content_class = _most_restrictive(classified)
        content_reason = _unanchored(classified, controls_paths)

    # Whole (982): the workbook's coverage classifies each level itself. Its
    # Maps-to columns are the processing view's crosswalk (982/15052): a
    # statement the declared scope does not process is listed in none.
    from policyforge.frameworks.levels import ScopingError, level_scopes, processing_view

    all_controls = load_catalogs(controls_paths, whole=True)
    try:
        crosswalk = build_crosswalk(processing_view(all_controls, level_scopes(config)))
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc

    # B-site: which catalogs a topic may anchor. Not the crosswalk anchor.
    nist_controls = _anchorable(all_controls)

    baseline = (baseline.lower() if baseline else None) or configured_baseline(config)
    # Hashed before the narratives read the content tree (984).
    inputs = ssp_inputs(
        config,
        controls_paths,
        parameters_path=parameters_path,
        topics_path=topics_path,
        content_root=_content_dir(content_dir) if narratives else None,
        baseline=baseline,
        system_name=system_name,
        narratives=narratives,
    )
    if baseline is None and narratives:
        raise click.UsageError(NARRATIVES_NEED_A_BASELINE)

    scope = _drafting(config, registry, nist_controls, baseline, decisions)
    scoped, vacated, excluded, areas = scope.scoped, scope.vacated, scope.excluded, scope.areas
    drafting, narrative_controls = scope.drafting, scope.narrative_controls
    skipped = len(scoped) - len(drafting)

    drafted = {}
    if narratives:
        from policyforge.llm import boundary
        from policyforge.ssp.narrative import NARRATIVE_TOKENS

        # Each narrative is drafted from the Standard and Procedure sections
        # that cite its control, as the traceability matrix reads them (624).
        content_root = _content_dir(content_dir)
        sources = _narrative_sources(content_root, drafting)

        # A narrative's request carries its documents' text, so their class
        # counts as the catalogs' does, read as a Procedure's Standard is.
        ranks = boundary.CONTENT_CLASSES.index
        floor = boundary.ContentClassification(boundary.CONTENT_CLASSES[0], "")
        read_classes: dict[str, boundary.ContentClassification] = {}

        def sent_class(found) -> boundary.ContentClassification:
            content = boundary.ContentClassification(content_class, content_reason)
            for source in found:
                if source.path not in read_classes:
                    full = content_root / source.path
                    try:
                        text = full.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        text = ""
                    read_classes[source.path] = _with_standard_class(
                        floor, full, text, config, role="a document the narrative is drafted from"
                    )
                held = ranks(content.klass) if content.klass else -1
                if ranks(read_classes[source.path].klass) > held:
                    content = read_classes[source.path]
            return content

        from policyforge.llm import ledger

        # Planned against a spend ceiling before anyone is asked to continue
        # (#125): one request per control, each priced at its own prompt and
        # at the narrative token limit. `plan` prices the step by the same
        # figure, from `narrative_estimate` (1019).
        with spend_run(  # #379
            config,
            calls=len(drafting),
            input_tokens=narrative_input_tokens(narrative_controls, org, system, sources),
            max_tokens=NARRATIVE_TOKENS,
            planned=len(drafting),
            announce=lambda plan: _announce_narratives(
                plan, count=len(drafting), batch=batch, yes=yes, excluded=skipped
            ),
        ) as provider:
            if batch:
                from policyforge.llm.batch import BatchError
                from policyforge.ssp.narrative import draft_narratives

                say(
                    "A batch is queued rather than answered, so this waits for the queue "
                    "rather than for the model. Nothing is written until it ends."
                )
                # The scope names the run; each narrative inside it is recorded
                # against its own control id by the ledger's batch path, so the
                # per-control attribution survives the submission. One scope, so
                # its class is the most guarded of every narrative's.
                batch_class = sent_class([s for found in sources.values() for s in found])
                with ledger.about(
                    f"ssp/{system.name or 'system'}",
                    site="ssp",
                    content_class=batch_class.klass,
                    content_reason=batch_class.reason,
                ):
                    try:
                        drafted = draft_narratives(
                            narrative_controls, org, system, provider, batch=True, sources=sources
                        )
                    except BatchError as exc:
                        raise click.ClickException(str(exc)) from exc
            else:
                # One run block around the loop: a spend ceiling is a total over
                # the run, and this is where several hundred requests are made (#125).
                with click.progressbar(
                    narrative_controls,
                    label="Drafting narratives",
                    item_show_func=lambda c: c.control_id if c else "",
                ) as bar:
                    for control in bar:
                        # One scope per control, not one for the run: this is the
                        # highest-volume path in the project, and "which controls
                        # did that model write narratives for" is the question
                        # somebody asks about a baseline of several hundred.
                        found = sources.get(control.control_id, [])
                        sent = sent_class(found)
                        with ledger.about(
                            control.control_id,
                            site="ssp",
                            content_class=sent.klass,
                            content_reason=sent.reason,
                        ):
                            drafted[control.control_id] = draft_implementation_narrative(
                                control, org, system, provider, found
                            )
        if batch:
            # After the run's summary, as before (820).
            missing = [c.control_id for c in drafting if c.control_id not in drafted]
            if missing:
                say(
                    f"WARNING: {len(missing)} control(s) came back with no narrative: "
                    + ", ".join(missing[:5])
                    + ("..." if len(missing) > 5 else "")
                )

    out_path = out or default_out(system.name)
    catalog_version = nist_controls[0].framework_version or "Rev 5"

    result = build_ssp_workbook(
        scoped,
        system=system,
        org=org,
        out_path=out_path,
        crosswalk=crosswalk,
        narratives=drafted,
        catalog_version=catalog_version,
        generated=datetime.date.today().isoformat(),
        decisions=decisions,
        topics=topics,
        vacated=vacated,
        excluded=excluded,
        excluded_areas=areas,
        generated_by={
            **generated_header("ssp", inputs),
            ARGV: ssp_argv(
                given["controls_paths"],
                baseline=given["baseline"],
                system_name=system_name,
                narratives=given["narratives"],
                parameters_path=parameters_path,
                topics_path=topics_path,
                content_dir=content_dir,
                out=out_path,
            ),
        },
    )

    say(
        f"Wrote SSP workbook -> {result.path}\n"
        f"  {result.control_count} controls, {result.enhancement_count} enhancements"
        + (f", {result.narrative_count} drafted narratives" if narratives else "")
        + f" ({result.decided_count} decided, {result.undecided_count} undecided parameters)"
    )
    for fact, ids in sorted(result.excluded_by_scope.items()):
        say(f"  {len(ids)} rows N/A, excluded by the organization's scope: {fact}")
    if result.contested:
        say("")
        say("Contested — more than one topic claims these")
        say("-" * 60)
        for req_id, topic_names in sorted(result.contested.items()):
            say(f"  {req_id:<12} {' | '.join(topic_names)}")
    if result.narrative_count:
        say(
            "  Narratives are machine-drafted scaffolds marked "
            "'[DRAFT — REVIEW REQUIRED]' — review them before relying on this plan."
        )
