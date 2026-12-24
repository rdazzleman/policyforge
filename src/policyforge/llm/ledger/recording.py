"""The recording provider: the wrapper in front of every provider.

`RecordingProvider` admits each call against the boundary and the run's
ceiling, retries and re-sends, and appends a `CallRecord` per call; `wrap` is
how `get_provider` puts it there. The record it writes and the arithmetic
over it are the package's (`policyforge.llm.ledger`), which re-exports these
names, so `ledger.RecordingProvider` and `ledger.wrap` are where they were.
This module reads the record side and the record side never imports it,
except `admit_resend`'s check that a provider is one of these.

A test that patches a name this module reads (`append`,
`DEFAULT_LEDGER_PATH`) patches it here: the package's binding is a different
one.
"""

from __future__ import annotations

import dataclasses
import sys
from datetime import UTC, datetime
from pathlib import Path

from .. import escalation
from ..base import (
    COST_BOUND,
    COST_ESTIMATE,
    COST_PROVIDER,
    LLMProvider,
    LLMResponse,
    PromptTooLong,
    ReplyInterrupted,
    RequestNotSent,
    SchemaReplyError,
    refused_by_check,
)
from ..boundary import LICENSED, ceilings, classify_provider, licensed_agreement
from ..boundary import _agreement_allows as agreement_allows
from ..boundary import exposure as _exposure
from ..spend import CHARS_PER_TOKEN, Estimate, SpendRefused, input_tokens_of, refuse_resend
from . import (
    DEFAULT_LEDGER_PATH,
    REFUSED_REPLIES_DIR,
    SPEND_STOP,
    CallRecord,
    _current_classification,
    _recorded_call,
    _run,
    _run_spend,
    about,
    admit_resend,
    append,
    current_scope,
    keep_refused_reply,
    ledger_enabled,
    ledger_path,
    prompt_digest,
    scope_content,
)

# ---- the recording provider ----------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Charge:
    """One request's cost as the meter counts it (`Meter.add`'s arguments), and
    the table an estimate was priced from, for the row (942)."""

    usd: float | None
    whole: bool = True
    estimated: bool = False
    basis: str | None = None
    #: What the meter put in for what the provider didn't count, as the row
    #: says it (`output at max_tokens`): empty when every figure was counted,
    #: and then `usd` is an estimate, not a bound (942).
    put_in: tuple[str, ...] = ()
    #: An attempt on this row carried the provider's own figure (source
    #: `provider`), so `usd` holds it. An attempt with a row of its own
    #: (`effort`'s) is not on this one, and an estimate is not the provider's.
    priced_inside: bool = False


class RecordingProvider(LLMProvider):
    """Wraps a provider and writes a ledger entry per call.

    A wrapper rather than a line at each call site, because there are
    fourteen call sites across nine modules and the fifteenth is the one
    that would be missed. Everything a caller can do to this object it can
    do to the provider inside it; the only difference is that the file grows.
    """

    def __init__(
        self,
        inner: LLMProvider,
        *,
        provider_name: str,
        provider_class: str,
        path: Path | None = None,
        agreement: dict | None = None,
        classification=None,
        config: dict | None = None,
        recording: bool = True,
        refused_dir: Path | None = None,
    ):
        self._inner = inner
        self._provider_name = provider_name
        self._provider_class = provider_class
        self._path = path or DEFAULT_LEDGER_PATH
        #: Where a refused schema reply is kept (1007): `REFUSED_REPLIES_DIR`
        #: from `wrap`, and beside its own ledger file for a wrapper built by hand.
        self._refused_dir = refused_dir or self._path.parent / "refused-replies"
        #: The declared agreement this provider sends licensed content under,
        #: or None: decided once, from config, in `wrap` (#11).
        self._agreement = agreement
        #: The provider's boundary classification and the config whose
        #: ceilings and agreement decide each call (#327). None for a wrapper
        #: built by hand without them: nothing to decide against.
        self._classification = classification
        self._config = config or {}
        #: False when `llm.ledger.enabled` is false: calls are still DECIDED,
        #: only not written down (#327: a check that lived in the recording
        #: half switched off with the ledger).
        self._recording = recording
        #: The running total when no `run()` block is open (#125).
        self._own_meter = None
        #: Requests this wrapper has sent, one for each row it writes, for a
        #: refusal to say (642). Kept with the ledger off too; only this wrapper's:
        #: a command that builds a wrapper per step has a count per step.
        self._sent = 0

    def _tag_http(self, exc: BaseException) -> None:
        """Say which service an HTTP failure came from (#413): this provider,
        and the variable `llm.api_key_env` names. The wrapper made the
        request, so the status code is never what decides whose credential
        to point at."""
        import requests

        from ..base import ProviderHttpError

        if not isinstance(exc, (requests.exceptions.RequestException, ProviderHttpError)):
            return
        from policyforge.http_service import LLM, Service, tag

        llm = self._config.get("llm") if isinstance(self._config.get("llm"), dict) else {}
        tag(
            exc,
            Service(
                LLM,
                f"the {self._provider_name} model provider",
                str((llm or {}).get("api_key_env") or ""),
                str(getattr(self._inner, "refused_credential_advice", "") or ""),
            ),
        )

    def _spend_meter(self):
        """The running total of this run, or None when no ceiling is set.

        The ceiling is `budget.max_usd` in the config this provider was
        built with (`--max-cost` is applied over it by the command), so every
        command that goes through `get_provider` is covered the day it is
        written. The total belongs to the `run()` block in force, and to
        this provider instance when there is none.
        """
        from .. import spend

        ceiling = spend.ceiling_of(self._config)
        if ceiling is None:
            return None
        holder = _run_spend.get()
        if holder is not None:
            if holder["meter"] is None:
                holder["meter"] = spend.Meter(ceiling, holder["planned"])
            return holder["meter"]
        if self._own_meter is None:
            self._own_meter = spend.Meter(ceiling)
        return self._own_meter

    def _charge(
        self,
        system,
        prompt,
        response,
        billed,
        cost,
        last_cost,
        max_tokens,
        extra_chars,
        abandoned: int = 0,
    ) -> _Charge:
        """What one request costs on the running total, and on its row (942).

        A cost the provider reported goes on as it is. One it did not (only
        LiteLLM reports a cost; the rest return tokens, or nothing) is priced
        here from the tokens at the model map's rates, never added as $0: a
        ceiling that held for one provider and not another is a setting that
        does nothing where it matters (#125, 1d on PR 406). Priced with no
        ceiling set too, so the row says what a meter would have counted:
        one price, read by the meter and by the ledger (product on 942).

        Each abandoned attempt (#465) is priced at its worst case, the prompt
        plus `max_tokens` of output, because the vendor may have billed what it
        generated and nothing came back to say: counting it as $0 let repeated
        timeouts run under a ceiling at the price of one clean call (1d on
        PR 497). It is a bound, and the row says so (`put_in`), as it does for
        a prompt or an output the provider didn't count.

        Every prompt token is at its own rate and every attempt the call made is
        counted (741): `spend.prompt_parts` splits the prompt, and an empty
        reply re-sent on this row comes from `escalation.take_unmetered`. A
        cascade's hop is at that hop's own rates (744, `_rates_of`).
        """
        from .. import spend

        earlier = escalation.take_unmetered()
        if cost is not None:
            # A reported cost on the row is the call's, every attempt in it.
            return _Charge(cost)
        # A request that raised reads as the model its error names. One that names
        # none under a cascade reads as the sum of its hops: above the bill, never below.
        if response is not None:
            model = response.hop or response.model or self.model
        else:
            model = getattr(billed, "model", None) or self.model
        rates = self._rates_of(model)
        prompt_tokens = spend.input_tokens_of(system, prompt) + -(
            -extra_chars // spend.CHARS_PER_TOKEN
        )
        # A request that raised after billing carries what it used on the
        # exception (`ReasoningBudgetExhausted`: the last attempt's tokens, #343),
        # and the limit it was given where the output was spent against it.
        if response is not None:
            usage, output_tokens = response, response.output_tokens
            replied, limit = True, max_tokens
        else:
            usage, output_tokens = billed, getattr(billed, "output_tokens", None)
            spent_against = getattr(billed, "max_tokens", None)
            replied = output_tokens is not None or spent_against is not None
            limit = spent_against if spent_against is not None else max_tokens
        priced = spend.cost_of_response(
            rates=rates,
            output_tokens=output_tokens,
            prompt_tokens=prompt_tokens,
            max_tokens=limit,
            replied=replied,
            **spend.prompt_parts(usage),
        )
        first = [self._attempt_cost(attempt, model, prompt_tokens) for attempt in earlier]
        known = [part for part in first if part is not None]
        if priced is None:
            # No price at all: what is known is the attempts that have a figure.
            parts = known if last_cost is None else [last_cost, *known]
            return _Charge(sum(parts) if parts else None, whole=False)
        if last_cost is not None and last_cost > priced:
            priced = last_cost  # the known part is never counted as less
        put_in = []
        if getattr(usage, "input_tokens", None) is None:
            put_in.append("prompt from its length")
        if output_tokens is None:
            put_in.append("output at max_tokens" if replied else "no output")
        if abandoned:
            put_in.append(f"{abandoned} abandoned attempt(s) at max_tokens")
            each = spend.cost_of_response(
                rates=rates,
                input_tokens=None,
                output_tokens=None,
                prompt_tokens=prompt_tokens,
                max_tokens=max_tokens,
                replied=True,
            )
            priced += abandoned * (each or 0.0)
        return _Charge(
            priced + sum(known),
            whole=len(known) == len(first),
            estimated=not rates.free,
            basis=rates.source,
            put_in=tuple(put_in),
            priced_inside=any(
                attempt.cost_usd and attempt.cost_source == COST_PROVIDER for attempt in earlier
            ),
        )

    def _attempt_cost(self, attempt, model, prompt_tokens) -> float | None:
        """What an attempt on a re-send's row cost: the provider's figure, or
        its tokens at the rates of the model it names. None when neither is to be
        had. A reported 0.0 goes through the tokens: under a local provider class
        those come to $0, and a paid model's 0.0 is an unpriced map (#465). A
        cascade's first hop names another model, and is at that one's rates."""
        from .. import spend

        if attempt.cost_usd:
            return attempt.cost_usd
        return spend.cost_of_response(
            rates=self._rates_of(attempt.model or model),
            output_tokens=attempt.output_tokens,
            prompt_tokens=prompt_tokens,
            max_tokens=attempt.max_tokens,
            replied=True,
            **spend.prompt_parts(attempt),
        )

    def _rates_of(self, model: str):
        """`model`'s rates under this provider. A cascade's class is its most exposed
        half's, which would read a local hop as hosted, so a hop goes by its own or by
        what the organization declared on the block; the cascade's own name is the sum
        of them (744)."""
        from .. import spend

        classified = self._classification
        if classified is None or not classified.parts:
            return spend.rates_for(model, self._provider_class)
        whole = spend.rates_of(classified)
        if model == self.model:
            return whole
        return whole.hop_named(model) or spend.rates_for(model, self._provider_class)

    def spend_meter(self):
        """The running total of the run in force, or None when no ceiling is
        set. For a harness that swallows provider failures on purpose and so
        cannot learn of a stop from the exception (`evals`, #125)."""
        return self._spend_meter()

    def _admit(self) -> None:
        """Refuse a call that would break a spend ceiling, then one that may
        not go to this provider."""
        self._admit_spend()
        self._admit_boundary()

    def _admit_spend(self) -> None:
        """Under a ceiling (#125): refuse a hosted model that can't be priced, and
        make no further call once the run's total has passed it or a re-send has
        been refused (783): a caller that catches a refusal doesn't get another."""
        from .. import spend

        meter = self._spend_meter()
        if meter is None:
            return
        spend.refuse_unpriced(self._rates_of(self.model), meter.ceiling)
        try:
            meter.check()
        except spend.SpendStopped as stopped:
            self._record_stop(stopped)
            raise

    def _record_stop(self, stopped) -> None:
        """Write the stop into the ledger file (not into the run's rows: it
        is not a request)."""
        if not self._recording:
            return
        scope = current_scope()
        append(
            CallRecord(
                timestamp=datetime.now(UTC).isoformat(),
                provider=self._provider_name,
                provider_class=self._provider_class,
                model=self.model,
                subject=scope.subject if scope else None,
                site=scope.site if scope else None,
                content_class=scope.content_class if scope else None,
                content_reason=(scope.content_reason or None) if scope else None,
                scope_id=scope.id if scope else None,
                cost_usd=round(stopped.spent, 6),
                stop_reason=SPEND_STOP,
                error=str(stopped),
            ),
            self._path,
        )

    def _admit_boundary(self) -> None:
        """Refuse before any byte leaves, if what this call sends may not go
        to this provider (#327, CR-01/02/03/10); print the licensed notice
        once, if it may and the boundary says the call carries it (#888).

        THE decision for every language-model call: a call site can't forget
        it, because every provider `get_provider` builds comes through here.
        Read from the scope (`scope_content`): the class a caller named, or
        the organization's own material. A command's own earlier check
        (`boundary.enforce`) may still refuse first, with its own message;
        the two agree, because both ask `boundary.check`.
        """
        if self._classification is None:
            return
        from ..boundary import (
            ENFORCE_ADVICE,
            BoundaryViolation,
            check,
            notify_licensed,
            refusal_advice,
        )

        decision = check(scope_content(), self._classification, self._config)
        if not decision.allowed:
            raise BoundaryViolation(
                "Refusing to send this to the configured model.\n"
                f"{decision.explain(sent_earlier=self._sent, recorded=self._recording)}\n"
                + refusal_advice(decision, otherwise=ENFORCE_ADVICE)
            )
        notify_licensed(decision, self._config, recorded=self._recording)

    @property
    def inner(self) -> LLMProvider:
        """The provider underneath, for callers that need the real thing."""
        return self._inner

    @property
    def model(self) -> str:
        return getattr(self._inner, "model", "?")

    def __getattr__(self, name: str):
        """Anything not defined here comes from the provider inside.

        Wrapping every provider in `get_provider` made this necessary rather
        than merely tidy. `_Metered.summary()` in `scripts/eval_zardoz.py`
        reaches for `escalations` and `primary_calls` to report how often a
        cascade needed its stronger half, and an opaque wrapper would have
        made a working cascade indistinguishable from a dead one again —
        the exact regression that counter was added to fix.

        **It does not reach anything `LLMProvider` already defines.** Python
        consults `__getattr__` only after normal lookup fails, and every
        `supports_*` flag exists on the base class as `return False`. So a
        flag this class does not override answers False for every provider,
        whatever the one inside would say — which is how native citations,
        effort, prompt caching and batching all went dark on Anthropic and
        Vertex for two days while every test passed. Each flag is therefore
        delegated explicitly below, and `tests/test_llm_ledger.py` discovers
        the flags from the base class rather than from a list here, so a new
        one cannot be added without the wrapper learning to forward it.
        """
        # Only reached for attributes this class does not define, so the
        # recursion guard is on the one attribute that could be missing
        # during unpickling before __init__ has run.
        if name.startswith("__") or name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)

    def _sent_at_most_twice(
        self, send, *, system: str, prompt: str, max_tokens: int | None, extra_chars: int = 0
    ) -> LLMResponse:
        """`send()`, and once more if the reply breaks off (726, product's
        ruling): a transient failure mustn't end a run the user paid to start,
        and only this wrapper knows what the run has spent. What goes again is
        the request that broke, not the whole of `send()`, which may be several.
        Each attempt is a row. A second break raises, and the caller's `except`
        records it.

        A re-send asks the ceiling from inside `send()` too (`admit_resend`, 783).
        Refused, the attempt before it has no re-send to carry it, so it gets its
        own row here, the one place that holds the prompt."""
        prompt_tokens = input_tokens_of(system, prompt) + -(-extra_chars // CHARS_PER_TOKEN)
        token = _recorded_call.set((self, prompt_tokens))
        try:
            return self._sent_with_one_retry(
                send,
                system=system,
                prompt=prompt,
                max_tokens=max_tokens,
                extra_chars=extra_chars,
                prompt_tokens=prompt_tokens,
            )
        except SpendRefused as refused:
            if refused.first_attempt is not None:
                attempt, refused.first_attempt = refused.first_attempt, None
                self._record(
                    system=system,
                    prompt=prompt,
                    response=None,
                    error=type(refused).__name__,
                    billed=attempt,
                    max_tokens=max_tokens,
                    extra_chars=extra_chars,
                )
            raise
        finally:
            _recorded_call.reset(token)

    def _sent_with_one_retry(
        self, send, *, system, prompt, max_tokens, extra_chars, prompt_tokens
    ) -> LLMResponse:
        try:
            return send()
        except ReplyInterrupted as interrupted:
            self._record(
                system=system,
                prompt=prompt,
                response=None,
                error=type(interrupted).__name__,
                billed=interrupted,
                max_tokens=max_tokens,
                extra_chars=extra_chars,
            )
            tokens = interrupted.input_tokens
            # Asked before it goes, and kept for the next row, as `effort` does with
            # an attempt that has its own row (#361). The run line counts it from there.
            admit_resend(
                reason=interrupted.reason,
                model=interrupted.model or self.model,
                first_max_tokens=interrupted.max_tokens or 0,
                max_tokens=interrupted.max_tokens or 0,
                input_tokens=tokens if tokens is not None else prompt_tokens,
                first_request_id=interrupted.request_id,
                came_back=f"broken off ({interrupted.reason})",
            )
            again = interrupted.again
        try:
            return again()
        except RequestNotSent:
            escalation.take()  # it never left, so no row is to say it did
            raise
        except ReplyInterrupted as second:
            second.after_the_re_send(self._provider_name)
            raise

    def _refuse_resend_past_ceiling(
        self, prompt_tokens: int, reason, whole_call_cost, announced: dict, read=None
    ) -> None:
        """`refuse_resend` for one announcement (783). What this call has billed
        and the meter doesn't hold yet counts: the attempt before this re-send and
        any earlier one on this call's row. A model name the map doesn't know, as a
        reply may carry, is priced as this provider's own, so it can't pass unasked."""
        meter = self._spend_meter()
        if meter is None:
            return
        model = announced["model"]
        rates = self._rates_of(model)
        if not rates.priced:
            rates = self._rates_of(self.model)
        first = announced.get("unmetered")
        if read is None:
            read = getattr(first, "prompt_tokens_read", None)
        tokens = read if read is not None else announced.get("input_tokens")
        tokens = tokens if tokens is not None else prompt_tokens
        first_budget = announced.get("first_max_tokens") or 0
        attempts = (*escalation.unmetered_so_far(), *((first,) if first else ()))
        counted = sum(self._attempt_cost(a, model, prompt_tokens) or 0.0 for a in attempts)
        if whole_call_cost is not None:
            counted = whole_call_cost
        if reason is None and not counted and meter.spent >= meter.ceiling:
            return  # already past it: the stop the request meets on the way out says so
        if first is not None and first.abandoned_attempts:
            each = Estimate(rates, 1, prompt_tokens, first_budget).usd or 0.0
            counted += len(first.abandoned_attempts) * each
        word = announced.get("came_back") or (
            "empty" if announced.get("empty", True) else "cut off"
        )
        try:
            refuse_resend(
                Estimate(rates, 1, tokens, announced.get("max_tokens") or 0),
                meter,
                reason,
                came_back=word,
                first_max_tokens=first_budget,
                counted=counted,
            )
        except SpendRefused as refused:
            if first is not None:
                refused.first_attempt = dataclasses.replace(
                    first,
                    request_id=announced.get("first_request_id"),
                    cost_source=announced.get("first_cost_source"),
                    cost_usd=first.cost_usd if whole_call_cost is None else whole_call_cost,
                )
            raise

    def _record(
        self,
        *,
        system: str,
        prompt: str,
        response: LLMResponse | None,
        error: str | None = None,
        billed: BaseException | escalation.UnmeteredAttempt | None = None,
        max_tokens: int | None = None,
        extra_chars: int = 0,
        refused_reply: str | None = None,
        refused_by: str | None = None,
    ) -> None:
        # A call that raised after billing (a re-send that came back empty
        # again, `ReasoningBudgetExhausted`) carries what was billed on the
        # exception: the summed cost and the last attempt's id and tokens,
        # which would otherwise reach no row at all (#343).
        def _billed(name: str):
            return getattr(billed, name, None) if billed is not None else None

        self._sent += 1
        cost = response.cost_usd if response else _billed("cost_usd")
        last_cost = response.last_cost_usd if response else _billed("last_cost_usd")
        abandoned = tuple(
            (response.abandoned_attempts if response else _billed("abandoned_attempts")) or ()
        )
        if abandoned:
            # The rule here, not only in the provider: an unknown part is never
            # presented as the whole (#343, #382, #465). The known part is the
            # answered request's own cost.
            last_cost = last_cost if last_cost is not None else cost
            cost = None
        # The running total reads the cost whether or not the ledger is on:
        # a ceiling that stopped holding when recording was switched off
        # would be a setting that quietly stops applying (#125).
        charge = self._charge(
            system,
            prompt,
            response,
            billed,
            cost,
            last_cost,
            max_tokens,
            extra_chars,
            len(abandoned),
        )
        meter = self._spend_meter()
        if meter is not None:
            meter.add(charge.usd, whole=charge.whole, estimated=charge.estimated)
        source = response.cost_source if response else _billed("cost_source")
        basis = last_source = None
        kept_last = False
        if cost is None and charge.usd is not None and charge.whole and charge.estimated:
            # What the meter counted is the row's cost, every attempt on the row
            # in it, with its table (942). Where the provider didn't count the
            # call (the prompt, the output, an abandoned attempt), the meter's
            # figure is its worst case: a bound, said as one with what it put in,
            # and the tokens it didn't have stay None (product on 942). A part the
            # provider priced (`last_cost`, an escalation's `first_cost_usd`) is
            # inside that figure, never below its own, and the row says so: a null
            # cost is only for a row the meter counted nothing for (product,
            # 13369), where #378 and #382 kept the known part apart.
            # `last_cost` stays on the row with its own source, so a figure the
            # vendor billed is still read as billed (1d on PR 947), and only that
            # one is called the provider's: LiteLLM's table is an estimate (1d 13404).
            kept_last = last_cost is not None
            last_source = source if kept_last else None
            priced_part = last_source == COST_PROVIDER or charge.priced_inside
            cost = charge.usd
            source = COST_BOUND if charge.put_in else COST_ESTIMATE
            basis = "; ".join(
                part
                for part in (
                    charge.basis,
                    *charge.put_in,
                    "the provider's own figure for the attempt(s) it priced" if priced_part else "",
                )
                if part
            )
        if not self._recording:
            return
        scope = current_scope()
        record = CallRecord(
            timestamp=datetime.now(UTC).isoformat(),
            provider=self._provider_name,
            provider_class=self._provider_class,
            # The model that *answered*, not the one configured. A cascade
            # that escalated wrote this document with its stronger half, and
            # a record naming the cheap one would be false in exactly the
            # situation the record exists for.
            model=(response.model if response is not None else self.model),
            subject=scope.subject if scope else None,
            site=scope.site if scope else None,
            content_class=scope.content_class if scope else None,
            content_reason=(scope.content_reason or None) if scope else None,
            scope_id=scope.id if scope else None,
            input_tokens=response.input_tokens if response else _billed("input_tokens"),
            output_tokens=response.output_tokens if response else _billed("output_tokens"),
            cost_usd=cost,
            cost_source=source,
            price_basis=basis,
            stop_reason=response.stop_reason if response else None,
            cached_input_tokens=(
                response.cached_input_tokens if response else _billed("cached_input_tokens")
            ),
            hidden_output_tokens=response.hidden_output_tokens if response else None,
            stripped_reasoning_chars=(response.stripped_reasoning_chars if response else None),
            request_id=response.request_id if response else _billed("request_id"),
            endpoint=response.endpoint if response else None,
            prompt_sha=prompt_digest(system, prompt),
            error=error,
            escalations=escalation.take(),
            last_cost_usd=last_cost if cost is None or kept_last else None,
            last_cost_source=last_source,
            abandoned_attempts=abandoned,
            licensed_agreement=(
                self._agreement if scope is not None and scope.content_class == LICENSED else None
            ),
            refused_reply=refused_reply,
            refused_by=refused_by,
        )
        append(record, self._path)
        if scope is not None:
            scope.records.append(record)
        collecting = _run.get()
        if collecting is not None:
            collecting.append(record)

    def _record_answer(
        self,
        *,
        system: str,
        prompt: str,
        response: LLMResponse,
        max_tokens: int | None,
        extra_chars: int = 0,
        reply_check=None,
    ) -> None:
        """Record an answered call, and refuse it if the model read less of
        the prompt than was sent (601), or if the caller's `reply_check`
        refuses its shape (1013).

        A server that cuts a long prompt answers what is left with a 200. The
        provider's count of the tokens the model read (`prompt_tokens_read`)
        is held against the words of `system` and `prompt`: a token is never
        more than a word, so a count below the words is a prompt the model did
        not read whole. The row is written with the error, and nothing is
        returned to write from.

        It sees only a cut that leaves fewer tokens than the prompt has words,
        and text dense in digits runs above two tokens a word. Measured on
        qwen3:14b: 700 numbered records are 15,700 tokens and 7,017 words, so
        read as 4,098 they are refused; 374 of them are 8,348 tokens and 3,757
        words, so read as 4,098, half the prompt cut, they pass. Documents, a
        schema and a cache prefix are sent but not counted here, which only
        lowers the bar.
        It assumes no token holds two words; a tokenizer with such tokens could
        be refused here wrongly. No check where the provider gives no count.

        A reply the caller's check refuses (`base.refused_by_check`) is
        recorded as the answered call it was, its billed figures and model
        from the response, with the error `ReplyRefused`, the check's name in
        `refused_by` and the reply kept in 1007's sidecar, named in
        `refused_reply`; then the `ReplyRefused` is raised. A prompt that was
        cut is refused first, and the check isn't run on a reply to part of it.
        A check that breaks (raises anything but `ValueError`) is a bug in the
        check, not a refusal: the row is written with that error and no copy,
        and the exception is raised as it is, so a billed call never loses
        its row to its caller's check.
        """
        read = getattr(response, "prompt_tokens_read", None)
        words = len((system or "").split()) + len((prompt or "").split())
        cut = isinstance(read, int) and not isinstance(read, bool) and read < words
        refused = broken = None
        if not cut:
            try:
                refused = refused_by_check(reply_check, response)
            except Exception as exc:  # noqa: BLE001 - recorded, then raised as it is
                broken = exc
        if cut:
            error = PromptTooLong.__name__
        elif broken is not None:
            error = type(broken).__name__
        else:
            error = type(refused).__name__ if refused is not None else None
        self._record(
            system=system,
            prompt=prompt,
            response=response,
            error=error,
            max_tokens=max_tokens,
            extra_chars=extra_chars,
            refused_reply=self._keep_refused(refused) if refused is not None else None,
            refused_by=refused.refused_by if refused is not None else None,
        )
        if broken is not None:
            raise broken
        if refused is not None:
            raise refused
        if cut:
            raise PromptTooLong(
                f"{response.model or self.model} read {read:,} tokens of a prompt of "
                f"{words:,} words: the server cut the prompt, and the reply answers part of "
                "it. Nothing was written. Raise the server's context length for this model, "
                "or send less.",
                model=response.model or self.model,
                response=response,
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
        # `**kwargs` carries `effort`, `cache` and `cache_prefix`, which
        # `llm/effort.py` passes only after asking the flags above. With the
        # flags forwarded, a fixed signature here would turn every such call
        # into a TypeError — the flags and the arguments travel together.
        self._admit()
        token = _current_classification.set(self._classification or self._provider_class)
        try:
            response = self._sent_at_most_twice(
                lambda: self._inner.generate(
                    system=system,
                    prompt=prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    **kwargs,
                ),
                system=system,
                prompt=prompt,
                max_tokens=max_tokens,
            )
        except (RequestNotSent, SpendRefused):
            # Nothing left this machine, so there is nothing to record (726). A
            # refused re-send's first attempt has its row already.
            raise
        except Exception as exc:
            self._tag_http(exc)
            # Recorded before re-raising. The request reached the vendor and
            # was billed, and the content in it was exposed whether or not a
            # reply came back — which is the half a spend-only meter misses.
            self._record(
                system=system,
                prompt=prompt,
                response=None,
                error=type(exc).__name__,
                billed=exc,
                max_tokens=max_tokens,
            )
            raise
        finally:
            _current_classification.reset(token)
        self._record_answer(system=system, prompt=prompt, response=response, max_tokens=max_tokens)
        return response

    def generate_batch(self, requests, **kwargs) -> dict:
        """A batch is recorded too, one entry per request.

        Without this, `__getattr__` would have found the inner provider's
        method and several hundred narratives would have reached a vendor
        with nothing in the ledger to say so — which is the one thing the
        wrapper exists to make impossible.
        """
        self._admit()
        token = _current_classification.set(self._classification or self._provider_class)
        try:
            answers = self._inner.generate_batch(requests, **kwargs)
        except Exception as exc:
            self._tag_http(exc)
            # Submitted and billed or not, the content left this machine.
            for request in requests:
                self._record(
                    system=request.system,
                    prompt=request.prompt,
                    response=None,
                    error=type(exc).__name__,
                    max_tokens=getattr(request, "max_tokens", None),
                )
            raise
        finally:
            _current_classification.reset(token)
        scope = current_scope()
        for request in requests:
            # Attributed to the request's own id, not to the submission. The
            # per-call scope is what answers "which controls did that model
            # write narratives for", and a batch would otherwise file several
            # hundred narratives under one subject.
            with about(
                request.custom_id,
                site=scope.site if scope else None,
                content_class=scope.content_class if scope else None,
                content_reason=scope.content_reason if scope else "",
            ):
                self._record(
                    system=request.system,
                    prompt=request.prompt,
                    response=answers.get(request.custom_id),
                    max_tokens=getattr(request, "max_tokens", None),
                )
        return answers

    # ---- capability flags, each delegated by hand -----------------------
    #
    # See `__getattr__`: a flag left out here is answered by the base class,
    # not by the provider inside, and the answer is always False. Asked
    # through `getattr`, as `llm/effort.py` asks, because providers are
    # duck-typed: the fakes in the test suite implement `generate` and
    # little else, and one that never heard of a flag does not support it.

    def _inner_supports(self, flag: str) -> bool:
        ask = getattr(self._inner, flag, None)
        return bool(ask and ask())

    def supports_schema(self) -> bool:
        return self._inner_supports("supports_schema")

    def supports_effort(self) -> bool:
        return self._inner_supports("supports_effort")

    def supports_caching(self) -> bool:
        return self._inner_supports("supports_caching")

    def supports_batch(self) -> bool:
        return self._inner_supports("supports_batch")

    def supports_grounding(self) -> bool:
        return self._inner_supports("supports_grounding")

    #: `generate_json` takes `reply_check` and runs it here, before the row is
    #: written (1013). `effort.call_json` asks this, by identity with True, so a
    #: duck-typed fake is never handed an argument it never heard of.
    accepts_reply_check = True

    def generate_json(
        self, *, system: str, prompt: str, schema: dict, reply_check=None, **kwargs
    ) -> LLMResponse:
        self._admit()
        try:
            response = self._sent_at_most_twice(
                lambda: self._inner.generate_json(
                    system=system, prompt=prompt, schema=schema, **kwargs
                ),
                system=system,
                prompt=prompt,
                max_tokens=kwargs.get("max_tokens"),
                extra_chars=len(str(schema)),
            )
        except (RequestNotSent, SpendRefused):
            raise
        except Exception as exc:
            self._tag_http(exc)
            self._record(
                system=system,
                prompt=prompt,
                response=None,
                error=type(exc).__name__,
                billed=exc,
                max_tokens=kwargs.get("max_tokens"),
                extra_chars=len(str(schema)),
                refused_reply=self._keep_refused(exc),
                refused_by=exc.refused_by if isinstance(exc, SchemaReplyError) else None,
            )
            raise
        self._record_answer(
            system=system,
            prompt=prompt,
            response=response,
            max_tokens=kwargs.get("max_tokens"),
            extra_chars=len(str(schema)),
            reply_check=reply_check,
        )
        return response

    def _keep_refused(self, exc: BaseException) -> str | None:
        """The file a refused schema reply was written to, for its row (1007),
        or None when the call failed some other way or nothing is recorded.
        Written before the row, so a row never names a file that isn't there.

        A copy that can't be made is None too: a full disk, a read-only
        checkout, a path too long for Windows, or any other exception from
        making it (15620, 15623). One line on stderr then names the directory
        and the error type, never the reply. The row is still written and the
        call still metered: losing a billed call's row and spend is worse than
        losing the copy. The caller still gets the `SchemaReplyError`."""
        if not self._recording or not isinstance(exc, SchemaReplyError):
            return None
        try:
            return str(keep_refused_reply(exc.text, exc.request_id, self._refused_dir))
        except Exception as failed:  # noqa: BLE001 - the copy is never worth the row (15623)
            print(
                f"policyforge: a refused schema reply could not be kept in "
                f"{self._refused_dir} ({type(failed).__name__}); its ledger row names no file.",
                file=sys.stderr,
            )
            return None

    def generate_grounded(
        self, *, system: str, prompt: str, documents: list, **kwargs
    ) -> LLMResponse:
        """Recorded like `generate_json`.

        The passages go to the vendor as document blocks rather than inside
        the prompt, so they are exposed exactly as a prompt would be — and
        the digest covers only `system` and `prompt`, because hashing the
        documents would make the record depend on the retrieved text
        without saying anything more about which call this was.
        """
        self._admit()
        try:
            response = self._sent_at_most_twice(
                lambda: self._inner.generate_grounded(
                    system=system, prompt=prompt, documents=documents, **kwargs
                ),
                system=system,
                prompt=prompt,
                max_tokens=kwargs.get("max_tokens"),
                extra_chars=len(str(documents)),
            )
        except (RequestNotSent, SpendRefused):
            raise
        except Exception as exc:
            self._tag_http(exc)
            self._record(
                system=system,
                prompt=prompt,
                response=None,
                error=type(exc).__name__,
                billed=exc,
                max_tokens=kwargs.get("max_tokens"),
                extra_chars=len(str(documents)),
            )
            raise
        self._record_answer(
            system=system,
            prompt=prompt,
            response=response,
            max_tokens=kwargs.get("max_tokens"),
            extra_chars=len(str(documents)),
        )
        return response

    def check(self) -> bool:
        """Not recorded.

        `llm-check` sends a fixed two-word probe and is run to find out
        whether a key works. Filling the ledger with those would bury the
        calls that saw real content under the ones that saw none.
        """
        token = _current_classification.set(self._classification or self._provider_class)
        try:
            return self._inner.check()
        except Exception as exc:
            self._tag_http(exc)
            raise
        finally:
            _current_classification.reset(token)


def wrap(provider: LLMProvider, config: dict) -> LLMProvider:
    """Wrap `provider` so every call is decided against the boundary, and
    recorded in the ledger unless config turned that off.

    Always wrapped (#327). This returned the bare provider when the ledger
    was off, and the boundary decision now lives in the wrapper, so turning
    off the record would have turned off the check with it.
    """
    llm = config.get("llm") or {}
    classified = classify_provider(llm)
    return RecordingProvider(
        provider,
        provider_name=str(llm.get("provider", "?")),
        provider_class=classified.klass,
        path=ledger_path(config),
        agreement=_agreement_relied_on(classified, config),
        classification=classified,
        config=config,
        recording=ledger_enabled(config),
        refused_dir=REFUSED_REPLIES_DIR,
    )


def _agreement_relied_on(classified, config: dict) -> dict | None:
    """The agreement a licensed call through this provider depends on: set
    only when the provider is OUTSIDE the licensed ceiling and the declared
    agreement covers it, so a row never claims an agreement it did not need
    (a local model's row carries none)."""
    agreement = licensed_agreement(config)
    if agreement is None:
        return None
    ceiling = ceilings(config)[LICENSED]
    if _exposure(classified.klass) <= _exposure(ceiling):
        return None
    return agreement.as_record() if agreement_allows(classified, ceiling, agreement) else None
