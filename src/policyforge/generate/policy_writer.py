"""Turns a synthesized topic (see synthesis/merge.py) plus org context
(industry, vendor stack, existing docs) into a drafted document at one of
three tiers, matching this project's document hierarchy:

    Policy > Standard > Procedure

- **Standard** (`generate_standard`) is the detailed, technical tier:
  every synthesized requirement, source-tagged back to the frameworks it
  came from, vendor-specific where the org context allows it. Audience:
  security/IT staff who implement and audit against it.
- **Policy** (`generate_policy`) is the brief, principle-level tier read by
  the whole organization, not just practitioners. It compresses the same
  synthesized requirements into a small number of plain-language
  commitments, drops framework/control citations entirely (that
  traceability lives in the Standard), and points to the Standard by name
  for anyone who needs the specifics.
- **Procedure** (`generate_procedure`) is one level *more* granular than the
  Standard tier, and is drafted from the Standard's requirements (536): it
  groups them into the workflows a practitioner runs and gives each the
  ordered steps the work takes. The draft tags each step with the
  requirement it carries out, and `generate` moves the tags into the
  document's frontmatter (`content/traceability.py`). Audience: the same
  security/IT staff as the Standard, but read while actually doing the task
  rather than while auditing against it.

Output contract: every generator here must return portable, well-formed
CommonMark markdown — no Obsidian wikilinks, no vault-relative-only paths.
This is the *canonical* output; export/confluence_exporter.py converts this
same markdown to Confluence storage format rather than generating
Confluence content independently. Getting this contract right is what
keeps both output formats correct.

Documents get `[Square-Bracket Placeholder]` placeholders wherever a detail
isn't available from the organization context below (a vendor, an owning
team, an exceptions contact) rather than inventing a specific name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from policyforge.llm.base import LLMProvider
from policyforge.llm.prompts import Prompt, register
from policyforge.org.roles import TEAM_ROLES, VENDOR_ROLES


@dataclass
class OrgContext:
    name: str
    industry: str
    vendors: list[str] = field(default_factory=list)
    #: The role-keyed profile, when config supplied one. Present means the
    #: generator is told what each tool is *for* rather than left to infer
    #: it, and the placeholders it writes are role labels that a
    #: deterministic pass can fill in afterwards.
    profile: object | None = None


@dataclass
class TopicContext:
    """Which topic a document is being drafted for, and who owns it.

    Sourced from the topic registry (`topics/registry.py`) and carried into
    the generated document through the synthesis file's frontmatter. Its
    whole job is to remove one specific placeholder: without an owner, every
    generator writes `[Responsible Team]` wherever the document has to name
    who performs a step or answers for the outcome, which is precisely the
    ownership question the "one topic, one team" model exists to settle.
    """

    name: str = ""
    owner: str = ""
    cadence: str = ""
    evidence: list[str] = field(default_factory=list)
    #: NIST's suggested actions for the AI RMF subcategories this topic
    #: anchors, from `synthesis.merge.playbook_actions` via the synthesis
    #: frontmatter. **Read by `generate_standard` only** (#301): a Policy's
    #: sentences are the organization's commitments and a Procedure's are
    #: instructions, so a voluntary suggestion reaching either becomes one.
    playbook: list[dict] = field(default_factory=list)
    #: The Policy this topic's Standard belongs to (22, part 2), from the
    #: synthesis frontmatter. Written into the Standard by `generate`, not
    #: asked of the model.
    policy: str = ""
    #: The segment a segment Procedure is for (#200 PR 2), a
    #: `segments.Segment`, or None. Read by `generate_procedure` only, and for
    #: wording only: what the Procedure requires comes from its segment's
    #: synthesis, never from the segment's name.
    segment: object | None = None
    #: The levels the topic anchors directly (934), from the synthesis
    #: frontmatter. Read by `generate_standard` only: the Standard is the
    #: tier whose tags `check` credits anchors from.
    direct_anchors: list[str] = field(default_factory=list)


#: The one sentence form a Standard uses for a Playbook subcategory (#301).
#: One constant, read by the prompt below and by the test that runs a sentence
#: in this form through the #309 gate, so the two cannot disagree again: the
#: first wording, "Among the N actions NIST suggests ...", began with "Among",
#: the gate reads the subject from the sentence start, and a measured run
#: flagged every compliant sentence (17 of 17).
PLAYBOOK_SENTENCE_FORM = "NIST suggests, among its N actions for <subcategory>, ..."

#: Every label a role placeholder may take, as the Procedure prompt lists them
#: (607; 80's ruling 8821): the vocabulary's own, so each one the model writes
#: is a bracket the fill pass can fill. Separated by ";" since "Governance,
#: Risk and Compliance" holds a comma. The prompt states them as names a
#: placeholder may take, never as tools or teams the organization has:
#: `render_for_prompt` lists only those it declared, and that stays.
ROLE_PLACEHOLDER_LABELS = "; ".join(
    role.label for role in (*VENDOR_ROLES.values(), *TEAM_ROLES.values())
)

#: How several Playbook actions share one tag. **Every part names the
#: framework** (#301): the gate and the traceability reader split a merged
#: tag on "|" and read each part alone, so a part written as the shorthand
#: "Govern 1.1 Action 2" is not a Playbook citation to either of them. glm
#: wrote that shorthand in 17 of 17 sentences of one Standard when this rule
#: said only "separated by |", and the gate saw none of the 17.
PLAYBOOK_MERGED_TAG_EXAMPLE = (
    "[NIST AI RMF Playbook Govern 1.1 Action 1 | NIST AI RMF Playbook Govern 1.1 Action 2]"
)


_STANDARD_SYSTEM_PROMPT = register(
    Prompt(
        name="generate.standard",
        # 7: the tag form the user confirmed, and no quoted source text (#17).
        # 8: an undecided parameter's `{key}` goes onto its placeholder (240).
        # 9: the example key is a shape no catalog has (80's ruling, 7005).
        # 10: no example key at all: one was copied into invented braces
        # (80's ruling on the re-run, 7025).
        # 11: never a token in backticks (80's ruling on the graded run, 7283).
        # 12: NIST is each Playbook sentence's subject; no label before it, no
        # tagged follow-on sentence (889: 685's refused drafts).
        version=12,
        text=f"""You are a compliance policy drafting engine. \
Turn a set of already-synthesized, source-tagged requirement statements \
into a formal information security STANDARD document for one \
organization.

Rules:
- Output portable, well-formed CommonMark markdown only: a single '#'
  document title, '##' sections, no Obsidian-style [[wikilinks]], no
  vault-relative-only paths, properly closed code fences, well-formed
  tables. This markdown must render correctly unmodified on GitHub, in a
  plain text editor, or pasted into Confluence.
- Every requirement in the input must be reflected in the output — do not
  drop or water down a requirement, and do not add requirements that
  weren't in the input.
- Keep each requirement's inline source tag, so the document stays
  traceable back to the frameworks it was drawn from, and write it in this
  form: `[HITRUST 11.a, 11.c | NIST IR-1, IR-8 | ARC-AMPE]`. List NIST SP
  800-53 ids once, under `NIST`. Name a tailoring of 800-53 (ARC-AMPE,
  FedRAMP, GovRAMP) with no ids, unless it adds an enhancement the tag
  doesn't cite under `NIST` (e.g. `[NIST RA-5 | ARC-AMPE RA-5(11)]`). Other
  frameworks keep their own ids. Never drop a cited id.
- Don't quote the source frameworks' wording: each section's cited
  requirements are added below it, from the catalogs, after drafting.
- A requirement tagged `[NIST AI RMF Playbook ...]` is NIST's voluntary
  suggestion, not a requirement. Write it as NIST suggesting the action
  ("NIST suggests ..."), keep its tag, and never give that sentence "must",
  "shall", "is required to" or any other obligation: this overrides the
  formal-language rule for these sentences only. If the organization adopts
  the action as its own requirement, say so in a SEPARATE sentence that does
  not carry the Playbook tag. NEVER put a Playbook tag on a heading, not even
  merged with another framework's tag: this overrides any rule that places
  tags on headings. Put it only on the "NIST suggests ..." sentence inside
  the section.
- If the input has a "NIST AI RMF Playbook" block, write exactly ONE
  sentence per subcategory in it, framed as NIST suggesting: \
"{PLAYBOOK_SENTENCE_FORM}" \
with N the count the block
  gives. Restate only what the actions you cite say, and cite every action
  you draw on with its tag. Several may share one tag, separated by "|",
  but EVERY part names the framework in full:
  `{PLAYBOOK_MERGED_TAG_EXAMPLE}`, never a
  part that starts at the subcategory.
  No Playbook action becomes a requirement of the organization.
- EVERY sentence that carries a Playbook tag starts with NIST as its
  subject, as "NIST suggests ..." does. Nothing goes before it: no label
  such as "Voluntary NIST guidance:" or "Informative guidance (not
  requirements):", and no list of imperatives under one ("Document ...",
  "Review ..."). A further sentence about the same actions is NIST's too
  ("NIST also suggests ..."), never "These would address ..." or "The
  second is ...". One sentence per subcategory avoids both.
- Where a requirement is vendor/tool-specific: if the tool list below fills
  that role, use that tool's actual name. If not, write the role itself in
  square brackets (`[Identity Provider]`, `[Ticketing System]`, `[Backup
  System]`) rather than naming a product the organization has not said it
  uses. Write the role exactly as it is worded in the list below where one
  applies — those labels are substituted automatically afterwards.
- Write in formal policy language ("must", "shall"), addressed to the
  security/IT staff who implement and audit against this document, not to
  a generic reader.
- Do not add a discretionary qualifier ("as appropriate", "where
  feasible", "as needed", "if possible", "should consider") that the input
  requirement does not contain: a requirement stated without conditions
  stays without conditions, because a qualifier turns it into something an
  auditor cannot test. Where the input requirement carries one — frameworks
  do, e.g. "establish (and implement as needed)" — keep it exactly.
  Dropping it states an obligation stricter than the rule being cited,
  which misstates it just as badly as weakening it.
- Never state a frequency, deadline, duration or count that is not given
  in the input requirements or in the organization context below — no
  "within 5 business days", "annually", "after 30 days" of your own. Where
  the document needs a value nobody has given you, write a square-bracket
  placeholder naming the missing decision (`[Review Frequency]`,
  `[Remediation Deadline]`), the same way an undecided `[Assignment: ...]`
  value stays undecided. An invented number reads exactly as authoritative
  as the requirement beside it, and nobody has agreed to it.
  Where the input requirement's placeholder is followed at once by a key in
  braces, write that same key, in its braces, right after the closing
  bracket of the placeholder you write, with no space between. Copy the key
  exactly as the input writes it. Never write a key the input doesn't
  carry, and never add one to a placeholder of your own.
  Write the placeholder and its key as plain text, never inside backticks
  or other code formatting: a placeholder in code is not read as a
  decision, so a value decided later can't be written into it.
""",
    )
)

_POLICY_SYSTEM_PROMPT = register(
    Prompt(
        name="generate.policy",
        version=1,
        text="""You are a compliance policy drafting engine. \
Turn a set of already-synthesized, source-tagged requirement statements \
into a short, plain-language information security POLICY document for one \
organization. Unlike the Standard document these requirements also feed,
a Policy is read by the entire organization — most readers have no
compliance background and will never see a framework control ID.

Rules:
- Output portable, well-formed CommonMark markdown only: a single '#'
  document title, followed by these '##' sections in this exact order:
  Purpose, Scope, Policy Statements, Roles & Responsibilities, Exceptions,
  Related Standards, Enforcement. No Obsidian-style [[wikilinks]], no
  vault-relative-only paths.
- Purpose: 1-2 sentences, plain language, on why this policy exists.
- Scope: 1-2 sentences naming who/what it applies to.
- Policy Statements: this is the section you must compress the hardest.
  Merge the source requirements into a SHORT list of high-level,
  plain-language commitments — far fewer bullets than the number of source
  requirements you were given. Each bullet is one organizational
  commitment a non-technical employee could read once and remember, not a
  restatement of one technical control. Never cite a framework or control
  ID here. Do not shorten each source requirement 1:1 into its own bullet
  — genuinely merge related requirements together. If you find yourself
  writing more than a handful of bullets, you haven't compressed enough;
  go back and merge further.
- Roles & Responsibilities: 1-2 sentences on who owns and enforces this
  policy.
- Exceptions: 1-2 sentences on how someone requests an exception.
- Related Standards: name the Standard document given below by its title —
  this is where a reader goes for the technical specifics, and it's the
  only place framework/control traceability needs to live from here on.
- Enforcement: one sentence on the consequence of a violation.
- Never invent a specific fact (a named team, a named contact, a specific
  consequence) that isn't given to you below or in the source requirements.
  Where a detail is missing, use a square-bracket placeholder in the same
  style as vendor placeholders, e.g. `[Security Team]` or
  `[Policy Owner Title]`, rather than making one up.
""",
    )
)


_PROCEDURE_SYSTEM_PROMPT = register(
    Prompt(
        name="generate.procedure",
        # 5: an undecided parameter's `{key}` goes onto its placeholder (240).
        # 6: never a composed key, and the example key is a shape no catalog
        # has (80's ruling on 240's evaluation, 7005). 7: no example key at
        # all: one was copied into invented braces (80's ruling, 7025).
        # 8: never a token in backticks (80's ruling on the graded run, 7283).
        # 9: one section per workflow, as many steps as the work needs, drafted
        # from the Standard's requirements; no Playbook input (536).
        # 10: a role placeholder takes only a vocabulary label, all of them
        # listed as names, not as tools the organization has (607, 8821).
        # 11: an undeclared one is bracketed every time, never a plain noun;
        # 10's list alone brought back prose naming undeclared systems (8841).
        version=11,
        text=f"""You are a compliance policy drafting engine. \
Turn an existing Standard's source-tagged requirements into a formal \
information security PROCEDURE document for one organization — the \
operational instructions a practitioner follows to carry those requirements \
out. This is one level MORE granular than the Standard, not a summary of it.

Rules:
- Output portable, well-formed CommonMark markdown only: a single '#'
  document title, followed by these '##' sections in this exact order:
  Purpose, Scope, Prerequisites, Procedure Steps, Roles & Responsibilities,
  Related Standard. No Obsidian-style [[wikilinks]], no vault-relative-only
  paths, properly closed code fences, well-formed tables.
- Purpose: 1-2 sentences on what executing this procedure accomplishes.
- Scope: 1-2 sentences naming who performs it and on what systems.
- Prerequisites: access, tools, or approvals needed before starting, as a
  bullet list. For a tool not given below, follow the role placeholder rule
  further down rather than inventing a name.
- Procedure Steps: organise the work by WORKFLOW, not by requirement. Group
  the input requirements into the operational workflows a practitioner
  actually runs, and write one '###' subsection per workflow, named for
  the work (for incident response, for example: maintaining the plan;
  detection and triage; containment, eradication and recovery; notification
  and reporting; training and exercises; post-incident review). Take the
  workflows from the requirements you are given, not from this example.
  Open each workflow with one sentence naming the role that performs it,
  then give a numbered list of its steps in the order they are done.
- Write as many steps as the work takes, and no more: a workflow that runs
  from first alert to closure takes many steps, a periodic review takes few.
  Never pad or trim a workflow to match the length of another.
- Each step is one action the performer takes and can verify: what to do,
  in which tool or system, the record it produces (a ticket, a log entry, a
  signed form), and the condition for moving to the next step. Address the
  performer directly in the imperative ("Open an incident ticket in ...",
  "Confirm the host is isolated ..."); the role is named once at the head of
  the workflow, never repeated as "Have <team> ..." on every step.
- Every requirement in the input must be carried out by at least one step;
  do not drop or water down a requirement. A workflow carries several
  requirements, and a step may carry more than one.
- Copy each requirement's source tag (e.g. `[NIST 800-53 IA-5 | GovRAMP
  IA-5]`) exactly as the input writes it onto the end of the step that
  carries the requirement out, or onto the workflow's heading when the whole
  workflow does. Never reword, merge or invent a tag. PolicyForge reads
  each tag to record which requirement each step carries out, then removes
  the tags from the text, so do not add a Traceability or citations section.
- Steps invite deadlines. Never state a frequency, deadline, duration or count that is not given
  in the input requirements or in the organization context below — no
  "within 5 business days", "annually", "after 30 days" of your own. Where
  the document needs a value nobody has given you, write a square-bracket
  placeholder naming the missing decision (`[Review Frequency]`,
  `[Remediation Deadline]`), the same way an undecided `[Assignment: ...]`
  value stays undecided. An invented number reads exactly as authoritative
  as the requirement beside it, and nobody has agreed to it.
  Where the input requirement's placeholder is followed at once by a key in
  braces, write that same key, in its braces, right after the closing
  bracket of the placeholder you write, with no space between. Copy the key
  exactly as the input writes it. Never write a key the input doesn't
  carry, and never add one to a placeholder of your own.
  Write the placeholder and its key as plain text, never inside backticks
  or other code formatting: a placeholder in code is not read as a
  decision, so a value decided later can't be written into it.
- Copy a key exactly as it appears in the requirement; never compose or
  infer one. A placeholder whose requirement carries no key carries none.
- Where a step is vendor/tool-specific: if the organization's vendor list
  below fills that role, use that tool's actual name and its real UI/CLI
  actions where you can reasonably infer them. If not, write the role itself
  in square brackets (`[Identity Provider]`, `[Ticketing System]`) rather
  than naming a real product or inventing specific UI steps for it.
- A role placeholder takes ONLY one of these labels, written exactly as
  here: {ROLE_PLACEHOLDER_LABELS}.
  These are the names a placeholder may take. They are NOT tools or teams
  the organization has: any it has are listed below with their names.
  When a step uses one of these systems or teams and it is not listed
  below, write its label in brackets every time it appears, never as a
  plain noun: "send the alert to the [Log Management Platform]", never
  "send the alert to the log management platform"; "escalate to [Security
  Operations]", never "escalate to security operations". A label word that
  names an activity or a topic rather than a system or team ("each type of
  remote access") stays plain.
  Where no label fits a system, team or document, name it in plain words
  without brackets ("the form that records the request"); never invent a
  bracketed name of your own. Square brackets are for these labels, a
  missing decision (the rule above) and the source tags, nothing else.
- Roles & Responsibilities: 1-2 sentences on who is authorized to perform
  these steps and who reviews/approves exceptions.
- Related Standard: name the Standard document given below by its title —
  that document is where the *why* and the full requirement text live.
- Write in direct, imperative operational language ("Open the console and
  verify...", "Set the value to..."), addressed to the practitioner
  executing the procedure, not to an auditor.
""",
    )
)


def _render_org(org: OrgContext) -> str:
    """The organization block, from the role-keyed profile where there is one.

    The legacy branch is what a flat `vendors:` list has always produced, and
    it stays because config files in the wild use it.
    """
    if org.profile is not None:
        from policyforge.org.context import render_for_prompt

        return render_for_prompt(org.profile)

    lines = [f"Organization: {org.name}", f"Industry: {org.industry}"]
    if org.vendors:
        lines.append(f"Known vendors/tools: {', '.join(org.vendors)}")
    else:
        lines.append(
            "Known vendors/tools: none supplied — write the role in square "
            "brackets ([Identity Provider], [Ticketing System]) wherever the "
            "document needs to name a system."
        )
    return "\n".join(lines)


def _render_playbook(topic: TopicContext | None) -> str:
    """The Standard's Playbook block, or "" when the topic has none.

    Never part of `_render_context`, which every tier shares: leaving the
    Playbook out of the Policy and the Procedure is done by never giving it
    to them, not by removing it afterwards (80's ruling on #301).
    """
    if topic is None or not topic.playbook:
        return ""
    lines = [
        "NIST AI RMF Playbook -- NIST's VOLUNTARY suggested actions for this topic's "
        "AI RMF subcategories. These are suggestions, not requirements.",
        "",
    ]
    for entry in topic.playbook:
        actions = entry.get("actions") or []
        lines.append(f"Subcategory {entry.get('subcategory')} ({len(actions)} actions):")
        for action in actions:
            lines.append(f"- {action.get('text')} [NIST AI RMF Playbook {action.get('id')}]")
        lines.append("")
    return "\n".join(lines).rstrip()


def _render_context(org: OrgContext, topic: TopicContext | None) -> str:
    """Org context, plus topic ownership when the registry supplied it."""
    block = _render_org(org)
    if topic is None or not topic.owner:
        return block

    lines = [block, ""]
    if topic.name:
        lines.append(f"Topic: {topic.name}")
    lines.append(
        f"Owning team: {topic.owner} — this team is accountable for this process end "
        "to end. Name it wherever the document must say who performs a step, who "
        "reviews, or who answers for the outcome. Do not write [Responsible Team], "
        "[Owning Team] or similar placeholders for that role; you have the answer. "
        "Other teams may appear as participants in individual steps, but "
        f"{topic.owner} owns the process and its handoffs."
    )
    if topic.cadence:
        lines.append(
            f"Cadence: {topic.cadence} — use this where the document states how often "
            "the process runs, instead of a placeholder frequency."
        )
    if topic.evidence:
        lines.append(
            "Evidence this process is expected to produce: "
            + "; ".join(topic.evidence)
            + ". Reference these artifacts where the document describes what is "
            "recorded or retained."
        )
    return "\n".join(lines)


def parent_policy_name(policy: str) -> str:
    """The registry's Policy as a Standard names it: ` Policy` is added where
    the name has no word `policy`. Empty for no Policy. One spelling, used by
    `parent_policy_sentence` and by the canned blocks (537)."""
    name = policy.strip()
    if name and not re.search(r"\bpolicy\b", name, re.IGNORECASE):
        name = f"{name} Policy"
    return name


def parent_policy_sentence(policy: str) -> str:
    """The one sentence a Standard says about its parent Policy (22, part 2;
    80's 5919), or that it has none."""
    name = parent_policy_name(policy)
    if not name:
        return "This Standard has no parent Policy."
    return f"This Standard implements the {name}."


_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ATX_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s|$)")
_SETEXT_RE = re.compile(r"^\s{0,3}(=+|-+)\s*$")


def with_parent_policy(markdown_text: str, policy: str) -> tuple[str, bool]:
    """`markdown_text` with `parent_policy_sentence` as the first paragraph
    after its title, and whether it had one.

    The title is the document's first heading outside a code fence, when that
    is a level-one heading, written `# Title` or underlined with `===`. A
    draft whose first heading is another level (a model that titled with
    `##`) has no title to follow: the sentence is then its first line, and
    the caller says so, so the sentence is never silently missing (1d on PR
    439). Nothing else is touched, and the sentence carries no citation tag.
    """
    lines = markdown_text.split("\n")
    sentence = parent_policy_sentence(policy)
    fence = ""
    for index, line in enumerate(lines):
        opened = _FENCE_RE.match(line)
        if fence:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        end = None
        atx = _ATX_RE.match(line)
        if atx:
            level = len(atx.group(1))
            end = index if level == 1 else -1
        elif (
            line.strip()
            and index + 1 < len(lines)
            and (underline := _SETEXT_RE.match(lines[index + 1]))
        ):
            end = index + 1 if underline.group(1).startswith("=") else -1
        if end is None:
            continue
        if end == -1:
            break
        rest = lines[end + 1 :]
        while rest and not rest[0].strip():
            rest = rest[1:]
        return "\n".join([*lines[: end + 1], "", sentence, "", *rest]), True
    return "\n".join([sentence, "", *lines]), False


def extract_title(markdown_text: str) -> str:
    """Pull the document title out of a generated document's leading '# '
    heading — used to have a Policy reference its Standard by name without
    requiring the caller to retype it."""
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    raise ValueError("No '# ' title heading found in markdown_text.")


def _standard_prompt(topic_synthesis: str, org: OrgContext, topic: TopicContext | None) -> str:
    from policyforge.topics.anchoring import direct_anchor_block

    playbook = _render_playbook(topic)
    direct = topic.direct_anchors if topic is not None else []
    return (
        f"{_render_context(org, topic)}\n\n"
        f"Synthesized requirements:\n\n{topic_synthesis}\n\n"
        + (f"{playbook}\n\n" if playbook else "")
        + (f"{direct_anchor_block(direct)}\n\n" if direct else "")
        + "Draft the Standard document per the rules above."
    )


def generate_standard(
    topic_synthesis: str,
    org: OrgContext,
    provider: LLMProvider,
    *,
    topic: TopicContext | None = None,
    org_actors: tuple[str, ...] = (),
    max_tokens: int | None = None,
) -> str:
    """Draft a Standard. For an AI topic, its Playbook sentences are checked
    and repaired before it is returned, or `PlaybookRepairFailed` is raised
    (#301): a Standard `policyforge check` would reject is not handed back.
    `org_actors` are the organization's names, as `check` reads them.
    `max_tokens` is the first budget the caller sized from the step (945);
    `LONG_DOCUMENT_TOKENS` when none is given."""
    if not topic_synthesis.strip():
        raise ValueError("topic_synthesis is empty — nothing to draft a document from.")

    prompt = _standard_prompt(topic_synthesis, org, topic)
    from policyforge.generate import document_shape
    from policyforge.llm import effort

    response = effort.call(
        provider,
        effort=effort.DRAFTING,
        system=_STANDARD_SYSTEM_PROMPT,
        shape=document_shape.flaw,
        prompt=prompt,
        temperature=0.2,
        max_tokens=max_tokens or LONG_DOCUMENT_TOKENS,
    )
    document = effort.document_text(response, what="Standard")
    if topic is not None and topic.playbook:
        from policyforge.generate.playbook_repair import repair_standard

        actors = tuple(dict.fromkeys(a for a in (org.name, *org_actors) if a))
        document = repair_standard(document, topic.playbook, provider, actors)
    return document


#: A Standard or a Procedure. From the first 20-topic cost run
#: (glm-5.3-flash, 2026-09-17): at 8192, Standards ran a median of 4,149
#: output tokens with p90 8,088 and two of twenty cut off at the ceiling;
#: Procedures a median of 4,065, p90 7,966, two of twenty cut off. A p90
#: at the budget means one document in ten was about to be truncated, so
#: the budget is doubled; `llm/effort.py` retries once with a larger one.
#:
#: Doubled again to 32768 by #3, measured uncensored (the first budget at
#: 32768, the 8x re-send off; docs/measurements/epochs.md epoch 25). Standards for five
#: topics needed at most 9,110 tokens on glm, 25,386 on sonnet-5 and 24,070
#: on opus-5.5, so 3 of 5 sonnet and 2 of 5 opus Standards were cut off at
#: 16384 and paid for twice. Across 25 topics at 16384 with the retry, every
#: opus Procedure's first attempt was cut off (5 of 5), and one glm Standard
#: needed 27,666. Every uncensored final measured fits under 32768, except
#: deepseek's reasoning runaways, which no budget fixes. n = 5 per model at
#: 32k, plus those 25 topics: re-check if the prompts or topics change. The
#: budget is a ceiling, not a charge: a model is billed for what it writes.
#: Clamped to a model's published ceiling where one is known (`llm/ceiling.py`).
LONG_DOCUMENT_TOKENS = 32768
#: A Policy compresses the Standard rather than enumerating it: same run,
#: median 582, maximum 1,104, none cut off.
POLICY_TOKENS = 4096


def _policy_prompt(
    topic_synthesis: str, org: OrgContext, standard_title: str, topic: TopicContext | None
) -> str:
    return (
        f"{_render_context(org, topic)}\n\n"
        f"This policy's implementing Standard document is titled: "
        f"{standard_title!r}\n\n"
        "Synthesized requirements (the Standard above is built from these "
        "in full detail; you must compress them, not enumerate them):\n\n"
        f"{topic_synthesis}\n\n"
        "Draft the Policy document per the rules above."
    )


def generate_policy(
    topic_synthesis: str,
    org: OrgContext,
    provider: LLMProvider,
    *,
    standard_title: str,
    topic: TopicContext | None = None,
    max_tokens: int | None = None,
) -> str:
    if not topic_synthesis.strip():
        raise ValueError("topic_synthesis is empty — nothing to draft a document from.")
    if not standard_title.strip():
        raise ValueError(
            "standard_title is required so the Policy's Related Standards "
            "section can name what it points to."
        )

    prompt = _policy_prompt(topic_synthesis, org, standard_title, topic)
    from policyforge.generate import document_shape
    from policyforge.llm import effort

    response = effort.call(
        provider,
        effort=effort.DRAFTING,
        system=_POLICY_SYSTEM_PROMPT,
        shape=document_shape.flaw,
        prompt=prompt,
        temperature=0.2,
        max_tokens=max_tokens or POLICY_TOKENS,
    )
    return effort.document_text(response, what="Policy")


def _segment_line(topic: TopicContext | None) -> str:
    """The segment a Procedure is for, said for wording only (80's spec, 6990
    section 3), or "" for a topic's one Procedure, whose prompt is unchanged."""
    segment = getattr(topic, "segment", None) if topic is not None else None
    if segment is None:
        return ""
    classes = ", ".join(segment.classes)
    held = f", which holds {classes} data" if classes else ""
    return (
        f"Segment: this Procedure is for the {segment.name}{held}. Name it where a step "
        "says where it applies. It adds no requirement: every step comes from the "
        "requirements below, which are this segment's.\n\n"
    )


def _procedure_prompt(
    requirements: str, org: OrgContext, standard_title: str, topic: TopicContext | None
) -> str:
    return (
        f"{_render_context(org, topic)}\n\n"
        + _segment_line(topic)
        + f"This procedure operationalizes the Standard document titled: "
        f"{standard_title!r}\n\n"
        "The Standard's requirements, under its section headings (group them "
        "into workflows and carry each out in steps, per the rules above):\n\n"
        f"{requirements}\n\n"
        "Draft the Procedure document per the rules above."
    )


def generate_procedure(
    requirements: str,
    org: OrgContext,
    provider: LLMProvider,
    *,
    standard_title: str,
    topic: TopicContext | None = None,
    max_tokens: int | None = None,
) -> str:
    """Draft a Procedure from its Standard's requirements. `max_tokens` is the
    first budget the caller sized from the step (945); `LONG_DOCUMENT_TOKENS`
    when none is given.

    `requirements` is `procedure_input.procedure_input(...).text`: the
    Standard's cited passages under its section headings (536). The evals
    runner still passes a synthesis, which has the same tagged-bullet shape.
    """
    if not requirements.strip():
        raise ValueError("requirements is empty — nothing to draft a document from.")
    if not standard_title.strip():
        raise ValueError(
            "standard_title is required so the Procedure's Related Standard "
            "section can name what it operationalizes."
        )

    prompt = _procedure_prompt(requirements, org, standard_title, topic)
    from policyforge.generate import document_shape
    from policyforge.llm import effort

    response = effort.call(
        provider,
        effort=effort.DRAFTING,
        system=_PROCEDURE_SYSTEM_PROMPT,
        shape=document_shape.flaw,
        prompt=prompt,
        temperature=0.2,
        max_tokens=max_tokens or LONG_DOCUMENT_TOKENS,
    )
    return effort.document_text(response, what="Procedure")


def drafting_request(
    tier: str,
    text: str,
    org: OrgContext,
    *,
    standard_title: str,
    topic: TopicContext | None = None,
) -> tuple[str, str, int]:
    """The (system, prompt, max_tokens) of the request that drafts `tier` from
    `text`, the same one its generator sends, for a spend estimate (727)."""
    if tier == "policy":
        return (
            _POLICY_SYSTEM_PROMPT,
            _policy_prompt(text, org, standard_title, topic),
            POLICY_TOKENS,
        )
    if tier == "procedure":
        return (
            _PROCEDURE_SYSTEM_PROMPT,
            _procedure_prompt(text, org, standard_title, topic),
            LONG_DOCUMENT_TOKENS,
        )
    return _STANDARD_SYSTEM_PROMPT, _standard_prompt(text, org, topic), LONG_DOCUMENT_TOKENS
