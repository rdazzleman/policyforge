"""`crosswalk affected`: which built documents an overlay change touches (955)."""

from __future__ import annotations

from pathlib import Path

import click

from policyforge.cli import declares
from policyforge.cli._common import (
    _DEFAULT_SYNTHESIS_DIR,
    RegistryPath,
    _content_dir,
    controls_option,
    load_catalogs,
    reads_catalogs_once,
    resolve_catalogs,
    say,
)
from policyforge.cli.crosswalk import (
    _default_framework,
    _open_overlay,
    _overlay_path,
    _published_catalogs,
    crosswalk_group,
)


def _planned(controls_paths, decisions_path: Path, framework, overlay, re_decide: bool):
    """The catalogs as they would read with `decisions_path` applied to its
    overlay, and the overlays that would be: the file is checked and applied
    by `crosswalk review --decisions`' own steps (`crosswalk.decisions`), to a
    copy, so nothing is written. Returns (controls, overlays, the plan)."""
    import copy

    from policyforge.crosswalk.decisions import DecisionsError, apply_decisions, load_decisions
    from policyforge.crosswalk.overlay import (
        DEFAULT_OVERLAY_DIR,
        OverlayError,
        apply_overlays,
        load_overlays,
        overlay_files,
    )

    # Whole, as `crosswalk review` reads them (982): a decision on a row of
    # a reference statement is checked and applied like any other.
    published = _published_catalogs(controls_paths, whole=True)
    framework = framework or _default_framework(published)
    path = _overlay_path(framework, overlay)
    if not path.exists():
        raise click.ClickException(
            f"No overlay at {path}. Run `policyforge crosswalk propose` first."
        )
    # `build` reads the overlays in DEFAULT_OVERLAY_DIR and no others, so a
    # report on one elsewhere would name redrafts no build makes (eng5, PR 961).
    if path.resolve() not in {each.resolve() for each in overlay_files()}:
        raise click.ClickException(
            f"{path} is not in {DEFAULT_OVERLAY_DIR.as_posix()}/, the overlays `build` reads, "
            "so applying this file to it would redraft nothing. Report on the overlay there."
        )
    record = _open_overlay(path, framework, published)
    try:
        decisions = load_decisions(decisions_path, record, controls=published, re_decide=re_decide)
        planned = copy.deepcopy(record)
        applied = apply_decisions(
            planned, decisions, controls=published, who="", today="", re_decide=re_decide
        )
        # Today's overlays, with this one as the file would leave it.
        overlays = [
            o
            for o in load_overlays()
            if not (
                (o.path is not None and Path(o.path).resolve() == path.resolve())
                or o.framework.casefold() == planned.framework.casefold()
            )
        ]
        overlays.append(planned)
        controls = _published_catalogs(controls_paths, whole=True)
        apply_overlays(controls, overlays)
    except (DecisionsError, OverlayError) as exc:
        raise click.ClickException(str(exc)) from exc
    plan = {
        "file": decisions_path.as_posix(),
        "overlay": path.as_posix(),
        "decided": applied.decided,
        "changes": [
            {
                "requirement": c.requirement,
                "control": c.control,
                "action": c.action,
                "entry": c.entry,
                "redecided": c.redecided,
            }
            for c in applied.changes
            if c.action != "seeded"
        ],
        "skipped": [{"requirement": r, "control": c} for r, c in applied.skipped],
    }
    return controls, overlays, plan


@declares(calls_model=False, writes=("nothing",))
@crosswalk_group.command("affected")
@click.option(
    "--topics",
    "topics_path",
    default=Path("config/topics.yaml"),
    type=RegistryPath(exists=True, dir_okay=False, path_type=Path),
    help="Topic registry the syntheses were drawn from.",
)
@controls_option("A controls.json, as `synthesize` was given it. Repeatable.")
@click.option(
    "--synthesis-dir",
    default=_DEFAULT_SYNTHESIS_DIR,
    type=click.Path(path_type=Path),
    help="Where the syntheses were written (default: output/synthesis).",
)
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="The content tree the documents are written in (default: config, then docs/).",
)
@click.option(
    "--decisions",
    "decisions_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Report on the overlay as this `crosswalk review --decisions` file would leave "
    "it, instead of as it stands. Nothing is written.",
)
@click.option("--framework", default=None, help="With --decisions: the framework it maps.")
@click.option(
    "--overlay",
    type=click.Path(path_type=Path),
    default=None,
    help="With --decisions: the overlay it applies to (default: the framework's); "
    "one in config/crosswalks/, the overlays `build` reads.",
)
@click.option(
    "--re-decide",
    "re_decide",
    is_flag=True,
    help="With --decisions: as `crosswalk review --re-decide` would apply it.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON.")
@reads_catalogs_once
def crosswalk_affected(
    topics_path: Path,
    controls_paths,
    synthesis_dir: Path,
    content_dir: Path | None,
    as_json: bool,
    decisions_path: Path | None = None,
    framework: str | None = None,
    overlay: Path | None = None,
    re_decide: bool = False,
):
    """List the documents and sections the overlays as they stand would change.

    Each topic's synthesis records what the crosswalk brought into it, and
    through which 800-53 ids. This works that reach out again over the
    catalogs with today's overlays applied, as `synthesize` would, and names
    per topic each requirement gained, lost, or reached through other 800-53
    ids. A synthesis written before that record is compared against what the
    topic's written documents cite instead, and says so: reached now and not
    cited, or cited and no longer reached. One no topic reaches now is named
    unreached. Then the topic's synthesis and written documents, with the
    sections that cite what was lost, re-anchored or no longer reached.

    `--decisions <file>` reports on the overlay as that decisions file would
    leave it (checked and applied as `crosswalk review --decisions` would,
    to a copy): what `build` would redraft once it is applied. The overlay
    must be one in config/crosswalks/, the folder `build` reads.
    Nothing is written and no model is called; it exits 0 whatever it finds.
    """
    import json

    from policyforge.content.affected import affected, reach_now, render
    from policyforge.content.affected import as_json as report_json
    from policyforge.crosswalk.overlay import DEFAULT_OVERLAY_DIR, load_overlays
    from policyforge.mapping.crosswalk import normalize_framework
    from policyforge.topics.bundles import DocumentSources
    from policyforge.topics.coverage import ScopingError
    from policyforge.topics.registry import load_topics

    if decisions_path is None and (framework or overlay or re_decide):
        raise click.UsageError("--framework, --overlay and --re-decide need --decisions <file>.")
    topics = load_topics(topics_path)
    controls_paths = resolve_catalogs(controls_paths)
    plan = None
    if decisions_path is not None:
        controls, overlays, plan = _planned(
            controls_paths, decisions_path, framework, overlay, re_decide
        )
    else:
        # Whole (982): `reach_now` builds each topic as `synthesize` does,
        # which applies the declared scope itself.
        controls = load_catalogs(controls_paths, whole=True)
        overlays = load_overlays()  # read once already by load_catalogs, which refuses a bad one
    try:
        now = reach_now(topics, controls)
    except ScopingError as exc:
        raise click.ClickException(str(exc)) from exc
    sources = DocumentSources.load(_content_dir(content_dir))
    catalogs = {normalize_framework(c.framework) for c in controls}
    report = affected(topics, now, synthesis_dir, sources, catalogs)
    if as_json:
        say(
            json.dumps(
                report_json(
                    report,
                    before=synthesis_dir.as_posix(),
                    now={
                        "catalogs": [Path(p).as_posix() for p in controls_paths],
                        "overlays": [Path(o.path).as_posix() for o in overlays],
                        "overlay_dir": DEFAULT_OVERLAY_DIR.as_posix(),
                        "decisions": plan,
                    },
                ),
                indent=2,
            )
        )
        return
    if plan is not None:
        say(
            f"As {plan['file']} would leave {plan['overlay']}: {plan['decided']} decision(s), "
            f"{len(plan['skipped'])} skipped (they name a decided row; --re-decide applies "
            "them). Nothing is written."
        )
    for line in render(report):
        say(line)
