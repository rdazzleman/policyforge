"""What a check finds and the report `check` prints: shared by every family."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ERROR = "error"


WARNING = "warning"


#: How many kinds and files a summary names. With its other lines that keeps
#: the longest summary under 30 lines (716).
_SUMMARY_KINDS = 10


_SUMMARY_FILES = 8


def _wording(message: str) -> str:
    """A finding's kind, for a summary: its opening words with the particulars
    taken out. `Finding` holds no category, so this groups by how a message
    reads and nothing else depends on it. The quote pattern leaves an
    apostrophe alone, so "catalog's text" stays as written."""
    first = re.sub(r"^line \d+: ", "", message.split("\n", 1)[0])
    first = re.sub(r"(?<!\w)'[^']*'(?!\w)", "'...'", first)
    first = re.sub(r'"[^"]*"', '"..."', first)
    first = re.sub(r"`[^`]*`", "`...`", first)
    # A whole token, so `AU-2` and `SA-4(1)` read as one kind.
    first = re.sub(r"\S*\d\S*", "N", first)
    return " ".join(first.split()[:9])


@dataclass
class Finding:
    """One problem, and where to go and look at it."""

    path: str
    message: str
    severity: str = ERROR
    #: The line it points at. None where it points at no one line: the whole
    #: document, or a finding that lists several in its message. Finders count
    #: as their message does, most from the body, and `check_tree` turns that
    #: into a line of the file, so `line` opens the file at the right place.
    #: A finder that numbers lines as `str.splitlines` does (a secret, a cited id
    #: absent from its catalog and an unloaded framework among them) reads one on
    #: from the file's newlines for each form feed, U+2028 or NEL above its row.
    #: A message's own "line N" stays as printed.
    line: int | None = None
    #: Whether `line` already counts from the top of the file: a secret's,
    #: since the scan reads the whole file, and a fence holding a block open.
    line_in_file: bool = False
    #: The parts of `message` that are a document's own text, as they stand there.
    quoted: tuple[str, ...] = ()
    #: The document `quoted` comes from, when that is another one than `path`.
    quoted_from: str = ""
    #: The parts of `message` that are a citation as a document wrote it. That is an
    #: identifier if it resolves and the document's words if it doesn't (721/10570).
    cited: tuple[str, ...] = ()
    #: What `quoted` comes from is a licensed catalog, whatever the document is.
    licensed_source: bool = False
    #: The file this is about, when that is outside the tree `CheckReport.files` holds.
    file: Path | None = None

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"

    def as_dict(self) -> dict:
        """This finding as a row of `check --json` (653). `message` is the
        text as printed, so `document: message` is the printed line."""
        return {
            "document": self.path,
            "kind": self.severity,
            "line": self.line,
            "message": self.message,
        }


def _at_line(
    path: str,
    line: int,
    text: str,
    severity: str = ERROR,
    *,
    line_in_file: bool = False,
    quoted: tuple[str, ...] = (),
    cited: tuple[str, ...] = (),
) -> Finding:
    """A finding about one line: `line N: text`, with the field saying the same
    N, so the two can't differ at any of the places that report one."""
    return Finding(
        path,
        f"line {line}: {text}",
        severity,
        line=line,
        line_in_file=line_in_file,
        quoted=quoted,
        cited=cited,
    )


@dataclass
class CheckReport:
    documents: int = 0
    findings: list[Finding] = field(default_factory=list)
    #: Which model wrote which document, where the document says so. Not a
    #: finding in either direction: a stamp is not a problem, and its
    #: absence is not either — a hand-written document has none, and so does
    #: one pulled back from Confluence, which cannot carry frontmatter
    #: through storage format. Reported because "which documents did that
    #: model touch" is the question asked after a model is found to be
    #: weakening requirements, and it should be answerable from a checkout.
    attribution: str = ""
    #: What `frameworks.registry.check_licenses` found, for `check`, which
    #: reports them under their own heading. Not counted in `errors`: every
    #: other reader of this report has no license check behind it.
    licenses: list = field(default_factory=list)
    #: Each document's file and body, by the path its findings name.
    files: dict[str, tuple[Path, str]] = field(default_factory=dict)
    #: The body of each licensed one, once `read_licensed` has asked.
    licensed: dict[str, str] = field(default_factory=dict)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == ERROR]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == WARNING]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        """What `format_report` prints, as data (653, 651's rule): the same
        findings in the same order, the figures its summary lines print, and
        the license findings under their own key, as they print under their
        own heading. The attribution paragraph is prose and stays in the text."""
        return {
            "findings": [f.as_dict() for f in (*self.errors, *self.warnings)],
            "totals": {
                "documents": self.documents,
                "errors": len(self.errors),
                "warnings": len(self.warnings),
            },
            "licenses": [
                {"framework": f.framework.id, "kind": f.severity, "message": f.message}
                for f in self.licenses
            ],
        }

    def read_licensed(self, held: dict | Callable[[Path], bool] | None) -> None:
        """Which documents are licensed, for the MCP tool's `licensed: N` (product on #888):
        `held` asks of a file, or is the config the boundary is asked under. Nothing is kept
        from the report; it is counted."""
        from policyforge.llm.boundary import is_licensed_file

        def licensed(file: Path) -> bool:
            return held(file) if callable(held) else is_licensed_file(file, held)

        for path, (file, body) in self.files.items():
            if licensed(file):
                self.licensed[path] = body
        for finding in self.findings:
            if finding.file is not None and licensed(finding.file):
                self.licensed.setdefault(finding.path, "")

    def as_json(self, indent: int = 2) -> str:
        import json as json_mod

        return json_mod.dumps(self.as_dict(), indent=indent)

    def format_summary(self) -> str:
        """How many of what, and where, from the findings `format_report`
        prints (716). Errors rank above warnings, so a cap on the kinds can't
        hide an error's kind behind a commoner warning's."""
        kinds = Counter((f.severity, _wording(f.message)) for f in self.findings)
        ranked = sorted(kinds.items(), key=lambda kv: (kv[0][0] != ERROR, -kv[1]))
        files = Counter(f.path for f in self.findings).most_common()
        verdict = "No errors — safe to publish." if self.ok else "Not safe to publish."
        lines = [
            f"Checked {self.documents} document(s): {len(self.errors)} error(s), "
            f"{len(self.warnings)} warning(s), in {len(files)} file(s). {verdict}"
        ]
        if ranked:
            lines += ["", "By kind:"]
            for (severity, wording), count in ranked[:_SUMMARY_KINDS]:
                lines.append(f"  {count:>5}  {severity:<7}  {wording}")
            if len(ranked) > _SUMMARY_KINDS:
                rest = ranked[_SUMMARY_KINDS:]
                lines.append(
                    f"  ... and {len(rest)} more kind(s), "
                    f"{sum(count for _, count in rest)} finding(s)"
                )
            lines += ["", "Most affected:"]
            lines += [f"  {count:>5}  {path}" for path, count in files[:_SUMMARY_FILES]]
            if len(files) > _SUMMARY_FILES:
                lines.append(f"  ... and {len(files) - _SUMMARY_FILES} more file(s)")
        if self.attribution:
            # Its first line introduces a list only the report holds.
            lines += ["", self.attribution.split("\n", 1)[0].rstrip(":.") + "."]
        return "\n".join(lines)

    def format_report(self) -> str:
        lines = [f"Checked {self.documents} document(s)."]
        if self.errors:
            lines += ["", f"{len(self.errors)} error(s):"]
            lines += [f"  {finding}" for finding in self.errors]
        if self.warnings:
            lines += ["", f"{len(self.warnings)} warning(s):"]
            lines += [f"  {finding}" for finding in self.warnings]
        if self.ok and not self.warnings:
            lines.append("Nothing to report.")
        elif self.ok:
            lines += ["", "No errors — safe to publish."]
        if self.attribution:
            lines += ["", self.attribution]
        if self.licenses:
            lines += ["", "Framework licenses:"]
            for finding in self.licenses:
                mark = "ERROR" if finding.severity == ERROR else "warn "
                lines.append(f"  {mark}  {finding.framework.id}: {finding.message}")
        return "\n".join(lines)
