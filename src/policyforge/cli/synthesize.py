"""`synthesize`: a topic's controls drafted into one synthesis with a model."""

from __future__ import annotations

from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _AnchorCheck,
    _echo_applied,
    _echo_restoration,
    _echo_unapplied,
    _enforce_catalogs,
    _most_restrictive,
    _out_problem,
    _topic_segments,
    _unanchored,
    budgeted,
    controls_option,
    load_catalogs,
    load_config,
    max_cost_option,
    reads_catalogs_once,
    resolve_catalogs,
    say,
    spend_run,
)
from policyforge.textfile import write_text_lf


def _topic_decisions(unapplied, topic_controls, decisions) -> dict:
    """The ledger decisions a topic's controls name, for the synthesis's
    inputs (392): `{key: the decision as recorded}`, an undecided parameter
    contributing its key only (`None`). Read from the controls BEFORE the
    decisions were applied, since afterwards the parameters are gone."""
    import dataclasses

    from policyforge.parameters.ledger import extract_parameters

    ids = {c.control_id for c in topic_controls}
    named = {}
    for parameter in extract_parameters([c for c in unapplied if c.control_id in ids]):
        decision = decisions.get(parameter.key)
        named[parameter.key] = dataclasses.asdict(decision) if decision is not None else None
    return named


def _reach(synthesis_topic) -> list:
    """The requirements that reached a synthesis topic, sorted: each control's
    framework key, id and the level ids kept. Two topics with one reach send
    the same requirements, whatever order the crosswalk named them in."""
    from policyforge.mapping.crosswalk import normalize_framework

    return sorted(
        [
            normalize_framework(c.framework),
            c.control_id,
            sorted(r.requirement_id for r in c.requirements),
        ]
        for c in synthesis_topic.controls
    )


def _synthesis_reach(
    topic, nist_ids, controls, live, crosswalk_path: Path, children=None, claimed_elsewhere=()
):
    """`(synthesis topic, crosswalk_sha)` for `synthesize` (902 part 3; 80's
    rulings at 12747, 12760 and 12893).

    The topic is built from `live`, the crosswalk over the catalogs this run
    loaded, built as `coverage` builds it, so a licensed catalog `map` leaves
    out of crosswalk.json reaches the synthesis as it reaches coverage; and
    its anchors claim their enhancements' mappings (`children`, less
    `claimed_elsewhere`), as coverage counts them.

    Where crosswalk.json, read as synthesis read it before (the anchors' own
    rows only), reaches the topic's requirements exactly as `live` does, the
    topic built from the file is kept, with the file's digest, as before: the
    two differ only in the order the requirements were named, and that order
    is the prompt's, so a topic whose reach did not change keeps its prompt
    and its stamp and is not re-synthesized. Any other topic, and every topic
    with no file, is stamped with the digest of the requirements that
    reached it.
    """
    import json

    from policyforge.content import inputs as stamped_inputs
    from policyforge.synthesis.merge import build_synthesis_topic

    from_live = build_synthesis_topic(
        topic,
        nist_ids,
        controls,
        live,
        children=children,
        claimed_elsewhere=frozenset(claimed_elsewhere),
    )
    if crosswalk_path.exists():
        try:
            on_disk = json.loads(crosswalk_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise click.ClickException(
                f"{crosswalk_path} can't be read as a crosswalk ({exc}). Rebuild it with "
                "`policyforge map`."
            ) from exc
        from_file = build_synthesis_topic(topic, nist_ids, controls, on_disk, children={})
        if _reach(from_file) == _reach(from_live):
            # The routes are the live reach's (955): the file's are followed
            # without the enhancements', and would read as re-anchored. So is
            # the count of reference statements left out: the file is the
            # processing view (982/15052) and names none of them.
            from dataclasses import replace

            kept = replace(
                from_file, routes=from_live.routes, reference_only=from_live.reference_only
            )
            return kept, stamped_inputs.digest(on_disk)
    return from_live, stamped_inputs.digest({"reach": _reach(from_live)})


def _anchors_sent(anchors, controls) -> list[str]:
    """Which of a topic's `anchors` had their requirement in `controls`, the
    controls that went to the model: an id of a sent control, enhancement or
    level requirement, from a catalog topics anchor. A `--segment`
    synthesis whose catalogs hold no 800-53 sends none of an 800-53 topic's
    anchors, and an enhancement the declared scope left out wasn't sent."""
    from policyforge.topics.satisfies import anchor_ids

    ids = anchor_ids(controls)
    return [a for a in dict.fromkeys(anchors) if a in ids]


@declares(calls_model=True, writes=("output",))
@cli.command("synthesize")
@click.option(
    "--topic-name",
    default=None,
    help="Name of a topic in the registry (config/topics.yaml). Takes its anchor "
    "controls and owning team from there, and records the owner in the output so "
    "`generate` names the real team instead of [Responsible Team].",
)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Topic registry to resolve --topic-name against.",
)
@click.option(
    "--topic",
    default=None,
    help="Ad-hoc topic name, when not using the registry. Requires --nist-controls.",
)
@click.option(
    "--nist-controls",
    default=None,
    help="Comma-separated NIST control IDs anchoring an ad-hoc topic, e.g. IA-5,IA-5(1). "
    "Ignored when --topic-name is given.",
)
@controls_option("Path to a controls.json (one per loaded framework). Repeatable.")
@click.option(
    "--crosswalk",
    "crosswalk_path",
    default=Path("data/frameworks/crosswalk.json"),
    type=click.Path(path_type=Path),
    help="The crosswalk.json `policyforge map` wrote. The crosswalk a topic is "
    "synthesized from is built from the loaded catalogs, as `coverage` builds it; "
    "a topic this file reaches the same way is drafted from the file, so its "
    "request and its recorded inputs stay as they were. Missing is fine.",
)
@click.option(
    "--parameters",
    "parameters_path",
    default=Path("config/parameters.yaml"),
    type=click.Path(path_type=Path),
    help="Ledger of decided organization-defined parameter values. Missing is "
    "fine - undecided parameters stay as [Assignment: ...] placeholders.",
)
@click.option(
    "--out-dir",
    default=Path("output/synthesis"),
    type=click.Path(path_type=Path),
    help="Directory to write the synthesized topic markdown into.",
)
@click.option(
    "--segment",
    "segment_slug",
    default=None,
    help="Synthesize one segment the topic fans out to (its `procedures:` in the "
    "registry): from that segment's catalogs only, into <topic>--<segment>.md, the "
    "file its segment Procedure is drafted from. Needs --topic-name.",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Refuse, writing nothing (exit 1), when the synthesis mentions nowhere an anchor "
    "whose requirement went to the model. Without it the synthesis is written and the "
    "missing anchors are a warning.",
)
@click.option("--inputs-only", is_flag=True, hidden=True)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="List each organization-defined phrase left as written.",
)
@max_cost_option
@reads_catalogs_once
def synthesize_cmd(
    topic_name: str | None,
    topics_path: Path,
    topic: str | None,
    nist_controls: str | None,
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    segment_slug: str | None,
    strict: bool,
    inputs_only: bool,
    verbose: bool,
    max_cost: float | None,
):
    """Merge/dedupe controls for one topic into synthesized requirement prose.

    Either `--topic-name <registry topic>`, which takes the anchor controls and
    the owning team from config/topics.yaml, or `--topic` plus
    `--nist-controls` for a one-off topic that isn't in the registry.
    """
    import json
    import re

    from policyforge.synthesis.merge import (
        playbook_actions,
        synthesize_topic,
        write_synthesis,
    )
    from policyforge.topics.registry import load_topics

    if segment_slug and not topic_name:
        raise click.UsageError(
            "--segment synthesizes a segment a registry topic fans out to, so it needs "
            "--topic-name."
        )
    if topic_name and (topic or nist_controls):
        raise click.UsageError(
            "--topic-name takes its name and anchors from the registry; don't also "
            "pass --topic/--nist-controls."
        )

    owner = cadence = policy = ""
    evidence: list[str] = []
    # Ids another topic anchors directly: coverage counts them as that
    # topic's, not as an enhancement this topic's anchor claims (902 part 3).
    claimed_elsewhere: set[str] = set()
    if topic_name:
        registry = load_topics(topics_path)
        match = next((t for t in registry if t.name.lower() == topic_name.lower()), None)
        if match is None:
            raise click.UsageError(
                f"No topic named {topic_name!r} in {topics_path}. Available: "
                + ", ".join(sorted(t.name for t in registry))
            )
        topic = match.name
        nist_ids = list(match.nist_controls)
        claimed_elsewhere = {a for t in registry if t is not match for a in t.nist_controls}
        owner, cadence, evidence = match.owner, match.cadence, list(match.evidence)
        # The parent Policy travels in the file too (22, part 2): `generate`
        # is a separate command and writes it into the Standard.
        policy = match.policy
    elif topic and nist_controls:
        # The same rule as the topic registry's (#188): `ac-3` is `AC-3`.
        from policyforge.topics.anchoring import canonical_anchor

        nist_ids = [canonical_anchor(c.strip()) for c in nist_controls.split(",") if c.strip()]
    else:
        raise click.UsageError(
            "Give either --topic-name (a topic from config/topics.yaml) or both "
            "--topic and --nist-controls."
        )

    config = budgeted(load_config(), max_cost)

    # Synthesis sends control statements to a model, so every catalog named
    # here is content leaving for the provider. A repository holding a
    # licensed HITRUST export under `local_content/` — which this project
    # tells people to do — can pass it to `--controls` as easily as it can
    # pass 800-53, and until this check the two were indistinguishable.
    controls_paths = resolve_catalogs(controls_paths)
    program_paths = controls_paths
    segment = None
    if segment_slug:
        # Only the segment's catalogs feed its synthesis (80's 7412), so every
        # statement in it is drawn from catalogs that apply to the segment.
        controls_paths, segment, segment_keys = _segment_catalogs(
            topic, nist_ids, segment_slug, controls_paths, config, topics_path
        )
    classified = _enforce_catalogs(controls_paths, config)

    # Whole (982): `build_synthesis_topic` applies the level scope itself.
    controls = load_catalogs(controls_paths, whole=True)
    # What maps onto a topic is read from the catalogs this run loads, as
    # `coverage` reads it (902 part 3), and before a segment narrows them: the
    # mappings an 800-53 control carries reach a segment that doesn't hold 800-53.
    # So are the enhancements an anchor claims (80's 12893).
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.coverage import enhancement_children

    program = controls if segment is None else load_catalogs(program_paths, whole=True)
    live = build_crosswalk(program)
    children = enhancement_children(program)
    if segment is not None:
        from policyforge.segments import in_segment

        controls = [c for c in controls if in_segment(c.framework, segment_keys)]

    # Decided parameter values go in before synthesis, not after. A
    # requirement that already says "quarterly" is one the model restates;
    # one that says [Assignment: organization-defined frequency] is one it
    # quietly decides, differently in every document.
    from policyforge.parameters.ledger import apply_to_controls, load_ledger

    decisions = load_ledger(parameters_path)
    unapplied = controls
    if decisions:
        applied = apply_to_controls(controls, decisions)
        controls, filled = applied
        _echo_applied(decisions, filled)
        _echo_unapplied(applied)
    # Each marker left undecided carries its ledger key from here on (240), so
    # the placeholder a draft writes for it says which parameter it is.
    from policyforge.parameters.tokens import mark_undecided, read_tokens

    controls, marked = mark_undecided(unapplied, controls)

    from policyforge.topics.coverage import ScopingError

    try:
        synthesis_topic, crosswalk_sha = _synthesis_reach(
            topic, nist_ids, controls, live, crosswalk_path, children, claimed_elsewhere
        )
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc
    if synthesis_topic.unresolved:
        # Said, never dropped (#416): an id the crosswalk names in a loaded
        # catalog that nothing there carries is a requirement this topic
        # claims and the synthesis would not see.
        say(
            f"Crosswalk ids for topic {topic!r} that no loaded catalog carries, so not "
            f"synthesized: {', '.join(synthesis_topic.unresolved)}",
            err=True,
        )
    if synthesis_topic.scoped_out:
        say(
            f"Level requirements for topic {topic!r} left out by frameworks.scoping "
            f"as coverage counts them: "
            + "; ".join(f"{i} ({why})" for i, why in synthesis_topic.scoped_out.items())
        )
    if synthesis_topic.whole_scoped_out:
        whole = synthesis_topic.whole_scoped_out
        levels, references = sum(whole.values()), len(whole)
        say(
            f"{levels} further level{'s' if levels != 1 else ''} outside the declared scope "
            f"{'were' if levels != 1 else 'was'} left out of {references} whole "
            f"reference{'s' if references != 1 else ''} ({', '.join(whole)})"
        )
    if synthesis_topic.unscoped:
        # 982: undeclared, a per-level framework's maturity statements are
        # synthesized and its overlays are reference only.
        reference = synthesis_topic.reference_only
        held = (
            f"; {reference} overlay statement{'s' if reference != 1 else ''} it names "
            f"{'are' if reference != 1 else 'is'} reference only and not synthesized"
            if reference
            else ""
        )
        say(
            f"No level scoping is declared for {', '.join(synthesis_topic.unscoped)}, so "
            f"every maturity level the crosswalk names is synthesized{held}. Declare yours "
            "under frameworks.scoping in config."
        )
    if not synthesis_topic.controls:
        say(f"No controls found for topic {topic!r} — check its anchors and --controls.")
        raise SystemExit(1)
    if synthesis_topic.shared_ids:
        # Said, not merged silently (80's ruling on #187): a shared id is two
        # requirements, and both go to the synthesis.
        named = ", ".join(f"{i} ({n})" for i, n in synthesis_topic.shared_ids.items())
        say(
            f"Ids in topic {topic!r} that more than one requirement carries, "
            f"each kept as its own requirement: {named}"
        )

    # One request, planned against a spend ceiling before it is made (#125).
    from policyforge.content import inputs as stamped_inputs
    from policyforge.llm import spend
    from policyforge.synthesis.merge import _SYSTEM_PROMPT as SYNTHESIS_SYSTEM
    from policyforge.synthesis.merge import SYNTHESIS_TOKENS, synthesis_prompt

    write_inputs = stamped_inputs.synthesis_inputs(
        entry={
            "name": topic,
            "nist_controls": nist_ids,
            "owner": owner,
            "cadence": cadence,
            "evidence": evidence,
            "policy": policy,
        },
        crosswalk_sha=crosswalk_sha,
        requirements=stamped_inputs.digest([SYNTHESIS_SYSTEM, synthesis_prompt(synthesis_topic)]),
        decisions=_topic_decisions(unapplied, synthesis_topic.controls, decisions),
        org=config.get("org") or {},
        program=config.get("program") or {},
        config=config,
    )
    if segment is not None:
        # The segment is an input of its own (392): its name and classes reach
        # the Procedure's wording, and its catalogs this file's requirements.
        write_inputs["segment"] = stamped_inputs.digest(
            {
                "slug": segment.slug,
                "name": segment.name,
                "classes": segment.classes,
                "catalogs": segment.catalogs,
            }
        )
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    if segment is not None:
        from policyforge.generate.segment_procedures import segment_file_name

        slug = segment_file_name(slug, segment.slug).removesuffix(".md")
    from policyforge.llm import first_budget

    # Sized from the step, before the call (945): what the estimate plans from,
    # what `build` prints, and what is sent.
    prompt_tokens = spend.input_tokens_of(SYNTHESIS_SYSTEM, synthesis_prompt(synthesis_topic))
    budget = first_budget.planned(config, f"synthesis/{slug}", prompt_tokens, SYNTHESIS_TOKENS)
    if inputs_only:
        # What this run would stamp, and nothing else: no request, no file. `build`
        # asks it to tell a step whose inputs have not changed from one that has.
        say(
            json.dumps(
                {
                    "stamp": stamped_inputs.stamp(write_inputs),
                    # for `build`'s estimate: the one request this would make
                    "input_tokens": prompt_tokens,
                    "max_tokens": budget,
                }
            )
        )
        return
    out_path = out_dir / f"{slug}.md"
    # Where the synthesis goes, checked now, as `generate` checks its draft: it's written only
    # after the model call, so a path that can't be written would lose what was paid for.
    problem = _out_problem(out_path, flag="--out-dir")
    if problem:
        raise click.UsageError(problem)

    prompt_text = synthesis_prompt(synthesis_topic)
    # The undecided parameters this topic's text carries: what `generate`
    # reads each drafted token against (240).
    sent = {token.key for token in read_tokens(prompt_text)}
    parameters = {key: label for key, label in marked.items() if key in sent}
    from policyforge.llm import ledger

    # The most restrictive content class among the catalogs that fed this
    # topic. A synthesis drawn from a licensed catalog is licensed-derived,
    # and the ledger should say so about the call rather than leaving it to
    # be re-derived later from paths that may have moved.
    content_class = _most_restrictive(classified)
    # Named by framework where the catalog declares one, by file otherwise,
    # so a refusal in `generate` can say which input made the text licensed.
    derived_from = [
        c.framework_id or path.name for c, path in zip(classified, controls_paths, strict=True)
    ]
    from policyforge.library import catalog_trace

    catalogs = [
        catalog_trace(Path(path), name)
        for name, path in zip(derived_from, controls_paths, strict=True)
    ]

    from policyforge.mapping.crosswalk import normalize_framework

    playbook = playbook_actions(nist_ids, controls)
    # Anchors that name an AI RMF Core category or subcategory the loaded
    # catalogs hold: the case where an empty Playbook block means "not loaded".
    core_ids = {
        i
        for c in controls
        if normalize_framework(c.framework) == "nist-ai-rmf"
        for i in (c.control_id, *(e.enhancement_id for e in c.enhancements))
    }
    ai_anchored = [i for i in nist_ids if i in core_ids]

    with (
        spend_run(  # #379: what the run cost, said once
            config,
            calls=1,
            input_tokens=spend.input_tokens_of(SYNTHESIS_SYSTEM, prompt_text),
            max_tokens=budget,
            planned=1,
        ) as provider,
        ledger.about(
            f"synthesis/{slug}",
            site="synthesize",
            content_class=content_class,
            content_reason=_unanchored(classified, controls_paths),
        ),
    ):
        result = synthesize_topic(synthesis_topic, provider, max_tokens=budget)

    # A placeholder the model wrote as plain words is put back where one
    # parameter matches exactly, and what is left is said (502, part 2b).
    from policyforge.parameters.restore import LINE, restore_unbracketed

    restoration = restore_unbracketed(result, parameters, scope=LINE)
    result = restoration.text
    _echo_restoration(restoration, prefix=f"{slug}.md: ", verbose=verbose)

    # The anchors whose requirement went to the model, against the body it
    # wrote (602): a model that drops controls writes a synthesis that reads
    # whole. Product's ruling 8376: the anchors sent, read whole in the body.
    from policyforge.topics.satisfies import mentioned_anchors

    sent = _anchors_sent(nist_ids, synthesis_topic.controls)
    anchors = _AnchorCheck(sent, mentioned_anchors(result, sent), "mentioned in the synthesis body")
    if strict and anchors.missing:
        raise click.ClickException(anchors.refusal(out_path, "synthesis", "`generate` would read"))

    from policyforge.content.affected import reached_record
    from policyforge.frameworks.elements import synthesis_record

    out_dir.mkdir(parents=True, exist_ok=True)
    write_text_lf(
        out_path,
        write_synthesis(
            result,
            inputs=stamped_inputs.stamp(write_inputs),
            topic=topic,
            owner=owner,
            cadence=cadence,
            evidence=evidence,
            nist_controls=nist_ids,
            # Travels in the file, because `generate` is a separate command
            # and classify_path will read this file as the organization's own.
            content_class=content_class,
            derived_from=derived_from,
            catalogs=catalogs,
            # NIST's suggested actions for the AI RMF subcategories this topic
            # anchors, in the frontmatter so only the Standard reads them (#301).
            playbook=playbook,
            direct_anchors=synthesis_topic.direct_anchors,
            reached=reached_record(synthesis_topic.routes),
            # The element sets the prompt listed (983/15402), so `check`
            # grades an element this synthesis was asked for and missed.
            elements=synthesis_record(synthesis_topic.controls),
            policy=policy,
            parameters=parameters,
            segment=segment.slug if segment is not None else "",
        ),
    )
    say(f"Synthesized {len(synthesis_topic.controls)} controls for {topic!r} -> {out_path}")
    anchors.echo()
    if parameters:
        say(
            f"  {len(parameters)} undecided parameter(s) went to the model with their ledger "
            "key, so a draft's placeholder for each names it."
        )
    # Said, not silent (1d on #359): an empty Playbook block reads the same
    # whether the topic has no AI RMF anchors or the catalog was not loaded.
    if playbook:
        actions = sum(len(entry["actions"]) for entry in playbook)
        say(
            f"  NIST AI RMF Playbook: {len(playbook)} subcategories, {actions} suggested "
            "actions for the Standard"
        )
    elif ai_anchored and not any(
        normalize_framework(c.framework) == "nist-ai-rmf-playbook" for c in controls
    ):
        say(
            f"  Warning: {len(ai_anchored)} AI RMF anchor(s) resolved, but no NIST AI RMF "
            "Playbook catalog is loaded, so the Standard gets none of NIST's suggested "
            "actions. Add --controls data/frameworks/nist-ai-rmf-playbook/controls.json."
        )
    if owner:
        say(f"  Owner: {owner}" + (f" | cadence: {cadence}" if cadence else ""))
    else:
        say(
            "  No owning team recorded — generated documents will use "
            "[Responsible Team]. Use --topic-name to pull the owner from the registry."
        )


def _segment_catalogs(topic, nist_ids, slug, paths, config, topics_path):
    """`(catalog files, segment, its framework keys)` for `synthesize --segment`
    (#200 PR 2; 80's 7412): the files of `paths` that hold the segment's
    catalogs. Refused, before any call, where the topic does not fan out to the
    segment, where two of the topic's segments would draw it from the same
    catalogs (their Procedures would rest on the same requirements), or where
    the segment reaches none of the catalogs the topic draws from."""
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.segments import identical_segments, in_segment, segment_framework_keys
    from policyforge.synthesis.merge import build_synthesis_topic
    from policyforge.topics.coverage import ScopingError

    fan_out = _topic_segments(topic, config, topics_path)
    segment = next((s for s in fan_out if s.slug == slug), None)
    if segment is None:
        declared = ", ".join(repr(s.slug) for s in fan_out) or "none"
        raise click.UsageError(
            f"Topic {topic!r} does not fan out to segment {slug!r} (its segments: {declared}). "
            "Add it to the topic's `procedures:` in the registry."
        )
    per_path = [(path, load_catalogs([path], whole=True)) for path in paths]
    # What the topic draws from with every catalog: no model call, the reach
    # the segments are compared on, through the crosswalk `synthesize` builds.
    every = [c for _, controls in per_path for c in controls]
    try:
        full = build_synthesis_topic(topic, nist_ids, every, build_crosswalk(every))
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc
    reach = {c.framework for c in full.controls}
    same = identical_segments(fan_out, reach, config)
    if same:
        groups = "; ".join(
            f"{', '.join(slugs)} (catalogs: {', '.join(sorted(cats)) or 'none'})"
            for slugs, cats in same
        )
        raise click.UsageError(
            f"Topic {topic!r}'s segments would be drawn from the same catalogs: {groups}. "
            "Their Procedures would rest on the same requirements, so none is written. For "
            "a split, each segment's `catalogs` must differ in a catalog this topic's "
            "anchors reach."
        )
    keys = segment_framework_keys(segment, config)
    kept = [
        path for path, controls in per_path if any(in_segment(c.framework, keys) for c in controls)
    ]
    if not kept:
        raise click.UsageError(
            f"Segment {slug!r}'s catalogs ({', '.join(segment.catalogs) or 'none'}) hold none "
            f"of the catalogs topic {topic!r} is synthesized from here: "
            + ", ".join(str(p) for p, _ in per_path)
        )
    return kept, segment, keys
