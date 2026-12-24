"""Starting a project directory, for an install that is not a clone."""

from __future__ import annotations

import shlex
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import say
from policyforge.topics.convergence import CEILING as _CEILING


@declares(calls_model=False, writes=("config", "catalog"))
@cli.command("init")
@click.argument(
    "directory",
    required=False,
    default=Path("."),
    type=click.Path(file_okay=False, path_type=Path),
)
@click.option(
    "--provider",
    default=None,
    help="The model provider for the starter config.yaml (local, anthropic, gemini, "
    "litellm, or another provider's name with --model). Default: local, a model on "
    "this machine that needs no key.",
)
@click.option("--model", default=None, help="The model for the starter config.yaml.")
@click.option(
    "--api-key-env",
    default=None,
    help="The NAME of the environment variable holding the provider's key. The key "
    "itself is never asked for or written.",
)
@click.option(
    "--builds-software/--no-builds-software",
    default=None,
    help="Scope fact: the organization builds software (turns Secure Development on). "
    "Left out, it is undeclared and its topic is left out.",
)
@click.option(
    "--own-facilities/--no-own-facilities",
    default=None,
    help="Scope fact: the organization runs its own facilities (turns Physical & "
    "Environmental Security on).",
)
@click.option(
    "--personal-data",
    type=click.Choice(["none", "pii", "phi"]),
    default=None,
    help="Scope fact: the personal data handled. pii adds Privacy; phi adds the HIPAA "
    "topics as well.",
)
@click.option(
    "--baseline",
    type=click.Choice(["none", "800-53", "fedramp", "govramp"]),
    default=None,
    help="Scope fact: an assessed control baseline, which keeps Personnel Security and "
    "System Maintenance as topics.",
)
@click.option(
    "--ai",
    "ai_role",
    type=click.Choice(["none", "user", "builder"]),
    default=None,
    help="Scope fact: the organization's role with AI. user gets three AI topics; "
    "builder gets the AI RMF's five, and up to two more.",
)
@click.option(
    "--refresh",
    is_flag=True,
    help="Bring an existing project's bundled catalogs and example configs up to this "
    "version and say what changed. Your config.yaml and topics.yaml are not touched, "
    "and a replaced file's previous copy is kept under output/.init-backup/.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Write nothing: print what init would write and keep, and which topics and "
    "catalogs the scope facts turn on or off against the project's config/topics.yaml "
    "and program.catalogs as they are now.",
)
def init_cmd(
    directory: Path,
    provider: str | None,
    model: str | None,
    api_key_env: str | None,
    builds_software: bool | None,
    own_facilities: bool | None,
    personal_data: str | None,
    baseline: str | None,
    ai_role: str | None,
    refresh: bool,
    dry_run: bool,
):
    """Lay out a PolicyForge project: catalogs, config.yaml, topics.yaml, .gitignore.

    Every command reads `config/` and `data/frameworks/` relative to where it
    runs. A clone of the repository already has them; an installed package
    (Homebrew, pipx, pip) does not, and this writes them. The public-domain
    catalogs are copied in - NIST 800-53, the AI RMF and its Playbook, NIST
    800-171, CSF 2.0, FedRAMP, ARC-AMPE, the HIPAA Security Rule, Privacy Rule
    and Breach Notification Rule, 42 CFR Part 2, Information Blocking and ONC
    170.315 - with a README for each bring-your-own one. It also writes a
    starter `config/config.yaml` (your provider and model, or a local model
    that needs no key, loading 800-53 and the catalogs your scope facts call for)
    and `config/topics.yaml`: the topics the organization's scope facts call
    for, at most 25, with what was folded away and what was not declared named
    at the top. Declare the facts with --builds-software, --own-facilities,
    --personal-data, --baseline and --ai, or under `program:` in config.yaml.

    Never overwrites: a file that already exists is kept, so running it again,
    or inside a clone, changes nothing you have edited. After an upgrade,
    `--refresh` replaces the bundled catalogs and examples that changed and
    lists them.
    """
    from policyforge.scaffold import init_project, refresh_project

    if refresh and dry_run:
        raise click.UsageError(
            "--dry-run previews init itself; --refresh has no dry run, and lists what it "
            "replaced once it has."
        )
    if refresh:
        if (
            provider
            or model
            or api_key_env
            or any(
                v is not None
                for v in (builds_software, own_facilities, personal_data, baseline, ai_role)
            )
        ):
            raise click.UsageError(
                "--refresh updates the bundled catalogs and examples only; it doesn't "
                "touch config.yaml or topics.yaml, so --provider, --model, --api-key-env "
                "and the scope-fact options don't apply."
            )
        if not (directory / "data" / "frameworks").is_dir():
            raise click.ClickException(
                f"There is no project in {directory} to refresh (no data/frameworks/). "
                "Run `policyforge init` first."
            )
        try:
            refreshed = refresh_project(directory)
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc
        for path, old, new in refreshed.updated:
            say(f"  updated  {path.as_posix()} (sha256 {old} -> {new})")
        for path in refreshed.added:
            say(f"  added    {path.as_posix()}")
        if refreshed.gitignore_added:
            say(f"  added to .gitignore: {', '.join(refreshed.gitignore_added)}")
        say(
            f"\n{len(refreshed.updated)} updated, {len(refreshed.added)} added, "
            f"{refreshed.unchanged} unchanged."
        )
        if refreshed.backup is not None:
            say(f"The previous copies of what changed are in {refreshed.backup.as_posix()}/.")
            # Paths are the project's, and `drift` reads the project's topics
            # from where it runs, so the commands start there (627).
            replaced = [p for p, _, _ in refreshed.updated if p.name == "controls.json"]
            if replaced:
                say("\nWhat each replaced catalog changed:")
                if directory != Path("."):
                    say(f"  cd {shlex.quote(str(directory))}")
            for path in replaced:
                old = (refreshed.backup / path).as_posix()
                say(
                    f"  policyforge drift --old {shlex.quote(old)} "
                    f"--controls {shlex.quote(path.as_posix())}"
                )
        return

    from policyforge.topics.scope_facts import ScopeFacts

    facts = ScopeFacts(
        builds_software=builds_software,
        own_facilities=own_facilities,
        personal_data=personal_data,
        baseline=baseline,
        ai=ai_role,
    )
    try:
        report = init_project(
            directory,
            provider=provider or "local",
            model=model,
            api_key_env=api_key_env,
            facts=facts,
            dry_run=dry_run,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc

    if dry_run:
        _echo_dry_run(directory, report)
        return

    for path in report.written:
        say(f"  wrote  {path.as_posix()}")
    for path in report.kept:
        say(f"  kept   {path.as_posix()} (already there)")
    if report.gitignore_added:
        say(f"  added to .gitignore: {', '.join(report.gitignore_added)}")
    selection = report.selection
    if selection is not None:
        say(
            f"\nconfig/topics.yaml: {selection.count} topics from the scope facts "
            f"(ceiling {_CEILING})."
        )
        for merge in selection.merges:
            say(f"  folded  {merge.line()}")
        for carry in selection.carries:
            say(f"  carried {carry.line()}")
        if selection.dropped_extras:
            say("  left out to stay at the ceiling: " + ", ".join(selection.dropped_extras))
        if selection.undeclared:
            say(
                "  not declared, so off: " + ", ".join(selection.undeclared) + ".\n"
                "  Declare them under `program:` in config/config.yaml (or pass the "
                "options to `policyforge init`), then delete config/topics.yaml and "
                "run `policyforge init` again."
            )
    for note in report.notes:
        say(f"\nNote: {note}")
    where = "this directory" if directory == Path(".") else str(directory)
    say(f"\nProject ready in {where}. Next:")
    step = 1
    if directory != Path("."):
        say(f"  {step}. cd {directory}")
        step += 1
    if report.api_key_env:
        say(
            f"  {step}. export {report.api_key_env}=...  (config/config.yaml names the "
            "variable, never holds the key)"
        )
    elif report.vendor_key_env:
        say(f"  {step}. export {report.vendor_key_env}=...  (LiteLLM reads it for this model)")
    elif report.provider == "litellm":
        say(f"  {step}. set the credentials LiteLLM reads for this model's vendor")
    else:
        # The stock model as Ollama ships it (601): the local provider sizes
        # each request's context window itself, so nothing is set up for it.
        say(
            f"  {step}. start your model server (Ollama: `ollama run qwen3:14b`; "
            "PolicyForge sizes the context window per request, so no Modelfile and no "
            "server variable), or change `llm:` in config/config.yaml"
        )
    say(f"  {step + 1}. policyforge llm-check")
    say(f"  {step + 2}. policyforge coverage   (config/topics.yaml against the catalogs)")


def _facts_line(facts: dict) -> str:
    return ", ".join(
        f"{name}: {str(value).lower() if isinstance(value, bool) else value}"
        for name, value in facts.items()
    )


def _echo_dry_run(directory: Path, report) -> None:
    """What `init --dry-run` prints: the plan, then what the scope facts turn
    on or off against the project as it is (630 part 4)."""
    from policyforge.scaffold import scope_change

    say("Dry run: nothing written.")
    for path in report.written:
        say(f"  would write  {path.as_posix()}")
    for path in report.kept:
        say(f"  would keep   {path.as_posix()} (already there)")
    if report.gitignore_added:
        say(f"  would add to .gitignore: {', '.join(report.gitignore_added)}")

    selection, change = scope_change(directory, report.facts)
    declared = report.facts.declared()
    say(f"\nScope facts: {_facts_line(declared) if declared else 'none declared'}.")

    topics_there = (directory / "config" / "topics.yaml").exists()
    against = "config/topics.yaml" if topics_there else "none: there is no config/topics.yaml"
    say(f"\nTopics: {selection.count} selected (ceiling {_CEILING}), against {against}.")
    if change.topics_compared:
        for name in change.topics_on:
            say(f"  on   {name}")
        for name in change.topics_off:
            say(f"  off  {name}")
        if not change.topics_on and not change.topics_off:
            say("  no change")
    for merge in selection.merges:
        say(f"  folded  {merge.line()}")
    for carry in selection.carries:
        say(f"  carried {carry.line()}")
    if selection.dropped_extras:
        say("  left out to stay at the ceiling: " + ", ".join(selection.dropped_extras))
    if selection.undeclared:
        say("  not declared, so off: " + ", ".join(selection.undeclared) + ".")

    config_there = (directory / "config" / "config.yaml").exists()
    against = (
        "program.catalogs in config/config.yaml"
        if config_there
        else "none: there is no config/config.yaml"
    )
    say(f"\nCatalogs, against {against}.")
    if change.catalogs_compared:
        for name in change.catalogs_on:
            say(f"  on   {name}")
        for name in change.catalogs_off:
            say(f"  off  {name}")
        if not change.catalogs_on and not change.catalogs_off:
            say("  no change")

    for line in change.unread:
        say(f"\nNot compared: {line}")
    if topics_there:
        say(
            "\nNote: init keeps config/topics.yaml as it is, so its topics change only "
            "once it is deleted and init runs again."
        )
    unwritten = []
    if change.catalogs_on or change.catalogs_off:
        unwritten.append("the catalogs above")
    if report.facts_not_written:
        unwritten.append(f"the scope facts given ({_facts_line(report.facts_not_written)})")
    if config_there and unwritten:
        say(
            "\nNote: init keeps config/config.yaml as it is, so it doesn't write "
            f"{' or '.join(unwritten)} into it. Edit `program:` there to change them."
        )
