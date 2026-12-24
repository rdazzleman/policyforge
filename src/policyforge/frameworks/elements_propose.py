"""`elements propose`: one model call per statement, every reply through the guard.

Nothing a model says here is used: a proposal is stored `proposed`, with the
guard's verdict printed beside it, and only a person's `elements review`
makes it a set any consumer reads (`frameworks.elements`). The prompt asks for
the statement's own words, but the guard is what holds them to it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from policyforge.frameworks.elements import (
    PROPOSED,
    Element,
    ElementSet,
    GuardResult,
    guard,
    statement_sha256,
)
from policyforge.llm.prompts import Prompt, register

PROPOSE_ELEMENTS_PROMPT = register(
    Prompt(
        name="elements.propose",
        version=3,
        text="""You break one compliance requirement statement into its elements.

An element is one testable obligation that the statement itself states.

Rules:
1. Every element is a clause of the statement's own text, in the statement's own words. \
Do not reword a noun as a verb or correct the statement's spelling.
2. Add no obligation, example, actor, frequency, quantity, modal (must, should, may) or \
object that the statement does not state.
3. Together the elements cover the whole statement, its subject and any condition on when \
it applies included.
4. Order them as they appear in the statement.
5. Every word of an element's text comes from that element's own spans (a different \
ending, such as "specify" for "specifies", is fine). Keep in its text every negation, \
modal, quantity and number its spans hold.
6. A word that limits an obligation stays in the element it limits, in its spans and its \
text: a negation (not, never, no, without, prohibited, forbidden), an exception (except, \
excluding, other than), a condition or limit (unless, until, if, provided, only), and \
"but". An element's spans never skip such a word in their sentence or stop short of one. \
If you split a sentence, each element quotes its own clause with its own limiting word; \
if a clause can't stand with its own, keep the sentence whole as one element.

For each element give:
- "text": the obligation, as short as it can be while standing alone, in the statement's \
words;
- "spans": the exact words of the statement it comes from, copied verbatim, as a list. \
Use one fragment when the element is one stretch of the statement, and more when it joins \
a shared part to one item of a list that part governs (the subject and verb, then the item).

Reply with JSON only.""",
    )
)

#: The longest probe reply (983/15108, 2,526 characters of statement) was about
#: 1,700 tokens; this leaves room and is the figure the spend plan prices.
PROPOSE_ELEMENTS_TOKENS = 4096

ELEMENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "elements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "spans": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "spans"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["elements"],
    "additionalProperties": False,
}


@dataclass
class ElementsProposal:
    requirement_id: str
    set: ElementSet | None = None
    verdict: GuardResult | None = None
    error: str | None = None


def render(statement: str) -> str:
    return f"Statement:\n{statement}"


def parse_elements(text: str) -> tuple[Element, ...]:
    """The reply's elements, numbered in order. Raises ValueError on a reply
    that is not the schema's shape, rather than reading part of it."""
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise ValueError("the reply has no `elements` list")
    out = []
    for number, raw in enumerate(data["elements"], start=1):
        if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
            raise ValueError(f"element {number} has no text")
        spans = raw.get("spans")
        if not isinstance(spans, list) or not all(isinstance(s, str) for s in spans):
            raise ValueError(f"element {number}'s spans are not a list of text")
        out.append(Element(number, raw["text"], tuple(spans)))
    return tuple(out)


def propose_set(requirement, *, provider, proposed_by: str) -> ElementsProposal:
    """One statement's proposal. A reply that can't be read is that statement's
    error, not the run's; a spend ceiling is the run's and is raised."""
    from policyforge.llm import effort
    from policyforge.llm.base import ProviderUnreachable
    from policyforge.llm.spend import SpendRefused, SpendStopped

    proposal = ElementsProposal(requirement.requirement_id)
    try:
        response = effort.call_json(
            provider,
            effort=effort.MAPPING,
            system=PROPOSE_ELEMENTS_PROMPT,
            prompt=render(requirement.statement),
            schema=ELEMENTS_SCHEMA,
            temperature=0.0,
            max_tokens=PROPOSE_ELEMENTS_TOKENS,
            # Refused for its shape where the reply lands, so the ledger row
            # names this check and the reply is kept (1013). The same text is
            # the statement's error as before: the message is the reason.
            reply_check=parse_elements,
        )
        elements = parse_elements(response.text)
    except (SpendRefused, SpendStopped, ProviderUnreachable):
        # A ceiling, or no provider to reach, ends the run: it is no one
        # statement's failure, and every later call would meet it too.
        raise
    except (ValueError, RuntimeError) as exc:
        proposal.error = str(exc)[:300]
        return proposal
    proposal.set = ElementSet(
        requirement.requirement_id,
        statement_sha256(requirement.statement),
        elements,
        status=PROPOSED,
        proposed_by=proposed_by,
    )
    proposal.verdict = guard(requirement.statement, elements)
    return proposal
