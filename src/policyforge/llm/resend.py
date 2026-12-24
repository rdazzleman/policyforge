"""The re-send of a reply cut off before it began an answer, written once (835).

A reasoning model spends its output budget thinking before it writes, so a tight
budget can come back cut off with no text at all. Returning "" for that is the
dangerous outcome: it reads as the model choosing to say nothing, and callers
act on it (Zardoz's router sends a coverage question to the documents instead;
measured on the Anthropic path at roughly one call in eight on a 12-token
budget). So the reply is sent once more at eight times the budget
(`_inline_thinking.retry_budget`), clamped to the model's published ceiling.
Only a reply cut at its budget qualifies: one that stopped with nothing to say
made a decision, and re-sending it spends eight times the budget to hear the
same silence.

The Anthropic shim (Anthropic, Vertex), the LiteLLM provider and the
OpenAI-compatible one each had their own copy of this, and the copies drifted:
the shim handed an empty reply back when the ceiling left no room, where LiteLLM
refused it, and the shim re-sent under `escalation.one_attempt`, where the others
did not. One rule for one fact now (product's 835/13002): every empty cut reply
that isn't re-sent, for any reason, raises `ReasoningBudgetExhausted` with the
one attempt it cost, which is what a cascade escalates on.

Each provider reads its own reply into an `Attempt`; what it does with the one
that comes back is its own.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from . import ceiling, escalation
from ._inline_thinking import exhausted, retry_budget
from .base import combined_source


@dataclass(frozen=True)
class Attempt:
    """One reply, as the ladder reads it."""

    text: str
    #: Stopped at its budget: `length`, or the Anthropic API's `max_tokens`.
    cut: bool
    stop_reason: str | None
    #: The provider's own reply, for it to build its response from.
    reply: object = None
    request_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    prompt_tokens_read: int | None = None
    cost_usd: float | None = None
    cost_source: str | None = None
    #: The last attempt's own cost, when this one carries a sum.
    last_cost_usd: float | None = None

    def tokens(self) -> dict[str, int | None]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "prompt_tokens_read": self.prompt_tokens_read,
        }


def resend_if_cut(
    first: Attempt,
    send: Callable[[int], Attempt],
    *,
    model: str,
    max_tokens: int,
    cap: int | None = None,
    allowance: int = 0,
    classification=None,
    abandoned: Sequence[float] = (),
) -> tuple[Attempt, int | None]:
    """`first`, or the re-send of it when it was cut off before any text, and
    the re-send's budget (None when nothing was re-sent).

    `max_tokens` is the budget `first` was asked at and `cap` the model's
    published ceiling. `allowance` is room added to each attempt's budget on the
    wire (an Ollama thinking model's, 613): the announcement and the refusal
    name the budgets sent, and the returned budget is in the caller's terms,
    since `effort` adds none to what it asks. `send(budget)` sends the request
    again at `budget` and reads the reply. `abandoned` is the live list of
    attempts given up on a timeout, read when it's needed (#465).

    Raises `ReasoningBudgetExhausted`, with the figures of every billed attempt,
    when the reply isn't re-sent (one attempt, already a re-send, or a ceiling
    that leaves no more room) or the re-send is empty too.
    """
    if first.text or not first.cut:
        return replace(first, last_cost_usd=first.cost_usd), None
    second = ceiling.clamp(retry_budget(max_tokens), cap)
    first_sent = max_tokens + allowance
    one_attempt = not escalation.may_resend()
    on_a_re_send = escalation.on_a_re_send()
    if one_attempt or on_a_re_send or second <= max_tokens:
        # Not re-sent: on the caller's word, because `effort` sent this one
        # already, or because the ceiling leaves no more room than it had (#3),
        # where a re-send would bill the same empty reply again.
        refused = one_attempt or on_a_re_send
        raise exhausted(
            model,
            first_sent,
            first_sent if refused else second + allowance,
            one_attempt=one_attempt,
            on_a_re_send=on_a_re_send,
            ceiling=None if refused else cap,
            cost_usd=first.cost_usd,
            last_cost_usd=first.cost_usd,
            cost_source=first.cost_source,
            request_id=first.request_id,
            abandoned_attempts=tuple(abandoned),
            **first.tokens(),
        )
    from .ledger import admit_resend

    # Refused if the ceiling can't cover it (783). Otherwise said before it is
    # sent, and kept for this call's ledger row (#361).
    admit_resend(
        model=model,
        first_max_tokens=first_sent,
        max_tokens=second + allowance,
        input_tokens=first.input_tokens,
        first_request_id=first.request_id,
        first_cost_usd=first.cost_usd,
        first_cost_source=first.cost_source,
        first_output_tokens=first.output_tokens,
        first_stop_reason=first.stop_reason,
        classification=classification,
        unmetered=escalation.UnmeteredAttempt(
            model=model,
            max_tokens=first_sent,
            cost_usd=first.cost_usd,
            abandoned_attempts=tuple(abandoned),
            **first.tokens(),
        ),
    )
    again = send(second + allowance)
    cost, retry_cost = first.cost_usd, again.cost_usd
    # Both calls are billed, so both are reported. Charging a comparison only
    # for the successful attempt would make a model that needs the retry look
    # cheaper than one that does not, which inverts the thing being measured.
    #
    # Summed over what was actually *reported* rather than over what is truthy:
    # a local model prices both attempts at 0.0, and `0.0 or None` is None,
    # which would turn "this was free" into "nobody knows".
    #
    # And None if either attempt's cost is unknown: the sum of the known part
    # alone would read as the whole bill (#378, the rule the cascade follows).
    # The first attempt's cost is kept in the row's `escalations`, and the
    # re-send's own cost travels as `last_cost_usd`, which the row keeps when
    # its total is None (#382). Only LiteLLM reports a cost here; the others
    # report none for either attempt, so their total stays None.
    if cost is not None and retry_cost is not None:
        if cost > 0 and retry_cost == 0.0:
            # A heuristic, and it errs to None (#465): attempt 1 cost money on
            # this model, and a re-send on a paid model is not free, so a 0.0
            # here is read as an unpriced model map or a missing vendor header:
            # unknown, not zero. It cannot tell a model whose re-send was
            # genuinely free.
            retry_cost = None
        elif cost == 0.0 and retry_cost > 0:
            cost = None
    known = cost is not None and retry_cost is not None
    # The sum is a bill only if both attempts were (#87); with the total
    # unknown, the known part is the re-send's own cost.
    source = combined_source(first.cost_source, again.cost_source) if known else again.cost_source
    total = cost + retry_cost if known else None
    if not again.text:
        # Empty again: both attempts were billed, and this exception is the only
        # way that reaches the ledger (#343, #465). Whether the re-send ran out
        # of tokens or finished with nothing to say, the model spent both
        # attempts and never reached an answer.
        raise exhausted(
            model,
            first_sent,
            second + allowance,
            cost_usd=total,
            last_cost_usd=retry_cost,
            cost_source=source,
            request_id=again.request_id,
            abandoned_attempts=tuple(abandoned),
            **again.tokens(),
        )
    return replace(again, cost_usd=total, last_cost_usd=retry_cost, cost_source=source), second
