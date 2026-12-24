"""Report files and what they were made from (984).

`coverage`, `satisfies` and `check` print to stdout, and an output that is
only on stdout has nothing to stamp, so `policyforge plan` could not say
whether one is current. Each takes `--out <file>`: the report it would print
as JSON is written there instead, under a `generated_by` header that records
its inputs as a document's front matter does (`content.inputs`). The plan runs
them to their canonical files, `REPORTS_DIR/<name>.json`, and compares.

**The inputs are every file the report may read, each whole.** The commands
read config through several paths (segments, scope facts, the framework
registry) and the overlays through `load_overlays`, so a list of the facts
each one reads would be a second copy of those paths, wrong the day one
changes. Hashing the whole of each source over-approximates: a change to a
fact a report doesn't read re-runs it (a free step), and no change to one it
does read is missed. The `llm` block is left out: no report calls a model
(`check --out` refuses `--entail`), and a different model id would otherwise
re-run every report for nothing. So is `budget`: a spend ceiling changes what
a run may spend, never what it writes, and `--max-cost` sets one in the
config a command loads. `ssp`, the one stamped output here a model writes
into, records the model by name beside the rest when it drafts narratives.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

#: Where `plan` runs the reports to: inside the project's output directory,
#: so git ignores them as it ignores `output/`.
REPORTS_DIR = Path("output/reports")

#: The report commands that write JSON with `--out`, by the name their
#: canonical file takes.
REPORT_COMMANDS = ("coverage", "satisfies", "check")

GENERATED_BY = "generated_by"
ABSENT = "absent"


def report_path(name: str) -> Path:
    """The canonical file of the report `name`."""
    return REPORTS_DIR / f"{name}.json"


def tree_digest(root: Path) -> str:
    """One sha256 over every file under `root`, each named by its path
    relative to `root` and hashed with line endings folded, or `ABSENT`
    where `root` is no directory. A file added, removed, renamed or edited
    changes it."""
    from policyforge.content.inputs import digest, file_digest

    root = Path(root)
    if not root.is_dir():
        return ABSENT
    return digest(
        {
            path.relative_to(root).as_posix(): file_digest(path)
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }
    )


def path_digest(path: Path | None) -> str:
    """A file's hash, a directory's `tree_digest`, else `ABSENT`."""
    from policyforge.content.inputs import file_digest

    if path is None:
        return ABSENT
    path = Path(path)
    if path.is_file():
        return file_digest(path)
    return tree_digest(path)


def surroundings_digest(path: Path) -> str:
    """What the licensing boundary reads around `path` besides the file
    itself (`llm.boundary.classify`): the manifest in `path` and in each
    directory above it, each by its file digest, and the config of each
    project at or above it as the boundary reads it (`project_config`, less
    `llm` as `config_digest` leaves it out), with why it can't be read where
    it can't. A project is one with a `config/` directory, as
    `projects_above` finds it, so one gained or lost changes the digest."""
    from policyforge.content.inputs import digest
    from policyforge.frameworks.registry import MANIFEST_NAME, project_config

    path = Path(path).resolve()
    found: dict[str, object] = {}
    for place in (path, *path.parents):
        if (place / MANIFEST_NAME).is_file():
            found[(place / MANIFEST_NAME).as_posix()] = path_digest(place / MANIFEST_NAME)
        if (place / "config").is_dir():
            own, problem = project_config(place)
            found[f"project:{place.as_posix()}"] = [config_digest(own), problem]
    return digest(found)


def catalogs_on_disk_digest(config: dict) -> str:
    """Every catalog directory a citation, a quote or the license scan can
    read (`frameworks.registry._catalog_roots`: the search paths, then the
    bundled catalogs): each child directory of each root, by its manifest and
    its `controls.json`, and for each catalog `discover` finds, whether git
    tracks it (`is_tracked`, what `check_licenses` asks). A directory holding
    neither file is kept too, since a manifest written there makes it one."""
    from policyforge.content.inputs import digest
    from policyforge.frameworks.registry import (
        MANIFEST_NAME,
        _catalog_roots,
        discover,
        is_tracked,
    )

    found: dict[str, object] = {}
    for root in _catalog_roots(config):
        children = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
        found[f"root:{root.resolve().as_posix()}"] = [child.name for child in children]
        for child in children:
            found[child.resolve().as_posix()] = {
                "manifest": path_digest(child / MANIFEST_NAME),
                "controls": path_digest(child / "controls.json"),
            }
    for framework in discover(config):
        found[f"tracked:{framework.path.resolve().as_posix()}"] = is_tracked(framework.path)
    return digest(found)


#: The config blocks no stamped output is made from (module docstring).
UNSTAMPED_CONFIG = ("llm", "budget")


def config_digest(config: dict) -> str:
    """The loaded config, less `llm` and `budget` (module docstring), and less
    the pins `program.catalogs` declares (`frameworks.pins.without_pins`,
    1022): a report reads the catalog a pin's fetch writes, which its own
    catalog digests hold."""
    from policyforge.content.inputs import digest
    from policyforge.frameworks.pins import without_pins

    kept = {key: value for key, value in (config or {}).items() if key not in UNSTAMPED_CONFIG}
    if "program" in kept:
        kept["program"] = without_pins(kept["program"])
    return digest(kept)


def report_inputs(
    command: str,
    *,
    config: dict,
    catalogs=(),
    files: dict[str, Path | None] | None = None,
    args: dict | None = None,
) -> dict[str, str]:
    """The inputs of one run of the report `command`: the config, each
    catalog by `content.inputs.catalog_digests`, the overlays, each named
    file or tree in `files`, the arguments that change what is reported, and
    the code. The command and the plan both call this, so the two compare
    the same thing."""
    from policyforge import __version__
    from policyforge.content.inputs import catalog_digests, digest
    from policyforge.crosswalk.overlay import overlay_digests

    found = {
        "command": command,
        "config": config_digest(config),
        "overlays": digest(overlay_digests()),
        "args": digest(args or {}),
        "code": __version__,
        **catalog_digests(catalogs),
    }
    for name, path in sorted((files or {}).items()):
        found[f"file:{name}"] = path_digest(path)
    return dict(sorted(found.items()))


def generated_header(command: str, inputs: dict[str, str]) -> dict:
    from policyforge import __version__
    from policyforge.content.inputs import stamp

    return {
        "command": command,
        "version": __version__,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **stamp(inputs),
    }


def write_report(out: Path, command: str, document, inputs: dict[str, str]) -> None:
    """`document` (what `--json` prints) to `out`, under its header."""
    from policyforge.textfile import write_text_lf

    header = generated_header(command, inputs)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(out, json.dumps({GENERATED_BY: header, "report": document}, indent=2) + "\n")


#: How a markdown output (`matrices`, the traceability matrix) carries its
#: header: its last line, an HTML comment, so a rendered page shows nothing.
MARKDOWN_STAMP = "<!-- PolicyForge generated_by: "
MARKDOWN_STAMP_END = " -->"


def stamped_markdown(markdown: str, command: str, inputs: dict[str, str]) -> str:
    """`markdown` with its header as its last line. The JSON is ASCII and has
    no `--` in it (each is written `-\\u002d`, which reads back as `--`; JSON
    holds a `-` pair only inside a string), so the comment can't end early."""
    text = json.dumps(generated_header(command, inputs), sort_keys=True, ensure_ascii=True)
    text = text.replace("--", "-\\u002d")
    body = markdown if markdown.endswith("\n") else markdown + "\n"
    return f"{body}\n{MARKDOWN_STAMP}{text}{MARKDOWN_STAMP_END}\n"


def _markdown_header(text: str) -> dict | None:
    lines = text.rstrip("\n").split("\n")
    last = lines[-1] if lines else ""
    if not (last.startswith(MARKDOWN_STAMP) and last.endswith(MARKDOWN_STAMP_END)):
        return None
    return json.loads(last[len(MARKDOWN_STAMP) : -len(MARKDOWN_STAMP_END)])


def recorded(path: Path) -> dict | None:
    """A report file's `generated_by` header, or None where the file is
    missing, doesn't parse, or carries none: each a report that runs. A
    markdown file's header is its last line (`stamped_markdown`)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".md":
            header = _markdown_header(text)
        else:
            data = json.loads(text)
            header = data.get(GENERATED_BY) if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
    return header if isinstance(header, dict) else None
