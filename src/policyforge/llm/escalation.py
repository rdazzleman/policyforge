"""No silent escalation: every bigger-budget re-send is announced and recorded (#361).

A reasoning model can spend its whole output budget thinking and return an
empty reply, which is still billed. The providers recover by re-sending at
8x the budget (`_inline_thinking.retry_budget`, `_anthropic_compat`), and
`effort` retries a cut-off reply larger. Measured on #301: sonnet's
Evaluation Standard came back empty at 16,384 tokens ($0.1985), and the 8x
re-send's worst case was $1.4109. **Nothing told the user either had
happened**, and the ledger kept only the second attempt's request id (#343).

80's ruling (#361, half 1): the user is told before the re-send goes out,
naming the topic, the model, the new `max_tokens` and the worst-case cost at
that model's list price, and the billed first attempt is recorded in the
ledger. Half 2, sizing the first budget, waits for a user-approved
measurement and is not done here.

**How it reaches the ledger without double counting.** `announce` keeps each
escalation for the current call; `RecordingProvider` takes them into the
call's one row (`CallRecord.escalations`). That row's cost is already the
summed cost where the provider reports one (LiteLLM), so a separate row for
the first attempt would count it twice. A call that fails keeps the same
shape (#343): every billed request's id is on the row or in `escalations`,
and, when every attempt reports a cost, its cost is in the row's total. If
any attempt's cost is unknown the row's cost is None, never the known part
presented as the whole (9b and 1d on #378). One row per request was
considered and dropped (80 on #343), because that conservation is what it
was for.

**What a spend ceiling reads of an attempt that shares a row** (741). A row's
tokens are its last attempt's, so a provider re-sending on one row hands the
attempt before as `unmetered` on its announcement. `RecordingProvider._charge`
takes each once, through `take_unmetered`. Where the provider reported no cost,
its price is in the row's estimated `cost_usd` with the rest of the call (942),
so the row holds every attempt's cost as a billed row does; its tokens stay
off the row. An attempt with its own row (`effort`, a reply that broke off) has
none, since that row put it on the total already.

**`first_cost_usd` is never added to a ledger total** (#372, measured with
fakes billing known amounts; #343 closed the error-row exception):

- **On a row that has a cost.** On LiteLLM's 8x path the row's `cost_usd`
  already sums both attempts. On `effort`'s 2x path the first attempt is
  its own row, and the escalation on the second row repeats it. The sum of
  row costs equals what was billed on both paths.
- **On an error row too.** When the re-send fails, the exception carries
  what both attempts billed, so the row's `cost_usd` is the sum: $0.20 +
  $1.30 billed, $1.50 in the row, and the $0.20 here is already in it. An
  attempt whose provider reported no cost is in the row at its tokens, as the
  spend meter counts it (942), and the $0.20 here is still inside the row's.

**Scoped to `ledger.about`.** Each `about` block starts a fresh pending list
and closes it on exit, so an escalation from a call that recorded no row
(an unwrapped provider) cannot land in a later, unrelated row. One still
pending at exit is not dropped silently: `end` names its billed first
attempt on stderr (80 on #373). Outside any `about` block there is one
list, and the next recorded call takes it.

**Who says it.** `announce` writes the warning to stderr unless a surface has
taken over saying it with `speaking` (716). Either way it is said before the
re-send goes out, and it reaches the ledger the same way.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from . import litellm_map
from .base import COST_ESTIMATE, COST_PROVIDER

if TYPE_CHECKING:
    from .boundary import ProviderClassification

_pending: ContextVar[list | None] = ContextVar("policyforge_escalations", default=None)
_sink: ContextVar[Callable[[Escalation, str], None] | None] = ContextVar(
    "policyforge_escalation_sink", default=None
)
_one_attempt: ContextVar[bool] = ContextVar("policyforge_one_attempt", default=False)
_on_a_re_send: ContextVar[bool] = ContextVar("policyforge_on_a_re_send", default=False)
_deadline: ContextVar[float | None] = ContextVar("policyforge_deadline", default=None)
_local_hop_limit: ContextVar[float | None] = ContextVar("policyforge_local_hop", default=None)
#: The timeout of a request sent with no time left, which fails it at once.
_SOONEST = 0.001


@contextmanager
def one_attempt(only: bool = True) -> Iterator[None]:
    """While this runs and `only` holds, a request isn't sent again: not a reply cut off
    at its budget with more room, and not after a timeout, a 429 or a 5xx. The call fails
    as it would have after the re-send. For a caller who can go on without the reply,
    where the re-send takes minutes (725, 800)."""
    token = _one_attempt.set(only)
    try:
        yield
    finally:
        _one_attempt.reset(token)


def may_resend() -> bool:
    """Whether a request may be sent again, with more room or after it failed."""
    return not _one_attempt.get()


@contextmanager
def a_re_send() -> Iterator[None]:
    """While `effort` sends a re-send of its own. A reply to it that comes back empty stops
    there (801/11441), so a provider doesn't send that one again itself, and fails the way
    it would have after doing so, which is what a cascade escalates on."""
    token = _on_a_re_send.set(True)
    try:
        yield
    finally:
        _on_a_re_send.reset(token)


def on_a_re_send() -> bool:
    """Whether this request is already `effort`'s re-send."""
    return _on_a_re_send.get()


@contextmanager
def within(seconds: float | None) -> Iterator[None]:
    """While this runs, no request waits past `seconds` from now; None sets no limit. For a
    caller who can go on without the reply (800). The limit is each request's own timeout, so
    a request past it closes its connection, which is what stops a local server generating: a
    thread left waiting would leave it running. It bounds the wait for bytes, so a server
    trickling them isn't bounded; Ollama and a `/v1` that isn't streaming send none until done."""
    token = _deadline.set(None if seconds is None else time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def time_left(timeout: float | None) -> float | None:
    """`timeout`, or what is left of the limit `within` set when that's less. Never zero or
    below, which a request refuses to be sent with instead of timing out."""
    deadline = _deadline.get()
    if deadline is None:
        return timeout
    left = max(deadline - time.monotonic(), _SOONEST)
    return left if timeout is None else min(timeout, left)


def limited() -> bool:
    """Whether `within` has set a limit, so a request that timed out reached it."""
    return _deadline.get() is not None


@contextmanager
def local_hops_within(seconds: float | None) -> Iterator[None]:
    """While this runs, each local hop `hop` enters gets one attempt under `seconds` of its
    own, and a hosted hop is left alone; None sets no such rule. The rule follows the hop and
    not the block's class, which says where the words may go and not how long a hop takes
    (800/11307). So two local hops can hold a turn for twice `seconds`."""
    token = _local_hop_limit.set(seconds)
    try:
        yield
    finally:
        _local_hop_limit.reset(token)


def holds_hop(local: bool) -> bool:
    """Whether `local_hops_within` holds a hop that is `local`."""
    return local and _local_hop_limit.get() is not None


@contextmanager
def hop(local: bool) -> Iterator[None]:
    """One hop's request, under `local_hops_within` when that holds it."""
    if not holds_hop(local):
        yield
        return
    with one_attempt(), within(_local_hop_limit.get()):
        yield


@contextmanager
def speaking(sink: Callable[[Escalation, str], None] | None) -> Iterator[None]:
    """While this runs, `announce` hands each re-send to `sink` instead of writing
    the warning: the `Escalation`, and what the warning says after `max_tokens`
    and its figure. None keeps the warning. An `out` a caller passes still wins."""
    token = _sink.set(sink)
    try:
        yield
    finally:
        _sink.reset(token)


@dataclass(frozen=True)
class UnmeteredAttempt:
    """An attempt on its re-send's row, for the spend meter (741). The fields
    `spend.prompt_parts` reads, as they stood on that attempt's own response."""

    model: str | None
    max_tokens: int | None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    prompt_tokens_read: int | None = None
    #: What it cost, where the provider said.
    cost_usd: float | None = None
    #: The rest of what a row needs when no re-send follows to carry this attempt
    #: (783).
    cost_source: str | None = None
    request_id: str | None = None
    abandoned_attempts: tuple = ()


@dataclass(frozen=True)
class Escalation:
    """One re-send with a larger budget, and the billed attempt before it."""

    subject: str | None
    site: str | None
    model: str
    first_max_tokens: int
    max_tokens: int
    input_tokens: int | None
    #: The worst case of the re-send at the model's list price, or None when
    #: no price is known for the model. Never a guess.
    worst_case_usd: float | None
    price_source: str | None
    #: The billed attempt that came back empty or cut off.
    first_request_id: str | None
    #: Already counted in its row's cost, error rows included (#343): never
    #: add it to one (see the module doc).
    first_cost_usd: float | None
    first_output_tokens: int | None
    first_stop_reason: str | None
    #: The model whose reply came back empty, when it is not `model`: a
    #: cascade's hop to a stronger model (#343). None for a re-send to the
    #: same model.
    first_model: str | None = None
    #: Where `worst_case_usd`'s price came from, in words a user can check:
    #: LiteLLM's bundled table (with its version) or PolicyForge's override
    #: table (with its source and date). An estimate, never a bill (#79).
    price_basis: str | None = None
    #: Where `first_cost_usd` came from: `COST_PROVIDER` or `COST_ESTIMATE`
    #: (#87). None on a record written before #87, which reads as "not
    #: recorded", never as billed.
    first_cost_source: str | None = None
    #: The provider's boundary classification: "local", "self-hosted", or
    #: "third-party" (#510).
    provider_class: str | None = None
    #: The attempt before the hop was on this machine, so nobody billed it, whatever
    #: class the hop it went on to has (800).
    first_local: bool = False
    #: The first attempt, while the spend meter has yet to count it. Not on the
    #: ledger row (`as_dict`).
    unmetered: UnmeteredAttempt | None = None

    def as_dict(self) -> dict:
        row = asdict(self)
        del row["unmetered"]
        return row


def _price(model: str) -> tuple[float, float, str] | None:
    """(input $/token, output $/token, the LiteLLM entry) for `model`, or None.

    Tried as written, without a route prefix ("openrouter/"), then as the bare
    model name. A price found under another name is still the model's list
    price, and the entry is named in the warning so a reader can check it.
    """
    try:
        from .litellm_map import load

        litellm = load()
    except ImportError:
        return None
    table = getattr(litellm, "model_cost", {}) or {}
    parts = model.split("/")
    for key in dict.fromkeys([model, "/".join(parts[1:]), parts[-1]]):
        entry = table.get(key) if key else None
        if (
            entry
            and entry.get("input_cost_per_token") is not None
            and entry.get("output_cost_per_token") is not None
        ):
            return float(entry["input_cost_per_token"]), float(entry["output_cost_per_token"]), key
    return None


def _cache_prices(key: str) -> tuple[float | None, float | None]:
    """(cache read $/token, cache write $/token) of a `_price` entry, each None
    where the map has none."""
    try:
        from .litellm_map import load

        litellm = load()
    except ImportError:
        return None, None
    entry = (getattr(litellm, "model_cost", {}) or {}).get(key) or {}
    return entry.get("cache_read_input_token_cost"), entry.get("cache_creation_input_token_cost")


def figure(cost: float, source: str | None) -> str:
    """A dollar figure, said as what it is (#87): the provider's report, an
    estimate from LiteLLM's model map, or, on a row written before #87 kept
    the difference, a figure whose source was not recorded. Never "billed"
    for anything but the first."""
    if source == COST_PROVIDER:
        return f"${cost:.4f}"
    if source == COST_ESTIMATE:
        return f"${cost:.4f} estimated"
    return f"${cost:.4f}, source not recorded"


def announce(
    *,
    model: str,
    first_max_tokens: int,
    max_tokens: int,
    input_tokens: int | None = None,
    first_request_id: str | None = None,
    first_cost_usd: float | None = None,
    first_cost_source: str | None = None,
    first_output_tokens: int | None = None,
    first_stop_reason: str | None = None,
    first_model: str | None = None,
    empty: bool = True,
    out=None,
    basis: str | None = None,
    classification: ProviderClassification | str | None = None,
    came_back: str | None = None,
    unmetered: UnmeteredAttempt | None = None,
    first_local: bool = False,
    prompt_estimate: int | None = None,
) -> Escalation:
    """Say, before it is sent, that a request is being re-sent with more room,
    and keep it for this call's ledger row. `basis` says where `max_tokens`
    came from (464), e.g. "glm-5.3's published maximum", and is said beside
    the figure; the providers' own empty-reply re-sends name none.
    `came_back` says what was wrong with a reply that was neither empty nor
    cut off (555: "with 2 '# ' titles"), in place of those words.

    `classification` is the re-sending provider's boundary class (#510):
    passed by a provider `_build_provider` classified, otherwise the class of
    the `RecordingProvider` making the call (`ledger.current_classification`).
    Both come from `boundary.classify_provider`. A `local` one is said to cost
    nothing; anything else, or no class at all (a provider built by hand and
    never wrapped), keeps the billed wording, the direction that can't
    understate a charge. `first_local` says the attempt before was a cascade's
    local hop: it cost nothing, and the worst case is still the hop's it goes to.
    `prompt_estimate` prices that worst case where no reply counted the prompt, as after a
    timeout; `input_tokens` on the row stays what a reply counted."""
    from .boundary import LOCAL, ProviderClassification
    from .ledger import current_classification, current_scope

    scope = current_scope()
    target = classification if classification is not None else current_classification()
    if isinstance(target, ProviderClassification):
        resolved_class = target.klass
    elif isinstance(target, str):
        resolved_class = target
    else:
        resolved_class = None

    price = _price(model)
    worst = None
    prompt = input_tokens if input_tokens is not None else prompt_estimate
    if price is not None and prompt is not None:
        worst = prompt * price[0] + max_tokens * price[1]
    escalation = Escalation(
        subject=scope.subject if scope else None,
        site=scope.site if scope else None,
        model=model,
        first_max_tokens=first_max_tokens,
        max_tokens=max_tokens,
        input_tokens=input_tokens,
        worst_case_usd=round(worst, 6) if worst is not None else None,
        price_source=price[2] if price else None,
        first_request_id=first_request_id,
        first_cost_usd=first_cost_usd,
        first_output_tokens=first_output_tokens,
        first_stop_reason=first_stop_reason,
        first_model=first_model if first_model and first_model != model else None,
        price_basis=litellm_map.basis(price[2]) if price else None,
        first_cost_source=first_cost_source if first_cost_usd is not None else None,
        provider_class=resolved_class,
        first_local=first_local,
        # The attempt on the row says whose figure it carries, as its step does (942).
        unmetered=(
            replace(unmetered, cost_source=first_cost_source)
            if unmetered is not None and unmetered.cost_source is None
            else unmetered
        ),
    )
    what = escalation.subject or "this request"
    whose = f"{escalation.first_model}'s reply" if escalation.first_model else "the reply"
    if resolved_class == LOCAL:
        cost = f"worst case: up to {max_tokens:,} output tokens, no charge"
    elif escalation.worst_case_usd is not None:
        cost = (
            f"worst case ${escalation.worst_case_usd:.4f}, estimated at "
            f"{escalation.price_source}'s price in {escalation.price_basis}"
        )
    else:
        cost = f"worst case unpriced: up to {max_tokens:,} output tokens"
    # "billed" only beside a figure the provider reported, or with no figure
    # at all (the attempt was charged, amount unknown). An estimated or
    # unrecorded figure is a "cost", as the run summary says it (#97, #93),
    # and the attempt is still said to have been paid for (80's ruling).
    if resolved_class == LOCAL or first_local:
        spent = " (no charge)"
    elif first_cost_usd is None:
        spent = " (billed)"
    elif escalation.first_cost_source == COST_PROVIDER:
        spent = f" (${first_cost_usd:.4f}, billed)"
    else:
        spent = f" (paid for; cost {figure(first_cost_usd, escalation.first_cost_source)})"
    why = (
        f"{f' ({basis})' if basis else ''}: {whose} at "
        f"{first_max_tokens:,} came back {came_back or ('empty' if empty else 'cut off')}{spent}; "
        f"{cost}"
    )
    sink = _sink.get()
    if sink is not None and out is None:
        sink(escalation, why)
    else:
        (out or sys.stderr).write(
            f"Warning: re-sending {what} to {model} with max_tokens {max_tokens:,}{why}.\n"
        )
    pending = _pending.get()
    if pending is None:
        pending = []
        _pending.set(pending)
    pending.append(escalation)
    return escalation


def begin():
    """Start a fresh pending list; pass the token to `end`. For `ledger.about`."""
    return _pending.set([])


def end(token, out=None) -> None:
    """Close what `begin` started, restoring the enclosing list.

    An escalation still pending here was announced by a call that recorded
    no row, so this is its last chance to be seen. It is written to stderr
    with its billed first attempt rather than dropped silently (80 on #373):
    losing it without a word would be #343's failure again.
    """
    for e in _pending.get() or ():
        # "billed" as in `announce`: never beside an estimated figure (#97).
        if e.first_local:
            attempt, spent = "first attempt, on this machine,", "no charge"
        elif e.first_cost_usd is None:
            attempt, spent = "billed first attempt", "cost unknown"
        elif e.first_cost_source == COST_PROVIDER:
            attempt, spent = "billed first attempt", figure(e.first_cost_usd, COST_PROVIDER)
        else:
            attempt = "paid-for first attempt"
            spent = f"cost {figure(e.first_cost_usd, e.first_cost_source)}"
        (out or sys.stderr).write(
            f"Warning: no ledger row recorded the re-send of {e.subject or 'a request'} "
            f"to {e.model}; its {attempt} was request {e.first_request_id or 'unknown'}, "
            f"{spent}.\n"
        )
    _pending.reset(token)


def unmetered_so_far() -> tuple[UnmeteredAttempt, ...]:
    """The attempts `take_unmetered` would take, left where they are: billed, and
    not on the running total until this call's row is written (783)."""
    pending = _pending.get() or []
    return tuple(a.unmetered for a in pending if a.unmetered is not None)


def take_unmetered() -> tuple[UnmeteredAttempt, ...]:
    """The attempts announced since the last call here. Each once: with the
    ledger off nothing takes the escalation itself, and the next call would
    count it again."""
    pending = _pending.get() or []
    taken = []
    for at, announced in enumerate(pending):
        if announced.unmetered is not None:
            taken.append(announced.unmetered)
            pending[at] = replace(announced, unmetered=None)
    return tuple(taken)


def take() -> tuple[dict, ...]:
    """The escalations announced since the last take, for one ledger row."""
    pending = _pending.get()
    if not pending:
        return ()
    taken = tuple(e.as_dict() for e in pending)
    pending.clear()
    return taken
