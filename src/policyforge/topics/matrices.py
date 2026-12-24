"""The program's tables, as one markdown file (#552).

`policyforge matrices` writes four sections from config and the topic
registry, with no model call: Topics, Teams, Tool roles and one Coverage
line. **Every cell is read, never inferred.** A value config leaves blank is
shown as the placeholder the documents carry for it and counted, so the
counts are what is still open, as the organization form counts them:

- `org.teams` and `org.vendors` are read by `org.context.load_org_profile`,
  the reader that fills the documents: a role it has a value for is filled
  here, and one it has none for is blank, shown as its placeholder.
- A team owns a topic when the topic's `owner` is that team's name in
  `org.teams` or its function's label (`OrgProfile.owning_teams`, the
  documents' own rule). An owner that names a function in other words
  (`Detection & Response` for `security_operations`) is not matched to it;
  the topics no team owns are counted instead.
- A document is its path where the file exists, named by the rule `build`
  writes it under.
"""

from __future__ import annotations

from pathlib import Path

from policyforge import __version__
from policyforge.content.tree import TIER_DIRECTORY
from policyforge.generate.policy_group import policy_slug
from policyforge.generate.segment_procedures import segment_file_name
from policyforge.org.context import load_org_profile
from policyforge.org.roles import TEAM_ROLES, VENDOR_ROLES
from policyforge.segments import parse_segments
from policyforge.topics.registry import Registry, Topic

#: What a document says where its topic names no owner, or no review cadence
#: (`generate.policy_writer`).
OWNER_PLACEHOLDER = "[Responsible Team]"
CADENCE_PLACEHOLDER = "[Review Frequency]"
#: A document `build` would write that is not on disk yet.
NOT_WRITTEN = "not written"


def _cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ").strip()


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(_cell(c) for c in cells) + " |"


def _found(path: Path) -> str:
    return path.as_posix() if path.exists() else NOT_WRITTEN


def document_cells(topic: Topic, content_dir: Path, segments: list) -> tuple[str, str, str]:
    """The topic's Standard, Procedure(s) and Policy, each its path or `NOT_WRITTEN`.

    The paths `build` plans: `<tier dir>/<topic slug>.md`, a segment
    Procedure `<topic slug>--<segment>.md`, and a grouped Policy under its
    group's slug."""
    stem = policy_slug(topic.name)
    standard = _found(content_dir / TIER_DIRECTORY["standard"] / f"{stem}.md")
    slugs = topic.resolved_procedures(segments)
    if slugs:
        procedure = ", ".join(
            f"{slug}: "
            + _found(content_dir / TIER_DIRECTORY["procedure"] / segment_file_name(stem, slug))
            for slug in slugs
        )
    else:
        procedure = _found(content_dir / TIER_DIRECTORY["procedure"] / f"{stem}.md")
    group = topic.policy.strip()
    policy = _found(content_dir / TIER_DIRECTORY["policy"] / f"{policy_slug(group or stem)}.md")
    return standard, procedure, policy


def render_matrices(
    registry: Registry,
    config: dict,
    *,
    config_label: str,
    topics_label: str,
    content_dir: Path,
    coverage_line: str,
) -> str:
    """The four sections as markdown. `coverage_line` is `coverage`'s, made
    by the caller."""
    topics = registry.topics
    segments = parse_segments(config)
    profile = load_org_profile(config)
    lines = [
        f"# Program matrices (`{config_label}`, `{topics_label}`, PolicyForge {__version__})",
        "",
        "## Topics",
        "",
        "| Topic | Owner | Review cadence | Policy group | Anchored controls "
        "| Standard | Procedure | Policy |",
        "|---|---|---|---|---:|---|---|---|",
    ]
    for topic in topics:
        lines.append(
            _row(
                [
                    topic.name,
                    topic.owner.strip() or OWNER_PLACEHOLDER,
                    topic.cadence.strip() or CADENCE_PLACEHOLDER,
                    topic.policy.strip() or "none: its own Policy",
                    str(len(topic.nist_controls)),
                    *document_cells(topic, content_dir, segments),
                ]
            )
        )
    blank_owners = sum(1 for t in topics if not t.owner.strip())
    lines += ["", f"Topic owners: {blank_owners} of {len(topics)} blank.", ""]

    lines += [
        "## Teams",
        "",
        "| Function | Description | Team | Topics owned |",
        "|---|---|---|---|",
    ]
    owners = {t.name: [a.role.key for a in profile.owning_teams(t.owner)] for t in topics}
    for role in TEAM_ROLES.values():
        assigned = profile.teams.get(role.key)
        owned = [t.name for t in topics if role.key in owners[t.name]]
        lines.append(
            _row(
                [
                    role.key,
                    role.description,
                    assigned.value if assigned else role.placeholder,
                    ", ".join(owned) or "none",
                ]
            )
        )
    lines += [
        "",
        f"Team roles: {len(TEAM_ROLES) - len(profile.teams)} of {len(TEAM_ROLES)} blank.",
        f"Topics whose owner is no team above: "
        f"{sum(1 for t in topics if not owners[t.name])} of {len(topics)}.",
        "",
        "## Tool roles",
        "",
        "| Role | Description | Control families | Tool |",
        "|---|---|---|---|",
    ]
    for role in VENDOR_ROLES.values():
        assigned = profile.vendors.get(role.key)
        lines.append(
            _row(
                [
                    role.key,
                    role.description,
                    ", ".join(role.families),
                    assigned.value if assigned else role.placeholder,
                ]
            )
        )
    lines += [
        "",
        f"Tool roles: {len(VENDOR_ROLES) - len(profile.vendors)} of {len(VENDOR_ROLES)} blank.",
    ]
    # A key that names no role, or a name in the legacy list form: neither
    # assigns a role, so neither is a row, and both are named here.
    left_out = sorted(profile.unknown + profile.unkeyed_vendors)
    if left_out:
        lines.append(
            "Entries under `org.teams` or `org.vendors` that name no role, left out: "
            + ", ".join(left_out)
            + "."
        )
    lines += ["", "## Coverage", "", coverage_line, ""]
    return "\n".join(lines)
