"""Provider-agnostic LLM interface.

Ships six concrete providers: Anthropic's API directly, Amazon Bedrock,
Google Cloud's Vertex AI Model Garden, any OpenAI-compatible
chat-completions endpoint (a local Ollama/LM Studio/vLLM server, or a
hosted open model), LiteLLM, which reaches most of the rest behind one
model string, and a cascade that pairs two of the above. Everything that
calls an LLM in
this codebase should depend on this interface, not on `anthropic` or a
cloud SDK directly — that's what makes it possible to add another provider
later without touching mapping/, synthesis/, or generate/.
"""

from __future__ import annotations

import math
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

#: What `LLMProvider.check()` sends, and the one word it takes back.
CHECK_SYSTEM = "Reply with exactly one word."
CHECK_PROMPT = "Reply with the word: ok"
CHECK_WORD = "ok"
#: The check's output budget: one word. `llm.check_record` prices the check from it.
CHECK_MAX_TOKENS = 8


def is_the_check_word(reply: str | None) -> bool:
    """Whether a reply to `check()` is the word it asked for.

    Whitespace and punctuation are dropped and case is ignored, so `OK`, `Ok.` and `**ok**`
    pass. Anything else fails, the word inside another one included: `"ok" in reply` read a
    gateway's "Invalid token" and a model's "I'm not okay with that" as a working key (#878).
    """
    kept = "".join(
        c for c in reply or "" if not c.isspace() and not unicodedata.category(c).startswith("P")
    )
    return kept.casefold() == CHECK_WORD


#: The answers to "where did this cost come from?" (#87).
COST_PROVIDER = "provider"
COST_ESTIMATE = "estimate"
#: What the spend meter counted for a call the provider didn't count (942,
#: product's ruling): the prompt from its length where its tokens are missing,
#: an output it didn't count at `max_tokens`, and each abandoned attempt (#465)
#: at the prompt plus `max_tokens`. The meter's worst case, set to stand at or
#: above the bill; never a price.
COST_BOUND = "bound"


def combined_source(*sources: str | None) -> str | None:
    """The source of a sum of costs: a bill only when every part was.

    None parts (no cost) are skipped; a sum with any estimated part is an
    estimate, since presenting it as billed is the failure #87 exists for.
    """
    known = [s for s in sources if s is not None]
    if not known:
        return None
    return COST_PROVIDER if all(s == COST_PROVIDER for s in known) else COST_ESTIMATE


def recordable_endpoint(url) -> str | None:
    """`url` as the ledger may keep it (#328): scheme, host, port and path.

    Dropped: the user name and password before the host, the query string,
    the fragment, and each path segment's `;parameters` (ba on PR 353), the
    places a URL conventionally carries a credential. The path is otherwise
    kept as given, so a secret that IS a path segment (`/k/<key>/v1`) is
    recorded: nothing can tell it from an ordinary segment (1d and ba on
    PR 353). None when there is no URL, or nothing with both a scheme and a
    host to keep.
    """
    if not url:
        return None
    from urllib.parse import urlsplit

    parts = urlsplit(str(url))
    host = parts.netloc.rpartition("@")[2]
    if not parts.scheme or not host:
        return None
    # `urlsplit` leaves `;params` in the path, on any segment, not only the
    # last, so each segment is cut at its first `;`.
    path = "/".join(segment.partition(";")[0] for segment in parts.path.split("/"))
    return f"{parts.scheme}://{host}{path}"


#: A ledger row's `refused_by` for a reply its provider refused as not the
#: schema's JSON (1007's refusals: `schema_json` on the LiteLLM route, the parse
#: on the OpenAI-compatible one), as distinct from a caller's check (1013).
REFUSED_BY_PROVIDER = "provider"


class SchemaReplyError(RuntimeError):
    """A schema-constrained call came back as something other than JSON.

    A `RuntimeError` so every existing handler still catches it, and its own
    type so a caller can tell "the model answered, just not in the shape
    asked" from a timeout or an auth failure. The first carries a reply worth
    reading (`text`); the second has nothing to recover, and a caller that
    retries on it only doubles the wait.
    """

    def __init__(
        self,
        message: str,
        text: str,
        response: LLMResponse | None = None,
        *,
        reason: str = "",
        refused_by: str = REFUSED_BY_PROVIDER,
    ):
        super().__init__(message)
        self.text = text
        #: Why the reply is not the schema's JSON, as `schema_json` says it (1007).
        self.reason = reason
        #: What refused it, for its ledger row (1013): `REFUSED_BY_PROVIDER`, or
        #: the dotted name of the caller's check (`ReplyRefused`).
        self.refused_by = refused_by
        # The reply was billed (#426). Its id, cost and tokens travel on the
        # exception, as a re-send's do (#343), since this call reaches the
        # ledger with no response: 22 real rows had lost both id and cost.
        self.cost_usd = response.cost_usd if response else None
        self.last_cost_usd = response.last_cost_usd if response else None
        self.cost_source = response.cost_source if response else None
        self.request_id = response.request_id if response else None
        self.input_tokens = response.input_tokens if response else None
        self.output_tokens = response.output_tokens if response else None


class ReplyRefused(SchemaReplyError):
    """A reply that came back finished and was JSON, refused by its caller's
    check for its shape (1013). A `SchemaReplyError`, so the sidecar 1007 made
    keeps it and every handler of that still catches it; its own type, so a
    caller whose old path read a wrong shape as no answer can still do that.

    Its message is the check's own reason and nothing of the reply, so what a
    caller prints is what the check said, and no reply text reaches a
    terminal or an error field from here."""


def check_name(check) -> str:
    """The dotted name a ledger row gives a caller's check (1013)."""
    module = getattr(check, "__module__", None) or "?"
    name = getattr(check, "__qualname__", None) or type(check).__qualname__
    return f"{module}.{name}"


def refused_by_check(check, response) -> ReplyRefused | None:
    """The caller's check run on a reply, before anything is done with it (1013).

    `check(text)` raises `ValueError` saying why a reply is not the shape its
    caller reads, and returns anything when it is. None when there is no
    check, when the reply was cut off at its budget (that is `effort`'s to
    re-send, and a cut reply is never read for its shape), or when the check
    passed it. Otherwise the `ReplyRefused` to raise, carrying the reply, its
    billed figures and the check's name. Only `ValueError` is a refusal: any
    other exception from a check is a bug in the check and is raised as it is."""
    if check is None or getattr(response, "truncated", False):
        return None
    text = getattr(response, "text", "") or ""
    try:
        check(text)
    except ValueError as exc:
        refused = ReplyRefused(
            str(exc), text=text, response=response, reason=str(exc), refused_by=check_name(check)
        )
        refused.__cause__ = exc
        return refused
    return None


def _fence_of(line: str) -> str | None:
    """The backticks a fence line opens or closes with, or None for any other line."""
    stripped = line.strip()
    ticks = len(stripped) - len(stripped.lstrip("`"))
    return stripped[:ticks] if ticks >= 3 else None


def schema_json(text: str) -> str:
    """The JSON a schema reply holds, or `ValueError` saying why it holds none (1007).

    A route that does not enforce `response_format` can wrap the JSON in a
    Markdown fence: on the 983 pilot, 16 of 20 replies from an OpenRouter
    Anthropic model opened with a `json` fence. A fence is wrapping, not
    content. So the reply is the JSON when it is bare JSON (returned as it
    is), or exactly one fenced block, marked `json` or not marked, whose
    content is JSON. Whitespace around either is allowed. Anything else is
    refused and the reason names what it is: prose before or after the block,
    a second block, a block marked as another language, a fence left open,
    or a block that is not JSON. Only the JSON parse is checked here. The
    litellm route then checks the JSON against its schema (`schema_misfit`,
    1013); this function is that route's alone.

    Lines are split only at `\\r\\n`, `\\r` and `\\n`. JSON allows these
    between tokens and never unescaped inside a string, so splitting at them
    and rejoining with `\\n` leaves the block's JSON as the model wrote it.
    `str.splitlines` would also split at U+2028, U+2029 and U+0085, which a
    JSON string may hold unescaped, and at form feeds and other controls,
    which JSON allows nowhere unescaped: one valid block refused, one invalid
    block read (quality, 15612). The block's ends are stripped of JSON's own
    whitespace only, for the same reason."""
    import json
    import re

    try:
        json.loads(text)
    except (TypeError, ValueError):
        pass
    else:
        return text
    if not isinstance(text, str):
        raise ValueError("the reply is not text")
    lines = re.split(r"\r\n|\r|\n", text.strip())
    fences = [number for number, line in enumerate(lines) if _fence_of(line) is not None]
    if not fences:
        raise ValueError("the reply is not JSON and holds no fenced block")
    if fences[0] != 0:
        raise ValueError("prose before the fenced block")
    if len(fences) == 1:
        raise ValueError("a fence opened and never closed")
    if len(fences) > 2:
        raise ValueError("more than one fenced block")
    if fences[1] != len(lines) - 1:
        raise ValueError("prose after the fenced block")
    opening, closing = lines[0].strip(), lines[-1].strip()
    if closing != _fence_of(opening):
        raise ValueError("a closing fence that is not the opening one's")
    marked = opening[len(closing) :].strip()
    if marked.lower() not in ("", "json"):
        raise ValueError(f"a block marked as {marked[:20]!r}, not JSON")
    body = "\n".join(lines[1:-1]).strip(" \t\r\n")
    try:
        json.loads(body)
    except ValueError as exc:
        raise ValueError(f"the fenced block is not JSON ({exc})") from exc
    return body


#: The keywords `schema_misfit` reads (1013), every one the project's schemas
#: use. `description` and `title` are notes to the model, so nothing is checked
#: for them. A schema with any other keyword, or with one of these in a shape
#: the check does not read (`unread_schema_keywords` lists which), is refused
#: before it is sent: a check that skipped what it does not read would pass a
#: reply the schema forbids, and the refusal would come too late.
SCHEMA_KEYWORDS = frozenset(
    {"type", "properties", "required", "additionalProperties", "items", "enum"}
)
SCHEMA_NOTES = frozenset({"description", "title"})
JSON_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def unread_schema_keywords(schema, at: str = "$") -> list[str]:
    """Each place in `schema` that `schema_misfit` would not read (1013).

    Empty means the check reads the whole schema. Each of these is listed, by
    its path in the schema: a keyword outside `SCHEMA_KEYWORDS` and
    `SCHEMA_NOTES`; a `type` outside `JSON_TYPES`; a node that is not a
    mapping; `properties` that is not a mapping; `required` that is not a list
    of names; `enum` that is not a list; `items` that is not a mapping; and
    `additionalProperties` that is neither a boolean nor a mapping.
    `schema_misfit` reads each of those keywords in one shape only, and would
    skip or misread any other.
    """
    if not isinstance(schema, dict):
        return [f"{at} (not a mapping)"]
    unread = [
        f"{at}.{key}" for key in schema if key not in SCHEMA_KEYWORDS and key not in SCHEMA_NOTES
    ]
    kinds = schema.get("type")
    for kind in kinds if isinstance(kinds, list) else [kinds] if kinds is not None else []:
        if kind not in JSON_TYPES:
            unread.append(f"{at}.type {kind!r}")
    if "properties" in schema:
        if isinstance(schema["properties"], dict):
            for name, below in schema["properties"].items():
                unread += unread_schema_keywords(below, f"{at}.properties.{name}")
        else:
            unread.append(f"{at}.properties (not a mapping)")
    if "required" in schema:
        names = schema["required"]
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            unread.append(f"{at}.required (not a list of names)")
    if "enum" in schema and not isinstance(schema["enum"], list):
        unread.append(f"{at}.enum (not a list)")
    if "items" in schema:
        if isinstance(schema["items"], dict):
            unread += unread_schema_keywords(schema["items"], f"{at}.items")
        else:
            unread.append(f"{at}.items (not a mapping)")
    if "additionalProperties" in schema:
        extra = schema["additionalProperties"]
        if isinstance(extra, dict):
            unread += unread_schema_keywords(extra, f"{at}.additionalProperties")
        elif not isinstance(extra, bool):
            unread.append(f"{at}.additionalProperties (neither a boolean nor a mapping)")
    return unread


def _json_kind(value) -> str:
    if isinstance(value, dict):
        return "an object"
    if isinstance(value, list):
        return "an array"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, bool):
        return "a boolean"
    if value is None:
        return "null"
    return "a number"


def _is_kind(value, kind: str) -> bool:
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": isinstance(value, bool),
        "null": value is None,
        "number": number,
        # An int is whole however large: float() of one past about 10**308
        # raises OverflowError (eng4 on 1016), and a JSON digit string is any length.
        "integer": number and (isinstance(value, int) or value.is_integer()),
    }[kind]


def _same(value, allowed) -> bool:
    """JSON equality: `True` is not `1`, as it is in Python."""
    if isinstance(value, bool) or isinstance(allowed, bool):
        return isinstance(value, bool) and isinstance(allowed, bool) and value == allowed
    return value == allowed


def schema_misfit(value, schema: dict, at: str = "$") -> str | None:
    """Why `value` does not fit `schema`, or None when it fits (1013).

    Reads the keywords in `SCHEMA_KEYWORDS`, and only a schema with no other
    (`unread_schema_keywords` empty) is checked by it. The first misfit found
    is the reason, depth first in the schema's own order. A reason names a
    path, a kind and a count, never a value from the reply: the reply of a
    licensed call is licensed-derived, and the reason reaches the ledger and
    the console.
    """
    kinds = schema.get("type")
    if kinds is not None:
        wanted = kinds if isinstance(kinds, list) else [kinds]
        if not any(_is_kind(value, kind) for kind in wanted):
            return f"{at} is {_json_kind(value)}, not {' or '.join(wanted)}"
    if "enum" in schema and not any(_same(value, allowed) for allowed in schema["enum"]):
        return f"{at} is not one of the schema's {len(schema['enum'])} values"
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in value:
                return f"{at} has no `{name}`"
        for name, below in properties.items():
            if name in value:
                misfit = schema_misfit(value[name], below, f"{at}.{name}")
                if misfit:
                    return misfit
        others = [name for name in value if name not in properties]
        extra = schema.get("additionalProperties", True)
        if others and extra is False:
            return f"{at} has {len(others)} key(s) the schema does not allow"
        if others and isinstance(extra, dict):
            for number, name in enumerate(others):
                misfit = schema_misfit(value[name], extra, f"{at}.<unnamed key {number + 1}>")
                if misfit:
                    return misfit
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            misfit = schema_misfit(item, schema["items"], f"{at}[{index}]")
            if misfit:
                return misfit
    return None


@dataclass
class LLMResponse:
    text: str
    model: str
    #: The cascade hop that answered, by the name config gives it. `model` is what
    #: the server calls itself, which needn't be that (744). None outside a cascade.
    hop: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    #: What the call cost, in USD, when the provider can say. Only
    #: LiteLLMProvider populates it today — it prices the call from
    #: LiteLLM's own tables — and a local model correctly reports 0.0
    #: rather than None. Left None by every other provider, so a caller
    #: must treat "unknown" and "free" as different answers.
    cost_usd: float | None = None
    #: Where `cost_usd` (or `last_cost_usd`, when that is the known part)
    #: came from (#87): `COST_PROVIDER` when the vendor reported what it
    #: billed, `COST_ESTIMATE` when LiteLLM priced the tokens from its model
    #: map instead. On a chat route only OpenRouter reports its own cost, in
    #: LiteLLM 1.103.0; every other route's cost is an estimate. None when
    #: there is no cost. A sum of attempts is `COST_PROVIDER` only when
    #: every attempt was: part of it estimated is not a bill.
    cost_source: str | None = None
    #: Why the model stopped. `max_tokens` means the reply was cut off, and
    #: the providers already knew: they read it to decide whether to retry
    #: and then threw it away, so a truncated document reached the caller
    #: looking like a finished one. Now it travels, and the ledger records it.
    stop_reason: str | None = None
    #: Input tokens served from the prompt cache. Zero and None are different
    #: answers: zero means the call could have hit the cache and did not —
    #: which is what a silently-too-short cacheable prefix looks like — and
    #: None means the provider does not report caching at all.
    cached_input_tokens: int | None = None
    #: Tokens billed as output that are not in `text`. Today that means a
    #: model's own reasoning — Gemini calls it `thoughtsTokenCount`, other
    #: vendors call it thinking or reasoning — but the field is about the
    #: billing contract rather than the cause: the operator paid for these
    #: and cannot see them.
    #:
    #: **None and zero are different answers, and the difference is the
    #: point.** None means the provider does not report such tokens on this
    #: call. Zero means it reports them and there were none on this call.
    #: Defaulting to zero would say
    #: "this call had no hidden output" about providers that simply cannot
    #: tell, and a cost total built on that reads as complete when it is a
    #: floor.
    #:
    #: This is not a Gemini property. Who fills it: Gemini
    #: (`thoughtsTokenCount`); the providers built on the Anthropic SDK
    #: (`output_tokens_details.thinking_tokens`, a part of `output_tokens`)
    #: when the usage block carries it; an OpenAI-compatible server that
    #: sends `completion_tokens_details.reasoning_tokens`. A thinking model
    #: reached through LiteLLM bills the same way and reports nothing here,
    #: so its ledger entries stay honestly unknown rather than falsely zero.
    #:
    #: Measured, not assumed: on a live call, 842 of these sat beside 813
    #: returned tokens, so roughly half of what was billed was invisible to
    #: the ledger before this existed.
    hidden_output_tokens: int | None = None
    #: Characters removed from the reply before it was recorded — inline
    #: reasoning that `_inline_thinking.answer_of` cuts. The pair to
    #: `hidden_output_tokens` from the other side: that field is what the
    #: vendor billed and did not return, this is what arrived and was not
    #: kept. Both were unrecoverable after the fact until they existed.
    #:
    #: None means this provider does not strip, which is every provider
    #: reaching a vendor that separates reasoning for us. Zero means the
    #: strip ran and found nothing, which is the common case on a model
    #: that does not think inline. The difference matters for the same
    #: reason it does on the token counts: a zero asserted on behalf of a
    #: provider that never looked is a measurement nobody made.
    #:
    #: **Read this when a reply came back empty.** An empty `text` has two
    #: causes that were indistinguishable until this field existed: the
    #: model said nothing, or it said only unclosed reasoning that was cut.
    #: A non-zero count beside an empty answer means the whole reply was
    #: thinking the budget never escaped — the case `resend.resend_if_cut` and
    #: `ReasoningBudgetExhausted` exist for — and a zero means the model
    #: genuinely returned nothing. The ledger now records which, so the
    #: question can be answered about a run that has already finished
    #: rather than only by making the call again. That is the difference
    #: between recording a symptom and recording a cause, and it is the
    #: reason to reach for this field from the `EmptyReply` path, where
    #: nothing else would point you at it.
    stripped_reasoning_chars: int | None = None
    #: The provider's own id for the request, which is the first thing
    #: Anthropic support asks for. Free on every response and impossible to
    #: reconstruct afterwards.
    request_id: str | None = None
    #: Where this call went (#328): the base URL the provider resolved for
    #: it, environment overrides such as `ANTHROPIC_BASE_URL` included,
    #: through `recordable_endpoint`, which drops userinfo, the query, the
    #: fragment and path parameters, and keeps the rest of the path.
    #: None where the provider can't say (a fake client in a test).
    endpoint: str | None = None
    #: The LAST attempt's own cost, when known: the request `request_id`
    #: names. Equal to `cost_usd` for a call sent once. After a re-send
    #: `cost_usd` is every attempt summed, or None if any attempt's cost is
    #: unknown, and this is what keeps the last attempt's known figure in
    #: that case (#382). The ledger records it only on a row whose total is
    #: None; it is never an addend to a total that is known. Only
    #: LiteLLMProvider reports a cost today: a provider that starts to must
    #: set this too, or a re-send's known cost is lost again (1d on #431).
    last_cost_usd: float | None = None
    #: Seconds each abandoned attempt ran before it was given up on, in order:
    #: requests the engine sent that timed out and were sent again (#465).
    #: The vendor bills what such a request generated and the engine has no
    #: figure for it, so a call with any carries `cost_usd` None (an unknown
    #: part is never presented as the whole), with the answered request's own
    #: known cost as `last_cost_usd`. Empty for a call nothing timed out in.
    abandoned_attempts: tuple = ()
    #: Spans the API says were quoted, when the request sent its passages as
    #: document blocks. `llm/grounded.py` says what makes these different
    #: from the `[2]` markers a model writes: the text is extracted from the
    #: document rather than generated, so it is verbatim by construction.
    #: None means the request did not ask for citations; an empty list means
    #: it did and the model cited nothing.
    citations: list | None = None
    #: Every prompt token the model read, by the provider's own count: cached,
    #: written to the cache and neither, together (601). Not `input_tokens`,
    #: which on Anthropic, Vertex and Bedrock is the uncached part alone, so a
    #: cached prompt reads there as a short one. What `ledger.RecordingProvider`
    #: holds against the prompt's words to find a prompt the server cut. None
    #: where the provider gives no count, and the check is then not made.
    prompt_tokens_read: int | None = None
    #: The budget of the re-send this reply answers, when the provider made one
    #: on its own. `effort` sizes its retry against it: a re-send can only finish
    #: a reply with more room than the reply was cut at (801). None for a reply
    #: to the request as it was asked.
    resent_at: int | None = None

    @property
    def truncated(self) -> bool:
        """Whether the model stopped because it ran out of output budget.

        Each vendor spells it differently — `length` (OpenAI and everything
        LiteLLM maps to it), `max_tokens` (Anthropic, Vertex, Bedrock),
        `MAX_TOKENS` (Gemini's enum) — and the difference between them is
        nothing a caller should have to know. A reply that stopped this way
        is not a document, however finished its last sentence looks: fifteen
        of eighty calls in one 20-topic run ended here, and every one was
        written to disk with exit 0.
        """
        return (self.stop_reason or "").strip().lower() in TRUNCATION_STOP_REASONS


#: The stop reason of a reply the context window stopped, not the output
#: budget (601): the local provider's prompt and reply together filled the
#: largest window the model has. A cut-off like `length`, spelled apart so the
#: ledger row says which limit stopped it.
CONTEXT_WINDOW = "context_window"

#: The stop reasons that mean "cut off", lower-cased. Kept as data so a new
#: provider's spelling is one line here rather than a check somewhere else.
TRUNCATION_STOP_REASONS = frozenset({"length", "max_tokens", "max_output_tokens", CONTEXT_WINDOW})


class TruncatedResponse(RuntimeError):
    """A reply was cut off at its output budget, and at each larger one.

    Raised by `llm/effort.py` after its retries with a larger budget, so a
    caller never sees text that the model did not finish. The partial text
    travels on the exception for diagnosis and is never written anywhere:
    a Standard missing its last four requirements reads as a Standard.
    """

    def __init__(
        self,
        *,
        subject: str | None,
        site: str | None,
        first_budget: int,
        budget: int,
        stop_reason: str | None,
        model: str | None,
        text: str,
        at_ceiling: bool = False,
    ):
        self.subject = subject
        self.site = site
        self.first_budget = first_budget
        self.budget = budget
        self.stop_reason = stop_reason
        self.model = model
        self.text = text
        what = subject or "the reply"
        where = f" ({site})" if site else ""
        if (stop_reason or "").strip().lower() == CONTEXT_WINDOW:
            # A larger budget was not what it lacked: the prompt and the reply
            # filled the model's whole context window (601).
            super().__init__(
                f"{what}{where}: the model's reply was cut off when its context window "
                f"filled (stop_reason {stop_reason!r}{', ' + model if model else ''}), "
                f"before {budget} output tokens. Nothing was written. Send a shorter "
                f"prompt, or choose a model with a longer context; the {len(text)} "
                f"characters that came back are not kept."
            )
            return
        retried = (
            f" after retrying from {first_budget}"
            if budget != first_budget
            else " and could not be retried any larger"
        )
        # At the published maximum a larger budget doesn't exist to give (801/11441).
        remedy = (
            "The reply did not fit the model's maximum: make the document shorter or split the work"
            if at_ceiling
            else "Give this call site a larger budget or split the work"
        )
        super().__init__(
            f"{what}{where}: the model's reply was cut off at {budget} output tokens "
            f"(stop_reason {stop_reason!r}{', ' + model if model else ''}){retried}. "
            f"Nothing was written. {remedy}; the {len(text)} characters that came "
            f"back are not kept."
        )


class RequestAbandoned(RuntimeError):
    """Every attempt at a request timed out (#465).

    The engine sent it and gave up on it each time; the vendor may have billed
    each for what it generated, and nothing came back to say what. So the call
    ends with no cost at all, and the attempts' seconds travel here for the
    ledger row, as a re-send's billed figures do on `ReasoningBudgetExhausted`.
    """

    def __init__(self, model: str | None, abandoned_attempts, timeout: float | None = None):
        self.abandoned_attempts = tuple(abandoned_attempts)
        self.model = model
        self.cost_usd = None
        self.last_cost_usd = None
        self.cost_source = None
        self.request_id = None
        self.input_tokens = None
        self.output_tokens = None
        n = len(self.abandoned_attempts)
        limit = f" (timeout {timeout:g} s each)" if timeout else ""
        super().__init__(
            f"{model or 'the model'} did not answer in time, {n} attempt(s){limit}: "
            f"{', '.join(f'{s:g} s' for s in self.abandoned_attempts)}. "
            f"Each attempt may have been billed for what it generated; the cost of "
            f"this call is unknown."
        )


class PromptTooLong(RuntimeError):
    """A prompt the model could not read whole, refused rather than answered
    (601).

    A local server given a prompt longer than its context window can cut it
    and answer from what is left, with a 200 and nothing in the reply to say
    so. Measured on Ollama: a 15,700-token prompt was read as 4,098 tokens in
    a window of 8,192, and the reply lacked the passphrase the prompt opened
    with and its question asked for. Raised two ways: by
    `ledger.RecordingProvider` when a reply's `prompt_tokens_read` is below
    the prompt's word count, and by the local provider when Ollama reports a
    prompt larger than the model's context length. Nothing is written from
    either. The reply's tokens and id, where there was one, travel here for
    the ledger, as on `SchemaReplyError`.
    """

    def __init__(self, message: str, *, model: str | None, response: LLMResponse | None = None):
        super().__init__(message)
        self.model = model
        self.cost_usd = response.cost_usd if response else None
        self.last_cost_usd = response.last_cost_usd if response else None
        self.cost_source = response.cost_source if response else None
        self.request_id = response.request_id if response else None
        self.input_tokens = response.input_tokens if response else None
        self.output_tokens = response.output_tokens if response else None


class EmptyReply(RuntimeError):
    """A document call came back with no text at all, and stopped normally.

    Different from a truncation, and found by the live acceptance run for
    the truncation fix: glm-5.3-flash answered a synthesis request with
    4,869 output tokens, stop_reason `stop`, and an empty content field — the
    tokens went into its reasoning channel and never into an answer — and
    the synthesis was written as a file with frontmatter and no body, exit 0.
    The next command then failed on an empty synthesis. A routing call may
    legitimately answer nothing; a document never may.
    """

    def __init__(self, *, what: str, subject: str | None, site: str | None, response):
        self.what = what
        self.subject = subject
        self.site = site
        self.stop_reason = getattr(response, "stop_reason", None)
        self.model = getattr(response, "model", None)
        self.output_tokens = getattr(response, "output_tokens", None)
        where = f" ({site})" if site else ""
        spent = (
            f" after {self.output_tokens} output tokens" if self.output_tokens is not None else ""
        )
        super().__init__(
            f"{subject or what}{where}: the model returned no text for the {what}"
            f"{spent} (stop_reason {self.stop_reason!r}{', ' + self.model if self.model else ''}). "
            f"Nothing was written. A reasoning model may have spent the whole reply "
            f"thinking; try again, or choose a model that answers in its content."
        )


class MalformedReply(RuntimeError):
    """A document call's reply was not one whole document, and nor was the
    re-send's (555).

    Raised by `llm/effort.py`, after its one re-send, for a call that names a
    shape check (`generate/document_shape.flaw`). Found on a local reasoning
    model: a Policy written with two copies of itself and a stray `</think>`,
    reported as a success. The text travels on the exception for diagnosis
    and is never written.
    """

    def __init__(
        self,
        *,
        subject: str | None,
        site: str | None,
        first: str | None,
        flaw: str,
        budget: int,
        model: str | None,
        text: str,
    ):
        self.subject = subject
        self.site = site
        self.first = first
        self.flaw = flaw
        self.budget = budget
        self.model = model
        self.text = text
        what = subject or "the reply"
        where = f" ({site})" if site else ""
        before = f"came back with {first}, and " if first else ""
        super().__init__(
            f"{what}{where}: the model's reply {before}after a re-send at {budget} output "
            f"tokens came back with {flaw}{', ' + model if model else ''}. That is not one "
            f"document. Nothing was written; the {len(text)} characters that came back are "
            f"not kept. A model that writes its reasoning into its reply can do this: try "
            f"again, or choose a model that answers in its content."
        )


class ProviderHttpError(RuntimeError):
    """A hosted model endpoint answered with a status that is not about the
    request as written (#413): 401 and 403 are the key, 429 clears by waiting,
    a 5xx is the server. A `RuntimeError` with the message these sites always
    raised (`<url> returned HTTP <status>: <body>`), so anything that matched
    or caught the old one still does; it also carries the status and the
    address, so the CLI can say which service refused and what to check
    (`cli._http_failure`) rather than print a traceback."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        url: str,
        reason: str = "",
        request_id: str | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.url = url
        self.reason = reason
        self.request_id = request_id


class ProviderUnreachable(RuntimeError):
    """The configured model's address answered nothing at all (710): nothing
    accepted the connection, the host name did not resolve, or the connection
    timed out before it was made. `cli._Group` says it in one line, the model,
    the address and what to start or change, on every command that calls a
    model, where it was a traceback from `llm-check` and the drafting commands.

    A `RuntimeError` whose message opens `Connection to <url> failed`, as these
    sites always raised, so a caller that caught the old one still does, and
    `evals/runner.py` still grades it as infrastructure. Only a connection that
    was never made is this (`unreachable`): a server that went away partway
    through a reply stays the error it was, since that request may have been
    read."""

    def __init__(self, url: str, *, why: str, model: str | None, advice: str):
        self.url = url
        self.why = why
        self.model = model
        super().__init__(
            f"Connection to {_address(url)} failed: {why}, so {model or 'the model'} did not "
            f"answer. {advice}"
        )


def _address(url: str) -> str:
    """`url` without credentials or query, as `cli._http_failure` names one."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if not parts.hostname:
        return "the server"
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    try:
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        port = ""
    return f"{parts.scheme}://{host}{port}{parts.path}"


def unreachable(
    url: str, exc: BaseException, *, model: str | None, advice: str
) -> ProviderUnreachable | None:
    """`exc` as a `ProviderUnreachable` when it is a connection that was never
    made, else None. Read from the cause urllib3 gives `requests`, never from
    the message, whose words differ by platform (`[WinError 10061]`, `[Errno
    111]`)."""
    import requests
    import urllib3.exceptions as failures

    if not isinstance(exc, requests.exceptions.ConnectionError):
        return None
    cause = exc.args[0] if exc.args else None
    # `MaxRetryError` carries the failure it gave up on as `reason`.
    cause = getattr(cause, "reason", cause)
    # urllib3 2.0 split a name that does not resolve out of NewConnectionError.
    unresolved = getattr(failures, "NameResolutionError", ())
    if unresolved and isinstance(cause, unresolved):
        why = "the host name did not resolve"
    elif isinstance(cause, failures.NewConnectionError):
        why = "nothing accepted the connection"
    elif isinstance(cause, failures.ConnectTimeoutError):
        why = "the connection timed out"
    else:
        return None
    return ProviderUnreachable(url, why=why, model=model, advice=advice)


class RequestNotSent(RuntimeError):
    """The SDK refused a request before sending it (726).

    Nobody received it and nothing was billed, so it isn't a request: the ledger
    wrapper records no row for it, and a run's "N request(s)" doesn't count it.
    A connection failure isn't this. That request tried to leave, and from here
    it can't be told apart from one that reached the vendor.
    """

    def __init__(self, reason: str, *, model: str | None = None):
        self.reason = reason.strip()
        self.model = model
        super().__init__(f"The request to {model or 'the model'} was not sent: {self.reason}")


class ReplyInterrupted(RuntimeError):
    """A streamed reply stopped before its end (726).

    The connection dropped, the stream closed with no stop reason, or the API
    sent a 5xx or an overload partway. The request reached the vendor, so the
    ledger wrapper records it, with the request id and every prompt token the
    stream's start reported, cached ones too, when it got that far; the output's
    count comes at the end, so it has none. What had arrived is dropped, because
    part of a document reads like a whole one. The ledger wrapper re-sends it
    once, under the spend ceiling (product's ruling on 726), through `again`, and
    this reaches a caller when the re-send stops early too, or when there is no
    wrapper.
    """

    def __init__(
        self,
        reason: str,
        *,
        again: Callable[[], LLMResponse],
        model: str | None = None,
        request_id: str | None = None,
        input_tokens: int | None = None,
        max_tokens: int | None = None,
    ):
        self.reason = reason.strip()
        self.model = model
        self.request_id = request_id
        self.input_tokens = input_tokens
        #: The limit it was sent with. A ceiling prices its output at this, as
        #: it does an abandoned attempt (#465): nothing came back to say less.
        self.max_tokens = max_tokens
        #: Sends this one request again at that limit, and nothing above it.
        self.again = again
        super().__init__(
            f"The reply from {model or 'the model'} stopped before its end ({self.reason}). "
            "What had arrived was dropped. The request reached the vendor and may be billed."
        )

    def after_the_re_send(self, provider: str) -> None:
        """Say this is the re-send breaking off too (738), which only the ledger
        wrapper knows, and that it's now the person's to try again."""
        self.args = (
            f"{provider}: the reply from {self.model or 'the model'} stopped before its end "
            f"({self.reason}), and so did the one re-send. What had arrived was dropped. Both "
            "requests reached the vendor and may be billed. Try again later.",
        )


class ProviderRejected(RuntimeError):
    """The provider refused the request before answering it.

    A 4xx from the vendor — a `max_tokens` above the model's cap, an
    unknown model, a parameter the model does not take. Raised by the
    provider with the vendor's own message, then annotated by
    `llm/effort.py` with the ledger subject, the site and the budget the
    request carried, so what reaches the user says which document, which
    command and which number, rather than a traceback ending in the SDK.
    The budgets sized in #74 made this the likeliest 4xx: a model whose
    output cap is below 16384 rejects every draft, and "HTTP 400" tells
    nobody why.
    """

    def __init__(
        self,
        vendor_message: str,
        *,
        status: int | None = None,
        model: str | None = None,
        request_id: str | None = None,
    ):
        self.vendor_message = vendor_message.strip()
        self.status = status
        self.model = model
        self.request_id = request_id
        self.subject: str | None = None
        self.site: str | None = None
        self.budget: int | None = None
        super().__init__(self._render())

    def annotate(self, *, subject: str | None, site: str | None, budget: int | None) -> None:
        """Add what the provider could not know: which call, on whose behalf."""
        self.subject = subject
        self.site = site
        self.budget = budget
        self.args = (self._render(),)

    def _render(self) -> str:
        where = f"{self.subject}" if self.subject else "the request"
        if self.site:
            where += f" ({self.site})"
        status = f" (HTTP {self.status})" if self.status else ""
        model = f" by {self.model}" if self.model else ""
        budget = f" at {self.budget} output tokens" if self.budget else ""
        return (
            f"{where}: the request{budget} was rejected{model}{status}: {self.vendor_message}. "
            f"Nothing was written. If the message names max_tokens, this model's output cap "
            f"is below the budget for this call site; lower the budget or choose a model "
            f"that accepts it."
        )


class LLMProvider(ABC):
    """Minimal surface every provider must implement."""

    @abstractmethod
    def generate(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """Send a single-turn request and return the completion."""
        raise NotImplementedError

    def check(self) -> bool:
        """Cheap connectivity/auth check. Used by `policyforge llm-check`.

        One round trip asking for one word, so a wrong key or model fails here rather than
        part-way through a document. The reply is kept as `check_reply`, for `llm-check` to
        quote when it is not the word. It is set on the instance and never declared on this
        class, because the ledger's wrapper forwards only what `LLMProvider` does not define.
        """
        result = self.generate(
            system=CHECK_SYSTEM, prompt=CHECK_PROMPT, max_tokens=CHECK_MAX_TOKENS, temperature=0
        )
        self.check_reply = result.text
        return is_the_check_word(result.text)

    # ---- structured output, opt-in ------------------------------------
    #
    # Deliberately not part of `generate`'s signature. A provider that
    # cannot enforce a schema would have to accept the argument and ignore
    # it, and a caller would then parse JSON that was never guaranteed to
    # be JSON — the silent failure this is supposed to remove. Asking first
    # is the honest shape, and it keeps every existing provider working
    # untouched.
    #
    # Worth having because three unrelated models have now failed the
    # `INSUFFICIENT_CONTEXT` sentinel while being substantively correct,
    # and `parse_expansion` discards a reply of the wrong shape, which is
    # what made one model score 11% on expansion. A schema turns "did the
    # model obey the format" from a graded risk into a guarantee.

    def supports_schema(self) -> bool:
        """Whether `generate_json` will actually constrain the reply."""
        return False

    # ---- effort, opt-in ------------------------------------------------
    #
    # Asked rather than passed, for the same reason as the schema above. A
    # provider that cannot act on an effort level would have to accept the
    # argument and drop it, and the call site would believe it had set
    # something. `llm/effort.py` is where a caller asks.

    def supports_effort(self) -> bool:
        """Whether `generate` will act on an `effort` argument."""
        return False

    def supports_caching(self) -> bool:
        """Whether `generate` will act on `cache` / `cache_prefix`.

        Asked for the same reason again. A provider that cannot mark a
        cacheable prefix would drop the hint, and the high-volume call
        sites would believe they were paying a tenth for the part of the
        request that never changes.
        """
        return False

    # ---- batching, opt-in ----------------------------------------------

    def supports_batch(self) -> bool:
        """Whether `generate_batch` will submit a real batch."""
        return False

    def generate_batch(self, requests, **kwargs) -> dict:
        """Answer many requests together, keyed by each one's `custom_id`.

        Only call this when `supports_batch()` is True. The default refuses
        rather than quietly running the requests one at a time: a caller
        that asked for a batch asked for its price, and a silent fallback
        would bill interactive rates for a run somebody chose to wait on.
        """
        raise NotImplementedError(
            f"{type(self).__name__} cannot submit a batch. "
            f"Check supports_batch() before calling generate_batch()."
        )

    # ---- native citations, opt-in --------------------------------------
    #
    # Asked before use, like everything else here. A provider that cannot
    # send document blocks would have to flatten them into the prompt, and
    # the caller would then believe its citations were verified spans when
    # they were `[n]` markers a model wrote — the exact substitution the
    # mechanism exists to remove.

    def supports_grounding(self) -> bool:
        """Whether `generate_grounded` will send real document blocks."""
        return False

    def generate_grounded(
        self,
        *,
        system: str,
        prompt: str,
        documents: list,
        max_tokens: int = 4096,
        temperature: float = 0.2,
        effort: str | None = None,
    ) -> LLMResponse:
        """Like `generate`, with the passages sent as citable documents.

        Only call this when `supports_grounding()` is True. The default
        refuses rather than quietly inlining the documents into the prompt:
        a caller that asked for citations would get uncited prose back and
        no way to tell, which is worse than the error.
        """
        raise NotImplementedError(
            f"{type(self).__name__} cannot send citable documents. "
            f"Check supports_grounding() before calling generate_grounded()."
        )

    def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict,
        max_tokens: int = 4096,
        temperature: float = 0.2,
        effort: str | None = None,
    ) -> LLMResponse:
        """Like `generate`, but the reply is constrained to `schema`.

        Only call this when `supports_schema()` is True; the default
        refuses rather than quietly returning unconstrained prose.
        """
        raise NotImplementedError(
            f"{type(self).__name__} cannot constrain output to a schema. "
            f"Check supports_schema() before calling generate_json()."
        )


def capability_flags() -> list[str]:
    """Every `supports_*` question a caller can ask a provider, by name.

    Discovered from the class rather than listed, so that adding a flag
    above is enough for `llm-check` to report it and for the ledger tests
    to require the wrapper to forward it.
    """
    return sorted(
        name
        for name in dir(LLMProvider)
        if name.startswith("supports_") and callable(getattr(LLMProvider, name))
    )


def capabilities(provider) -> dict[str, bool]:
    """What this provider says it will honor, flag by flag.

    Read through `getattr`, as `llm/effort.py` does, because providers are
    duck-typed: one that never heard of a flag does not support it.
    """
    report = {}
    for name in capability_flags():
        ask = getattr(provider, name, None)
        try:
            report[name.removeprefix("supports_")] = bool(ask and ask())
        except AttributeError:
            # A cascade answers by asking its halves, and a half that never
            # heard of the flag is a half that cannot honor it.
            report[name.removeprefix("supports_")] = False
    return report


def get_provider(config: dict) -> LLMProvider:
    """The configured provider, recording every call it makes.

    The ledger wraps here rather than at each call site because there are
    fourteen call sites across nine modules and the fifteenth is the one
    that would be missed. `llm/ledger/` says what is recorded and what
    deliberately is not; `llm.ledger.enabled: false` turns it off, which is
    a decision visible in a file rather than a gap nobody notices.
    """
    from .ledger import wrap

    return wrap(_build_provider(config), config)


#: The class `_build_provider` builds for each `llm.provider` but cascade,
#: as (module, class), for `credential_names` to ask its constructor. A
#: provider missing here would get no names from `.env`, and
#: tests/test_dotenv_providers.py reads the factory's own branches to
#: catch one.
_PROVIDER_CLASSES = {
    "anthropic": ("anthropic_provider", "AnthropicProvider"),
    "bedrock": ("bedrock_provider", "BedrockProvider"),
    "vertex": ("vertex_provider", "VertexProvider"),
    "gemini": ("gemini_provider", "GeminiProvider"),
    "openai-compat": ("openai_compat_provider", "OpenAICompatProvider"),
    "local": ("openai_compat_provider", "OpenAICompatProvider"),
    "litellm": ("litellm_provider", "LiteLLMProvider"),
}


def default_key_variable(provider: object) -> str | None:
    """The `api_key_env` default of the class `provider` names, read from
    its constructor (`ANTHROPIC_API_KEY` for anthropic), or None: a provider
    with no such parameter, none by default, or a name the factory lacks."""
    if not isinstance(provider, str) or provider not in _PROVIDER_CLASSES:
        return None
    import importlib
    import inspect

    module, cls_name = _PROVIDER_CLASSES[provider]
    cls = getattr(importlib.import_module(f"{__package__}.{module}"), cls_name)
    param = inspect.signature(cls).parameters.get("api_key_env")
    if param is None or param.default is inspect.Parameter.empty or not param.default:
        return None
    return str(param.default)


def credential_names(llm: dict | None) -> set[str]:
    """The environment names the provider `llm` configures reads its
    credentials from, for `config.dotenv_names` (#623).

    `llm.api_key_env` when set, otherwise the class's own `api_key_env`
    default, read from its constructor: `GEMINI_API_KEY` for gemini, none
    for openai-compat. bedrock and vertex have no such parameter: boto3 and
    google-auth run their own credential chains, so they get none. Under
    litellm, also the names LiteLLM itself says the model string needs
    (`litellm.validate_environment`), which imports LiteLLM; only names not
    already set are returned there, and those are the only ones `.env` may
    supply anyway. A cascade gives the names of both halves.
    """
    if not isinstance(llm, dict):
        return set()
    name = llm.get("provider")
    if name == "cascade":
        return credential_names(llm.get("primary")) | credential_names(llm.get("escalate_to"))
    if not isinstance(name, str) or name not in _PROVIDER_CLASSES:
        return set()
    default = default_key_variable(name)
    configured = llm.get("api_key_env")
    if isinstance(configured, str) and not configured.strip():
        # Blank is unset, as `_key_variable` reads it (eng4, 1018/15809).
        configured = None
    names = {str(configured or default or "")}
    if name == "litellm" and llm.get("model"):
        import contextlib
        import sys

        from . import litellm_map

        # For a model it can't place, LiteLLM prints its "Provider List"
        # banner on stdout. This runs inside `load_config`, before any
        # command's output, and stdout is the JSON document under
        # `zardoz --json` and `satisfies --json`, so its prints go to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            try:
                litellm = litellm_map.load()
            except ImportError:  # the provider says so when it's built
                litellm = None
            if litellm is not None:
                needed = litellm.validate_environment(str(llm["model"]))
                names |= set(needed.get("missing_keys") or ())
    return {n for n in names if n}


#: What the factory says when `llm.model` is missing, for every provider.
_MODEL_HOW = "set it to the model's name in config/config.yaml."


def _required(llm: dict, key: str, where: str, provider: str, how: str, *, kinds=str):
    """The setting `provider` can't be built without, or one line naming it (781).

    Absent, null, blank and the wrong type all read as unset: they were a
    `KeyError` or a `TypeError` traceback, or `export =sk-ant-...` for a blank
    key name. `where` is the block's own path, because the half of a cascade
    that lacks a setting is not fixed by adding it to `llm:`.
    """
    from policyforge.config import ProviderSetupError

    value = llm.get(key)
    # A bool is an int here, and `project_id: true` is not a project number.
    if isinstance(value, kinds) and not isinstance(value, bool) and str(value).strip():
        return value
    raise ProviderSetupError(f"{where}.{key} is required for the {provider} provider: {how}")


def _key_variable(llm: dict, where: str, default: str | None = None) -> str | None:
    """`api_key_env` for a provider that doesn't require it. Null and blank are
    unset, as `credential_names` reads them; anything else that isn't a name
    stops here, where it was a `TypeError` from `os.environ` (781)."""
    from policyforge.config import ProviderSetupError

    value = llm.get("api_key_env")
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, str):
        return value
    raise ProviderSetupError(f"{where}.api_key_env must be the name of an environment variable.")


def _optional(llm: dict, key: str, where: str, default, *, kinds, what: str):
    """A setting with a default. Null and blank take the default; a value of the wrong
    type stops here, where it was a `TypeError` or `ValueError` from the SDK, or at the
    first request (789). A quoted number is that number. The type only: the SDK and the
    service answer for the value."""
    from policyforge.config import ProviderSetupError

    value = llm.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, kinds) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        number = _quoted_number(value, kinds)
        if number is not None:
            return number
    raise ProviderSetupError(f"{where}.{key} must be {what}, not {value!r}.")


def _quoted_number(text: str, kinds):
    """The number a string spells, or None. Quoting is how a number arrives from a template
    (product's 789/11127). `nan` and `inf` parse, but they are words, not a quantity."""
    read = int if kinds is int else float
    try:
        number = read(text)
    except ValueError:
        return None
    return number if read is int or math.isfinite(number) else None


def _region(llm: dict, where: str, default: str) -> str:
    return _optional(llm, "region", where, default, kinds=str, what="a region name")


def _timeout(llm: dict, where: str):
    """`timeout`. An explicit null stays None, as it always did: no timeout."""
    if "timeout" in llm and llm["timeout"] is None:
        return None
    return _optional(llm, "timeout", where, 600, kinds=(int, float), what="a number of seconds")


def _build_provider(config: dict, where: str = "llm") -> LLMProvider:
    """Factory: build the configured provider from config['llm'].

    Adding a new provider later means: write a new class implementing
    LLMProvider, register it in this dict, and nothing else in the codebase
    changes.

    Separate from `get_provider` so that the cascade branch can recurse
    without wrapping each half in its own ledger — which would write three
    records for one call and make a cascade look like it cost triple.

    A setting a provider can't go without stops here with an error naming it
    (`_required`), and so does an optional one of the wrong type (`_optional`): a
    `ConfigError` the CLI turns into exit 2.
    """
    llm = config.get("llm")
    if not isinstance(llm, dict) or not llm.get("provider"):
        from policyforge.config import MissingLlmError

        raise MissingLlmError(
            "config/config.yaml has no `llm:` block naming a provider and model, so there is "
            "no model to call. Run `policyforge init` for a starter config, or copy one from "
            "config/config.example.yaml."
        )
    from policyforge.config import ProviderSetupError, load_project_dotenv

    load_project_dotenv(config)
    provider_name = config["llm"]["provider"]

    if provider_name == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            api_key_env=_required(
                llm,
                "api_key_env",
                where,
                provider_name,
                "set it to the name of the environment variable holding the key, "
                "e.g. ANTHROPIC_API_KEY.",
            ),
        )

    if provider_name == "bedrock":
        from .bedrock_provider import BedrockProvider

        return BedrockProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            region=_region(llm, where, "us-east-1"),
            region_setting=f"{where}.region",
        )

    if provider_name == "vertex":
        from .vertex_provider import VertexProvider

        # A project number parses as a number in YAML. It goes on to the SDK as it
        # always did: this refuses what's unset, and the cloud answers for the rest.
        project_id = _required(
            llm,
            "project_id",
            where,
            provider_name,
            "set it to your GCP project ID in config.yaml.",
            kinds=(str, int),
        )
        return VertexProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            project_id=project_id,
            region=_region(llm, where, "us-central1"),
        )

    if provider_name in ("openai-compat", "local"):
        from .boundary import classify_built
        from .openai_compat_provider import OpenAICompatProvider

        base_url = _required(
            llm,
            "base_url",
            where,
            provider_name,
            "set it to your endpoint root, e.g. http://localhost:11434/v1 for Ollama.",
        )
        return OpenAICompatProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            base_url=base_url,
            # Optional here, unlike the anthropic provider: a local server
            # normally authenticates nothing, so absence is not an error.
            api_key_env=_key_variable(llm, where),
            timeout=_timeout(llm, where),
            classification=classify_built(config["llm"], where=where),
        )

    if provider_name == "gemini":
        from .gemini_provider import GeminiProvider

        return GeminiProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            api_key_env=_key_variable(llm, where, "GEMINI_API_KEY"),
            timeout=_timeout(llm, where),
        )

    if provider_name == "litellm":
        from .boundary import classify_built
        from .litellm_provider import LiteLLMProvider

        return LiteLLMProvider(
            model=_required(llm, "model", where, provider_name, _MODEL_HOW),
            # Optional: LiteLLM resolves each provider's credentials from
            # its own environment conventions, so most model strings need
            # neither of these.
            api_base=_optional(llm, "api_base", where, None, kinds=str, what="a URL"),
            api_key_env=_key_variable(llm, where),
            timeout=_timeout(llm, where),
            num_retries=_optional(llm, "num_retries", where, 3, kinds=int, what="a whole number"),
            min_interval_seconds=_optional(
                llm, "min_interval_seconds", where, 0.0, kinds=(int, float), what="a number"
            ),
            classification=classify_built(config["llm"], where=where),
        )

    if provider_name == "cascade":
        from .cascade_provider import CascadeProvider

        # Two nested provider blocks, each in the same shape as a top-level
        # `llm:`. Recursing rather than inventing a second syntax means a
        # cascade can pair anything this factory can already build, and a
        # model string that works standalone works here unchanged.
        for key in ("primary", "escalate_to"):
            half = llm.get(key)
            if not isinstance(half, dict) or not half.get("provider"):
                raise ProviderSetupError(
                    f"{where}.{key} is required for the cascade provider: give it a provider "
                    "block of its own, e.g.\n"
                    "  primary:\n"
                    "    provider: litellm\n"
                    "    model: openrouter/deepseek/deepseek-v4-flash"
                )

        return CascadeProvider(
            primary=_build_provider({"llm": llm["primary"]}, f"{where}.primary"),
            escalate_to=_build_provider({"llm": llm["escalate_to"]}, f"{where}.escalate_to"),
        )

    raise ProviderSetupError(
        f"Unknown {where}.provider '{provider_name}'. Supported: anthropic, bedrock, "
        "vertex, gemini, openai-compat (alias: local), litellm, cascade."
    )
