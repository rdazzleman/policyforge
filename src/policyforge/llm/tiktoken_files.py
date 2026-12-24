"""The tokenizer files LiteLLM hands tiktoken, kept offline on every platform (1092).

**Why:** LiteLLM counts tokens with tiktoken. When it first counts, which on
the routes measured is inside `completion` before the request goes, it loads
`cl100k_base` and points tiktoken's cache (`TIKTOKEN_CACHE_DIR`) at rank files
it bundles, so that nothing is fetched. In its Windows wheels (`win_amd64`,
measured on 1.103.1 and 1.113.5) those files have CRLF line endings, so none
of the three it bundles (`cl100k_base`, `o200k_base`, `p50k_base`) matches the
sha256 tiktoken expects. tiktoken then deletes the bundled file, which writes
into the installed package, and fetches the encoding from
`openaipublic.blob.core.windows.net`. That is a host the operator never
configured, and with no network the request never reached its endpoint (eng1
on 1092: the `ollama/`, `ollama_chat/` and `hosted_vllm/` routes, and Bedrock
and watsonx behind an address override).

**The rule (product's ruling on 1092):** `prepare()` runs before LiteLLM is
imported (`litellm_map.load`).

- An operator who set `CUSTOM_TIKTOKEN_CACHE_DIR` keeps it: it is LiteLLM's
  own variable for this, and nothing here reads or writes that folder.
- An operator's `TIKTOKEN_CACHE_DIR` is used when it holds a matching copy of
  every bundled file tiktoken has a hash for: `prepare()` sets
  `CUSTOM_TIKTOKEN_CACHE_DIR` to the same folder, since LiteLLM replaces a bare
  `TIKTOKEN_CACHE_DIR` with its bundled folder. A folder that doesn't hold
  them is left alone, and the run goes on as if it were unset, which is what
  LiteLLM did with it before (quality on PR 1094).
- Otherwise, when every bundled file tiktoken has a hash for matches it (the
  Linux wheels), nothing changes.
- Otherwise each bundled file tiktoken could read is copied into
  PolicyForge's own cache folder (`cache_dir()`), its line endings restored
  to LF where that makes it match. A file that matches neither way is not
  copied. `CUSTOM_TIKTOKEN_CACHE_DIR` then names that folder. The installed
  package is read, never written.

Whatever folder tiktoken reads, `refuse_fetches()` replaces its downloader. A
file with no copy there that matches tiktoken's hash raises
`TokenizerUnavailable`, one line naming the file and the host, and nothing is
fetched. LiteLLM wraps it in its own error; `LiteLLMProvider._send` raises it
again in that error's place (`refused_since`), so it is not resent.

**What it cannot do:** choose the folder for a process whose LiteLLM counted
before `load()` ran; there the fetch is still refused, but tiktoken has read
LiteLLM's folder. An empty `TIKTOKEN_CACHE_DIR` (tiktoken's switch for no
cache) cannot stand: LiteLLM replaces it, and `CUSTOM_TIKTOKEN_CACHE_DIR`
can't carry an empty value. macOS is unmeasured.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import uuid
from importlib import util
from pathlib import Path
from urllib.parse import urlsplit

from .base import RequestNotSent

# Each encoding file tiktoken 0.14 loads, with the sha256 it checks it
# against (`tiktoken_ext/openai_public.py`). `tests/test_tiktoken_files.py`
# reads the installed tiktoken's own values and fails when these differ.
EXPECTED: dict[str, str] = {
    "https://openaipublic.blob.core.windows.net/encodings/r50k_base.tiktoken": (
        "306cd27f03c1a714eca7108e03d66b7dc042abe8c258b44c199a7ed9838dd930"
    ),
    "https://openaipublic.blob.core.windows.net/encodings/p50k_base.tiktoken": (
        "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069"
    ),
    "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken": (
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
    ),
    "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken": (
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
    ),
}

# tiktoken names a cached file by the sha1 of its address (`cache_key`); the
# bundled folder also holds JSON tokenizers that tiktoken never reads.
_CACHE_NAME = re.compile(r"[0-9a-f]{40}")

CUSTOM = "CUSTOM_TIKTOKEN_CACHE_DIR"
TIKTOKEN = "TIKTOKEN_CACHE_DIR"


class TokenizerUnavailable(RequestNotSent):
    """tiktoken asked for a file that no folder it reads holds a matching copy
    of, and PolicyForge refused the fetch (1092).

    A `RequestNotSent`, so the CLI and the Zardoz shell say it in one line and
    the ledger records no row. On every route measured, LiteLLM counts the
    prompt before it sends, so nothing reached the model: `ollama/`,
    `ollama_chat/` and `hosted_vllm/` on 1.103.1 and 1.113.5, and Bedrock and
    watsonx in `tests/test_licensed_agreement.py`. A route that counted only
    after its reply would make that false; none measured does."""

    def __init__(self, url: str):
        self.url = url
        self.host = urlsplit(url).hostname or url
        name = url.rstrip("/").rsplit("/", 1)[-1]
        super().__init__(
            f"tiktoken has no local copy of {name} that matches its sha256, and PolicyForge "
            f"does not fetch it from {self.host}; set {CUSTOM} to a folder that holds a "
            f"matching copy, or reinstall LiteLLM"
        )


def cache_key(url: str) -> str:
    """The file name tiktoken gives `url` in its cache folder."""
    # SHA-1 here is tiktoken's own cache-file name, not a check: the files are
    # checked by sha256 against `EXPECTED`.
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    return hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()


def cache_dir() -> Path:
    """PolicyForge's own folder for the restored copies: under `LOCALAPPDATA`
    on Windows, `~/Library/Caches` on macOS, `XDG_CACHE_HOME` (else
    `~/.cache`) elsewhere."""
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "policyforge" / "tiktoken"


def bundled_dir() -> Path | None:
    """LiteLLM's bundled tokenizer folder, found without importing LiteLLM, or
    None when LiteLLM isn't installed, or when the `litellm` already in
    `sys.modules` has no spec to find it by (a test's stand-in module)."""
    try:
        spec = util.find_spec("litellm")
    except ValueError:  # `litellm.__spec__ is None`
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    for root in spec.submodule_search_locations:
        folder = Path(root) / "litellm_core_utils" / "tokenizers"
        if folder.is_dir():
            return folder
    return None


def _matches(data: bytes, expected: str) -> bool:
    return hashlib.sha256(data).hexdigest() == expected


def restored(data: bytes, expected: str | None) -> bytes:
    """`data` itself when it matches `expected` (or there is no hash to check),
    else `data` with CRLF turned back to LF when that matches, else `data`."""
    if expected is None or _matches(data, expected):
        return data
    lf = data.replace(b"\r\n", b"\n")
    return lf if _matches(lf, expected) else data


def _holds(path: Path, expected: str) -> bool:
    """Whether `path` is a file whose bytes match `expected`, read only."""
    try:
        return path.is_file() and _matches(path.read_bytes(), expected)
    except OSError:
        return False


def _write(path: Path, data: bytes) -> None:
    """Write `data` to `path` whole, or leave a copy another process wrote."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        if not (path.is_file() and path.read_bytes() == data):
            raise


def prepare(environ=None, *, bundled: Path | None = None, cache: Path | None = None) -> Path | None:
    """Point LiteLLM at a folder of matching tokenizer files, as the module
    docstring sets out, and install `refuse_fetches()`. Returns the folder
    `CUSTOM_TIKTOKEN_CACHE_DIR` was set to, or None when it was left alone.

    `environ`, `bundled` and `cache` default to `os.environ`, `bundled_dir()`
    and `cache_dir()`; tests pass their own."""
    env = os.environ if environ is None else environ
    refuse_fetches()
    if env.get(CUSTOM):
        return None
    source = bundled_dir() if bundled is None else bundled
    if source is None or not source.is_dir():
        return None
    files = {
        p.name: p.read_bytes()
        for p in sorted(source.iterdir())
        if p.is_file() and _CACHE_NAME.fullmatch(p.name)
    }
    by_key = {cache_key(url): digest for url, digest in EXPECTED.items()}
    known = {name: by_key[name] for name in files if name in by_key}
    own = env.get(TIKTOKEN)
    if own and known and all(_holds(Path(own) / name, d) for name, d in known.items()):
        env[CUSTOM] = own
        return Path(own)
    if all(_matches(files[name], digest) for name, digest in known.items()):
        return None
    target = cache_dir() if cache is None else cache
    try:
        target.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            expected = by_key.get(name)
            copy = restored(data, expected)
            if expected is not None and not _matches(copy, expected):
                continue
            path = target / name
            if not (path.is_file() and path.read_bytes() == copy):
                _write(path, copy)
    except OSError as exc:
        raise RequestNotSent(
            f"LiteLLM's tokenizer files don't match tiktoken's sha256, and PolicyForge could "
            f"not write restored copies to {target} ({exc.strerror or exc})"
        ) from exc
    env[CUSTOM] = str(target)
    return target


#: Each address `refuse_fetches()` refused, in order, process-wide: LiteLLM may
#: count on a thread of its own, and wraps what it raises.
_refused: list[str] = []


def refused_count() -> int:
    """How many fetches have been refused so far; `refused_since` takes it."""
    return len(_refused)


def refused_since(count: int) -> TokenizerUnavailable | None:
    """The first fetch refused after `refused_count()` returned `count`, as a
    fresh `TokenizerUnavailable`, or None when none was."""
    return TokenizerUnavailable(_refused[count]) if len(_refused) > count else None


def refuse_fetches() -> None:
    """Replace tiktoken's downloader so that a file it would fetch raises
    `TokenizerUnavailable` instead, and is noted for `refused_since`. A local
    path still reads. Installed once."""
    try:
        from tiktoken import load as tiktoken_load
    except ImportError:
        return
    current = tiktoken_load.read_file
    if getattr(current, "policyforge_refuses", False):
        return

    def read_file(blobpath: str) -> bytes:
        if "://" in blobpath:
            _refused.append(blobpath)
            raise TokenizerUnavailable(blobpath)
        return current(blobpath)

    read_file.policyforge_refuses = True
    tiktoken_load.read_file = read_file
