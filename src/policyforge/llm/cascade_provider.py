"""Runs a cheap model and falls back to a stronger one when the cheap model
demonstrably could not do the job.

The measurement this is built on: `deepseek-v4-flash` scores 92% routing,
100% resolution, 100% expansion at $0.0013 a sweep; `deepseek-v4-pro`
scores 97/100/100 at $0.0607, forty-seven times the price for one extra
routing case. Paying Pro rates for every call to cover the rare one is the
wrong trade, and so is never having Pro available.

**What counts as "could not do the job" is narrow on purpose.** Only
`ReasoningBudgetExhausted` escalates by default: the model spent its whole
budget deliberating, twice, and never began an answer. That is a fact the
provider layer can see for itself, unambiguously, without knowing anything
about the task.

Everything more interesting than that — a wrong routing decision, an answer
citing a passage it should not, an unfilled placeholder reproduced as fact
— is invisible here, and deliberately so. `LLMProvider.generate()` receives
a system prompt, a user prompt and a budget; it never sees the passages,
so it cannot run `zardoz/answer.py`'s integrity checks. A cascade gated on
*those* belongs in `answer_question`, which holds the question, the
passages, the provider and the verdict at once. It is a separate piece of
work and is on the roadmap. This one is the floor, not the ceiling.

Nothing is hidden. The `LLMResponse.model` of an escalated call names the
model that actually answered, so a caller can always tell which one it got.
"""

from __future__ import annotations

from . import escalation
from ._inline_thinking import ReasoningBudgetExhausted
from .base import LLMProvider, LLMResponse, RequestAbandoned, combined_source
from .boundary import LOCAL

#: Failures that mean "this model could not produce an answer", as opposed
#: to "this model produced a bad answer" (invisible here) or "the request
#: never ran" (a rate limit or a dead key, which the stronger model would
#: hit too — escalating those would double the bill to fail twice).
ESCALATE_ON: tuple[type[Exception], ...] = (ReasoningBudgetExhausted,)


#: What every provider's `generate_json` and `generate_grounded` send when the caller
#: names no limit, as `generate` does here: the budget of a hop that names none.
_HALF_DEFAULT_MAX_TOKENS = 4096


def _is_local(half) -> bool:
    """Whether `half` classifies as on this machine. A nested cascade has no class of its
    own to read here: it asks this of each of its hops."""
    return getattr(getattr(half, "classification", None), "klass", None) == LOCAL


class CascadeProvider(LLMProvider):
    """Tries `primary`, falls back to `escalate_to` on a recoverable failure.

    Both are ordinary providers, so a cascade can pair any two models —
    local and hosted, cheap and strong, or two vendors for redundancy.
    """

    def __init__(
        self,
        *,
        primary: LLMProvider,
        escalate_to: LLMProvider,
        escalate_on: tuple[type[Exception], ...] = ESCALATE_ON,
    ):
        self._primary = primary
        self._escalate_to = escalate_to
        self._escalate_on = escalate_on
        #: Counters, so a run can report how often the cheap model sufficed.
        #: The whole economic case rests on that ratio being high, and an
        #: unmeasured cascade is one nobody can tell is working.
        self.primary_calls = 0
        self.escalations = 0

    @property
    def model(self) -> str:
        """What this provider is, for anything that logs a model name."""
        return (
            f"{getattr(self._primary, 'model', '?')} -> {getattr(self._escalate_to, 'model', '?')}"
        )

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.2,
        **kwargs,
    ) -> LLMResponse:
        # `**kwargs` carries `effort`, `cache` and `cache_prefix`, which a
        # caller passes only after asking the flags below — and the flags say
        # yes only when both halves take them, so both halves can be handed
        # the request unchanged.
        request = {
            "system": system,
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            **kwargs,
        }
        return self._run(lambda half: half.generate(**request), max_tokens=max_tokens)

    def _run(self, call, *, max_tokens: int):
        """`call(primary)`, then `call(escalate_to)` on a recoverable failure.

        `max_tokens` is what the hop will be sent with, so what the ceiling is asked
        about. The primary's own limit can be another figure, clamped or re-sent.
        """
        self.primary_calls += 1
        primary_local = _is_local(self._primary)
        try:
            with escalation.hop(primary_local):
                answered = self._answered(call(self._primary), self._primary)
            # An empty reply that stopped normally is a decision and it stands, except from a
            # local hop held to a limit by a caller who can go on (800).
            if not escalation.holds_hop(primary_local) or answered.text.strip():
                return answered
            failed = answered
        except (*self._escalate_on, RequestAbandoned) as exc:
            # A timeout isn't one of the failures above, except on that same hop: reaching the
            # limit is what the next hop is for.
            if not isinstance(exc, self._escalate_on) and not escalation.holds_hop(primary_local):
                raise
            failed = exc
        self.escalations += 1

        # **The primary's attempts were billed** (#343). Its exhaustion is
        # caught here, so it never reaches the ledger as an exception: the
        # hop to the stronger model is announced before it is sent, like any
        # re-send (#361), which keeps the primary's last billed attempt in
        # this call's `escalations`; and its cost is added to what the call
        # returns or raises, so the row's cost is everything the call billed.
        #
        # A hop on this machine billed nobody, whatever it reported or gave up on: its figure and
        # its attempts stay off the row and the meter (800, eng3's 804/11558).
        billed = None if primary_local else getattr(failed, "cost_usd", None)
        from .ledger import admit_resend

        # The hop asks the ceiling whether or not the primary billed anything (783), and says
        # so whether or not it did: the stronger model may be the first request of the turn to
        # leave the machine.
        primary_billed = not primary_local and (
            getattr(failed, "request_id", None) is not None or billed is not None
        )
        timed_out = isinstance(failed, RequestAbandoned)
        admit_resend(
            whole_call_cost=billed,
            model=getattr(self._escalate_to, "model", "?"),
            first_max_tokens=getattr(failed, "max_tokens", None) or max_tokens,
            max_tokens=max_tokens,
            input_tokens=getattr(failed, "input_tokens", None),
            first_request_id=getattr(failed, "request_id", None),
            first_cost_usd=getattr(failed, "last_cost_usd", None),
            first_cost_source=getattr(failed, "cost_source", None),
            first_output_tokens=getattr(failed, "output_tokens", None),
            first_stop_reason=None if timed_out else getattr(failed, "stop_reason", "length"),
            came_back="with nothing by the limit" if timed_out else None,
            first_model=getattr(self._primary, "model", None),
            first_local=primary_local,
            unmetered=escalation.UnmeteredAttempt(
                model=getattr(self._primary, "model", None),
                max_tokens=getattr(failed, "max_tokens", None),
                input_tokens=getattr(failed, "input_tokens", None),
                output_tokens=getattr(failed, "output_tokens", None),
                cached_input_tokens=getattr(failed, "cached_input_tokens", None),
                prompt_tokens_read=getattr(failed, "prompt_tokens_read", None),
                cost_usd=getattr(failed, "last_cost_usd", None),
            )
            if primary_billed
            else None,
        )

        # Outside the `except` so that a failure of the stronger model is
        # reported on its own terms rather than chained to the first one.
        # "Pro also ran out of room" is the useful message; "Pro failed
        # while handling Flash failing" buries it.
        #
        # A cost of None means "billed, amount unknown" (a provider that
        # reports no cost), so the sum stays None rather than becoming the
        # known part presented as the whole. The known parts are not lost:
        # each billed attempt is in the row's `escalations` (1d on #378). An
        # exception with no `cost_usd` at all never reached a bill we can see.
        #
        # The other order too (#382): a primary that billed an UNKNOWN amount
        # (a request id and no cost) leaves the total unknown, so the
        # stronger model's known cost is not the row's cost. It is kept as
        # `last_cost_usd`, which the row records when its total is None.
        # "Billed" is read by an id or a cost, on a hop not on this machine.
        # **Residual, named:** an OpenAI-compatible endpoint that sends no `id`
        # raises an exhaustion carrying neither, so it shows no bill here: the
        # row's cost stays the stronger model's, although both of its attempts
        # reached the endpoint. The hop is announced, and the run's summary
        # says that attempt as a re-send of unknown cost.
        unknown = primary_billed and billed is None
        # A summed cost is a bill only if every part was (#87).
        billed_source = getattr(failed, "cost_source", None)
        # A hop given up on may have billed for what it wrote, and the row says so (#465).
        given_up = () if primary_local else tuple(getattr(failed, "abandoned_attempts", None) or ())
        try:
            with escalation.hop(_is_local(self._escalate_to)):
                response = call(self._escalate_to)
        except Exception as second:
            if given_up:
                second.abandoned_attempts = given_up + tuple(
                    getattr(second, "abandoned_attempts", None) or ()
                )
            if billed is not None:
                if not hasattr(second, "cost_usd"):
                    second.cost_usd = billed
                    second.cost_source = billed_source
                elif second.cost_usd is not None:
                    second.cost_usd += billed
                    second.cost_source = combined_source(
                        getattr(second, "cost_source", None), billed_source
                    )
            elif unknown and getattr(second, "cost_usd", None) is not None:
                second.cost_usd = None
            raise
        self._answered(response, self._escalate_to)
        if given_up:
            response.abandoned_attempts = given_up + tuple(response.abandoned_attempts or ())
        if billed is not None and response.cost_usd is not None:
            response.cost_usd += billed
            response.cost_source = combined_source(response.cost_source, billed_source)
        elif unknown:
            response.cost_usd = None
        return response

    @staticmethod
    def _answered(response, half):
        """Say which half answered, for a ceiling to price it at that hop's rates
        (744). A nested cascade has already said."""
        if response.hop is None:
            response.hop = getattr(half, "model", None)
        return response

    # ---- capabilities: a flag is true only when both halves honor it ----
    #
    # The rule, stated once because "the cascade supports X" is ambiguous
    # when the halves differ: **the cascade advertises a capability only
    # when both halves do.** Which half answers a given request is decided
    # by a runtime failure, after the request was built, so a caller that
    # was promised a capability has to get it from whichever half answers.
    # For a shape-changing capability (schema, grounding) the alternative is
    # a JSON reply most of the time and prose the rest, or verified citation
    # spans until the day an escalation returns bare markers. For a request
    # hint (effort, caching) the alternative is a `TypeError` from a half
    # whose `generate` does not take the argument, or a hint silently dropped
    # on escalation. Both are the kind of difference nobody notices until it
    # matters, which is what the flags exist to prevent.
    #
    # The cost of the rule is that a local + hosted cascade advertises the
    # local half's capabilities, and a user who wants effort or citations on
    # the hosted half configures it directly. `policyforge llm-check` prints
    # the table for the cascade as configured, so that trade is visible.
    #
    # Until this was written, only `supports_schema` was forwarded and the
    # other four fell to the base class's False — so a flash -> pro cascade
    # of two capable models sent no effort, marked no cache prefix and asked
    # for no citations, the same class of silent loss as the ledger wrapper
    # bug that cost a release. `tests/test_cascade_provider.py` now discovers
    # every flag on `LLMProvider` and holds the cascade to this rule.

    def _both(self, flag: str) -> bool:
        """Read through `getattr` as `llm/effort.py` reads them: a half that
        never heard of a flag does not support it."""

        def ask(half) -> bool:
            method = getattr(half, flag, None)
            return bool(method and method())

        return ask(self._primary) and ask(self._escalate_to)

    def max_output_tokens(self) -> int | None:
        """The smaller of the halves' published ceilings (#3).

        Either half may be the one that answers, so a budget sized for the
        cascade must fit both. A half that publishes none adds no bound: it
        clamps nothing itself either. None when neither half publishes one.
        """
        known = []
        for half in (self._primary, self._escalate_to):
            ask = getattr(half, "max_output_tokens", None)
            value = ask() if ask else None
            if value:
                known.append(int(value))
        return min(known) if known else None

    def ceiling_holder(self) -> str | None:
        """Which half's figure `max_output_tokens` is. A reply from the other half
        goes to that figure too, so it can't be called the replying model's (801)."""
        known = []
        for half in (self._primary, self._escalate_to):
            ask = getattr(half, "max_output_tokens", None)
            value = ask() if ask else None
            if value:
                inner = getattr(half, "ceiling_holder", None)
                known.append(
                    (int(value), (inner() if inner else None) or getattr(half, "model", None))
                )
        return min(known, key=lambda held: held[0])[1] if known else None

    def why_no_ceiling(self) -> str:
        """Said for a cascade with no ceiling. A half may not have asked the map, so
        "no published maximum" for the model that replied may not be known (801)."""
        return "neither half of this cascade gives a maximum"

    def supports_schema(self) -> bool:
        return self._both("supports_schema")

    def supports_effort(self) -> bool:
        return self._both("supports_effort")

    def supports_caching(self) -> bool:
        return self._both("supports_caching")

    def supports_grounding(self) -> bool:
        return self._both("supports_grounding")

    def supports_batch(self) -> bool:
        """Never, whatever the halves say.

        A batch is one submission answered hours later; there is no per-item
        failure to escalate on and no second submission that would be
        cheaper than the first. A cascade asked for a batch would either
        submit everything to the primary and hand back whatever it returned,
        or submit everything twice. Neither is what a cascade is for, so the
        flag is False and `ssp --batch` says to configure the batching
        provider directly.
        """
        return False

    def generate_json(self, **kwargs) -> LLMResponse:
        return self._run(
            lambda half: half.generate_json(**kwargs),
            max_tokens=kwargs.get("max_tokens", _HALF_DEFAULT_MAX_TOKENS),
        )

    def generate_grounded(self, **kwargs) -> LLMResponse:
        return self._run(
            lambda half: half.generate_grounded(**kwargs),
            max_tokens=kwargs.get("max_tokens", _HALF_DEFAULT_MAX_TOKENS),
        )

    def check(self) -> bool:
        """Both halves must work.

        Checking only the primary would report a healthy cascade whose
        fallback has a dead key, and the first thing that discovers it
        would be a hard question in front of a user. The half that fails
        lends its reply, so `llm-check` quotes the one that was wrong.
        """
        for half in (self._primary, self._escalate_to):
            if not half.check():
                self.check_reply = getattr(half, "check_reply", None)
                return False
        return True
