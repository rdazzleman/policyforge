"""The analyses Zardoz can run, as distinct from the documents it can read.

Until now Zardoz's whole world was the synced corpus: ask it something, it
finds passages and answers from them. But half the questions people have
about a compliance program are not answerable from any document, because
they are questions *about* the program rather than about its prose. Which
controls does nobody own. What did the catalog change last month. How many
organization-defined values are still undecided. Nothing in a Standard says
any of that; it falls out of set arithmetic over the registry, the catalogs
and the ledger.

Those computations already exist as CLI commands. What was missing was a way
to reach them from the place people are actually asking the question.

**The model routes; the report speaks.** A skill is chosen by the model —
that is a judgment about intent, which is what models are for — and then
its output is printed *verbatim*. The model never reads a result and tells
you about it. That division is the whole safety property here: a paraphrase
of "14 orphaned controls" can become "mostly in the audit family" with
nothing to check it against, and a compliance answer nobody can check is
worth less than no answer. Routing can be wrong in a way you can see, since
the chosen skill is always named. Reporting cannot be wrong at all, because
no model touches it.

Every skill is read-only. That is not a convention here — the package-wide
import guard makes the Confluence publish path unreachable from any module
in this directory, and a test walks the AST to prove it. A skill that wanted
to publish could not be written in this file.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from policyforge.effects import checked
from policyforge.llm.spend import SpendRefused, SpendStopped

#: What a router returns when the question is about the documents rather
#: than about the program. The common case, and the default.
NO_SKILL = "documents"


@dataclass
class Skill:
    """One analysis, and the questions it is the right answer to."""

    name: str
    summary: str
    #: Plain-language description of what this answers, shown to the router.
    #: Written as the questions a person would ask, because that is what the
    #: router is matching against.
    answers: str
    run: Callable[..., str]
    #: Named when the skill cannot run, so the shell can say what is missing
    #: rather than printing an empty report.
    needs: str = ""
    #: What this analysis can be narrowed by, as JSON Schema properties.
    #:
    #: Routing used to return a name and nothing else, and the shell ran the
    #: skill with no arguments at all. So "which controls are orphaned in the
    #: moderate baseline?" routed correctly to `coverage` and then reported
    #: on all 1,408 in-scope requirements, under a heading that said "scope:
    #: all controls". The scope in the question was not misread — it was
    #: never carried. A confidently wrong answer to a narrower question than
    #: the one asked is exactly what this project exists to avoid, and it was
    #: happening on the routed path only: `/coverage moderate` typed by hand
    #: has always worked.
    #:
    #: Declared per skill rather than sniffed from the question, so the model
    #: fills a typed field and the parsing is the API's job.
    arguments: dict = field(default_factory=dict)
    #: The order `run` expects its positional words in. Only matters for a
    #: skill taking more than one argument.
    argument_order: tuple[str, ...] = ()
    #: What each argument's value has to be (713): a function from what the model
    #: filled to the value in the source that holds them, or None when that source
    #: holds no such thing. `enum` arguments carry their own list and need none, and
    #: an argument with neither fails below, so a skill cannot take a phrase by
    #: omission.
    takes: dict[str, Callable] = field(default_factory=dict)
    #: The argument it can't run from a question without.
    required: tuple[str, ...] = ()
    #: The one question to ask when an argument can't be filled, from the state and
    #: the value that didn't resolve. None sends the question to the documents.
    asks: Callable | None = None
    #: A question matching this points at a requirement, so unless one of its words
    #: is a citation in a loaded catalog it asks, though the report would run without.
    points_at: re.Pattern | None = None
    #: Whether it can call a model, and what it writes (`policyforge.effects`).
    #: Keyword-only and without a default, so a skill cannot be added
    #: undeclared.
    calls_model: bool = field(kw_only=True)
    writes: tuple[str, ...] = field(kw_only=True)

    def __post_init__(self):
        checked(self.calls_model, self.writes)
        for key, spec in self.arguments.items():
            if "enum" not in spec and key not in self.takes:
                raise ValueError(f"{self.name}.{key} has no enum and nothing checking its type")

    def as_args(self, values: dict | None) -> list[str]:
        """Typed arguments, in the positional form `run` already parses.

        Every skill reads `args: list[str]` and always has. Converting here
        rather than rewriting ten run functions keeps this change to the
        routing path, which is the only place that was broken — and keeps
        `/coverage moderate` typed by hand working through exactly the same
        code as the routed question.
        """
        if not values:
            return []
        order = self.argument_order or tuple(self.arguments)
        words: list[str] = []
        for key in order:
            value = values.get(key)
            if value is None or value == "":
                continue
            words.extend(str(value).split())
        return words


def _named_catalogs(state, *, program: bool = True) -> list[str] | None:
    """The catalog files `--controls` or `program.catalogs` names, or None.

    None means nothing names them, and the shell answers from what the
    framework registry finds on disk. `program=False` skips the profile:
    an inventory of what is held (`/hitrust`) is answered from disk whatever
    the program's scope (product's ruling on issue 611).
    """
    if getattr(state, "controls_paths", None):
        return [str(p) for p in state.controls_paths]
    config = getattr(state, "config", None) or {}
    profile = config.get("program")
    if program and (
        profile is not None and (not isinstance(profile, dict) or "catalogs" in profile)
    ):
        # The CLI's scope, from the CLI's function (issue 611). A profile it
        # refuses is refused here too, and `run_skill` prints the reason:
        # answering from every catalog on disk instead would count a
        # different program from the one configured, without saying so.
        from policyforge.cli._common import resolve_catalogs

        return [str(p) for p in resolve_catalogs((), config=config, echo=False)]
    return None


def _catalog_paths(state, *, program: bool = True) -> list[str]:
    """The catalog files this shell is answering from.

    Split out of `_controls` so a report can name them. A suggested
    command that does not say which catalogs to load is not performable
    from the CLI's own default context — see `_zero_row_reasons`.
    """
    from policyforge.frameworks.registry import discover

    named = _named_catalogs(state, program=program)
    if named is not None:
        return named
    return [str(f.controls_path) for f in discover(state.config) if f.has_controls]


def _controls(state, *, program: bool = True, whole: bool = False):
    """The controls of the catalogs `_catalog_paths` names, as the engine
    processes them (`frameworks.levels.processing_view`, 982), or every
    statement with `whole`, for a reader that classifies levels itself.

    A question about coverage should not require somebody to have passed
    `--controls` when they opened the shell. Without it, the shell answers
    from `program.catalogs` when the config declares it, as the CLI's
    commands do, and otherwise from every catalog the framework registry
    finds on disk.

    A catalog that cannot be read is skipped only when it was discovered.
    One that `--controls` or the program names is loaded as the CLI loads
    it, so its error reaches `run_skill`: answering from the others would
    count a program smaller than the one configured, without saying so.
    """
    from policyforge.ingest.schema import load_controls

    named = _named_catalogs(state, program=program)
    if named is not None:
        from policyforge.cli._common import load_catalogs

        return load_catalogs([Path(path) for path in named], whole=whole)

    controls = []
    for path in _catalog_paths(state, program=program):
        try:
            controls.extend(load_controls(Path(path)))
        except (OSError, ValueError):
            continue
    # The organization's reviewed crosswalk, as the CLI applies it. Not
    # caught: an unreadable overlay is reported by `run_skill` as the
    # analysis failing, rather than answered from the published mapping.
    from policyforge.crosswalk.overlay import apply_overlays, load_overlays

    apply_overlays(controls, load_overlays())
    if whole:
        return controls
    from policyforge.frameworks.levels import config_scopes, processing_view

    return processing_view(controls, config_scopes())


def _coverage(state, args: list[str]) -> str:
    from policyforge.crosswalk.overlay import load_overlays, relationships_for
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.coverage import (
        analyze_coverage,
        format_report,
        scope_label,
        split_by_adoption,
        unadopted_note,
    )

    # Whole (982): coverage classifies each level itself and names what it leaves out.
    controls = _controls(state, whole=True)
    if not controls:
        return "No control catalogs on disk. Run `policyforge etl-oscal` first."
    if not state.topics:
        return (
            "No topic registry loaded, so there is nothing to measure coverage "
            "against. Copy config/topics.example.yaml to config/topics.yaml."
        )

    segment_slug = None
    cleaned_args = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--segment" and i + 1 < len(args):
            segment_slug = args[i + 1]
            i += 2
        elif a.startswith("--segment="):
            segment_slug = a.split("=", 1)[1]
            i += 1
        else:
            cleaned_args.append(a)
            i += 1

    from policyforge.segments import parse_segments

    config = state.config or {}
    segments = parse_segments(config)
    if not segment_slug:
        for a in cleaned_args:
            match = next((s for s in segments if s.slug.lower() == a.lower()), None)
            if match is not None:
                segment_slug = match.slug
                cleaned_args.remove(a)
                break

    segment_obj = None
    if segment_slug:
        segment_obj = next((s for s in segments if s.slug == segment_slug), None)
        if segment_obj is None:
            declared = ", ".join(s.slug for s in segments) or "none"
            return f"Unknown segment {segment_slug!r}. Declared segments: {declared}."

        from policyforge.mapping.crosswalk import normalize_framework
        from policyforge.segments import segment_framework_keys

        seg_keys = segment_framework_keys(segment_obj, config)

        controls = [
            c
            for c in controls
            if normalize_framework(c.framework).lower() in seg_keys
            or c.framework.lower() in seg_keys
        ]

    # analyze_coverage takes controls already narrowed: "orphaned" is only
    # meaningful relative to a stated scope, so the filtering is the
    # caller's job and the scope has to be named in the report.
    baseline = next((a for a in cleaned_args if a.lower() in ("low", "moderate", "high")), None)
    if baseline:
        controls = [c for c in controls if c.baseline and baseline in c.baseline.lower()]
        if not controls:
            return f"No controls tagged for the {baseline} baseline in the loaded catalogs."

    # Split the way `_addresses` already does. Handing every catalog to a
    # parameter named `nist_controls` made a HIPAA or CFR requirement an
    # orphan by construction — no topic anchors to its ids — so the
    # denominator grew with every catalog installed and the headline fell
    # while the numerator never moved: 1657 -> 1754 in scope, 814 owned
    # both sides, 49% -> 46%. Nothing about the program had changed.
    #
    # **And in scope is what the registry ANCHORS, not what it COULD
    # anchor.** Those read the same and are not: the first bundled
    # catalog that is anchorable but OPTIONAL makes them diverge, and a
    # user who has not adopted it loses six points for work they never
    # took on. `unadopted` is named in the report rather than dropped,
    # so the exclusion cannot become a place for a framework to hide.
    nist, unadopted, other = split_by_adoption(state.topics, controls)
    if not nist:
        return (
            "No topic anchors any catalog on disk, so there is nothing to "
            "measure coverage against. The catalogs here are: "
            + ", ".join(sorted({c.framework for c in controls}))
            + "."
        )
    from policyforge.frameworks.registry import config_or_defaults
    from policyforge.frameworks.vacated import declared_vacated

    scope = scope_label(nist, baseline)
    if segment_obj is not None:
        seg_header = f"segment {segment_obj.slug} ({', '.join(sorted(segment_obj.catalogs))})"
        scope = f"{scope}, {seg_header}" if baseline else seg_header

    report = analyze_coverage(
        state.topics,
        nist,
        vacated=declared_vacated(config_or_defaults("vacated paragraphs were read")),
        scope=scope,
        other_controls=other,
        crosswalk=build_crosswalk(controls),
        # **Passed, because the CLI passes it and they answer one question.**
        # Without it every lookup returns None, None is not in
        # PARTIAL_RELATIONSHIPS, and a mapping an organization reviewed and
        # recorded as `superset` or `intersects` counts as FULL coverage
        # here while counting as partial in `policyforge coverage`.
        #
        # Measured before fixing, with every HIPAA mapping recorded as
        # superset: the shell said 65 of 74 covered and the CLI said 0.
        # Two views of one registry, disagreeing about what the
        # organization's own reviewed decision means.
        #
        # `_controls` already applies the overlays to the controls; this is
        # the same overlays read for their relationships rather than their
        # pairs, so the shell is not reading anything the CLI does not.
        relationships=relationships_for(controls, load_overlays()),
    )
    return "\n".join(
        [
            format_report(report),
            *_zero_row_reasons(controls, report, _catalog_paths(state)),
            *unadopted_note(unadopted),
        ]
    )


def _parameters(state, args: list[str]) -> str:
    from policyforge.parameters.ledger import build_report, load_ledger

    controls = _controls(state)
    if not controls:
        return "No control catalogs on disk. Run `policyforge etl-oscal` first."

    baseline = next((a for a in args if a.lower() in ("low", "moderate", "high")), None)
    if baseline:
        controls = [c for c in controls if c.baseline and baseline in c.baseline.lower()]

    decisions = load_ledger(state.parameters_path)
    report = build_report(controls, decisions)
    # Grouped by default: a thousand parameters listed one per line is not an
    # answer to anything somebody asked out loud.
    return report.format_report(group="all" not in args)


def _drift(state, args: list[str]) -> str:
    from policyforge.frameworks.drift import analyze_drift, load_previous
    from policyforge.ingest.schema import load_controls
    from policyforge.parameters.ledger import load_ledger

    from .corpus import DEFAULT_CONTENT_DIR

    paths = list(state.controls_paths)
    if not paths:
        from policyforge.frameworks.registry import discover

        paths = [f.controls_path for f in discover(state.config) if f.has_controls]
    if not paths:
        return "No control catalogs on disk, so there is nothing to compare."

    blocks = []
    for path in paths:
        previous = load_previous(Path(path))
        if previous is None:
            blocks.append(f"{Path(path).parent.name}: no committed version to compare against.")
            continue
        report = analyze_drift(
            previous,
            load_controls(Path(path)),
            topics=state.topics,
            content_root=state.content_dir or DEFAULT_CONTENT_DIR,
            decisions=load_ledger(state.parameters_path),
        )
        blocks.append(f"{Path(path).parent.name}:\n{report.format_report()}")
    return "\n\n".join(blocks)


def _history(state, args: list[str]) -> str:
    from policyforge.history.version_store import load_history

    if not args:
        return (
            "Which document? Try `/history standard access-control` — the tier "
            "and the filename stem `generate` used."
        )
    tier, name = (args[0], args[1]) if len(args) > 1 else ("standard", args[0])
    try:
        versions = load_history(state.history_dir, f"{tier}/{name}")
    except (OSError, ValueError) as exc:
        return f"Could not read history for {tier}/{name}: {exc}"
    if not versions:
        return (
            f"No recorded history for {tier}/{name} in {state.history_dir}. "
            "History is written by `generate` and by the edit commands."
        )

    lines = [f"{len(versions)} recorded version(s) of {tier}/{name}:"]
    for record in versions:
        lines.append(
            f"  v{record.version}  {record.timestamp}  {record.source}  "
            f"(+{record.lines_added}/-{record.lines_removed})"
        )
    return "\n".join(lines)


#: A report shorter than this prints whole: a summary of it would be as long,
#: and holding three findings back behind a word makes somebody type twice.
_SUMMARY_FROM = 30
_FULL = "--full"


def _wants_full(args: list[str]) -> tuple[bool, list[str]]:
    """Whether `--full` was asked for, and the arguments without it."""
    rest = [arg for arg in args if arg.lower() != _FULL]
    return len(rest) != len(args), rest


def _summary_first(state, report: str, summary: str, command: str, *, full: bool) -> str:
    """A long report's summary, with the report held for the word `full` (716):
    2,257 lines of `/check` scrolled away the sentence saying what they were."""
    if full or len(report.splitlines()) < _SUMMARY_FROM:
        return report
    state.hold(report)
    return "\n".join([summary, "", f"Type full for every line, or {command} {_FULL}."])


def _no_tree(state, root: Path, nothing_to: str) -> str:
    """There is no tree at `root`, and what gets one from where this session stands.

    Nothing named one: both ways to name one, since a sync or a config line
    each does it (715). The record named one that has gone: only a sync, since
    the record comes before the config. A configured path that is missing
    stays as it reads: the path is the thing to correct.

    The command is built as `Corpus.tree_note` builds its own, so following it
    writes this session's corpus and keeps the host its snapshot was synced from.
    """
    from .corpus import after_sync, reported_tree, sync_command

    corpus = state.corpus
    said = f"No content tree at {reported_tree(root, corpus)}, so there is nothing to {nothing_to}."
    recorded = corpus is not None and corpus.content_dir and Path(corpus.content_dir) == root
    if state.content_dir is not None and not recorded:
        return said
    command = sync_command(state.corpus_dir, None, corpus.host if corpus is not None else "")
    if recorded:
        return (
            f"{said} The last sync read it from there: to sync from where it is now, "
            f"run `{command}`, {after_sync(state.surface)}."
        )
    if state.surface == "zardoz":
        ways = (
            f"run `{command}`, then /reload; or set `zardoz.content_dir` in config, "
            "then start the shell again"
        )
    else:
        ways = f"run `{command}`, or set `zardoz.content_dir` in config, then restart this server"
    return f"{said} To name one, {ways}."


def _check(state, args: list[str]) -> str:
    from policyforge.content.check import check_tree

    from .corpus import DEFAULT_CONTENT_DIR

    root = Path(state.content_dir or DEFAULT_CONTENT_DIR)
    if not root.exists():
        return _no_tree(state, root, "check")
    from policyforge.org.context import org_actors

    config = state.config or {}
    report = check_tree(root, org_actors=org_actors(config), config=config)
    return _summary_first(
        state,
        report.format_report(),
        report.format_summary(),
        "/check",
        full=_wants_full(args)[0],
    )


def _catalogs_used(controls) -> str:
    """One line naming the catalogs the answer was computed against.

    **The answer to "does this satisfy HIPAA" depends on which catalogs
    are loaded, and the shell and the CLI load different ones.** A shell
    session falls back to `discover()` and sees every bundled catalog,
    including both NIST ones — the configuration in which a bare
    `[NIST AC-2]` is *correctly* unresolvable. Someone running
    `policyforge satisfies --controls ...` names a narrower set and gets a
    different count of citations resolving to nothing, for the same
    documents. Neither is wrong and it reads as a bug.

    Naming the configuration is what turns that into information. It is
    this project's own rule from the prompt-comparison pre-registration —
    *an unknown count quoted without its catalog configuration means
    nothing* — arriving where a user meets it first.

    Derived from the controls actually loaded rather than from the paths
    asked for, because `_controls` skips a catalog it cannot read and
    carries on. Listing what was requested would name a catalog that
    contributed nothing.
    """
    from policyforge.mapping.crosswalk import normalize_framework

    counted: dict[str, int] = {}
    for control in controls:
        counted[control.framework] = counted.get(control.framework, 0) + 1
    if not counted:
        return "Answered against no catalogs."
    named = ", ".join(
        f"{name} ({count})" for name, count in sorted(counted.items(), key=lambda kv: kv[0])
    )
    keys = {normalize_framework(name) for name in counted}
    line = f"Answered against {len(counted)} catalog(s): {named}."
    if len(keys) < len(counted):
        line += " Some share a framework key, so their requirement ids are pooled."
    return line


#: A quote opens at a word's start or after `=`, so the apostrophes in
#: `Bob's and Al's Policy` and `O'Reilly's` stay words a topic can match.
_OPENS = r"(?<![^\s=])"
_TYPED_WORD = re.compile(rf"""(?:{_OPENS}"[^"]*"|{_OPENS}'[^']*'|\S)+""")
_QUOTED = re.compile(rf"""{_OPENS}"([^"]*)"|{_OPENS}'([^']*)'""")


def _unquoted(args: list[str]) -> list[str]:
    """`args` as a terminal would hand them to the CLI.

    The shell has already split the line on spaces, quotes and all, and a path
    holding a space may well be quoted. Not `shlex`, which eats a Windows path's
    backslashes and refuses a lone apostrophe (`/satisfies Bob's policy`).
    """
    words = _TYPED_WORD.findall(" ".join(args))
    return [_QUOTED.sub(lambda m: m.group(1) or m.group(2) or "", word) for word in words]


def _parse_satisfies(ctx, args: list[str]) -> tuple[list[str], list[str], bool]:
    """Read `args` with `policyforge satisfies`' own parser (717).

    So a slash command takes what its CLI command takes, and refuses what that
    refuses in the same words. Returns the positional words, the `--document`
    values, and whether `--help` was asked for, leaving the other options in
    `ctx.params`.

    The two document paths are taken out before the types run, so they skip the
    check their type would make, which asks whether a path exists from the working
    directory. A session's tree needn't be there: `_satisfies_selection` asks the
    tree instead.
    """
    command = ctx.command
    opts, rest, _order = command.make_parser(ctx).parse_args(args=list(args))
    first = opts.pop("document", None)
    words = [first, *rest] if isinstance(first, str) else rest
    paths = opts.pop("document_paths", None) or []
    help_option = command.get_help_option(ctx)
    for param in command.params:
        param.handle_parse_result(ctx, opts, [])
    return words, paths, bool(help_option and opts.get(help_option.name))


def _satisfies_selection(ctx, documents, root: Path, words: list[str], paths: list[str]) -> list:
    """The documents a slash command names, chosen by the CLI's own functions.

    Beyond the CLI: no selection is the whole tree, and bare words are a topic or
    a slug (`/satisfies doc 01`). A path is read as given, then against the tree,
    since a report prints paths from there. Anything path-shaped that names no
    document is refused as the CLI refuses it.
    """
    from policyforge.cli.program import require_one_selection, select_documents

    from .corpus import slugify

    in_tree = {d.path.resolve() for d in documents}

    def located(value: str) -> Path:
        as_given = Path(value)
        return next((p for p in (as_given, root / value) if p.resolve() in in_tree), as_given)

    named = [located(path) for path in paths]
    topics = list(ctx.params["topic_names"])
    if words:
        # Joined, because the shell splits a line on spaces and a path may hold one.
        typed = " ".join(words)
        slug = slugify(typed)
        is_slug = any(slugify(d.topic) == slug or slugify(d.slug) == slug for d in documents)
        if located(typed).resolve() in in_tree:
            named.append(located(typed))
        elif not is_slug and ("/" in typed or "\\" in typed or typed.lower().endswith(".md")):
            named.append(Path(typed))
        else:
            topics.append(typed)
    if named or topics or ctx.params["every"]:
        require_one_selection(named, topics, ctx.params["every"])
    return select_documents(documents, root, named, topics)


def _satisfies(state, args: list[str]) -> str:
    """Which requirements a document cites, and which resolve to nothing.

    The assessor's direction of travel, and the opposite of `addresses`:
    that one starts from a requirement and finds the document, this one
    starts from the documents and finds what they can prove.
    """
    import io
    import json

    import click
    from click.core import ParameterSource

    from policyforge.cli._common import load_catalogs
    from policyforge.cli.program import satisfies_cmd
    from policyforge.content.tree import load_content_tree
    from policyforge.crosswalk.overlay import accepted_rows, load_overlays
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.registry import load_registry
    from policyforge.topics.satisfies import (
        as_records,
        build_report,
        format_report,
        format_summary,
        gate_failure,
    )

    from .corpus import DEFAULT_CONTENT_DIR

    full, args = _wants_full(args)
    ctx = click.Context(satisfies_cmd, info_name="policyforge satisfies")

    def refused(error: click.UsageError) -> str:
        # What the CLI prints for it, usage line included.
        error.ctx = ctx
        printed = io.StringIO()
        error.show(file=printed)
        return printed.getvalue().rstrip()

    try:
        words, paths, wants_help = _parse_satisfies(ctx, _unquoted(args))
    except click.UsageError as error:
        return refused(error)
    if wants_help:
        return ctx.get_help()
    params = ctx.params

    root = params["content_override"] or Path(state.content_dir or DEFAULT_CONTENT_DIR)
    if not root.exists():
        return _no_tree(state, root, "check citations in")

    controls = (
        load_catalogs(params["controls_paths"]) if params["controls_paths"] else _controls(state)
    )
    if not controls:
        return "No control catalogs on disk. Run `policyforge etl-oscal` first."

    documents, _problems = load_content_tree(root)
    if not documents:
        return f"No documents in {root}, so there is nothing to check."

    try:
        selected = _satisfies_selection(ctx, documents, root, words, paths)
    except click.UsageError as error:
        return refused(error)

    topics = state.topics or ()
    if ctx.get_parameter_source("topics_path") is ParameterSource.COMMANDLINE:
        # As `satisfies` reads it (761): an anchor doesn't need an owner to be read.
        path = params["topics_path"]
        topics = load_registry(path, require_owner=False).topics if path.exists() else []

    evidences = build_report(
        selected,
        controls=controls,
        crosswalk=build_crosswalk(controls),
        provenance=accepted_rows(load_overlays()),
        topics=topics,
    )

    # The CLI's stderr has nowhere else to go here, and a shell has no exit code
    # to set, so the line that would explain one is what `--strict` leaves.
    failure = gate_failure(
        evidences, strict=params["strict"], require_reviewed=params["require_reviewed"]
    )
    tail = ["", failure] if failure else []
    if params["as_json"]:
        return "\n".join([json.dumps(as_records(evidences), indent=2), *tail])

    # Every instance, as each document's own line counts them.
    unknown = sum(e.unknown_occurrences for e in evidences)
    header = [_catalogs_used(controls)]
    if unknown:
        header.append(
            f"{unknown} citation(s) resolve to nothing in those catalogs — "
            f"`satisfies --strict` would exit non-zero."
        )
    return _summary_first(
        state,
        "\n".join([*header, "", format_report(evidences), *tail]),
        "\n".join([*header, "", format_summary(evidences), *tail]),
        " ".join(["/satisfies", *args]),
        full=full,
    )


def _frameworks(state, args: list[str]) -> str:
    from policyforge.frameworks.registry import check_licenses

    report = check_licenses(state.config)
    if not report.frameworks:
        return "No framework catalogs on disk."
    return report.format_report()


def _hitrust(state, args: list[str]) -> str:
    """What a loaded HITRUST catalog contains, and how far its crosswalk reaches.

    Distinct from `frameworks`, which answers "is a catalog on disk and may
    we hold it". This answers "what is in it" — how many control references
    and requirement statements, which levels the library states them at, and
    which of the eighty-odd authoritative sources HITRUST maps to are ones
    this repository actually has a catalog for.

    The last part is the useful one for planning. HITRUST has already
    reconciled its requirements against NIST 800-53, the HIPAA Security
    Rule, ARC-AMPE and FedRAMP; knowing how many edges that gives you is
    what decides whether a mapping run is worth doing.
    """
    from policyforge.ingest.leveled import FRAMEWORK, summarize
    from policyforge.mapping.crosswalk import requirement_crosswalk

    # The library held, not the program's scope (product's ruling on 611),
    # every statement of it, as `etl` summarizes an export (982).
    controls = _controls(state, program=False, whole=True)
    catalog = [c for c in controls if c.framework == FRAMEWORK or c.requirements]
    if not catalog:
        return (
            "No HITRUST catalog on disk. HITRUST CSF is licensed content that "
            "this project never bundles, so you supply your own MyCSF export:\n"
            "  policyforge etl-hitrust --export local_content/hitrust/<export>.csv\n"
            "That prints what the export contains. Add `--out` to write a "
            "controls.json, but only into a repository whose license permits "
            "holding it."
        )

    lines = [summarize(catalog).format_report(), ""]

    versions = sorted({c.framework_version for c in catalog if c.framework_version})
    if versions:
        lines.append(f"  catalog version: {', '.join(versions)}")

    levels = summarize(catalog).levels
    lines.append("")
    lines.append("  most-stated levels:")
    for level, count in levels.most_common(8):
        lines.append(f"    {level[:38].ljust(38)}  {count}")

    # Which mapped frameworks this repository can actually resolve against.
    held = {f.id for f in _frameworks_on_disk(state)}
    reach: dict[str, int] = {}
    for mappings in requirement_crosswalk(catalog).values():
        for framework, identifiers in mappings.items():
            reach[framework] = reach.get(framework, 0) + len(identifiers)
    matched = [(f, n) for f, n in sorted(reach.items(), key=lambda kv: -kv[1]) if _held(f, held)]
    lines.append("")
    if matched:
        lines.append("  mapped to catalogs this repository holds:")
        for framework, count in matched:
            lines.append(f"    {framework.ljust(38)}  {count} identifiers")
    else:
        lines.append(
            "  none of the mapped authoritative sources match a catalog on "
            "disk, so no crosswalk can be resolved yet. Run `policyforge "
            "etl-oscal` to bring in NIST 800-53."
        )
    return "\n".join(lines)


def _frameworks_on_disk(state):
    from policyforge.frameworks.registry import discover

    return discover(state.config)


def _held(framework: str, held: set[str]) -> bool:
    """Whether a mapped framework key names a catalog on disk.

    Matched loosely because the two vocabularies are written by different
    people: HITRUST says "NIST SP 800-53 r5", which normalizes to `nist`,
    while the directory is `nist-800-53-r5`.
    """
    return any(framework in identifier or identifier.startswith(framework) for identifier in held)


def _roles(state, args: list[str]) -> str:
    from policyforge.org.roles import TEAM_ROLES, VENDOR_ROLES

    lines = []
    for title, roles in (("Tool", VENDOR_ROLES), ("Team", TEAM_ROLES)):
        lines.append(f"{title} roles ({len(roles)}):")
        width = min(max(len(k) for k in roles), 28)
        lines += [f"  {k.ljust(width)}  {r.placeholder}" for k, r in roles.items()]
        lines.append("")
    lines.append("Assign them under `org.vendors` / `org.teams` in config.yaml.")
    return "\n".join(lines)


def _bundle(state, args: list[str]) -> str:
    """Everything one team answers for.

    The team lead's question, which the coverage report answers only by
    being read whole and filtered by eye.
    """
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.bundles import team_bundle

    if not state.topics:
        return (
            "No topic registry loaded, so there is nobody to build a bundle for. "
            "Copy config/topics.example.yaml to config/topics.yaml."
        )

    owner = " ".join(args).strip()
    if not owner:
        owners = sorted({t.owner for t in state.topics if t.owner})
        if not owners:
            from policyforge.topics.registry import UNASSIGNED

            return (
                "The registry names no owners yet, so there is no team to name: every topic's "
                f"owner is blank or still {UNASSIGNED}."
            )
        return (
            "Name a team. Owners in the registry: " + ", ".join(owners) + "\n"
            "  e.g. /bundle Security Engineering"
        )

    controls = _controls(state)
    if not controls:
        return "No control catalogs on disk. Run `policyforge etl-oscal` first."

    nist = [c for c in controls if _is_nist_control(c)]
    return team_bundle(
        state.topics,
        nist,
        owner,
        crosswalk=build_crosswalk(controls),
        sources=_document_sources(state),
    ).render()


def _document_sources(state):
    """Where `/bundle` and `/addresses` look for a topic's documents (605):
    the session's content tree, which is None when none was named and
    `docs/` is absent, and its synced corpus. On the MCP server each licensed file it lists
    counts toward the result's `licensed: N` (product on #888)."""
    from policyforge.topics.bundles import DocumentSources

    from .corpus import reported_tree

    sources = DocumentSources.load(state.content_dir, corpus=state.corpus)
    sources.shown = reported_tree(state.content_dir, state.corpus)
    if state.surface == "mcp":
        sources.label = _counting_label(state)
    return sources


def _counting_label(state):
    """`DocumentSources.label` for a client: the key as it stands, each licensed file under
    it counted (product on #888)."""
    from .shell import licensed_on_disk

    licensed = licensed_on_disk(state)

    def label(key: str, paths: list) -> str:
        state.licensed_shown.update(str(path) for path in paths if licensed(path))
        return key

    return label


def _addresses(state, args: list[str]) -> str:
    """Where one requirement is answered, and by whom.

    The assessor's direction of travel: they name a citation, often not a
    NIST one, and want the document.
    """
    view = addresses_view(state, " ".join(args))
    return view if isinstance(view, str) else view.render()


def addresses_view(state, requirement: str):
    """The `RequirementView` for `requirement`, or why there can't be one."""
    from policyforge.mapping.crosswalk import build_crosswalk
    from policyforge.topics.bundles import requirement_view

    if not state.topics:
        return (
            "No topic registry loaded, so nothing can be said about who answers "
            "for a requirement. Copy config/topics.example.yaml to config/topics.yaml."
        )

    requirement = requirement.strip()
    if not requirement:
        return "Name a requirement — e.g. /addresses AC-2, or /addresses 164.308(a)(1)(i)."

    from policyforge.frameworks.levels import config_scopes, processing_view, reference_index

    whole = _controls(state, whole=True)
    if not whole:
        return "No control catalogs on disk. Run `policyforge etl-oscal` first."
    # Processed as the engine processes them, with what the scope leaves out
    # known by name (982).
    scopes = config_scopes()
    controls = processing_view(whole, scopes)

    nist = [c for c in controls if _is_nist_control(c)]
    other = [c for c in controls if not _is_nist_control(c)]
    return requirement_view(
        state.topics,
        nist,
        requirement,
        other_controls=other,
        crosswalk=build_crosswalk(controls),
        sources=_document_sources(state),
        reference=reference_index(whole, scopes),
    )


def _an_owner(value, state) -> str | None:
    """The registry's spelling of this owner, by the match `team_bundle` makes."""
    wanted = str(value).strip().casefold()
    owners = (topic.owner.strip() for topic in state.topics)
    return next((owner for owner in owners if owner.casefold() == wanted), None)


def _a_requirement(value, state, controls=None) -> str | None:
    """The catalog's spelling of this citation, by the lookup `/addresses` makes."""
    from policyforge.topics.bundles import requirement_view

    if not state.topics:
        return None
    controls = _controls(state) if controls is None else controls
    view = requirement_view(
        state.topics,
        [c for c in controls if _is_nist_control(c)],
        str(value),
        other_controls=[c for c in controls if not _is_nist_control(c)],
    )
    return None if view.unknown else view.requirement_id


#: How many of a question's distinct words are looked up. A citation in a question
#: comes early, and a pasted page shouldn't walk every catalog once per word.
_MOST_WORDS_LOOKED_UP = 64
#: What a citation looks like as typed: a family in capitals, a digit beside a letter,
#: or a digit joined to more of an id. Through their parts, "at", "map" and "2" are ids
#: in the shipped catalogs too, and in a sentence they're its ordinary words.
_LOOKS_CITED = re.compile(r"[A-Z]{2}|[A-Za-z]-?\d|\d[A-Za-z.(-]")
#: An id that can't be read as an ordinary word: a letter with a digit or a point.
_AN_ID_NOT_A_WORD = re.compile(r"[A-Za-z].*[\d.]|[\d.].*[A-Za-z]")


def _whole_ids_in(words: list[str], controls) -> list[str]:
    """What these words spell of a catalog's own ids, in any case, one word or two.

    "Govern 1.1" is two words, and neither looks like a citation or is an id alone.
    "gv.oc" has no capitals and no digit. Spelled whole they can only be the id.
    """
    ids = {
        str(control.control_id).casefold()
        for control in controls
        if _AN_ID_NOT_A_WORD.search(str(control.control_id))
    }
    pairs = [" ".join(pair) for pair in pairwise(words)]
    return [spelled for spelled in (*words, *pairs) if spelled.casefold() in ids]


def _names_a_requirement(question: str, state) -> bool:
    """Whether a word of this question is a citation in a loaded catalog.

    A word that looks like one as typed, or a catalog's whole id, then by the lookup,
    so no spelling needs listing: "AC-2" and "Govern 1.1" are ones and "HIPAA" and
    "800-53" aren't. Catalogs that won't load name nothing, and the question asks.
    """
    said = [word.strip("\"'.,;:!?") for word in question.split()][:_MOST_WORDS_LOOKED_UP]
    cited = [word for word in said if _LOOKS_CITED.search(word)]
    try:
        # Whole (982): a reference statement is still a requirement named.
        controls = _controls(state, whole=True)
        named = dict.fromkeys((*cited, *_whole_ids_in(said, controls)))
        return any(_a_requirement(word, state, controls) for word in named)
    except Exception:  # noqa: BLE001 - a lookup that fails names nothing
        return False


#: The tiers `/history` keeps versions under.
_HISTORY_TIERS = ("policy", "standard", "procedure", "plan")
#: The word a person says after a document's name, which its slug doesn't have.
_TIER_SUFFIX = re.compile(r"-(?:policy|standard|procedure|plan|document|doc)$")


def _content_documents(state) -> list:
    """The content tree's documents; none when there is no tree."""
    from policyforge.content.tree import load_content_tree

    from .corpus import DEFAULT_CONTENT_DIR

    root = Path(state.content_dir or DEFAULT_CONTENT_DIR)
    return load_content_tree(root)[0] if root.exists() else []


def _a_document(value, state) -> str | None:
    """This document's slug or topic, as `_satisfies` matches them. Exact but for a
    tier word: "access review" is not quietly `identity-lifecycle-access-review`."""
    from .corpus import slugify

    documents = _content_documents(state)
    slug = slugify(str(value))
    for wanted in (slug, _TIER_SUFFIX.sub("", slug)):
        if any(wanted in (slugify(d.slug), slugify(d.topic)) for d in documents):
            return wanted
    return None


def _a_recorded_document(value, state) -> str | None:
    """A filename stem for `/history`: a document in the tree, or one with history."""
    from policyforge.history.version_store import load_history

    from .corpus import slugify

    documents = _content_documents(state)
    slug = slugify(str(value))
    for wanted in (slug, _TIER_SUFFIX.sub("", slug)):
        if any(wanted == slugify(d.slug) for d in documents):
            return wanted
        if any(load_history(state.history_dir, f"{tier}/{wanted}") for tier in _HISTORY_TIERS):
            return wanted
    return None


def _closest_documents(state, value) -> str:
    """Up to five documents sharing a word with what was named, as one clause. A
    Standard and its Procedure share a slug, and the slug is what `/satisfies` takes,
    so it's named once."""
    from .corpus import slugify

    words = set(_TIER_SUFFIX.sub("", slugify(str(value))).split("-"))
    scored = {
        (len(words & set(slugify(document.slug).split("-"))), document.slug)
        for document in _content_documents(state)
    }
    closest = [slug for score, slug in sorted(scored, key=lambda s: (-s[0], s[1])) if score][:5]
    return f" Closest: {', '.join(closest)}." if closest else ""


def _ask_for_a_team(state, value) -> str:
    named = f"No owner in the registry is called {str(value)!r}. " if value and state.topics else ""
    return named + _bundle(state, [])


def _ask_for_a_citation(state, value) -> str:
    named = f" {str(value)!r} isn't a document here." if value else ""
    return (
        f"Which citation, and in which document?{named}{_closest_documents(state, value)}\n"
        "`/satisfies <document>` lists what a document cites, and `/addresses <citation>` "
        "says where a requirement is answered."
    )


def _ask_for_a_document(state, value) -> str:
    named = f" {str(value)!r} isn't a document here." if value else ""
    return (
        f"Which document?{named}{_closest_documents(state, value)}\n"
        "`/history <tier> <document>` lists its recorded versions: the tier and the "
        "filename stem `generate` used."
    )


def _first_sentence(text: str) -> str:
    """The opening sentence, by the boundary rule this project already has.

    **Neither `split(".")` nor `split(". ")` survives the house citation
    spelling.** On *"A practice under 45 C.F.R. 171.203(a) qualifies."*
    the first cuts to `45 C`; b5 caught that and proposed the second,
    which cuts to `45 C.F.R` — `C.F.R. 171` carries a stop-space of its
    own, so the one-character fix is still wrong.

    `entail/base.py:_BOUNDARY_RE` requires a capital, quote or bracket
    after the stop. It exists because full-stop splitting cost 19 of 43
    findings there. Imported rather than copied, so there is one
    definition of a sentence boundary — the same reason every reader of a
    source tag shares `SOURCE_TAG_RE`.
    """
    from policyforge.entail.base import _BOUNDARY_RE

    match = _BOUNDARY_RE.search(text)
    return text[: match.end()] if match else text


def _zero_row_reasons(controls, report, catalog_paths=None) -> list[str]:
    """Why each framework reachable through the crosswalk covers nothing.

    **A zero under a heading that reads as a gap is not a finding until it
    carries its cause.** A zero means one of several things, and which ones
    a user sees depends on their topics and overlays as much as on the
    catalogs:

    - `Information Blocking` is refused **by design**. Its entries are
      conditions of an exception, not controls to implement, so mapping
      them would assert something neither document says. That zero is the
      correct answer and `NOT_CROSSWALK_ANCHORABLE` already holds the
      reason as prose.
    - `42 CFR Part 2` seeds a crosswalk normally, and no published mapping
      was found (#264). That zero is work nobody has done -- as far as a
      search that did not enumerate NIST OLIR can say -- and
      `SEARCHED_NONE_FOUND` holds the search record.
    - **A source that publishes a mapping PolicyForge does not yet read**:
      that zero is a gap in PolicyForge, not in the source, and
      `PUBLISHED_UPSTREAM` holds the reason. `NIST 800-171` was the case
      until #259 -- NIST's own OSCAL links all 97 requirements to 800-53 --
      and it now carries that mapping, so it is a crosswalk-carrying
      catalog below. The table is empty today.
    - **A catalog that carries a crosswalk** -- HIPAA, FedRAMP, ARC-AMPE
      -- reads zero for up to three reasons AT ONCE, one per requirement,
      so its row is one counted clause per reason and the counts sum to
      the catalog's whole requirement count (80's ruling on #270):
      *partial* -- the topics own the control, but the organization's
      overlay records the mapping as `superset`/`intersects`, so whether
      that is enough is a person's call; *unowned* -- mapped to a control
      no topic owns, so the gap is in the topics and a hand-seeded pair
      would compete with the publisher's; *unmapped* -- no mapping in this
      catalog's crosswalk at all (HIPAA's 164.306(a)-(e) among 9), with no
      advice. One sentence spoke for this mixed population three times on
      #270 before it was split. `covered` is the catalog joined to the
      user's topics and overlay, not a fact about the file: the example
      registry anchors so much that none of this showed (1d, on #270).
    - **Any other catalog** -- every BYOC one, and any shipped one added
      later without a crosswalk -- is in none of those tables and carries no
      mapping. Its row states only that. Until #264 this branch printed "no
      published crosswalk yet" for all of them, including the two above,
      which is a claim about the world that no one had checked.

    **This docstring said the opposite until #260**: *"`42 CFR Part 2` and
    `NIST 800-171` seed a crosswalk normally. Nobody has published one."*
    The report then told 800-171 users to rebuild by hand, with `crosswalk
    seed`, a mapping NIST publishes in the very file the catalog is built
    from. The two-way framing — *leave it alone* against *go and map it* —
    had no place for a zero the source had already answered, so the third
    kind was filed under the second.

    Those want different responses — *leave it alone*, *wait for the
    ingest*, *fix the topics*, *decide whether partial is enough*, *go and
    map it*, and *find out, then map it* — and the report prints the same
    number for all of them. The header names no count: it went from two
    kinds to six in a day, and a count in output is a claim that goes stale
    in a place nobody adding a kind thinks to look (80, on #270). The rows
    carry the taxonomy. The reasons are looked up from the declared
    framework name, which is reliable since the two CFR catalogs were
    renamed to be citable.

    **`catalog_paths` is what makes the remedy performable.** Without it
    this printed `crosswalk seed --framework 'NIST 800-171'`, which the
    shell can run because `discover()` loaded nine catalogs, and which
    exits 1 from the CLI's own default context because that context holds
    two. policyforge-80 got exit 1 and policyforge-9b got a clean run from
    the same printed line — **the disagreement between two runs was the
    finding**, and neither run was wrong. A command that works only in the
    context that printed it is a remedy in the same sense that a check
    which cannot fail is a check.

    So the flags are emitted, and they name the catalog that declared the
    framework plus the 800-53 anchor a crosswalk is built against. Both,
    because seeding needs the thing being mapped and the thing it maps to.
    """
    from policyforge.crosswalk.overlay import (
        _refusal_reason,
        _searched_none_found,
        _upstream_reason,
    )

    declared = {}
    # Frameworks whose catalog carries any 800-53 mapping, at either level --
    # NIST's HIPAA crosswalk maps implementation specifications separately
    # from their Standards, so a control-level check alone would miss some.
    for control in controls:
        declared.setdefault(_framework_key(control.framework), control.framework)

    # Per framework, the requirement ids the crosswalk maps to 800-53 -- read
    # from `build_crosswalk`, the instrument coverage itself uses, so the R/N
    # split and the covered count pass through ONE instrument (#278). It
    # takes in all three places a mapping can live: a catalog's own
    # `source_crosswalk`, an 800-53 control naming another framework's ids,
    # and HITRUST's level-scoped requirement mappings ("01.a Level 1").
    # Reading only the first made the other two print "carry no mapping".
    from policyforge.mapping.crosswalk import build_crosswalk

    mapped: dict[str, set[str]] = {}
    for by_framework in build_crosswalk(controls).values():
        for framework_key, ids in by_framework.items():
            mapped.setdefault(framework_key, set()).update(ids)

    path_for = _paths_by_framework(catalog_paths or [])
    anchor_path = path_for.get(_framework_key("NIST 800-53"))

    notes = []
    for framework in report.framework_coverage:
        if framework.covered:
            continue
        name = declared.get(_framework_key(framework.framework), framework.framework)
        reason = _refusal_reason(name)
        if reason is not None:
            notes.append(
                f"  {framework.framework.upper()}: not mapped by design. {_first_sentence(reason)}"
            )
        elif (upstream := _upstream_reason(name)) is not None:
            # The third kind of zero. Printed whole rather than cut to a first
            # sentence: the second sentence -- a gap in PolicyForge, not in the
            # source -- is the point, and no command follows, because the one
            # this branch used to print told users to rebuild by hand what the
            # publisher already publishes. #260.
            notes.append(f"  {framework.framework.upper()}: {upstream}")
        elif framework.partial or _framework_key(framework.framework) in mapped:
            # A catalog that carries a crosswalk, read zero. **One sentence
            # spoke for a mixed population three times** (1d twice, ba once,
            # on #270), so the row is built from clauses -- one per kind of
            # requirement, each with its live count, omitted at zero -- and
            # the three counts sum to every requirement the catalog has:
            #
            #   P  reached only through mappings the organization recorded as
            #      superset/intersects; whether that is enough is a person's
            #      call. "listed as partial above" holds because `_coverage`,
            #      this function's only production caller, prints
            #      `format_report` first, and that lists them.
            #   R  mapped, but to no control a topic owns: the gap is in the
            #      topics, and a hand-seeded pair would compete with the
            #      publisher's mapping.
            #   N  no mapping in this catalog's crosswalk at all -- HIPAA's
            #      164.306(a)-(e) among them. No advice: whether each could be
            #      mapped is a claim nobody has measured.
            #
            # Product ruling 80, on #270. No command on any clause.
            own = mapped.get(_framework_key(framework.framework), set())
            reach = [r for r in framework.uncovered if r in own]
            none = [r for r in framework.uncovered if r not in own]
            clauses = []
            if framework.partial:
                clauses.append(
                    f"{len(framework.partial)} reach controls your topics own, but only in "
                    "part (listed as partial above); whether that is enough is a person's call."
                )
            if reach:
                clauses.append(
                    f"{len(reach)} map to 800-53 controls none of your topics owns; that gap "
                    "is in your topics, not the mapping, so do not seed them by hand."
                )
            if none:
                clauses.append(f"{len(none)} carry no mapping in this catalog's crosswalk.")
            notes.append(f"  {framework.framework.upper()}: " + " ".join(clauses))
        else:
            # Named for its contract, because the name is what the source
            # scan sees at the interpolation site: a pre-assembled fragment
            # cannot be quoted again there without collapsing it into one
            # argument, so the quoting has to happen here, per value.
            quoted_flags = ""
            own_path = path_for.get(_framework_key(framework.framework))
            for path in (own_path, anchor_path):
                if path and shlex.quote(str(path)) not in quoted_flags:
                    quoted_flags += f" --controls {shlex.quote(str(path))}"
            # Two kinds of zero share the seed advice -- neither catalog carries
            # any mapping -- and differ only in what the row may claim. "found"
            # is reserved for a framework someone actually searched for
            # (`SEARCHED_NONE_FOUND`, whose search record sits beside it --
            # Part 2, #264). Every other catalog, including any BYOC one, gets
            # a fact about the catalog and no claim about the world: nobody
            # searched for it, so nothing was "not found".
            if _searched_none_found(name) is not None:
                state = "no published crosswalk found"
            else:
                state = "this catalog carries no crosswalk"
            notes.append(
                f"  {framework.framework.upper()}: {state} — "
                f"`policyforge crosswalk seed --framework {shlex.quote(name)}"
                f"{quoted_flags}` starts one."
            )
    if not notes:
        return []
    return [
        "",
        "Why those are zero",
        "-" * 60,
        "  A zero here has one of several causes, and they want different responses.",
        "  Each line below names its cause.",
        *notes,
    ]


def _paths_by_framework(catalog_paths) -> dict[str, str]:
    """`{framework key: the catalog file that declares it}`.

    Read from each file's first entry rather than from the directory
    name, because the declared name is what `crosswalk seed --framework`
    matches against and a directory is only a convention. Unreadable
    files are skipped in silence here for the same reason `_controls`
    skips them: this builds a *suggestion*, and a report that failed
    because one catalog was malformed would be worse than one whose
    suggestion is missing a flag.
    """

    paths: dict[str, str] = {}
    for path in catalog_paths:
        try:
            from policyforge.ingest.schema import read_catalog

            entries, _ = read_catalog(Path(path))
            declared = entries[0]["framework"]
        except (OSError, ValueError, LookupError, TypeError):
            continue
        # **Forward slashes, always.** `discover()` hands back
        # `data\frameworks\...` on Windows, and a printed command carrying
        # backslashes is not copy-pasteable into bash, git-bash or any
        # POSIX shell — the backslashes are eaten as escapes and the path
        # arrives as `dataframeworks...`, which exits 2.
        #
        # This was found by running the printed line through a shell rather
        # than reading it, and it is the *same defect this function was
        # being fixed for*, one level down: the first version printed a
        # command that only ran in the context that printed it, and the fix
        # printed one that only ran on the platform that printed it. A
        # remedy inherits the credibility of the finding that prompted it
        # and gets checked less carefully. Click accepts forward slashes on
        # Windows, so this costs nothing.
        paths.setdefault(_framework_key(declared), Path(path).as_posix())
    return paths


def _framework_key(name: str) -> str:
    from policyforge.mapping.crosswalk import normalize_framework

    return normalize_framework(name)


def _is_nist_control(control) -> bool:
    """Whether a control belongs to the catalog the registry anchors on.

    The registry's `nist_controls` are NIST ids, so the two views have to
    know which half of a mixed catalog set is anchorable and which half is
    only reachable through the crosswalk.
    """
    from policyforge.mapping.crosswalk import measured_by_ownership

    return measured_by_ownership(control.framework)


def _boundary(state, args: list[str]) -> str:
    """What may be sent to the configured model, and why.

    **Answered for the provider this shell is talking to**, not for a
    hypothetical one. A user asking *what does this send anywhere* is
    sitting inside a model interface at the time, so an answer describing
    a provider they are not using is worse than no answer: it is
    confidently about the wrong thing.

    That is why the first line names the provider, the model and the
    endpoint rather than opening with the table. Same rule as a citation
    count needing its catalogs — an answer without the configuration it
    describes cannot be checked by the person reading it.
    """
    from policyforge.llm import boundary

    config = state.config or {}
    llm = config.get("llm") or {}
    provider = boundary.classify_provider(llm)

    named = llm.get("provider") or "(none configured)"
    model = llm.get("model") or "(no model set)"
    endpoint = llm.get("base_url") or llm.get("api_base") or "the provider's default endpoint"

    if str(llm.get("provider", "")).strip().lower() == "cascade":
        # A cascade has no model of its own, so naming "the" model would be
        # false where "two, one per half" is true. The classification line
        # below already names both halves; the header has to agree with it.
        halves = []
        for key in ("primary", "escalate_to"):
            half = llm.get(key) or {}
            halves.append(
                f"{key.replace('_', ' ')} {half.get('provider') or '(unset)'}"
                f"/{half.get('model') or '(no model set)'}"
                f" via {half.get('base_url') or half.get('api_base') or 'its default endpoint'}"
            )
        header = "Answering for this shell's configuration: cascade — " + "; ".join(halves) + "."
    else:
        header = (
            f"Answering for this shell's configuration: {named}, model {model}, via {endpoint}."
        )

    lines = [
        header,
        f"Classified as: {provider}",
        "",
        boundary.matrix(config),
    ]
    agreement = boundary.agreement_lines(config, provider)
    if agreement:
        lines += ["", *agreement]

    tightened = {
        content_class: ceiling
        for content_class, ceiling in boundary.ceilings(config).items()
        if ceiling != boundary.DEFAULT_CEILINGS[content_class]
    }
    if tightened:
        lines += ["", "Tightened by config (llm.boundary):"]
        lines += [f"  {k} -> at most {v}" for k, v in sorted(tightened.items())]
    else:
        # Stated rather than left silent: a reader cannot tell "nothing
        # tightened" from "the tightening section failed to render".
        lines += ["", "No ceiling is tightened by config; these are the defaults."]

    return "\n".join(lines)


#: A public seam read by Zardoz Console: each skill's name, `calls_model` and `writes`.
SKILLS: dict[str, Skill] = {
    "boundary": Skill(
        name="boundary",
        calls_model=False,
        writes=("nothing",),
        summary="What may be sent to the configured model, and why.",
        answers=(
            "what does this send to a model; can this run offline; is my "
            "licensed content safe; what may leave the machine; which provider "
            "am I configured against; would HITRUST content be sent anywhere; "
            "what is the content boundary. Answered for the provider this "
            "shell is configured with, not in general."
        ),
        run=_boundary,
        arguments={},
    ),
    "bundle": Skill(
        name="bundle",
        calls_model=False,
        writes=("nothing",),
        summary="Everything one team owns: topics, requirements, documents, cadence.",
        answers=(
            "what is my team responsible for; what does a named team own; which "
            "documents does a team have to keep current; what am I accountable "
            "for; show me the Security team's obligations. Ask for one team by "
            "name — for the whole programme's gaps, that is coverage."
        ),
        run=_bundle,
        arguments={
            "owner": {
                "type": "string",
                "description": "The team name, exactly as the registry spells it.",
            }
        },
        takes={"owner": _an_owner},
        required=("owner",),
        asks=_ask_for_a_team,
    ),
    "satisfies": Skill(
        name="satisfies",
        calls_model=False,
        writes=("nothing",),
        summary="What a document cites, and which citations resolve to nothing.",
        answers=(
            "does this document satisfy a framework; what does our access "
            "review policy cite; which citations in a document resolve to "
            "nothing; is what we have written traceable to a requirement; can "
            "we evidence HIPAA from our documents; what would an assessor find "
            "if they read this page. Starts from a document and asks what it "
            "proves. Not for finding the document that answers a named "
            'requirement — "where do we address AC-2" starts from the '
            "requirement, which is addresses. Not for how much of a baseline "
            "is owned, which is coverage."
        ),
        run=_satisfies,
        needs="a content tree and at least one control catalog",
        arguments={
            "topic": {
                "type": "string",
                "description": (
                    "One topic or document slug to narrow to, e.g. access-control, or a "
                    "document's path. Omit to report on the whole tree."
                ),
            }
        },
        takes={"topic": _a_document},
        asks=_ask_for_a_citation,
        # "this HIPAA citation" points at one thing, and nothing in it names which.
        # "the access control policy" and "the control report" are something else.
        points_at=re.compile(
            r"\b(?:the|that|this|an?)\s+(?:\S+\s+){0,3}?(?:citation|requirement|control)\b"
            r"(?!\s+(?:polic(?:y|ies)|standards?|procedures?|plans?|documents?|docs?|pages?"
            r"|sections?|sops?|reports?|coverage|mappings?|lists?|status)\b)",
            re.IGNORECASE,
        ),
    ),
    "addresses": Skill(
        name="addresses",
        calls_model=False,
        writes=("nothing",),
        summary="Who answers for one requirement, and which document says so.",
        answers=(
            "where do we address a named control or citation; which document "
            "covers AC-2; who owns 164.308(a)(1)(i); show me where a HIPAA or "
            "HITRUST requirement is answered; which team is responsible for one "
            "specific requirement. Ask about one named requirement — for how "
            "much of a baseline is owned overall, that is coverage. Not for what "
            'a requirement says or requires — "what does AC-2 require?" asks '
            "what a document states, which is a question for the documents. Not "
            'for who owns a document — "who owns the backup standard?" names a '
            "document, not a requirement, and is a question for the documents."
        ),
        run=_addresses,
        arguments={
            "requirement": {
                "type": "string",
                "description": "A requirement id, e.g. AC-2 or 164.308(a)(1)(i).",
            }
        },
        takes={"requirement": _a_requirement},
        required=("requirement",),
    ),
    "coverage": Skill(
        name="coverage",
        calls_model=False,
        writes=("nothing",),
        summary="Which in-scope controls no topic owns, and which two claim.",
        answers=(
            "which controls nobody owns or is responsible for; orphaned controls; "
            "controls claimed by two teams; gaps in the programme; whether a "
            "baseline is fully covered. Not for whether a document on some "
            'subject exists — "do we have anything covering X" asks what is '
            "written down, which is a question for the documents."
        ),
        run=_coverage,
        arguments={
            "baseline": {
                "type": "string",
                "enum": ["low", "moderate", "high"],
                "description": "NIST baseline to narrow to. Omit unless the question names one.",
            }
        },
    ),
    "parameters": Skill(
        name="parameters",
        calls_model=False,
        writes=("nothing",),
        summary="Organization-defined values decided and still outstanding.",
        answers=(
            "how many organization-defined parameters or placeholders are still "
            "undecided; which values nobody has chosen; ODP status. Not for how "
            'often something happens or what a value is — "how long do we keep '
            'firewall logs?" asks what a document states, which is a question for '
            "the documents."
        ),
        run=_parameters,
        arguments={
            "baseline": {
                "type": "string",
                "enum": ["low", "moderate", "high"],
                "description": "NIST baseline to narrow to. Omit unless the question names one.",
            }
        },
    ),
    "drift": Skill(
        name="drift",
        calls_model=False,
        writes=("nothing",),
        summary="What a framework update changed, and what it reaches.",
        answers=(
            "what changed in the control catalog; whether a framework update "
            "affects us; which documents a catalog revision touches"
        ),
        run=_drift,
    ),
    "history": Skill(
        name="history",
        calls_model=False,
        writes=("nothing",),
        summary="Recorded versions of one document.",
        answers=(
            "what changed in a specific document over time; a document's version "
            "history; which versions of a document exist, are recorded, or have "
            "been published; when a policy was last revised. Asking what a "
            "named document *says* is a documents question; asking which "
            "versions of that same document exist is this one."
        ),
        run=_history,
        arguments={
            "tier": {
                "type": "string",
                "enum": list(_HISTORY_TIERS),
                "description": (
                    "Document tier. Defaults to standard when the question does not say."
                ),
            },
            "name": {
                "type": "string",
                "description": "The document's filename stem, e.g. access-control.",
            },
        },
        # `_history` reads args[0] as the tier and args[1] as the name when
        # both are given, so the order is load-bearing rather than cosmetic.
        argument_order=("tier", "name"),
        takes={"name": _a_recorded_document},
        required=("name",),
        asks=_ask_for_a_document,
    ),
    "check": Skill(
        name="check",
        calls_model=False,
        writes=("nothing",),
        summary="Problems in the content tree before anything is published.",
        answers=(
            "whether the document tree is healthy before publishing; broken links "
            "between documents; two files publishing to one page; documents "
            "missing required frontmatter. Not for looking up who owns a "
            "particular document — that is a question for the documents."
        ),
        run=_check,
    ),
    "frameworks": Skill(
        name="frameworks",
        calls_model=False,
        writes=("nothing",),
        summary="Catalogs on disk and their license position.",
        answers=(
            "which frameworks are loaded; what version of a catalog is in use; "
            "whether licensed content is committed"
        ),
        run=_frameworks,
    ),
    "hitrust": Skill(
        name="hitrust",
        calls_model=False,
        writes=("nothing",),
        summary="What the loaded HITRUST catalog holds, and what it maps to.",
        answers=(
            "what is in our HITRUST catalog; how many CSF control references or "
            "requirement statements; which HITRUST levels or regulatory overlays "
            "apply; what HITRUST maps to in 800-53 or HIPAA; CSF crosswalk reach"
        ),
        run=_hitrust,
    ),
    "roles": Skill(
        name="roles",
        calls_model=False,
        writes=("nothing",),
        summary="Tool and team roles config can assign.",
        answers="what tool or team roles can be configured; what placeholders exist",
        run=_roles,
    ),
}


def run_skill(name: str, state, args: list[str] | None = None) -> str:
    """Run one skill and return its output, unmodified.

    The return value is printed verbatim. Nothing between here and the
    terminal is allowed to summarize it, which is what makes the numbers in
    a Zardoz answer worth the same as the numbers from the CLI. `/check` and
    `/satisfies` return their own summary of a long report, computed from the
    same findings, and hold the report itself on `state` (716).
    """
    skill = SKILLS.get(name)
    if skill is None:
        return f"No such analysis: {name}"
    try:
        return skill.run(state, args or [])
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception as exc:  # noqa: BLE001 - one broken analysis, not a dead shell
        return f"{skill.name} could not run ({type(exc).__name__}: {exc})."


def skill_fields() -> list[tuple[str, str]]:
    """(name, summary) for the help table."""
    return [(name, skill.summary) for name, skill in SKILLS.items()]


def __getattr__(name: str):
    """The router's names, still read from here for one release after the
    split (824). Reading only: a patch must name `routing`, where the router
    looks its names up."""
    if not name.startswith("__"):
        from . import routing

        if name in vars(routing):
            return vars(routing)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
