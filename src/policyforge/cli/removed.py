"""Commands removed in 1.9, kept for that release as hidden stubs (393).

The user's decision (393, comment 6809): each removal names its replacement
in the command's last error message for one release. 80's ruling (6997) set
the form: hidden from `--help` and from the CLI census, any arguments taken,
one line on stderr, exit 2. 2.0 removes the stubs (a line on #386), so their
going is a decision, not a leftover.
"""

from __future__ import annotations

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import say

#: Each removed command and the one line it prints, as 80's ruling words them.
REMOVED = {
    "export-confluence": "export-confluence was removed in 1.9; use publish",
    "import-confluence": (
        "import-confluence was removed in 1.9; use pull (and wiki-drift to compare)"
    ),
    "edit-confluence": "edit-confluence was removed in 1.9; use edit-topic --host",
    "etl-vault": "etl-vault was removed in 1.9; the bundled 800-53 catalog comes from etl-oscal",
    "generate-parser": (
        "generate-parser was removed in 1.9; the licensed loaders come with the plugin: "
        'email info@zardoz.io, subject "PolicyForge licensed-framework plugin"'
    ),
}


def _stub(name: str, line: str) -> None:
    @declares(calls_model=False, writes=("nothing",))
    @cli.command(
        name,
        hidden=True,
        add_help_option=False,
        context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    )
    @click.argument("args", nargs=-1, type=click.UNPROCESSED)
    def removed(args):
        say(line, err=True)
        raise SystemExit(2)


for _name, _line in REMOVED.items():
    _stub(_name, _line)
