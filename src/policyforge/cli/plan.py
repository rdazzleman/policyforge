"""`policyforge plan`: every step the project would rebuild, in dependency
order, each `run`, `skip` or `held` and why (984: product's spec on the
issue, and its ruling 15066).

**One planner per output.** Each step is decided by the stamp its own
command writes and the inputs function that command records, called here
with the same arguments: a document's `generated_by` (`build`'s own plan,
`build.plan_documents`), the crosswalk's record (`build.plan_map`), a
report's header (`reports.recorded`), the traceability matrix's last line,
the SSP workbook's Reference row (`ssp.workbook.read_stamp`), a catalog's
provenance (`ingest.provenance.verify_content`), the corpus's record of the
tree (`zardoz.corpus.Corpus.tree_changes`), the `published:` record
`publish --apply` writes in a file, and the record `llm-check` writes of
the `llm:` block it checked (`llm.check_record`, 1017). Nothing is kept
beside them.

**Computing the plan makes no model call and nothing leaves the machine.**
A synthesis is sized by its own command's `--inputs-only`, a page is
compared with the body recorded when it was last published (never fetched),
and a catalog with the hash its manifest records (never its upstream).

**What each step needs before it runs** (`needs`), for the console to ask:
`spend` for a step that calls a model that charges per token (a local or
self-hosted model charges nothing, and so does a cascade whose every hop is
one; their steps need nothing: product on 151, after 15541); `publish` for
a step that writes to a page; `word` for a step only the person can decide: a held
document, a catalog to fetch again, a workbook someone filled in, a sync
that reads Confluence, a check whose key variable is unset. A step needing nothing is
free and runs unasked.

**`--run`** runs the steps in order: the free ones unasked, a `spend` step
after a yes, and never a `word` step. `--yes` answers the paid steps whose
estimates the ceiling (`budget.max_usd`, or `--max-cost`) covers, and
nothing else; with no ceiling it spends nothing. Each paid step is run with
`--max-cost` set to what is left of the ceiling, and one whose command takes
no `--max-cost` is not run under a ceiling. **A publishing step is answered
only by `--publish`**, which names the pages (`--publish <path>`,
repeatable) or `--publish all`; without it the step is asked, naming the
page, or, under `--yes` or where nobody answers, reported `not run: needs
publish` with the page it would have sent (product's ruling 15156). The
document steps are one `build`, so they are run as one: `build --yes`,
after one question for all of them when the model charges, and unasked
when it does not. A step whose command asks before it drafts (`ssp`,
`unattended_by` its `--yes`) is run with `--yes`: the plan has asked, or the
step is free (1019).

**A step is finished when it wrote what the plan reads its stamp from**
(999, product's 998/15416), not when its exit code is one it finishes with:
a step whose command exits so but leaves that output as it was found (not
there, or the same file) is reported `did not finish: exit <code>, but
<path> was not written`, and fails the run. `check` exits 1 on its findings
and when it is stopped; only the report tells the two apart. The steps of
one `build` are each finished by their own document.
**A step that reads from one that did not finish is not run** (990): when a
step it is `after` failed, did not finish, or was itself not run for that
reason, it is reported `not run: <label> did not finish`, since it would
read what that step left half-written or never wrote. A step after one that
was declined, unanswered or not chosen still runs, on what is there (984).
**`--only LABEL`** (repeatable) runs the steps named, by the label `--json`
gives, and no other: a step not named is `not run: not chosen`. A step
named that the plan, made again at the run, now skips is `not run: no
longer stale`; one it now holds is `not run: held: <the plan's reason>`,
and is a step named that did not run. A label the plan has not got is refused before anything
runs, and so is a part of the document steps the plan runs, which are one
`build`: those are named all or none. `--yes` and `--publish` answer only within the steps
named. The run exits 1 when a step it meant to run did not finish; with
`--only`, a step named (product's 15322): one not chosen never fails it.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import (
    _DEFAULT_SYNTHESIS_DIR,
    RegistryPath,
    _content_dir,
    budgeted,
    carried,
    controls_option,
    load_config,
    max_cost_option,
    say,
)
from policyforge.cli.build import FAILED, HELD, NOT_RUN, RUN, SKIP, describe_change

SPEND, PUBLISH, WORD = "spend", "publish", "word"
DONE = "done"
#: A step `--only` did not name (990): it is not run, and does not fail the run.
NOT_CHOSEN = "not run: not chosen"
#: A step `--only` named that the plan, made again at the run, now skips.
NO_LONGER_STALE = "not run: no longer stale"
#: A step whose command exited as it does when it finishes, but left an
#: output the plan reads its stamp from unwritten (999).
NOT_WRITTEN = "did not finish"

DEFAULT_TOPICS = Path("config/topics.yaml")
DEFAULT_CROSSWALK = Path("data/frameworks/crosswalk.json")
DEFAULT_PARAMETERS = Path("config/parameters.yaml")
DEFAULT_MATRICES = Path("output/matrices.md")
SSP_DIR = Path("output/ssp")
CORPUS_DIR = Path("output/.zardoz")

#: The reports `--report NAME=FILE` may place elsewhere.
REPORT_NAMES = ("coverage", "satisfies", "check", "matrices")

#: The document kinds `build.plan_documents` decides, upstream rule included.
DOCUMENT_KINDS = ("synthesize", "standard", "procedure", "policy")

_ETL = re.compile(r"via policyforge (etl-[a-z0-9-]+)")


@dataclass(eq=False)
class PlanStep:
    """One line of the plan."""

    step: str
    subject: str
    #: The `policyforge` arguments that run it; [] for a step nothing runs.
    argv: list[str]
    reads: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    action: str = RUN
    reason: str = ""
    #: The planner's estimate in USD, where the step spends and is priced.
    cost: float | None = None
    needs: str | None = None
    #: The steps whose output this one reads: if one runs, this one runs after it.
    after: list[PlanStep] = field(default_factory=list)
    #: With `--since`: whether the change reaches this step.
    touched: bool | None = None
    ok_codes: tuple[int, ...] = (0,)
    #: "build" for the steps one `build` run makes.
    group: str = ""
    #: Paths that must be there when it runs: an input tree no step has written yet.
    requires: list[str] = field(default_factory=list)
    #: The outputs the plan decided this step from, by their stamps: the step
    #: finished when it wrote them, not when its exit code says so (999).
    stamped: list[str] = field(default_factory=list)
    outcome: str = ""
    #: Prices the step once the plan has decided it runs: a step its own
    #: inputs leave `skip` can still run after another, and is priced there (1019).
    price_when_run: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    @property
    def label(self) -> str:
        return f"{self.step} {self.subject}".strip()

    @property
    def missing(self) -> list[str]:
        """The paths it must have that are not there now (`requires`)."""
        return [path for path in self.requires if not Path(path).exists()]

    def record(self, steps: list[PlanStep]) -> dict:
        """The step as `plan --json` prints it; `steps` is the whole plan,
        which names the step that writes each missing input."""
        return {
            "step": self.step,
            "subject": self.subject,
            "label": self.label,
            "argv": list(self.argv),
            "reads": list(self.reads),
            "writes": list(self.writes),
            "action": self.action,
            "reason": self.reason,
            "cost": self.cost,
            "needs": self.needs,
            "after": [step.label for step in self.after],
            # What it needs that is not there now (1003): a reader can leave
            # it unchosen while the step that writes it is unchosen too. The
            # writer is named here in the text form's words, so a reader
            # never matches `missing` against `writes` itself (product, 1003).
            "missing": [
                {"path": path, "written_by": _written_by(steps, path)} for path in self.missing
            ],
            "touched": self.touched,
            # The steps run as one `build` (990): `--only` names all or none of those the plan runs.
            "group": self.group or None,
        }


def _p(path) -> str:
    return Path(path).as_posix()


def _against(step: PlanStep, path: Path, header: dict | None, now: dict[str, str]) -> None:
    """`step.action` and `.reason` from an output's header and the present."""
    from policyforge.content.inputs import recorded_under_new_names, stamp_matches

    recorded_sha = (header or {}).get("inputs_sha256")
    step.stamped = [_p(path)]
    if not Path(path).exists():
        step.action, step.reason = RUN, "not yet written"
    elif not recorded_sha:
        step.action, step.reason = RUN, "no stamp (written before outputs were stamped)"
    elif stamp_matches(recorded_sha, now):
        when = str(header.get("generated_at") or "")
        step.action = SKIP
        step.reason = f"inputs unchanged ({recorded_sha[:4]}…{', ' + when if when else ''})"
    else:
        step.action, step.reason = (
            RUN,
            describe_change(recorded_under_new_names(header.get("inputs") or {}), now),
        )


# ---------------------------------------------------------------------------
# the catalogs and the overlays
# ---------------------------------------------------------------------------


def _etl_command(manifest: Path) -> str | None:
    """The `etl-*` command a manifest says its catalog was parsed by, where
    `cli` has it: read from the manifest's `source:`, not from a list."""
    import yaml

    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return None
    found = _ETL.search(str(data.get("source") or "")) if isinstance(data, dict) else None
    return found.group(1) if found and found.group(1) in cli.commands else None


def _declared_pins(config: dict) -> dict:
    """The project's declared catalog pins (1022), refused as `resolve_catalogs`
    refuses them, also when `--controls` leaves the profile unread."""
    from policyforge.frameworks.pins import PinError, declared_pins

    try:
        return declared_pins(config)
    except PinError as exc:
        raise click.UsageError(str(exc)) from exc


def plan_etl(catalog_paths, pins: dict | None = None) -> list[PlanStep]:
    """One step per `etl-*` command the catalogs in scope were parsed by.

    `skip` when every catalog it writes matches the hash its manifest records
    beside its pin, or records none (a catalog committed before the stamps,
    which stands as committed); `held` when one does not match (edited by
    hand, or fetched without restamping); `run` when one is recorded and
    missing. Running one fetches from its source, so it needs the person's
    word. A catalog no command made is the organization's own: a `skip`
    nothing runs.

    `pins` is `frameworks.pins.declared_pins` (1022): {catalog directory:
    the pin the project declares}. A catalog whose recorded pin
    (`source_ref`) is not its declared one is `run`, on the person's word,
    with `--date <declared>`; a missing one is fetched at its declared pin.
    One command writing two catalogs declared at different pins is `held`:
    one fetch can't take both. Without declared pins the plan is as before."""
    from policyforge.ingest.provenance import (
        MISMATCH,
        MISSING,
        VERIFIED,
        read_provenance,
        verify_content,
    )

    pins = pins or {}
    steps: list[PlanStep] = []
    by_command: dict[str, PlanStep] = {}
    wanted_by_command: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for path in catalog_paths:
        path = Path(path)
        key = path.resolve().as_posix()
        if key in seen:
            continue
        seen.add(key)
        manifest = path.parent / "framework.yaml"
        command = _etl_command(manifest)
        if command is None:
            steps.append(
                PlanStep(
                    "etl",
                    path.parent.name,
                    [],
                    reads=[_p(path)],
                    action=SKIP,
                    reason="no etl command made it: the organization's own catalog",
                )
            )
            continue
        step = by_command.get(command)
        if step is None:
            step = PlanStep(command, "", [command], action=SKIP, needs=None)
            by_command[command] = step
            steps.append(step)
        step.subject = ", ".join(filter(None, [step.subject, path.parent.name]))
        step.reads.append(_p(manifest))
        step.writes += [_p(path), _p(manifest)]
        options = {p.name: p for p in cli.commands[command].params}
        out = options.get("out")
        default = getattr(out, "default", None) if out is not None else None
        moved = not isinstance(default, (str, Path)) or Path(default) != path
        if out is not None and step.argv == [command] and moved:
            step.argv = [command, "--out", _p(path)]
        status = verify_content(path.parent, controls_name=path.name)
        pin = read_provenance(manifest).get("source_ref", "")
        said = f"{path.parent.name}: "
        declared = pins.get(path.parent.resolve())
        wanted = declared.pin if declared is not None else None
        if wanted is not None:
            wanted_by_command.setdefault(command, {})[path.parent.name] = wanted
        if status.state == MISMATCH:
            step.action, step.needs = HELD, WORD
            step.reason = said + status.message.split(": ", 1)[-1]
        elif status.state == MISSING and step.action != HELD:
            step.action, step.needs = RUN, WORD
            step.reason = said + f"recorded at pin {pin} and missing; the command fetches it again"
            if wanted is not None and wanted != str(pin):
                step.reason += f", at its declared pin {wanted}"
        elif wanted is not None and wanted != str(pin or "") and step.action != HELD:
            recorded = f"recorded at {pin}" if pin not in (None, "") else "no pin recorded"
            fetch = f"{said}{recorded}, declared {wanted}; the command fetches it"
            step.reason = "; ".join([step.reason, fetch]) if step.action == RUN else fetch
            step.action, step.needs = RUN, WORD
        elif step.action == SKIP:
            shown = (
                f"matches its pin ({pin})"
                if status.state == VERIFIED
                else "no provenance recorded; stands as committed"
            )
            step.reason = "; ".join(filter(None, [step.reason, said + shown]))
    for command, wanted in wanted_by_command.items():
        step = by_command[command]
        if len(set(wanted.values())) > 1:
            named = ", ".join(f"{pin} for {name}" for name, pin in sorted(wanted.items()))
            step.action, step.needs = HELD, WORD
            step.reason = (
                f"the declared pins differ ({named}), and one `{command}` writes them all: "
                "declare one pin for its catalogs"
            )
        elif step.action == RUN:
            step.argv = [*step.argv, "--date", next(iter(wanted.values()))]
    return steps


def plan_seeds(map_paths) -> list[PlanStep]:
    """`crosswalk seed` for each mapped framework, as `crosswalk seed` picks
    them: never run by the plan. An overlay is the organization's, which seed
    never replaces; without one, `map` uses the published pairs."""
    from policyforge.cli.crosswalk import _framework_slug, _published_catalogs
    from policyforge.crosswalk.overlay import (
        DEFAULT_OVERLAY_DIR,
        _declared_frameworks,
        _refusal_reason,
        published_pairs,
    )
    from policyforge.mapping.crosswalk import _is_nist

    controls = _published_catalogs(map_paths)
    steps = []
    for framework in _declared_frameworks(controls):
        if _is_nist(framework) or _refusal_reason(framework) is not None:
            continue
        if not any(published_pairs(controls, framework).values()):
            continue
        overlay = DEFAULT_OVERLAY_DIR / f"{_framework_slug(framework)}.yaml"
        reason = (
            "the organization's overlay; seed never replaces one"
            if overlay.exists()
            else "no overlay: map uses the published pairs, and `crosswalk seed` starts one"
        )
        steps.append(
            PlanStep(
                "crosswalk seed",
                framework,
                ["crosswalk", "seed", "--framework", framework],
                reads=[_p(path) for path in map_paths],
                writes=[_p(overlay)],
                action=SKIP,
                reason=reason,
            )
        )
    return steps


# ---------------------------------------------------------------------------
# the program
# ---------------------------------------------------------------------------


def _options(pairs) -> list[str]:
    argv: list[str] = []
    for flag, value, default in pairs:
        if value is not None and Path(value) != Path(default):
            argv += [flag, _p(value)]
    return argv


def plan_program(
    ctx,
    config: dict,
    *,
    topics_path: Path,
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    reports: dict[str, Path],
) -> list[PlanStep]:
    """The whole plan, in dependency order (the module docstring).

    Planning writes nothing, so under `one_reading` (1005) each catalog file is
    parsed once for the whole plan, not once per topic probed: likewise the
    overlays, each manifest, each catalog's row names, the registry's YAML
    (built once for each of its two readings) and each path's class for a
    config and working directory. Stamps still hash file bytes. The memo ends
    with the plan, before any step runs."""
    from policyforge.frameworks.registry import one_reading

    with one_reading(joining=True):
        return _plan_program(
            ctx,
            config,
            topics_path=topics_path,
            controls_paths=controls_paths,
            crosswalk_path=crosswalk_path,
            parameters_path=parameters_path,
            out_dir=out_dir,
            reports=reports,
        )


def _plan_program(
    ctx,
    config: dict,
    *,
    topics_path: Path,
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    reports: dict[str, Path],
) -> list[PlanStep]:
    """`plan_program`, inside its one reading."""
    from policyforge.cli._common import resolve_catalogs
    from policyforge.cli.build import _estimate_steps, declared_scopes, plan_documents, plan_map
    from policyforge.cli.program import _public_catalogs_on_disk
    from policyforge.config import resolve_config_path
    from policyforge.crosswalk.overlay import DEFAULT_OVERLAY_DIR, provenance_path
    from policyforge.frameworks.elements import DEFAULT_ELEMENTS_DIR
    from policyforge.topics.registry import load_registry

    # The registry first, as `build` reads it: one that does not parse refuses
    # in its one line before a catalog is looked for. A missing one is
    # `plan_documents`' to report, as a plan that cannot build documents.
    with contextlib.suppress(FileNotFoundError):
        load_registry(topics_path)
    config_file = _p(resolve_config_path())
    content = _content_dir(None)
    catalogs = list(resolve_catalogs(controls_paths, config=config, echo=False))
    map_paths = list(controls_paths) or _public_catalogs_on_disk()
    controls_argv = [arg for path in controls_paths for arg in ("--controls", _p(path))]
    topics_argv = _options([("--topics", topics_path, DEFAULT_TOPICS)])
    build_argv = [
        "build",
        *topics_argv,
        *controls_argv,
        *_options(
            [
                ("--crosswalk", crosswalk_path, DEFAULT_CROSSWALK),
                ("--parameters", parameters_path, DEFAULT_PARAMETERS),
                ("--out-dir", out_dir, _DEFAULT_SYNTHESIS_DIR),
            ]
        ),
    ]

    steps: list[PlanStep] = plan_llm_check(config, config_file)
    etl = plan_etl([*catalogs, *map_paths], _declared_pins(config))
    steps += etl
    steps += plan_seeds(map_paths)

    # ---- map and the documents: build's own plan ----------------------------
    try:
        documents = plan_documents(
            ctx,
            config,
            topics_path=topics_path,
            only=(),
            controls_paths=controls_paths,
            crosswalk_path=crosswalk_path,
            parameters_path=parameters_path,
            out_dir=out_dir,
            rebuild=False,
        )
        unbuildable = ""
    except click.UsageError as exc:
        documents = [plan_map(map_paths, crosswalk_path, declared_scopes())]
        unbuildable = exc.format_message().splitlines()[0]
    map_step, *document_steps = documents
    mapped = PlanStep(
        "map",
        "",
        ["map", *controls_argv, *_options([("--out", crosswalk_path, DEFAULT_CROSSWALK)])],
        # frameworks.scoping in the config is one of map's inputs (985).
        reads=[*(_p(path) for path in map_paths), _p(DEFAULT_OVERLAY_DIR), config_file],
        writes=[_p(crosswalk_path), _p(provenance_path(crosswalk_path))],
        action=map_step.action,
        reason=map_step.reason,
        after=[step for step in etl if step.writes],
        # build's own planner decides map from the crosswalk's stamp.
        stamped=[_p(crosswalk_path)],
    )
    steps.append(mapped)

    priced = {id(step): est for step, est in _estimate_steps(document_steps, config)}
    charges = _charges(config)
    topic_names = {step.subject for step in document_steps if step.kind == "synthesize"}
    converted: dict[int, PlanStep] = {id(map_step): mapped}
    built: list[PlanStep] = []
    for step in document_steps:
        reads = [_p(n.path) for n in step.needs if n.path is not None]
        if step.kind == "synthesize":
            reads = [
                _p(topics_path),
                *(_p(path) for path in catalogs),
                _p(crosswalk_path),
                _p(parameters_path),
            ]
        argv = [*build_argv, "--topic", step.subject] if step.subject in topic_names else build_argv
        planned = PlanStep(
            step.kind,
            step.label.split(" ", 1)[1] if " " in step.label else step.subject,
            argv,
            reads=[*reads, config_file],
            writes=[_p(step.path)] if step.path is not None else [],
            action=step.action,
            reason=step.reason,
            after=[converted[id(n)] for n in step.needs if id(n) in converted],
            group="build",
            # build's own planner decides a document from its file's stamp.
            stamped=[_p(step.path)] if step.path is not None else [],
        )
        if step.action == RUN:
            planned.needs = SPEND if charges else None
            est = priced.get(id(step))
            planned.cost = est.usd if est is not None else None
        elif step.action == HELD:
            planned.needs = WORD
        elif step.action in (FAILED, NOT_RUN):
            planned.action, planned.needs = HELD, WORD
            planned.reason = f"{step.action}: {step.reason}"
        converted[id(step)] = planned
        built.append(planned)
    steps += built

    from policyforge.content.matrix import DEFAULT_PATH, traceability_inputs
    from policyforge.reports import recorded

    matrix = PlanStep(
        "traceability",
        "",
        build_argv,
        reads=[_p(content), _p(out_dir), config_file],
        writes=[_p(DEFAULT_PATH)],
        after=list(built),
        group="build",
    )
    if unbuildable:
        matrix.action, matrix.reason = SKIP, f"build cannot run: {unbuildable}"
    else:
        _against(
            matrix,
            DEFAULT_PATH,
            recorded(DEFAULT_PATH),
            traceability_inputs(content, out_dir, config),
        )
    steps.append(matrix)

    # ---- the reports -------------------------------------------------------
    from policyforge.cli.content import check_inputs
    from policyforge.cli.program import coverage_inputs, matrices_inputs, satisfies_inputs

    def report(name: str, argv, reads, after, now, ok=(0,)) -> PlanStep:
        path = reports.get(name) or (DEFAULT_MATRICES if name == "matrices" else None)
        if path is None:
            from policyforge.reports import report_path

            path = report_path(name)
        step = PlanStep(
            name,
            "",
            [*argv, "--out", _p(path)],
            reads=[*reads, config_file],
            writes=[_p(path)],
            after=after,
            ok_codes=ok,
        )
        _against(step, path, recorded(path), now())
        return step

    catalog_reads = [_p(path) for path in catalogs]
    steps.append(
        report(
            "coverage",
            ["coverage", *topics_argv, *controls_argv],
            [_p(topics_path), *catalog_reads, _p(DEFAULT_OVERLAY_DIR)],
            [step for step in etl if step.writes],
            lambda: coverage_inputs(topics_path, controls_paths),
        )
    )
    satisfies = report(
        "satisfies",
        ["satisfies", "--all", *topics_argv, *controls_argv],
        [_p(topics_path), *catalog_reads, _p(content), _p(DEFAULT_OVERLAY_DIR)],
        [*(step for step in etl if step.writes), *built],
        lambda: satisfies_inputs(topics_path, controls_paths, content_dir=content, every=True),
    )
    # `satisfies` refuses a content tree that isn't there; `check` reports none.
    satisfies.requires = [_p(content)]
    steps.append(satisfies)
    steps.append(
        report(
            "check",
            [
                "check",
                *_options(
                    [
                        ("--synthesis-dir", out_dir, _DEFAULT_SYNTHESIS_DIR),
                        ("--topics", topics_path, DEFAULT_TOPICS),
                    ]
                ),
            ],
            [
                _p(content),
                _p(out_dir),
                _p(topics_path),
                "data/frameworks",
                _p(DEFAULT_ELEMENTS_DIR),
            ],
            list(built),
            lambda: check_inputs(content, synthesis_dir=out_dir, topics_path=topics_path),
            ok=(0, 1),
        )
    )

    def matrices_now():
        path = resolve_config_path()
        label = path.as_posix() + ("" if path.exists() else ", absent")
        return matrices_inputs(
            topics_path,
            controls_paths,
            crosswalk_path=crosswalk_path,
            content_dir=content,
            config_label=label,
        )

    steps.append(
        report(
            "matrices",
            [
                "matrices",
                *topics_argv,
                *controls_argv,
                *_options([("--crosswalk", crosswalk_path, DEFAULT_CROSSWALK)]),
            ],
            [_p(topics_path), *catalog_reads, _p(crosswalk_path), _p(content)],
            [mapped, *built],
            matrices_now,
        )
    )

    steps += plan_ssp(config, after=[step for step in etl if step.writes], documents=built)
    steps += plan_sync(config, after=built)
    steps += plan_publish(config, content, built)

    for step in steps:
        if step.step in DOCUMENT_KINDS:
            continue  # decided by build's own rule, upstream included
        ran = [upstream for upstream in step.after if upstream.action == RUN]
        if step.action == SKIP and ran:
            more = f" and {len(ran) - 1} more" if len(ran) > 1 else ""
            step.action, step.reason = RUN, f"after {ran[0].label}{more}"
        missing = step.missing
        if step.action == RUN and missing and not ran:
            step.action, step.reason = SKIP, f"{missing[0]} is not there yet: nothing to read"
    for step in steps:
        # Priced once decided: a workbook promoted to run after a document
        # is priced like one whose own inputs changed (quality on PR 1021).
        if step.price_when_run is not None and step.action == RUN:
            step.price_when_run()
        step.price_when_run = None
    for step in steps:
        if step.action == RUN and step.group == "build" and step.step == "traceability":
            # It runs inside its build, which spends; it calls no model of its
            # own, so it adds nothing to the build's estimate (eng1 on PR 988).
            step.needs = SPEND if any(s.needs == SPEND and s.action == RUN for s in built) else None
            step.cost = 0.0 if step.needs == SPEND else None
    _name_superseded_parses(mapped, built, catalogs, map_paths, crosswalk_path)
    return steps


def _recorded_catalogs(path: Path) -> list:
    """The catalog traces a document or synthesis recorded (`catalog_trace`):
    a tier document's under `generated_by`, a synthesis's at the top."""
    from policyforge.content.provenance import read_generated_by
    from policyforge.textfile import loads_frontmatter

    try:
        metadata = loads_frontmatter(path.read_text(encoding="utf-8")).metadata or {}
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    found = read_generated_by(metadata).get("catalogs") or metadata.get("catalogs")
    return [entry for entry in found or [] if isinstance(entry, dict)]


def _name_superseded_parses(
    mapped: PlanStep, built: list[PlanStep], catalogs, map_paths, crosswalk_path: Path
) -> None:
    """Say where a step was made from a library version's parse that a
    `library reparse` has since replaced (982 part 3, 80's ruling 16487):
    `built from 11.7, parse of <date>, superseded`. Nothing is decided here.
    `map` is already `run` (free) because the catalog's bytes changed; a
    document stays as its own stamp decides it, since what it was drafted
    from is its topic's requirement text, not the parse's kinds."""
    from policyforge import library as lib
    from policyforge.content.inputs import catalog_keys
    from policyforge.crosswalk.overlay import provenance_path

    by_version: dict[tuple[str, str], Path] = {}
    for path in map(Path, [*catalogs, *map_paths]):
        key = lib.library_key(path)
        if key is not None:
            by_version.setdefault(key, path)
    if not by_version:
        return
    try:
        record = json.loads(provenance_path(crosswalk_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    recorded = record.get("inputs") if isinstance(record, dict) else None
    notes = []
    # The crosswalk records each of map's catalogs under the key `catalog_keys` names it by.
    for name, path in catalog_keys(map_paths).items():
        sha = recorded.get(name) if isinstance(recorded, dict) else None
        note = lib.parse_note(path, sha) if isinstance(sha, str) else None
        if note:
            notes.append(f"{name.split(':', 1)[-1]} {note}")
    if notes:
        mapped.reason = "; ".join([mapped.reason, *dict.fromkeys(notes)])
    for step in built:
        said = []
        for stamped in step.stamped:
            for entry in _recorded_catalogs(Path(stamped)):
                library = entry.get("library")
                if not isinstance(library, dict):
                    continue
                key = (str(library.get("version")), str(library.get("export_sha256")))
                path = by_version.get(key)
                note = lib.parse_note(path, str(entry.get("sha256"))) if path else None
                if note:
                    said.append(note)
        if said:
            step.reason = "; ".join([step.reason, *dict.fromkeys(said)])


# ---------------------------------------------------------------------------
# the outputs after the documents
# ---------------------------------------------------------------------------


def _charges(config: dict) -> bool:
    """Whether the configured model charges per token: a step that calls it
    needs spend. A local or self-hosted model does not (`Rates.free`), nor
    does a cascade whose every hop is one, so their steps need nothing and
    run as free steps do (product on 151, after 15541)."""
    from policyforge.llm import spend
    from policyforge.llm.boundary import classify_provider

    return not spend.rates_of(classify_provider(config.get("llm") or {})).free


def plan_llm_check(config: dict, config_file: str) -> list[PlanStep]:
    """`llm-check`, decided from the record it writes (1017).

    The step runs when there is no record, when the `llm:` block's hash
    differs from the record's, when the record was retired (a key's value
    was written, which the hash cannot see; `llm-check-retire`), or when the
    last check failed, so a mended key can be checked again. It skips when
    the last check of this block passed. It is held, needing the person's
    word and priced at nothing, when a variable the key is read from is
    unset: its setting is named, never its value, unless it is the
    provider's default name (`check_record.sayable`). That check would fail
    before any answer. A hosted model's check needs spend, at the estimate
    for its one request per hop; a local model's needs nothing.

    The model-calling steps are not `after` it. `after` means "reads this
    step's output", and a document reads nothing the check writes: with it,
    every changed block would re-run every document, and a failed check
    would stop them."""
    from policyforge.config import load_project_dotenv
    from policyforge.llm import check_record

    path = Path(check_record.RECORD_PATH)
    step = PlanStep(
        "llm-check", "", ["llm-check"], reads=[config_file], writes=[_p(path)], stamped=[_p(path)]
    )
    llm = config.get("llm")
    if not isinstance(llm, dict) or not llm.get("provider"):
        step.action, step.reason = SKIP, "no `llm:` block configured: nothing to check"
        return [step]
    # What `get_provider` would read: the shell first, then `.env` (#623).
    load_project_dotenv(config)
    unsaid = check_record.unsaid_settings(llm)
    if unsaid:
        # The setting's path, never its value: it may be the key, pasted
        # where its name goes (quality, 1018/15808).
        step.action, step.needs = HELD, WORD
        more = f" (and {', '.join(unsaid[1:])})" if len(unsaid) > 1 else ""
        step.reason = (
            f"the variable {unsaid[0]}{more} names is not set, in the shell or .env: the "
            "check would fail before any answer. Set it (the setting holds the "
            "variable's name, the variable holds the key), then plan again"
        )
        return [step]
    unset = check_record.unset_key_variables(llm)
    if unset:
        step.action, step.needs = HELD, WORD
        more = f" (and {', '.join(unset[1:])})" if len(unset) > 1 else ""
        step.reason = (
            f"{unset[0]}{more} is not set, in the shell or .env: the check would fail "
            "before any answer. Set it, then plan again"
        )
        return [step]
    found = check_record.read()
    _against(step, path, found.header if found else None, check_record.inputs_of(llm))
    if step.action == SKIP and found.retired:
        # As with no record (1017/15788): a key's value was written, which
        # the block's hash cannot see.
        when = str(found.header.get("generated_at") or "")
        why = f" ({found.retired_for.replace('-', ' ')})" if found.retired_for else ""
        step.action = RUN
        step.reason = f"the record was retired{why}{', ' + when if when else ''}: check again"
    elif step.action == SKIP and found.verdict != check_record.OK:
        when = str(found.header.get("generated_at") or "")
        what = found.verdict or "no verdict"
        if found.error_type:
            what += f" ({found.error_type})"
        step.action = RUN
        step.reason = f"the last check found {what}{', ' + when if when else ''}: check again"
    if step.action == RUN and _charges(config):
        step.needs = SPEND
        step.cost = check_record.estimate(config).usd
    return [step]


def plan_ssp(config: dict, *, after: list[PlanStep], documents: list[PlanStep]) -> list[PlanStep]:
    """One step per workbook under `output/ssp/`, compared as `ssp` would
    build it again from the arguments its stamp records. A workbook someone
    filled in is held: `ssp` would replace what they typed.

    **And the first workbook** (1019): where `system.name` is declared and
    no workbook is the system's, a step that builds one at `ssp`'s default
    path (`output/ssp/<system-slug>-ssp.xlsx`), with the arguments a bare
    `ssp` records: the configured catalogs and baseline, the ledger and the
    registry at their defaults, and `--no-narratives` unless
    `system.narratives` is declared. A workbook is the system's when it is at
    that path, or its stamp's arguments parse and name no other system
    (`--system-name` left out follows `system.name`; spaces around either
    name don't count), wherever under `output/ssp/` it is, its folders
    included (the plan reads no other directory): then
    its own step carries it, and no second one is named. A blank
    `system.name` names no first workbook, and says nothing.

    A step that drafts narratives is priced by `ssp`'s own figure
    (`ssp.narrative_estimate`, 1019): an estimate, not a bound, with every
    narrative's output at its token limit and its prompt counted from the
    files as they are when the plan reads them; free on a model with no
    per-token charge. A stamped one is
    priced where the plan decides it runs (`price_when_run`), so one whose
    own inputs are unchanged and that runs only after another step is priced
    too."""
    from policyforge.cli._common import configured_baseline, resolve_catalogs
    from policyforge.cli.ssp import ARGV, declared_narratives, default_out, ssp_argv, ssp_inputs
    from policyforge.ssp.workbook import read_stamp

    system = config.get("system")
    name = system.get("name") if isinstance(system, dict) else None
    name = name if isinstance(name, str) else ""
    served = False
    steps = []
    # Its folders too (eng4 on PR 1021): a workbook kept in one is a
    # workbook of the system's like one at the top.
    for path in sorted(SSP_DIR.rglob("*.xlsx")):
        step = PlanStep("ssp", _p(path), ["ssp", "--out", _p(path)], writes=[_p(path)])
        stamp = read_stamp(path)
        argv = stamp[0].get(ARGV) if stamp is not None else None
        if stamp is None or not (
            isinstance(argv, list) and argv[:1] == ["ssp"] and all(isinstance(a, str) for a in argv)
        ):
            step.action, step.needs = HELD, WORD
            step.reason = "no stamp: written before workbooks were stamped, or not by ssp"
            steps.append(step)
            continue
        header, edited = stamp
        parsed = _ssp_step(
            config,
            step,
            argv,
            after=after,
            documents=documents,
            unparsed="its recorded arguments no longer parse",
        )
        if parsed is None:
            steps.append(step)
            continue
        params, narratives, content_root = parsed
        recorded = params.get("system_name")
        served = served or (recorded or "").strip() in ("", name.strip())
        if edited:
            step.action, step.needs = HELD, WORD
            step.reason = "filled in since it was generated: ssp would replace what was typed"
            steps.append(step)
            continue
        given = params.get("baseline")
        catalogs = resolve_catalogs(params.get("controls_paths") or (), config=config, echo=False)
        baseline = (given.lower() if given else None) or configured_baseline(config)
        now = ssp_inputs(
            config,
            catalogs,
            parameters_path=params["parameters_path"],
            topics_path=params["topics_path"],
            content_root=content_root,
            baseline=baseline,
            system_name=params.get("system_name"),
            narratives=narratives,
        )
        _against(step, path, header, now)
        if narratives:
            # Priced where it ends up `run`: here, or after the step it
            # follows has been decided (`plan`'s pass after this one).
            step.price_when_run = partial(
                _price_narratives, config, step, params, content_root, catalogs, baseline
            )
            step.needs = SPEND if _charges(config) else None
            if step.action != RUN:
                step.reason += "; narratives are drafted by a model"
        elif "--no-narratives" in argv and _declares_narratives(config):
            step.reason += (
                "; system.narratives is declared, and this workbook's arguments say "
                "--no-narratives: `policyforge ssp` without it drafts them"
            )
        steps.append(step)

    out = default_out(name)
    if not name.strip() or out.exists() or served:
        return steps
    step = PlanStep("ssp", _p(out), ["ssp", "--out", _p(out)], writes=[_p(out)])
    steps.append(step)
    try:
        declared = declared_narratives(config)
    except click.ClickException as exc:
        step.action, step.needs, step.reason = HELD, WORD, exc.format_message()
        return steps
    defaults = cli.commands["ssp"].make_context("ssp", ["--out", _p(out)]).params
    argv = ssp_argv(
        (),
        baseline=None,
        system_name=None,
        narratives=None if declared is not None else False,
        parameters_path=defaults["parameters_path"],
        topics_path=defaults["topics_path"],
        content_dir=None,
        out=out,
    )
    parsed = _ssp_step(
        config,
        step,
        argv,
        after=after,
        documents=documents,
        unparsed="the arguments ssp defaults to do not parse",
    )
    if parsed is None:
        return steps
    params, narratives, content_root = parsed
    step.action, step.reason = RUN, f"no workbook yet for {name.strip()}"
    step.stamped = [_p(out)]
    try:
        catalogs = resolve_catalogs((), config=config, echo=False)
        baseline = configured_baseline(config)
    except click.ClickException as exc:
        step.action, step.needs = HELD, WORD
        step.reason = f"ssp would refuse it: {exc.format_message()}"
        return steps
    if narratives:
        _price_narratives(config, step, params, content_root, catalogs, baseline)
    return steps


def _declares_narratives(config: dict) -> bool:
    from policyforge.cli.ssp import declared_narratives

    try:
        return declared_narratives(config) is True
    except click.ClickException:
        return False


def _ssp_step(
    config: dict,
    step: PlanStep,
    argv: list[str],
    *,
    after: list[PlanStep],
    documents: list[PlanStep],
    unparsed: str,
) -> tuple[dict, bool, Path | None] | None:
    """`step` as `ssp` would run `argv`: parsed by `ssp`'s own options, as a
    stamp's arguments are, with what it reads and runs after. (params,
    narratives, content root), or None where the step is held for it."""
    from policyforge.cli.ssp import narratives_on

    step.argv = list(argv)
    try:
        params = cli.commands["ssp"].make_context("ssp", list(argv[1:])).params
    except click.ClickException as exc:
        step.action, step.needs = HELD, WORD
        step.reason = f"{unparsed}: {exc.format_message()}"
        return None
    try:
        narratives = narratives_on(config, params.get("narratives"))
    except click.ClickException as exc:
        step.action, step.needs, step.reason = HELD, WORD, exc.format_message()
        return None
    content_root = _content_dir(params.get("content_dir")) if narratives else None
    step.reads = [
        _p(params["parameters_path"]),
        _p(params["topics_path"]),
        *([_p(content_root)] if content_root is not None else []),
    ]
    step.after = [*after, *(documents if narratives else [])]
    return params, narratives, content_root


def _price_narratives(
    config: dict, step: PlanStep, params: dict, content_root: Path, catalogs, baseline
) -> None:
    """A step that drafts narratives, priced by `ssp`'s own figure: the
    requests and prompt tokens its spend plan is given (`narrative_estimate`),
    with the output at the narrative token limit, as `ssp`'s spend check
    prices them (1019). An estimate: the prompt is counted from characters,
    from the files as they are now.
    Nothing is sent: the figure is computed from the files. A refusal `ssp`
    would make holds the step, naming it."""
    from policyforge.cli.ssp import narrative_estimate
    from policyforge.llm import spend
    from policyforge.llm.boundary import classify_provider
    from policyforge.parameters.ledger import LedgerError
    from policyforge.ssp.narrative import NARRATIVE_TOKENS

    try:
        # What `ssp` says on its way to the figure is `ssp`'s to say when it runs.
        with contextlib.redirect_stdout(io.StringIO()):
            calls, tokens = narrative_estimate(
                config,
                catalogs,
                baseline=baseline,
                parameters_path=params["parameters_path"],
                topics_path=params["topics_path"],
                content_root=content_root,
                system_name=params.get("system_name"),
            )
    except (click.ClickException, LedgerError) as exc:
        said = exc.format_message() if isinstance(exc, click.ClickException) else str(exc)
        step.action, step.needs, step.cost = HELD, WORD, None
        step.reason = f"ssp would refuse it: {said}"
        return
    rates = spend.rates_of(classify_provider(config.get("llm") or {}))
    drafted = f"; narratives are drafted by a model: {calls} requests to {rates.model}"
    if rates.free:
        step.needs, step.cost = None, None
        step.reason += f"{drafted}, which has no per-token charge"
        return
    step.needs = SPEND
    step.cost = spend.Estimate(rates, calls, tokens, NARRATIVE_TOKENS).usd
    if step.cost is None:
        step.reason += f"{drafted}, not priced: {rates.describe()}"
    else:
        step.reason += (
            f"{drafted}, estimated: every narrative's output at its {NARRATIVE_TOKENS}-token "
            "limit, its prompt counted from the files as they are now"
        )


def plan_sync(config: dict, *, after: list[PlanStep]) -> list[PlanStep]:
    """`zardoz sync`, where a corpus has been synced: `run` when the tree it
    read has changed since. A corpus that reads Confluence needs the
    person's word: the sync fetches from the host."""
    from policyforge.zardoz.corpus import load_corpus

    step = PlanStep("zardoz sync", "", ["zardoz", "sync"], writes=[_p(CORPUS_DIR)])
    try:
        corpus = load_corpus(CORPUS_DIR, config=config)
    except FileNotFoundError:
        step.action, step.reason = SKIP, "nothing synced yet; `zardoz sync` builds the corpus"
        return [step]
    except ValueError as exc:
        step.action, step.needs, step.reason = HELD, WORD, str(exc).splitlines()[0]
        return [step]
    if corpus.content_dir:
        step.argv += ["--content-dir", _p(corpus.content_dir)]
        step.reads = [_p(corpus.content_dir)]
        step.after = list(after)
    if corpus.host:
        step.needs = WORD
    changes = corpus.tree_changes()
    if changes is None:
        step.action, step.reason = SKIP, "synced from no tree, so there is none to compare"
    elif changes.tree_gone:
        step.action, step.reason = RUN, f"the tree it read ({corpus.content_dir}) is gone"
    elif changes:
        step.action = RUN
        step.reason = (
            f"{len(changes.changed)} changed, {len(changes.not_indexed)} not indexed, "
            f"{len(changes.removed)} removed since the last sync"
        )
    else:
        step.action, step.reason = SKIP, "the corpus holds the tree as it is"
    return [step]


def plan_publish(config: dict, content: Path, built: list[PlanStep]) -> list[PlanStep]:
    """`publish --apply` per document that declares a page in the store
    `publish` would write to, told from the `published:` record in the file
    (product's 15066, Q2): changed since, the same body, never published, or
    unknown where the file was pulled and never published from here
    (`publish`'s own dry run decides). Nothing is fetched."""
    from policyforge.cli.content import _target_kind
    from policyforge.content.provenance import body_published_digest, read_published
    from policyforge.content.tree import load_content_tree

    if not content.is_dir():
        return []
    kind = _target_kind(None, config)
    key = "github_wiki" if kind == "github-wiki" else "confluence"
    documents, _problems = load_content_tree(content)
    by_path = {step.writes[0]: step for step in built if step.writes}
    steps = []
    for doc in documents:
        declared = doc.targets.get(key)
        if declared is None or (key == "confluence" and not doc.space):
            continue
        block = declared if isinstance(declared, dict) else {}
        where = block.get("space") or block.get("repository") or ""
        title = block.get("title") or doc.title
        record = read_published(doc.metadata, kind)
        pulled = block.get("version" if key == "confluence" else "commit")
        step = PlanStep(
            "publish",
            doc.relative_path,
            ["publish", "--apply", "--only", doc.relative_path],
            reads=[_p(doc.path)],
            writes=[f"{kind}:{where}/{title}"],
            needs=PUBLISH,
            after=[s for s in [by_path.get(_p(doc.path))] if s is not None],
        )
        if not record:
            step.reason = (
                f"unknown: pulled at {pulled} and never published from here; "
                "publish's own dry run decides"
                if pulled
                else "never published"
            )
        elif record.get("body_sha256") == body_published_digest(doc.body):
            step.action = SKIP
            step.reason = f"the page has this body (published {record.get('published_at', '?')})"
        else:
            step.reason = f"changed since it was published ({record.get('published_at', '?')})"
        steps.append(step)
    return steps


# ---------------------------------------------------------------------------
# --since
# ---------------------------------------------------------------------------


def _written_by(steps: list[PlanStep], path: str) -> str:
    """Which of `steps` writes `path` or under it, as the plan's text names
    it: `build` when every one is a step of the one `build` run, else the
    first one's label and how many more."""
    writers = [
        step
        for step in steps
        # A publishing step writes `<kind>:<where>/<title>`, a page, not a path.
        if step.needs != PUBLISH
        and any(_within(Path(written).resolve(), path) for written in step.writes)
    ]
    if not writers:
        return "no step in this plan"
    if all(step.group == "build" for step in writers):
        return "build"
    more = f" and {len(writers) - 1} more" if len(writers) > 1 else ""
    return writers[0].label + more


def _within(changed: Path, read: str) -> bool:
    read_path = Path(read).resolve()
    return changed == read_path or read_path in changed.parents


def mark_touched(steps: list[PlanStep], since: Path) -> None:
    """`touched` on each step: the changed path is one it reads or under one,
    or a step upstream of it is touched."""
    changed = Path(since).resolve()
    for step in steps:
        step.touched = any(_within(changed, read) for read in step.reads) or any(
            upstream.touched for upstream in step.after
        )


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def _reports(ctx, param, values) -> dict[str, Path]:
    found = {}
    for value in values:
        name, sep, path = value.partition("=")
        if not sep or name not in REPORT_NAMES or not path:
            raise click.BadParameter(
                f"{value!r}: give NAME=FILE, NAME one of {', '.join(REPORT_NAMES)}"
            )
        found[name] = Path(path)
    return found


def _confirm(prompt: str) -> bool | None:
    """The person's answer, or None where there is no answer to read (closed
    input: cron, a pipe, `< /dev/null`), so the run goes on to the free steps
    (eng4 on PR 988). A Ctrl-C at the question still stops the run."""
    try:
        return click.confirm(carried(prompt), default=False)
    except click.exceptions.Abort as exc:
        # click raises Abort for both; the one it caught is the context.
        if isinstance(exc.__context__, KeyboardInterrupt):
            raise
        return None


def _ask(prompt: str, yes: bool) -> bool | None:
    """A yes before a paid step; `--yes` answers it (within the ceiling,
    which `run_plan` has checked). None: nobody answered."""
    if yes:
        return True
    return _confirm(prompt)


def _ask_publish(prompt: str, yes: bool) -> bool | None:
    """A yes before a publishing step, which `--yes` never gives (product's
    15156): None where nobody is asked, under `--yes` or with no answer to
    read."""
    if yes:
        return None
    return _confirm(prompt)


def _takes_max_cost(argv: list[str]) -> bool:
    command = cli.commands.get(argv[0]) if argv else None
    return command is not None and any(p.name == "max_cost" for p in command.params)


def _unattended(argv: list[str]) -> list[str]:
    """`argv` with `--yes` where its command asks before it drafts
    (`unattended_by`): the plan asked already, or the step is free (1019)."""
    command = cli.commands.get(argv[0]) if argv else None
    if "--yes" in getattr(command, "unattended_by", ()) and "--yes" not in argv:
        return [*argv, "--yes"]
    return argv


def _named(step: PlanStep, pages: tuple[str, ...]) -> bool:
    """`--publish` names this step's page: `all`, or its path in the content
    tree or as the file's path."""
    given = {Path(page).as_posix().removeprefix("./") for page in pages}
    return "all" in given or step.subject in given or (step.reads and step.reads[0] in given)


def _invoke(argv: list[str]) -> int:
    """Run one step's command in this process, and its exit code."""
    try:
        code = cli.main(args=list(argv), prog_name="policyforge", standalone_mode=False)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except click.exceptions.Abort:
        return 1
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    return code if isinstance(code, int) else 0


def _figure(cost: float | None, free: bool) -> str:
    from policyforge.llm import spend

    if free:
        return "$0.00"
    return spend.usd(cost) if cost is not None else "unpriced"


def _did_not_finish(step: PlanStep) -> bool:
    """The step ran and failed, ran and left its stamped output unwritten
    (999), or was not run because one it reads from did one of those (990):
    the last keeps the rule going down the chain."""
    return step.outcome.startswith(("failed (exit ", NOT_WRITTEN)) or step.outcome.endswith(
        " did not finish"
    )


def _as_found(path: str) -> tuple[int, int, str] | None:
    """What a written file is now, to tell after a run whether it was
    written: its modified time, size and digest; None when it is not there.
    A rewrite of the very same bytes within the file system's clock tick
    reads as not written; a run follows the last write by far more."""
    import hashlib

    try:
        found = Path(path).stat()
        held = Path(path).read_bytes()
    except OSError:
        return None
    return (found.st_mtime_ns, found.st_size, hashlib.sha256(held).hexdigest())


def _ended(step: PlanStep, code: int, ok: tuple[int, ...], before: dict[str, object]) -> str:
    """The outcome of a step its command ran for: failed by its exit code, or
    finished only when it wrote every output the plan read a stamp from
    (product's principle, 998/15416); a stamped output left as it was found
    means the plan's next comparison would read the old one."""
    if code not in ok:
        return f"failed (exit {code})"
    left = [path for path in step.stamped if _as_found(path) in (None, before[path])]
    if left:
        return f"{NOT_WRITTEN}: exit {code}, but {left[0]} was not written"
    return DONE


def _unfinished(steps: list[PlanStep], step: PlanStep) -> PlanStep | None:
    """The first step this one reads from that did not finish (990), or None.
    The steps of one `build` run are one: what any of them reads from outside
    the build."""
    members = (
        [s for s in steps if s.group == "build" and s.action == RUN]
        if step.group == "build"
        else [step]
    )
    for member in members:
        for upstream in member.after:
            if upstream in members or upstream.action != RUN:
                continue
            if _did_not_finish(upstream):
                return upstream
    return None


def chosen_build(steps: list[PlanStep], only: tuple[str, ...]) -> str | None:
    """Why `--only` cannot be run as named, for the `build` steps: they are one
    `build` run, so they are chosen together or not at all (990). None when
    it can."""
    members = [s for s in steps if s.group == "build" and s.action == RUN]
    named = [s for s in members if s.label in only]
    if not named or len(named) == len(members):
        return None
    left = [s.label for s in members if s.label not in only]
    return (
        "the document steps are one `build` run, so --only names all of them or none; "
        f"not named: {', '.join(left)}"
    )


def run_plan(
    steps: list[PlanStep],
    *,
    config: dict,
    yes: bool,
    publish: tuple[str, ...] = (),
    only: tuple[str, ...] | None = None,
) -> None:
    """Run the plan's `run` steps in order (the module docstring).

    `config` carries the ceiling (`budget.max_usd`, or `--max-cost` over
    it); each paid step is run with `--max-cost` set to what is left of it,
    and one whose command takes no `--max-cost` is not run under a ceiling.
    `publish` is `--publish`'s pages. `only`, when given, is `--only`'s
    labels: a step not named is `not chosen` (990). A step that leaves its
    stamped output unwritten did not finish (999), and a step that reads from
    one that failed or did not finish is not run (990)."""
    from policyforge.llm import spend
    from policyforge.llm.boundary import classify_provider

    free = spend.rates_of(classify_provider(config.get("llm") or {})).free
    ceiling = spend.ceiling_of(config)
    spent = 0.0
    build_outcome = ""
    build_ran = False
    for step in steps:
        if step.action != RUN:
            continue
        if step.group == "build" and build_ran:
            continue  # its outcome was set when the one `build` ran
        if only is not None and step.label not in only:
            step.outcome = NOT_CHOSEN
            continue
        if step.needs == WORD:
            step.outcome = "not run: it waits for the person's word"
            continue
        unfinished = _unfinished(steps, step)
        if unfinished is not None:
            step.outcome = f"not run: {unfinished.label} did not finish"
            if step.group == "build":
                build_outcome = step.outcome
            continue
        missing = step.missing
        if missing:
            step.outcome = (
                f"not run: {missing[0]} is not there (the step that writes it did not run)"
            )
            continue
        argv, needs, cost, ok = step.argv, step.needs, step.cost, step.ok_codes
        if step.group == "build":
            if build_outcome:
                step.outcome = build_outcome
                continue
            members = [s for s in steps if s.group == "build" and s.action == RUN]
            paid = [s for s in members if s.needs == SPEND and s.step in DOCUMENT_KINDS]
            needs = SPEND if paid else None
            cost = None if any(s.cost is None for s in paid) else sum(s.cost for s in paid)
            argv = [*step.argv[: step.argv.index("--topic")]] if "--topic" in argv else argv
            argv = [*argv, "--yes"]
        label = "build" if step.group == "build" else step.label
        if needs == SPEND and ceiling is not None:
            # What is left, as it is passed. A command refuses a --max-cost
            # that is not above zero, and a room under $0.00005 is passed as
            # 0.0000 (eng4 and eng1 on PR 988): it is spent, and says so.
            room = round(ceiling - spent, 4)
            if not free and room <= 0:
                step.outcome = "not run: the ceiling is spent"
                if step.group == "build":
                    build_outcome = step.outcome
                continue
            if _takes_max_cost(argv):
                argv = [*argv, "--max-cost", f"{room:.4f}"]
            elif not free:
                step.outcome = (
                    f"not run: a ceiling is set, and `{argv[0]}` takes no --max-cost to hold it"
                )
                continue
        if needs == SPEND and yes:
            covered = cost is not None and (
                free or (ceiling is not None and spent + cost <= ceiling)
            )
            if not covered:
                step.outcome = (
                    "not run: --yes runs a paid step only when it is priced and the "
                    "ceiling (`budget.max_usd` or --max-cost) covers it"
                )
                if step.group == "build":
                    build_outcome = step.outcome
                continue
        asked = f"{label}: spend (estimated {_figure(cost, free)}); run it?"
        answer = _ask(asked, yes) if needs == SPEND else True
        if not answer:
            step.outcome = "not run: declined" if answer is False else "not run: nobody answered"
            if step.group == "build":
                build_outcome = step.outcome
            continue
        if needs == PUBLISH:
            sends = f"--publish {step.subject} sends it to {step.writes[0]}"
            if publish:
                if not _named(step, publish):
                    step.outcome = f"not run: needs publish ({sends})"
                    continue
            else:
                answer = _ask_publish(f"{label}: publish to {step.writes[0]}; run it?", yes)
                if answer is None:
                    step.outcome = f"not run: needs publish ({sends})"
                    continue
                if not answer:
                    step.outcome = "not run: declined"
                    continue
        if step.group != "build":
            argv = _unattended(argv)
        # One `build` run makes every member: each is finished by its own output.
        ran = (
            [s for s in steps if s.group == "build" and s.action == RUN]
            if step.group == "build"
            else [step]
        )
        before = {path: _as_found(path) for member in ran for path in member.stamped}
        say(f"-> policyforge {' '.join(argv)}")
        code = _invoke(argv)
        for member in ran:
            member.outcome = _ended(member, code, ok, before)
        # What a command that exited as finishing spent is spent, written or not.
        if code in ok and needs == SPEND and cost:
            spent += cost
        if step.group == "build":
            build_ran = True


@declares(
    calls_model=True,
    writes=("output", "content", "catalog", "confluence", "wiki"),
    interactive=True,
    unattended_by=("--yes",),
)
@cli.command("plan")
@click.option(
    "--topics",
    "topics_path",
    default=DEFAULT_TOPICS,
    type=RegistryPath(path_type=Path),
    help="Topic registry the program is built from.",
)
@controls_option("Path to a controls.json (one per loaded framework). Repeatable.")
@click.option(
    "--crosswalk",
    "crosswalk_path",
    default=DEFAULT_CROSSWALK,
    type=click.Path(path_type=Path),
    help="Where the crosswalk is kept (`policyforge map --out`).",
)
@click.option(
    "--parameters",
    "parameters_path",
    default=DEFAULT_PARAMETERS,
    type=click.Path(path_type=Path),
    help="Ledger of decided organization-defined parameter values.",
)
@click.option(
    "--out-dir",
    default=_DEFAULT_SYNTHESIS_DIR,
    type=click.Path(path_type=Path),
    help="Where the synthesis files are kept.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the plan as JSON.")
@click.option(
    "--since",
    default=None,
    type=click.Path(path_type=Path),
    help="The file that changed: each step says whether the change reaches it.",
)
@click.option(
    "--report",
    "reports",
    multiple=True,
    callback=_reports,
    metavar="NAME=FILE",
    help="Where a report is kept, if not its canonical file (coverage, satisfies, check, "
    "matrices). Repeatable.",
)
@click.option(
    "--run",
    "run_",
    is_flag=True,
    help="Run the plan's steps, asking before paid and publishing ones.",
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    help="With --run: run the paid steps whose estimates the ceiling (budget.max_usd or "
    "--max-cost) covers, unasked. It answers nothing else: never a publishing step.",
)
@click.option(
    "--publish",
    "publish",
    multiple=True,
    metavar="PAGE",
    help="With --run: publish this document's page (its path in the content tree), unasked; "
    "`all` for every page the plan would publish. Repeatable. Pages not named are not "
    "published.",
)
@click.option(
    "--only",
    "only",
    multiple=True,
    metavar="LABEL",
    help="With --run: run only this step, by its label as --json gives it (repeatable). "
    "Steps not named are not run; the document steps the plan runs are one build, "
    "named all or none. "
    "--yes and --publish still answer within the steps named.",
)
@max_cost_option
@click.pass_context
def plan_cmd(
    ctx,
    topics_path: Path,
    controls_paths,
    crosswalk_path: Path,
    parameters_path: Path,
    out_dir: Path,
    as_json: bool,
    since: Path | None,
    reports: dict[str, Path],
    run_: bool,
    yes: bool,
    publish: tuple[str, ...],
    only: tuple[str, ...],
    max_cost: float | None,
):
    """Plan everything the project would rebuild, in dependency order.

    Each step: the command that runs it, what it reads and writes, `run`,
    `skip` or `held` and why, its estimated cost where it spends, what it
    needs before it runs (spend, publish, or the person's word), the steps it
    runs after, and an input it must have that is not there now (`missing`,
    with the step that writes it). Computing it makes no model call and
    sends nothing off this machine.

    With --run, runs the free steps, asks before each paid or publishing
    one, and leaves the steps that need a person's word. --yes answers the
    paid steps whose estimates the ceiling covers, and nothing else. A
    publishing step is answered only by --publish, naming its page or `all`;
    under --yes, or where nobody answers, it is reported `not run: needs
    publish` with the page it would have sent. A step whose command exits
    as finishing but leaves the output the plan reads its stamp from
    unwritten did not finish. A step that reads from one that failed or did
    not finish is not run. --only runs the steps named and no other. Exits 1
    when a step it meant to run (with --only, a step named) didn't finish.
    """
    if as_json and run_:
        raise click.UsageError("--json prints the plan and --run runs it; pass one.")
    if yes and not run_:
        raise click.UsageError("--yes answers --run's questions; pass --run too.")
    if publish and not run_:
        raise click.UsageError("--publish answers --run's publishing steps; pass --run too.")
    if only and not run_:
        raise click.UsageError("--only chooses --run's steps; pass --run too.")
    import sys

    from policyforge.llm import spend
    from policyforge.llm.boundary import classify_provider

    config = budgeted(load_config(), max_cost)
    # With --json, stdout is the plan alone: a note a planner prints (the
    # catalog set in use, say) goes to stderr.
    with contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext():
        steps = plan_program(
            ctx,
            config,
            topics_path=topics_path,
            controls_paths=controls_paths,
            crosswalk_path=crosswalk_path,
            parameters_path=parameters_path,
            out_dir=out_dir,
            reports=reports,
        )
    if since is not None:
        mark_touched(steps, since)
        if not any(_within(Path(since).resolve(), read) for s in steps for read in s.reads):
            say(f"note: no step reads {_p(since)}; check the path.", err=True)
    rates = spend.rates_of(classify_provider(config.get("llm") or {}))
    paid = [s for s in steps if s.action == RUN and s.needs == SPEND]
    total = None if any(s.cost is None for s in paid) else sum(s.cost for s in paid)
    counts = {a: sum(1 for s in steps if s.action == a) for a in (RUN, SKIP, HELD)}
    waiting = {
        n: sum(1 for s in steps if s.action == RUN and s.needs == n) for n in (SPEND, PUBLISH, WORD)
    }
    summary = {
        **counts,
        "needs": waiting,
        "estimated_usd": 0.0 if rates.free and paid else total,
        "model": rates.model,
    }
    if since is not None:
        summary["touched"] = sum(1 for s in steps if s.action == RUN and s.touched)
        summary["already_stale"] = sum(1 for s in steps if s.action == RUN and not s.touched)
    if as_json:
        document = {
            "since": _p(since) if since is not None else None,
            "steps": [s.record(steps) for s in steps],
            "summary": summary,
        }
        say(json.dumps(document, indent=2))
        return

    width = max(len(s.label) for s in steps)
    for s in steps:
        extra = []
        if s.action == RUN and s.needs:
            extra.append(f"needs {s.needs}")
        if s.action == RUN and s.needs == SPEND and s.cost is not None:
            extra.append(_figure(s.cost, rates.free))
        if since is not None and s.action == RUN:
            extra.append("touched" if s.touched else "already stale")
        if s.action == RUN:
            extra += [
                f"missing {path}, written by {_written_by(steps, path)}" for path in s.missing
            ]
        shown = f"  [{', '.join(extra)}]" if extra else ""
        say(f"{s.label:<{width}}  {s.action:<7} {s.reason}{shown}".rstrip())
    figure = _figure(total, rates.free) if paid else "$0.00"
    said = ", ".join(f"{count} {name}" for name, count in waiting.items() if count)
    say(
        f"{counts[RUN]} run, {counts[SKIP]} skipped, {counts[HELD]} held; "
        f"estimated cost {figure} (planner, {rates.model})"
        + (f"; waiting on: {said}" if said else "")
        + (
            f"; {summary['touched']} touched by {_p(since)}, "
            f"{summary['already_stale']} already stale"
            if since is not None
            else ""
        )
    )
    if not run_:
        return
    pages = [s for s in steps if s.action == RUN and s.needs == PUBLISH]
    unknown = [
        page for page in publish if page != "all" and not any(_named(s, (page,)) for s in pages)
    ]
    if unknown:
        raise click.UsageError(
            f"--publish {unknown[0]}: the plan publishes no such page"
            + (f" (it would publish: {', '.join(s.subject for s in pages)})" if pages else "")
            + "."
        )
    labels = {s.label for s in steps}
    strange = [label for label in only if label not in labels]
    if strange:
        raise click.UsageError(f"--only {strange[0]}: the plan has no such step.")
    whole = chosen_build(steps, only) if only else None
    if whole:
        raise click.UsageError(f"--only: {whole}.")
    interrupted = False
    try:
        run_plan(steps, config=config, yes=yes, publish=publish, only=only or None)
    except click.exceptions.Abort:
        interrupted = True  # Ctrl-C at a question: say what ran before it
    unrun = [s for s in steps if s.action == RUN and s.outcome not in (DONE, NOT_CHOSEN)]
    for s in steps:
        if s.action == RUN:
            say(f"{s.label}: {s.outcome or ('not run: stopped' if interrupted else 'not run')}")
        elif s.label in only and s.action == SKIP:
            say(f"{s.label}: {NO_LONGER_STALE}")
        elif s.label in only:
            # Held (or not plannable) is still stale: a step named that did
            # not run, with the plan's reason (990, quality 15338, eng1 15344).
            say(f"{s.label}: not run: {s.action}: {s.reason}")
            unrun.append(s)
    if interrupted:
        raise click.exceptions.Abort()
    if unrun:
        raise SystemExit(1)
