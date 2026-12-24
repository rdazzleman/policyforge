"""The organization's breakdown of requirement statements into elements:
propose it, review it, see its state (983)."""

from __future__ import annotations

from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _enforce_catalogs,
    _most_restrictive,
    budgeted,
    controls_option,
    get_provider,
    load_config_or_empty,
    max_cost_option,
    say,
    spend_run,
)

_controls_option = controls_option("A controls.json. Repeatable.")
_framework_option = click.option(
    "--framework", default=None, help="The framework, as its catalog names it."
)
_elements_option = click.option(
    "--elements",
    "elements_path",
    type=click.Path(path_type=Path),
    default=None,
    help="The breakdown file (default: config/elements/<framework>.yaml).",
)


@cli.group("elements")
def elements_group():
    """Your organization's breakdown of each requirement statement into elements.

    A model proposes each statement's elements, every one a clause of the
    statement's own text; a guard refuses an element that adds a word the
    statement lacks, or quotes a span it doesn't hold. A person accepts,
    edits or rejects each set, and only accepted sets are used, while the
    statement is the one reviewed. The breakdown is your organization's,
    never the framework's own evaluative elements. For a licensed catalog
    the file is licensed-derived text: keep it in a private repository.
    """


def _statements(controls_paths, framework: str | None, config: dict, *, whole: bool):
    """(framework, [requirement], controls) for the one framework that has
    requirement statements among the catalogs, or the one named."""
    from policyforge.cli.crosswalk import _published_catalogs, _resolve_controls
    from policyforge.mapping.crosswalk import normalize_framework

    paths = _resolve_controls(controls_paths, config=config)
    controls = _published_catalogs(paths, whole=whole)
    with_statements = sorted({c.framework for c in controls if c.requirements})
    if framework is None:
        if len(with_statements) != 1:
            named = ", ".join(with_statements) or "none"
            raise click.UsageError(
                "Pass --framework: elements break down requirement statements, and the "
                f"catalogs loaded hold them for {named}."
            )
        framework = with_statements[0]
    want = normalize_framework(framework)
    requirements = [
        r for c in controls if normalize_framework(c.framework) == want for r in c.requirements
    ]
    if not requirements:
        raise click.UsageError(
            f"No {framework} requirement statements in the loaded catalogs "
            f"(those with statements: {', '.join(with_statements) or 'none'})."
        )
    return framework, requirements, controls, paths


def _open_store(framework: str, elements_path: Path | None):
    from policyforge.cli.crosswalk import _refuse_bundled_destination
    from policyforge.frameworks.elements import (
        ElementsError,
        ElementStore,
        default_path,
        load_store,
    )
    from policyforge.mapping.crosswalk import normalize_framework

    path = elements_path or default_path(framework)
    _refuse_bundled_destination(path)
    if not path.exists():
        return ElementStore(framework, path=path)
    try:
        store = load_store(path)
    except ElementsError as exc:
        raise click.ClickException(str(exc)) from exc
    if normalize_framework(store.framework) != normalize_framework(framework):
        raise click.ClickException(
            f"{path} breaks down {store.framework!r}, not {framework!r}. Pass --elements."
        )
    return store


def _save(store) -> None:
    from policyforge.cli.crosswalk import _write
    from policyforge.frameworks.elements import dump_store

    _write(store.path, dump_store(store))


@declares(calls_model=True, writes=("config",))
@elements_group.command("propose")
@_framework_option
@_controls_option
@_elements_option
@click.option("--only", multiple=True, help="Propose for this requirement id only. Repeatable.")
@max_cost_option
def elements_propose(framework, controls_paths, elements_path, only, max_cost):
    """Ask the configured model for each statement's elements.

    One call per statement the declared scope counts. A statement whose set a
    person has reviewed is never asked again while the statement is unchanged;
    one still awaiting review is asked again only when named with --only.
    Nothing proposed is used until `policyforge elements review` accepts it.
    """
    from policyforge.frameworks.elements import (
        PROPOSED,
        carry_numbers,
        framework_slug,
        statement_sha256,
    )
    from policyforge.frameworks.elements_propose import (
        PROPOSE_ELEMENTS_PROMPT,
        PROPOSE_ELEMENTS_TOKENS,
        propose_set,
        render,
    )
    from policyforge.llm import ledger, spend

    config = budgeted(load_config_or_empty(), max_cost)
    framework, requirements, _, paths = _statements(controls_paths, framework, config, whole=False)
    # Statement text is sent to the provider, so a catalog that may not leave
    # is refused here as `synthesize` refuses it, and a licensed one is
    # noticed and ledgered.
    classified = _enforce_catalogs(paths, config)
    store = _open_store(framework, elements_path)

    if only:
        wanted = set(only)
        missing = wanted - {r.requirement_id for r in requirements}
        if missing:
            raise click.UsageError(
                f"Not {framework} statements the declared scope counts: "
                + ", ".join(sorted(missing))
            )
    asked = []
    for requirement in requirements:
        entry = store.sets.get(requirement.requirement_id)
        current = entry is not None and entry.statement_sha256 == statement_sha256(
            requirement.statement
        )
        if only and requirement.requirement_id not in only:
            continue
        if current and entry.status != PROPOSED:
            if only:
                say(f"{requirement.requirement_id}: reviewed ({entry.status}); left as it is.")
            continue
        if current and not only:
            continue
        asked.append(requirement)
    say(f"{len(asked)} of {len(requirements)} {framework} statement(s) to propose for.")
    if not asked:
        return

    def schema_provider(config):
        provider = get_provider(config)
        if not getattr(provider, "supports_schema", lambda: False)():
            raise click.ClickException(
                "The configured provider cannot hold a reply to a schema, and elements read "
                "out of free prose are not ones to put in front of a reviewer."
            )
        return provider

    planned_input = sum(
        spend.input_tokens_of(PROPOSE_ELEMENTS_PROMPT, render(r.statement)) for r in asked
    )
    errors: list[str] = []
    refused = 0
    with (
        spend_run(
            config,
            calls=len(asked),
            input_tokens=planned_input,
            max_tokens=PROPOSE_ELEMENTS_TOKENS,
            planned=len(asked),
            build=schema_provider,
        ) as provider,
        ledger.about(
            f"elements/{framework_slug(framework)}",
            site="elements-propose",
            content_class=_most_restrictive(classified),
        ),
    ):
        model = str((config.get("llm") or {}).get("model") or getattr(provider, "model", "unknown"))
        for number, requirement in enumerate(asked, start=1):
            proposal = propose_set(requirement, provider=provider, proposed_by=model)
            tag = f"[{number}/{len(asked)}] {requirement.requirement_id}"
            if proposal.error:
                errors.append(f"{requirement.requirement_id}: {proposal.error}")
                say(f"{tag}: error: {proposal.error}")
                continue
            # Numbered against the set it replaces: an element kept keeps its
            # number, and a withdrawn one's is never given out again (15417).
            store.sets[requirement.requirement_id] = carry_numbers(
                store.sets.get(requirement.requirement_id), proposal.set
            )
            # Written after every statement, so an interrupted run keeps what
            # it paid for.
            _save(store)
            verdict = proposal.verdict
            line = f"{tag}: {len(proposal.set.elements)} element(s)"
            if verdict.refused:
                refused += 1
                line += f", refused by the guard ({len(verdict.reasons())} reason(s))"
            if verdict.uncovered:
                line += f", {len(verdict.uncovered)} word(s) of the statement in no span"
            say(line)

    say(
        f"\n{len(asked) - len(errors)} proposal(s) written to {store.path}, "
        f"{refused} of them refused by the guard."
    )
    say("Nothing is used until reviewed: policyforge elements review")
    if errors:
        say(f"{len(errors)} statement(s) failed and were left as they were:")
        for line in errors:
            say(f"  {line}")
        raise SystemExit(1)


def _statement_of(requirements, rid: str):
    return next((r for r in requirements if r.requirement_id == rid), None)


@declares(calls_model=False, writes=("config",))
@elements_group.command("review")
@_framework_option
@_controls_option
@_elements_option
@click.option("--accept", multiple=True, help="Accept this statement's set. Repeatable.")
@click.option("--reject", multiple=True, help="Reject this statement's set. Repeatable.")
@click.option(
    "--who",
    default=None,
    help="The person signing, required to accept or reject: the engine can't tell a person "
    "from an account, so the signer names themself.",
)
def elements_review(framework, controls_paths, elements_path, accept, reject, who):
    """Accept or reject proposed sets, or list them with the guard's verdict.

    To edit a set, change its elements in the file, then accept it: the
    guard runs again on acceptance, and a set it refuses is not accepted.
    An edited element keeps its number. To remove one, add its number to
    `retired`; give a new one the number `next` and raise `next` by one.
    A number is never given to two elements. A set whose statement changed
    since it was proposed can't be accepted; propose it again. Rejecting a
    set keeps the statement whole.

    A decision is signed by `--who`, which has no default: a signature says a
    person read the set, and git's `user.name` names whoever set up the clone,
    an agent's account included. Without it nothing changes.
    """
    if (accept or reject) and not (who or "").strip():
        raise click.UsageError(
            "--who is required to accept or reject: name the person who read the sets. "
            "Nothing was recorded."
        )
    from policyforge.frameworks.elements import (
        ACCEPTED,
        PROPOSED,
        REJECTED,
        guard,
        statement_sha256,
    )

    config = load_config_or_empty()
    framework, requirements, _, _ = _statements(controls_paths, framework, config, whole=True)
    store = _open_store(framework, elements_path)
    both = sorted(set(accept) & set(reject))
    if both:
        raise click.UsageError(f"Both accepted and rejected: {', '.join(both)}")

    if not accept and not reject:
        pending = [e for e in store.sets.values() if e.status == PROPOSED]
        say(f"{len(pending)} set(s) awaiting review in {store.path}.")
        for entry in pending:
            requirement = _statement_of(requirements, entry.requirement_id)
            if requirement is None:
                say(f"\n{entry.requirement_id}: no such statement in the loaded catalogs")
                continue
            if entry.statement_sha256 != statement_sha256(requirement.statement):
                say(f"\n{entry.requirement_id}: stale (the statement changed); propose again")
                continue
            verdict = guard(requirement.statement, entry.elements)
            state = "REFUSED by the guard" if verdict.refused else "the guard passes it"
            say(f"\n{entry.requirement_id} ({entry.proposed_by}): {state}")
            narrowed = dict(verdict.narrowed)
            unsaid = dict(verdict.unsaid)
            for element in entry.elements:
                say(f"  {element.number}. {element.text}")
                for fragment in element.spans:
                    say(f"       quotes: {fragment!r}")
                if element.number in unsaid:
                    say("       quotes but doesn't say: " + ", ".join(unsaid[element.number]))
                if element.number in narrowed:
                    say(
                        "       its sentence's words it leaves out: "
                        + ", ".join(narrowed[element.number])
                    )
            for reason in verdict.reasons():
                say(f"  ! {reason}")
            if verdict.uncovered:
                say(f"  in no span: {', '.join(verdict.uncovered)}")
        return

    reviewer = who.strip()
    problems: list[str] = []
    for rid, status in [(r, ACCEPTED) for r in accept] + [(r, REJECTED) for r in reject]:
        entry = store.sets.get(rid)
        requirement = _statement_of(requirements, rid)
        if entry is None:
            problems.append(f"{rid}: no set in {store.path}")
            continue
        if requirement is None:
            problems.append(f"{rid}: no such statement in the loaded catalogs")
            continue
        if status == ACCEPTED:
            if entry.statement_sha256 != statement_sha256(requirement.statement):
                problems.append(f"{rid}: the statement changed since this set was proposed")
                continue
            if not entry.elements:
                problems.append(f"{rid}: no elements to accept; reject it to keep it whole")
                continue
            verdict = guard(requirement.statement, entry.elements)
            if verdict.refused:
                problems.append(f"{rid}: " + "; ".join(verdict.reasons()))
                continue
        entry.status = status
        entry.reviewed_by = reviewer
    if problems:
        # Nothing is written: a review that half-applied would leave a file
        # nobody decided.
        raise click.ClickException("Nothing recorded:\n  " + "\n  ".join(problems))
    _save(store)
    say(f"{len(accept)} accepted, {len(reject)} rejected by {reviewer} -> {store.path}")


@declares(calls_model=False, writes=("nothing",))
@elements_group.command("status")
@_framework_option
@_controls_option
@_elements_option
@click.option(
    "--strict",
    is_flag=True,
    help="Exit non-zero when a set is stale or awaits review.",
)
def elements_status(framework, controls_paths, elements_path, strict):
    """How many statements have elements in use, and which sets are not used."""
    from policyforge.frameworks.elements import ElementsError, attach

    config = load_config_or_empty()
    framework, requirements, controls, _ = _statements(
        controls_paths, framework, config, whole=False
    )
    store = _open_store(framework, elements_path)
    try:
        report = attach(controls, store)
    except ElementsError as exc:
        raise click.ClickException(str(exc)) from exc
    counted = {r.requirement_id for r in requirements}
    used = [rid for rid in report.attached if rid in counted]
    say(
        f"{len(used)} of {len(counted)} {framework} statement(s) have accepted elements in use; "
        f"the rest are measured whole."
    )
    for label, ids in (
        ("stale (the statement changed; propose again)", report.stale),
        ("awaiting review", report.unreviewed),
        ("rejected (kept whole)", report.rejected),
        ("naming no statement the declared scope counts", report.unknown),
    ):
        if ids:
            say(f"{len(ids)} {label}: {', '.join(sorted(ids))}")
    if strict and (report.stale or report.unreviewed):
        raise SystemExit(1)
