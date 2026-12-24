"""Which content may be sent to which provider, decided before the call.

PolicyForge writes security policy, so "we only send licensed catalog
content to a model we run ourselves" should be a control it can evidence
rather than a sentence in a README. The first case was advisory: a command
printed a paragraph asking a human to confirm their MyCSF license permits
sending an export to a third-party API, and then trusted the answer. A
paragraph is not a control. This module is.

**Two classifications and a ceiling between them.**

Providers are classified by where the bytes end up:

* `local` — a model running on this machine. Ollama, llama-server, LM
  Studio: a loopback endpoint. Nothing leaves the host.
* `self-hosted` — a model the organization runs, reached over its own
  network. An RFC 1918 or link-local address, or an internal name. It
  leaves the host but not the boundary.
* `third-party` — somebody else's processor. Anthropic, Bedrock, Vertex,
  OpenRouter, any public endpoint. It leaves the boundary, and a license
  that permits internal use has now been tested against a question it was
  probably not written to answer.

Content is classified by who may hold it:

* `public-domain` — NIST 800-53, FedRAMP, ARC-AMPE, the HIPAA Security
  Rule. Government works; anyone may redistribute them.
* `organization-internal` — the organization's own material: generated
  documents, its topic registry, its synthesis output. Sensitive, but the
  organization decides where it goes, and sending it to a model is the
  entire purpose of this tool.
* `licensed` — HITRUST CSF and GovRAMP exports, and anything under
  `local_content/`. Held under a license that permits *the licensee's* use
  and says nothing helpful about handing a copy to a processor.

The rule is a ceiling per content class: the most exposed provider class
that class of content may reach. Everything but licensed content may reach a
third party, because that is what the tool does every working day. A
configuration can tighten any ceiling and cannot loosen one, since
tightening is the only direction that is safe to make easy.

**Licensed content informs and records; it does not refuse** (the user's
word, product's ruling on #888). Its ceiling is `local`, and above it the
call proceeds: whether a licensed catalog's text may go to a hosted model is
a matter between the organization, its licensor and its provider. The first
such call in a process prints one line on stderr (`notify_licensed`), and
every call is in the ledger with the licensed mark. `llm.licensed_agreement`
naming the provider silences the line. A file nothing can classify
(`NO_PROJECT_ROOT`) reads as licensed and goes the same way; from `generate`,
`synthesize` and `ssp` its notice and its ledger row name the cause (product
on #888, 12495).

**It fails closed in three places, on purpose.** A provider nobody can
classify is third-party, because the expensive mistake is assuming a model
is local when it is not. A framework with no manifest is licensed, which is
`frameworks/registry.py`'s existing rule and this module defers to it. And
a ceiling naming a class that does not exist raises rather than falling
back to a default, because a typo that silently restores the default
permission is how a control stops being one.

**What this is not.** It does not decide whether a generated document
citing `[HITRUST 01.c]` may be redistributed — that is a fair-use question
for a lawyer, and `registry.derived_from` exists to put the right files in
front of one. It decides only whether a specific file may be sent to a
specific endpoint, and for licensed content whether that call carries the
notice, which are questions with answers.
"""

from __future__ import annotations

from .agreement import (  # noqa: F401 — re-exported for callers
    _AGREEMENT_KEYS,
    _AGREEMENT_SHAPE,
    _DEFAULT_PORTS,
    _ENDPOINT_OVERRIDE,
    _LITELLM_OLLAMA_DEFAULT,
    _PROXY_NAMES,
    _VALUE_SPLIT,
    LITELLM_LOCAL_VENDORS,
    PROTOCOL_PROVIDERS,
    LicensedAgreement,
    _agreement_allows,
    _block,
    _destination,
    _endpoint_party,
    _holds_url,
    _host_port,
    _needs_endpoint,
    _proxied,
    _scheme,
    endpoint_overrides,
    is_endpoint_name,
    is_endpoint_variable,
    licensed_agreement,
    proxied_loopback,
)
from .classes import (  # noqa: F401 — re-exported for callers
    CONTENT_CLASSES,
    LICENSED,
    LICENSED_DOCS,
    LOCAL,
    ORG_INTERNAL,
    PROVIDER_CLASSES,
    PUBLIC_DOMAIN,
    SELF_HOSTED,
    THIRD_PARTY,
    _host_class,
    exposure,
    is_loopback,
)
from .classify import (  # noqa: F401 — re-exported for callers
    HOSTED_APIS,
    NO_PROJECT_ROOT,
    UNMARKED_WARNING,
    BoundaryViolation,
    ContentClassification,
    Decision,
    ProviderClassification,
    _checked_declaration,
    _claim_of_the_manifest,
    _claim_of_the_roots,
    _claims_of_the_manifests,
    _claims_of_the_projects,
    _classified_hop,
    _classify_by_path,
    _endpoint_of,
    _host_class_closed,
    _host_of,
    _infer_provider,
    _is_json_document,
    _is_unread,
    _local_on_cascade,
    _local_on_hop,
    _marked_frontmatter,
    _marked_license,
    _opens_with_frontmatter_bytes,
    _refuse_unparsable_urls,
    _refuse_unread_hop,
    _under,
    _url_setting,
    _what_unread_needs,
    _what_would_pass,
    _why_unread,
    classify_built,
    classify_endpoint,
    classify_path,
    classify_provider,
    for_want_of_an_anchor,
    is_licensed_file,
    licensed_etl_frameworks,
    most_guarded_of_the_file,
    unmarked_licensed_catalog,
)
from .decide import (  # noqa: F401 — re-exported for callers
    DEFAULT_CEILINGS,
    ENFORCE_ADVICE,
    UNANCHORED,
    NamedContent,
    _noticed,
    _pairings,
    _party_of,
    _proxy_names,
    agreement_lines,
    cause_of,
    ceilings,
    check,
    enforce,
    licensed_catalogs,
    licensed_state,
    matrix,
    named_content,
    notice_line,
    notify_licensed,
    notify_once,
    refusal_advice,
    report,
    tightened,
)
