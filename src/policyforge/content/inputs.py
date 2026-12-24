"""What a generated document was made from, recorded in the document (392).

`build` skips a step whose inputs have not changed, and it can only do that
if the document says what its inputs were. They are stamped where the
document already carries its provenance, under `generated_by`:

- `inputs_sha256`: one sha256 over the canonical JSON of the step's inputs.
- `inputs`: each input's own hash or version, so a later run can say *which*
  one changed rather than only that something did.

An input is anything that can change the output of a step; the model id is
one (a different model is a different document), and the API key, the
temperature and the budgets are not. This module only builds and hashes the
inputs. It makes no decision: a document without `inputs_sha256` is not
skipped, and nothing here reads one back yet.

The values are strings (hashes, versions, ids) so the block reads the same in
YAML and JSON and compares with `==`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

INPUTS_SHA256 = "inputs_sha256"
INPUTS = "inputs"


def canonical_json(value) -> str:
    """`value` as JSON with sorted keys and no insignificant whitespace, so the
    same content hashes the same whatever order a dict was built in. Non-ASCII
    is kept as written (it is the bytes of the text that are hashed)."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_unsupported
    )


def _unsupported(value):
    # A set or a Path here would hash by its repr and drift between runs;
    # refuse rather than record an input that cannot be compared.
    raise TypeError(f"an input of type {type(value).__name__} has no canonical JSON form")


def digest(value) -> str:
    """The sha256 (hex) of `value`'s canonical JSON."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


#: An input a stamp written before 1.9 holds under its old name (1031). A
#: synthesis's stamp holds the program block's hash, keyed by the block's
#: name; 1.9 renamed the block, so for this release a stamp under the old
#: name is read under the new one, and an upgrade alone makes nothing stale.
#: The stamp is the engine's own record, rewritten under the new name the next
#: time the step runs, so there is nothing for a person to rename and no notice.
RENAMED_INPUTS = {"programme": "program"}


def stamp_matches(recorded_sha: str | None, now: dict) -> bool:
    """Whether `recorded_sha` is the hash of `now`, under today's names or
    under the names a stamp written before 1.9 used."""
    if not recorded_sha:
        return False
    back = {new: old for old, new in RENAMED_INPUTS.items()}
    before = {back.get(key, key): value for key, value in now.items()}
    return recorded_sha in (digest(now), digest(before))


def recorded_under_new_names(recorded: dict) -> dict:
    """A stamp's recorded inputs under today's names, so a change is described
    against the present without naming the rename itself as a change."""
    return {RENAMED_INPUTS.get(key, key): value for key, value in recorded.items()}


def file_digest(path: Path) -> str:
    """The sha256 of a file's bytes with line endings folded to LF, so a
    checkout with Windows line endings hashes the same as one without."""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def drafted_from(org: dict) -> dict:
    """The part of the `org:` block a drafted document is made from: all of it
    but `exceptions`. That key (the exceptions process and its approver) is read
    only by a Standard's canned blocks (537), which `build` and `generate`
    write again whenever the program changes; `load_org_profile` does not
    carry it into any prompt. Digested with the rest, filling in the approver
    would plan a model call for every document of the program to produce the
    text it already has."""
    if not isinstance(org, dict):
        return org
    return {key: value for key, value in org.items() if key != "exceptions"}


def stamp(inputs: dict[str, str]) -> dict:
    """The `generated_by` keys that record `inputs`."""
    return {INPUTS_SHA256: digest(inputs), INPUTS: dict(sorted(inputs.items()))}


def prompt_label(name: str) -> str:
    """`name vN <fingerprint>` for a registered prompt: its declared version
    and the hash of its text, so a reworded prompt that kept its version
    still counts as a change."""
    from policyforge.llm import prompts

    prompts.load_all()
    return prompts.REGISTRY[name].label


def model_of(config: dict) -> str:
    """The configured model id, or "" where none is set."""
    return str((config.get("llm") or {}).get("model") or "")


def synthesis_inputs(
    *,
    entry: dict,
    crosswalk_sha: str,
    requirements: str,
    decisions: dict,
    org: dict,
    program: dict,
    config: dict,
) -> dict[str, str]:
    """The inputs of `synthesize` for one topic.

    `entry` is the topic's own block (name, anchors, owner, cadence, evidence,
    policy), which the caller builds without its `confluence` block: where a
    page is published is not what it says. `decisions` is `{key: Decision-as-dict or None}`: the
    ledger decisions the topic's controls name, an undecided parameter
    contributing its key only. `requirements` is the hash of what the model is
    actually sent (the system prompt and the topic's requirement text, decisions
    applied): a catalog's text edit reaches a topic through it and only through
    it, which the crosswalk's hash (mappings only) cannot carry (1d on PR 525).
    A pin `program.catalogs` declares is not an input (`frameworks.pins.
    without_pins`, 1022): the catalog its fetch writes is, through
    `requirements`.
    """
    from policyforge.frameworks.pins import without_pins

    return {
        "topic": digest(entry),
        "crosswalk": crosswalk_sha,
        "requirements": requirements,
        "decisions": digest(decisions),
        "org": digest(drafted_from(org)),
        "program": digest(without_pins(program)),
        "prompt": prompt_label("synthesis.merge"),
        "model": model_of(config),
    }


def tier_inputs(
    *,
    tier: str,
    sources: dict[str, str],
    org: dict,
    config: dict,
    fan_out: list[dict] | None = None,
) -> dict[str, str]:
    """The inputs of a `generate` tier.

    `sources` is `{name: sha256}` of what the tier is drafted from: the
    synthesis file (all tiers except a grouped Policy), the Standard (a
    Procedure or a single Policy), or each governed Standard (a grouped
    Policy). `org` is the whole `org:` block, which names the organization,
    its industry and the teams and vendors the roles are filled from.
    """
    prompt = {
        "standard": "generate.standard",
        "procedure": "generate.procedure",
        "policy": "generate.policy",
        "policy-group": "generate.policy_group",
    }[tier]
    found = {
        **{f"source:{name}": sha for name, sha in sorted(sources.items())},
        "org": digest(drafted_from(org)),
        "prompt": prompt_label(prompt),
        "model": model_of(config),
    }
    if fan_out:
        # A Standard names its segment Procedures (#200), by slug and segment
        # name, so a segment added or dropped changes what it is made from (1d
        # on PR 531). Absent for a topic that doesn't fan out, whose stamp is
        # what it was.
        found["fan_out"] = digest(fan_out)
    return found


def crosswalk_inputs(
    catalog_paths, overlays: dict[str, str], scoping: dict | None = None
) -> dict[str, str]:
    """The inputs of `map`: each catalog file's hash, the organization's
    crosswalk overlays, the declared `frameworks.scoping` (`scoping`,
    `frameworks.levels.scoping_record`: the crosswalk is stored as the
    processing view, 982/15052), and the code that builds the crosswalk (the
    package version, until the module has its own).

    A catalog is named by its folder, the framework's id. Two files that share a
    folder name are named by folder and file, and two that still share that by
    their full path, so no file's hash is lost to a repeated key."""
    from policyforge import __version__

    found = catalog_digests(catalog_paths)
    return {
        **found,
        "overlays": digest(overlays),
        "scoping": digest(scoping or {}),
        "code": __version__,
    }


def catalog_keys(catalog_paths) -> dict[str, Path]:
    """`{"catalog:<name>": path}` for each catalog file, named as
    `crosswalk_inputs` documents: the key a stamp records the file's hash
    under."""
    paths = [Path(path) for path in catalog_paths]
    names = [path.parent.name for path in paths]
    names = [
        n if names.count(n) == 1 else f"{n}/{p.name}" for n, p in zip(names, paths, strict=True)
    ]
    names = [
        n if names.count(n) == 1 else p.resolve().as_posix()
        for n, p in zip(names, paths, strict=True)
    ]
    return {f"catalog:{n}": p for n, p in zip(names, paths, strict=True)}


def catalog_digests(catalog_paths) -> dict[str, str]:
    """`{"catalog:<name>": hash}` for each catalog file, sorted, named as
    `crosswalk_inputs` documents (984: the reports name theirs the same way)."""
    found = {key: file_digest(path) for key, path in catalog_keys(catalog_paths).items()}
    return dict(sorted(found.items()))
