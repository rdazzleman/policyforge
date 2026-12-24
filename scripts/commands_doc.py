"""Generate docs/commands.md from Click help (629).

A release artifact: `release.py`'s `commands-doc` step runs this script from the
tree being cut and carries the result into the cut commit. Between releases the
file lags the code, and its first line says so. The suite holds the generator's
shape, not the file's equality with a fresh generation.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# First, whatever else is on the path: the release step runs this script to ask
# what THIS tree's help says, and an inherited PYTHONPATH must not answer.
sys.path.insert(0, str(REPO_ROOT / "src"))

import click  # noqa: E402

import policyforge  # noqa: E402
from policyforge.cli import cli  # noqa: E402

WIDTH = 80

FIRST_LINE = (
    "Generated at release {version} by `python scripts/commands_doc.py` from a source "
    "checkout; between releases this file lags the code; regenerate with that script."
)


def _context(cmd: click.Command, name: str, parent: click.Context | None = None) -> click.Context:
    # Both widths: with max_content_width alone click still narrows to the terminal.
    return click.Context(
        cmd, info_name=name, parent=parent, max_content_width=WIDTH, terminal_width=WIDTH
    )


def _visible(group: click.Group) -> list[tuple[str, click.Command]]:
    """The group's commands, by name. Click's own help leaves hidden ones out."""
    return sorted(
        ((name, cmd) for name, cmd in group.commands.items() if not cmd.hidden),
        key=lambda item: item[0],
    )


def _index(group: click.Group, prefix: str = "", indent: str = "") -> list[str]:
    lines = []
    for name, cmd in _visible(group):
        title = f"{prefix}{name}"
        short = cmd.get_short_help_str(limit=80).strip()
        desc = f" - {short}" if short else ""
        lines.append(f"{indent}- [`{title}`](#{title.replace(' ', '-')}){desc}")
        if isinstance(cmd, click.Group):
            lines.extend(_index(cmd, f"{title} ", indent + "  "))
    return lines


def _sections(
    group: click.Group, parent: click.Context, prefix: str = "", level: int = 2
) -> list[str]:
    lines = []
    for name, cmd in _visible(group):
        title = f"{prefix}{name}"
        ctx = _context(cmd, name, parent)
        lines.extend([f"{'#' * level} `{title}`", "", "```text", cmd.get_help(ctx), "```", ""])
        if isinstance(cmd, click.Group):
            lines.extend(_sections(cmd, ctx, f"{title} ", level + 1))
    return lines


def generate_commands_doc(root: click.Group = cli) -> str:
    """Generate the full command reference markdown string."""
    ctx = _context(root, "policyforge")
    lines = [
        FIRST_LINE.format(version=policyforge.__version__),
        "",
        "# PolicyForge Command Reference",
        "",
        "The reference for PolicyForge's command-line commands, generated from Click",
        "help strings. Hidden commands are left out.",
        "",
        "## Overview",
        "",
        "```text",
        root.get_help(ctx),
        "```",
        "",
        "## Index",
        "",
        *_index(root),
        "",
        *_sections(root, ctx),
    ]
    # Ensure single trailing newline
    return "\n".join(lines).rstrip() + "\n"


def write_commands_doc(dest: Path) -> None:
    doc = generate_commands_doc()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(doc, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate docs/commands.md from Click help.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check that docs/commands.md matches fresh generation rather than writing.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Destination path (default: docs/commands.md in repo root).",
    )
    args = parser.parse_args(argv)

    dest = args.out or (REPO_ROOT / "docs" / "commands.md")

    if args.check:
        if not dest.exists():
            print(
                f"Error: {dest} does not exist. Run without --check to generate it.",
                file=sys.stderr,
            )
            return 1
        if dest.read_bytes() != generate_commands_doc().encode("utf-8"):
            print(
                f"Error: {dest} is out of date. Run python scripts/commands_doc.py to regenerate.",
                file=sys.stderr,
            )
            return 1
        return 0

    write_commands_doc(dest)
    print(f"Wrote {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
