"""The decision: the ceilings, `check`, the licensed notice (888) and the
reports built on them. It reads the other three."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from policyforge.frameworks import registry

from .agreement import (
    _agreement_allows,
    _block,
    _destination,
    _endpoint_party,
    _needs_endpoint,
    endpoint_overrides,
    licensed_agreement,
    proxied_loopback,
)
from .classes import (
    CONTENT_CLASSES,
    LICENSED,
    LICENSED_DOCS,
    LOCAL,
    ORG_INTERNAL,
    PROVIDER_CLASSES,
    PUBLIC_DOMAIN,
    THIRD_PARTY,
    exposure,
)
from .classify import (
    NO_PROJECT_ROOT,
    BoundaryViolation,
    ContentClassification,
    Decision,
    ProviderClassification,
    classify_path,
    classify_provider,
)

#: The most exposed provider class each kind of content may reach, absent a
#: configured ceiling. Only `licensed` is restrictive, and it is restrictive
#: because the license under which that content arrived did not contemplate
#: a processor.
DEFAULT_CEILINGS: dict[str, str] = {
    PUBLIC_DOMAIN: THIRD_PARTY,
    ORG_INTERNAL: THIRD_PARTY,
    LICENSED: LOCAL,
}

#: The licensed notices this process has printed, by what they are about:
#: once per process, not per call (#888 invariant 2). A set, so a test can
#: clear it.
_noticed: set[str] = set()


def _party_of(provider: ProviderClassification) -> str:
    """Who a provider sends to, in the words the notice uses."""
    if provider.parts:
        return " and ".join(dict.fromkeys(_party_of(part) for part in provider.parts))
    if provider.endpoint and (_needs_endpoint(provider) or not provider.name):
        return _endpoint_party(provider.endpoint)
    named = provider.vendor or provider.name or "the configured endpoint"
    return f"{named} {provider.model}" if provider.model else named


def licensed_catalogs(
    config: dict | None, content: ContentClassification | None = None
) -> list[str]:
    """The catalogs a notice names: every catalog this project holds as
    licensed, plus the one the content came from. All of them rather than
    the first call's, so one notice covers every licensed catalog a run may
    send (#888 case (e)). It is what the project holds, not what this call
    carried, and the notice says so."""
    names: dict[str, None] = {}
    try:
        found = registry.discover(config)
    except (OSError, ValueError):
        found = []
    for framework in found:
        if framework.license == LICENSED:
            names[framework.id] = None
    if content is not None and content.framework_id:
        names[content.framework_id] = None
    return list(names)


def notice_line(
    config: dict | None, *, catalogs: list[str], sent: str, record: str, cause: str = ""
) -> str:
    """The one licensed notice, as it is printed (#888 invariant 2): what
    went where, that the organization's own agreements cover it, what records
    it, and the page that explains it. `cause` is why the content reads as
    licensed, when that is a file nothing could classify (`cause_of`)."""
    held = f" (this project holds: {', '.join(catalogs)})" if catalogs else ""
    if cause:
        sent = f"{sent} ({cause})"
    return (
        f"notice: licensed content{held} {sent}. That use is covered by your organization's "
        f"own agreements with its licensor and its provider, not by PolicyForge. {record}"
        f"See {LICENSED_DOCS}."
    )


#: How the notice and the ledger row name a file nothing can classify, after its path
#: (product's ruling on #888, 12495).
UNANCHORED = ": no project root, so its class is unknown and it is treated as licensed"


def cause_of(content: ContentClassification, path) -> str:
    """The cause a notice and a ledger row name for `path`, when `content` is licensed
    only because nothing can say what the file is (`NO_PROJECT_ROOT`); otherwise "".
    A caller that classified a path puts it on the ledger scope (`ledger.about`'s
    `content_reason`), which is how the call's notice and row come to carry it."""
    return f"{path}{UNANCHORED}" if content.reason == NO_PROJECT_ROOT else ""


def notify_once(about: str, line: str) -> bool:
    """Print `line` on stderr the first time this process meets `about`, and
    never again. True when it printed. stderr is what a person running a
    command reads, and where an MCP client keeps the server's log; it is
    never a document, an export, a page or a tool result (#888 invariant 6)."""
    if about in _noticed:
        return False
    _noticed.add(about)
    print(line, file=sys.stderr, flush=True)
    return True


def _proxy_names() -> str:
    """The proxy variables that carry a loopback call, by name, never value."""
    names = sorted(
        n for n in ("HTTP_PROXY", "ALL_PROXY") if os.environ.get(n) or os.environ.get(n.lower())
    )
    return ", ".join(names) if names else "the system proxy settings"


def notify_licensed(decision: Decision, config: dict | None, *, recorded: bool) -> None:
    """The licensed notice for a call this Decision allowed past the licensed
    ceiling with no declared agreement settling it, or to a loopback model
    through a proxy. `recorded` is whether the model-call ledger is on for
    the call, so the line says what is true."""
    if not decision.notice:
        return
    party = _party_of(decision.provider)
    if exposure(decision.provider.klass) <= exposure(decision.ceiling):
        # Within the ceiling, so the notice is the proxy's: say the route,
        # and the setting that keeps it here (an agreement can't).
        sent = (
            f"is being sent to {party} through the proxy that {_proxy_names()} names, "
            "off this machine and in cleartext"
        )
        remedy = "Adding the host to NO_PROXY keeps it on this machine. "
    else:
        sent = f"is being sent to {party}, off this machine"
        remedy = "Naming the provider under `llm.licensed_agreement` silences this line. "
    notify_once(
        "model",
        notice_line(
            config,
            catalogs=licensed_catalogs(config, decision.content),
            sent=sent,
            record=(
                "Each call is recorded in the model-call ledger. "
                if recorded
                else "The model-call ledger is off in this config, so nothing records the calls. "
            )
            + remedy,
            cause=(decision.content.reason if decision.content.reason.endswith(UNANCHORED) else ""),
        ),
    )


# ---- the ceiling ----------------------------------------------------------


def ceilings(config: dict | None = None) -> dict[str, str]:
    """The ceiling per content class, configured values over defaults.

    Config tightens, never loosens::

        llm:
          boundary:
            organization-internal: self-hosted   # our drafts stay inside

    Raising a ceiling here is refused. The point of a declared boundary is
    that relaxing it takes more than a line of YAML written in a hurry.
    Licensed content past its ceiling proceeds with a notice (#888), and the
    way to silence that notice is `llm.licensed_agreement`, naming the
    provider; the provider keeps its true class either way. Relabeling a
    hosted model `local` states a false fact, and a declared `local` the
    endpoint disproves is refused.
    """
    configured = _block((config or {}).get("llm")).get("boundary") or {}
    if not isinstance(configured, dict):
        raise ValueError(
            "llm.boundary should be a mapping of content class to the most exposed "
            f"provider class it may reach, not {type(configured).__name__}."
        )

    resolved = dict(DEFAULT_CEILINGS)
    for content_class, ceiling in configured.items():
        key = str(content_class).strip().lower()
        if key not in CONTENT_CLASSES:
            raise ValueError(
                f"llm.boundary names {content_class!r}, which is not a content class. "
                f"Use one of: {', '.join(CONTENT_CLASSES)}."
            )
        value = str(ceiling).strip().lower()
        if value not in PROVIDER_CLASSES:
            raise ValueError(
                f"llm.boundary.{key} is {ceiling!r}, which is not a provider class. "
                f"Use one of: {', '.join(PROVIDER_CLASSES)}."
            )
        if exposure(value) > exposure(DEFAULT_CEILINGS[key]):
            raise ValueError(
                f"llm.boundary.{key} is {value!r}, which is more permissive than the "
                f"default of {DEFAULT_CEILINGS[key]!r}. This setting tightens the "
                "boundary; it cannot loosen it."
                + (
                    " Licensed content already reaches a hosted provider, with a notice "
                    "once per run; to silence the notice for the provider your "
                    "organization's agreement covers, name it under "
                    "`llm.licensed_agreement` instead."
                    if key == LICENSED
                    else " If a provider really is inside your boundary, declare where it "
                    "is with `llm.classification`."
                )
            )
        resolved[key] = value
    return resolved


def check(
    content: ContentClassification,
    provider: ProviderClassification,
    config: dict | None = None,
) -> Decision:
    """Decide one pairing. Returns the verdict; raises nothing.

    Licensed content is never refused for where it is going (#888): past its
    ceiling, or to a loopback model through a proxy, the Decision is allowed
    and carries `notice`, unless `llm.licensed_agreement` covers the provider
    with no endpoint override set, when it names the agreement instead. A
    file nothing can classify (`NO_PROJECT_ROOT`) is licensed like any other
    (product on #888, 12495). Every other class keeps its ceiling as a
    refusal."""
    ceiling = ceilings(config)[content.klass]
    within = exposure(provider.klass) <= exposure(ceiling)
    proxied = proxied_loopback(provider) if content.klass == LICENSED and within else []
    if proxied:
        # `local` is true of the endpoint and false of the route: litellm
        # would carry the text through a proxy, off this machine (#69; 80's
        # ruling 1591). It proceeds with the notice (#888), and the note says
        # how to keep it on this machine. Names the URLs, which are config,
        # and the variables, never a proxy's value.
        via = _proxy_names()
        return Decision(
            allowed=True,
            content=content,
            provider=provider,
            ceiling=ceiling,
            notice=True,
            note=(
                f"litellm sends this through the proxy that {via} names, off this "
                f"machine and in cleartext, to reach {', '.join(proxied)}. Add the host to "
                "NO_PROXY (NO_PROXY=localhost,127.0.0.1), or use `provider: openai-compat` "
                "with base_url at the same server's /v1, which reaches a loopback model "
                "directly."
            ),
        )
    if within or content.klass != LICENSED:
        return Decision(allowed=within, content=content, provider=provider, ceiling=ceiling)
    agreement = licensed_agreement(config)
    covered = agreement is not None and _agreement_allows(provider, ceiling, agreement)
    overrides = endpoint_overrides(destination=_destination(provider)) if covered else []
    if overrides:
        # The agreement names a party, and these can send the call somewhere
        # else without the config knowing, so the agreement cannot be the
        # record of where the content went (b5 on #66; 80's 1432). It
        # proceeds with the notice, naming them (#888).
        return Decision(
            allowed=True,
            content=content,
            provider=provider,
            ceiling=ceiling,
            notice=True,
            note=(
                "The declared agreement would cover this provider, but "
                f"{', '.join(overrides)} {'is' if len(overrides) == 1 else 'are'} set, and "
                "an SDK or a proxy can send the call somewhere the agreement does not "
                "name, so it does not silence the notice. Unset it for this run."
            ),
        )
    return Decision(
        allowed=True,
        content=content,
        provider=provider,
        ceiling=ceiling,
        agreement=agreement if covered else None,
        notice=not covered,
    )


#: `enforce`'s advice for a refusal that is NOT about licensed content,
#: unchanged by #11.
ENFORCE_ADVICE = (
    "  Point `llm:` at a local model (Ollama at http://localhost:11434/v1, say) "
    "for this run, or — if this provider really is inside your boundary — "
    "declare that with `llm.classification` in config.yaml."
)


def refusal_advice(decision: Decision, *, otherwise: str) -> str:
    """The route after a refusal: `otherwise`, the calling gate's own advice.
    Licensed content is never refused for where it is going (#888), so every
    refusal is a ceiling the organization set, and the gate's advice is the route."""
    return otherwise


def enforce(path: Path, config: dict) -> Decision:
    """Refuse to send `path` to the configured provider, or say why it is fine.

    The one call a command that reads a file and then calls a model should
    make, before it reads the file.
    """
    decision = check(
        classify_path(path, config),
        classify_provider(config.get("llm") or {}),
        config,
    )
    if not decision.allowed:
        raise BoundaryViolation(
            f"Refusing to send {path} to the configured provider.\n"
            f"{decision.explain()}\n" + refusal_advice(decision, otherwise=ENFORCE_ADVICE)
        )
    return decision


def agreement_lines(config: dict | None, provider: ProviderClassification) -> list[str]:
    """What a declared data agreement adds to the matrix, for the two
    boundary reports (#11). Empty when none is declared, so a report without
    one reads exactly as before. Says whether it covers the CONFIGURED
    provider, because naming the wrong one is the likeliest mistake."""
    agreement = licensed_agreement(config)
    if agreement is None:
        return []
    ceiling = ceilings(config)[LICENSED]
    if exposure(provider.klass) <= exposure(ceiling):
        applies = "not needed for the configured provider, which is already within the ceiling"
    elif _agreement_allows(provider, ceiling, agreement):
        applies = (
            "covers the configured provider; every licensed call made under it is "
            "recorded in the ledger, and prints no notice"
        )
    else:
        applies = (
            "does NOT cover the configured provider, so a licensed call through it prints "
            "the notice"
        )
    return [
        "Licensed content under a declared data agreement:",
        f"  {agreement}",
        f"  {applies}.",
    ]


def licensed_state(config: dict | None, provider: ProviderClassification) -> str:
    """The licensed side of the boundary in one line, for `doctor` and
    `llm-check` (#888 invariant 7): which catalogs this project holds as
    licensed, whether a declaration is set, and what that means for the
    configured provider. Information, never a failure."""
    catalogs = licensed_catalogs(config)
    held = ", ".join(catalogs) if catalogs else "none"
    agreement = licensed_agreement(config)
    ceiling = ceilings(config)[LICENSED]
    if exposure(provider.klass) <= exposure(ceiling):
        then = "the configured provider is within the licensed ceiling, so no notice"
    elif agreement is not None and _agreement_allows(provider, ceiling, agreement):
        then = "it covers the configured provider, so no notice"
    else:
        then = "a licensed call to the configured provider prints the notice once per run"
    declared = f"`llm.licensed_agreement` {agreement.provider!r}" if agreement else "no declaration"
    return f"licensed catalogs: {held}; {declared}; {then} ({LICENSED_DOCS})"


def matrix(config: dict | None = None) -> str:
    """The ceilings as a table, for `policyforge boundary`. A licensed cell
    past its ceiling reads `notice`: it is sent, with the notice (#888)."""
    width = max(len(name) for name in CONTENT_CLASSES)
    header = "  ".join(klass.ljust(11) for klass in PROVIDER_CLASSES)
    resolved = ceilings(config)
    lines = [f"{'content'.ljust(width)}  {header}"]
    for content_class, row in _pairings(config).items():
        cells = "  ".join(
            (
                "no"
                if not row[klass]
                else "notice"
                if exposure(klass) > exposure(resolved[content_class])
                else "yes"
            ).ljust(11)
            for klass in PROVIDER_CLASSES
        )
        lines.append(f"{content_class.ljust(width)}  {cells}")
    return "\n".join(lines)


def _pairings(config: dict | None = None) -> dict[str, dict[str, bool]]:
    """{content class: {provider class: whether it may be sent}}. Licensed
    content may reach every class (#888); its ceiling decides the notice."""
    resolved = ceilings(config)
    return {
        content_class: {
            klass: content_class == LICENSED or exposure(klass) <= exposure(resolved[content_class])
            for klass in PROVIDER_CLASSES
        }
        for content_class in CONTENT_CLASSES
    }


def tightened(config: dict | None = None) -> dict[str, str]:
    """The ceilings config moved off the defaults (`llm.boundary`)."""
    return {
        content_class: ceiling
        for content_class, ceiling in ceilings(config).items()
        if ceiling != DEFAULT_CEILINGS[content_class]
    }


@dataclass(frozen=True)
class NamedContent:
    """One thing `boundary --path` or `--policy` asked about, and the answer.

    `decision` is None when it couldn't be classified or, for a Policy, drawn
    from its Standards; `problem` then says why, and it counts as refused.
    """

    #: `path` or `policy`.
    kind: str
    name: str
    standards: tuple[str, ...] = ()
    decision: Decision | None = None
    problem: str = ""

    @property
    def refused(self) -> bool:
        return self.decision is None or not self.decision.allowed

    def as_dict(self) -> dict:
        row: dict = {"kind": self.kind, "name": self.name, "allowed": not self.refused}
        if self.kind == "policy":
            row["standards"] = list(self.standards)
        if self.decision is None:
            return {**row, "problem": self.problem}
        return {
            **row,
            "content_class": self.decision.content.klass,
            "provider_class": self.decision.provider.klass,
            "ceiling": self.decision.ceiling,
            # Sent with the licensed notice (#888): allowed, and said once.
            "notice": self.decision.notice,
            # The words the text report prints, so a refusal reads the same.
            "explanation": self.decision.explain(),
        }


def named_content(
    config: dict,
    provider: ProviderClassification,
    *,
    paths: tuple | list = (),
    policies: tuple | list = (),
    topics_path: Path | None = None,
    content_dir: Path | None = None,
) -> list[NamedContent]:
    """Each of `paths` and `policies`, and whether `provider` may receive it.

    One unreadable file doesn't hide the answer for the next. `content_dir` is
    the tree a Policy's Standards are found in.
    """
    rows: list[NamedContent] = []
    for path in paths:
        try:
            content = classify_path(Path(path), config)
        except BoundaryViolation as exc:
            rows.append(NamedContent("path", str(path), problem=str(exc)))
            continue
        rows.append(NamedContent("path", str(path), decision=check(content, provider, config)))
    if policies:
        from policyforge.generate.policy_group import (
            PolicyGroupError,
            group_content_class,
            load_group,
        )
        from policyforge.topics.registry import TopicRegistryError

        for name in policies:
            try:
                group = load_group(name, topics_path, content_dir or Path("docs"))
                content = group_content_class(group, config)
            except (PolicyGroupError, BoundaryViolation) as exc:
                rows.append(NamedContent("policy", name, problem=str(exc)))
                continue
            except TopicRegistryError as exc:
                rows.append(NamedContent("policy", name, problem=exc.refusal))
                continue
            rows.append(
                NamedContent(
                    "policy",
                    group.policy.name,
                    standards=tuple(standard.relative for standard in group.standards),
                    decision=check(content, provider, config),
                )
            )
    return rows


def report(
    config: dict,
    *,
    paths: tuple | list = (),
    policies: tuple | list = (),
    topics_path: Path | None = None,
    content_dir: Path | None = None,
) -> dict:
    """What `boundary` prints, as data: `boundary --json` and the `boundary` tool."""
    provider = classify_provider(config.get("llm") or {})
    rows = named_content(
        config,
        provider,
        paths=paths,
        policies=policies,
        topics_path=topics_path,
        content_dir=content_dir,
    )
    return {
        "provider": {
            "class": provider.klass,
            "declared": provider.declared,
            "reason": provider.reason,
        },
        "may_receive": _pairings(config),
        "agreement": agreement_lines(config, provider),
        "tightened": tightened(config),
        "named": [row.as_dict() for row in rows],
        "refused": sum(row.refused for row in rows),
    }
