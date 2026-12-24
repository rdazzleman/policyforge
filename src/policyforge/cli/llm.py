"""Checking the model connection, the content boundary, and the call ledger."""

from __future__ import annotations

import math
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _content_dir,
    budgeted,
    get_provider,
    load_config,
    load_config_or_empty,
    plan_spend,
    say,
)
from policyforge.config import ConfigError, resolve_config_path
from policyforge.llm.check_record import BY_HAND, RETIRED_REASONS


def _keep(llm, verdict: str, exc: BaseException | None = None) -> None:
    """Write what this check found (`llm.check_record`), so `plan` can say
    when the check is due again (1017). A failure records the exception's
    type name and never its message: a gateway's error text can echo the key.
    A record that can't be written, whatever the write raises, is said on
    stderr by the exception's type name only (eng4, 1018/15809). The check's
    own result and exit code don't change; `plan` reads the record as not
    written."""
    from policyforge.llm import check_record

    name = type(exc).__name__ if exc is not None else None
    try:
        # A class name that is not an identifier is recorded as none, so
        # the provider's own error is what the command ends in.
        check_record.write(llm, verdict, error_type=name if name and name.isidentifier() else None)
    except Exception as err:  # noqa: BLE001 - the check has answered: keep its result
        kind = type(err).__name__
        say(
            f"The check's record was not written ({check_record.RECORD_PATH.as_posix()}: "
            f"{kind if kind.isidentifier() else 'an error'}).",
            err=True,
        )


@declares(calls_model=True, writes=("output",))
@cli.command("llm-check")
@click.option(
    "--max-cost",
    "max_cost",
    type=float,
    default=None,
    help="Refuse the check, before any request, when its one request (one per hop of "
    "a cascade) is estimated to cost more than this many dollars. `plan --run` passes "
    "it from the ceiling. Without it the check runs as it always has, under no ceiling.",
)
def llm_check(max_cost):
    """Confirm your configured API key + model actually work.

    Writes what it found to output/reports/llm-check.json, never the key, so
    `plan` names the check when the llm block changes or the last one failed.
    The record can't see a new key value under the same variable name: after
    changing one, run the check again or `llm-check-retire`.
    """
    from policyforge.llm import check_record

    # Named explicitly because the whole point of POLICYFORGE_CONFIG is
    # running two providers against one working tree, and "which model did
    # that number come from" is the question a comparison has to answer.
    path = resolve_config_path()
    config = load_config()
    llm = config.get("llm")
    # `.env` as `get_provider` loads it, first: the record says a key
    # variable only when one of that name is set (`check_record.sayable`),
    # and the plan decides after the same load.
    from policyforge.config import load_project_dotenv

    load_project_dotenv(config)
    if max_cost is not None:
        # Only under `--max-cost`, which `plan --run` passes from the ceiling:
        # by hand the check runs as it always has, `budget.max_usd` or not.
        # Refused before the provider is built, so a refusal records nothing.
        planned = check_record.estimate(config)
        plan_spend(
            budgeted(config, max_cost),
            calls=planned.calls,
            input_tokens=planned.input_tokens,
            max_tokens=planned.max_tokens,
        )
    try:
        provider = get_provider(config)
    except Exception as exc:
        _keep(llm, check_record.NOT_BUILT, exc)
        raise
    try:
        ok = provider.check()
    except Exception as exc:
        _keep(llm, check_record.FAILED, exc)
        raise
    _keep(llm, check_record.OK if ok else check_record.WRONG_WORD)
    if ok:
        # Asked of the provider rather than read out of config: a cascade
        # has no top-level `model` at all, only two nested blocks, and
        # every provider can already say what it is.
        model = getattr(provider, "model", config["llm"].get("model", "?"))
        say(f"OK — {config['llm']['provider']} / {model} responded (config: {path}).")
        # Where this provider sends its bytes decides what may be sent to
        # it, so it belongs in the one command people run to find out what
        # they are pointed at. `policyforge boundary` has the whole table.
        from policyforge.llm.boundary import classify_provider, licensed_state

        classified = classify_provider(config["llm"])
        say(f"Boundary class: {classified}")
        # Information, never a failure (#888 invariant 7).
        say(f"Licensed: {licensed_state(config, classified)}")
        # Only the variable the provider reads, through the ledger wrapper.
        # A provider that names none (bedrock, vertex, litellm by default)
        # finds its credentials itself, and guessing a name for it could
        # point at a key it never used.
        from policyforge.config import key_source, unread_dotenv_names

        key_env = getattr(provider, "api_key_env", None)
        source = key_source(key_env)
        if source:
            say(f"Key: {key_env} from {source}")
        # Names only. Someone who put a name there on purpose learns it
        # isn't used, rather than finding out from a proxy that never applied.
        unread = unread_dotenv_names()
        if unread:
            noun = "name in .env is" if len(unread) == 1 else "names in .env are"
            say(f"{len(unread)} {noun} not read by PolicyForge: {', '.join(unread)}")
        # Asked of the provider as configured — through the ledger wrapper,
        # not around it — because that is the object every command calls.
        # The one time these went dark on every provider, nothing printed
        # them, and the downgrade was invisible for two days.
        from policyforge.llm.base import capabilities

        report = capabilities(provider)
        summary = ", ".join(f"{name} {'yes' if ok else 'no'}" for name, ok in report.items())
        say(f"Capabilities: {summary}")
    else:
        # Quoted, so a gateway's error text or a model's refusal is seen for what it is
        # rather than guessed at. A provider that keeps no reply says only that it failed.
        reply = getattr(provider, "check_reply", None)
        if not isinstance(reply, str):
            say("Provider responded, but the sanity check didn't match expected output.")
        else:
            lines = reply.strip().splitlines()
            said = f'"{lines[0]}"' if lines else "nothing"
            say(f"Provider responded, but not with the word asked for: it said {said}.")
        raise SystemExit(1)


@declares(calls_model=False, writes=("output",))
@cli.command("llm-check-retire")
@click.option(
    "--reason",
    type=click.Choice(RETIRED_REASONS),
    default=BY_HAND,
    show_default=True,
    help="Why: key-written when a key's value was just written (the console's "
    "Provider page), by-hand otherwise. A word, never a value.",
)
def llm_check_retire(reason):
    """Mark llm-check's record retired, so `plan` names the check again.

    The record hashes the llm block, not the key, so a new key value under the
    same variable name is invisible to it. Whoever writes the value retires
    the record. Makes no model call and sends nothing: it rewrites
    output/reports/llm-check.json with the reason, and the next llm-check
    writes a fresh one. A record it can't read is nothing to retire, which
    `plan` names already; one it can't write is said in one line, and it
    exits 1.
    """
    from policyforge.llm import check_record

    llm = load_config_or_empty().get("llm")
    try:
        path = check_record.retire(reason, llm)
    except Exception as err:  # noqa: BLE001 - said by its type name, never its text
        # The console's Provider page calls this after a Save: it needs words
        # to show, not a traceback (quality, 1024/15911). The type name only,
        # as `_keep` says a record it couldn't write.
        kind = type(err).__name__
        say(
            f"The llm-check record was not retired ({check_record.RECORD_PATH.as_posix()}: "
            f"{kind if kind.isidentifier() else 'an error'}): run llm-check to check again.",
            err=True,
        )
        raise SystemExit(1) from None
    if path is None:
        say(
            "No llm-check record to retire: `plan` names the check already "
            f"({check_record.RECORD_PATH.as_posix()} is missing or unreadable, or its "
            "stamp is not this llm: block's)."
        )
        return
    say(f"Retired {path.as_posix()} ({reason}): `plan` names llm-check until it runs again.")


@declares(calls_model=False, writes=("nothing",))
@cli.command("boundary")
@click.option(
    "--path",
    "paths",
    multiple=True,
    type=click.Path(path_type=Path),
    help="Classify these files or directories too, and say whether the configured "
    "provider may receive them. Repeatable.",
)
@click.option(
    "--policy",
    "policies",
    multiple=True,
    help="Classify the Standards under this Policy from the registry, and say "
    "whether the configured provider may receive them. Repeatable.",
)
@click.option(
    "--topics",
    "topics_path",
    type=click.Path(path_type=Path),
    default=None,
    help="The topic registry --policy reads (default: config/topics.yaml).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the report as JSON instead: the provider's class, what each content "
    "class may reach, any declared agreement, the ceilings config tightened, and "
    "each --path and --policy with its refusal in the words the text prints.",
)
def boundary_cmd(
    paths: tuple[Path, ...],
    policies: tuple[str, ...],
    topics_path: Path | None,
    as_json: bool,
):
    """Show what may be sent to the configured model, and why.

    Providers are classified by where the bytes end up - local, self-hosted,
    or a third-party processor - and content by who may hold it. The table is
    the pairing between them, and it is checked before a call rather than
    described in a README.

    Run it to answer "can this configuration work offline" without having to
    remember, and to see a refusal's reasoning before a command hits it.
    """
    from policyforge.config import LicensedAgreementError
    from policyforge.llm import boundary

    try:
        config = load_config_or_empty()
    except LicensedAgreementError as exc:
        # The JSON carries the line too, so a form that saved the block can show it (951,
        # product's 13502); it still goes up as the one line and exit 2 every command gives.
        if as_json:
            import json as json_mod

            say(json_mod.dumps({"problem": str(exc)}, indent=2))
        raise

    if topics_path is not None and not policies and as_json:
        raise click.UsageError(
            "--topics is the registry --policy reads, and no --policy was given."
        )
    if as_json:
        import json as json_mod

        said = boundary.report(
            config,
            paths=paths,
            policies=policies,
            topics_path=topics_path,
            content_dir=_content_dir(None),
        )
        say(json_mod.dumps(said, indent=2))
        if said["refused"]:
            raise SystemExit(1)
        return

    provider = boundary.classify_provider(config.get("llm") or {})
    say(f"Configured provider: {provider}")
    say("")
    say(boundary.matrix(config))
    for line in boundary.agreement_lines(config, provider):
        say(line if line.startswith("  ") else f"\n{line}")

    tightened = boundary.tightened(config)
    if tightened:
        say("")
        say("Tightened by config (llm.boundary):")
        for content_class, ceiling in tightened.items():
            say(f"  {content_class} -> at most {ceiling}")

    if topics_path is not None and not policies:
        raise click.UsageError(
            "--topics is the registry --policy reads, and no --policy was given."
        )
    if not paths and not policies:
        return

    say("")
    rows = boundary.named_content(
        config,
        provider,
        paths=paths,
        policies=policies,
        topics_path=topics_path,
        content_dir=_content_dir(None),
    )
    for row in rows:
        say(row.name if row.kind == "path" else f"Policy {row.name}")
        for standard in row.standards:
            say(f"  {standard}")
        if row.decision is not None:
            say(f"  {row.decision.explain()}")
            continue
        for line in row.problem.splitlines():
            say(f"  {line}")

    if any(row.refused for row in rows):
        # Exits non-zero so this can gate a pipeline, not only inform a human.
        raise SystemExit(1)


@declares(calls_model=False, writes=("nothing",))
@cli.command("model-log")
@click.option(
    "--by",
    type=click.Choice(["model", "subject", "site", "provider", "content_class"]),
    default="model",
    show_default=True,
    help="What to group the totals by.",
)
@click.option("--subject", default=None, help="Only calls about this document or control.")
@click.option("--model", "model_filter", default=None, help="Only calls answered by this model.")
@click.option(
    "--since",
    default=None,
    help="Only calls on or after this ISO date, e.g. 2026-09-01.",
)
@click.option(
    "--run",
    "run_id",
    default=None,
    help="Only calls written under this POLICYFORGE_RUN_ID, e.g. one Zardoz Console job.",
)
@click.option(
    "--path",
    "ledger_file",
    default=None,
    type=click.Path(path_type=Path),
    help="Ledger to read. Defaults to `llm.ledger.path`, else output/.model-log/calls.jsonl.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the spend summary as JSON instead of a table.",
)
def model_log_cmd(
    by: str,
    subject: str | None,
    model_filter: str | None,
    since: str | None,
    run_id: str | None,
    ledger_file: Path | None,
    as_json: bool,
):
    """What was sent to which model, when, and at what cost.

    Every model call this tool makes is recorded - provider, model, the
    document or control it was about, token counts, cost, and a hash of the
    prompt. Not the prompt and not the reply: a record that quoted what it
    saw would copy licensed content into a file, which is the leak it exists
    to disprove.

    This is the answer to "which documents did that model touch", asked the
    day a model turns out to have been weakening the requirements it cited.
    """
    from policyforge.llm import ledger

    if run_id is not None:
        # Stripped as the variable is when a row is stamped, so the id a
        # job was given matches however it is quoted here.
        run_id = run_id.strip()
        if not run_id:
            raise click.UsageError("--run needs a run id.")

    config = load_config_or_empty()

    path = ledger_file or ledger.ledger_path(config)
    # A row written before 942 with no cost reads at the meter's price (942).
    records = ledger.priced_on_reading(ledger.load(path))

    total_before = len(records)
    matching = records
    if subject:
        matching = [r for r in matching if r.subject == subject]
    if model_filter:
        matching = [r for r in matching if r.model == model_filter]
    if since:
        matching = [r for r in matching if r.timestamp >= since]
    if run_id is not None:
        matching = [r for r in matching if r.run_id == run_id]

    if as_json:
        # Read here and not for the table: a ceiling written wrong stops the
        # run it governs, and the record of what was spent stays readable.
        from policyforge.llm import spend

        ceiling = spend.ceiling_of(config)
        # A run takes .inf as a ceiling that never stops it. JSON has no word for it.
        if ceiling is not None and not math.isfinite(ceiling):
            raise ConfigError(f"`budget.max_usd` can't be said in JSON: {ceiling!r}.")
        summary = ledger.spend_summary(
            matching,
            by=by,
            ceiling=ceiling,
            # An empty --subject, --model or --since filters nothing, so says so.
            filters={
                "subject": subject or None,
                "model": model_filter or None,
                "since": since or None,
                "run": run_id,
            },
            source={
                "path": str(path),
                "enabled": ledger.ledger_enabled(config),
                "recorded": total_before,
                # Of the matching rows, those whose cost is a lower bound (942).
                "predate_cache_writes": ledger.predating_cache_writes(matching),
            },
        )
        try:
            say(summary.as_json())
        except ValueError as exc:
            raise click.ClickException(
                f"{path} holds a figure that isn't a number, so this can't be JSON. "
                "The table still prints it."
            ) from exc
        return

    if not records:
        say(f"No model calls recorded in {path}.")
        if not ledger.ledger_enabled(config):
            say("  `llm.ledger.enabled` is false in config, so nothing is being recorded.")
        return

    if not matching:
        say(f"None of the {total_before} recorded call(s) match those filters.")
        return

    say(f"{len(matching)} of {total_before} recorded call(s), by {by}:")
    summary = ledger.spend_summary(matching, by=by)
    say(summary.format_rows())

    overall = summary.overall
    say("")
    say(
        f"Total: {overall.calls} call(s), {overall.input_tokens} in / "
        f"{overall.output_tokens} out, {overall.cost}"
    )
    if overall.errors:
        # Said out loud: a failed call still reached the vendor, was still
        # billed, and still carried its content there.
        say(f"  {overall.errors} call(s) failed after being sent.")
    # Rows written before the meter's figure was kept leave out their cache
    # writes, so the total over them is below the bill (product on 942).
    early = ledger.predating_cache_writes(matching)
    if early:
        say(
            f"  {early} row(s) predate cache-write recording, priced here from their "
            "tokens; the total is a lower bound."
        )
    say(f"  {path}")
