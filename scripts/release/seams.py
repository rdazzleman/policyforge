"""The real callables a `Context` is built with: git and its environment,
Forgejo, the archive fetch, and the redaction of what they print.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .engine import FORGEJO_URL

# --- real side effects -------------------------------------------------------


def _git_env() -> dict[str, str] | None:
    """The environment for git, with the caller's Forgejo token as an HTTP
    header scoped to the Forgejo host, or None to inherit unchanged.

    Through GIT_CONFIG_* rather than `-c` on the command line, so the token
    is in no argv: `_open_pr` prints part of a failed argv, and a process
    listing shows all of it. Scoped by URL prefix, so git sends it only to
    Forgejo, under both names the remote may carry (`localhost`, 127.0.0.1)."""
    token = os.environ.get("FORGEJO_TOKEN", "").strip()
    if not token:
        return None
    env = dict(os.environ)
    count = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    for host in sorted({f"{FORGEJO_URL}/", "http://localhost:3000/"}):
        env[f"GIT_CONFIG_KEY_{count}"] = f"http.{host}.extraHeader"
        env[f"GIT_CONFIG_VALUE_{count}"] = f"Authorization: token {token}"
        # For Forgejo, the header is the ONLY credential (ba on #124): an empty
        # helper resets the helper list for this URL prefix. Without it, a
        # rejected token made git ask the configured helper for a stored Forgejo
        # credential, then tell it to ERASE that credential (measured: a logging
        # stand-in helper behind a 401 was asked [get, erase]). Scoped to the
        # Forgejo prefixes (1d on #124): GitHub keeps the operator's own helper.
        env[f"GIT_CONFIG_KEY_{count + 1}"] = f"credential.{host}.helper"
        env[f"GIT_CONFIG_VALUE_{count + 1}"] = ""
        count += 2
    env["GIT_CONFIG_COUNT"] = str(count)
    # A rejected token must fail, not open Git Credential Manager and wait
    # for a person who isn't there (ba on #28; fj does the same).
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    return env


#: The git subcommands that talk to a server, and so the only ones given the
#: token. `commit` runs this repository's hooks, which have no use for it.
_GIT_NETWORK = frozenset({"push", "fetch", "ls-remote", "clone", "pull"})


def _git_subcommand(argv: list[str]) -> str:
    """`commit` for `git -C <root> -c k=v commit -am ...`; "" if not git."""
    if argv[:1] != ["git"]:
        return ""
    rest = iter(argv[1:])
    for arg in rest:
        if arg in ("-C", "-c"):
            next(rest, None)
        elif not arg.startswith("-"):
            return arg
    return ""


def _real_forgejo(
    method: str, path: str, data: object, *, text: bool = False
) -> tuple[int, object, dict]:
    """Forgejo's API as the caller's own bot (FORGEJO_TOKEN): (status, JSON, headers).
    With `text=True` the body is returned decoded, not parsed: an Actions job
    log is plain text (publish_public's `ci-read`, #326)."""
    import urllib.error
    import urllib.parse
    import urllib.request

    token = os.environ.get("FORGEJO_TOKEN", "").strip()
    # http(s) only, refused in code rather than only suppressed: urllib also
    # opens `file://`, and FORGEJO_URL comes from the environment. The worst
    # case left is the caller pointing their OWN token at a host they chose.
    if not token or urllib.parse.urlsplit(FORGEJO_URL).scheme not in ("http", "https"):
        return 0, None, {}
    request = urllib.request.Request(
        f"{FORGEJO_URL}/api/v1{path}",
        data=None if data is None else json.dumps(data).encode("utf-8"),
        method=method,
        headers={"Authorization": f"token {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310  # nosemgrep
            raw = response.read()
            if text:
                return (
                    response.status,
                    raw.decode("utf-8", errors="replace"),
                    dict(response.headers),
                )
            return response.status, json.loads(raw) if raw else None, dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, None, {}
    except (OSError, ValueError):
        return 0, None, {}


def _real_fetch_archive(path: str, dest: Path) -> int:
    """A Forgejo API path (an archive) saved to `dest`, as the caller's own
    bot: the HTTP status, 0 when it could not be asked. The same refusals as
    `_real_forgejo`: http(s) only, and only with a token. The token goes in a
    header to FORGEJO_URL and nowhere else: not into `dest`, not into a
    container (#90)."""
    import urllib.error
    import urllib.parse
    import urllib.request

    token = os.environ.get("FORGEJO_TOKEN", "").strip()
    if not token or urllib.parse.urlsplit(FORGEJO_URL).scheme not in ("http", "https"):
        return 0
    request = urllib.request.Request(
        f"{FORGEJO_URL}/api/v1{path}", headers={"Authorization": f"token {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:  # nosec B310  # nosemgrep
            dest.write_bytes(response.read())
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


def userinfo_refusal(url: str) -> str | None:
    """Why `url` is refused, naming its host, if it carries credentials
    (`user:token@host`), or None. The credential itself is never in the
    message (80's ruling (b) on #124): a release step must not depend on a
    credential that isn't the operator's, and one in a URL is a credential
    nobody chose for this run."""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme and parsed.netloc and (parsed.username or parsed.password):
        return (
            f"refused: a git URL with embedded credentials, for host {parsed.hostname}. "
            "Use the repository's plain URL; your own token goes through FORGEJO_TOKEN (#124)"
        )
    return None


def _redacted(arg: str) -> str:
    """`arg` with any userinfo replaced, so a refused argv can be printed."""
    if userinfo_refusal(arg) is None:
        return arg
    from urllib.parse import urlsplit, urlunsplit

    parsed = urlsplit(arg)
    host = parsed.hostname or ""
    netloc = f"<credentials removed>@{host}" + (f":{parsed.port}" if parsed.port else "")
    return urlunsplit(parsed._replace(netloc=netloc))


def _real_run(argv: list[str]) -> subprocess.CompletedProcess:
    if _git_subcommand(argv) in _GIT_NETWORK:
        for arg in argv:
            if why := userinfo_refusal(arg):
                return subprocess.CompletedProcess([_redacted(a) for a in argv], 2, "", why)
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3600,
            env=_git_env() if _git_subcommand(argv) in _GIT_NETWORK else None,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(argv, 127, "", str(error))


def _real_status(url: str) -> int:
    import urllib.error
    import urllib.request

    # https only, refused in code rather than only suppressed: urllib also
    # opens `file://`, and every URL here is a GitHub archive this script
    # built. The suppression sits on the offending line, as release_check's
    # does, because semgrep honors `nosemgrep` only there.
    if not url.startswith("https://"):
        return 0
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310  # nosemgrep
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0
