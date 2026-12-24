"""How Zardoz picks the analysis a question asks for, and with what.

The skills themselves, and the rule that their output is printed verbatim,
are in `skills.py`; this is the router that chooses among them: the offline
rules, the model's choice and its arguments, the plan of up to two
analyses, and which document a question means. Split out of `skills.py`
with no change in behavior (824).
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from policyforge.llm import effort
from policyforge.llm.base import ReplyRefused, SchemaReplyError, TruncatedResponse
from policyforge.llm.prompts import Prompt, register
from policyforge.llm.spend import SpendRefused, SpendStopped

from .budgets import ROUTING_TOKENS
from .skills import _HISTORY_TIERS, NO_SKILL, SKILLS, _names_a_requirement


def json_object(text: str) -> None:
    """Refuse a routing reply that is JSON but not an object (1013), the shape
    each of the three routing calls here read as no answer when `.get` or the
    dict test failed on it. The reply is then kept and its ledger row names
    this check; each call still reads it as no answer, as before."""
    import json

    if not isinstance(json.loads(text), dict):
        raise ValueError("the reply is not a JSON object")


ROUTER_SYSTEM_PROMPT = register(
    Prompt(
        name="zardoz.route",
        version=2,
        text="""You decide whether a question about an \
organization's security programme should be answered from its documents or \
by running an analysis.

You are given the question and a list of analyses. Reply with exactly one
word: the name of the analysis, or `documents`.

Rules:

1. Prefer `documents`. Most questions are about what a policy says, and the
   documents are the right source for those. An analysis is for questions
   about the *programme* — what is missing, what changed, what nobody has
   decided — which no document states.
2. A question about what the organization does, requires or owns is for the
   documents, even when an analysis sounds close: how often something happens,
   how long or how quickly it must be done, what a limit is, whether a rule
   applies, who owns or approves a practice. "how often are firewall rules
   reviewed?", "does the policy apply to interns?" and "who owns vendor
   onboarding and how often is it checked?" are all `documents`.
3. `parameters` only when the question names parameters, placeholders or
   undecided values. `addresses` only when it names one requirement, such as
   AC-2. `bundle` only when it names a team or asks about the asker's own team.
4. Never explain, never add punctuation, never answer the question. One
   word.
5. If two could apply, choose the more specific one.
6. If you are unsure, say `documents`. A wrong analysis wastes a turn; a
   question sent to the documents that finds nothing gets an honest refusal,
   which is recoverable.""",
    )
)


ARGUMENT_PROMPT = register(
    Prompt(
        name="zardoz.route.arguments",
        version=1,
        text="""You are given an analysis that has already been chosen, \
and the question it was chosen for. Say how the analysis should be narrowed.

Rules:

1. Only fill a field the question actually names. "which controls are
   orphaned in the moderate baseline" names a baseline; "which controls are
   orphaned" does not. Leave a field out rather than guessing at it.
2. An invented value is worse than an empty one. Left empty, the analysis
   reports on everything and says so in its heading, which a reader can see.
   Filled with a guess, it reports on a slice nobody asked for under a
   heading that looks deliberate — and the reader has no way to tell.
3. Copy values from the question rather than normalising them. A team name
   is matched against the registry exactly as written there, so answer with
   what the question said.
4. Returning nothing at all is a correct and common answer. Most questions
   name no scope.""",
    )
)


#: Fallback routing, used when no model is configured. Deliberately narrow:
#: it fires on the words these analyses are actually about, and anything
#: else goes to the documents. A keyword router that guessed broadly would
#: hijack ordinary questions, which is worse than not routing at all.
_ROUTING_HINTS: dict[str, tuple[str, ...]] = {
    # Stems, not whole phrases. "nobody owns" misses "does nobody own?",
    # which is how the question is actually asked out loud.
    "coverage": (
        "orphan",
        "nobody own",
        "no one own",
        "no-one own",
        "unowned",
        "contested",
        "uncovered",
        "not covered",
        "who owns nothing",
    ),
    "parameters": ("undecided", "organization-defined", "odp", "parameter"),
    # Only the unambiguous phrasings. The tempting stems were measured
    # against ordinary document questions and rejected: "traceable" hijacks
    # "is the encryption section traceable to a decision log?", and
    # "satisfy the" hijacks "does the standard satisfy the auditor's
    # expectations for evidence?". Both are questions for the documents.
    # A missed route costs a fallback to the documents; a hijacked one
    # answers a question nobody asked.
    "satisfies": ("resolve to nothing", "resolves to nothing", "resolving to nothing"),
    "drift": (
        "changed in the catalog",
        "catalog change",
        "catalog changed",
        "framework update",
        "framework changed",
        "new version",
        "version bump",
    ),
    "check": ("broken link", "content tree", "dangling"),
    "frameworks": ("which frameworks", "catalog version", "licence", "license"),
    # "hitrust" alone is deliberately absent: most questions naming HITRUST
    # are about what a document requires, and those belong to the documents.
    # These fire only on questions about the catalog itself.
    "hitrust": (
        "hitrust catalog",
        "csf catalog",
        "hitrust level",
        "csf level",
        "requirement statement",
        "control reference",
        "hitrust overlay",
        "hitrust map",
        "csf map",
    ),
    "roles": ("what roles", "role keys", "which placeholders"),
}


#: What a question has to say for `parameters` to run (711): it names parameters,
#: placeholders or organization-defined values, says "undecided", or asks which
#: values aren't decided. That last one takes both halves in that order, a word for
#: the value after "which", then a word for its not being decided: "no decision",
#: "no value" and "no one has set" alone say something is absent, and "what do we do
#: when a config field has no value?" is a question for the documents. The question
#: has to open with it, but for a few words asking to be told: "who decides which
#: values are not set?" asks for an owner, and "what happens if any value is not
#: set?" what happens. Only a determiner, a count, "other", "remaining", "controls" or
#: a form of be or have may stand before the value, so "which team owns values not
#: set?" stops. Only a form of be or have, "remain", "left", "yet", "still",
#: "currently" or "we" may stand between the two,
#: and in this form a word no list here names stops the question, but for two words
#: naming a baseline: "must not be set" asks what may not be done, "applies where it
#: isn't set" what happens without one, and "has the SIEM not set" has its own
#: subject. A list of the words to refuse came first, and each reader found another.
#: The second half ends the question, but for "yet" or a baseline: "not set to the
#: vendor default", "not set by the administrator" and "isn't set out in the standard"
#: ask what a value must be or who sets it. The gaps are bounded, so a long question
#: can't make this quadratic.
#: Never a cadence, a time, an owner or a requirement: those are what the documents
#: state, and the report answers none of them.
#: tests/test_zardoz_routing_rule.py holds this against every phrasing evals/ expects
#: at `parameters`.
_IN_A_BASELINE = r"(?:\s+(?:in|for|under|across)\s+(?:\S+\s+){0,2}?baselines?)?"
_NAMES_UNDECIDED = re.compile(
    r"parameter|placeholder|undecided|\bodps?\b"
    r"|\borg(?:ani[sz]ation)?[- ]defined"
    r"|^\s*(?:(?:and|so|ok|okay|please|list|tell\s+me|show\s+me|can\s+you|are\s+there"
    r"|is\s+there|are|do\s+we\s+have)[\s,]+){0,3}"
    r"(?:which|what|any|how\s+many)\s+"
    r"(?:(?:of\s+(?:our|the|these|those)|our|the|are|other|remaining|two|three|\d+"
    r"|controls?|have|has)\s+){0,2}?"
    r"(?:values?|frequenc(?:y|ies)|thresholds?)"
    + _IN_A_BASELINE
    + r"(?:\s+(?:is|are|was|were|has|have|had|been|remains?|left|yet|still|currently|we)){0,4}?"
    r"\s+(?:"
    r"(?:not|never|(?:is|are|was|were|has|have|had)n(?:'|\N{RIGHT SINGLE QUOTATION MARK})t)"
    r"(?:\s+(?:been|yet|we)){0,2}\s+(?:decided|chosen|picked|set|filled(?:\s+in)?)"
    r"|(?:nobody|no[- ]one)(?:\s+(?:has|had|yet|ever)){0,2}\s+(?:chose|chosen|decided|picked|set)"
    r"|to\s+be\s+decided|tbd|unset"
    r")"
    r"(?:\s+yet)?" + _IN_A_BASELINE + r"(?:\s+yet)?[\s?.!]*$",
    re.IGNORECASE,
)

#: What a question for `bundle` can't be (711): that report starts from a team and
#: lists what it owns, so a question asking who owns something has no team to give
#: it. The documents name owners.
_ASKS_WHO = re.compile(
    r"\bwho(?:se|m)?\b"
    r"|\b(?:which|what)\s+(?:teams?|groups?|roles?|persons?|people|departments?)\b",
    re.IGNORECASE,
)


def _held_to_its_rule(choice: str, question: str) -> str:
    """The model's choice, unless it is `parameters` for a question that doesn't name
    what that report holds, or `bundle` for one asking who owns something. Both go
    to the documents.

    Rule 3 of `ROUTER_SYSTEM_PROMPT` asks for this, and asking is not enough, for
    the reason `_named_in` gives: on the default local model "what's our access
    review cadence?" reached `parameters` five times in five, and "who owns access
    reviews and how often?" still reached `bundle` under the new rule (docs/
    measurements/epochs.md, epoch 28). It fails toward the documents, the
    recoverable side: a phrasing missed here gets an answer or an honest refusal,
    with the slash still there, where a hijacked question gets a report nobody
    asked for. So "what does the IAM team own, and who approves exceptions?" goes
    to the documents too, and `/bundle` is how to get that team's report.
    """
    if choice == "parameters" and not _NAMES_UNDECIDED.search(question):
        return NO_SKILL
    if choice == "bundle" and _ASKS_WHO.search(question):
        return NO_SKILL
    return choice


def route_offline(question: str) -> str:
    lowered = question.lower()
    for name, hints in _ROUTING_HINTS.items():
        if any(hint in lowered for hint in hints):
            return _held_to_its_rule(name, question)
    return NO_SKILL


def _route_with_schema(question: str, catalog: str, provider) -> str | None:
    """The routing decision as a constrained enum, or None to fall back.

    Returns None rather than raising, so this stays a pure optimization:
    any failure leaves the caller exactly where it would have been.
    """
    import json

    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "routing",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"analysis": {"type": "string", "enum": [NO_SKILL, *SKILLS]}},
                "required": ["analysis"],
                "additionalProperties": False,
            },
        },
    }
    try:
        # Through the helper, not the provider directly: that is where a
        # cut-off reply is retried once and then refused, and a routing
        # call that silently fell through to prose after a truncation was
        # measured as a route, not as the failure it was.
        response = effort.call_json(
            provider,
            system=ROUTER_SYSTEM_PROMPT,
            prompt=f"ANALYSES\n\n{catalog}\n\nQUESTION\n\n{question.strip()}",
            schema=schema,
            temperature=0.0,
            max_tokens=ROUTING_TOKENS,
            reply_check=json_object,
        )
        choice = json.loads(response.text).get("analysis")
    except TruncatedResponse:
        raise
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - a failed optimization is not a failed route
        return None
    # Belt and braces. `strict` should make an off-enum value impossible,
    # and a schema nobody actually enforced is precisely the case this
    # cannot detect from the inside.
    return choice if choice in SKILLS else NO_SKILL


@dataclass(frozen=True)
class Routed:
    """A routing decision, and how the analysis should be narrowed."""

    skill: str
    arguments: dict = field(default_factory=dict)

    @property
    def ran(self) -> bool:
        return self.skill != NO_SKILL

    def as_args(self) -> list[str]:
        skill = SKILLS.get(self.skill)
        return skill.as_args(self.arguments) if skill else []


def skill_tools() -> list[dict]:
    """Every analysis as a tool definition, generated from the registry.

    Generated here, unlike `mcp/server.py`'s hand-written list, and the
    difference is not an inconsistency. The MCP list is an interface other
    people's agents depend on, where adding an entry should be a visible
    act. This list is what *this* project's own router chooses from, and it
    has to contain every skill or the router cannot reach one — a skill
    missing from it is a feature nobody can route to, which is the bug the
    generated form makes impossible.
    """
    return [
        {
            "name": name,
            "description": skill.answers,
            "input_schema": {
                "type": "object",
                "properties": dict(skill.arguments),
                "required": [],
                "additionalProperties": False,
            },
        }
        for name, skill in SKILLS.items()
    ]


def _fill_arguments(question: str, skill_name: str, provider) -> dict:
    """Ask only how to narrow an analysis already chosen.

    A second call, deliberately, and the reason is measured rather than
    aesthetic. The first attempt did this in one call: routing enum plus
    every skill's arguments flattened into one schema. It filled arguments
    well and it *made routing worse* — `glm-5.3-flash` went from 10/10 to
    9/10 on a live sweep, sending "what is our access review cadence?" (an
    ordinary document question the eval suite covers) to `parameters` with a
    baseline nobody had mentioned. Twenty extra fields in the schema pulled
    the model's attention off the one decision that matters.

    Split in two, the routing call is byte-for-byte the one that measures
    100%, and argument filling cannot touch it. The cost is one extra call,
    and only for a skill that declares arguments at all — six of the ten
    declare none and never make it.

    Returns {} on any failure. Running an analysis unnarrowed is what this
    project did until now; it is a worse answer, not a wrong one, and it is
    the right thing to fall back to.
    """
    import json

    declared = SKILLS[skill_name].arguments
    if not declared:
        return {}

    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "arguments",
            "strict": False,
            "schema": {
                "type": "object",
                "properties": dict(declared),
                "required": [],
                "additionalProperties": False,
            },
        },
    }
    try:
        response = effort.call_json(
            provider,
            system=ARGUMENT_PROMPT,
            prompt=(
                f"ANALYSIS\n\n{skill_name}: {SKILLS[skill_name].answers}\n\n"
                f"QUESTION\n\n{question.strip()}"
            ),
            schema=schema,
            temperature=0.0,
            max_tokens=ROUTING_TOKENS,
            reply_check=json_object,
        )
        parsed = json.loads(response.text)
    except TruncatedResponse:
        raise
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - unnarrowed is a worse answer, not a wrong one
        return {}

    if not isinstance(parsed, dict):
        return {}
    return {
        key: value
        for key, value in parsed.items()
        if key in declared and value not in (None, "") and _named_in(question, value)
    }


def _named_in(question: str, value) -> bool:
    """Whether the question actually contains the value the model returned.

    Rule 2 of `ARGUMENT_PROMPT` asks the model not to invent a scope, and
    measurement says asking is not enough. On a live sweep `glm-5.3-flash`
    invented `baseline: moderate` on one question of ten and
    `deepseek-v4-flash` on three — always "moderate", always for a question
    that named no baseline at all. A prompt is a request and a check is a
    guarantee, which is the rule the rest of this project is built on.

    So a value has to be *in* the question to survive. That makes inventing
    one structurally impossible rather than discouraged, and it costs almost
    nothing real: every value worth filling — a baseline, a control id, a
    team name — is something the asker typed.

    Matched case-insensitively over whitespace-collapsed text, so "Moderate"
    against "the moderate baseline" holds, and "the highest impact level"
    still yields "high". The deliberate loss is a value the model knew from
    somewhere other than the question: "what does the IAM team own?" will not
    become `IAM Engineering` unless the question said so. Running unnarrowed
    and asking which team is the better outcome there — a bundle for the
    wrong team is worse than a prompt for the right one.

    Hyphens and underscores are flattened to spaces on both sides, because a
    document's slug is `access-control` and nobody asks about it that way —
    "what versions of the access control standard are recorded?" should yield
    `access-control`, and an exact match would reject it for punctuation the
    asker had no reason to type.
    """
    return bool(_flatten(value)) and _flatten(value) in _flatten(question)


def _flatten(text) -> str:
    """Casefolded, with separators and runs of whitespace reduced to one space."""
    import re

    return " ".join(re.sub(r"[-_/]+", " ", str(text)).split()).casefold()


def route(question: str, provider=None) -> str:
    """Which skill answers this, or `documents`.

    Never raises: a router failure should send the question to the documents,
    which is the honest default and the path that refuses gracefully.

    Deliberately not `route_with_arguments(...).skill`. This returns a name
    and nothing else, so filling arguments to then discard them would be a
    second billed call bought for nothing — which is exactly what it was
    doing until a test that counts calls caught it.
    """
    return _route_by_name(question, provider) if provider is not None else route_offline(question)


def route_with_arguments(question: str, provider=None) -> Routed:
    """`route`, plus the arguments the question named.

    Kept as a separate entry point so `route()` stays exactly what every
    existing caller and the whole routing eval suite expect — a name. The
    suite grades which analysis a question reaches, and that question is
    unchanged by this.
    """
    if provider is None:
        return Routed(route_offline(question))

    # The routing decision first, through the path that measures 100%, and
    # unchanged by anything here.
    skill = _route_by_name(question, provider)
    if skill == NO_SKILL or not SKILLS[skill].arguments:
        return Routed(skill)
    if not getattr(provider, "supports_schema", lambda: False)():
        # Without a schema the model would be asked for arguments in prose
        # and parsed with a regex, which is how the scope got lost in the
        # first place. Unnarrowed is the honest outcome here.
        return Routed(skill)
    return Routed(skill, _fill_arguments(question, skill, provider))


#: The most analyses one question may run. Two, not "as many as it asks for":
#: a question that needs three reports is better asked as two questions, and
#: every extra report is more for a person to read past to find their answer.
MAX_ANALYSES = 2


ALSO_PROMPT = register(
    Prompt(
        name="zardoz.route.also",
        version=1,
        text="""A question about an organization's security programme has \
already been routed to one analysis. You decide whether it also asks a second, \
separate thing that a different analysis answers.

Rules:

1. Most questions ask one thing. Answer `none` unless the question plainly
   asks two separate things — usually joined by "and", or asked as two
   sentences.
2. A detail, a scope or a restatement of the same thing is not a second
   question. "Which controls are orphaned in the moderate baseline?" asks one
   thing.
3. Never add an analysis because it is related or might be useful. Only
   because the question asks for what it reports.
4. If you are unsure, answer `none`. A missing second report is a follow-up
   question; an unwanted one buries the answer that was asked for.""",
    )
)


def _route_also(question: str, first: str, provider) -> str:
    """A second analysis the question separately asks for, or `none`.

    Its own call, after routing, for the reason argument filling is its own
    call: putting more into the routing schema measurably made routing worse
    (docs/measurements/epochs.md epoch 14), and routing is the decision that has to stay
    right. This call cannot change the first analysis — it only chooses among
    the others.

    Measured before it was built, on the routing suite's single-intent
    questions and on compound ones: no false second analysis in 52 runs across
    two models, and every compound question fully routed (docs/measurements/epochs.md
    epoch 15). Failure of any kind is `none` — one report where two were
    asked for is a follow-up question, not a wrong answer.
    """
    import json

    others = [name for name in SKILLS if name != first]
    catalog = "\n".join(f"{name}: {SKILLS[name].answers}" for name in others)
    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "also",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"also": {"type": "string", "enum": ["none", *others]}},
                "required": ["also"],
                "additionalProperties": False,
            },
        },
    }
    prompt = (
        f"ALREADY ROUTED TO\n\n{first}: {SKILLS[first].answers}\n\n"
        f"OTHER ANALYSES\n\n{catalog}\n\nQUESTION\n\n{question.strip()}"
    )
    try:
        response = effort.call_json(
            provider,
            system=ALSO_PROMPT,
            prompt=prompt,
            schema=schema,
            temperature=0.0,
            max_tokens=ROUTING_TOKENS,
            reply_check=json_object,
        )
        choice = json.loads(response.text).get("also", "none")
    except TruncatedResponse:
        raise
    except ReplyRefused:
        # JSON, but not an object (1013): read as no second report, as when
        # `.get` failed on it here. The reply is kept; no prose re-ask.
        choice = "none"
    except SchemaReplyError as exc:
        # The model answered, just not as JSON. Read that answer first; ask
        # again only if it is not a word from the list.
        choice = _first_word(exc.text)
        if choice not in others and choice != "none":
            choice = _also_in_prose(prompt, provider)
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - a missed second report is a follow-up, not an error
        # A timeout or a refused request has no reply to recover, and a
        # second call would only double the wait for the first report.
        choice = "none"
    # `strict` should make this impossible; a schema nobody enforced is the
    # one case that cannot be detected from inside.
    if choice not in others or _held_to_its_rule(choice, question) == NO_SKILL:
        return "none"
    return choice


def _first_word(text: str) -> str:
    words = text.strip().strip(".`\"'").split()
    return words[0].lower().strip(".`\"',") if words else "none"


def _also_in_prose(prompt: str, provider) -> str:
    """The second-analysis question as one word, when the schema reply was unreadable.

    Routing has always had this fallback and this had not, and the gap was
    measured rather than guessed. `glm-5.3-flash` through OpenRouter sometimes
    ignores the schema's wrapper and replies with the bare word — `frameworks`
    rather than `{"also": "frameworks"}`. The provider rightly refuses a reply
    that is not the JSON it promised, and without a fallback that correct
    answer became `none`: chaining went from 11/11 to 8/11 on one run while
    routing, which recovers exactly this way, held at 54/54.

    That bare word is read straight from the refused reply (`SchemaReplyError`
    carries it), so this call is made only when the reply was neither JSON nor
    a word from the list. The first version asked again on any failure, which
    re-asked for an answer already in hand and turned a timeout into two
    (found by policyforge-ba).

    The word is still checked against the closed list by the caller, so this
    cannot invent an analysis — only recover one the model already chose.
    """
    try:
        response = effort.call(
            provider,
            system=ALSO_PROMPT,
            prompt=f"{prompt}\n\nReply with exactly one word: the analysis name, or none.",
            temperature=0.0,
            max_tokens=ROUTING_TOKENS,
        )
    except TruncatedResponse:
        raise
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - a missed second report is a follow-up, not an error
        return "none"
    return _first_word(response.text)


def route_plan(question: str, provider=None) -> list[Routed]:
    """Every analysis the question asks for — one, or at most two.

    The first is exactly what `route_with_arguments` returns, by the same
    calls. A second is looked for only when the first is an analysis: a
    question sent to the documents is answered from passages, and there is no
    report to set another beside.

    Chaining needs a schema. Without one, the second call would be a word
    parsed out of prose, which is the least reliable thing this module does,
    and a spurious extra report costs the reader more than a missing one.
    """
    first = route_with_arguments(question, provider)
    if first.skill == NO_SKILL or provider is None:
        return [first]
    if not getattr(provider, "supports_schema", lambda: False)():
        return [first]

    second = _route_also(question, first.skill, provider)
    if second == "none":
        return [first]
    arguments = _fill_arguments(question, second, provider) if SKILLS[second].arguments else {}
    return [first, Routed(second, arguments)][:MAX_ANALYSES]


def _is_the_whole_question(value, question: str) -> bool:
    """Whether the model filled an argument with everything it was given."""

    def words(text) -> str:
        return " ".join(str(text).split()).strip("?.!,;:\"' ").casefold()

    return words(value) == words(question)


def _fitted(routed: Routed, state, question: str) -> Routed | str:
    """This analysis with its arguments as their sources spell them, or what to do
    instead of running it: the one question to ask, or "" for the documents (713).

    `_named_in` proves a value is in the question, and "who reviews a denial when a
    patient asks for their records?" is in itself. What the model filled still has
    to be the thing the command takes: an owner in the registry, a citation in a
    loaded catalog, a document in the tree. A phrase run as one printed "No topic in
    the registry is owned by 'access review cadence'" in answer to a question nobody
    asked that way. A value that fails and is the whole question names nothing to ask
    about, so that question goes to the documents, not back to its asker as "No owner
    is called 'we need to add a vendor, which procedure applies?'". Only the routed
    path: `/bundle whatever` typed still runs.
    """
    skill = SKILLS.get(routed.skill)
    if skill is None:
        return routed
    ask = (lambda value: skill.asks(state, value)) if skill.asks else (lambda value: "")

    fitted = {}
    for key, value in routed.arguments.items():
        allowed = skill.arguments[key].get("enum")
        if allowed:
            found = str(value).strip().casefold()
            if found not in allowed:
                if _is_the_whole_question(value, question):
                    return ""
                return f"Which {key}: {' or '.join(allowed)}? {str(value)!r} isn't one."
        else:
            try:
                found = skill.takes[key](value, state)
            except Exception:  # noqa: BLE001 - a value that can't be checked isn't one
                found = None
            if found is None:
                return "" if _is_the_whole_question(value, question) else ask(value)
        fitted[key] = found

    if any(key not in fitted for key in skill.required):
        return ask("")
    if (
        skill.points_at is not None
        and skill.points_at.search(question)
        and not _names_a_requirement(question, state)
    ):
        return ask("")
    return replace(routed, arguments=fitted)


def fit_plan(plan: list[Routed], state, question: str) -> tuple[list[Routed], list[str]]:
    """What can run of a plan, and the questions to ask about what can't.

    Neither, and the question goes to the documents. A plan bound for the documents
    has nothing to check and comes back as it went in.
    """
    runnable, asks = [], []
    for routed in plan:
        fitted = _fitted(routed, state, question)
        if isinstance(fitted, Routed):
            runnable.append(fitted)
        elif fitted:
            asks.append(fitted)
    return runnable, asks


_DETERMINER = r"(?:the|our|my|an?)"
#: A word of a reference. Not one that starts a clause or a question, and no punctuation,
#: so a comma ends it. Not a second determiner either, so "add a user to the group as the
#: standard requires" never reaches the standard. "And" joins two documents, not one name.
_REFERENCE_WORD = (
    r"(?!(?:what|which|who|whom|whose|when|where|why|how|whether|is|am|are|was|were|has|have"
    r"|does|do|did|can|could|should|would|will|must|may|might|any"
    r"|if|and|or|but|so|then|there|as|per|under|according"
    r"|after|before|following|using|by|via|with|without|through|because|since|while|like"
    r"|the|our|my|an?|this|that|these|those|your|their|we|you|they)\b|i\s)"
    r"[\w'\N{RIGHT SINGLE QUOTATION MARK}-]+\s+"
)
_REFERENCE_WORDS = rf"(?:{_REFERENCE_WORD}){{0,6}}?"
_A_TIER = r"(?:polic(?:y|ies)|standards?|procedures?|plans?|sops?)\b"
_A_TIER_WORD = re.compile(rf"\b{_A_TIER}", re.IGNORECASE)
#: Tiers joined on: "the access policy and standard", "the policy, standard and procedure".
_A_JOINED_TIER = rf"(?:\s*,\s*(?:and\s+)?|\s+and\s+)(?:the\s+)?{_REFERENCE_WORDS}{_A_TIER}"
_MORE_TIERS = rf"(?:{_A_JOINED_TIER})*"
_A_CHANGE_VERB = re.compile(
    r"\s*(?P<verb>update|change|set|rewrite|edit|revise|amend|add|remove|delete)\s+",
    re.IGNORECASE,
)
_A_DETERMINER = re.compile(rf"{_DETERMINER}\s+", re.IGNORECASE)
_A_PRONOUN = re.compile(r"(?:it|that|this|them|those|these)\b", re.IGNORECASE)
_WORDS_AND_A_TIER = re.compile(rf"{_REFERENCE_WORDS}{_A_TIER}{_MORE_TIERS}", re.IGNORECASE)
#: "... and tell me who approves" asks, with no question mark to say so.
_TELL_ME = re.compile(r"\btell\s+me\b", re.IGNORECASE)
#: "... and who approves" goes on to ask, with no question mark to say so (product's
#: 748/10575). "Or" isn't on the list, and neither is a clause with no comma before it.
_GOES_ON_TO_ASK = re.compile(
    r"(?:,|\band\b|\bbut\b)\s*(?:who|what|which|when|where|how|does|is|can|should)\b",
    re.IGNORECASE,
)
#: After a pronoun, what the document should say: a verb of saying with something said, or
#: a number or a frequency and nothing after it. Anything else, "update that", "change that
#: to a table" or "fix it so it's shorter", is about the last answer. So is the same wording
#: asking for another form: "change it to read better", "to 3 bullets", "to monthly bullets".
#: "To say it" asks for the saying again; "to say it's monthly" has something said.
_A_VERB_OF_SAYING = re.compile(
    r"\s+to\s+(?:say\b(?!\s+(?:it|so)\b(?!['\N{RIGHT SINGLE QUOTATION MARK}]))"
    r"|read\b(?!\s+(?:better|more|less|easier|clearer|simpler|well|easily|clearly|simply)\b)"
    r"|state\b|require\b|allow\b|forbid\b)",
    re.IGNORECASE,
)
_A_NUMBER_OR_FREQUENCY = re.compile(
    r"\s+to\s+(?:\d[\d.]*(?:\s+(?:hours?|days?|weeks?|months?|years?))?"
    r"|daily|weekly|monthly|quarterly|annually|yearly)\s*(?:[.!]\s*)?$",
    re.IGNORECASE,
)
#: After a topic's name with no tier beside it, what says the document should become
#: something: "remove access control from the contractor" has none (product's 748/10575).
#: A topic's name followed by a tier is the first kind of reference, where a "&" in the
#: name or two topics tying for the words stopped the tier from being read with them.
_A_TIER_BESIDE_THE_NAME = re.compile(
    rf"\s+{_REFERENCE_WORDS}{_A_TIER}|{_A_JOINED_TIER}", re.IGNORECASE
)
#: A tier straight after a topic's whole name: the name is settled, so the words of it, a
#: "&" or a comma among them (19 of the 33 shipped names), can't stop the tier being read.
_A_TIER_RIGHT_AFTER = re.compile(rf"\s+{_A_TIER}{_MORE_TIERS}", re.IGNORECASE)
_A_CHANGE_CONNECTIVE = re.compile(
    r"\s*(?:to\s+(?:say|require|read|state)\b|so\s+(?:that|it)\b|:)", re.IGNORECASE
)
#: Words that say nothing by themselves, so the line stops where they do: "update it to
#: say", "change it to state the". One word past them is something said; the line can't
#: tell "change it to state the obvious" from a change, and drafting writes nothing.
_SAYS_NOTHING = frozenset(
    {"it", "s", "so", "the", "a", "an", "and", "or", "that", "this", "these", "those", "to", "of"}
)


def _says_something(words: str) -> bool:
    return any(
        found.group().casefold() not in _SAYS_NOTHING for found in re.finditer(r"\w+", words)
    )


def _says_the_change(rest: str) -> bool:
    """Whether what follows a pronoun says what the document should say."""
    if _A_NUMBER_OR_FREQUENCY.match(rest):
        return True
    saying = _A_VERB_OF_SAYING.match(rest)
    return bool(saying and _says_something(rest[saying.end() :]))


def _names_a_document(turn, state) -> bool:
    """Whether a turn named a document: a tier and a topic in the one line. A tier word by
    itself doesn't ("what's the standard deviation?", "is there a policy?"), nor do the
    words "page" and "section". Two topics tied are two documents named, not none, though
    `_topic_named` can't pick one (quality's 748/10883, product's 10884 and 10886)."""
    from .retrieve import tokenize

    said = turn.resolved or turn.question
    words = set(tokenize(said))
    return bool(
        _A_TIER_WORD.search(said)
        and any(_how_much_it_names(topic.name, words) for topic in state.topics or ())
    )


def _documents_cited_by(turn) -> list:
    """The documents a turn's answer drew on, each once: the passages its text cites by
    number, or all of them when it cites none, as a refused or no-model turn does."""
    from .answer import _CITATION_RE

    passages = turn.passages
    numbers = {int(number) for number in _CITATION_RE.findall(turn.answer)}
    cited = [passages[n - 1] for n in sorted(numbers) if 1 <= n <= len(passages)]
    return list({p.document.doc_id: p.document for p in cited or passages}.values())


def _topic_of(document, state) -> str | None:
    """The registry's topic for a document: its own, or the one its title names."""
    names = {known.name for known in state.topics or ()}
    return document.topic if document.topic in names else _topic_named(document.title, state)


def _a_tier_value(word: str) -> str:
    """A tier word as a document's tier spells it: "Policies" is policy, a "sop" a procedure."""
    value = word.casefold().replace("ies", "y").removesuffix("s")
    return "procedure" if value == "sop" else value


def _named_another(turn, document, state) -> bool:
    """Whether a turn named a document and not this one (eng3's 748/10689).

    This one's topic has to be in the line, whatever other topic is, by `_topic_named`'s
    test of a name: "what does the backup standard say about access control?" named the
    Backup Standard and Access Control both, and the matter asked about is no naming of a
    document (product's 748/10828). But the words that name this one can be another's:
    "the backup testing standard" isn't Backup, and "the incident response standard" isn't
    AI Risk Treatment & Incident Response. Its tier has to be there too, if it has a tier
    and the line named one. A tier word in the topic's own name isn't one anyone named.
    """
    from .retrieve import tokenize

    if not _names_a_document(turn, state):
        return False
    said = turn.resolved or turn.question
    topic = _topic_of(document, state)
    words = set(tokenize(said))
    how_much = None if topic is None else _how_much_it_names(topic, words)
    if how_much is None or _those_words_name_another(topic, how_much[0], words, state):
        return True
    own = {_a_tier_value(word) for word in re.findall(r"\w+", topic)}
    tiers = {_a_tier_value(tier.group()) for tier in _A_TIER_WORD.finditer(said)} - own
    return bool(document.tier and tiers and _a_tier_value(document.tier) not in tiers)


def _the_document_it_means(state):
    """The one document "it" is by what the last turn cited, or None (product's 748/10575).
    A turn that named that document means it too; one that named another leaves "it" to
    the rewrite, since the question and the answer disagree."""
    last = state.conversation.last
    if last is None:
        return None
    documents = _documents_cited_by(last)
    if len(documents) != 1 or _named_another(last, documents[0], state):
        return None
    return documents[0]


def asks_which_document(question: str, state) -> str | None:
    """The question to ask when "it" could be several documents, or None (product's
    748/10575: cited is naming, for one document), whatever the turn named."""
    request = _a_request_in(question, state)
    if request is None or request.reference:
        return None
    documents = _documents_cited_by(state.conversation.last)
    if len(documents) < 2:
        return None
    titles = ", ".join(document.title for document in documents)
    return f"That answer came from more than one document: {titles}. Which do you want to change?"


def _topic_spelled_at_the_start_of(words: str, state) -> str:
    """How `words` open with a topic's whole name, the longest there is, or ""."""
    spelled = [
        re.match(r"\s+".join(map(re.escape, topic.name.split())) + r"(?!\w)", words, re.IGNORECASE)
        for topic in state.topics or ()
    ]
    return max((found.group() for found in spelled if found), key=len, default="")


class _Request(NamedTuple):
    #: What's being changed, as written, and "" for a pronoun.
    reference: str
    rest: str


def _a_request_in(line: str, state) -> _Request | None:
    """The change request this line is, or None. This grammar is the whole of it (713):

        line      = verb [determiner] reference rest
        verb      = update | change | set | rewrite | edit | revise | amend | add
                  | remove | delete
        reference = topic tier        a topic's whole name and the tier straight after it,
                                      whatever the name's spelled with; more tiers may be
                                      joined on
                  | words tier        the words before the first tier name a topic
                                      (`_topic_named`); more tiers may be joined on
                  | topic             a topic's whole name, when it holds a tier word
                                      itself, or a tier follows some words after it, or
                                      the rest opens with a connective saying what it
                                      should become and then says something
                                      (`_A_CHANGE_CONNECTIVE`)
                  | pronoun           it, that, this, them, those or these, after a turn
                                      that cited a document or named one with a tier and
                                      a topic, when the rest says what it should say
                                      (`_says_the_change`) and the verb isn't "rewrite",
                                      which is about the last answer
        rest      = anything, in a line with no "?", and no "tell me" or question clause
                    (`_GOES_ON_TO_ASK`) after the reference

    Everything else is a question and goes on to the documents, "please update ..." and
    "can you update ..." included. That's the safe way to be wrong: a request read as a
    question loses nothing, where a question read as a request drafts a command nobody
    asked for. The other way costs little too, since the command writes nothing and its
    dry run is shown: "update my backup procedure notes" drafts, on the tier word.
    """
    opened = _A_CHANGE_VERB.match(line)
    if opened is None:
        return None
    after = line[opened.end() :]
    pronoun = _A_PRONOUN.match(after)
    if pronoun:
        reference, rest = "", after[pronoun.end() :]
        if (
            opened["verb"].casefold() == "rewrite"
            or not _says_the_change(rest)
            or (last := state.conversation.last) is None
            or not (_names_a_document(last, state) or _documents_cited_by(last))
        ):
            return None
    else:
        determiner = _A_DETERMINER.match(after)
        after = after[determiner.end() :] if determiner else after
        spelled = _topic_spelled_at_the_start_of(after, state)
        tier = _A_TIER_RIGHT_AFTER.match(after, len(spelled)) if spelled else None
        tiered = _WORDS_AND_A_TIER.match(after)
        if tier:
            reference = after[: tier.end()]
        elif tiered and _topic_named(after[: _A_TIER_WORD.search(after).start()], state):
            reference = tiered.group()
        else:
            reference = spelled
            following = after[len(reference) :]
            connective = _A_CHANGE_CONNECTIVE.match(following)
            if not reference or not (
                _A_TIER_WORD.search(reference)
                or _A_TIER_BESIDE_THE_NAME.match(following)
                or (connective and _says_something(following[connective.end() :]))
            ):
                return None
        rest = after[len(reference) :]
    if "?" in line or _TELL_ME.search(rest) or _GOES_ON_TO_ASK.search(rest):
        return None
    return _Request(reference, rest)


def _how_much_it_names(name: str, said: set) -> tuple[bool, int] | None:
    """Whether the words said name this topic, whole or by how many words, or None."""
    from .retrieve import tokenize

    terms = set(tokenize(name))
    shared = len(terms & said)
    if shared and (shared >= 2 or shared == len(terms)):
        return shared == len(terms), shared
    return None


def _those_words_name_another(topic: str, whole: bool, said: set, state) -> bool:
    """Whether the words naming this topic are another's (eng3's 748/10827 and 10841, product's
    10842): another topic named whole whose name holds this one's and is longer, or, when this
    one is named only in part, whose name holds every word of this one's that was said. Words
    are read as a set, so one in the matter asked about can complete a longer name: a Limit."""
    from .retrieve import tokenize

    own = set(tokenize(topic))
    for other in state.topics or ():
        how_much = _how_much_it_names(other.name, said)
        if how_much and how_much[0]:
            terms = set(tokenize(other.name))
            if terms > own or (not whole and own & said <= terms):
                return True
    return False


def _topic_named(words: str, state) -> str | None:
    """The one topic these words name, or None when none does or two tie.

    In full, or by two words of its name: "the access review standard" is Identity
    Lifecycle & Access Review. One word in common isn't naming: "the data backup
    policy" isn't Data Classification, and "the security policy" isn't Security
    Awareness. A whole name beats two words of another: "the incident response policy"
    is Incident Response, beside AI Risk Treatment & Incident Response.
    """
    from .retrieve import tokenize

    said = set(tokenize(words))
    named = []
    for topic in state.topics or ():
        how_much = _how_much_it_names(topic.name, said)
        if how_much:
            named.append((how_much, topic.name))
    if not named:
        return None
    named.sort(reverse=True)
    return named[0][1] if len(named) == 1 or named[1][0] < named[0][0] else None


#: Where what's being changed stops and what it's changed to starts.
_ENDS_THE_REFERENCE = re.compile(r"\b(?:to|so|that)\b|[:;.?!]", re.IGNORECASE)
#: Beside a tier, the words that add no document of their own.
_ONLY_JOINS = re.compile(
    r"\b(?:and|the|or|plus|then|also|well|as|along|with|together)\b|[,&/]", re.IGNORECASE
)


def _what_it_covers(request: _Request, state) -> tuple[str | None, list[str]]:
    """The topic and tiers a drafted command can say for this request.

    With no tiers the command covers the topic's every tier, and its dry run shows that,
    where a `--tiers` missing one the person named leaves it out and says nothing. So a
    tier named some way this didn't read ("policy & standard", "standard or procedure",
    or one with no value of its own, "sops") prints none. Another document's tier ("the
    access control policy and the backup standard") is no one topic's, so it prints neither.
    A tier word in a topic's own name ("Contingency Plan") isn't a tier anyone named.
    """
    reference, rest = request
    spelled = _topic_spelled_at_the_start_of(reference, state)
    whole = spelled and (spelled == reference or _A_TIER_RIGHT_AFTER.match(reference, len(spelled)))
    tiers_in = reference[len(spelled) :] if whole else reference
    found = list(_A_TIER_WORD.finditer(tiers_in))
    before_a_tier = tiers_in[: found[0].start()] if found else tiers_in
    topic = _topic_named(spelled if whole else before_a_tier, state)
    stop = _ENDS_THE_REFERENCE.search(rest)
    head = rest[: stop.start() if stop else None]
    more = _A_TIER_WORD.search(head)
    beside = [tiers_in[a.end() : b.start()] for a, b in pairwise(found)]
    for words in [*beside, head[: more.start()]] if more else beside:
        own = _ONLY_JOINS.sub(" ", words).strip()
        if own and _topic_named(own, state) != topic:
            return None, []
    named = {tier.group().casefold() for tier in found}
    if more or not named.issubset(_HISTORY_TIERS):
        return topic, []
    return topic, [tier for tier in _HISTORY_TIERS if tier in named]


def drafted_change(question: str, resolved: str, state) -> str | None:
    """Zardoz's answer to a request to change a document, or None if this isn't one.

    Zardoz never writes (`zardoz/__init__.py`), so a request to is answered with that
    sentence and the command that does it, for a person to read and run: the dry run,
    the macro refusal and the citation checks are all that command's. Whether it's a
    request is read from what was typed (`_a_request_in`), since the rewriter can make
    any follow-up read as one.

    The command is the person's own request made runnable, so nothing in it says what
    they didn't: `--instruction` is the typed words, always. A pronoun takes its subject,
    the topic and the tier, from the one document the last turn cited, or else from the
    rewrite when that is itself a request naming a document; the note above the draft
    shows the rewrite. A pronoun that could be several documents is no draft
    (`asks_which_document`). A topic it can't settle stays a placeholder, and so does a
    tree the session hasn't got. A topic it does settle is still a reading of the words:
    the dry run shows it.
    """
    from .corpus import DEFAULT_CONTENT_DIR

    request = _a_request_in(question, state)
    if request is None:
        return None
    if asks_which_document(question, state):
        return None
    subject = request
    document = None
    if not request.reference:
        rewritten = _a_request_in(resolved, state)
        subject = rewritten or request
        document = _the_document_it_means(state)
    topic, tiers = _what_it_covers(subject, state)
    if document is not None and (cited := _topic_of(document, state)):
        topic = cited
        tiers = [tier] if (tier := document.tier.casefold()) in _HISTORY_TIERS else []
    root = Path(state.content_dir or DEFAULT_CONTENT_DIR)
    words = [
        "policyforge edit-topic",
        "--topic-name " + (shlex.quote(topic) if topic else "<topic>"),
        "--content-dir " + (shlex.quote(root.as_posix()) if root.exists() else "<your tree>"),
    ]
    if tiers:
        words.append("--tiers " + ",".join(tiers))
    words.append("--instruction " + shlex.quote(question.strip()))
    lines = [
        "Zardoz never writes, so nothing has changed. To make this change yourself, "
        "run the command below. It calls your configured model, which a hosted model "
        "bills, and saves the planned edit under output/edits; it changes no document "
        "until you add --apply.",
        "",
        "  " + " ".join(words),
    ]
    if not topic:
        lines += ["", "`/topics` lists the topic names."]
    return "\n".join(lines)


def _route_by_name(question: str, provider) -> str:
    """The original router: one word, no arguments.

    Still here because most local models cannot be held to a schema, and a
    router that worked only on hosted ones would be a worse router than the
    one that was already here.
    """
    if provider is None:
        return route_offline(question)

    catalog = "\n".join(f"{name}: {skill.answers}" for name, skill in SKILLS.items())

    # A schema turns "did the model reply with exactly one word" from
    # something the prompt asks for into something the API guarantees.
    # Rule 2 of ROUTER_SYSTEM_PROMPT — never explain, never add
    # punctuation — exists only because that guarantee was unavailable;
    # where it is available the rule stops being load-bearing.
    #
    # Falls through to the prose path on any failure. Most local models
    # cannot enforce a schema, and a router that worked only on hosted
    # ones would be a worse router than the one already here.
    if provider is not None and getattr(provider, "supports_schema", lambda: False)():
        routed = _route_with_schema(question, catalog, provider)
        if routed is not None:
            return _held_to_its_rule(routed, question)

    try:
        response = effort.call(
            provider,
            # The call that least wants deliberation: one word from a closed
            # list, where thinking its way past `documents` is the failure.
            effort=effort.ROUTING,
            system=ROUTER_SYSTEM_PROMPT,
            prompt=f"ANALYSES\n\n{catalog}\n\nQUESTION\n\n{question.strip()}\n\nOne word.",
            temperature=0.0,
            # Room for a reasoning preamble plus one word. The shim retries a
            # truncation, but paying for that on every call would be silly.
            # See zardoz/budgets.py: how much preamble is enough depends on
            # the model, so this is tunable per run — and `effort` above is
            # the lever that should eventually make the budget unnecessary.
            max_tokens=ROUTING_TOKENS,
        )
    except TruncatedResponse:
        # Retried once already. Routing offline here would grade — and
        # answer — a cut-off reply as a decision about the question.
        raise
    except (SpendRefused, SpendStopped):
        # The ceiling refused it: the command ends here and says so (783).
        raise
    except Exception:  # noqa: BLE001 - a routing failure is not a session failure
        return route_offline(question)

    choice = response.text.strip().strip(".`").split()[0].lower() if response.text.strip() else ""
    return _held_to_its_rule(choice, question) if choice in SKILLS else NO_SKILL
