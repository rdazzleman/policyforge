"""What `llm-check` last found, kept so `plan` can name the check (1017).

`llm-check` writes this record on every check it makes, passed or failed.
`plan` reads it and names `llm-check` as a step when the record is missing,
when the `llm:` block has changed since it was written, or when the last
check failed. The console's Provider page saves a new `llm:` block and asks
the plan what is stale; without a record the check is the one thing a
changed provider needs and the plan could not name.

**What the record holds:**
- a sha256 of the `llm:` block as configured;
- the provider and model names;
- the names of the environment variables the key is read from;
- the verdict, from `VERDICTS`, and the time.

It never holds the key, any part of it, or its length, nor a hash of it.
An `api_key_env` is listed, hashed and said only when it is a name some
variable has now, or the provider's own default name (`sayable`): any other
value may be the key itself, pasted where its name goes, whatever its shape
(quality, 1018/15808). Nor does it hold anything the provider sent back.
A failed check records the exception's type name only. Its message is
never recorded: a gateway's 401 body can echo the key it was sent. A wrong
word records `wrong-word`, never the reply.

**What it can't see:** a new key value under the same variable name. The
block's hash and the variable's name are unchanged, so a passing record
still reads as passing. So whoever writes a key's value retires the record
(`retire`, the `llm-check-retire` command; 1017/15788): the console's
Provider page when its Save wrote the key store, a person who edited `.env`.
A retired record keeps what the check found and says why it was retired, as
a word from `RETIRED_REASONS`, never a value. `plan` names the check on a
retired record as it does with no record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

#: Where the record is written: beside the reports, under `output/`. Read at
#: call time, so a test can point it elsewhere.
RECORD_PATH = Path("output/reports/llm-check.json")
COMMAND = "llm-check"

#: The provider answered with the one word asked for.
OK = "ok"
#: The provider answered, with something other than that word.
WRONG_WORD = "wrong-word"
#: The request raised: a refused key, an unknown model, a gateway's error.
FAILED = "failed"
#: The provider could not be built from the block.
NOT_BUILT = "not-built"
VERDICTS = (OK, WRONG_WORD, FAILED, NOT_BUILT)

#: What stands, in what is hashed, for an `api_key_env` that is not said.
UNSAID = "<a name no variable has>"
HALVES = ("primary", "escalate_to")

#: A key's value was written (the console's Provider page, on a Save that
#: wrote the key store).
KEY_WRITTEN = "key-written"
#: A person retired the record, after editing `.env` or the shell.
BY_HAND = "by-hand"
#: Why a record may be retired: words, never a value.
RETIRED_REASONS = (KEY_WRITTEN, BY_HAND)
#: The fields `write` writes in a record's report; `retire` writes these
#: and `retired`, each as `write` would.
REPORT_FIELDS = ("provider", "model", "key_variables", "verdict", "error_type")


def sayable(value: object, provider: object) -> bool:
    """Whether an `api_key_env` of `value`, under `provider`, may be listed,
    hashed or said: it is the provider's own default name, or a variable of
    that name is set now (empty or not), in the shell or from `.env`.

    Decided by what the value is, not by its shape (quality, 1018/15808): a
    key of letters, digits and `_` looks like a name. A key pasted where its
    name goes is neither the default nor any variable's name. Read after
    `.env` is loaded, as `get_provider` loads it, so the plan and the check
    decide alike."""
    from policyforge.llm.base import default_key_variable

    if not isinstance(value, str) or not value:
        return False
    return value == default_key_variable(provider) or value in os.environ


def _is_set(value: object) -> bool:
    """Whether an `api_key_env` is set: null and blank are not, as
    `base._key_variable` reads them, and the provider's default applies."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def _settings(llm: object, where: str = "llm"):
    """Each `(path, value, provider)` of an `api_key_env` set in `llm`, a
    cascade's halves included."""
    if not isinstance(llm, dict):
        return
    if llm.get("provider") == "cascade":
        for half in HALVES:
            yield from _settings(llm.get(half), f"{where}.{half}")
        return
    value = llm.get("api_key_env")
    if _is_set(value):
        yield f"{where}.api_key_env", value, llm.get("provider")


def unsaid_settings(llm: object) -> list[str]:
    """The paths (`llm.api_key_env`, `llm.primary.api_key_env`...) of the
    `api_key_env` settings that are not `sayable`. Paths, never values."""
    return [path for path, value, provider in _settings(llm) if not sayable(value, provider)]


def _unsaid_values(llm: object) -> set[str]:
    """The values not said, as `credential_names` spells them (`str`): a key
    pasted as a YAML number is listed there as its digits."""
    return {str(value) for _, value, provider in _settings(llm) if not sayable(value, provider)}


def _said_only(llm: object) -> object:
    """`llm` with each `api_key_env` that is not `sayable` replaced by
    `UNSAID`, a cascade's halves included: what is hashed holds nothing of
    a key pasted there."""
    if not isinstance(llm, dict):
        return llm
    out = {key: (_said_only(value) if key in HALVES else value) for key, value in llm.items()}
    value = llm.get("api_key_env")
    if _is_set(value) and not sayable(value, llm.get("provider")):
        out["api_key_env"] = UNSAID
    return out


def block_digest(llm: object) -> str:
    """The sha256 of the `llm:` block, its keys sorted: the same block
    reads the same however its file orders it. An `api_key_env` that is not
    `sayable` is hashed as `UNSAID`, never as written."""
    text = json.dumps(_said_only(llm), sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def inputs_of(llm: object) -> dict[str, str]:
    """What the record is stamped with, and what `plan` compares: the block's
    hash alone. Nothing in it is the key, or derived from the key."""
    return {"llm": block_digest(llm)}


def key_variables(llm: object) -> list[str]:
    """The names of the variables the configured provider reads its key from
    (`base.credential_names`), sorted. Endpoint names are not keys and are
    left out: LiteLLM lists `OLLAMA_API_BASE` for an `ollama_chat/` model.
    So is an `api_key_env` that is not `sayable`: it may be the key itself,
    and `unsaid_settings` names its setting instead.
    Under LiteLLM, a name LiteLLM reads for itself is listed only while
    it is unset (`credential_names` says why)."""
    from policyforge.llm.base import credential_names
    from policyforge.llm.boundary import is_endpoint_name

    unsaid = _unsaid_values(llm)
    return sorted(
        name
        for name in credential_names(llm if isinstance(llm, dict) else None)
        if name not in unsaid and not is_endpoint_name(name)
    )


def unset_key_variables(llm: object) -> list[str]:
    """The key variables that are unset or empty now. A check with one of
    these would fail before any answer, so `plan` holds it and prices nothing."""
    return [name for name in key_variables(llm) if not os.environ.get(name)]


def model_of(llm: object) -> str | None:
    """The model the block names, or a cascade's hops joined by `->`."""
    if not isinstance(llm, dict):
        return None
    if llm.get("provider") == "cascade":
        hops = [model_of(llm.get(half)) for half in ("primary", "escalate_to")]
        return " -> ".join(str(hop) for hop in hops)
    model = llm.get("model")
    return str(model) if model is not None else None


def write(llm: object, verdict: str, *, error_type: str | None = None) -> Path:
    """Write the record for a check of `llm` that found `verdict`. Returns
    the path written. Nothing passed in is free text from a provider:
    `error_type` is an exception's class name."""
    from policyforge.reports import write_report

    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, not {verdict!r}")
    if error_type is not None and not error_type.isidentifier():
        raise ValueError("error_type is an exception's class name")
    document = {
        "provider": llm.get("provider") if isinstance(llm, dict) else None,
        "model": model_of(llm),
        "key_variables": key_variables(llm),
        "verdict": verdict,
        "error_type": error_type,
    }
    path = Path(RECORD_PATH)
    write_report(path, COMMAND, document, inputs_of(llm))
    return path


#: A block's hash as `inputs_of` writes it.
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _kept_inputs(header: dict, llm: object) -> dict[str, str] | None:
    """The `inputs` a retired record is stamped with: the ones its stamp
    (`inputs_sha256`, what `plan` compares) is the hash of, built rather than
    copied. `inputs_of(llm)` when the stamp is this block's; the file's own
    when they are the one hash `inputs_of` writes and the stamp is theirs (a
    block since changed, which `plan` names already, and would skip again if
    the block went back). None otherwise: then the stamp is not this block's
    and `plan` names the check already (eng4, 1024/15914)."""
    from policyforge.content.inputs import digest

    stamp = header.get("inputs_sha256")
    now = inputs_of(llm)
    if stamp == digest(now):
        return now
    kept = header.get("inputs")
    if (
        isinstance(kept, dict)
        and list(kept) == ["llm"]
        and isinstance(kept["llm"], str)
        and _DIGEST.fullmatch(kept["llm"])
        and stamp == digest(kept)
    ):
        return {"llm": kept["llm"]}
    return None


def retire(reason: str, llm: object) -> Path | None:
    """Mark the record retired for `reason`, from `RETIRED_REASONS`, so `plan`
    names `llm-check` again. `llm` is the configured `llm:` block. Returns
    the path written, or None when there is no record to retire, and only
    when `plan` names the check already: the record is missing or unreadable,
    or its stamp is not this block's hash and its `inputs` are not the one
    hash that stamp is of (`_kept_inputs`).

    A writer, not a check: it reads and writes this one file, builds no
    provider, sends nothing, and loads no `.env`. The record keeps its stamp
    and gains `retired`. Of what the check found, it writes only what
    `write` would write for `llm` (quality, 1024/15911): the verdict and
    error type as `read` takes them; the provider and model where they are
    `llm`'s; and the key variables that `key_variables(llm)` lists. Each
    other value is null, so text a hand put in the file is not written out
    under the engine's stamp, and nothing else in the file is carried over.
    Its time is the retiring's. The next `llm-check` writes a record with no
    `retired`.
    """
    from policyforge.reports import write_report

    if reason not in RETIRED_REASONS:
        raise ValueError(f"reason must be one of {RETIRED_REASONS}, not {reason!r}")
    path = Path(RECORD_PATH)
    found = read()
    if found is None:
        return None
    inputs = _kept_inputs(found.header, llm)
    if inputs is None:
        return None
    provider = llm.get("provider") if isinstance(llm, dict) else None
    model = model_of(llm)
    said = key_variables(llm)
    found_names = found.report.get("key_variables")
    report = {
        "provider": provider if found.report.get("provider") == provider else None,
        "model": model if found.report.get("model") == model else None,
        "key_variables": (
            sorted(n for n in found_names if isinstance(n, str) and n in said)
            if isinstance(found_names, list)
            else None
        ),
        "verdict": found.verdict,
        "error_type": found.error_type,
        "retired": reason,
    }
    write_report(path, COMMAND, report, inputs)
    return path


@dataclass(frozen=True)
class Found:
    """A record as read back: its header, its verdict, and whether it was
    retired. `retired_for` is the reason when it is one `RETIRED_REASONS`
    knows; a `retired` of any other value still reads as retired."""

    header: dict
    verdict: str | None
    error_type: str | None
    retired: bool = False
    retired_for: str | None = None
    report: dict = field(default_factory=dict, compare=False, repr=False)


def read() -> Found | None:
    """The record at `RECORD_PATH`, or None when it is missing, doesn't
    parse, or has no header."""
    path = Path(RECORD_PATH)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    header = data.get("generated_by") if isinstance(data, dict) else None
    if not isinstance(header, dict):
        return None
    report = data.get("report") if isinstance(data.get("report"), dict) else {}
    verdict = report.get("verdict")
    error_type = report.get("error_type")
    retired = report.get("retired")
    return Found(
        header,
        verdict if verdict in VERDICTS else None,
        error_type if isinstance(error_type, str) and error_type.isidentifier() else None,
        retired is not None,
        retired if retired in RETIRED_REASONS else None,
        report,
    )


def estimate(config: dict):
    """What one check costs at most: one request per hop, each priced at
    the check's output budget (`spend.Estimate`)."""
    from policyforge.llm import spend
    from policyforge.llm.base import CHECK_MAX_TOKENS, CHECK_PROMPT, CHECK_SYSTEM
    from policyforge.llm.boundary import classify_provider

    rates = spend.rates_of(classify_provider(config.get("llm") or {}))
    return spend.Estimate(
        rates, 1, spend.input_tokens_of(CHECK_SYSTEM, CHECK_PROMPT), CHECK_MAX_TOKENS
    )
