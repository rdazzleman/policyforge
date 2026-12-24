"""`generate`: a topic's Standard, Policy or Procedure drafted with a model, and the two
documents of their own kind (`--document`: the Acceptable Use Policy, the Continuous Monitoring
Plan)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _DEFAULT_HISTORY_DIR,
    _AnchorCheck,
    _content_dir,
    _echo_applied,
    _echo_restoration,
    _echo_unapplied,
    _out_problem,
    _topic_segments,
    _with_standard_class,
    budgeted,
    cant_hold,
    load_catalogs,
    load_config,
    max_cost_option,
    reads_catalogs_once,
    say,
    spend_run,
)
from policyforge.content import canned
from policyforge.content.provenance import STAMPED_OWNER, UNEDITED, edit_state
from policyforge.org.context import load_org_profile
from policyforge.textfile import write_text_lf
from policyforge.topics.registry import owner_name


def _standard_digest(path: Path) -> str:
    """A Standard as the tiers below it read it (392): its body and its
    owner, so a `publish` or `pull` rewriting its frontmatter (a page id, a
    version) does not count as a change, and a hand edit of its body does."""
    from policyforge.content import inputs as stamped_inputs
    from policyforge.content.provenance import body_digest
    from policyforge.textfile import loads_frontmatter

    text = Path(path).read_text(encoding="utf-8")
    owner = str(loads_frontmatter(text).metadata.get("owner") or "")
    return stamped_inputs.digest({"body": body_digest(text), "owner": owner})


def _current_crosswalk(crosswalk_path: Path) -> dict:
    """crosswalk.json, refused when it wasn't built from the overlays now in
    config/crosswalks/.

    The catalogs carry the organization's crosswalk overlays, but
    crosswalk.json is whatever `map` wrote last. Built from different
    overlays — before one was added, edited or deleted — it would pull a
    rejected pair's requirement into the synthesis or miss a restored one,
    so it is refused rather than used. Compared by content: a modification
    time can tie, and a deleted overlay has none.

    Refused too when it wasn't built under the `frameworks.scoping` now
    declared (982/15052): `map` stores the processing view, so a crosswalk
    built under another scoping, or by a `map` that stamped none (before 982,
    when it held every level), may list a statement the organization does
    not process, and the appendix would list it.
    """
    import json

    from policyforge.crosswalk.overlay import overlay_digests, provenance_path
    from policyforge.frameworks.levels import ScopingError, config_scopes, scoping_record

    current = overlay_digests()
    record = provenance_path(crosswalk_path)
    stamped = json.loads(record.read_text(encoding="utf-8")) if record.exists() else None
    built_from = stamped.get("overlays", {}) if stamped is not None else None
    if (built_from is None and current) or (built_from is not None and built_from != current):
        raise click.ClickException(
            f"{crosswalk_path} was not built from the crosswalk overlays now in "
            "config/crosswalks/, so it may hold pairs they reject or lack pairs they "
            "accept. Rebuild it with `policyforge map` first."
        )
    try:
        scoping = scoping_record(config_scopes())
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc
    if stamped is None or stamped.get("scoping") != scoping:
        raise click.ClickException(
            f"{crosswalk_path} was not built under the frameworks.scoping now declared, so "
            "it may list statements the organization does not process or lack ones it does. "
            "Rebuild it with `policyforge map` first."
        )
    return json.loads(crosswalk_path.read_text(encoding="utf-8"))


def _existing_document(out_path: Path) -> str | None:
    """The text of the file `generate` would write over, or None if there is
    none. A file that can't be read as UTF-8 text can't be shown to be
    unedited and can't be recorded in history, so it stops the run."""
    try:
        if not out_path.is_file():
            return None
        return out_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise click.UsageError(
            f"{out_path} exists and can't be read as UTF-8 text ({exc}), so `generate` "
            "won't replace it. Name another file with --out."
        ) from exc


def _not_overwritten(out_path: Path, state: str) -> str:
    """The one line `generate` refuses with, naming the file and why."""
    from policyforge.content.provenance import EDITED, NO_HASH

    if state == EDITED:
        why = "was edited since it was generated"
    elif state == NO_HASH:
        why = (
            "was generated before `generate` recorded a hash of what it wrote, so an edit "
            "can't be ruled out"
        )
    else:
        why = "was not written by `generate` (it has no `generated_by` stamp)"
    return (
        f"{out_path} {why}, so it was not overwritten. Re-run with --overwrite-edits to "
        "replace it (the old file is recorded in history first), or name another file "
        "with --out."
    )


def _run_scope(derived_from, config: dict):
    """(the catalog set a generated document's brackets are read against, the
    line saying which it is).

    **The run's set where the run has one** (80's ruling on #215): the
    catalogs `synthesize` drew the topic from, which its frontmatter records
    as `derived_from` (each a discovered framework's id). Loaded as
    `satisfies --controls` loads them (`load_catalogs`), so a bracket is a
    citation here exactly when `satisfies` given those catalogs resolves it.

    **Every catalog on disk otherwise**: a synthesis that records no set
    (written before `derived_from` traveled), or one naming a catalog that
    isn't on disk now (a file passed by path, or one since removed). A
    partial set would read a citation of the missing catalog as a role, so
    the whole set falls back, and the line names why.
    """
    from policyforge.content.tags import disk_scope
    from policyforge.frameworks.registry import catalogs_by_id
    from policyforge.topics.satisfies import catalog_scope

    recorded = [str(s) for s in derived_from or []]
    if not recorded:
        return disk_scope(), (
            "Citations read against every catalog on disk: the synthesis records no "
            "catalog set (derived_from)."
        )
    found = catalogs_by_id(config)
    missing = [s for s in recorded if s not in found or not found[s].has_controls]
    if missing:
        return disk_scope(), (
            "Citations read against every catalog on disk: the synthesis's catalog set "
            f"names {', '.join(missing)}, which is not a catalog on disk."
        )
    controls = load_catalogs([found[s].controls_path for s in recorded])
    named = ", ".join(recorded)
    return catalog_scope(controls, f"the synthesis's catalogs ({named})"), (
        f"Citations read against the synthesis's catalogs: {named}."
    )


def _run_sources(derived_from, config: dict):
    """The catalog text a Standard's source blocks quote (#17): the same set
    `_run_scope` reads its citations against, with each catalog's license.

    The synthesis's own catalogs where it records them all on disk, every
    catalog on disk otherwise (`catalogs_by_id`, the walk `controls_on_disk`
    takes). A catalog that doesn't declare itself public is licensed, as
    `frameworks.registry` reads a manifest (fail closed)."""
    from policyforge.content.sources import source_index_of
    from policyforge.frameworks.registry import catalogs_by_id

    found = catalogs_by_id(config)
    recorded = [str(s) for s in derived_from or []]
    if recorded and all(s in found and found[s].has_controls for s in recorded):
        return source_index_of(found[s] for s in recorded)
    # Overlays change crosswalk mappings, never a control's text, so the
    # quotes need no `load_catalogs`: `check` reads the same index (#17 2b).
    return source_index_of(f for f in found.values() if f.has_controls)


def _carried_parameters(metadata: dict) -> dict[str, str]:
    """The undecided parameters a synthesis recorded, `{ledger key: catalog
    label}` (240); empty for one written before they traveled."""
    carried = metadata.get("parameters")
    if not isinstance(carried, dict):
        return {}
    return {str(key): str(label) for key, label in carried.items()}


def _echo_parameter_tokens(tokens, *, tier: str, prefix: str = "") -> None:
    """What a draft's parameter tokens say (240): each undecided parameter by
    its ledger key, and each key removed because it names none the run
    carried. Decided ones aren't filled here; a value reaches a document
    through the ledger before synthesis, where the model restates it.

    The ledger is read only to say which keys were decided since the
    synthesis, after the draft exists, so a ledger that can't be read (a key
    repeated, a YAML slip) is said and never costs the draft (b5 on PR 499)."""
    import yaml

    from policyforge.parameters.ledger import load_ledger

    if tokens.parameters:
        try:
            decided, unread = load_ledger(), ""
        except (ValueError, OSError, yaml.YAMLError) as exc:
            decided, unread = {}, " ".join(str(exc).split())
        named = ", ".join(
            f"{key} ({' / '.join(f'[{label}]' for label in labels)})"
            for key, labels in tokens.parameters.items()
        )
        say(f"{prefix}{len(tokens.parameters)} undecided parameter(s): {named}")
        say(
            "  Record a value for each in the parameters ledger (`config/parameters.yaml`; "
            "`policyforge parameters` lists them), then re-run `synthesize` and regenerate."
        )
        since = [key for key in tokens.parameters if key in decided and decided[key].decided]
        if unread:
            say(
                "  The parameters ledger couldn't be read, so decisions made since the "
                f"synthesis aren't checked: {unread}"
            )
        if since:
            say(
                f"  Decided in the ledger since this synthesis was written: {', '.join(since)}. "
                "Re-run `synthesize` so the draft restates the value."
            )
    if tokens.malformed:
        say(
            f"{prefix}Removed {len(tokens.malformed)} key(s) not written right after their "
            "placeholder's bracket, so not read as a parameter: "
            + ", ".join(brace.strip() for brace in tokens.malformed)
        )
    if tokens.suspect:
        say(
            f"{prefix}{len(tokens.suspect)} brace(s) right after a placeholder hold no "
            "parameter key, so no parameter is named; left as written: " + ", ".join(tokens.suspect)
        )
    if tokens.unread:
        # Never passed in silence (80's ruling, 240/7283): a key the reader
        # couldn't take as a token's, in a shape it doesn't know.
        say(
            f"{prefix}{len(tokens.unread)} key brace(s) not read as a parameter placeholder, "
            "so no parameter is named; left as written: "
            + ", ".join(f"line {line} {brace}" for line, brace in tokens.unread)
        )
    if tokens.in_code:
        # A fact about the model (80, 240/7668): read as a parameter, but it
        # renders as code.
        say(
            f"{prefix}{len(tokens.in_code)} placeholder(s) written inside backticks as one "
            "code span, so they render as code; read as parameters all the same: "
            + ", ".join(f"line {line} {{{key}}}" for line, key in tokens.in_code)
        )
    if tokens.unknown:
        removed = ", ".join(f"[{label}]{{{key}}}" for label, key in tokens.unknown)
        say(
            f"{prefix}Removed the key from {len(tokens.unknown)} placeholder(s): it names no "
            f"parameter this {tier} carries from its synthesis: {removed}"
        )


def _echo_bracketed_prose(prose: list[str], *, prefix: str = "") -> None:
    """The bracketed spans the placeholder reader left as written because they
    read as sentences (267). Their own heading, and no advice to fill them:
    they are not roles or parameter values."""
    if prose:
        say(f"{prefix}Bracketed prose, left as written ({len(prose)}): " + ", ".join(prose))


def _echo_placeholders(substituted, *, prefix: str = "") -> None:
    """The brackets the fill pass left, as two lists with their own advice
    (#228, 607), for every command that drafts a document. A role is named
    with the setting that fills it. Anything else unfilled is no role a
    config key fills (80's ruling 8821): no setting is named for it, since
    none would fill it. Each list is separated by ";", since the role label
    "Governance, Risk and Compliance" holds a comma."""
    from policyforge.org.context import role_setting

    roles_left = substituted.roles_left
    if roles_left:
        say(f"{prefix}{len(roles_left)} role(s) left as placeholders: " + "; ".join(roles_left))
        settings = "; ".join(f"{label} (`{role_setting(label)}`)" for label in roles_left)
        say(f"  Set each in config, then regenerate: {settings}.")
    if substituted.unfilled:
        say(
            f"{prefix}{len(substituted.unfilled)} placeholder(s) left unfilled: "
            + "; ".join(substituted.unfilled)
        )
        say(
            "  Not a role any config key fills: edit each in the document by hand, or "
            "regenerate once the step names a declared role (`policyforge roles --kind all`)."
        )


def _catalog_keys(sources) -> dict:
    """`generated_by`'s catalog keys (443 part 2, 80's ruling R2).

    `sources` is each input the draft was made from, as (its name, the
    `catalogs` it recorded): a synthesis's own key, or a Standard's
    `generated_by.catalogs` for a Policy drafted from its Standards. The
    catalogs are listed once each. **An input that recorded none is named
    under `catalogs_not_recorded`**, so a document drawn from a synthesis
    written before catalogs were traced says so, rather than reading as drawn
    from no catalog."""
    catalogs: list = []
    unrecorded: list[str] = []
    for name, recorded in sources:
        if not isinstance(recorded, list) or not recorded:
            unrecorded.append(name)
            continue
        catalogs.extend(entry for entry in recorded if entry not in catalogs)
    keys: dict = {"catalogs": catalogs}
    if unrecorded:
        keys["catalogs_not_recorded"] = unrecorded
    return keys


def _policy_group(name: str, topics_path: Path | None):
    """`load_group` for a command, whose refusal is a usage error."""
    from policyforge.generate.policy_group import PolicyGroupError, load_group

    try:
        return load_group(name, topics_path, _content_dir(None))
    except PolicyGroupError as exc:
        raise click.UsageError(str(exc)) from exc


def _say_synthesis_stands(exc) -> None:
    """A registry that doesn't parse, once a command: a Standard's Policy and its blocks read it
    apart, and every Standard's blocks are refreshed after the draft (821). A command that needs
    the registry refuses (755); these can carry on from the synthesis, and a stale snapshot is
    what 537 was, so the person hears it. The Policy reads the default path and the blocks the
    `--topics` one, so this says what's true of whichever file broke and names neither."""
    context = click.get_current_context(silent=True)
    said = context.meta.setdefault("policyforge.synthesis_stands", set()) if context else set()
    if exc.refusal not in said:
        said.add(exc.refusal)
        say(
            f"{exc.refusal} So a Standard goes by its synthesis for what it reads from this "
            "file, and states no scope from it."
        )


def _registry_policy(topic_name: str, from_synthesis: str, *, quiet: bool = False) -> str:
    """The Policy a Standard names as its parent (22, part 2; 80's 5919).

    **The registry's, when it can be read and lists the topic**: it is the
    truth the synthesis only snapshotted, and a synthesis written before the
    key existed (or by `synthesize --topic` with no registry) would
    otherwise make `generate` write "no parent Policy" over a Policy the
    registry names (ba on PR 439). A registry that doesn't parse leaves the
    synthesis's value and says so, one that doesn't list the topic leaves it
    too, and one that doesn't exist says nothing, since a project may have
    none. A difference is said, unless `quiet`.
    """
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, registry_if_readable

    registry, unreadable = registry_if_readable(DEFAULT_TOPICS_PATH, require_owner=False)
    if unreadable is not None:
        _say_synthesis_stands(unreadable)
    if registry is None:
        return from_synthesis
    match = next((t for t in registry.topics if t.name.lower() == topic_name.lower()), None)
    if match is None:
        return from_synthesis
    current = match.policy.strip()
    if current != from_synthesis.strip() and not quiet:
        was = (
            f"the synthesis names Policy {from_synthesis!r}"
            if from_synthesis
            else ("the synthesis names none")
        )
        now = f"Policy {current!r}" if current else "no Policy"
        say(f"The parent Policy is {DEFAULT_TOPICS_PATH}'s: {was}; it names {now}.")
    return current


def _registry_cadence_and_scope(
    topic_name: str, from_synthesis: str, topics_path: Path | None = None
) -> tuple[str, str]:
    """(review cadence, scope) a Standard's canned blocks state (537).

    **The registry's, as `_registry_policy` reads the Policy**: when it can be
    read and lists the topic, the topic's cadence, and its `scope` else its
    Policy's. A synthesis only snapshotted the cadence, and one that is
    absent, emptied or older than the registry would otherwise turn "Reviewed
    annually" into a placeholder on a `build`. A registry that doesn't parse
    leaves the synthesis's cadence, states no scope and says so; one that
    doesn't list the topic does the same in silence, and one that doesn't exist
    says nothing. **The registry the command was given** (`--topics`), else the default
    path; a topic with no owner is still read (`require_owner=False`, as
    `generate` runs on such a registry). These are read by the blocks, not drafted from,
    so the model's prompt is untouched."""
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, registry_if_readable

    if not topic_name:
        return from_synthesis, ""
    registry, unreadable = registry_if_readable(
        topics_path or DEFAULT_TOPICS_PATH, require_owner=False
    )
    if unreadable is not None:
        _say_synthesis_stands(unreadable)
    if registry is None:
        return from_synthesis, ""
    match = next((t for t in registry.topics if t.name.lower() == topic_name.lower()), None)
    if match is None:
        return from_synthesis, ""
    policy = registry.policy(match.policy) if match.policy.strip() else None
    return match.cadence, match.scope or (policy.scope if policy is not None else "")


#: The catalog the acceptable-use kind takes its controls from, and the
#: crosswalk its appendix reads (418).
ACCEPTABLE_USE_CATALOG = Path("data/frameworks/nist-800-53-r5/controls.json")
ACCEPTABLE_USE_CROSSWALK = Path("data/frameworks/crosswalk.json")
ACCEPTABLE_USE_PARAMETERS = Path("config/parameters.yaml")


def _anchor_owner(control: str, topics_path: Path | None) -> str:
    """The owner of the topic that anchors `control`, from the organization's
    own registry. With none, the draft says [Responsible Team]: an example
    registry's owner is nobody's."""
    from policyforge.topics.anchoring import canonical_anchor
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, load_topics

    path = topics_path or DEFAULT_TOPICS_PATH
    if not path.exists():
        say(f"No topic registry at {path}, so the owner is [Responsible Team].")
        return ""
    topics = load_topics(path)
    for topic in topics:
        if control in {canonical_anchor(a) for a in topic.nist_controls}:
            say(f"Owner from topic {topic.name!r}, which anchors {control}: {topic.owner}")
            return topic.owner
    say(f"No topic in {path} anchors {control}, so the owner is [Responsible Team].")
    return ""


def _acceptable_use_owner(topics_path: Path | None) -> str:
    """The owner of the topic that anchors PL-4, the rules of behavior (5926)."""
    return _anchor_owner("PL-4", topics_path)


def _generate_acceptable_use_cmd(
    *,
    topics_path: Path | None,
    out: Path | None,
    history_dir: Path,
    overwrite_edits: bool,
    max_cost: float | None,
):
    """`generate --document acceptable-use`: the Acceptable Use Policy and its
    Privileged User Rules addendum (418; 80's 5926 and 6334).

    Everything that can refuse does so before a provider is built: the
    destinations, an edited file, the catalog, the crosswalk, the boundary.
    """
    import frontmatter

    from policyforge.content.provenance import (
        existing_metadata,
        merge_frontmatter,
        stamp_with_body_hash,
    )
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.export.markdown_exporter import check_markdown_quality, write_markdown
    from policyforge.generate.acceptable_use import (
        ADDENDUM_SECTIONS,
        ADDENDUM_TITLE,
        AUP_TITLE,
        assemble,
        control_texts,
        draft,
        drafting_request,
        fixed_controls,
    )
    from policyforge.generate.policy_writer import OrgContext
    from policyforge.history.version_store import record_document, record_written, stream_slug
    from policyforge.ingest.schema import load_controls
    from policyforge.llm import boundary, ledger, spend
    from policyforge.org.context import apply_substitutions
    from policyforge.textfile import loads_frontmatter

    directory = _content_dir(None) / TIER_DIRECTORY["policy"]
    if out is not None and out.suffix == ".md":
        main_out, addendum_out = out, out.parent / "privileged-user-rules.md"
    else:
        base = out if out is not None else directory
        main_out, addendum_out = base / "acceptable-use.md", base / "privileged-user-rules.md"
    for path in (main_out, addendum_out):
        problem = _out_problem(path)
        if problem:
            raise click.UsageError(problem)
        existing_text = _existing_document(path)
        if existing_text is not None and not overwrite_edits:
            state = edit_state(existing_text)
            if state != UNEDITED:
                raise click.UsageError(_not_overwritten(path, state))

    if not ACCEPTABLE_USE_CATALOG.exists():
        raise click.UsageError(
            f"The acceptable-use kind reads its controls from {ACCEPTABLE_USE_CATALOG}, "
            "which does not exist. Run from the project root."
        )
    from policyforge.generate.acceptable_use import aup_sections
    from policyforge.topics.scope_facts import ScopeFactError, load_scope_facts

    try:
        ai_fact = load_scope_facts(load_config()).ai
    except ScopeFactError as exc:
        raise click.UsageError(str(exc)) from exc
    aup = aup_sections(ai_fact)
    wanted = fixed_controls(aup + ADDENDUM_SECTIONS)
    controls = load_controls(ACCEPTABLE_USE_CATALOG)
    # Decided parameter values go in before drafting, as `synthesize` puts
    # them in: a control that already says "annually" is one the draft
    # restates, not one it leaves as [Assignment: ...] or decides itself.
    from policyforge.parameters.ledger import apply_to_controls, load_ledger

    decisions = load_ledger(ACCEPTABLE_USE_PARAMETERS)
    if decisions:
        applied = apply_to_controls(controls, decisions)
        controls, filled = applied
        _echo_applied(decisions, filled)
        _echo_unapplied(applied)
    texts = control_texts(controls, wanted)
    absent = [c for c in wanted if c not in texts]
    if absent:
        raise click.ClickException(
            f"{ACCEPTABLE_USE_CATALOG} holds no {', '.join(absent)}, which the "
            "acceptable-use kind draws on."
        )
    if ACCEPTABLE_USE_CROSSWALK.exists():
        crosswalk = _current_crosswalk(ACCEPTABLE_USE_CROSSWALK)
    else:
        crosswalk = None
        say(
            f"No crosswalk at {ACCEPTABLE_USE_CROSSWALK}: the traceability appendix lists the "
            "800-53 controls only. Run `policyforge map` to add the other catalogs'."
        )

    config = budgeted(load_config(), max_cost)
    org_cfg = config.get("org", {})
    profile = load_org_profile(config)
    org = OrgContext(
        name=org_cfg.get("name", ""),
        industry=org_cfg.get("industry", ""),
        vendors=profile.unkeyed_vendors,
        profile=profile,
    )
    owner = _acceptable_use_owner(topics_path)
    if ai_fact is None:
        say("Included the AI Use section: no 'ai' scope fact exists yet.")
    elif ai_fact == "none":
        say("Left out the AI Use section: `program.ai` is none.")
    else:
        say(f"Included the AI Use section: `program.ai` is {ai_fact}.")

    # The model is shown 800-53 text only, so that catalog's class is what the
    # call is checked against. The appendix's crosswalked ids never reach it.
    content = boundary.classify_path(ACCEPTABLE_USE_CATALOG, config)
    from policyforge.library import catalog_trace

    # The one catalog both documents are drafted from (443 part 2).
    trace = _catalog_keys(
        [
            (
                ACCEPTABLE_USE_CATALOG.name,
                [
                    catalog_trace(
                        ACCEPTABLE_USE_CATALOG,
                        content.framework_id or ACCEPTABLE_USE_CATALOG.name,
                    )
                ],
            )
        ]
    )
    decision = boundary.check(content, boundary.classify_provider(config.get("llm") or {}), config)
    if not decision.allowed:
        raise boundary.BoundaryViolation(
            "Refusing to draft the Acceptable Use Policy with the configured provider.\n"
            f"{decision.explain()}\n"
            + boundary.refusal_advice(decision, otherwise=boundary.ENFORCE_ADVICE)
        )

    documents = [
        (main_out, stream_slug("policy", "acceptable-use"), AUP_TITLE, aup, True),
        (
            addendum_out,
            stream_slug("policy", "privileged-user-rules"),
            ADDENDUM_TITLE,
            ADDENDUM_SECTIONS,
            False,
        ),
    ]
    # One request a document, before the first of them (727).
    asked = [
        drafting_request(org, title=title, sections=sections, texts=texts, owner=owner)
        for _, _, title, sections, _ in documents
    ]
    drafted = []
    with spend_run(
        config,
        calls=len(asked),
        input_tokens=sum(spend.input_tokens_of(system, prompt) for system, prompt, _ in asked),
        max_tokens=max(max_tokens for _, _, max_tokens in asked),
    ) as provider:
        for out_path, slug, title, sections, acknowledgment in documents:
            with ledger.about(slug, site="generate", content_class=content.klass) as scope:
                text = draft(
                    org, provider, title=title, sections=sections, texts=texts, owner=owner
                )
            assembled = assemble(
                text,
                title=title,
                sections=sections,
                crosswalk=crosswalk,
                acknowledgment=acknowledgment,
            )
            if len(assembled.missing) == len(sections):
                # Nothing the draft wrote is one of the sections: a document of
                # placeholders would read as drafted. Nothing is written (1d on
                # PR 453).
                raise click.ClickException(
                    f"The draft of the {title} named none of its sections, so nothing "
                    "was written. Its headings: "
                    + (", ".join(repr(h) for h in assembled.dropped) or "none")
                )
            if assembled.tags:
                say(
                    f"{title}: removed {len(assembled.tags)} citation tag(s) from the body; "
                    "the controls are in the appendix."
                )
            if assembled.by_position:
                say(
                    f"{title}: read by position, the headings naming no section: "
                    + ", ".join(f"{h!r} as {s}" for h, s in assembled.by_position)
                )
            if assembled.dropped:
                say(
                    f"{title}: dropped what the draft wrote outside its sections: "
                    + ", ".join(repr(h) for h in assembled.dropped)
                )
            if assembled.missing:
                say(
                    f"{title}: the draft gave no rules for {', '.join(assembled.missing)}, "
                    "so each has a placeholder to fill."
                )
            drafted.append((out_path, slug, assembled.text, scope.provenance()))

    for out_path, slug, document, provenance in drafted:
        substituted = apply_substitutions(document, profile, scope=None, owner=owner)
        document = substituted.text
        # A document staff sign, with values nobody has decided (b5 on PR 453).
        _echo_placeholders(substituted, prefix=f"{out_path.name}: ")
        _echo_bracketed_prose(substituted.prose, prefix=f"{out_path.name}: ")
        existing_text = _existing_document(out_path)
        parsed = loads_frontmatter(document)
        # No `topic:`: the document is drawn from several topics, and one
        # naming a topic would be read as that topic's Policy by edit-topic.
        parsed.metadata, owner_note = merge_frontmatter(
            parsed.metadata,
            existing_metadata(existing_text),
            tier="policy",
            topic="",
            owner=owner,
            binding=None,
            policy=None,
        )
        if owner_note:
            say(owner_note)
        stamped = stamp_with_body_hash(
            frontmatter.dumps(parsed) + "\n",
            {**(provenance if provenance.get("models") else {}), **trace},
        )
        if existing_text is not None and edit_state(existing_text) != UNEDITED:
            kept = record_document(
                history_dir,
                slug,
                existing_text,
                source="replaced-by-generate",
                metadata={"path": str(out_path), "replaced_by": "generate --overwrite-edits"},
            )
            if kept is not None:
                say(
                    f"Recorded the replaced {out_path} as {slug!r} v{kept.version} in "
                    f"{history_dir} (+{kept.lines_added}/-{kept.lines_removed} lines)."
                )
        written = write_markdown(stamped, output_dir=out_path.parent, filename=out_path.name)
        if not check_markdown_quality(written):
            say(
                f"WARNING: {written} did not pass the mdformat quality check "
                "— review before shipping."
            )
        say(f"Drafted policy -> {written}")
        record = record_written(
            history_dir,
            slug,
            written,
            source="generate",
            metadata={
                "org": org.name,
                "document_kind": "acceptable-use",
                "owner": owner,
                **provenance,
            },
        )
        if record is not None:
            say(
                f"Recorded {slug!r} v{record.version} in {history_dir} "
                f"(+{record.lines_added}/-{record.lines_removed} lines)."
            )


#: The catalog a plan's control text comes from, and the FedRAMP catalog whose
#: additional requirement a plan quotes when the crosswalk maps to FedRAMP (450).
PLAN_CATALOG = ACCEPTABLE_USE_CATALOG
PLAN_FEDRAMP_CATALOG = Path("data/frameworks/fedramp/controls.json")


def _generate_plan_cmd(
    kind: str,
    *,
    topics_path: Path | None,
    out: Path | None,
    history_dir: Path,
    overwrite_edits: bool,
    max_cost: float | None,
):
    """`generate --document continuous-monitoring`: CA-7's Continuous
    Monitoring Plan (450), the reference plan, on 418's mechanism.

    Everything that can refuse does so before a provider is built, as for
    the acceptable-use kind: the destination, an edited file, the catalog,
    the control's items, the crosswalk, the boundary."""
    import frontmatter

    from policyforge.content.provenance import (
        existing_metadata,
        merge_frontmatter,
        stamp_with_body_hash,
    )
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.export.markdown_exporter import check_markdown_quality, write_markdown
    from policyforge.generate import plans
    from policyforge.generate.policy_writer import OrgContext
    from policyforge.history.version_store import record_document, record_written, stream_slug
    from policyforge.ingest.schema import load_controls
    from policyforge.library import catalog_trace
    from policyforge.llm import boundary, ledger, spend
    from policyforge.org.context import apply_substitutions
    from policyforge.parameters.ledger import apply_to_controls, load_ledger
    from policyforge.textfile import loads_frontmatter

    if kind != plans.CONTINUOUS_MONITORING:
        # `--document`'s choices stop this before here; said, not asserted,
        # because an assert is gone under `python -O` (bandit B101).
        raise click.UsageError(f"There is no plan kind {kind!r}.")
    title, control = plans.CONTINUOUS_MONITORING_TITLE, "CA-7"
    if out is not None and out.suffix == ".md":
        out_path = out
    else:
        base = out if out is not None else _content_dir(None) / TIER_DIRECTORY["plan"]
        out_path = base / f"{kind}.md"
    problem = _out_problem(out_path)
    if problem:
        raise click.UsageError(problem)
    existing_text = _existing_document(out_path)
    if existing_text is not None and not overwrite_edits:
        state = edit_state(existing_text)
        if state != UNEDITED:
            raise click.UsageError(_not_overwritten(out_path, state))

    if not PLAN_CATALOG.exists():
        raise click.UsageError(
            f"The {kind} plan reads its control text from {PLAN_CATALOG}, which does not "
            "exist. Run from the project root."
        )
    controls = load_controls(PLAN_CATALOG)
    # Decided parameter values go in before drafting, as for the acceptable-use
    # kind: a metric or frequency the organization recorded is one the draft
    # restates, not one it leaves as a placeholder.
    decisions = load_ledger(ACCEPTABLE_USE_PARAMETERS)
    originals = controls
    if decisions:
        applied = apply_to_controls(controls, decisions)
        controls, filled = applied
        _echo_applied(decisions, filled)
        _echo_unapplied(applied)
    # The undecided ones carry their ledger key into the draft (240).
    from policyforge.parameters.tokens import mark_undecided, resolve_tokens

    controls, marked = mark_undecided(originals, controls)
    try:
        plan = plans.ca7_sections(controls)
    except LookupError as exc:
        raise click.ClickException(f"{PLAN_CATALOG}: {exc}") from exc
    for line in plan.left_out:
        say(f"Not in this plan: {line}.")

    if ACCEPTABLE_USE_CROSSWALK.exists():
        crosswalk = _current_crosswalk(ACCEPTABLE_USE_CROSSWALK)
    else:
        crosswalk = None
        say(
            f"No crosswalk at {ACCEPTABLE_USE_CROSSWALK}: the traceability appendix lists the "
            "800-53 controls only. Run `policyforge map` to add the other catalogs'."
        )
    fedramp = ""
    if "fedramp" in ((crosswalk or {}).get(control) or {}):
        if PLAN_FEDRAMP_CATALOG.exists():
            fedramp = plans.fedramp_requirement(load_controls(PLAN_FEDRAMP_CATALOG))
        else:
            say(
                f"The crosswalk maps {control} to FedRAMP, but {PLAN_FEDRAMP_CATALOG} isn't "
                "there, so FedRAMP's additional requirement isn't quoted."
            )

    config = budgeted(load_config(), max_cost)
    org_cfg = config.get("org", {})
    profile = load_org_profile(config)
    org = OrgContext(
        name=org_cfg.get("name", ""),
        industry=org_cfg.get("industry", ""),
        vendors=profile.unkeyed_vendors,
        profile=profile,
    )
    owner = _anchor_owner(control, topics_path)

    content = boundary.classify_path(PLAN_CATALOG, config)
    trace = _catalog_keys(
        [
            (
                PLAN_CATALOG.name,
                [catalog_trace(PLAN_CATALOG, content.framework_id or PLAN_CATALOG.name)],
            )
        ]
    )
    decision = boundary.check(content, boundary.classify_provider(config.get("llm") or {}), config)
    if not decision.allowed:
        raise boundary.BoundaryViolation(
            f"Refusing to draft the {title} with the configured provider.\n"
            f"{decision.explain()}\n"
            + boundary.refusal_advice(decision, otherwise=boundary.ENFORCE_ADVICE)
        )
    # Before the request (727).
    system, prompt, max_tokens = plans.drafting_request(
        org, title=title, sections=plan.sections, owner=owner
    )
    slug = stream_slug("plan", kind)
    with (
        spend_run(
            config,
            calls=1,
            input_tokens=spend.input_tokens_of(system, prompt),
            max_tokens=max_tokens,
        ) as provider,
        ledger.about(slug, site="generate", content_class=content.klass) as scope,
    ):
        text = plans.draft(org, provider, title=title, sections=plan.sections, owner=owner)
    assembled = plans.assemble_plan(
        text, title=title, plan=plan, crosswalk=crosswalk, fedramp=fedramp
    )
    if len(assembled.missing) == len(plan.sections):
        raise click.ClickException(
            f"The draft of the {title} named none of its sections, so nothing was written. "
            "Its headings: " + (", ".join(repr(h) for h in assembled.dropped) or "none")
        )
    if assembled.tags:
        say(
            f"{title}: removed {len(assembled.tags)} citation tag(s) from the body; "
            "the controls are in the appendix."
        )
    if assembled.by_position:
        say(
            f"{title}: read by position, the headings naming no section: "
            + ", ".join(f"{h!r} as {s}" for h, s in assembled.by_position)
        )
    if assembled.dropped:
        say(
            f"{title}: dropped what the draft wrote outside its sections: "
            + ", ".join(repr(h) for h in assembled.dropped)
        )
    if assembled.missing:
        say(
            f"{title}: the draft wrote nothing for {', '.join(assembled.missing)}, "
            "so each has a placeholder to fill."
        )

    tokens = resolve_tokens(assembled.text, marked)
    substituted = apply_substitutions(tokens.text, profile, scope=None, owner=owner)
    document = substituted.text
    _echo_placeholders(substituted, prefix=f"{out_path.name}: ")
    _echo_parameter_tokens(tokens, tier="plan", prefix=f"{out_path.name}: ")
    _echo_bracketed_prose(substituted.prose, prefix=f"{out_path.name}: ")
    parsed = loads_frontmatter(document)
    parsed.metadata, owner_note = merge_frontmatter(
        parsed.metadata,
        existing_metadata(existing_text),
        tier="plan",
        topic="",
        owner=owner,
        binding=None,
        policy=None,
    )
    if owner_note:
        say(owner_note)
    provenance = scope.provenance()
    stamped = stamp_with_body_hash(
        frontmatter.dumps(parsed) + "\n",
        {**(provenance if provenance.get("models") else {}), **trace},
    )
    if existing_text is not None and edit_state(existing_text) != UNEDITED:
        kept = record_document(
            history_dir,
            slug,
            existing_text,
            source="replaced-by-generate",
            metadata={"path": str(out_path), "replaced_by": "generate --overwrite-edits"},
        )
        if kept is not None:
            say(
                f"Recorded the replaced {out_path} as {slug!r} v{kept.version} in "
                f"{history_dir} (+{kept.lines_added}/-{kept.lines_removed} lines)."
            )
    written = write_markdown(stamped, output_dir=out_path.parent, filename=out_path.name)
    if not check_markdown_quality(written):
        say(f"WARNING: {written} did not pass the mdformat quality check — review before shipping.")
    say(f"Drafted plan -> {written}")
    record = record_written(
        history_dir,
        slug,
        written,
        source="generate",
        metadata={"org": org.name, "document_kind": kind, "owner": owner, **provenance},
    )
    if record is not None:
        say(
            f"Recorded {slug!r} v{record.version} in {history_dir} "
            f"(+{record.lines_added}/-{record.lines_removed} lines)."
        )


@declares(calls_model=True, writes=("content", "output"))
@cli.command("generate")
@click.option(
    "--document",
    "document_kind",
    type=click.Choice(["acceptable-use", "continuous-monitoring"]),
    default=None,
    help="Draft a document of its own kind rather than a topic's: 'acceptable-use' writes "
    "the Acceptable Use Policy and its Privileged User Rules addendum from a fixed set of "
    "800-53 controls; 'continuous-monitoring' writes CA-7's Continuous Monitoring Plan "
    "under docs/plans/. Takes no --synthesis, --standard or --policy.",
)
@click.option(
    "--tier",
    type=click.Choice(["standard", "policy", "procedure"]),
    default="standard",
    help="Document tier to draft. 'policy' and 'procedure' require --standard, so they "
    "can reference the Standard document by name; 'policy' with --policy drafts one "
    "Policy over every Standard that names it instead.",
)
@click.option(
    "--synthesis",
    "synthesis_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Path to a synthesized topic markdown file produced by `policyforge synthesize`. "
    "Required unless --policy is given.",
)
@click.option(
    "--standard",
    "standard_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Path to the already-generated Standard document this Policy or Procedure "
    "implements. Required when --tier policy or --tier procedure, except with --policy.",
)
@click.option(
    "--policy",
    "policy_name",
    default=None,
    help="Draft one Policy over every Standard whose topic names it (--tier policy). "
    "Reads the Policy and its topics from the registry (--topics), and the Standards "
    "from the content tree.",
)
@click.option(
    "--topics",
    "topics_path",
    default=None,
    type=click.Path(path_type=Path),
    help="The topic registry --policy reads (default: config/topics.yaml).",
)
@click.option(
    "--out",
    default=None,
    type=click.Path(path_type=Path),
    help="Where to write the drafted document (default: docs/<tier>s/<synthesis-filename>).",
)
@click.option(
    "--history-dir",
    default=_DEFAULT_HISTORY_DIR,
    type=click.Path(path_type=Path),
    help="Where local version history is recorded (default: output/.history). "
    "See `policyforge history`.",
)
@click.option(
    "--overwrite-edits",
    is_flag=True,
    default=False,
    help="Replace the target even though it was edited since `generate` wrote it, or was "
    "never written by `generate`. The replaced file is recorded in history first.",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Refuse, writing nothing (exit 1), when a drafted Standard or Procedure cites "
    "nowhere a topic anchor the text it was drafted from carries. Without it the document "
    "is written and the missing anchors are a warning.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="List each organization-defined phrase left as written.",
)
@max_cost_option
@reads_catalogs_once
def generate_cmd(
    document_kind: str | None,
    tier: str,
    synthesis_path: Path | None,
    standard_path: Path | None,
    policy_name: str | None,
    topics_path: Path | None,
    out: Path | None,
    history_dir: Path,
    overwrite_edits: bool,
    strict: bool,
    verbose: bool,
    max_cost: float | None,
):
    """Draft a Standard, Policy, or Procedure document from a synthesized topic."""
    if document_kind is not None:
        if synthesis_path is not None or standard_path is not None or policy_name is not None:
            raise click.UsageError(
                "--document drafts a standalone document: it takes neither "
                "--synthesis, --standard, nor --policy."
            )
        if document_kind != "acceptable-use":
            return _generate_plan_cmd(
                document_kind,
                topics_path=topics_path,
                out=out,
                history_dir=history_dir,
                overwrite_edits=overwrite_edits,
                max_cost=max_cost,
            )
        return _generate_acceptable_use_cmd(
            topics_path=topics_path,
            out=out,
            history_dir=history_dir,
            overwrite_edits=overwrite_edits,
            max_cost=max_cost,
        )

    # Every check that needs no model, first (#220): before config, catalogs
    # or a provider, so a wrong argument is named as one rather than failing
    # on a provider that can't be built, or after building one it never uses.
    if policy_name is not None:
        if tier != "policy":
            raise click.UsageError(
                f"--policy drafts a Policy, so it needs --tier policy (this is --tier {tier})."
            )
        if synthesis_path is not None or standard_path is not None:
            raise click.UsageError(
                "--policy drafts from the Standards in the content tree: it takes neither "
                "--synthesis nor --standard."
            )
        return _generate_policy_group(
            _policy_group(policy_name, topics_path),
            topics_path=topics_path,
            out=out,
            history_dir=history_dir,
            overwrite_edits=overwrite_edits,
            verbose=verbose,
            max_cost=max_cost,
        )
    if synthesis_path is None:
        raise click.UsageError("--synthesis is required (or --policy NAME with --tier policy).")
    return _generate_topic(
        tier,
        synthesis_path,
        standard_path,
        topics_path=topics_path,
        out=out,
        history_dir=history_dir,
        overwrite_edits=overwrite_edits,
        strict=strict,
        verbose=verbose,
        max_cost=max_cost,
    )


def _generate_policy_group(
    group,
    *,
    topics_path: Path | None,
    out: Path | None,
    history_dir: Path,
    overwrite_edits: bool,
    verbose: bool,
    max_cost: float | None,
) -> None:
    """`generate --tier policy --policy NAME`: one Policy drafted from the Standards that name it
    (22, part 2b), with no synthesis, and assembled around the draft by code."""
    from policyforge.content.provenance import existing_metadata, read_generated_by
    from policyforge.generate.policy_group import (
        assemble_policy,
        generate_policy_group,
        group_content_class,
        group_drafting_request,
        policy_slug,
        render_standards,
    )
    from policyforge.generate.policy_writer import TopicContext

    tier = "policy"
    out_path, existing_text, slug = _draft_target(
        out, tier, policy_slug(group.policy.name) + ".md", overwrite_edits
    )
    config, profile, org = _drafting_org(max_cost)

    # No synthesis: the Policy is drafted from its Standards (22, part 2b).
    topic_context = TopicContext(
        owner=group.policy.owner,
        cadence=group.policy.cadence,
        policy=group.policy.name,
    )
    drafted_from = f"the Standards under Policy {group.policy.name!r}"
    if group.policy.owner:
        say(f"Policy owner from the registry: {group.policy.owner}")
    else:
        say(
            f"Policy {group.policy.name!r} declares no owner in the registry, so the "
            "draft will use [Responsible Team]."
        )

    # The Policy is drawn from its Standards: the most guarded of them is
    # what the model call is checked against.
    content = group_content_class(group, config)
    _refuse_outside_boundary(content, drafted_from, config)

    # Built before any provider call, so a catalog that can't be read stops
    # the run before it spends anything rather than after the draft exists.
    from policyforge.content.tags import disk_scope

    # A Policy is drafted from Standards, not from a catalog set: brackets
    # are read against every catalog on disk, and none survive into it.
    citation_scope, scope_note = disk_scope(), "Citations read against every catalog on disk."
    # One statement per cited section of each Standard (542), each written
    # from that section's requirements.
    standards_text, owed = render_standards(group, citation_scope)
    statements = sum(len(sections) for sections in owed.values())
    say(
        f"Drafting {statements} Policy statement(s), one per cited section: "
        + ", ".join(f"{title} {len(sections)}" for title, sections in owed.items())
        + "."
    )
    uncited = [title for title, sections in owed.items() if not sections]
    if uncited:
        say(
            f"  {len(uncited)} Standard(s) cite no requirement in any section, so the Policy "
            "gives them no statement: " + ", ".join(uncited)
        )

    request = group_drafting_request(org, group, standards_text, statements)
    with _drafting(config, slug, request, content_class=content.klass, content_reason="") as (
        provider,
        scope,
    ):
        document = generate_policy_group(
            org, provider, group=group, standards_text=standards_text, statements=statements
        )

    # A Policy carries no parameter tokens: any key in it is removed.
    document = _filled(
        document,
        carried={},
        tier=tier,
        out_path=out_path,
        verbose=verbose,
        profile=profile,
        citation_scope=citation_scope,
        standard_title="",
        owner=topic_context.owner,
        scope_note=scope_note,
    )

    # What a reader relies on to find the Standards is written by code, not
    # the model: each Standard has its section, and the closing list is
    # built from the files (22, part 2b).
    from policyforge.content.matrix import _display_names

    assembled = assemble_policy(
        document,
        group,
        citation_scope,
        link_from=out_path.parent,
        framework_names=_display_names(config),
        org_name=org.name,
    )
    document = assembled.text
    if assembled.tags_removed:
        say(
            f"Removed {len(assembled.tags_removed)} citation tag(s) from the Policy: it "
            "carries none; what it rests on is the Standards it names."
        )
    if assembled.tags_unresolved:
        say(
            f"Removed {len(assembled.tags_unresolved)} tag-shaped span(s) that don't "
            "resolve in the catalogs on disk: " + ", ".join(assembled.tags_unresolved)
        )
    if assembled.statements_missing:
        say(
            "The draft wrote no Policy Statements section, and code cannot write "
            "commitments the Standards did not state. Regenerate."
        )
    if assembled.sections_added:
        say(
            "Wrote placeholder section(s) the draft left out: "
            + ", ".join(assembled.sections_added)
            + ". Fill the bracketed text."
        )
    if assembled.roles_replaced:
        say("The draft's own Roles & Responsibilities was replaced by the registry's owners.")
    if assembled.owners_unnamed:
        say(
            f"{len(assembled.owners_unnamed)} Standard(s) have no owner in the registry, "
            "so Roles & Responsibilities carries [Policy Owner Title] for: "
            + ", ".join(assembled.owners_unnamed)
        )
    if assembled.lists_dropped:
        say(
            f"Dropped {len(assembled.lists_dropped)} section(s) the draft wrote: a list "
            "of Standards (the closing list is written from the files), or one headed "
            "as a Standard this Policy does not govern: "
            + ", ".join(repr(h) for h in assembled.lists_dropped)
        )
    if assembled.omitted:
        say(
            f"{len(assembled.omitted)} Standard(s) had no section in the draft, so each was "
            "given a plain one naming it: " + ", ".join(assembled.omitted)
        )
    say(
        f"Policy statements: {assembled.statements_written} of {assembled.statements_owed} "
        "owed, one per Standard section that cites a requirement."
    )
    if assembled.statements_absent:
        say(
            f"WARNING: {len(assembled.statements_absent)} cited Standard section(s) have no "
            "statement in the draft, and code never writes one: "
            + "; ".join(assembled.statements_absent)
            + ". Regenerate, or write each by hand; `policyforge check` lists them as "
            "Policy gaps."
        )
    if assembled.statements_unplaced:
        say(
            f"{len(assembled.statements_unplaced)} statement(s) lead with a name that is no "
            "cited section of their Standard, so they carry no frameworks: "
            + "; ".join(assembled.statements_unplaced)
        )
    if assembled.statements_unattributed:
        say(
            f"WARNING: {len(assembled.statements_unattributed)} heading(s) are shared by "
            "sections of one Standard that cite different frameworks, so which section a "
            "statement under them was written for can't be said, and they carry no "
            "frameworks: "
            + "; ".join(assembled.statements_unattributed)
            + ". Give each section its own heading in the Standard, then draft the Policy again."
        )
    if assembled.foreign:
        say(
            "WARNING: the draft names Standard(s) this Policy does not govern: "
            + ", ".join(assembled.foreign)
            + ". Edit the sentence, or regenerate."
        )
    if not group.policy.description.strip():
        say(
            f"Policy {group.policy.name!r} has no description in the registry, so Purpose "
            "opens with the draft's text alone."
        )
    say(
        f"Standards under this Policy: {len(group.standards)} "
        f"({', '.join(s.title for s in group.standards)})."
    )

    # The page a Policy is published to is declared on the Policy itself.
    confluence_binding: dict | None = None
    page = group.policy.page("confluence")
    if page:
        container, page_title = page
        confluence_binding = (
            {"space": container, "title": page_title} if container else {"title": page_title}
        )
    earlier_meta = existing_metadata(existing_text)
    if earlier_meta.get("topic"):
        # The file was a single topic's Policy: this one is the group's, so
        # what belonged to that topic's page is not carried onto it.
        say(
            f"{out_path} was the Policy drafted for topic {str(earlier_meta['topic'])!r}; "
            "its topic, owner and page binding are not carried onto the group's Policy."
        )
        earlier_meta = {
            k: v
            for k, v in earlier_meta.items()
            if k not in ("topic", "confluence", "targets", "owner")
        }
    parsed = _frontmatter(
        document,
        earlier_meta,
        tier=tier,
        topic_context=topic_context,
        binding=confluence_binding,
        policy_key=group.policy.name,
        fan_out=[],
        segment=None,
        traced=None,
    )

    drawn_from = [
        (s.relative, read_generated_by(s.metadata).get("catalogs")) for s in group.standards
    ]
    sources = {s.relative: _standard_digest(s.path) for s in group.standards}
    stamp_fields = _stamp_fields(
        scope,
        drawn_from,
        topic_context.owner,
        tier="policy-group",
        sources=sources,
        config=config,
        fan_out=[],
    )
    _record_replaced(existing_text, history_dir, slug, out_path)
    written = _write_draft(parsed, stamp_fields, out_path, tier)
    _record_draft(
        history_dir,
        slug,
        {
            "org": org.name,
            "synthesis_source": drafted_from,
            "policy": group.policy.name,
            "standards": [standard.relative for standard in group.standards],
            **scope.provenance(),
        },
        scope=scope,
        existing_text=existing_text,
        written=written,
    )
    if _write_matrix(config, None, history_dir, topics_path):
        raise BlocksNotRefreshed(1)


def _generate_topic(
    tier: str,
    synthesis_path: Path,
    standard_path: Path | None,
    *,
    topics_path: Path | None,
    out: Path | None,
    history_dir: Path,
    overwrite_edits: bool,
    strict: bool,
    verbose: bool,
    max_cost: float | None,
) -> None:
    """`generate --synthesis`: a topic's Standard, Policy or Procedure drafted from its synthesis,
    a Policy or Procedure citing the Standard `--standard` names."""
    from policyforge.content.provenance import existing_metadata
    from policyforge.generate.policy_writer import (
        TopicContext,
        drafting_request,
        extract_title,
        generate_policy,
        generate_procedure,
        generate_standard,
    )
    from policyforge.synthesis.merge import read_synthesis

    standard_title = ""
    if tier in ("policy", "procedure"):
        if standard_path is None:
            raise click.UsageError(
                f"--standard is required when --tier {tier}, so the {tier.capitalize()} "
                "can reference its Standard document by name."
            )
        try:
            standard_text = standard_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise click.UsageError(
                f"--standard {standard_path} can't be read as a UTF-8 text file: {exc}"
            ) from exc
        try:
            standard_title = extract_title(standard_text)
        except ValueError as exc:
            raise click.UsageError(
                f"--standard {standard_path} has no '# ' title, which the {tier.capitalize()} "
                "cites it by. Point --standard at a Standard `generate` drafted."
            ) from exc

    out_path, existing_text, slug = _draft_target(out, tier, synthesis_path.name, overwrite_edits)
    config, profile, org = _drafting_org(max_cost)

    # Topic ownership travels in the synthesis file's frontmatter, written by
    # `synthesize --topic-name`. Files without it still work — they just draft
    # with [Responsible Team] placeholders, as before.
    metadata, topic_synthesis = read_synthesis(synthesis_path.read_text(encoding="utf-8"))
    topic_context = TopicContext(
        name=str(metadata.get("topic") or ""),
        owner=owner_name(metadata.get("owner")),
        cadence=str(metadata.get("cadence") or ""),
        evidence=list(metadata.get("evidence") or []),
        playbook=list(metadata.get("playbook") or []),
        policy=str(metadata.get("policy") or ""),
        direct_anchors=[str(a) for a in metadata.get("direct_anchors") or []],
    )
    drafted_from = str(synthesis_path)
    if tier == "standard" and topic_context.name:
        topic_context.policy = _registry_policy(topic_context.name, topic_context.policy)
    if topic_context.owner:
        say(f"Topic owner from synthesis frontmatter: {topic_context.owner}")
    else:
        say(
            "No owner in the synthesis frontmatter — the draft will use "
            "[Responsible Team]. Re-run `synthesize --topic-name` to record one."
        )
    if not topic_context.name:
        say("No topic in the synthesis frontmatter.")

    # A topic's fan-out to segment Procedures (#200 PR 2): the Standard is one
    # per topic, from the topic's synthesis; each segment Procedure is drafted
    # from that segment's own synthesis (80's 7412). Decided here, before any
    # provider, so a wrong pairing is refused rather than paid for.
    fan_out = _topic_segments(topic_context.name, config, topics_path) if topic_context.name else []
    segment = None
    segment_slug = str(metadata.get("segment") or "").strip()
    if segment_slug and tier != "procedure":
        raise click.UsageError(
            f"{synthesis_path} is segment {segment_slug!r}'s synthesis, which drafts that "
            f"segment's Procedure only. Draft the {tier.capitalize()} from the topic's own "
            "synthesis."
        )
    if tier == "procedure":
        if segment_slug:
            segment = next((s for s in fan_out if s.slug == segment_slug), None)
            if segment is None:
                declared = ", ".join(repr(s.slug) for s in fan_out) or "none"
                raise click.UsageError(
                    f"{synthesis_path} is segment {segment_slug!r}'s synthesis, but topic "
                    f"{topic_context.name!r} does not fan out to it (its segments: {declared}). "
                    "Add it to the topic's `procedures:` in the registry, or re-run "
                    "`synthesize` for one it declares."
                )
            topic_context.segment = segment
        elif fan_out:
            import shlex

            raise click.UsageError(
                f"Topic {topic_context.name!r} fans out to segment Procedures ("
                + ", ".join(s.slug for s in fan_out)
                + "), each drafted from its own segment synthesis: `policyforge synthesize "
                f"--topic-name {shlex.quote(topic_context.name)} --segment <slug>`, then "
                "`generate --tier procedure` on that file."
            )

    # The class the synthesis was drawn from, checked before any provider is
    # built: `classify_path` reads what the file states (650), so this and
    # `boundary --path` give one answer. A restatement of HITRUST text under
    # output/ reached a hosted model one command after `synthesize` had refused
    # to send the text itself, before a synthesis carried its class (339).
    from policyforge.llm import boundary

    content = boundary.classify_path(synthesis_path, config)
    if tier == "procedure":
        content = _with_standard_class(content, standard_path, standard_text, config)
    _refuse_outside_boundary(content, drafted_from, config)
    content_reason = (
        content.reason
        if content.reason.endswith(boundary.UNANCHORED)
        else boundary.cause_of(content, synthesis_path)
    )

    # Built before any provider call, so a catalog that can't be read stops
    # the run before it spends anything rather than after the draft exists.
    citation_scope, scope_note = _run_scope(metadata.get("derived_from"), config)
    _say_reference_in_synthesis(topic_synthesis, synthesis_path, config)

    drafted_text = topic_synthesis
    if tier == "procedure":
        drafted_text = _procedure_input(
            standard_text,
            standard_path=standard_path,
            standard_title=standard_title,
            citation_scope=citation_scope,
            segment=segment,
            config=config,
            topic_synthesis=topic_synthesis,
            synthesis_path=synthesis_path,
        )

    request = drafting_request(
        tier, drafted_text, org, standard_title=standard_title, topic=topic_context
    )
    from policyforge.llm import first_budget, spend

    # Sized from the step, before the call (945), by the rule `build`'s plan uses,
    # from the prompt sent here (`first_budget.planned` says where the two can
    # differ). A Policy keeps its own.
    draft_system, draft_prompt, base = request
    budget = first_budget.planned(
        config, slug, spend.input_tokens_of(draft_system, draft_prompt), base
    )
    request = (draft_system, draft_prompt, budget)
    with _drafting(
        config, slug, request, content_class=content.klass, content_reason=content_reason
    ) as (provider, scope):
        if tier in ("policy", "procedure"):
            # `standard_title` was read and checked before the provider (#220).
            generator = generate_policy if tier == "policy" else generate_procedure
            document = generator(
                drafted_text,
                org,
                provider,
                standard_title=standard_title,
                topic=topic_context,
                max_tokens=budget,
            )
        else:
            from policyforge.generate.playbook_repair import PlaybookRepairFailed
            from policyforge.org.context import org_actors

            try:
                document = generate_standard(
                    topic_synthesis,
                    org,
                    provider,
                    topic=topic_context,
                    org_actors=org_actors(config),
                    max_tokens=budget,
                )
            except PlaybookRepairFailed as exc:
                raise click.ClickException(str(exc)) from exc

    document = _filled(
        document,
        carried=_carried_parameters(metadata) if tier != "policy" else {},
        tier=tier,
        out_path=out_path,
        verbose=verbose,
        profile=profile,
        citation_scope=citation_scope,
        standard_title=standard_title,
        owner=topic_context.owner,
        scope_note=scope_note,
    )

    traced = None
    if tier == "standard":
        document = _standard_post(
            document,
            topic_context=topic_context,
            citation_scope=citation_scope,
            config=config,
            metadata=metadata,
            fan_out=fan_out,
            synthesis_path=synthesis_path,
            out_path=out_path,
        )
    elif tier == "procedure":
        document, traced = _procedure_post(
            document,
            segment=segment,
            topic_context=topic_context,
            standard_text=standard_text,
            standard_title=standard_title,
            citation_scope=citation_scope,
        )

    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, registry_if_readable

    confluence_binding: dict | None = None
    if topic_context.name:
        registry, unreadable = registry_if_readable(DEFAULT_TOPICS_PATH, require_owner=False)
        if unreadable is not None:
            # Not fatal here: the draft is already paid for, and losing it
            # over a binding would be worse. But never silent: the document
            # goes out without its `confluence:` block and says why.
            say(f"{unreadable.refusal} So no confluence: binding was written for this document.")
        topics = registry.topics if registry is not None else []
        match = next((t for t in topics if t.name.lower() == topic_context.name.lower()), None)
        if match:
            target = match.target("confluence")
            page_title = (target.get("pages") or {}).get(tier)
            if segment is not None:
                # A segment Procedure's page is its segment's (6990 section 4),
                # never the topic's one Procedure page.
                page_title = dict(match.segment_pages("confluence")).get(segment.slug)
            if page_title:
                space = target.get("space")
                confluence_binding = (
                    {"space": space, "title": page_title} if space else {"title": page_title}
                )
    parsed = _frontmatter(
        document,
        existing_metadata(existing_text),
        tier=tier,
        topic_context=topic_context,
        binding=confluence_binding,
        policy_key=topic_context.policy if tier == "standard" else None,
        fan_out=fan_out,
        segment=segment,
        traced=traced,
    )

    # The topic anchors the model was given, against what the drafted
    # Standard or Procedure cites (602), read as `satisfies` reads it. Given
    # means in the text it drafted from (product's ruling 8376), so an anchor
    # the synthesis already lacked is warned about once, at `synthesize`.
    # Only an anchor the run's catalogs hold in a catalog topics anchor
    # (8384): no citation could be credited with any other (8398).
    # A Policy cites nothing by design, and is skipped.
    anchors = None
    if tier != "policy":
        from types import SimpleNamespace

        from policyforge.topics.satisfies import (
            cited_anchors,
            mentioned_anchors,
            scope_anchor_ids,
        )

        topic_anchors = [str(a) for a in metadata.get("nist_controls") or []]
        mentioned = mentioned_anchors(drafted_text, topic_anchors)
        held = scope_anchor_ids(citation_scope)
        sent = [a for a in topic_anchors if a in mentioned and a in held]
        drafted = SimpleNamespace(body=parsed.content, metadata=parsed.metadata)
        anchors = _AnchorCheck(
            sent,
            cited_anchors(drafted, citation_scope),
            f"cited in the drafted {tier.capitalize()}",
        )
        if strict and anchors.missing:
            raise click.ClickException(anchors.refusal(out_path, tier.capitalize()))

    from policyforge.content import inputs as stamped_inputs

    drawn_from = [(synthesis_path.name, metadata.get("catalogs"))]
    sources = {"synthesis": stamped_inputs.file_digest(synthesis_path)}
    if standard_path is not None:
        sources["standard"] = _standard_digest(standard_path)
    stamp_fields = _stamp_fields(
        scope,
        drawn_from,
        topic_context.owner,
        tier=tier,
        sources=sources,
        config=config,
        fan_out=fan_out,
    )
    _record_replaced(existing_text, history_dir, slug, out_path)
    if tier == "standard":
        _standard_matter(
            parsed,
            document,
            config=config,
            topic_context=topic_context,
            topics_path=topics_path,
            stamp_fields=stamp_fields,
            out_path=out_path,
            synthesis_path=synthesis_path,
            fan_out=fan_out,
            history_dir=history_dir,
            slug=slug,
        )
    written = _write_draft(parsed, stamp_fields, out_path, tier)
    if anchors is not None:
        anchors.echo()
    # The Version the blocks state is predicted from the body as it will be
    # read back (`_predicted_body`); `_write_matrix`'s refresh below writes
    # them again from history's latest record whatever the prediction was.
    _record_draft(
        history_dir,
        slug,
        {"org": org.name, "synthesis_source": drafted_from, **scope.provenance()},
        scope=scope,
        existing_text=existing_text,
        written=written,
    )
    if _write_matrix(config, synthesis_path.parent, history_dir, topics_path):
        raise BlocksNotRefreshed(1)


def _draft_target(
    out: Path | None, tier: str, default_name: str, overwrite_edits: bool
) -> tuple[Path, str | None, str]:
    """Where a draft goes, the document already there and the history stream it is recorded
    in: the path and the document checked before any model call."""
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.history.version_store import stream_slug

    # Where the draft goes, checked now (#226): it's written only after the
    # model call, so an unwritable path would lose a paid draft.
    # Writes into the shared content tree (_content_dir(), #385), under
    # the directory `check` reads this tier from (#411).
    out_path = out or _content_dir(None) / TIER_DIRECTORY[tier] / default_name
    problem = _out_problem(out_path)
    if problem:
        raise click.UsageError(problem)

    # A document already there may hold a person's edits, and the content tree
    # is where those live (#385, 80's ruling): it is replaced only if it is
    # exactly what `generate` last wrote there, or `--overwrite-edits` says so.
    # Asked now, before the model call, so a refusal never costs a draft.
    existing_text = _existing_document(out_path)
    if existing_text is not None and not overwrite_edits:
        state = edit_state(existing_text)
        if state != UNEDITED:
            raise click.UsageError(_not_overwritten(out_path, state))

    # Every call the drafting makes is attributed to this document, so the
    # version-history stamp below names the model that actually wrote it
    # rather than the one config happened to hold. Those differ whenever a
    # cascade escalates, which is exactly when the difference matters.
    return out_path, existing_text, stream_slug(tier, out_path.stem)


def _say_reference_in_synthesis(text: str, synthesis_path: Path, config: dict) -> None:
    """One line, before any provider, when the synthesis cites statements the declared
    scope does not process (product's ruling 982/15086): one written before this
    release, or under another `frameworks.scoping`, still holds them, and the draft is
    written from it as it stands. Read as `check` reads a document's tags, so the
    count is the one `check` would give for a document citing all of them."""
    from policyforge.content.checks.citations import reference_statements_cited

    held = reference_statements_cited(text, config)
    if not held:
        return
    levels = len({(key, level) for key, _, level, _ in held})
    statements = "statement" if len(held) == 1 else "statements"
    on = "level" if levels == 1 else "levels"
    say(
        f"{synthesis_path} cites {len(held)} reference-level {statements} on {levels} {on} "
        "the declared scope does not process, and the draft is written from it as it "
        "stands; `check` warns on a document that cites them. Re-run `synthesize` for "
        "this topic, or `build`, to draft without them."
    )


def _drafting_org(max_cost: float | None):
    """The run's config under `--max-cost`, its organization profile, and the organization the
    draft is written for."""
    from policyforge.generate.policy_writer import OrgContext

    config = budgeted(load_config(), max_cost)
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
    return config, profile, org


def _refuse_outside_boundary(content, drafted_from: str, config: dict) -> None:
    """The draft's content class against the configured provider, before any provider is built."""
    from policyforge.llm import boundary

    decision = boundary.check(content, boundary.classify_provider(config.get("llm") or {}), config)
    if not decision.allowed:
        raise boundary.BoundaryViolation(
            f"Refusing to draft from {drafted_from} with the configured provider.\n"
            f"{decision.explain()}\n"
            + boundary.refusal_advice(
                decision,
                otherwise=(
                    "  Point `llm:` at a local model for this run, or — if this provider really "
                    "is inside your boundary — declare that with `llm.classification`."
                ),
            )
        )


@contextmanager
def _drafting(config: dict, slug: str, request, *, content_class, content_reason: str):
    """The provider and the ledger scope a draft's model call is made under. `request` is the
    system prompt, prompt and output budget the call will send."""
    # Refused here, with nothing spent, when the draft can't fit under
    # `--max-cost`, by the estimate every other command with that flag uses
    # (727). A re-send the draft turns out to need is the running total's.
    from policyforge.llm import ledger, spend

    draft_system, draft_prompt, draft_tokens = request
    # The class goes on the scope as well as through the boundary check, so
    # each call's ledger record says what it carried and the provenance
    # stamped into the version history says what the document was drawn from.
    with (
        spend_run(  # #379: what the run cost, said once
            config,
            calls=1,
            input_tokens=spend.input_tokens_of(draft_system, draft_prompt),
            max_tokens=draft_tokens,
        ) as provider,
        ledger.about(
            slug, site="generate", content_class=content_class, content_reason=content_reason
        ) as scope,
    ):
        yield provider, scope


def _filled(
    document: str,
    *,
    carried: dict,
    tier: str,
    out_path: Path,
    verbose: bool,
    profile,
    citation_scope,
    standard_title: str,
    owner,
    scope_note: str,
) -> str:
    """The draft's parameter tokens and role placeholders filled by code, and every bracket left
    said."""
    # Parameter tokens before the role placeholders (240): a token's label
    # names a parameter's decision, never a role. Only a Standard or a
    # Procedure carries them; any key in a Policy is removed.
    from policyforge.parameters.restore import DOCUMENT, LINE, restore_unbracketed
    from policyforge.parameters.tokens import resolve_tokens

    if carried and tier in ("standard", "procedure"):
        # A placeholder the model wrote as plain words, put back where exactly one
        # parameter matches (502, part 2b); a Procedure's citations sit on its
        # workflow headings as well as its steps, so its candidates are every
        # control it cites.
        restoration = restore_unbracketed(
            document, carried, scope=DOCUMENT if tier == "procedure" else LINE
        )
        document = restoration.text
        _echo_restoration(restoration, prefix=f"{out_path.name}: ", verbose=verbose)
    tokens = resolve_tokens(document, carried)
    document = tokens.text

    # Fill the role placeholders here rather than trusting the prompt to have
    # done it consistently. Same document plus same config gives the same
    # output every time, with no model in the loop.
    from policyforge.org.context import apply_substitutions

    substituted = apply_substitutions(
        document,
        profile,
        citation_scope,
        # The Standard a Procedure names is its reference, not a placeholder (#266).
        ignore=[standard_title] if standard_title else None,
        owner=owner,
    )
    say(scope_note)
    document = substituted.text
    if substituted.filled:
        pairs = sorted({f"{label} -> {value}" for label, value in substituted.filled})
        say(f"Filled {len(substituted.filled)} role placeholder(s): " + ", ".join(pairs))
    # Three lists, each with advice that fits (#222, #228, 607): a declared
    # role is filled at the setting named for it; anything else unfilled is no
    # role a config key fills; a citation that doesn't resolve is fixed in the
    # tag or the catalog set. Together they are every bracket left, as one
    # list was before.
    _echo_placeholders(substituted)
    _echo_parameter_tokens(tokens, tier=tier)
    _echo_bracketed_prose(substituted.prose)
    if substituted.unresolved_citations:
        say(
            f"{len(substituted.unresolved_citations)} citation(s) that don't resolve against "
            "this run's catalogs: " + ", ".join(substituted.unresolved_citations)
        )
        # A role written in citation shape (`[Tier 2 Support]`) lands here too
        # (80's ruling 3707 on PR 227), so the advice covers it.
        say(
            "  Check each tag's spelling, or add that framework's catalog to the run, "
            "then regenerate. If one is a role, not a citation, add it under "
            "`org.vendors` or `org.teams`."
        )
    return document


def _procedure_input(
    standard_text: str,
    *,
    standard_path: Path,
    standard_title: str,
    citation_scope,
    segment,
    config: dict,
    topic_synthesis: str,
    synthesis_path: Path,
) -> str:
    """What a Procedure is drafted from: its Standard's cited requirements, and what was left
    out said."""
    # Drafted from the Standard's requirements, not the synthesis again
    # (536; product's P2 on 486), so every step carries out a requirement
    # a Standard section states. A segment's Procedure is given the
    # citations of its segment's catalogs only (default 3), and, for a
    # passage that also cites another catalog, its own synthesis's
    # requirements in place of the passage's words (ruling (c), 7631).
    from functools import partial

    from policyforge.generate.procedure_input import procedure_input
    from policyforge.segments import in_segment, segment_framework_keys
    from policyforge.textfile import loads_frontmatter

    keep = (
        partial(in_segment, keys=segment_framework_keys(segment, config))
        if segment is not None
        else None
    )
    given = procedure_input(
        loads_frontmatter(standard_text).content,
        citation_scope,
        keep=keep,
        synthesis=topic_synthesis,
    )
    where = f" in segment {segment.slug!r}'s catalogs" if segment is not None else ""
    if not given.requirements:
        raise click.ClickException(
            f"--standard {standard_path} has no requirement citing a catalog of this run"
            f"{where}, so there is nothing to draft the Procedure from. Point --standard "
            "at the Standard `generate` drafted from this topic's synthesis."
        )
    say(f"Drafting from {given.requirements} cited requirement(s) of {standard_title!r}{where}.")
    if given.playbook:
        say(
            f"  Left out {given.playbook} that cite only the NIST AI RMF Playbook: its "
            "suggestions are the Standard's to state, not a Procedure's to carry out."
        )
    if given.outside:
        say(f"  Left out {given.outside} that cite no catalog of this segment.")
    if given.replaced:
        say(
            f"  {given.replaced} also cite a catalog outside this segment: each is given as "
            f"the requirements of {synthesis_path.as_posix()} that cite its parts in the "
            "segment, under the same Standard heading, so no other catalog's words reach "
            "this Procedure."
        )
    if given.unmatched:
        say(
            f"  {len(given.unmatched)} requirement(s) the Standard cites in this segment have "
            f"no requirement in {synthesis_path.as_posix()} citing them, so no step is "
            "drafted for them: "
            + ", ".join(sorted(f"{c} {i}".strip() for c, i in given.unmatched))
            + ". Re-run `synthesize` for this segment, or check its synthesis."
        )
    return given.text


def _standard_post(
    document: str,
    *,
    topic_context,
    citation_scope,
    config: dict,
    metadata: dict,
    fan_out: list,
    synthesis_path: Path,
    out_path: Path,
) -> str:
    """A drafted Standard's parent-Policy sentence, source blocks and list of Procedures, all
    written by code."""
    # The citation form and source wording the user asked for (#17, 80's
    # 6048): deterministic, from the run's catalogs, after the model call.
    # Done after the brackets above are read, so their reports are of the
    # document the model wrote; the blocks add no tags.
    from policyforge.content.sources import (
        add_source_blocks,
        drop_unworded_mapped_ids,
        normalize_tags,
    )
    from policyforge.generate.policy_writer import with_parent_policy

    # The Standard names its parent Policy in one sentence (22, part 2;
    # 80's 5919), or says it has none. Written here, not asked of the
    # model, so it is always there, and is the registry's name for it.
    document, titled = with_parent_policy(document, topic_context.policy)
    if not titled:
        say("The draft has no '# ' title, so the parent-Policy sentence is its first line.")
    document = normalize_tags(document, citation_scope)
    # Licensed text is quoted unless the organization sets `false` (the
    # user's ruling on 902, reversing the opt-in of 80's 6048): unset or
    # blank is the default. A value that isn't a YAML boolean is still
    # off, and said (b5 on PR 430: `bool()` read the string "false" as on,
    # and put a licensed catalog's text in the Standard).
    setting = (config.get("standards") or {}).get("quote_licensed")
    quote_licensed = _quote_licensed(config)
    if not isinstance(setting, bool) and setting is not None:
        say(
            f"standards.quote_licensed is {setting!r}, not true or false, so licensed "
            "text is not quoted. Write `true` (no quotes) to quote it."
        )
    sources = _run_sources(metadata.get("derived_from"), config)
    document, blocks = add_source_blocks(
        document, sources, citation_scope, quote_licensed=quote_licensed
    )
    if blocks:
        withheld = sources.licensed and not quote_licensed
        say(
            f"Added {blocks} source block(s): each cited requirement once, at its first "
            "citation, in the catalogs' own words"
            + (
                "; licensed catalogs by id and title only (standards.quote_licensed is off)."
                if withheld
                else "."
            )
        )
        # A mapped id stays on a line only where the line is its catalog's
        # wording (618, product's ruling 8443). Only once the blocks are
        # written, so each id taken off a line is still in a block, at its
        # first citation; a draft that came with blocks of its own is left alone.
        document, unworded = drop_unworded_mapped_ids(document, sources, citation_scope)
        if unworded:
            ids = sorted(set(unworded))
            say(
                f"Took {len(unworded)} mapped citation(s) off lines that are not that "
                "catalog's wording; each is still in a source block, at its first citation: "
                + ", ".join(ids[:5])
                + (" ..." if len(ids) > 5 else "")
            )
    if fan_out:
        # The Procedures under this Standard, from the registry and config
        # (#200 PR 2), at the names `generate` gives segment Procedures.
        import os

        from policyforge.content.tree import TIER_DIRECTORY
        from policyforge.generate.segment_procedures import (
            segment_file_name,
            segment_procedure_title,
            with_procedures_section,
        )

        procedures_dir = _content_dir(None) / TIER_DIRECTORY["procedure"]
        entries = []
        for each in fan_out:
            target = procedures_dir / segment_file_name(synthesis_path.stem, each.slug)
            link = os.path.relpath(target, out_path.parent).replace(os.sep, "/")
            entries.append((segment_procedure_title(topic_context.name, each.name), link))
        document, dropped = with_procedures_section(document, entries)
        if dropped:
            say(
                "The draft wrote its own 'Procedures under this Standard'; it was dropped "
                "and the list written from the registry."
            )
        say(
            f"Procedures under this Standard: {len(entries)} "
            f"({', '.join(title for title, _ in entries)})."
        )
    return document


def _procedure_post(
    document: str,
    *,
    segment,
    topic_context,
    standard_text: str,
    standard_title: str,
    citation_scope,
):
    """A drafted Procedure's segment title and its citations moved into its frontmatter, both
    by code. Returns the document and the traceability that was moved."""
    if segment is not None:
        # A segment Procedure's title says which segment it is for (6990
        # section 4), written by code so two segments never share a title.
        from policyforge.generate.segment_procedures import segment_procedure_title, with_title

        document = with_title(document, segment_procedure_title(topic_context.name, segment.name))

    # A Procedure's body carries no citations, and the Procedure still
    # carries its own, in its frontmatter (product's ruling (c) on 536,
    # 7592). Done after the brackets above are read, so their reports are
    # of the document the model wrote.
    from policyforge.content.traceability import MATRIX_PATH, trace_procedure, with_pointer
    from policyforge.textfile import loads_frontmatter

    traced = trace_procedure(document, loads_frontmatter(standard_text).content, citation_scope)
    document = with_pointer(traced.text, standard_title)
    say(
        f"Moved {traced.moved} citation tag(s) from {traced.sections} workflow section(s) "
        "into the Procedure's frontmatter (`traceability:`), and pointed Related Standard "
        f"at {MATRIX_PATH}."
    )
    if traced.sections == 0:
        say(
            "  The draft has no `###` workflow sections, so no section has an entry of its "
            "own. Regenerate."
        )
    if traced.tag_only_steps:
        taken = sum(n for _, n in traced.tag_only_steps)
        where = ", ".join(f"{section} ({n})" for section, n in traced.tag_only_steps)
        say(
            f"  {taken} step(s) held nothing but citation tags, so they were taken out and "
            f"their tags recorded against the section, not a step: {where}"
        )
    if traced.unmatched:
        shown = ", ".join(traced.unmatched[:5]) + (" ..." if len(traced.unmatched) > 5 else "")
        say(
            f"{len(traced.unmatched)} workflow section(s) carry out no requirement a "
            f"section of {standard_title!r} cites: {shown}"
        )
    return document, traced


def _frontmatter(
    document: str,
    earlier_meta: dict,
    *,
    tier: str,
    topic_context,
    binding: dict | None,
    policy_key: str | None,
    fan_out: list,
    segment,
    traced,
):
    """The drafted document parsed, with its frontmatter merged over what was at the target."""
    # Topic, owner, tier and any Confluence binding travel in the document's
    # frontmatter (#384), merged with the provenance stamp so publish, check
    # and Zardoz can tell what each document is and who owns it.
    from policyforge.content.provenance import merge_frontmatter
    from policyforge.content.traceability import TRACEABILITY_KEY
    from policyforge.textfile import loads_frontmatter

    # Merged with the frontmatter already at the target, as `pull` merges
    # (#404): `generate` updates the keys it owns (the stamp, topic, tier) and
    # keeps every other, a hand-set owner and the binding's pulled version
    # included. The body hash covers the body only, so this is what keeps a
    # frontmatter-only edit from being replaced without a word.
    parsed = loads_frontmatter(document)
    parsed.metadata, owner_note = merge_frontmatter(
        parsed.metadata,
        earlier_meta,
        tier=tier,
        topic=topic_context.name,
        owner=topic_context.owner,
        binding=binding,
        policy=policy_key,
    )
    if owner_note:
        say(owner_note)
    # The keys of the fan-out are generate's own (#200 PR 2): set from the
    # registry each run, and gone when the topic no longer fans out.
    if tier == "standard" and fan_out:
        parsed.metadata["procedures"] = [s.slug for s in fan_out]
    else:
        parsed.metadata.pop("procedures", None)
    if segment is not None:
        parsed.metadata["segment"] = segment.slug
    else:
        parsed.metadata.pop("segment", None)
    # Rewritten whenever the document is (7592), so no entry outlives its draft.
    if traced is not None:
        parsed.metadata[TRACEABILITY_KEY] = traced.block
    else:
        parsed.metadata.pop(TRACEABILITY_KEY, None)
    return parsed


def _stamp_fields(
    scope, drawn_from: list, owner, *, tier: str, sources: dict, config: dict, fan_out: list
) -> dict:
    """The provenance stamp a draft is written with. `tier` is `policy-group` for a Policy
    drafted from its Standards."""
    from policyforge.content import inputs as stamped_inputs
    from policyforge.generate.segment_procedures import fan_out_input

    # Stamped into the document, not just into the gitignored local history.
    # The question "which documents did that model touch" has to be
    # answerable from a checkout by someone who was not here — see
    # content/provenance.py. Written before the quality check so that what
    # mdformat judges is the file that ships.
    provenance = scope.provenance()
    # Every document carries the hash of its body (#385), so the next run can
    # tell an edit from what it wrote. With no model recorded there is no
    # attribution to make, and the block holds the hash and the catalogs.
    # What the document was drawn from (392), `sources`, so a later `build`
    # can tell whether anything it depends on has changed since.
    return {
        **(provenance if provenance.get("models") else {}),
        **_catalog_keys(drawn_from),
        # The owner taken from the synthesis, so the next run can tell a stale
        # copy of the registry from an owner a person set (392 part 2b).
        **({STAMPED_OWNER: str(owner)} if owner else {}),
        **stamped_inputs.stamp(
            stamped_inputs.tier_inputs(
                tier=tier,
                sources=sources,
                org=config.get("org") or {},
                config=config,
                fan_out=fan_out_input(fan_out) if tier == "standard" else None,
            )
        ),
        # The date a Standard was written, which its canned blocks read (537).
        **({canned.GENERATED_ON: canned.today()} if tier == "standard" else {}),
    }


def _record_replaced(existing_text: str | None, history_dir: Path, slug: str, out_path: Path):
    """An edited document `--overwrite-edits` replaces, recorded in history first, as
    its body (`version_store.document_body`, 1020)."""
    from policyforge.history.version_store import record_document

    # The replaced file goes into history BEFORE it is replaced, and the run
    # says so. Only `--overwrite-edits` gets here with anything to keep. Done
    # before the canned blocks are written so the Version they state is the
    # one this run's record will have.
    if existing_text is not None and edit_state(existing_text) != UNEDITED:
        kept = record_document(
            history_dir,
            slug,
            existing_text,
            source="replaced-by-generate",
            metadata={"path": str(out_path), "replaced_by": "generate --overwrite-edits"},
        )
        if kept is None:
            say(f"The replaced {out_path} is already the latest recorded version of {slug!r}.")
        else:
            say(
                f"Recorded the replaced {out_path} as {slug!r} v{kept.version} in {history_dir} "
                f"(+{kept.lines_added}/-{kept.lines_removed} lines)."
            )


def _standard_matter(
    parsed,
    document: str,
    *,
    config: dict,
    topic_context,
    topics_path: Path | None,
    stamp_fields: dict,
    out_path: Path,
    synthesis_path: Path,
    fan_out: list,
    history_dir: Path,
    slug: str,
) -> None:
    """A Standard's front and back matter, written into `parsed` by code. The
    Version they state is the one the file's body will be recorded as
    (`_predicted_body`, 1020)."""
    # The Standard's front and back matter (537): written by code from the
    # registry, config and this stamp, over the final frontmatter (so a
    # hand-set owner kept above is the owner shown), and left out of the
    # history record and of the body hash. The Version is the record's.
    from policyforge.generate.policy_writer import parent_policy_sentence
    from policyforge.history.version_store import next_version

    version = next_version(history_dir, slug, _predicted_body(parsed, stamp_fields))
    owner_shown = str(parsed.metadata.get("owner") or "")
    canned_cadence, canned_scope = _registry_cadence_and_scope(
        topic_context.name, topic_context.cadence, topics_path
    )
    parsed.content = canned.apply(
        parsed.content,
        canned.standard_facts(
            config=config,
            topic=topic_context.name,
            owner=owner_shown,
            cadence=canned_cadence,
            scope=canned_scope,
            body=parsed.content,
            policy=topic_context.policy,
            stamp=stamp_fields,
            standard_dir=out_path.parent,
            content_dir=_content_dir(None),
            stem=synthesis_path.stem,
            segments=fan_out,
            version=version,
            matrix_pending=True,
        ),
        parent_sentence=parent_policy_sentence(topic_context.policy),
    )


def _predicted_body(parsed, stamp_fields: dict) -> str:
    """The body `parsed` will be read back with once written (1020): as
    `_write_draft` formats and stamps it, read as `version_store.document_body`
    reads a file. Taken before the canned blocks go in, which that leaves out."""
    import frontmatter

    from policyforge.content.provenance import stamp_with_body_hash
    from policyforge.history.version_store import document_body

    return document_body(stamp_with_body_hash(frontmatter.dumps(parsed) + "\n", stamp_fields))


def _write_draft(parsed, stamp_fields: dict, out_path: Path, tier: str):
    """The draft written with its frontmatter and stamp, and checked by mdformat."""
    import frontmatter

    from policyforge.content.provenance import stamp_with_body_hash
    from policyforge.export.markdown_exporter import check_markdown_quality, write_markdown

    with_meta = frontmatter.dumps(parsed) + "\n"
    stamped = stamp_with_body_hash(with_meta, stamp_fields)
    written = write_markdown(stamped, output_dir=out_path.parent, filename=out_path.name)
    if not check_markdown_quality(written):
        say(f"WARNING: {written} did not pass the mdformat quality check — review before shipping.")
    say(f"Drafted {tier} -> {written}")
    return written


def _record_draft(
    history_dir: Path,
    slug: str,
    metadata: dict,
    *,
    scope,
    existing_text: str | None,
    written,
) -> None:
    """The draft recorded in its history stream as the file was written, read back
    (`version_store.record_written`, 1020), and what changed said."""
    from policyforge.history.version_store import record_written

    # The provenance stamp replaces a bare `model` read out of config. The
    # day a model is found to systematically weaken cited requirements — the
    # failure `content/deontic.py` detects — the question is which documents
    # it touched, and config's answer is only ever what was configured most
    # recently. This one is what answered, with the prompt hashes that
    # produced it, at no cost at generation time.
    record = record_written(
        history_dir,
        slug,
        written,
        source="generate",
        metadata=metadata,
    )
    if scope.models:
        say(f"Drafted by: {', '.join(scope.models)} ({len(scope.records)} call(s))")
    if record is None:
        # The record compares the file's BODY with the last recorded one. The
        # file on disk can still have changed (its frontmatter, its canned
        # blocks, or an edit just replaced); never say "no change" over a file
        # that was.
        try:
            rewritten = existing_text is not None and existing_text != Path(written).read_text(
                encoding="utf-8"
            )
        except (OSError, UnicodeDecodeError):
            rewritten = True
        if rewritten:
            say(
                f"The written body is the same as the last recorded version of {slug!r}; "
                f"{written} was rewritten (its frontmatter or canned blocks) and history "
                "is unchanged."
            )
        else:
            say(
                f"No content change since the last recorded version of {slug!r} "
                "— history unchanged."
            )
    else:
        say(
            f"Recorded {slug!r} v{record.version} in {history_dir} "
            f"(+{record.lines_added}/-{record.lines_removed} lines)."
        )


class BlocksNotRefreshed(SystemExit):
    """`generate`'s exit 1 over a Standard whose canned blocks can't be written (795's ruling):
    its own document is written, and `build`, which runs it as a step, carries on past this."""


def _write_matrix(
    config: dict | None,
    synthesis_dir: Path | None,
    history_dir: Path | None = None,
    topics_path: Path | None = None,
) -> list[Path]:
    """The program's traceability matrix, computed again from the whole
    content tree (536). The whole file, not only this topic's rows: its header
    names the documents it was computed from, so rows computed at different
    times would be named against documents some were not computed from.

    Then each Standard's canned blocks are written again (537), by `generate`
    of any tier and by `build` alike: what they state about the documents
    around the Standard is what the program holds once this document is
    written, not what it held when the Standard was. Returns the Standards
    whose blocks could not be written (`_refresh_canned_blocks`).

    Then the matrix is written once more, from the tree the refresh left (984):
    its header records the tree it was computed from (`traceability_inputs`),
    and the refresh rewrites Standards, so the first file's header would name
    a tree that no longer stands. The first write stays, because a Standard's
    block links the matrix only where its file is there."""
    from policyforge.content.matrix import summary, write_program

    def write():
        return write_program(_content_dir(None), synthesis_dir or Path("output/synthesis"), config)

    try:
        write()
    except OSError as exc:
        say(f"WARNING: the traceability matrix was not written: {exc}")
        return _refresh_canned_blocks(config, synthesis_dir, history_dir, topics_path)
    not_refreshed = _refresh_canned_blocks(config, synthesis_dir, history_dir, topics_path)
    try:
        written, matrix = write()
    except OSError as exc:
        say(f"WARNING: the traceability matrix was not written again: {exc}")
    else:
        say(f"Traceability matrix -> {written} ({summary(matrix)}).")
    return not_refreshed


def _quote_licensed(config: dict) -> bool:
    """`standards.quote_licensed` as `generate` reads it: on when unset or
    blank (the user's ruling on 902), off for `false` and for any value that
    isn't a YAML boolean."""
    setting = (config.get("standards") or {}).get("quote_licensed")
    return setting is None or setting is True


def _rebuilt_source_blocks(path: Path, text: str, body: str, derived_from, config, cache) -> str:
    """`text` with its source blocks written again from their own ids under
    today's `standards.quote_licensed` (product's ruling (a) on 902), each
    requirement listed once, at its first citation (944), its body hash
    recorded again, as `parameters/fill.py` restamps an unedited
    document. `text` itself where nothing changes, and where the Standard
    isn't rebuilt: one with a source block that has no close, or one edited,
    unhashed or unstamped since `generate` wrote it, each named. A block
    whose name isn't one catalog's in the synthesis's set is left as written
    and named, whether or not anything else changes. `cache`
    holds each catalog set's sources and scope across the Standards."""
    from policyforge.content.provenance import BODY_SHA256, read_generated_by, stamp_with_body_hash
    from policyforge.content.sources import (
        has_source_blocks,
        rebuild_source_blocks,
        unclosed_source_blocks,
    )
    from policyforge.textfile import loads_frontmatter

    if not has_source_blocks(body):
        return text
    unclosed = unclosed_source_blocks(body)
    if unclosed:
        say(
            f"The source blocks of {path} were not rebuilt: the block opened at body line "
            f"{unclosed[0]} has no close. `policyforge check` names it."
        )
        return text
    key = tuple(str(s) for s in derived_from or [])
    if key not in cache:
        cache[key] = (_run_sources(derived_from, config), _run_scope(derived_from, config)[0])
    sources, scope = cache[key]
    rebuilt, left = rebuild_source_blocks(
        body, sources, scope, quote_licensed=_quote_licensed(config)
    )
    if left:
        # Said whatever else changed (eng4 on PR 912): with every block left,
        # the rebuild changes nothing, and a block quoting a licensed catalog
        # that was removed or renamed would keep its text without a word.
        say(
            f"{len(left)} source block(s) of {path} were left as written, with the text "
            f"they were written with: their names are not one catalog's in the "
            f"synthesis's set ({', '.join(left[:3])}). Regenerate it to rebuild them."
        )
    if rebuilt == body:
        return text
    state = edit_state(text)
    if state != UNEDITED:
        # Compared as the stamp would store it: a catalog title's run of
        # spaces is one space once written, and is no change.
        if [" ".join(line.split()) for line in rebuilt.split("\n")] != [
            " ".join(line.split()) for line in body.split("\n")
        ]:
            say(
                f"The source blocks of {path} were not rebuilt (each requirement listed "
                f"once, at its first citation, and quoted as standards.quote_licensed "
                f"says): it is {state} since `generate` wrote it. Regenerate it to "
                f"rebuild them."
            )
        return text
    stamp = dict(read_generated_by(loads_frontmatter(text).metadata))
    stamp.pop(BODY_SHA256, None)
    return stamp_with_body_hash(text[: len(text) - len(body)] + rebuilt, stamp)


def _refresh_canned_blocks(
    config: dict | None,
    synthesis_dir: Path | None,
    history_dir: Path | None = None,
    topics_path: Path | None = None,
) -> list[Path]:
    """Each Standard's canned blocks (537) written again from what is on disk
    now, in place with nothing else touched but the source blocks (below). A
    Procedure written after the Standard, a Policy that has appeared since, a
    new Version or a changed registry leaves the last `generate`'s blocks
    stale, and `build` follows
    every one of them. A Standard that holds no block is left alone (it gets
    them from `generate`). The body hash stays true: the blocks are not in it,
    so a hand-edited Standard stays held for its text and has its blocks
    refreshed all the same.

    First, its source blocks are rebuilt under today's
    `standards.quote_licensed` (`_rebuilt_source_blocks`, 902). They are in
    the body hash, so only an unedited Standard is rebuilt, and its hash is
    recorded again; any other is named and left as it is.

    Returns the Standards whose fresh blocks are text no document can hold, an
    input that can never be written anywhere (795's ruling). A file or a registry
    that can't be read is a state the project is in (755): a warning, not counted."""
    import yaml

    from policyforge.content.provenance import read_generated_by
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.history.version_store import load_history, stream_slug
    from policyforge.synthesis.merge import read_synthesis
    from policyforge.textfile import frontmatter_body, loads_frontmatter

    config = config or {}
    content = _content_dir(None)
    standards = content / TIER_DIRECTORY["standard"]
    if not standards.is_dir():
        return []
    synthesis_dir = synthesis_dir or Path("output/synthesis")
    not_refreshed: list[Path] = []
    run_sources: dict = {}
    for path in sorted(standards.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
            metadata = loads_frontmatter(text).metadata
        except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
            # A neighbor's frontmatter that does not parse is that file's
            # problem, named here: it must not fail the `build` that is
            # refreshing the others.
            say(
                f"WARNING: the canned blocks of {path} were not refreshed: it could not be "
                f"read ({type(exc).__name__})."
            )
            continue
        body = frontmatter_body(text)
        if not text.endswith(body) or not canned.has_canned_blocks(body):
            continue
        topic = str(metadata.get("topic") or "")
        try:
            synthesis_meta, _ = read_synthesis((synthesis_dir / path.name).read_text("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            synthesis_meta = {}
        # Before the canned blocks, which read the quoting from the blocks.
        on_disk = text
        rebuilt = _rebuilt_source_blocks(
            path, text, body, synthesis_meta.get("derived_from"), config, run_sources
        )
        if rebuilt != text:
            text, body = rebuilt, frontmatter_body(rebuilt)
        try:
            segments = _topic_segments(topic, config, topics_path) if topic else []
        except click.UsageError as exc:
            say(
                f"WARNING: the canned blocks of {path} were not refreshed: "
                f"{exc.format_message().splitlines()[0]}"
            )
            continue
        policy = _registry_policy(topic, str(synthesis_meta.get("policy") or ""), quiet=True)
        cadence, scope = _registry_cadence_and_scope(
            topic, str(synthesis_meta.get("cadence") or ""), topics_path
        )
        history = load_history(
            history_dir or _DEFAULT_HISTORY_DIR, stream_slug("standard", path.stem)
        )
        facts = canned.standard_facts(
            config=config,
            topic=topic,
            owner=owner_name(metadata.get("owner")),
            cadence=cadence,
            scope=scope,
            body=body,
            policy=policy,
            stamp=read_generated_by(metadata),
            standard_dir=path.parent,
            content_dir=content,
            stem=path.stem,
            segments=segments,
            version=history[-1].version if history else 1,
        )
        fresh = canned.refresh(body, facts)
        if fresh != body or text != on_disk:
            try:
                write_text_lf(path, text[: len(text) - len(body)] + fresh)
            except UnicodeEncodeError as exc:
                # The registry's, not this file's: encoded before anything is written, so the
                # Standard keeps its blocks, and the others are still to refresh (795).
                say(f"WARNING: the canned blocks of {path} were not refreshed: {cant_hold(exc)}.")
                not_refreshed.append(path)
                continue
            if text != on_disk:
                say(
                    f"Rebuilt the source blocks of {path}: each requirement listed once, "
                    "at its first citation, and quoted as standards.quote_licensed says."
                )
            if fresh != body:
                say(f"Refreshed the canned blocks of {path}.")
    return not_refreshed
