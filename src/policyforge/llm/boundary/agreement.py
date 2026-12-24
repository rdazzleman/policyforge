"""A licensed agreement and the endpoints it names: what an organization
declared its data agreement covers, read from its config. At run time it reads
only the classes; `ProviderClassification` is imported for annotations alone."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from policyforge.config import LicensedAgreementError

from .classes import exposure, is_loopback

if TYPE_CHECKING:
    from .classify import ProviderClassification


@dataclass(frozen=True)
class LicensedAgreement:
    """An organization's declaration that a NAMED hosted party is covered by
    its data agreement for licensed content (#11; the user's ruling, 80's spec
    1405). The first loosening of this module, so it is reachable only this
    way: `llm.licensed_agreement` in the organization's own config. No
    environment variable, no default, and no inference from a name.

    It binds to the PARTY the agreement is with (80's ruling 1432). For a
    named API (`anthropic`, `bedrock`, `vertex`, `gemini`) the provider name
    is the vendor. For `openai-compat`, the `local` alias and `litellm` the
    name is a protocol, so the declaration also carries `base_url` (matched to
    the configured endpoint by host and port) or, for `litellm` with no
    `api_base`, `vendor` (matched to the vendor the model names).

    The provider keeps its true class, and it never relabels it `local`
    (option (i), rejected). Since #888 it is what silences the licensed notice
    for that party, and the ledger row then names it; nothing is refused
    without it."""

    provider: str
    #: When set, only this model is covered; when empty, any model of it.
    model: str = ""
    #: Free text naming the agreement, recorded and never validated.
    reference: str = ""
    #: The endpoint the agreement covers, for the protocol providers.
    base_url: str = ""
    #: The vendor the agreement covers, for `litellm` with no `api_base`.
    vendor: str = ""

    def covers(self, provider: ProviderClassification) -> bool:
        """Exactly this party (and model, if one is named). Never a prefix,
        never a look-alike: equality, case-folded, on the provider name, and
        on the scheme, host and port, or the vendor, where the name is a
        protocol. The scheme belongs to the agreement (80's ruling 1446): plain
        http hands the text to every hop between, which is not the party."""
        if not provider.name or provider.name.casefold() != self.provider.casefold():
            return False
        if self.model and provider.model != self.model:
            return False
        if _needs_endpoint(provider):
            return (
                bool(self.base_url)
                and _scheme(self.base_url) == _scheme(provider.endpoint)
                and _host_port(self.base_url) == _host_port(provider.endpoint)
            )
        if provider.name == "litellm":
            return bool(self.vendor) and self.vendor.casefold() == provider.vendor
        return True

    def party(self) -> str:
        """Who the content goes to, as the ledger and the reports say it."""
        if self.base_url:
            return _endpoint_party(self.base_url)
        return self.vendor or self.provider

    def as_record(self) -> dict[str, str]:
        return {
            "provider": self.provider,
            "party": self.party(),
            "model": self.model,
            "reference": self.reference,
        }

    def __str__(self) -> str:
        party = f" at {self.party()}" if self.party() != self.provider else ""
        model = f" model {self.model}" if self.model else " (any model)"
        ref = f", reference {self.reference!r}" if self.reference else ""
        return f"llm.licensed_agreement: {self.provider}{party}{model}{ref}"


_AGREEMENT_KEYS = frozenset({"provider", "model", "reference", "base_url", "vendor"})

#: The protocol providers: their name says how, not who (80's ruling 1432).
PROTOCOL_PROVIDERS = frozenset({"openai-compat", "local"})

#: litellm vendors that send to this machine when no `api_base` is set AND
#: no environment variable moves them: litellm reads OLLAMA_API_BASE before
#: its localhost default (1d's 1441), so `_checked_declaration` holds the
#: claim only while `endpoint_overrides()` is empty. Any other vendor a
#: model names is a hosted service (1d on #66).
LITELLM_LOCAL_VENDORS = frozenset({"ollama", "ollama_chat"})


#: The port a scheme implies when none is written.
_DEFAULT_PORTS = {"https": 443, "http": 80}


def _scheme(url: str) -> str:
    """A URL's scheme, case-folded, by `urlsplit`; "" when unreadable."""
    try:
        return urlsplit(url).scheme.casefold()
    except ValueError:
        return ""


def _endpoint_party(url: str) -> str:
    """An endpoint as the matcher compares it: host[:port], with the scheme
    written unless it is https, so plain http stays visible in the ledger
    (1446) and a refusal never shows two sides that read the same (80's
    1469)."""
    host, port = _host_port(url)
    party = f"{host}:{port}" if port else host
    scheme = _scheme(url)
    return party if scheme == "https" else f"{scheme}://{party}"


def _host_port(url: str) -> tuple[str, int | None]:
    """(host, port) of a URL, by `urlsplit` (the reader `_host_class` uses,
    never a string search), host case-folded. The path is ignored, and the
    scheme is read only for its default port: the host is the processor. An
    unreadable URL yields ("", None), which matches nothing. A port written
    out equal to its scheme's default (443 for https, 80 for http) is the
    same endpoint as no port, so it compares as no port (80 on #66); any
    other port compares as written."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ("", None)
    if port is not None and _DEFAULT_PORTS.get(parts.scheme.casefold()) == port:
        port = None
    return (parts.hostname or "").casefold(), port


#: What `llm.licensed_agreement` takes, in the words every message uses.
_AGREEMENT_SHAPE = (
    "provider; for openai-compat, local or litellm with an api_base, its base_url; "
    "for litellm with no api_base, its vendor; optionally model and reference"
)


def _needs_endpoint(provider: ProviderClassification) -> bool:
    """Whether this provider's party is named by its endpoint."""
    return provider.name in PROTOCOL_PROVIDERS or (
        provider.name == "litellm" and bool(provider.endpoint)
    )


def _block(value: object) -> dict:
    """A config value read as a block. One that is not a mapping (`llm: 7`, `primary: x`)
    reads as empty: it names no provider. Undeclared, it classifies as exposed, and the
    factory's error says which setting it was (781). Under a cascade declared `local`
    `_local_on_hop` refuses it first (790)."""
    return value if isinstance(value, dict) else {}


def licensed_agreement(config: dict | None) -> LicensedAgreement | None:
    """The declared agreement, or None. Malformed is refused, not ignored: a
    typo that silently dropped the declaration would read as a working
    boundary, and one that silently widened it would be worse. A declaration
    for a protocol provider without the field that names its party is
    malformed (80's ruling 1432).

    Each refusal is a `LicensedAgreementError` in one line naming the field,
    what is missing and what would make it whole (951): `load_config` raises
    it before any request, and the CLI says it with exit 2."""
    llm = _block((config or {}).get("llm"))
    block = llm.get("licensed_agreement")
    if block is None:
        return None
    if not isinstance(block, dict):
        raise LicensedAgreementError(
            f"llm.licensed_agreement should be a mapping ({_AGREEMENT_SHAPE}), "
            f"not {type(block).__name__}."
        )
    unknown = sorted(str(k) for k in block if str(k) not in _AGREEMENT_KEYS)
    if unknown:
        raise LicensedAgreementError(
            f"llm.licensed_agreement has {', '.join(unknown)}, which it does not read. "
            f"It takes: {', '.join(sorted(_AGREEMENT_KEYS))}."
        )
    provider = str(block.get("provider") or "").strip()
    if not provider:
        raise LicensedAgreementError(
            "llm.licensed_agreement.provider is missing, so it names no provider: add the "
            "provider your agreement covers, as `llm.provider` spells it."
        )
    agreement = LicensedAgreement(
        provider=provider,
        model=str(block.get("model") or "").strip(),
        reference=str(block.get("reference") or "").strip(),
        base_url=str(block.get("base_url") or "").strip(),
        vendor=str(block.get("vendor") or "").strip(),
    )
    if agreement.base_url and not _host_port(agreement.base_url)[0]:
        raise LicensedAgreementError(
            f"llm.licensed_agreement.base_url is {agreement.base_url!r}, which names no host: "
            "write the whole URL of the endpoint the agreement covers, with its scheme and "
            "host, as `llm.base_url` is written."
        )
    name = provider.casefold()
    configured = str(llm.get("provider", "")).strip().casefold()
    # The provider name says how the content is sent, not who receives it, so the
    # declaration names the party the agreement is with (80's ruling 1432).
    if name in PROTOCOL_PROVIDERS and not agreement.base_url:
        raise LicensedAgreementError(
            f"llm.licensed_agreement.base_url is missing: {provider!r} names how the content "
            "is sent, not who receives it, so add base_url, the URL of the endpoint the "
            "agreement covers."
        )
    if name == "litellm" and configured == "litellm":
        if llm.get("api_base") and not agreement.base_url:
            raise LicensedAgreementError(
                "llm.licensed_agreement.base_url is missing: 'litellm' with `llm.api_base` set "
                "sends to that endpoint, so add base_url, the api_base the agreement covers."
            )
        if not llm.get("api_base") and not agreement.vendor:
            raise LicensedAgreementError(
                "llm.licensed_agreement.vendor is missing: 'litellm' with no `llm.api_base` "
                "sends to the vendor the model names, so add vendor, that vendor "
                "('openrouter' for openrouter/..., say)."
            )
    return agreement


#: Environment variables that can move a provider's endpoint without the
#: config knowing: the SDKs read them when no endpoint is passed (b5 on #66
#: measured ANTHROPIC_BASE_URL and OPENROUTER_API_BASE sending a covered call
#: to another host). A NAME rule alone is a list of spellings: b5 then sent
#: the canary through AWS_BEDROCK_RUNTIME_ENDPOINT, AZURE_OPENAI_ENDPOINT and
#: WATSONX_URL, none of which it matched, and counted 107 of 300 endpoint
#: names the three SDKs read outside it. So a variable is also refused by its
#: VALUE: any that holds an http(s) URL (`endpoint_overrides`).
_ENDPOINT_OVERRIDE = re.compile(r"(?:^|_)(?:BASE_URL|API_BASE|API_BASE_URL|ENDPOINT_URL)(?:_|$)")

#: What separates URLs in one variable's value (a proxy list, say).
_VALUE_SPLIT = re.compile(r"[\s,;]+")


def is_endpoint_name(name: str) -> bool:
    """Whether `name` has an endpoint override's shape: the name half of
    `endpoint_overrides`' rule, for `config.dotenv_names` (#623)."""
    return bool(_ENDPOINT_OVERRIDE.search(name.upper()))


def is_endpoint_variable(name: str, value: str) -> bool:
    """Both halves of `endpoint_overrides`' rule, for one pair `.env` holds:
    an endpoint's name shape, or a value holding an http(s) URL whatever the
    name. The value is parsed, never kept, printed or used."""
    return is_endpoint_name(name) or _holds_url(value)


def _holds_url(value: str) -> bool:
    """Whether any piece of `value` is an http(s) URL with a host, by
    `urlsplit`. The value is parsed, never kept, printed or used. A
    scheme-less `host:port` value is NOT read as one: no SDK b5 drove
    redirected to such a value (#66, 1495), and a variable named like an
    override is refused by its name whatever its value."""
    for piece in _VALUE_SPLIT.split(value):
        try:
            parts = urlsplit(piece.strip("\"'<>"))
            if parts.scheme.casefold() in _DEFAULT_PORTS and parts.hostname:
                return True
        except ValueError:
            continue
    return False


#: The standard proxy variables, exempt from the value rule when the
#: destination is https (80's ruling 1446). A proxy routes the connection;
#: for https the TLS session still ends at the host the agreement names, no
#: SDK reads these as a base URL, and the organizations holding agreements
#: are the ones behind corporate proxies. ONLY these names, compared
#: upper-cased. For an http destination they are NOT exempt: httpx 0.28.1
#: sends http://localhost itself through HTTP_PROXY (measured on #66), so
#: the proxy would read the text. NO_PROXY only removes proxying, so it is
#: exempt for both.
_PROXY_NAMES = frozenset({"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"})


def endpoint_overrides(*, destination: str = "https") -> list[str]:
    """The set, non-empty environment variables that could send a call
    somewhere the agreement does not name: every one whose NAME is an
    endpoint override, and every one whose VALUE holds an http(s) URL,
    whatever it is called, except the proxy names above when `destination`
    is "https" (and NO_PROXY always). A CI runner's GITHUB_SERVER_URL still
    refuses. Names only; a value never leaves this function."""
    exempt = _PROXY_NAMES if destination == "https" else frozenset({"NO_PROXY"})
    return sorted(
        name
        for name, value in os.environ.items()
        if value.strip()
        and name.upper() not in exempt
        and (_ENDPOINT_OVERRIDE.search(name.upper()) or _holds_url(value))
    )


#: Where litellm's ollama routes send their model-info calls (`/api/show`)
#: when no api_base reaches them: its default, whatever api_base says (#69,
#: measured: 4 of 5 went here).
_LITELLM_OLLAMA_DEFAULT = "http://localhost:11434"


def _proxied(url: str) -> bool:
    """Whether httpx, reading the environment as litellm's clients do, would
    send `url` through a proxy. Asked of httpx itself, not re-implemented:
    NO_PROXY's shapes, and on Windows the system proxy settings, are what
    httpx honors, so a parser of our own could only disagree with it
    (1d on #69). Anything unreadable counts as proxied.

    These are the lines `httpx.Client` runs (0.28.1: `_get_proxy_map`, the
    sorted `_mounts`, `_transport_for_url`), without building a client,
    which costs an SSL context (about 0.6 s here) per call. Building each
    `Proxy` keeps a value that would make `Client` itself fail counted as
    proxied. test_loopback_proxy checks the answer against a real request."""
    try:
        import httpx
        from httpx._utils import URLPattern, get_environment_proxies

        mounts = sorted(
            (URLPattern(key), None if value is None else httpx.Proxy(url=value))
            for key, value in get_environment_proxies().items()
        )
        target = httpx.URL(url)
        for pattern, proxy in mounts:
            if pattern.matches(target):
                return proxy is not None
        return False
    except Exception:  # noqa: BLE001 - a setting httpx cannot read counts as proxied
        return True


def proxied_loopback(provider: ProviderClassification) -> list[str]:
    """The loopback URLs a litellm provider would reach through a proxy.

    litellm builds its own httpx clients, and for a loopback api_base they
    followed HTTP_PROXY with the text in cleartext (#69, measured on the
    ollama, ollama_chat and openai routes). A client with no proxy can be
    injected for the completion, but not for litellm's own model-info calls
    (`/api/show`, through its module-level client), so the route is refused
    for licensed content instead (80's ruling 1591). Every litellm route with
    a loopback endpoint is held to it, not only the measured ones, since
    each builds the same kind of client. requests-based clients reach a
    loopback endpoint directly and never appear here."""
    if provider.parts:
        return [url for part in provider.parts for url in proxied_loopback(part)]
    if provider.name != "litellm" or not is_loopback(provider.endpoint):
        return []
    urls = [provider.endpoint]
    # The default is a second URL only when it's a different server: an
    # api_base of http://LOCALHOST:11434/ is the same one (80's 1649).
    if provider.vendor in LITELLM_LOCAL_VENDORS and _endpoint_party(
        _LITELLM_OLLAMA_DEFAULT
    ) != _endpoint_party(provider.endpoint):
        urls.append(_LITELLM_OLLAMA_DEFAULT)
    return [url for url in urls if _proxied(url)]


def _destination(provider: ProviderClassification) -> str:
    """ "https" when every half that may answer is reached over https, else
    "http". A provider with no configured endpoint is a named API or a
    litellm vendor, whose SDKs use https (1446), except the litellm vendors
    whose default is http://localhost (ollama; 1d's 1478)."""
    if provider.parts:
        schemes = {_destination(part) for part in provider.parts}
        return "https" if schemes == {"https"} else "http"
    if not provider.endpoint:
        return "http" if provider.vendor in LITELLM_LOCAL_VENDORS else "https"
    return "https" if _scheme(provider.endpoint) == "https" else "http"


def _agreement_allows(
    provider: ProviderClassification, ceiling: str, agreement: LicensedAgreement
) -> bool:
    """Whether the agreement covers everything that may answer. A cascade is
    covered only if each half is inside the ceiling or covered itself, so the
    half that answers can never be an undeclared one."""
    if provider.parts:
        return all(
            exposure(part.klass) <= exposure(ceiling) or _agreement_allows(part, ceiling, agreement)
            for part in provider.parts
        )
    return agreement.covers(provider)
