"""The command line (issue 734)."""

from __future__ import annotations

import argparse
import sys

from . import client, daemon
from .policy import PRIORITIES
from .store import Store


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pfq", description="The machine's queue for heavy work.")
    commands = parser.add_subparsers(dest="action", required=True)

    run = commands.add_parser("run", help="queue a command, wait, run it: pfq run ... -- <command>")
    run.add_argument("--owner", required=True, help="who asks: a session name")
    run.add_argument("--label", required=True, help="what it is, say 734-arm")
    run.add_argument("--class", dest="job_class", default="cpu", help="cpu, gpu, spend or merge")
    run.add_argument("--cores", type=int, help="its weight; a pytest job's is worked out as well")
    run.add_argument("--priority", default="normal", choices=PRIORITIES)
    run.add_argument("--key", default="", help="class spend: the provider key")
    run.add_argument("--max-cost", help="class spend: added to the command when it has none")
    run.add_argument("--limit", help="kill the job past this long and exit 124: 90s, 45m, 3h")
    run.add_argument(
        "--detach",
        action="store_true",
        help="a job whose caller has already exited is refused unless --detach --limit is "
        "given; a detached job is unwatched and ends at its limit",
    )

    status = commands.add_parser("status", help="what runs and what waits")
    status.add_argument("--one-line", action="store_true", help="the check-in's line")

    withdraw = commands.add_parser("withdraw", help="take a waiting job out")
    withdraw.add_argument("owner")
    withdraw.add_argument("label")

    log = commands.add_parser("log", help="finished jobs")
    log.add_argument("--since", default="24h", help="how far back (default 24h)")

    low = commands.add_parser("lowcpu", help="lower the budgets in pfq.yaml, or restore them")
    low.add_argument("state", choices=("on", "off"))

    commands.add_parser("reload", help="have everyone read pfq.yaml again")

    serve = commands.add_parser("daemon", help="run the daemon; clients start it on first use")
    serve.add_argument("--stop", action="store_true", help="ask the running one to leave")
    return parser


def main(argv: list[str] | None = None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    # `--` is cut here rather than by argparse, which would read a `--help` in the command.
    command: list[str] = []
    if words and words[0] == "run" and "--" in words:
        at = words.index("--")
        words, command = words[:at], words[at + 1 :]
    args = _parser().parse_args(words)
    try:
        if args.action == "run":
            if not command:
                raise client.Refused("nothing to run: pfq run ... -- <command>")
            return client.run(
                client.RunRequest(
                    owner=args.owner,
                    label=args.label,
                    command=command,
                    job_class=args.job_class,
                    cores=args.cores,
                    priority=args.priority,
                    key=args.key,
                    max_cost=args.max_cost,
                    limit=None if args.limit is None else client.seconds_of(args.limit),
                    detach=args.detach,
                )
            )
        if args.action == "status":
            return client.status(one=args.one_line)
        if args.action == "withdraw":
            return client.withdraw(args.owner, args.label)
        if args.action == "log":
            return client.log(args.since)
        if args.action == "lowcpu":
            return client.lowcpu(args.state == "on")
        if args.action == "reload":
            return client.reload_rules()
        store = Store()
        if args.stop:
            store.set_meta("stop", "1")
            return 0
        return daemon.serve(store, client.LiveRules(store))
    except client.Refused as err:
        print(f"pfq: {err}", file=sys.stderr)
        return client.EXIT_REFUSED


def entry() -> None:
    """The zipapp's way in: it ignores what its entry point returns."""
    sys.exit(main())
