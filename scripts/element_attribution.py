"""Measure whether the text each element tag cites states the element (1010).

    python scripts/element_attribution.py                 judge, print the figures
    python scripts/element_attribution.py --json          the same, as JSON
    python scripts/element_attribution.py --sheet         no judge: the tags, by
                                                          label and line, for a
                                                          hand reading
    python scripts/element_attribution.py --hand FILE     judge, then compare with
                                                          a hand reading

Run from the project's root, as `check` is, and through pfq. It reads what
`check` reads: the content tree (`--content-dir`, else `zardoz.content_dir`,
else `docs/`), the accepted breakdowns under `config/elements/`, and, for the
elements the document tags nowhere, the synthesis (`--synthesis-dir`) when there is one.
`policyforge.content.attribution` holds the measure and says what each
figure counts.

**Never run by `check` or by a Save** (1010): `check` gains no model call. A
verdict is an opinion, and the exit code says only whether every tag was
judged: 0 when each was, 1 when one wasn't, 2 when the run is refused (no
breakdown, no Standard or Procedure in the tree, or a judge it will not
build, or a hand reading that names none of the tree's tags, refused
before any judge is built). A tree whose documents carry no element tag
judges nothing and exits 0; when the hand reading shares some keys with
the tree, the rest are counted `hand only` and do not change the exit code.

**The judge is `entail:` from the config, and only one on this machine.** It
is sent each tag's premise (its item up to the tag) and the element's text,
which for a licensed catalog is licensed-derived. So the script first holds
every socket to `localhost` and the loopback range, checks the guard is
installed, proves it by its own refusal of a made-up host, and refuses a
judge the boundary does not class `local` (`classify_provider`), one the
boundary raises on, and one named by a host the guard won't reach. A paid or
hosted judge is the user's decision on an estimate; this script runs none.

**What it prints:** paths, line numbers, element labels, verdicts and
counts. Never a line's text, an element's text or the judge's reason.

A hand reading (`--hand`) is JSON or YAML, `{"<path>:<line> <label>":
"states" | "not stated"}`, the keys `--sheet` writes. The comparison counts
the tags both sides decided and lists each disagreement by key.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

HAND_VERDICTS = ("states", "not stated")


def on_loopback(host) -> bool:
    """`localhost`, or an address in the loopback range (`127.0.0.0/8`,
    `::1`): what the boundary classes `local` by address."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


class GuardRefused(OSError):
    """The guard's own refusal. Its proof accepts this class and nothing else:
    a resolver that can't find a made-up host raises `socket.gaierror`, also
    an `OSError`, so any `OSError` would prove nothing."""


def _host_argument(*args):
    return args[0] if args else None


def _address_host(_socket, address, *_rest):
    return address[0] if isinstance(address, tuple) else "localhost"


def on_loopback_only(real, host_of=_host_argument):
    """`real`, refusing with `GuardRefused` any host off loopback."""

    def guarded(*args, **kwargs):
        if not on_loopback(host_of(*args)):
            raise GuardRefused("element_attribution.py reaches no host off this machine")
        return real(*args, **kwargs)

    guarded.guards_sockets = True
    return guarded


GUARDED = (
    (socket, "getaddrinfo", _host_argument),
    (socket, "gethostbyname", _host_argument),
    (socket, "gethostbyname_ex", _host_argument),
    (socket, "gethostbyaddr", _host_argument),
    (socket.socket, "connect", _address_host),
    (socket.socket, "connect_ex", _address_host),
)


def guard_sockets() -> None:
    """Refuse every connection and name lookup off loopback, then prove it.

    The proof is in two parts. Each function must be the guard's wrapper
    before any lookup is tried, so a guard that wasn't installed exits here
    without a query. Then a lookup of a made-up host must raise
    `GuardRefused`; any other outcome, a resolver's own error included,
    exits with nothing run."""
    for owner, name, host_of in GUARDED:
        setattr(owner, name, on_loopback_only(getattr(owner, name), host_of))
    unguarded = [
        name
        for owner, name, _ in GUARDED
        if not getattr(getattr(owner, name), "guards_sockets", False)
    ]
    if unguarded:
        raise SystemExit(
            "element_attribution.py: the socket guard is not on "
            f"{', '.join(unguarded)}; nothing ran"
        )
    try:
        socket.getaddrinfo("a-made-up-host.invalid", 443)
    except GuardRefused:
        return
    except OSError:
        pass
    raise SystemExit("element_attribution.py: the socket guard let a lookup through; nothing ran")


def _refuse(message: str) -> int:
    print(f"element_attribution.py: {message}", file=sys.stderr)
    return 2


def _hand(path: Path) -> dict[str, str] | str:
    import yaml

    try:
        read = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return f"{path} could not be read: {type(exc).__name__}"
    if not isinstance(read, dict):
        return f"{path} is not a mapping of tag to verdict"
    wrong = sorted(str(k) for k, v in read.items() if v not in HAND_VERDICTS)
    if wrong:
        return (
            f"{path}: {len(wrong)} tag(s) read neither 'states' nor 'not stated', first {wrong[0]}"
        )
    return {str(k): str(v) for k, v in read.items()}


#: Judges built through the project's factory rather than `get_entailer`'s
#: LiteLLM route: an OpenAI-compatible endpoint on this machine (Ollama's
#: `/v1`), which holds a reply to a schema where LiteLLM's map says a local
#: model can't (`openai_compat_provider.supports_schema`).
LOCAL_ENDPOINTS = ("local", "openai-compat")


def _judge(config: dict):
    """The configured judge, or the reason there is none to run.

    `entail.provider: local` (or `openai-compat`) with `entail.base_url`
    builds the judge on that endpoint; any other `entail:` block is the
    LiteLLM route `get_entailer` builds. Either way the judge is classified
    from its block before anything is built, and refused unless `local`. It is
    then refused when it cannot be held to a schema: `LLMEntailer` raises on
    every call to such a judge, so the run would judge nothing.
    """
    from policyforge.entail import get_entailer
    from policyforge.entail.llm_entailer import LLMEntailer
    from policyforge.llm.base import get_provider
    from policyforge.llm.boundary import LOCAL, classify_provider

    block = config.get("entail") or {}
    if not block.get("model"):
        return None, "no judge: set entail.provider and entail.model to a model on this machine"
    endpoint = block.get("provider") in LOCAL_ENDPOINTS
    if endpoint:
        shaped = {"provider": block["provider"], "model": block["model"]}
        keys = ("base_url", "classification", "api_key_env", "timeout")
    else:
        shaped = {"provider": "litellm", "model": block["model"]}
        keys = ("api_base", "classification")
    for key in keys:
        if block.get(key) is not None:
            shaped[key] = block[key]
    try:
        where = classify_provider(shaped, key="entail")
    except ValueError as exc:  # `ConfigError` is one
        # A block the boundary will not classify at all, such as `local`
        # declared at an address off loopback: refused as a hosted one is.
        return None, (
            f"the judge {block['model']} is refused by the boundary: {exc} This script "
            "runs a judge on this machine only (1010)"
        )
    if where.klass != LOCAL:
        return None, (
            f"the judge {block['model']} is {where.klass} ({where.reason}). This script "
            "runs a judge on this machine only; a paid or hosted judge is the user's "
            "decision on an estimate (1010)"
        )
    url = shaped.get("base_url") if endpoint else shaped.get("api_base")
    host = urlparse(url).hostname if isinstance(url, str) else None
    if host and not on_loopback(host):
        # The boundary classes a `*.localhost` name local; the guard resolves
        # no name but `localhost`, so every call would fail unreachable.
        return None, (
            f"the judge's host {host} is local to the boundary, but this script's socket "
            "guard reaches only localhost and loopback addresses, so every call would fail. "
            "Name it by 127.0.0.1 or localhost"
        )
    if endpoint:
        # The project's ledger, boundary and ceiling, as `entailment_provider`
        # carries them to a judge on the LiteLLM route.
        project = config.get("llm") or {}
        for key in ("ledger", "boundary", "licensed_agreement"):
            if project.get(key) is not None:
                shaped[key] = project[key]
        built = {"llm": shaped}
        if config.get("budget") is not None:
            built["budget"] = config["budget"]
        entailer = LLMEntailer(model=block["model"], provider=get_provider(built))
    else:
        entailer = get_entailer(config)
    provider = getattr(entailer, "_provider", None)
    if provider is not None and not provider.supports_schema():
        return None, (
            f"the judge {block['model']} cannot be held to a schema on this route, so every "
            "call would be refused. For a model served by Ollama, set entail.provider: local "
            "and entail.base_url: http://127.0.0.1:11434/v1"
        )
    return entailer, ""


def _say(measured, path: str) -> str:
    d = measured.as_dict()
    rate = "n/a" if d["misattributed_rate"] is None else f"{d['misattributed_rate']:.0%}"
    parts = [
        f"{path}: {d['element_tags']} element tag(s) on {d['tagged_lines']} line(s)",
        f"misattributed {d['misattributed_tags']} of {d['judged']} judged ({rate}), "
        f"on {d['misattributed_lines']} line(s)",
        f"stated nowhere {len(d['stated_nowhere'])}: {', '.join(d['stated_nowhere']) or '-'}",
        f"uncited {len(d['uncited'])}: {', '.join(d['uncited']) or '-'}",
    ]
    tail = [f"{name} {d[name]}" for name in ("unjudged", "unplaced", "nameless") if d[name]]
    if d["failed"]:
        tail.append("raised " + ", ".join(f"{k} {v}" for k, v in d["failed"].items()))
    if d["undecided"]:
        tail.append(f"undecided {len(d['undecided'])}: {', '.join(d['undecided'])}")
    return "; ".join(parts + tail)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--content-dir", type=Path, default=None)
    parser.add_argument("--synthesis-dir", type=Path, default=Path("output/synthesis"))
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--sheet", action="store_true", help="print the tags for a hand reading")
    parser.add_argument("--hand", type=Path, default=None, help="compare with a hand reading")
    args = parser.parse_args(argv)

    guard_sockets()

    from policyforge.cli._common import _content_dir, load_config_or_empty
    from policyforge.content.attribution import (
        Measured,
        agreement,
        expected_statements,
        judge_class,
        measure_document,
        sheet,
    )
    from policyforge.content.tags import disk_scope
    from policyforge.content.tree import load_content_tree
    from policyforge.frameworks.elements import ElementsError, configured_elements

    config = load_config_or_empty()
    try:
        in_use = configured_elements()
    except ElementsError as exc:
        return _refuse(str(exc))
    if not in_use.frameworks:
        return _refuse("no breakdown under config/elements/, so no element tag to measure")
    root = _content_dir(args.content_dir)
    documents, problems = load_content_tree(root)
    for path, reason in problems:
        print(f"element_attribution.py: {path} {reason}; not measured", file=sys.stderr)
    documents = [d for d in documents if d.tier != "policy"]
    if not documents:
        return _refuse(
            f"no Standard or Procedure under {root.as_posix()}, so nothing to measure; "
            "name the tree with --content-dir"
        )
    scope = disk_scope()
    keys = [key for doc in documents for key in sheet(doc, scope, in_use)]

    if args.sheet:
        print(json.dumps(dict.fromkeys(keys, ""), indent=2))
        return 0

    hand = None
    if args.hand is not None:
        hand = _hand(args.hand)
        if isinstance(hand, str):
            return _refuse(hand)
        if keys and hand and not set(hand) & set(keys):
            return _refuse(
                f"{args.hand.as_posix()} names none of the {len(keys)} element tag(s) under "
                f"{root.as_posix()}, so nothing could be compared; its keys are the ones "
                "--sheet writes for the same --content-dir. Nothing judged"
            )
    entailer, why = _judge(config)
    if entailer is None:
        return _refuse(why)
    print(f"{len(keys)} element tag(s) to judge, one call each.", file=sys.stderr)

    from policyforge.llm import ledger

    synthesis_dir = args.synthesis_dir if args.synthesis_dir.is_dir() else None
    run = Measured()
    each: dict[str, Measured] = {}
    for doc in documents:
        klass, reason = judge_class(doc, in_use, config)
        with ledger.about(doc.relative_path, site="entail-elements", content_class=klass) as at:
            at.content_reason = reason
            measured = measure_document(
                doc, scope, in_use, entailer, expected_statements(doc, synthesis_dir, scope)
            )
        if measured.tags or measured.uncited or measured.unplaced or measured.nameless:
            each[doc.relative_path] = measured
        run.add(measured)
    run.documents = len(documents)

    if args.json:
        report = {
            "run": run.as_dict(),
            "documents": {path: m.as_dict() for path, m in each.items()},
        }
        if hand is not None:
            report["agreement"] = agreement(run.judged, hand)
        print(json.dumps(report, indent=2))
    else:
        for path, measured in each.items():
            print(_say(measured, path))
        print(_say(run, f"the run ({run.documents} document(s))"))
        if hand is not None:
            compared = agreement(run.judged, hand)
            rate = "n/a" if compared["rate"] is None else f"{compared['rate']:.0%}"
            print(
                f"agreement with the hand reading: {compared['agreed']} of "
                f"{compared['compared']} ({rate})"
            )
            for row in compared["disagreements"]:
                print(f"  {row['tag']}: judge {row['judge']}, hand {row['hand']}")
            for name in ("judge_only", "hand_only", "unjudged"):
                if compared[name]:
                    print(f"  {name.replace('_', ' ')}: {len(compared[name])}")
    print("These are opinions; check's findings and exit code are unchanged.", file=sys.stderr)
    return 1 if run.unjudged else 0


if __name__ == "__main__":
    sys.exit(main())
