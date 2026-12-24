"""What `scripts/publish_public.py` and `scripts/public_rehearsal.py` read
about the public tree: the licensed set, and the minor-only cadence.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import release_check

from .engine import (
    LICENSED_DOTTED,
    LICENSED_MODULES,
    LICENSED_PATHS,
    Check,
    Context,
)

# --- the licensed set (#33) ---------------------------------------------------
#
# From 1.7 the licensed parsers stay private (the user's decision), and the
# Forgejo train carries them in its HISTORY. So the public release is never a
# push of the train: it is ONE commit P whose tree is the cut's with the
# licensed set and `publish_public.PUBLIC_DROPPED` removed. P has one builder,
# `scripts/publish_public.py` (847); this script cuts on Forgejo and never
# builds or pushes P.


def imports_of(source: str, path: str) -> set[str]:
    """Every module `source` imports, dotted, with relative imports resolved
    against `path`'s package. `ast`, not a line regex: a parenthesized
    multi-line import and a relative `from .<module> import x` are both
    invisible to one, and missing an importer is the dangerous direction.
    (Written with a placeholder, not a module's name: #35's guard reads an
    import's TEXT anywhere in a published file, docstrings included, and
    this file ships in P. ba on #33.)"""
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    parts = path[len("src/") :].removesuffix(".py").split("/") if path.startswith("src/") else []
    # A module and a package `__init__` both sit in `parts[:-1]`.
    package = parts[:-1]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = (
                    package[: len(package) - node.level + 1] if node.level <= len(package) else []
                )
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


#: A licensed module named inside a STRING: a dotted `policyforge.ingest.<m>`,
#: a relative `from .<m>`, or `from policyforge.ingest import ... <m>`. An
#: import held in a string (a harness, `importlib.import_module(...)`, a
#: monkeypatch target) is invisible to the AST's import nodes (ba on #37:
#: `parser_gate.py`'s trial-run harness).
_STRING_REF = re.compile(
    r"policyforge\.ingest\.(?:{m})(?![\w])|from\s+\.\s*(?:{m})(?![\w])"
    r"|from\s+policyforge\.ingest\s+import\s+[^\n]*?(?<![\w])(?:{m})(?![\w])".format(
        m="|".join(release_check.LICENSED_MODULES)
    )
)


def string_refs_of(source: str) -> bool | None:
    """Whether a non-docstring string literal in `source` names a licensed
    module; None when `source` does not parse (then it cannot be cleared).
    Docstrings are prose: a docstring naming a module is a mention."""
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and _STRING_REF.search(node.value)
        for node in ast.walk(tree)
    )


#: Calls that load a module by a name they are GIVEN. A static import names
#: its module, and these may not: `import_module(f"policyforge.ingest.{m}")`
#: at licensed_builtin.py (#36) loads a licensed module that no string or
#: import node names (b5 on #37).
_DYNAMIC_LOADERS = frozenset(
    {"import_module", "__import__", "find_spec", "spec_from_file_location", "run_module"}
)

#: A load whose name is only known at run time.
UNKNOWN_LOAD = "?"

#: Public files that load a module by a name known only at run time, each
#: reviewed, with why it may ship. Keyed by path, never by line. A test fails
#: when an entry no longer loads dynamically, so the list cannot go stale
#: quietly. Adding an entry is a review decision, not a way to clear a build.
REVIEWED_DYNAMIC = {
    "src/policyforge/plugins.py": (
        "the plugin seam: loads what `BUILTIN` and the `policyforge.licensed` entry "
        "points name, and refuses loudly when nothing is registered; every install "
        "runs the seam checks against it"
    ),
}


def _licensed_file(path: str) -> str:
    """What a constant `spec_from_file_location` path loads, if it is a
    licensed parser's file: its dotted module, or `UNKNOWN_LOAD`; else "".

    Matched on the FILE NAME, not a path suffix (#47, 1d on #37): the full
    `policyforge/ingest/<m>.py` was the only form read, so a shorter path to
    the same file (`ingest/<m>.py`, `../ingest/<m>.py`) classified as a
    mention and shipped. Read as the OS and Python read it (b5 on #57): the
    path is normalized (`./`, `//`, `..`), compared case-insensitively
    (Windows loads `Ingest/<M>.PY` as the same file), each name's trailing
    dots and spaces dropped (Windows opens `<m>.py.` as `<m>.py`), and the
    parser's compiled bytecode counts as the parser (`ingest/<m>.pyc`,
    `ingest/__pycache__/<m>.<tag>.pyc`), and so does a compiled EXTENSION
    module built from it (#59; b5 measured `ExtensionFileLoader` loading one
    on #57): `<m>.pyd` or `<m>.so`, with any ABI tags (`.cp312-win_amd64`,
    `.cpython-312-x86_64-linux-gnu`, `.abi3`) and a debug build's `_d`.
    They're spelled out, not taken from the running interpreter's
    `EXTENSION_SUFFIXES`, because the reader's suffixes aren't the build
    machine's (a Windows build reads a Linux `.so`). A test checks that every
    suffix in the running interpreter's list is read. Any tag is accepted, so
    a name no interpreter would load (say `<m>.x.so`) is still read as the
    parser: that errs toward refusing.

    Directly under an `ingest/` segment (or its `__pycache__/`) it is that
    module. Anywhere else (`<m>.py`, `lib/<m>.py`) the file it loads depends
    on the working directory, so it is unknown: never cleared.

    `licensed_set` searches for a module's file name case-insensitively, so an
    upper-case path reaches this at all (b5 on #57)."""
    import posixpath

    parts = [
        part.rstrip(". ").casefold()
        for part in posixpath.normpath(path.replace("\\", "/")).split("/")
    ]
    name, parent = parts[-1], parts[-2] if len(parts) >= 2 else ""
    if parent == "__pycache__":
        parent = parts[-3] if len(parts) >= 3 else ""
    for module in LICENSED_MODULES:
        compiled = re.fullmatch(rf"{re.escape(module)}(?:\.[\w-]+)*\.pyc", name)
        extension = re.fullmatch(rf"{re.escape(module)}(?:_d)?(?:\.[\w-]+)*\.(?:pyd|so)", name)
        if name == f"{module}.py" or compiled or extension:
            return f"policyforge.ingest.{module}" if parent == "ingest" else UNKNOWN_LOAD
    return ""


def dynamic_loads_of(source: str) -> set[str]:
    """What `source`'s dynamic-loader calls load: a dotted name where the
    call spells it whole (a relative name resolved against a constant
    `package`; each `fromlist` entry of `__import__`; the module a constant
    `spec_from_file_location` path names, by its file name under an
    `ingest/` segment however the path is spelled (`_licensed_file`, #47),
    or `file:<path>`), else
    `UNKNOWN_LOAD`. A name or path built with `+`, an f-string, a variable,
    a loop over names or a non-literal `fromlist` are all unknown.

    A loader rebound to another name is followed ONE level (an `as` import,
    or `x = importlib.import_module`).

    NOT SEEN, stated so it is not read as proof: a loader reached some other
    way (`getattr(importlib, name)`, an alias of an alias, a loader passed
    as an argument, `exec` of a built string), and a loader in a file whose
    text names no licensed
    module, which `licensed_set` never reads (a name from config or argv; at
    a97b331, 10 files load by a computed name and name no licensed module).
    A `spec_from_file_location` path is read by its FILE NAME (#47), so a
    licensed parser copied under another name is not seen here either:
    `publish_guard.py`'s L2 (byte-identical blobs) and L3 (licensed-only
    names) hold that. The install's seam checks run the public commands
    against P; they are what covers a load this cannot see."""
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    # A loader rebound to another name, followed one level (b5 on #37):
    # `from importlib import import_module as load` and `load = importlib.import_module`.
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                (a.asname, a.name) for a in node.names if a.asname and a.name in _DYNAMIC_LOADERS
            )
        elif isinstance(node, ast.Assign) and isinstance(node.value, (ast.Attribute, ast.Name)):
            value = node.value
            loader = value.attr if isinstance(value, ast.Attribute) else value.id
            if loader in _DYNAMIC_LOADERS:
                aliases.update((t.id, loader) for t in node.targets if isinstance(t, ast.Name))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        name = aliases.get(name, name) if isinstance(func, ast.Name) else name
        if name not in _DYNAMIC_LOADERS:
            continue
        args = list(node.args)
        package = next((k.value for k in node.keywords if k.arg == "package"), None)
        if package is None and name == "import_module" and len(args) > 1:
            package = args[1]
        first = args[0] if args else None
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            found.add(UNKNOWN_LOAD)
            continue
        # A spec built from a file loads whatever that PATH holds, whatever
        # name it is given (1d on #37): the path is the load.
        if name == "spec_from_file_location":
            location = next((k.value for k in node.keywords if k.arg == "location"), None)
            location = location if location is not None else (args[1] if len(args) > 1 else None)
            if location is not None:
                if not (isinstance(location, ast.Constant) and isinstance(location.value, str)):
                    found.add(UNKNOWN_LOAD)
                    continue
                path = location.value.replace("\\", "/")
                found.add(_licensed_file(path) or f"file:{path}")
                continue
        # `__import__("pkg", fromlist=["m"])` loads pkg.m too (1d on #37).
        if name == "__import__":
            fromlist = next((k.value for k in node.keywords if k.arg == "fromlist"), None)
            fromlist = fromlist if fromlist is not None else (args[3] if len(args) > 3 else None)
            if fromlist is not None:
                items = getattr(fromlist, "elts", None)
                if items is None or not all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in items
                ):
                    found.add(UNKNOWN_LOAD)
                    continue
                found.update(f"{first.value}.{e.value}" for e in items)
        target = first.value
        if target.startswith("."):
            if not (isinstance(package, ast.Constant) and isinstance(package.value, str)):
                found.add(UNKNOWN_LOAD)
                continue
            dots = len(target) - len(target.lstrip("."))
            parts = package.value.split(".")
            base = parts[: len(parts) - dots + 1] if dots <= len(parts) else []
            target = ".".join([*base, target.lstrip(".")]) if target.lstrip(".") else ".".join(base)
        found.add(target)
    return found


def licensed_set(
    ctx: Context, treeish: str
) -> tuple[list[str], dict[str, str], dict[str, list[str]]]:
    """(paths P must not carry, {refused path: why}, {class: every text hit}).

    Every file whose text names a licensed module is CLASSIFIED, never
    dropped (ba on #37; the charge's conservation shape): `import` (the AST
    has an import of one, or a dynamic loader spells one whole), `dynamic`
    (a dynamic loader's name is known only at run time, b5 on #37), `string`
    (a string literal names one: an import held in a string, which the AST's
    import nodes cannot see), `unparsed` (the file does not parse, so it
    cannot be cleared), or `mention` (prose, comments, docstrings). The
    counts of all five are printed by the build.

    Removed from P: the five modules present in `treeish`, and every TEST
    file in `import`, `dynamic` or `string`; derived here, not hand-kept (9b
    on #33, comment 535). Refused, naming them: any file outside `tests/` in
    `import`, `dynamic`, `string` or `unparsed`, except a `dynamic` file in
    `REVIEWED_DYNAMIC`. Removing it would cut public code, and leaving it
    ships a reference to a module P does not contain."""
    tracked = set(ctx.git("ls-tree", "-r", "--name-only", treeish).splitlines())
    removed = sorted(p for p in LICENSED_PATHS if p in tracked)
    # Module names as Python spells them (imports are case-sensitive, even on
    # Windows), plus a module's FILE NAME in any case (`<m>.`: `.py`, `.pyc`,
    # `.py.`, `.pyd`, `.so`), because Windows opens `INGEST/<M>.PY` as the same
    # file (b5 on #57), and a debug build's extension module `<m>_d.` (#59).
    # Not `-i` on the names: that made a class like `<M>BuildError` a
    # candidate, and a public test whose census loads by computed name left P
    # with it.
    hits = ctx.git(
        "grep", "-l", "-F", *(f"-e{m}" for m in LICENSED_MODULES), treeish, "--", "*.py"
    ).splitlines()
    file_names = [f"-e{m}{end}" for m in LICENSED_MODULES for end in (".", "_d.")]
    hits += ctx.git("grep", "-l", "-F", "-i", *file_names, treeish, "--", "*.py").splitlines()
    candidates = sorted({h.split(":", 1)[1] for h in hits if ":" in h} - set(removed))
    classes: dict[str, list[str]] = {
        "import": [],
        "dynamic": [],
        "string": [],
        "unparsed": [],
        "mention": [],
    }
    for path in candidates:
        source = ctx.git("show", f"{treeish}:{path}")
        strings = string_refs_of(source)
        loads = dynamic_loads_of(source)
        if strings is None:
            kind = "unparsed"
        elif (imports_of(source, path) | loads) & LICENSED_DOTTED:
            kind = "import"
        elif UNKNOWN_LOAD in loads:
            kind = "dynamic"
        elif strings:
            kind = "string"
        else:
            kind = "mention"
        classes[kind].append(path)
    blocking = ("import", "dynamic", "string", "unparsed")
    tests = [p for kind in blocking for p in classes[kind] if p.startswith("tests/")]
    refused = {
        p: kind
        for kind in blocking
        for p in classes[kind]
        if not p.startswith("tests/") and not (kind == "dynamic" and p in REVIEWED_DYNAMIC)
    }
    return sorted(removed + tests), dict(sorted(refused.items())), classes


def _public_release_allowed(ctx: Context) -> Check:
    """The user's cadence (2026-09-28, to 80; #33, CLAUDE.md): every MINOR
    release (X.Y.0) goes public as a filtered snapshot; PATCH releases
    (X.Y.Z, Z > 0) stay private on Forgejo. So nothing of a patch release
    reaches GitHub, at any step. No override: publishing a patch is exactly
    what the decision rules out, and a switch for it is the user's to add."""
    patch = ctx.version.split(".")[2] if ctx.version.count(".") == 2 else "?"
    ok = patch == "0"
    return Check(
        ok,
        [
            f"{ctx.version} is a {'minor' if ok else 'PATCH'} release: "
            + (
                "published to GitHub as a filtered snapshot"
                if ok
                else "patch releases stay private on Forgejo (the user's cadence); "
                "nothing goes to GitHub"
            )
        ],
    )


def _refused_first(check: Callable[[Context], Check]) -> Callable[[Context], Check]:
    """A gate that refuses a patch release BEFORE anything else runs.
    `_all(...)` evaluates every check it is given before combining them, so
    a cadence refusal passed into it would still query Forgejo and GitHub
    (found by this PR's own test: the Forgejo client was called)."""

    def gate(ctx: Context) -> Check:
        allowed = _public_release_allowed(ctx)
        return allowed if not allowed.ok else check(ctx)

    return gate
