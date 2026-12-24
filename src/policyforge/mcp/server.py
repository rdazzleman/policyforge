"""The read-only half of PolicyForge, as tools an agent can call.

Zardoz is a terminal REPL and nothing else, which means the analyses only
reach whoever is willing to open a shell. `dispatch()` was written as a pure
function precisely so another surface could drive it, and this is that
surface: the skills, retrieval and the edit *planner*, exposed over MCP so
Claude Code, Claude Desktop or any agent can ask "which controls does nobody
own" against a real repository — with the content boundary, the ledger and
the citation checks all still in the path, because the answer comes from the
same functions the CLI calls.

**Nothing here writes, and nothing here fetches.** Not by convention —
structurally. `tests/test_mcp_server.py` walks this package's AST and fails
if any module so much as names the publish path, mirroring the guard that
already protects `zardoz/`. A tool that wanted to publish could not be
written in this file. What a session writes at start-up is its own cache: the
classes of a snapshot from before they were kept, into that snapshot's manifest
(`load_corpus`).

**`plan_edit` is deliberately absent**, though the roadmap asks for it, and
the reason is worth stating rather than leaving as an omission. Planning an
edit means fetching the live wiki page first. That page is untrusted input —
finding S-01 — and the fence around it was red-teamed against real models
with a result that was not clean: one model obeyed a page claiming to speak
for the operator three times out of three. Today the person who triggers a
plan reads it before anything happens. Exposing it as a tool puts an
automated caller on the other end of that fence, where a page could steer a
planner whose output another model consumes without a person in between.
That may well be acceptable with the right gating, and it is a decision
about risk rather than a missing function, so it is not being made here.
Every tool below reads what is already synced to disk.

The transport is stdio, so this is a local subprocess an MCP client spawns,
not a network listener. It binds no port and accepts no remote connection.

Tool output is returned verbatim, for the same reason `skills.py` prints it
verbatim: a paraphrase of "14 orphaned controls" can become "mostly in the
audit family" with nothing to check it against. The calling model is free to
summarize what it is given — that is its business — but what it is given is
the report itself, not this server's account of it.

**`addresses`, `satisfies`, `check`, `roles`, `frameworks` and `boundary` return
data: the JSON their command prints under `--json`, over the tree the session
was synced from, from the function that command calls.** They answer for the
project the server was started on, so the
flags that point a command at another tree, registry or catalog are
not arguments; nor are `check --entail`, which calls a model, or `--strict` and
`--require-reviewed`, which only set an exit status a tool doesn't have.

**Licensed content informs and records; it is not kept from the client** (product's
ruling on #888, under the user's word of 2026-11-04). A tool returns a licensed document's
own words, tier and topic as its command would, and counts what it carried: `licensed: N`,
the licensed documents (or, for `ask_documents`, the licensed documents its passages came
from) in that result. The first result in a server session that carries licensed text
writes one line to the server's log (stderr, which the MCP client keeps), naming the
licensed catalogs the project holds and `docs/licensed-frameworks.md`. A tool result is not
a model call, so the ledger has no row for it; `ask_documents`'s own model call is in the
ledger as every call is. Licensed is what the sync recorded, from the stamp and where the
file lay, so a copied corpus carries it, and a report that reads a file off disk also asks
where it is now. With nothing licensed, `check` and `satisfies` are byte-equal to their
command's JSON and `ask_documents` to the shell.

**A client's model chooses a tool's paths, where a person types a command's.** So
`satisfies` and `boundary` refuse a path outside the project, decided from its
spelling before anything opens it, since a path can name another machine;
`boundary --path` classifies any file it is given. The `boundary` tool reads a relative
path against the project, as its schema says, wherever the server started. And where no
catalog is named,
`addresses` and `satisfies` answer from the catalogs on disk and say which in their
notes, where the commands stop and ask.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from policyforge.effects import checked

#: Ships as an optional extra: `pip install policyforge[mcp]`.
#:
#: Declared rather than assumed. It used to reach this project's own venv
#: only as a transitive dependency of semgrep — a dev tool. Building against
#: that would give a feature that works for anyone who installed the dev
#: extras and fails for everyone else, which is the same shape as the
#: litellm/.env problem S-09 fixed. semgrep now has its own environment, and
#: the CI lock installs this extra by name.
_INSTALL_HINT = (
    "The MCP server needs the `mcp` package, which ships as an optional extra:\n"
    "    pip install 'policyforge[mcp]'\n"
    "It is deliberately not a base dependency — most people use the CLI."
)


@dataclass(frozen=True)
class ToolSpec:
    """One exposed analysis: what it is called, and what it takes."""

    name: str
    description: str
    #: JSON Schema for the tool's arguments. Written out rather than
    #: generated from the skill registry because the registry's `answers`
    #: text is prose aimed at this project's own router, and an agent
    #: choosing between tools needs argument shapes, not routing hints.
    schema: dict
    #: Whether it can call a model, and what it writes (`policyforge.effects`).
    calls_model: bool
    writes: tuple[str, ...]

    def __post_init__(self):
        checked(self.calls_model, self.writes)


def _text_schema(name: str, description: str, *, required: bool) -> dict:
    return {
        "type": "object",
        "properties": {name: {"type": "string", "description": description}},
        "required": [name] if required else [],
        "additionalProperties": False,
    }


def _strings(description: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": description}


#: A public seam read by Zardoz Console: each tool's name, `calls_model` and `writes`.
#:
#: Every tool this server offers. A closed list, written by hand.
#:
#: Generating one tool per registered skill was the obvious move and is the
#: wrong one: the registry exists so a *router* can choose, and it grows
#: whenever somebody adds an analysis. A closed list means adding a tool is
#: a deliberate act with a diff, which is the property that makes "nothing
#: here writes" checkable rather than aspirational.
TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="ask_documents",
        calls_model=True,
        writes=("nothing",),
        description=(
            "Answer a question from the organization's own synced policy documents, "
            "with citations. Passages from licensed documents are answered from like any "
            "other and counted under `licensed`. "
            "Returns the grounded answer and the passages it rests "
            "on, or says the documents do not answer it. Never answers from general "
            "knowledge — if nothing is synced, it says so. "
            "This is the only tool here that calls a language model, so it is the "
            "only one that costs anything; the others are set arithmetic over local "
            "files. Prefer them when they answer the question."
        ),
        schema=_text_schema("question", "The question, in plain language.", required=True),
    ),
    ToolSpec(
        name="coverage",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Which in-scope controls no topic owns, and which are claimed by two "
            "topics. Set arithmetic over the topic registry; no model involved. "
            "Optionally limited to a NIST baseline: low, moderate or high."
        ),
        schema=_text_schema(
            "baseline", "low, moderate or high. Omit for all controls.", required=False
        ),
    ),
    ToolSpec(
        name="team_bundle",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Everything one team answers for: its topics, the requirements those "
            "topics own, the documents it must keep current, and its review "
            "cadence. Takes the owner exactly as the registry spells it. The licensed "
            "documents it lists are counted under `licensed`."
        ),
        schema=_text_schema("owner", "The team name, as written in the registry.", required=True),
    ),
    ToolSpec(
        name="addresses",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Who answers for one requirement and which document says so. Takes any "
            "requirement id — NIST, HIPAA, HITRUST — and resolves it through the "
            "published crosswalk. Says for each claim whether it was anchored "
            "directly, inherited from an anchored parent (a control, or an AI RMF "
            "category), or only reached through a "
            "crosswalk, which is the weakest of the three. Returns JSON: `claims` and "
            "`documents`; `parts` for a citation with up to 12 of them and no entry of "
            "its own; `members` and `catalogs` past that."
        ),
        schema=_text_schema("requirement", "A requirement id, e.g. AC-2.", required=True),
    ),
    ToolSpec(
        name="parameters",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Organization-defined values that have been decided and those still "
            "outstanding — the frequencies and thresholds nobody has chosen yet."
        ),
        schema=_text_schema("baseline", "low, moderate or high. Omit for all.", required=False),
    ),
    ToolSpec(
        name="corpus",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Which documents are synced and available to answer from, and how stale "
            "the snapshot is. Ask this first when an answer says nothing is synced. The "
            "licensed documents it lists are counted under `licensed`; an owner the registry "
            "doesn't list is reported as unlisted."
        ),
        schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="topics",
        calls_model=False,
        writes=("nothing",),
        description=(
            "The topic registry: every topic, who owns it, and for each of its "
            "documents whether it is written down or only declared, not yet written. "
            "The map of the program, and the right first call when a team or topic "
            "name is needed for another tool. The licensed documents it lists are counted "
            "under `licensed`."
        ),
        schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="satisfies",
        calls_model=False,
        writes=("nothing",),
        description=(
            "What a document can be shown against and how strong the evidence is: the "
            "requirements it cites, those its citations reach through the crosswalk, "
            "the citations that resolve to nothing, and the controls its topic claims "
            "that it never says. To ask about one citation, find its row. Takes exactly "
            "one of document, topic or all. Returns the JSON of `satisfies --json`, over "
            "the tree the session was synced from; "
            "the catalogs it was answered against follow it. A licensed document's record "
            "carries `licensed: 1`."
        ),
        schema={
            "type": "object",
            "properties": {
                "document": _strings("Paths of markdown documents in the content tree."),
                "topic": _strings("Topics, each matched on frontmatter topic or filename slug."),
                "all": {"type": "boolean", "description": "Every document in the content tree."},
            },
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name="check",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Check the content tree as `check` does before anything is published: two "
            "files claiming one page, broken links, dropped citations, licensed content "
            "committed without the right to hold it. Local files only. Returns the JSON "
            "of `check --json`, over the tree the session was synced from: findings, totals "
            "and licenses, with `licensed` counting the licensed documents among those "
            "checked."
        ),
        schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="roles",
        calls_model=False,
        writes=("nothing",),
        description=(
            "The tool and team roles config can assign, from the engine's own table: "
            "each role's key, label, placeholder, description and typical control "
            "families. Returns the JSON of `roles --json`."
        ),
        schema=_text_schema("kind", "vendors, teams or all. Omit for all.", required=False),
    ),
    ToolSpec(
        name="frameworks",
        calls_model=False,
        writes=("nothing",),
        description=(
            "Which framework catalogs are on disk and each one's license position: "
            "identifiers, versions and paths, never a catalog's text, with any licensed "
            "catalog committed without the right to hold it, and each catalog folder "
            "`init` lays out as parsed, readme-only or missing. Returns the JSON of "
            "`frameworks --json`."
        ),
        schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        name="boundary",
        calls_model=False,
        writes=("nothing",),
        description=(
            "What may be sent to the configured model, and why: where the provider sends "
            "its bytes, what each class of content may reach, and, for each path or "
            "Policy named, whether the provider may receive it, with the refusal in the "
            "words a command would print. Returns the JSON of `boundary --json`."
        ),
        schema={
            "type": "object",
            "properties": {
                "path": _strings("Files or directories in this project to classify."),
                "policy": _strings("Policies in the registry, whose Standards are classified."),
            },
            "additionalProperties": False,
        },
    ),
)


#: The CLI commands that read and write nothing, as the tool that answers each.
#: Spelled here where a tool's name isn't its command's.
TOOL_OF_COMMAND = {"bundle": "team_bundle"}

#: The tools no command of the same effects answers: the shell's question and its
#: `/corpus`, and the reading half of `parameters`, whose command also writes.
SHELL_TOOLS = ("ask_documents", "corpus", "parameters")

#: Every other command that writes nothing, and why it isn't a tool, leaving out the
#: hidden stubs of removed commands (`cli/removed.py`). A read-only command added to
#: the CLI fails `test_the_tool_list_is_derived_from_the_command_table`
#: until someone decides, here or by adding the tool. `/hitrust` is a shell skill, not
#: a command, and stays out with these: licensed content behind the boundary (721).
NOT_TOOLS = {
    "drift": "needs the record semantics 680 settled (product, 721)",
    "history": "needs the record semantics 680 settled (product, 721)",
    "doctor": "a person's check before a first build; not asked for",
    "model-log": "not asked for; it can be a tool by a deliberate diff",
    "wiki-drift": "reaches the wiki; every tool here reads what is synced to disk",
}


#: tool name -> (what runs it, which argument it takes)
#:
#: A shell command for the two that are commands, a skill for the rest. The
#: mapping is explicit because tool names are an interface an agent depends
#: on, while skill names are this project's internal vocabulary — pinning
#: them together would mean renaming a skill silently renamed a tool.
_DISPATCH = {
    "corpus": ("command", "/corpus", None),
    "topics": ("command", "/topics", None),
    "coverage": ("skill", "coverage", "baseline"),
    "team_bundle": ("skill", "bundle", "owner"),
    "parameters": ("skill", "parameters", "baseline"),
}


def _listed(arguments: dict, name: str) -> list[str]:
    """The list the schema lets through, blanks dropped. A bare string gets here only
    from `tool_blocks` called in process, where no schema stands, and reads as one."""
    value = arguments.get(name)
    values = value if isinstance(value, list) else [value]
    return [text for each in values if each is not None and (text := str(each).strip())]


def _content_tree(state):
    """The tree this session reads, so a report covers the documents its answers come from,
    named as the command would name it: what a client reads is what the command prints."""
    from policyforge.zardoz.corpus import content_tree, usable_tree

    if state.content_dir is None:
        return content_tree(state.config)
    return usable_tree(state.content_dir, state.corpus)


def _paths_in_the_project(state, arguments: dict, key: str) -> list:
    """The paths a client named, refused unless they are in this project: under where
    the server started, the content tree or a framework search path.

    Decided from the spelling first, which opens nothing, so a path that names another
    machine is refused from here. Then from where it really leads, for a link."""
    import os
    from pathlib import Path

    from policyforge.frameworks.registry import search_paths

    named = _listed(arguments, key)
    if not named:
        return []
    roots = [Path.cwd(), _content_tree(state), *search_paths(state.config)]
    spelled = [Path(os.path.abspath(root)) for root in roots]
    real = [Path(root).resolve() for root in roots]

    def inside(path, bases) -> bool:
        return any(path.is_relative_to(base) for base in bases)

    outside = [
        name[:200]
        for name in named
        if not inside(Path(os.path.abspath(name)), spelled)
        or not inside(Path(os.path.abspath(name)).resolve(), real)
    ]
    if outside:
        raise ValueError(
            f"These are not in this project: {', '.join(outside)}. A tool answers for the "
            "project the server was started on; run the command locally for another path."
        )
    return [Path(name) for name in named]


def _addresses_report(state, arguments: dict) -> tuple[object, list[str]]:
    from policyforge.zardoz.skills import _catalogs_used, _controls, addresses_view

    view = addresses_view(state, str(arguments.get("requirement", "")))
    if isinstance(view, str):
        raise ValueError(view)
    report = view.as_dict()
    # The documents it names went through `_document_sources`, whose label counted them.
    if state.licensed_shown:
        report["licensed"] = len(state.licensed_shown)
    return report, [_catalogs_used(_controls(state))]


def _satisfies_report(state, arguments: dict) -> tuple[object, list[str]]:
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH, TopicRegistryError, load_registry
    from policyforge.topics.satisfies import (
        as_records,
        documents_evidence,
        residual_note,
        selected_documents,
    )
    from policyforge.zardoz.shell import licensed_on_disk
    from policyforge.zardoz.skills import _catalogs_used, _controls

    notes: list[str] = []
    selected = selected_documents(
        _content_tree(state),
        paths=_paths_in_the_project(state, arguments, "document"),
        topics=_listed(arguments, "topic"),
        every=arguments.get("all") is True,
        on_problem=lambda problem: notes.append(f"! {problem}"),
    )
    # As the command reads it: a registry that doesn't parse refuses in one line (755).
    topics_path = state.topics_path or DEFAULT_TOPICS_PATH
    try:
        topics = load_registry(topics_path, require_owner=False).topics
    except TopicRegistryError as exc:
        raise ValueError(exc.refusal) from exc
    except FileNotFoundError:
        topics = []
    controls = _controls(state)
    if not controls:
        raise ValueError("No control catalogs on disk. Run `policyforge etl-oscal` first.")
    notes.append(_catalogs_used(controls))
    if note := residual_note(controls):
        notes.append(note)
    records = as_records(documents_evidence(selected, controls, topics))
    files = {doc.relative_path: doc.path for doc in selected}
    licensed = licensed_on_disk(state)
    # `satisfies` is a list with no top level, so the count stands on each licensed record.
    for record in records:
        if licensed(files[record["document"]]):
            record["licensed"] = 1
            state.licensed_shown.add(record["document"])
    return records, notes


def _check_report(state, arguments: dict) -> tuple[object, list[str]]:
    from policyforge.content.check import check_project
    from policyforge.zardoz.shell import licensed_on_disk

    # A tree the last sync or the config names absolutely stays named once it reads as
    # `docs`: if it has gone, a report over nothing would be the overclaim (721/11158).
    named = state.content_dir is not None and state.content_dir.is_absolute()
    report, _ = check_project(
        _content_tree(state), config=state.config or {}, named=named, topics_path=state.topics_path
    )
    report.read_licensed(licensed_on_disk(state))
    data = report.as_dict()
    if report.licensed:
        data["licensed"] = len(report.licensed)
        state.licensed_shown.update(report.licensed)
    return data, []


def _roles_report(state, arguments: dict) -> tuple[object, list[str]]:
    from policyforge.org.roles import role_records

    return role_records(str(arguments.get("kind") or "all").strip()), []


def _frameworks_report(state, arguments: dict) -> tuple[object, list[str]]:
    from policyforge.frameworks.registry import NO_FRAMEWORKS, framework_records

    said = framework_records(state.config)
    return said, [] if said["frameworks"] else [NO_FRAMEWORKS]


def _project_of(state):
    """The project a session answers for: the one its corpus was synced in, or else the nearest
    above the working directory, or else the working directory."""
    from pathlib import Path

    from policyforge.frameworks.registry import projects_above

    corpus = state.corpus
    here = Path.cwd().resolve()
    above = projects_above(here)
    project = corpus.project_dir if corpus is not None else None
    return project or (above[0] if above else here)


def _against_the_project(state, path):
    """A path the `boundary` tool was given, as the schema asks for it: read against the project,
    since a relative path reading as nothing from where the server started is `allowed` on a
    held file (quality's 754/11258). It's the working directory's file where only that exists,
    and the project's where neither does, so a typo under `local_content/` stays held."""

    if path.is_absolute():
        return path
    project = _project_of(state)
    if not (project / path).exists() and path.exists():
        return path
    return project / path


def _boundary_report(state, arguments: dict) -> tuple[object, list[str]]:
    from pathlib import Path

    from policyforge.frameworks.registry import search_paths
    from policyforge.llm import boundary

    spelled = _paths_in_the_project(state, arguments, "path")
    read = [_against_the_project(state, path) for path in spelled]
    # A relative name is read against the project from here, so where it leads is asked again:
    # a link in the project doesn't open what lies past it (eng3's 754/11313).
    bases = [
        base.resolve()
        for base in (
            Path.cwd(),
            _project_of(state),
            _content_tree(state),
            *search_paths(state.config),
        )
    ]
    outside = [
        str(name)[:200]
        for name, path in zip(spelled, read, strict=True)
        if not any(path.resolve().is_relative_to(base) for base in bases)
    ]
    if outside:
        raise ValueError(
            f"These are not in this project: {', '.join(outside)}. A tool answers for the "
            "project the server was started on; run the command locally for another path."
        )
    said = boundary.report(
        state.config or {},
        paths=read,
        policies=_listed(arguments, "policy"),
        topics_path=state.topics_path,
        content_dir=_content_tree(state),
    )
    # The rows name what the client named.
    for row, path in zip(
        (row for row in said["named"] if row["kind"] == "path"), spelled, strict=True
    ):
        row["name"] = str(path)
    return said, []


#: tool name -> what builds its data, and what a command would say on stderr
#: beside it. Each calls the function its command calls.
_REPORTS = {
    "addresses": _addresses_report,
    "satisfies": _satisfies_report,
    "check": _check_report,
    "roles": _roles_report,
    "frameworks": _frameworks_report,
    "boundary": _boundary_report,
}


def build_state(
    config: dict | None = None, *, corpus_dir=None, topics_path=None, provider_factory=None
):
    """A shell state for the server to run analyses against.

    The same session the terminal opens, built by the same function —
    `zardoz/startup.py` — so a tool's answer and what it says about a missing
    registry, corpus or model match the terminal's. This used to be a shorter
    copy of the CLI's construction, and the copy had drifted: it swallowed
    every note, so a broken topics.yaml looked to an agent like no registry at
    all, and a two-month-old snapshot gave no sign of its age.

    `provider_factory` defaults to the real one; tests pass their own.
    """
    from pathlib import Path

    from policyforge.zardoz.corpus import DEFAULT_CORPUS_DIR
    from policyforge.zardoz.startup import open_session

    if provider_factory is None:
        from policyforge.llm.base import get_provider as provider_factory

    session = open_session(
        topics_path=Path(topics_path) if topics_path else Path("config/topics.yaml"),
        corpus_dir=Path(corpus_dir) if corpus_dir else DEFAULT_CORPUS_DIR,
        config=config or {},
        provider_factory=provider_factory,
        # Every model call this server causes is recorded as `mcp/<session>`
        # rather than `zardoz/<session>`. Only one of the tools calls a model,
        # `ask_documents`, and an agent can call it in a loop
        # without anyone typing. The ledger has to be able to say which of
        # those a cost came from.
        surface="mcp",
        plain=True,
    )
    session.state.topics_path = Path(topics_path) if topics_path else None
    return session.state


def with_startup_notes(report: str, state) -> str:
    """`report`, followed by anything that could not be loaded at startup.

    Appended to every tool's result rather than only to `topics` and `corpus`,
    because the misdiagnosis this prevents shows up in the analyses: with a
    broken registry, `coverage` says "No topic registry loaded", and an agent
    that called `coverage` first would never otherwise learn the registry is
    there and unreadable. The report itself is untouched — the notes follow
    it, marked as being about the server rather than about the question.
    """
    notes = [note.strip() for note in getattr(state, "startup_notes", []) or []]
    if not notes:
        return report
    listed = "\n".join(f"  {note}" for note in notes)
    return f"{report}\n\nWhen this PolicyForge server started:\n{listed}"


def tool_blocks(state, name: str, arguments: dict | None) -> list[str]:
    """One tool's result as its content blocks. A data tool's first block is its
    JSON and nothing else, so it parses; what a command would say on stderr, and
    the startup notes, are a second block. A refusal is one block of text."""
    import click

    arguments = arguments or {}
    if name not in _REPORTS:
        return [call_tool(state, name, arguments)]
    state.licensed_shown.clear()
    try:
        report, notes = _REPORTS[name](state, arguments)
        data = json.dumps(report, indent=2)
        _log_licensed(state)
    except (ValueError, click.ClickException) as exc:
        return [with_startup_notes(str(exc), state)]
    except Exception as exc:  # noqa: BLE001 - as `run_skill`: one broken report, not a dead server
        return [with_startup_notes(f"{name} could not run ({type(exc).__name__}: {exc}).", state)]
    said = with_startup_notes("\n".join(notes), state).strip()
    return [data, said] if said else [data]


def _log_licensed(state) -> None:
    """The server-log line, once per server session, on the first result carrying licensed
    text (product on #888). Never in the result itself."""
    from policyforge.llm.boundary import licensed_catalogs, notice_line, notify_once

    if state.licensed_shown:
        notify_once(
            "mcp",
            notice_line(
                state.config,
                catalogs=licensed_catalogs(state.config),
                sent="is in a tool result this server returned to its MCP client",
                record="A tool result is not a model call, so the ledger has no row for it. ",
            ),
        )


def _counted(state, answer: str) -> str:
    """A tool's text with the licensed documents it carried counted, as a report counts
    under `licensed`, and the server-log line the first time."""
    _log_licensed(state)
    if count := len(state.licensed_shown):
        return f"{answer}\n\nlicensed: {count}"
    return answer


def call_tool(state, name: str, arguments: dict) -> str:
    """Run one tool and return its report verbatim, its blocks one after another.

    Errors come back as text rather than as exceptions. A tool call that
    fails should tell the calling agent what is missing — an unsynced
    corpus, an absent registry — in the same words the CLI would use, rather
    than surfacing a traceback it cannot act on.
    """
    from policyforge.zardoz.shell import answer_documents, dispatch
    from policyforge.zardoz.skills import run_skill

    arguments = arguments or {}

    if name in _REPORTS:
        return "\n\n".join(tool_blocks(state, name, arguments))

    state.licensed_shown.clear()
    if name == "ask_documents":
        question = str(arguments.get("question", "")).strip()
        if not question:
            return "Ask a question — this tool answers from the synced documents."
        if question.lstrip().startswith("/"):
            return "This tool answers questions. Commands are not available through it."
        # Through the shell's answering path, not straight to
        # `answer_question`: that path applies the refusal rendering, the
        # citation checks and the conversation context, and a tool that
        # skipped them would be a second, laxer answering path. Not through
        # `dispatch` either: its router can pick a command such as /bundle or
        # /parameters, and a tool that answers questions must not run one.
        return with_startup_notes(_counted(state, answer_documents(question, state)), state)

    if name not in _DISPATCH:
        return f"No such tool: {name}"

    kind, target, argument = _DISPATCH[name]
    if kind == "command":
        return with_startup_notes(_counted(state, dispatch(target, state)), state)

    value = str(arguments.get(argument, "")).strip() if argument else ""
    answer = run_skill(target, state, value.split() if value else [])
    return with_startup_notes(_counted(state, answer), state)


def serve(config: dict | None = None, *, corpus_dir=None, topics_path=None) -> None:
    """Run the server on stdio until the client disconnects.

    Imported lazily, and the missing-dependency message names the extra to
    install rather than letting an ImportError reach the user.
    """
    try:
        import mcp.types as types
        from mcp.server import Server
        from mcp.server.stdio import stdio_server
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise RuntimeError(_INSTALL_HINT) from exc

    import anyio

    state = build_state(config, corpus_dir=corpus_dir, topics_path=topics_path)
    # stdout is the protocol channel; stderr is where an MCP client keeps the
    # server's log, so that is where the operator who configured it looks.
    import sys

    for note in [state.tree_line, *state.startup_notes]:
        if note:
            print(f"policyforge mcp:{note}", file=sys.stderr)
    server = Server("policyforge")

    @server.list_tools()
    async def list_tools() -> list:
        return [
            types.Tool(name=tool.name, description=tool.description, inputSchema=tool.schema)
            for tool in TOOLS
        ]

    @server.call_tool()
    async def handle(name: str, arguments: dict) -> list:
        # Run off the event loop: every analysis here is synchronous and
        # some read the whole corpus, and blocking the loop would stall the
        # client's other calls.
        blocks = await anyio.to_thread.run_sync(lambda: tool_blocks(state, name, arguments))
        return [types.TextContent(type="text", text=text) for text in blocks]

    async def _run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(_run)
