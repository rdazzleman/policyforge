"""`policyforge library`: a traceable library of a licensed catalog's versions
(443, part 1). The logic is `policyforge.library`; this is the command."""

from __future__ import annotations

import json
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import say


@cli.group("library")
def library_group():
    """Keep your own licensed catalog's versions, each traceable to its export,
    with a change log between them (a private git repository of their own)."""


_LIBRARY_OPTION = click.option(
    "--library",
    "library_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="The library: a git repository of its own whose framework.yaml declares what it holds.",
)


def _refusing(call, *args):
    """`call`, with the library's refusal said in one line."""
    from policyforge import library as lib

    try:
        return call(*args)
    except lib.LibraryError as exc:
        raise click.ClickException(str(exc)) from exc


def _describe(version, is_current: bool) -> str:
    """One version's line: what `add` recorded, or that it can't be read."""
    from policyforge.library import PRIOR_PARSES

    recorded = version.recorded
    if recorded is None:
        said = "added: unknown, its provenance.json is missing or can't be read"
    else:
        # `?` for a field that isn't what `add` writes, as for one that's absent.
        controls, export = recorded.get("controls"), recorded.get("export")
        count = controls.get("count", "?") if isinstance(controls, dict) else "?"
        digest = str(export.get("sha256") or "?")[:12] if isinstance(export, dict) else "?"
        said = (
            f"added {recorded.get('added', '?')} by {recorded.get('added_by', '?')}, "
            f"{count} control(s), export {digest}"
        )
        prior = recorded.get(PRIOR_PARSES)
        if isinstance(prior, list) and prior:
            # 982 part 3: the parse in use, and how many it replaced.
            said += f", re-parsed {recorded.get('parsed', '?')} ({len(prior)} earlier parse(s))"
    tail = "" if version.committed else ", not committed"
    return f"{'*' if is_current else ' '} {version.name}: {said}{tail}"


def _version_record(version, is_current: bool) -> dict:
    """One version as `list --json` gives it (1023): each field as its
    provenance.json records it, null exactly where `_describe` shows `?` (and
    where the file records null), and the export's whole record where the
    text form shows its hash's first 12 characters."""
    from policyforge.library import PRIOR_PARSES

    recorded = version.recorded or {}
    controls, export = recorded.get("controls"), recorded.get("export")
    return {
        "name": version.name,
        "current": is_current,
        "committed": version.committed,
        "recorded": version.recorded is not None,
        "added": recorded.get("added"),
        "added_by": recorded.get("added_by"),
        "controls": controls.get("count") if isinstance(controls, dict) else None,
        # 982 part 3: when a `library reparse` made the current parse (null
        # for the add's own), and how many parses it replaced.
        "parsed": recorded.get("parsed"),
        "prior_parses": len(prior) if isinstance(prior := recorded.get(PRIOR_PARSES), list) else 0,
        "export": (
            {
                "file": export.get("file"),
                "bytes": export.get("bytes"),
                # The text form's rule: a hash that is empty, 0 or absent is `?`.
                "sha256": export.get("sha256") or None,
            }
            if isinstance(export, dict)
            else None
        ),
    }


@declares(calls_model=False, writes=("nothing",))
@library_group.command("list")
@_LIBRARY_OPTION
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the library and its versions as JSON: each version's fields as its "
    "provenance.json records them, null where the text form shows ?, and the export's "
    "file, size and whole hash.",
)
def library_list_cmd(library_dir: Path, as_json: bool):
    """List the library's versions in the order they were added, each with its
    date, who added it, its control count and its export's hash. `*` marks the
    current version, the one `CURRENT` names.

    The order is the commits'. Versions one commit added, as every version in
    a shallow clone is, go by their recorded dates."""
    from policyforge import library as lib

    library = _refusing(lib.open_library, library_dir)
    held = _refusing(lib.history, library)
    current = _refusing(lib.current, library)
    if as_json:
        problem = None
        if held and current is None:
            problem = "missing"
        elif held and current not in {version.name for version in held}:
            problem = "not-a-version"
        record = {
            "library": lib.identity(library),
            "parser": library.parser,
            "root": library.root.as_posix(),
            "current": current,
            "current_problem": problem,
            "versions": [_version_record(v, v.name == current) for v in held],
        }
        say(json.dumps(record, indent=2))
        return
    say(f"{lib.identity(library)}, parser {library.parser}: {library.root}")
    if not held:
        say("No versions yet.")
        return
    for version in held:
        say(_describe(version, version.name == current))
    if current is None:
        say(f"No current version: {lib.CURRENT} is missing or empty.")
    elif current not in {version.name for version in held}:
        say(f"{lib.CURRENT} names {current}, which isn't a version here.")


@declares(calls_model=False, writes=("nothing",))
@library_group.command("log")
@_LIBRARY_OPTION
@click.option(
    "--version",
    "version",
    default=None,
    help="Only the change log arriving at this version. Default: every one, oldest first.",
)
def library_log_cmd(library_dir: Path, version: str | None):
    """Print the change logs `library add` wrote between versions, oldest first.

    Exits 1 when a version after the first has no change log: the record is
    incomplete, and the output says which."""
    from policyforge import library as lib

    library = _refusing(lib.open_library, library_dir)
    order = [held.name for held in _refusing(lib.history, library)]
    logs = lib.change_logs(library, order)
    if version is not None and version not in order:
        known = ", ".join(order) or "none"
        raise click.ClickException(f"No version {version} in {library.root}. It holds: {known}.")
    if not order:
        say("No versions yet.")
        return
    if version == order[0] or (version is None and len(order) == 1):
        say(f"{order[0]} is the library's first version: no change log before it.")
    steps = [step for step in logs.steps if version in (None, step[0])]
    missing = [name for name, path in steps if path is None]
    for position, (name, path) in enumerate(steps):
        if position:
            say()
        if path is None:
            say(f"No change log for {name}: nothing in changes/ arrives at it.")
        else:
            say(_refusing(lib.read_text, path).rstrip())
    if version is None and logs.unclaimed:
        names = ", ".join(path.name for path in logs.unclaimed)
        say(f"\nAlso in changes/, arriving at no version here: {names}")
    if missing:
        raise click.exceptions.Exit(1)


@declares(calls_model=False, writes=("catalog",))
@library_group.command("add")
@click.option(
    "--library",
    "library_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="The library: a git repository of its own whose framework.yaml names the parser "
    "and declares `allow_licensed_in_repo: true`.",
)
@click.option(
    "--export",
    "export_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The export as you received it (e.g. your MyCSF export). Copied byte for byte.",
)
@click.option("--version", "version", required=True, help="The version it is, e.g. 11.7.")
@click.option(
    "--content-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Your documents, so the change log names which cite each changed item. "
    "Default: the project's content tree, if there is one.",
)
def library_add_cmd(library_dir: Path, export_path: Path, version: str, content_dir: Path | None):
    """Add a version: copy the export, parse it with the framework's licensed
    parser, record where both came from, write the change log against the
    current version, then commit and tag `v<version>` in the library.

    Refused before anything is written: a library that isn't a repository of
    its own, sits inside a PolicyForge checkout, or hasn't declared it may hold
    licensed content; a version that exists; an export that is already a
    version under another name; a library with uncommitted changes or no git
    identity; a parse with no controls; a row that would name anything but the
    library's copy of the export.
    """
    import datetime as dt

    import policyforge
    from policyforge import library as lib
    from policyforge.cli._common import _content_dir
    from policyforge.cli.etl import plugin_parse

    try:
        library = lib.open_library(library_dir)
        lib.check_add(library, export_path, version)
    except lib.LibraryError as exc:
        raise click.ClickException(f"{exc}\nNothing was written.") from exc

    def parse(export: Path, label: str):
        options = {**library.parser_options, library.export_option: export, "version": label}
        parser, result = plugin_parse(library.parser, sample=export, **options)
        say(result.report)
        record = {
            "command": library.parser,
            "framework": parser.framework,
            "plugin": parser.origin,
            "source": result.source,
        }
        # The rules the parse was made under, when the parser names them
        # (982 part 3): an empty parse's refusal names them (1045/16576).
        if result.rules:
            record["rules"] = result.rules
        return result.controls, record

    root = content_dir if content_dir is not None else _content_dir(None)
    content_root = root if root.is_dir() else None
    try:
        added = lib.add_version(
            library,
            export_path,
            version,
            parse=parse,
            content_root=content_root,
            now=dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
            tool={"version": policyforge.__version__},
        )
    except lib.LibraryError as exc:
        raise click.ClickException(str(exc)) from exc

    say(f"\nAdded version {added.version} -> {added.folder}")
    if added.change_log is not None:
        say(f"Change log from {added.previous}: {added.change_log}")
    else:
        say("The library's first version: no change log yet.")
    say(f"Committed {added.commit[:12]} and tagged {added.tag}. CURRENT is {added.version}.")
    if added.attributes is not None:
        say(
            f"{'Wrote' if added.attributes == 'written' else 'Added to'} the library's "
            f"{lib.ATTRIBUTES}: `{lib.NO_CONVERSION}`, so git stores and checks out every file "
            "as received, with no line-ending conversion."
        )
        if added.previous is not None:
            # An existing library (461, 80's ruling): what is already
            # committed or checked out may have been converted.
            say(
                "  Versions added before this commit may have been stored with converted line "
                "endings, and checkouts made before it may hold converted bytes: re-clone the "
                "library, and check each earlier version's export against its provenance.json."
            )


@declares(calls_model=False, writes=("catalog",))
@library_group.command("reparse")
@_LIBRARY_OPTION
@click.option("--version", "version", required=True, help="The version to re-parse, e.g. 11.7.")
@click.option(
    "--export",
    "export_path",
    default=None,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The export the version was added from, for a library that doesn't keep its "
    "bytes. Read, never copied in; refused unless its sha256 is the one `library add` "
    "recorded.",
)
def library_reparse_cmd(library_dir: Path, version: str, export_path: Path | None):
    """Re-derive a version's controls.json from its export with today's
    licensed parser, when the parser's rules have changed and the export
    hasn't. The export's bytes and the version's name and tag stay as they
    are; the version's provenance.json records the new parse, the rules it
    was made under and the parse it replaces, then the library commits.

    A document built from the replaced parse still traces to the version,
    as a superseded parse: `plan` names it, and runs `map` again, since the
    crosswalk is built from the catalog's bytes.

    Refused before anything is written: a version the library doesn't hold;
    an export whose sha256 isn't the one `add` recorded, or no record of one
    or of its file name; a controls.json changed since it was written; a
    parser that names no rules for its parse; a parse with no controls; a row
    that would name anything but the library's copy of the export; a parse
    identical to the current one; uncommitted changes or no git identity."""
    import datetime as dt

    import policyforge
    from policyforge import library as lib
    from policyforge.cli.etl import plugin_parse

    try:
        library = lib.open_library(library_dir)
        lib.check_reparse(library, version, export_path)
    except lib.LibraryError as exc:
        raise click.ClickException(f"{exc}\nNothing was written.") from exc

    def parse(export: Path, label: str):
        options = {**library.parser_options, library.export_option: export, "version": label}
        parser, result = plugin_parse(library.parser, sample=export, **options)
        say(result.report)
        return result.controls, {
            "command": library.parser,
            "framework": parser.framework,
            "plugin": parser.origin,
            "source": result.source,
            "rules": result.rules,
        }

    try:
        done = lib.reparse_version(
            library,
            version,
            parse=parse,
            now=dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
            tool={"version": policyforge.__version__},
            export=export_path,
        )
    except lib.LibraryError as exc:
        raise click.ClickException(str(exc)) from exc
    say(
        f"\nRe-parsed version {done.version} under rules {done.rules}: controls.json "
        f"{done.prior_sha256[:12]} -> {done.sha256[:12]}."
    )
    say(
        f"Committed {done.commit[:12]}. The export and the tag v{done.version} are as they "
        "were; documents built from the earlier parse trace to it as superseded."
    )
