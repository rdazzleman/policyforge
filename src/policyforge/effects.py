"""What a command, tool or skill can do, declared as data (issue 582).

Every click command, every MCP tool (`policyforge.mcp.server.TOOLS`) and
every Zardoz skill (`policyforge.zardoz.skills.SKILLS`) declares two facts:

- **`calls_model`**: the entry can send a prompt to a model on some path.
  "Some path" includes an opt-in flag or a config setting:
  `check --entail` counts, though plain `check` makes no call. A model
  here is a call through `policyforge.llm`, a provider that can be hosted,
  priced and ledgered. `policyforge.embed` (Ollama) and `policyforge.rerank`
  (llama.cpp) are local, unpriced and unledgered, and calling them does not
  make `calls_model` true. Widening that is product's decision, not a
  reading of this rule.
- **`writes`**: what the entry produces on some path, drawn from `WRITES`.
  `calls_model=True` implies a write to the model-call ledger
  (`output/.model-log/calls.jsonl`, written by the provider wrapper on every
  call), so the ledger is never listed. `nothing` means the entry produces
  no document, catalog, config, crosswalk, Confluence page or wiki page.
  The ledger and caches are excepted. `nothing` stands alone.

  A crosswalk has no word of its own: `data/frameworks/crosswalk.json` is
  `catalog` (it sits beside the catalogs and is read with them), and the
  overlays under `config/crosswalks/` are `config`.

  A cache is not declared. A write is a cache when the entry would recreate
  it from a source it does not own, and no other entry reads it as this
  one's product. The GitHub wiki clone under `output/.wiki/` is one: it is
  the remote's pages, refetched on demand, so `wiki-drift` declares
  `nothing`. `zardoz sync`'s corpus under `output/.zardoz/` is not: writing
  it is that command's product, and `zardoz`, the MCP tools and the skills
  read it, so it declares `output`.

A click command declares a third (issue 630):

- **`interactive`**: the command can read the terminal on some path, by
  asking (`click.confirm`, `click.prompt`, an option's `prompt=`), by
  reading stdin (a `click.File` given `-`), or by serving it (`zardoz`'s
  shell, `mcp`'s stdio loop, which run until their input ends). It tells
  Zardoz Console which commands can't run unattended as they stand. A command
  that asks only without `--yes` (`build`) or only without `--decisions`
  (`crosswalk review`) is still `interactive`, by the same "some path" as
  `calls_model`. It defaults to False, so only the commands that read the
  terminal name it. MCP tools and skills don't declare it, because none of
  them reads the terminal: under `mcp`, stdin is the protocol.

And an interactive command can declare a fourth (issue 677):

- **`unattended_by`**: the parameter names that, when given, make it read
  nothing from the terminal (`("--yes",)`, `("--decisions",)`; `()` for
  `mcp` and `zardoz`). Non-interactive commands default to `()`. It is for a
  front end to tell which parameters make an interactive command run
  unattended; Zardoz Console keeps its own table until it pins an engine that
  carries this.

They are product's claims about the engine, and Zardoz Console shows them in
its catalog. Nothing in the engine reads them, so a wrong declaration changes
what the console shows, not what the command does.
`tests/test_declared_effects.py` checks `calls_model` and `interactive`
against the engine's call graph, `interactive` also against the parameters
click prompts for or reads from `-`, `unattended_by` against the command's
parameters and the call graph with the parameter's branch taken, and runs
every `nothing` entry in a tree it snapshots.

A click command declares with `@declares(...)` above its `@cli.command(...)`,
which sets `command.calls_model`, `command.writes`, `command.interactive` and
`command.unattended_by`, for a front end to read from `click.Group.commands`.
A tool or skill carries the first two as fields.
"""

from __future__ import annotations

#: The words `writes` is drawn from, and where each one writes.
WRITES = {
    "output": "under output/: drafts, synthesis, reports, history, the corpus",
    "config": "under config/: config.yaml, the topic registry, crosswalk overlays",
    "content": "the markdown content tree (`zardoz.content_dir`, else docs/)",
    "catalog": "framework catalogs: data/frameworks/ (crosswalk.json included), "
    "or a licensed library",
    "confluence": "Confluence pages",
    "wiki": "a GitHub wiki",
    "nothing": "none of the above",
}


def checked(calls_model: object, writes: object) -> tuple[bool, tuple[str, ...]]:
    """`(calls_model, writes)` when they are a declaration, else ValueError."""
    if not isinstance(calls_model, bool):
        raise ValueError(f"calls_model must be True or False, not {calls_model!r}")
    if not isinstance(writes, tuple) or not writes:
        raise ValueError(f"writes must be a non-empty tuple drawn from {sorted(WRITES)}")
    unknown = [word for word in writes if word not in WRITES]
    if unknown:
        raise ValueError(f"writes names {unknown}, which are not in {sorted(WRITES)}")
    if len(set(writes)) != len(writes):
        raise ValueError(f"writes names a word twice: {writes}")
    if "nothing" in writes and len(writes) > 1:
        raise ValueError(f"`nothing` stands alone, not with {writes}")
    return calls_model, writes


def declares(
    *,
    calls_model: bool,
    writes: tuple[str, ...],
    interactive: bool = False,
    unattended_by: tuple[str, ...] = (),
):
    """Declare a click command's effects. Goes above `@cli.command(...)`."""
    calls_model, writes = checked(calls_model, writes)
    if not isinstance(interactive, bool):
        raise ValueError(f"interactive must be True or False, not {interactive!r}")
    if not isinstance(unattended_by, (tuple, list)):
        raise ValueError(
            f"unattended_by must be a tuple or list of parameter names, not {unattended_by!r}"
        )
    if any(not isinstance(p, str) for p in unattended_by):
        raise ValueError(f"unattended_by elements must be str, not {unattended_by!r}")
    if unattended_by and not interactive:
        raise ValueError("unattended_by can only be declared when interactive=True")

    def mark(command):
        import click

        if not isinstance(command, click.Command):
            raise TypeError(
                "@declares goes above @cli.command(...), so it is handed the command, "
                f"not {command!r}"
            )
        command.calls_model = calls_model
        command.writes = writes
        command.interactive = interactive
        command.unattended_by = tuple(unattended_by)
        return command

    return mark
