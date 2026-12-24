from __future__ import annotations

import codecs
import inspect
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config/config.yaml")

#: Names a config file to use instead of DEFAULT_CONFIG_PATH. Exists so a
#: second provider — a different model, or the same model on another
#: platform — can be run against this working tree without editing
#: config.yaml and then having to remember to put it back. Comparing two
#: models is the normal reason to want that, and a comparison that depends
#: on hand-editing one file is one crashed run away from silently grading
#: the wrong model.
CONFIG_PATH_ENV = "POLICYFORGE_CONFIG"


def resolve_config_path() -> Path:
    """The config file this process should read.

    Read at call time rather than captured at import, so that setting the
    variable inside a test (or between two runs in one session) takes
    effect rather than depending on import order.
    """
    override = os.environ.get(CONFIG_PATH_ENV)
    return Path(override) if override else DEFAULT_CONFIG_PATH


#: The project's `.env`: in the working directory, the one
#: DEFAULT_CONFIG_PATH is relative to. Not beside a POLICYFORGE_CONFIG file,
#: which can live anywhere: that variable runs a second config against this
#: working tree, and the tree's keys are the ones that apply (#623).
DOTENV_PATH = Path(".env")

_DOTENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def parse_dotenv(text: str) -> dict[str, str]:
    """The `NAME=value` pairs in `.env` text, in the shapes the file is
    written in: comment and blank lines skipped, a leading `export `
    dropped, a value in matching quotes taken between them (and anything
    after the closing quote ignored), an unquoted value cut at ` #`. A line
    with no `=`, or whose name isn't a variable name, is skipped."""
    pairs: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, eq, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not eq or not _DOTENV_NAME.fullmatch(key):
            continue
        close = val.find(val[0], 1) if val[:1] in ("'", '"') else -1
        pairs[key] = val[1:close] if close > 0 else re.split(r"\s#", val, maxsplit=1)[0].rstrip()
    return pairs


#: The names `load_project_dotenv` put into os.environ, so `llm-check` can
#: say which of the file and the shell supplied a key.
_DOTENV_LOADED_KEYS: set[str] = set()

#: The names in `.env` any load so far has taken (loaded, or left to the
#: shell's value), or found already set in the shell, where the file's line
#: changes nothing whatever PolicyForge reads. (LiteLLM names only the keys
#: still missing, so a key the shell set wouldn't be in the wanted set.)
#: Kept across loads because one command can load more than once, each
#: with part of the set: a cascade builds each half on its own, and
#: `--token-env` adds a name after config's load.
_DOTENV_READ: set[str] = set()

#: The names in `.env` at the last load. Those no load has taken
#: (`unread_dotenv_names`) are the ones PolicyForge doesn't read, for
#: `llm-check` to list.
_DOTENV_SEEN: set[str] = set()


def dotenv_names(config: dict) -> set[str]:
    """The names `.env` may supply under `config`: the ones PolicyForge
    itself reads from the environment (product's ruling on PR 682).

    Derived, not listed: the credential names of the configured provider
    (`policyforge.llm.base.credential_names`, a cascade's two halves
    included), Confluence's two, as `confluence_auth`'s defaults spell them,
    and `publish.github_wiki.token_env`. A name with an endpoint's shape
    (`llm.boundary.is_endpoint_name`) is never one of them, whatever source
    named it: where a request goes comes from config and the shell, never
    from a file that came with a project.
    """
    from policyforge.export._confluence_auth import confluence_auth
    from policyforge.llm.base import credential_names
    from policyforge.llm.boundary import is_endpoint_name

    names = credential_names(config.get("llm"))
    auth = inspect.signature(confluence_auth).parameters
    names |= {auth["username_env"].default, auth["token_env"].default}
    publish = config.get("publish") if isinstance(config.get("publish"), dict) else {}
    wiki = publish.get("github_wiki") if isinstance(publish.get("github_wiki"), dict) else {}
    names.add(str(wiki.get("token_env") or ""))
    return {name for name in names if name and not is_endpoint_name(name)}


def load_project_dotenv(config: dict, *, also: Iterable[str] = ()) -> None:
    """Put the names PolicyForge reads (`dotenv_names(config)`, plus `also`)
    from the project's `.env` into os.environ (#623).

    `.env` is a key store for PolicyForge, not an environment: any other
    name in it is left out, and `unread_dotenv_names` lists it unless the
    shell has set it (then the file's line changes nothing). So a file
    that came with a cloned project can't set a proxy, a CA bundle, or a git
    or interpreter variable under the shell's key. `also` is for a name only
    a command line gives (`--token-env`). Whichever source names it, a pair
    that could move an endpoint is left out by `llm.boundary`'s own rule:
    an endpoint's name shape, or a value holding an http(s) URL.

    The shell's value wins: a name already in os.environ is left alone.
    The file is only read, never written, and its values are never printed.
    A missing file, or one the OS won't let us open, changes nothing. The
    file is read as UTF-8, or as UTF-16 when it starts with a UTF-16 byte
    order mark (what Windows PowerShell 5.1's `>` writes). Anything else
    that won't decode is a `ConfigError` naming the file, so the command
    stops in one line rather than a traceback. LiteLLM loading `.env` at
    import was the only route before, so the file worked under one provider;
    `llm.litellm_map.load` now turns that load off (`LITELLM_MODE`).
    """
    try:
        raw = DOTENV_PATH.read_bytes()
    except OSError:
        return
    utf16 = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        text = raw.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError:
        raise ConfigError(
            f"{DOTENV_PATH.resolve()} isn't UTF-8 text, so its keys can't be read. "
            "Save it as UTF-8, or remove it and export the variables in your shell."
        ) from None
    from policyforge.llm.boundary import is_endpoint_variable

    wanted = dotenv_names(config) | {name for name in also if name}
    parsed = parse_dotenv(text)
    pairs = {
        name: value
        for name, value in parsed.items()
        if name in wanted and not is_endpoint_variable(name, value)
    }
    _DOTENV_READ.update(pairs)
    _DOTENV_READ.update(n for n in parsed if n in os.environ and n not in _DOTENV_LOADED_KEYS)
    _DOTENV_SEEN.clear()
    _DOTENV_SEEN.update(parsed)
    for key in pairs:
        if key not in os.environ:
            os.environ[key] = pairs[key]
            _DOTENV_LOADED_KEYS.add(key)


def unread_dotenv_names() -> list[str]:
    """The names in `.env` that no `load_project_dotenv` so far took and
    the shell hasn't set, sorted."""
    return sorted(_DOTENV_SEEN - _DOTENV_READ)


def key_source(var_name: str | None) -> str | None:
    """Where `var_name` came from, for `llm-check`: `.env` when
    `load_project_dotenv` supplied it, `the environment` when it is set and
    a `.env` exists (so the shell's value won or the file lacks it), and None
    when there is no `.env`, no variable to name, or it is unset."""
    if not var_name or var_name not in os.environ or not DOTENV_PATH.is_file():
        return None
    return ".env" if var_name in _DOTENV_LOADED_KEYS else "the environment"


class ConfigError(ValueError):
    """The configuration can't be found or read (#254). The CLI turns it into
    one line, `Error: <message>`, and exit 2 (`cli._Group`).

    A `ValueError`, and each kind below also the exception it replaced, because
    callers already catch those: `frameworks.registry.config_or_defaults` warns
    once and falls back to the default search paths on `yaml.YAMLError` and
    `ValueError`, and the zardoz shell falls back on `FileNotFoundError` and
    `ValueError`. A new class outside those would escape both (measured on
    ag's first version: an unparsable or empty `config.yaml` raised out of
    `config_or_defaults` instead of falling back). `config_or_defaults` re-raises
    one kind, `ConfigShapeError` (805, 860)."""


class ConfigNotFoundError(ConfigError, FileNotFoundError):
    """No config file at the path."""


class ConfigParseError(ConfigError, yaml.YAMLError):
    """The config file isn't valid YAML."""


class ConfigReadError(ConfigError, OSError):
    """The config path exists but can't be read: a directory, or no
    permission. (A file that isn't UTF-8 is a plain `ConfigError`, which is a
    `ValueError` like the `UnicodeDecodeError` it replaces.)"""


class ProviderSetupError(ConfigError, RuntimeError):
    """The configured model provider can't be built (#359): its key variable
    isn't set, the optional extra it needs isn't installed, or a setting it reads
    is the wrong type. Also what the bedrock provider raises when AWS's credential
    chain fails, which boto3 may only say at the first request, or its endpoint can't
    be reached (789). A `ConfigError`,
    so the CLI says it in one line with exit 2 instead of a traceback, and a
    `RuntimeError`, the exception these sites raised before, so a caller that
    catches that keeps catching it."""


class MissingCredentialError(ConfigError, RuntimeError):
    """A token a command needs is not in the environment variable the
    command was told to read it from (#176). A `ConfigError`, so the CLI says
    it in one line with exit 2, and a `RuntimeError`, the exception these
    sites raised before."""


class ConfigShapeError(ConfigError):
    """A config that parses and says something the code doesn't read. Never read as the defaults,
    so `config_or_defaults` re-raises it (805, 860)."""


class FrameworksBlockError(ConfigShapeError):
    """A `frameworks:` block of the wrong shape (805). The block says where catalogs and licensed
    content live, so one that doesn't read is never read as the defaults: a catalog the project
    meant to name would read as the project's own words."""


class UnknownConfigKeyError(ConfigShapeError):
    """A top-level key no code reads (860). `frameworkss:` read as no block does what
    `search_paths: vendor` did: a catalog the project meant to name reads as its own words."""


class LicensedAgreementError(ConfigShapeError):
    """An `llm.licensed_agreement` the agreement reader can't read (951): not a mapping, a key it
    doesn't read, no provider, or a protocol provider without the field that names its party.
    `load_config` raises it before any request, so it is one line and exit 2 from every command,
    never a traceback from the first one that asks whether the agreement covers a call."""


class MissingLlmError(ConfigError, KeyError):
    """The config has no `llm:` block, or it names no provider (#176). Was a
    `KeyError: 'llm'` traceback from the first command that built a model."""

    def __str__(self) -> str:  # a KeyError would print its argument quoted
        return str(self.args[0]) if self.args else ""


def _repr_pieces(value: object, within: tuple[int, ...] = ()) -> Iterator[str]:
    """`repr(value)` a piece at a time. YAML aliases make a value of 10^N entries from a file of
    a few hundred bytes, and its whole repr costs what those entries would, so a caller stops
    once it has what it can show (805). A safe load builds lists, mappings, sets, and the tuples
    of `!!pairs` and `!!omap`. A set holds nothing an alias can grow, so the other three are
    walked."""
    if not isinstance(value, list | tuple | dict):
        yield repr(value)
        return
    left, right = "{}" if isinstance(value, dict) else "()" if isinstance(value, tuple) else "[]"
    if id(value) in within:
        yield f"{left}...{right}"
        return
    within = (*within, id(value))
    yield left
    for index, entry in enumerate(value.items() if isinstance(value, dict) else value):
        if index:
            yield ", "
        if isinstance(value, dict):
            yield f"{entry[0]!r}: "
            entry = entry[1]
        yield from _repr_pieces(entry, within)
    yield right


def _value_in_a_line(value: object) -> str:
    """A config value for a one-line message: its repr, on one line, at most 60 characters."""
    pieces: list[str] = []
    shown = 0
    for piece in _repr_pieces(value):
        pieces.append(piece)
        shown += sum(map(len, piece.split()))
        if shown > 60:
            break
    said = " ".join("".join(pieces).split())
    return said if len(said) <= 60 else f"{said[:57]}..."


#: What a `frameworks:` mapping can hold, and what an entry of its old list shape can.
_FRAMEWORKS_KEYS = ("search_paths", "allow_licensed_in_repo", "scoping")
_SCOPING_ENTRY_KEYS = ("maturity", "addons", "overlays")
_OLD_FRAMEWORKS_ENTRY_KEYS = ("id", "source", "path")


def _is_a_path(entry: object) -> bool:
    return bool(entry.strip()) if isinstance(entry, str) else isinstance(entry, os.PathLike)


#: A config's top-level keys. A new one goes here and nowhere else;
#: `tests/test_config_top_level_keys.py` checks this against every read in `src/`.
CONFIG_KEYS = (
    "budget",
    "embed",
    "entail",
    "frameworks",
    "llm",
    "org",
    "program",
    "publish",
    "rerank",
    "standards",
    "system",
    "zardoz",
)


#: Top-level keys as a config spelled them before 1.9, old name to new (1031).
#: Each is read under its new name for one release, with one notice on stderr,
#: and the engine writes only the new name.
RENAMED_KEYS = {"programme": "program"}

#: The old names this process has given its notice for.
_renamed_noticed: set[str] = set()


def renamed_key_problem(config: dict) -> str:
    """What is wrong with a config holding a key under both its old and its new
    name, for one line, or "": the two would be two blocks, and reading either
    one alone would drop what the other says."""
    both = [old for old, new in RENAMED_KEYS.items() if old in config and new in config]
    if not both:
        return ""
    old = both[0]
    new = RENAMED_KEYS[old]
    return (
        f"a config holds both `{old}:` and `{new}:`; `{old}:` is the name before 1.9. "
        f"Move what it holds under `{new}:` and delete it"
    )


def read_renamed_keys(config: dict, where: object) -> dict:
    """`config` with each key spelled as before 1.9 moved to its new name, in
    place and in the same position, and one notice per old name per process on
    stderr naming `where` (as `llm.boundary.notify_once` says a notice: never a
    document, an export, a page or a tool result). A config holding both names
    is `renamed_key_problem`'s, asked first."""
    import sys

    if not any(old in config for old in RENAMED_KEYS):
        return config
    renamed = {RENAMED_KEYS.get(key, key): value for key, value in config.items()}
    for old, new in RENAMED_KEYS.items():
        if old in config and old not in _renamed_noticed:
            _renamed_noticed.add(old)
            print(
                f"{where}: `{old}:` is read as `{new}:`, its name from 1.9. "
                f"Rename the key: `{old}:` is read for this release only.",
                file=sys.stderr,
                flush=True,
            )
    config.clear()
    config.update(renamed)
    return config


def unknown_key_problem(config: dict) -> str:
    """What is wrong with a config's top-level keys, for one line, or "" (860)."""
    unknown = [key for key in config if key not in CONFIG_KEYS]
    if not unknown:
        return ""
    named = ", ".join(_value_in_a_line(key) for key in unknown[:3])
    more = f" and {len(unknown) - 3} more" if len(unknown) > 3 else ""
    return f"a config has no top-level key {named}{more}; its keys are {', '.join(CONFIG_KEYS)}"


def frameworks_block_problem(block: object) -> str:
    """What is wrong with the shape of a config's `frameworks:` value, in one line, or "" (805).

    Absent reads as absent: no key, a bare `frameworks:`, a bare `search_paths:`. So does an
    empty `search_paths: []`, which has the right shape and has always read as the defaults. The
    old list shape stands where every entry is a mapping, with a path or with `path` absent or
    bare (see `registry.frameworks_config`). A key neither shape has is refused by name, case
    included, since `search_path: vendor` read as no block does the same harm as
    `search_paths: vendor` (product, 805). So is the shape inside `scoping`, since `hitrust: 2`
    for `hitrust: {maturity: 2}` was a traceback from the commands that read it, and
    `overlays: ab` read as the overlays `a` and `b` (`addons` likewise). Whether a maturity is a
    level, and whether an add-on, an overlay or a framework is in the catalogs, is the level
    reader's to refuse (`frameworks.levels`)."""
    if block is None:
        return ""
    if isinstance(block, list):
        for entry in block:
            if not isinstance(entry, dict):
                return (
                    f"frameworks holds {_value_in_a_line(entry)}, and it should be a mapping "
                    "with search_paths (a list of paths)."
                )
            for key in entry:
                if key not in _OLD_FRAMEWORKS_ENTRY_KEYS:
                    return (
                        f"frameworks holds an entry with the key {_value_in_a_line(key)}, and "
                        "its keys are id, source and path."
                    )
            if entry.get("path") is not None and not _is_a_path(entry["path"]):
                return (
                    f"frameworks holds an entry whose path is {_value_in_a_line(entry['path'])}, "
                    "and it should be a path."
                )
        return ""
    if not isinstance(block, dict):
        return (
            f"frameworks is {_value_in_a_line(block)}, and it should be a mapping with "
            "search_paths (a list of paths)."
        )
    for key in block:
        if key not in _FRAMEWORKS_KEYS:
            return (
                f"frameworks holds the key {_value_in_a_line(key)}, and its keys are "
                "search_paths, allow_licensed_in_repo and scoping."
            )
    paths = block.get("search_paths")
    if paths is not None and not isinstance(paths, list):
        return (
            f"frameworks.search_paths is {_value_in_a_line(paths)}, and it should be a list of "
            "paths."
        )
    for entry in paths or ():
        if not _is_a_path(entry):
            return (
                f"frameworks.search_paths holds {_value_in_a_line(entry)}, and it should be a "
                "list of paths."
            )
    allowed = block.get("allow_licensed_in_repo")
    if allowed is not None and not isinstance(allowed, bool):
        return (
            f"frameworks.allow_licensed_in_repo is {_value_in_a_line(allowed)}, and it should "
            "be true or false."
        )
    scoping = block.get("scoping")
    if scoping is not None and not isinstance(scoping, dict):
        return f"frameworks.scoping is {_value_in_a_line(scoping)}, and it should be a mapping."
    for name, entry in (scoping or {}).items():
        problem = _scoping_entry_problem(name, entry)
        if problem:
            return problem
    return ""


def _scoping_entry_problem(name: object, entry: object) -> str:
    """What is wrong with the shape of one framework's entry in `frameworks.scoping`, or "". A bare
    entry, or a bare `addons` or `overlays`, says nothing and reads as undeclared, as a bare key
    does above."""
    shown = f"frameworks.scoping's {_value_in_a_line(name)}"
    if entry is None:
        return ""
    if not isinstance(entry, dict):
        return (
            f"{shown} is {_value_in_a_line(entry)}, and it should be a mapping with maturity, "
            "addons and overlays."
        )
    for key in entry:
        if key not in _SCOPING_ENTRY_KEYS:
            return (
                f"{shown} holds the key {_value_in_a_line(key)}, and its keys are maturity, "
                "addons and overlays."
            )
    for field in ("addons", "overlays"):
        names = entry.get(field)
        if names is not None and not isinstance(names, list):
            return (
                f"{shown} has {field} {_value_in_a_line(names)}, and they should be a list of "
                "names."
            )
        for name_ in names or ():
            if isinstance(name_, list | tuple | dict | set):
                return (
                    f"{shown} has {field} holding {_value_in_a_line(name_)}, and they should be a "
                    "list of names."
                )
    return ""


def outside_project_message() -> str:
    """The one message for commands run outside a project directory (612)."""
    return "No project found. Run `policyforge init` to start one."


class _ConfigLoader(yaml.SafeLoader):
    """`yaml.safe_load`'s loader, but a timestamp that names no real date or
    time is a `YAMLError` at its line. An unquoted `pin: 2026-02-30` (1022)
    matches YAML's timestamp form, and the safe constructor then raises a
    bare `ValueError` with no mark, which no caller here turns into a line."""


def _construct_timestamp(loader, node):
    try:
        return yaml.SafeLoader.construct_yaml_timestamp(loader, node)
    except ValueError as exc:
        raise yaml.constructor.ConstructorError(
            None, None, f"{node.value!r} is not a real date or time ({exc})", node.start_mark
        ) from exc


_ConfigLoader.add_constructor("tag:yaml.org,2002:timestamp", _construct_timestamp)


def read_config_yaml(text: str):
    """What `yaml.safe_load` does to a config's text, but a timestamp that
    names no real date or time raises `yaml.YAMLError` at its line
    (`_ConfigLoader`). `load_config`, `init`'s two readers of an existing
    config and the registry's reader of a project's own config use it."""
    loader = _ConfigLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def load_config(path: Path | None = None) -> dict:
    if path is None:
        path = resolve_config_path()
    if not path.exists():
        # Only the default path: one somebody named is that file's absence,
        # whichever directory they named it from.
        if path == DEFAULT_CONFIG_PATH and not Path("config").is_dir():
            raise ConfigNotFoundError(outside_project_message())
        raise ConfigNotFoundError(
            f"{path} not found. Copy config/config.example.yaml to "
            f"{path} and fill in your model/provider choices."
        )
    # UTF-8 by name, not by the platform default. Every other text read in
    # this package says so; this one did not, and on Windows the default is
    # the console code page — so an organization or team name with a
    # character outside it, which is exactly what this file holds, either
    # mis-decoded silently or raised from inside yaml.
    #
    # Read whole first, so a file that can't be read or decoded is one line
    # too (b5 on PR 270: a cp1252-saved config, and a `config.yaml` that is a
    # directory, still ended in a traceback).
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"{path} isn't UTF-8 text ({exc.reason} at byte {exc.start}). Save it as UTF-8."
        ) from exc
    except OSError as exc:
        raise ConfigReadError(f"{path} can't be read: {exc.strerror or exc}.") from exc
    try:
        loaded = read_config_yaml(text)
    except yaml.YAMLError as exc:
        # One line, as the CLI prints it (#254): PyYAML's own text spans
        # several (the problem, then "in <file>, line N, column M").
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        problem = getattr(exc, "problem", None) or " ".join(str(exc).split())
        raise ConfigParseError(f"Could not parse {path} as YAML: {problem}{where}") from exc
    except RecursionError as exc:
        # The parser recurses per level of nesting, so a file deep enough ends here (805).
        raise ConfigParseError(
            f"Could not parse {path} as YAML: it is nested too deeply to read."
        ) from exc

    # An empty or comment-only file parses to None, and a stray top-level
    # list parses to a list. Both then travel as far as the first
    # `config.get(...)` and fail as "'NoneType' object has no attribute
    # 'get'" — an error that never mentions the config file, from a
    # traceback deep inside a provider. Say it here, where the file is
    # still in hand.
    if loaded is None:
        raise ConfigError(
            f"{path} is empty. Copy config/config.example.yaml over it and "
            f"fill in your model/provider choices."
        )
    if not isinstance(loaded, dict):
        raise ConfigError(
            f"{path} should contain a mapping of settings, but its top level "
            f"is {type(loaded).__name__}. Compare it with "
            f"config/config.example.yaml."
        )
    # A key under its name before 1.9 is read under its new one, so every
    # reader below asks for the new name only (1031).
    problem = renamed_key_problem(loaded)
    if problem:
        raise ConfigError(f"{path}: {problem}.")
    read_renamed_keys(loaded, path)
    # Before the dotenv, so a block that doesn't read stops the command with nothing loaded.
    problem = frameworks_block_problem(loaded.get("frameworks"))
    if problem:
        raise FrameworksBlockError(f"{path}: {problem}")
    problem = unknown_key_problem(loaded)
    if problem:
        raise UnknownConfigKeyError(f"{path}: {problem}")
    # Read here, not first where a call asks: `check` reads it only for licensed content past the
    # ceiling, so a declaration that doesn't read would pass a run that sent none (951).
    from policyforge.llm.boundary.agreement import licensed_agreement

    try:
        licensed_agreement(loaded)
    except LicensedAgreementError as exc:
        raise LicensedAgreementError(f"{path}: {exc}") from None
    load_project_dotenv(loaded)
    return loaded
