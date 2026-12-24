"""The first output budget a long document asks for, chosen from the step (945).

A synthesis, Standard or Procedure used to start at a fixed 32,768 tokens. In
933's first build 41 of 95 calls stopped there, were re-sent at 65,536 or
128,000, and the cut reply was billed in full (product, 933/13333). What a
step will write is measurable before the call: its prompt, which is the
anchored controls' quoted text, and the finished sizes the project's ledger
holds for that kind of document. So the first budget is the next rung of the
re-send ladder (`llm/effort.py`) at or above the larger of those, never below
the site's own budget (product's ruling on 945). The ladder above it is
unchanged, and every escalation is still recorded, so the choice can be
measured.

The prompt stands for the anchors: on 933's syntheses the prompt's tokens and
the cited-id count predict the finished size equally well (r-squared 0.906
each), and the prompt is what every planner already counts.

A Policy is not sized here: it compresses its Standard, and none in 685's or
933's runs stopped at its 4,096.
"""

from __future__ import annotations

import functools
from pathlib import Path

#: Finished output tokens per prompt token, by kind: the q90 of 685's and 933's
#: finished rows on claude-opus-5-5 against each row's read tokens (eng1 on 945):
#: synthesis 0.47 to 1.58 (q90 1.13, 50 rows), Standard 0.48 to 3.06 (q90 2.20,
#: 58), Procedure 1.00 to 3.38 (q90 2.62, 50). The rung above the figure is the
#: margin: from these alone `build --dry-run` over 933 covered all 75 written
#: steps. Re-measure when the prompts or the model change.
RATIO = {"synthesis": 1.15, "standard": 2.2, "procedure": 2.6}
#: The project's own ratio for a kind is read from this many finished rows. Below
#: 11 the q90 below is the largest row (`int(0.9 * n)` is `n - 1` for n of 10 or
#: fewer), and one long document would size every other (1d on PR 948).
LEDGER_ROWS = 11


def kind_of(subject: str | None) -> str | None:
    """The document kind a ledger subject names: `standard/access-control` is a
    Standard. None for anything this module doesn't size."""
    kind = (subject or "").split("/", 1)[0]
    return kind if kind in RATIO else None


def rungs(base: int, ceiling: int | None) -> list[int]:
    """The budgets a reply cut with content climbs from `base`: doubled each time,
    capped at the model's published ceiling, or at `RETRY_CEILING` where none is
    known, as `effort._next_budget` climbs them."""
    from .effort import RETRY_CEILING, RETRY_FACTOR

    top = ceiling or max(base, RETRY_CEILING)
    ladder = [min(base, top)]
    while ladder[-1] < top:
        ladder.append(min(ladder[-1] * RETRY_FACTOR, top))
    return ladder


def _finished(record) -> bool:
    from .base import TRUNCATION_STOP_REASONS

    stop = (record.stop_reason or "").strip().lower()
    return (
        record.error is None
        and bool(stop)
        and stop not in TRUNCATION_STOP_REASONS
        # A read served wholly from the cache has no uncached input (1d on PR 948).
        and bool((record.input_tokens or 0) + (record.cached_input_tokens or 0))
        and bool(record.output_tokens)
    )


def expected(
    kind: str | None,
    prompt_tokens: int,
    *,
    records=(),
    subject: str | None = None,
    model: str | None = None,
) -> int:
    """What a step of `kind` is expected to write, in tokens: its prompt at the
    kind's ratio, the project's own ratio where its ledger has `LEDGER_ROWS`
    finished rows of the kind (q90, so one long document doesn't size every
    other), and the largest this same subject has finished at; the largest of
    the three. 0 for a kind not sized here."""
    if kind not in RATIO:
        return 0
    rows = [
        r
        for r in records
        if kind_of(r.subject) == kind and (model is None or r.model == model) and _finished(r)
    ]
    ratio = RATIO[kind]
    # A row's `input_tokens` is the part the cache didn't serve (601); the read is both.
    seen = sorted(r.output_tokens / (r.input_tokens + (r.cached_input_tokens or 0)) for r in rows)
    if len(seen) >= LEDGER_ROWS:
        ratio = max(ratio, seen[min(len(seen) - 1, int(0.9 * len(seen)))])
    own = max((r.output_tokens for r in rows if subject and r.subject == subject), default=0)
    return max(int(ratio * prompt_tokens), own)


def choose(
    kind: str | None,
    prompt_tokens: int,
    base: int,
    *,
    ceiling: int | None = None,
    records=(),
    subject: str | None = None,
    model: str | None = None,
) -> int:
    """The first budget for a step: the lowest rung from `base` at or above what it
    is expected to write, or the top rung when none is. `base` for a kind not
    sized here."""
    need = expected(kind, prompt_tokens, records=records, subject=subject, model=model)
    ladder = rungs(base, ceiling)
    return next((rung for rung in ladder if rung >= need), ladder[-1])


def _records(path: Path):
    """The ledger at `path`, read once while it is unchanged: `build` plans every
    step from it."""
    try:
        stat = path.stat()
    except OSError:
        return ()
    return _read(str(path), stat.st_mtime_ns, stat.st_size)


@functools.lru_cache(maxsize=4)
def _read(path: str, _mtime_ns: int, _size: int):
    from . import ledger

    return tuple(ledger.load(Path(path)))


def ledger_records(config: dict):
    """The rows of the ledger `config` names, read once while the file is unchanged."""
    from . import ledger

    return _records(ledger.ledger_path(config))


def _model(config: dict) -> str | None:
    # A cascade names no top-level model: no ceiling and every row of the kind. A model
    # of the wrong shape is the settings check's to name, so it is read as none here.
    block = (config or {}).get("llm") or {}
    model = block.get("model") if isinstance(block, dict) else None
    return model if isinstance(model, str) else None


def _readable(config: dict) -> bool:
    """Whether `config`'s `llm:` block can be read here: a mapping whose `model`, if it
    names one, is a string. A command sizes its request before its settings check runs,
    and a block or a model of the wrong shape is that check's to name, with its own exit
    (quality on PR 948)."""
    block = (config or {}).get("llm") or {}
    return isinstance(block, dict) and isinstance(block.get("model") or "", str)


def _ceiling(model: str | None) -> int | None:
    """The model's published ceiling, looked up without LiteLLM's banner for a model it
    can't place: a command sizes its request before a spend refusal, and the refusal is
    the first thing on stderr (quality on PR 948). The lookup is cached, so a provider
    asking later gets the same answer."""
    import contextlib
    import io

    from .ceiling import published_output_ceiling

    if not model:
        return None
    with contextlib.redirect_stderr(io.StringIO()):
        return published_output_ceiling(model)


def _config_ceiling(config: dict) -> int | None:
    """The ceiling the provider `config` builds would state for itself.

    A server on this machine (`local` or `openai-compat` at a loopback
    `base_url`) is never looked up: `OpenAICompatProvider.max_output_tokens`
    answers None for it, whatever its model is called, and so does this,
    without importing LiteLLM, which took 6 to 9 s of a 15 s `plan` on one
    core (eng1 on 1005). Every other provider asks `_ceiling` by its model."""
    from .boundary import is_loopback

    block = (config or {}).get("llm") or {}
    if (
        isinstance(block, dict)
        and block.get("provider") in ("openai-compat", "local")
        and isinstance(block.get("base_url"), str)
        and is_loopback(block["base_url"])
    ):
        return None
    return _ceiling(_model(config))


def forecast(config: dict, subject: str, prompt_tokens: int) -> int:
    """`expected` for the step that writes `subject` under `config`: what `build`
    stands in for a document not yet written where the next tier's prompt
    quotes it. Its budget would stand in at the most it could be, and the next
    tier would plan the rung above that before a word of it exists."""
    if not _readable(config):
        return 0
    return expected(
        kind_of(subject),
        prompt_tokens,
        records=ledger_records(config),
        subject=subject,
        model=_model(config),
    )


def planned(config: dict, subject: str, prompt_tokens: int, base: int) -> int:
    """`choose` for the step that writes `subject` under `config`: its ledger, and
    the configured model's ceiling. What a command plans its spend from and sends,
    and what `build` prints: one rule for the three. The figure is one only where
    the prompt is: a synthesis's (`build` reads it from `synthesize --inputs-only`).
    For a Standard or a Procedure `build` rebuilds the prompt from the files on disk
    and `generate` sizes the one it sends; on 933 their rungs agreed on 67 of 75
    steps (eng2 on PR 948)."""
    kind = kind_of(subject)
    if kind is None or not _readable(config):
        return base
    model = _model(config)
    return choose(
        kind,
        prompt_tokens,
        base,
        ceiling=_config_ceiling(config),
        records=ledger_records(config),
        subject=subject,
        model=model,
    )
