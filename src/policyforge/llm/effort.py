"""How hard a model should think, chosen per call site.

The token budgets in `zardoz/budgets.py` exist because of a shape this
project measured rather than guessed: a reasoning model spends its ceiling
thinking before a one-word answer, so a routing call asking for a single
word needed 800 tokens of headroom and still came back empty one time in
eight. The providers carry a retry for the same reason, at eight times the
budget (`resend.py`).

Both are workarounds for the wrong lever. On current Claude models thinking
is adaptive and `output_config.effort` is the dial: how much the model
spends deliberating is the thing to set, not how much room its deliberation
is allowed to consume. Effort is per request, so it belongs at the call
site — the same request that knows whether it is routing a question or
drafting a Standard.

The tiers below are the ones the budgets already expressed. A call that
picks one word from a closed list, rewrites a question, or lists search
terms is `LOW`. A call that writes a document somebody will be audited
against is `HIGH`.

Nothing here lowers a budget. The budgets were measured, and changing them
is a measured change: `docs/measurements/epochs.md` epoch 2 records what happened when
they were set too tight, and the same evidence is owed before setting them
back down. Effort goes in first, and the budgets come down when a sweep says
they can.
"""

from __future__ import annotations

LOW = "low"
MEDIUM = "medium"
HIGH = "high"

#: One word from a closed list. Deliberation here is the failure mode, not
#: the goal — the router that thinks its way past "documents" has made the
#: shell worse.
ROUTING = LOW
#: A question rewritten into the question it obviously means.
RESOLUTION = LOW
#: The document's own vocabulary, guessed. Wrong guesses cost a retrieval,
#: not a document.
EXPANSION = LOW
#: Reading passages and writing a grounded answer with citations. Mid: the
#: claims have to be checked against the passages, and that is reasoning,
#: but an answer is not a document.
ANSWERING = MEDIUM
#: Judging whether a passage carries a claim. The whole point of the call is
#: the judgment.
ENTAILMENT = MEDIUM
#: Grouping page titles nobody's naming convention reached. A judgment, but
#: over titles rather than requirements, and a wrong group is a proposal a
#: person declines rather than a document they publish.
CLUSTERING = MEDIUM
#: Reading one requirement against candidate controls and quoting the basis
#: for each mapping. A judgment over requirement text, and the output is a
#: proposal a person reviews, never a mapping the pipeline reads unreviewed.
MAPPING = MEDIUM
#: Merging framework requirements into statements a policy is built from.
SYNTHESIS = HIGH
#: Drafting a Standard, Policy or Procedure, and planning or applying an
#: edit to a published one. These are the documents an assessor reads.
DRAFTING = HIGH
EDITING = HIGH
#: One control narrative for a System Security Plan.
NARRATIVE = HIGH


def accepts_effort(provider) -> bool:
    """Whether this provider will actually act on an effort level.

    Asked rather than assumed, for the reason `supports_schema` is asked:
    a provider that cannot honor the parameter would have to accept it and
    ignore it, and the call site would then believe it had set something.
    Read through `getattr` because providers here are duck-typed — the fakes
    in the test suite implement `generate` and nothing else.
    """
    ask = getattr(provider, "supports_effort", None)
    return bool(ask and ask())


def output_ceiling(provider) -> int | None:
    """The provider's published output ceiling, or None if it names none.

    Duck-typed like the flags above, and NOT a method on `LLMProvider`: a
    method the base class defines is answered by the base through the
    ledger's `RecordingProvider`, whatever the provider inside would say.
    """
    ask = getattr(provider, "max_output_tokens", None)
    try:
        value = ask() if ask else None
    except Exception:  # noqa: BLE001 - an unanswerable question is no ceiling
        return None
    return int(value) if value else None


def _why_no_ceiling(provider, model: str) -> str:
    """Said beside a re-send that has no published ceiling to go to. Duck-typed
    like `output_ceiling`: a provider that didn't look says so, since the map
    may hold a figure nobody asked it for (801)."""
    ask = getattr(provider, "why_no_ceiling", None)
    return (ask() if ask else None) or f"no published maximum for {model}"


def _whose_ceiling(provider, model: str) -> str:
    """Whose published maximum a ceiling is. The replying model's, unless the provider
    says it's another's: a cascade's is its smaller half's, whichever half replied."""
    ask = getattr(provider, "ceiling_holder", None)
    return (ask() if ask else None) or model


def accepts_caching(provider) -> bool:
    """Whether this provider will actually mark a cacheable prefix."""
    ask = getattr(provider, "supports_caching", None)
    return bool(ask and ask())


#: What `generate` assumes when a call site names no budget. Kept equal to
#: the providers' own default so the retry arithmetic below starts from the
#: number the first request actually carried.
DEFAULT_MAX_TOKENS = 4096
#: A reply cut WITH content is re-sent at this multiple of the budget it was cut
#: at (`_complete`, product's 11288 on 801), capped at the model's published
#: output ceiling where the price map knows one (`llm/ceiling.py`): the ceiling
#: is the cap on a re-send, not its size, and a real answer longer than a budget
#: is never lost to a budget the engine chose. A reply cut again gets one more by
#: the same rule, and there's no third. A reply that came back empty or
#: reasoning-only is re-sent once at this multiple of its first budget, and never
#: gets the ceiling from this rule (bound 1 of 6793 on 464).
RETRY_FACTOR = 2
#: Whichever path each took (801/11441): a third buys what the second bought.
RESENDS_OF_A_REQUEST = 2
#: Where the map knows no ceiling, or for an empty reply, a re-send never goes above
#: this. Twice the largest budget any site names (a long document or a synthesis
#: at 32768), so each still gets a retry where no ceiling is published. This retry
#: doesn't give an empty reply the ceiling, but a provider's own re-send can: the
#: Anthropic shim sends an empty reply again at eight times its budget, clamped
#: to the published ceiling, which is where a reasoning model can bill a whole
#: ceiling for nothing (465). Every re-send asks the run's spend ceiling first
#: (`ledger.admit_resend`, 783).
RETRY_CEILING = 65536


def truncated(response) -> bool:
    """Whether a reply stopped at its output budget, read leniently.

    Through `getattr`, like every capability question here: a response from
    a duck-typed fake without the property is a finished reply.
    """
    return bool(getattr(response, "truncated", False))


def _next_budget(
    reached: int,
    first: int,
    empty: bool,
    ceiling: int | None,
    provider,
    model: str,
    cut: bool = True,
) -> tuple[int, str]:
    """The budget of a re-send and where it came from, for the announcement to say.
    `cut` is false for a finished reply `shape` named, which nothing cut."""
    if empty:
        return (
            min(first * RETRY_FACTOR, RETRY_CEILING, ceiling or RETRY_CEILING),
            "twice the budget, as for an empty reply",
        )
    doubled = reached * RETRY_FACTOR
    if ceiling:
        larger = min(doubled, ceiling)
        if larger == ceiling:
            return larger, f"{_whose_ceiling(provider, model)}'s published maximum"
        return larger, "twice the budget it was cut at" if cut else "twice the budget it had"
    larger = min(doubled, RETRY_CEILING)
    why = _why_no_ceiling(provider, model)
    if larger == RETRY_CEILING:
        return larger, f"the engine's cap: {why}"
    return larger, f"twice the budget: {why}"


def budgets_climbed(first: int, ceiling: int | None) -> tuple[int, ...]:
    """Every budget one request can be sent at, from `first`, on the path that sends
    the most: what a planner's worst case prices (941). Two paths, as `_complete`
    walks them. A reply cut with text each time is doubled from the budget it was
    cut at, `RESENDS_OF_A_REQUEST` times at most, capped at `ceiling` or at
    `RETRY_CEILING` where none is known. A first reply cut with nothing in it is
    re-sent by the provider at eight times its budget (`resend.resend_if_cut`),
    clamped to `ceiling` alone, and that re-send cut with text is doubled once more.
    The second is the larger on a small budget, a Policy's."""
    from ._inline_thinking import retry_budget

    first = min(first, ceiling) if ceiling else first
    cap = ceiling or RETRY_CEILING
    doubled = [first]
    while (
        len(doubled) <= RESENDS_OF_A_REQUEST and min(doubled[-1] * RETRY_FACTOR, cap) > doubled[-1]
    ):
        doubled.append(min(doubled[-1] * RETRY_FACTOR, cap))
    emptied = [first]
    resent = min(retry_budget(first), ceiling) if ceiling else retry_budget(first)
    if resent > first:
        emptied.append(resent)
        if min(resent * RETRY_FACTOR, cap) > resent:
            emptied.append(min(resent * RETRY_FACTOR, cap))
    return tuple(max(doubled, emptied, key=sum))


def _complete(send, kwargs: dict, ceiling: int | None = None, shape=None, provider=None):
    """`send(**kwargs)`, retried with a larger budget if it was cut off.

    Every reply this module hands back has been checked here, so a call site
    cannot forget to. A reply cut with content is re-sent at `RETRY_FACTOR`
    times the budget it was cut at, capped at the model's published ceiling, or
    at `RETRY_CEILING` where none is known, and one cut again gets one more by
    the same rule: on `claude-opus-5-5` a document's budgets are 32,768, 65,536
    and 128,000, and a Policy's 4,096, 8,192 and 16,384. A re-send goes only when
    its budget is larger than the one the reply was cut at. An empty reply gets
    one re-send, at `RETRY_FACTOR` times its budget, and a re-send that comes back
    empty isn't sent again: cut again it raises `TruncatedResponse`, and finished it
    raises `ReasoningBudgetExhausted`, since `""` would say the model chose silence
    (product's 836/12027). That holds for the re-send of a reply cut with text as
    well (12075): a re-send of a cut reply that finishes empty is never an answer,
    whatever the reply before it held. A request gets two re-sends whichever path
    each took (801/11441). Each is announced with its figure and where the figure came from,
    and admitted first at its own bound. A reply that's still cut off raises
    `TruncatedResponse`, naming the subject the ledger scope knows, rather than
    returning text that looks finished and is not. Every attempt was billed and is
    in the ledger, which is what the ledger is for.

    A provider may retry on its own first: the Anthropic shim, the LiteLLM
    provider and the OpenAI-compatible one each re-send an *empty* length-cut
    reply at eight times the budget (`resend.resend_if_cut`), and hand back
    whatever that second attempt produced, with its budget as `resent_at`. That
    is the first of the two: a non-empty cut-off reply it brings back is doubled
    from `resent_at`, since a re-send can finish a reply only past the budget it
    was cut at (801), and that is the last. So a Policy that comes back empty goes
    4,096, 32,768 and 65,536, and a document 32,768, 128,000 and stop. With no
    published ceiling, a document stops at the provider's. Three billed calls in
    the worst case. It goes on the first request only: under `escalation.a_re_send`
    a provider refuses an empty reply instead, so a rung that comes back empty
    stops on these three as well. So what the finished case above catches after
    an empty reply comes from a provider with no re-send of its own, Gemini or
    Bedrock, or from a reply cut with only white space, which the Anthropic shim's
    `not text` hands on; after a reply cut with text, it comes from any provider.

    **`shape`, for a call whose reply is one document** (555, product's spec
    7680): given a finished reply, it names what makes it not one document,
    or returns None (`generate/document_shape.flaw`). A reply it names is
    re-sent once, announced, at the budget a cut reply would get, and at the
    same budget when that isn't larger. A re-send it names again raises
    `MalformedReply`, and so does one following a cut reply; a re-send it
    prompted that is cut off raises `TruncatedResponse`, as before.
    """
    from ._inline_thinking import exhausted
    from .base import MalformedReply, ProviderRejected, TruncatedResponse
    from .ledger import current_scope

    first = int(kwargs.get("max_tokens") or DEFAULT_MAX_TOKENS)
    # What the provider will actually have sent: it clamps to the model's
    # ceiling (#3). The retry is sized from that, and capped by it, so a
    # retry the ceiling would clamp back to the same budget isn't sent.
    if ceiling:
        first = min(first, ceiling)

    def _send(request: dict, budget: int):
        # A rejection carries the vendor's words; what it cannot know is
        # which call this was and how much it asked for. Added here, the one
        # place both are in hand, so the message that reaches the user
        # names the document, the command and the number.
        try:
            return send(**request)
        except ProviderRejected as exc:
            scope = current_scope()
            exc.annotate(
                subject=scope.subject if scope else None,
                site=scope.site if scope else None,
                budget=budget,
            )
            raise

    # The first request goes out exactly as the site wrote it — a site that
    # names no budget keeps sending none — so the request shape is unchanged
    # by this function; only the retry sets a budget of its own.
    response = _send(kwargs, first)
    from . import escalation
    from .ledger import admit_resend
    from .spend import CHARS_PER_TOKEN, input_tokens_of

    budget = first
    first_flaw = None
    sent = resends = 0
    # What the request in flight re-sends: None, or whether the cut reply had text, and
    # the budget it was cut at.
    resending_a_cut: bool | None = None
    cut_at = first
    while True:
        # A provider's own re-send of an empty reply is one of the two.
        resends += bool(getattr(response, "resent_at", None))
        empty = not (getattr(response, "text", "") or "").strip()
        if resending_a_cut is not None and empty and not truncated(response):
            # Each attempt came back as a reply and has its own ledger row, so this carries no
            # billed figures, where a provider's own re-send has only the one row to put them in.
            scope = current_scope()
            raise exhausted(
                getattr(response, "model", None) or "the model",
                cut_at if resending_a_cut else first,
                budget,
                finished=True,
                partway=resending_a_cut,
                stop_reason=getattr(response, "stop_reason", None),
                where=f"{scope.subject} ({scope.site})" if scope and scope.subject else None,
            )
        flaw = None if truncated(response) or shape is None else shape(response)
        if not truncated(response):
            if flaw is None:
                return response
            if sent:
                scope = current_scope()
                raise MalformedReply(
                    subject=scope.subject if scope else None,
                    site=scope.site if scope else None,
                    first=first_flaw,
                    flaw=flaw,
                    budget=budget,
                    model=getattr(response, "model", None),
                    text=getattr(response, "text", "") or "",
                )
            first_flaw = flaw
        # What this reply had to write in, which the provider's own re-send can
        # have raised past the budget it was asked at (801).
        reached = max(budget, int(getattr(response, "resent_at", None) or 0))
        model = getattr(response, "model", None) or "the model"
        larger, basis = _next_budget(reached, first, empty, ceiling, provider, model, cut=not flaw)
        if flaw:
            if larger <= reached:
                larger, basis = reached, "the budget it had"
        elif (
            # A rung that came back empty stops here: it already had what an empty reply gets.
            larger <= reached
            # A re-send a shape prompted is final.
            or (first_flaw and sent)
            or resends >= RESENDS_OF_A_REQUEST
        ):
            break
        if not escalation.may_resend():
            break
        beside = len(str(kwargs.get("schema") or "")) + len(str(kwargs.get("documents") or ""))
        # Refused if the ceiling can't cover it (783). Otherwise said before it is
        # sent (#361). The cut-off first attempt already has its own ledger row
        # here, since each send is a separate call.
        admit_resend(
            provider=provider,
            prompt_tokens=input_tokens_of(kwargs.get("system") or "", kwargs.get("prompt") or "")
            + -(-beside // CHARS_PER_TOKEN),
            basis=basis,
            model=model,
            first_max_tokens=reached,
            max_tokens=larger,
            input_tokens=getattr(response, "input_tokens", None),
            prompt_tokens_read=getattr(response, "prompt_tokens_read", None),
            first_request_id=getattr(response, "request_id", None),
            first_cost_usd=getattr(response, "cost_usd", None),
            first_cost_source=getattr(response, "cost_source", None),
            first_output_tokens=getattr(response, "output_tokens", None),
            first_stop_reason=getattr(response, "stop_reason", None),
            empty=empty,
            came_back=f"with {flaw}" if flaw else None,
        )
        resending_a_cut, cut_at = ((not empty) if truncated(response) else None), reached
        with escalation.a_re_send():
            response = _send({**kwargs, "max_tokens": larger}, larger)
        budget = larger
        sent += 1
        resends += 1
    scope = current_scope()
    raise TruncatedResponse(
        subject=scope.subject if scope else None,
        site=scope.site if scope else None,
        first_budget=first,
        budget=reached,
        at_ceiling=bool(ceiling and reached >= ceiling),
        stop_reason=getattr(response, "stop_reason", None),
        model=getattr(response, "model", None),
        text=getattr(response, "text", "") or "",
    )


def document_text(response, *, what: str) -> str:
    """The reply's text, for a call whose reply is a document.

    Refuses an empty one by name rather than returning "" for a caller to
    write. Asked for explicitly by the document producers — synthesis,
    drafting, editing — and not applied inside `_complete`, because a
    routing or expansion call may answer nothing and mean it.
    """
    text = (getattr(response, "text", "") or "").strip()
    if text:
        return text
    from .base import EmptyReply
    from .ledger import current_scope

    scope = current_scope()
    raise EmptyReply(
        what=what,
        subject=scope.subject if scope else None,
        site=scope.site if scope else None,
        response=response,
    )


def call(
    provider,
    *,
    effort: str | None = None,
    cache: bool = False,
    cache_prefix: str | None = None,
    shape=None,
    **kwargs,
):
    """`provider.generate(**kwargs)`, with the parts a provider can honor.

    The single place that knows how to ask. A provider that advertises
    neither is called exactly as before — not handed parameters it would
    drop, which would let the call site believe it had asked for less
    deliberation, or for a tenth of the price on the half of the request
    that never changes.

    `cache` marks the stable region so the API can serve it from the prompt
    cache; `cache_prefix` says how much of the user prompt belongs to that
    region, for a call site whose leading text repeats every time. `shape`
    is a document call's check of its reply (`_complete`).
    """
    extra = {}
    if effort is not None and accepts_effort(provider):
        extra["effort"] = effort
    if cache and accepts_caching(provider):
        extra["cache"] = True
        if cache_prefix is not None:
            extra["cache_prefix"] = cache_prefix
    elif cache_prefix is not None:
        # The prefix is part of the prompt, not a hint about it. A provider
        # that cannot mark it still has to be *sent* it, or the call site
        # would silently drop the organization block it split off — which
        # is a different request, not a slower one.
        kwargs["prompt"] = cache_prefix + kwargs["prompt"]
    return _complete(
        provider.generate,
        {**extra, **kwargs},
        output_ceiling(provider),
        shape=shape,
        provider=provider,
    )


def call_json(provider, *, effort: str | None = None, reply_check=None, **kwargs):
    """`provider.generate_json(**kwargs)`, at `effort` where it means something.

    The schema half of `call`. Kept separate rather than folded in, because
    asking for a schema is a different question from asking for less
    deliberation: `generate_json` refuses outright on a provider that cannot
    constrain a reply, and that refusal is the point — a caller parsing JSON
    that was never guaranteed to be JSON is the failure it exists to remove.

    **`reply_check`, for a caller that refuses a reply for its shape after the
    parse** (1013): `check(text)` raises `ValueError` saying why the reply is
    not the shape the caller reads (`base.refused_by_check`). A finished reply
    it refuses raises `base.ReplyRefused`, a `SchemaReplyError` whose message
    is the check's reason. Through the ledger wrapper (every provider
    `llm.get_provider` builds), the check runs before the call's row is
    written, so the row names the check (`refused_by`) and the reply is kept
    in 1007's sidecar (`refused_reply`), like a reply the provider refused. A
    re-send of a cut reply carries the check too; a cut reply isn't checked. On
    a provider not so wrapped, it runs here after the call, and there is no
    row and no copy to keep.
    """
    after = None
    if reply_check is not None:
        if getattr(provider, "accepts_reply_check", None) is True:
            kwargs["reply_check"] = reply_check
        else:
            after = reply_check
    if effort is not None and accepts_effort(provider):
        response = _complete(
            provider.generate_json,
            {"effort": effort, **kwargs},
            output_ceiling(provider),
            provider=provider,
        )
    else:
        response = _complete(
            provider.generate_json, kwargs, output_ceiling(provider), provider=provider
        )
    if after is not None:
        from .base import refused_by_check

        refused = refused_by_check(after, response)
        if refused is not None:
            raise refused
    return response


def accepts_grounding(provider) -> bool:
    """Whether this provider will send passages as citable documents."""
    ask = getattr(provider, "supports_grounding", None)
    return bool(ask and ask())


def call_grounded(provider, *, documents, effort: str | None = None, **kwargs):
    """`provider.generate_grounded(**kwargs)`, at `effort` where it lands."""
    if effort is not None and accepts_effort(provider):
        return _complete(
            provider.generate_grounded,
            {"documents": documents, "effort": effort, **kwargs},
            output_ceiling(provider),
            provider=provider,
        )
    return _complete(
        provider.generate_grounded,
        {"documents": documents, **kwargs},
        output_ceiling(provider),
        provider=provider,
    )


def accepts_schema(provider) -> bool:
    """Whether this provider will actually hold a reply to a schema."""
    ask = getattr(provider, "supports_schema", None)
    return bool(ask and ask())


def call_shaped(provider, *, schema: dict, effort: str | None = None, **kwargs):
    """Ask for a shape, and settle for asking nicely where that is all there is.

    `call_json` refuses on a provider that cannot constrain a reply. That is
    right for the entailer, whose whole output is a label from a closed set —
    an unconstrained verdict is not worth having, so not getting one is the
    correct outcome.

    It is wrong for the two callers here. The edit planner and the topic
    clusterer both describe their shape in the system prompt and both parse
    the reply leniently, and they have run that way against local models
    since before any provider here could enforce a schema. Refusing would
    take a working feature away from an Ollama user to gain a guarantee they
    were never relying on. So the schema goes where it can be honored, the
    prompt keeps asking everywhere, and the lenient parser stays — it is
    still the only thing standing behind a model that answers in prose.
    """
    if accepts_schema(provider):
        return call_json(provider, schema=schema, effort=effort, **kwargs)
    return call(provider, effort=effort, **kwargs)
