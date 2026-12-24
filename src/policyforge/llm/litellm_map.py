"""The one way PolicyForge imports LiteLLM: on its bundled model map, with our overrides (#79).

**Why:** LiteLLM downloads a newer model map from raw.githubusercontent.com
when it is imported, unless `LITELLM_LOCAL_MODEL_COST_MAP=True`, in which
case it uses the map bundled with the installed package. The test suite has
always set the variable (`tests/conftest.py`, #31) and the product never did.
So every price and output ceiling a user saw came from a table downloaded
that day, which no test read. Measured on #79 with LiteLLM 1.103.0: glm-5.3-flash
at $0.50/M output fetched and $0.30/M bundled; opus via OpenRouter priced
fetched, unpriced bundled. The download is also an outbound request that
`llm/boundary/` doesn't govern, made on every run, including a run whose
licensed content is local-only.

**The rule (80's ruling on #79, 1727):** `load()` sets the variable, then
imports LiteLLM, then registers `OVERRIDES`. Every module under `src/` that
needs LiteLLM calls `load()`; none imports it directly, and
`tests/test_litellm_map.py` fails if one does. The variable is set
unconditionally, as `conftest.py` sets it: a `False` in the user's
environment doesn't turn the download back on.

**What it costs:** the bundled map ages with the LiteLLM version, and prices
move when the lock is bumped, which is a reviewed change. Where the bundled map
is wrong or silent for a model we name, `OVERRIDES` corrects it, with its
source and the date it was read. Where a newer LiteLLM's map has dropped a
model we name, `HELD` keeps the lock's figures for it (1087). The table is
re-read at each minor release (on the cut checklist); nothing goes red on a
date alone.

**What it cannot do:** pin a map, or stop LiteLLM's `.env` load, for a
process that imported LiteLLM before PolicyForge did. Both variables are
read once, at LiteLLM's first import.
"""

from __future__ import annotations

import inspect
import logging
import os
import sys
from importlib import metadata

#: LiteLLM's own switches for what it would otherwise fetch on its own, set by
#: `load()` to its bundled copy where the operator hasn't set it (1095, product's
#: ruling 17454 under 17401's invariant: PolicyForge contacts no host the operator
#: didn't configure). Measured with no switch set and the beta-header table's
#: address pointed at a loopback listener: on 1.113.5, one call through
#: `anthropic/`, `azure_ai/`, Bedrock's invoke route or `vertex_ai/` fetched the
#: table, and Bedrock's converse route fetched nothing. On 1.103.1 none of
#: `anthropic/`, `azure_ai/` or the two Bedrock routes fetched it; its `vertex_ai/`
#: needs `google-cloud-aiplatform`, which PolicyForge doesn't install, and stopped
#: before sending.
#:
#: - `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS`: the table above, read the first time a
#:   Claude route needs it.
#: - `LITELLM_OFFLINE_MODE`: from 1.113.5, LiteLLM's switch for what it fetches on
#:   its own rather than from a destination the operator configured (its
#:   docstring). The table above checks it, and so does a HuggingFace tokenizer
#:   download, whose model is then counted with tiktoken. 1.103.1 doesn't read it.
#: - `LITELLM_LOCAL_BLOG_POSTS`, `LITELLM_LOCAL_POLICY_TEMPLATES` and
#:   `LITELLM_LOCAL_AUTOROUTER_PRESETS`: read only by the endpoints of LiteLLM's
#:   proxy server (`litellm/proxy/`), which PolicyForge doesn't run. Set anyway,
#:   so the set stays the whole of what LiteLLM reads.
#:
#: An operator's value is kept, an empty one included; the beta-header manager and
#: offline mode read any value but "true" (any case) as off. **The two switches
#: overlap from 1.113.5:** its manager keeps the table local while either is on, so
#: with `LITELLM_OFFLINE_MODE` left to `load()`, turning only the beta switch off
#: changes nothing there, where on 1.103.1 it fetches the table. An operator who
#: wants the table fetched sets both to false (eng4's finding on PR 1099). The
#: operator sets them in the environment PolicyForge starts in: the project's
#: `.env` supplies only the names `config.dotenv_names` derives, none of these,
#: and LiteLLM's own `.env` load is off (`LITELLM_MODE` below; eng1's finding).
#:
#: `LITELLM_LOCAL_MODEL_COST_MAP` is set separately, overriding the operator's value
#: (the rule in the module docstring). `tests/test_litellm_local_switches.py` reads
#: the installed LiteLLM for every such name, so one a later version adds turns it
#: red.
LOCAL_SWITCHES = (
    "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS",
    "LITELLM_OFFLINE_MODE",
    "LITELLM_LOCAL_BLOG_POSTS",
    "LITELLM_LOCAL_POLICY_TEMPLATES",
    "LITELLM_LOCAL_AUTOROUTER_PRESETS",
)

#: LiteLLM's names for a per-token price. Kept out of the table's literals:
#: bandit reads any "*token" key beside a number as a hardcoded password.
_IN, _OUT = "input_cost_per_token", "output_cost_per_token"


def _per_million(input_usd: float, output_usd: float, **info) -> dict:
    """A LiteLLM map entry from prices in dollars per million tokens, the unit
    OpenRouter lists them in, so each figure reads against its source as is."""
    return {_IN: input_usd / 1e6, _OUT: output_usd / 1e6, **info}


#: The provider's list figures for models PolicyForge names, where LiteLLM's map
#: has omitted a figure or had it lower. Keyed as LiteLLM keys them. Each entry
#: carries where its figures came from, the day they were read, and what the
#: bundled map said at that review (`was`). Its `litellm` value holds the LIST
#: figures (and, for a model the map lacks, the fields LiteLLM needs to route it).
#:
#: **The rule (80's ruling on #110), per price component:** the estimate is the
#: HIGHER of the map's figure and the provider's list price as read at the
#: review. An estimate below what the user will pay is the harmful direction,
#: so the map can't simply win. But a high the provider has since abandoned
#: (DeepSeek's) only makes the re-send notice noise.
#:
#: **Applied at load, against the map in use** (80's ruling on #244): `load()`
#: compares each list figure with the figure in `litellm.model_cost` after the
#: import, whichever map that is, and registers only where the list is higher
#: (`effective`). Applied once by hand against 1.103.0's map and frozen, the
#: rule became a price CUT on LiteLLM 1.104.0, whose map rose above our list
#: for glm's and kimi's output (b5 measured it on #244).
#:
#: Source: OpenRouter's public model list, https://openrouter.ai/api/v1/models
#: (`pricing.prompt`, `pricing.completion`, `top_provider.max_completion_tokens`),
#: re-read 2026-10-03 16:54 CDT by b5 on #110, sha256
#: a4590112de0ab775493a337df38b2fcd2563b26738e9141beebb8db6a4fb0eb4.
#: The bundled map is LiteLLM 1.103.0's.
#:
#: `varies` records every reading taken where the list price moved, so the next
#: reviewer sees the volatility, and the re-send notice says the figure is soft.
#: Deleted at that review, because the bundled figure is at or above the list on
#: every component, with their readings kept here:
#:   deepseek-v4-flash  $0.0763/$0.1526 (09-29 17:45), $0.14/$0.28 (09-29 19:38),
#:                      $0.042/$0.084 (10-02, 9b), $0.028/$0.056 (10-03 16:08, 1d;
#:                      and 16:54, b5); bundled $0.03724/$0.07448, 384,000 out.
#:   deepseek-v4-pro    $0.915936/$1.831872 (09-29 17:45), $0.95526/$1.91052 (09-29
#:                      19:38), $0.2088/$0.4176 (10-02, 9b; 10-03 16:08, 1d; 16:54,
#:                      b5); bundled $0.422298/$0.844596, 384,000 out.
#:
#: Reviewed at each minor release: re-read the source, apply the rule, and let
#: `tests/test_litellm_map.py` say whether each entry still corrects something.
OVERRIDES: dict[str, dict] = {
    "openrouter/anthropic/claude-opus-5.5": {
        "source": "OpenRouter model list",
        "as_of": "2026-10-03",
        "was": "absent (get_model_info fell back to Anthropic's entry: 64,000 out, no price)",
        "litellm": _per_million(
            4, 20, max_output_tokens=128000, litellm_provider="openrouter", mode="chat"
        ),
    },
    "openrouter/z-ai/glm-5.3-flash": {
        "source": "OpenRouter model list",
        "as_of": "2026-10-03",
        "was": "$0.09/M in, $0.30/M out; 131,072 out",
        "litellm": _per_million(0.15, 0.50, max_output_tokens=943717),
    },
    "openrouter/moonshotai/kimi-k3": {
        "source": "OpenRouter model list",
        "as_of": "2026-10-03",
        "was": "$1.70/M in, $8.50/M out; 943,718 out",
        "varies": (
            "$3/$15 (09-29); $2.70/$13.50 (10-02, 9b); $0.72/$13 (10-03 16:08 CDT, 1d); "
            "$0.639/$13 (10-03 16:54 CDT, b5); $0.499 in (10-03 19:46-19:47 CDT, 1d and ba "
            "on #185). Input stays bundled ($1.70, above the list)"
        ),
        # Output only: the list's $13/M is above the bundled $8.50/M; its input
        # ($0.639/M) is below the bundled $1.70/M, so the bundled figure stands.
        "litellm": {_OUT: 13 / 1e6},
    },
    # Read 2026-10-25 from https://openrouter.ai/api/v1/models by ag (sha256
    # 121e639a36a24b962698f183607b17b1c76ddb4acac470c37ad7dd9212029e6c) and at
    # 16:13 CDT by b5 (sha256
    # 6fe5d30d3530be7bb980d492a703abf36f4cdad0a4ddb57c7ef6d971690a48de):
    # `pricing.prompt` "0.000002", `pricing.input_cache_write` "0.0000025",
    # `pricing.input_cache_read` "0.0000002", `pricing.completion` "0.00001",
    # `top_provider.max_completion_tokens` 128000 (#539). Input is the cache-write
    # $2.50/M, not the prompt $2/M: it is what OpenRouter bills for each input
    # token not read from cache, on all 51 such rows of the ledgers of 240's
    # epoch 26 and of 200/7545 (b5 measured it on #539), and the rule above takes
    # what the user pays (product on #539: the billed rate governs, and `source`
    # says so). Not modeled: the cache-read discount (an estimate above the
    # bill) and the list's higher tier from 272,000 prompt tokens ($4/M in,
    # $15/M out). Keyed as `openai/gpt-6-sol` (the spec's key and the second key
    # `escalation._price` tries for `openrouter/openai/gpt-6-sol`).
    "openai/gpt-6-sol": {
        "source": (
            "OpenRouter's billed rates, measured on 51 ledger rows; "
            "maximum output from its model list"
        ),
        "as_of": "2026-10-25",
        "was": "absent",
        "litellm": _per_million(
            2.5, 10, max_output_tokens=128000, litellm_provider="openrouter", mode="chat"
        ),
    },
    # Anthropic's own list, not OpenRouter's, read 2026-11-01 by eng1 on 685: its
    # pricing page gives Claude Opus 5.5 $4/M input, $5/M five-minute cache write,
    # $0.20/M cache hit and $20/M output, and its models overview gives the API id
    # `claude-opus-5-5` and a synchronous maximum of 128K output tokens. This is
    # the id `provider: anthropic` sends, and `escalation._price` also finds it for
    # `anthropic/claude-opus-5-5`. Not modeled: the batch discount (an estimate
    # above the bill) and `inference_geo: "us"` at 1.1x (below it, and nothing here
    # sends that). Read from the page: no direct-billed row has been measured yet.
    "claude-opus-5-5": {
        "source": "Anthropic's pricing page and models overview",
        "as_of": "2026-11-01",
        "was": "absent (get_model_info fell back to Anthropic's entry: 64,000 out, no price)",
        "litellm": _per_million(
            4,
            20,
            cache_read_input_token_cost=0.2 / 1e6,
            cache_creation_input_token_cost=5 / 1e6,
            max_output_tokens=128000,
            litellm_provider="anthropic",
            mode="chat",
        ),
    },
}

#: LiteLLM 1.103.1's bundled figures (the CI lock's wheel, sha256 133523f2...,
#: read from `model_prices_and_context_window_backup.json` on 2026-12-16 by
#: eng5 on 1087) for models PolicyForge names whose row a later LiteLLM dropped:
#: 1.113.5's map has none of these four keys. `get_model_info` then gave glm-5.3
#: and kimi-k3 no price and no maximum, and OpenRouter's sonnet-5 64,000 out
#: from a fallback that isn't a reading of sonnet-5 at all, against 128,000.
#:
#: **Registered only where the map in use lacks the field**, and where
#: `OVERRIDES` didn't register its own: a held figure is not a list price, so a
#: map that has the row, higher or lower, stands. A LiteLLM that drops a row
#: then changes nothing for these models, and `basis()` names this table, not
#: LiteLLM's, for each held figure. Only the fields the product reads: price,
#: cache prices, output ceiling, and what LiteLLM needs to route the model.
#:
#: Re-read at each lock bump: `tests/test_litellm_map.py` fails on the lock's
#: version when a held figure is no longer the lock map's own.
HELD_SOURCE = (
    "LiteLLM 1.103.1's bundled table, the CI lock's, held for a LiteLLM whose map lacks the model"
)
HELD_AS_OF = "2026-12-16"
_ROUTE = {"litellm_provider": "openrouter", "mode": "chat"}
HELD: dict[str, dict] = {
    "openrouter/anthropic/claude-sonnet-5": _per_million(
        2,
        10,
        cache_read_input_token_cost=0.2 / 1e6,
        cache_creation_input_token_cost=2.5 / 1e6,
        max_output_tokens=128000,
        **_ROUTE,
    ),
    "openrouter/z-ai/glm-5.3": _per_million(
        0.896, 2.816, cache_read_input_token_cost=0.1664 / 1e6, max_output_tokens=131072, **_ROUTE
    ),
    "openrouter/z-ai/glm-5.3-flash": _per_million(
        0.09, 0.30, cache_read_input_token_cost=0.018 / 1e6, max_output_tokens=131072, **_ROUTE
    ),
    "openrouter/moonshotai/kimi-k3": _per_million(
        1.70, 8.50, cache_read_input_token_cost=0.17 / 1e6, max_output_tokens=943718, **_ROUTE
    ),
}

#: The components the rule takes the higher of. The output ceiling is one too:
#: a lower ceiling than the provider allows only makes a re-send ask for less.
_COMPONENTS = (_IN, _OUT, "max_output_tokens")


def effective(listed: dict, in_map: dict | None) -> dict:
    """What to register for one model: each list figure that is HIGHER than
    the map's for that component, or that the map lacks (80's rule on #110,
    applied to the map in use, #244). A field that isn't a component (the
    `litellm_provider` and `mode` a model outside the map needs) is kept only
    where the map has none. An empty result means the map's figures stand."""
    in_map = in_map or {}
    corrections = {}
    for field, value in listed.items():
        if field in _COMPONENTS:
            theirs = in_map.get(field)
            if theirs is None or value > theirs:
                corrections[field] = value
        elif field not in in_map:
            corrections[field] = value
    return corrections


#: None until `load()` has run; then {model: the fields it registered}. A model
#: whose list figures no longer beat the map registers nothing and isn't here.
_registered: dict | None = None


def held_fields(in_map: dict | None, held: dict, registered: dict) -> dict:
    """The `HELD` figures to register for one model: each the map in use
    lacks and `OVERRIDES` didn't register (`registered`). A field the
    entry's `OVERRIDES` list names is never held: the list registers it
    where the map lacks it, and where the map has it the map's stands. So a
    registered field is held exactly when `HELD` has it and the list doesn't
    (`_from_held`)."""
    in_map = in_map or {}
    return {f: v for f, v in held.items() if f not in in_map and f not in registered}


#: Which figures in a map are ours (#251). `register_model` writes into
#: `litellm.model_cost` in place, so after a first `load()` the map holds our
#: figures; a second `load()` (after `_registered` is reset) that compared the
#: list with it would find nothing to correct, and `basis()` would name
#: LiteLLM's table for a figure that is ours. So, for EVERY map object read
#: (not only the last: a stand-in map in between must not cost the real one
#: its record, 9b on PR 290), one entry `(map, first_seen, written)`: the
#: figures each `OVERRIDES` model had when that map was first read, and
#: exactly what `load()` wrote into it. Neither is overwritten afterwards.
#: Holding the map keeps its identity from being reused while recorded.
_records: list[tuple[dict, dict[str, dict], dict[str, dict]]] = []


def _record(table: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    """`(first_seen, written)` for `table`, made on its first sight."""
    for seen, first, written in _records:
        if seen is table:
            return first, written
    first = {key: dict(table.get(key) or {}) for key in (*OVERRIDES, *HELD)}
    written: dict[str, dict] = {}
    _records.append((table, first, written))
    return first, written


def _map_figures(key: str, table: dict) -> dict:
    """The map's own figures for `key`: what `table` holds now, except a
    figure equal to the one `load()` wrote there, which is the map's as first
    seen (or none, if the map lacked it). A figure anyone else changed is the
    map's, as the rule on #244 requires: the map in memory, whichever won."""
    first_seen, written = _record(table)
    ours = written.get(key, {})
    first = first_seen.get(key, {})
    figures = {}
    for field, value in (table.get(key) or {}).items():
        if field in ours and value == ours[field]:
            if field in first:
                figures[field] = first[field]
        else:
            figures[field] = value
    return figures


def load():
    """LiteLLM, on its bundled map, with each `OVERRIDES` list figure
    registered where it's higher than the map's (`effective`).

    The rule reads `litellm.model_cost` AFTER the import: the map LiteLLM
    actually loaded, which is what `escalation._price` then reads. That is the
    bundled map whenever PolicyForge imports LiteLLM first, and whatever map an
    earlier importer loaded otherwise (80's condition on #244).

    Raises ImportError when LiteLLM isn't installed, exactly as `import
    litellm` would, so callers keep their own fallbacks. Before the import,
    `tiktoken_files.prepare` points LiteLLM at tokenizer files that match
    tiktoken's hashes and refuses tiktoken's fetches (1092); a file with no
    such copy raises later, when LiteLLM first counts.
    """
    global _registered
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    # LiteLLM reads the whole `.env` it finds above its own package into
    # os.environ at import, unless LITELLM_MODE is other than DEV. That
    # load would undo `config.load_project_dotenv`, which takes only the
    # names PolicyForge reads (product on PR 682). Set unconditionally,
    # like the map variable; LiteLLM reads it for nothing else outside
    # its proxy server (1.103.0).
    os.environ["LITELLM_MODE"] = "PRODUCTION"
    # LiteLLM's other fetches of its own, each to its bundled copy; a value the
    # operator set is kept, and from 1.113.5 offline mode overlaps the beta switch
    # (`LOCAL_SWITCHES`, 1095). LiteLLM reads these when it
    # would fetch, not at import, so they hold for a process that imported it first.
    for name in LOCAL_SWITCHES:
        os.environ.setdefault(name, "True")
    # LiteLLM loads a tokenizer when it first counts; on Windows its bundled
    # files fail tiktoken's hash and tiktoken would fetch them (1092).
    from .tiktoken_files import prepare

    prepare()
    import litellm

    if _registered is None:
        table = getattr(litellm, "model_cost", None)
        if table is None:
            table = {}
        # Noted before anything is registered into it, on this map's first
        # sight (#251).
        _, written = _record(table)
        corrections = {}
        for key in dict.fromkeys((*OVERRIDES, *HELD)):
            in_map = _map_figures(key, table)
            fields = effective(OVERRIDES[key]["litellm"], in_map) if key in OVERRIDES else {}
            kept = held_fields(in_map, HELD.get(key, {}), fields)
            if fields or kept:
                corrections[key] = {**fields, **kept}
        if corrections:
            # register_model warns, per entry, that a model outside the bundled
            # map has no cache pricing. That is true and not about this run.
            quiet = logging.getLogger("LiteLLM")
            level = quiet.level
            quiet.setLevel(logging.ERROR)
            try:
                _register(litellm, table, corrections)
            finally:
                quiet.setLevel(level)
            for key, fields in corrections.items():
                written.setdefault(key, {}).update(fields)
        _registered = corrections
    return litellm


def _from_held(key: str, field: str) -> bool:
    """Whether `load()` registered `field` of `key` from `HELD` (see `held_fields`)."""
    return field in HELD.get(key, {}) and field not in OVERRIDES.get(key, {}).get("litellm", {})


def _provider(key: str, fields: dict, table: dict) -> str | None:
    """The provider a registration of `key` belongs to: the one it names,
    else its map row's, else its route prefix (`openrouter/...`)."""
    named = fields.get("litellm_provider") or (table.get(key) or {}).get("litellm_provider")
    return named or (key.split("/", 1)[0] if "/" in key else None)


def _register(litellm, table: dict, corrections: dict[str, dict]) -> None:
    """`register_model(corrections)`, touching no row but the keys it names.

    LiteLLM 1.113.5's `register_model`, called without a provider, matches a
    key against the map's rows for any provider: our `openai/gpt-6-sol`
    (OpenRouter's billed rate) was merged into its direct-OpenAI `gpt-6-sol`
    row, which then priced direct OpenAI at OpenRouter's rate, raised in
    `get_model_info`, and left `openrouter/openai/gpt-6-sol` with no ceiling
    (eng5 on 1087). So each provider's entries are registered with
    `custom_llm_provider` where LiteLLM takes it (1.103.1 doesn't). Then,
    whichever LiteLLM ran: a row of the same model name that changed is put
    back as it was, and a key that doesn't read back our figures is written
    with them, so what `basis()` names is what the map holds."""
    tails = {key.rsplit("/", 1)[-1] for key in corrections}
    near = {
        key: dict(row)
        for key, row in table.items()
        if key not in corrections and key.rsplit("/", 1)[-1] in tails
    }
    if "custom_llm_provider" in inspect.signature(litellm.register_model).parameters:
        groups: dict[str | None, dict[str, dict]] = {}
        for key, fields in corrections.items():
            groups.setdefault(_provider(key, fields, table), {})[key] = fields
        for provider, group in groups.items():
            litellm.register_model(group, custom_llm_provider=provider)
    else:
        litellm.register_model(corrections)
    for key, row in near.items():
        if table.get(key) != row:
            table[key] = row
    for key, fields in corrections.items():
        row = table.get(key)
        if row is None or any(row.get(f) != v for f, v in fields.items()):
            table[key] = {**(row or {}), **fields}


#: The components a price is built from, in the order `basis` names them.
_PARTS = (("input", _IN), ("output", _OUT), ("output ceiling", "max_output_tokens"))


def basis(key: str | None) -> str:
    """Where the map figures for `key` come from, in words a user can check.

    **Per component** (80's wording on #247): the price rule picks input,
    output and the output ceiling one by one (#110, at load since #244), so
    one model's figures can come from two places. A user checking a figure
    against the source we name must find it there. So:

    - every component from one source: that source, once;
    - mixed: each source with the components it holds, grouped, in the
      order input, output, output ceiling (a group placed by its first
      component), e.g. `input: PolicyForge's override table (…); output and
      output ceiling: LiteLLM 1.104.0's bundled table`.

    A component is ours exactly when `load()` registered it; any other the
    map has of its own (`_map_figures`: the map in memory, less what `load()`
    wrote into it, #251) is the map's. A component neither holds isn't named.
    """
    table = f"LiteLLM {_version()}'s bundled table"
    entry = OVERRIDES.get(key or "")
    ours = (_registered or {}).get(key or "", {}) if entry or key in HELD else {}
    if not ours:
        return table
    kept = f"PolicyForge's override table ({HELD_SOURCE}, as of {HELD_AS_OF})"
    if entry:
        # A price that has moved between readings is soft; say so (80, #110).
        soft = "; this provider's price has varied" if entry.get("varies") else ""
        override = f"PolicyForge's override table ({entry['source']}, as of {entry['as_of']}{soft})"
    else:
        override = kept
    in_map = _map_figures(key, getattr(sys.modules.get("litellm"), "model_cost", None) or {})
    groups: dict[str, list[str]] = {}
    for name, field in _PARTS:
        if field in ours and _from_held(key, field):
            groups.setdefault(kept, []).append(name)
        elif field in ours:
            groups.setdefault(override, []).append(name)
        elif field in in_map:
            groups.setdefault(table, []).append(name)
    if len(groups) <= 1:
        return next(iter(groups), override)
    # Mixed: at most two of the three share a source, so "a and b" suffices.
    # Held, listed and bundled can each hold one: three groups of one.
    return "; ".join(f"{' and '.join(names)}: {source}" for source, names in groups.items())


def _version() -> str:
    try:
        return metadata.version("litellm")
    except metadata.PackageNotFoundError:
        return "?"
