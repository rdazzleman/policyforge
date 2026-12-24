"""The Zardoz shell, topic discovery, corpus sync, and the MCP server."""

from __future__ import annotations

from pathlib import Path

import click

from policyforge.cli import _Refused, cli, declares
from policyforge.cli._common import (
    _DEFAULT_HISTORY_DIR,
    _zardoz_setting,
    get_provider,
    load_config,
    load_config_or_empty,
    say,
)
from policyforge.llm.refusal import format_refusal


@declares(calls_model=True, writes=("output",), interactive=True, unattended_by=())
@cli.command("mcp")
@click.option(
    "--corpus-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Synced document snapshot (default: the same one `zardoz` uses).",
)
@click.option(
    "--topics",
    "topics_path",
    default=None,
    type=click.Path(path_type=Path),
    help="Topic registry (default: config/topics.yaml).",
)
def mcp_cmd(corpus_dir: Path | None, topics_path: Path | None):
    """Serve the read-only analyses as MCP tools over stdio.

    Lets Claude Code, Claude Desktop or any MCP client ask this repository
    which controls nobody owns, what a team is accountable for, or where a
    HIPAA citation is addressed - with the content boundary, the ledger and
    the citation checks all still in the path, because the answers come from
    the same functions the CLI calls.

    Read-only, structurally: a test walks this package's AST and fails if any
    module so much as names the publish path. Editing a live policy page
    stays here in the CLI, behind its dry run, macro check, version guard and
    explicit confirmation.

    This speaks stdio and is spawned by a client; it binds no port. Configure
    it as a command, not a URL.
    """
    from policyforge.mcp.server import serve

    config = load_config_or_empty()

    try:
        serve(config, corpus_dir=corpus_dir, topics_path=topics_path)
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc


@declares(calls_model=True, writes=("output",), interactive=True, unattended_by=())
@cli.group("zardoz", invoke_without_command=True)
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Topic registry to load, for ownership and page lookups.",
)
@click.option(
    "--corpus-dir",
    default=Path("output/.zardoz"),
    type=click.Path(path_type=Path),
    help="Where the synced document snapshot lives.",
)
@click.option("--no-art", is_flag=True, help="Skip the floating head on launch.")
@click.option(
    "--plain",
    is_flag=True,
    help="Drop the Zardoz voice from the shell chrome entirely. Answers are "
    "plain either way - this only affects greetings, prompts and errors.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print one JSON document per line answered, and nothing else, on stdout: "
    "the answer, its numbered sources and its checks as separate fields. The "
    "banner, notes, prompt and goodbye go to stderr.",
)
@click.pass_context
def zardoz_cmd(ctx, topics_path: Path, corpus_dir: Path, no_art: bool, plain: bool, as_json: bool):
    """Ask questions about your published policy set, conversationally.

    Run with no subcommand to open the shell. Zardoz reads; it does not
    write. To change a page, run `policyforge edit-topic` yourself: every
    change to a live page goes through that command's gates.
    """
    from policyforge.zardoz.startup import load_registry, open_session

    # Loaded before deciding whether to open a shell, because `sync` and
    # `discover` need the registry too.
    registry = load_registry(topics_path)
    topics, registry_note = registry

    ctx.ensure_object(dict)
    ctx.obj.update(
        topics=topics,
        topics_path=topics_path,
        corpus_dir=corpus_dir,
        registry_note=registry_note,
    )
    if ctx.invoked_subcommand is not None:
        return

    from policyforge.zardoz.art import banner
    from policyforge.zardoz.shell import run_shell

    # Loading and explaining what could not be loaded is shared with the MCP
    # server — see zardoz/startup.py for why the two must not decide
    # separately what is worth mentioning.
    session = open_session(
        topics_path=topics_path,
        corpus_dir=corpus_dir,
        config=load_config_or_empty(),
        provider_factory=get_provider,
        registry=registry,
        plain=plain,
        history_dir=_DEFAULT_HISTORY_DIR,
    )

    # Under --json, stdout is the documents alone (652): everything the shell
    # says about itself goes to stderr, which a reader takes on its own pipe.
    say(banner(art=not no_art, plain=plain), err=as_json)
    if session.state.tree_line:
        say(session.state.tree_line, err=as_json)
    for note in session.notes:
        say(note, err=as_json)
    say("", err=as_json)

    # Stage lines are about the wait, not the answer, so stderr in both modes:
    # a pipe of the answers, or of the JSON documents, stays as it was (716).
    session.state.progress = lambda text: say(text, err=True)

    if as_json:
        run_shell(
            session.state,
            read=_read_line_json,
            write=say,
            say=lambda text: say(text, err=True),
            as_json=True,
        )
        return
    run_shell(session.state, read=_read_line, write=say)


def _read_line(prompt: str) -> str:
    """One line of input, for `run_shell`.

    End of input raises `EOFError` and Ctrl-C raises `KeyboardInterrupt`,
    which `run_shell` tells apart: the first leaves (exit 0), the second
    abandons the line being typed. `click.prompt` turned both into
    `click.Abort`, so Ctrl-D, and a piped script running out of questions,
    ended with "Aborted!" and exit 1, a clean exit reading as a failure
    (#389). Looked up at call time, so `CliRunner`'s input stands in for the
    terminal's in tests.
    """
    from click import termui

    return termui.visible_prompt_func(prompt)


def _read_line_json(prompt: str) -> str:
    """One line of input under --json: the prompt on stderr, and the line
    read from stdin itself, so nothing about reading reaches stdout (652).

    `EOFError` at end of input, as `_read_line`; Ctrl-C raises on its own.
    `sys.stdin` is looked up at call time, so `CliRunner`'s input stands in.
    """
    import sys

    say(prompt, err=True, nl=False)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\r\n")


@declares(calls_model=True, writes=("config",))
@zardoz_cmd.command("discover")
@click.option("--space", default=None, help="Confluence space key to crawl. Or --content-dir.")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to read, as `zardoz sync` does. Defaults to "
    "`zardoz.content_dir`, then docs/. Needs no Confluence.",
)
@click.option(
    "--host", default="", help="With --space: Confluence base URL. Defaults to `zardoz.host`."
)
@click.option(
    "--out",
    default=Path("config/topics.proposed.yaml"),
    type=click.Path(path_type=Path),
    help="Where to write the proposal. Deliberately not topics.yaml - it needs "
    "owners set before it is usable.",
)
@click.option(
    "--max-results",
    default=500,
    show_default=True,
    help="With --space: refuse to crawl a space larger than this rather than "
    "proposing a registry from an arbitrary subset of it.",
)
@click.option(
    "--no-llm",
    is_flag=True,
    help="Group only by naming convention and control citations. Pages no "
    "convention reaches are listed rather than clustered.",
)
@click.pass_context
def zardoz_discover(
    ctx,
    space: str | None,
    content_dir: Path | None,
    host: str,
    out: Path,
    max_results: int,
    no_llm: bool,
):
    """Propose a topic registry from a space or content tree nobody has cataloged.

    Most of the grouping is already written down, just not as data: a
    governance space names its pages by convention (Access Control Policy,
    Access Control Standard) and cites the same controls throughout a related
    set, and a content tree's files name their topic and tier. Those signals
    are exact and free, and they place the majority of a real set with no model
    involved. The LLM is used only for the residue.

    Every proposed owner is [UNASSIGNED]. A wrong owner in a compliance artifact
    is worse than a blank one.
    """
    import yaml

    from policyforge.topics.registry import TopicRegistryError, parse_topics
    from policyforge.zardoz.discover import render_registry

    config = load_config_or_empty()
    if space is not None and content_dir is not None:
        raise click.UsageError("Give --space or --content-dir, not both.")
    if space is None and host:
        raise click.UsageError("--host goes with --space. A --content-dir tree has no host.")
    if space is not None:
        report = _discover_from_space(config, space, host, max_results, no_llm)
    else:
        report = _discover_from_tree(_discover_tree(config, content_dir), no_llm)

    say("")
    say(report.format_report())

    if not report.topics:
        # A registry with no topics doesn't parse, so there is nothing to rename.
        fix = (
            "Give a file a `topic:` or a `tier:`"
            if space is None
            else "Title a page with its subject and tier (`Access Control Standard`)"
        )
        raise click.ClickException(
            f"No topic was proposed, so {out} wasn't written. {fix}, then run again."
        )

    text = render_registry(report)
    # The proposal is only worth having if the rename it asks for then loads.
    try:
        parse_topics(yaml.safe_load(text), require_owner=False)
    except TopicRegistryError as exc:
        raise click.ClickException(
            f"The proposal wouldn't load as a registry, so {out} wasn't written: {exc}"
        ) from None

    from policyforge.textfile import write_text_lf

    out.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(out, text)
    say("")
    say(f"Wrote {out}. Set the owners, check the groupings, then rename it to")
    say("config/topics.yaml and run `policyforge coverage` against it.")


def _discover_provider(no_llm: bool) -> tuple:
    """The model for `discover`'s residue and the config it came from; (None, {})
    when asked for none or when none is usable, which the line it prints says."""
    if no_llm:
        return None, {}
    try:
        config = load_config()
        return get_provider(config), config
    except (FileNotFoundError, KeyError, ValueError) as exc:
        say(f"  (no usable llm config: {exc} — grouping by convention only)")
        return None, {}


def _discover_from_space(config: dict, space: str, host: str, max_results: int, no_llm: bool):
    from policyforge.export.confluence_search import search_pages, space_cql
    from policyforge.zardoz.discover import discover_topics

    host = _zardoz_setting(config, "host", host)
    if not host:
        raise click.UsageError("No Confluence host. Pass --host, or set `zardoz.host`.")

    provider, _ = _discover_provider(no_llm)

    say(f"Crawling space {space}")
    pages = search_pages(host=host, cql=space_cql(space), with_body=True, max_results=max_results)
    return discover_topics(pages, space=space, provider=provider)


def _discover_tree(config: dict, content_dir: Path | None) -> Path:
    """The tree `discover` reads with no --space, by the rule `zardoz sync` keeps:
    what's named is used as named, and a host alone doesn't widen to a default
    `docs/` (product's ruling on #385)."""
    from policyforge.zardoz.corpus import content_tree

    tree = content_tree(config, content_dir)
    named = content_dir is not None or bool(_zardoz_setting(config, "content_dir", ""))
    if named:
        if not tree.exists():
            raise click.UsageError(
                f"No content directory at {tree}. Create it, point --content-dir somewhere "
                "else, or crawl a Confluence space with --space."
            )
        return tree
    if tree.exists() and not _zardoz_setting(config, "host", ""):
        return tree
    raise click.UsageError(
        "Nothing to read. Name a Confluence space or a markdown tree:\n"
        "    policyforge zardoz discover --space SEC\n"
        "    policyforge zardoz discover --content-dir docs\n"
        "or set `zardoz.content_dir` in config/config.yaml."
    )


def _discover_from_tree(tree: Path, no_llm: bool):
    from policyforge.content.tree import load_content_tree
    from policyforge.llm.boundary import BoundaryViolation, enforce
    from policyforge.zardoz.discover import discover_tree_topics

    say(f"Reading markdown under {tree}")
    documents, problems = load_content_tree(tree)
    if not documents:
        unread = "".join(f"\n  {path}: {why}" for path, why in problems)
        raise click.ClickException(f"No markdown document could be read under {tree}.{unread}")

    provider, llm_config = _discover_provider(no_llm)

    def send_class(doc) -> str | None:
        try:
            return enforce(doc.path, llm_config).content.klass
        except BoundaryViolation:
            return None

    return discover_tree_topics(
        documents, provider=provider, send_class=send_class, unread=problems
    )


@declares(calls_model=False, writes=("output",))
@zardoz_cmd.command("sync")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to read. Defaults to `zardoz.content_dir` in "
    "config.yaml. Needs no credentials.",
)
@click.option(
    "--host",
    default="",
    help="Confluence base URL. Defaults to `zardoz.host` in config.yaml. Omit "
    "to sync from markdown only.",
)
@click.option(
    "--supporting-space",
    default="",
    help="Extra space to pull as unowned supporting context. Defaults to "
    "`zardoz.supporting_space` in config.yaml. Omit for registry pages only.",
)
@click.option(
    "--max-results",
    default=500,
    show_default=True,
    help="Refuse to walk a supporting space larger than this, rather than "
    "silently syncing an arbitrary subset of it.",
)
@click.option(
    "--allow-empty",
    is_flag=True,
    help="Let a sync that resolves nothing clear the existing corpus. Without "
    "this, a run that finds no documents leaves the previous snapshot alone.",
)
@click.option(
    "--adopt-corpus",
    is_flag=True,
    help="Take on a corpus an earlier version wrote at --corpus-dir, which carries no "
    "marker. A sync then removes only what that corpus's manifest lists.",
)
@click.pass_context
def zardoz_sync(
    ctx,
    content_dir: Path | None,
    host: str,
    supporting_space: str,
    max_results: int,
    allow_empty: bool,
    adopt_corpus: bool,
):
    """Build the local snapshot Zardoz answers from.

    Reads a markdown content tree, a Confluence space, or both. Markdown
    needs no credentials at all, so a repo-backed document set can be synced
    and questioned offline. Where both are configured the tree wins: in that
    arrangement the file is the source of truth and the page is a copy of it.

    Documents that know their owner - from the topic registry, or from their
    own frontmatter - are trusted; everything else is supporting context that
    answers may use and will say they used.

    The snapshot lives in a directory this tool owns. A directory that holds
    anything else, or that is or contains the content tree, is refused before
    anything is written.
    """
    from policyforge.zardoz.corpus import (
        CorpusRefused,
        content_tree,
        sync_command,
        sync_corpus,
    )

    topics = ctx.obj["topics"]
    corpus_dir = ctx.obj["corpus_dir"]

    # A registry that doesn't load leaves every file supporting, and the count alone
    # doesn't say why (issue 755). One that isn't there is a tree with no owners yet.
    if ctx.obj["registry_note"] and ctx.obj["topics_path"].exists():
        say(ctx.obj["registry_note"])

    config = load_config_or_empty()

    host = _zardoz_setting(config, "host", host)
    supporting_space = _zardoz_setting(config, "supporting_space", supporting_space)
    resolved_content = content_tree(config, content_dir)
    named = content_dir is not None or bool(_zardoz_setting(config, "content_dir", ""))
    if named:
        # The flag, or `zardoz.content_dir`: used as named, and a missing one
        # is an error below, as it always was.
        content_dir = resolved_content
    elif host:
        # A host alone: the corpus does not widen to whatever markdown a
        # default `docs/` happens to hold (80's ruling on #385). The tree is
        # read only when something names it.
        content_dir = None
    else:
        # No host and nothing named: the one default tree, when it is there.
        content_dir = resolved_content if resolved_content.exists() else None

    if content_dir is None and not host:
        raise click.UsageError(
            f"No content directory at {resolved_content}. Point at a markdown tree, a "
            "Confluence host, or both:\n"
            f"    {sync_command(corpus_dir, 'docs')}\n"
            "or in config/config.yaml:\n"
            "    zardoz:\n"
            "      content_dir: docs\n"
            "      host: https://yourorg.atlassian.net/wiki"
        )
    if content_dir is not None and not content_dir.exists():
        raise click.UsageError(
            f"No content directory at {content_dir}. Create it, point --content-dir "
            "somewhere else, or drop it and sync from Confluence only."
        )
    if host and not topics:
        raise click.UsageError(
            f"No topics loaded from {ctx.obj['topics_path']}, so there are no Confluence "
            "pages to sync. Copy config/topics.example.yaml and declare each topic's "
            "pages under a `confluence:` block, or sync from markdown only."
        )

    what = []
    if content_dir is not None:
        what.append(f"markdown under {content_dir}")
    if host:
        declared = sum(len(topic.confluence_pages()) for topic in topics)
        what.append(f"{declared} declared page(s) from {len(topics)} topic(s)")
        if supporting_space:
            what.append(f"space {supporting_space}")
    say("Syncing " + ", plus ".join(what))

    try:
        report = sync_corpus(
            topics,
            host=host,
            content_dir=content_dir,
            supporting_space=supporting_space,
            corpus_dir=corpus_dir,
            max_results=max_results,
            allow_empty=allow_empty,
            adopt=adopt_corpus,
            config=load_config_or_empty(),
        )
    except CorpusRefused as exc:
        # Said before anything is written, so it is a refusal (953, 642's shape):
        # exit 2 and a column-0 `REFUSED: ` line, where `Error: ` read as a typing mistake.
        raise _Refused(format_refusal(str(exc))) from exc
    say("")
    say(report.format_report())
    if report.refused_empty:
        raise SystemExit(1)
