"""`policyforge doctor`: checks a project before its first `build`.

One line per check, `ok`, `WARN` or `FAIL`, and exit 1 on any FAIL. No model is called
and nothing is written. A credential is reported by its variable's NAME and
whether it holds anything: the value is never printed, and never tried, which
is `llm-check`'s job. So every line passing says these checks passed, not that
`build` will succeed.

A line fails on what any command the project's own config puts in its path
would refuse or crash on; what a command creates by itself is reported as
absent, and passes (product's ruling, 2026-10-30).
"""

from __future__ import annotations

import inspect
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import click

from policyforge.cli import cli, declares
from policyforge.cli._common import say

OK = "ok"
FAIL = "FAIL"
#: Could not be asked, because the config it reads didn't load. That line is
#: already a FAIL, so a skip is never the only thing wrong.
SKIPPED = "--"
#: Stops nothing, but is a mistake worth naming (product's 799/11310).
WARN = "WARN"

#: Where `map --out` and `build --crosswalk` keep it unless told otherwise.
CROSSWALK = Path("data/frameworks/crosswalk.json")

#: What an environment variable's name looks like. A key pasted into a field
#: that holds a name usually doesn't, and it isn't printed.
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Check:
    name: str
    state: str
    detail: str


def _guarded(name: str, check, *args) -> Check:
    """`check`, with whatever it didn't foresee as that line's FAIL: the report
    coming out is what this command is for. The exception's type only, since
    its text can hold a value from the config."""
    try:
        return check(*args)
    except Exception as exc:  # noqa: BLE001 - any exception, so the next line still reports
        return Check(name, FAIL, f"couldn't be checked: {type(exc).__name__}")


def _config_check() -> tuple[dict | None, Check]:
    from policyforge.cli._common import load_config
    from policyforge.config import ConfigError, resolve_config_path

    path = resolve_config_path()
    try:
        config = load_config(path)
    except ConfigError as exc:
        return None, Check("config", FAIL, str(exc))
    except Exception as exc:  # noqa: BLE001 - any exception, so the next line still reports
        detail = f"{path.as_posix()} can't be used: {type(exc).__name__}"
        return None, Check("config", FAIL, detail)
    return config, Check("config", OK, f"{path.as_posix()} parses")


def _registry_check() -> Check:
    from policyforge.topics.registry import (
        DEFAULT_TOPICS_PATH,
        TopicRegistryError,
        load_registry,
    )

    # With owners required, as `build` loads it.
    try:
        registry = load_registry(DEFAULT_TOPICS_PATH)
    except (FileNotFoundError, TopicRegistryError) as exc:
        return Check("registry", FAIL, str(exc))
    path = DEFAULT_TOPICS_PATH.as_posix()
    if not registry.topics:
        return Check("registry", FAIL, f"{path} has no topics")
    owners = {topic.owner for topic in registry.topics}
    return Check("registry", OK, f"{path}: {len(registry.topics)} topics, {len(owners)} owners")


def _what_stopped_discovery(config: dict | None, exc: Exception) -> str:
    """Names what `discover` raised on, which it doesn't say: `build` would
    stop on the same thing."""
    from policyforge.frameworks.registry import MANIFEST_NAME, load_framework, search_paths

    for root in search_paths(config or {}):
        if root.exists() and not root.is_dir():
            return f"search path {root.as_posix()} isn't a directory"
        for manifest in sorted(root.glob(f"*/{MANIFEST_NAME}")):
            try:
                load_framework(manifest.parent)
            except Exception as err:  # noqa: BLE001 - a manifest's shape raises several types
                return f"{manifest.as_posix()} can't be read: {type(err).__name__}"
    return f"the catalogs can't be read: {type(exc).__name__}"


def _catalogs_check(config: dict | None) -> Check:
    import yaml

    from policyforge.frameworks.registry import discover, search_paths
    from policyforge.ingest.provenance import MISSING, UNSTAMPED, VERIFIED, verify_content

    try:
        frameworks = discover(config or {})
    except Exception as exc:  # noqa: BLE001 - a manifest's shape raises several types
        return Check("catalogs", FAIL, _what_stopped_discovery(config, exc))
    matching, unpinned, wrong = [], [], []
    for framework in frameworks:
        try:
            status = verify_content(framework.path)
        except (OSError, ValueError, yaml.YAMLError):
            wrong.append(f"{framework.id} (its manifest can't be read)")
        else:
            if status.state == VERIFIED:
                matching.append(framework.id)
            elif status.state == MISSING:
                wrong.append(f"{framework.id} (its pinned controls.json is missing)")
            elif status.state != UNSTAMPED:
                wrong.append(f"{framework.id} (controls.json doesn't match its content_sha256)")
            elif framework.has_controls:
                # No pin to compare: usable, and not a match, so it is named.
                unpinned.append(framework.id)

    # The search paths come from the config, so a config that didn't load
    # leaves this line about the default ones.
    defaults = "" if config is not None else " (default search paths)"
    total = len(matching) + len(unpinned) + len(wrong)
    if not total:
        where = ", ".join(path.as_posix() for path in search_paths(config or {}))
        return Check("catalogs", FAIL, f"no catalog under {where}{defaults}")
    detail = f"{total} present, {len(matching)} match their pins{defaults}"
    if unpinned:
        detail += f"; no pin recorded: {', '.join(unpinned)}"
    if wrong:
        return Check("catalogs", FAIL, f"{detail}; {', '.join(wrong)}")
    return Check("catalogs", OK, detail)


def _crosswalk_check() -> Check:
    path = CROSSWALK.as_posix()
    if not CROSSWALK.exists():
        return Check("crosswalk", OK, "not yet built; build writes it (or run map)")
    try:
        crosswalk = json.loads(CROSSWALK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Check(
            "crosswalk", FAIL, f"{path} can't be read as JSON. `policyforge map` redoes it."
        )
    if not isinstance(crosswalk, dict):
        return Check("crosswalk", FAIL, f"{path} isn't a crosswalk. `policyforge map` redoes it.")
    if not crosswalk:
        return Check("crosswalk", FAIL, f"{path} is empty. `policyforge map` redoes it.")
    return Check("crosswalk", OK, f"{path}: {len(crosswalk)} entries")


def _content_check(config: dict) -> Check:
    from policyforge.zardoz.corpus import content_tree

    block = config.get("zardoz")
    if block is not None and not isinstance(block, dict):
        return Check("content", FAIL, "`zardoz` in the config isn't a mapping")
    try:
        tree = content_tree(config)
    except TypeError:
        return Check("content", FAIL, "`zardoz.content_dir` in the config isn't a path")
    name = tree.as_posix()
    if tree.is_dir():
        return Check("content", OK, f"{name}: {sum(1 for _ in tree.rglob('*.md'))} markdown files")
    if tree.exists():
        return Check("content", FAIL, f"{name} is a file, and the content tree is a directory")
    if block and block.get("content_dir"):
        # The config put this one in the path of `check` and `publish`, which
        # refuse a content tree that isn't there.
        return Check("content", FAIL, f"`zardoz.content_dir` names {name}, which isn't there")
    return Check("content", OK, f"{name} isn't there yet; the first `generate` writes it")


def _unknown_providers(llm: dict) -> list[str]:
    from policyforge.llm.base import _PROVIDER_CLASSES

    name = llm.get("provider")
    if name == "cascade":
        halves = (llm.get("primary"), llm.get("escalate_to"))
        if not all(isinstance(half, dict) for half in halves):
            return ["a cascade needs `primary` and `escalate_to` blocks"]
        return [unknown for half in halves for unknown in _unknown_providers(half)]
    known = isinstance(name, str) and name in _PROVIDER_CLASSES
    return [] if known else [f"{name!r} isn't a provider"]


def _shown(name: str) -> str:
    """A variable's name, or what stands in for a field holding something else."""
    return name if VARIABLE_NAME.fullmatch(name) else "a value that isn't a variable name"


def _provider_check(config: dict) -> Check:
    from policyforge.llm.base import credential_names
    from policyforge.llm.boundary import classify_provider

    llm = config.get("llm")
    if not isinstance(llm, dict) or not llm.get("provider"):
        return Check("provider", FAIL, "the config has no `llm:` block naming a provider")
    unknown = _unknown_providers(llm)
    if unknown:
        return Check("provider", FAIL, "; ".join(unknown))
    try:
        boundary = classify_provider(llm).klass
    except ValueError as exc:
        return Check("provider", FAIL, str(exc))
    about = f"{llm['provider']}, boundary class {boundary}"

    # An empty variable is as good as none: every provider refuses on `not key`.
    names = sorted(credential_names(llm))
    unset = [name for name in names if not os.environ.get(name)]
    if unset:
        shown = ", ".join(_shown(name) for name in unset)
        return Check("provider", FAIL, f"{about}; not set: {shown}")
    if names:
        return Check(
            "provider",
            OK,
            f"{about}; set: {', '.join(names)} (not tried: `policyforge llm-check` does that)",
        )
    return Check("provider", OK, f"{about}; no key variable missing")


def _licensed_check(config: dict) -> Check:
    """Licensed catalogs and the declaration, as information: always ok
    (#888 invariant 7). A provider that can't be classified is the provider
    line's FAIL, not this one's."""
    from policyforge.llm.boundary import classify_provider, licensed_state

    try:
        provider = classify_provider(config.get("llm") or {})
    except ValueError:
        return Check("licensed", OK, "not stated: the provider can't be classified")
    return Check("licensed", OK, licensed_state(config, provider))


def _publish_check(config: dict) -> Check:
    from policyforge.cli.content import TARGETS, _target_kind
    from policyforge.export._confluence_auth import confluence_auth

    publish = config.get("publish")
    if publish is not None and not isinstance(publish, dict):
        return Check("publish", FAIL, "`publish` in the config isn't a mapping")
    kind = _target_kind(None, config)
    if kind not in TARGETS:
        return Check(
            "publish", FAIL, f"`publish.target` is {kind!r}; it is one of {', '.join(TARGETS)}"
        )
    if kind == "github-wiki":
        return _wiki_check((publish or {}).get("github_wiki"))

    # The names as `confluence_auth` spells them, so these can't drift apart.
    auth = inspect.signature(confluence_auth).parameters
    token, username = auth["token_env"].default, auth["username_env"].default
    zardoz = config.get("zardoz") if isinstance(config.get("zardoz"), dict) else {}
    has_token = bool(os.environ.get(token))
    if not zardoz.get("host"):
        if publish and publish.get("target"):
            return Check(
                "publish", FAIL, "`publish.target` is confluence, and `zardoz.host` is unset"
            )
        # Publishing is optional, so an unset token here isn't a failure. It
        # is still said, for whoever passes `--host` by hand.
        state = "set" if has_token else "not set"
        return Check("publish", OK, f"no target configured; {token} is {state}")
    if not has_token:
        return Check("publish", FAIL, f"Confluence is configured; not set: {token}")
    how = f"set: {token}, {username}" if os.environ.get(username) else f"set: {token}"
    return Check("publish", OK, f"Confluence is configured; {how} (not tried)")


def _wiki_check(block) -> Check:
    if block is not None and not isinstance(block, dict):
        return Check("publish", FAIL, "`publish.github_wiki` in the config isn't a mapping")
    block = block or {}
    if str(block.get("repository") or "").count("/") != 1:
        return Check("publish", FAIL, "`publish.github_wiki.repository` isn't owner/name")
    token = str(block.get("token_env") or "")
    if not token:
        return Check("publish", OK, "GitHub wiki; no token variable, so git's credential helper")
    if not os.environ.get(token):
        return Check("publish", FAIL, f"GitHub wiki; not set: {_shown(token)}")
    return Check("publish", OK, f"GitHub wiki; set: {token} (not tried)")


def _manifest_warnings() -> list[Check]:
    """A line only for a public manifest where no catalog can be, so a project without one reads
    as it always has."""
    from policyforge.frameworks.registry import (
        NO_CATALOG_HERE,
        public_manifests_where_no_catalog_can_be,
    )

    return [
        Check("manifest", WARN, f"{found} {NO_CATALOG_HERE}")
        for found in public_manifests_where_no_catalog_can_be(Path.cwd())
    ]


def diagnose() -> list[Check]:
    """Every check, in the order a project needs them. A failure in one never
    stops the next, because the point is to see them all at once."""
    config, checked = _config_check()
    checks = [
        checked,
        _guarded("registry", _registry_check),
        _guarded("catalogs", _catalogs_check, config),
        _guarded("crosswalk", _crosswalk_check),
        *_manifest_warnings(),
    ]
    if config is None:
        return [
            *checks,
            *(
                Check(name, SKIPPED, "not checked: the config didn't load")
                for name in ("content", "provider", "licensed", "publish")
            ),
        ]
    return [
        *checks,
        _guarded("content", _content_check, config),
        _guarded("provider", _provider_check, config),
        _guarded("licensed", _licensed_check, config),
        _guarded("publish", _publish_check, config),
    ]


@declares(calls_model=False, writes=("nothing",))
@cli.command("doctor")
def doctor():
    """Check a project before its first `build`, with no model call.

    One line per check: config, topic registry, catalogs against their pins,
    crosswalk, content directory, provider and key variable, publish
    credentials, and a line for a public manifest where no catalog can be.
    Variables are named, never printed. Exits 1 on any FAIL.
    """
    checks = diagnose()
    for check in checks:
        say(f"{check.state:<4} {check.name}: {' '.join(check.detail.split())}")
    if any(check.state == FAIL for check in checks):
        raise click.exceptions.Exit(1)
