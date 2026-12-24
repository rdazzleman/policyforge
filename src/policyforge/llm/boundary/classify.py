"""Classifying providers, endpoints and content: where a configured block
sends its bytes, and what class a file's content is. It reads the classes and
the agreement; a refused cascade's message asks `decide.check`, imported where
it is called."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from policyforge.config import ConfigError
from policyforge.frameworks import registry

from ..refusal import format_refusal
from .agreement import (
    _PROXY_NAMES,
    LITELLM_LOCAL_VENDORS,
    LicensedAgreement,
    _block,
    endpoint_overrides,
    licensed_agreement,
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
    _host_class,
    exposure,
)


class BoundaryViolation(Exception):
    """Raised when a call would send content past its ceiling.

    An exception rather than a warning: the whole difference between this
    module and the paragraph it replaces is that this one stops.
    """


@dataclass(frozen=True)
class ProviderClassification:
    """Where a configured provider sends its bytes, and how that was decided."""

    klass: str
    reason: str
    #: True when config said so outright rather than this module inferring
    #: it from a URL. A declaration is the operator's statement about their
    #: own network and outranks any guess made here, except that `local` is
    #: checked: it means this machine, and a declaration the endpoint shows
    #: to be false is refused (80's ruling on #11).
    declared: bool = False
    #: The provider as the config names it (`llm.provider`), and its model:
    #: what a licensed-content agreement is matched against (#11). Empty for
    #: the embed and rerank channels, which the agreement does not cover.
    name: str = ""
    model: str = ""
    #: The endpoint config names (`base_url`/`api_base`), and, for litellm, the
    #: vendor its model names (the part before the first `/`, litellm's own
    #: convention): who a protocol provider's content goes to (80's 1432).
    endpoint: str = ""
    vendor: str = ""
    #: A cascade's halves, each classified, so an agreement can be checked
    #: against every model that may answer, not just the most exposed one.
    parts: tuple[ProviderClassification, ...] = ()

    def __str__(self) -> str:
        how = "declared" if self.declared else "inferred"
        return f"{self.klass} ({how}: {self.reason})"


@dataclass(frozen=True)
class ContentClassification:
    """What a path holds, and what said so."""

    klass: str
    reason: str
    #: The framework the path was found in, when it was found in one. Named
    #: so a refusal can say *which* catalog made the content licensed
    #: instead of leaving the operator to guess.
    framework_id: str | None = None

    def __str__(self) -> str:
        return f"{self.klass} ({self.reason})"


@dataclass(frozen=True)
class Decision:
    """The answer to "may this content go to this provider", with its reasons."""

    allowed: bool
    content: ContentClassification
    provider: ProviderClassification
    ceiling: str
    #: The organization's declared agreement, when it is what allowed a
    #: pairing over the ceiling (#11). None whenever the ceiling alone
    #: decided, so a caller can always say on what basis content left.
    agreement: LicensedAgreement | None = None
    #: Why the agreement did not settle it, when it would have covered the
    #: provider: set when an endpoint override is in the environment, or
    #: when a loopback model is reached through a proxy.
    note: str = ""
    #: True when licensed content is allowed past its ceiling with no
    #: declared agreement settling it: the call prints the licensed notice
    #: once per process (#888).
    notice: bool = False

    def explain(self, *, sent_earlier: int = 0, recorded: bool = True) -> str:
        """The decision in words. `sent_earlier` is how many requests the
        refusing wrapper already sent (642): the refused one did not leave,
        those did. `recorded` is False with the ledger off, when no row says so."""
        pairing = (
            f"{self.content.klass} content -> {self.provider.klass} provider "
            f"(the ceiling for {self.content.klass} is {self.ceiling})"
        )
        earlier = ""
        if sent_earlier:
            see = "; see the ledger" if recorded else ""
            earlier = f" (after {sent_earlier} request(s) in this run{see})"
        lines = [
            f"allowed: {pairing}" if self.allowed else format_refusal(pairing + earlier),
            f"  content:  {self.content}",
            f"  provider: {self.provider}",
        ]
        if self.agreement is not None:
            lines.append(f"  allowed under: {self.agreement}")
        if self.notice:
            lines.append(
                "  notice: no declared agreement settles this, so the first such call in a "
                f"run prints one line on stderr ({LICENSED_DOCS})"
            )
        if self.note:
            lines.append(f"  {self.note}")
        return "\n".join(lines)


# ---- classifying a provider ----------------------------------------------


def _host_of(url: object) -> str | None:
    """The host a URL names, or None when none can be read out of it."""
    if not isinstance(url, str):
        return None
    try:
        return urlparse(url).hostname
    except ValueError:
        return None


def _refuse_unparsable_urls(block: dict, *, key: str) -> None:
    """Stop at a URL `urlparse` itself refuses, in the setting its provider reads, on the
    block or on a hop of it. A setting the provider doesn't read isn't asked.

    Nothing can be sent to one, so no block whose provider reads one classifies and no
    client is built on it (790). Where a cascade's `local` is read, its hop is refused for
    it first, with the rest of what that refusal says (`_refuse_unread_hop`). The factory
    sees only the hop, so under that word `classify_built` gets this line alone."""
    name = str(block.get("provider", "")).strip().lower()
    if name == "cascade":
        for half in ("primary", "escalate_to"):
            _refuse_unparsable_urls(_block(block.get(half)), key=f"{key}.{half}")
        return
    url = block.get(_url_setting(name))
    if not isinstance(url, str):
        return
    try:
        urlparse(url)
    except ValueError:
        raise ConfigError(f"{key}: could not read a host out of {url!r}.") from None


def _host_class_closed(url: str | None) -> tuple[str, str]:
    """`_host_class`, with a URL `urlparse` refuses read as one with no host. The inference
    of a block reads this, so that a hop under `local` can be refused for it by name."""
    try:
        return _host_class(url)
    except ValueError:
        return THIRD_PARTY, f"could not read a host out of {url!r}"


#: Providers that are somebody else's API by name, whatever else config says.
HOSTED_APIS = frozenset({"anthropic", "bedrock", "vertex", "gemini"})


def _checked_declaration(
    declared: object,
    *,
    key: str,
    inferred: ProviderClassification,
    endpoint: str | None,
    on_cascade: bool = False,
) -> str:
    """A declared class, refused when it is `local` and provably is not.

    `local` means THIS MACHINE (a loopback endpoint). A declaration of it on
    an endpoint this module can show is not loopback records a false fact:
    the relabeling the user rejected as option (i) on #11 (80's ruling
    1415). Refused when the provider is a named hosted API, or when an
    endpoint IS configured and its host is not loopback (`localhost`,
    `*.localhost`, 127.0.0.0/8, ::1; a private address is `self-hosted`),
    and when a `litellm` model with no `api_base` names a hosted vendor
    (1d on #66): litellm sends it to that vendor. With no endpoint and no
    such name, nothing proves the claim false, so it is not refused here:
    an `openai-compat` provider with no `base_url` is refused by the factory,
    and a litellm `ollama/...` model does run on this machine. Only `local` is
    policed. A `self-hosted` declaration against a public-looking name is
    left alone, because a hostname cannot disprove split-horizon DNS.

    `on_cascade` says `key` is a hop and the declaration is on its block: the
    refusal names the hop, and the caller says what would pass."""
    value = str(declared).strip().lower()
    if value not in PROVIDER_CLASSES:
        raise ValueError(
            f"{key}.classification is {declared!r}, which is not a provider class. "
            f"Use one of: {', '.join(PROVIDER_CLASSES)}."
        )
    provably_not_local = (
        inferred.name in HOSTED_APIS
        or (endpoint is not None and inferred.klass != LOCAL)
        # litellm with no api_base sends to the vendor its model names (1d on
        # #66): proof by name, unless that vendor defaults to this machine.
        or (
            inferred.name == "litellm"
            and endpoint is None
            and inferred.vendor not in LITELLM_LOCAL_VENDORS
        )
    )
    if (
        value == LOCAL
        and not provably_not_local
        and inferred.name == "litellm"
        and endpoint is None
        # ollama's default is http://localhost, so no proxy name is exempt.
        and (overrides := endpoint_overrides(destination="http"))
    ):
        # The vendor defaults to this machine, but litellm reads the
        # environment first (OLLAMA_API_BASE; 1d's 1441), so while any
        # variable could move it the claim cannot be shown. Blanket, by the
        # same rule as the agreement's: a loopback value is refused too.
        claim = (
            f"The block is declared `local`, and {key}'s model "
            if on_cascade
            else f"{key}.classification is 'local', and "
        )
        raise ValueError(
            f"{claim}{inferred.model!r} runs on this machine "
            f"only while nothing in the environment moves it, but "
            f"{', '.join(overrides)} {'is' if len(overrides) == 1 else 'are'} set. Unset "
            f"it for this run, or give {key}.api_base a loopback URL, which "
            "OLLAMA_API_BASE cannot move"
            + (
                "; a proxy variable still moves a loopback api_base unless NO_PROXY "
                "names its host (NO_PROXY=localhost,127.0.0.1)."
                if any(name.upper() in _PROXY_NAMES for name in overrides)
                else "."
            )
        )
    if value == LOCAL and provably_not_local:
        if on_cascade:
            raise ValueError(
                f"{key}: {inferred.reason}, so it is not this machine; "
                "the block is declared `local`."
            )
        raise ValueError(
            f"{key}.classification is 'local', but {inferred.reason}, so it is not this "
            f"machine: it is {inferred.klass}. `local` means a model on this machine. "
            "Declare the class the provider really is (or leave it inferred). If your "
            "organization has a data agreement that covers sending licensed content "
            "to this provider, declare that under `llm.licensed_agreement` instead."
        )
    return value


def classify_provider(llm_config: dict, *, key: str = "llm") -> ProviderClassification:
    """Where the provider described by an `llm:` block sends its bytes.

    Takes the config block rather than a built provider, so this can be
    answered before any client is constructed, any key is read, or any
    optional dependency is imported. Refusing a run should not require the
    credentials for the call being refused.

    The result carries the provider's NAME and MODEL as config states them:
    what a licensed-content agreement is matched against (#11).

    `key` is where the block sits in the config, for a refusal to name: a cascade's
    hop is classified with its own path. A block that names one provider and no
    cascade is taken at its word when nothing disproves it; a hop under a cascade is
    not, whichever block carries the word (`_classified_hop`, product's ruling on 790).
    """
    llm_config = _block(llm_config)
    inferred = _infer_provider(llm_config, key=key)
    declared = llm_config.get("classification")
    if inferred.parts and str(declared).strip().lower() == LOCAL:
        return _local_on_cascade(llm_config, key=key, llm_config=llm_config)
    if key == "llm":
        _refuse_unparsable_urls(llm_config, key=key)
    if declared is None:
        return inferred
    klass = _checked_declaration(
        declared, key=key, inferred=inferred, endpoint=_endpoint_of(llm_config)
    )
    return ProviderClassification(
        klass,
        "llm.classification in config",
        declared=True,
        name=inferred.name,
        model=inferred.model,
        endpoint=inferred.endpoint,
        vendor=inferred.vendor,
        parts=inferred.parts,
    )


def _local_on_cascade(block: dict, *, key: str, llm_config: dict) -> ProviderClassification:
    """A cascade declared `local`, checked on every hop (751).

    A cascade has no name or endpoint of its own for `_checked_declaration` to
    disprove, so the claim is checked on each hop, and the first hop that disproves
    it, or that the boundary can't show it of (790), refuses the block. It stands or
    it is refused, and is never read as some other class (product's 753/10421).
    `llm_config` is the block the declaration was made on, whose agreement the
    refusal reads: for an inner cascade that declares `local` itself, that one alone.
    """
    parts = tuple(
        _local_on_hop(block.get(name), key=f"{key}.{name}", llm_config=llm_config)
        for name in ("primary", "escalate_to")
    )
    return replace(
        _infer_provider(block, key=key),
        klass=LOCAL,
        reason="llm.classification in config",
        declared=True,
        parts=parts,
    )


def _local_on_hop(value: object, *, key: str, llm_config: dict) -> ProviderClassification:
    """One hop under a cascade's `local`: `local` when the boundary can show it,
    and otherwise the block is refused. A refusal for a hop it can't read is a
    `ConfigError`, one line and exit 2, so that a typo in a block that drafted nothing
    before doesn't become a traceback (790)."""
    hop = _block(value)
    own = classify_provider(hop, key=key)
    if own.parts and not own.declared:
        return _local_on_cascade(hop, key=key, llm_config=llm_config)
    if own.declared and own.klass != LOCAL:
        raise ValueError(
            f"{key} declares itself {own.klass}, so it is not this machine; the block is "
            f"declared `local`. {_what_would_pass(own, llm_config)}"
        )
    _refuse_unread_hop(value, key=key, llm_config=llm_config)
    inferred = _infer_provider(hop, key=key)
    try:
        _checked_declaration(
            LOCAL, key=key, inferred=inferred, endpoint=_endpoint_of(hop), on_cascade=True
        )
    except ValueError as refused:
        raise ValueError(f"{refused} {_what_would_pass(own, llm_config)}") from None
    return replace(inferred, klass=LOCAL, reason="llm.classification in config", declared=True)


def _classified_hop(cascade: dict, half: str, *, key: str) -> ProviderClassification:
    """One hop of a cascade, classified under its own path.

    A hop that says `local` of itself makes the claim a declaration on the cascade makes,
    so it gets the same answer: the boundary has to be able to read the hop (product's
    ruling on 790). That is asked first, because classifying a hop it can't read would
    call the claim disproved. The agreement the refusal reads is the cascade's."""
    hop = _block(cascade.get(half))
    if str(hop.get("classification")).strip().lower() == LOCAL:
        _refuse_unread_hop(hop, key=key, llm_config=cascade)
    return classify_provider(hop, key=key)


def classify_built(block: dict, *, where: str) -> ProviderClassification:
    """The class of a block the factory builds, under the path the factory names it by.

    `llm-check` builds the provider before it reads the boundary, so a hop has to get the
    answer here that it gets from a cascade. A block with no cascade over it is unchanged."""
    if where == "llm":
        return classify_provider(block)
    classified = _classified_hop({"hop": block}, "hop", key=where)
    _refuse_unparsable_urls(block, key=where)
    return classified


def _refuse_unread_hop(value: object, *, key: str, llm_config: dict) -> None:
    """Refuse a hop said to be `local` that the boundary can't read."""
    hop = _block(value)
    inferred = _infer_provider(hop, key=key)
    if _is_unread(hop, inferred):
        raise ConfigError(
            f"{key}: {_why_unread(value, inferred)}; nothing shows it is this machine, "
            f"and the block is declared `local`. {_what_unread_needs(inferred, llm_config)}"
        )


def _url_setting(name: str) -> str | None:
    """The setting a provider reads its URL from, whatever else the block carries."""
    return {"litellm": "api_base", "openai-compat": "base_url", "local": "base_url"}.get(name)


def _is_unread(hop: dict, inferred: ProviderClassification) -> bool:
    """Whether nothing shows a hop is this machine and nothing shows it isn't.

    A hosted API's name, a model litellm can place and a URL with a host all say where the
    hop goes, so `_checked_declaration` answers those: a false claim stays disproved, and
    a litellm model on a vendor that runs here stands. The URL is the one the provider
    reads; a loopback URL beside a provider nobody knows shows nothing about the provider.
    """
    if inferred.parts or inferred.klass == LOCAL or inferred.name in HOSTED_APIS:
        return False
    if inferred.name == "litellm" and not hop.get("api_base"):
        return not inferred.model
    setting = _url_setting(inferred.name)
    url = hop.get(setting) if setting else _endpoint_of(hop)
    return _host_of(url) is None or _host_class(url)[0] == LOCAL


def _why_unread(value: object, inferred: ProviderClassification) -> str:
    """What's wrong with a hop `local` can't be shown of. A value that isn't a block is
    not repeated: it is whatever was typed where a block goes."""
    if value is None:
        return "it is not set"
    if not isinstance(value, dict):
        return "it is not a provider block"
    if not inferred.name or value.get("provider") is None:
        return "it names no provider"
    if inferred.name == "litellm" and not value.get("api_base"):
        return "it names no model"
    return inferred.reason


def _what_unread_needs(hop: ProviderClassification, llm_config: dict) -> str:
    """The end of a refusal for a hop the boundary can't read. An agreement that covers it
    changes nothing until it can be read, so the block isn't promised to run under one."""
    agreement = licensed_agreement({"llm": llm_config})
    if agreement is not None and agreement.covers(hop):
        return (
            f"Your agreement names {agreement.provider!r}, but it can't be applied to a hop "
            "that can't be read: correct the hop first."
        )
    return _what_would_pass(hop, llm_config)


def _what_would_pass(hop: ProviderClassification, llm_config: dict) -> str:
    """The end of a refused cascade's message. An agreement never lets the
    declaration stand, so one covering this hop only changes what to do next,
    and the block's running under it is said only when `check` finds the
    agreement settles it."""
    agreement = licensed_agreement({"llm": llm_config})
    if agreement is None:
        return (
            "`local` means a model on this machine, on every hop. Declare the class the "
            "block really is (or leave it inferred). If your organization has a data "
            "agreement that covers sending licensed content to this hop, declare that "
            "under `llm.licensed_agreement` instead."
        )
    if not agreement.covers(hop):
        return (
            f"Your config declares an agreement for {agreement.provider!r}, "
            "which does not cover this hop."
        )
    from .decide import check

    without = check(
        ContentClassification(LICENSED, "a licensed catalog"),
        _infer_provider(llm_config),
        {"llm": llm_config},
    )
    if without.agreement is None:
        # Since #888 the block runs either way; the agreement settling it is
        # what this sentence may promise, and here it would not.
        return (
            f"Your agreement names {agreement.provider!r}, but with the `local` declaration "
            "removed it would not settle the whole block: the block would run with the "
            f"licensed notice ({LICENSED_DOCS})."
        )
    from ..ledger import ledger_enabled

    recorded = ", every licensed call in the ledger" if ledger_enabled({"llm": llm_config}) else ""
    return (
        f"Your agreement names {agreement.provider!r}: remove the `local` declaration "
        f"and the block runs under it{recorded}."
    )


def _endpoint_of(llm_config: dict) -> str | None:
    """The URL an `llm:` block names, if it names one."""
    for key in ("base_url", "api_base"):
        if llm_config.get(key):
            return str(llm_config[key])
    return None


def _infer_provider(llm_config: dict, *, key: str = "llm") -> ProviderClassification:
    """The class inferred from the block, ignoring any declaration."""
    name = str(llm_config.get("provider", "")).strip().lower()
    model = str(llm_config.get("model", "") or "").strip()
    endpoint = str(_endpoint_of(llm_config) or "")
    # litellm's convention: the vendor is the part of the model before the
    # first `/`. A bare model names none, and so resolves to no vendor here.
    vendor = model.split("/", 1)[0].casefold() if name == "litellm" and "/" in model else ""

    def result(klass: str, reason: str, **extra) -> ProviderClassification:
        return ProviderClassification(
            klass, reason, name=name, model=model, endpoint=endpoint, vendor=vendor, **extra
        )

    if name == "cascade":
        # Content reaches whichever half answers, and which half that is
        # depends on a runtime failure nobody can predict at configuration
        # time. So a cascade is as exposed as its most exposed half — the
        # only reading that cannot be wrong in the dangerous direction.
        halves = tuple(
            _classified_hop(llm_config, half, key=f"{key}.{half}")
            for half in ("primary", "escalate_to")
        )
        worst = max(halves, key=lambda c: exposure(c.klass))
        both = " and ".join(c.klass for c in halves)
        return result(
            worst.klass,
            f"a cascade is as exposed as its most exposed half ({both})",
            parts=halves,
        )

    if name in HOSTED_APIS:
        # Named rather than left to the unrecognized-provider fallback
        # below. That fallback is also third-party, so the outcome would be
        # the same today — but a provider whose classification depends on
        # falling off the end of this function is one rename away from
        # being classified by accident, and this table is what the licensed
        # ceiling is enforced from.
        return result(THIRD_PARTY, f"{name} is a hosted API")

    if name in ("openai-compat", "local"):
        # The `local` alias names the provider *protocol*, not the network.
        # Someone pointing it at a hosted vLLM endpoint would otherwise read
        # the alias as a guarantee, which is exactly backwards — so the
        # alias is ignored here and the URL decides.
        klass, reason = _host_class_closed(llm_config.get("base_url"))
        return result(klass, reason)

    if name == "litellm":
        api_base = llm_config.get("api_base")
        if api_base:
            klass, reason = _host_class_closed(api_base)
            return result(klass, reason)
        return result(
            THIRD_PARTY,
            f"litellm resolves {llm_config.get('model', '?')!r} to a hosted vendor",
        )

    return result(
        THIRD_PARTY,
        f"provider {name or '(unset)'} is unrecognized, so it is treated as exposed",
    )


def classify_endpoint(block: dict, *, default_url: str, key: str) -> ProviderClassification:
    """Where an `embed:` or `rerank:` block sends its bytes.

    The rule `classify_provider` applies to a URL-addressed `llm:` block,
    for the two channels addressed by URL alone: a declared `classification`
    wins, otherwise the host decides, and a declared `local` the host shows
    is not loopback is refused (80's ruling 1415 on #11). `default_url` is
    the one the factory would use, so an unset `base_url` is classified as
    what it actually is (this machine) rather than as unknown and therefore
    exposed. These channels carry no provider name: the licensed-content
    agreement covers `llm:` only in this version.
    """
    url = block.get("base_url") or default_url
    klass, reason = _host_class(url)
    inferred = ProviderClassification(klass, reason)
    declared = block.get("classification")
    if declared is None:
        return inferred
    value = _checked_declaration(declared, key=key, inferred=inferred, endpoint=url)
    return ProviderClassification(value, f"{key}.classification in config", declared=True)


# ---- classifying content --------------------------------------------------


def _under(path: Path, parent: Path) -> bool:
    try:
        registry.resolved_once(path).relative_to(registry.resolved_once(parent))
    except (ValueError, OSError):
        return False
    return True


def classify_path(
    path: Path, config: dict | None = None, *, assume_written: bool = False
) -> ContentClassification:
    """What kind of content lives at `path`.

    Three questions, in order of how much they know. Is it inside a
    discovered framework, which carries a manifest saying what it is? Is it
    under a search path this project keeps out of git, which is where it
    tells people to put licensed exports? Otherwise it is the organization's
    own material, which is the ordinary case and the one the tool exists to
    send to a model.

    `assume_written` answers for a file that does not exist yet, as the
    answer will be once it does (#459): a licensed ETL asks it about its
    `--out` before writing, and refuses a destination this would call
    anything but licensed.

    **And the file itself may say what it is** (#459 (b), 650):
    the licensed ETLs write their catalog as an envelope carrying
    `"license": "licensed"`, and documents and syntheses carry
    `content_class` in frontmatter. Where a manifest or a search path makes a
    claim and the file makes another, **the stricter wins**, so a licensed
    catalog or synthesis saved anywhere, or moved after it was written, is held
    to the licensed ceiling. "The organization's own" is what this says knowing
    nothing, not a claim, so a class the file states stands over it (product's
    ruling, 650/9692): a public-domain synthesis under `output/` is public-domain,
    as `generate` stamps it.

    Under `frameworks.registry.one_reading` (a plan, 1005) a path is classified
    once for each configuration: a plan's synthesis probes classified each
    catalog again for every topic. A file about to be written is asked afresh.
    """
    if assume_written:
        return _classify_by_path(path, config or {}, assume_written=True)
    key = _config_key(config)
    if key is None:
        return _classify_on_disk(path, config)
    # The working directory too: a file under none of the config's places is anchored by it.
    return registry.once(
        ("classified", str(path), key, os.getcwd()), lambda: _classify_on_disk(path, config)
    )


def _config_key(config: dict | None) -> str | None:
    """`config` as a memo key, or None for one `json.dumps` can't write (a tuple
    key, or keys of mixed types): that one is classified afresh each time. A
    key it writes as a string (`1`, a lone `True` or `None`) shares its key
    with that string. No answer can differ for it. What `classify_path` reads
    of a config, this module and the registry look up by name, with one
    exception: `frameworks_block_problem` walks `frameworks:`. That walk
    refuses a key it doesn't know, and it uses the names under `scoping`
    only in the text of a refusal. `once` keeps only a reading that returns."""
    import json

    try:
        return json.dumps(config or {}, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        return None


def _classify_on_disk(path: Path, config: dict | None) -> ContentClassification:
    """`classify_path` of a file as it stands, asked of the disk."""
    by_path = _classify_by_path(path, config or {}, assume_written=False)
    # Read before the licensed path answers: a class nobody can read is refused
    # wherever the file lives, as `generate` always refused it.
    stated = _marked_frontmatter(path)
    if by_path.klass == LICENSED:
        return by_path
    marked = _marked_license(path)
    # Fail closed (#320): any envelope value but an explicit public one, in
    # any case or spelling, is licensed; `is_licensed` is the one rule.
    from policyforge.ingest.schema import is_licensed

    if is_licensed(marked):
        return ContentClassification(
            LICENSED,
            f"{path.name} is marked licensed by the ETL that wrote it (#459); the "
            f"path alone would make it {by_path.klass}",
            by_path.framework_id,
        )

    # What's left of the path is the fall-through or a public manifest, and no
    # stated class is less guarded than public: the stated one answers.
    if stated is not None:
        klass, reason = stated
        return ContentClassification(klass, reason, by_path.framework_id)
    return by_path


def is_licensed_file(path: Path, config: dict | None = None) -> bool:
    """Whether `classify_path` calls `path` licensed, by what it says or by where it lives.
    A class nobody can read counts: that is refused wherever the file lives."""
    try:
        return classify_path(path, config).klass == LICENSED
    except BoundaryViolation:
        return True


def licensed_etl_frameworks() -> frozenset[str]:
    """The framework names the licensed BYOC ETLs write into their rows: the
    shape the unmarked-file warning keys on.

    **A fixed public list** (`plugins.LICENSED_FRAMEWORK_NAMES`; 80's ruling
    on #32, comment 562), not read from the parsers, which move to a private
    plugin: the warning must work for a user with no plugin installed, the
    user most likely to have a hand-made licensed file lying around."""
    from policyforge.plugins import LICENSED_FRAMEWORK_NAMES

    return frozenset(LICENSED_FRAMEWORK_NAMES.values())


#: 80's wording on #459: it describes and does not dictate.
UNMARKED_WARNING = (
    "this catalog looks like a licensed BYOC export saved outside local_content/, so "
    "your boundary settings haven't been applied to it; move it (re-run the ETL into "
    "local_content/) so they are."
)


def unmarked_licensed_catalog(path: Path, config: dict | None) -> bool:
    """A catalog written before #459 (b) by a licensed ETL, saved where the
    boundary does not read it as licensed: no marker, and its rows declare a
    framework only a licensed ETL writes.

    **A heuristic, so it only ever warns.** The shape is what identifies it;
    a file that happens to name HITRUST and sits outside `local_content/`
    is flagged, and one whose rows were edited to name something else is not.

    `config` is required, not defaulted: it is what makes a location
    licensed, and a caller that left it out told users whose configuration
    held the file as licensed that their settings hadn't been applied (9b on
    #10; required here on 1d's note, so a new caller can't forget it).
    """
    from policyforge.ingest.schema import read_catalog

    if path.suffix.lower() != ".json" or not path.is_file():
        return False
    # The catalog first: what isn't one has nothing unmarked to warn about, and
    # `classify_path` refuses a file stating a class nobody can read (650).
    try:
        rows, _ = read_catalog(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if classify_path(path, config).klass == LICENSED:
        return False
    names = {str(r.get("framework") or "") for r in rows if isinstance(r, dict)}
    return bool(names & licensed_etl_frameworks())


def _marked_license(path: Path) -> str | None:
    """The license a catalog file declares in its envelope, or None.

    Only a `.json` file that parses as a catalog is read; anything else (a
    markdown document, a directory, an unreadable file) declares nothing,
    and keeps the class its path gives it.
    """
    from policyforge.ingest.schema import read_catalog

    if path.suffix.lower() != ".json" or not path.is_file():
        return None
    try:
        _, license = read_catalog(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return license


def _marked_frontmatter(path: Path) -> tuple[str, str] | None:
    """The content class a file states in its frontmatter, and why, or None (650).

    `generate` takes a synthesis at any path, so the name decides nothing: a
    licensed one called `.txt` or `.json` is licensed. What a `.json` file's
    content says decides instead: a whole JSON document is a catalog, whose
    envelope `_marked_license` reads, and one broken without opening `---` is a
    broken catalog, `read_catalog`'s to report. Reads `content_class` and
    `generated_by.content_class` as `generate` reads them, the most guarded
    winning.

    A class that isn't a known one, frontmatter that doesn't parse, and a file
    that opens with `---` but isn't UTF-8 raise BoundaryViolation, so a caller
    refuses rather than guesses. A file that doesn't exist, can't be opened, or
    states no class returns None, and so does any other file that isn't UTF-8:
    a spreadsheet says nothing about itself.
    """
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    except UnicodeDecodeError as exc:
        if not _opens_with_frontmatter_bytes(path):
            return None
        raise BoundaryViolation(
            format_refusal(
                f"{path} opens with frontmatter but isn't UTF-8, so it can't say what it "
                "is. Refusing rather than guessing: save it as UTF-8, or re-run "
                "`synthesize` to write it again."
            )
        ) from exc

    import yaml

    from policyforge.content.provenance import declared_content_class, read_generated_by
    from policyforge.textfile import loads_frontmatter, without_bom

    is_json = path.suffix.lower() == ".json"
    if is_json and _is_json_document(text):
        return None
    try:
        metadata = dict(loads_frontmatter(text).metadata)
    except (yaml.YAMLError, ValueError) as exc:
        if is_json and not without_bom(text).lstrip().startswith("---"):
            return None
        raise BoundaryViolation(
            format_refusal(
                f"{path} has frontmatter that doesn't parse, so it can't say what it is. "
                "Refusing rather than guessing: correct it, or re-run `synthesize` "
                "to write it again."
            )
        ) from exc

    stated = (
        metadata.get("content_class") is not None
        or read_generated_by(metadata).get("content_class") is not None
    )
    if not stated:
        return None

    recorded = declared_content_class(metadata)
    if recorded not in CONTENT_CLASSES:
        raise BoundaryViolation(
            format_refusal(
                f"{path} says its content_class is {recorded!r}, which is not a "
                f"content class ({', '.join(CONTENT_CLASSES)}). Refusing rather "
                "than guessing: correct it, or re-run `synthesize` to write it again."
            )
        )

    reason = "its frontmatter says so"
    derived = metadata.get("derived_from") or []
    sources = ", ".join(str(s) for s in (derived if isinstance(derived, list) else [derived]))
    return recorded, f"{reason} (derived from: {sources})" if sources else reason


def _is_json_document(text: str) -> bool:
    """Whether all of `text` is one JSON document."""
    import json

    from policyforge.textfile import without_bom

    try:
        json.loads(without_bom(text))
    except ValueError:
        return False
    return True


def _opens_with_frontmatter_bytes(path: Path) -> bool:
    """Whether a file that isn't UTF-8 opens with `---`, past any byte-order mark
    and whitespace, as the frontmatter reader looks past them in UTF-8.

    Covers UTF-16 with its mark, what PowerShell's `>` writes, and any encoding
    that keeps ASCII as it is. UTF-16 with no mark can be valid UTF-8, so it
    doesn't arrive here. Only `---` is looked for: a JSON or TOML opener in such
    a file reads as stating nothing.
    """
    import codecs

    try:
        raw = path.read_bytes()
    except OSError:
        return False
    for bom, encoding in (
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "ascii"),
    ):
        if raw.startswith(bom):
            return raw[len(bom) :].decode(encoding, "ignore").lstrip().startswith("---")
    return raw.lstrip().startswith(b"---")


#: The reason a file reads as licensed when nothing can say what it is, and the remedy (799).
NO_PROJECT_ROOT = (
    "this file lies under no project and outside this directory, so nothing can say what it is: "
    "start in the project it belongs to, the one holding config/, or run `policyforge init` there"
)


def _claim_of_the_roots(
    resolved: Path, pending: Path | None, config: dict
) -> ContentClassification | None:
    """What `config`'s search paths say of a file, or None where they say nothing."""
    for framework in registry.discover(config, assume_written=pending):
        if _under(resolved, framework.path):
            if framework.redistributable:
                if registry.holds_a_project(framework.path, resolved):
                    continue
                return ContentClassification(
                    PUBLIC_DOMAIN,
                    f"{framework.id} declares itself public domain",
                    framework.id,
                )
            how = "declares itself licensed" if framework.declared else "has no manifest"
            return ContentClassification(LICENSED, f"{framework.id} {how}", framework.id)

    for root in registry.search_paths(config):
        # `local_content/` is gitignored precisely so licensed exports
        # cannot be committed. A file put there was put there for that
        # reason, whether or not anyone got around to writing a manifest
        # beside it.
        if root.name == "local_content" and _under(resolved, root):
            return ContentClassification(LICENSED, f"under {root}, which is kept out of git")
    return None


def _claim_of_the_manifest(place: Path) -> ContentClassification:
    """What the manifest in `place` declares. One that can't be read grants nothing."""
    try:
        framework = registry.load_framework(place)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        why = f"{place / registry.MANIFEST_NAME} can't be read ({type(exc).__name__})"
        return ContentClassification(LICENSED, why)
    if not framework.declared:
        return ContentClassification(
            LICENSED, f"{place / registry.MANIFEST_NAME} says nothing that can be read"
        )
    if framework.redistributable:
        what = f"{framework.id} declares itself public domain"
        return ContentClassification(PUBLIC_DOMAIN, what, framework.id)
    # Anything short of the public-domain word reads licensed, a manifest with no license word
    # among them, so that's what the reason says and no more (eng3's 754/11585).
    what = f"{framework.id} does not declare itself public domain"
    return ContentClassification(LICENSED, what, framework.id)


def _claims_of_the_manifests(resolved: Path) -> list[ContentClassification]:
    """What the framework directories around a file declare. A licensed claim counts at any
    height, since it can only tighten. A public one counts only from a catalog directory
    strictly inside the file's nearest project (product's 799/11310): with no project above
    the file, what says so is a search path that names the catalog."""
    claims = []
    for place in resolved.parents:
        if not (place / registry.MANIFEST_NAME).is_file():
            continue
        claim = registry.once(("manifest", place), lambda at=place: _claim_of_the_manifest(at))
        if claim.klass == LICENSED or (
            registry.projects_above(resolved) and not registry.holds_a_project(place, resolved)
        ):
            claims.append(claim)
    return claims


def _claims_of_the_projects(
    resolved: Path, pending: Path | None
) -> list[ContentClassification | None]:
    """What every project above a file says of it, each from its own config (product's
    799/11259). Every one and not the nearest, since a `config/` folder inside `local_content/`
    would otherwise read a held file as open (product's 799/11249, eng2's 11251)."""
    claims: list[ContentClassification | None] = []
    for place in registry.projects_above(resolved):
        own, problem = registry.project_config(place)
        if problem:
            claims.append(ContentClassification(LICENSED, problem))
        else:
            claims.append(_claim_of_the_roots(resolved, pending, own))
    return claims


def _classify_by_path(path: Path, config: dict, *, assume_written: bool) -> ContentClassification:
    resolved = path.resolve()
    pending = path if assume_written else None

    # The process's config speaks last and only for what it can reach: a folder's own
    # `local_content/` below an unrelated `~/config`, or a path it names absolutely.
    reading = registry.reading_of_the_process(config, resolved)
    claims = [
        *_claims_of_the_manifests(resolved),
        *_claims_of_the_projects(resolved, pending),
        _claim_of_the_roots(resolved, pending, reading) if reading is not None else None,
    ]
    claims = [claim for claim in claims if claim is not None]
    for claim in claims:
        if claim.klass == LICENSED:
            return claim
    # The organization's own is what a reading says knowing nothing, not a claim to weigh, so
    # one project's silence doesn't overrule the manifest of the catalog inside another.
    if claims:
        return claims[0]

    # A destination being asked about wants the answer that sends it to `local_content/`.
    # Otherwise the fall-through is a claim that needs something to make it: a file with no
    # project above it and not under the working directory has no anchor, whatever else the
    # config names (product's 799/11321).
    if not assume_written and registry.no_anchor_for(resolved, config):
        return ContentClassification(LICENSED, NO_PROJECT_ROOT)
    return ContentClassification(ORG_INTERNAL, "not part of any declared framework catalog")


def for_want_of_an_anchor(path: Path, config: dict | None) -> bool:
    """Whether a file reads licensed only because nothing can say what it is. A search path
    that names it, or a manifest, is something saying so."""
    if not registry.no_anchor_for(path, config):
        return False
    try:
        return classify_path(path, config or {}).reason == NO_PROJECT_ROOT
    except BoundaryViolation:
        return False


def most_guarded_of_the_file(path: Path, stamped: str, config: dict | None) -> str:
    """The class a sync records for a file it read: the most guarded of what its frontmatter says
    and where it lies. "" is the organization's own by falling through, as a stamp-free record
    has always read (product's 799/11263).

    The path answers even when `stamped` was already read: `classify_path` refusing is a stamp
    that says something unknown, and refused is licensed."""
    if stamped == LICENSED:
        return LICENSED
    try:
        klass = classify_path(path, config or {}).klass
    except BoundaryViolation:
        return LICENSED
    if klass == LICENSED:
        return LICENSED
    return stamped
