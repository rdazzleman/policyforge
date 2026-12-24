"""Shared internals for AnthropicProvider and VertexProvider: both wrap the
`anthropic` SDK's `messages.stream` with the identical request shape (only
how the client itself is constructed/authenticated differs). Not part of
the public LLMProvider interface — provider-specific auth/client setup
stays in each provider's own module.

**Every live call streams, and the reply is read whole before it returns
(726).** anthropic 1.7.0 refuses a non-streaming `messages.create` above 21,333
`max_tokens` unless a timeout is set, and the document budgets are 32,768. A
timeout would have silenced the refusal and left one connection idle for the
whole reply, which is what the refusal is there to prevent. Callers see one
`LLMResponse`, as before. A batch doesn't stream: it is submitted and collected.

**No `temperature` is sent (#352, 80's ruling).** anthropic 1.7.0, the
locked SDK, removed the keyword from its messages calls, so passing it raised
`TypeError` before any request left, on every Anthropic and Vertex call.
Newer models refused it anyway, which is what the old "temperature is
deprecated" retry was for. The callers' `temperature` is still accepted, so
one interface serves every provider, and it is not sent; the providers that
take it (Bedrock, Gemini, LiteLLM, openai-compat) still send it.

**An SDK error leaves here as the error the other providers raise (738).** The
CLI prints those in one line, and a wrong key is the first thing a new user gets
wrong. `_provider_error` says which is which.
"""

from __future__ import annotations

from .base import LLMResponse
from .resend import Attempt, resend_if_cut

_CLOSED_EARLY = "the stream closed before the end of the message"


#: What the API calls a 500, a 504 and a 529 in an `error` event.
_SERVER_ERROR_TYPES = ("api_error", "timeout_error", "overloaded_error")


#: The status each `error` event stands for. It arrives on a response whose own
#: status was 200, so the type is all there is to read.
_STATUS_OF_ERROR_TYPE = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}

#: How much of a vendor's words a line carries.
_REASON_CAP = 400
#: Said for a page, which is somebody's error page and not the reason: 130 KB of
#: one printed as 3,001 lines (eng3 on 738). `evals/runner.py` reads these words to
#: grade it as the API's failure, since the page's own are gone (eng3's 10331).
_A_WEB_PAGE = "the answer was a web page, not the API's"
_NO_REASON = "the answer gave no reason"
#: What a refused credential says instead of the vendor's words.
_REFUSED = "authentication or permission refused"
#: The words `evals/runner.py` reads to grade a failure as the API's, for the
#: statuses whose body needn't hold them: Google's 401 says `UNAUTHENTICATED`. The
#: SDK's class names held them for a 401, and for a 529 through Anthropic's client,
#: before 738. A 403's didn't, nor a 529's through Vertex's, and both gain them: the
#: model never answered either.
_WORDS_OF_STATUS = {401: _REFUSED, 403: _REFUSED, 529: "overloaded"}


def _text_of(response) -> str:
    """The text blocks only. A thinking block is not an answer."""
    return "".join(block.text for block in response.content if block.type == "text")


def _output_format(schema: dict) -> dict:
    """`output_config.format`, from either spelling of a schema.

    This project's schema constants are written in the envelope LiteLLM
    wants — `{"type": "json_schema", "json_schema": {"name": ..., "schema":
    {...}}}` — and the Messages API wants the schema itself under
    `format.schema`. Accepting both means one constant per prompt rather
    than one per provider, which is the point of having an interface.
    """
    inner = schema.get("json_schema", schema)
    return {"type": "json_schema", "schema": inner.get("schema", inner)}


def _message_params(request, *, model: str) -> dict:
    """One batch entry's request body, in the same shape as a live call."""
    params: dict = {
        "model": model,
        "max_tokens": request.max_tokens,
        "system": request.system,
        "messages": [{"role": "user", "content": request.prompt}],
    }
    if request.effort is not None:
        params["output_config"] = {"effort": request.effort}
    if request.cache_prefix:
        params["messages"] = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": request.cache_prefix,
                        "cache_control": {"type": "ephemeral"},
                    },
                    {"type": "text", "text": request.prompt},
                ],
            }
        ]
    return params


def submit_batch(
    client,
    requests,
    *,
    model: str,
    poll_seconds: float = 30.0,
    timeout_seconds: float = 24 * 60 * 60,
    sleep=None,
    clock=None,
) -> dict:
    """Submit `requests` as one batch and wait for it, keyed by `custom_id`.

    Polls rather than streams because a batch has no progress to stream:
    it is queued, it ends, and the results arrive together. The wait is
    bounded — a batch that never ends would otherwise hang a run forever —
    and the bound is a day, which is the window the API itself promises.

    Results come back in any order. They are read into a dict by the id the
    caller chose, and a caller that matched them by position would silently
    attribute one control's narrative to another.
    """
    import anthropic

    try:
        return _collect_batch(
            client,
            requests,
            model=model,
            poll_seconds=poll_seconds,
            timeout_seconds=timeout_seconds,
            sleep=sleep,
            clock=clock,
        )
    except anthropic.APIError as exc:
        raise _provider_error(exc, model=model) from exc


def _collect_batch(
    client, requests, *, model: str, poll_seconds: float, timeout_seconds: float, sleep, clock
) -> dict:
    import time

    from .base import LLMResponse
    from .batch import BatchError

    sleep = sleep or time.sleep
    clock = clock or time.monotonic

    payload = [
        {"custom_id": request.custom_id, "params": _message_params(request, model=model)}
        for request in requests
    ]
    if not payload:
        return {}

    batch = client.messages.batches.create(requests=payload)
    started = clock()
    while True:
        state = client.messages.batches.retrieve(batch.id)
        if getattr(state, "processing_status", None) == "ended":
            break
        if clock() - started > timeout_seconds:
            raise BatchError(
                f"Batch {batch.id} was still {getattr(state, 'processing_status', '?')} after "
                f"{timeout_seconds / 3600:.0f}h. Nothing was written; the batch may still "
                f"finish, and its results can be fetched with its id."
            )
        sleep(poll_seconds)

    answers: dict[str, LLMResponse] = {}
    failures: list[str] = []
    for entry in client.messages.batches.results(batch.id):
        result = entry.result
        if getattr(result, "type", None) != "succeeded":
            failures.append(f"{entry.custom_id}: {getattr(result, 'type', 'unknown')}")
            continue
        message = result.message
        usage = message.usage
        answers[entry.custom_id] = LLMResponse(
            text=_text_of(message),
            model=getattr(message, "model", model),
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            stop_reason=getattr(message, "stop_reason", None),
            cached_input_tokens=getattr(usage, "cache_read_input_tokens", None),
            request_id=getattr(message, "id", None),
            endpoint=sent_to(client),
            prompt_tokens_read=_read_of(usage),
            hidden_output_tokens=_hidden_of(usage),
        )

    if failures:
        raise BatchError(
            f"{len(failures)} of {len(payload)} batch request(s) did not succeed: "
            + "; ".join(failures[:5])
            + ("..." if len(failures) > 5 else "")
        )
    return answers


def sent_to(client) -> str | None:
    """Where an Anthropic SDK client sends its requests (#328): the base URL
    the SDK resolved when it was built, so `ANTHROPIC_BASE_URL` (or the
    Vertex client's own override) is what's recorded, not the default."""
    from .base import recordable_endpoint

    return recordable_endpoint(getattr(client, "base_url", None))


def call_messages_api(
    client,
    *,
    model: str,
    system: str,
    prompt: str,
    max_tokens: int,
    temperature: float,
    effort: str | None = None,
    cache: bool = False,
    cache_prefix: str | None = None,
    schema: dict | None = None,
    documents=None,
) -> LLMResponse:
    import anthropic

    from .ceiling import clamp, published_output_ceiling
    from .grounded import documents_block, read_citations

    # Never more than the model's published ceiling (#3), where one is
    # published for this model id; a larger request is a 400.
    cap = published_output_ceiling(model)
    max_tokens = clamp(max_tokens, cap)

    kwargs = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
    }

    if documents:
        if schema is not None:
            # The API refuses this combination, and it refuses it with a
            # message about content blocks that does not mention citations.
            # Saying so here costs one branch and saves reading that.
            raise ValueError(
                "A reply cannot be both cited and constrained to a schema — "
                "`output_config.format` and document citations are mutually "
                "exclusive. Ask for one or the other."
            )
        # Documents first, question last. The same ordering the prose path
        # uses, and for the same measured reason: the text nearest the
        # question is what a model weighs hardest, so the instruction goes
        # after the material it is about.
        kwargs["messages"] = [
            {
                "role": "user",
                "content": [*documents_block(documents), {"type": "text", "text": prompt}],
            }
        ]

    if cache:
        # A cache is a prefix match, so the breakpoint goes at the end of
        # the region that repeats — and the render order is system, then
        # messages. Marking the system prompt alone caches the system
        # prompt; a call site whose user prompt also opens with unchanging
        # text (the organization block in front of each control) passes it
        # as `cache_prefix`, and the breakpoint moves past both.
        #
        # The text sent is identical either way: two text blocks are the
        # same content as their concatenation, so this changes what is
        # billed and not what the model reads.
        if documents:
            # The documents are the bulk of the request and they are already
            # built, so the breakpoint goes on the last of them rather than
            # rebuilding the turn from a prefix string — which would drop the
            # document blocks and turn a cited answer into an uncited one.
            kwargs["messages"][0]["content"][len(documents) - 1]["cache_control"] = {
                "type": "ephemeral"
            }
        elif cache_prefix:
            kwargs["messages"] = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": cache_prefix,
                            "cache_control": {"type": "ephemeral"},
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ]
        else:
            kwargs["system"] = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]

    # Both of these live under `output_config`, so they are built together:
    # writing one and then the other would drop whichever came first. And
    # `effort` belongs inside it rather than at the top level, where the
    # SDK's kwargs accept it and the API changes nothing — the worst of both,
    # since the call site believes it asked for less deliberation and pays
    # for the same.
    output_config: dict = {}
    if effort is not None:
        output_config["effort"] = effort
    if schema is not None:
        output_config["format"] = _output_format(schema)
    if output_config:
        kwargs["output_config"] = output_config

    def _create(**overrides):
        """One request, streamed, as one message. `temperature` is never sent
        (#352): see the module docstring."""
        from .base import ReplyInterrupted, RequestNotSent

        stream = None
        budget = overrides.get("max_tokens", max_tokens)

        def interrupted(reason: str) -> ReplyInterrupted:
            return ReplyInterrupted(
                reason,
                model=model,
                request_id=stream.request_id,
                input_tokens=_input_tokens_so_far(stream),
                max_tokens=budget,
                again=lambda: _sent_again(budget),
            )

        try:
            with client.messages.stream(**{**kwargs, **overrides}) as stream:
                message = stream.get_final_message()
                # The stream knows it from the headers, and the message it
                # assembles doesn't. It is what a non-streamed reply carries.
                message._request_id = stream.request_id
            # A stream that closes cleanly partway hands back what it had. Only
            # the end of a reply carries a stop reason.
            if message.stop_reason is None:
                raise interrupted(_CLOSED_EARLY)
            return message
        except anthropic.BadRequestError as exc:
            # Any other 400 is the API refusing the request as sent — a
            # max_tokens above the model's cap is the usual one now that
            # document budgets are 16384. Raised as the project's own type so
            # `llm/effort.py` can say which call and which budget, and the
            # CLI can print that instead of a traceback ending in the SDK.
            from .base import ProviderRejected

            raise ProviderRejected(
                _reason_of(exc),
                status=getattr(exc, "status_code", None),
                model=model,
                request_id=getattr(exc, "request_id", None),
            ) from exc
        except ReplyInterrupted:
            raise
        except anthropic.APIError as exc:
            # While opening, the SDK's own retries have already answered this.
            if stream is not None and _breaks_off_a_reply(exc):
                status = _status_of(exc)
                reason = _reason_of(exc)
                raise interrupted(f"{status} {reason}" if status else reason) from exc
            raise _provider_error(exc, model=model) from exc
        except Exception as exc:
            # The SDK turns whatever happens from the send onward into an
            # `APIError`, so anything else raised while opening came first: no
            # credentials, a keyword it no longer takes. Once the stream is
            # open a request has left, and the SDK doesn't wrap what goes wrong
            # while reading it.
            if stream is None:
                raise RequestNotSent(str(exc), model=model) from exc
            # The SDK's assertion that it has no message: the stream closed
            # before its first event.
            reason = _CLOSED_EARLY if isinstance(exc, AssertionError) else str(exc)
            raise interrupted(reason or type(exc).__name__) from exc

    def _answer(response, resent_at: int | None = None) -> LLMResponse:
        usage = response.usage
        return LLMResponse(
            text=_text_of(response),
            model=model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            # All three were on the response already and thrown away here. The
            # retry below is the only thing that ever read `stop_reason`, so a
            # reply truncated *after* some text reached the caller looking
            # finished; a cache that silently never hit was invisible; and the
            # request id, which is the first thing Anthropic support asks for,
            # cannot be reconstructed once this function returns.
            stop_reason=getattr(response, "stop_reason", None),
            cached_input_tokens=getattr(usage, "cache_read_input_tokens", None),
            request_id=getattr(response, "_request_id", None),
            citations=read_citations(response, documents) if documents else None,
            endpoint=sent_to(client),
            prompt_tokens_read=_read_of(usage),
            hidden_output_tokens=_hidden_of(usage),
            resent_at=resent_at,
        )

    def _sent_again(budget: int) -> LLMResponse:
        """The request that broke off, once more, at the limit it had (726). One
        request and no rung above it, since that one is what the ceiling priced
        and the warning named, so an empty reply at its limit ends the call."""
        response = _create(max_tokens=budget)
        if not _text_of(response) and getattr(response, "stop_reason", "") == "max_tokens":
            from ._inline_thinking import exhausted

            raise exhausted(
                model,
                budget,
                budget,
                request_id=getattr(response, "_request_id", None),
                resent=True,
                **_tokens_of(getattr(response, "usage", None)),
            )
        return _answer(response, budget)

    def _attempt(response) -> Attempt:
        return Attempt(
            text=_text_of(response),
            cut=getattr(response, "stop_reason", "") == "max_tokens",
            stop_reason=getattr(response, "stop_reason", None),
            reply=response,
            request_id=getattr(response, "_request_id", None),
            **_tokens_of(getattr(response, "usage", None)),
        )

    # A reasoning model emits a thinking block before any text, and those
    # tokens come out of `max_tokens`. On a tight budget the whole allowance
    # can be spent thinking, and the reply comes back with
    # `stop_reason="max_tokens"` and no text block at all: sent again with
    # room to speak, clamped to the ceiling (#3), and refused when the clamp
    # leaves no more room (`resend`, product's 835/13002).
    answer, resent_at = resend_if_cut(
        _attempt(_create()),
        lambda budget: _attempt(_create(max_tokens=budget)),
        model=model,
        max_tokens=max_tokens,
        cap=cap,
    )
    return _answer(answer.reply, resent_at)


def _input_tokens_so_far(stream) -> int | None:
    """Every prompt token the start of the stream reported, read from the cache
    and written to it too, since a ceiling prices the re-send from this. None
    before that, when the SDK's snapshot refuses to be read."""
    try:
        return _read_of(stream.current_message_snapshot.usage)
    except (AssertionError, AttributeError):
        return None


def _one_line(text: str) -> str:
    """A vendor's words as one line of at most `_REASON_CAP` characters."""
    return " ".join(text.split())[:_REASON_CAP]


def _error_in(body) -> object:
    """A body's `error`, from the object or from a list holding one. eng3 recalls
    Vertex's streaming endpoint answering with a list; nobody here has measured that."""
    if isinstance(body, list) and body:
        body = body[0]
    return body.get("error") if isinstance(body, dict) else None


def _said_in(body) -> str:
    """The vendor's message in a body: `error.message`, a bare `error`, a top-level
    `message` or `detail`, or a body that is only text. A value that isn't a string
    is no message, so `""`: the SDK parsed what the vendor sent, whatever that was."""
    error = _error_in(body)
    first = body[0] if isinstance(body, list) and body else body
    fields = first if isinstance(first, dict) else {}
    for said in (
        error.get("message") if isinstance(error, dict) else error,
        fields.get("message"),
        fields.get("detail"),
        body,
    ):
        if isinstance(said, str) and said.strip():
            return said
    return ""


def _reason_of(exc) -> str:
    """What an SDK error says happened, as one line. Never the SDK's `str` of an
    answer, which is `Error code: 400 - ` and the whole body as Python; other
    errors, which no vendor wrote, have only their `str`."""
    body = getattr(exc, "body", None)
    said = _said_in(body)
    # A body the SDK could parse is the API's, whatever its message starts with.
    if isinstance(body, str) and said.lstrip().startswith("<"):
        return _A_WEB_PAGE
    if said:
        return _one_line(said)
    if hasattr(exc, "status_code"):
        return _NO_REASON
    return _one_line(str(exc)) or type(exc).__name__


def _error_type_of(exc) -> str | None:
    """The API's own name for what went wrong, when the body gives one."""
    error = _error_in(getattr(exc, "body", None))
    kind = error.get("type") if isinstance(error, dict) else None
    return kind if isinstance(kind, str) else None


def _status_of(exc) -> int | None:
    """The status an SDK error stands for, or None when nothing says."""
    status = getattr(exc, "status_code", None)
    if status and status != 200:
        return status
    return _STATUS_OF_ERROR_TYPE.get(_error_type_of(exc))


def _provider_error(exc, *, model: str) -> Exception:
    """What an SDK error is raised as (738): what the CLI prints in one line.

    A connection that failed is the `requests` error, whose line says to check
    the host and the network. The statuses `openai_compat_provider` calls
    rejected as written are `ProviderRejected`, in the vendor's words, and so is
    a refusal with no status anyone can name. The rest are `ProviderHttpError`.

    The `requests` errors and `ProviderHttpError` keep the words
    `evals/runner.py` reads to grade a failure as the API's, in `_WORDS_OF_STATUS`
    where the body needn't hold them. A 401 or a 403 keeps none of the vendor's
    words but the error's type, because a refused-key reply can echo part of the
    key and the shell prints this message. For the same reason the address is
    named without its credentials or query.
    """
    import anthropic
    import requests

    from .base import ProviderHttpError, ProviderRejected, recordable_endpoint
    from .openai_compat_provider import REJECTED_AS_WRITTEN

    request = getattr(exc, "request", None)
    url = recordable_endpoint(getattr(request, "url", "")) or "the model provider"
    if isinstance(exc, anthropic.APITimeoutError):
        return requests.exceptions.Timeout(f"Connection to {url} timed out.", request=request)
    if isinstance(exc, anthropic.APIConnectionError):
        return requests.exceptions.ConnectionError(f"Connection to {url} failed.", request=request)
    status = _status_of(exc)
    request_id = getattr(exc, "request_id", None)
    if status is None or status in REJECTED_AS_WRITTEN:
        return ProviderRejected(_reason_of(exc), status=status, model=model, request_id=request_id)
    kind = _one_line(_error_type_of(exc) or "")
    said = "" if status in (401, 403) else _reason_of(exc)
    words = " ".join(part for part in (kind, _WORDS_OF_STATUS.get(status), said) if part)
    return ProviderHttpError(
        f"{url} returned HTTP {status}: {words}",
        status=status,
        url=url,
        reason=kind,
        request_id=request_id,
    )


def _breaks_off_a_reply(exc) -> bool:
    """An SDK error during a reply worth sending again (product's ruling on
    726): a lost connection, or a 5xx or an overload, which arrive as an `error`
    event on a response whose status was 200. A 4xx sent the same way isn't: the
    same request gets the same answer."""
    import anthropic

    if isinstance(exc, anthropic.APIConnectionError):
        return True
    if not isinstance(exc, anthropic.APIStatusError):
        return False
    return _error_type_of(exc) in _SERVER_ERROR_TYPES


def _tokens_of(usage) -> dict[str, int | None]:
    """An attempt's counts, by the names the spend meter reads (741)."""
    return {
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "cached_input_tokens": getattr(usage, "cache_read_input_tokens", None),
        "prompt_tokens_read": _read_of(usage),
    }


def _hidden_of(usage) -> int | None:
    """The reply's output tokens spent as reasoning (943): the API's
    `output_tokens_details.thinking_tokens`, the raw reasoning, which the reply
    returns summarized or not at all. A part of `output_tokens`, as OpenAI's
    `reasoning_tokens` are of its completion tokens. None when the usage block
    has no breakdown, so a reply the API didn't itemize reads as not reported,
    never as a measured zero."""
    details = getattr(usage, "output_tokens_details", None)
    tokens = getattr(details, "thinking_tokens", None)
    return tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else None


def _read_of(usage) -> int | None:
    """Every prompt token the model read (601). `input_tokens` is the part
    neither read from the cache nor written to it, so the three are added;
    None when the uncached part is not given."""
    counts = [
        getattr(usage, name, None)
        for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    ]
    if not _is_count(counts[0]):
        return None
    return sum(count for count in counts if _is_count(count))


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
