"""Analyses of the program itself: ownership, coverage, parameters, drift."""

from __future__ import annotations

from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _DEFAULT_HISTORY_DIR,
    _DEFAULT_SYNTHESIS_DIR,
    RegistryPath,
    _checked_slug,
    _content_dir,
    configured_baseline,
    controls_option,
    load_catalogs,
    load_config_or_empty,
    report_out_option,
    resolve_catalogs,
    say,
)
from policyforge.history.version_store import HISTORY_TIERS


def _public_catalogs_on_disk() -> list[Path]:
    """Every public catalog `policyforge frameworks` lists, as controls.json
    paths: `map`'s set when `--controls` isn't given (80's ruling on #475).

    The crosswalk is a mapping resource, not the program's scope, so it is
    built from every public catalog on disk, which is what the container
    image builds (#448), and not from `program.catalogs`. A licensed
    catalog joins only when named with `--controls`. The status line is on
    stderr, as `resolve_catalogs` writes its own.
    """
    from policyforge.frameworks.registry import discover, search_paths

    config = load_config_or_empty()
    public = [f for f in discover(config) if f.redistributable and f.has_controls]
    if not public:
        roots = ", ".join(str(p) for p in search_paths(config))
        raise click.UsageError(
            f"No public catalog with a controls.json under {roots}. "
            "Run `policyforge init` to lay out the bundled ones, or pass --controls."
        )
    say(
        f"catalogs: every public catalog on disk ({len(public)}): "
        + ", ".join(f.id for f in public),
        err=True,
    )
    return [f.controls_path for f in public]


@declares(calls_model=False, writes=("catalog",))
@cli.command("map")
@click.option(
    "--controls",
    "controls_paths",
    multiple=True,
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Path to a controls.json. Repeatable. Without it, every public catalog "
    "`policyforge frameworks` lists is mapped (not `program.catalogs`: the "
    "crosswalk is a mapping resource, not the program's scope); given, it "
    "narrows the set to exactly those files.",
)
@click.option(
    "--out",
    default=Path("data/frameworks/crosswalk.json"),
    type=click.Path(path_type=Path),
    help="Where to write the built crosswalk.",
)
def map_cmd(controls_paths, out: Path):
    """Build the NIST-anchored cross-framework crosswalk."""
    import json

    from policyforge.frameworks.levels import (
        ScopingError,
        config_scopes,
        processing_view,
        reference_crosswalk,
        reference_index,
        scoping_record,
    )
    from policyforge.mapping.crosswalk import build_crosswalk

    controls_paths = list(controls_paths) or _public_catalogs_on_disk()
    # Whole, then narrowed here (982/15052): crosswalk.json is the processing
    # view, what every reader downstream (the console's map among them) is
    # right to list, and the statements the scope leaves out go beside it in
    # crosswalk.reference.json. The scoping is stamped, so declaring a level
    # makes this crosswalk stale.
    whole = load_catalogs(controls_paths, whole=True)
    try:
        scopes = config_scopes()
        controls = processing_view(whole, scopes)
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc

    crosswalk = build_crosswalk(controls)
    reference = reference_crosswalk(build_crosswalk(whole), reference_index(whole, scopes))
    out.parent.mkdir(parents=True, exist_ok=True)
    from policyforge.crosswalk.overlay import reference_path
    from policyforge.textfile import write_text_lf

    # LF on every platform, so a rebuilt crosswalk.json diffs only where the
    # crosswalk changed.
    write_text_lf(out, json.dumps(crosswalk, indent=2))
    write_text_lf(reference_path(out), json.dumps(reference, indent=2))
    # Which overlays this crosswalk reflects, by content, so `synthesize` can
    # tell a crosswalk built before an overlay changed from a current one.
    from policyforge.content import inputs as stamped_inputs
    from policyforge.crosswalk.overlay import overlay_digests, provenance_path

    # And what it was built from (392), beside the overlays: the keys of
    # crosswalk.json itself are all control ids, so the stamp can't go in it.
    overlays = overlay_digests()
    scoping = scoping_record(scopes)
    record = {
        "overlays": overlays,
        "scoping": scoping,
        **stamped_inputs.stamp(stamped_inputs.crosswalk_inputs(controls_paths, overlays, scoping)),
    }
    write_text_lf(provenance_path(out), json.dumps(record, indent=2, sort_keys=True))

    frameworks = sorted({f for entry in crosswalk.values() for f in entry})
    say(f"Built crosswalk for {len(crosswalk)} NIST controls -> {out}")
    held = {(f, i) for entry in reference.values() for f, ids in entry.items() for i in ids}
    if held:
        say(
            f"  {len(held)} reference-only statement{'' if len(held) == 1 else 's'}, which "
            "the declared scope does not "
            f"process, kept beside it -> {reference_path(out)}"
        )
    if frameworks:
        say(f"  Frameworks mapped: {', '.join(frameworks)}")
    else:
        say(
            "  No cross-framework mappings found — pass every framework's "
            "controls.json with repeated --controls so they can be crossed."
        )


def _topics_and_controls(topics_path: Path, controls_paths):
    """The registry and the catalogs, split into anchorable and reachable.

    The registry anchors on NIST ids, so every view over it has to know
    which half of a mixed catalog set can be anchored and which half is only
    reachable through the crosswalk. Shared rather than repeated because
    getting that split wrong makes a HIPAA requirement look anchorable.

    The registry first: naming the catalog set prints a line, and a registry that
    doesn't parse refuses in one (755).
    """
    from policyforge.mapping.crosswalk import measured_by_ownership
    from policyforge.topics.registry import load_registry

    # These views show who owns what, nobody included, so no owner is required (761).
    topics = load_registry(topics_path, require_owner=False).topics
    controls = load_catalogs(resolve_catalogs(controls_paths))
    nist = [c for c in controls if measured_by_ownership(c.framework)]
    other = [c for c in controls if not measured_by_ownership(c.framework)]
    return topics, controls, nist, other


@declares(calls_model=False, writes=("nothing",))
@cli.command("bundle")
@click.argument("owner")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
@controls_option("Path to a controls.json. Repeatable.")
def bundle_cmd(owner: str, topics_path: Path, controls_paths):
    """Everything one team answers for: topics, requirements, documents, cadence.

    The question a team lead asks, which `coverage` answers only by being
    read whole and filtered by eye. Set arithmetic over the registry - no
    model involved, and the answer is exactly as good as the registry is.
    """
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.bundles import team_bundle

    topics, controls, nist, _ = _topics_and_controls(topics_path, controls_paths)
    bundle = team_bundle(
        topics, nist, owner, crosswalk=build_crosswalk(controls), sources=_document_sources()
    )
    say(bundle.render())


def _document_sources(content_dir: Path | None = None):
    """The content tree and the synced corpus, where `bundle`, `addresses`
    and `topics` look for a topic's documents (605, 614)."""
    from policyforge.topics.bundles import DocumentSources
    from policyforge.zardoz.corpus import DEFAULT_CORPUS_DIR, load_corpus

    corpus, note = None, ""
    try:
        corpus = load_corpus(DEFAULT_CORPUS_DIR)
    except FileNotFoundError:
        pass
    except ValueError as exc:
        note = f"the synced corpus could not be read ({exc})"
    return DocumentSources.load(_content_dir(content_dir), corpus=corpus, corpus_note=note)


@declares(calls_model=False, writes=("nothing",))
@cli.group("topics", invoke_without_command=True)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    # Checked when the list is printed, not as the group's option is read, so
    # `topics anchor --topics <path>` isn't refused for a default it never reads.
    type=click.Path(path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
@click.option(
    "--content-dir",
    "content_override",
    default=None,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="The markdown tree (default: config's zardoz.content_dir, else docs/).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit JSON instead: each topic's owner, anchors, cadence, description "
    "and declared pages, and where the pages were looked for.",
)
@click.pass_context
def topics_cmd(ctx, topics_path: Path, content_override: Path | None, as_json: bool):
    """List the registry's topics, their owners, and whether each declared
    page is written down: what the shell's /topics prints."""
    if ctx.invoked_subcommand is not None:
        return
    import json as json_mod

    from policyforge.topics.bundles import topics_view
    from policyforge.topics.registry import load_registry

    param = next(p for p in ctx.command.params if p.name == "topics_path")
    topics_path = RegistryPath(exists=True, path_type=Path).convert(topics_path, param, ctx)
    registry = load_registry(topics_path, require_owner=False)
    view = topics_view(registry.topics, _document_sources(content_override))
    if as_json:
        document = {"topics": view.as_records(), "searched": view.sources.searched}
        say(json_mod.dumps(document, indent=2))
    else:
        say(view.render())


@declares(calls_model=False, writes=("config",))
@topics_cmd.command("anchor")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
@controls_option("Path to a controls.json. Repeatable.")
@click.option(
    "--fill",
    is_flag=True,
    help="Write the anchors into the registry. Without it, print them and write nothing.",
)
@click.option(
    "--topic",
    "topic_name",
    default=None,
    help="The topic --add or --remove changes; with --move, the topic the id "
    "leaves (default: the one topic anchoring it).",
)
@click.option("--add", "add_id", default=None, help="Anchor this id to --topic, and write it.")
@click.option(
    "--remove", "remove_id", default=None, help="Take this anchor from --topic, and write it."
)
@click.option(
    "--move",
    "move_id",
    default=None,
    help="Move this anchor to the topic --to names, and write it.",
)
@click.option("--to", "to_name", default=None, help="The topic --move hands the anchor to.")
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="With --add, --remove or --move: print the outcome as JSON.",
)
def topics_anchor_cmd(
    topics_path: Path,
    controls_paths,
    fill: bool,
    topic_name: str | None,
    add_id: str | None,
    remove_id: str | None,
    move_id: str | None,
    to_name: str | None,
    as_json: bool,
):
    """Anchor every in-scope 800-53 control no topic owns, by the registry
    rule; or make one chosen change to a topic's anchors.

    Each one goes, in order, to: the area an override names for its subject
    (the privacy program to Privacy, SR-7 to supplier risk); the topic that
    owns its parent; the topic anchoring most of its family; or the
    convergence area naming its family, else the topic that area folds into.
    An enhancement whose control is placed is claimed through that anchor.
    Every anchor is printed with the step that placed it, and the registry's
    comments and order are kept.

    A chosen change (`--topic T --add ID`, `--topic T --remove ID`, or
    `--move ID --to T`) is written as it is named, the registry's comments
    and order kept. It is refused whole, with nothing written, when it can't
    be made as named (a topic not in the registry; an id the topic already
    anchors, or doesn't; a move that names no single topic to leave; a topic
    whose anchors aren't a block list with one in it, so a topic with none
    yet takes no first one here; an anchor not on a line of its own; a topic
    left with no anchor; a registry that would read back as more than that
    change), and when it gives coverage a problem the registry didn't have:
    a topic newly anchoring an id no catalog in scope has (counted per topic,
    as coverage counts it, so moving such an id is refused too), or a control
    two topics claim, newly or with a claimant the change adds to an old
    contest.
    A change that narrows an old contest is written. A control no owned
    topic claims after the change is named, not refused.
    """
    from policyforge.textfile import write_text_lf
    from policyforge.topics.fill import FillError, add_anchors, plan_fill
    from policyforge.topics.registry import load_registry

    chosen = [
        flag
        for flag, value in (("--add", add_id), ("--remove", remove_id), ("--move", move_id))
        if value is not None
    ]
    if len(chosen) > 1 or (chosen and fill):
        raise click.UsageError(f"{' and '.join(['--fill'] * fill + chosen)}: one change at a time.")
    if chosen:
        _write_chosen_anchor(
            topics_path,
            controls_paths,
            topic_name=topic_name,
            add_id=add_id,
            remove_id=remove_id,
            move_id=move_id,
            to_name=to_name,
            as_json=as_json,
        )
        return
    if topic_name is not None or to_name is not None or as_json:
        raise click.UsageError("--topic, --to and --json go with --add, --remove or --move.")

    registry = load_registry(topics_path, require_owner=False)
    report, _ = _compute_coverage_report(registry, controls_paths)
    plan = plan_fill(registry.topics, report.orphaned)
    say(plan.render())
    if not plan.placements:
        return
    if not fill:
        say("Nothing written: run again with --fill to write these anchors.")
        return
    try:
        text = add_anchors(topics_path.read_text(encoding="utf-8"), plan.additions())
    except FillError as exc:
        raise click.ClickException(f"{topics_path}: {exc}") from exc
    write_text_lf(topics_path, text)
    say(f"Wrote {len(plan.placements)} anchor(s) to {topics_path}.")


def _write_chosen_anchor(
    topics_path: Path,
    controls_paths,
    *,
    topic_name: str | None,
    add_id: str | None,
    remove_id: str | None,
    move_id: str | None,
    to_name: str | None,
    as_json: bool,
) -> None:
    """`topics anchor --add`, `--remove` or `--move` (1028): one chosen change
    to the registry's anchors, written through `edit_anchors`.

    Its refusals are the registry's own: the two problems coverage counts
    against a registry (`CoverageReport.is_clean`) that the change would add,
    read from `coverage`'s report computed on the registry before and on the
    result after (parsed by `parse_registry`, as every reader parses it): an
    anchor no catalog has (`unknown_anchors`), and a control two topics claim
    (`contested`). An orphan is not refused: taking an anchor
    away is the person's choice, and the ids it leaves unclaimed are named.
    Only the edit's own preconditions are checked here: the topics named
    exist, and the change changes something.
    """
    import hashlib
    import json

    import yaml

    from policyforge.textfile import write_text_lf
    from policyforge.topics.anchoring import canonical_anchor
    from policyforge.topics.fill import FillError, edit_anchors
    from policyforge.topics.registry import TopicRegistryError, load_registry, parse_registry

    def refuse(line: str) -> None:
        say(f"Refused: {topics_path.as_posix()}: {line} Nothing was written.", err=True)
        raise SystemExit(1)

    flag, given = next(
        (f, v)
        for f, v in (("--add", add_id), ("--remove", remove_id), ("--move", move_id))
        if v is not None
    )
    control = canonical_anchor(given.strip())
    if not control:
        raise click.UsageError(f"{flag} names no id.")
    if flag == "--move":
        if not to_name:
            raise click.UsageError("--move needs --to, the topic the anchor goes to.")
    elif to_name is not None:
        raise click.UsageError("--to goes with --move.")
    elif not topic_name:
        raise click.UsageError(f"{flag} needs --topic, the topic it changes.")

    registry = load_registry(topics_path, require_owner=False)
    anchors = {t.name: t.nist_controls for t in registry.topics}
    for name in (topic_name, to_name):
        if name is not None and name not in anchors:
            refuse(f"no topic named {name!r} in the registry.")
    anchoring = [name for name, ids in anchors.items() if control in ids]
    source = target = ""
    if flag == "--add":
        target = topic_name
        if control in anchors[target]:
            refuse(f"{target!r} already anchors {control}.")
    elif flag == "--remove":
        source = topic_name
        if control not in anchors[source]:
            refuse(f"{source!r} doesn't anchor {control}.")
    else:
        target = to_name
        if topic_name is not None:
            source = topic_name
            if control not in anchors[source]:
                refuse(f"{source!r} doesn't anchor {control}.")
        elif len(anchoring) == 1:
            source = anchoring[0]
        elif not anchoring:
            refuse(f"no topic anchors {control}, so there is nothing to move; use --add.")
        else:
            refuse(
                f"{control} is anchored by {', '.join(map(repr, anchoring))}; name the one "
                "it leaves with --topic."
            )
        if control in anchors[target]:
            refuse(f"{target!r} already anchors {control}.")

    held = topics_path.read_bytes()
    try:
        text = edit_anchors(
            held.decode("utf-8"),
            {target: [control]} if target else {},
            {source: [control]} if source else {},
        )
        after = parse_registry(yaml.safe_load(text), require_owner=False)
    except (FillError, TopicRegistryError) as exc:
        refuse(str(exc).rstrip(".").removesuffix("; nothing was written") + ".")
    except UnicodeDecodeError as exc:
        refuse(f"not UTF-8 ({exc.reason} at byte {exc.start}).")

    before_report, _ = _compute_coverage_report(registry, controls_paths)
    after_report, _ = _compute_coverage_report(after, controls_paths)

    # Per topic, as coverage counts it: an unknown id carried to a topic that
    # lacked it is one problem more, even when another topic has it already.
    def unknown(report) -> set[tuple[str, str]]:
        return {(name, i) for name, ids in report.unknown_anchors.items() for i in ids}

    if unknown(after_report) - unknown(before_report):
        refuse(f"{control} is an id no catalog in scope has.")
    # What the change adds: a control contested now and not before, or a
    # claimant it adds to an old contest. A contest it narrows is not refused.
    contested = {
        i: claimants
        for i, claimants in after_report.contested.items()
        if set(claimants) - set(before_report.contested.get(i, ()))
    }
    if contested:
        shown = "; ".join(f"{i} by {', '.join(c)}" for i, c in sorted(contested.items())[:5])
        more = f" and {len(contested) - 5} more" if len(contested) > 5 else ""
        refuse(f"two topics would then claim one control: {shown}{more}.")

    write_text_lf(topics_path, text)
    orphaned = sorted(set(after_report.orphaned) - set(before_report.orphaned))
    changed = [name for name in (source, target) if name]
    now = {t.name: t.nist_controls for t in after.topics if t.name in changed}
    if as_json:
        say(
            json.dumps(
                {
                    "registry": topics_path.as_posix(),
                    "written": True,
                    "change": {
                        "kind": flag.removeprefix("--"),
                        "id": control,
                        "from": source or None,
                        "to": target or None,
                    },
                    "anchors": now,
                    "orphaned": orphaned,
                    "sha256_before": hashlib.sha256(held).hexdigest(),
                    "sha256": hashlib.sha256(topics_path.read_bytes()).hexdigest(),
                }
            )
        )
        return
    done = {
        "--add": f"Anchored {control} to {target!r}",
        "--remove": f"Took {control} from {source!r}",
        "--move": f"Moved {control} from {source!r} to {target!r}",
    }[flag]
    say(f"{done} in {topics_path.as_posix()}.")
    if orphaned:
        say(f"No owned topic claims these now: {', '.join(orphaned)}.")


@declares(calls_model=False, writes=("nothing",))
@cli.command("addresses")
@click.argument("requirement")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
@controls_option(
    "Path to a controls.json. Repeatable - pass the framework the "
    "requirement belongs to as well as the NIST catalog."
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the same answer as JSON: `claims` and `documents`, or `parts` for a "
    "citation with up to 12 of them, or `members` and `catalogs` past that.",
)
def addresses_cmd(requirement: str, topics_path: Path, controls_paths, as_json: bool):
    """Who answers for one requirement, and which document says so.

    The assessor's direction of travel. Name any requirement - NIST, HIPAA,
    HITRUST - and this resolves it through the crosswalk to the topics the
    registry anchors, then names the owner and the pages.

    Every claim says how it was reached: anchored directly, inherited from an
    anchored parent (a control, or an AI RMF category), or reached through a
    published crosswalk. The last is
    the weakest and is labeled as such, because a mapping is not evidence
    that anybody wrote the requirement down.

    A citation the catalog has no entry for, like 164.308(a)(4), is answered
    with the loaded requirements whose ids extend it, each reported the same way.
    More than 12 of them list the next level down instead, with how many parts
    each holds.
    """
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.bundles import requirement_view

    topics, controls, nist, other = _topics_and_controls(topics_path, controls_paths)
    view = requirement_view(
        topics,
        nist,
        requirement,
        other_controls=other,
        crosswalk=build_crosswalk(controls),
        sources=_document_sources(),
    )
    if as_json:
        import json as json_mod

        say(json_mod.dumps(view.as_dict(), indent=2))
    else:
        say(view.render())


def _scope_report(topics):
    """The scope-facts report for `coverage` (22, part 3), or None where the
    shipped pool it reads footprints from isn't there.

    A `program:` fact outside its vocabulary refuses, as it does in `init`.
    """
    from policyforge.topics.build import load_pool
    from policyforge.topics.registry import parse_topics
    from policyforge.topics.scope_facts import ScopeFactError, load_scope_facts
    from policyforge.topics.scope_report import scope_report

    try:
        facts = load_scope_facts(load_config_or_empty())
    except ScopeFactError as exc:
        raise click.UsageError(str(exc)) from exc
    try:
        pool = parse_topics(load_pool())
    except RuntimeError:
        return None
    return scope_report(topics, facts, pool)


def _compute_coverage_report(
    registry,
    controls_paths,
    *,
    baseline: str | None = None,
    segment_slug: str | None = None,
):
    """`coverage`'s report and its unadopted catalogs, for `coverage` and for
    the Coverage line of `matrices` (#552), which reports this and computes
    nothing of its own."""
    from policyforge.crosswalk.overlay import awaiting_review, load_overlays, relationships_for
    from policyforge.frameworks.registry import config_or_defaults
    from policyforge.frameworks.vacated import declared_vacated
    from policyforge.mapping.crosswalk import (
        CROSSWALKED_ANCHORS,
        TOPIC_ANCHORS,
        build_crosswalk,
        measured_by_ownership,
    )
    from policyforge.ssp.workbook import select_for_baseline
    from policyforge.topics.coverage import (
        ScopingError,
        analyze_coverage,
        split_by_adoption,
    )

    topics = registry.topics

    segment_obj = None
    if segment_slug:
        from policyforge.segments import parse_segments

        config = load_config_or_empty()
        segments = parse_segments(config)
        segment_obj = next((s for s in segments if s.slug == segment_slug), None)
        if segment_obj is None:
            declared = ", ".join(s.slug for s in segments) or "none"
            raise click.UsageError(
                f"Unknown segment {segment_slug!r}. Declared segments: {declared}."
            )

    if segment_obj is not None and not controls_paths:
        # The program's catalogs AND the segment's, so a topic anchored in a
        # catalog outside the segment is found (and named as outside it), not
        # reported as an id that exists nowhere (9b on PR 524). With no
        # program.catalogs set, the segment's own.
        from policyforge.cli._common import _catalog_file

        config = load_config_or_empty()
        try:
            base = list(resolve_catalogs((), config=config))
        except click.UsageError:
            base = []
        held = {Path(p).resolve() for p in base}
        controls_paths = [
            *base,
            *[
                path
                for path in (_catalog_file(c, config) for c in segment_obj.catalogs)
                if Path(path).resolve() not in held
            ],
        ]
    else:
        controls_paths = resolve_catalogs(controls_paths)
    # Whole (982): coverage classifies each level itself and names what it leaves out.
    all_controls = load_catalogs(controls_paths, whole=True)
    loaded_controls = all_controls

    if segment_obj is not None:
        from policyforge.mapping.crosswalk import normalize_framework
        from policyforge.segments import segment_framework_keys

        seg_keys = segment_framework_keys(segment_obj, load_config_or_empty())

        all_controls = [
            c
            for c in all_controls
            if normalize_framework(c.framework).lower() in seg_keys
            or c.framework.lower() in seg_keys
        ]

    # In scope is what the registry anchors, not what it could anchor --
    # see `adopted_frameworks`. `ssp.py` deliberately keeps the
    # wider set, because generation needs a control to be AVAILABLE,
    # which is a different question from whether it is in a denominator.
    nist_controls, unadopted, _unused = split_by_adoption(topics, all_controls)
    # What the topics' anchors are checked against: with a segment, every
    # catalog loaded, so an anchor in another segment's catalog is "outside
    # this scope", never "unknown" (and never a --strict failure).
    known_controls = (
        split_by_adoption(topics, loaded_controls)[0] if segment_obj is not None else nist_controls
    )
    if not nist_controls:
        owned_by_anchoring = ", ".join(sorted(TOPIC_ANCHORS - CROSSWALKED_ANCHORS))
        raise click.UsageError(
            # Derived from TOPIC_ANCHORS rather than naming 800-53, so it
            # stays true when the set widens. A false error message is worse
            # than a missing one: it is confident, it gets quoted back, and
            # it sends the reader to fix the wrong thing -- the same family
            # as a remedy command that cannot run.
            "None of the --controls files contain a catalog a topic can anchor. "
            f"Topics anchor identifiers from: {owned_by_anchoring}. "
            "At least one is required; run `policyforge etl-oscal` for 800-53."
        )
    other_controls = [c for c in all_controls if not measured_by_ownership(c.framework)]

    scoped = nist_controls
    scope = "all controls"
    if baseline:
        scoped = select_for_baseline(nist_controls, baseline)
        scope = f"{baseline.capitalize()} baseline"
        if not scoped:
            raise click.UsageError(
                f"No controls matched the {baseline!r} baseline. Was the catalog loaded "
                "with baseline profiles (see `policyforge etl-oscal`)?"
            )
    if segment_obj is not None:
        seg_header = f"segment {segment_obj.slug} ({', '.join(sorted(segment_obj.catalogs))})"
        scope = f"{scope}, {seg_header}" if baseline else seg_header

    # What the organization's declared scope facts exclude is named as that,
    # not as orphaned (936), from the registry `init` rendered and nothing
    # beside it (80 at 936/13277).
    # The config only says whether that record still is the declaration
    # (80 at 936/13312).
    from policyforge.topics.build import declared_exclusions
    from policyforge.topics.scope_facts import ScopeFactError, load_scope_facts

    try:
        facts = load_scope_facts(load_config_or_empty())
    except ScopeFactError as exc:
        raise click.UsageError(str(exc)) from exc
    # Written before `init` wrote the key: what a declared fact leaves out
    # stays orphaned, the louder reading, and the report says why. A fact the
    # config no longer declares, or declares the other way: its controls read
    # as orphaned, and `--strict` fails on them. `ssp` reads it the same way.
    excluded, predates, stale = declared_exclusions(registry.excluded_by_scope, facts)

    overlays = load_overlays()
    try:
        report = analyze_coverage(
            topics,
            scoped,
            vacated=declared_vacated(config_or_defaults("vacated paragraphs were read")),
            declared_policies={p.name for p in registry.policies},
            catalog=known_controls,
            scope=scope,
            other_controls=other_controls,
            crosswalk=build_crosswalk(all_controls) if other_controls else None,
            # Already read by load_catalogs above, which refuses an unreadable one.
            # Declared relationships (#408) first, then the overlays' accepted rows.
            relationships=relationships_for(all_controls, overlays),
            proposed=awaiting_review(overlays),
            excluded=excluded,
        )
    except ScopingError as exc:
        # The user's own config, refused with its reason, not a traceback
        # (1d on #461).
        raise click.UsageError(str(exc)) from exc
    report.registry_predates_scope_exclusions = predates
    report.stale_scope_facts = stale

    return report, unadopted


@declares(calls_model=False, writes=("output",))
@cli.command("coverage")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, path_type=Path),
    help="Topic registry (default: config/topics.yaml). Copy config/topics.example.yaml to start.",
)
@controls_option(
    "Path to a controls.json. Repeatable - pass the NIST 800-53 file plus any "
    "other framework you want reachability reported for."
)
@click.option(
    "--baseline",
    type=click.Choice(["low", "moderate", "high"], case_sensitive=False),
    default=None,
    help="Limit the scope to one NIST baseline. 'Orphaned' only means anything "
    "relative to a defined scope, so this is usually what you want.",
)
@click.option(
    "--show-all", is_flag=True, help="List every orphaned control, not just the first 40."
)
@click.option(
    "--strict",
    is_flag=True,
    help="Exit non-zero if anything is orphaned, contested, or anchored to an unknown "
    "control - for use as a CI gate.",
)
@click.option(
    "--segment",
    "segment_slug",
    default=None,
    help="Scope coverage to a declared segment's catalogs.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the report as JSON instead of a text summary.",
)
@click.option(
    "--by-element",
    is_flag=True,
    help="Instead, report each element of every loaded framework (a row, each of its "
    "implementation specifications or requirement statements) as bound, cited but weak "
    "or uncited by the Standards' sentences.",
)
@click.option(
    "--content-dir",
    "content_override",
    default=None,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="With --by-element: the markdown tree whose Standards are read (default: "
    "config's zardoz.content_dir, else docs/).",
)
@report_out_option("coverage")
def coverage_cmd(
    topics_path: Path,
    controls_paths,
    baseline: str | None,
    segment_slug: str | None,
    show_all: bool,
    strict: bool,
    as_json: bool,
    by_element: bool,
    content_override: Path | None,
    out: Path | None,
):
    """Report which in-scope controls no topic owns, and which two topics claim.

    Orphaned controls mean nobody is doing the work. Contested controls are
    worse: it looks covered while each owner assumes the other has it. Both
    are pure set arithmetic over the topic registry - no LLM involved.

    With --by-element, each element of every loaded framework instead: bound
    where a Standard sentence citing it binds (must, shall), cited but weak
    where every sentence citing it doesn't (should, may), uncited, or set
    aside by frameworks.scoping or as vacated, so the counts sum to the
    framework's elements. Ids and line numbers only.

    With --out, the ownership report goes to that file as JSON, under a
    header naming what it was made from (`policyforge plan` compares it).
    """
    import dataclasses
    import json as json_mod

    from policyforge.topics.coverage import format_report, unadopted_note
    from policyforge.topics.registry import load_registry

    if by_element and out is not None:
        raise click.UsageError("--out writes the ownership report; drop --by-element or --out.")
    if by_element:
        _coverage_by_element(
            controls_paths,
            content_override,
            show_all=show_all,
            as_json=as_json,
            refused=[
                flag
                for flag, given in (
                    ("--baseline", baseline),
                    ("--segment", segment_slug),
                    ("--strict", strict),
                )
                if given
            ],
        )
        return
    if content_override is not None:
        raise click.UsageError("--content-dir is read only with --by-element.")

    # A topic with no owner is what this report exists to show, not a reason to refuse.
    registry = load_registry(topics_path, require_owner=False)
    topics = registry.topics
    report, unadopted = _compute_coverage_report(
        registry,
        controls_paths,
        baseline=baseline,
        segment_slug=segment_slug,
    )

    scope = _scope_report(topics)
    if as_json or out is not None:
        document = dataclasses.asdict(report)
        if scope is not None:
            document["scope_facts"] = dataclasses.asdict(scope)
    if out is not None:
        from policyforge.reports import write_report

        write_report(
            out,
            "coverage",
            document,
            coverage_inputs(topics_path, controls_paths, baseline=baseline, segment=segment_slug),
        )
        say(f"Wrote the coverage report -> {out.as_posix()}")
    elif as_json:
        say(json_mod.dumps(document, indent=2))
    else:
        say(format_report(report, show_all=show_all))
        if scope is not None:
            from policyforge.topics.scope_report import format_scope

            for line in format_scope(scope):
                say(line)
        # Named, not silently absent. A catalog excluded from the
        # denominator because nobody anchors it is a fact the reader should
        # be able to act on, not a gap in the report.
        for line in unadopted_note(unadopted):
            say(line)

    if strict and not report.is_clean:
        raise SystemExit(1)


def coverage_inputs(
    topics_path: Path, controls_paths, *, baseline: str | None = None, segment: str | None = None
) -> dict[str, str]:
    """What `coverage --out` records and `plan` compares (984): the registry,
    the catalog set as `resolve_catalogs` names it, and the rest
    `reports.report_inputs` takes for every report."""
    from policyforge.reports import report_inputs

    config = load_config_or_empty()
    return report_inputs(
        "coverage",
        config=config,
        catalogs=resolve_catalogs(controls_paths, config=config, echo=False),
        files={"topics": topics_path},
        args={"baseline": baseline, "segment": segment},
    )


def _coverage_by_element(
    controls_paths, content_override, *, show_all: bool, as_json: bool, refused: list[str]
) -> None:
    """`coverage --by-element` (175): `topics.elements` over every loaded
    catalog and the Standards of the content tree. `refused` is the flags
    given that it doesn't read: each scopes the ownership report, so it is
    refused rather than ignored."""
    import dataclasses
    import json as json_mod

    from policyforge.topics.coverage import ScopingError
    from policyforge.topics.elements import element_report, format_elements
    from policyforge.topics.satisfies import selected_documents

    if refused:
        raise click.UsageError(
            f"--by-element reports every loaded framework's elements and doesn't take "
            f"{', '.join(refused)}."
        )
    content_dir = _content_dir(content_override)
    try:
        documents = selected_documents(
            content_dir,
            every=True,
            on_problem=lambda problem: say(f"  ! {problem}", err=True),
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    # Whole (982): `element_report` classifies each level itself and names
    # what the scope leaves out.
    controls = load_catalogs(resolve_catalogs(controls_paths), whole=True)
    try:
        report = element_report(controls, documents, content_dir=content_dir.as_posix())
    except ScopingError as exc:
        raise click.UsageError(str(exc)) from exc
    if as_json:
        say(json_mod.dumps(dataclasses.asdict(report), indent=2))
    else:
        say(format_elements(report, show_all=show_all))


def _configured_baseline(config: dict) -> str | None:
    """The 800-53 baseline config sets: `system.overall_categorization`, the
    FIPS 199 high-water mark `ssp` reads (`SystemInfo.baseline_hint`), or
    None when it is unset. Not `program.baseline`, which says whether an
    assessed baseline applies (it keeps two topics in the registry), not at
    which level."""
    return configured_baseline(config)


def _coverage_line(registry, controls_paths, config: dict) -> str:
    """`coverage`'s counts for the configured baseline, from the code
    `coverage` runs on the registry `matrices` read, which refused before this
    if it doesn't parse (755). Never a count of its own (#552). A refusal of a
    categorization that is no baseline is a state a correct configuration can be
    in on a built program, and the line gives the reason in `coverage`'s words.
    Any other refusal is the command's, so it exits 2 and writes nothing
    (product's ruling 7902). A topic with no owner is a state too, between
    `discover` and a person naming the team, and `coverage` reports it (product's
    ruling at 771), so the line names it. It lists the ownerless topics; it doesn't
    say they account for every orphaned control."""
    from policyforge.topics.coverage import owned_share

    instrument = "Coverage (`policyforge coverage`"
    try:
        baseline = _configured_baseline(config)
    except click.UsageError as exc:
        why = exc.format_message()
        return f"{instrument}): not reported. It refuses: {' '.join(why.split())}"
    report, _unadopted = _compute_coverage_report(registry, controls_paths, baseline=baseline)
    ownerless = report.unowned_topics
    verb = "has" if len(ownerless) == 1 else "have"
    named = f": {', '.join(ownerless)} {verb} no owner" if ownerless else ""
    return (
        f"{instrument}, {report.scope}): owned {len(report.covered)} of "
        f"{len(report.in_scope)}{owned_share(report)}; {len(report.orphaned)} orphaned{named}; "
        f"{len(report.contested)} contested."
    )


@declares(calls_model=False, writes=("output",))
@cli.command("matrices")
@click.option(
    "--out",
    default="output/matrices.md",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="The markdown file to write.",
)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
@controls_option("Path to a controls.json for the Coverage line, as `coverage` takes it.")
@click.option(
    "--crosswalk",
    "crosswalk_path",
    default="data/frameworks/crosswalk.json",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="The crosswalk `policyforge map` builds. Without it the Coverage line says not built.",
)
@click.option(
    "--content-dir",
    "content_override",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="The content tree each topic's documents are looked for in "
    "(default: zardoz.content_dir in config, else docs/).",
)
def matrices_cmd(
    out: Path,
    topics_path: Path,
    controls_paths,
    crosswalk_path: Path,
    content_override: Path | None,
):
    """Write the program's tables as one markdown file, with no model call.

    Topics (owner, review cadence, Policy group, anchored controls, and each
    document's path where it is written), Teams (`org.teams`), Tool roles
    (`org.vendors`) and a Coverage line, read from config and the topic
    registry. A blank stays blank, shown as the documents' placeholder for it,
    and counted. The Coverage line is what `policyforge coverage` reports for
    the baseline `system.overall_categorization` sets (all controls when it is
    unset), or why it refuses a categorization that is no baseline; without
    the crosswalk `policyforge map` builds, it says not built. Any other
    refusal fails the command, which then writes nothing.
    """
    from policyforge.config import resolve_config_path
    from policyforge.textfile import write_text_lf
    from policyforge.topics.matrices import render_matrices
    from policyforge.topics.registry import load_registry

    # The registry before the catalog set, which prints a line, as a registry that
    # doesn't parse refuses in one (755). No catalog set, or an unknown name, still
    # exits 2 before anything is written (#176).
    registry = load_registry(topics_path, require_owner=False)
    controls_paths = resolve_catalogs(controls_paths)
    config = load_config_or_empty()
    if crosswalk_path.exists():
        coverage_line = _coverage_line(registry, controls_paths, config)
    else:
        coverage_line = (
            f"Coverage (`policyforge coverage`): not built. There is no crosswalk at "
            f"{crosswalk_path.as_posix()}; `policyforge map` builds it."
        )
    from policyforge.reports import stamped_markdown

    config_path = resolve_config_path()
    config_label = config_path.as_posix() + ("" if config_path.exists() else ", absent")
    content_dir = _content_dir(content_override)
    markdown = render_matrices(
        registry,
        config,
        config_label=config_label,
        topics_label=topics_path.as_posix(),
        content_dir=content_dir,
        coverage_line=coverage_line,
    )
    inputs = matrices_inputs(
        topics_path,
        controls_paths,
        crosswalk_path=crosswalk_path,
        content_dir=content_dir,
        config_label=config_label,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(out, stamped_markdown(markdown, "matrices", inputs))
    say(f"Wrote the program matrices -> {out}")


def matrices_inputs(
    topics_path: Path,
    controls_paths,
    *,
    crosswalk_path: Path,
    content_dir: Path,
    config_label: str,
) -> dict[str, str]:
    """What `matrices` records in its file and `plan` compares (984): the
    registry, the catalog set the Coverage line counts, the crosswalk whose
    presence that line reads, the content tree each topic's documents are
    looked for in, the config file the tables name, and the rest
    `reports.report_inputs` takes for every report."""
    from policyforge.reports import report_inputs

    config = load_config_or_empty()
    return report_inputs(
        "matrices",
        config=config,
        catalogs=resolve_catalogs(controls_paths, config=config, echo=False),
        files={"topics": topics_path, "crosswalk": crosswalk_path, "content": content_dir},
        args={"config": config_label, "topics": topics_path.as_posix()},
    )


@declares(calls_model=False, writes=("nothing",))
@cli.command("history")
@click.option(
    "--tier",
    # Every tier a writer records under (`HISTORY_TIERS`). "confluence" is the
    # stream `edit-topic --host` writes into, keyed by page-title slug rather
    # than document name; "synthesis" is a synthesis file `build --rebuild` or
    # `parameters --fill` replaced. Without them here, those commands
    # recorded history this one could not display.
    type=click.Choice(list(HISTORY_TIERS)),
    default=None,
    help="Document tier. With --name, that document's versions; without it, the tier's streams.",
)
@click.option(
    "--name",
    default=None,
    help="Document slug/filename stem - the stem of the file `policyforge generate` "
    "wrote via --out (e.g. 'authenticator-mgmt' for authenticator-mgmt.md), "
    "or for --tier confluence, the page title "
    "slugified (e.g. 'access-control-standard').",
)
@click.option(
    "--stream",
    default=None,
    help="One stream by the slug the listing prints, exactly (e.g. 'standard/access'), "
    "whatever its shape: how to open a record an older version wrote with no tier or "
    "under 'document/'. Replaces --tier and --name.",
)
@click.option(
    "--history-dir",
    default=_DEFAULT_HISTORY_DIR,
    type=click.Path(path_type=Path),
    help="Where local version history is recorded (default: output/.history).",
)
@click.option(
    "--diff",
    "diff_range",
    default=None,
    help="Show a unified diff between two versions instead of listing them: 'N:M' for "
    "specific version numbers (e.g. '2:3'), or 'latest' for the two most recent versions.",
)
@click.option(
    "--since",
    default=None,
    help="Only versions recorded on or after this ISO date or time (e.g. "
    "'2026-10-01'), read as UTC, the zone the history records in. With "
    "--tier and --name, that document's versions since then; otherwise, "
    "the streams whose latest version is since then.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit version history as JSON instead of text.",
)
def history_cmd(
    tier: str | None,
    name: str | None,
    stream: str | None,
    history_dir: Path,
    diff_range: str | None,
    since: str | None,
    as_json: bool,
):
    """List (or diff) the locally recorded version history for one document;
    without --stream or both --tier and --name, list the documents that have one."""
    from policyforge.history.version_store import (
        HistoryReport,
        StreamListing,
        diff_versions,
        list_streams,
        load_history,
        parse_since,
        stream_slug,
    )

    if stream is not None and (tier is not None or name is not None):
        raise click.UsageError("--stream names the whole stream; drop --tier and --name.")
    if as_json and diff_range is not None:
        raise click.UsageError("--diff prints a diff, not JSON; drop one of them.")

    since_at = None
    if since is not None:
        if diff_range is not None:
            raise click.UsageError("--since filters a listing; --diff already names its versions.")
        try:
            since_at = parse_since(since)
        except ValueError as exc:
            raise click.UsageError(
                f"--since must be an ISO date or time (e.g. '2026-10-01'), got {since!r}."
            ) from exc
    after = f" since {since}" if since is not None else ""

    if stream is None and (tier is None or name is None):
        if diff_range is not None:
            raise click.UsageError("--diff needs --stream, or both --tier and --name.")
        streams = list_streams(
            history_dir,
            tier=tier,
            name=_checked_slug(name) if name is not None else None,
            since=since_at,
        )
        listing = StreamListing(streams)
        if as_json:
            say(listing.as_json())
        elif not streams:
            say(f"No recorded history{after} in {history_dir}.")
        else:
            say(listing.format_text())
        return

    slug = stream if stream is not None else stream_slug(tier, _checked_slug(name))
    try:
        records = load_history(history_dir, slug)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if not records:
        if as_json:
            say(HistoryReport(slug, []).as_json())
            return
        say(f"No recorded history for {slug!r} in {history_dir}.")
        return

    if since_at is not None:
        records = [r for r in records if parse_since(r.timestamp) >= since_at]
        if not records:
            if as_json:
                say(HistoryReport(slug, []).as_json())
                return
            say(f"No version of {slug!r} recorded{after}.")
            return

    if diff_range is not None:
        if diff_range == "latest":
            if len(records) < 2:
                raise click.UsageError(f"{slug!r} only has one recorded version — nothing to diff.")
            v1, v2 = records[-2].version, records[-1].version
        else:
            try:
                v1_str, v2_str = diff_range.split(":", 1)
                v1, v2 = int(v1_str), int(v2_str)
            except ValueError as exc:
                raise click.UsageError(
                    f"--diff must be 'N:M' or 'latest', got {diff_range!r}."
                ) from exc
        say(diff_versions(history_dir, slug, v1, v2))
        return

    report = HistoryReport(slug, records)
    say(report.as_json() if as_json else report.format_text())


@declares(calls_model=False, writes=("nothing",))
@cli.command("drift")
@click.option(
    "--controls",
    "controls_path",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="The updated catalog. Compared against its committed version unless --old says otherwise.",
)
@click.option(
    "--old",
    "old_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Explicit previous catalog. Without it, the version git has.",
)
@click.option(
    "--revision",
    default="HEAD",
    show_default=True,
    help="Git revision to compare against when --old is not given.",
)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Registry, to say which topics a change reaches.",
)
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Content tree, to say which documents cite a changed control.",
)
@click.option(
    "--parameters",
    "parameters_path",
    default=Path("config/parameters.yaml"),
    type=click.Path(path_type=Path),
    help="Ledger, to say which recorded decisions a change reaches.",
)
@click.option("--detail", is_flag=True, help="Show the changed lines of each control statement.")
@click.option(
    "--fail-on-change",
    is_flag=True,
    help="Exit non-zero when anything substantive changed or a mapping moved. "
    "For a scheduled job that should open an issue rather than pass quietly.",
)
@click.option(
    "--fail-on-any-change",
    is_flag=True,
    help="Exit non-zero on any change to the catalog, editorial included: a "
    "reworded title or discussion, a moved mapping, a changed requirement. "
    "For comparing an upstream release with the catalog you ship, where a "
    "change of any class is one you have not taken. A catalog's version stamp "
    "and source address are not compared.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the drift report as JSON instead of a text summary.",
)
def drift_cmd(
    controls_path: Path,
    old_path: Path | None,
    revision: str,
    topics_path: Path,
    content_dir: Path | None,
    parameters_path: Path,
    detail: bool,
    fail_on_change: bool,
    fail_on_any_change: bool,
    as_json: bool,
):
    """Report what a framework update changed, and what it reaches.

    A catalog bump touches a few dozen controls out of a thousand, and behind
    those sit a handful of your topics and a smaller handful of your
    documents. Everything else is unaffected and should stay unread.

    Run the ETL, then run this - the ETL overwrites the catalog in place and
    git is still holding the version you had, so no snapshot is needed:

    \b
        policyforge etl-oscal
        policyforge drift --controls data/frameworks/nist-800-53-r5/controls.json

    A catalog whose mappings come from a separate step keeps them when it is
    re-parsed in place. A fresh parse written somewhere else has none until
    that step runs on it, and every mapping would report as moved. For the
    HIPAA Security Rule, attach the crosswalk before comparing:

    \b
        policyforge etl-hipaa --out tmp/hipaa.json
        policyforge etl-hipaa-crosswalk --controls tmp/hipaa.json
        policyforge drift --controls tmp/hipaa.json \\
            --old data/frameworks/hipaa-security-rule/controls.json

    A change to the mappings alone is reported on its own line: the
    requirement text is unchanged, so it reaches no topic, but it moves the
    crosswalk, so --fail-on-change fails on it.

    An editorial change leaves --fail-on-change at zero. Comparing an
    upstream release with the shipped catalog, use --fail-on-any-change,
    which fails on a change of any class and still prints which one it was.
    """
    from policyforge.frameworks.drift import analyze_drift, load_previous
    from policyforge.ingest.schema import load_controls

    new_controls = load_controls(controls_path)

    if old_path is not None:
        old_controls = load_controls(old_path)
    else:
        old_controls = load_previous(controls_path, revision=revision)
        if old_controls is None:
            raise click.UsageError(
                f"Could not read {controls_path} at {revision} from git, so there is "
                "nothing to compare against. Pass --old with the previous catalog, or "
                "commit the current one first so the next update has a baseline."
            )

    from policyforge.topics.registry import registry_if_readable

    registry, unreadable = registry_if_readable(topics_path, require_owner=False)
    if unreadable is not None:
        # On stderr under --json, which prints one document on stdout.
        say(f"  ({unreadable.refusal} Topics not assessed.)", err=as_json)
    topics = registry.topics if registry is not None else []
    topics_assessed = registry is not None

    decisions = {}
    if parameters_path.exists():
        from policyforge.parameters.ledger import load_ledger

        decisions = load_ledger(parameters_path)

    root = _content_dir(content_dir) if content_dir is not None else None
    if root is None:
        default_root = _content_dir(None)
        root = default_root if default_root.exists() else None

    # The hub's crosswalk (80's ruling on #377): every catalog this
    # installation loads, so a change reaches documents citing another
    # catalog through that catalog's mapping to 800-53. Only what is loaded:
    # a catalog nobody configured reaches nothing. The diffed catalog comes
    # from its two versions, not from disk twice.
    from policyforge.frameworks.registry import discover
    from policyforge.mapping.crosswalk import build_crosswalk

    diffed = Path(controls_path).resolve()
    others = [
        f.controls_path
        for f in discover(load_config_or_empty())
        if f.has_controls and Path(f.controls_path).resolve() != diffed
    ]
    loaded = [*load_catalogs(others, whole=True), *old_controls, *new_controls]
    crosswalk = build_crosswalk(loaded)
    # Every id each loaded catalog has: what "this citation resolves" asks.
    from policyforge.mapping.crosswalk import normalize_framework
    from policyforge.topics.anchoring import families_for

    catalogs: dict[str, set[str]] = {}
    for control in loaded:
        ids = catalogs.setdefault(normalize_framework(control.framework), set())
        ids.add(control.control_id)
        ids.update(e.enhancement_id for e in control.enhancements)
        ids.update(r.requirement_id for r in getattr(control, "requirements", []))

    report = analyze_drift(
        old_controls,
        new_controls,
        topics=topics,
        content_root=root,
        decisions=decisions,
        crosswalk=crosswalk,
        catalogs=catalogs,
        # Each regulatory catalog's declared unit (#423), over what is loaded.
        families=families_for(loaded),
    )
    # The `build` lines `drift` prints must run from here: a registry or ledger
    # that is not at its default path is named in them, or they would look for
    # the default ones and stop.
    import shlex

    options = []
    if Path(topics_path) != Path("config/topics.yaml"):
        options += ["--topics", str(topics_path)]
    if Path(parameters_path) != Path("config/parameters.yaml"):
        options += ["--parameters", str(parameters_path)]
    build_options = "".join(" " + shlex.quote(o) for o in options)
    if as_json:
        say(
            report.as_json(
                build_options=build_options,
                detail=detail,
                assessed={
                    "topics": topics_assessed,
                    "documents": root is not None and root.exists(),
                },
            )
        )
    else:
        say(report.format_report(detail=detail, build_options=build_options))
        if root is None:
            say("")
            say(
                "  (no content tree found, so no documents were assessed — pass "
                "--content-dir to include them)"
            )

    if fail_on_change and report.needs_review:
        raise SystemExit(1)
    if fail_on_any_change and report.changes:
        raise SystemExit(1)


@declares(calls_model=False, writes=("config", "content", "output"))
@cli.command("parameters")
@controls_option("Framework controls.json to read parameters from. Repeatable.")
@click.option(
    "--ledger",
    "ledger_path",
    default=Path("config/parameters.yaml"),
    type=click.Path(path_type=Path),
    help="Where decisions are recorded.",
)
@click.option(
    "--baseline",
    type=click.Choice(["low", "moderate", "high"]),
    default=None,
    help="Only controls in this baseline. A thousand parameters is not a "
    "to-do list; the ones you must answer for are.",
)
@click.option(
    "--topics",
    "topics_path",
    default=None,
    type=click.Path(path_type=Path),
    help="Only controls your topic registry anchors - the narrowest useful scope.",
)
@click.option(
    "--group",
    is_flag=True,
    help="Summarize by the kind of value being decided (frequency, personnel "
    "or roles) rather than listing every parameter.",
)
@click.option(
    "--init",
    "init",
    is_flag=True,
    help="Write a ledger covering every in-scope parameter, preserving any "
    "decisions already recorded.",
)
@click.option(
    "--fill",
    "fill_paths",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="Write each decided value into these drafted documents (files, or "
    "directories of .md), where a token names its key. Shows each sentence "
    "first; writes only with --apply. Repeatable.",
)
@click.option("--apply", is_flag=True, help="With --fill: write the fill the plan shows.")
@click.option(
    "--history-dir",
    default=_DEFAULT_HISTORY_DIR,
    type=click.Path(path_type=Path),
    help="With --fill --apply: where each document's text before and after the fill is recorded.",
)
def parameters_cmd(
    controls_paths,
    ledger_path: Path,
    baseline: str | None,
    topics_path: Path | None,
    group: bool,
    init: bool,
    fill_paths: tuple[Path, ...],
    apply: bool,
    history_dir: Path,
):
    """Record one decided value per organization-defined parameter.

    SP 800-53 does not say how often to review accounts - it says
    [Assignment: organization-defined frequency] and leaves it to you, 1,210
    times across the catalog. Today those get decided implicitly inside
    generated prose, by a model with no memory of what it chose for the
    neighboring control, so the Access Control Standard says quarterly and
    the SSP says annually and nobody decided anything.

    A value recorded here is substituted into the control text before
    synthesis, so every document drawn from that control agrees, and the
    reasoning stays next to the value where an assessor can find it.

    A document drafted before a value was decided carries the parameter's
    token, `[Label]{AC-2/frequency}`; `--fill` writes the value there, by key.
    """
    if apply and not fill_paths:
        raise click.UsageError("--apply writes a fill: name the documents with --fill.")
    if fill_paths:
        if init or group or baseline or topics_path is not None or controls_paths:
            raise click.UsageError(
                "--fill reads the ledger and the documents only: it takes no --init, "
                "--group, --baseline, --topics or --controls."
            )
        _fill(fill_paths, ledger_path, apply=apply, history_dir=history_dir)
        return

    from policyforge.parameters.ledger import build_report, load_ledger, render_ledger

    # The registry before the catalog set, which prints a line, as a registry that
    # doesn't parse refuses in one (755).
    topics = None
    if topics_path is not None:
        from policyforge.topics.registry import load_registry

        topics = load_registry(topics_path, require_owner=False).topics

    controls_paths = resolve_catalogs(controls_paths)
    controls = load_catalogs(controls_paths)

    if baseline:
        controls = [c for c in controls if c.baseline and baseline in c.baseline.lower()]
    if topics is not None:
        # In catalog spelling already (#188), so no case rule of its own.
        anchored = {control_id for topic in topics for control_id in topic.nist_controls}
        # The one rule for what a topic reaches (#377), over the catalogs
        # loaded here: an anchor claims its own catalog's children (AC-2 brings
        # AC-2(1)), and a catalog topics do not anchor is reached through its
        # crosswalk to 800-53 (80's ruling (B) on #377). This used a bare
        # `split("(")`, which reached FedRAMP by id shape and 800-171 not at
        # all; and coverage's old `parent_of`, which read no framework, claimed
        # 72 Playbook rows when swapped in (#318). A topic owns nothing in the
        # Playbook, and `topic_keys` reads the framework, so it claims none.
        from policyforge.mapping.crosswalk import build_crosswalk
        from policyforge.topics.anchoring import topic_keys

        crosswalk = build_crosswalk(controls)
        controls = [
            c for c in controls if set(topic_keys(c.control_id, c.framework, crosswalk)) & anchored
        ]

    if not controls:
        raise click.UsageError("No controls in scope — check --baseline and --topics.")

    decisions = load_ledger(ledger_path)
    report = build_report(controls, decisions)

    if init:
        from policyforge.textfile import write_text_lf

        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_lf(ledger_path, render_ledger(report.parameters, decisions))
        say(
            f"Wrote {ledger_path} with {len(report.parameters)} parameter(s); "
            f"{len(report.decided)} decision(s) preserved."
        )
        say("")

    say(report.format_report(group=group))
    if report.undecided and not init:
        say("")
        say(
            f"Run with --init to scaffold {ledger_path} with every one of them, "
            "then fill in the values you can defend."
        )


def _fill_documents(paths) -> list[Path]:
    """Each file named, and every `.md` under each directory named, in order,
    once. A hidden directory (`output/.history`) is skipped: what is in it is
    a record, not a document."""
    found: dict[Path, Path] = {}
    for path in paths:
        if path.is_dir():
            for document in sorted(path.rglob("*.md")):
                hidden = any(part.startswith(".") for part in document.relative_to(path).parts)
                if document.is_file() and not hidden:
                    found.setdefault(document.resolve(), document)
        else:
            found.setdefault(path.resolve(), path)
    return list(found.values())


def _directory_tier(path: Path, root: Path | None = None) -> str:
    """The tier the first directory under the project's content root names
    (`docs/<tier>/...`, in any case, however deep the file sits below it), and
    nothing else: not another directory in the path, not an ancestor of the
    root, not a directory outside the project (product's 9414 on PR 690), so
    where the project sits on disk never gives a loose file a tier. A file
    under the synthesis directory `build` writes to by default
    (`output/synthesis`) is the synthesis tier. The root is the one the other
    commands use (`zardoz.content_dir`, else `docs/`), unless the caller was
    given a tree of its own (`root`). The content tree also
    reads a tier from a deeper directory (`topic/standards/current.md`); the
    fill does not, so a file there with no frontmatter tier has none here."""
    from policyforge.content.tree import TIER_DIRS
    from policyforge.history.version_store import SYNTHESIS_TIER

    resolved = path.resolve()
    if resolved.is_relative_to(_DEFAULT_SYNTHESIS_DIR.resolve()):
        return SYNTHESIS_TIER
    # Outside the `try`: a config that doesn't parse is a `ConfigError`, which is
    # a `ValueError`, and would read as "outside the root" (quality on PR 690).
    root = (root if root is not None else _content_dir(None)).resolve()
    try:
        below = resolved.relative_to(root)
    except ValueError:
        return ""
    if len(below.parts) < 2:
        return ""
    return TIER_DIRS.get(below.parts[0].lower(), "")


def _history_slug(
    path: Path, text: str, *, nothing: str = "Nothing is filled.", root: Path | None = None
) -> str:
    """The slug `generate` records the document under: `<tier>/<stem>`. The
    tier is the frontmatter's, else the first directory under the content
    root's (`_directory_tier`), lowercased as `stream_slug` does. A file with no
    tier, or a tier outside `HISTORY_TIERS` once lowercased (`guideline`;
    `Policy` is `policy`), is refused: a record under a tier `history --tier`
    does not offer is one it cannot open (680). `nothing` ends the refusal:
    what the command refused to do; `root`, the content tree the caller was
    given, when it was given one."""
    import yaml

    from policyforge.content.tree import TIER_DIRS
    from policyforge.history.version_store import stream_slug
    from policyforge.textfile import loads_frontmatter

    try:
        tier = str(loads_frontmatter(text).metadata.get("tier") or "")
    except (ValueError, yaml.YAMLError):
        tier = ""
    tier = tier or _directory_tier(path, root)
    if not tier:
        raise click.UsageError(
            f"{path} names no tier in its frontmatter and is not under a tier directory "
            f"({', '.join(sorted(TIER_DIRS))}) of the content root, or under "
            f"{_DEFAULT_SYNTHESIS_DIR.as_posix()}, so its history could not be recorded under "
            f"a name `history` opens. Give the file a `tier`. {nothing}"
        )
    if tier.lower() not in HISTORY_TIERS:
        raise click.UsageError(
            f"{path} names the tier {tier!r} in its frontmatter, and `history --tier` opens "
            f"only {', '.join(HISTORY_TIERS)}, so its history could not be recorded under a "
            "name `history` opens. Correct the tier, or remove it from the frontmatter to "
            f"take the directory's. {nothing}"
        )
    return stream_slug(tier, path.stem)


def _fill(paths, ledger_path: Path, *, apply: bool, history_dir: Path) -> None:
    """`parameters --fill`: every document's plan before anything is written,
    and with `apply` the write (240 part 2; 80's rulings 6996 and 7546)."""
    import yaml

    from policyforge.content.provenance import EDITED, NO_HASH, UNEDITED, UNSTAMPED
    from policyforge.history.version_store import (
        SYNTHESIS_TIER,
        load_history,
        record_document,
        record_version,
    )
    from policyforge.parameters.fill import plan_fill, written_text
    from policyforge.parameters.ledger import load_ledger
    from policyforge.textfile import normalize_newlines, replace_bytes

    # Which stamp branch a document falls in, as the plan must say (80's 7546).
    branch = {
        UNEDITED: "unedited: stamp re-recorded after the write",
        EDITED: "edited by hand: stamp untouched, build keeps holding it",
        NO_HASH: "no recorded body hash: stamp untouched, build keeps holding it",
        UNSTAMPED: "not stamped by generate: stamp untouched, build keeps holding it",
    }
    try:
        decisions = load_ledger(ledger_path)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        raise click.ClickException(
            f"{ledger_path} couldn't be read, so nothing is filled: {' '.join(str(exc).split())}"
        ) from exc
    documents = _fill_documents(paths)
    if not documents:
        raise click.UsageError(f"No .md document under {', '.join(map(str, paths))}.")
    # Every document is read and planned before any is written, so one that
    # can't be read stops the run with nothing changed.
    plans = []
    for path in documents:
        try:
            # As written, line endings kept: the fill changes only the tokens'
            # bytes of a document whose stamp it leaves (1d on PR 554).
            raw = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise click.UsageError(
                f"{path} can't be read as UTF-8 text ({exc}), so nothing is filled."
            ) from exc
        plans.append((path, plan_fill(raw, decisions)))

    decided = sum(1 for decision in decisions.values() if decision.decided)
    say(
        f"Fill from {ledger_path} ({decided} decided value(s)) into {len(documents)} "
        "document(s)" + ("." if apply else "; this is the plan, and nothing is written.")
    )
    for path, plan in plans:
        if not (plan.substitutions or plan.undecided or plan.unread):
            continue
        if plan.substitutions:
            say(f"\n{path}: {len(plan.substitutions)} value(s); {branch[plan.state]}")
        else:
            say(f"\n{path}: nothing to fill")
        for substitution in plan.substitutions:
            say(f"  line {substitution.line}: {substitution.key} = {substitution.value}")
            say(f"    now:    {substitution.before}")
            say(f"    filled: {substitution.after}")
        if plan.undecided:
            say(f"  undecided, left as written: {', '.join(plan.undecided)}")
        if plan.unread:
            say(
                f"  {len(plan.unread)} key brace(s) not read as a token, left as written: "
                + ", ".join(f"line {line} {brace}" for line, brace in plan.unread)
            )

    filled = [(path, plan) for path, plan in plans if plan.substitutions]
    if not filled:
        say("\nNothing to fill: no token in these documents names a decided key.")
        return
    # Named and opened in the store before anything is written, so a file that
    # can't be recorded (a tier history does not open, a name that would leave
    # the store) stops the run with nothing changed (680).
    slugs = {path: _history_slug(path, plan.text) for path, plan in filled}
    for slug in slugs.values():
        try:
            load_history(history_dir, slug)
        except ValueError as exc:
            raise click.UsageError(f"{exc} Nothing is filled.") from exc
    values = sum(len(plan.substitutions) for _, plan in filled)
    say(f"\n{len(filled)} document(s), {values} value(s).")
    # Measured on 200's two-segment project: three decisions made, the fill
    # applied, and `build --dry-run` planned every synthesis ("decisions
    # changed") and every document after it, 0 held.
    say(
        "The ledger is also an input of `synthesize`, so the next `build` re-synthesizes "
        "each topic whose decisions changed and redrafts its unedited documents, as it "
        "would without the fill."
    )
    if not apply:
        say(
            "Check that each sentence asks for the parameter its key names, then run "
            "again with --apply to write them."
        )
        return
    for path, plan in filled:
        slug = slugs[path]
        # A Standard's, Policy's, Procedure's or plan's versions are its body
        # (1020); a synthesis file's are the file whole.
        whole = slug.split("/", 1)[0] == SYNTHESIS_TIER
        record = record_version if whole else record_document
        kept = record(
            history_dir,
            slug,
            plan.text,
            source="replaced-by-fill",
            metadata={"path": str(path), "replaced_by": "parameters --fill --apply"},
        )
        text = written_text(plan)
        replace_bytes(path, text.encode("utf-8"))
        record(
            history_dir,
            slug,
            normalize_newlines(path.read_text(encoding="utf-8")),
            source="parameters-fill",
            metadata={"path": str(path), "filled": [s.key for s in plan.substitutions]},
        )
        before = (
            f"its text before the fill is {slug!r} v{kept.version} in {history_dir}"
            if kept is not None
            else f"its text before the fill was already {slug!r}'s latest version in {history_dir}"
        )
        say(f"Wrote {path} ({len(plan.substitutions)} value(s)); {before}.")


@declares(calls_model=False, writes=("nothing",))
@cli.command("frameworks")
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit JSON instead: each catalog's id, name, version, license, key, whether a "
    "manifest declares it and its path; the license findings; the key collisions; "
    "`ok`, what the exit status says about the findings; and `folders`, each catalog "
    "folder `init` lays out, public and bring-your-own, as parsed (with its version "
    "and pin), readme-only (with the README's path, and nothing of the catalog) or "
    "missing.",
)
def frameworks_cmd(as_json: bool):
    """List the framework catalogs on disk, and their license position.

    A catalog is public domain or it is licensed, and that decides which
    repository may hold a copy of it. This repository may hold only the
    former; your own private repository can very often hold both, because
    your MyCSF or GovRAMP license permits internal use.

    Licensed content committed to a repository that has not declared the
    right to hold it is reported as an error - set
    `frameworks.allow_licensed_in_repo: true` in config.yaml if your license
    permits yours to carry it.
    """
    from policyforge.frameworks.registry import (
        NO_FRAMEWORKS,
        check_licenses,
        framework_records,
    )

    config = load_config_or_empty()

    if as_json:
        import json as json_mod

        said = framework_records(config)
        say(json_mod.dumps(said, indent=2))
        if not said["frameworks"]:
            say(NO_FRAMEWORKS, err=True)
        if not said["frameworks"] or not said["ok"]:
            raise SystemExit(1)
        return

    report = check_licenses(config)
    if not report.frameworks:
        # Non-zero: a listing that finds nothing is not a success a script
        # should pass on.
        say(NO_FRAMEWORKS, err=True)
        raise SystemExit(1)

    say(report.format_report())
    # Where declarations are inspected is where their prose collisions are
    # shown (80 on #347): facts for the user to judge, never a failure.
    from policyforge.frameworks.registry import key_collisions, name_splits

    facts = key_collisions(config) + name_splits(config)
    if facts:
        say("")
        say("Framework keys worth a look:")
        for fact in facts:
            say(f"  {fact}")
    if report.allowed:
        say("")
        say(
            "This repository declares `allow_licensed_in_repo: true`, so committing "
            "licensed catalogs here is permitted by your own configuration. That is a "
            "statement about your license, not a check of it."
        )
    if not report.ok:
        raise SystemExit(1)


@declares(calls_model=False, writes=("nothing",))
@cli.command("roles")
@click.option(
    "--kind",
    type=click.Choice(["vendors", "teams", "all"]),
    default="all",
    show_default=True,
    help="Which taxonomy to list.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit JSON instead: each role's kind (tool or team), key, label, placeholder, "
    "description and typical families, the control families the role typically "
    "appears in, from the engine's own table and the same on every project; and "
    "`unkeyed`, the org.vendors key whose list holds tools fitting no role "
    "(null with --kind teams).",
)
def roles_cmd(kind: str, as_json: bool):
    """List the tool and team roles config can assign.

    These keys go under `org.vendors` and `org.teams` in config.yaml, and
    naming a role is what makes substitution deterministic: the generator is
    told what a tool is *for* rather than inferring it from a product name,
    and every placeholder for a filled role is then replaced exactly.

    The lists are not exhaustive. They cover what NIST 800-53 and HIPAA
    Security Rule procedures actually reference; a tool fitting none of them
    goes in the list under `org.vendors.other`, beside the roles, or in a
    plain list.
    """
    from policyforge.org.roles import (
        TEAM_ROLES,
        UNKEYED_VENDORS_KEY,
        VENDOR_ROLES,
        role_records,
    )

    wanted = {"vendors": ("Tool",), "teams": ("Team",), "all": ("Tool", "Team")}[kind]
    if as_json:
        import json as json_mod

        say(json_mod.dumps(role_records(kind), indent=2))
        return
    for title, roles in (("Tool", VENDOR_ROLES), ("Team", TEAM_ROLES)):
        if title not in wanted:
            continue
        say(f"{title} roles ({len(roles)}):")
        width = max(len(key) for key in roles)
        for key, role in roles.items():
            families = f"  [{', '.join(role.families)}]" if role.families else ""
            say(f"  {key.ljust(width)}  {role.placeholder}{families}")
            say(f"  {' ' * width}  {role.description}")
        say("")

    say("Assign them like this:")
    say("    org:")
    say("      vendors:")
    say("        identity_provider: Okta")
    say("        ticketing: Jira")
    say(f"        {UNKEYED_VENDORS_KEY}: [Wiz, Tailscale]   # tools fitting no role")
    say("      teams:")
    say("        identity_access: IAM Engineering")


def require_one_selection(document_paths, topic_names, every: bool) -> None:
    """`satisfies` answers one of three questions, and the shell's `/satisfies` asks here too."""
    from policyforge.topics import satisfies

    try:
        satisfies.require_one_selection(document_paths, topic_names, every)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def select_documents(documents, root: Path, document_paths, topic_names) -> list:
    """The documents a `satisfies` selection names: by path, by topic, else all of them."""
    from policyforge.topics import satisfies

    try:
        return satisfies.select_documents(documents, root, document_paths, topic_names)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def satisfies_inputs(
    topics_path: Path,
    controls_paths,
    *,
    content_dir: Path,
    documents=(),
    topic_names=(),
    every: bool = False,
) -> dict[str, str]:
    """What `satisfies --out` records and `plan` compares (984): the registry,
    the content tree and each named document, the catalog set, what was
    asked for, and the rest `reports.report_inputs` takes for every report."""
    from policyforge.reports import report_inputs

    config = load_config_or_empty()
    named = sorted(Path(path).as_posix() for path in documents)
    return report_inputs(
        "satisfies",
        config=config,
        catalogs=resolve_catalogs(controls_paths, config=config, echo=False),
        files={
            "topics": topics_path,
            "content": content_dir,
            **{f"document:{path}": Path(path) for path in named},
        },
        args={"documents": named, "topics": sorted(topic_names), "all": every},
    )


@declares(calls_model=False, writes=("output",))
@cli.command("satisfies")
@click.argument(
    "document",
    required=False,
    default=None,
    type=click.Path(exists=True, path_type=Path),
)
@click.option(
    "--document",
    "document_paths",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="A single markdown document, by path. Repeatable.",
)
@click.option(
    "--topic",
    "topic_names",
    multiple=True,
    help="Every document of a topic. Repeatable. Matched on a document's frontmatter "
    "topic or its filename slug.",
)
@click.option("--all", "every", is_flag=True, help="Every document in the content tree.")
@click.option(
    "--content-dir",
    "content_override",
    default=None,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="The markdown tree (default: config's zardoz.content_dir, else docs/).",
)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Topic registry (default: config/topics.yaml). Read for a topic's anchors, so "
    "'anchored but cited nowhere' can be reported; the rest works without it.",
)
@controls_option(
    "Path to a controls.json. Repeatable - pass the NIST catalog plus every "
    "framework you want the documents resolved against."
)
@click.option(
    "--strict",
    is_flag=True,
    help="Exit non-zero if any document cites a requirement no loaded catalog has. "
    "A citation pointing nowhere is a defect in the document, so this is the CI gate.",
)
@click.option(
    "--require-reviewed",
    is_flag=True,
    help="Also exit non-zero if any mapping rests on an overlay entry nobody has "
    "reviewed. Separate from --strict: unreviewed is a state of the program, not "
    "an error in the document.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the evidence as JSON instead of a text report.",
)
@report_out_option("satisfies")
def satisfies_cmd(
    document: Path | None,
    document_paths,
    topic_names,
    every: bool,
    content_override: Path | None,
    topics_path: Path,
    controls_paths,
    strict: bool,
    require_reviewed: bool,
    as_json: bool,
    out: Path | None,
):
    """What a published document can be shown against, and how strong the evidence is.

    The assessor's direction of travel, from the page rather than the
    requirement: name a document, by its path or with --document, and this
    reports the requirements it cites, the ones those citations reach through
    the crosswalk, and - separately - the controls its topic claims that
    nothing in the topic actually says.

    The citations in the text are the evidence. A topic anchor is an
    intention, so the two are never added together. Every crosswalked
    mapping says where it came from: the published crosswalk, an overlay row
    somebody reviewed, or an overlay row nobody has. The last are shown and
    marked rather than dropped. No model call and no network.

    The crosswalk is anchored on NIST 800-53 and is walked from the NIST
    requirements a document cites, so a document citing none reaches nothing
    through it - and the report says so rather than printing an empty
    section, which on this command would read as an absence of coverage.

    Two resolution rules worth knowing, because the counts look wrong
    without them. Citing an enhancement counts as citing its control, so a
    topic that cites AC-2(3) is not reported as never mentioning AC-2, and
    one citing Govern 1.1 is not reported as never mentioning Govern 1 - the
    same `parent_of` reading `coverage` uses, and `drift` for the catalogs
    topics anchor. And a topic's anchors are
    answered by its documents together rather than one file at a time, so a
    Policy is not reported as missing anchors its own Procedure cites; the
    report names how much it searched. Under --document, one file is all
    there is to search, and it says so.

    With --out, the evidence goes to that file as JSON, under a header naming
    what it was made from (`policyforge plan` compares it).
    """
    import json as json_mod

    from policyforge.topics.registry import load_registry
    from policyforge.topics.satisfies import (
        as_records,
        documents_evidence,
        format_report,
        gate_failure,
        residual_note,
        selected_documents,
    )

    if document is not None:
        document_paths = (*document_paths, document)

    # Outside the `try`: a config that doesn't read is a `ConfigError`, which is a
    # `ValueError`, and would print as a usage error with the usage block (eng5 on PR 859).
    content_dir = _content_dir(content_override)
    try:
        selected = selected_documents(
            content_dir,
            paths=document_paths,
            topics=topic_names,
            every=every,
            on_problem=lambda problem: say(f"  ! {problem}", err=True),
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    topics = load_registry(topics_path, require_owner=False).topics if topics_path.exists() else []
    controls_paths = resolve_catalogs(controls_paths)
    controls = load_catalogs(controls_paths)

    evidences = documents_evidence(selected, controls, topics)

    if out is not None:
        from policyforge.reports import write_report

        write_report(
            out,
            "satisfies",
            as_records(evidences),
            satisfies_inputs(
                topics_path,
                controls_paths,
                content_dir=content_dir,
                documents=document_paths,
                topic_names=topic_names,
                every=every,
            ),
        )
        say(f"Wrote the satisfies report -> {out.as_posix()}")
    elif as_json:
        say(json_mod.dumps(as_records(evidences), indent=2))
    else:
        say(format_report(evidences))

    if note := residual_note(controls):
        say(note, err=True)

    failure = gate_failure(evidences, strict=strict, require_reviewed=require_reviewed)
    if failure:
        say(failure, err=True)
        raise SystemExit(1)
