"""`policyforge build`: one command that rebuilds a program from its registry
and skips every step whose inputs have not changed (392; 80's spec, 7106).

A build is `map`, then per registry topic `synthesize`, then the Standard, the
Procedure and the Policy, in dependency order. Each step's inputs are stamped in
the document it wrote (`generated_by.inputs_sha256` and `inputs`, 392 part 1),
so the plan compares what a step would be made from now with what its document
says it was made from. Nothing is kept in a side database.

**What is decided here, and from what.** A step is `run` when its document is
missing, carries no recorded inputs (written before they were stamped), or its
inputs differ; `skip` when they are equal; `held` when its document has been
edited by hand since it was generated, which `build` never overwrites. A step
whose upstream step will run is `run` without comparing: what the upstream
writes is not known until it has written it. Only the steps `build` would run
are estimated (by the spend planner), and a run above the ceiling is
refused before any request.

The model calls themselves are `synthesize` and `generate`, run in-process; this
module decides which, in what order, and says why.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _DEFAULT_HISTORY_DIR,
    _DEFAULT_SYNTHESIS_DIR,
    RegistryPath,
    _content_dir,
    budgeted,
    cant_hold,
    carried,
    controls_option,
    load_config,
    max_cost_option,
    reads_catalogs_once,
    say,
)
from policyforge.llm.boundary import BoundaryViolation
from policyforge.llm.refusal import format_refusal

RUN, SKIP, HELD, DONE, FAILED, NOT_RUN = "run", "skip", "held", "done", "failed", "not run"

#: The tiers, in the order a topic's documents are built.
TIERS = ("standard", "procedure", "policy")


@dataclass
class Step:
    """One line of the plan."""

    kind: str  # map | synthesize | standard | procedure | policy
    subject: str  # the topic or Policy name; "" for map
    path: Path | None
    action: str = RUN
    reason: str = ""
    #: What the step would be made from now (None where it can't be known yet).
    inputs: dict[str, str] | None = None
    #: The estimate's pieces: (input tokens, max output tokens), or None.
    tokens: tuple[int, int] | None = None
    #: The steps whose output this one reads: if any runs, this one runs.
    needs: list[Step] = field(default_factory=list)
    #: What refused the step before a request left, where that is why it didn't run.
    refusal: Exception | None = None
    #: Set when `--rebuild` replaces a synthesis a person edited: the old text is
    #: kept in history first.
    replaces_edit: bool = False
    #: The segment a segment synthesis or segment Procedure is for (#200), "" for
    #: a topic's own steps. `subject` stays the topic.
    segment: str = ""
    #: How a `run` step ended, as the build's closing list says it (889): DONE, or
    #: why its document wasn't written. "" for one the build never reached.
    outcome: str = ""

    @property
    def label(self) -> str:
        if self.segment and self.kind == "synthesize":
            return f"synthesize {self.subject} --segment {self.segment}"
        if self.segment:
            return f"{self.kind} {self.subject} ({self.segment})"
        return f"{self.kind} {self.subject}".strip()


# ---------------------------------------------------------------------------
# comparing what a document says with what a step would be made from now
# ---------------------------------------------------------------------------


def _short(value: str) -> str:
    """A hash as `ab12…`, anything else as written."""
    return f"{value[:4]}…" if re.fullmatch(r"[0-9a-f]{64}", value or "") else str(value)


def describe_change(recorded: dict[str, str], now: dict[str, str]) -> str:
    """Which inputs differ between a document's record and the present, named so
    a skip's opposite can say why: `catalog hipaa-security-rule changed (f103… ->
    9a2c…)`, `model changed (a -> b)`."""
    parts = []
    for key in sorted(set(recorded) | set(now)):
        before, after = recorded.get(key), now.get(key)
        if before == after:
            continue
        name = key.split(":", 1)[-1] if ":" in key else key
        kind = key.split(":", 1)[0] if ":" in key else ""
        subject = f"{kind} {name}" if kind in ("catalog", "source") else name
        if before is None:
            parts.append(f"{subject} is new")
        elif after is None:
            parts.append(f"{subject} is gone")
        else:
            parts.append(f"{subject} changed ({_short(before)} -> {_short(after)})")
    return "; ".join(parts) or "inputs differ"


def _stamped(metadata: dict) -> tuple[str | None, dict[str, str]]:
    from policyforge.content.inputs import INPUTS, INPUTS_SHA256
    from policyforge.content.provenance import read_generated_by

    block = read_generated_by(metadata or {})
    inputs = block.get(INPUTS)
    return block.get(INPUTS_SHA256), dict(inputs) if isinstance(inputs, dict) else {}


def _when(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


def _compare(step: Step, recorded_sha: str | None, recorded: dict, now: dict) -> None:
    """Set `step.action` and `.reason` from a document's record and the present."""
    from policyforge.content.inputs import recorded_under_new_names, stamp_matches

    if recorded_sha is None:
        step.action, step.reason = RUN, "no recorded inputs (written before they were stamped)"
    elif stamp_matches(recorded_sha, now):
        step.action = SKIP
        step.reason = f"inputs unchanged ({recorded_sha[:4]}…, {_when(step.path)})"
    else:
        step.action, step.reason = RUN, describe_change(recorded_under_new_names(recorded), now)


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------


def _slug(topic: str) -> str:
    """The file stem `synthesize` gives a topic."""
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")


def _probe_synthesis(
    ctx,
    *,
    topic,
    topics_path,
    controls_paths,
    crosswalk_path,
    parameters_path,
    out_dir,
    segment="",
):
    """What `synthesize` would stamp for one topic, and the size of its request,
    from the command itself (`--inputs-only`): the same code path as the run, so
    the two can't disagree about what the inputs are."""
    from policyforge.cli.documents import synthesize_cmd

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ctx.invoke(
                synthesize_cmd,
                topic_name=topic,
                topics_path=topics_path,
                topic=None,
                nist_controls=None,
                controls_paths=controls_paths,
                crosswalk_path=crosswalk_path,
                parameters_path=parameters_path,
                out_dir=out_dir,
                segment_slug=segment or None,
                inputs_only=True,
                max_cost=None,
            )
    except (click.ClickException, BoundaryViolation, SystemExit) as exc:
        # A refused catalog is a step the plan can't make, not the end of the
        # plan: the other steps are still worth printing (642).
        message = (
            exc.format_message()
            if isinstance(exc, click.ClickException)
            else str(exc)
            if isinstance(exc, BoundaryViolation)
            else (
                err.getvalue().strip()
                or out.getvalue().strip()
                or "no controls found for this topic"
            )
        )
        raise _Unplannable(
            message.strip().splitlines()[-1] if message.strip() else "failed"
        ) from exc
    except UnicodeEncodeError as exc:
        # A lone surrogate, which YAML's own escape can write in a name. The stamp hashes
        # the request as UTF-8 and the document is written in it, so this topic can't be
        # built, and that's no reason to lose the others (795).
        raise _Unplannable(cant_hold(exc)) from exc
    lines = [ln for ln in out.getvalue().splitlines() if ln.startswith("{")]
    if not lines:
        raise _Unplannable("synthesize reported no inputs")
    return json.loads(lines[-1])


class _Unplannable(Exception):
    """A step that can't be planned (and so can't be run): its reason."""


def _refusal_of(exc: BaseException | None) -> Exception | None:
    """`exc`, or what an `_Unplannable` was raised from, if it is a refusal."""
    from policyforge.llm.boundary import BoundaryViolation
    from policyforge.llm.spend import SpendRefused

    cause = exc.__cause__ if isinstance(exc, _Unplannable) else exc
    return cause if isinstance(cause, (BoundaryViolation, SpendRefused)) else None


def _exit_for(unrun: list[Step], not_refreshed: list[Path]) -> None:
    """A step the build meant to run and didn't is no success, whoever confirmed
    (728): a refusal goes up to the group's exit 2 and `REFUSED: ` line, whatever
    else stopped, and anything else is exit 1. So is a Standard whose canned blocks
    can't be written: every step ran and it's stale, and the input is what decides
    the exit, not whether this is the first build of it (795's ruling)."""
    for step in unrun:
        if step.refusal is not None:
            raise step.refusal
    if unrun or not_refreshed:
        raise SystemExit(1)


def _tier_inputs(
    tier_key: str, sources: dict[str, str], config: dict, fan_out=None
) -> dict[str, str]:
    from policyforge.content import inputs as stamped_inputs
    from policyforge.generate.segment_procedures import fan_out_input

    return stamped_inputs.tier_inputs(
        tier=tier_key,
        sources=sources,
        org=config.get("org") or {},
        config=config,
        fan_out=fan_out_input(fan_out) if fan_out else None,
    )


def _document_state(path: Path):
    """`(text, edit_state)` for a document that exists, `(None, None)` otherwise."""
    from policyforge.cli.documents import _existing_document
    from policyforge.content.provenance import edit_state

    text = _existing_document(path)
    return (text, edit_state(text)) if text is not None else (None, None)


def _plan_document(step: Step, *, rebuild: bool, now: dict[str, str] | None) -> None:
    """Decide one tier document: held, run (and why) or skip."""
    from policyforge.content.provenance import EDITED, NO_HASH, UNEDITED, UNSTAMPED
    from policyforge.textfile import loads_frontmatter

    upstream = [n for n in step.needs if n.action == RUN]
    text, state = _document_state(step.path)
    if text is not None and state != UNEDITED and rebuild:
        step.action = RUN
        step.reason = (
            "edited by hand since generation; --rebuild replaces it "
            "(the old text is kept in history)"
        )
        return
    if text is not None and state != UNEDITED and not rebuild:
        why = {
            EDITED: "body edited by hand since generation",
            NO_HASH: "no recorded body hash, so a hand edit can't be ruled out",
            UNSTAMPED: "not written by generate (no generated_by stamp)",
        }.get(state, "not what generate last wrote")
        step.action, step.reason = HELD, f"{why}; pass --rebuild to replace it"
        return
    if text is None:
        step.action, step.reason = RUN, "not yet written"
        return
    if upstream:
        step.action = RUN
        step.reason = (
            f"{upstream[0].label} changed"
            if upstream[0].kind != "synthesize"
            else "synthesis changed"
        )
        return
    recorded_sha, recorded = _stamped(loads_frontmatter(text).metadata)
    _compare(step, recorded_sha, recorded, now or {})


def _plan_synthesis(step: Step, *, rebuild: bool) -> None:
    """Plan a synthesis file that exists. Held when its body is not what
    `synthesize` wrote (never overwritten without `--rebuild`); run, with the
    reason shown before any call, when it records no body hash (it can't be told
    from an edit); otherwise compared by its inputs like any step."""
    from policyforge.content.provenance import EDITED, UNEDITED, edit_state
    from policyforge.synthesis.merge import read_synthesis

    try:
        text = step.path.read_text(encoding="utf-8")
        metadata, _body = read_synthesis(text)
    except (OSError, UnicodeDecodeError, ValueError):
        text, metadata = "", {}
    state = edit_state(text)
    if state == EDITED:
        if rebuild:
            step.action = RUN
            step.reason = (
                "edited by hand since synthesis; --rebuild replaces it "
                "(the old text is kept in history)"
            )
            step.replaces_edit = True
        else:
            step.action = HELD
            step.reason = "body edited by hand since synthesis; pass --rebuild to replace it"
    elif state != UNEDITED:
        step.action, step.reason = RUN, "no body hash"
    else:
        recorded_sha, recorded = _stamped(metadata)
        _compare(step, recorded_sha, recorded, step.inputs or {})


#: A ledger subject's first part, as the step kind that writes it.
_KIND_OF_SUBJECT = {
    "synthesis": "synthesize",
    "standard": "standard",
    "procedure": "procedure",
    "policy": "policy",
}
#: What `--max-cost` is suggested at, over the estimate: the margin the user approved
#: on 933 (product's 13424 on 941).
SUGGESTED_MARGIN = 1.25


@dataclass(frozen=True)
class Priced:
    """One step's figures (941, product's 13424). `usd` is the estimate: the step at
    its first budget, or the ledger's measured cost of a step of its kind in this
    project where that is more, and never more than the worst case as estimated
    (eng2 on PR 949). The worst case is an estimate like the rest, at the base input
    rate over counted tokens: a cache write bills above that rate, and a prompt
    counted short reads low, so a step can cost more. The ceiling is checked against it, and
    `--max-cost` is suggested from it. `worst_case` is the request at every budget it
    can be sent at (`effort.budgets_climbed`), each attempt with the whole prompt
    again, at the estimate's rates."""

    rates: object
    input_tokens: int
    max_tokens: int
    #: Every budget the request can be sent at, the first included.
    climbs: tuple[int, ...]
    #: The ledger's mean cost of a step of this kind, where it has one.
    measured: float | None = None
    calls: int = 1

    @property
    def first_rung(self) -> float | None:
        from policyforge.llm import spend

        return spend.Estimate(self.rates, 1, self.input_tokens, self.max_tokens).usd

    @property
    def usd(self) -> float | None:
        first = self.first_rung
        if first is None:
            return None
        return min(max(first, self.measured or 0.0), self.worst_case)

    @property
    def basis(self) -> str:
        first = self.first_rung or 0.0
        if max(first, self.measured or 0.0) > (self.worst_case or 0.0):
            return "worst case"
        return "measured" if (self.measured or 0.0) > first else "first rung"

    @property
    def worst_case(self) -> float | None:
        from policyforge.llm import spend

        attempts = len(self.climbs)
        return spend.Estimate(self.rates, 1, self.input_tokens * attempts, sum(self.climbs)).usd


def _measured(config: dict) -> dict[str, tuple[float, int]]:
    """The ledger's cost of a step, by step kind: `{kind: (mean USD a step, steps)}`
    (941). A step is one `ledger.about` block's rows, by the `scope_id` each carries:
    its re-sends, and a Playbook repair finished after the draft under the same
    subject, are that step's (quality on PR 949). A row without one (933's, written
    before 941) is grouped as one subject's rows in one run, in the ledger's order, up
    to and including the attempt that finished it (`first_budget._finished`): the CLI
    writes no run id, so a subject built three times is three steps, not one (eng2 on
    PR 949). There a repair reads as a step of its own, so such a ledger's mean is low
    where repairs ran. Rows after a subject's last finished attempt are a step of their
    own, since they were spent. A row's cost is the one it
    recorded, or, where it has none (933's rows, written before 942), its tokens at
    its own model's rates. Rows of a model other than the configured one are left
    out, as `first_budget` leaves them; a row whose model has no price is too."""
    from policyforge.llm import first_budget, spend

    model = first_budget._model(config)
    open_steps: dict[tuple, float] = {}
    steps: list[tuple[str, float]] = []
    for record in first_budget.ledger_records(config):
        kind = _KIND_OF_SUBJECT.get((record.subject or "").split("/", 1)[0])
        if kind is None or (model is not None and record.model != model):
            continue
        cost = record.cost_usd
        if cost is None:
            parts = spend.prompt_parts(record)
            cost = spend.cost_of_response(
                rates=spend.rates_for(record.model, record.provider_class),
                input_tokens=record.input_tokens,
                output_tokens=record.output_tokens,
                prompt_tokens=0,
                max_tokens=None,
                replied=True,
                cache_read_tokens=parts["cache_read_tokens"],
                cache_write_tokens=parts["cache_write_tokens"],
            )
        if cost is None:
            continue
        if record.scope_id:
            key: tuple = (kind, record.scope_id)
        else:
            key = (kind, record.run_id, record.subject)
        open_steps[key] = open_steps.get(key, 0.0) + cost
        if not record.scope_id and first_budget._finished(record):
            steps.append((kind, open_steps.pop(key)))
    steps.extend((key[0], cost) for key, cost in open_steps.items())
    by_kind: dict[str, tuple[float, int]] = {}
    for kind, cost in steps:
        total, count = by_kind.get(kind, (0.0, 0))
        by_kind[kind] = (total + cost, count + 1)
    return {kind: (total / count, count) for kind, (total, count) in by_kind.items()}


def _estimate_steps(steps: list[Step], config: dict):
    """`[(step, Priced)]` for the steps that will run, priced by the spend planner:
    the estimate and the worst case beside it (941)."""
    from policyforge.llm import effort, first_budget, spend
    from policyforge.llm.boundary import classify_provider

    rates = spend.rates_of(classify_provider(config.get("llm") or {}))
    # A cascade names no model: no ceiling, so the engine's cap, as `effort` climbs it.
    ceiling = first_budget._config_ceiling(config)
    measured = _measured(config)
    out = []
    for step in steps:
        if step.action != RUN or step.tokens is None:
            continue
        tokens_in, tokens_out = step.tokens
        mean = measured.get(step.kind)
        out.append(
            (
                step,
                Priced(
                    rates,
                    tokens_in,
                    tokens_out,
                    effort.budgets_climbed(tokens_out, ceiling),
                    mean[0] if mean else None,
                ),
            )
        )
    return out


def _figures(estimates, config: dict) -> list[str]:
    """The lines beside the estimate (941): the basis of each kind's figure, the
    worst case, and the `--max-cost` the estimate suggests."""
    from policyforge.llm import spend

    if not estimates or any(est.usd is None for _s, est in estimates):
        return []
    if all(est.rates.free for _s, est in estimates):
        return []
    worst = sum(est.worst_case or 0.0 for _s, est in estimates)
    total = sum(est.usd for _s, est in estimates)
    measured = _measured(config)
    kinds: dict[str, dict[str, int]] = {}
    for step, est in estimates:
        counted = kinds.setdefault(step.kind, {})
        counted[est.basis] = counted.get(est.basis, 0) + 1
    said = []
    for kind, counted in kinds.items():
        parts = []
        for basis, count in counted.items():
            if basis == "measured":
                mean, steps = measured[kind]
                parts.append(
                    f"{count} measured ({spend.usd(mean)} a step over {steps} in the ledger)"
                )
            elif basis == "worst case":
                mean, steps = measured[kind]
                parts.append(
                    f"{count} at the worst case (the ledger's {spend.usd(mean)} a step"
                    f" over {steps} is more)"
                )
            else:
                parts.append(f"{count} first rung")
        said.append(f"{kind} {', '.join(parts)}")
    ladder = "ladder: every request at each budget it can be re-sent at"
    return [
        f"basis: {'; '.join(said)}",
        f"worst case {spend.usd(worst)} ({ladder})",
        f"suggested --max-cost: {spend.usd(total * SUGGESTED_MARGIN)} (the estimate plus 25%)",
    ]


def _text_tokens(path: Path | None, fallback: int) -> int:
    from policyforge.llm import spend

    try:
        return spend.input_tokens_of(path.read_text(encoding="utf-8")) if path else fallback
    except (OSError, UnicodeDecodeError):
        return fallback


def _requirements_tokens(path: Path, fallback: int) -> int:
    """The tokens of a Standard as a Procedure's prompt gives it: its body with the
    quoted source blocks blanked (`procedure_input`), or `fallback` before it is
    written. On 933 the whole file read 2.3 to 4 times the prompt sent (945)."""
    from policyforge.content.sources import blank_source_blocks
    from policyforge.llm import spend
    from policyforge.textfile import loads_frontmatter

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return fallback
    return spend.input_tokens_of(blank_source_blocks(loads_frontmatter(text).content))


def declared_scopes():
    """The declared `frameworks.scoping` `map` processes catalogs under (985),
    a malformed declaration stopping the command as `map` stops."""
    from policyforge.frameworks.levels import ScopingError, config_scopes

    try:
        return config_scopes()
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc


def plan_map(map_paths, crosswalk_path: Path, scopes) -> Step:
    """The `map` step: `run` when there is no crosswalk, or its record
    (`crosswalk.overlays.json`) names other inputs than `map_paths`, the
    overlays and the declared scoping (`scopes`, from `declared_scopes`) have now;
    else `skip`. `build` plans it first, and `plan` plans it where there is no
    registry to build documents from (984)."""
    from policyforge.content import inputs as stamped_inputs
    from policyforge.crosswalk.overlay import overlay_digests, provenance_path
    from policyforge.frameworks.levels import scoping_record

    map_now = stamped_inputs.crosswalk_inputs(map_paths, overlay_digests(), scoping_record(scopes))
    map_step = Step("map", "", crosswalk_path, inputs=map_now)
    record = provenance_path(crosswalk_path)
    if not crosswalk_path.exists():
        map_step.reason = "no crosswalk yet"
    else:
        try:
            recorded = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        except (OSError, ValueError):
            recorded = {}
        _compare(map_step, recorded.get("inputs_sha256"), recorded.get("inputs") or {}, map_now)
    return map_step


def plan_documents(
    ctx,
    config: dict,
    *,
    topics_path: Path,
    only: tuple[str, ...],
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    rebuild: bool,
) -> list[Step]:
    """The document pipeline's steps, in dependency order: `map`, then per topic
    `synthesize` and its segments, the Standard, the Procedure (or its segments'),
    and the Policy; then each grouped Policy. Each step decided `run`, `skip`,
    `held`, `failed` or `not run`, and why, as the module's docstring says. `build`
    runs these steps and `plan` lists them among the program's (984): one
    planner. Makes no model call: a synthesis is sized and stamped by its own
    command's `--inputs-only`.

    Planning writes nothing, so under `one_reading` each input is read once for
    the plan, not once per topic probed (1005; `plan_program` lists what that
    covers). The memo ends when the plan returns, before `build` runs a step."""
    from policyforge.frameworks.registry import one_reading

    with one_reading(joining=True):
        return _plan_documents(
            ctx,
            config,
            topics_path=topics_path,
            only=only,
            controls_paths=controls_paths,
            crosswalk_path=crosswalk_path,
            parameters_path=parameters_path,
            out_dir=out_dir,
            rebuild=rebuild,
        )


def _plan_documents(
    ctx,
    config: dict,
    *,
    topics_path: Path,
    only: tuple[str, ...],
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    rebuild: bool,
) -> list[Step]:
    """`plan_documents`, inside its one reading."""
    from policyforge.cli.program import _public_catalogs_on_disk
    from policyforge.content import inputs as stamped_inputs
    from policyforge.content.tree import TIER_DIRECTORY
    from policyforge.crosswalk.overlay import overlay_digests, provenance_path
    from policyforge.generate.policy_group import policy_slug
    from policyforge.topics.registry import load_registry

    try:
        registry = load_registry(topics_path)
    except FileNotFoundError as exc:
        # The default path is not checked by the option, and the loader's own
        # message already says what to do next (copy the example file).
        raise click.UsageError(str(exc)) from exc
    topics = registry.topics
    if only:
        wanted = {name.casefold() for name in only}
        known = {t.name.casefold() for t in topics}
        unknown = sorted(name for name in only if name.casefold() not in known)
        if unknown:
            raise click.UsageError(
                f"No topic named {', '.join(repr(u) for u in unknown)} in {topics_path}. "
                "Available: " + ", ".join(sorted(t.name for t in topics))
            )
        topics = [t for t in topics if t.name.casefold() in wanted]
    if not topics:
        raise click.UsageError(f"{topics_path} has no topics to build.")

    steps: list[Step] = []
    failed_planning: dict[str, str] = {}

    # ---- map ---------------------------------------------------------------
    from policyforge.frameworks.levels import scoping_record

    map_paths = list(controls_paths) or _public_catalogs_on_disk()
    map_scopes = declared_scopes()
    map_step = plan_map(map_paths, crosswalk_path, map_scopes)
    steps.append(map_step)

    probe_crosswalk = crosswalk_path
    scratch = None
    if map_step.action == RUN:
        # Not written yet, and a topic's synthesis is compared with the crosswalk it
        # will have, so plan against that one, built in memory (it makes no model
        # call) and kept in a scratch file the plan reads.
        import tempfile

        from policyforge.cli._common import load_catalogs
        from policyforge.mapping.crosswalk import build_crosswalk
        from policyforge.textfile import write_text_lf

        scratch = Path(tempfile.mkdtemp(prefix="policyforge-build-"))
        probe_crosswalk = scratch / "crosswalk.json"
        write_text_lf(
            probe_crosswalk,
            # The processing view, as `map` stores it (982/15052).
            json.dumps(build_crosswalk(load_catalogs(map_paths, scopes=map_scopes)), indent=2),
        )
        write_text_lf(
            provenance_path(probe_crosswalk),
            json.dumps(
                {"overlays": overlay_digests(), "scoping": scoping_record(map_scopes)}, indent=2
            ),
        )

    # ---- synthesize --------------------------------------------------------
    from policyforge.cli.documents import _topic_segments
    from policyforge.generate.segment_procedures import segment_file_name

    synth: dict[str, Step] = {}
    segments: dict[str, list] = {}
    fan_out_failed: dict[str, str] = {}
    segment_synth: dict[tuple[str, str], Step] = {}
    for topic in topics:
        path = out_dir / f"{_slug(topic.name)}.md"
        step = Step(
            "synthesize", topic.name, path, needs=[map_step] if map_step.action == RUN else []
        )
        try:
            probed = _probe_synthesis(
                ctx,
                topic=topic.name,
                topics_path=topics_path,
                controls_paths=controls_paths,
                crosswalk_path=probe_crosswalk,
                parameters_path=parameters_path,
                out_dir=out_dir,
            )
        except _Unplannable as exc:
            failed_planning[step.label] = str(exc)
            step.action, step.reason = FAILED, str(exc)
            step.refusal = _refusal_of(exc)
            steps.append(step)
            synth[topic.name] = step
            continue
        step.inputs = probed["stamp"]["inputs"]
        step.tokens = (probed["input_tokens"], probed["max_tokens"])
        if not path.exists():
            step.action, step.reason = RUN, "not yet written"
        else:
            _plan_synthesis(step, rebuild=rebuild)
        steps.append(step)
        synth[topic.name] = step

        # A topic that fans out (#200; 80's 7412): one synthesis per segment,
        # from the segment's catalogs only, each with its own stamp, so a
        # catalog change reaches the segments that hold it.
        try:
            segments[topic.name] = _topic_segments(topic.name, config, topics_path)
        except click.UsageError as exc:
            segments[topic.name] = []
            fan_out_failed[topic.name] = exc.format_message().splitlines()[0]
        for segment in segments[topic.name]:
            seg_path = out_dir / segment_file_name(_slug(topic.name), segment.slug)
            seg_step = Step(
                "synthesize",
                topic.name,
                seg_path,
                needs=[map_step] if map_step.action == RUN else [],
                segment=segment.slug,
            )
            try:
                probed = _probe_synthesis(
                    ctx,
                    topic=topic.name,
                    topics_path=topics_path,
                    controls_paths=controls_paths,
                    crosswalk_path=probe_crosswalk,
                    parameters_path=parameters_path,
                    out_dir=out_dir,
                    segment=segment.slug,
                )
            except _Unplannable as exc:
                failed_planning[seg_step.label] = str(exc)
                seg_step.action, seg_step.reason = FAILED, str(exc)
                seg_step.refusal = _refusal_of(exc)
            else:
                seg_step.inputs = probed["stamp"]["inputs"]
                seg_step.tokens = (probed["input_tokens"], probed["max_tokens"])
                if not seg_path.exists():
                    seg_step.action, seg_step.reason = RUN, "not yet written"
                else:
                    _plan_synthesis(seg_step, rebuild=rebuild)
            steps.append(seg_step)
            segment_synth[(topic.name, segment.slug)] = seg_step

    # ---- the tiers ---------------------------------------------------------
    from policyforge.cli.documents import _standard_digest
    from policyforge.generate.policy_group import policy_tokens
    from policyforge.generate.policy_writer import LONG_DOCUMENT_TOKENS, POLICY_TOKENS
    from policyforge.history.version_store import stream_slug
    from policyforge.llm import first_budget, spend

    def sized(tier: str, path: Path, tokens: int, prompt: int | None = None) -> tuple[int, int]:
        # The first budget `generate` will size for this document (945), from
        # `prompt` where the estimate's input figure is not the prompt it sends.
        subject = stream_slug(tier, path.stem)
        planned = first_budget.planned(config, subject, prompt or tokens, LONG_DOCUMENT_TOKENS)
        return tokens, planned

    def stand_in(tier: str, path: Path, prompt: int | None) -> int:
        # A document not yet written, as the next tier's prompt will quote it: what
        # its step is expected to write (945). The estimate keeps its own figure.
        if prompt is None:
            return LONG_DOCUMENT_TOKENS
        return first_budget.forecast(config, stream_slug(tier, path.stem), prompt)

    content = _content_dir(None)
    standards: dict[str, Step] = {}
    group_names = {t.policy.strip().casefold(): t.policy for t in topics if t.policy.strip()}
    for topic in topics:
        s_step = synth[topic.name]
        synth_path = s_step.path
        file_name = synth_path.name
        sources: dict[str, str] = {}
        if synth_path.exists() and s_step.action != RUN:
            sources["synthesis"] = stamped_inputs.file_digest(synth_path)
        prompt_in = spend.input_tokens_of("x" * 6000)  # the tier's own prompt, about
        body_in = _text_tokens(synth_path if synth_path.exists() else None, LONG_DOCUMENT_TOKENS)
        std_path = content / TIER_DIRECTORY["standard"] / file_name
        std_prompt = prompt_in + (
            body_in
            if synth_path.exists()
            else stand_in("synthesis", synth_path, s_step.tokens and s_step.tokens[0])
        )
        std_body = stand_in("standard", std_path, std_prompt)
        standard = Step(
            "standard",
            topic.name,
            std_path,
            needs=[s_step],
            tokens=sized("standard", std_path, prompt_in + body_in, std_prompt),
        )
        if s_step.action == FAILED:
            standard.action, standard.reason = NOT_RUN, f"{s_step.label} failed"
        else:
            now = (
                _tier_inputs("standard", sources, config, segments.get(topic.name))
                if "synthesis" in sources
                else None
            )
            standard.inputs = now
            _plan_document(standard, rebuild=rebuild, now=now)
        steps.append(standard)
        standards[topic.name] = standard

        proc_path = content / TIER_DIRECTORY["procedure"] / file_name
        procedure = Step(
            "procedure",
            topic.name,
            proc_path,
            needs=[s_step, standard],
            tokens=sized(
                "procedure",
                proc_path,
                prompt_in
                + body_in
                + _text_tokens(std_path if std_path.exists() else None, LONG_DOCUMENT_TOKENS),
                prompt_in + _requirements_tokens(std_path, std_body),
            ),
        )
        if fan_out_failed.get(topic.name):
            procedure.action, procedure.reason = FAILED, fan_out_failed[topic.name]
            failed_planning[procedure.label] = fan_out_failed[topic.name]
        elif segments.get(topic.name):
            # Its Procedures are the segments' (below); no topic-wide one.
            procedure = None
        elif FAILED in (s_step.action, standard.action) or standard.action == NOT_RUN:
            procedure.action, procedure.reason = NOT_RUN, "an upstream step failed"
        else:
            now = None
            if "synthesis" in sources and std_path.exists() and standard.action != RUN:
                now = _tier_inputs(
                    "procedure",
                    {**sources, "standard": _standard_digest(std_path)},
                    config,
                )
            procedure.inputs = now
            _plan_document(procedure, rebuild=rebuild, now=now)
        if procedure is not None:
            steps.append(procedure)
        for segment in segments.get(topic.name, []):
            seg_synth = segment_synth[(topic.name, segment.slug)]
            seg_proc_path = (
                content
                / TIER_DIRECTORY["procedure"]
                / segment_file_name(synth_path.stem, segment.slug)
            )
            seg_proc = Step(
                "procedure",
                topic.name,
                seg_proc_path,
                needs=[seg_synth, standard],
                segment=segment.slug,
                tokens=sized(
                    "procedure",
                    seg_proc_path,
                    prompt_in
                    + _text_tokens(
                        seg_synth.path if seg_synth.path.exists() else None, LONG_DOCUMENT_TOKENS
                    )
                    + _text_tokens(std_path if std_path.exists() else None, LONG_DOCUMENT_TOKENS),
                    prompt_in + _requirements_tokens(std_path, std_body),
                ),
            )
            if FAILED in (seg_synth.action, standard.action) or standard.action == NOT_RUN:
                seg_proc.action, seg_proc.reason = NOT_RUN, "an upstream step failed"
            else:
                now = None
                if (
                    seg_synth.path.exists()
                    and seg_synth.action != RUN
                    and std_path.exists()
                    and standard.action != RUN
                ):
                    now = _tier_inputs(
                        "procedure",
                        {
                            "synthesis": stamped_inputs.file_digest(seg_synth.path),
                            "standard": _standard_digest(std_path),
                        },
                        config,
                    )
                seg_proc.inputs = now
                _plan_document(seg_proc, rebuild=rebuild, now=now)
            steps.append(seg_proc)

        if not topic.policy.strip():
            policy_path = content / TIER_DIRECTORY["policy"] / file_name
            policy = Step(
                "policy",
                topic.name,
                policy_path,
                needs=[s_step, standard],
                tokens=(prompt_in + body_in, POLICY_TOKENS),
            )
            if FAILED in (s_step.action, standard.action) or standard.action == NOT_RUN:
                policy.action, policy.reason = NOT_RUN, "an upstream step failed"
            else:
                now = None
                if "synthesis" in sources and std_path.exists() and standard.action != RUN:
                    now = _tier_inputs(
                        "policy", {**sources, "standard": _standard_digest(std_path)}, config
                    )
                policy.inputs = now
                _plan_document(policy, rebuild=rebuild, now=now)
            steps.append(policy)

    # grouped Policies: one per Policy any selected topic names
    for name in group_names.values():
        policy = registry.policy(name)
        governed = [standards[t.name] for t in registry.standards_of(name) if t.name in standards]
        everyone = registry.standards_of(name)
        if policy is None:
            continue
        path = content / TIER_DIRECTORY["policy"] / (policy_slug(policy.name) + ".md")
        step = Step(
            "policy",
            policy.name,
            path,
            needs=list(governed),
            tokens=(
                spend.input_tokens_of("x" * 6000) + len(everyone) * LONG_DOCUMENT_TOKENS,
                policy_tokens(len(everyone)),
            ),
        )
        if any(n.action in (FAILED, NOT_RUN) for n in governed):
            step.action, step.reason = NOT_RUN, "an upstream step failed"
        elif len(governed) < len(everyone):
            step.action = HELD
            step.reason = "its other Standards are not in this build; run it without --topic"
        else:
            now = None
            if not any(n.action == RUN for n in governed) and all(
                n.path.exists() for n in governed
            ):
                from policyforge.cli.documents import _policy_group

                try:
                    found = _policy_group(policy.name, topics_path)
                except click.UsageError as exc:
                    step.action, step.reason = NOT_RUN, exc.format_message().splitlines()[0]
                    steps.append(step)
                    continue
                now = _tier_inputs(
                    "policy-group",
                    {s.relative: _standard_digest(s.path) for s in found.standards},
                    config,
                )
            step.inputs = now
            _plan_document(step, rebuild=rebuild, now=now)
        steps.append(step)

    if scratch is not None:
        import shutil

        shutil.rmtree(scratch, ignore_errors=True)
    return steps


@declares(
    calls_model=True,
    writes=("output", "content", "catalog"),
    interactive=True,
    unattended_by=("--yes",),
)
@cli.command("build")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(path_type=Path),
    help="Topic registry to build from.",
)
@click.option(
    "--topic",
    "only",
    multiple=True,
    help="Build only this topic (repeatable); its Policy is built from all its Standards.",
)
@controls_option("Path to a controls.json (one per loaded framework). Repeatable.")
@click.option(
    "--crosswalk",
    "crosswalk_path",
    default=Path("data/frameworks/crosswalk.json"),
    type=click.Path(path_type=Path),
    help="Where the crosswalk is kept (`policyforge map --out`).",
)
@click.option(
    "--parameters",
    "parameters_path",
    default=Path("config/parameters.yaml"),
    type=click.Path(path_type=Path),
    help="Ledger of decided organization-defined parameter values.",
)
@click.option(
    "--out-dir",
    default=_DEFAULT_SYNTHESIS_DIR,
    type=click.Path(path_type=Path),
    help="Where the synthesis files are kept.",
)
@click.option("--dry-run", is_flag=True, help="Print the plan and stop.")
@click.option("--yes", "-y", is_flag=True, help="Do not ask before running the plan.")
@click.option(
    "--rebuild",
    is_flag=True,
    help="Replace a document that was edited by hand since it was generated, and say so.",
)
@max_cost_option
@click.pass_context
@reads_catalogs_once
def build_cmd(
    ctx,
    topics_path: Path,
    only: tuple[str, ...],
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    dry_run: bool,
    yes: bool,
    rebuild: bool,
    max_cost: float | None,
):
    """Rebuild the program from its registry, running only what changed.

    Prints the plan first: each step as `run`, `skip` or `held`, and why. A step
    is skipped when what it would be made from is what its document says it was
    made from; it is held when its document was edited by hand (`--rebuild`
    replaces it). Then it estimates the steps it would run and asks before
    running them.

    Exits 0 when every step it meant to run ran. A step that didn't makes it 1,
    or 2 with a `REFUSED: ` line on stderr when one was refused.
    """
    config = budgeted(load_config(), max_cost)
    steps = plan_documents(
        ctx,
        config,
        topics_path=topics_path,
        only=only,
        controls_paths=controls_paths,
        crosswalk_path=crosswalk_path,
        parameters_path=parameters_path,
        out_dir=out_dir,
        rebuild=rebuild,
    )
    from policyforge.llm import spend

    # ---- the plan, the estimate, the ceiling ---------------------------------
    width = max(len(s.label) for s in steps)
    for s in steps:
        say(f"{s.label:<{width}}  {s.action:<7} {s.reason}".rstrip())
    runs = [s for s in steps if s.action == RUN]
    held = [s for s in steps if s.action == HELD]
    skipped = [s for s in steps if s.action == SKIP]
    broken = [s for s in steps if s.action in (FAILED, NOT_RUN)]
    from policyforge.llm.boundary import classify_provider

    model = spend.rates_of(classify_provider(config.get("llm") or {})).model
    estimates = _estimate_steps(steps, config)
    total = 0.0
    priced = True
    free = True
    for _s, est in estimates:
        if est.usd is None:
            priced = False
        else:
            total += est.usd
        free = free and est.rates.free
    figure = "$0.00 (no per-token charge)" if free else (spend.usd(total) if priced else "unpriced")
    ceiling = spend.ceiling_of(config)
    if ceiling is not None and estimates:
        for _s, est in estimates[:1]:
            spend.refuse_unpriced(est.rates, ceiling)
        if priced and total > ceiling:
            named = "; ".join(f"{s.label} {spend.usd(e.usd)}" for s, e in estimates if e.usd)
            raise spend.SpendRefused(
                format_refusal(
                    f"spend: this build is estimated at {spend.usd(total)}, above the "
                    f"ceiling of {spend.usd(ceiling)}"
                )
                + "\n"
                f"This build is estimated at {spend.usd(total)}, above the ceiling of "
                f"{spend.usd(ceiling)}, so no request was made.\n  steps: {named}\n"
                "  The figure is an estimate: each step at its first budget, or at the "
                "ledger's measured cost of a step of its kind where that is more; the "
                "input at three characters a token (low for text dense in digits).\n"
                "  Raise `budget.max_usd` or `--max-cost`, or narrow the run with --topic."
            )
    asking = bool(runs) and not dry_run and not yes
    not_refreshed: list[Path] = []
    if not runs and not dry_run:
        # Nothing runs, but the matrix is still of what is on disk; written
        # before the summary, so the held lines stay last.
        not_refreshed = _write_matrix(config, out_dir, topics_path)
    summary = (
        f"{len(runs)} run, {len(skipped)} skipped, {len(held)} held"
        + (f", {len(broken)} cannot be planned" if broken else "")
        + (f", {len(not_refreshed)} not refreshed" if not_refreshed else "")
        + f"; estimated cost {figure} (planner, {model})"
    )
    if not asking:
        say(summary)
    for line in _figures(estimates, config):
        say(line)
    if dry_run:
        # What each request would ask for first, sized from its step (945): a
        # synthesis, Standard or Procedure from its prompt and the ledger, a
        # Policy at its own. A request that is cut climbs from here.
        for s in steps:
            if s.tokens is not None:
                say(f"first budget: {s.label}: {s.tokens[1]:,} tokens")
    for s in held:
        # Last, so a hand-edited document is the last thing read, not the first.
        say(f"held: {s.label}: {s.reason}")
    if dry_run:
        # Only a plan, so a refused step is a line in it and no refusal (642).
        if broken:
            raise SystemExit(1)
        return
    if not runs:
        _exit_for(broken, not_refreshed)
        return
    if asking:
        click.confirm(carried(f"{summary}; proceed?"), abort=True)

    from policyforge.llm import ledger

    try:
        # The ceiling is the build's: every step's own run draws on this one (783).
        with ledger.run(planned=sum(est.calls for _s, est in estimates) or None):
            unrun = _execute(
                ctx,
                steps,
                topics_path=topics_path,
                controls_paths=controls_paths,
                crosswalk_path=crosswalk_path,
                parameters_path=parameters_path,
                out_dir=out_dir,
                rebuild=rebuild,
                max_cost=max_cost,
            )
    finally:
        # Also after a failed or stopped step: the matrix is of what is on disk.
        not_refreshed = _write_matrix(config, out_dir, topics_path)
    if not_refreshed:
        # The summary went out before the steps, so the count closes the run instead.
        say(f"{len(not_refreshed)} not refreshed: the canned blocks named above stay as they were")
    _say_not_written(steps)
    _exit_for(broken + unrun, not_refreshed)


def _say_not_written(steps: list[Step]) -> None:
    """The build closes on every planned document it didn't write, and why (889).
    Each step's line went by among the others: on 685's run a refused Standard's
    Procedure and Policy were two `not run` lines in a long log, and the run's
    end didn't say three documents were missing. Named, not as `<step>: ...`
    lines: a failure's cause is on its step's own line above, once, and a line
    here is not a second report of a step that ran."""
    runs = [s for s in steps if s.action == RUN]
    missing = [s for s in runs if s.outcome != DONE]
    if not missing:
        return
    say(f"not written: {len(missing)} of {len(runs)} step(s)")
    for step in missing:
        say(f"  {step.label} ({step.outcome or 'not reached: the build stopped first'})")


def _write_matrix(config, out_dir, topics_path=None) -> list[Path]:
    from policyforge.cli.documents import _write_matrix as write

    return write(config, out_dir, None, topics_path)


def _echo_failed(label: str, shown: str) -> None:
    """A step's error, every line under one `failed:` (791). A provider's message can
    end on an example, so its last line alone can name a model nobody wrote. Through `say`,
    because this runs where one step must not end the build, and a line a Windows pipe can't
    carry would."""
    first, *rest = shown.strip().splitlines() or ["stopped"]
    say(f"{label}: failed: {first}")
    for line in rest:
        say(f"  {line}" if line.strip() else "")


def _execute(
    ctx,
    steps,
    *,
    topics_path,
    controls_paths,
    crosswalk_path,
    parameters_path,
    out_dir,
    rebuild,
    max_cost,
) -> list[Step]:
    """Run the `run` steps in plan order, and return those that didn't finish. A
    step that fails stops what depends on it and nothing else; a spend stop ends
    the run there."""
    from policyforge.cli.documents import BlocksNotRefreshed, generate_cmd, synthesize_cmd
    from policyforge.cli.program import map_cmd
    from policyforge.llm.spend import SpendRefused, SpendStopped

    stopped = "build stopped; the finished steps are kept, run `build` again for the rest"
    failed: set[int] = set()
    unrun: list[Step] = []
    for step in steps:
        if step.action != RUN:
            continue
        broken = [n for n in step.needs if id(n) in failed]
        if broken:
            step.outcome = f"not run: {broken[0].label} failed"
            say(f"{step.label}: not run ({broken[0].label} failed)")
            failed.add(id(step))
            unrun.append(step)
            continue
        out, err = io.StringIO(), io.StringIO()
        if step.replaces_edit and step.path is not None and step.path.exists():
            from policyforge.history.version_store import (
                SYNTHESIS_TIER,
                record_version,
                stream_slug,
            )

            # The file's own stem, as `parameters --fill` records it, so the
            # same file is the same stream whichever command replaced it (680).
            record_version(
                _DEFAULT_HISTORY_DIR,
                stream_slug(SYNTHESIS_TIER, step.path.stem),
                step.path.read_text(encoding="utf-8"),
                source="replaced-by-build",
                metadata={"path": str(step.path), "replaced_by": "build --rebuild"},
            )
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                if step.kind == "map":
                    ctx.invoke(map_cmd, controls_paths=tuple(controls_paths), out=crosswalk_path)
                elif step.kind == "synthesize":
                    ctx.invoke(
                        synthesize_cmd,
                        topic_name=step.subject,
                        topics_path=topics_path,
                        topic=None,
                        nist_controls=None,
                        controls_paths=controls_paths,
                        crosswalk_path=crosswalk_path,
                        parameters_path=parameters_path,
                        out_dir=out_dir,
                        segment_slug=step.segment or None,
                        inputs_only=False,
                        max_cost=max_cost,
                    )
                else:
                    kwargs = {
                        "document_kind": None,
                        "tier": step.kind,
                        "synthesis_path": None,
                        "standard_path": None,
                        "policy_name": None,
                        "topics_path": topics_path,
                        "out": step.path,
                        "history_dir": _DEFAULT_HISTORY_DIR,
                        "overwrite_edits": rebuild,
                        "max_cost": max_cost,
                    }
                    needs_standard = [n for n in step.needs if n.kind == "standard"]
                    synthesis = [n for n in step.needs if n.kind == "synthesize"]
                    if step.kind == "policy" and not synthesis:
                        kwargs["policy_name"] = step.subject
                    else:
                        kwargs["synthesis_path"] = synthesis[0].path
                        if step.kind in ("procedure", "policy"):
                            kwargs["standard_path"] = needs_standard[0].path
                    ctx.invoke(generate_cmd, **kwargs)
        except BlocksNotRefreshed:
            # This step's document is written. The build's own refresh, after the last step,
            # finds the same Standard, and that's the one that counts it.
            pass
        except SpendStopped as exc:
            # The ceiling was reached: everything finished is stamped, and the
            # steps after this one are for the next `build`, which skips the finished.
            say(f"{step.label}: {exc}")
            step.outcome = "stopped at the spend ceiling"
            say(stopped)
            unrun.append(step)
            break
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - one step must not end the build
            # The cause is the exception's own message. A command that exits
            # (SystemExit) says why on its output instead; that output also holds
            # the run line a command prints before a provider call raises, so it
            # is never preferred over a real exception.
            if isinstance(exc, click.ClickException):
                shown = exc.format_message()
            elif isinstance(exc, SystemExit):
                shown = err.getvalue().strip() or out.getvalue().strip() or "stopped"
            else:
                shown = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            step.refusal = _refusal_of(exc)
            unrun.append(step)
            over_ceiling = isinstance(step.refusal, SpendRefused)
            if over_ceiling:
                step.outcome = "stopped at the spend ceiling"
                say(f"{step.label}: {str(step.refusal).splitlines()[0]}")
            else:
                step.outcome = "failed"
                _echo_failed(step.label, shown)
            if over_ceiling:
                # The ceiling refused this step's plan or a re-send. That holds for a
                # first step too, before there's a meter to say so, so no later step
                # runs, whatever it depends on (783).
                say(stopped)
                break
            failed.add(id(step))
            continue
        for line in (out.getvalue() + err.getvalue()).splitlines():
            # Each `generate` writes the matrix and refreshes the blocks; `build` says so once,
            # at the end.
            if line.strip() and not line.startswith(
                (
                    "Built crosswalk",
                    "Synthesized",
                    "Traceability matrix ->",
                    "WARNING: the canned blocks of",
                )
            ):
                say(f"  {step.label}: {line.strip()}")
        step.outcome = DONE
        say(f"{step.label}: {DONE}")
    return unrun
