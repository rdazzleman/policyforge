"""Calls a model behind an OpenAI-compatible `/v1/chat/completions`
endpoint — a local runtime (Ollama, LM Studio, llama.cpp's server, vLLM)
or a hosted one (Vertex AI's Model-as-a-Service open models, and most
third-party inference vendors). They all speak the same request/response
shape, so one provider covers the lot; only `base_url` changes.

Deliberately built on `requests`, which this project already depends on,
rather than the `openai` SDK. The surface used here is one POST and three
fields of the reply, and an extra dependency (plus an extra install extra
to document) buys nothing for that.

Auth is optional, unlike every other provider here: a local server on
localhost normally has none, so `api_key_env` is only consulted if
config.yaml names it. That is the one place this differs from
AnthropicProvider, where a missing key is always an error.

Running locally is not only about token cost. This project keeps licensed
BYOC exports (HITRUST, GovRAMP) out of git precisely because redistributing
them is a license question, and sending one to a third-party API processor
is the same question wearing a different hat — see the README's "What you
may redistribute" table. A model on localhost removes that question rather
than answering it.

**Ollama is reached through its own `/api/chat` (601).** Its `/v1` takes no
context size: every model runs in the server's default window, and a longer
prompt is cut without a word (a 15,700-token prompt was read as 4,098 tokens,
measured). The provider asks the server root once whether it is Ollama, and
if so sends each request natively with a window sized to it. Every other
server stays on `/v1`, request for request as before.
"""

from __future__ import annotations

import os
import re
import time

from ..config import ProviderSetupError
from . import ceiling
from ._inline_thinking import answer_and_stripped
from .base import (
    CONTEXT_WINDOW,
    LLMProvider,
    LLMResponse,
    PromptTooLong,
    ProviderHttpError,
    ProviderRejected,
    RequestAbandoned,
    SchemaReplyError,
    recordable_endpoint,
    unreachable,
)
from .resend import Attempt, resend_if_cut

#: The statuses that mean "the request, as written, was refused": bad
#: request, unknown model or route, payload too large, unprocessable.
#: Deliberately not every 4xx — see `_post`.
REJECTED_AS_WRITTEN = frozenset({400, 404, 413, 422})

#: The first window the native Ollama path asks for (601, product's rulings on
#: the issue). Each step after it doubles (16384, 32768, 65536, ...), and the
#: model's own context length is the last step once the doubling passes it:
#: the smallest that holds the request, so the GPU is not asked for more than
#: the prompt needs. Few, because each change of window reloads the model,
#: about 20 s measured.
FIRST_NUM_CTX = 8192

#: Room to think, added to every budget sent to a model Ollama's `/api/show`
#: lists as `thinking` (613). Such a model spends its budget thinking before
#: it answers, so a small budget comes back empty and pays the retry: stock
#: `qwen3:14b` emptied `llm-check`'s 8 tokens every time (132 written once given
#: room), and wrote 174 to 731 tokens choosing a route over 16 questions, against
#: a budget of 800 (measured on 0.40.5). 1024 holds each of those on the first
#: attempt and keeps every call of a few thousand tokens or less inside
#: `FIRST_NUM_CTX`. A budget is a ceiling, so a model that stops sooner spends
#: no more. The retry stays for a model that thinks past it. Above this
#: provider the budget is still the caller's: the ledger row's `max_tokens`,
#: and `effort.call`'s cut-off message for a reply with content, name it
#: without the allowance.
THINKING_ALLOWANCE = 1024

#: Ollama's refusal of a prompt larger than the window, under `truncate:
#: false`, as 0.40.5 words it. Matched exactly: a 400 in other words stays the
#: `ProviderRejected` it always was.
_TOO_LONG = re.compile(
    r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)"
)


class _Overflow(Exception):
    """Ollama refused a prompt larger than the window it was sent with."""

    def __init__(self, tokens: int):
        super().__init__(tokens)
        self.tokens = tokens


def _as_v1(data: dict, finish_reason: str | None) -> dict:
    """A native `/api/chat` reply in the `/v1` shape `generate` reads (601).

    Ollama's own names for the same facts: the reasoning arrives as
    `message.thinking` where `/v1` sends `message.reasoning` (1,291 characters
    on both for one prompt, measured), and the counts as `prompt_eval_count`
    and `eval_count`. No id: the native reply has none.
    """
    message = data.get("message") or {}
    return {
        "model": data.get("model"),
        "choices": [
            {
                "message": {
                    "content": message.get("content", ""),
                    "reasoning": message.get("thinking") or "",
                },
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": data.get("prompt_eval_count"),
            "completion_tokens": data.get("eval_count"),
        },
    }


def _separated_reasoning(message: dict) -> str:
    """Reasoning the server returned beside the answer rather than inside it.

    Ollama and vLLM put a reasoning model's chain of thought in
    `message.reasoning`, leaving `content` as the answer alone — so
    `answer_and_stripped` finds no inline `<think>` block, strips nothing,
    and would record a zero for reasoning it never looked at. `llm/base.py`
    is explicit that a zero asserted by a provider that never looked is a
    measurement nobody made, which is the distinction this exists to keep.

    `reasoning_content` is the spelling vLLM uses; both are read because a
    local endpoint is whichever of the two the user happens to run.
    """
    for key in ("reasoning", "reasoning_content"):
        value = message.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


class OpenAICompatProvider(LLMProvider):
    """Calls any OpenAI-compatible chat-completions endpoint.

    `base_url` is the server root (e.g. http://localhost:11434/v1); the
    provider appends /chat/completions, or, when the server is Ollama, posts
    to /api/chat beside it (601). `api_key_env` is optional and only needed
    by endpoints that authenticate.
    """

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key_env: str | None = None,
        timeout: int = 600,
        session=None,
        classification=None,
    ):
        self.model = model
        # Tolerate a trailing slash in config rather than producing a URL
        # with a doubled one, which some servers 404 on.
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        #: The boundary class `_build_provider` gave this provider, said in an
        #: empty-reply re-send's warning (#510). None when built by hand: the
        #: wrapping `RecordingProvider`'s class is used then.
        self.classification = classification
        # Generous by default: a 14B on a consumer GPU can take minutes over
        # a long synthesis prompt, and the failure mode of a short timeout
        # is a run that dies most of the way through a document.
        self.timeout = timeout
        #: Whether the server behind `base_url` has been asked if it is Ollama;
        #: once per provider, which a command builds once (601).
        self._asked = False
        #: The Ollama server root, when it is one; None keeps `/v1`.
        self._root: str | None = None
        #: The model's context length, from Ollama's `/api/show`.
        self._context_length = 0
        #: The largest window sent so far. A window never shrinks: each change
        #: reloads the model, and a run whose calls straddle a step would pay
        #: that on every call (601, product's ruling).
        self._num_ctx = 0
        #: Whether `/api/show` lists the model as `thinking` (613).
        self._thinks = False

        self._headers = {"Content-Type": "application/json"}
        if api_key_env:
            api_key = os.environ.get(api_key_env)
            if not api_key:
                raise ProviderSetupError(
                    f"Environment variable {api_key_env} is not set. "
                    f"Either export it, or drop llm.api_key_env from your config "
                    f"if this endpoint needs no key (a local server usually does not)."
                )
            self._headers["Authorization"] = f"Bearer {api_key}"

        if session is not None:
            # Dependency injection point for tests, matching BedrockProvider
            # and VertexProvider, so the request/response handling below is
            # exercisable without a server running.
            self._session = session
            return
        import requests

        from .boundary import is_loopback

        self._session = requests.Session()
        # A loopback model is reached directly, never through a proxy the
        # environment names: requests sent it through HTTP_PROXY, the text in
        # cleartext (#69, measured). A hosted endpoint keeps the environment,
        # so corporate egress still works. trust_env=False also stops
        # REQUESTS_CA_BUNDLE and .netrc applying to this loopback session.
        self._session.trust_env = not is_loopback(self.base_url)

    def _ollama_root(self) -> str | None:
        """The Ollama server behind `base_url`, or None for any other (601).

        Asked once, on the first call: `GET <root>/api/version`, the root being
        `base_url` without its `/v1`, then `/api/show` for the model's context
        length. Only Ollama answers the first with a version. LM Studio,
        llama.cpp's server, vLLM and a hosted endpoint answer otherwise or not
        at all, and keep `/v1`; so does a `base_url` not ending in `/v1`,
        which is not asked, and an Ollama that gives no context length.
        The same `/api/show` says whether the model thinks (`capabilities`
        lists `thinking`), which `generate` gives room for (613).
        """
        import requests

        from . import escalation

        if self._asked:
            return self._root
        self._asked = True
        if not self.base_url.endswith("/v1"):
            return None
        root = self.base_url[: -len("/v1")]
        try:
            answer = self._session.get(
                f"{root}/api/version", headers=self._headers, timeout=escalation.time_left(10)
            )
            version = answer.json().get("version") if answer.status_code == 200 else None
            if not isinstance(version, str) or not version:
                return None
            shown = self._session.post(
                f"{root}/api/show",
                json={"model": self.model},
                headers=self._headers,
                timeout=escalation.time_left(30),
            )
            show = shown.json() if shown.status_code == 200 else None
            info = show.get("model_info") if show is not None else None
            length = info.get(f"{info.get('general.architecture')}.context_length")
            capabilities = show.get("capabilities")
        except (requests.exceptions.RequestException, ValueError, AttributeError, TypeError):
            # Anything but Ollama's own answers keeps `/v1`: no server, a body
            # that is not JSON, JSON of another shape, a session with no `get`.
            # A server that is not running fails there, as it always did, with
            # the message that says so.
            return None
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            return None
        self._context_length = length
        self._root = root
        self._thinks = isinstance(capabilities, list) and "thinking" in capabilities
        return root

    def _window(self, need: int) -> int:
        """The window for a request of `need` tokens: the smallest step that
        holds it (8192, doubling), the model's context length when the
        doubling passes it, and never smaller than one sent before."""
        fits = FIRST_NUM_CTX
        while fits < need:
            fits *= 2
        self._num_ctx = max(min(fits, self._context_length), self._num_ctx)
        return self._num_ctx

    def _too_long(self, tokens: int) -> PromptTooLong:
        return PromptTooLong(
            f"{self.model} cannot read this prompt whole: Ollama counted {tokens:,} tokens, "
            f"and the model's context length is {self._context_length:,}. Nothing was "
            f"answered or written. Send less, or choose a model with a longer context.",
            model=self.model,
        )

    def _chat(self, payload: dict, num_ctx: int) -> dict:
        """One native request at `num_ctx`: the reply, or `_Overflow`."""
        body = {
            "model": payload["model"],
            "messages": payload["messages"],
            "stream": False,
            "options": {
                "num_ctx": num_ctx,
                "num_predict": payload["max_tokens"],
                "temperature": payload["temperature"],
            },
            # Refuse a prompt larger than the window, with its exact count,
            # instead of keeping its last half (4,098 of 15,700 tokens at
            # 8192, measured)...
            "truncate": False,
            # ...and stop a reply that fills the window, instead of dropping
            # the prompt's start and writing on (it wrote records the prompt
            # never held, measured).
            "shift": False,
        }
        if "response_format" in payload:
            from ._anthropic_compat import _output_format

            # The schema itself, out of the envelope this project's schema
            # constants are written in.
            body["format"] = _output_format(payload["response_format"])["schema"]
        url = f"{self._root}/api/chat"
        response = self._request(url, body)
        if response.status_code == 400:
            match = _TOO_LONG.search(response.text or "")
            if match:
                raise _Overflow(int(match.group(1)))
        return self._checked(url, response)

    def _post_native(self, payload: dict) -> dict:
        """`payload` through Ollama's `/api/chat`, in the `/v1` reply shape.

        Sent in the smallest window that holds the prompt estimate plus
        `max_tokens`. Ollama's own count corrects the estimate, at most once:
        a prompt it refuses as larger than the window goes again in one that
        holds it and the reply, or is refused here when even the model's
        context length cannot; a reply that filled the window before
        `max_tokens` goes again in one that holds both. Never a third. A reply
        the window still stopped returns as a cut-off, `CONTEXT_WINDOW`.
        """
        from . import escalation
        from .spend import input_tokens_of

        budget = payload["max_tokens"]
        sent = 0

        def send(num_ctx: int) -> dict:
            nonlocal sent
            sent += 1
            try:
                return self._chat(payload, num_ctx)
            except _Overflow as over:
                if over.tokens >= self._context_length or sent > 1:
                    raise self._too_long(over.tokens) from None
                return send(self._window(over.tokens + budget))

        texts = [message.get("content") or "" for message in payload["messages"]]
        num_ctx = self._window(input_tokens_of(*texts) + budget)
        data = send(num_ctx)
        num_ctx = self._num_ctx

        def window_stopped(reply: dict) -> bool:
            read, written = reply.get("prompt_eval_count"), reply.get("eval_count")
            return (
                reply.get("done_reason") == "length"
                and isinstance(read, int)
                and isinstance(written, int)
                and read + written >= num_ctx
                and written < budget
            )

        if (
            window_stopped(data)
            and sent == 1
            and num_ctx < self._context_length
            and escalation.may_resend()
        ):
            num_ctx = self._window(data["prompt_eval_count"] + budget)
            data = send(num_ctx)
        finish = CONTEXT_WINDOW if window_stopped(data) else data.get("done_reason")
        return _as_v1(data, finish)

    def _post(self, payload: dict) -> dict:
        if self._ollama_root() is not None:
            return self._post_native(payload)
        url = f"{self.base_url}/chat/completions"
        return self._checked(url, self._request(url, payload))

    def _request(self, url: str, body: dict):
        """POST `body` to `url`; a connection failure said as one."""
        import requests

        from . import escalation

        began = time.monotonic()
        try:
            response = self._session.post(
                url, json=body, headers=self._headers, timeout=escalation.time_left(self.timeout)
            )
        except requests.exceptions.RequestException as exc:
            # A limit reached isn't a server that is down: the caller goes on without
            # the reply, and a cascade asks its next hop (800).
            if isinstance(exc, requests.exceptions.Timeout) and escalation.limited():
                raise RequestAbandoned(self.model, [round(time.monotonic() - began, 1)]) from None
            # Nothing answered at the address: one line, not a traceback (710).
            refused = unreachable(
                url,
                exc,
                model=self.model,
                advice=(
                    "Start the server, or point `llm.base_url` in config/config.yaml at one "
                    "that is running. For Ollama, `ollama serve`; check with `ollama ps`."
                ),
            )
            if refused is not None:
                raise refused from exc
            # The word "connection" is load-bearing: evals/runner.py grades a
            # matching message as infrastructure rather than as a failed
            # case, so a server that is simply not running does not get
            # reported as the prompt getting the answer wrong.
            raise RuntimeError(
                f"Connection to {url} failed: {exc}. Is the server running? "
                f"For Ollama, `ollama serve`; check with `ollama ps`."
            ) from exc
        return response

    def _checked(self, url: str, response) -> dict:
        """The reply's JSON, or the server's refusal as the error it is."""
        if response.status_code in REJECTED_AS_WRITTEN:
            # The server understood the request and refused it as written — a
            # budget above the model's cap, an unknown model, an oversized
            # body. That is a rejection the user has to act on, and
            # `llm/effort.py` names the call and the budget on it.
            raise ProviderRejected(
                response.text[:400] or f"{url} returned HTTP {response.status_code}",
                status=response.status_code,
                model=self.model,
            )
        if response.status_code != 200:
            # Everything else is not about the request as written: a 429 or
            # 408 clears by waiting, a 401 or 403 is the key, a 5xx is the
            # server. Budget advice on any of those would send the user to
            # change the wrong thing, so they stay the plain error they were.
            raise ProviderHttpError(
                f"{url} returned HTTP {response.status_code}: {response.text[:400]}",
                status=response.status_code,
                url=url,
                reason=str(getattr(response, "reason", "") or ""),
            )
        return response.json()

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.2,
        _response_format: dict | None = None,
    ) -> LLMResponse:
        # Room to think on top of the caller's budget, on each attempt, for a
        # model Ollama says thinks (613). Added here rather than in the native
        # transport, so the re-send's warning and the ledger's escalation name
        # the budgets that were sent.
        allowance = THINKING_ALLOWANCE if self._ollama_root() is not None and self._thinks else 0
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max_tokens + allowance,
            "temperature": temperature,
        }
        if _response_format is not None:
            # Private, and not on the LLMProvider interface: callers ask for
            # a schema through `generate_json`, which is also the method
            # that checks the reply actually parsed.
            payload["response_format"] = _response_format

        def _attempt(data: dict) -> Attempt:
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            text, stripped = answer_and_stripped(message.get("content", ""))
            stripped += len(_separated_reasoning(message))
            usage = data.get("usage") or {}
            # This API reports no cost, so none is carried.
            return Attempt(
                text=text,
                cut=choice.get("finish_reason") == "length",
                stop_reason=choice.get("finish_reason"),
                reply=(data, stripped),
                request_id=data.get("id"),
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            )

        # A reasoning model spends `max_tokens` thinking before it writes
        # anything, so a tight budget can return a stop-on-length reply whose
        # every token was preamble: sent again with room to speak (`resend`).
        answer, resent_at = resend_if_cut(
            _attempt(self._post(payload)),
            lambda budget: _attempt(self._post({**payload, "max_tokens": budget})),
            model=self.model,
            max_tokens=max_tokens,
            allowance=allowance,
            classification=self.classification,
        )
        text = answer.text
        data, stripped = answer.reply
        choice = (data.get("choices") or [{}])[0]

        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            model=data.get("model") or self.model,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            # `finish_reason` was read above only to retry an empty reply,
            # then dropped — so a non-empty reply Ollama or vLLM cut off at
            # `max_tokens` reached the caller with no stop reason, and
            # `LLMResponse.truncated` was False on exactly the local setup
            # the docs recommend for licensed content. It travels now, as it
            # does from every other provider.
            stop_reason=choice.get("finish_reason"),
            # What the server says it billed for thinking and did not put in
            # the answer. Reported by servers that separate reasoning; left
            # None by those that do not, so "not reported" stays apart from
            # "reported as none".
            hidden_output_tokens=(usage.get("completion_tokens_details") or {}).get(
                "reasoning_tokens"
            ),
            stripped_reasoning_chars=stripped,
            # The server's id, where it sends one: kept on the exhaustion
            # path since #343, and dropped here until #426, so every local
            # row we measured had none.
            request_id=data.get("id"),
            resent_at=resent_at,
            # The server root this provider posts to, from config (#328), or
            # Ollama's `/api/chat` when the request went there (601).
            endpoint=recordable_endpoint(f"{self._root}/api/chat" if self._root else self.base_url),
            # Cached tokens included (601, measured on Ollama): `/v1` counted
            # 4,098 with 4,097 of them cached, and `/api/chat` all 15,700 of a
            # prompt it had cached.
            prompt_tokens_read=usage.get("prompt_tokens"),
        )

    def supports_schema(self) -> bool:
        """Whether a schema-constrained reply will actually be constrained.

        True because a live call proved it, not because the endpoint says
        so: `qwen3:14b` through Ollama's OpenAI-compatible endpoint
        returned JSON matching a two-field schema on the first attempt.
        That is the same standard `litellm_provider` holds — its own
        docstring notes a capability table that was already wrong about
        `temperature` on claude-sonnet-5 — and it is why `generate_json`
        verifies the parse rather than trusting this flag.

        The honest scope: True says *this provider sends the constraint and
        checks the answer*, not that every server behind `base_url` honors
        it. An endpoint that ignores `response_format` answers with prose
        and a 200, and `generate_json` raises `SchemaReplyError` on it
        rather than returning unconstrained text as though it were
        constrained.
        """
        return True

    def generate_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """A reply constrained to `schema`, parsed and checked.

        The reason this exists is containment rather than convenience: a
        schema-constrained call is what the crosswalk and edit paths need,
        and until the local provider had one, those paths could only run
        through a vendor. This is the only route on which a licensed
        catalog's text never leaves the machine.

        The constraint is asked for and the result is still verified.
        `llama.cpp` grammars and Ollama's structured outputs both hold a
        model to a shape, but an endpoint that ignores `response_format`
        answers with prose and a 200 — so the parse below is what turns a
        server's silence about a capability into an error the caller can
        act on.

        A reply that stopped at its budget is returned as it is, not parsed:
        its JSON is cut, and raising here kept `effort._complete` from ever
        seeing a response to re-send once at a larger budget (659). Only a
        reply that finished and still is not JSON raises.
        """
        import json

        response = self.generate(
            system=system,
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            _response_format=schema,
        )
        if response.truncated:
            return response
        try:
            json.loads(response.text)
        except (TypeError, ValueError) as exc:
            raise SchemaReplyError(
                f"{self.model} was asked for JSON matching a schema and returned "
                f"something else: {response.text[:160]!r}",
                text=response.text,
                response=response,
            ) from exc
        return response

    def why_no_ceiling(self) -> str | None:
        """What `effort` says when `max_output_tokens` answered None without asking
        the map, whose figure for a model of this name may exist. None when it did
        ask, and "no published maximum" is then true."""
        from .boundary import is_loopback

        return "a server on this machine isn't looked up" if is_loopback(self.base_url) else None

    def max_output_tokens(self) -> int | None:
        """The model's published output ceiling, or None if none is published.

        `effort` re-sends a cut answer to it (801). Not on `LLMProvider`, for the
        reason `LiteLLMProvider` gives. A server on this machine is never looked up,
        whatever its model is called, the rule `llm/ceiling.py` holds for `ollama/`:
        `num_ctx` is what binds there.
        """
        from .boundary import is_loopback

        if is_loopback(self.base_url):
            return None
        return ceiling.published_output_ceiling(self.model)
