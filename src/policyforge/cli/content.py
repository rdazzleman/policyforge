"""The content tree and Confluence: export, edit, import, check, publish, pull."""

from __future__ import annotations

import re
import shlex
from contextlib import contextmanager
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _DEFAULT_HISTORY_DIR,
    _content_dir,
    _zardoz_setting,
    budgeted,
    carried,
    controls_option,
    get_provider,
    load_catalogs,
    load_config,
    load_config_or_empty,
    max_cost_option,
    plan_spend,
    report_out_option,
    resolve_catalogs,
    retired_force,
    say,
)
from policyforge.textfile import write_text_lf

#: Diff lines shown in the terminal before pointing at the file. The cap is
#: for readability only — the whole diff is written to `<slug>.diff` next to
#: the revision, so nothing a reviewer needs is only ever off-screen.
_DIFF_LINES = 120


#: The words that differ between editing a wiki page and editing a file.
#: Everything else in the review — the plan, the diff, every check and every
#: warning — is the same code for both, which is the point: the file path is
#: not a lighter-weight copy of the wiki path that can drift.
_WIKI = {"original": "live page", "nothing": "publish", "before": "publishing"}


_TREE = {"original": "file", "nothing": "write", "before": "committing"}


def _refuse_reader_directed(targets, allow_reader_directed: bool) -> None:
    """Refuse, before any model call, a document addressed to the prompt.

    Shared by both edit destinations. A file in the content tree is not a
    safer input than a wiki page: `pull` writes page bodies into it verbatim,
    so a line planted on a page arrives in the file on the next pull.
    """
    from policyforge.zardoz import injection

    # Anyone with edit rights on a wiki page can put a line in it addressed to
    # whoever reads the prompt, and this is the path that publishes back to
    # the live policy set. The fence means such a line is quoted rather than
    # obeyed; this refusal means a person gets told it is there. Checked
    # before the first LLM call for the same reason the macro check is.
    directed = [(t, injection.scan_document(t.title, t.original)) for t in targets]
    directed = [(t, findings) for t, findings in directed if findings]
    if directed and not allow_reader_directed:
        detail = "\n".join(
            f"  {t.label}:\n"
            + "\n".join(f"    {f}" for f in findings[:5])
            + (f"\n    ... {len(findings) - 5} more" if len(findings) > 5 else "")
            for t, findings in directed
        )
        raise click.UsageError(
            "These pages contain text addressed to the reader of a prompt rather "
            f"than to the organization:\n{detail}\n"
            "Each is a heuristic hit, and some are innocent — a runbook somebody "
            "pasted a chat transcript into reads the same way. Go and look at the "
            "page. Re-run with --allow-reader-directed once you have."
        )
    for target, findings in directed:
        say(f"WARNING: {target.label} contains reader-directed text:")
        for finding in findings[:5]:
            say(f"  {finding}")
        if len(findings) > 5:
            say(f"  ... {len(findings) - 5} more")


def _plan_review(targets, instruction: str, config: dict) -> None:
    """Refuse a review the spend ceiling can't hold, before the first call (828), and say what
    the estimate covers, since a review's rewrites aren't known until its plans are back."""
    from policyforge.edit.plan import EDIT_TOKENS
    from policyforge.edit.session import review_estimate
    from policyforge.llm import spend
    from policyforge.llm.boundary import classify_provider

    calls, input_tokens = review_estimate(targets, instruction)
    plan = plan_spend(config, calls=calls, input_tokens=input_tokens, max_tokens=EDIT_TOKENS)
    if plan:
        say(plan)
        # A model with no per-token charge has no estimate to qualify (eng1 on PR 856).
        if not spend.rates_of(classify_provider(config.get("llm") or {})).free:
            say(
                "That is one plan and one rewrite a page. A plan that changes more sections costs "
                "more, and the run stops at the ceiling."
            )


def _review_edits(
    targets, instruction, provider, *, config: dict, out_dir: Path, slugs: dict, words=None
):
    """Plan, rewrite, show and check every target. Returns what is writable.

    Nothing is written to the destination here. What is written is the
    review artifact — the full diff, the revision and the plan — to
    `out_dir`, so a dry run leaves something to read after the terminal is
    closed.
    """
    import difflib
    import json

    from policyforge.edit.plan import EDIT_TOKENS
    from policyforge.edit.session import apply_targets, plan_targets, rewrite_estimate

    words = words or _WIKI

    outcomes = plan_targets(targets, instruction, provider)
    for outcome in outcomes:
        say("")
        say("=" * 60)
        say(outcome.plan.render())

    if all(o.plan.is_empty for o in outcomes):
        say("\nNo edits proposed for any page. Nothing to apply.")
        return []

    from policyforge.edit.apply import CLOSING, EchoedFenceError, UnscopedEditError

    # Refused before anything is written, to the wiki or to the tree: every
    # target is rewritten before any is published, so one refusal leaves the
    # whole set untouched. A step no one section holds is refused before any
    # model call (608). The plans say how many rewrites there are, so spend is
    # planned again against what they left, before the first one (828).
    try:
        calls, input_tokens = rewrite_estimate(outcomes)
        plan = (
            plan_spend(config, calls=calls, input_tokens=input_tokens, max_tokens=EDIT_TOKENS)
            if calls
            else None
        )
        if plan:
            say(f"\n{plan}")
        apply_targets(outcomes, provider)
    except (EchoedFenceError, UnscopedEditError) as exc:
        raise click.ClickException(str(exc)) from exc
    out_dir.mkdir(parents=True, exist_ok=True)

    publishable = []
    for outcome in outcomes:
        if outcome.plan.is_empty:
            say(f"\n{outcome.target.label}: no edits planned — leaving unchanged.")
            continue
        check = outcome.check
        slug = slugs[id(outcome.target)]
        say("")
        say("=" * 60)
        say(f"{outcome.target.label} (+{check.lines_added}/-{check.lines_removed})")
        diff = list(
            difflib.unified_diff(
                outcome.target.original.splitlines(),
                outcome.revised.splitlines(),
                "before",
                "after",
                lineterm="",
                n=2,
            )
        )
        # The terminal shows a readable amount; the file holds all of it.
        # Truncating was the only copy of the diff a reviewer got, which put
        # a long insertion past the cut and out of sight.
        write_text_lf(out_dir / f"{slug}.diff", "\n".join(diff) + "\n")
        for line in diff[:_DIFF_LINES]:
            say("  " + line)
        if len(diff) > _DIFF_LINES:
            say(
                f"  ... {len(diff) - _DIFF_LINES} more diff lines — full diff: "
                f"{out_dir / f'{slug}.diff'}"
            )

        if check.unchanged:
            say(
                f"  (rewrite is identical to the {words['original']} — "
                f"nothing to {words['nothing']})"
            )
            continue
        if not check.is_clean:
            named = {"": "the text before the first heading", CLOSING: "the page's closing matter"}
            if check.dropped_source_tags:
                say(
                    "  WARNING: framework citations present before are missing after: "
                    + ", ".join(check.dropped_source_tags)
                )
            if check.removed_headings:
                say(
                    "  WARNING: sections removed that the plan did not ask to remove: "
                    + ", ".join(check.removed_headings)
                )
            if check.removed_separators:
                say(
                    "  WARNING: rule lines (---) present before are missing after, in or "
                    "just above: " + ", ".join(named.get(h, h) for h in check.removed_separators)
                )
            if check.dropped_source_tags or check.removed_headings:
                say(f"  These are traceability losses — review before {words['before']}.")
            if check.changed_sections:
                say(
                    "  WARNING: sections changed that no plan step named: "
                    + ", ".join(named.get(h, h) for h in check.changed_sections)
                )
            if check.unplanned_headings:
                # Named one by one (issue 258): one planned addition no longer
                # approves every new heading, so this can fire beside one.
                say(
                    "  WARNING: sections added that the plan did not ask for: "
                    + ", ".join(check.unplanned_headings)
                )
            if check.changed_sections or check.unplanned_headings:
                say(
                    "  Text moved outside the approved plan. Read it in the diff "
                    f"before {words['before']} — this is what an instruction planted "
                    "in the page would look like."
                )

        write_text_lf(out_dir / f"{slug}.md", outcome.revised)
        # The plan is written next to the revision, so a dry run leaves a
        # reviewable artifact rather than only terminal output that scrolls away.
        write_text_lf(out_dir / f"{slug}.plan.json", json.dumps(outcome.plan.as_record(), indent=2))
        say(f"  -> {out_dir / f'{slug}.md'} (plan: {slug}.plan.json)")
        publishable.append(outcome)

    if not publishable:
        say(f"\nNothing to {words['nothing']}.")
    return publishable


def _confirm_edits(publishable, *, do_apply: bool, yes: bool, dry_run: str, prompt: str) -> bool:
    """True when the edits should be written; False for a dry run.

    `--yes` is for the routine case, and it reads nothing from the terminal. A
    check that came back dirty is the case it is not for: something changed
    that nobody planned, and the whole point of the check is that a person sees
    it before it lands. So with `--yes` a dirty check stops the run, with
    nothing written back, instead of asking.
    """
    if not do_apply:
        say(dry_run)
        return False

    unreviewed = [o for o in publishable if not o.check.is_clean]
    if unreviewed and yes:
        say(
            "\n--yes does not cover these pages — their checks found changes the "
            "plan did not call for:"
        )
        for outcome in unreviewed:
            say(f"  {outcome.target.label}")
        say("Nothing was written back; re-run without --yes to review and confirm.")
        raise SystemExit(1)
    if not yes:
        names = ", ".join(o.target.label for o in publishable)
        click.confirm(carried(f"{prompt} {names}?"), abort=True)
    return True


def _edit_run(
    *,
    targets,
    instruction: str,
    host: str,
    do_apply: bool,
    yes: bool,
    allow_macros: bool,
    allow_reader_directed: bool = False,
    out_dir: Path,
    history_dir: Path,
    config: dict,
):
    """The body of `edit-topic --host` (and of `edit-confluence`, until 1.9).

    Fetch everything, refuse anything unsafe, plan, rewrite, show, then
    publish only on explicit approval. Nothing is written back until every
    page has been planned and rewritten, so a failure part-way through leaves
    the whole set untouched.

    "Unsafe" covers two things here. A page using macros this tool cannot
    round-trip would be damaged by editing it at all. A page containing text
    addressed to the model rather than to the organization is the other: the
    fence in `edit.fencing` is what holds on that one, and this refusal is
    the part that tells somebody to go and look at the page.
    """
    import re

    from policyforge.edit.session import fetch_targets
    from policyforge.export.confluence_exporter import ConcurrentEditError, update_page_body
    from policyforge.history.version_store import record_version, stream_slug
    from policyforge.llm import ledger

    model = (config.get("llm") or {}).get("model", "")

    # A page too deep to convert fails the run here, before anything is
    # written, as an unsupported macro does (80 on #273): one line, from
    # `cli._Group`.
    fetch_targets(targets, host=host)
    for target in targets:
        say(f"Fetched {target.label!r} (version {target.version}) — {target.webui_url}")

    # storage -> markdown -> storage is lossless only for what this project's
    # own exporter emits. Check every page before spending anything on the
    # LLM, so an unsafe page in a set fails the run up front rather than after
    # the other pages have already been rewritten.
    unsafe = [t for t in targets if t.unsupported_macros]
    if unsafe and not allow_macros:
        detail = "\n".join(f"  {t.label}: {', '.join(t.unsupported_macros)}" for t in unsafe)
        raise click.UsageError(
            "These pages use Confluence macros this tool cannot round-trip:\n"
            f"{detail}\nEditing them would flatten or drop those macros. Edit in "
            "Confluence directly, or re-run with --allow-macros if you have checked "
            "that losing them is acceptable."
        )
    for target in unsafe:
        say(
            f"WARNING: {target.label} has unsupported macros: "
            f"{', '.join(target.unsupported_macros)}"
        )

    _refuse_reader_directed(targets, allow_reader_directed)
    _plan_review(targets, instruction, config)
    provider = get_provider(config)

    slugs = {id(t): re.sub(r"[^a-z0-9]+", "-", t.title.lower()).strip("-") for t in targets}

    # Record the pre-edit state before the first LLM call, so there is a local
    # copy to restore from even if the run is abandoned partway.
    for target in targets:
        record_version(
            history_dir,
            stream_slug("confluence", slugs[id(target)]),
            target.original,
            source="confluence-edit-before",
            metadata={
                "space": target.space,
                "title": target.title,
                "tier": target.tier,
                "page_version": target.version,
            },
        )

    # The pages' class, from what their local history says (#327). A page
    # fetched from Confluence carries no stamp of its own, so a page nothing
    # local ever classed is the organization's own; the scope still names the
    # site and subject, and the wrapper still holds a tightened ceiling (CR-10).
    from policyforge.content.provenance import declared_content_class
    from policyforge.history.version_store import load_history

    # Keyed by page AND version: a later version that says nothing must not
    # overwrite an earlier one that said licensed.
    classes = {
        f"{target.title} (local history, version {number})": declared_content_class(
            version.metadata
        )
        for target in targets
        for number, version in enumerate(
            load_history(history_dir, f"confluence/{slugs[id(target)]}"), start=1
        )
    }
    klass, why = _most_guarded(classes)
    with _edit_scope(f"edit/{', '.join(t.title for t in targets)}", klass, why), ledger.run():
        publishable = _review_edits(
            targets, instruction, provider, config=config, out_dir=out_dir, slugs=slugs, words=_WIKI
        )
    if not publishable:
        return

    if not _confirm_edits(
        publishable,
        do_apply=do_apply,
        yes=yes,
        dry_run="\nDry run — Confluence unchanged. Re-run with --apply to publish "
        f"{len(publishable)} page(s).",
        prompt="Publish edits to",
    ):
        return

    published, failed = [], []
    for outcome in publishable:
        target = outcome.target
        try:
            url = update_page_body(
                outcome.revised,
                page_id=target.page_id,
                title=target.title,
                space=target.space,
                host=host,
                expected_version=target.version,
            )
        except ConcurrentEditError as exc:
            failed.append((target, str(exc)))
            continue

        record_version(
            history_dir,
            stream_slug("confluence", slugs[id(target)]),
            outcome.revised,
            source="confluence-edit-after",
            metadata={
                "space": target.space,
                "title": target.title,
                "tier": target.tier,
                "page_version": target.version + 1,
                "model": model,
                "plan": outcome.plan.as_record(),
            },
        )
        published.append((target, url))
        say(f"Published {target.label} version {target.version + 1} -> {url}")
        # The edit is on the wiki only, so the next `publish` refuses this
        # page until it is pulled in (#383). Say so where it happened. The
        # tier decides where `pull` files the page, so it is printed only
        # when known: guessing `standard` would file a live-edited Policy as
        # a Standard.
        say(
            "  The repository doesn't have this edit yet, and `publish` will refuse the "
            "page until it does. Bring it in with:"
        )
        if target.tier:
            say(
                f"    policyforge pull --target confluence --host {shlex.quote(host)} "
                f"--space {shlex.quote(target.space)} --title {shlex.quote(target.title)} "
                f"--tier {shlex.quote(target.tier)} --apply"
            )
        else:
            say(
                f"    policyforge pull --target confluence --host {shlex.quote(host)} "
                f"--space {shlex.quote(target.space)} --title {shlex.quote(target.title)} "
                "--apply"
            )
            say(
                "  Add --tier policy, standard or procedure to that command: without "
                "it, pull files the page as a standard."
            )

    if failed:
        say("")
        for target, message in failed:
            say(f"FAILED {target.label}: {message}")
        if published:
            say(
                f"\n{len(published)} page(s) were published before this failed. The set is "
                "now partly updated — re-run for the remaining pages once the conflict "
                "is resolved."
            )
        raise SystemExit(1)


@declares(
    calls_model=True,
    writes=("output", "content", "confluence"),
    interactive=True,
    unattended_by=("--yes",),
)
@cli.command("edit-topic")
@click.option("--instruction", required=True, help="What to change, in plain language.")
@click.option("--topic-name", required=True, help="Topic in the registry whose documents to edit.")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Topic registry to resolve --topic-name against.",
)
@click.option(
    "--host",
    default=None,
    help="Confluence base URL, e.g. https://x.atlassian.net/wiki. Edits the live pages. "
    "Give this or --content-dir, not both.",
)
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Edit the topic's markdown files in this content tree instead of the live "
    "pages, so the change is reviewed as a pull request and published on merge. "
    "Give this or --host, not both.",
)
@click.option(
    "--tiers",
    default=None,
    help="Comma-separated subset of tiers to edit (e.g. 'standard,procedure'). "
    "Default: every page the topic declares.",
)
@click.option(
    "--apply",
    "do_apply",
    is_flag=True,
    help="Actually publish. Without this nothing in Confluence changes.",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Skip the confirmation prompt before publishing. A check that came back dirty "
    "stops the run instead of asking, with nothing written back.",
)
@click.option(
    "--allow-macros",
    is_flag=True,
    help="Proceed even though a page uses Confluence macros this tool cannot round-trip.",
)
@click.option(
    "--allow-reader-directed",
    is_flag=True,
    help="Proceed even though a page contains text addressed to the reader of a "
    "prompt rather than to the organization. Look at the page first.",
)
@click.option(
    "--out-dir",
    default=Path("output/edits"),
    type=click.Path(path_type=Path),
    help="Where revised markdown and plans are written.",
)
@click.option(
    "--history-dir",
    default=_DEFAULT_HISTORY_DIR,
    type=click.Path(path_type=Path),
    help="Where local version history is recorded (default: output/.history).",
)
@max_cost_option
def edit_topic_cmd(
    instruction: str,
    topic_name: str,
    topics_path: Path,
    host: str | None,
    content_dir: Path | None,
    tiers: str | None,
    do_apply: bool,
    yes: bool,
    allow_macros: bool,
    allow_reader_directed: bool,
    out_dir: Path,
    history_dir: Path,
    max_cost: float | None,
):
    """Apply one instruction across a topic's whole document set.

    A change like "access reviews move to monthly" lands differently in each
    tier: the Standard states the requirement, the Procedure carries the
    steps, and the Policy usually shouldn't change at all. Each page is
    planned separately and tier-aware, but reviewed and published as one
    change - and a page whose plan comes back empty is left alone rather than
    having an edit forced into it.
    """
    from policyforge.edit.session import EditTarget
    from policyforge.topics.registry import load_registry

    if bool(host) == bool(content_dir):
        raise click.UsageError(
            "Give exactly one of --host (edit the live Confluence pages) or "
            "--content-dir (edit the markdown files in a content tree, reviewed as a "
            "pull request)."
        )

    # The plan says `owner: unassigned` for a topic nobody owns, and writes no owner (761).
    full_registry = load_registry(topics_path, require_owner=False)
    registry = full_registry.topics
    topic = next((t for t in registry if t.name.lower() == topic_name.lower()), None)
    if topic is None:
        raise click.UsageError(
            f"No topic named {topic_name!r} in {topics_path}. Available: "
            + ", ".join(sorted(t.name for t in registry))
        )
    # The Policy this topic's Standard sits under (22, part 2b): its page is
    # offered to the plan beside the topic's own, and a plan that finds
    # nothing to change in it leaves it alone, as it does a Procedure.
    parent = full_registry.policy(topic.policy) if topic.policy else None

    if content_dir is not None:
        wanted = {t.strip().lower() for t in tiers.split(",") if t.strip()} if tiers else None
        _edit_tree_run(
            topic=topic,
            content_dir=content_dir,
            tiers=wanted,
            instruction=instruction,
            do_apply=do_apply,
            yes=yes,
            allow_reader_directed=allow_reader_directed,
            out_dir=out_dir,
            config=budgeted(load_config(), max_cost),
            policy=parent,
        )
        return

    space = (topic.confluence or {}).get("space")
    pages = topic.confluence_pages()
    policy_target = None
    if parent is not None and not any(tier.lower() == "policy" for tier, _ in pages):
        declared = parent.page("confluence")
        if declared and declared[0]:
            policy_target = EditTarget(space=declared[0], title=declared[1], tier="policy")
    if not space or not pages:
        raise click.UsageError(
            f"Topic {topic.name!r} has no `confluence:` block naming its space and "
            "pages, so there is nothing to edit. Add one to the registry:\n"
            "    confluence:\n"
            "      space: ENG\n"
            "      pages:\n"
            '        standard: "<page title>"'
        )

    if tiers:
        wanted = {t.strip().lower() for t in tiers.split(",") if t.strip()}
        pages = [(tier, title) for tier, title in pages if tier.lower() in wanted]
        if not pages:
            raise click.UsageError(
                f"Topic {topic.name!r} declares no pages for tier(s) {tiers!r}. It has: "
                + ", ".join(tier for tier, _ in topic.confluence_pages())
            )

    wiki_targets = [EditTarget(space=space, title=title, tier=tier) for tier, title in pages]
    if policy_target is not None and (not tiers or "policy" in wanted):
        # In front, so the set reads Policy, Standard, Procedure.
        wiki_targets.insert(0, policy_target)
    say(
        f"Topic {topic.name!r} (owner: {topic.owner or 'unassigned'}) — "
        f"{len(wiki_targets)} page(s) in {space}"
        + (f" and {policy_target.space}" if policy_target and policy_target.space != space else "")
    )
    _edit_run(
        targets=wiki_targets,
        instruction=instruction,
        host=host,
        do_apply=do_apply,
        yes=yes,
        allow_macros=allow_macros,
        allow_reader_directed=allow_reader_directed,
        out_dir=out_dir,
        history_dir=history_dir,
        config=budgeted(load_config(), max_cost),
    )


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _as_written(body: str, *, below: bool) -> str:
    """A body as `edit-body` writes it: LF endings and one final newline and,
    `below` a frontmatter, no leading blank line, since a blank line there
    reads back as the frontmatter's (eng3, 15754)."""
    from policyforge.textfile import normalize_newlines

    body = normalize_newlines(body)
    if below:
        body = re.sub(r"\A(?:[^\S\n]*\n)+", "", body)
    return body.rstrip("\n") + "\n"


def _split_frontmatter(text: str) -> tuple[str, str]:
    """`(frontmatter, body)` of `text`, cut where the block that
    `textfile.loads_frontmatter` reads ends, so this command and every reader
    of the file agree on what its frontmatter is (a `----` fence, a space after
    one, a closing fence that ends the file: eng3, 15754). The blank lines
    after the block go with it. `("", text)` when there is no block, as
    `loads_frontmatter` reads an opening fence that is never closed (which
    `edit-body` refuses: `_unclosed`)."""
    from policyforge.textfile import frontmatter_body

    try:
        body = frontmatter_body(text)
    except ValueError:
        return "", text
    if len(body) == len(text):
        return "", text
    body = body.lstrip("\r\n")
    return text[: len(text) - len(body)], body


def _fence(text: str) -> str:
    """The line a reader of frontmatter takes as `text`'s opening fence, as
    written: `---`, `----`, or the `{` that python-frontmatter reads as the
    start of JSON frontmatter (eng3, 1061/16864)."""
    from policyforge.textfile import without_bom

    return without_bom(text).lstrip().split("\n", 1)[0].rstrip()


def _unclosed(text: str) -> str:
    return (
        f"it opens with a frontmatter fence (a `{_fence(text)}` line) that no line "
        "closes, so no reader finds its keys and a new body would be written over "
        "them; close the block or remove the fence."
    )


def _canned(body: str) -> tuple[list[str], int]:
    """A body's canned blocks as written, in order, and how many opens have no
    close: what `edit-body` must find unchanged."""
    from policyforge.content.canned import canned_spans, unclosed_canned_blocks

    lines = body.split("\n")
    return (
        ["\n".join(lines[s.start : s.end + 1]) for s in canned_spans(body)],
        len(unclosed_canned_blocks(body)),
    )


@declares(calls_model=False, writes=("content", "output"))
@cli.command("edit-body")
@click.argument("document")
@click.option(
    "--show",
    is_flag=True,
    help="Print the document's body and the sha256 of its bytes, from one read, "
    "and write nothing: what to edit and what to pass as --expect-sha256.",
)
@click.option(
    "--body-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="A UTF-8 file holding the new body: everything below the frontmatter. "
    "Required unless --show.",
)
@click.option(
    "--expect-sha256",
    help="The sha256 of the document's bytes as they were read. A file that no "
    "longer has them is refused and nothing is written. Required unless --show.",
)
@click.option(
    "--content-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="The content tree. Defaults to `content_dir` in config, then docs/.",
)
@click.option(
    "--history-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=_DEFAULT_HISTORY_DIR,
    help="Where the body before the edit and the body saved are recorded "
    "(default: output/.history).",
)
@click.option("--json", "as_json", is_flag=True, help="Print the outcome as JSON.")
def edit_body_cmd(
    document: str,
    show: bool,
    body_file: Path | None,
    expect_sha256: str | None,
    content_dir: Path | None,
    history_dir: Path,
    as_json: bool,
) -> None:
    """Replace one document's body with a person's own text. No model call.

    DOCUMENT is a path inside the content tree, as `standards/access.md`. The
    frontmatter is the block every engine reader of frontmatter reads, with
    the blank lines after it, and is written back byte for byte; only what is
    below it changes, with LF line endings and no leading blank line. A body
    that is already the file's writes nothing,
    whatever the file's line endings and however many newlines end it. A
    body whose canned blocks (`content.canned`: written from config and the
    registry, and replaced by every build) differ from the file's is refused,
    since the next build would undo that edit, and so is a body the file
    would read back as frontmatter (one that opens with a fenced block, on
    a file with none). The body before the edit,
    unless it is already the latest recorded, and the body saved are recorded
    as the file's body, without those blocks, in the document's history
    stream, as `generate` records its drafts (1020): the saved one read back
    from the file. A document that `generate` wrote is, after an edit,
    one that `build` and `plan` hold as edited by hand: nothing regenerates
    over it unasked. With --show, the body as this command reads it and the
    file's sha256 are printed instead, and nothing is written.
    """
    import json

    from policyforge.cli.program import _history_slug
    from policyforge.history.version_store import record_document, record_written
    from policyforge.textfile import BOM, replace_bytes, unclosed_frontmatter

    if show and (body_file is not None or expect_sha256 is not None):
        raise click.UsageError(
            "--show writes nothing, so it takes no --body-file or --expect-sha256."
        )
    if not show and (body_file is None or expect_sha256 is None):
        raise click.UsageError("--body-file and --expect-sha256 are both required unless --show.")
    if expect_sha256 is not None and not re.fullmatch(
        r"[0-9a-f]{64}", expect_sha256.strip().lower()
    ):
        raise click.UsageError(
            f"--expect-sha256 {expect_sha256!r} is not a sha256 (64 hex digits)."
        )
    root = _content_dir(content_dir).resolve()
    path = (root / document).resolve()

    def refuse(line: str) -> None:
        say(f"Refused: {document}: {line} Nothing was written.", err=True)
        raise SystemExit(1)

    if not path.is_relative_to(root):
        refuse(f"not inside the content tree {root}.")
    relative = path.relative_to(root).as_posix()
    if path.suffix != ".md":
        refuse("not a Markdown (.md) document.")
    if not path.is_file():
        refuse(f"no such document in {root}.")
    held = path.read_bytes()
    if show:
        try:
            shown = _split_frontmatter(held.decode("utf-8"))[1]
        except UnicodeDecodeError as caught:
            say(f"{document}: not UTF-8 ({caught.reason} at byte {caught.start}).", err=True)
            raise SystemExit(1) from None
        if unclosed_frontmatter(held.decode("utf-8")):
            refuse(_unclosed(held.decode("utf-8")))
        if as_json:
            say(json.dumps({"document": relative, "sha256": _sha256(held), "body": shown}))
        else:
            say(shown, nl=False)
        return
    if _sha256(held) != expect_sha256.strip().lower():
        refuse("the file changed since it was read; read it again and make the edit there.")
    try:
        text = held.decode("utf-8")
        given = body_file.read_bytes().decode("utf-8").removeprefix(BOM)
    except UnicodeDecodeError as caught:
        refuse(f"not UTF-8 ({caught.reason} at byte {caught.start}).")
    if unclosed_frontmatter(text):
        # The reader finds no block, so the split would call the whole file
        # body and write the new one over the keys (1052, product's ruling).
        refuse(_unclosed(text))
    frontmatter, body = _split_frontmatter(text)
    # Compared with their line endings folded and one final newline, the
    # form this command writes: a body given back unchanged writes nothing
    # whatever the file's endings (a CRLF checkout), and a body that differs
    # only so is no edit (quality, 15751).
    new_body, old_body = (_as_written(b, below=bool(frontmatter)) for b in (given, body))
    written = new_body != old_body
    if written and _canned(new_body) != _canned(old_body):
        # A canned block is code's: `build` writes it again and `body_digest`
        # leaves it out, so an edit inside one is never held and never kept.
        refuse(
            "the text changes, adds or removes a block written from config and the "
            'registry (a `data-policyforge="canned:..."` block), which the next build '
            "replaces; change the text outside those blocks."
        )
    # The file as it would be written. A closing fence that ends the file gets
    # the newline that ends its line.
    gap = "\n" if frontmatter and not frontmatter.endswith("\n") else ""
    composed = frontmatter + gap + new_body
    if written:
        # Read back as every reader reads it, the file must give this
        # frontmatter and this body: a body that opens with a fenced block, on
        # a file with none, would become the file's frontmatter (eng3, 15771).
        again, again_body = _split_frontmatter(composed)
        if (
            again.rstrip("\r\n") != (frontmatter + gap).rstrip("\r\n")
            or _as_written(again_body, below=bool(again)) != new_body
        ):
            refuse(
                "the text opens with a block every reader takes as the file's "
                f"frontmatter (a `{_fence(new_body)}` line, lines, then a line that "
                "closes it); start it with another line."
            )
        if unclosed_frontmatter(composed):
            # The file would open with a fence no line closes: refused on the
            # next read, by this command too (1052).
            refuse(
                f"the text opens with a `{_fence(new_body)}` line that no line closes, "
                "which every reader takes as a frontmatter fence left open; start it "
                "with another line."
            )
    saved = None
    if written:
        stream = _history_slug(path, text, nothing="Nothing was written.", root=root)
        # The file's bodies without their canned blocks, as `generate` records
        # its drafts in the same stream (1020): the diff `history` shows is the
        # person's change and nothing else, and a body still the latest
        # recorded records nothing.
        record_document(
            history_dir,
            stream,
            text,
            source="replaced-by-edit-body",
            metadata={"path": relative, "replaced_by": "edit-body"},
        )
        # The frontmatter as its bytes were read, then the body; written as a
        # new file moved over the old, so a failed write leaves what was there.
        replace_bytes(path, composed.encode("utf-8"))
        saved = record_written(
            history_dir,
            stream,
            path,
            source="edit-body",
            metadata={"path": relative},
        )
    after = path.read_bytes()
    recorded = (
        f"; recorded as {stream!r} v{saved.version} in {history_dir.as_posix()}"
        if saved is not None
        else ""
    )
    if as_json:
        say(
            json.dumps(
                {
                    "document": relative,
                    "written": written,
                    "sha256_before": _sha256(held),
                    "sha256": _sha256(after),
                    "history": (
                        {"stream": stream, "version": saved.version} if saved is not None else None
                    ),
                }
            )
        )
    elif written:
        # Measured from the bytes written back, not assumed (1052): the file
        # read again must open with the frontmatter's bytes as they were read,
        # and every reader must cut its frontmatter there.
        again_text = after.decode("utf-8")
        kept = frontmatter + gap
        cut = _split_frontmatter(again_text)[0]
        if not frontmatter:
            said = "it has no frontmatter"
        elif again_text.startswith(kept) and cut.rstrip("\r\n") == kept.rstrip("\r\n"):
            said = "its frontmatter is as it was"
        else:
            said = "its frontmatter does not read back as it was; compare it with the history"
        say(f"Wrote the body of {relative}; {said}{recorded}.")
    else:
        say(f"{relative}: the body given is the body the file holds; nothing was written.")


def _edit_tree_run(
    *,
    topic,
    content_dir: Path,
    tiers: set[str] | None,
    instruction: str,
    do_apply: bool,
    yes: bool,
    allow_reader_directed: bool,
    out_dir: Path,
    config: dict,
    policy=None,
):
    """`edit-topic --content-dir`: the same review, written to files.

    Everything between reading and writing is `_edit_run`'s review, called
    rather than copied — the injection refusal, the fenced plan, the rewrite,
    the full diff and every `check_edit` warning. What differs is the edges.
    Documents come from the tree rather than the wiki, only their bodies are
    shown to the model, and on --apply the revision is written back into the
    files with the plan beside each one. No git command is run; the ones that
    would turn this into a pull request are printed.

    No local version history is recorded, unlike the wiki path. The tree is
    under version control, and a second history beside git is the duplication
    P-05 moved provenance out of.
    """
    import re

    from policyforge.edit import tree
    from policyforge.edit.session import EditTarget
    from policyforge.llm import ledger

    if not content_dir.exists():
        raise click.UsageError(f"No content tree at {content_dir}.")

    selection = tree.select_topic_files(content_dir, topic, tiers=tiers, policy=policy)
    if selection.ambiguous:
        detail = "\n".join(
            f"  {tier}: {', '.join(paths)}" for tier, paths in selection.ambiguous.items()
        )
        raise click.UsageError(
            f"More than one file in {content_dir} claims a tier of {topic.name!r}:\n"
            f"{detail}\nEditing one would leave the other saying the old thing. Remove "
            "the duplicate, or fix its `topic:` or `confluence.title` frontmatter."
        )
    if not selection.files:
        raise click.UsageError(
            f"No file in {content_dir} belongs to topic {topic.name!r}. A file belongs "
            "to a topic when its frontmatter says `topic: <name>`, or when its "
            "`confluence.title` matches a page the registry declares for that tier — "
            "which is what `policyforge pull` writes."
        )

    files_by_target: dict[int, tree.TreeFile] = {}
    targets = []
    # What each file says it is (#327, CR-02): the frontmatter used to be
    # dropped here, so a licensed Standard went to whatever model was set.
    classes: dict[str, str] = {}
    for tier, tree_file in selection.files.items():
        text = tree_file.path.read_text(encoding="utf-8")
        classes[tree_file.relative] = _declared_class(text)
        _frontmatter, body = tree.split_frontmatter(text)
        # A segment Procedure is edited at the Procedure's altitude (#200).
        target = EditTarget(
            space="",
            title=tree_file.title or tree_file.relative,
            tier=tree.base_tier(tier),
            original=body,
        )
        files_by_target[id(target)] = tree_file
        targets.append(target)
        say(f"Read {tree_file.relative} ({tier}; matched by {tree_file.matched_by})")

    say(
        f"Topic {topic.name!r} (owner: {topic.owner or 'unassigned'}) — "
        f"{len(targets)} file(s) in {content_dir}"
    )

    _refuse_reader_directed(targets, allow_reader_directed)
    _plan_review(targets, instruction, config)

    slugs = {id(t): re.sub(r"[^a-z0-9]+", "-", t.title.lower()).strip("-") for t in targets}
    # One scope for the run's model calls, carrying the most guarded class of
    # the files they read: the plans of one tier are made with the others in
    # view, so a call can carry any of them (#327). The wrapper decides every
    # call against it, before anything is written.
    klass, why = _most_guarded(classes)
    with _edit_scope(f"edit/{topic.name}", klass, why), ledger.run():
        provider = get_provider(config)
        publishable = _review_edits(
            targets, instruction, provider, config=config, out_dir=out_dir, slugs=slugs, words=_TREE
        )
    if not publishable:
        return

    if do_apply:
        paths = [files_by_target[id(o.target)].path for o in publishable]
        dirty = tree.uncommitted(paths, cwd=content_dir)
        if dirty is None:
            say(
                "WARNING: could not ask git whether these files have uncommitted "
                "changes. If they do, the model's edit and yours will land in one "
                "diff and a reviewer cannot tell them apart."
            )
        elif dirty:
            raise click.UsageError(
                "These files have uncommitted changes:\n"
                + "\n".join(f"  {path}" for path in dirty)
                + "\nCommit or stash them first. Written on top, the model's edit and "
                "the uncommitted change would be one diff, and the person reviewing "
                "the pull request could not tell which change the plan made. A file "
                "you have just pulled counts — commit the pull, then edit."
            )

    if not _confirm_edits(
        publishable,
        do_apply=do_apply,
        yes=yes,
        dry_run=(
            f"\nDry run — no file in {content_dir} changed. Re-run with --apply to "
            f"write {len(publishable)} file(s)."
        ),
        prompt="Write edits to",
    ):
        return

    import json

    written, failed = [], []
    for outcome in publishable:
        tree_file = files_by_target[id(outcome.target)]
        try:
            tree.write_revision(tree_file, outcome.revised)
        except tree.TreeEditError as exc:
            failed.append((tree_file, str(exc)))
            continue
        # The plan goes beside the document and into the pull request with
        # it: what was asked, what the model intended, and what it declined.
        plan_path = tree_file.path.with_suffix(".plan.json")
        write_text_lf(plan_path, json.dumps(outcome.plan.as_record(), indent=2) + "\n")
        written.append((tree_file, plan_path))
        say(f"Wrote {tree_file.relative} (plan: {plan_path.name})")

    if written:
        say("")
        say(
            tree.git_instructions(
                branch=tree.suggest_branch(topic.name, instruction),
                files=[tree.display_path(f.path, cwd=content_dir) for f, _ in written],
                plans=[tree.display_path(p, cwd=content_dir) for _, p in written],
                topic_name=topic.name,
                instruction=instruction,
            )
        )

    if failed:
        say("")
        for tree_file, message in failed:
            say(f"FAILED {tree_file.relative}: {message}")
        raise SystemExit(1)


def check_inputs(root: Path, *, synthesis_dir: Path, topics_path: Path | None) -> dict[str, str]:
    """What `check --out` records and `plan` compares (984), each whole:
    - the content tree, the synthesis directory, and the registry
      (`DEFAULT_TOPICS_PATH` where none is named, as `check_project` reads it);
    - every catalog on disk, since the citation, quote and license checks read
      them all (`reports.catalogs_on_disk_digest`);
    - what the boundary reads around the content tree, which is where
      `public_manifests_where_no_catalog_can_be` looks;
    - each `controls.json` the unmarked-catalog scan reads under the working
      directory (`project_catalog_files`), with what the boundary reads around it;
    - the breakdown files (`frameworks.elements.DEFAULT_ELEMENTS_DIR`), since a
      statement with an accepted set is measured element by element (983);
      accepting, withdrawing or editing a set changes the findings;
    - and the rest `reports.report_inputs` takes for every report."""
    from policyforge.content.checks.boundary import project_catalog_files
    from policyforge.content.inputs import digest
    from policyforge.frameworks.elements import DEFAULT_ELEMENTS_DIR
    from policyforge.reports import (
        catalogs_on_disk_digest,
        path_digest,
        report_inputs,
        surroundings_digest,
    )
    from policyforge.topics.registry import DEFAULT_TOPICS_PATH

    config = load_config_or_empty()
    project = Path.cwd()
    found = report_inputs(
        "check",
        config=config,
        files={
            "content": root,
            "synthesis": synthesis_dir,
            "topics": topics_path or DEFAULT_TOPICS_PATH,
        },
    )
    found["catalogs-on-disk"] = catalogs_on_disk_digest(config)
    found["elements"] = path_digest(DEFAULT_ELEMENTS_DIR)
    found["content-surroundings"] = surroundings_digest(root)
    found["project-catalogs"] = digest(
        {
            relative.as_posix(): [
                path_digest(project / relative),
                surroundings_digest(project / relative),
            ]
            for relative in project_catalog_files(project)
        }
    )
    return dict(sorted(found.items()))


@declares(calls_model=True, writes=("output",))
@cli.command("check")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to check. Defaults to `zardoz.content_dir`, else docs/.",
)
@click.option(
    "--synthesis-dir",
    default=Path("output/synthesis"),
    type=click.Path(path_type=Path),
    help="Where the synthesis files live, for the dropped-citation check. "
    "Skipped if the directory isn't there.",
)
@click.option(
    "--topics",
    "topics_path",
    default=None,
    type=click.Path(path_type=Path),
    help="The topic registry the Policy grouping is checked against "
    "(default: config/topics.yaml, skipped if it isn't there).",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Treat warnings as failures too. For a repo that has finished migrating.",
)
@click.option(
    "--entail",
    is_flag=True,
    help="Also ask a model whether each cited obligation is actually carried by "
    "the synthesis requirements it cites. Costs one call per cited obligation, "
    "printed before anything runs. Reported only -- never changes the exit code.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the findings and summary as JSON instead of a text report.",
)
@report_out_option("check")
def check_cmd(
    content_dir: Path | None,
    synthesis_dir: Path,
    topics_path: Path | None,
    strict: bool,
    entail: bool,
    as_json: bool,
    out: Path | None,
):
    """Check the content tree before anything is published.

    Entirely offline, so it runs on a pull request from a fork with no
    credentials - which is where you want it. Catches the mistakes that
    survive review and fail later: two files claiming one Confluence page,
    a link to a document somebody renamed, a rewrite that dropped the
    framework citations a document exists to carry.

    With --out, the findings go to that file as JSON, under a header naming
    what they were made from (`policyforge plan` compares it); the exit code
    is the same as without it.
    """
    import json as json_mod

    from policyforge.content.check import CheckRefused, check_project

    if (as_json or out is not None) and entail:
        given = "--json" if as_json else "--out"
        raise click.UsageError(
            f"--entail prints its own report, not JSON; drop --entail or {given}."
        )

    root = _content_dir(content_dir)
    try:
        report, licenses = check_project(
            root,
            config=load_config_or_empty(),
            named=content_dir is not None,
            synthesis_dir=synthesis_dir,
            topics_path=topics_path,
        )
    except CheckRefused as exc:
        raise click.UsageError(str(exc)) from exc
    if out is not None:
        from policyforge.reports import write_report

        write_report(
            out,
            "check",
            json_mod.loads(report.as_json()),
            check_inputs(root, synthesis_dir=synthesis_dir, topics_path=topics_path),
        )
        say(f"Wrote the check report -> {out.as_posix()}")
    if licenses is None:
        if out is None and as_json:
            say(report.as_json())
        elif out is None:
            say("0 documents, nothing drafted yet: run build or generate")
        return

    if out is None:
        say(report.as_json() if as_json else report.format_report())

    if entail:
        _report_entailment(root, synthesis_dir)

    # Deliberately after the entailment report and deliberately ignoring it.
    # A model's verdict can differ between runs on identical input; a
    # malformed document cannot. Putting the first behind this number would
    # change what a non-zero exit means for every caller already relying on
    # it -- including `--strict`, which promotes warnings to a failure and so
    # would promote an opinion too.
    if not report.ok or not licenses.ok or (strict and report.warnings):
        raise SystemExit(1)


@contextmanager
def _edit_scope(subject: str, klass: str | None, why: str):
    """The edit commands' ledger scope (#327, CR-02): rows name `site=edit`
    and the subject, and carry the class. A refusal from the wrapper leaves
    as itself, before anything is written, for the CLI group to report."""
    from policyforge.llm import ledger

    with ledger.about(subject, site="edit", content_class=klass) as scope:
        scope.content_reason = why
        yield scope


def _declared_class(text: str) -> str:
    """The content class a markdown file's frontmatter states, or "" (#327).
    A file whose frontmatter won't parse states none."""

    from policyforge.content.provenance import declared_content_class
    from policyforge.textfile import loads_frontmatter

    try:
        return declared_content_class(dict(loads_frontmatter(text).metadata))
    except Exception:  # noqa: BLE001 - the YAML parser raises several types
        return ""


def _most_guarded(said: dict[str, str]) -> tuple[str | None, str]:
    """`(class, reason)` for a call that sends all of `said` ({what: class}):
    the most guarded class, named by what stated it (#327). (None, "") when
    nothing is stamped.

    A value that isn't a known class reads as licensed (#336,
    `provenance.stamped_class`), and each such document gets one warning on
    stderr naming it and the value, so a typo is visible.
    """
    from policyforge.content.provenance import carried_content_class, stamped_class, unknown_stamp

    for what, value in said.items():
        if unknown := unknown_stamp(value):
            say(
                f"Warning: {what} says content_class: {unknown!r}, which isn't a known class, "
                "so it is read as licensed.",
                err=True,
            )
    klass = carried_content_class(said.values())

    def reason(what: str, value: str) -> str:
        unknown = unknown_stamp(value)
        if unknown:
            return f"{what} says content_class: {unknown!r} (not a known class, read as {klass})"
        return f"{what} says content_class: {klass}"

    why = next((reason(w, v) for w, v in said.items() if stamped_class(v) == klass), "")
    return klass, why


def _entailment_class(doc, synthesis: str) -> tuple[str | None, str]:
    """The class of what the judge is sent for `doc`, and what said so (#327).

    The most guarded of the document's own stamp and its synthesis's: the
    judge is sent passages from both.
    """
    from policyforge.content.provenance import declared_content_class

    return _most_guarded(
        {
            doc.relative_path: declared_content_class(doc.metadata),
            f"the synthesis for {doc.relative_path}": _declared_class(synthesis),
        }
    )


def _report_entailment(root: Path, synthesis_dir: Path) -> None:
    """Judge cited obligations against their premises, and say what it costs first.

    **The count is exact rather than estimated**: it is the number of cited
    obligations that have a premise to judge, computed without calling
    anything. A price per call would be a guess -- it depends on the model
    and on how long each requirement is -- and a number nobody can stand
    behind is worse than the count itself.
    """
    from policyforge.content.grounding import judgeable, ungrounded
    from policyforge.content.tree import load_content_tree
    from policyforge.entail import get_entailer

    config = load_config_or_empty()
    entailer = get_entailer(config)
    if entailer is None:
        say("")
        say("Entailment: no judge configured — set `entail.provider` and `entail.model`.")
        return
    if not synthesis_dir.exists():
        say("")
        say(f"Entailment: no synthesis at {synthesis_dir}, so nothing to judge against.")
        return

    documents, _ = load_content_tree(root)
    work = []
    for doc in documents:
        source = synthesis_dir / f"{doc.slug}.md"
        if not source.exists():
            continue
        synthesis = source.read_text(encoding="utf-8")
        work.append((doc, synthesis, len(judgeable(doc.body, synthesis))))

    total = sum(count for _, _, count in work)
    say("")
    say(f"Entailment: {total} cited obligation(s) to judge, one model call each.")
    if not total:
        return

    from policyforge.llm import ledger
    from policyforge.llm.boundary import BoundaryViolation

    findings = 0
    for doc, synthesis, count in work:
        if not count:
            continue
        # Each document's judge calls under their own scope, carrying the most
        # guarded class of what they send: the document's passages and the
        # synthesis's requirements (#327, CR-03). The judge's wrapper decides
        # against it; a refusal is not an opinion, so it fails the command.
        klass, why = _entailment_class(doc, synthesis)
        with ledger.about(doc.relative_path, site="entail", content_class=klass) as scope:
            scope.content_reason = why
            try:
                for finding in ungrounded(doc.body, synthesis, entailer):
                    findings += 1
                    say(f"  {doc.relative_path}: {finding}")
            except BoundaryViolation as exc:
                raise BoundaryViolation(
                    f"Entailment stopped at {doc.relative_path}:\n{exc}"
                ) from exc
    if not findings:
        say("  Every cited obligation is carried by what it cites.")
    say("  These are opinions, and do not affect the exit code.")


#: The two stores `publish`, `wiki-drift` and `pull` can talk to. Spelled
#: with a hyphen on the command line and with an underscore in frontmatter,
#: because one is a flag and the other is a YAML key; `github_wiki.py` holds
#: both spellings so they cannot drift apart.
TARGETS = ("confluence", "github-wiki")


def _target_kind(target: str | None, config: dict) -> str:
    """Which store this run publishes to: the flag, else config, else Confluence."""
    return target or str((config.get("publish") or {}).get("target") or "confluence")


def _wiki_publisher(config: dict, *, repository: str, allow_public: bool, token_env: str = ""):
    """The GitHub-wiki adapter, with the wiki's visibility already asked.

    Visibility is resolved here rather than inside the adapter so that one
    question is asked once per run, and so the answer — including "could not
    tell" — is on the plan's first line whatever happens afterwards.
    """
    from policyforge.export._wiki_auth import repository_visibility
    from policyforge.export.github_wiki import GitHubWikiPublisher

    block = (config.get("publish") or {}).get("github_wiki") or {}
    name = repository or str(block.get("repository") or "")
    if not name or name.count("/") != 1:
        raise click.UsageError(
            "No GitHub wiki repository. Pass --repository owner/name, or add one to "
            "config/config.yaml:\n"
            "    publish:\n"
            "      target: github-wiki\n"
            "      github_wiki:\n"
            "        repository: acme/security-policies"
        )

    # The flag wins over config, because a CI job has no config file and
    # names its secret on the command line — the variable *name*, never the
    # token, which stays in the environment.
    token_env = token_env or str(block.get("token_env") or "")
    # A --token-env name is one config didn't know when it loaded `.env`.
    from policyforge.config import load_project_dotenv

    load_project_dotenv(config, also=(token_env,))
    owner, repo = name.split("/")
    return GitHubWikiPublisher(
        name,
        # Under output/, which is gitignored and outside the Docker build
        # context, so a wiki clone never lands in a tracked tree or an image.
        workdir=Path("output") / ".wiki" / f"{owner}-{repo}",
        token_env=token_env,
        public=repository_visibility(name, token_env),
        allow_public=allow_public,
    )


def _publisher_for(
    kind: str,
    config: dict,
    *,
    host: str = "",
    repository: str = "",
    allow_public: bool = False,
    token_env: str = "",
    parent: str = "",
):
    """The adapter for this run, or a usage error naming what is missing.
    `parent` is the Confluence page new pages go under, which only `publish`
    passes."""
    if kind == "github-wiki":
        return _wiki_publisher(
            config, repository=repository, allow_public=allow_public, token_env=token_env
        )

    from policyforge.export.publisher import ConfluencePublisher

    if not host:
        raise click.UsageError(
            "No Confluence host. Pass --host, or add one to config/config.yaml:\n"
            "    zardoz:\n"
            "      host: https://yourorg.atlassian.net/wiki"
        )
    return ConfluencePublisher(host=host, parent=parent, config=config)


def _confluence_parent(config: dict) -> str:
    """`publish.confluence.parent`: the page new pages are created under, as
    a page id or a title; "" when config names none."""
    block = (config.get("publish") or {}).get("confluence") or {}
    if not isinstance(block, dict):
        raise click.UsageError("publish.confluence is a mapping, such as `parent: <page>`.")
    parent = block.get("parent")
    if parent is None:
        return ""
    # YAML reads `parent: 12345` as an int and `parent: yes` as a bool.
    if isinstance(parent, bool) or not isinstance(parent, (str, int)):
        raise click.UsageError(
            "publish.confluence.parent is a page id or a page title, not "
            f"{type(parent).__name__} {parent!r}."
        )
    return str(parent).strip()


def _refuse_public_wiki(publisher) -> None:
    """A public wiki needs saying yes to, and unknown counts as public."""
    from policyforge.export.github_wiki import GitHubWikiPublisher

    if not isinstance(publisher, GitHubWikiPublisher):
        return
    if publisher.public is False or publisher.allow_public:
        return

    say(publisher.plan_header())
    raise click.UsageError(
        "This wiki is public, or its visibility could not be determined, and "
        "publishing would put your documents where anyone can read them. Pass "
        "--allow-public once you have decided that is what you want. Documents "
        "carrying licensed catalog content are never published to a public wiki, "
        "with or without that flag."
    )


def _record_published(kind: str, doc, result, live) -> None:
    """`published.<kind>` in the file just published (product's ruling on
    984, Q2): where the page is, the id and version the fetch before the
    write saw (none for a page this run created; the stores' writers return
    only the page's URL, so the version the write made is not known here),
    the sha256 of the body this run published from, and when. A file the record can't be
    written to is named, and the page stays published."""
    from datetime import UTC, datetime

    from policyforge.content.provenance import body_published_digest, record_published

    try:
        record_published(
            doc.path,
            kind,
            {
                "location": result.space,
                "title": result.title,
                "url": result.url,
                "page_id": live.page_id if live is not None else "",
                "replaced_version": live.version if live is not None else "",
                "body_sha256": body_published_digest(doc.body),
                "published_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        say(
            f"WARNING: {doc.relative_path} was published, and the record of it was not "
            f"written to the file: {exc}"
        )


@declares(calls_model=False, writes=("content", "confluence", "wiki"))
@cli.command("publish")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to publish from.",
)
@click.option("--host", default="", help="Confluence base URL. Defaults to `zardoz.host`.")
@click.option(
    "--target",
    default=None,
    type=click.Choice(TARGETS),
    help="Which store to publish to. Defaults to `publish.target`, else confluence.",
)
@click.option(
    "--repository",
    default="",
    help="GitHub wiki repository as owner/name. Defaults to `publish.github_wiki.repository`.",
)
@click.option(
    "--token-env",
    default="",
    help="Name of the environment variable holding the GitHub token. Defaults to "
    "`publish.github_wiki.token_env`; without either, git uses your credential helper.",
)
@click.option(
    "--allow-public",
    is_flag=True,
    help="Publish to a wiki that is public, or whose visibility could not be "
    "determined. Licensed catalog content is never published to a public wiki "
    "whether or not this is passed.",
)
@click.option(
    "--only",
    default="",
    help="Only publish documents whose path contains this substring, so a CI job "
    "can republish just what a merge touched.",
)
@click.option("--apply", "apply_", is_flag=True, help="Actually publish. Without it, plan only.")
@click.option(
    "--allow-macros",
    is_flag=True,
    help="Publish over pages using macros this tool cannot round-trip. This "
    "flattens them; do not pass it to get past a skip you haven't read.",
)
@click.option(
    "--overwrite-wiki-changes",
    is_flag=True,
    help="Overwrite pages changed on the wiki since this tool last wrote them. That "
    "destroys the change; pull it and review instead unless you have decided otherwise.",
)
@click.option(
    "--allow-secret-findings",
    is_flag=True,
    help="Allow publishing documents that contain secret findings.",
)
@retired_force(
    "--overwrite-wiki-changes",
    "to overwrite pages changed on the wiki since this tool last wrote them",
)
def publish_cmd(
    content_dir: Path | None,
    host: str,
    target: str | None,
    repository: str,
    token_env: str,
    allow_public: bool,
    only: str,
    apply_: bool,
    allow_macros: bool,
    overwrite_wiki_changes: bool,
    allow_secret_findings: bool = False,
):
    """Publish the content tree to the pages its frontmatter declares.

    Each document names its own destination, so the file-to-page mapping
    lives in the repository under review rather than in a workflow argument.
    A document with no `confluence:` block is not published, which is how a
    draft stays a draft.

    A page somebody edited on the wiki since this tool last wrote it is not
    overwritten: it is reported as moved and the run exits non-zero, so a CI
    job fails where it would otherwise have destroyed the edit in silence.

    On Confluence, a new page goes under the page `publish.confluence.parent`
    names in config (a page id, or a title in the document's space), or at
    the space root when it names none. A page that already exists is not
    moved. If a new page's space has no such page, or more than one, the
    run is refused before anything is written, and exits non-zero.

    Plans by default and writes nothing; pass --apply once you have read it.
    """
    from policyforge.content.tree import load_content_tree
    from policyforge.export.publisher import publish_documents

    root = _content_dir(content_dir)
    if not root.exists():
        raise click.UsageError(f"No content directory at {root}.")

    config = load_config_or_empty()
    kind = _target_kind(target, config)
    publisher = _publisher_for(
        kind,
        config,
        host=_zardoz_setting(config, "host", host) if kind == "confluence" else "",
        repository=repository,
        allow_public=allow_public,
        token_env=token_env,
        parent=_confluence_parent(config) if kind == "confluence" else "",
    )
    _refuse_public_wiki(publisher)

    documents, problems = load_content_tree(root)

    from policyforge.secrets import scan_document

    # Scanned: what this run would publish, the same `--only` population
    # `publish_documents` takes, less the drafts with no destination in this
    # store. A draft is never sent, so its finding is `check`'s warning, not
    # a refusal of everyone else's pages (#139).
    in_scope = [
        doc
        for doc in documents
        if (not only or only in doc.relative_path) and publisher.location(doc)
    ]
    secret_findings = []
    for doc in in_scope:
        secret_findings.extend(scan_document(doc))
    if secret_findings:
        if not allow_secret_findings:
            detail = "\n".join(f"  {f}" for f in secret_findings)
            raise click.UsageError(
                f"Refusing to publish: secret findings detected:\n{detail}\n"
                "Re-run with --allow-secret-findings to publish anyway."
            )
        say(f"Allowed {len(secret_findings)} secret finding(s).")

    report = publish_documents(
        publisher,
        documents,
        problems,
        dry_run=not apply_,
        allow_unsupported=allow_macros,
        only=only,
        force=overwrite_wiki_changes,
        on_written=lambda doc, result, live: _record_published(kind, doc, result, live),
    )
    say(report.format_report())
    # A moved page fails the run even when others published. Exiting 0 would
    # let a CI job go green while an edit sat on the wiki unpulled — the
    # silent case this check exists to end. An unplaced new page refuses the
    # run for the same reason: green while the page never appears.
    if report.moved or report.unplaced or (report.skipped and not report.published):
        raise SystemExit(1)


@declares(calls_model=False, writes=("nothing",))
@cli.command("wiki-drift")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to compare against.",
)
@click.option("--host", default="", help="Confluence base URL. Defaults to `zardoz.host`.")
@click.option(
    "--target",
    default=None,
    type=click.Choice(TARGETS),
    help="Which store to compare against. Defaults to `publish.target`, else confluence.",
)
@click.option(
    "--repository",
    default="",
    help="GitHub wiki repository as owner/name. Defaults to `publish.github_wiki.repository`.",
)
@click.option(
    "--token-env",
    default="",
    help="Name of the environment variable holding the GitHub token. Defaults to "
    "`publish.github_wiki.token_env`; without either, git uses your credential helper.",
)
@click.option(
    "--only",
    default="",
    help="Only look at documents whose path contains this substring.",
)
@click.option(
    "--fail-on-change",
    is_flag=True,
    help="Exit non-zero when any page has moved, so a scheduled run is the notification.",
)
def wiki_drift_cmd(
    content_dir: Path | None,
    host: str,
    target: str | None,
    repository: str,
    token_env: str,
    only: str,
    fail_on_change: bool,
):
    """Which published pages changed on the wiki since this tool wrote them.

    The question a policy owner asks before a review cycle. `publish` answers
    it too, but only as the reason it refused to write, which is the wrong
    moment to find out. This writes nothing and prints the `pull` command
    that would bring each edit into the repository as a reviewable diff.

    A page whose body already says what the repository says is in sync,
    whoever wrote its latest version.
    """
    from policyforge.content.tree import load_content_tree
    from policyforge.export.publisher import drift_documents

    root = _content_dir(content_dir)
    if not root.exists():
        raise click.UsageError(f"No content directory at {root}.")

    config = load_config_or_empty()
    kind = _target_kind(target, config)
    publisher = _publisher_for(
        kind,
        config,
        host=_zardoz_setting(config, "host", host) if kind == "confluence" else "",
        repository=repository,
        token_env=token_env,
    )

    documents, _ = load_content_tree(root)
    report = drift_documents(publisher, documents, only=only)
    say(report.format_report())
    if fail_on_change and report.moved:
        raise SystemExit(1)


@declares(calls_model=False, writes=("content",))
@cli.command("pull")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree to write into.",
)
@click.option("--host", default="", help="Confluence base URL. Defaults to `zardoz.host`.")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=click.Path(path_type=Path),
    help="Registry whose declared pages to pull. Ignored if --title is given.",
)
@click.option(
    "--target",
    default=None,
    type=click.Choice(TARGETS),
    help="Which store to pull from. Defaults to `publish.target`, else confluence.",
)
@click.option(
    "--repository",
    default="",
    help="GitHub wiki repository as owner/name. Defaults to `publish.github_wiki.repository`.",
)
@click.option(
    "--token-env",
    default="",
    help="Name of the environment variable holding the GitHub token. Defaults to "
    "`publish.github_wiki.token_env`; without either, git uses your credential helper.",
)
@click.option("--space", default="", help="Pull one page: its space key (Confluence only).")
@click.option("--title", default="", help="Pull one page: its exact title.")
@click.option(
    "--tier",
    default="standard",
    type=click.Choice(["policy", "standard", "procedure", "plan"]),
    show_default=True,
    help="Tier for a single --title pull, which decides where it lands.",
)
@click.option(
    "--apply", "apply_", is_flag=True, help="Actually write files. Without it, plan only."
)
@click.option(
    "--allow-macros",
    is_flag=True,
    help="Pull pages whose macros would not survive a later publish. The file "
    "will look correct and destroy them the first time it is published.",
)
def pull_cmd(
    content_dir: Path | None,
    host: str,
    target: str | None,
    repository: str,
    token_env: str,
    topics_path: Path,
    space: str,
    title: str,
    tier: str,
    apply_: bool,
    allow_macros: bool,
):
    """Bring live Confluence pages down into the tree as markdown.

    The way back. Somebody will edit the wiki directly - that is what a wiki
    is for - and without this, every such edit is either lost on the next
    publish or quietly makes the repo wrong. Pulling turns it into a diff on
    a branch.

    Pages using macros this tool cannot round-trip are refused rather than
    written, because the file would look correct and destroy them on the
    first publish.
    """
    from policyforge.export.publisher import pull_documents
    from policyforge.export.pull import pages_from_registry, target_path
    from policyforge.topics.registry import load_registry

    root = _content_dir(content_dir)

    config = load_config_or_empty()
    kind = _target_kind(target, config)
    publisher = _publisher_for(
        kind,
        config,
        host=_zardoz_setting(config, "host", host) if kind == "confluence" else "",
        repository=repository,
        token_env=token_env,
    )

    if title:
        # A wiki page needs no space: the repository is the container, and it
        # comes from config or --repository. That is why the reconcile
        # command a wiki prints names only a title.
        if kind == "confluence" and not space:
            raise click.UsageError("--title needs --space to say which space to look in.")
        targets = [(space or publisher.repository, title, tier)]
    else:
        try:
            targets = pages_from_registry(
                load_registry(topics_path, require_owner=False), kind=kind
            )
        except FileNotFoundError:
            raise click.UsageError(
                f"No topic registry at {topics_path}, and no --title given, so there is "
                "nothing to pull. Name a page with --title, or declare your "
                "pages in the registry."
            ) from None
        if not targets:
            raise click.UsageError(
                f"No topic or Policy declares a `{kind}:` block, so there are no pages to pull."
            )

    say(f"Pulling {len(targets)} page(s) into {root}")
    report = pull_documents(
        publisher,
        targets,
        root=root,
        target_path=target_path,
        dry_run=not apply_,
        allow_unsupported=allow_macros,
    )
    say("")
    say(report.format_report())
    if report.refused:
        raise SystemExit(1)


@declares(calls_model=False, writes=("output",))
@cli.command("attest")
@click.argument("target", required=False, type=click.Path(exists=True, path_type=Path))
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Markdown content tree the documents belong to. Defaults to "
    "`zardoz.content_dir`, else docs/. A directory TARGET is its own tree.",
)
@controls_option("Path to a controls.json the citations are resolved against. Repeatable.")
@click.option(
    "--synthesis-dir",
    default=Path("output/synthesis"),
    type=click.Path(path_type=Path),
    help="Where the synthesis files live, for the dropped-citation line.",
)
@click.option(
    "--out-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Where the pages are written (default: output/attestations).",
)
@click.option(
    "--allow-unstamped",
    is_flag=True,
    help="Write a page for a document with no provenance stamp; its first line says so.",
)
def attest_cmd(
    target: Path | None,
    content_dir: Path | None,
    controls_paths,
    synthesis_dir: Path,
    out_dir: Path | None,
    allow_unstamped: bool,
):
    """Write one page per document saying what made it: the models and
    provider its stamp records, the ledger rows of that generation, the
    catalogs it cites and their provenance, its citations resolved, what
    `check` finds dropped or weakened, and its edits since generation.

    TARGET is a document or a directory of them; without it, the whole
    content tree. No model is called and nothing leaves this machine. Pages
    go under output/attestations/<tier>/<slug>.md and each is recorded in
    .history. A document with no stamp, or a citation no loaded catalog
    resolves, refuses the run before anything is written.
    """
    from policyforge.content import attestation
    from policyforge.llm import boundary, ledger
    from policyforge.topics.satisfies import documents_evidence, selected_documents

    config = load_config_or_empty()
    if target is not None and target.is_dir():
        root, paths = target, ()
    else:
        root, paths = _content_dir(content_dir), ((target,) if target is not None else ())
    unread: list = []
    try:
        selected = selected_documents(root, paths=paths, every=not paths, on_problem=unread.append)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if unread:
        for path, reason in unread:
            say(f"Could not read {path}: {reason}", err=True)
        raise click.ClickException(
            f"{len(unread)} document(s) in {root} could not be read, so they can't be "
            "attested. Nothing was written."
        )

    controls_paths = resolve_catalogs(controls_paths)
    catalogs = attestation.loaded_catalogs(controls_paths)
    evidences = documents_evidence(selected, load_catalogs(controls_paths), [])
    log = ledger.ledger_path(config)
    records = ledger.load(log) if log.exists() else None
    try:
        ceilings = boundary.ceilings(config)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    pages, refused = [], []
    for doc, evidence in zip(selected, evidences, strict=True):
        try:
            pages.append(
                (
                    doc,
                    attestation.page(
                        doc,
                        evidence=evidence,
                        catalogs=catalogs,
                        records=records,
                        ledger_path=log,
                        ceilings=ceilings,
                        synthesis_dir=synthesis_dir,
                        history_dir=_DEFAULT_HISTORY_DIR,
                        allow_unstamped=allow_unstamped,
                    ),
                )
            )
        except attestation.AttestRefusal as exc:
            refused.append(str(exc))
    if refused:
        for line in refused:
            say(line, err=True)
        raise click.ClickException(
            f"{len(refused)} of {len(selected)} document(s) refused. Nothing was written."
        )

    out = out_dir or attestation.DEFAULT_OUT_DIR
    for doc, text in pages:
        written = attestation.write(doc, text, out, _DEFAULT_HISTORY_DIR)
        say(f"Wrote {written}")
    say(f"{len(pages)} attestation(s) under {out}, each recorded in {_DEFAULT_HISTORY_DIR}.")
