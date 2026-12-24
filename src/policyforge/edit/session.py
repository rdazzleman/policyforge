"""One editing run over one or more Confluence pages.

`edit-topic` edits a topic's whole Policy/Standard/Procedure set from one
instruction (a single page, until 1.9, was `edit-confluence`). Every run
wants the same sequence — fetch, refuse anything unsafe, plan, rewrite,
check — so it lives here once.

The multi-page case is not three single-page runs in a loop. Two things make
it different:

* **The tiers absorb a change differently.** A cadence change belongs in the
  Standard and the Procedure and usually not in the Policy at all. Each
  planner call is told which tier it is looking at and that the siblings
  exist, so the same edit isn't pasted into all three at the wrong altitude.
* **Nothing publishes until everything is ready.** Every page is fetched,
  planned and rewritten before any of them is written back, so a failure
  part-way through leaves the whole set untouched rather than half-edited.
  Confluence has no cross-page transaction, so this narrows the window
  rather than closing it — a failure *during* the publish loop is reported
  page by page, naming exactly what landed and what didn't.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from policyforge.content.canned import restore_blocks, strip_canned_blocks
from policyforge.edit.apply import (
    EditCheck,
    apply_edit_plan,
    check_edit,
    detect_unsupported_macros,
    rewrite_input_tokens,
    rewrite_requests,
)
from policyforge.edit.plan import EditPlan, build_edit_plan, plan_input_tokens
from policyforge.llm.base import LLMProvider


@dataclass
class EditTarget:
    """One page in an editing run."""

    space: str
    title: str
    tier: str = ""
    #: Populated by `fetch_targets`.
    page_id: str = ""
    version: int = 0
    webui_url: str = ""
    original: str = ""
    unsupported_macros: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.title} ({self.tier})" if self.tier else self.title


@dataclass
class EditOutcome:
    """What planning and rewriting produced for one target."""

    target: EditTarget
    plan: EditPlan
    revised: str = ""
    check: EditCheck | None = None

    @property
    def has_changes(self) -> bool:
        return bool(self.revised) and not (self.check and self.check.unchanged)


def fetch_targets(targets: list[EditTarget], *, host: str) -> list[EditTarget]:
    """Fetch each target's current content and note any macros that wouldn't
    survive a round trip. Does not decide what to do about them — the caller
    owns that policy."""
    from policyforge.export.confluence_importer import convert_page, fetch_confluence_page

    for target in targets:
        page = fetch_confluence_page(space=target.space, title=target.title, host=host)
        target.page_id = page.id
        target.title = page.title
        target.version = page.version
        target.webui_url = page.webui_url
        target.unsupported_macros = detect_unsupported_macros(page.storage_body)
        target.original = convert_page(page.storage_body, title=page.title)
    return targets


def review_estimate(targets: list[EditTarget], instruction: str) -> tuple[int, int]:
    """(requests, input tokens) of a review that plans every target and rewrites one section of
    each, for the spend plan before the first call (828).

    Not a bound: how many sections a plan names isn't known until it is back. Pricing every
    section instead would refuse runs that cost a small part of that figure. The wrapper stops a
    run that passes the ceiling, so what this leaves out is stopped, not unmetered.
    """
    input_tokens = 0
    for target in targets:
        bare = strip_canned_blocks(target.original)
        input_tokens += plan_input_tokens(
            instruction,
            bare,
            page_title=target.title,
            tier=target.tier,
            sibling_titles=_siblings(target, targets),
        )
        input_tokens += rewrite_input_tokens(bare)
    return 2 * len(targets), input_tokens


def _siblings(target: EditTarget, targets: list[EditTarget]) -> list[str]:
    return [t.label for t in targets if t is not target]


def plan_targets(
    targets: list[EditTarget], instruction: str, provider: LLMProvider
) -> list[EditOutcome]:
    """Plan the instruction against every target, tier-aware."""
    outcomes: list[EditOutcome] = []
    for target in targets:
        plan = build_edit_plan(
            instruction,
            strip_canned_blocks(target.original),
            provider,
            page_title=target.title,
            tier=target.tier,
            sibling_titles=_siblings(target, targets),
        )
        outcomes.append(EditOutcome(target=target, plan=plan))
    return outcomes


def rewrite_estimate(outcomes: list[EditOutcome]) -> tuple[int, int]:
    """(requests, input tokens) `apply_targets` sends for these plans, for the spend plan before
    the first rewrite (828). Refuses a step no one section holds (`UnscopedEditError`), before
    any of them is sent. What only a reply can show, an echoed fence, `apply_targets` refuses."""
    counted = [rewrite_requests(o.plan, strip_canned_blocks(o.target.original)) for o in outcomes]
    return sum(calls for calls, _ in counted), sum(tokens for _, tokens in counted)


def apply_targets(outcomes: list[EditOutcome], provider: LLMProvider) -> list[EditOutcome]:
    """Rewrite every target whose plan has steps, and check each result.

    Targets whose plan came back empty are left alone — an instruction that
    legitimately doesn't touch the Policy should leave the Policy untouched,
    not force an edit into it.

    A Standard's canned blocks are `build`'s to write (537), so the model is
    never handed them: plan and rewrite read the page without them, the check
    compares without them, and they go back as they were.
    """
    for outcome in outcomes:
        if outcome.plan.is_empty:
            continue
        bare = strip_canned_blocks(outcome.target.original)
        revised = apply_edit_plan(outcome.plan, bare, provider)
        outcome.check = check_edit(bare, revised, plan=outcome.plan)
        outcome.revised = restore_blocks(revised, outcome.target.original)
    return outcomes
