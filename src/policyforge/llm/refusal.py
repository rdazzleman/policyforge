"""The line that says a request was refused before it left (642).

A caller tells a refusal from a usage error or a failure by data, not by
phrase: exit 2, and this line at column 0 on stderr, whatever rule refused.
`cli._Group.invoke` gives the exit code and the column. This is the one place
the text is written; a scanner in `tests/test_refusal_exit_shape.py` holds it
there.
"""

from __future__ import annotations


def format_refusal(reason: str) -> str:
    """`reason` as the refusal line. It names the rule and why."""
    return f"REFUSED: {reason}"
