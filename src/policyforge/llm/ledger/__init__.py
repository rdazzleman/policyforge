"""What was sent to which model, when, and at what cost.

Nothing persisted this. `LLMResponse` carries a model string and sometimes a
price, `_Metered` in `scripts/eval_zardoz.py` totals a sweep, and both end
with the process. So two questions that a compliance tool of all things
should be able to answer had no answer at all: *which documents did this
model touch*, and *did licensed content ever leave the boundary*.

The second is why this is a control rather than a log. `llm/boundary/`
refuses a pairing before the call; this records the call that was allowed.
A rule with no record of its operation is a rule nobody can evidence, which
is the exact criticism this project's own generated Standards make of an
organization that has a policy and no logs.

**It records metadata and never content.** Provider, provider class, model,
subject, content class, token counts, cost, and a SHA-256 prefix of the
prompt. Not the prompt, not the reply. A ledger that quoted what it saw
would take a licensed HITRUST export that correctly went to a local model
and copy it into a file under `output/` — recreating, in the audit trail,
precisely the leak the audit trail exists to disprove. The prompt hash is
enough to say "the same prompt" or "a different prompt" without holding
either.

**A subject is a scope, not an argument.** `LLMProvider.generate()` takes a
system prompt, a user prompt and a budget; it has never been told which
document it is working on and giving it that would mean changing every
provider. So the caller names the subject around the work:

    with ledger.about("standard/authenticator-mgmt", site="generate") as scope:
        document = generate_standard(...)
    record_version(..., metadata=scope.provenance())

Every call made inside that block is attributed to the subject, however deep
in the stack it happens. Calls outside one are recorded with no subject
rather than guessed at — an unattributed entry is a true statement about a
run, and an invented one is not.

**Failing to write is failing.** A ledger that swallowed its own write
errors would report a clean history of a run it did not observe, and the
day that matters is the day somebody is relying on it. Configuration can
turn the ledger off, which is a decision somebody made and can be seen in a
file; a silent drop is neither.
"""

from __future__ import annotations

import contextvars
import dataclasses
import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .. import escalation
from ..base import COST_BOUND, COST_ESTIMATE, COST_PROVIDER
from ..boundary import LOCAL, ProviderClassification
from ..spend import Meter

#: Under `output/`, which is gitignored, because this names every document
#: an organization has drafted and how much each cost.
DEFAULT_LEDGER_PATH = Path("output/.model-log/calls.jsonl")

#: The `error` a row carries when every attempt at the request timed out (#465).
ABANDONED_ERROR = "RequestAbandoned"

#: Where a schema reply the engine refused is kept (1007; product's ruling,
#: 1007/15595). The ledger holds no content, so the reply is not in its row:
#: it is a file under `output/`, which is gitignored, and outside the ledger's
#: own directory, so a copy of `.model-log/` carries none of it. A licensed
#: reply is kept too. It stays on this machine, as the drafts made from the
#: same content do.
REFUSED_REPLIES_DIR = Path("output/refused-replies")

#: How much of a refused reply is kept: enough to read why it was refused.
REFUSED_REPLY_CHARS = 20_000


@dataclass(frozen=True)
class CallRecord:
    """One request to one model."""

    timestamp: str
    provider: str
    provider_class: str
    model: str
    #: What the call was about — a document slug, a control id — or None
    #: when it happened outside any `about()` scope.
    subject: str | None
    #: Which command or code path made it: "generate", "ssp", "zardoz.answer".
    site: str | None
    #: The content class of the subject, when the caller knew it. Recorded
    #: here so the boundary question can be answered from this file alone
    #: rather than by re-deriving it from paths that have since moved.
    content_class: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    #: Where this row's cost came from (#87): `COST_PROVIDER` when the vendor
    #: reported what it billed, `COST_ESTIMATE` when it was priced from the
    #: model map's rates, `COST_BOUND` when the provider didn't count the call
    #: and the figure is the meter's worst case (942; the token fields it
    #: didn't count stay None). It describes `cost_usd`, or `last_cost_usd` when that
    #: is the row's known part. None when the row has no cost, and on every
    #: row written before #87, which reads as "source not recorded", never
    #: as billed.
    cost_source: str | None = None
    #: The table an estimated or bound `cost_usd` was priced from, as a user can
    #: check it (942): `litellm_map.basis`, the override table's source and date
    #: or LiteLLM's bundled map and its version, and on a bound what the meter
    #: put in for what wasn't counted (`output at max_tokens`). The figure is
    #: what the spend meter counted for the call, every attempt on the row in
    #: it, so a run's rows sum to its meter. A part the provider priced (a
    #: cascade's billed primary, #378) is inside that figure, and the basis ends
    #: by saying so (product, 13369). None on a billed row, a row with no
    #: cost, and every row written before 942 (`priced_on_reading` prices those
    #: for a reader).
    price_basis: str | None = None
    #: First 16 hex characters of SHA-256 over system + prompt. Enough to
    #: tell two prompts apart; not enough to reconstruct either.
    prompt_sha: str = ""
    #: Set when the call raised. It reached the vendor and was billed even
    #: though nothing came back, and a ledger that omitted those would
    #: undercount both the spend and the exposure.
    error: str | None = None
    #: How many texts one embedding or rerank batch carried; None for a
    #: model call. Those channels send a batch rather than a prompt, and the
    #: count is what says how much of the corpus a request exposed.
    items: int | None = None
    #: Why the model stopped, when the provider says. `max_tokens` is the
    #: one worth keeping: the document that call produced is short and looks
    #: finished, and nothing downstream can tell afterwards.
    stop_reason: str | None = None
    #: Input tokens served from the prompt cache. Zero and None differ —
    #: zero is a call that could have hit the cache and did not, which is
    #: what a silently-too-short cacheable prefix looks like from here.
    cached_input_tokens: int | None = None
    #: Output tokens the operator paid for and cannot read — a model's own
    #: reasoning, where the provider reports it. None where the provider
    #: does not report it at all (see `LLMResponse.hidden_output_tokens` for
    #: which do), so a reader can tell "none happened" from "cannot say". Without this
    #: a reasoning call records a fraction of what it cost, silently, by a
    #: ratio that varies per call.
    hidden_output_tokens: int | None = None
    #: Characters of inline reasoning removed before the reply was
    #: recorded. None where the provider does not strip; zero where it
    #: stripped nothing. Pairs with `hidden_output_tokens`: one is what the
    #: vendor billed and withheld, the other is what it sent and we cut.
    stripped_reasoning_chars: int | None = None
    #: The provider's own id for the request. Free on the response, the
    #: first thing a vendor asks for, and unrecoverable afterwards.
    request_id: str | None = None
    #: Where the call was sent (#328): the base URL the provider resolved,
    #: base-URL overrides such as ANTHROPIC_BASE_URL included, as scheme,
    #: host, port and path. Userinfo, the query, the fragment and path
    #: parameters are dropped; the rest of the path is kept as given, so a
    #: key carried as a path segment would be recorded (`recordable_endpoint`).
    #: None where the provider can't say (LiteLLM with no `api_base`, a
    #: fake client), on a call that raised before a reply, on an embedding
    #: or rerank batch, and on every row written before #328.
    endpoint: str | None = None
    #: Every bigger-budget re-send inside this call, with the billed attempt
    #: before it: its request id, cost and output tokens (#361). The row's
    #: tokens and request id are the LAST attempt's; this is where the
    #: earlier, billed ones are kept, on a failed call as on a good one (#343).
    #: Their `first_cost_usd` is already in the row's cost: never an addend
    #: to it, error rows included (#372, #343).
    escalations: tuple = ()
    #: The last attempt's own known cost, kept on a row whose `cost_usd` is
    #: None because another attempt's cost is unknown (#382), and on a row
    #: whose `cost_usd` is the meter's figure with this attempt inside it
    #: (942), where `cost_split` reads it as its own source within that
    #: figure, never added to it. With `escalations`' known `first_cost_usd`,
    #: every figure a provider gave has one place. None on any other row with
    #: a known total.
    last_cost_usd: float | None = None
    #: Where `last_cost_usd` came from, on a row whose `cost_usd` is the
    #: meter's figure (942): `cost_source` is that figure's. None elsewhere,
    #: where `cost_source` says it.
    last_cost_source: str | None = None
    #: Seconds each abandoned attempt ran before a timeout gave up on it, in
    #: order (#465). The engine sent each; the vendor may have billed it for
    #: what it generated, and no response came back to say what. A row with any
    #: has `cost_usd` None and, when the call was answered, that request's own
    #: cost in `last_cost_usd`; each attempt is one request of unknown cost in
    #: `cost_split`. Empty on every row written before #465 and on a call
    #: nothing timed out in.
    abandoned_attempts: tuple = ()
    #: The organization's declared data agreement (provider, model,
    #: reference), when THIS call sent licensed content to a provider outside
    #: the licensed ceiling on the strength of it (#11). None on every other
    #: row, so an auditor can list which licensed calls left the machine and
    #: on what stated basis from this file alone.
    licensed_agreement: dict | None = None
    #: Why the scope's content reads as its class, when the caller said (#888): for a
    #: file nothing can classify, its path and that it is treated as licensed
    #: (`boundary.cause_of`). None when the caller gave no reason, and on every row
    #: written before.
    content_reason: str | None = None
    #: The run this row was written in (630): `POLICYFORGE_RUN_ID` when the
    #: process had it set, stamped by `append`, so every row a process writes
    #: carries it, stops and embedding batches included. Zardoz Console sets
    #: it per job, and `model-log --run` reads one job's calls rather than a
    #: time window's. None when it was unset, and on every row written before.
    run_id: str | None = None
    #: The `about` block this row was written in (941): every attempt and repair
    #: of one piece of work carries the same id, so a step is one block's rows,
    #: however many of them finished. None outside a block, and on every row
    #: written before.
    scope_id: str | None = None
    #: The file a refused schema reply was kept in (1007), its path and none of
    #: its text: `keep_refused_reply`. None on every other row, and on every
    #: row written before.
    refused_reply: str | None = None
    #: What refused the reply (1013): `provider` when its provider refused it as
    #: not the schema's JSON, or the dotted name of the caller's check that
    #: refused a reply that was JSON for its shape. Set on a refusal even when the
    #: copy couldn't be kept, so `refused_reply` None there says the copy failed.
    #: None on every other row, and on every row written before.
    refused_by: str | None = None

    def as_json(self) -> str:
        return json.dumps(dataclasses.asdict(self))


def prompt_digest(system: str, prompt: str) -> str:
    """A short, stable fingerprint of what was sent.

    Includes both halves and a separator, so moving text from the system
    prompt into the user prompt changes the digest — which it should, since
    for several of the models measured here that change moves the score.
    """
    payload = f"{system}\x00{prompt}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


# ---- the subject scope ----------------------------------------------------


@dataclass
class Scope:
    """A named piece of work, and the calls made inside it."""

    subject: str
    site: str | None = None
    content_class: str | None = None
    records: list[CallRecord] = field(default_factory=list)
    #: What set `content_class`, in words a refusal can show: the passage, the
    #: target file, the synthesis (#327). "" when the scope was opened with a
    #: class and no reason.
    content_reason: str = ""
    #: This block's own id, copied onto each of its rows as `scope_id` (941).
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def models(self) -> list[str]:
        """Every model that actually answered, in first-seen order.

        A list rather than a string because a cascade can answer one
        document with two different models, and "which model wrote this"
        then has two correct answers. Reporting only the configured one
        would name a model that may not have written a word of it.
        """
        seen: list[str] = []
        for record in self.records:
            if record.model and record.model not in seen:
                seen.append(record.model)
        return seen

    @property
    def cost_usd(self) -> float | None:
        """Total spend, or None unless every call is priced (#379, 80's ruling).

        None and 0.0 are different answers: a local model is genuinely free,
        and a provider that does not price its calls is unknown. Until #379
        this summed the priced calls whenever any was priced, so one call of
        unknown cost left the rest standing as the whole bill. None too with a
        bound in scope: the meter's worst case is never a price (942).
        """
        split = cost_split(self.records)
        return split.known if self.records and not split.unpriced and not split.bound else None

    @property
    def cost_known_usd(self) -> float:
        return cost_parts(self.records)[0]

    @property
    def calls_unpriced(self) -> int:
        return cost_parts(self.records)[1]

    def provenance(self) -> dict:
        """The stamp to record alongside a generated document.

        Small on purpose — this goes into every version-history entry, and
        the ledger holds the detail. What it has to answer is the question
        that gets asked after a model is found to systematically weaken
        cited requirements: which documents did it touch.
        """
        stamp: dict = {
            "models": self.models,
            "calls": len(self.records),
            "prompt_shas": sorted({r.prompt_sha for r in self.records if r.prompt_sha}),
        }
        if self.records:
            stamp["provider"] = self.records[0].provider
            stamp["provider_class"] = self.records[0].provider_class
        # 80's ruling on #379: `cost_usd` only when every call is priced;
        # the known part and the count of unpriced calls always, so a stamp
        # never presents the known part as the whole. A stamp written before
        # #379 has neither key: a missing `calls_unpriced` is "not recorded".
        if self.records:
            known, unpriced = cost_parts(self.records)
            split = cost_split(self.records)
            # None with an unpriced call or a bound in scope (`cost_usd`).
            if self.cost_usd is not None:
                stamp["cost_usd"] = round(self.cost_usd, 6)
            stamp["cost_known_usd"] = round(known, 6)
            stamp["calls_unpriced"] = unpriced
            # #87: the part of that cost LiteLLM estimated from its model map
            # because the vendor didn't report one. Written on every stamp
            # since #87, 0.0 included, so a stamp WITHOUT the key is one
            # written before the difference was kept (not recorded), never
            # one that was all billed. A part whose source a row didn't
            # record is its own key, not counted as either.
            stamp["cost_estimated_usd"] = round(split.estimated, 6)
            # The part of `cost_known_usd` that is the meter's worst case for
            # calls the provider didn't count (942); absent when there is none.
            if split.bound:
                stamp["cost_bound_usd"] = round(split.bound, 6)
            if split.unrecorded:
                stamp["cost_unrecorded_source_usd"] = round(split.unrecorded, 6)
        # 555: what was cut from each call's reply as reasoning, in call order,
        # so whether a block was cut is answerable after the run. Written when
        # any call's provider strips; None for a call whose provider doesn't,
        # so a stamp without the key had no such call, or predates 555.
        stripped = [r.stripped_reasoning_chars for r in self.records]
        if any(n is not None for n in stripped):
            stamp["stripped_reasoning_chars"] = stripped
        if self.content_class:
            stamp["content_class"] = self.content_class
        return stamp


#: The scope in force, if any. A ContextVar rather than a module global so
#: that a threaded or async caller does not attribute one document's calls
#: to another's — the failure that would make the record worse than nothing.
_scope: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("policyforge_scope")
_scope.set(None)


@contextmanager
def about(
    subject: str,
    *,
    site: str | None = None,
    content_class: str | None = None,
    content_reason: str = "",
):
    """Attribute every model call made inside this block to `subject`.

    Nests: an inner scope takes over and the outer one resumes afterwards,
    so a command that drafts three documents can name each of them without
    the third inheriting the first's subject.
    """
    scope = Scope(
        subject=subject, site=site, content_class=content_class, content_reason=content_reason
    )
    token = _scope.set(scope)
    # Escalations are scoped with it (#372): one announced by a call that
    # recorded no row is dropped here, not taken by an unrelated later row.
    pending = escalation.begin()
    try:
        yield scope
    finally:
        escalation.end(pending)
        _scope.reset(token)


def current_scope() -> Scope | None:
    return _scope.get(None)


#: The provider classification in force for the current call (#510).
_current_classification: contextvars.ContextVar[ProviderClassification | str | None] = (
    contextvars.ContextVar("policyforge_current_classification", default=None)
)


#: The recorded call in force and its prompt's estimated tokens, for a provider's
#: re-send to ask the ceiling (`admit_resend`), since only the wrapper holds the meter.
_recorded_call: contextvars.ContextVar[tuple[RecordingProvider, int] | None] = (
    contextvars.ContextVar("policyforge_recorded_call", default=None)
)


def admit_resend(
    *,
    provider=None,
    prompt_tokens: int = 0,
    reason: str | None = None,
    whole_call_cost: float | None = None,
    prompt_tokens_read: int | None = None,
    **announced,
):
    """Ask the run's ceiling, then say the re-send is going: the one way any
    re-send is let go (783, product's ruling). `announced` is what
    `escalation.announce` takes.

    No request leaves whose worst case, its prompt and its whole `max_tokens`
    at the model's price, added to what is spent, passes the ceiling. Every site
    calls this before it sends: a provider inside a recorded call is found from
    `_recorded_call`, and `effort`, which re-sends between two recorded calls,
    passes its `provider` and `prompt_tokens`. A provider nothing wraps has no
    meter to ask. `reason` is why a reply broke off, for that path's refusal.
    `whole_call_cost` is the figure a refused attempt's row carries where the
    provider reported one for every attempt in the call. `prompt_tokens_read` is
    the whole prompt as the reply counted it, cached tokens included, where the
    attempt before has its own row and so isn't in `announced`."""
    in_call = _recorded_call.get()
    if in_call is not None:
        recorder, prompt_tokens = in_call
    else:
        recorder = provider if isinstance(provider, RecordingProvider) else None
    if recorder is not None:
        recorder._refuse_resend_past_ceiling(
            prompt_tokens, reason, whole_call_cost, announced, prompt_tokens_read
        )
    # The prompt the ceiling just priced, for a line no reply counted (quality's 804/11549).
    return escalation.announce(**announced, prompt_estimate=prompt_tokens or None)


def current_classification() -> ProviderClassification | str | None:
    """The provider classification in force for the current call, if any."""
    return _current_classification.get(None)


@contextmanager
def carrying(content_class: str | None, reason: str = ""):
    """For the calls inside, raise the current scope's class to the most
    guarded of its own and `content_class`; put it back afterwards (#327).

    One scope can make calls that send different things. A Zardoz turn
    rewrites a follow-up from the earlier exchange, routes the question, and
    answers from passages, all under one scope. A call's class is the most
    guarded of everything THAT call sends (80's ruling on 327), so the class
    is raised around the call, not for the whole turn. `reason` says what
    raised it, and a refusal shows it. Unknown or empty classes raise
    nothing. With no scope open, one is opened for the block.
    """
    from ..boundary import CONTENT_CLASSES

    klass = str(content_class or "").strip().lower()
    scope = current_scope()
    if scope is None:
        with about("unscoped", content_class=klass or None) as opened:
            opened.content_reason = reason if klass else ""
            yield opened
        return
    before = (scope.content_class, scope.content_reason)
    rank = CONTENT_CLASSES.index
    current = scope.content_class if scope.content_class in CONTENT_CLASSES else None
    if klass in CONTENT_CLASSES and (current is None or rank(klass) > rank(current)):
        scope.content_class, scope.content_reason = klass, reason
    try:
        yield scope
    finally:
        scope.content_class, scope.content_reason = before


def scope_content():
    """The class of what the current call sends, and what said so (#327).

    The scope's class when a caller named one, otherwise the organization's
    own material: what a policy corpus is, and what `classify_path` calls
    anything that isn't a declared catalog. The one reading for every
    channel: the model wrapper below and the embed/rerank `Channel`. An
    unknown class is an error naming it, never a guess.
    """
    from ..boundary import CONTENT_CLASSES, ORG_INTERNAL, ContentClassification

    scope = current_scope()
    if scope is not None and scope.content_class:
        if scope.content_class not in CONTENT_CLASSES:
            raise ValueError(
                f"The ledger scope for {scope.subject!r} names content class "
                f"{scope.content_class!r}; known: {', '.join(CONTENT_CLASSES)}."
            )
        return ContentClassification(
            scope.content_class,
            scope.content_reason or f"the scope for {scope.subject!r} says so",
        )
    return ContentClassification(ORG_INTERNAL, "the organization's own documents")


# ---- what a set of calls cost (#379) ----------------------------------------


@dataclass(frozen=True)
class CostSplit:
    """A set of rows' known cost, by where it came from, and what's unknown (#87).

    `billed` is what vendors reported, `estimated` what was priced from the
    model map's rates, `bound` the meter's worst case for calls the provider
    didn't count (942), `unrecorded` the known cost of rows written before the
    difference was kept. `unpriced` counts billed requests of unknown cost,
    as `cost_parts` always has. `sources` is each known cost's own source, a
    0.0's included, which the sums can't say: an estimate of $0 is still an
    estimate, and a vendor's own 0.0 is still a bill.
    """

    billed: float = 0.0
    estimated: float = 0.0
    unrecorded: float = 0.0
    unpriced: int = 0
    sources: frozenset = frozenset()
    bound: float = 0.0

    @property
    def known(self) -> float:
        return self.billed + self.estimated + self.bound + self.unrecorded

    def add(self, cost: float, source: str | None) -> CostSplit:
        sources = self.sources | {source}
        if source == COST_PROVIDER:
            return dataclasses.replace(self, billed=self.billed + cost, sources=sources)
        if source == COST_ESTIMATE:
            return dataclasses.replace(self, estimated=self.estimated + cost, sources=sources)
        if source == COST_BOUND:
            return dataclasses.replace(self, bound=self.bound + cost, sources=sources)
        return dataclasses.replace(self, unrecorded=self.unrecorded + cost, sources=sources)


def describe_cost(split: CostSplit) -> str:
    """The known cost, said as what it is (#87, 80's ruling).

    A bare `$X` only when every dollar of it was reported by a vendor.
    Otherwise each part is named: an estimate is never said as billed, a
    total that mixes them shows both parts, a bound is said as one (942), and
    a row written before #87 (no source kept) is never counted as billed.
    """
    if not split.estimated and not split.bound and not split.unrecorded:
        return f"${split.billed:.4f}"
    parts = []
    if split.billed:
        parts.append(f"${split.billed:.4f} billed")
    if split.estimated:
        parts.append(f"${split.estimated:.4f} estimated")
    if split.bound:
        parts.append(f"${split.bound:.4f} at most (bound)")
    if split.unrecorded:
        parts.append(f"${split.unrecorded:.4f} of unrecorded source")
    return " + ".join(parts)


def _then(split: CostSplit, suffix: str) -> str:
    """`describe_cost`, followed by more, bracketed when it has parts."""
    said = describe_cost(split)
    return f"({said}){suffix}" if " + " in said else f"{said}{suffix}"


def cost_split(records) -> CostSplit:
    """`cost_parts`, with the known part split by source (#87). The same
    walk over the same figures: `cost_parts` is this, summed."""
    row_ids = {r.request_id for r in records if r.request_id}
    split = CostSplit()
    for record in records:
        # A local model is free, whatever its endpoint stamped on the 0.0.
        if record.provider_class == LOCAL and not record.cost_usd:
            continue
        if record.cost_usd is not None:
            # A provider's own bill inside the meter's figure stays billed (942):
            # the rest is the row's source, and the row's sum is unchanged.
            rest = record.cost_usd
            for usd, source in _billed_inside(record, row_ids):
                part = min(usd, rest)
                split, rest = split.add(part, source), rest - part
            split = split.add(rest, record.cost_source)
            continue
        # Each abandoned attempt is a request that may have been billed, with
        # no figure (#465): the answered request's own cost is below.
        split = dataclasses.replace(split, unpriced=split.unpriced + len(record.abandoned_attempts))
        if record.last_cost_usd is not None:
            split = split.add(record.last_cost_usd, record.cost_source)
        elif record.error != ABANDONED_ERROR:
            # (A call every attempt of which timed out has no answered
            # request of its own: its attempts are all it has.)
            split = dataclasses.replace(split, unpriced=split.unpriced + 1)
        for step in record.escalations:
            if step.get("first_request_id") in row_ids or step.get("first_local"):
                continue
            if step.get("first_cost_usd") is None:
                split = dataclasses.replace(split, unpriced=split.unpriced + 1)
            else:
                split = split.add(step["first_cost_usd"], step.get("first_cost_source"))
    return split


def _billed_inside(record: CallRecord, row_ids) -> list[tuple[float, str]]:
    """The parts of an estimated or bound `cost_usd` a provider billed: the last
    attempt's and each escalation's first attempt that is not a row of its own."""
    if record.cost_source not in (COST_ESTIMATE, COST_BOUND):
        return []
    parts = []
    if record.last_cost_usd is not None and record.last_cost_source == COST_PROVIDER:
        parts.append((record.last_cost_usd, COST_PROVIDER))
    for step in record.escalations:
        if step.get("first_request_id") in row_ids or step.get("first_local"):
            continue
        first = step.get("first_cost_usd")
        if first is not None and step.get("first_cost_source") == COST_PROVIDER:
            parts.append((first, COST_PROVIDER))
    return parts


def cost_parts(records) -> tuple[float, int]:
    """(the known cost in USD, how many billed requests' cost is unknown).

    **The one rule** for the provenance stamp, `Totals` and `run_summary`
    (80's ruling on #379): a total is a total only when the second part is
    0. A local model's call counts as priced at 0.0 by its boundary class,
    since it is free although its endpoint reports no price. Never add the
    known part up as the whole: that was #378's defect one level above the
    row: 6 of 27 session ledgers on 2026-09-26 mixed them, counting a local
    call as free (b5 on #379; 9b corrected a first count of 7).

    **A row whose total is unknown still has known parts** (#382): its last
    attempt's `last_cost_usd`, and each escalation's `first_cost_usd`. Both
    count here, and each unknown one counts as one request of unknown cost.
    An escalation whose billed first attempt is a row of its own in
    `records` (`effort`'s 2x path) is counted there and not again, so this
    reads the whole set at once, never one row at a time.
    """
    # One walk for both (#87): a row's cost has every attempt's inside it
    # (#343), so it is never added to again; see `cost_split`.
    split = cost_split(records)
    return split.known, split.unpriced


#: How `priced_on_reading` says where its figure came from, before the table.
PRICED_ON_READING = "priced on reading, from the row's tokens"


def priced_on_reading(records) -> list[CallRecord]:
    """`records`, with each row written before 942 that has no cost priced as the
    spend meter prices one (942): its tokens at the model map's rates, and each
    escalation's first attempt that is not a row of its own at that attempt's
    tokens. Said as an estimate, its `price_basis` beginning `PRICED_ON_READING`.

    A row stays as it is when anything on it can't be priced: a model the map
    doesn't know, a missing token count, an abandoned attempt (#465), an
    escalation whose first attempt has no tokens. Then its known part and
    unknown count read as before.

    Below the meter's figure by what the row never kept: a cache write's tokens
    (in the provider's `prompt_tokens_read`, not on the row) are priced at
    nothing here and at the write rate by the meter. On 933's first build that
    is $84.78 against the meter's $84.80. `predating_cache_writes` counts these
    rows, for a reader to say its total is a lower bound.
    """
    from .. import spend

    row_ids = {r.request_id for r in records if r.request_id}
    priced = []
    for record in records:
        priced.append(_priced_row(record, row_ids, spend) or record)
    return priced


def predating_cache_writes(records) -> int:
    """How many of `records` `priced_on_reading` priced: rows written before the
    row kept the meter's figure, whose cache writes nothing recorded, so a total
    over them is a lower bound (product on 942)."""
    return sum(1 for r in records if (r.price_basis or "").startswith(PRICED_ON_READING))


def _priced_row(record: CallRecord, row_ids, spend) -> CallRecord | None:
    """`priced_on_reading` for one row, or None to leave it as it is."""
    if record.cost_usd is not None or record.last_cost_usd is not None:
        return None
    if record.provider_class == LOCAL or record.abandoned_attempts:
        return None
    if record.error == ABANDONED_ERROR or None in (record.input_tokens, record.output_tokens):
        return None
    rates = spend.rates_for(record.model, record.provider_class)
    usd = spend.cost_of_response(
        rates=rates,
        output_tokens=record.output_tokens,
        prompt_tokens=0,
        max_tokens=None,
        replied=True,
        **spend.prompt_parts(record),
    )
    if usd is None or rates.free:
        return None
    for step in record.escalations:
        if step.get("first_request_id") in row_ids or step.get("first_local"):
            continue
        if step.get("first_cost_usd") is not None:
            usd += step["first_cost_usd"]
            continue
        first_out = step.get("first_output_tokens")
        first_in = step.get("input_tokens")
        if first_out is None or first_in is None:
            return None
        first = spend.cost_of_response(
            rates=spend.rates_for(step.get("first_model") or record.model, record.provider_class),
            input_tokens=first_in,
            output_tokens=first_out,
            prompt_tokens=0,
            max_tokens=None,
            replied=True,
        )
        if first is None:
            return None
        usd += first
    return dataclasses.replace(
        record,
        cost_usd=usd,
        cost_source=COST_ESTIMATE,
        price_basis=f"{PRICED_ON_READING}; {rates.source}",
    )


# ---- a run's summary (#379) ------------------------------------------------

#: Every row recorded while a `run()` block is open, whatever scope it was
#: in: `ssp` nests one scope per control, so no single scope sees a run.
_run: contextvars.ContextVar[list[CallRecord] | None] = contextvars.ContextVar(
    "policyforge_run", default=None
)


#: The spend meter of the `run()` block in force, once a call under a ceiling
#: has made one (#125). A holder rather than the meter itself: the ceiling is
#: read from the provider's config at its first call, and the planned count
#: is the command's, set when the block is opened.
_run_spend: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "policyforge_run_spend", default=None
)

#: What a ceiling's stop is recorded as in the ledger file. Those rows aren't
#: calls: `load` keeps them out of every total and `load_stops` returns them.
SPEND_STOP = "spend_ceiling"


@contextmanager
def run(report=None, *, planned: int | None = None):
    """Collect every row a command records, and pass `run_summary` of them
    to `report` at the end, **whether the run succeeded or not**: a run that
    failed after re-sending is the one whose bill most needs saying.

    `planned` is how many requests the command meant to make, where it knows
    that up front: a spend ceiling's stop says REQUESTED beside COMPLETED
    from it (#125).

    A block opened inside another, or inside `session_spend`, keeps its own rows
    and summary and draws on the total already in force: one figure typed for a
    `build` is one ceiling, however many commands it runs (783, product's ruling).
    Its `planned` is then the enclosing one's."""
    records: list[CallRecord] = []
    token = _run.set(records)
    holder = _run_spend.get()
    spend_token = _run_spend.set(holder if holder is not None else _spend_of(planned))
    try:
        yield records
    finally:
        _run.reset(token)
        _run_spend.reset(spend_token)
        if report is not None:
            report(run_summary(records))


def _spend_of(planned: int | None) -> dict:
    return {"planned": planned, "meter": None}


def new_spend() -> dict:
    """A spend total for `session_spend`: no meter until a call under a
    ceiling makes one, as a `run()` block's."""
    return _spend_of(None)


def run_meter() -> Meter | None:
    """The meter of the total in force, or None before a call under a ceiling has
    made one."""
    holder = _run_spend.get()
    return holder["meter"] if holder is not None else None


@contextmanager
def session_spend(holder: dict):
    """Draw every call in the block on `holder`'s total, across blocks.

    `run()` holds one total for one command. A session (the Zardoz shell, the
    MCP server) makes calls over many turns, and from more than one provider:
    the answerer and, under `entail.answering`, the judge. Each provider kept
    its own total, so a session could spend the ceiling once per provider
    (1d, PR 408, measured at twice it). The session keeps `new_spend()` and
    opens this around each turn, so every provider draws on one total that
    lasts the session.
    """
    token = _run_spend.set(holder)
    try:
        yield holder
    finally:
        _run_spend.reset(token)


def run_summary(records: list[CallRecord]) -> str:
    """One line a user reads once, at the end of a run, whether or not they
    watched stderr (#379): requests, cost, and re-sends.

    - **A total is a total only when every row is priced.** Otherwise the
      known part and the count of rows of unknown cost are both said and
      never merged, since the sum of the known part alone reads as the whole
      bill (#378's rule, at the level of a run).
    - **Requests** are the rows plus each re-send's billed first attempt that
      is not already a row of its own (`effort` records its first attempt as
      a row and as an escalation; a provider's own re-send does not).
    - **Re-sends are always named, "0 re-sends" included.** What they cost is
      the attempts they replaced, part of the total and never added to it.
    """
    row_ids = {r.request_id for r in records if r.request_id}
    escalations = [e for r in records for e in r.escalations]
    extra = [e for e in escalations if e.get("first_request_id") not in row_ids]
    requests = len(records) + len(extra)
    split = cost_split(records)
    unknown = split.unpriced
    if not records:
        # Not "no model calls": with the ledger off (`wrap`), calls are made
        # and none is recorded, and this line would be a false zero.
        cost = "no calls recorded in the ledger"
    elif not unknown:
        cost = describe_cost(split)
    else:
        cost = _then(split, f" known + {unknown} request(s) of unknown cost")
    resends = f"{len(escalations)} re-send(s)"
    if escalations:
        charged = [e for e in escalations if not e.get("first_local")]
        replaced = [e for e in charged if e.get("first_cost_usd") is not None]
        unpriced = len(charged) - len(replaced)
        parts = CostSplit()
        for e in replaced:
            parts = parts.add(e["first_cost_usd"], e.get("first_cost_source"))
        spent = describe_cost(parts) + (f" + {unpriced} unknown" if unpriced else "")
        # "cost", not "billed": `spent` may be an estimate (#87, 1d).
        resends += f", whose replaced attempts cost {spent} of that"
    return f"Run: {requests} request(s), {cost}; {resends}."


# ---- writing --------------------------------------------------------------


def ledger_config(config: dict | None = None) -> dict:
    return ((config or {}).get("llm") or {}).get("ledger") or {}


def ledger_path(config: dict | None = None) -> Path:
    configured = ledger_config(config).get("path")
    return Path(str(configured)) if configured else DEFAULT_LEDGER_PATH


def ledger_enabled(config: dict | None = None) -> bool:
    """On unless config says otherwise.

    Default-on because the record is the point. Someone who does not want
    one can say so, and their config then carries the statement that they
    decided against it.
    """
    setting = ledger_config(config).get("enabled")
    return True if setting is None else bool(setting)


#: Set by whatever starts this process (Zardoz Console, per job) to tag every
#: ledger row it writes.
RUN_ID_ENV = "POLICYFORGE_RUN_ID"


def current_run_id() -> str | None:
    """`POLICYFORGE_RUN_ID`, stripped; None when it is unset or blank."""
    return os.environ.get(RUN_ID_ENV, "").strip() or None


def keep_refused_reply(text: str, request_id: str | None, directory: Path) -> Path:
    """Write a refused reply to `<directory>/<request id>.txt`, cut at
    `REFUSED_REPLY_CHARS`, and return the path. A request with no id gets a
    name of its own. Text UTF-8 can't encode (a lone surrogate, which is what
    a vendor's JSON decodes half an emoji's pair to) is written as a
    backslash escape, so any reply is kept and stays readable (15623).
    Raises `OSError` when the file can't be written, so no path is returned
    for a file that isn't there. `RecordingProvider` catches any exception
    from here, writes the row with no file named, and still raises the
    `SchemaReplyError` (15620)."""
    if request_id:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", str(request_id))[:120].lstrip(".") or "_"
    else:
        name = f"no-request-id-{uuid.uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.txt"
    path.write_text(
        str(text or "")[:REFUSED_REPLY_CHARS],
        encoding="utf-8",
        errors="backslashreplace",
        newline="",
    )
    return path


def append(record: CallRecord, path: Path | None = None) -> None:
    """Append one record, tagged with the run id when one is set. Raises if
    it cannot be written."""
    run_id = current_run_id()
    if run_id is not None and record.run_id is None:
        record = dataclasses.replace(record, run_id=run_id)
    destination = path or DEFAULT_LEDGER_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("a", encoding="utf-8") as handle:
        handle.write(record.as_json() + "\n")


def load(path: Path | None = None) -> list[CallRecord]:
    """Every record on file, oldest first. Empty when nothing is recorded."""
    source = path or DEFAULT_LEDGER_PATH
    if not source.exists():
        return []
    records = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            # One torn line — a run killed mid-write — should not make the
            # whole history unreadable. Skipped rather than repaired,
            # because inventing a record is worse than missing one.
            continue
        known = {f.name for f in dataclasses.fields(CallRecord)}
        record = CallRecord(**{k: v for k, v in data.items() if k in known})
        if record.stop_reason == SPEND_STOP:
            continue  # a stop is not a request: see `load_stops`
        records.append(record)
    return records


def load_stops(path: Path | None = None) -> list[CallRecord]:
    """The runs a spend ceiling stopped (#125), oldest first. Each row holds
    the cost reached in `cost_usd` and the stop's account in `error`."""
    source = path or DEFAULT_LEDGER_PATH
    if not source.exists():
        return []
    known = {f.name for f in dataclasses.fields(CallRecord)}
    stops = []
    for line in source.read_text(encoding="utf-8").splitlines():
        try:
            data = json.loads(line) if line.strip() else None
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("stop_reason") == SPEND_STOP:
            stops.append(CallRecord(**{k: v for k, v in data.items() if k in known}))
    return stops


# ---- reading it back ------------------------------------------------------


@dataclass
class Totals:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    #: Summed like the others, but `hidden_reported` says whether any call
    #: in the group could report it. A zero here with nothing reporting
    #: means "unknown", not "none".
    hidden_output_tokens: int = 0
    hidden_reported: bool = False
    #: The group's calls that reported no figure (943): where some did, the
    #: sum above is theirs alone, and is said to be, as a cost beside an
    #: unpriced call is.
    hidden_unreported: int = 0
    errors: int = 0
    #: The group's rows, so its cost is `cost_parts` over the whole group:
    #: an escalation repeating another row's attempt (`effort`) is only seen
    #: as a repeat with that row in view. Until #379 the cost was one sum
    #: over whichever calls were priced, so one unpriced call left the rest
    #: standing as the group's whole cost.
    records: list = field(default_factory=list, repr=False)

    def add(self, record: CallRecord) -> None:
        self.calls += 1
        self.input_tokens += record.input_tokens or 0
        self.output_tokens += record.output_tokens or 0
        if record.hidden_output_tokens is not None:
            self.hidden_output_tokens += record.hidden_output_tokens
            self.hidden_reported = True
        else:
            self.hidden_unreported += 1
        self.records.append(record)
        if record.error:
            self.errors += 1

    @property
    def cost_known_usd(self) -> float:
        return cost_parts(self.records)[0]

    @property
    def calls_unpriced(self) -> int:
        """Billed requests in the group whose cost is unknown (`cost_parts`)."""
        return cost_parts(self.records)[1]

    @property
    def cost_usd(self) -> float | None:
        """The group's cost, only when every call's is known."""
        return self.cost_known_usd if self.calls and not self.calls_unpriced else None

    @property
    def abandoned_attempts(self) -> int:
        """Timed-out attempts in the group that may have been billed (#465).
        A local model's are free, as its other calls are."""
        return sum(len(r.abandoned_attempts) for r in self.records if r.provider_class != LOCAL)

    @property
    def cost(self) -> str:
        split = cost_split(self.records)
        if self.cost_usd is not None:
            return describe_cost(split)
        abandoned = self.abandoned_attempts
        noun = "abandoned attempt" if abandoned == 1 else "abandoned attempts"
        if not self.cost_known_usd:
            if abandoned and abandoned == self.calls_unpriced:
                return f"unpriced ({abandoned} {noun})"
            return f"unpriced ({self.calls_unpriced})"
        suffix = f" + {self.calls_unpriced} unpriced"
        if abandoned:
            suffix += f" ({abandoned} {noun})"
        return _then(split, suffix)

    @property
    def cost_source(self) -> str | None:
        """Where the group's cost came from, in a word; `cost_split` has the
        parts. Read from each cost's own source and not from the amounts, so
        an estimate of $0 isn't called billed. `billed` only when a vendor
        reported every cost there is (#87), and a local model's 0.0 is `local`:
        free, so nobody billed it. `bound` where any cost is the meter's worst
        case (942). None when there are no calls to say it of."""
        if not self.calls:
            return None
        sources = cost_split(self.records).sources
        estimate = COST_ESTIMATE in sources
        if self.calls_unpriced:
            if (
                estimate
                or COST_BOUND in sources
                or any(
                    r.cost_source == COST_ESTIMATE and r.provider_class != LOCAL
                    for r in self.records
                )
            ):
                return "estimated"
            return "unpriced"
        if COST_BOUND in sources:
            return "bound"
        if estimate:
            return "estimated"
        if sources == {COST_PROVIDER}:
            return "billed"
        if not sources and all(r.provider_class == LOCAL for r in self.records):
            return "local"
        return "unrecorded"

    def as_data(self) -> dict:
        """What the group's table line says, as values (651).

        `cost` is the whole cost or null, so the known part never stands as
        the whole (#379), and `cost_split` keeps what the table prints beside
        an unpriced call or a mix of sources. No calls cost 0.0.
        """
        split = cost_split(self.records)
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            # Null where no provider reported it, as the table leaves it out.
            "hidden_output_tokens": self.hidden_output_tokens if self.hidden_reported else None,
            "hidden_unreported_calls": self.hidden_unreported,
            "errors": self.errors,
            "cost": self.cost_usd if self.calls else 0.0,
            "cost_source": self.cost_source,
            "cost_split": {
                "billed": split.billed,
                "estimated": split.estimated,
                "bound": split.bound,
                "unrecorded": split.unrecorded,
                "unpriced": split.unpriced,
            },
            "abandoned_attempts": self.abandoned_attempts,
        }


@dataclass
class SpendSummary:
    """The spend summary for `model-log`, printed as a table or emitted as JSON.

    Built by `spend_summary`: the table and the JSON read the same grouped
    totals, in the same order, so a row can't be in one and not the other (651).
    `source` is what the table says around its rows: the ledger's path, whether
    it is recording, and how many calls it holds before the filters. Without it
    a ledger that records nothing reads as a measured zero.
    """

    by: str
    totals_by_key: dict[str, Totals]
    overall: Totals
    ceiling: float | None = None
    filters: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "by": self.by,
            "ceiling": self.ceiling,
            "filters": self.filters,
            "ledger": self.source,
            "rows": [{"key": key, **t.as_data()} for key, t in self.totals_by_key.items()],
            "total": self.overall.as_data(),
        }

    def as_json(self, indent: int = 2) -> str:
        """The summary as strict JSON, or ValueError on a figure JSON can't carry."""
        return json.dumps(self.as_dict(), indent=indent, allow_nan=False)

    def format_rows(self) -> str:
        if not self.totals_by_key:
            return "No model calls recorded."
        width = max(len(key) for key in self.totals_by_key)
        lines = []
        for key, totals in self.totals_by_key.items():
            line = (
                f"  {key.ljust(width)}  {totals.calls:>5} call(s)  "
                f"{totals.input_tokens:>9} in  {totals.output_tokens:>8} out"
                # Printed only where a provider reported it. A column of zeros
                # against providers that cannot tell would be the false-zero
                # this field exists to avoid.
                + (f"  {totals.hidden_output_tokens:>8} hidden" if totals.hidden_reported else "")
                + (
                    f" ({totals.hidden_unreported} not reported)"
                    if totals.hidden_reported and totals.hidden_unreported
                    else ""
                )
                + f"  {totals.cost:>10}"
            )
            if totals.errors:
                line += f"  ({totals.errors} failed)"
            lines.append(line)
        return "\n".join(lines)


def summarize(records: list[CallRecord], by: str) -> dict[str, Totals]:
    """Group records by one of their fields and total each group."""
    grouped: dict[str, Totals] = {}
    for record in records:
        key = getattr(record, by, None) or "(unattributed)"
        grouped.setdefault(str(key), Totals()).add(record)
    return grouped


def spend_summary(
    records: list[CallRecord],
    by: str = "model",
    *,
    ceiling: float | None = None,
    filters: dict | None = None,
    source: dict | None = None,
) -> SpendSummary:
    """Group `records` for `model-log`'s table and its JSON (651)."""
    grouped = summarize(records, by)
    overall = Totals()
    for record in records:
        overall.add(record)
    return SpendSummary(
        by=by,
        totals_by_key=dict(sorted(grouped.items(), key=lambda kv: (-kv[1].calls, kv[0]))),
        overall=overall,
        ceiling=ceiling,
        filters=filters or {},
        source=source or {},
    )


def format_summary(records: list[CallRecord], by: str) -> str:
    return spend_summary(records, by).format_rows()


# The wrapper, last: it reads the names above, and `admit_resend` reads it.
from .recording import (  # noqa: E402, F401 — re-exported for callers
    RecordingProvider,
    _agreement_relied_on,
    wrap,
)
