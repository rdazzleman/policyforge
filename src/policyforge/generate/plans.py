"""The plans 800-53 programs require by name (450). The first, and the
reference the rest follow: CA-7's **Continuous Monitoring Plan**.

A plan is a document a control requires by name, its contents enumerated in
the control text. It is built on 418's mechanism (`acceptable_use`): code
writes the title, every section heading in a fixed order, a placeholder for a
section the draft left out, and the traceability appendix; the model drafts
each section's body from that section's requirement text.

**The sections are the control's own items, read from the shipped catalog.**
CA-7's statement lists a. to g.; each is a section, its heading written here
and its requirement quoted from the catalog at run time, so the plan says what
the shipped control says. A statement that isn't exactly those items is
refused rather than drafted around.

**Enhancements** (80's rulings on 450, Q2): CA-7(4) Risk Monitoring is in
every baseline, so it is always a section. CA-7(1) Independent Assessment is
in the Moderate and High baselines; the configuration records no baseline
LEVEL (`program.baseline` names a framework: 800-53, FedRAMP or GovRAMP),
and none is inferred, so it is left out and the plan says the level is
undecided. CA-7(3), (5) and (6) are in no baseline.

**FedRAMP:** when the organization's crosswalk maps CA-7 to FedRAMP, the
FedRAMP catalog's additional requirement for CA-7 is quoted, word for word, in
the Reporting section. It names FedRAMP's rules; what those rules hold is
FedRAMP's text and isn't shipped, so it is quoted, never expanded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from policyforge.generate.acceptable_use import (
    APPENDIX_HEADING,
    Assembled,
    Section,
    assemble,
    control_texts,
)
from policyforge.llm.base import LLMProvider
from policyforge.llm.prompts import Prompt, register

CONTINUOUS_MONITORING = "continuous-monitoring"
CONTINUOUS_MONITORING_TITLE = "Continuous Monitoring Plan"

#: CA-7's items, by letter, and the heading each becomes. The item's own words
#: are read from the catalog (`ca7_sections`), never written here.
CA7_ITEMS: tuple[tuple[str, str], ...] = (
    ("a", "Metrics Monitored"),
    ("b", "Monitoring and Assessment Frequencies"),
    ("c", "Ongoing Control Assessments"),
    ("d", "Ongoing Monitoring"),
    ("e", "Correlation and Analysis"),
    ("f", "Response Actions"),
    ("g", "Reporting"),
)
#: The enhancement every baseline includes (Low, Moderate and High).
CA7_ALWAYS = (("CA-7(4)", "Risk Monitoring"),)
#: The enhancement only Moderate and High include: left out while the
#: organization's baseline level is undecided (80's Q2 on 450).
CA7_MODERATE = ("CA-7(1)", "Independent Assessment")
REPORTING = "Reporting"
#: CA-7 c. and d. assess and monitor "in accordance with the continuous
#: monitoring strategy": an input the organization supplies, which this plan
#: names and never writes (80's Q1 on 450). No configuration records its title
#: or location yet, so the plan carries this placeholder for it.
STRATEGY_PLACEHOLDER = "[Continuous Monitoring Strategy]"
STRATEGY_INPUT = (
    "**Input:** the organization's continuous monitoring strategy, which CA-7 c. and d. "
    f"assess and monitor in accordance with: {STRATEGY_PLACEHOLDER}. The strategy is the "
    "organization's own document; this plan carries it out and doesn't write it."
)

#: A lettered item at a line's start: `a. Establishing ...`.
_ITEM_RE = re.compile(r"^([a-z])\.\s+", re.MULTILINE)


def statement_items(statement: str) -> dict[str, str]:
    """{letter: its text} for a control statement's lettered items, each item
    running to the next lettered line (a numbered sub-item stays with its
    item). Text before the first item is not an item."""
    marks = list(_ITEM_RE.finditer(statement))
    items: dict[str, str] = {}
    for mark, following in zip(marks, [*marks[1:], None], strict=True):
        end = following.start() if following else len(statement)
        items[mark.group(1)] = " ".join(statement[mark.end() : end].split())
    return items


@dataclass
class PlanSections:
    sections: tuple[Section, ...]
    #: What the plan leaves out, and why: said in the run and in the document.
    left_out: list[str] = field(default_factory=list)


def ca7_sections(controls) -> PlanSections:
    """The Continuous Monitoring Plan's sections, from the 800-53 catalog's
    CA-7 and its enhancements. Raises LookupError, naming what's wrong, when
    the catalog lacks CA-7 or CA-7(4), or CA-7's statement isn't a. to g."""
    ids = ["CA-7", *(e for e, _ in CA7_ALWAYS), CA7_MODERATE[0]]
    texts = control_texts(controls, ids)
    absent = [i for i in ids[:-1] if i not in texts]
    if absent:
        raise LookupError(f"the 800-53 catalog holds no {', '.join(absent)}")
    items = statement_items(texts["CA-7"][1])
    want = [letter for letter, _ in CA7_ITEMS]
    if sorted(items) != want:
        raise LookupError(
            f"CA-7's statement has the items {', '.join(sorted(items)) or 'none'}, not "
            f"{', '.join(want)}: the plan's sections are exactly those, so nothing was drafted"
        )
    sections = [
        Section(title, ("CA-7",), f"CA-7 {letter}. {items[letter]}") for letter, title in CA7_ITEMS
    ]
    for enhancement, title in CA7_ALWAYS:
        sections.append(
            Section(title, (enhancement,), f"{enhancement}: {texts[enhancement][1].strip()}")
        )
    left_out = [
        f"{CA7_MODERATE[0]} {CA7_MODERATE[1]}, which the Moderate and High baselines require: "
        "the organization's baseline level isn't recorded, so it isn't in this plan"
    ]
    return PlanSections(tuple(sections), left_out)


_PROMPT = register(
    Prompt(
        name="generate.plan",
        # v2: v1 asked each section to say "how often" while forbidding an
        # invented frequency, and on local qwen3:14b it wrote "quarterly",
        # "daily" and "monthly" that CA-7 leaves to the organization, and an
        # [Assignment: ...] of its own (450; counts on PR 480). v3: an
        # undecided parameter's `{key}` goes onto its placeholder (240). v4: the
        # example key is a shape no catalog has (80's ruling, 7005). v5: no
        # example key at all (80's ruling, 7025).
        version=5,
        text="""You are a compliance documentation engine. Draft a plan that \
an organization's security and compliance staff carry out and an assessor \
reads: for each section, how this organization does what that section's \
requirement asks.

Rules:
- Output portable, well-formed CommonMark markdown only: one '##' section for
  each section you are given, in the order given, with exactly that heading.
  No '#' title, no other sections, no Obsidian-style [[wikilinks]].
- Each section says who does it (a team), what they do, with which tools, and
  what record it leaves, drawn from that section's requirement. Use the
  organization's teams and tools as given; name no others.
- A frequency, timeframe, metric, threshold or recipient is stated only where
  the requirement states it. Everywhere else it is the organization's to
  decide: write a short square-bracket placeholder named for it, e.g.
  `[Monitoring Frequency]`, `[Response Timeframe]`,
  `[Status Report Recipients]`. Never invent one, and give no example values
  either (no "e.g., monthly").
- The requirement's [Assignment: ...] spans mark values the organization
  hasn't decided. Never copy one into your text and never write a new one:
  name a short placeholder instead, as above. Where the span is followed at
  once by a key in braces, write that same key, in its braces, right after
  the closing bracket of your placeholder, with no space between. Copy the
  key exactly. Never write a key the requirement doesn't carry, and never
  add one to a placeholder of your own.
- Never cite a framework or a control ID, and never write a citation in
  square brackets: the controls are listed after you.
- Do not write an approval block, a revision history or a list of controls.
""",
    )
)


def _render(sections) -> str:
    parts = []
    for section in sections:
        parts.append(f"### Section: {section.title}\nRequirement: {section.covers}")
    return "\n\n".join(parts)


#: The room the plan's draft is given.
DRAFT_TOKENS = 8192


def _draft_prompt(org, *, title: str, sections, owner: str) -> str:
    from policyforge.generate.policy_writer import _render_org

    lines = [
        _render_org(org),
        "",
        f"Document: {title}",
        f"Owner: {owner}" if owner else "Owner: not recorded; write [Plan Owner] where needed.",
        "",
        "The organization's continuous monitoring strategy is an input this plan follows, "
        f"written elsewhere: refer to it as {STRATEGY_PLACEHOLDER} and never write, "
        "summarize or invent its contents.",
        "",
        "The sections, in order, each with the requirement it carries out:",
        "",
        _render(sections),
        "",
        f"Draft the sections of the {title} per the rules above.",
    ]
    return "\n".join(lines)


def drafting_request(org, *, title: str, sections, owner: str) -> tuple[str, str, int]:
    """The (system, prompt, max_tokens) `draft` sends, for a spend estimate (727)."""
    return _PROMPT, _draft_prompt(org, title=title, sections=sections, owner=owner), DRAFT_TOKENS


def draft(
    org,
    provider: LLMProvider,
    *,
    title: str,
    sections,
    owner: str,
    max_tokens: int = DRAFT_TOKENS,
) -> str:
    """The model's draft of the plan's sections. A failure is raised, never
    swallowed: a plan nobody drafted is not written."""
    from policyforge.llm import effort

    response = effort.call(
        provider,
        effort=effort.DRAFTING,
        system=_PROMPT,
        prompt=_draft_prompt(org, title=title, sections=sections, owner=owner),
        temperature=0.2,
        max_tokens=max_tokens,
    )
    return effort.document_text(response, what=title)


def fedramp_requirement(controls) -> str:
    """The FedRAMP catalog's additional requirement for CA-7, as written, or
    "" when it has none."""
    for control in controls:
        if control.control_id == "CA-7":
            return (control.additional_requirements or "").strip()
    return ""


def assemble_plan(
    draft_text: str,
    *,
    title: str,
    plan: PlanSections,
    crosswalk: dict | None,
    fedramp: str = "",
) -> Assembled:
    """The plan: 418's assembly (title, headings, placeholders, appendix),
    then the strategy named as the plan's input under the title, FedRAMP's
    requirement quoted in the Reporting section, and what was left out named
    where the enhancement sections end, before the appendix (80's Q1, Q2)."""
    assembled = assemble(
        draft_text, title=title, sections=plan.sections, crosswalk=crosswalk, acknowledgment=False
    )
    text = assembled.text
    first = text.index("\n## ")
    text = text[:first].rstrip("\n") + f"\n\n{STRATEGY_INPUT}\n" + text[first:]
    if fedramp:
        heading = f"\n## {REPORTING}\n"
        start = text.index(heading) + len(heading)
        end = text.index("\n## ", start)
        quote = f"FedRAMP adds to this requirement: “{fedramp}” (FedRAMP CA-7)"
        text = text[:end].rstrip("\n") + f"\n\n> {quote}\n" + text[end:]
    if plan.left_out:
        appendix = text.index(f"\n## {APPENDIX_HEADING}\n")
        note = "Not in this plan: " + "; ".join(plan.left_out) + "."
        text = text[:appendix].rstrip("\n") + f"\n\n{note}\n" + text[appendix:]
    assembled.text = text
    return assembled
