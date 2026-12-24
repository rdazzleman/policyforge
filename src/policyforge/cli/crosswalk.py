"""An organization's own crosswalk: seed it, check it, propose and review changes."""

from __future__ import annotations

import re
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    budgeted,
    controls_option,
    get_provider,
    load_config_or_empty,
    max_cost_option,
    resolve_catalogs,
    say,
    spend_run,
)


def _published_catalogs(paths, *, whole: bool = False) -> list:
    """The catalogs as published, with no overlay applied.

    Seeding and checking compare an overlay against what the catalog itself
    says, so they must not read through the overlay they are about.

    As the engine processes them (`frameworks.levels.processing_view`, 982):
    `seed` and `propose` target only the statements the declared scope
    counts. `whole=True` keeps every statement, for `check` and `review`,
    which read rows on every statement an overlay holds: a row on a
    reference statement is kept, and `review` marks it reference.
    """
    from policyforge.ingest.schema import load_controls

    controls: list = []
    for path in paths:
        controls.extend(load_controls(path))
    if whole:
        return controls
    from policyforge.frameworks.levels import ScopingError, config_scopes, processing_view

    try:
        return processing_view(controls, config_scopes())
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc


def _refuse_bundled_destination(path: Path) -> None:
    """An overlay may hold an organization's decisions and, from a licensed
    catalog, its digests; neither belongs in this project's bundled public
    catalogs, which are committed and pushed. The same test `etl-*` uses."""
    from policyforge.cli.etl import _lands_in_bundled_catalogs, _names_a_bundled_catalog_directory

    if _names_a_bundled_catalog_directory(path) or _lands_in_bundled_catalogs(path):
        raise click.ClickException(
            f"{path} is inside data/frameworks/, this project's bundled public content. "
            "Keep overlays in config/crosswalks/."
        )


def _write(path: Path, text: str) -> None:
    from policyforge.textfile import write_text_lf

    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, text)


def _seed_effect(out: Path, before: dict[str, str], after: dict[str, str], replaced: bool) -> str:
    """What this write did to the next `build`, from `build`'s digests of the
    directory before and after it, and the read that stops `build` (708). Worked out
    rather than assumed: `--out` can write where `build` doesn't read or beside
    another overlay for the framework, and `--force` can write what was already
    there. `replaced` is a file that held something else, wherever it was: `build`'s
    digests can't see one outside its directory.

    Not `build`'s plan: that compares the directory with what `map` last recorded,
    beside a crosswalk whose path a seed isn't told, and catalogs move it too. So a
    seed that changes nothing can still be followed by a `map` run, from an earlier
    change, and that is why the lines say "this seed" and "unless". The issue's
    sentence, for a new file, is the one place that doesn't hedge: delete a built
    overlay by hand and seed it back, and it says `map` re-runs where the plan skips.

    Says nothing of an overlay whose framework reads like a misspelling of a loaded
    catalog's and lists its ids: `build` stops on that, but only with that catalog
    among the ones it is passed, which a seed doesn't know."""
    from policyforge.crosswalk.overlay import OverlayError, load_overlays, overlay_files

    try:
        load_overlays()
    except OverlayError as exc:
        effect = f"the next `build` will stop: {exc}"
    except UnicodeDecodeError:
        effect = "the next `build` will stop: an overlay in config/crosswalks/ isn't UTF-8."
    else:
        if after != before:
            if not replaced:
                return (
                    "The published pairs are unchanged; the overlay is a new input, so the next "
                    "`build` re-runs `map` once."
                )
            effect = "the next `build` re-runs `map` unless this is what it last read."
        elif out.resolve() in {path.resolve() for path in overlay_files()}:
            return (
                "The overlay already held exactly this, so this seed gives the next `build` "
                "nothing new to read."
            )
        else:
            effect = (
                "`build` reads overlays only from .yaml and .yml files directly in "
                "config/crosswalks/, so it won't read this file."
            )
    if replaced:
        return f"The file it replaced is gone, with any decisions it held; {effect}"
    return effect[0].upper() + effect[1:]


def _framework_slug(framework: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", framework.lower()).strip("-")


_controls_option = controls_option(
    "A controls.json. Repeatable; pass the 800-53 catalog and the mapped framework's.",
)


def _resolve_controls(controls_paths, config: dict | None = None) -> list[Path]:
    """`resolve_catalogs`, naming `init` when nothing names a catalog (625).

    Only then: a `program.catalogs` that names one this project lacks, or
    is malformed, keeps `resolve_catalogs`' own reason, which names it.
    """
    config = load_config_or_empty() if config is None else config
    profile = config.get("program")
    if not controls_paths and profile is None:
        raise click.UsageError(
            "No catalogs named. Run `policyforge init` to scope the program, or set "
            "`program.catalogs` in config/config.yaml, or pass --controls."
        )
    return resolve_catalogs(controls_paths, config=config)


def _default_framework(controls) -> str:
    """The framework to map, when `--framework` is not given (625)."""
    from policyforge.crosswalk.overlay import (
        _declared_frameworks,
        _refusal_reason,
        published_pairs,
    )
    from policyforge.mapping.crosswalk import _is_nist

    declared = _declared_frameworks(controls)
    mapped = [
        fw
        for fw in declared
        if not _is_nist(fw)
        and _refusal_reason(fw) is None
        and any(published_pairs(controls, fw).values())
    ]
    if len(mapped) == 1:
        return mapped[0]
    if len(mapped) > 1:
        raise click.UsageError(
            f"More than one mapped catalog in scope ({', '.join(sorted(mapped))}). "
            "Pass --framework to choose one."
        )
    if declared:
        listed = ", ".join(f"{name!r}" for name in declared)
        detail = f"The catalogs you loaded declare: {listed}."
    else:
        detail = "No catalogs were loaded."
    raise click.UsageError(
        f"No mapped catalog in scope. Run `policyforge init` to scope a mapped framework, "
        f"or pass --framework. {detail}"
    )


@cli.group("crosswalk")
def crosswalk_group():
    """Your organization's reviewed mapping of a framework onto 800-53.

    Published crosswalks are pairs with no stated relationship or reasoning.
    An overlay in config/crosswalks/ records which pairs your organization
    accepts, rejects or has added, and only accepted pairs reach `map`,
    `synthesize`, `coverage`, `bundle` and Zardoz.
    """


@declares(calls_model=False, writes=("config",))
@crosswalk_group.command("seed")
@click.option(
    "--framework",
    default=None,
    help="The framework to map, as its catalog names it.",
)
@_controls_option
@click.option(
    "--out",
    type=click.Path(path_type=Path),
    default=None,
    help="Where to write the overlay (default: config/crosswalks/<framework>.yaml). "
    "`build` reads only .yaml and .yml files directly in that directory.",
)
@click.option("--force", is_flag=True, help="Overwrite an existing overlay.")
def crosswalk_seed(framework: str | None, controls_paths, out: Path | None, force: bool):
    """Write an overlay holding the published mapping, every pair accepted.

    The published pairs are unchanged; the overlay is a new input, so the next
    `build` re-runs `map` once. It is the file you then review: reject a pair by
    changing its status, add one with a new row, and record why.

    Written outside config/crosswalks/, or over the same content, this seed gives
    `build` nothing new to read, and the line it prints says that instead, though
    an earlier change can still run `map`. Written over
    a file holding something else, the line says that file is gone with any
    decisions it held. If the overlays there can't all be read, a second one for
    the framework among them, the line says the next `build` will stop.
    """
    controls_paths = _resolve_controls(controls_paths)
    controls = _published_catalogs(controls_paths)
    framework = framework or _default_framework(controls)
    from policyforge.crosswalk.overlay import (
        DEFAULT_OVERLAY_DIR,
        OverlayError,
        dump_overlay,
        overlay_digests,
        seed_overlay,
    )
    from policyforge.ingest.provenance import content_digest

    out = out or DEFAULT_OVERLAY_DIR / f"{_framework_slug(framework)}.yaml"
    _refuse_bundled_destination(out)
    if out.exists() and not force:
        raise click.ClickException(
            f"{out} already exists, and it may hold decisions somebody made. "
            "Pass --force to replace it with the published mapping."
        )
    try:
        overlay = seed_overlay(controls, framework)
    except OverlayError as exc:
        raise click.ClickException(str(exc)) from exc

    text = dump_overlay(overlay)
    before = overlay_digests()
    replaced = out.is_file() and content_digest(out.read_bytes()) != content_digest(text.encode())
    _write(out, text)
    pairs = sum(len(rows) for rows in overlay.requirements.values())
    unmapped = sum(1 for rows in overlay.requirements.values() if not rows)
    say(
        f"Wrote {len(overlay.requirements)} {framework} requirements ({pairs} published "
        f"pairs, {unmapped} with none) -> {out}"
    )
    say(_seed_effect(out, before, overlay_digests(), replaced))


@declares(calls_model=False, writes=("nothing",))
@crosswalk_group.command("check")
@_controls_option
@click.option(
    "--overlays",
    "overlay_dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Directory of overlays (default: config/crosswalks).",
)
@click.option(
    "--topics",
    "topics_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Topic registry whose direct anchors are checked against the overlays "
    "(default: config/topics.yaml, skipped if it isn't there).",
)
@click.option("--strict", is_flag=True, help="Exit non-zero when anything needs attention.")
def crosswalk_check(
    controls_paths, overlay_dir: Path | None, topics_path: Path | None, strict: bool
):
    """Report what in each overlay no longer matches the catalogs, and any
    requirement a topic anchors directly that an overlay already reaches."""
    from policyforge.crosswalk.overlay import (
        DEFAULT_OVERLAY_DIR,
        OverlayError,
        check_overlay,
        load_overlays,
    )
    from policyforge.ingest.nist_r4_successors import note, successors
    from policyforge.mapping.crosswalk import NIST_ANCHOR
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, load_registry

    topics = []
    registry_path = topics_path or DEFAULT_TOPICS_PATH
    if topics_path is not None or registry_path.exists():
        # A registry that is there and doesn't parse refuses in one line (755),
        # through the group's handler, before the catalogs' line prints:
        # checking the overlays without it would report a project clean of
        # direct anchors nobody looked for.
        try:
            topics = load_registry(registry_path, require_owner=False).topics
        except FileNotFoundError as exc:
            raise click.ClickException(str(exc)) from exc
    controls_paths = _resolve_controls(controls_paths)
    try:
        overlays = load_overlays(overlay_dir or DEFAULT_OVERLAY_DIR)
    except OverlayError as exc:
        raise click.ClickException(str(exc)) from exc
    if not overlays:
        say(
            f"No overlays in {overlay_dir or DEFAULT_OVERLAY_DIR}. Every framework uses its "
            "published mapping. Start one with `policyforge crosswalk seed`."
        )
        return

    controls = _published_catalogs(controls_paths, whole=True)
    attention = False
    for overlay in overlays:
        check = check_overlay(overlay, controls)
        say(f"{overlay.path}: {overlay.framework}")
        say(f"  {len(overlay.requirements)} requirements, {check.proposed} pair(s) needing review")
        for rid in check.unknown_requirements:
            say(f"  unknown requirement: {rid} - not in the loaded {overlay.framework} catalog")
        if check.through_successors:
            say(
                f"  {check.through_successors} pair(s) name a Rev 4 id Rev 5 dropped, read "
                "through NIST's Rev 5 successors for it (source-untyped)"
            )
        for rid, control in check.unknown_controls:
            if overlay.anchor != NIST_ANCHOR:
                why = "not in the loaded catalogs"
            elif successors(control) == ():
                said = note(control)
                why = "withdrawn from Rev 5, and NIST names no Rev 5 control for it" + (
                    f" (NIST: {said})" if said else ""
                )
            else:
                why = "not in the loaded catalogs, nor in NIST's Rev 4 successor tables"
            say(f"  unknown control: {rid} -> {control} - {why}")
        for rid, control in check.unreviewed_published:
            say(
                f"  unreviewed: {rid} -> {control} is published but the overlay neither "
                "accepts nor rejects it"
            )
        # 934: an accepted row already reaches the requirement, so a direct
        # anchor on it is a second route, and the two would count it twice.
        overlaid = _direct_anchors_overlaid(overlay, topics)
        for topic, rid, controls in overlaid:
            say(
                f"  direct anchor: {topic} anchors {rid}, which an accepted row already "
                f"maps to {', '.join(controls)}; anchor the control, or reject the row"
            )
        if check.is_clean and not overlaid:
            say("  matches the catalogs")
        attention = attention or not check.is_clean or bool(overlaid)
    if strict and attention:
        raise SystemExit(1)


def _direct_anchors_overlaid(overlay, topics) -> list[tuple[str, str, list[str]]]:
    """(topic, requirement id, its accepted controls) for each requirement a
    topic anchors directly that `overlay` also maps by an accepted row (934,
    product's ruling): the overlay already reaches it, so the direct anchor
    is a second route to one requirement. Only for a catalog topics may
    anchor beside its crosswalk (`CROSSWALKED_ANCHORS`); empty otherwise."""
    from policyforge.mapping.crosswalk import CROSSWALKED_ANCHORS, normalize_framework

    if normalize_framework(overlay.framework) not in CROSSWALKED_ANCHORS:
        return []
    found = []
    for topic in topics:
        for anchor in topic.nist_controls:
            controls = [row.control for row in overlay.accepted(anchor)]
            if controls:
                found.append((topic.name, anchor, controls))
    return found


def _overlay_path(framework: str, overlay: Path | None) -> Path:
    from policyforge.crosswalk.overlay import DEFAULT_OVERLAY_DIR

    path = overlay or DEFAULT_OVERLAY_DIR / f"{_framework_slug(framework)}.yaml"
    _refuse_bundled_destination(path)
    return path


def _open_overlay(path: Path, framework: str, controls):
    from policyforge.crosswalk.overlay import OverlayError, load_overlay, seed_overlay

    try:
        if path.exists():
            overlay = load_overlay(path)
            if overlay.framework.casefold() != framework.casefold():
                raise click.ClickException(
                    f"{path} maps {overlay.framework!r}, not {framework!r}. Pass --overlay."
                )
            return overlay
        overlay = seed_overlay(controls, framework)
    except OverlayError as exc:
        raise click.ClickException(str(exc)) from exc
    overlay.path = path
    return overlay


def _save(overlay) -> None:
    from policyforge.crosswalk.overlay import dump_overlay

    _write(overlay.path, dump_overlay(overlay))


@declares(calls_model=True, writes=("config",))
@crosswalk_group.command("propose")
@click.option("--framework", default=None, help="The framework to map, as its catalog names it.")
@_controls_option
@click.option(
    "--overlay",
    type=click.Path(path_type=Path),
    default=None,
    help="The overlay to record proposals in (default: config/crosswalks/<framework>.yaml; "
    "seeded from the published mapping when it does not exist).",
)
@click.option("--only", multiple=True, help="Propose for this requirement id only. Repeatable.")
@click.option(
    "--unplaced",
    is_flag=True,
    help="Only the requirements with no accepted row and none awaiting review.",
)
@click.option(
    "--retry-empty",
    is_flag=True,
    help="Ask once more when a reply keeps no control; the total is still at most two calls.",
)
@max_cost_option
def crosswalk_propose(
    framework: str | None,
    controls_paths,
    overlay: Path | None,
    only,
    max_cost: float | None,
    unplaced: bool = False,
    retry_empty: bool = False,
):
    """Ask the configured model to read each requirement against 800-53.

    One call per requirement. Nothing it says is a decision: a published
    pair it confirms gains the quotes that justify it, one it could not
    justify is flagged but stays accepted, and a pair it adds is proposed.
    Run `policyforge crosswalk review` to decide them.

    A requirement statement that publishes its own mapping to CSF 2.0 or
    HIPAA also gets the 800-53 controls those catalogs' published mappings
    give, as candidates, when those catalogs are loaded. The model is not
    told which they are; a row proposed from one records it in
    `candidate_from`.
    """
    from policyforge.cli.documents import _enforce_catalogs, _most_restrictive
    from policyforge.crosswalk.candidates import WordIndex, catalog_entries
    from policyforge.crosswalk.overlay import published_pairs
    from policyforge.crosswalk.propose import (
        PROPOSE_K,
        MergeReport,
        merge,
        propose_for,
        requirements_of,
        routes_of,
    )
    from policyforge.llm import ledger

    config = budgeted(load_config_or_empty(), max_cost)
    controls_paths = _resolve_controls(controls_paths, config=config)
    # Catalog text is sent to the provider, so a catalog that may not leave is
    # refused here exactly as `synthesize` refuses it.
    classified = _enforce_catalogs(controls_paths, config)
    # The overlay is a file in the organization's repository. Quotes from a
    # licensed catalog would be licensed text in it, so they are verified and
    # then recorded as digests only.
    from policyforge.llm.boundary import LICENSED

    keep_quotes = _most_restrictive(classified) != LICENSED
    from policyforge.frameworks.levels import (
        ScopingError,
        config_scopes,
        processing_view,
        reference_index,
        reference_note,
    )

    whole = _published_catalogs(controls_paths, whole=True)
    try:
        scopes = config_scopes()
        controls = processing_view(whole, scopes)
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc
    framework = framework or _default_framework(controls)
    requirements = requirements_of(controls, framework)
    if only:
        wanted = set(only)
        requirements = [r for r in requirements if r.requirement_id in wanted]
        missing = wanted - {r.requirement_id for r in requirements}
        # 982: a reference statement is named as that, and not proposed.
        reference = {rid: (key, *row) for (key, rid), row in reference_index(whole, scopes).items()}
        named = sorted(m for m in missing if m in reference)
        if named:
            raise click.UsageError(
                "; ".join(
                    reference_note(reference[m][1], reference[m][0], reference[m][2]) for m in named
                )
            )
        if missing:
            raise click.UsageError(f"Not {framework} requirements: {', '.join(sorted(missing))}")
    if not requirements:
        raise click.UsageError(f"No {framework} requirements in the loaded catalogs.")
    entries = catalog_entries(controls)
    if not entries:
        raise click.UsageError("No 800-53 catalog among --controls to map onto.")

    path = _overlay_path(framework, overlay)
    record = _open_overlay(path, framework, controls)
    if unplaced:
        # Placed: an accepted row, or a row a person has still to decide. A
        # requirement with neither is asked; an interrupted run re-run with
        # this flag asks only what it had not reached.
        from policyforge.crosswalk.overlay import ACCEPTED

        placed = {
            rid
            for rid, rows in record.requirements.items()
            if any(row.status == ACCEPTED or row.needs_review for row in rows)
        }
        requirements = [r for r in requirements if r.requirement_id not in placed]
        say(f"{len(requirements)} requirement(s) with no accepted row and none to review.")
        if not requirements:
            return
    routes = routes_of(controls, framework)

    # Planned against a spend ceiling before a provider is built (#125): one
    # request per requirement, each priced at its own candidate list and at
    # the reply limit. A reply read as unusable, or with --retry-empty an
    # empty one, is asked once more and never a third time, so the figure is
    # at most twice that when it happens, which the stop covers.
    from policyforge.crosswalk.candidates import candidates_for
    from policyforge.crosswalk.propose import PROPOSE_PROMPT, PROPOSE_TOKENS, _render
    from policyforge.llm import spend

    published_for_plan = published_pairs(controls, framework)
    plan_index = WordIndex(entries)

    def schema_provider(config):
        provider = get_provider(config)
        if not getattr(provider, "supports_schema", lambda: False)():
            raise click.ClickException(
                "The configured provider cannot hold a reply to a schema, and a mapping read "
                "out of free prose is not one to put in front of a reviewer."
            )
        return provider

    published = published_pairs(controls, framework)
    index = WordIndex(entries)
    total = MergeReport()
    retried = recovered = 0

    planned_input = sum(
        spend.input_tokens_of(
            PROPOSE_PROMPT,
            _render(
                r,
                framework,
                candidates_for(
                    f"{r.title} {r.text}",
                    published=published_for_plan.get(r.requirement_id, []),
                    entries=entries,
                    index=plan_index,
                    routes=routes.get(r.requirement_id),
                    k=PROPOSE_K,
                ),
                entries,
            ),
        )
        for r in requirements
    )

    with (
        spend_run(
            config,
            calls=len(requirements),
            input_tokens=planned_input,
            max_tokens=PROPOSE_TOKENS,
            planned=len(requirements),
            build=schema_provider,
        ) as provider,
        ledger.about(  # #379
            f"crosswalk/{_framework_slug(framework)}",
            site="crosswalk-propose",
            content_class=_most_restrictive(classified),
        ),
    ):
        model = str((config.get("llm") or {}).get("model") or getattr(provider, "model", "unknown"))
        for number, requirement in enumerate(requirements, start=1):
            proposal = propose_for(
                requirement,
                framework=framework,
                published=published.get(requirement.requirement_id, []),
                entries=entries,
                index=index,
                provider=provider,
                routes=routes.get(requirement.requirement_id),
                retry_empty=retry_empty,
            )
            retried += proposal.retried_empty
            recovered += proposal.recovered
            step = merge(record, [proposal], controls, model=model, keep_quotes=keep_quotes)
            # Written after every requirement, so an interrupted run keeps what
            # it paid for.
            _save(record)
            total.confirmed += step.confirmed
            total.not_confirmed += step.not_confirmed
            total.proposed += step.proposed
            total.left_reviewed += step.left_reviewed
            total.rejected_again += step.rejected_again
            total.errors.extend(step.errors)
            total.truncated.extend(step.truncated)
            refused = ""
            if proposal.refused:
                why = "unverifiable quotes"
                if proposal.nameless:
                    why = f"{proposal.nameless} naming no candidate control, rest on quotes"
                refused = f", {len(proposal.refused)} refused ({why})"
            if proposal.error:
                outcome = f"error: {proposal.error}{refused}"
            else:
                outcome = (
                    f"{step.confirmed} confirmed, {step.not_confirmed} not confirmed, "
                    f"{step.proposed} new"
                )
                outcome += refused
            say(f"[{number}/{len(requirements)}] {requirement.requirement_id}: {outcome}")

    say(
        f"\n{total.confirmed} published pair(s) confirmed with quotes, {total.not_confirmed} "
        f"flagged as not confirmed, {total.proposed} new pair(s) proposed -> {path}"
    )
    if total.left_reviewed:
        say(f"{total.left_reviewed} reviewed row(s) left unchanged.")
    if retry_empty:
        say(f"{retried} empty reply(ies) asked once more; {recovered} of them kept a control.")
    if total.errors:
        say(f"{len(total.errors)} requirement(s) failed and were left as they were:")
        for line in total.errors:
            say(f"  {line}")
    if total.truncated:
        say(
            f"{len(total.truncated)} of those were cut off at the model's output budget: "
            + ", ".join(total.truncated)
            + "\n  Re-run those with `--only`, or raise the budget, before relying on the "
            "overlay: they have no proposal at all, not a partial one."
        )
    say("Nothing reaches the pipeline until reviewed: policyforge crosswalk review")
    if total.errors:
        # Non-zero because a requirement nobody proposed for is a gap in the
        # review queue, and a script that ran this must be able to see it.
        raise SystemExit(1)


def _reviewer() -> str:
    """git's `user.name`, else the login name. `crosswalk review` no longer
    signs with it (995): a signature there is the name its `--who` gives."""
    import getpass
    import subprocess  # nosec B404 - asks git for the configured name, nothing else

    from policyforge.child_output import strict_text

    argv = ["git", "config", "user.name"]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, timeout=5)  # nosec B603 B607
    except (OSError, subprocess.TimeoutExpired):
        return getpass.getuser()
    # DATA: recorded in the overlay as who decided. Bytes, decoded here, so a
    # name that is not UTF-8 refuses instead of being recorded as `JosÃ©`,
    # which is what a cp1252 decode of "José" wrote before #287.
    name = strict_text(result.stdout, site="crosswalk review (reviewer name)", argv=argv).strip()
    return name or getpass.getuser()


def _signer(who: str | None) -> str:
    """The name a decision is signed with: `--who`, without surrounding spaces (995).

    A signature is the claim that a person read the row, and the engine can't
    tell a person from an account: a clone's git `user.name` may be an
    agent's. So there is no default; the person deciding names themself, and
    without a name nothing is decided or written."""
    if who is None or not who.strip():
        raise click.UsageError(
            "--who is required to accept or reject: name yourself, the person deciding. "
            "Each decision is signed with it; there is no default."
        )
    return who.strip()


def _proposer(who: dict[str, str]) -> str:
    """One proposer for the review prompt: who (a model or a person), then the rest."""
    name = who.get("model") or who.get("person") or "unknown"
    rest = [f"{k} {v}" for k, v in who.items() if k not in ("model", "person")]
    return f"{name} ({', '.join(rest)})" if rest else name


def _apply_decisions_file(
    record,
    path: Path,
    decisions_path: Path,
    *,
    who: str | None,
    dry_run: bool,
    controls=None,
    controls_given: bool | None = None,
    re_decide: bool = False,
) -> None:
    """Check and apply a YAML list of review decisions, failing whole on any bad entry.

    The verbs and their rules are `policyforge.crosswalk.decisions`'; this
    prints what they did and writes the overlay.
    """
    import copy
    from datetime import date

    from policyforge.crosswalk.decisions import (
        DecisionsError,
        apply_decisions,
        load_decisions,
    )
    from policyforge.crosswalk.overlay import OverlayError

    try:
        decisions = load_decisions(
            decisions_path,
            record,
            controls=controls,
            controls_given=controls_given,
            re_decide=re_decide,
        )
        target = copy.deepcopy(record) if dry_run else record
        reviewer = _signer(who) if not dry_run else ""
        applied = apply_decisions(
            target,
            decisions,
            controls=controls,
            who=reviewer,
            today=date.today().isoformat(),
            re_decide=re_decide,
        )
    except (DecisionsError, OverlayError) as exc:
        raise click.ClickException(str(exc)) from exc

    for req_id, ctrl_id in applied.skipped:
        say(f"  skipped {req_id} -> {ctrl_id} (needs no review)")
    for req_id, count in applied.listed.items():
        say(
            f"  listed {req_id} in the overlay with its {count} published pair(s), "
            "so they still reach the crosswalk"
        )
    if dry_run:
        whys = {e.index: e.why for e in decisions}
        verbs = {"accepted": "accept", "rejected": "reject", "added": "add"}
        for change in applied.changes:
            if change.action == "seeded":
                continue
            verb = verbs[change.action]
            rel_note = f" ({change.after['relationship']})" if verb != "reject" else ""
            was = f" (re-decided; was {change.before['status']})" if change.redecided else ""
            why = whys.get(change.entry, "")
            why_note = f" - {why}" if why else ""
            say(f"  would {verb} {change.requirement} -> {change.control}{rel_note}{was}{why_note}")
    if applied.skipped:
        say(f"{len(applied.skipped)} skipped (needed no review).")
    if dry_run:
        remaining = sum(1 for rows in target.requirements.values() for r in rows if r.needs_review)
        say(
            f"\nDry run: {applied.decided} decision(s) would be recorded in {path}; "
            f"{remaining} still need review."
        )
        return

    if applied.decided:
        _save(record)
    remaining = sum(1 for rows in record.requirements.values() for r in rows if r.needs_review)
    say(f"\n{applied.decided} decision(s) recorded in {path}; {remaining} still need review.")


#: Where `review --export` writes, relative to the project.
EXPORT_DIR = Path("output") / "crosswalk-review"


def _export_decisions(queue, framework: str, overlay_path: Path) -> None:
    """Write `queue` as a `--decisions` template: ids, a relationship, a blank decision."""
    import yaml

    out = EXPORT_DIR / f"{_framework_slug(framework)}-decisions.yaml"
    entries = [
        {
            "requirement": rid,
            "control": row.control,
            "relationship": row.proposed_relationship or row.relationship,
            "decision": None,
        }
        for rid, row in queue
    ]
    header = (
        f"# The review queue of {overlay_path}, {len(entries)} pair(s).\n"
        "# Set each decision to accept or reject, and delete the entries you have not\n"
        "# decided: `crosswalk review --decisions <this file>` refuses a blank decision,\n"
        "# and the whole file with it. The words are in `crosswalk review`.\n"
    )
    _write(out, header + yaml.safe_dump(entries, sort_keys=False, allow_unicode=True, width=100))
    say(f"Wrote {len(entries)} pair(s) to decide -> {out}")


@declares(
    calls_model=False,
    writes=("config", "output"),
    interactive=True,
    unattended_by=("--decisions", "--export"),
)
@crosswalk_group.command("review")
@click.option("--framework", default=None, help="The framework to map, as its catalog names it.")
@_controls_option
@click.option("--overlay", type=click.Path(path_type=Path), default=None)
@click.option(
    "--who",
    default=None,
    help="The person signing, required to accept or reject: the engine can't tell a person "
    "from an account, so the signer names themself. Not needed for --export or --dry-run.",
)
@click.option(
    "--decisions",
    "decisions_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Apply a YAML list of decisions without prompting; fails whole on a bad entry.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="With --decisions, print what would change and write nothing.",
)
@click.option(
    "--re-decide",
    "re_decide",
    is_flag=True,
    help="With --decisions, also apply entries naming a decided pair; the old decision is kept.",
)
@click.option(
    "--export",
    "export",
    is_flag=True,
    help="Write the review queue as a --decisions template under output/ and stop.",
)
def crosswalk_review(
    framework: str | None,
    controls_paths,
    overlay: Path | None,
    who: str | None,
    decisions_path: Path | None = None,
    dry_run: bool = False,
    export: bool = False,
    re_decide: bool = False,
):
    """Decide, one at a time or from a file, each pair a model flagged or proposed.

    Flagged published pairs come first (the ones a model could not find a
    basis for), then new proposals. Each decision is written as it is made,
    with who made it and when; `--decisions <file>` applies a written YAML
    list all at once without prompting and fails whole on any bad entry.
    Accept keeps or adds the pair; reject removes it from everything built
    on this crosswalk.

    A file may also `add` a pair (requirement, control, relationship, why),
    written as the reviewer's own and never as the source's, or `repoint`
    one (`to`: the new control), which rejects the old pair and adds the
    new one. An entry naming a pair already decided is skipped unless
    `--re-decide` is given; then the earlier decision is kept on the row
    under `superseded` and the new one is signed. Withdrawing an accepted
    pair is `reject` under `--re-decide`.

    `--who` names the person deciding and is required to accept or reject:
    each decision is signed with it. There is no default, since a
    signature claims that a person read the row and the engine can't tell a
    person from an account (a clone's git `user.name` may be an agent's).
    Without it nothing is decided or written. `--export` and `--dry-run`
    sign nothing and don't need it.

    `--export` writes the same queue, in the same order, as a `--decisions`
    file with every decision left blank, for review at volume. It holds ids
    and relationships only, never catalog words or quotes, so a licensed
    catalog's overlay exports nothing licensed; it goes under `output/`,
    which a project never commits.
    """
    if dry_run and decisions_path is None:
        raise click.UsageError("--dry-run requires --decisions <file>.")
    if re_decide and decisions_path is None:
        raise click.UsageError("--re-decide requires --decisions <file>.")
    if export and decisions_path is not None:
        raise click.UsageError("--export writes a decisions file; it does not read one.")
    # Before resolving: `--controls` replaces `program.catalogs` outright, so
    # a refusal's remedy depends on which one named the catalogs.
    controls_given = bool(controls_paths)
    controls_paths = _resolve_controls(controls_paths)
    # Whole (982): a row on a reference statement is reviewed and marked so.
    controls = _published_catalogs(controls_paths, whole=True)
    framework = framework or _default_framework(controls)
    from datetime import date

    from policyforge.crosswalk.candidates import catalog_entries
    from policyforge.crosswalk.overlay import ACCEPTED, REJECTED, RELATIONSHIPS, printable
    from policyforge.crosswalk.propose import requirements_of
    from policyforge.frameworks.levels import config_scopes, reference_index, reference_note
    from policyforge.mapping.crosswalk import normalize_framework

    path = _overlay_path(framework, overlay)
    if not path.exists():
        raise click.ClickException(
            f"No overlay at {path}. Run `policyforge crosswalk propose` first."
        )
    record = _open_overlay(path, framework, controls)
    if decisions_path is not None:
        if not dry_run:
            _signer(who)  # a usage error, before the file is read
        _apply_decisions_file(
            record,
            path,
            decisions_path,
            who=who,
            dry_run=dry_run,
            controls=controls,
            controls_given=controls_given,
            re_decide=re_decide,
        )
        return
    entries = catalog_entries(controls)
    requirements = {r.requirement_id: r for r in requirements_of(controls, framework)}
    reference = reference_index(controls, config_scopes())
    framework_key = normalize_framework(framework)

    queue = [
        (rid, row) for rid, rows in record.requirements.items() for row in rows if row.needs_review
    ]
    queue.sort(key=lambda item: (not item[1].flags, item[0]))
    if not queue:
        say(f"Nothing in {path} needs review.")
        return
    if export:
        _export_decisions(queue, framework, path)
        return

    reviewer = _signer(who)
    decided = 0
    for position, (rid, row) in enumerate(queue, start=1):
        requirement = requirements.get(rid)
        entry = entries.get(row.control)
        # Everything shown is passed through `printable`: catalog text and
        # model quotes alike reach a terminal here.
        shown = lambda text: say(printable(text))  # noqa: E731
        say(f"\n[{position}/{len(queue)}] {rid} -> {row.control}   ({row.status})")
        if requirement is not None:
            if requirement.parent:
                shown(f"  under: {requirement.parent[:160]}")
            shown(f"  requirement: {requirement.title} - {requirement.text[:300]}")
        if (framework_key, rid) in reference:
            name, statement = reference[(framework_key, rid)]
            shown(f"  {reference_note(name, framework_key, statement)}")
        if entry is not None:
            shown(f"  control: {entry.title} - {entry.text[:300]}")
        say(f"  published: {'yes' if 'published' in row.sources else 'no'}")
        if row.proposed_by:
            shown(f"  proposed by: {_proposer(row.proposed_by)}")
        for other in row.also_proposed_by:
            shown(f"  also proposed by: {_proposer(other)}")
        if row.candidate_from:
            shown(f"  candidate from: {', '.join(row.candidate_from)}")
        if row.flags:
            shown(f"  flags: {', '.join(row.flags)}")
        say(f"  relationship: {row.relationship}")
        if row.proposed_relationship:
            say(f"  model suggests: {row.proposed_relationship}")
        if row.evidence:
            shown(f'  requirement says: "{row.evidence.get("requirement", "")}"')
            shown(f'  control says:     "{row.evidence.get("control", "")}"')
        choice = click.prompt(
            "  [a]ccept, [r]eject, [s]kip, [q]uit",
            type=click.Choice(["a", "r", "s", "q"]),
            show_choices=False,
        )
        if choice == "q":
            break
        if choice == "s":
            continue
        if choice == "a":
            # The relationship is decided here, by the person accepting, and
            # only here: coverage reads it.
            suggested = row.proposed_relationship or row.relationship
            row.relationship = click.prompt(
                "  relationship",
                type=click.Choice(list(RELATIONSHIPS)),
                default=suggested,
                show_choices=True,
            )
        why = click.prompt("  why (optional)", default="", show_default=False)
        row.status = ACCEPTED if choice == "a" else REJECTED
        row.flags = []
        row.proposed_relationship = ""
        if why:
            row.rationale = printable(why)
        row.reviewed_by = {"who": reviewer, "date": date.today().isoformat()}
        _save(record)
        decided += 1

    remaining = sum(1 for rows in record.requirements.values() for r in rows if r.needs_review)
    say(f"\n{decided} decision(s) recorded in {path}; {remaining} still need review.")
