"""The Zardoz read-eval-print loop.

The loop itself is deliberately thin. Everything that decides *what to say*
lives in `dispatch()`, which is a pure function: line in, text out, with the
only side effect being flags it sets on the `ShellState` it is handed. That
split is what makes a conversational program testable — a test can drive a
hundred turns through `dispatch()` without a terminal, a subprocess, or a
fake stdin, and `run_shell()` stays small enough to read in one screen and
verify by eye.

The same split is what keeps retrieval and answering honest. Each is a
separate module returning a value this one only formats, so "did it find the
right section?" and "did it answer well from that section?" stay separately
testable rather than collapsing into one prompt nobody can debug.

Answering needs a model; retrieval does not. Running without one is
therefore supported rather than degraded: questions return the passages
themselves, which is the same evidence an answer would be built from, and an
API key is not the price of searching your own documents.

This module never imports the Confluence publish path. A change to a page
is made with `policyforge edit-topic`, run by a person, and goes through
that command's own gates: dry run by default, macro refusal, citation
checks, explicit confirmation. Asked to change a document, the shell prints
that command and runs nothing (`routing.drafted_change`). Keeping `update_page_body` out of
this module's import graph makes that a structural property rather than a
rule someone has to remember.
"""

from __future__ import annotations

import contextlib
import json
import textwrap
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from policyforge.topics.registry import Topic

from .art import voice
from .budgets import REWRITE_SECONDS
from .conversation import Conversation, Turn, looks_like_a_follow_up, resolve_question
from .corpus import (
    DEFAULT_CORPUS_DIR,
    Corpus,
    after_sync,
    load_corpus,
    named_locations,
    no_corpus_remedy,
    session_tree,
    shown_sync,
    tree_in_use,
)
from .skills import skill_fields

PROMPT = "zardoz> "

#: How many documents of one kind `/corpus` lists before summarizing the
#: rest. A twenty-topic registry publishes sixty pages, and a command whose
#: job is to orient you should not be the thing that scrolls the terminal.
_LIST_LIMIT = 15


@dataclass
class ShellState:
    """Everything one session knows.

    Held in one object rather than in closures so that a test can construct
    a session, drive turns through `dispatch()`, and then assert on what
    changed.
    """

    topics: list[Topic] = field(default_factory=list)
    #: The registry the server was told to read with `mcp --topics`, None for
    #: the default. `check` and `boundary --policy` read more of it than `topics`.
    topics_path: Path | None = None
    plain: bool = False
    running: bool = True
    #: The synced document snapshot, or None when `zardoz sync` has not been
    #: run. Absent is a first-class state rather than an empty corpus: the
    #: two need different answers, since "nothing is synced" and "the
    #: documents do not mention that" are different facts about the world.
    corpus: Corpus | None = None
    #: Where the snapshot lives, so `/reload` can pick up a re-sync without
    #: the session having to end.
    corpus_dir: Path = DEFAULT_CORPUS_DIR
    #: Built on the first question rather than at launch, so opening the
    #: shell to run `/topics` doesn't pay for indexing a corpus nobody is
    #: about to search. Cleared whenever the corpus is replaced.
    _index: object | None = field(default=None, repr=False)
    #: The LLM that writes answers, or None when none is configured. Absent
    #: is a supported way to run: retrieval is offline, so the shell still
    #: finds and shows the passages, and the reader draws the conclusion.
    #: An API key should not be the price of searching your own documents.
    provider: object | None = field(default=None, repr=False)
    #: Why there is no provider, if there isn't one — shown once, when it
    #: first matters, rather than as a launch-time complaint.
    provider_note: str = ""
    #: The second model that judges whether a cited passage supports the
    #: claim made from it, or None when `entail.answering` is off — which is
    #: the default, because it costs a model call per cited sentence.
    entailer: object | None = field(default=None, repr=False)
    #: The session's one spend total under `budget.max_usd`, which every
    #: provider here draws on: the answerer and the judge each kept their
    #: own, so a session could spend the ceiling twice (1d, PR 408).
    spend: dict = field(default_factory=lambda: _new_spend(), repr=False)
    #: Left-out documents this session has already named, so the note about
    #: them appears once (issue 712). By id, so a re-sync's new one is named.
    excluded_noted: set = field(default_factory=set, repr=False)
    #: The last answer, so `/sources` can show what it was drawn from in
    #: full rather than in the excerpts that fit beside the prose.
    last_answer: object | None = field(default=None, repr=False)
    #: The licensed documents the last result showed or answered from, by id or path, for
    #: the MCP server's `licensed: N` (product on #888). The server clears it per tool call.
    licensed_shown: set = field(default_factory=set, repr=False)
    #: What the last line was, as the branch that answered it named it (652).
    #: `json_turn` reads it; the printed text is never parsed for it.
    turn: TurnShape | None = field(default=None, repr=False)
    #: A long report behind the summary just printed, for the word `full` on
    #: the next line (716). Any other question or command drops it; a blank line
    #: is neither.
    held_detail: str = field(default="", repr=False)
    #: Where a turn's stage lines go, for somebody watching a turn take a
    #: minute (716). None prints nothing: an agent's tool call has no one
    #: watching, and `dispatch` stays testable as line in, text out.
    progress: Callable[[str], None] | None = field(default=None, repr=False)
    #: The turns so far, so a follow-up can be resolved against them.
    #: "who owns that?" is only answerable in the light of what was asked
    #: before it, and that context lives here rather than in the model.
    conversation: Conversation = field(default_factory=Conversation)
    #: One id per session, so the ledger can gather a session's turns and a
    #: challenged answer can be traced to the question that produced it.
    session_id: str = field(default_factory=lambda: _new_session_id())
    #: Which surface drove the turn. "zardoz" is a person at a terminal;
    #: "mcp" is another agent calling a tool.
    #:
    #: A-09 put questions in the ledger so a challenged answer could be
    #: traced to the question that produced it. Once an MCP client can call
    #: `ask_documents`, "a person asked this" stops being implied — an agent
    #: can ask a hundred times in a loop, each one a billed model call that
    #: nobody typed. Recording the surface is what keeps "who asked" an
    #: answerable question, and it is the field that makes an unexpected
    #: line on a bill attributable to a tool rather than to a colleague.
    surface: str = "zardoz"
    #: What could not be loaded when this session opened, worded as the
    #: terminal prints it under its banner. The shell has already shown these
    #: by the time it reads a line; a surface with no banner — the MCP server —
    #: reports them itself, so an agent is told why an answer is empty rather
    #: than left to guess. See zardoz/startup.py.
    startup_notes: list[str] = field(default_factory=list)

    # Everything below is what the analyses need. Half the questions people
    # have about a compliance program are not answerable from any
    # document — which controls nobody owns, what the catalog changed — and
    # those fall out of the registry, the catalogs and the ledger instead.
    config: dict = field(default_factory=dict)
    #: Control catalogs. Empty means "whatever the framework registry finds
    #: on disk", so opening the shell needs no --controls.
    controls_paths: tuple[Path, ...] = ()
    parameters_path: Path = Path("config/parameters.yaml")
    history_dir: Path = Path("output/.history")
    content_dir: Path | None = None

    @property
    def voice(self) -> dict[str, str]:
        return voice(plain=self.plain)

    @property
    def corpus_loaded(self) -> bool:
        return self.corpus is not None and len(self.corpus) > 0

    @property
    def tree_line(self) -> str:
        """The line a session opens with about its tree; "" when it has none.

        Not one of `startup_notes`: those say what was wrong, and an MCP client
        gets them after every result. This is said once, wherever the session
        opens: under the terminal's banner, and in an MCP server's log.
        """
        in_use = tree_in_use(self.config, self.corpus)
        return f"  (content tree: {in_use})" if in_use else ""

    @property
    def index(self):
        """The retrieval index over the current corpus."""
        from .retrieve import build_index

        if self._index is None and self.corpus is not None:
            self._index = build_index(self.corpus)
        return self._index

    def set_corpus(self, corpus: Corpus | None) -> None:
        """Swap in a corpus, drop the index built over the old one, and read
        the tree the new one was synced from.

        One method rather than two assignments at each call site: an index
        that outlived its corpus would answer from documents that are no
        longer there, which is the one failure a re-sync is supposed to fix.
        A tree that outlived it would check documents the answers no longer
        come from (715).
        """
        self.corpus = corpus
        self._index = None
        self.content_dir = session_tree(self.config, corpus)

    def hold(self, detail: str) -> None:
        """Keep a report for the word `full`. A turn that ran two analyses holds
        both, as it printed two summaries."""
        self.held_detail = f"{self.held_detail}\n\n{detail}" if self.held_detail else detail


@dataclass
class Command:
    summary: str
    handler: Callable[[list[str], ShellState], str]
    aliases: tuple[str, ...] = ()


def _cmd_help(args: list[str], state: ShellState) -> str:
    """Rendered from the command table rather than written out, so it cannot
    drift out of date as commands are added."""
    width = max(len(name) for name in COMMANDS)
    lines = [state.voice["help_header"], ""]
    for name, command in COMMANDS.items():
        aliases = ", ".join("/" + alias for alias in command.aliases)
        alias_note = f"  (also {aliases})" if aliases else ""
        lines.append(f"  /{name.ljust(width)}  {command.summary}{alias_note}")
    lines += [
        "",
        "  /check and /satisfies print a summary of a long report: add --full, or type "
        "full next, for every line.",
        "  help, ?, exit, quit and q work without the / when they are the whole line.",
        "  Anything else that does not start with / is treated as a question.",
    ]
    return "\n".join(lines)


def _cmd_quit(args: list[str], state: ShellState) -> str:
    state.running = False
    return state.voice["goodbye"]


def _cmd_topics(args: list[str], state: ShellState) -> str:
    """List the registry, saying which of each topic's documents are written.

    A topic with no `confluence:` block and nothing in the content tree is
    invisible to everything Zardoz does, so it is worth showing that gap
    here rather than letting it look like a retrieval failure later. A
    declared page is not a written one (605): each tier says which it is.
    """
    from policyforge.topics.bundles import topics_view

    from .skills import _document_sources

    # The session's tree is None when none was named and `docs/` is absent.
    return topics_view(state.topics, _document_sources(state)).render()


def _cmd_corpus(args: list[str], state: ShellState) -> str:
    """Show what is synced, split by confidence.

    Worth its own command because the commonest cause of a disappointing
    answer is not the model but the corpus: a page that never synced cannot
    be quoted, and the difference is invisible from the answer alone.
    """
    if state.corpus is None:
        return f"No corpus synced. {no_corpus_remedy(state.surface, state.corpus_dir)}"

    corpus = state.corpus
    lines = [
        f"{len(corpus)} document(s), synced {corpus.synced_at or 'at an unknown time'}",
        f"  {len(corpus.trusted)} trusted    — owner known, from the registry or frontmatter",
        f"  {len(corpus.supporting)} supporting — real content nobody has claimed",
        f"  {len(corpus.from_markdown)} from markdown, {len(corpus.from_confluence)} from "
        "Confluence",
    ]
    if corpus.is_stale:
        age = corpus.age_days or 0
        lines += [
            "",
            f"  This snapshot is {age:.0f} days old. Anything published or edited since "
            f"then is invisible here — {corpus.resync(state.corpus_dir)}, "
            f"{after_sync(state.surface)}.",
        ]
    lines += _tree_lines(state)

    lines.append("")
    owners = _registry_owners(state) if state.surface == "mcp" else set()
    for doc in corpus.trusted[:_LIST_LIMIT]:
        lines.append(_trusted_row(doc, state, owners))
        _note_licensed(state, doc)
    if len(corpus.trusted) > _LIST_LIMIT:
        lines.append(f"  ... and {len(corpus.trusted) - _LIST_LIMIT} more")

    if corpus.supporting:
        lines.append("")
        for doc in corpus.supporting[:_LIST_LIMIT]:
            lines.append(f"  [supporting] {doc.title}  {doc.location or doc.space}")
            _note_licensed(state, doc)
        if len(corpus.supporting) > _LIST_LIMIT:
            lines.append(f"  ... and {len(corpus.supporting) - _LIST_LIMIT} more")

    brittle = [doc for doc in corpus.documents if not doc.is_editable]
    if brittle:
        lines += [
            "",
            f"  {len(brittle)} page(s) can be read but not safely edited (Confluence "
            "macros that would not survive a round trip).",
        ]
    return "\n".join(lines)


def _registry_owners(state: ShellState) -> set[str]:
    """Every owner the registry lists, a topic's and a Policy's accountable executive, folded.
    Empty with no registry, where there's nothing to resolve an owner against."""
    from policyforge.topics.registry import (
        DEFAULT_TOPICS_PATH,
        TopicRegistryError,
        load_registry,
    )

    owners = [topic.owner for topic in state.topics or ()]
    # What the session loaded is what it can resolve against, if this can't be read.
    with contextlib.suppress(OSError, TopicRegistryError):
        registry = load_registry(state.topics_path or DEFAULT_TOPICS_PATH)
        owners += [policy.owner for policy in registry.policies]
    return {owner.strip().casefold() for owner in owners if owner}


def _trusted_row(doc, state: ShellState, owners: set[str]) -> str:
    """One trusted document, its tier and topic as it holds them, licensed or not (product
    on #888). Over the MCP server, an owner `owners` doesn't hold is said to be unlisted."""
    tier, topic, said = doc.tier or "?", doc.topic, []
    if owners and doc.owner.strip().casefold() not in owners:
        said.append("the registry doesn't list this owner")
    row = f"  [{tier}] {doc.title}  ({topic} / {doc.owner})  {doc.location or doc.space}"
    return f"{row}  ({'; '.join(said)})" if said else row


def _tree_lines(state: ShellState) -> list[str]:
    """The tree against the record, for a command that shows the corpus."""
    note = state.corpus.tree_note(corpus_dir=state.corpus_dir, surface=state.surface)
    return ["", f"  {note[0].upper()}{note[1:]}."] if note else []


def _same_tree(one: Path | None, other: Path | None) -> bool:
    """Whether two trees are one directory: a config's relative path and the
    record's absolute one are, and reloading from one to the other moves nothing."""
    if one is None or other is None:
        return one is other
    return one.resolve() == other.resolve()


def _cmd_reload(args: list[str], state: ShellState) -> str:
    """Re-read the snapshot from disk without ending the session.

    The loop this exists for is the one a repo-backed setup makes normal:
    ask a question, notice the document is wrong, edit the markdown, ask
    again. Before this, "ask again" meant quitting the shell, and a tool you
    have to restart to see your own change is one people stop using.
    """
    tree_before = state.content_dir
    try:
        state.set_corpus(
            load_corpus(
                state.corpus_dir, surface=state.surface, config=state.config, write_back=True
            )
        )
    except FileNotFoundError:
        return (
            f"Still nothing synced at {state.corpus_dir}. Run `{shown_sync(state.corpus_dir)}` "
            "in another terminal, then /reload."
        )
    except ValueError as exc:
        return str(exc)

    corpus = state.corpus
    local = len(corpus.from_markdown)
    in_use = tree_in_use(state.config, corpus)
    moved = (
        []
        if _same_tree(state.content_dir, tree_before)
        else [f"Content tree now: {in_use}." if in_use else "No content tree now."]
    )
    # /reload reads the snapshot, not the tree: an edit it can't see is said
    # here, where someone who just edited a document is looking for it.
    return "\n".join(
        [
            f"Reloaded {len(corpus)} document(s) — {local} from markdown, "
            f"{len(corpus) - local} from Confluence, synced "
            f"{corpus.synced_at or 'at an unknown time'}.",
            *moved,
            *_tree_lines(state),
        ]
    )


def _cmd_sources(args: list[str], state: ShellState) -> str:
    """Show, in full, what the last answer was drawn from.

    The answer lists its sources by title and section; this is the text
    itself. Checking a compliance answer means reading the requirement it
    came from, and making that a separate command keeps the answer short
    without putting the evidence out of reach.
    """
    answer = state.last_answer
    if answer is None or not getattr(answer, "passages", None):
        return "No sources yet — ask a question first."

    lines = []
    for number, passage in enumerate(answer.passages, start=1):
        marker = "  " if not answer.cited or number in answer.cited else " (uncited)"
        lines.append(f"[{number}]{marker} {passage.citation}")
        if passage.changed_since_sync:
            lines.append(_CHANGED_SINCE_SYNC)
        if passage.matched_expansions:
            guessed = ", ".join(passage.matched_expansions[:4])
            lines.append(f"   [via {guessed} (guessed)]")
        lines.append(_indent(" ".join(passage.chunk.text.split())))
        lines.append("")
    return "\n".join(lines).rstrip()


#: How many passages one question returns. Enough to cover a requirement
#: that is split across a Standard and its Procedure, few enough to read.
_PASSAGE_LIMIT = 4

#: How many passages a question may send once a local model's expansion has
#: widened the search: both lists' top `_PASSAGE_LIMIT` fit, with room for what
#: both lists hold further down. Measured over 92 questions on two document sets
#: with stored expansions (issue 725): of 30 misses, replacing the list lifted 16,
#: and this merge lifts 12 at 6, 17 at 8, 20 at 9 and 22 at 10. A hosted model's
#: thin result stays at `_PASSAGE_LIMIT`, so its answer costs what it did.
_MERGED_LIMIT = 10

#: Beside a passage whose document no longer reads as the sync read it.
_CHANGED_SINCE_SYNC = "   (document changed since sync)"

#: A result at or below this is thin enough to be worth a second look
#: with guessed vocabulary. One passage is the shape that hides a
#: contradiction: the document that disagrees is simply not there, and
#: nothing in the answer can say so.
_THIN_RESULT = 1

#: ...and only while that result is at most this fraction of the corpus,
#: written as its reciprocal. A quarter: enough that there is plainly more
#: to look at, and not so lax that a small document set expands on every
#: question it answers perfectly well.
_THIN_SHARE = 4

#: Characters of a passage shown inline. The whole chunk is available to
#: whatever asks the index directly; this is what fits in a terminal without
#: burying the next result.
_EXCERPT_CHARS = 400


def _cmd_forget(args: list[str], state: ShellState) -> str:
    """Drop the conversation so the next question stands on its own.

    Follow-up resolution is a guess about intent, and a chain of them can
    drift: three turns after "access review" the subject has quietly become
    something adjacent, and every later question inherits it. Starting a new
    subject is the common case where that matters, and it is cheaper to
    offer a reset than to make the resolver clever enough not to need one.
    """
    count = len(state.conversation)
    state.conversation.clear()
    if not count:
        return "Nothing to forget — no questions asked yet."
    return f"Forgotten {count} turn(s). The next question will be read on its own."


def _cmd_ask(args: list[str], state: ShellState) -> str:
    """What `/ask` with no question hears; `_dispatch` takes the rest as a turn."""
    return (
        "Usage: /ask <question>. It answers from the documents and never runs an analysis, "
        "so the router can't send the question elsewhere."
    )


COMMANDS: dict[str, Command] = {
    "help": Command("Show the available commands.", _cmd_help, aliases=("?",)),
    "ask": Command("Answer a question from the documents, never by an analysis.", _cmd_ask),
    "topics": Command("List the topic registry and who owns each topic.", _cmd_topics),
    "corpus": Command("Show which documents are synced and available.", _cmd_corpus),
    "sources": Command("Show the last answer's passages in full.", _cmd_sources),
    "forget": Command("Drop the conversation; ask the next question fresh.", _cmd_forget),
    "reload": Command("Re-read the snapshot from disk after a re-sync.", _cmd_reload),
    "quit": Command("Leave the shell.", _cmd_quit, aliases=("exit", "q")),
}


def _skill_command(name: str):
    """Wrap one analysis as a shell command.

    Generated from the registry rather than written out, so adding a skill
    adds its command, its help entry and its routing target at once and they
    cannot drift apart.
    """

    def handler(args: list[str], state: ShellState) -> str:
        from .skills import run_skill

        return run_skill(name, state, args)

    return handler


for _name, _summary in skill_fields():
    COMMANDS[_name] = Command(_summary, _skill_command(_name))


#: Flattened alias -> canonical name, built once from the table above.
_ALIASES = {alias: name for name, cmd in COMMANDS.items() for alias in cmd.aliases}

#: A whole line that is one of these is the command with its slash left off (issue 714).
#: Only these: they run the shell itself, and nobody means to search the documents for them.
#: `topics` or `forget` on its own stays a question, as the issue's spec lists it.
_BARE_COMMANDS = frozenset({"help", "?", "exit", "quit", "q"})


class Kind(str, Enum):  # noqa: UP042 (StrEnum would change str(); not this change)
    """Which shape a line's output is, named by the branch that produced it.

    `zardoz --json` puts this on every document (652, product's ruling), so a
    reader switches on it rather than guessing the shape from which fields
    are empty. Every return in `_dispatch` and `_answer_turn` goes through
    `_shaped` with one of these; `tests/test_zardoz_json.py` reads both
    functions' source and fails on a return that names none, or on a member
    nothing uses. FAILED is the one no branch returns: a turn that raised.
    """

    ANSWER = "answer"
    COMMAND = "command"
    ROUTED = "routed"
    ASKS = "asks"
    DRAFTED = "drafted"
    NO_CORPUS = "no-corpus"
    NO_MODEL = "no-model"
    REFUSED = "refused"
    CUT_OFF = "cut-off"
    UNREACHABLE = "unreachable"
    FAILED = "failed"


@dataclass
class TurnShape:
    """What a line was, beside the text it printed: its kind, the shell's own
    lines before an answer, and the `Answer` when there was one."""

    kind: Kind
    notes: list[str] = field(default_factory=list)
    answer: object | None = None


def _shaped(state: ShellState, kind: Kind, lines: list[str], *, notes=(), answer=None) -> str:
    """Record what this line was on `state`, and return the text it prints."""
    state.turn = TurnShape(kind=kind, notes=[note for note in notes if note], answer=answer)
    return "\n".join(lines)


def answer_sources(answer) -> list:
    """The numbered sources an answer lists, as `(n, passage)` pairs.

    One function for the printed `Sources:` block and the JSON document's
    `sources` (652), so the two cannot differ. Built from the `Answer`, never
    from its text: a model's reply holding its own `Sources:` lines adds
    nothing here. A refused answer lists none.
    """
    if answer.refused:
        return []
    return answer.sources() or list(enumerate(answer.passages, start=1))


def dispatch(line: str, state: ShellState) -> str:
    """Turn one line of input into one block of output.

    Pure apart from the flags it sets on `state`, so the whole conversational
    surface can be tested without a terminal.
    """
    line = line.strip()
    if not line:
        return ""

    from policyforge.llm import escalation, ledger

    # Every turn and command draws on the session's one total (`state.spend`),
    # whichever provider it calls; the MCP server comes through here too.
    with ledger.session_spend(state.spend), escalation.speaking(_resend_speaker(state)):
        return _dispatch(line, state)


def _model_is_local(state: ShellState) -> bool:
    """Whether every hop of the configured model classifies as on this machine (issue
    725). A self-hosted endpoint elsewhere stays with a hosted model's rule. This is where
    the bytes stop, not who pays: a gateway on this machine that forwards to a paid model
    classifies as local until the config declares `classification: third-party`.

    Raises on an `llm:` block the boundary can't read, so it is asked only of a session
    that built its model: without one, a question still gets its passages."""
    from policyforge.llm.boundary import LOCAL, classify_provider

    return classify_provider(state.config.get("llm") or {}).klass == LOCAL


def _resend_speaker(state: ShellState):
    """How a re-send with more room is said during one line, or None for the
    plain warning when nobody is watching stages (716). A local model's second
    re-send in a turn says nothing new and costs nothing, so one line stands for
    the turn's; a charge is never folded, so anything else says each. The ledger
    keeps every one either way."""
    if state.progress is None:
        return None
    from policyforge.llm.boundary import LOCAL

    spoken: list = []

    def speak(escalation, why: str) -> None:
        if escalation.provider_class == LOCAL and spoken:
            return
        spoken.append(escalation)
        state.progress(
            f"(asking {escalation.model} again with room for {escalation.max_tokens:,} tokens{why})"
        )

    return speak


def _stage(state: ShellState, started: float, what: str) -> None:
    """One stage of a turn, with the seconds so far (716). Only with a model
    configured: without one a turn returns at once, and these would be noise."""
    if state.progress is not None and state.provider is not None:
        state.progress(f"({what}... {time.monotonic() - started:.0f} s)")


def _next_step(state: ShellState) -> list[str]:
    """The last line of a refusal (716), so a turn that couldn't answer still
    says what can be asked. At the terminal only: a tool's caller has no slash
    commands to type."""
    return ["", _WHAT_I_ANSWER] if state.surface == "zardoz" else []


def _dispatch(line: str, state: ShellState) -> str:
    held, state.held_detail = state.held_detail, ""
    if line.lower() == "full":
        return _shaped(state, Kind.COMMAND, [held or _NOTHING_HELD])
    if line.lower() in _BARE_COMMANDS:
        line = f"/{line}"
    if not line.startswith("/"):
        return _answer(line, state)

    word, _, rest = line[1:].partition(" ")
    name = _ALIASES.get(word.lower(), word.lower())
    command = COMMANDS.get(name)
    if command is None:
        return _shaped(
            state, Kind.COMMAND, [state.voice["unknown_command"].format(command=f"/{word}")]
        )
    # A person's way to what the MCP tool does since 609 (711): the question is
    # a turn, whole and in its own words, not a command's split arguments.
    if name == "ask" and rest.strip():
        return _answer(rest.strip(), state, route=False)
    return _shaped(state, Kind.COMMAND, [command.handler(rest.split() if rest else [], state)])


def answer_documents(question: str, state: ShellState) -> str:
    """Answer `question` from the synced documents, never through the router.

    The MCP `ask_documents` tool's path (609). A free-text line in the shell
    is routed first, and the router may decide an analysis answers it: asked
    who owns access reviews, it ran `/bundle` and `/parameters` and the
    agent got two reports instead of the Standard's answer. A tool is one
    analysis, and the other analyses are tools of their own, so this one
    goes straight to retrieval and the answer. Everything else is the
    shell's turn: the rewrite against the conversation, the boundary, the
    ledger scope, the citation checks and the rendering.
    """
    question = question.strip()
    if not question:
        return ""

    from policyforge.llm import ledger

    with ledger.session_spend(state.spend):
        return _answer(question, state, route=False)


def _new_spend() -> dict:
    from policyforge.llm.ledger import new_spend

    return new_spend()


def _new_session_id() -> str:
    """A short id for one shell session, so its turns can be found together."""
    import secrets

    return secrets.token_hex(6)


def question_digest(question: str) -> str:
    """A short fingerprint of a question, for the ledger.

    The ledger records what was sent without recording the text, and a
    question is text an organization may not want written down. The digest
    is enough to match a challenged answer to the turn that produced it.
    """
    import hashlib

    return hashlib.sha256(question.strip().encode()).hexdigest()[:12]


def _answer(question: str, state: ShellState, *, route: bool = True) -> str:
    """One turn, attributed in the ledger.

    Zardoz calls went into the ledger with no subject, so the day an answer
    was challenged the record could say which model answered but not which
    question it was answering. Every model call a turn makes — resolving,
    routing, expanding, answering — now shares one scope: the session at
    first, and the session plus a digest of the resolved question as soon
    as there is one.
    """
    from policyforge.llm import ledger

    with ledger.about(
        f"{state.surface}/{state.session_id}", site=f"{state.surface}.answer"
    ) as scope:
        return _answer_turn(question, state, scope, route=route)


def _passage_label(passage) -> str:
    """A passage as a refusal names it: document, section and where it is."""
    document = passage.document
    heading = " > ".join(passage.chunk.heading_path)
    where = f" ({document.location})" if document.location else ""
    return f"{document.title}{' § ' + heading if heading else ''}{where}"


def _sent_class(passages, turns, state=None) -> tuple[str | None, str]:
    """The class of a call that sends `passages` and text drawn from the
    earlier `turns`, and what set it (#327, 80's ruling): the most guarded
    class of everything the call puts in front of the model. The visitor's
    own words have no class; an earlier answer carries its passages' class.

    The class is the record's, on every surface, and the path is never asked again, so a copied
    corpus carries what its sync read (product's 799/11263). An older record whose tree can't
    speak for its files says so as the reason.
    """
    from policyforge.llm.boundary import CONTENT_CLASSES, LICENSED

    said = [(p.document.content_class, f"the passage {_passage_label(p)}") for p in passages]
    for turn in turns:
        said += [
            (
                p.document.content_class,
                f"the earlier answer about {turn.subject!r}, from {_passage_label(p)}",
            )
            for p in turn.passages
        ]
    known = [(klass, why) for klass, why in said if klass in CONTENT_CLASSES]
    if not known:
        return None, ""
    klass, why = max(known, key=lambda pair: CONTENT_CLASSES.index(pair[0]))
    corpus = state.corpus if state is not None else None
    held = corpus.held_because if corpus is not None else ""
    return klass, f"{why}: {held}" if held and klass == LICENSED else why


def _more_guarded(a: str, b: str) -> bool:
    from policyforge.llm.boundary import CONTENT_CLASSES

    return CONTENT_CLASSES.index(a) > CONTENT_CLASSES.index(b)


def _refusal_text(exc: Exception) -> str:
    """A boundary refusal as an answer says it: not sent, and why (#327)."""
    return f"Not sent to the model: {exc}"


def _review_path(state) -> str:
    """Where somebody goes to read what the scanner matched.

    Over another corpus, the sync that reads what this snapshot read: a bare one
    there reads what the config or `docs/` names, which can replace the documents
    this is about and then show nothing.
    """
    if Path(state.corpus_dir) == DEFAULT_CORPUS_DIR:
        return f"`{shown_sync(state.corpus_dir)}` shows each passage it matched."
    return f"To see each passage it matched, {state.corpus.resync(state.corpus_dir)}."


#: Said instead of "the documents do not say" when a left-out document bears on
#: the question: that claim would be about documents nobody read (issue 712).
_NOT_SILENT = (
    "The documents I could read don't answer that. The ones named above weren't read, "
    "so this doesn't say your documents are silent on it."
)


#: For `full` with no report behind it, which as a question would wait on the
#: model to refuse a word.
_NOTHING_HELD = (
    "Nothing is held to print in full. /check --full and /satisfies --full print every line."
)

#: What a refusal ends with (716). Every command it names is in `COMMANDS`, and
#: `tests/test_zardoz_next_step.py` holds that.
_WHAT_I_ANSWER = (
    "I answer from the synced documents (/corpus lists them) and run analyses such as "
    "/coverage, /satisfies and /check. /help lists them all."
)


def _left_out_notes(state: ShellState, reached: list) -> list[str]:
    """What this turn says about the documents answers may not read (issue 712).

    The ones this question would have reached are named every time, since each
    such answer has that gap. The rest are named once a session: a line on
    every turn about a document with no bearing on it is a line people learn
    to skip. Named by location or id, never by title, and a tool's caller
    reads this too (`named_locations`).
    """

    def named(documents: list) -> str:
        return named_locations([doc.location or doc.doc_id for doc in documents])

    lines: list[str] = []
    if reached:
        lines += [
            "(Would have been read for this question, but left out of answers because the "
            f"injection scanner matched passages in them: {named(reached)}. This answer speaks "
            f"only for the documents it read. {_review_path(state)})",
            "",
        ]
    state.excluded_noted.update(doc.doc_id for doc in reached)
    unseen = [doc for doc in state.index.excluded if doc.doc_id not in state.excluded_noted]
    if unseen:
        lines += [
            f"({len(unseen)} synced document(s) left out of answers, because the injection "
            f"scanner matched passages in them: {named(unseen)}. {_review_path(state)})",
            "",
        ]
    state.excluded_noted.update(doc.doc_id for doc in unseen)
    return lines


def _answer_turn(question: str, state: ShellState, scope, *, route: bool = True) -> str:
    """Answer a question from the synced corpus.

    Without a synced corpus there is nothing to answer *from*, and saying so
    is the only honest response — a chatbot that improvises an answer about
    what your access control standard requires is worse than one that admits
    it has not read it.

    With no LLM configured the passages themselves are shown instead. That
    is a supported way to run rather than a degraded one: retrieval is
    entirely offline, and an API key should not be the price of searching
    your own documents. The reader draws the conclusion, from the same
    evidence an answer would have been built out of.
    """
    from policyforge.llm import escalation, ledger
    from policyforge.llm.boundary import BoundaryViolation
    from policyforge.llm.spend import SpendRefused, SpendStopped

    from .answer import answer_question
    from .routing import route_plan
    from .skills import NO_SKILL, run_skill

    started = time.monotonic()

    # Resolve before anything else. Retrieval is keyword scoring and has no
    # mechanism for "that", and neither has the router — rewriting the
    # question first is what turns a chain of follow-ups into a series of
    # separately answerable questions.
    #
    # The rewrite sends the earlier exchange, so it carries the class of what
    # those answers were drawn from (#327, 80's ruling): a previous answer
    # quoting a licensed passage is licensed text in this call too.
    history_class, history_why = _sent_class([], state.conversation.recent(), state)
    refused_rewrite = ""
    no_rewrite = False
    follows_up = state.conversation.turns and looks_like_a_follow_up(question)
    if follows_up:
        _stage(state, started, "reading that against the conversation")
    try:
        # A re-send turned a local model's empty reply to this one sentence into eleven minutes
        # (800): one attempt, under a limit, and on as typed. A hosted one keeps its re-send under
        # the spend admission, and a self-hosted one elsewhere stays with a hosted model's rule.
        # The rule follows the hop: a cascade applies it to each of its own (800/11307), and
        # each takes its own limit in place of this one.
        limited = bool(follows_up and state.provider is not None)
        with (
            ledger.carrying(history_class, history_why),
            escalation.local_hops_within(REWRITE_SECONDS if limited else None),
            escalation.hop(limited and _model_is_local(state)),
        ):
            resolved, rewritten = resolve_question(question, state.conversation, state.provider)
    except BoundaryViolation as refused:
        resolved, rewritten = question, False
        refused_rewrite = history_why or str(refused)
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - a failed rewrite must not lose the question
        resolved, rewritten = question, False
        no_rewrite = True
    # A rewritten question is built from that exchange, so it carries its
    # class into every call it reaches; one left as typed carries none.
    carried_class, carried_why = (history_class, history_why) if rewritten else (None, "")

    # Now there is a question to name. Every call the turn makes from here on
    # is recorded against it; the rewrite above, made before there was a
    # resolved question, stays under the session alone.
    scope.subject = f"zardoz/{state.session_id}/q-{question_digest(resolved)}"

    preamble = [f"(reading that as: {resolved})", ""] if rewritten else []
    if refused_rewrite:
        preamble += [
            "(not read against the earlier exchange: the configured model may not be sent "
            f"it, because {refused_rewrite} — the question is answered as typed)",
            "",
        ]
    if no_rewrite:
        preamble += [
            "(not read against the earlier exchange: no rewrite came back — the question is "
            "answered as typed)",
            "",
        ]

    # Route before the corpus checks. "Which controls does nobody own?" is
    # answerable with nothing synced at all — it comes out of the registry
    # and the catalogs — and refusing it for want of a document corpus would
    # be answering a question nobody asked.
    from policyforge.llm.base import TruncatedResponse

    from .routing import Routed, asks_which_document, drafted_change, fit_plan

    # A request to change a document is neither: the answer is that Zardoz never
    # writes, and the command that does. `/ask` asked for the documents and gets them.
    which = asks_which_document(question, state) if route else None
    if which:
        state.conversation.add(Turn(question=question, resolved=resolved, answer=""))
        return _shaped(state, Kind.ASKS, [*preamble, which], notes=preamble)
    draft = drafted_change(question, resolved, state) if route else None
    if draft:
        state.conversation.add(Turn(question=question, resolved=resolved, answer=""))
        return _shaped(state, Kind.DRAFTED, [*preamble, draft], notes=preamble)

    try:
        if route:
            _stage(state, started, "routing")
            with ledger.carrying(carried_class, carried_why):
                plan = route_plan(resolved, state.provider)
        else:
            plan = [Routed(NO_SKILL)]
    except BoundaryViolation as exc:
        return _shaped(
            state,
            Kind.REFUSED,
            [*preamble, _refusal_text(exc), *_next_step(state)],
            notes=preamble,
        )
    except TruncatedResponse as exc:
        # Said aloud, then the documents: in the shell a person is waiting,
        # and a one-word routing reply that ran past its budget twice is a
        # model problem worth naming, not a reason to answer nothing. The
        # harness never takes this path — it calls route() directly and
        # grades the truncation as the failure it is.
        preamble += [
            f"(the model's routing reply was cut off at {exc.budget} tokens; "
            "reading the documents instead)",
            "",
        ]
        plan = [Routed(NO_SKILL)]
    # A command runs from a question only with arguments of the type it takes (713).
    plan, asks = fit_plan(plan, state, resolved)
    if asks and not plan:
        state.conversation.add(Turn(question=question, resolved=resolved, answer=""))
        return _shaped(state, Kind.ASKS, [*preamble, "\n\n".join(asks)], notes=preamble)
    plan = plan or [Routed(NO_SKILL)]
    if plan[0].skill != NO_SKILL:
        state.conversation.add(Turn(question=question, resolved=resolved, answer=""))
        blocks = []
        for routed in plan:
            args = routed.as_args()
            # Shown with its arguments, so the line reads as the command a
            # person could have typed to get the same thing. Routing can be
            # wrong in a way you can see only if what it decided is on screen,
            # and until now the scope it chose was invisible because there was
            # none: every routed analysis ran unnarrowed.
            ran = f"/{routed.skill}" + (" " + " ".join(args) if args else "")
            _stage(state, started, f"running {ran}")
            # The skill's output goes through untouched. A model that read the
            # numbers and told you about them could turn "14 orphaned" into
            # "mostly in the audit family", and there would be nothing to check
            # that against. Two analyses are two untouched reports, each under
            # the command that produced it — never merged into one account.
            blocks.append("\n".join([f"(ran {ran})", "", run_skill(routed.skill, state, args)]))
        return _shaped(state, Kind.ROUTED, [*preamble, "\n\n".join(blocks + asks)], notes=preamble)

    if state.corpus is None:
        return _shaped(
            state,
            Kind.NO_CORPUS,
            [
                *preamble,
                "No document corpus is synced yet, so I have nothing to answer from.",
                no_corpus_remedy(state.surface, state.corpus_dir),
            ],
            notes=preamble,
        )
    if not state.corpus_loaded:
        return _shaped(
            state,
            Kind.NO_CORPUS,
            [
                *preamble,
                "The corpus is empty — sync ran but found no documents. `/corpus` "
                "shows what it found, and `/topics` shows which topics declare "
                "pages at all.",
            ],
            notes=preamble,
        )

    searched = len(state.corpus) - len(state.index.excluded)
    _stage(state, started, f"searching {searched} document{'' if searched == 1 else 's'}")
    passages = state.index.search(resolved, limit=_PASSAGE_LIMIT)

    # Exact first, expansion on a miss — or on a thin result.
    #
    # "Only on a miss" was the original rule, on the reasoning that a search
    # already finding passages has nothing to gain from guessed vocabulary
    # and precision to lose. The precision half is handled elsewhere:
    # expansion terms score at EXPANSION_WEIGHT and are reported apart, so
    # a guess cannot outrank a word somebody typed.
    #
    # The other half was wrong, and it took measuring to see it. "Found
    # something" is not "found everything", and the gap between them is the
    # dangerous case rather than a cosmetic one: asked how often account
    # recertification happens, retrieval returned the Procedure saying
    # annually and never reached the Standard saying quarterly. Two
    # documents contradicted each other, one was invisible, and because a
    # passage *was* found the recovery path never ran. The answer was
    # confident, cited, and half the truth.
    #
    # So a single passage is treated as thin. It is the shape that hides a
    # disagreement, and the one where a second opinion on vocabulary costs
    # nothing but a call.
    # Judged against the corpus, never as a bare count. A fixed number of
    # passages means something different at three chunks than at three
    # hundred — the same mistake this project already made with an absolute
    # score floor, which was structurally unreachable in a small corpus.
    # One passage out of two is complete coverage and nothing is missing;
    # one out of two hundred is a sliver.
    #
    # With a model on this machine the second look costs seconds, and "found
    # something" still isn't "found the sentence": a question in other words
    # missed its governing chunk about half the time while four other passages
    # came back (issue 725). So a local model's expansion runs on every question.
    # A hosted model's stays on the thin result until the user opts in, because
    # there it is spend.
    #
    # A question that isn't thin has passages to go on, so its guess gets one
    # attempt. A model can reason in circles on one question until the budget is
    # gone, and then again at eight times it: 434 s of local Qwen for nothing,
    # about one question in a hundred (measured, 798). A thin result keeps the
    # re-send, because there the guess may be all it has.
    thin = len(passages) <= _THIN_RESULT and len(passages) * _THIN_SHARE <= len(state.index)
    local = state.provider is not None and _model_is_local(state)
    sent_limit = _MERGED_LIMIT if local else _PASSAGE_LIMIT
    expansion = ""
    if state.provider is not None and (thin or local):
        from .paraphrase import expand_query

        _stage(state, started, "searching again with other words")
        try:
            with ledger.carrying(carried_class, carried_why), escalation.one_attempt(not thin):
                expansion = expand_query(resolved, state.provider)
        except BoundaryViolation:
            # The search keeps the question's own words: the expansion was a
            # convenience, and the answer below is decided on its own.
            expansion = ""
        except TruncatedResponse as exc:
            expansion = ""
            preamble += [
                f"(the model's search-expansion reply was cut off at {exc.budget} tokens; "
                "searched the question's own words only)",
                "",
            ]
        if expansion:
            widened = state.index.search_merged(
                resolved, expansion, keep=_PASSAGE_LIMIT, limit=sent_limit
            )
            if len(widened) > len(passages):
                found_nothing = not passages
                passages = widened
                # Said when the question's own words came up short. On any other
                # question it is routine, and `/sources` names the guessed words
                # beside each passage they brought in.
                if thin:
                    short = "nothing matched those words" if found_nothing else "that found little"
                    preamble += [f"({short}; searched also for: {expansion})", ""]

    # A flagged page is never searched (`RetrievalIndex.excluded`, issue 288),
    # so a gap it would have filled has to be said (issue 712).
    reached = state.index.reached_excluded(
        resolved,
        limit=sent_limit if expansion else _PASSAGE_LIMIT,
        expansion=expansion,
        keep=_PASSAGE_LIMIT,
    )
    preamble += _left_out_notes(state, reached)

    # Read now, not at the start: the edit can land mid-session (issue 719).
    for passage in passages:
        passage.changed_since_sync = state.corpus.document_changed(passage.document)

    # A licensed passage is answered from on every surface (product on #888): the call is in the
    # ledger with its class, and its notice is the boundary's. The MCP result counts it.
    for passage in passages:
        _note_licensed(state, passage.document)

    def _record(answer_text: str) -> None:
        state.conversation.add(
            Turn(question=question, resolved=resolved, passages=passages, answer=answer_text)
        )

    if state.provider is None:
        _record("")
        if not passages and reached:
            return _shaped(
                state, Kind.NO_MODEL, [*preamble, _NOT_SILENT, *_next_step(state)], notes=preamble
            )
        if not passages:
            return _shaped(
                state,
                Kind.NO_MODEL,
                [
                    *preamble,
                    "Nothing in the synced documents appears to bear on that.",
                    "That may be the answer — the documents genuinely may not say — or "
                    "the page you want may not be synced; `/corpus` shows what is.",
                    *_next_step(state),
                ],
                notes=preamble,
            )
        note = state.provider_note or "No LLM configured"
        return _shaped(
            state,
            Kind.NO_MODEL,
            [
                *preamble,
                f"{note}, so here are the passages themselves:",
                "",
                _render_passages(passages, state),
            ],
            notes=preamble,
        )

    # The answer sends the retrieved passages and the question, so it carries
    # the most guarded class of those passages, and of the earlier exchange
    # when the question was rewritten from it (#327, 80's ruling: per call).
    answer_class, answer_why = _sent_class(passages, [], state)
    if carried_class and (answer_class is None or _more_guarded(carried_class, answer_class)):
        answer_class, answer_why = carried_class, carried_why
    _stage(state, started, "answering")
    try:
        with ledger.carrying(answer_class, answer_why):
            answer = answer_question(resolved, passages, state.provider, entailer=state.entailer)
    except BoundaryViolation as exc:
        # Refused before anything left. The passages are shown, as with no
        # model: reading them sends nothing anywhere.
        lines = [*preamble, _refusal_text(exc)]
        if passages:
            lines += ["", "The passages that bear on it:", "", _render_passages(passages, state)]
        return _shaped(state, Kind.REFUSED, [*lines, *_next_step(state)], notes=preamble)
    except TruncatedResponse as exc:
        # The model was reached and answered; its answer ran past the
        # budget twice and is not shown, because half an answer with the
        # citations at the end cut off reads as a whole one. The passages
        # are the evidence and are shown as they would be with no model.
        lines = [
            *preamble,
            f"The model's answer was cut off at {exc.budget} output tokens "
            f"(stop_reason {exc.stop_reason!r}) and is not shown. Ask a narrower question, "
            f"or raise the answering budget.",
        ]
        if passages:
            lines += ["", "The passages that bear on it:", "", _render_passages(passages, state)]
        return _shaped(state, Kind.CUT_OFF, lines, notes=preamble)
    except (SpendRefused, SpendStopped):
        # The ceiling refused it, which isn't a model out of reach (783).
        raise
    except Exception as exc:  # noqa: BLE001 - any provider/SDK failure, session survives
        lines = [*preamble, f"The model could not be reached ({type(exc).__name__}: {exc})."]
        if passages:
            lines += ["", "The passages that bear on it:", "", _render_passages(passages, state)]
        return _shaped(state, Kind.UNREACHABLE, lines, notes=preamble)

    # A reply with no citation in it isn't an answer from these passages, and
    # it is the shape a model's "the documents don't say" takes when it skips
    # the sentinel. With a left-out document bearing on the question, neither
    # that nor the refusal may stand: the documents weren't all read.
    if reached and (answer.refused or not answer.cited):
        answer = replace(answer, text=_NOT_SILENT, refused=True, warnings=[], citations=[])

    state.last_answer = answer
    _record("" if answer.refused else answer.text)
    # After a refusal only: the console reads an answer's `Sources:` block as
    # the last thing before the next prompt.
    pointer = _next_step(state) if answer.refused else []
    return _shaped(
        state,
        Kind.ANSWER,
        [*preamble, _render_answer(answer, state), *pointer],
        notes=preamble,
        answer=answer,
    )


def _render_answer(answer, state=None) -> str:
    """Lay out an answer so the evidence is never further away than the claim."""
    lines: list[str] = []

    # Warnings go first. An integrity problem discovered after the fact is
    # only useful if the reader sees it before they believe the sentence it
    # is about.
    if answer.warnings:
        lines.append("!! This answer did not pass its own checks:")
        lines += [f"!!   - it {warning}" for warning in answer.warnings]
        lines.append("!! Read the passages below rather than trusting the prose.")
        lines.append("")

    lines.append(answer.text)

    if answer.refused and answer.passages:
        closest = _render_passages(answer.passages, state)
        lines += ["", "Closest passages:", "", closest]
        return "\n".join(lines)
    if answer.refused:
        return "\n".join(lines)

    lines += ["", "Sources:"]
    for number, passage in answer_sources(answer):
        lines.append(f"  [{number}] {passage.citation}")
        if not passage.is_trusted:
            lines.append("        (supporting — nobody has claimed this document)")
        if passage.changed_since_sync:
            lines.append(f"     {_CHANGED_SINCE_SYNC}")
    lines.append("")
    lines.append("  /sources shows these in full.")
    return "\n".join(lines)


def _note_licensed(state, document) -> None:
    """Count `document` toward the result's `licensed: N` when the record calls it licensed:
    the class the sync recorded, as `_sent_class` reads it (product on #888)."""
    from policyforge.llm.boundary import LICENSED

    if state is not None and document.content_class == LICENSED:
        state.licensed_shown.add(document.doc_id)


def licensed_on_disk(state):
    """A test for a file a session's report reads off disk, not out of the record: the most
    guarded of the record and where the file is now (799/11263), so a project copied whole
    beside its corpus keeps what the sync recorded. The MCP server counts by it."""
    from policyforge.llm.boundary import LICENSED, is_licensed_file

    corpus = state.corpus
    root = Path(corpus.content_dir).resolve() if corpus and corpus.content_dir else None
    recorded = {
        (root / document.path).resolve()
        for document in (corpus.from_markdown if root is not None else ())
        if document.content_class == LICENSED
    }

    def held(path) -> bool:
        return Path(path).resolve() in recorded or is_licensed_file(path, state.config)

    return held


def _render_passages(passages, state=None) -> str:
    lines: list[str] = []
    for rank, passage in enumerate(passages, start=1):
        lines.append(f"{rank}. {passage.citation}")
        if not passage.is_trusted:
            lines.append("   (supporting — real content, but nobody has claimed it)")
        if passage.changed_since_sync:
            lines.append(_CHANGED_SINCE_SYNC)
        lines.append(_indent(_excerpt(passage.chunk.text)))
        why = []
        if passage.matched_controls:
            why.append("cites " + ", ".join(passage.matched_controls))
        if passage.matched_terms:
            why.append("matched " + ", ".join(passage.matched_terms[:6]))
        if passage.matched_expansions:
            why.append("via " + ", ".join(passage.matched_expansions[:4]) + " (guessed)")
        if why:
            lines.append(f"   [{'; '.join(why)}]")
        lines.append("")
    return "\n".join(lines).rstrip()


def _excerpt(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _EXCERPT_CHARS:
        return collapsed
    return collapsed[:_EXCERPT_CHARS].rsplit(" ", 1)[0] + " ..."


def _indent(text: str) -> str:
    return "\n".join(f"   {line}" for line in textwrap.wrap(text, width=76)) or "   (empty)"


def json_turn(line: str, state: ShellState) -> str:
    """One line as `zardoz --json` prints it: one JSON document, or "" for a
    blank line, which the shell does not answer either (652).

    The document is built from the `Answer` and the shape the answering
    branch recorded, never from the printed text, so nothing the model writes
    can list a source that retrieval did not supply or clear a warning: its
    reply is one string value, and its `[n]` citations pick among the
    retrieved passages exactly as the printed Sources block does. A line that
    raised, or whose branch recorded no shape, is `failed`.
    """
    question = line.strip()
    if not question:
        return ""
    state.turn = None
    try:
        said = dispatch(question, state)
        if state.turn is None:
            raise RuntimeError(f"no branch named the shape of the line {question!r} (652)")
        shape = state.turn
    except Exception as exc:  # noqa: BLE001 - reported in the document, as the shell prints it
        shape, said = TurnShape(kind=Kind.FAILED), describe_failure(exc, state)
    return json.dumps(turn_document(question, said, shape))


def turn_document(question: str, said: str, shape: TurnShape) -> dict:
    """The fields of one `--json` document; see `json_turn`.

    An answer carries the model's text, its numbered sources (through
    `answer_sources`, as the printed block lists them), its warnings, and
    whether it passed its checks: the same test as the `!!` banner. Any other
    line carries no answer, and `said` holds what the shell printed for it.
    """
    document = {
        "question": question,
        "kind": shape.kind.value,
        "answer": None,
        "sources": [],
        "warnings": [],
        "passed_checks": None,
        "refused": shape.kind is Kind.REFUSED,
        "notes": list(shape.notes),
        "said": said,
        "failed": shape.kind is Kind.FAILED,
    }
    answer = shape.answer
    if shape.kind is Kind.ANSWER and answer is not None:
        document.update(
            answer=answer.text,
            sources=[_source_fields(n, passage) for n, passage in answer_sources(answer)],
            warnings=list(answer.warnings),
            passed_checks=not answer.warnings,
            refused=bool(answer.refused),
            said=None,
        )
    return document


def _source_fields(number: int, passage) -> dict:
    """A numbered source as `--json` gives it: the parts `Passage.citation`
    joins, kept apart."""
    return {
        "n": number,
        "title": passage.document.title,
        "section": passage.chunk.section or None,
        "location": passage.document.location or None,
        "trusted": passage.is_trusted,
        "changed_since_sync": passage.changed_since_sync,
    }


def run_shell(
    state: ShellState,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    say: Callable[[str], None] | None = None,
    as_json: bool = False,
) -> None:
    """Drive the loop until the user leaves.

    The two ways out of a terminal program are handled differently on
    purpose. Ctrl-D (EOF, and also what a piped stdin does when it runs out)
    means "I am done" and exits. Ctrl-C means "abandon the line I am typing"
    and must *not* exit — killing a session because someone interrupted a
    half-typed question is the kind of small hostility that makes a REPL
    unpleasant to live in.

    `write` takes what each line printed and `say` the shell's own chrome
    (the goodbye, the interrupt line), `write` when not given. With
    `as_json`, `write` takes one `json_turn` document per answered line and
    nothing else, so a reader of that stream sees JSON only (652).
    """
    say = say or write
    while state.running:
        try:
            line = read(PROMPT)
        except EOFError:
            say(state.voice["goodbye"])
            return
        except KeyboardInterrupt:
            say("")
            say(state.voice["interrupt"])
            continue

        if as_json:
            document = json_turn(line, state)
            if document:
                write(document)
            continue

        # A skill that raises used to end the session with a traceback, and
        # the state with it (#302). Caught here, around `dispatch` only, and
        # never silently: a refusal prints its class and message, anything
        # else prints its whole traceback, and either way the next line says
        # the command FAILED -- nothing a skill produced before raising is
        # shown, so a failure cannot read as the command having worked.
        # `Exception`, not `BaseException`: Ctrl-C and `SystemExit` keep
        # their meaning.
        try:
            output = dispatch(line, state)
        except Exception as exc:  # noqa: BLE001 - every failure reported; see above
            write(describe_failure(exc, state))
            continue
        if output:
            write(output)


def refusal_types() -> tuple[type[BaseException], ...]:
    """Exceptions the product raises on purpose, with a message for the user.

    A refusal prints as its class and message; anything else prints a full
    traceback, because it is a bug and must stay visible. Imported here, on
    failure, rather than at module load: several of these live beside
    exporters and loaders the shell does not otherwise need.

    **The classification only decides presentation.** A refusal missing from
    this list still surfaces, with a traceback, so the list can be wrong in
    the safe direction only. `tests/test_zardoz_skill_failure.py` derives
    every exception class the package defines and requires each one to be
    classified, so a new one cannot be forgotten.

    `ConcurrentEditError` is absent on purpose: it belongs to the Confluence
    publish path, which this package may not import at all
    (`test_zardoz_cannot_reach_the_confluence_publish_path`), so no skill can
    raise it.
    """
    import click
    import requests

    from policyforge.child_output import UndecodableOutput

    # A config that can't be found or read says what to do (#254): one line
    # in the CLI, a refusal here. Its two subclasses come with it.
    from policyforge.config import ConfigError
    from policyforge.content.check import CheckRefused
    from policyforge.content.tree import ContentError
    from policyforge.crosswalk.overlay import OverlayError
    from policyforge.edit.apply import EchoedFenceError, UnscopedEditError
    from policyforge.edit.tree import TreeEditError
    from policyforge.export.confluence_importer import PageTooDeepError
    from policyforge.export.confluence_search import SearchLimitExceeded
    from policyforge.frameworks.elements import ElementsError
    from policyforge.frameworks.pins import PinError
    from policyforge.generate.playbook_repair import PlaybookRepairFailed
    from policyforge.generate.policy_group import PolicyGroupError
    from policyforge.ingest.ai_rmf import AiRmfParseError
    from policyforge.ingest.ai_rmf_playbook import AiRmfPlaybookError
    from policyforge.ingest.csf import CsfError
    from policyforge.ingest.hipaa_privacy import HipaaPrivacyError
    from policyforge.ingest.leveled import HitrustBuildError
    from policyforge.ingest.nist_rev4_rev5 import Rev4Rev5Error
    from policyforge.ingest.onc_loader import OncParseError
    from policyforge.llm._inline_thinking import ReasoningBudgetExhausted
    from policyforge.llm.base import (
        EmptyReply,
        MalformedReply,
        PromptTooLong,
        ProviderHttpError,
        ProviderRejected,
        ProviderUnreachable,
        ReplyInterrupted,
        RequestAbandoned,
        RequestNotSent,
        SchemaReplyError,
        TruncatedResponse,
    )
    from policyforge.llm.batch import BatchError
    from policyforge.llm.boundary import BoundaryViolation
    from policyforge.llm.spend import SpendRefused, SpendStopped
    from policyforge.parameters.ledger import LedgerError

    # The licensed-framework plugin seam (#32): its five refusals, and a parser's own
    # refusal of a file. Each says what to do; none is a bug.
    from policyforge.plugins import ParseRefused, PluginError
    from policyforge.topics.build import PlacementError
    from policyforge.topics.coverage import ScopingError
    from policyforge.topics.fill import FillError
    from policyforge.topics.registry import TopicRegistryError
    from policyforge.topics.scope_facts import ScopeFactError

    return (
        click.ClickException,
        UndecodableOutput,
        ConfigError,
        # A page too deep to convert says which page (#273).
        PageTooDeepError,
        ContentError,
        CheckRefused,
        PolicyGroupError,
        OverlayError,
        EchoedFenceError,
        UnscopedEditError,
        TreeEditError,
        SearchLimitExceeded,
        PlaybookRepairFailed,
        AiRmfParseError,
        AiRmfPlaybookError,
        CsfError,
        HipaaPrivacyError,
        Rev4Rev5Error,
        HitrustBuildError,
        OncParseError,
        ReasoningBudgetExhausted,
        EmptyReply,
        MalformedReply,
        ProviderHttpError,
        # A provider that could not be reached (738): the network, not a bug.
        requests.exceptions.RequestException,
        # A model at an address nothing answers on (710): the same, said once.
        ProviderUnreachable,
        ProviderRejected,
        ReplyInterrupted,
        RequestAbandoned,
        RequestNotSent,
        SchemaReplyError,
        TruncatedResponse,
        # A prompt the model could not read whole, refused (601).
        PromptTooLong,
        BatchError,
        BoundaryViolation,
        # A spend ceiling (#125): refused before a request, or stopped after one.
        SpendRefused,
        SpendStopped,
        ScopingError,
        # A registry `topics anchor --fill` can't edit in place, left as it was.
        FillError,
        TopicRegistryError,
        # A `program:` scope fact outside its vocabulary, named by key (22).
        ScopeFactError,
        # A direct-placements line `init` can't apply, named by file and line (936).
        PlacementError,
        # An elements file that can't be read as written, or an accepted set
        # the guard refuses, named by statement (983).
        ElementsError,
        # A `program.catalogs` entry of the wrong shape, or a pin its catalog
        # can't take, named by entry and rule (1022).
        PinError,
        LedgerError,
        PluginError,
        ParseRefused,
    )


def describe_failure(exc: Exception, state: ShellState) -> str:
    """What a failed command prints: the refusal or the traceback, then a
    line saying it failed and that the session goes on."""
    import traceback

    # If the refusal list itself cannot load, every failure is shown as a bug
    # -- a traceback plus the failed line -- rather than raising here, inside
    # the loop's handler, and ending the session: #302 reached through its
    # own fix (9b's finding on #303).
    try:
        kinds = refusal_types()
        unavailable = ""
    except Exception as lookup:  # noqa: BLE001 - reported below, not swallowed
        kinds = ()
        # Said, not swallowed (1d, on #303): the command's failure prints as a
        # bug either way, and this names why it could not be told apart.
        unavailable = f"\n(refusal list unavailable: {type(lookup).__name__}: {lookup})"
    if isinstance(exc, kinds):
        message = exc.format_message() if hasattr(exc, "format_message") else str(exc)
        head = f"{type(exc).__name__}: {message}"
    else:
        head = "".join(traceback.format_exception(exc)).rstrip()
    return f"{head}{unavailable}\n{state.voice['command_failed']}"
