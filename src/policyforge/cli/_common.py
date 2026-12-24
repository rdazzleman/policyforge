"""Helpers more than one command group needs, and the config/provider seam."""

from __future__ import annotations

import contextlib
import functools
import re
import sys
from pathlib import Path

import click

from policyforge.textfile import refuse_what_a_move_would, temporary_beside, through_the_system

# Local, offline version history of generated/imported documents — see
# history/version_store.py's module docstring for what this is (and isn't)
# a substitute for. Shared default across `generate` and `history` so a
# given tier+name lands in the same stream by default.
_DEFAULT_HISTORY_DIR = Path("output/.history")

# Where `build` keeps the synthesis files unless `--out-dir` says otherwise;
# `parameters --fill` reads a file under it as the synthesis tier (680).
_DEFAULT_SYNTHESIS_DIR = Path("output/synthesis")


def say(text="", *, err: bool = False, nl: bool = True, file=None) -> None:
    """`click.echo`, in what stdout can carry: a file's or a topic's name can leave a Windows
    pipe's cp1252, or hold a lone surrogate no encoding takes, and either would stop the command
    partway. The character comes out escaped.

    Here and not in `sys.stdout.reconfigure(errors=...)` at the entry: on a Windows console click
    writes through its own strict stream, which that doesn't reach, and a lone surrogate still
    stops the command (measured, 777).

    The one print in `cli/` (819; `tests/test_cli_prints_through_say.py` holds it). `nl` and
    `file` are `click.echo`'s; a message that isn't text goes to `click.echo` as it is."""
    if isinstance(text, str):
        text = carried(text, err=err, file=file)
    click.echo(text, file=file, nl=nl, err=err)


def carried(text: str, *, err: bool = False, file=None) -> str:
    """`text` as `say` prints it, for what click prints itself, as a prompt."""
    stream = file if file is not None else sys.stderr if err else sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    return text.encode(encoding, "backslashreplace").decode(encoding)


def cant_hold(exc: UnicodeEncodeError) -> str:
    """Why a document can't be written from `exc`'s text: a lone surrogate, which YAML's own
    escape can write in a registry, and no document in UTF-8 can hold (795)."""
    return f"its text holds U+{ord(exc.object[exc.start]):04X}, which a document can't hold"


class _RetiredForce(click.ClickException):
    """Exit 2, one line. A `UsageError` raised while click parses gets the
    usage block attached, four lines for a one-line answer."""

    exit_code = 2


def retired_force(flag: str, to: str):
    """A hidden `--force` that refuses, for a command where it used to mean
    something other than "overwrite my file" (#372, 80's ruling).

    `--force` meant three things: overwrite a local file (`crosswalk seed`,
    which keeps it), overwrite someone else's edit on the
    wiki (`publish`), and write a licensed catalog without the repository's
    declaration (the licensed `etl-*` commands). Those two now take `flag`.
    Here `--force` is still recognized, so a script that relied on it stops
    loudly instead of doing either thing silently: one line, exit 2, naming
    `flag`, before anything runs (eager), and it never performs the old
    action. Hidden from `--help`. `to` completes "to ...": what the new flag
    does, in the words of its help.
    """

    def refuse(ctx, param, value):
        if value:
            raise _RetiredForce(f"`--force` no longer applies here: {to}, pass `{flag}`.")
        return value

    return click.option(
        "--force",
        "retired_force",
        is_flag=True,
        hidden=True,
        is_eager=True,
        expose_value=False,
        callback=refuse,
    )


#: What a document name may contain. The same shape `slugify` produces, so
#: a name that came from this tool round-trips and a name somebody typed is
#: held to what this tool would have written.
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _checked_slug(name: str) -> str:
    """`name`, or a usage error — it is about to become a path segment.

    `history` (and `import-confluence`, until 1.9) built their storage path as
    `history_dir / tier / name`, and every other path in this project goes
    through `slugify` first. These two did not, so `--name ../../../../tmp/x`
    resolved outside the history store entirely (verified: it wrote to
    `C:\\tmp\\pwned\\index.jsonl`), and `--name ..\\..\\evil` climbed out of
    `.history` into `output/`.

    This is a local CLI, so the realistic case is a mistake rather than an
    attacker — a name pasted with a stray path on the front, quietly writing
    a version stream somewhere nobody will look for it again. Rejecting is
    better than slugifying silently: a name that is not what this tool would
    have written is a name the caller should see corrected, not have guessed
    at, because the corrected form is the one they must type next time to
    read the history back.
    """
    if not _SLUG_RE.match(name):
        raise click.UsageError(
            f"--name must be a slug — lowercase letters, digits and single hyphens "
            f"— and {name!r} is not. It becomes a directory name under the history "
            f"store, so a name carrying path separators would write outside it. "
            f"Try {(re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'access-control')!r}."
        )
    return name


def _content_dir(override: Path | None) -> Path:
    """The markdown content tree: the flag, then config, then `docs/`.

    Shared by generate, publish, pull, check and `zardoz sync`, because they
    are all talking about the same tree and a repo that had to say where it
    lives four times would eventually say it differently once. The order is
    written once, in `zardoz.corpus.content_tree`, which takes the config it
    is handed; this loads the project's.
    """
    from policyforge.zardoz.corpus import content_tree

    return content_tree(None if override is not None else load_config_or_empty(), override)


def max_cost_option(command):
    """`--max-cost USD`: a spend ceiling for this run, over `budget.max_usd`
    (#125). On every command that can make more than one paid call."""
    return click.option(
        "--max-cost",
        "max_cost",
        type=float,
        default=None,
        help="Refuse a run estimated to cost more than this many dollars, and stop one "
        "whose cost passes it. Overrides `budget.max_usd` in config for this run.",
    )(command)


def reads_catalogs_once(command):
    """Each catalog's `controls.json` parsed once for the whole call of
    `command` (80's ruling 8186 on #580), however often it walks them
    (`registry.one_read_per_catalog`). Only on a command that writes no
    catalog. The registry is imported when the command runs, not when the
    CLI starts."""

    @functools.wraps(command)
    def run(*args, **kwargs):
        from policyforge.frameworks.registry import one_read_per_catalog

        with one_read_per_catalog():
            return command(*args, **kwargs)

    return run


def budgeted(config: dict, max_cost: float | None) -> dict:
    """`config` with `--max-cost` applied, or a usage error for a bad value."""
    from policyforge.llm import spend

    try:
        return spend.with_max_cost(config, max_cost)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def plan_spend(config: dict, *, calls: int, input_tokens: int, max_tokens: int) -> str | None:
    """Refuse before the first request when a run that makes `calls` requests
    could cost more than the ceiling (#125, `SpendRefused`, exit 2). A step of a
    `build` has only what the steps before it left (783, product's ruling).

    Returns one line to show where the run is announced, or None when no
    ceiling is set (nothing is said, and nothing changes). The model is the
    one config names, or a cascade's hops; each class is from the boundary.
    """
    from policyforge.llm import ledger, spend
    from policyforge.llm.boundary import classify_provider

    ceiling = spend.ceiling_of(config)
    if ceiling is None:
        return None
    rates = spend.rates_of(classify_provider(config.get("llm") or {}))
    planned = spend.Estimate(rates, calls, input_tokens, max_tokens)
    meter = ledger.run_meter()
    if meter is None:
        spend.refuse_if_over(planned, ceiling)
        room = f"Spend ceiling {spend.usd(ceiling)}"
    else:
        spend.refuse_past_room(planned, meter)
        room = f"Spend ceiling: {spend.usd(meter.room)} of {spend.usd(meter.ceiling)} remains"
    bound = planned.usd
    if planned.rates.free:
        return f"Spend ceiling {spend.usd(ceiling)}: this model has no per-token charge."
    return (
        f"{room}: estimated at {spend.usd(bound)} for {calls} "
        f"request(s), with every output priced at its token limit"
        + (" and every request at each hop." if planned.rates.hops else ".")
    )


@contextlib.contextmanager
def spend_run(
    config: dict,
    *,
    calls: int,
    input_tokens: int,
    max_tokens: int,
    planned: int | None = None,
    announce=None,
    build=None,
):
    """A paid command's run, opened once (820): the plan said, the provider built, the run
    opened, in that order, so a ceiling refuses before a provider's setup error can, as each
    command did on its own. Yields the provider; the run's summary prints when the block ends.

    `announce(plan)` says the plan where a command says more around it (`ssp`'s count and its
    confirmation); without it the plan's line alone, when there is one. `build(config)` builds
    the provider where a command refuses one it can't use (`crosswalk propose` needs a schema);
    without it `get_provider`. Each command keeps its own estimate and its own `ledger.about`
    scopes inside the block."""
    from policyforge.llm import ledger

    plan = plan_spend(config, calls=calls, input_tokens=input_tokens, max_tokens=max_tokens)
    if announce is not None:
        announce(plan)
    elif plan:
        say(plan)
    provider = (build or get_provider)(config)
    with ledger.run(report=say, planned=planned):
        yield provider


class RegistryPath(click.Path):
    """`--topics`: a missing registry says what to do next (#176) instead of
    click's bare "Path does not exist"."""

    def convert(self, value, param, ctx):
        try:
            return super().convert(value, param, ctx)
        except click.BadParameter:
            if value is not None and not Path(str(value)).exists():
                from policyforge.config import outside_project_message
                from policyforge.topics.registry import DEFAULT_TOPICS_PATH

                if Path(str(value)) == DEFAULT_TOPICS_PATH and not Path("config").is_dir():
                    raise click.UsageError(outside_project_message()) from None
                self.fail(
                    f"No topic registry at {value}. Run `policyforge init` to write a "
                    "starter one, or pass --topics.",
                    param,
                    ctx,
                )
            raise


def controls_option(help_text: str, *, fallback: str = ""):
    """`--controls`, for a command whose catalog set is the program's.

    Not required: without it `program.catalogs` in config names the set
    (`resolve_catalogs`), and a command that defaulted to 800-53 keeps that
    only where no profile exists (#176): `fallback` names that default in the
    option's help.
    """
    return click.option(
        "--controls",
        "controls_paths",
        multiple=True,
        default=None,
        type=click.Path(exists=True, path_type=Path),
        help=f"{help_text} Without it, `program.catalogs` in config names the set"
        + (f"; with none, {fallback}." if fallback else "."),
    )


def report_out_option(name: str):
    """`--out <file>` for a report command (984): the report as JSON, under
    the header `reports.write_report` writes, in that file instead of on
    stdout. `policyforge plan` runs the command to `reports.report_path(name)`."""
    from policyforge.reports import report_path

    return click.option(
        "--out",
        "out",
        default=None,
        type=click.Path(dir_okay=False, path_type=Path),
        help="Write the report as JSON to this file, under a header recording what it was "
        "made from, instead of printing it. `policyforge plan` runs it to "
        f"{report_path(name).as_posix()}.",
    )


def resolve_catalogs(given, *, config: dict | None = None, echo: bool = True):
    """The catalog files a command runs against (80's spec on #176).

    1. `--controls` given: exactly those. The profile is not merged in.
    2. Otherwise `program.catalogs`: each entry a framework NAME (the
       registry's id, bundled or under `local_content/`) or a path to a
       controls.json, or a mapping of that `name` and the `pin` the project
       wants (`frameworks.pins`, 1022). One line says which set is in use.
    3. Otherwise one line, exit 2, naming the key and the flag. No command
       keeps a default of its own: the crosswalk commands' 800-53 and HIPAA
       default was the last, and went with 625.

    An unknown name or a missing path refuses, naming it, before anything
    runs, as does a declared pin its catalog can't take. The profile only
    names files: every boundary check a licensed catalog has is made by the
    command, as it is for `--controls`.
    """
    if given:
        return list(given)
    config = load_config_or_empty() if config is None else config
    profile = config.get("program")
    names = profile.get("catalogs") if isinstance(profile, dict) else None
    if profile is not None and not isinstance(profile, dict):
        raise click.UsageError("`program:` in config must be a mapping holding `catalogs:`.")
    if names is not None:
        from policyforge.frameworks.pins import PinError, declared_pins, scope_entries

        try:
            entries = scope_entries(names)
        except PinError as exc:
            raise click.UsageError(str(exc)) from exc
        resolved = [_catalog_file(entry.name, config) for entry in entries]
        try:
            # A declared pin its catalog can't take refuses here, at load (1022).
            declared_pins(config)
        except PinError as exc:
            raise click.UsageError(str(exc)) from exc
        # On stderr: a status line about the run, not its output. `coverage
        # --json` and `satisfies --json` print a document on stdout.
        if echo:
            say(
                f"catalogs: program ({len(resolved)}): "
                f"{', '.join(entry.name for entry in entries)}",
                err=True,
            )
        return resolved
    raise click.UsageError(
        "No catalogs named. Pass --controls, or set `program.catalogs` in config/config.yaml."
    )


def _catalog_file(name: str, config: dict) -> Path:
    """One `program.catalogs` entry as a controls.json that exists."""
    from policyforge.frameworks.registry import anchored_path, catalogs_by_id

    named = catalogs_by_id(config).get(name)
    if named is not None:
        if not named.has_controls:
            raise click.UsageError(
                f"`program.catalogs` names {name!r}, which has no controls.json under {named.path}."
            )
        return named.controls_path
    path = anchored_path(Path(name), config)
    if path.is_file():
        return path
    raise click.UsageError(
        f"`program.catalogs` names {name!r}, which is not a framework this project "
        "has (see `policyforge frameworks`) and not a file that exists."
    )


def _zardoz_setting(config: dict, key: str, override: str) -> str:
    """CLI flag beats config file beats nothing.

    Host and supporting space live in config because they are properties of
    the organization rather than of one invocation — you type them once, not
    every time you open the shell.
    """
    if override:
        return override
    return str((config.get("zardoz") or {}).get(key) or "")


# ---- the config and provider seam -----------------------------------------
#
# Every command reads config and builds a provider through these two, never by
# importing `policyforge.config` or `policyforge.llm.base` itself. They resolve
# `policyforge.cli.load_config` and `policyforge.cli.get_provider` at call time.
#
# That is what kept the split from being a silent hazard. Fifty-eight test
# sites substitute a fake config and a fake provider by patching those two
# names on `policyforge.cli`. A command that imported the real functions into
# its own module would stop seeing the patch, and a test that believed it was
# talking to a fake would build a real provider instead. One place to
# substitute, looked up when it is used, keeps the tests' contract true for
# every command wherever it lives.


def load_config(*args, **kwargs):
    import policyforge.cli as package

    return package.load_config(*args, **kwargs)


def get_provider(*args, **kwargs):
    import policyforge.cli as package

    return package.get_provider(*args, **kwargs)


def load_config_or_empty() -> dict:
    """The project config, or `{}` when there is no config file.

    Twelve commands carried this as the same four lines. Most of what this
    tool does works without a config file — analyses over the bundled
    catalogs, the shell, the boundary report — and "no config" is a
    supported way to run rather than an error. Named once so that is a
    decision you can read, not a pattern you have to recognize twelve times.

    Only a *missing* file is tolerated. A config that exists and does not
    parse still raises, because silently running with no settings when the
    operator wrote some is how a boundary gets skipped.

    Goes through the seam above, so a test that patches
    `policyforge.cli.load_config` reaches every command using this.
    """
    try:
        return load_config()
    except FileNotFoundError:
        return {}


def configured_baseline(config: dict) -> str | None:
    """The 800-53 baseline config sets: `system.overall_categorization`, the
    FIPS 199 high-water mark `ssp` reads (`SystemInfo.baseline_hint`), or
    None when it is unset. Not `program.baseline`, which says whether an
    assessed baseline applies (it keeps two topics in the registry), not at
    which level."""
    system = config.get("system")
    value = (
        str(system.get("overall_categorization") or "").strip() if isinstance(system, dict) else ""
    )
    if not value:
        return None
    if value.lower() not in ("low", "moderate", "high"):
        raise click.UsageError(
            f"system.overall_categorization is {value!r}, and a baseline is low, moderate or high."
        )
    return value.lower()


def load_catalogs(paths, *, whole: bool = False, scopes: dict | None = None) -> list:
    """Every control in every catalog at `paths`, in the order given, as the
    engine processes them (`frameworks.levels.processing_view`, 982).

    Six commands carried this loop. Order is preserved because callers
    depend on it: a crosswalk and a coverage report are built from whichever
    catalog names a control first.

    The organization's crosswalk overlays (`config/crosswalks/*.yaml`) are
    applied here, once, so every command that builds a crosswalk sees the
    mappings the organization accepted rather than the published ones. An
    overlay that cannot be read stops the command: running on the published
    mapping when a reviewed one exists would be a quiet wrong answer.

    Then each per-level control is narrowed to the statements its declared
    `frameworks.scoping` counts (`scopes`, default the config on disk): with
    none declared, its maturity statements and no overlay. Narrowed after the
    crosswalk overlays, which are keyed to every statement the catalog holds.
    Each statement with an accepted, unchanged set in `config/elements/` is
    given its elements (`frameworks.elements.attach_configured`, 983) before
    narrowing, which keeps them; a set the guard refuses stops the command.
    `whole=True` returns every statement, for a reader that classifies them
    itself through `frameworks.levels` and names what it leaves out
    (coverage, synthesis, drift); `tests/test_level_reader.py` holds each
    such call declared. A misspelt declared overlay is refused here.
    """
    from policyforge.frameworks.levels import ScopingError, config_scopes, processing_view
    from policyforge.frameworks.registry import copied_once

    paths = list(paths)
    # Under `one_reading`, each set of catalogs is read once a plan (1005).
    key = ("catalogs", *(Path(path).resolve() for path in paths))
    controls = copied_once(key, lambda: _read_catalogs(paths))
    if whole:
        return controls
    try:
        return processing_view(controls, config_scopes() if scopes is None else scopes)
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc


def _read_catalogs(paths: list) -> list:
    """`load_catalogs`' controls off the disk, the overlays applied and each
    statement's accepted elements attached (983): both read before narrowing,
    and both read once a plan with the catalogs (1005)."""
    from policyforge.crosswalk.overlay import OverlayError, apply_overlays, load_overlays
    from policyforge.frameworks.elements import ElementsError, attach_configured
    from policyforge.ingest.schema import load_controls

    controls: list = []
    for path in paths:
        controls.extend(load_controls(path))
    try:
        apply_overlays(controls, load_overlays())
    except OverlayError as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        attach_configured(controls)
    except ElementsError as exc:
        raise click.ClickException(str(exc)) from exc
    return controls


def _enforce_catalogs(paths, config, *, hint: str = ""):
    """Refuse any catalog that may not leave for the configured provider.

    Returns each path's classification, in order, for the caller to record.

    `synthesize` and `ssp` both send control text to a model and each carried
    its own copy of this check. The copies had already drifted once in a way
    that mattered: both computed the content class as "the first catalog's",
    so 800-53 listed ahead of an organization-internal catalog labeled the
    whole set public domain, and the fix had to be made twice. One helper
    means the next fix is made once.

    `hint` is what the two did differently on purpose. `ssp` has a zero-call
    way to finish — `--no-narratives` builds the workbook without a model —
    and names it in the refusal; `synthesize` has none and says nothing more.
    Checking every catalog before classifying any is also preserved: a refusal
    names the first catalog that cannot leave, before any work is done.
    """
    from policyforge.llm.boundary import (
        UNMARKED_WARNING,
        BoundaryViolation,
        classify_path,
        enforce,
        unmarked_licensed_catalog,
    )

    for path in paths:
        try:
            enforce(path, config)
        except BoundaryViolation as exc:
            raise BoundaryViolation(f"{exc}\n  {hint}" if hint else str(exc)) from exc
    # A catalog a licensed ETL wrote before #459 (b) carries no marker, and
    # saved outside local_content/ it classifies as the organization's own.
    # Said, not refused: the shape is a heuristic (80, on #459).
    for path in paths:
        if unmarked_licensed_catalog(Path(path), config):
            say(f"Warning: {path}: {UNMARKED_WARNING}", err=True)
    return [classify_path(path, config) for path in paths]


def _unanchored(classified, paths) -> str:
    """The cause the notice and the ledger row name for the first input nothing could
    classify (product's ruling on #888, 12495), or "" when every input could be."""
    from policyforge.llm.boundary import cause_of

    return next((c for c in map(cause_of, classified, paths) if c), "")


def _most_restrictive(classified) -> str | None:
    """The most guarded content class among `classified`, or None if empty.

    Most restrictive, not first-named. The order in `CONTENT_CLASSES` runs
    from least to most guarded, so a synthesis drawn from any licensed
    catalog is licensed-derived however the catalogs were listed.
    """
    from policyforge.llm.boundary import CONTENT_CLASSES

    if not classified:
        return None
    return max((c.klass for c in classified), key=CONTENT_CLASSES.index)


def _with_standard_class(
    content,
    standard_path: Path,
    standard_text: str,
    config: dict,
    *,
    role: str = "the Standard the Procedure is drafted from",
):
    """`content`, or the Standard's class where that is more guarded.

    A Procedure is drafted from its Standard's requirements (536), so what
    the model is sent is the Standard's text, and the Standard's class counts
    as the synthesis's does. Read as `group_content_class` reads a Standard:
    its stated class, else where it lives. An empty string is refused, and a
    key with no value states nothing. `role` is what the document is to the
    request, for the reason: an SSP narrative is drafted from Standard and
    Procedure sections the same way (624)."""
    from policyforge.content.provenance import declared_content_class, stamped_class
    from policyforge.llm import boundary
    from policyforge.textfile import loads_frontmatter

    said = declared_content_class(loads_frontmatter(standard_text).metadata)
    if said:
        klass = stamped_class(said) or boundary.ORG_INTERNAL
        how = "its frontmatter says so"
    else:
        read = boundary.classify_path(standard_path, config)
        klass = read.klass
        how = "classified by where it lives"
    ranks = boundary.CONTENT_CLASSES.index
    if ranks(klass) <= ranks(content.klass):
        return content
    if not said and (cause := boundary.cause_of(read, standard_path)):
        # Nothing can classify the Standard: the notice and the row name it (12495).
        return boundary.ContentClassification(klass, cause)
    return boundary.ContentClassification(klass, f"{role}, {standard_path}: {how}")


class _AnchorCheck:
    """The topic anchors sent to the model, against what it wrote (602).

    A model that drops controls writes a draft that reads whole; the run
    names the anchors whose requirement it was given and didn't write.
    Said on every run, "0 anchors sent" included, so a zero is a measured
    zero and not a silent one (product's ruling on 602, 8376).

    `found` is what the output answers for, `phrase` how it was read: the
    ids whole in a synthesis body (`mentioned_anchors`), or what `satisfies`
    reads in a drafted document (`cited_anchors`).
    """

    def __init__(self, sent, found, phrase: str):
        self.sent = list(sent)
        self.missing = sorted(set(self.sent) - set(found))
        self.phrase = phrase

    def summary(self) -> str:
        count = len(self.sent)
        if not count:
            return (
                "0 anchors sent: no requirement of the topic's anchors went to the model, "
                "so none is looked for."
            )
        found = count - len(self.missing)
        return f"{count} anchor{'s' if count != 1 else ''} sent, {found} {self.phrase}."

    def warning(self) -> str:
        count = len(self.missing)
        return (
            f"Warning: {count} anchor{'s' if count != 1 else ''} sent and not {self.phrase}: "
            f"{', '.join(self.missing)}. Their requirements went to the model and what it wrote "
            "doesn't name them. --strict refuses a draft like this."
        )

    def echo(self) -> None:
        say(f"  {self.summary()}")
        if self.missing:
            say(f"  {self.warning()}")

    def refusal(self, out_path: Path, what: str, reader: str = "") -> str:
        """The message `--strict` refuses with: nothing is written, and the
        last line says so (the console reads the last line, zardoz-console
        issue 1 amendment 8)."""
        count = len(self.missing)
        lines = [
            f"{count} anchor{'s' if count != 1 else ''} sent and not {self.phrase}: "
            f"{', '.join(self.missing)}."
        ]
        if out_path.exists():
            lines.append(
                f"{out_path} still holds an earlier {what}, unchanged"
                + (f", which {reader}." if reader else ".")
            )
        lines.append(f"Nothing was written: --strict refused the {what}.")
        return "\n".join(lines)


def _out_problem(out_path: Path, flag: str = "--out") -> str:
    """Why `generate` or `synthesize` couldn't write to `out_path`, or "" if it can.

    Asked before any provider is built (#226), because the draft is written
    only after the model has been paid for: a path that can't be written used
    to lose that draft and end in a traceback.

    **The question is put to the filesystem for this exact target, the way
    `write_markdown` will write it** (1d on PR 241): missing parent
    directories are created one by one, then the target itself is opened,
    exclusively if it's new (and removed again) or for append if it exists
    (which leaves its contents as they are), and then the new file the write
    moves over it is created and removed, and an existing target is asked what
    would refuse that move (`refuse_what_a_move_would`). Whatever this function created
    is removed in a `finally`, so a refused or successful check leaves
    nothing behind. A cheaper question (does the nearest directory take *a*
    file?) passed names the write then refused on Windows: `x?y.md`,
    `x<y.md`, `x|y.md`, a directory ending in a space, a 300-character name.
    Asked with the write's own operations, it agrees with the write as
    MEASURED (`test_the_check_agrees_with_the_real_write`), not by
    construction: the write doesn't open the target at all unless it isn't a
    regular file, and the probe opens it `x` or `a` for the checks that opening
    `w` used to make, without truncating. (1d on PR 241.) It answers for this
    moment: a file another program takes hold of after this check still refuses the
    write, and that draft is lost, as it is for what `refuse_what_a_move_would` says it
    passes and the move refuses.

    What the write already does is not a problem: it creates missing
    directories. Whether an existing file may be REPLACED is not this
    function's question: it is asked by `edit_state` (#385), because the file
    may hold a person's edits. Two answers are named before the probe, because the
    filesystem's own message for them is unclear: the target is an existing
    directory, or a FILE sits where a directory is needed on the way to it
    (the case measured on PR 225).
    """
    import contextlib

    # Even asking can fail: on Python 3.10-3.13, pathlib's `is_dir` and
    # `exists` raise for a name the OS refuses outright (ENAMETOOLONG on
    # Linux), where 3.14 returns False (9b on PR 241, CI run 551). Any
    # OSError here is the answer, not a traceback.
    try:
        if out_path.is_dir():
            if flag == "--out":
                return f"{flag} {out_path} is a directory; name the file to write."
            return (
                f"{out_path} is a directory, where {flag} puts this file; move it or use another."
            )
        missing: list[Path] = []
        nearest = out_path.parent
        while not nearest.exists() and nearest != nearest.parent:
            missing.append(nearest)
            nearest = nearest.parent
        if not nearest.is_dir():
            return f"{flag} {out_path} can't be written: {nearest} is a file, not a directory."
    except OSError as exc:
        return f"{flag} {out_path} can't be written: {exc.strerror or exc}."
    created: list[Path] = []
    try:
        for directory in reversed(missing):
            directory.mkdir()
            created.append(directory)
        existed = out_path.exists()
        with out_path.open("a" if existed else "x", encoding="utf-8"):
            pass
        if not existed:
            out_path.unlink()
        if not through_the_system(out_path) and (not existed or out_path.is_file()):
            # The write moves a new file over the target (848), so that file is asked for too.
            probe = temporary_beside(out_path)
            with probe.open("xb"):
                pass
            probe.unlink()
            if existed:
                refuse_what_a_move_would(out_path)
    except OSError as exc:
        return f"{flag} {out_path} can't be written: {exc.strerror or exc}."
    finally:
        for directory in reversed(created):
            with contextlib.suppress(OSError):
                directory.rmdir()
    return ""


def _echo_restoration(restoration, *, prefix: str = "", verbose: bool = False) -> None:
    """One line per document (`restored N; reported M`) and, under `--verbose`,
    one line each with the candidates named (502, part 2b; 612). Silent where there
    was nothing to restore or report."""
    if not restoration.restored and not restoration.reported:
        return
    say(f"{prefix}organization-defined phrases: {restoration.summary()}.")
    if not verbose:
        return
    for each in restoration.reported:
        names = ", ".join(each.candidates) or "no parameter of a cited control"
        sentence = each.sentence if len(each.sentence) <= 90 else each.sentence[:90] + "..."
        what = "matches several" if each.kind == "several" else "matches none of"
        say(f'  line {each.line}: left as written, {what}: {names}. "{sentence}"')


def _echo_applied(decisions, filled: int) -> None:
    """The decisions the ledger records and what they filled (612). A row with
    no value is a parameter nobody has decided, so it isn't counted; `policyforge
    parameters` reads a row's value the same way, but counts only keys in scope,
    so a decided row no catalog holds is counted here and not there."""
    recorded = sum(1 for d in decisions.values() if d.decided)
    say(f"Applied {recorded} recorded parameter decision(s): {filled} filled.")


def _echo_unapplied(result) -> None:
    """The decisions in the ledger that replaced nothing (494), by key. Each
    is a decision the documents do not carry: said, never skipped silently."""
    misses = getattr(result, "misses", [])
    if misses:
        shown = ", ".join(dict.fromkeys(misses))
        say(
            f"{len(set(misses))} recorded decision(s) replaced nothing: {shown}. A decision "
            "is skipped when an outer decision already replaced the span it sat in, or "
            "when no parameter has that key any more (`policyforge parameters` lists them)."
        )


def _topic_segments(topic_name: str, config: dict, topics_path: Path | None) -> list:
    """The declared segments a registry topic fans out to (#200 PR 2), in the
    topic's order, or [] where it declares none, the registry can't be read,
    or doesn't list it (today's one Procedure). A slug config doesn't declare
    under `program.segments` is refused, naming it, before any call."""
    from policyforge.config import ConfigError
    from policyforge.segments import get_segment, parse_segments
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, registry_if_readable

    path = topics_path or DEFAULT_TOPICS_PATH
    if not path.exists():
        return []
    try:
        declared = parse_segments(config)
    except ConfigError as exc:
        raise click.UsageError(str(exc)) from exc
    registry, unreadable = registry_if_readable(path, require_owner=False)
    if unreadable is not None:
        if declared:
            # With segments declared, an unreadable registry can't say which
            # topics fan out; reading it as "none" would draft an unsegmented
            # Procedure for a topic that does (b5 on PR 530).
            raise click.UsageError(
                f"{path} could not be read ({unreadable}), and config declares "
                "`program.segments`, so which topics fan out to segment Procedures "
                "can't be told. Fix the registry first."
            ) from unreadable
        return []
    match = next((t for t in registry.topics if t.name.lower() == topic_name.lower()), None)
    if match is None or not match.procedures:
        return []
    slugs = match.resolved_procedures(declared)
    unknown = [s for s in slugs if get_segment(declared, s) is None]
    if unknown:
        raise click.UsageError(
            f"Topic {match.name!r} in {path} fans out to segment(s) "
            + ", ".join(repr(s) for s in unknown)
            + " that config does not declare under `program.segments`. Declare them, or "
            "remove them from the topic's `procedures:`."
        )
    return [get_segment(declared, s) for s in slugs]
