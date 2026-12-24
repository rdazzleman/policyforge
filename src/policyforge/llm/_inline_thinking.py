"""Shared internals for the two providers that talk to arbitrary models —
OpenAICompatProvider and LiteLLMProvider. Both face the same problem, which
`_anthropic_compat.py` solves for the Anthropic SDK: a reasoning model
spends tokens thinking before it writes an answer, and neither the thinking
nor a budget exhausted by it is an answer.

Where the model puts its reasoning varies by transport, which is exactly
why this is shared rather than assumed:

- A raw OpenAI-compatible server (Ollama, LM Studio, llama.cpp) inlines it
  in `content` as a <think> block, so it has to be cut out.
- LiteLLM normalizes it into a separate `reasoning_content` field, so
  `content` arrives clean — but arrives *empty* when the budget ran out
  mid-thought, which is the same failure wearing different clothes.

Handling both means neither provider has to care which transport it got.
"""

from __future__ import annotations

import re

#: Floor for the retry after a reasoning preamble ate the whole budget
#: (`resend.resend_if_cut`, for every provider that re-sends): enough for a
#: preamble plus a short answer, which is the shape of every small call this
#: project makes — a routing word, a rewritten question, a list of terms.
MIN_RETRY_TOKENS = 256

#: Local reasoning models (Qwen3, R1 distills, QwQ) emit their chain of
#: thought inline in `content`. Stripped for the reason
#: `_anthropic_compat._text_of` drops thinking blocks: a thinking block is
#: not an answer, and a router that reads one as an answer routes on it.
_THINK_TAG = re.compile(r"</?think>", re.IGNORECASE)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _reasoning(content: str) -> list[tuple[int, int]]:
    """The spans of `content` that are reasoning, as (start, end) offsets.

    - `<think>` to the first `</think>` after it, or to the end when none
      follows (the unclosed case below);
    - **a `</think>` with no opening tag closes an implied `<think>` at the
      start of the reply** (555, product's spec 7680): everything up to and
      including the last such tag is reasoning. Qwen3's chat template opens
      the block in the prompt, so the model writes only the closing tag. The
      model's own marker decides where its reasoning ends, never a guess at
      which copy of a draft is the answer;
    - **a tag inside a fenced code block is text**, not a marker, when the
      fence opens outside reasoning. Inside an open `<think>` nothing is read
      as a fence: the first `</think>` closes it, as it always has. The
      limit that leaves: a reply whose implied reasoning opens a fence and
      never closes it before the lone `</think>` keeps that tag as text, and
      the reply as written; a document caller's shape check is what reads it
      then (`generate/document_shape.py`).
    """
    spans: list[tuple[int, int]] = []
    fence = ""
    opened: int | None = None
    at = 0
    for line in content.splitlines(keepends=True):
        if opened is None:
            marker = _FENCE_RE.match(line)
            if fence:
                if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                    fence = ""
                at += len(line)
                continue
            if marker:
                fence = marker.group(1)
                at += len(line)
                continue
        for tag in _THINK_TAG.finditer(line):
            if not tag.group().startswith("</"):
                if opened is None:
                    opened = at + tag.start()
            elif opened is not None:
                spans.append((opened, at + tag.end()))
                opened = None
            else:
                spans = [(0, at + tag.end())]
        at += len(line)
    if opened is not None:
        spans.append((opened, len(content)))
    return spans


def answer_of(content: str | None) -> str:
    """The answer with any inline reasoning preamble removed (`_reasoning`).

    The unclosed case is the one that matters. A small `max_tokens` can be
    spent entirely inside an unterminated <think>, and what comes back then
    is pure reasoning with no closing tag — which, left alone, reads as a
    confident one-word answer to whatever asked. Cutting from the opening
    tag to the end leaves "", which `resend.resend_if_cut` can then recognize.

    A reply with no tag outside a fence is returned whole, stripped of the
    whitespace around it.
    """
    text = content or ""
    kept, start = [], 0
    for begin, end in _reasoning(text):
        kept.append(text[start:begin])
        start = end
    kept.append(text[start:])
    return "".join(kept).strip()


def answer_and_stripped(content: str | None) -> tuple[str, int]:
    """The answer, and how many characters were removed to get it.

    The pair to `LLMResponse.hidden_output_tokens`, from the other side.
    That field records what the vendor says it billed and did not return;
    this records what *we* removed before writing. Today neither is
    recoverable afterwards: a reply arrives, its reasoning is cut, and the
    ledger stores the remainder with nothing to say a cut happened. So
    "did this model spend most of its reply thinking?" is a question that
    needs a fresh run to answer, and a run is not the same run.

    The count is characters rather than tokens, because characters are
    exact here and tokens would need a tokenizer this project does not
    carry for every model. It answers "how much was removed" and not "what
    it cost", which is the honest scope for a subtraction.

    Zero and None stay apart at the call site: this function always returns
    a number, and a provider that never strips leaves the response field
    None. Zero means the strip ran and found nothing to cut, so a reply with
    no tag to cut counts zero even when whitespace around it was trimmed
    (555): that count goes into each document's history record, where a 1
    for a reply ending in a newline would read as reasoning removed. Where a
    cut was made, the whitespace trimmed with it is counted, so the figure
    reconciles against the raw length.
    """
    text = content or ""
    if not _reasoning(text):
        return text.strip(), 0
    answer = answer_of(text)
    return answer, len(text) - len(answer)


class ReasoningBudgetExhausted(RuntimeError):
    """A model spent both attempts reasoning and never reached an answer.

    Raised rather than returning "" because those are different facts and
    only one of them is true. An empty string says the model considered the
    question and chose to say nothing, and callers act on that: Zardoz's
    router reads it as "not an analysis" and sends a coverage question to
    the documents instead. A model that was cut off mid-thought said
    nothing of the kind.

    The first truncation is recoverable and is retried. A *second* one, at
    eight times the budget, is not bad luck — it is a model whose reasoning
    does not fit the job, and the honest report is a loud failure rather
    than a quiet wrong answer. Measured: qwen3.7-flash needed 926 output
    tokens to answer a 150-token query-expansion prompt, and returned empty
    content at both 150 and 1200.

    Deliberately worded to avoid the substrings `evals/runner.py` treats as
    infrastructure — this is a fact about the model, and grading it as "the
    request never ran" would hide exactly what it demonstrates.

    **`effort` raises it too** (product's 836/12027), for a provider with no re-send of
    its own: an empty cut reply, then a re-send that finished with nothing in it. A reply cut
    with only white space gets there on the Anthropic shim as well, whose own test is `not
    text` (quality's 867/12092). And on any provider for a reply cut partway through its
    answer whose re-send finished empty (835/12075), whose line says so. On Gemini
    or Bedrock nothing says reasoning spent either budget, and the line doesn't say so. It
    names the re-send's stop reason, since a vendor's block reads as this too.

    **A single attempt can raise it** (`resend.resend_if_cut`): an empty cut reply that
    isn't re-sent, because the call gets one attempt, `effort` sent it already, or the
    model's published ceiling leaves no more room (product's 835/13002).

    **It carries what was billed** (#343). Both attempts reached the vendor
    and were charged, and the call ends here with no response, so these are
    the only place that cost can travel to the ledger: the summed cost where
    the provider reports one, and the LAST attempt's request id and tokens,
    as a successful call's row carries them. The first attempt is in the
    row's `escalations` (#366).
    """

    #: Both attempts, summed, where the provider reports cost.
    cost_usd: float | None = None
    #: The re-send's own cost: the part `escalations` does not already hold.
    last_cost_usd: float | None = None
    #: Where those costs came from: `base.COST_PROVIDER` or `COST_ESTIMATE` (#87).
    cost_source: str | None = None
    request_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    #: As on `LLMResponse`, for the spend meter to split the prompt by (741).
    cached_input_tokens: int | None = None
    prompt_tokens_read: int | None = None
    #: The re-send's budget.
    max_tokens: int | None = None
    #: Seconds of each attempt abandoned on a timeout before these (#465).
    abandoned_attempts: tuple = ()
    #: The call's subject and site, for a command's line (836/12080). Not in the message, which
    #: `evals/runner.py` grades by its words. Only `effort`'s raise has one to give.
    where: str | None = None


def exhausted(
    model: str,
    first: int,
    second: int,
    *,
    cost_usd: float | None = None,
    last_cost_usd: float | None = None,
    request_id: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cached_input_tokens: int | None = None,
    prompt_tokens_read: int | None = None,
    ceiling: int | None = None,
    cost_source: str | None = None,
    abandoned_attempts: tuple = (),
    resent: bool = False,
    one_attempt: bool = False,
    on_a_re_send: bool = False,
    finished: bool = False,
    partway: bool = False,
    stop_reason: str | None = None,
    where: str | None = None,
) -> ReasoningBudgetExhausted:
    if finished and partway:
        # `effort`'s re-send of a reply cut with text stopped with none (835/12075).
        exc = ReasoningBudgetExhausted(
            f"{model} was cut off at {first} tokens partway through its answer, and its "
            f"re-send at {second} finished with nothing in it (stop_reason {stop_reason!r}), "
            f"which isn't sent again. Nothing was written from this call. Run it again, or use "
            f"another model for this call site."
        )
    elif finished:
        # `effort`'s re-send of an empty cut reply stopped of its own accord (836/12027).
        exc = ReasoningBudgetExhausted(
            f"{model} was cut off at {first} tokens before it began an answer, and its "
            f"re-send at {second} finished with nothing in it (stop_reason {stop_reason!r}), "
            f"which isn't sent again. Nothing was written from this call. Run it again, or use "
            f"another model for this call site."
        )
    elif on_a_re_send:
        # `effort` had already sent this one again, and an empty rung stops (801/11441).
        exc = ReasoningBudgetExhausted(
            f"{model} used its whole output budget on reasoning and never began an "
            f"answer, at {first} tokens, on a re-send, which isn't sent again. Either "
            f"raise max_tokens for this call site, or use a model that reasons less to "
            f"reach a short answer."
        )
    elif one_attempt:
        # Not re-sent, on the caller's word. Saying "and again" would claim a
        # second call that never happened.
        exc = ReasoningBudgetExhausted(
            f"{model} used its whole output budget on reasoning and never began an "
            f"answer, at {first} tokens. It was not re-sent: this call gets one attempt."
        )
    elif resent:
        # The re-send of a reply that broke off (726), which goes at the limit
        # it was priced at. The broken attempt may not have spent its budget.
        exc = ReasoningBudgetExhausted(
            f"{model} used its whole output budget on reasoning and never began an "
            f"answer, at {second} tokens, on the re-send of a reply that broke off. A "
            f"re-send isn't given more room. Either raise max_tokens for this call site, "
            f"or run it again."
        )
    elif ceiling is not None and second <= first:
        # Not re-sent: the model's published ceiling left no more room than
        # the first attempt had (#3). Saying "and again" would claim a
        # second billed call that never happened.
        exc = ReasoningBudgetExhausted(
            f"{model} used its whole output budget on reasoning and never began an "
            f"answer, at {first} tokens. It was not re-sent with more room: "
            f"{ceiling} is its output ceiling in LiteLLM's model map. Use a model "
            f"that reasons less to reach a short answer."
        )
    else:
        exc = ReasoningBudgetExhausted(
            f"{model} used its whole output budget on reasoning and never began an "
            f"answer, at {first} tokens and again at {second}. Either raise max_tokens "
            f"for this call site, or use a model that reasons less to reach a short answer."
        )
    exc.cost_usd, exc.last_cost_usd, exc.request_id = cost_usd, last_cost_usd, request_id
    exc.cost_source = cost_source
    exc.input_tokens, exc.output_tokens, exc.max_tokens = input_tokens, output_tokens, second
    exc.cached_input_tokens, exc.prompt_tokens_read = cached_input_tokens, prompt_tokens_read
    exc.abandoned_attempts = tuple(abandoned_attempts)
    exc.where = where
    return exc


def retry_budget(max_tokens: int) -> int:
    """Room to think *and* speak, for the second attempt."""
    return max(max_tokens * 8, MIN_RETRY_TOKENS)
