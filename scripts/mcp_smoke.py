#!/usr/bin/env python3
"""Start an MCP server command and hold a real conversation with it.

    python scripts/mcp_smoke.py -- docker run -i --rm policyforge:local mcp
    python scripts/mcp_smoke.py -- policyforge mcp
    python scripts/mcp_smoke.py --image HEAD

Sends `initialize`, `tools/list` and `tools/call topics` over stdio as raw
JSON-RPC, and exits non-zero unless each gets a well-formed answer and the tools
listed are the ones the tree declares (`policyforge.mcp.server.TOOLS`: this
checkout's, or with `--image` the commit's). Raw JSON-RPC rather than the SDK's
client, so the check does not depend on the same library whose breakage it
exists to catch.

`tests/test_mcp_server.py::test_the_server_answers_a_client_over_stdio` does
the same for the server in the test environment. This is for a server
somewhere else, most often the container image, where no test suite runs.

`--image <commit>` is the cut's check of the runtime image, and
`scripts/release`'s `head-image` step calls it: build the image once from
that commit's tree with private files planted in the context, search the
built image for what was planted, and run the conversation above against the
server inside it. Needs Docker, so it can't run on the lab runner.
"""

from __future__ import annotations

import contextlib
import io
import json
import queue
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

IMAGE_TAG = "policyforge:image-check"

#: Files that must never reach the runtime image, planted in the build context
#: to prove it. Paths relative to the repository root.
PRIVATE_DECOYS = [
    "local_content/hitrust/CSFLibraryReport.csv",
    ".env",
    "config/config.yaml",
    "config/topics.yaml",
    "data/frameworks/hitrust-csf/controls.json",
    "data/frameworks/govramp/controls.json",
    "data/frameworks/soc2-tsc/controls.json",
    "data/frameworks/hitrust-ai/controls.json",
    "output/drafts/access-control-policy.md",
]

#: Planted too, under a path the image copies. The search must find this one
#: and nothing else: finding nothing would also read as no leak, if the search
#: had looked nowhere.
PLANTED_CONTROL = "src/policyforge/planted_control.txt"

#: What every planted file holds, and what the search looks for, so a planted
#: file is found wherever a Dockerfile copies it to.
PLANTED_TEXT = "PLANTED BY THE IMAGE CHECK"

#: What `docker info` may take, and every other docker command. A build on a
#: cold cache takes minutes.
DOCKER_INFO_LIMIT = 60
DOCKER_LIMIT = 1800

#: Prints the names of the tools the tree on argv[1] declares.
_READ_TOOLS = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); "
    "from policyforge.mcp.server import TOOLS; "
    "print(json.dumps([tool.name for tool in TOOLS]))"
)


class SmokeFailure(Exception):
    pass


def expected_tools(src: Path) -> set[str]:
    """The tools `src` declares in `policyforge.mcp.server.TOOLS`: the other side
    of `tools/list`, so no list is kept here to go stale. In a child process, so
    it is `src`'s copy that is read and not the `policyforge` this one imports."""
    if not (src / "policyforge" / "mcp" / "server.py").is_file():
        raise SmokeFailure(f"{src} holds no policyforge/mcp/server.py to read the tools from")
    done = subprocess.run(
        [sys.executable, "-c", _READ_TOOLS, str(src)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        raise SmokeFailure(f"could not read the tools {src} declares:\n{done.stderr}")
    return set(json.loads(done.stdout))


def handshake(command: list[str], expected: set[str], *, timeout: float = 120) -> list[str]:
    """Run the conversation. Returns the tool names; raises SmokeFailure, on any
    difference from `expected` in either direction too."""
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: queue.Queue = queue.Queue()
    stderr: list[str] = []

    def pump_stdout() -> None:
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def pump_stderr() -> None:
        stderr.extend(proc.stderr)

    threading.Thread(target=pump_stdout, daemon=True).start()
    threading.Thread(target=pump_stderr, daemon=True).start()

    def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def reply(want_id: int) -> dict:
        while True:
            try:
                line = lines.get(timeout=timeout)
            except queue.Empty:
                raise SmokeFailure(f"no reply to request {want_id} within {timeout}s") from None
            if line is None:
                proc.wait(timeout=10)
                raise SmokeFailure(
                    f"server exited ({proc.returncode}) before replying to {want_id}:\n"
                    + "".join(stderr)
                )
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                raise SmokeFailure(f"non-JSON on the protocol channel: {line!r}") from None
            if message.get("id") == want_id:
                if "error" in message:
                    raise SmokeFailure(f"request {want_id} returned an error: {message['error']}")
                return message["result"]

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "mcp_smoke", "version": "0"},
                },
            }
        )
        server = reply(1)["serverInfo"]
        if server.get("name") != "policyforge":
            raise SmokeFailure(f"unexpected server: {server}")

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in reply(2)["tools"]]
        missing, undeclared = sorted(expected - set(names)), sorted(set(names) - expected)
        if missing or undeclared:
            raise SmokeFailure(
                f"tools/list differs from the tree's TOOLS: missing {missing}, "
                f"not declared {undeclared}"
            )

        send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "topics", "arguments": {}},
            }
        )
        result = reply(3)
        if result.get("isError") or not result.get("content", [{}])[0].get("text", "").strip():
            raise SmokeFailure(f"tools/call topics did not answer: {result}")
        return names
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def build_context(work: Path, root: Path, commit: str) -> Path:
    """The Docker build context: `commit`'s tree with its stored line endings,
    plus the planted files the search looks for.

    `core.autocrlf=false` (#171, the same class as #158): `git archive` applies
    the checkout's `core.autocrlf`, which is `true` system-wide on this
    machine, and that wrote CRLF into 490 of 680 files of the context. The
    image would then be built from bytes that aren't the tree's.

    And `core.eol=lf` (b5 on #206): autocrlf off stops git guessing, but a path
    `.gitattributes` marks `text` (or `text=auto`) is still converted to
    `core.eol`, which is native: CRLF on Windows. Today only `*.md` is marked
    (and pinned `eol=lf`), so the first setting alone was enough, but only
    while `.gitattributes` says so. Both together keep the stored line
    endings; a path marked `eol=crlf` is still converted, by its own explicit
    choice. **Line endings only** (9b on #206): `ident`,
    `working-tree-encoding`, `filter` and `export-subst` also change archived
    bytes, and none is set in this tree's `.gitattributes` today."""
    context = work / "context"
    context.mkdir()
    archive = subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "archive",
            "--format=tar",
            commit,
        ],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(context, filter="data")
    for planted in (*PRIVATE_DECOYS, PLANTED_CONTROL):
        path = context / planted
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{PLANTED_TEXT}\n", encoding="utf-8")
    return context


def _docker(*args: str) -> subprocess.CompletedProcess:
    """One docker command. Past its limit it reads as exit 124, the way `pfq`
    reports a job past its own, so each caller's failing path names it."""
    limit = DOCKER_INFO_LIMIT if args[0] == "info" else DOCKER_LIMIT
    try:
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args, 124, "", f"docker {args[0]} did not finish within {limit}s"
        )


def _tail(done: subprocess.CompletedProcess) -> list[str]:
    return ((done.stdout or "") + (done.stderr or "")).strip().splitlines()[-12:]


def check_image(root: Path, commit: str) -> tuple[str, list[str]]:
    """("passed", "FAILED" or "did-not-run", the lines to show) for the runtime
    image built from `commit`.

    The search reads every regular file in the container as root, under a
    volume the image declares too, and leaves out only /proc and /sys, which
    are the kernel's and not the image's. It goes by the planted text, so it
    finds a planted file wherever a COPY put it, under any name, but not one
    compressed into an archive. **It sees what the image holds, not what the
    build context held:** the image copies only what the Dockerfile names, so a
    `.dockerignore` that lets in `.env` shows up only once a COPY carries it.
    `tests/test_container.py` holds the `.dockerignore` rules themselves.

    No network for either run: the server must answer without one, and no
    host variable reaches the container."""
    if shutil.which("docker") is None:
        return "did-not-run", ["docker is not on PATH"]
    if _docker("info").returncode != 0:
        return "did-not-run", ["docker is installed but the engine did not answer"]
    with tempfile.TemporaryDirectory(prefix="image-check-") as tmp:
        try:
            context = build_context(Path(tmp), root, commit)
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.decode("utf-8", "replace").strip()
            return "FAILED", [f"git archive {commit} exited {exc.returncode}: {stderr}"]
        try:
            expected = expected_tools(context / "src")
        except SmokeFailure as exc:
            return "FAILED", [str(exc)]
        built = _docker("build", "-t", IMAGE_TAG, str(context))
    if built.returncode != 0:
        return "FAILED", [f"docker build exited {built.returncode}", *_tail(built)]
    lines = [f"the image builds from {commit}"]

    search = (
        "find / -path /proc -prune -o -path /sys -prune -o "
        f"-type f -exec grep -lF '{PLANTED_TEXT}' {{}} +"
    )
    found = _docker(
        "run", "--rm", "--network", "none", "--user", "0", "--entrypoint", "sh", IMAGE_TAG, "-c",
        search,
    )  # fmt: skip
    hits = set(found.stdout.splitlines())
    control = f"/app/{PLANTED_CONTROL}"
    if control not in hits:
        return "FAILED", [
            *lines,
            f"the search did not find its control {control}, so it proves nothing "
            f"(exit {found.returncode})",
            *_tail(found),
        ]
    leaked = sorted(hits - {control})
    if leaked:
        return "FAILED", [*lines, *(f"a planted file reached the image: {p}" for p in leaked)]
    lines.append(f"no planted file reached the image ({len(PRIVATE_DECOYS)} planted)")

    try:
        names = handshake(
            ["docker", "run", "-i", "--rm", "--network", "none", IMAGE_TAG, "mcp"], expected
        )
    except SmokeFailure as exc:
        return "FAILED", [*lines, f"the server in the image did not answer: {exc}"]
    lines.append(
        f"the server in the image answered: initialize, tools/list ({len(names)} tools), "
        "tools/call topics"
    )
    return "passed", lines


def main(argv: list[str]) -> int:
    if argv[:1] == ["--image"]:
        if len(argv) != 2:
            print(__doc__)
            return 2
        result, lines = check_image(REPO_ROOT, argv[1])
        print("\n".join(lines))
        print(f"runtime image at {argv[1]}: {result}")
        return {"passed": 0, "FAILED": 1}.get(result, 2)
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    if not argv:
        print(__doc__)
        return 2
    try:
        names = handshake(argv, expected_tools(REPO_ROOT / "src"))
    except SmokeFailure as exc:
        print(f"MCP smoke FAILED: {exc}")
        return 1
    print(f"MCP smoke passed: initialize, tools/list ({len(names)} tools), tools/call topics")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
