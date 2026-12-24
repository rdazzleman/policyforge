"""A spend ceiling: refuse a run that would cost more, stop one that does (#125).

`ssp` asked "Continue?" with a count of requests and no price, and nothing
else in the project estimated a cost, while `eval_zardoz.py` can issue
several hundred calls from one command. This is the one mechanism for all of
them (80's spec on #125), in three parts:

1. **A ceiling**, `budget.max_usd` in config, or `--max-cost USD` for one run
   on a command that can make more than one paid call. With neither, nothing
   here does anything.
2. **Refuse before starting**, where the number of calls is known up front:
   an estimate from the planned calls and the model's rates. Every output is
   priced at `max_tokens`, but the input is counted from its characters, which
   can come out low (`CHARS_PER_TOKEN`), so it is an estimate and not a bound.
   Above the ceiling the run is refused before any call, saying the estimate,
   the ceiling, the call count and the rates (`SpendRefused`, exit 2).
3. **Stop while running**, because an estimate can be wrong (the 1.6.1
   matrix was 29% off): the run keeps the cost of each response, and once the
   total has passed the ceiling it makes no further call (`SpendStopped`),
   and says REQUESTED beside COMPLETED, so a short run never reads as a
   cheap one.

**A model with no price is not free.** A local model (and a self-hosted one,
which has no per-token charge) costs $0. A hosted model whose price
`litellm_map` cannot give is refused under a set ceiling, naming the model:
it is never estimated as $0, which is the one reading under which a ceiling
would pass the run it exists to refuse.

**A cascade is priced hop by hop, at its worst case (744).** A request that hops
has paid both, so a request is estimated at the sum of its hops, each by its own
name and class (`rates_of`). A local hop is $0, and a hosted hop with no price is
refused by that hop's name. The joined `A -> B` is a label, never a map key.

Nothing here imports click; `cli/__init__.py` turns the two exceptions into
exit 2 and exit 1.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .refusal import format_refusal

#: A cache write against the input rate, for a model whose map entry has no
#: write price: Anthropic's five-minute write, the only one the providers ask
#: for (`cache_control` `ephemeral`, with no `ttl`).
CACHE_WRITE_OVER_INPUT = 1.25

#: The config section and key: `budget: {max_usd: 5.00}`.
BUDGET = "budget"
MAX_USD = "max_usd"

#: Characters per input token, for an estimate. Smaller than English prose
#: gives (about four), so prose is over-counted. Text dense in digits and
#: codes runs below three, and is under-counted: 700 numbered records were
#: estimated at 13,886 tokens and read as 15,700 by qwen3:14b (601, measured).
#: An estimate, then, not a bound.
CHARS_PER_TOKEN = 3

#: Provider classes with no per-token charge: this machine's own model, and
#: one a person's organization runs itself. Everything else is hosted.
_NO_PER_TOKEN_CHARGE = ("local", "self-hosted")

#: What a config with no `llm.model` is priced as, which no map lists.
NO_MODEL = "(no model named)"


class SpendRefused(Exception):
    """A run was refused before its first call: it would cost more than the
    ceiling, or it names a hosted model that can't be priced under one. Or a
    re-send was refused, because the ceiling can't cover it (726)."""

    #: The billed attempt a refused re-send leaves with no row, for the ledger to
    #: write one (783). None where the attempt has its own already.
    first_attempt = None


class SpendStopped(Exception):
    """The running total passed the ceiling, so no further call was made."""

    def __init__(self, message: str, *, spent: float, ceiling: float, completed: int):
        super().__init__(message)
        self.spent = spent
        self.ceiling = ceiling
        self.completed = completed


def usd(amount: float) -> str:
    """A dollar figure, to the cent, or to the hundredth of a cent below one:
    a ceiling of $0.0004 must not read as $0.00."""
    return f"${amount:.2f}" if amount >= 0.01 or amount == 0 else f"${amount:.4f}"


def ceiling_of(config: dict | None) -> float | None:
    """`budget.max_usd`, or None when it isn't set.

    A value that isn't a positive number is an error, not "no ceiling": a
    ceiling someone wrote and that silently didn't apply is how a run gets
    an unlimited bill.
    """
    from policyforge.config import ConfigError

    section = (config or {}).get(BUDGET)
    if section is None:
        return None
    if not isinstance(section, dict):
        raise ConfigError(f"`{BUDGET}:` must be a mapping with `{MAX_USD}:` under it.")
    value = section.get(MAX_USD)
    if value is None:
        return None
    try:
        return checked_ceiling(value, where=f"`{BUDGET}.{MAX_USD}`")
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def checked_ceiling(value, *, where: str) -> float:
    """`value` as a ceiling in dollars, or ValueError naming `where`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number of dollars, not {value!r}.")
    if not value > 0:
        raise ValueError(f"{where} must be above zero, not {value!r}.")
    return float(value)


def with_max_cost(config: dict, max_cost: float | None) -> dict:
    """`config` with `--max-cost` applied over `budget.max_usd`, or the same
    config when the flag wasn't given. The flag wins in both directions: it
    can tighten a configured ceiling, and it can set one where none is."""
    if max_cost is None:
        return config
    checked_ceiling(max_cost, where="`--max-cost`")
    budget = dict(config.get(BUDGET) or {}) if isinstance(config.get(BUDGET), dict) else {}
    budget[MAX_USD] = float(max_cost)
    return {**config, BUDGET: budget}


def input_tokens_of(*texts: str) -> int:
    """An estimate of the tokens in `texts`: high for prose, low for text
    dense in digits (`CHARS_PER_TOKEN`)."""
    return sum(-(-len(text) // CHARS_PER_TOKEN) for text in texts)


@dataclass(frozen=True)
class Rates:
    """What a model costs per million tokens, and where that was read."""

    model: str
    input_per_million: float | None
    output_per_million: float | None
    source: str | None
    free: bool = False
    #: The map's prices for a cache read and a cache write, None where it has
    #: none. Read through `cache_read_rate` and `cache_write_rate`.
    cache_read_per_million: float | None = None
    cache_write_per_million: float | None = None
    #: The `llm.provider` the model was looked up for, from `rates_of`.
    provider: str = ""
    #: A cascade's hops, each at its own rates; the figures above are their sum.
    hops: tuple[Rates, ...] = ()

    @property
    def priced(self) -> bool:
        return self.free or (
            self.input_per_million is not None and self.output_per_million is not None
        )

    @property
    def cache_read_rate(self) -> float:
        """With no price in the map, the input rate: above the bill wherever a
        read is discounted, the side a ceiling can stand on (741)."""
        if self.cache_read_per_million is not None:
            return self.cache_read_per_million
        return self.input_per_million or 0.0

    @property
    def cache_write_rate(self) -> float:
        """With no price in the map, `CACHE_WRITE_OVER_INPUT` times the input
        rate (741). A vendor charging more for a write is under-counted here."""
        if self.cache_write_per_million is not None:
            return self.cache_write_per_million
        return (self.input_per_million or 0.0) * CACHE_WRITE_OVER_INPUT

    def hop_named(self, model: str) -> Rates | None:
        """The hop called `model`, or None. Two hops can share a name, on a local
        server and a hosted one: then the one that charges, the side a ceiling can
        stand on."""
        named = [hop for hop in self.hops if hop.model == model]
        return min(named, key=lambda hop: hop.free) if named else None

    def describe(self) -> str:
        if self.hops:
            return "; ".join(hop.describe() for hop in self.hops)
        if self.free:
            return f"{self.model}: no per-token charge (local or self-hosted)"
        if not self.priced:
            return f"{self.model}: no price in the model map"
        return (
            f"{self.model}: ${self.input_per_million:g}/M input, "
            f"${self.output_per_million:g}/M output ({self.source})"
        )


def rates_for(model: str, provider_class: str | None) -> Rates:
    """The rates for `model`, from the same table a re-send's price comes from
    (`escalation._price`, LiteLLM's bundled map with our overrides)."""
    if provider_class in _NO_PER_TOKEN_CHARGE:
        return Rates(model, 0.0, 0.0, "no per-token charge", free=True)
    from .escalation import _cache_prices, _price
    from .litellm_map import basis

    found = _price(model)
    if found is None:
        return Rates(model, None, None, None)
    per_in, per_out, key = found
    per_read, per_write = _cache_prices(key)
    return Rates(
        model,
        per_in * 1_000_000,
        per_out * 1_000_000,
        basis(key),
        cache_read_per_million=None if per_read is None else per_read * 1_000_000,
        cache_write_per_million=None if per_write is None else per_write * 1_000_000,
    )


def _hops_of(classified, over: str | None = None) -> tuple[Rates, ...]:
    """Each model `classified` can reach, at its own rates. A class the organization
    declared on a cascade covers every hop under it, in both directions (product on
    744): `third-party` means every hop needs a price, a local-looking one too, as one
    local provider declared `third-party` does. `local` or `self-hosted` reads every
    hop as free, which is true only of a block whose hops all are. The boundary holds
    that for `local` (751); `self-hosted` is believed, as on one provider."""
    klass = over or (classified.klass if classified.declared else None)
    if classified.parts:
        return tuple(hop for part in classified.parts for hop in _hops_of(part, klass))
    rates = rates_for(classified.model or NO_MODEL, klass or classified.klass)
    return (replace(rates, provider=classified.name),)


def rates_of(classified) -> Rates:
    """The rates of a provider as `boundary.classify_provider` describes it: one
    model's, or for a cascade the sum of its hops' (744). Read from the config, so
    a run can be refused before a provider is built."""
    hops = _hops_of(classified)
    if not classified.parts:
        return hops[0]
    priced = all(hop.priced for hop in hops)
    return Rates(
        " -> ".join(hop.model for hop in hops),
        sum(hop.input_per_million or 0.0 for hop in hops) if priced else None,
        sum(hop.output_per_million or 0.0 for hop in hops) if priced else None,
        "each hop's own" if priced else None,
        free=all(hop.free for hop in hops),
        hops=hops,
    )


@dataclass(frozen=True)
class Estimate:
    """What a planned run is estimated to cost."""

    rates: Rates
    calls: int
    input_tokens: int  # in all, across the calls
    max_tokens: int  # per call: every output is priced at this

    @property
    def usd(self) -> float | None:
        """The estimate, or None when the model can't be priced."""
        if not self.rates.priced:
            return None
        spent_in = self.input_tokens * (self.rates.input_per_million or 0.0)
        spent_out = self.calls * self.max_tokens * (self.rates.output_per_million or 0.0)
        return (spent_in + spent_out) / 1_000_000


def prompt_parts(usage) -> dict[str, int | None]:
    """The prompt tokens of a response, or of what stands for one, by the rate
    each is charged at: `cost_of_response`'s `input_tokens`, `cache_read_tokens`
    and `cache_write_tokens` (741).

    Anthropic, Vertex and Bedrock count a read or a written token outside
    `input_tokens`; OpenAI's shape counts it inside. `prompt_tokens_read` is
    every prompt token on both, so what it holds beyond `input_tokens` is what
    `input_tokens` leaves out. Where that is nothing, `input_tokens` is the whole
    prompt, and is priced at the input rate: a read above the bill, and a write
    below it. Of the rest, what the provider doesn't call a read is a write, the
    higher rate.
    With no `prompt_tokens_read` to say which shape it is, a read is counted on
    top, the side a ceiling can stand on.
    """
    input_tokens = getattr(usage, "input_tokens", None)
    read = getattr(usage, "cached_input_tokens", None) or 0
    whole = getattr(usage, "prompt_tokens_read", None)
    outside = read if whole is None else whole - (input_tokens or 0)
    if outside <= 0:
        return {"input_tokens": input_tokens, "cache_read_tokens": 0, "cache_write_tokens": 0}
    read = min(read, outside)
    return {
        "input_tokens": input_tokens,
        "cache_read_tokens": read,
        "cache_write_tokens": outside - read,
    }


def cost_of_response(
    *,
    rates: Rates,
    input_tokens: int | None,
    output_tokens: int | None,
    prompt_tokens: int,
    max_tokens: int | None,
    replied: bool,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float | None:
    """What one request cost, priced here, when the provider reported no cost
    (bedrock, gemini, openai-compat and the direct vendors return tokens or
    nothing: a running total that added $0 for them never stopped, 1d on
    PR 406).

    From the tokens the response reports, at `rates`. A figure the response
    lacks is estimated: the prompt's own length for the input, and
    `max_tokens` for an output that was returned but not counted. A
    request that raised returns no output, so only its input is counted.
    Tokens read from the prompt cache or written to it are each at their own
    rate (741, `prompt_parts` says which is which). A batch's discount isn't
    modeled, so its figure is above the bill.
    None when `rates` has no price, which the admission check has refused.
    """
    if rates.free:
        return 0.0
    if not rates.priced:
        return None
    tokens_in = input_tokens if input_tokens is not None else prompt_tokens
    tokens_out = (
        output_tokens if output_tokens is not None else ((max_tokens or 0) if replied else 0)
    )
    return (
        tokens_in * (rates.input_per_million or 0.0)
        + cache_read_tokens * rates.cache_read_rate
        + cache_write_tokens * rates.cache_write_rate
        + tokens_out * (rates.output_per_million or 0.0)
    ) / 1_000_000


def refuse_unpriced(rates: Rates, ceiling: float) -> None:
    """Under a ceiling, a hosted model with no price is refused by name: for a
    cascade, the hop's, with the provider it was looked up for (744)."""
    if not rates.priced:
        hop = next((hop for hop in rates.hops if not hop.priced), None)
        named = f"{hop.model} (provider {hop.provider})" if hop else rates.model
        line1 = format_refusal(
            f"spend: a ceiling of {usd(ceiling)} is set and {named} has no price in the model map"
        )
        raise SpendRefused(
            f"{line1}\n"
            f"A spend ceiling of {usd(ceiling)} is set, and {named} has no price in the "
            "model map, so this run's cost can't be bounded; it is not assumed to be free. "
            "Use a model the map prices, a local model, or remove the ceiling "
            f"(`{BUDGET}.{MAX_USD}` in config, or `--max-cost`)."
        )


def refuse_if_over(planned: Estimate, ceiling: float) -> None:
    """Raise `SpendRefused` unless `planned` fits under `ceiling`."""
    refuse_unpriced(planned.rates, ceiling)
    bound = planned.usd
    if bound is None or bound <= ceiling:
        return
    line1 = format_refusal(
        f"spend: this run is estimated at {usd(bound)}, above the ceiling of {usd(ceiling)}"
    )
    raise SpendRefused(
        f"{line1}\n"
        f"This run is estimated at {usd(bound)}, above the ceiling of {usd(ceiling)}, "
        "so no request was made.\n" + _what_was_planned(planned)
    )


def refuse_past_room(planned: Estimate, meter: Meter) -> None:
    """Raise `SpendRefused` unless `planned` fits what `meter` has left: a step of a
    build, whose ceiling is the build's (783, product's ruling). Past this point the build
    stops, so `meter` says so, as `refuse_resend` does. A meter past its ceiling, or already
    refused, stops as `Meter.check` does."""
    refuse_unpriced(planned.rates, meter.ceiling)
    meter.check()
    bound = planned.usd
    if bound is None or bound <= meter.room:
        return
    meter.stopped = True
    left = f"{usd(meter.room)} of {usd(meter.ceiling)}"
    raise SpendRefused(
        format_refusal(f"spend: this step is estimated at {usd(bound)}, and {left} remains")
        + f"\nThis step is estimated at {usd(bound)}, and {left} remains after "
        f"{usd(meter.spent)} spent, so no request was made.\n" + _what_was_planned(planned)
    )


def _what_was_planned(planned: Estimate) -> str:
    return (
        f"  {planned.calls} request(s), about {planned.input_tokens:,} input token(s) in all, "
        f"{planned.max_tokens:,} output token(s) allowed each\n"
        f"  rates: {planned.rates.describe()}\n"
        "  The figure is an estimate: every output is priced at its token limit, the input "
        "at three characters a token (low for text dense in digits), and a re-send with a "
        "larger budget is not in it.\n"
        + (
            "  A cascade's request is priced at every hop, since one that hops pays both.\n"
            if planned.rates.hops
            else ""
        )
        + f"  Raise `{BUDGET}.{MAX_USD}` or `--max-cost`, or narrow the run."
    )


def refuse_resend(
    planned: Estimate,
    meter: Meter,
    reason: str | None,
    *,
    came_back: str = "empty",
    first_max_tokens: int = 0,
    counted: float = 0.0,
) -> None:
    """Raise `SpendRefused` unless sending a request again fits under what the
    run has left (726, 783). Past this point the run stops: `meter` says a request
    wasn't made, and `Meter.check` lets nothing more leave under it, for a caller
    that swallows the exception.

    `reason` is why a reply broke off, for that path. Without one the reply came
    back whole and `came_back` says how, and the refusal names the room the
    re-send would have had. `counted` is what this call has billed that `meter`
    doesn't hold yet, since its row comes after the call."""
    bound = planned.usd
    spent = meter.spent + counted
    if bound is None or spent + bound <= meter.ceiling:
        return
    meter.stopped = True
    if reason is None:
        ceiling = usd(meter.ceiling)
        line1 = format_refusal(
            f"spend: sending a reply that came back {came_back} again would pass "
            f"the ceiling of {ceiling}"
        )
        room = f"{planned.max_tokens:,} output tokens"
        if first_max_tokens and planned.max_tokens > first_max_tokens:
            room += f", {planned.max_tokens / first_max_tokens:.1f}x its budget of "
            room += f"{first_max_tokens:,}"
        raise SpendRefused(
            f"{line1}\n"
            f"Sending it to {planned.rates.model} again with room for {room} is estimated at "
            f"up to {usd(bound)}. With the {usd(spent)} this run has counted, that is above "
            f"the ceiling of {ceiling}, so it wasn't sent again.\n"
            "  The first request was billed, and is counted.\n"
            f"  Raise `{BUDGET}.{MAX_USD}` or `--max-cost`, or run it again."
        )
    line1 = format_refusal(
        f"spend: sending a broken-off reply again would pass the ceiling of {usd(meter.ceiling)}"
    )
    raise SpendRefused(
        f"{line1}\n"
        f"The reply stopped before its end ({reason}), and sending it again is estimated at "
        f"{usd(bound)}. With the {usd(spent)} this run has counted, that is above the "
        f"ceiling of {usd(meter.ceiling)}, so it wasn't sent again.\n"
        "  What had arrived was dropped. The first request reached the vendor and may be "
        "billed; it is counted with its output at the token limit, because the output's "
        "count comes at the end of a reply.\n"
        f"  Raise `{BUDGET}.{MAX_USD}` or `--max-cost`, or run it again."
    )


class Meter:
    """The running total of one run, kept from each response's cost."""

    def __init__(self, ceiling: float, planned: int | None = None):
        self.ceiling = ceiling
        self.planned = planned
        self.spent = 0.0
        self.completed = 0
        self.unknown = 0
        #: Requests whose cost the provider did not report, priced here from
        #: their tokens at the model map's rates (or, with no tokens, from the
        #: prompt and `max_tokens`): an estimate, said as one.
        self.estimated = 0
        #: True once `check`, `refuse_resend` or `refuse_past_room` has refused a call:
        #: from then on some request a caller made was not sent, and what it got in place of
        #: an answer is not a result (a harness that swallows provider failures
        #: must look at this, not at the exception). `check` refuses every call
        #: after it, so a refusal somebody caught doesn't let the next one go.
        self.stopped = False

    def add(self, cost: float | None, *, whole: bool = True, estimated: bool = False) -> None:
        """Count one completed request. `whole` is False when `cost` is only
        the part of the request's cost that is known (its last attempt, where
        an earlier one has no price): it is added to the total and the request
        is still counted as of unknown cost, so the account never reads as a
        complete figure."""
        self.completed += 1
        if estimated:
            self.estimated += 1
        if cost is None:
            self.unknown += 1
            return
        self.spent += cost
        if not whole:
            self.unknown += 1

    @property
    def room(self) -> float:
        """What is left under the ceiling."""
        return max(self.ceiling - self.spent, 0.0)

    def check(self) -> None:
        """Raise `SpendStopped` if the total is at or past the ceiling, where the
        call that crossed it has completed, or if a request was refused before it
        got there. This one is not made."""
        if self.spent < self.ceiling:
            if not self.stopped:
                return
            raise SpendStopped(
                f"Stopped: a request was refused earlier in this run at the ceiling of "
                f"{usd(self.ceiling)}, so no further request was made. " + self.account(),
                spent=self.spent,
                ceiling=self.ceiling,
                completed=self.completed,
            )
        self.stopped = True
        raise SpendStopped(
            f"Stopped: the run's cost reached {usd(self.spent)}, past the ceiling of "
            f"{usd(self.ceiling)}, so no further request was made. " + self.account(),
            spent=self.spent,
            ceiling=self.ceiling,
            completed=self.completed,
        )

    def account(self) -> str:
        """REQUESTED beside COMPLETED, so a short run never reads as a cheap
        one. REQUESTED is the planned count where the command knew it."""
        requested = f"{self.planned}" if self.planned is not None else "not known up front"
        notes = []
        if self.estimated:
            notes.append(f"{self.estimated} priced from their tokens at the map's rates")
        if self.unknown:
            notes.append(f"{self.unknown} of unknown cost")
        said = f" ({'; '.join(notes)})" if notes else ""
        return f"REQUESTED {requested}, COMPLETED {self.completed}{said}."
