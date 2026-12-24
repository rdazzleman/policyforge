"""The provider and content classes, the order of exposure, and reading a
host's class: the words the agreement, the classification and the decision
all speak. It reads none of them."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

# ---- provider classes, ordered by exposure --------------------------------

LOCAL = "local"
SELF_HOSTED = "self-hosted"
THIRD_PARTY = "third-party"

#: Ordered least- to most-exposed. The order is the whole comparison: a
#: ceiling permits every class at or below it, and a cascade takes the
#: maximum of its halves.
PROVIDER_CLASSES = (LOCAL, SELF_HOSTED, THIRD_PARTY)

# ---- content classes ------------------------------------------------------

PUBLIC_DOMAIN = "public-domain"
ORG_INTERNAL = "organization-internal"
LICENSED = "licensed"

CONTENT_CLASSES = (PUBLIC_DOMAIN, ORG_INTERNAL, LICENSED)


#: The page every licensed notice names (#888).
LICENSED_DOCS = "docs/licensed-frameworks.md"


def exposure(klass: str) -> int:
    """Rank a provider class. Higher means the bytes travel further."""
    try:
        return PROVIDER_CLASSES.index(klass)
    except ValueError:
        raise ValueError(
            f"Unknown provider class {klass!r}. Known: {', '.join(PROVIDER_CLASSES)}."
        ) from None


def _host_class(url: str | None) -> tuple[str, str]:
    """Classify an endpoint by its host. Returns (class, reason).

    A hostname is not proof of anything — a loopback address can be
    port-forwarded, and an internal DNS name can resolve to a CDN — so this
    is inference and is labeled as such. `llm.classification` exists for
    the operator who knows better, which is every operator with a
    non-obvious network.
    """
    if not url:
        return THIRD_PARTY, "no endpoint configured, so where it goes is unknown"
    if not isinstance(url, str):
        return THIRD_PARTY, f"could not read a host out of {url!r}"

    host = urlparse(url).hostname
    if not host:
        return THIRD_PARTY, f"could not read a host out of {url!r}"

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A name, not an address. Only the names that cannot mean anything
        # else are treated as local; a name this module cannot resolve
        # safely stays at the closed end.
        lowered = host.lower()
        if lowered == "localhost" or lowered.endswith(".localhost"):
            return LOCAL, f"{host} is this machine"
        if lowered.endswith(".local") or lowered.endswith(".internal"):
            return SELF_HOSTED, f"{host} is an internal name"
        return THIRD_PARTY, f"{host} is a public name"

    if address.is_loopback:
        return LOCAL, f"{host} is a loopback address"
    if address.is_private or address.is_link_local:
        return SELF_HOSTED, f"{host} is on a private network"
    return THIRD_PARTY, f"{host} is a routable address"


def is_loopback(url: str | None) -> bool:
    """Whether `url` names this machine, by the same reading as `local`.

    The clients use it to reach a loopback model directly, never through a
    proxy the environment names: every client PolicyForge builds otherwise
    sent a loopback call through HTTP_PROXY, the text in cleartext (#69,
    measured through each real client). What `local` promises is that
    nothing leaves the host, and a proxy is off the host."""
    return _host_class(url)[0] == LOCAL
