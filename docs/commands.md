Generated at release 1.9.1 by `python scripts/commands_doc.py` from a source checkout; between releases this file lags the code; regenerate with that script.

# PolicyForge Command Reference

The reference for PolicyForge's command-line commands, generated from Click
help strings. Hidden commands are left out.

## Overview

```text
Usage: policyforge [OPTIONS] COMMAND [ARGS]...

  PolicyForge - cross-mapped compliance policy/procedure generation.

Options:
  --version  Print the installed PolicyForge version and exit.
  --help     Show this message and exit.

Commands:
  addresses            Who answers for one requirement, and which document...
  attest               Write one page per document saying what made it: the...
  boundary             Show what may be sent to the configured model, and why.
  build                Rebuild the program from its registry, running only...
  bundle               Everything one team answers for: topics,...
  check                Check the content tree before anything is published.
  coverage             Report which in-scope controls no topic owns, and...
  crosswalk            Your organization's reviewed mapping of a framework...
  doctor               Check a project before its first `build`, with no...
  drift                Report what a framework update changed, and what it...
  edit-body            Replace one document's body with a person's own text.
  edit-topic           Apply one instruction across a topic's whole...
  elements             Your organization's breakdown of each requirement...
  etl-800-171          Fetch NIST's official OSCAL edition of SP 800-171...
  etl-ai-rmf           Fetch the NIST AI Risk Management Framework 1.0 Core...
  etl-ai-rmf-playbook  Fetch the NIST AI RMF Playbook -- NIST's suggested...
  etl-arc-ampe         Fetch CMS's ARC-AMPE Volume II baseline and parse it...
  etl-csf              Fetch NIST CSF 2.0 and NIST's mapping of it to SP...
  etl-fedramp          Fetch FedRAMP's published control tailoring and...
  etl-govramp          Parse your own GovRAMP controls matrix into this...
  etl-hipaa            Fetch the HIPAA Security Rule (45 CFR 164 Subpart C)...
  etl-hipaa-crosswalk  Attach NIST's official...
  etl-hipaa-privacy    Fetch HIPAA's Breach Notification Rule (Subpart D)...
  etl-hitrust          Parse your own licensed HITRUST CSF export into this...
  etl-info-blocking    Fetch 45 CFR Part 171 (information blocking) from...
  etl-onc              Fetch the ONC certification criteria (45 CFR...
  etl-oscal            Fetch NIST's official OSCAL edition of SP 800-53 Rev...
  etl-part2            Fetch 42 CFR Part 2 (confidentiality of substance...
  etl-soc2-tsc         Parse YOUR OWN copy of the AICPA Trust Services...
  frameworks           List the framework catalogs on disk, and their...
  generate             Draft a Standard, Policy, or Procedure document from...
  history              List (or diff) the locally recorded version history...
  init                 Lay out a PolicyForge project: catalogs,...
  library              Keep your own licensed catalog's versions, each...
  llm-check            Confirm your configured API key + model actually work.
  llm-check-retire     Mark llm-check's record retired, so `plan` names the...
  map                  Build the NIST-anchored cross-framework crosswalk.
  matrices             Write the program's tables as one markdown file,...
  mcp                  Serve the read-only analyses as MCP tools over stdio.
  model-log            What was sent to which model, when, and at what cost.
  parameters           Record one decided value per organization-defined...
  plan                 Plan everything the project would rebuild, in...
  publish              Publish the content tree to the pages its...
  pull                 Bring live Confluence pages down into the tree as...
  roles                List the tool and team roles config can assign.
  satisfies            What a published document can be shown against, and...
  ssp                  Build a NIST 800-53 System Security Plan as a...
  synthesize           Merge/dedupe controls for one topic into synthesized...
  topics               List the registry's topics, their owners, and...
  wiki-drift           Which published pages changed on the wiki since this...
  zardoz               Ask questions about your published policy set,...
```

## Index

- [`addresses`](#addresses) - Who answers for one requirement, and which document says so.
- [`attest`](#attest) - Write one page per document saying what made it: the models and provider its...
- [`boundary`](#boundary) - Show what may be sent to the configured model, and why.
- [`build`](#build) - Rebuild the program from its registry, running only what changed.
- [`bundle`](#bundle) - Everything one team answers for: topics, requirements, documents, cadence.
- [`check`](#check) - Check the content tree before anything is published.
- [`coverage`](#coverage) - Report which in-scope controls no topic owns, and which two topics claim.
- [`crosswalk`](#crosswalk) - Your organization's reviewed mapping of a framework onto 800-53.
  - [`crosswalk affected`](#crosswalk-affected) - List the documents and sections the overlays as they stand would change.
  - [`crosswalk check`](#crosswalk-check) - Report what in each overlay no longer matches the catalogs, and any...
  - [`crosswalk propose`](#crosswalk-propose) - Ask the configured model to read each requirement against 800-53.
  - [`crosswalk review`](#crosswalk-review) - Decide, one at a time or from a file, each pair a model flagged or proposed.
  - [`crosswalk seed`](#crosswalk-seed) - Write an overlay holding the published mapping, every pair accepted.
- [`doctor`](#doctor) - Check a project before its first `build`, with no model call.
- [`drift`](#drift) - Report what a framework update changed, and what it reaches.
- [`edit-body`](#edit-body) - Replace one document's body with a person's own text.
- [`edit-topic`](#edit-topic) - Apply one instruction across a topic's whole document set.
- [`elements`](#elements) - Your organization's breakdown of each requirement statement into elements.
  - [`elements propose`](#elements-propose) - Ask the configured model for each statement's elements.
  - [`elements review`](#elements-review) - Accept or reject proposed sets, or list them with the guard's verdict.
  - [`elements status`](#elements-status) - How many statements have elements in use, and which sets are not used.
- [`etl-800-171`](#etl-800-171) - Fetch NIST's official OSCAL edition of SP 800-171 Rev 3 and parse it into...
- [`etl-ai-rmf`](#etl-ai-rmf) - Fetch the NIST AI Risk Management Framework 1.0 Core and parse it into this...
- [`etl-ai-rmf-playbook`](#etl-ai-rmf-playbook) - Fetch the NIST AI RMF Playbook -- NIST's suggested actions per Core...
- [`etl-arc-ampe`](#etl-arc-ampe) - Fetch CMS's ARC-AMPE Volume II baseline and parse it into this schema.
- [`etl-csf`](#etl-csf) - Fetch NIST CSF 2.0 and NIST's mapping of it to SP 800-53, and parse them into...
- [`etl-fedramp`](#etl-fedramp) - Fetch FedRAMP's published control tailoring and apply it to 800-53.
- [`etl-govramp`](#etl-govramp) - Parse your own GovRAMP controls matrix into this project's schema.
- [`etl-hipaa`](#etl-hipaa) - Fetch the HIPAA Security Rule (45 CFR 164 Subpart C) from eCFR's public API...
- [`etl-hipaa-crosswalk`](#etl-hipaa-crosswalk) - Attach NIST's official HIPAA-Security-Rule-to-SP-800-53-Rev-5 crosswalk to...
- [`etl-hipaa-privacy`](#etl-hipaa-privacy) - Fetch HIPAA's Breach Notification Rule (Subpart D) and Privacy Rule (Subpart...
- [`etl-hitrust`](#etl-hitrust) - Parse your own licensed HITRUST CSF export into this project's schema.
- [`etl-info-blocking`](#etl-info-blocking) - Fetch 45 CFR Part 171 (information blocking) from eCFR's public API and parse...
- [`etl-onc`](#etl-onc) - Fetch the ONC certification criteria (45 CFR 170.315) from eCFR's public API...
- [`etl-oscal`](#etl-oscal) - Fetch NIST's official OSCAL edition of SP 800-53 Rev 5 (plus the...
- [`etl-part2`](#etl-part2) - Fetch 42 CFR Part 2 (confidentiality of substance use disorder patient...
- [`etl-soc2-tsc`](#etl-soc2-tsc) - Parse YOUR OWN copy of the AICPA Trust Services Criteria (SOC 2), and...
- [`frameworks`](#frameworks) - List the framework catalogs on disk, and their license position.
- [`generate`](#generate) - Draft a Standard, Policy, or Procedure document from a synthesized topic.
- [`history`](#history) - List (or diff) the locally recorded version history for one document; without...
- [`init`](#init) - Lay out a PolicyForge project: catalogs, config.yaml, topics.yaml, .gitignore.
- [`library`](#library) - Keep your own licensed catalog's versions, each traceable to its export, with...
  - [`library add`](#library-add) - Add a version: copy the export, parse it with the framework's licensed...
  - [`library list`](#library-list) - List the library's versions in the order they were added, each with its date,...
  - [`library log`](#library-log) - Print the change logs `library add` wrote between versions, oldest first.
  - [`library reparse`](#library-reparse) - Re-derive a version's controls.json from its export with today's licensed...
- [`llm-check`](#llm-check) - Confirm your configured API key + model actually work.
- [`llm-check-retire`](#llm-check-retire) - Mark llm-check's record retired, so `plan` names the check again.
- [`map`](#map) - Build the NIST-anchored cross-framework crosswalk.
- [`matrices`](#matrices) - Write the program's tables as one markdown file, with no model call.
- [`mcp`](#mcp) - Serve the read-only analyses as MCP tools over stdio.
- [`model-log`](#model-log) - What was sent to which model, when, and at what cost.
- [`parameters`](#parameters) - Record one decided value per organization-defined parameter.
- [`plan`](#plan) - Plan everything the project would rebuild, in dependency order.
- [`publish`](#publish) - Publish the content tree to the pages its frontmatter declares.
- [`pull`](#pull) - Bring live Confluence pages down into the tree as markdown.
- [`roles`](#roles) - List the tool and team roles config can assign.
- [`satisfies`](#satisfies) - What a published document can be shown against, and how strong the evidence is.
- [`ssp`](#ssp) - Build a NIST 800-53 System Security Plan as a spreadsheet workbook.
- [`synthesize`](#synthesize) - Merge/dedupe controls for one topic into synthesized requirement prose.
- [`topics`](#topics) - List the registry's topics, their owners, and whether each declared page is...
  - [`topics anchor`](#topics-anchor) - Anchor every in-scope 800-53 control no topic owns, by the registry rule; or...
- [`wiki-drift`](#wiki-drift) - Which published pages changed on the wiki since this tool wrote them.
- [`zardoz`](#zardoz) - Ask questions about your published policy set, conversationally.
  - [`zardoz discover`](#zardoz-discover) - Propose a topic registry from a space or content tree nobody has cataloged.
  - [`zardoz sync`](#zardoz-sync) - Build the local snapshot Zardoz answers from.

## `addresses`

```text
Usage: policyforge addresses [OPTIONS] REQUIREMENT

  Who answers for one requirement, and which document says so.

  The assessor's direction of travel. Name any requirement - NIST, HIPAA,
  HITRUST - and this resolves it through the crosswalk to the topics the
  registry anchors, then names the owner and the pages.

  Every claim says how it was reached: anchored directly, inherited from an
  anchored parent (a control, or an AI RMF category), or reached through a
  published crosswalk. The last is the weakest and is labeled as such, because a
  mapping is not evidence that anybody wrote the requirement down.

  A citation the catalog has no entry for, like 164.308(a)(4), is answered with
  the loaded requirements whose ids extend it, each reported the same way. More
  than 12 of them list the next level down instead, with how many parts each
  holds.

Options:
  --topics PATH    Topic registry (default: config/topics.yaml).
  --controls PATH  Path to a controls.json. Repeatable - pass the framework the
                   requirement belongs to as well as the NIST catalog. Without
                   it, `program.catalogs` in config names the set.
  --json           Emit the same answer as JSON: `claims` and `documents`, or
                   `parts` for a citation with up to 12 of them, or `members`
                   and `catalogs` past that.
  --help           Show this message and exit.
```

## `attest`

```text
Usage: policyforge attest [OPTIONS] [TARGET]

  Write one page per document saying what made it: the models and provider its
  stamp records, the ledger rows of that generation, the catalogs it cites and
  their provenance, its citations resolved, what `check` finds dropped or
  weakened, and its edits since generation.

  TARGET is a document or a directory of them; without it, the whole content
  tree. No model is called and nothing leaves this machine. Pages go under
  output/attestations/<tier>/<slug>.md and each is recorded in .history. A
  document with no stamp, or a citation no loaded catalog resolves, refuses the
  run before anything is written.

Options:
  --content-dir PATH    Markdown content tree the documents belong to. Defaults
                        to `zardoz.content_dir`, else docs/. A directory TARGET
                        is its own tree.
  --controls PATH       Path to a controls.json the citations are resolved
                        against. Repeatable. Without it, `program.catalogs` in
                        config names the set.
  --synthesis-dir PATH  Where the synthesis files live, for the dropped-citation
                        line.
  --out-dir DIRECTORY   Where the pages are written (default:
                        output/attestations).
  --allow-unstamped     Write a page for a document with no provenance stamp;
                        its first line says so.
  --help                Show this message and exit.
```

## `boundary`

```text
Usage: policyforge boundary [OPTIONS]

  Show what may be sent to the configured model, and why.

  Providers are classified by where the bytes end up - local, self-hosted, or a
  third-party processor - and content by who may hold it. The table is the
  pairing between them, and it is checked before a call rather than described in
  a README.

  Run it to answer "can this configuration work offline" without having to
  remember, and to see a refusal's reasoning before a command hits it.

Options:
  --path PATH    Classify these files or directories too, and say whether the
                 configured provider may receive them. Repeatable.
  --policy TEXT  Classify the Standards under this Policy from the registry, and
                 say whether the configured provider may receive them.
                 Repeatable.
  --topics PATH  The topic registry --policy reads (default:
                 config/topics.yaml).
  --json         Emit the report as JSON instead: the provider's class, what
                 each content class may reach, any declared agreement, the
                 ceilings config tightened, and each --path and --policy with
                 its refusal in the words the text prints.
  --help         Show this message and exit.
```

## `build`

```text
Usage: policyforge build [OPTIONS]

  Rebuild the program from its registry, running only what changed.

  Prints the plan first: each step as `run`, `skip` or `held`, and why. A step
  is skipped when what it would be made from is what its document says it was
  made from; it is held when its document was edited by hand (`--rebuild`
  replaces it). Then it estimates the steps it would run and asks before running
  them.

  Exits 0 when every step it meant to run ran. A step that didn't makes it 1, or
  2 with a `REFUSED: ` line on stderr when one was refused.

Options:
  --topics PATH      Topic registry to build from.
  --topic TEXT       Build only this topic (repeatable); its Policy is built
                     from all its Standards.
  --controls PATH    Path to a controls.json (one per loaded framework).
                     Repeatable. Without it, `program.catalogs` in config names
                     the set.
  --crosswalk PATH   Where the crosswalk is kept (`policyforge map --out`).
  --parameters PATH  Ledger of decided organization-defined parameter values.
  --out-dir PATH     Where the synthesis files are kept.
  --dry-run          Print the plan and stop.
  -y, --yes          Do not ask before running the plan.
  --rebuild          Replace a document that was edited by hand since it was
                     generated, and say so.
  --max-cost FLOAT   Refuse a run estimated to cost more than this many dollars,
                     and stop one whose cost passes it. Overrides
                     `budget.max_usd` in config for this run.
  --help             Show this message and exit.
```

## `bundle`

```text
Usage: policyforge bundle [OPTIONS] OWNER

  Everything one team answers for: topics, requirements, documents, cadence.

  The question a team lead asks, which `coverage` answers only by being read
  whole and filtered by eye. Set arithmetic over the registry - no model
  involved, and the answer is exactly as good as the registry is.

Options:
  --topics PATH    Topic registry (default: config/topics.yaml).
  --controls PATH  Path to a controls.json. Repeatable. Without it,
                   `program.catalogs` in config names the set.
  --help           Show this message and exit.
```

## `check`

```text
Usage: policyforge check [OPTIONS]

  Check the content tree before anything is published.

  Entirely offline, so it runs on a pull request from a fork with no credentials
  - which is where you want it. Catches the mistakes that survive review and
  fail later: two files claiming one Confluence page, a link to a document
  somebody renamed, a rewrite that dropped the framework citations a document
  exists to carry.

  With --out, the findings go to that file as JSON, under a header naming what
  they were made from (`policyforge plan` compares it); the exit code is the
  same as without it.

Options:
  --content-dir PATH    Markdown content tree to check. Defaults to
                        `zardoz.content_dir`, else docs/.
  --synthesis-dir PATH  Where the synthesis files live, for the dropped-citation
                        check. Skipped if the directory isn't there.
  --topics PATH         The topic registry the Policy grouping is checked
                        against (default: config/topics.yaml, skipped if it
                        isn't there).
  --strict              Treat warnings as failures too. For a repo that has
                        finished migrating.
  --entail              Also ask a model whether each cited obligation is
                        actually carried by the synthesis requirements it cites.
                        Costs one call per cited obligation, printed before
                        anything runs. Reported only -- never changes the exit
                        code.
  --json                Emit the findings and summary as JSON instead of a text
                        report.
  --out FILE            Write the report as JSON to this file, under a header
                        recording what it was made from, instead of printing it.
                        `policyforge plan` runs it to output/reports/check.json.
  --help                Show this message and exit.
```

## `coverage`

```text
Usage: policyforge coverage [OPTIONS]

  Report which in-scope controls no topic owns, and which two topics claim.

  Orphaned controls mean nobody is doing the work. Contested controls are worse:
  it looks covered while each owner assumes the other has it. Both are pure set
  arithmetic over the topic registry - no LLM involved.

  With --by-element, each element of every loaded framework instead: bound where
  a Standard sentence citing it binds (must, shall), cited but weak where every
  sentence citing it doesn't (should, may), uncited, or set aside by
  frameworks.scoping or as vacated, so the counts sum to the framework's
  elements. Ids and line numbers only.

  With --out, the ownership report goes to that file as JSON, under a header
  naming what it was made from (`policyforge plan` compares it).

Options:
  --topics PATH                   Topic registry (default: config/topics.yaml).
                                  Copy config/topics.example.yaml to start.
  --controls PATH                 Path to a controls.json. Repeatable - pass the
                                  NIST 800-53 file plus any other framework you
                                  want reachability reported for. Without it,
                                  `program.catalogs` in config names the set.
  --baseline [low|moderate|high]  Limit the scope to one NIST baseline.
                                  'Orphaned' only means anything relative to a
                                  defined scope, so this is usually what you
                                  want.
  --show-all                      List every orphaned control, not just the
                                  first 40.
  --strict                        Exit non-zero if anything is orphaned,
                                  contested, or anchored to an unknown control -
                                  for use as a CI gate.
  --segment TEXT                  Scope coverage to a declared segment's
                                  catalogs.
  --json                          Emit the report as JSON instead of a text
                                  summary.
  --by-element                    Instead, report each element of every loaded
                                  framework (a row, each of its implementation
                                  specifications or requirement statements) as
                                  bound, cited but weak or uncited by the
                                  Standards' sentences.
  --content-dir DIRECTORY         With --by-element: the markdown tree whose
                                  Standards are read (default: config's
                                  zardoz.content_dir, else docs/).
  --out FILE                      Write the report as JSON to this file, under a
                                  header recording what it was made from,
                                  instead of printing it. `policyforge plan`
                                  runs it to output/reports/coverage.json.
  --help                          Show this message and exit.
```

## `crosswalk`

```text
Usage: policyforge crosswalk [OPTIONS] COMMAND [ARGS]...

  Your organization's reviewed mapping of a framework onto 800-53.

  Published crosswalks are pairs with no stated relationship or reasoning. An
  overlay in config/crosswalks/ records which pairs your organization accepts,
  rejects or has added, and only accepted pairs reach `map`, `synthesize`,
  `coverage`, `bundle` and Zardoz.

Options:
  --help  Show this message and exit.

Commands:
  affected  List the documents and sections the overlays as they stand...
  check     Report what in each overlay no longer matches the catalogs, and...
  propose   Ask the configured model to read each requirement against 800-53.
  review    Decide, one at a time or from a file, each pair a model flagged...
  seed      Write an overlay holding the published mapping, every pair...
```

### `crosswalk affected`

```text
Usage: policyforge crosswalk affected [OPTIONS]

  List the documents and sections the overlays as they stand would change.

  Each topic's synthesis records what the crosswalk brought into it, and through
  which 800-53 ids. This works that reach out again over the catalogs with
  today's overlays applied, as `synthesize` would, and names per topic each
  requirement gained, lost, or reached through other 800-53 ids. A synthesis
  written before that record is compared against what the topic's written
  documents cite instead, and says so: reached now and not cited, or cited and
  no longer reached. One no topic reaches now is named unreached. Then the
  topic's synthesis and written documents, with the sections that cite what was
  lost, re-anchored or no longer reached.

  `--decisions <file>` reports on the overlay as that decisions file would leave
  it (checked and applied as `crosswalk review --decisions` would, to a copy):
  what `build` would redraft once it is applied. The overlay must be one in
  config/crosswalks/, the folder `build` reads. Nothing is written and no model
  is called; it exits 0 whatever it finds.

Options:
  --topics FILE         Topic registry the syntheses were drawn from.
  --controls PATH       A controls.json, as `synthesize` was given it.
                        Repeatable. Without it, `program.catalogs` in config
                        names the set.
  --synthesis-dir PATH  Where the syntheses were written (default:
                        output/synthesis).
  --content-dir PATH    The content tree the documents are written in (default:
                        config, then docs/).
  --decisions FILE      Report on the overlay as this `crosswalk review
                        --decisions` file would leave it, instead of as it
                        stands. Nothing is written.
  --framework TEXT      With --decisions: the framework it maps.
  --overlay PATH        With --decisions: the overlay it applies to (default:
                        the framework's); one in config/crosswalks/, the
                        overlays `build` reads.
  --re-decide           With --decisions: as `crosswalk review --re-decide`
                        would apply it.
  --json                Print the report as JSON.
  --help                Show this message and exit.
```

### `crosswalk check`

```text
Usage: policyforge crosswalk check [OPTIONS]

  Report what in each overlay no longer matches the catalogs, and any
  requirement a topic anchors directly that an overlay already reaches.

Options:
  --controls PATH  A controls.json. Repeatable; pass the 800-53 catalog and the
                   mapped framework's. Without it, `program.catalogs` in config
                   names the set.
  --overlays PATH  Directory of overlays (default: config/crosswalks).
  --topics PATH    Topic registry whose direct anchors are checked against the
                   overlays (default: config/topics.yaml, skipped if it isn't
                   there).
  --strict         Exit non-zero when anything needs attention.
  --help           Show this message and exit.
```

### `crosswalk propose`

```text
Usage: policyforge crosswalk propose [OPTIONS]

  Ask the configured model to read each requirement against 800-53.

  One call per requirement. Nothing it says is a decision: a published pair it
  confirms gains the quotes that justify it, one it could not justify is flagged
  but stays accepted, and a pair it adds is proposed. Run `policyforge crosswalk
  review` to decide them.

  A requirement statement that publishes its own mapping to CSF 2.0 or HIPAA
  also gets the 800-53 controls those catalogs' published mappings give, as
  candidates, when those catalogs are loaded. The model is not told which they
  are; a row proposed from one records it in `candidate_from`.

Options:
  --framework TEXT  The framework to map, as its catalog names it.
  --controls PATH   A controls.json. Repeatable; pass the 800-53 catalog and the
                    mapped framework's. Without it, `program.catalogs` in config
                    names the set.
  --overlay PATH    The overlay to record proposals in (default:
                    config/crosswalks/<framework>.yaml; seeded from the
                    published mapping when it does not exist).
  --only TEXT       Propose for this requirement id only. Repeatable.
  --unplaced        Only the requirements with no accepted row and none awaiting
                    review.
  --retry-empty     Ask once more when a reply keeps no control; the total is
                    still at most two calls.
  --max-cost FLOAT  Refuse a run estimated to cost more than this many dollars,
                    and stop one whose cost passes it. Overrides
                    `budget.max_usd` in config for this run.
  --help            Show this message and exit.
```

### `crosswalk review`

```text
Usage: policyforge crosswalk review [OPTIONS]

  Decide, one at a time or from a file, each pair a model flagged or proposed.

  Flagged published pairs come first (the ones a model could not find a basis
  for), then new proposals. Each decision is written as it is made, with who
  made it and when; `--decisions <file>` applies a written YAML list all at once
  without prompting and fails whole on any bad entry. Accept keeps or adds the
  pair; reject removes it from everything built on this crosswalk.

  A file may also `add` a pair (requirement, control, relationship, why),
  written as the reviewer's own and never as the source's, or `repoint` one
  (`to`: the new control), which rejects the old pair and adds the new one. An
  entry naming a pair already decided is skipped unless `--re-decide` is given;
  then the earlier decision is kept on the row under `superseded` and the new
  one is signed. Withdrawing an accepted pair is `reject` under `--re-decide`.

  `--who` names the person deciding and is required to accept or reject: each
  decision is signed with it. There is no default, since a signature claims that
  a person read the row and the engine can't tell a person from an account (a
  clone's git `user.name` may be an agent's). Without it nothing is decided or
  written. `--export` and `--dry-run` sign nothing and don't need it.

  `--export` writes the same queue, in the same order, as a `--decisions` file
  with every decision left blank, for review at volume. It holds ids and
  relationships only, never catalog words or quotes, so a licensed catalog's
  overlay exports nothing licensed; it goes under `output/`, which a project
  never commits.

Options:
  --framework TEXT  The framework to map, as its catalog names it.
  --controls PATH   A controls.json. Repeatable; pass the 800-53 catalog and the
                    mapped framework's. Without it, `program.catalogs` in config
                    names the set.
  --overlay PATH
  --who TEXT        The person signing, required to accept or reject: the engine
                    can't tell a person from an account, so the signer names
                    themself. Not needed for --export or --dry-run.
  --decisions FILE  Apply a YAML list of decisions without prompting; fails
                    whole on a bad entry.
  --dry-run         With --decisions, print what would change and write nothing.
  --re-decide       With --decisions, also apply entries naming a decided pair;
                    the old decision is kept.
  --export          Write the review queue as a --decisions template under
                    output/ and stop.
  --help            Show this message and exit.
```

### `crosswalk seed`

```text
Usage: policyforge crosswalk seed [OPTIONS]

  Write an overlay holding the published mapping, every pair accepted.

  The published pairs are unchanged; the overlay is a new input, so the next
  `build` re-runs `map` once. It is the file you then review: reject a pair by
  changing its status, add one with a new row, and record why.

  Written outside config/crosswalks/, or over the same content, this seed gives
  `build` nothing new to read, and the line it prints says that instead, though
  an earlier change can still run `map`. Written over a file holding something
  else, the line says that file is gone with any decisions it held. If the
  overlays there can't all be read, a second one for the framework among them,
  the line says the next `build` will stop.

Options:
  --framework TEXT  The framework to map, as its catalog names it.
  --controls PATH   A controls.json. Repeatable; pass the 800-53 catalog and the
                    mapped framework's. Without it, `program.catalogs` in config
                    names the set.
  --out PATH        Where to write the overlay (default:
                    config/crosswalks/<framework>.yaml). `build` reads only
                    .yaml and .yml files directly in that directory.
  --force           Overwrite an existing overlay.
  --help            Show this message and exit.
```

## `doctor`

```text
Usage: policyforge doctor [OPTIONS]

  Check a project before its first `build`, with no model call.

  One line per check: config, topic registry, catalogs against their pins,
  crosswalk, content directory, provider and key variable, publish credentials,
  and a line for a public manifest where no catalog can be. Variables are named,
  never printed. Exits 1 on any FAIL.

Options:
  --help  Show this message and exit.
```

## `drift`

```text
Usage: policyforge drift [OPTIONS]

  Report what a framework update changed, and what it reaches.

  A catalog bump touches a few dozen controls out of a thousand, and behind
  those sit a handful of your topics and a smaller handful of your documents.
  Everything else is unaffected and should stay unread.

  Run the ETL, then run this - the ETL overwrites the catalog in place and git
  is still holding the version you had, so no snapshot is needed:

      policyforge etl-oscal
      policyforge drift --controls data/frameworks/nist-800-53-r5/controls.json

  A catalog whose mappings come from a separate step keeps them when it is re-
  parsed in place. A fresh parse written somewhere else has none until that step
  runs on it, and every mapping would report as moved. For the HIPAA Security
  Rule, attach the crosswalk before comparing:

      policyforge etl-hipaa --out tmp/hipaa.json
      policyforge etl-hipaa-crosswalk --controls tmp/hipaa.json
      policyforge drift --controls tmp/hipaa.json \
          --old data/frameworks/hipaa-security-rule/controls.json

  A change to the mappings alone is reported on its own line: the requirement
  text is unchanged, so it reaches no topic, but it moves the crosswalk, so
  --fail-on-change fails on it.

  An editorial change leaves --fail-on-change at zero. Comparing an upstream
  release with the shipped catalog, use --fail-on-any-change, which fails on a
  change of any class and still prints which one it was.

Options:
  --controls PATH       The updated catalog. Compared against its committed
                        version unless --old says otherwise.  [required]
  --old PATH            Explicit previous catalog. Without it, the version git
                        has.
  --revision TEXT       Git revision to compare against when --old is not given.
                        [default: HEAD]
  --topics PATH         Registry, to say which topics a change reaches.
  --content-dir PATH    Content tree, to say which documents cite a changed
                        control.
  --parameters PATH     Ledger, to say which recorded decisions a change
                        reaches.
  --detail              Show the changed lines of each control statement.
  --fail-on-change      Exit non-zero when anything substantive changed or a
                        mapping moved. For a scheduled job that should open an
                        issue rather than pass quietly.
  --fail-on-any-change  Exit non-zero on any change to the catalog, editorial
                        included: a reworded title or discussion, a moved
                        mapping, a changed requirement. For comparing an
                        upstream release with the catalog you ship, where a
                        change of any class is one you have not taken. A
                        catalog's version stamp and source address are not
                        compared.
  --json                Emit the drift report as JSON instead of a text summary.
  --help                Show this message and exit.
```

## `edit-body`

```text
Usage: policyforge edit-body [OPTIONS] DOCUMENT

  Replace one document's body with a person's own text. No model call.

  DOCUMENT is a path inside the content tree, as `standards/access.md`. The
  frontmatter is the block every engine reader of frontmatter reads, with the
  blank lines after it, and is written back byte for byte; only what is below it
  changes, with LF line endings and no leading blank line. A body that is
  already the file's writes nothing, whatever the file's line endings and
  however many newlines end it. A body whose canned blocks (`content.canned`:
  written from config and the registry, and replaced by every build) differ from
  the file's is refused, since the next build would undo that edit, and so is a
  body the file would read back as frontmatter (one that opens with a fenced
  block, on a file with none). The body before the edit, unless it is already
  the latest recorded, and the body saved are recorded as the file's body,
  without those blocks, in the document's history stream, as `generate` records
  its drafts (1020): the saved one read back from the file. A document that
  `generate` wrote is, after an edit, one that `build` and `plan` hold as edited
  by hand: nothing regenerates over it unasked. With --show, the body as this
  command reads it and the file's sha256 are printed instead, and nothing is
  written.

Options:
  --show                   Print the document's body and the sha256 of its
                           bytes, from one read, and write nothing: what to edit
                           and what to pass as --expect-sha256.
  --body-file FILE         A UTF-8 file holding the new body: everything below
                           the frontmatter. Required unless --show.
  --expect-sha256 TEXT     The sha256 of the document's bytes as they were read.
                           A file that no longer has them is refused and nothing
                           is written. Required unless --show.
  --content-dir DIRECTORY  The content tree. Defaults to `content_dir` in
                           config, then docs/.
  --history-dir DIRECTORY  Where the body before the edit and the body saved are
                           recorded (default: output/.history).
  --json                   Print the outcome as JSON.
  --help                   Show this message and exit.
```

## `edit-topic`

```text
Usage: policyforge edit-topic [OPTIONS]

  Apply one instruction across a topic's whole document set.

  A change like "access reviews move to monthly" lands differently in each tier:
  the Standard states the requirement, the Procedure carries the steps, and the
  Policy usually shouldn't change at all. Each page is planned separately and
  tier-aware, but reviewed and published as one change - and a page whose plan
  comes back empty is left alone rather than having an edit forced into it.

Options:
  --instruction TEXT       What to change, in plain language.  [required]
  --topic-name TEXT        Topic in the registry whose documents to edit.
                           [required]
  --topics PATH            Topic registry to resolve --topic-name against.
  --host TEXT              Confluence base URL, e.g.
                           https://x.atlassian.net/wiki. Edits the live pages.
                           Give this or --content-dir, not both.
  --content-dir DIRECTORY  Edit the topic's markdown files in this content tree
                           instead of the live pages, so the change is reviewed
                           as a pull request and published on merge. Give this
                           or --host, not both.
  --tiers TEXT             Comma-separated subset of tiers to edit (e.g.
                           'standard,procedure'). Default: every page the topic
                           declares.
  --apply                  Actually publish. Without this nothing in Confluence
                           changes.
  --yes                    Skip the confirmation prompt before publishing. A
                           check that came back dirty stops the run instead of
                           asking, with nothing written back.
  --allow-macros           Proceed even though a page uses Confluence macros
                           this tool cannot round-trip.
  --allow-reader-directed  Proceed even though a page contains text addressed to
                           the reader of a prompt rather than to the
                           organization. Look at the page first.
  --out-dir PATH           Where revised markdown and plans are written.
  --history-dir PATH       Where local version history is recorded (default:
                           output/.history).
  --max-cost FLOAT         Refuse a run estimated to cost more than this many
                           dollars, and stop one whose cost passes it. Overrides
                           `budget.max_usd` in config for this run.
  --help                   Show this message and exit.
```

## `elements`

```text
Usage: policyforge elements [OPTIONS] COMMAND [ARGS]...

  Your organization's breakdown of each requirement statement into elements.

  A model proposes each statement's elements, every one a clause of the
  statement's own text; a guard refuses an element that adds a word the
  statement lacks, or quotes a span it doesn't hold. A person accepts, edits or
  rejects each set, and only accepted sets are used, while the statement is the
  one reviewed. The breakdown is your organization's, never the framework's own
  evaluative elements. For a licensed catalog the file is licensed-derived text:
  keep it in a private repository.

Options:
  --help  Show this message and exit.

Commands:
  propose  Ask the configured model for each statement's elements.
  review   Accept or reject proposed sets, or list them with the guard's...
  status   How many statements have elements in use, and which sets are not...
```

### `elements propose`

```text
Usage: policyforge elements propose [OPTIONS]

  Ask the configured model for each statement's elements.

  One call per statement the declared scope counts. A statement whose set a
  person has reviewed is never asked again while the statement is unchanged; one
  still awaiting review is asked again only when named with --only. Nothing
  proposed is used until `policyforge elements review` accepts it.

Options:
  --framework TEXT  The framework, as its catalog names it.
  --controls PATH   A controls.json. Repeatable. Without it, `program.catalogs`
                    in config names the set.
  --elements PATH   The breakdown file (default:
                    config/elements/<framework>.yaml).
  --only TEXT       Propose for this requirement id only. Repeatable.
  --max-cost FLOAT  Refuse a run estimated to cost more than this many dollars,
                    and stop one whose cost passes it. Overrides
                    `budget.max_usd` in config for this run.
  --help            Show this message and exit.
```

### `elements review`

```text
Usage: policyforge elements review [OPTIONS]

  Accept or reject proposed sets, or list them with the guard's verdict.

  To edit a set, change its elements in the file, then accept it: the guard runs
  again on acceptance, and a set it refuses is not accepted. An edited element
  keeps its number. To remove one, add its number to `retired`; give a new one
  the number `next` and raise `next` by one. A number is never given to two
  elements. A set whose statement changed since it was proposed can't be
  accepted; propose it again. Rejecting a set keeps the statement whole.

  A decision is signed by `--who`, which has no default: a signature says a
  person read the set, and git's `user.name` names whoever set up the clone, an
  agent's account included. Without it nothing changes.

Options:
  --framework TEXT  The framework, as its catalog names it.
  --controls PATH   A controls.json. Repeatable. Without it, `program.catalogs`
                    in config names the set.
  --elements PATH   The breakdown file (default:
                    config/elements/<framework>.yaml).
  --accept TEXT     Accept this statement's set. Repeatable.
  --reject TEXT     Reject this statement's set. Repeatable.
  --who TEXT        The person signing, required to accept or reject: the engine
                    can't tell a person from an account, so the signer names
                    themself.
  --help            Show this message and exit.
```

### `elements status`

```text
Usage: policyforge elements status [OPTIONS]

  How many statements have elements in use, and which sets are not used.

Options:
  --framework TEXT  The framework, as its catalog names it.
  --controls PATH   A controls.json. Repeatable. Without it, `program.catalogs`
                    in config names the set.
  --elements PATH   The breakdown file (default:
                    config/elements/<framework>.yaml).
  --strict          Exit non-zero when a set is stale or awaits review.
  --help            Show this message and exit.
```

## `etl-800-171`

```text
Usage: policyforge etl-800-171 [OPTIONS]

  Fetch NIST's official OSCAL edition of SP 800-171 Rev 3 and parse it into this
  project's data schema.

  Public domain - a US government work, same basis as 800-53 and the eCFR
  sources.

  REV 3, which is the revision NIST publishes machine-readable. CMMC Level 2
  currently assesses against R2, a different revision with differently shaped
  identifiers - `03.01.01` here against `3.1.1` there. A citation to this
  catalog is a citation to rev 3. See the catalog's README before using it to
  prepare for a CMMC assessment.

  No `--no-baselines` flag, because there are no baselines: rev 3 publishes no
  Low/Moderate/High profiles, so every control's `baseline` is empty. That empty
  is the source's, not a fetch that came up short.

Options:
  --out PATH  Where to write the parsed control data.
  --ref REF   Read oscal-content at this tag or branch instead of the pinned
              one, to compare an upstream revision with the shipped catalog
              (`drift --old`). Needs an --out outside the catalog search paths,
              in a folder with no framework.yaml: a catalog the project loads,
              and its manifest, are only ever written from the pin.
  --help      Show this message and exit.
```

## `etl-ai-rmf`

```text
Usage: policyforge etl-ai-rmf [OPTIONS]

  Fetch the NIST AI Risk Management Framework 1.0 Core and parse it into this
  project's data schema. A US government work, so safe to bundle.

  Nineteen categories carrying seventy-two subcategories, sourced from AIRC.
  CPRT does not publish the Core; that was checked rather than assumed.

  THIS CATALOG STATES OUTCOMES, NOT OBLIGATIONS, and that changes what a
  citation to it proves. Every other catalog here says what an organization must
  do; the AI RMF Core says what should end up true -- NIST puts the actions in
  the separately versioned, explicitly voluntary Playbook. So a document citing
  a subcategory can be fully traceable and still commit nobody to anything, and
  `satisfies` will resolve the citation and then stop, because there is no
  crosswalk. Mapping an outcome to a control would assert that the control
  achieves the outcome, which is the claim NIST declined to make. The catalog's
  README carries the long form.

Options:
  --out PATH   Where to write the parsed data.
  --html FILE  Parse a saved copy of the Core page instead of fetching. For
               reproducing a past run, or working without a network.
  --help       Show this message and exit.
```

## `etl-ai-rmf-playbook`

```text
Usage: policyforge etl-ai-rmf-playbook [OPTIONS]

  Fetch the NIST AI RMF Playbook -- NIST's suggested actions per Core
  subcategory -- and parse it into this project's data schema. A US government
  work, so safe to bundle.

  THE PLAYBOOK IS VOLUNTARY: NIST calls its suggestions "voluntary" and "neither
  a checklist nor set of steps to be followed in its entirety". A document
  citing an action may say NIST suggests it, never that NIST requires it. The
  catalog's README carries the long form.

  Pinned to one export by its SHA-256, because NIST publishes no revision
  number: a different export is refused, and on the scheduled drift job that
  refusal is the job working. The per-subcategory action counts are pinned to an
  independent count, and a short or long parse is refused whole.

Options:
  --out PATH   Where to write the parsed data.
  --json FILE  Parse a saved copy of playbook.json instead of fetching. It must
               be the pinned export, byte for byte.
  --core FILE  The AI RMF Core catalog. Every Playbook entry must serve one of
               its subcategories.
  --help       Show this message and exit.
```

## `etl-arc-ampe`

```text
Usage: policyforge etl-arc-ampe [OPTIONS]

  Fetch CMS's ARC-AMPE Volume II baseline and parse it into this schema.

  Public domain - published by CMS, a federal agency, with no copyright notice
  or redistribution restriction, same basis as the NIST and eCFR sources.

  Note which volume this reads. Volume I is the narrative PDF and holds no
  controls; Volume II is the System Security and Privacy Plan workbook, and its
  `AE Mandatory Baseline` sheet is the catalog - 402 controls required of an ACA
  Administering Entity, with CMS's parameter decisions already written into the
  control text. What CMS left to the entity is keyed onto 800-53's parameters
  where the label is the same, and listed where it is not. The sheet is found by
  its shape rather than its name, so the Direct Enrollment Entity workbook reads
  the same way via --export. See ingest/arc_ampe.py.

Options:
  --export PATH   Read a local ARC-AMPE Volume II workbook instead of fetching
                  CMS's. Use this for the Direct Enrollment Entity baseline,
                  which CMS distributes through zONE rather than publishing.
  --version TEXT  Document version to stamp, e.g. "v1.02". Default: the version
                  this loader is pinned to.
  --nist PATH     The 800-53 catalog to crosswalk against. ARC-AMPE numbers its
                  controls with 800-53 identifiers, so each one that resolves
                  here is anchored on its equivalent, and each organization-
                  defined phrase whose label equals one of that control's
                  parameters is written as its placeholder. If absent, prints a
                  notice and carries on without either - the catalog is usable
                  alone, just invisible to `policyforge map` and the parameter
                  ledger.
  --out PATH      Where to write the parsed control data.
  --help          Show this message and exit.
```

## `etl-csf`

```text
Usage: policyforge etl-csf [OPTIONS]

  Fetch NIST CSF 2.0 and NIST's mapping of it to SP 800-53, and parse them into
  this project's data schema. A US government work, so safe to bundle.

  CSF 2.0 STATES OUTCOMES, as the AI RMF Core does: a citation to it supports no
  obligation on its own. It is reached through its crosswalk to 800-53, not
  anchored.

  NIST's mapping (OLIR 186) is untyped and NIST marks it not comprehensive, so
  every link reads as partial coverage, and a subcategory it does not link is
  "not mapped by NIST", not "has no 800-53 equivalent". Both files are pinned by
  their SHA-256, and any other file is refused; on the scheduled drift job that
  refusal is the job working. The catalog's README carries the long form.

Options:
  --out PATH    Where to write the parsed control data.
  --oscal FILE  Parse a saved copy of NIST's CSF 2.0 OSCAL catalog instead of
                fetching. It must be the pinned file, byte for byte.
  --olir FILE   Parse a saved copy of the OLIR 186 workbook instead of fetching.
                It must be the pinned file, byte for byte.
  --ref REF     Read oscal-content at this tag or branch instead of the pinned
                one, to compare an upstream revision with the shipped catalog
                (`drift --old`). Needs an --out outside the catalog search
                paths, in a folder with no framework.yaml: a catalog the project
                loads, and its manifest, are only ever written from the pin. The
                catalog's sha256 pin still holds, so another file is refused.
  --help        Show this message and exit.
```

## `etl-fedramp`

```text
Usage: policyforge etl-fedramp [OPTIONS]

  Fetch FedRAMP's published control tailoring and apply it to 800-53.

  Public domain - a US federal program, same basis as the NIST and eCFR sources.
  Read from `fedramp-consolidated-rules.json` in `FedRAMP/rules`, which that
  repository calls its canonical rules dataset.

  This writes a profile, not a baseline. FedRAMP's machine-readable
  Low/Moderate/High baseline selection used to live in `GSA/fedramp-automation`,
  and that repository no longer exists - so nothing here says which controls a
  given system must implement, and `Control.baseline` is deliberately left unset
  rather than guessed. What it does carry is FedRAMP's own two additions to the
  controls it does speak to: the organization-defined values FedRAMP has already
  decided, and the guidance it layers on top. See ingest/fedramp.py.

Options:
  --nist PATH  The 800-53 catalog this tailoring is applied to. Produced by
               `policyforge etl-oscal`.
  --out PATH   Where to write the parsed control data.
  --ref REF    Read FedRAMP/rules at this commit or branch instead of the pinned
               one, to compare an upstream revision with the shipped catalog
               (`drift --old`). Needs an --out outside the catalog search paths,
               in a folder with no framework.yaml: a catalog the project loads,
               and its manifest, are only ever written from the pin.
  --help       Show this message and exit.
```

## `etl-govramp`

```text
Usage: policyforge etl-govramp [OPTIONS]

  Parse your own GovRAMP controls matrix into this project's schema.

  GovRAMP's Terms & Conditions claim ownership of the documents published on
  their site, and no redistribution grant was found - so, like HITRUST, this
  project never bundles the matrix and never fetches it. You supply the workbook
  and it is parsed locally, in memory. Nothing is written unless you pass --out.

  Pass the workbook as GovRAMP publishes it rather than an extract of it: the
  controls sheet is found among the template's other thirteen by its header
  captions, so the Low, Moderate and High workbooks all read without being told
  which they are.

  What this gives you that the 800-53 catalog does not is the profile's own two
  additions - the parameter values GovRAMP has already decided ("at least every
  3 years"), which `policyforge parameters` would otherwise leave open for you
  to answer, and the requirements it layers on top of a control - across the
  Core/Ready/Authorized tiers. Those tiers are *not* impact levels: one Moderate
  matrix holds all three.

  The parser is part of the licensed-framework plugin, which is distributed
  separately: to ask for it, contact info@zardoz.io with the subject
  "PolicyForge licensed-framework plugin". Without it, this command says so, and
  so does a plugin that can't read your workbook.

Options:
  --export PATH                   Your own GovRAMP controls matrix workbook
                                  (.xlsx/.xlsm), as published. Keep it in
                                  local_content/, which is gitignored.
                                  [required]
  --impact-level [low|moderate|high]
                                  FIPS 199 level this matrix is for. Default:
                                  read from the workbook's cover sheet, then
                                  from the filename. Worth setting on a template
                                  somebody has been working in, where the cover
                                  sheet is the first thing edited.
  --version TEXT                  Revision and template version to stamp, e.g.
                                  "Rev 5 (V1.06)". Default: the revision from
                                  the cover sheet plus the version in the
                                  filename.
  --out PATH                      Write the parsed catalog here as
                                  controls.json. Omit to parse and report
                                  without writing anything, which is the safe
                                  default for licensed content.
  --allow-undeclared-licensed     Write --out even though this repository has
                                  not declared
                                  `frameworks.allow_licensed_in_repo`.
  --help                          Show this message and exit.
```

## `etl-hipaa`

```text
Usage: policyforge etl-hipaa [OPTIONS]

  Fetch the HIPAA Security Rule (45 CFR 164 Subpart C) from eCFR's public API
  and parse it into this project's data schema. Public domain - a US federal
  regulation, same basis as NIST/FedRAMP/ARC-AMPE - so unlike HITRUST/GovRAMP
  this is safe to bundle directly. See ingest/hipaa_loader.py for parsing
  details.

Options:
  --date TEXT  Specific eCFR effective date (YYYY-MM-DD) to fetch, for
               reproducibility. Default: the pin `program.catalogs` declares for
               this catalog, else eCFR's current published date for Title 45.
  --out PATH   Where to write the parsed control data.
  --help       Show this message and exit.
```

## `etl-hipaa-crosswalk`

```text
Usage: policyforge etl-hipaa-crosswalk [OPTIONS]

  Attach NIST's official HIPAA-Security-Rule-to-SP-800-53-Rev-5 crosswalk to the
  HIPAA control data, so `map`/`synthesize` can pull HIPAA requirements into a
  NIST-anchored topic.

  Source is NIST's Cybersecurity and Privacy Reference Tool (CPRT), not SP
  800-66r2's PDF - Appendix D of that document states the mapping table was
  removed from the PDF and published in CPRT instead. See
  ingest/hipaa_crosswalk_loader.py.

Options:
  --controls PATH  HIPAA controls.json produced by `etl-hipaa`, to enrich in
                   place.
  --fixture PATH   Parse this saved CPRT payload instead of fetching (one JSON
                   object keyed olir_entry, fde and rde, each that element
                   type's CPRT response). Offline/reproducible.
  --out PATH       Where to write the enriched data (default: overwrite
                   --controls).
  --help           Show this message and exit.
```

## `etl-hipaa-privacy`

```text
Usage: policyforge etl-hipaa-privacy [OPTIONS]

  Fetch HIPAA's Breach Notification Rule (Subpart D) and Privacy Rule (Subpart
  E) from eCFR and parse them into two catalogs. A US federal regulation, so
  safe to bundle.

  eCFR STILL PRINTS TEXT A COURT VACATED. Purl v. HHS vacated the 2024
  reproductive-health amendments, and eCFR has not removed them. Both catalogs
  carry eCFR's text as printed, and the Privacy Rule's framework.yaml marks the
  vacated paragraphs: they are not used for generation, `check` warns on a
  citation to one, and where the rule only revised a paragraph, the pre-rule
  wording that binds again is quoted from eCFR's own earlier text. This is the
  project's reading of the judgment, not legal advice; the catalog README
  carries the long form.

  Refuses, and writes nothing, if eCFR's renderer and its XML disagree on any
  section's words, if either subpart's shape changes, or if the vacated text is
  not exactly what was pinned.

Options:
  --date TEXT             The eCFR date to read, or `latest`. Default: the pin
                          `program.catalogs` declares for these catalogs, else
                          the pinned date both were built from; the scheduled
                          drift job passes `latest`.
  --frameworks DIRECTORY  Where the two catalog directories live.
  --saved DIRECTORY       Parse saved copies instead of fetching:
                          renderer-D.html, ecfr-D.xml, renderer-E.html,
                          ecfr-E.xml and renderer-E-<pre-rule date>.html.
  --help                  Show this message and exit.
```

## `etl-hitrust`

```text
Usage: policyforge etl-hitrust [OPTIONS]

  Parse your own licensed HITRUST CSF export into this project's schema.

  HITRUST CSF is licensed content. This project never bundles it and never
  fetches it: you supply an export from your own MyCSF license and it is parsed
  locally, in memory. Nothing is written unless you pass --out.

  Prefer a CSV export where you have the choice. The rendered HTML/MHTML of the
  same report is more clearly labeled but carries markedly fewer authoritative-
  source mappings, which is most of what makes a CSF export worth ingesting.

  The parser is part of the licensed-framework plugin, which is distributed
  separately: to ask for it, contact info@zardoz.io with the subject
  "PolicyForge licensed-framework plugin". Without it, this command says so, and
  so does a plugin that can't read your export.

Options:
  --export PATH                Your own MyCSF/HITRUST CSF export (.csv, .tsv,
                               .xlsx, .html, .mhtml). Keep it in local_content/,
                               which is gitignored.  [required]
  --version TEXT               CSF release this export is of, e.g. "v11.7".
                               Default: read from the filename if it names one -
                               a MyCSF export states its release nowhere inside.
  --out PATH                   Write the parsed catalog here as controls.json.
                               Omit to parse and report without writing
                               anything, which is the safe default for licensed
                               content.
  --allow-undeclared-licensed  Write --out even though this repository has not
                               declared `frameworks.allow_licensed_in_repo`.
  --help                       Show this message and exit.
```

## `etl-info-blocking`

```text
Usage: policyforge etl-info-blocking [OPTIONS]

  Fetch 45 CFR Part 171 (information blocking) from eCFR's public API and parse
  it into this project's data schema. Public domain - a US federal regulation,
  same basis as NIST/FedRAMP/ARC-AMPE/HIPAA - so safe to bundle directly.

  This part is not a control catalog. It defines information blocking and then
  sets out the exceptions to it, so each "control" here is a condition under
  which a practice does NOT count as blocking. Citing 171.203(a) says a practice
  qualifies for the security exception, not that a safeguard exists. See
  ingest/info_blocking.py and the catalog's README before mapping it to
  anything.

Options:
  --date TEXT  Specific eCFR effective date (YYYY-MM-DD) to fetch, for
               reproducibility. Default: the pin `program.catalogs` declares for
               this catalog, else eCFR's current published date for Title 45.
  --out PATH   Where to write the parsed data.
  --help       Show this message and exit.
```

## `etl-onc`

```text
Usage: policyforge etl-onc [OPTIONS]

  Fetch the ONC certification criteria (45 CFR 170.315) from eCFR's public API
  and parse them into this project's data schema. A US federal regulation, so
  safe to bundle.

  ONE CRITERION IS ONE CONTROL, cited as 170.315(g)(10). Its category is the
  family, and its sub-paragraphs are its statement.

  THE PARSE IS REFUSED unless the live criteria EQUAL an independently agreed
  set: this catalog shipped once with fabricated criteria, since reverted.
  Reserved and expired criteria are left out and reported by id on every run.

Options:
  --date TEXT  eCFR effective date (YYYY-MM-DD) to fetch, for reproducibility.
               Default: the pin `program.catalogs` declares for this catalog,
               else eCFR's current published date for Title 45.
  --out PATH   Where to write the parsed data.
  --help       Show this message and exit.
```

## `etl-oscal`

```text
Usage: policyforge etl-oscal [OPTIONS]

  Fetch NIST's official OSCAL edition of SP 800-53 Rev 5 (plus the
  Low/Moderate/High baseline profiles) and parse it into this project's data
  schema.

  Public domain - a US government work, same basis as the eCFR and CPRT sources.
  It's the way to populate 800-53 data from scratch. See ingest/oscal_loader.py.

Options:
  --out PATH      Where to write the parsed control data.
  --no-baselines  Skip fetching the Low/Moderate/High profiles (controls load
                  without baseline tagging, which `ssp --baseline` needs).
  --ref REF       Read oscal-content at this tag or branch instead of the pinned
                  one, to compare an upstream revision with the shipped catalog
                  (`drift --old`). Needs an --out outside the catalog search
                  paths, in a folder with no framework.yaml: a catalog the
                  project loads, and its manifest, are only ever written from
                  the pin.
  --help          Show this message and exit.
```

## `etl-part2`

```text
Usage: policyforge etl-part2 [OPTIONS]

  Fetch 42 CFR Part 2 (confidentiality of substance use disorder patient
  records) from eCFR's public API and parse its security sections into this
  project's data schema. Public domain - a US federal regulation, same basis as
  NIST/FedRAMP/ARC-AMPE/HIPAA - so safe to bundle directly.

  TWO of this part's thirty-eight sections are controls, and that is the whole
  catalog. Most of Part 2 is conduct: when a disclosure is permitted, what a
  consent must contain, what a court must find before it orders a record
  produced. Citing 2.66 says a court may authorize a disclosure; it does not say
  a safeguard exists. The thinness is the correct answer rather than a parse
  failure - see the catalog's README for the test that decided it and for what
  it rejected.

Options:
  --date TEXT  Specific eCFR effective date (YYYY-MM-DD) to fetch, for
               reproducibility. Default: the pin `program.catalogs` declares for
               this catalog, else eCFR's current published date for Title 42.
  --out PATH   Where to write the parsed data.
  --help       Show this message and exit.
```

## `etl-soc2-tsc`

```text
Usage: policyforge etl-soc2-tsc [OPTIONS]

  Parse YOUR OWN copy of the AICPA Trust Services Criteria (SOC 2), and
  optionally your own copy of the AICPA's mapping to NIST SP 800-53, into a
  local, licensed catalog.

  NOTHING IS FETCHED FROM THE AICPA, and nothing licensed ships with this
  project. The AICPA's terms govern your copy; the catalog README quotes them,
  and whether they permit this use is your decision.

  Built and tested only against synthetic input, since no copy of the criteria
  is in this project: your run is the first real one. It refuses whole, writing
  nothing, if your file is shaped differently.

  Mapping links are read as partial (`source-untyped`), because the AICPA's
  mapping states no relationship and predates Rev 5. Each 800-53 id NIST marks
  as changed substantively since Rev 4 is flagged; one withdrawn in Rev 5, or
  not a Rev 5 id at all, is refused by name.

  The parser is part of the licensed-framework plugin, which is distributed
  separately: to ask for it, contact info@zardoz.io with the subject
  "PolicyForge licensed-framework plugin". Without it, this command says so.

Options:
  --criteria FILE              A plain-text export you made from YOUR OWN copy
                               of the AICPA Trust Services Criteria. Keep it in
                               local_content/.  [required]
  --mapping FILE               Your own copy of the AICPA's TSC to NIST SP
                               800-53 mapping workbook (.xlsx).
  --version TEXT               The criteria edition, e.g. "2017 (points of focus
                               revised 2022)".
  --nist-comparison FILE       A saved copy of NIST's SP 800-53 Rev 4 to Rev 5
                               comparison workbook, instead of fetching it from
                               NIST. It must be the pinned file, byte for byte.
  --out PATH                   Where to write controls.json, under
                               local_content/, e.g.
                               local_content/soc2-tsc/controls.json.  [required]
  --allow-undeclared-licensed  Write --out even though this repository has not
                               declared `frameworks.allow_licensed_in_repo`.
  --help                       Show this message and exit.
```

## `frameworks`

```text
Usage: policyforge frameworks [OPTIONS]

  List the framework catalogs on disk, and their license position.

  A catalog is public domain or it is licensed, and that decides which
  repository may hold a copy of it. This repository may hold only the former;
  your own private repository can very often hold both, because your MyCSF or
  GovRAMP license permits internal use.

  Licensed content committed to a repository that has not declared the right to
  hold it is reported as an error - set `frameworks.allow_licensed_in_repo:
  true` in config.yaml if your license permits yours to carry it.

Options:
  --json  Emit JSON instead: each catalog's id, name, version, license, key,
          whether a manifest declares it and its path; the license findings; the
          key collisions; `ok`, what the exit status says about the findings;
          and `folders`, each catalog folder `init` lays out, public and bring-
          your-own, as parsed (with its version and pin), readme-only (with the
          README's path, and nothing of the catalog) or missing.
  --help  Show this message and exit.
```

## `generate`

```text
Usage: policyforge generate [OPTIONS]

  Draft a Standard, Policy, or Procedure document from a synthesized topic.

Options:
  --document [acceptable-use|continuous-monitoring]
                                  Draft a document of its own kind rather than a
                                  topic's: 'acceptable-use' writes the
                                  Acceptable Use Policy and its Privileged User
                                  Rules addendum from a fixed set of 800-53
                                  controls; 'continuous-monitoring' writes
                                  CA-7's Continuous Monitoring Plan under
                                  docs/plans/. Takes no --synthesis, --standard
                                  or --policy.
  --tier [standard|policy|procedure]
                                  Document tier to draft. 'policy' and
                                  'procedure' require --standard, so they can
                                  reference the Standard document by name;
                                  'policy' with --policy drafts one Policy over
                                  every Standard that names it instead.
  --synthesis PATH                Path to a synthesized topic markdown file
                                  produced by `policyforge synthesize`. Required
                                  unless --policy is given.
  --standard PATH                 Path to the already-generated Standard
                                  document this Policy or Procedure implements.
                                  Required when --tier policy or --tier
                                  procedure, except with --policy.
  --policy TEXT                   Draft one Policy over every Standard whose
                                  topic names it (--tier policy). Reads the
                                  Policy and its topics from the registry
                                  (--topics), and the Standards from the content
                                  tree.
  --topics PATH                   The topic registry --policy reads (default:
                                  config/topics.yaml).
  --out PATH                      Where to write the drafted document (default:
                                  docs/<tier>s/<synthesis-filename>).
  --history-dir PATH              Where local version history is recorded
                                  (default: output/.history). See `policyforge
                                  history`.
  --overwrite-edits               Replace the target even though it was edited
                                  since `generate` wrote it, or was never
                                  written by `generate`. The replaced file is
                                  recorded in history first.
  --strict                        Refuse, writing nothing (exit 1), when a
                                  drafted Standard or Procedure cites nowhere a
                                  topic anchor the text it was drafted from
                                  carries. Without it the document is written
                                  and the missing anchors are a warning.
  -v, --verbose                   List each organization-defined phrase left as
                                  written.
  --max-cost FLOAT                Refuse a run estimated to cost more than this
                                  many dollars, and stop one whose cost passes
                                  it. Overrides `budget.max_usd` in config for
                                  this run.
  --help                          Show this message and exit.
```

## `history`

```text
Usage: policyforge history [OPTIONS]

  List (or diff) the locally recorded version history for one document; without
  --stream or both --tier and --name, list the documents that have one.

Options:
  --tier [standard|policy|procedure|plan|synthesis|confluence]
                                  Document tier. With --name, that document's
                                  versions; without it, the tier's streams.
  --name TEXT                     Document slug/filename stem - the stem of the
                                  file `policyforge generate` wrote via --out
                                  (e.g. 'authenticator-mgmt' for authenticator-
                                  mgmt.md), or for --tier confluence, the page
                                  title slugified (e.g. 'access-control-
                                  standard').
  --stream TEXT                   One stream by the slug the listing prints,
                                  exactly (e.g. 'standard/access'), whatever its
                                  shape: how to open a record an older version
                                  wrote with no tier or under 'document/'.
                                  Replaces --tier and --name.
  --history-dir PATH              Where local version history is recorded
                                  (default: output/.history).
  --diff TEXT                     Show a unified diff between two versions
                                  instead of listing them: 'N:M' for specific
                                  version numbers (e.g. '2:3'), or 'latest' for
                                  the two most recent versions.
  --since TEXT                    Only versions recorded on or after this ISO
                                  date or time (e.g. '2026-10-01'), read as UTC,
                                  the zone the history records in. With --tier
                                  and --name, that document's versions since
                                  then; otherwise, the streams whose latest
                                  version is since then.
  --json                          Emit version history as JSON instead of text.
  --help                          Show this message and exit.
```

## `init`

```text
Usage: policyforge init [OPTIONS] [DIRECTORY]

  Lay out a PolicyForge project: catalogs, config.yaml, topics.yaml, .gitignore.

  Every command reads `config/` and `data/frameworks/` relative to where it
  runs. A clone of the repository already has them; an installed package
  (Homebrew, pipx, pip) does not, and this writes them. The public-domain
  catalogs are copied in - NIST 800-53, the AI RMF and its Playbook, NIST
  800-171, CSF 2.0, FedRAMP, ARC-AMPE, the HIPAA Security Rule, Privacy Rule and
  Breach Notification Rule, 42 CFR Part 2, Information Blocking and ONC 170.315
  - with a README for each bring-your-own one. It also writes a starter
  `config/config.yaml` (your provider and model, or a local model that needs no
  key, loading 800-53 and the catalogs your scope facts call for) and
  `config/topics.yaml`: the topics the organization's scope facts call for, at
  most 25, with what was folded away and what was not declared named at the top.
  Declare the facts with --builds-software, --own-facilities, --personal-data,
  --baseline and --ai, or under `program:` in config.yaml.

  Never overwrites: a file that already exists is kept, so running it again, or
  inside a clone, changes nothing you have edited. After an upgrade, `--refresh`
  replaces the bundled catalogs and examples that changed and lists them.

Options:
  --provider TEXT                 The model provider for the starter config.yaml
                                  (local, anthropic, gemini, litellm, or another
                                  provider's name with --model). Default: local,
                                  a model on this machine that needs no key.
  --model TEXT                    The model for the starter config.yaml.
  --api-key-env TEXT              The NAME of the environment variable holding
                                  the provider's key. The key itself is never
                                  asked for or written.
  --builds-software / --no-builds-software
                                  Scope fact: the organization builds software
                                  (turns Secure Development on). Left out, it is
                                  undeclared and its topic is left out.
  --own-facilities / --no-own-facilities
                                  Scope fact: the organization runs its own
                                  facilities (turns Physical & Environmental
                                  Security on).
  --personal-data [none|pii|phi]  Scope fact: the personal data handled. pii
                                  adds Privacy; phi adds the HIPAA topics as
                                  well.
  --baseline [none|800-53|fedramp|govramp]
                                  Scope fact: an assessed control baseline,
                                  which keeps Personnel Security and System
                                  Maintenance as topics.
  --ai [none|user|builder]        Scope fact: the organization's role with AI.
                                  user gets three AI topics; builder gets the AI
                                  RMF's five, and up to two more.
  --refresh                       Bring an existing project's bundled catalogs
                                  and example configs up to this version and say
                                  what changed. Your config.yaml and topics.yaml
                                  are not touched, and a replaced file's
                                  previous copy is kept under output/.init-
                                  backup/.
  --dry-run                       Write nothing: print what init would write and
                                  keep, and which topics and catalogs the scope
                                  facts turn on or off against the project's
                                  config/topics.yaml and program.catalogs as
                                  they are now.
  --help                          Show this message and exit.
```

## `library`

```text
Usage: policyforge library [OPTIONS] COMMAND [ARGS]...

  Keep your own licensed catalog's versions, each traceable to its export, with
  a change log between them (a private git repository of their own).

Options:
  --help  Show this message and exit.

Commands:
  add      Add a version: copy the export, parse it with the framework's...
  list     List the library's versions in the order they were added, each...
  log      Print the change logs `library add` wrote between versions,...
  reparse  Re-derive a version's controls.json from its export with today's...
```

### `library add`

```text
Usage: policyforge library add [OPTIONS]

  Add a version: copy the export, parse it with the framework's licensed parser,
  record where both came from, write the change log against the current version,
  then commit and tag `v<version>` in the library.

  Refused before anything is written: a library that isn't a repository of its
  own, sits inside a PolicyForge checkout, or hasn't declared it may hold
  licensed content; a version that exists; an export that is already a version
  under another name; a library with uncommitted changes or no git identity; a
  parse with no controls; a row that would name anything but the library's copy
  of the export.

Options:
  --library DIRECTORY      The library: a git repository of its own whose
                           framework.yaml names the parser and declares
                           `allow_licensed_in_repo: true`.  [required]
  --export FILE            The export as you received it (e.g. your MyCSF
                           export). Copied byte for byte.  [required]
  --version TEXT           The version it is, e.g. 11.7.  [required]
  --content-dir DIRECTORY  Your documents, so the change log names which cite
                           each changed item. Default: the project's content
                           tree, if there is one.
  --help                   Show this message and exit.
```

### `library list`

```text
Usage: policyforge library list [OPTIONS]

  List the library's versions in the order they were added, each with its date,
  who added it, its control count and its export's hash. `*` marks the current
  version, the one `CURRENT` names.

  The order is the commits'. Versions one commit added, as every version in a
  shallow clone is, go by their recorded dates.

Options:
  --library DIRECTORY  The library: a git repository of its own whose
                       framework.yaml declares what it holds.  [required]
  --json               Print the library and its versions as JSON: each
                       version's fields as its provenance.json records them,
                       null where the text form shows ?, and the export's file,
                       size and whole hash.
  --help               Show this message and exit.
```

### `library log`

```text
Usage: policyforge library log [OPTIONS]

  Print the change logs `library add` wrote between versions, oldest first.

  Exits 1 when a version after the first has no change log: the record is
  incomplete, and the output says which.

Options:
  --library DIRECTORY  The library: a git repository of its own whose
                       framework.yaml declares what it holds.  [required]
  --version TEXT       Only the change log arriving at this version. Default:
                       every one, oldest first.
  --help               Show this message and exit.
```

### `library reparse`

```text
Usage: policyforge library reparse [OPTIONS]

  Re-derive a version's controls.json from its export with today's licensed
  parser, when the parser's rules have changed and the export hasn't. The
  export's bytes and the version's name and tag stay as they are; the version's
  provenance.json records the new parse, the rules it was made under and the
  parse it replaces, then the library commits.

  A document built from the replaced parse still traces to the version, as a
  superseded parse: `plan` names it, and runs `map` again, since the crosswalk
  is built from the catalog's bytes.

  Refused before anything is written: a version the library doesn't hold; an
  export whose sha256 isn't the one `add` recorded, or no record of one or of
  its file name; a controls.json changed since it was written; a parser that
  names no rules for its parse; a parse with no controls; a row that would name
  anything but the library's copy of the export; a parse identical to the
  current one; uncommitted changes or no git identity.

Options:
  --library DIRECTORY  The library: a git repository of its own whose
                       framework.yaml declares what it holds.  [required]
  --version TEXT       The version to re-parse, e.g. 11.7.  [required]
  --export FILE        The export the version was added from, for a library that
                       doesn't keep its bytes. Read, never copied in; refused
                       unless its sha256 is the one `library add` recorded.
  --help               Show this message and exit.
```

## `llm-check`

```text
Usage: policyforge llm-check [OPTIONS]

  Confirm your configured API key + model actually work.

  Writes what it found to output/reports/llm-check.json, never the key, so
  `plan` names the check when the llm block changes or the last one failed. The
  record can't see a new key value under the same variable name: after changing
  one, run the check again or `llm-check-retire`.

Options:
  --max-cost FLOAT  Refuse the check, before any request, when its one request
                    (one per hop of a cascade) is estimated to cost more than
                    this many dollars. `plan --run` passes it from the ceiling.
                    Without it the check runs as it always has, under no
                    ceiling.
  --help            Show this message and exit.
```

## `llm-check-retire`

```text
Usage: policyforge llm-check-retire [OPTIONS]

  Mark llm-check's record retired, so `plan` names the check again.

  The record hashes the llm block, not the key, so a new key value under the
  same variable name is invisible to it. Whoever writes the value retires the
  record. Makes no model call and sends nothing: it rewrites output/reports/llm-
  check.json with the reason, and the next llm-check writes a fresh one. A
  record it can't read is nothing to retire, which `plan` names already; one it
  can't write is said in one line, and it exits 1.

Options:
  --reason [key-written|by-hand]  Why: key-written when a key's value was just
                                  written (the console's Provider page), by-hand
                                  otherwise. A word, never a value.  [default:
                                  by-hand]
  --help                          Show this message and exit.
```

## `map`

```text
Usage: policyforge map [OPTIONS]

  Build the NIST-anchored cross-framework crosswalk.

Options:
  --controls PATH  Path to a controls.json. Repeatable. Without it, every public
                   catalog `policyforge frameworks` lists is mapped (not
                   `program.catalogs`: the crosswalk is a mapping resource, not
                   the program's scope); given, it narrows the set to exactly
                   those files.
  --out PATH       Where to write the built crosswalk.
  --help           Show this message and exit.
```

## `matrices`

```text
Usage: policyforge matrices [OPTIONS]

  Write the program's tables as one markdown file, with no model call.

  Topics (owner, review cadence, Policy group, anchored controls, and each
  document's path where it is written), Teams (`org.teams`), Tool roles
  (`org.vendors`) and a Coverage line, read from config and the topic registry.
  A blank stays blank, shown as the documents' placeholder for it, and counted.
  The Coverage line is what `policyforge coverage` reports for the baseline
  `system.overall_categorization` sets (all controls when it is unset), or why
  it refuses a categorization that is no baseline; without the crosswalk
  `policyforge map` builds, it says not built. Any other refusal fails the
  command, which then writes nothing.

Options:
  --out FILE               The markdown file to write.  [default:
                           output/matrices.md]
  --topics PATH            Topic registry (default: config/topics.yaml).
  --controls PATH          Path to a controls.json for the Coverage line, as
                           `coverage` takes it. Without it, `program.catalogs`
                           in config names the set.
  --crosswalk FILE         The crosswalk `policyforge map` builds. Without it
                           the Coverage line says not built.  [default:
                           data/frameworks/crosswalk.json]
  --content-dir DIRECTORY  The content tree each topic's documents are looked
                           for in (default: zardoz.content_dir in config, else
                           docs/).
  --help                   Show this message and exit.
```

## `mcp`

```text
Usage: policyforge mcp [OPTIONS]

  Serve the read-only analyses as MCP tools over stdio.

  Lets Claude Code, Claude Desktop or any MCP client ask this repository which
  controls nobody owns, what a team is accountable for, or where a HIPAA
  citation is addressed - with the content boundary, the ledger and the citation
  checks all still in the path, because the answers come from the same functions
  the CLI calls.

  Read-only, structurally: a test walks this package's AST and fails if any
  module so much as names the publish path. Editing a live policy page stays
  here in the CLI, behind its dry run, macro check, version guard and explicit
  confirmation.

  This speaks stdio and is spawned by a client; it binds no port. Configure it
  as a command, not a URL.

Options:
  --corpus-dir PATH  Synced document snapshot (default: the same one `zardoz`
                     uses).
  --topics PATH      Topic registry (default: config/topics.yaml).
  --help             Show this message and exit.
```

## `model-log`

```text
Usage: policyforge model-log [OPTIONS]

  What was sent to which model, when, and at what cost.

  Every model call this tool makes is recorded - provider, model, the document
  or control it was about, token counts, cost, and a hash of the prompt. Not the
  prompt and not the reply: a record that quoted what it saw would copy licensed
  content into a file, which is the leak it exists to disprove.

  This is the answer to "which documents did that model touch", asked the day a
  model turns out to have been weakening the requirements it cited.

Options:
  --by [model|subject|site|provider|content_class]
                                  What to group the totals by.  [default: model]
  --subject TEXT                  Only calls about this document or control.
  --model TEXT                    Only calls answered by this model.
  --since TEXT                    Only calls on or after this ISO date, e.g.
                                  2026-09-01.
  --run TEXT                      Only calls written under this
                                  POLICYFORGE_RUN_ID, e.g. one Zardoz Console
                                  job.
  --path PATH                     Ledger to read. Defaults to `llm.ledger.path`,
                                  else output/.model-log/calls.jsonl.
  --json                          Emit the spend summary as JSON instead of a
                                  table.
  --help                          Show this message and exit.
```

## `parameters`

```text
Usage: policyforge parameters [OPTIONS]

  Record one decided value per organization-defined parameter.

  SP 800-53 does not say how often to review accounts - it says [Assignment:
  organization-defined frequency] and leaves it to you, 1,210 times across the
  catalog. Today those get decided implicitly inside generated prose, by a model
  with no memory of what it chose for the neighboring control, so the Access
  Control Standard says quarterly and the SSP says annually and nobody decided
  anything.

  A value recorded here is substituted into the control text before synthesis,
  so every document drawn from that control agrees, and the reasoning stays next
  to the value where an assessor can find it.

  A document drafted before a value was decided carries the parameter's token,
  `[Label]{AC-2/frequency}`; `--fill` writes the value there, by key.

Options:
  --controls PATH                 Framework controls.json to read parameters
                                  from. Repeatable. Without it,
                                  `program.catalogs` in config names the set.
  --ledger PATH                   Where decisions are recorded.
  --baseline [low|moderate|high]  Only controls in this baseline. A thousand
                                  parameters is not a to-do list; the ones you
                                  must answer for are.
  --topics PATH                   Only controls your topic registry anchors -
                                  the narrowest useful scope.
  --group                         Summarize by the kind of value being decided
                                  (frequency, personnel or roles) rather than
                                  listing every parameter.
  --init                          Write a ledger covering every in-scope
                                  parameter, preserving any decisions already
                                  recorded.
  --fill PATH                     Write each decided value into these drafted
                                  documents (files, or directories of .md),
                                  where a token names its key. Shows each
                                  sentence first; writes only with --apply.
                                  Repeatable.
  --apply                         With --fill: write the fill the plan shows.
  --history-dir PATH              With --fill --apply: where each document's
                                  text before and after the fill is recorded.
  --help                          Show this message and exit.
```

## `plan`

```text
Usage: policyforge plan [OPTIONS]

  Plan everything the project would rebuild, in dependency order.

  Each step: the command that runs it, what it reads and writes, `run`, `skip`
  or `held` and why, its estimated cost where it spends, what it needs before it
  runs (spend, publish, or the person's word), the steps it runs after, and an
  input it must have that is not there now (`missing`, with the step that writes
  it). Computing it makes no model call and sends nothing off this machine.

  With --run, runs the free steps, asks before each paid or publishing one, and
  leaves the steps that need a person's word. --yes answers the paid steps whose
  estimates the ceiling covers, and nothing else. A publishing step is answered
  only by --publish, naming its page or `all`; under --yes, or where nobody
  answers, it is reported `not run: needs publish` with the page it would have
  sent. A step whose command exits as finishing but leaves the output the plan
  reads its stamp from unwritten did not finish. A step that reads from one that
  failed or did not finish is not run. --only runs the steps named and no other.
  Exits 1 when a step it meant to run (with --only, a step named) didn't finish.

Options:
  --topics PATH       Topic registry the program is built from.
  --controls PATH     Path to a controls.json (one per loaded framework).
                      Repeatable. Without it, `program.catalogs` in config names
                      the set.
  --crosswalk PATH    Where the crosswalk is kept (`policyforge map --out`).
  --parameters PATH   Ledger of decided organization-defined parameter values.
  --out-dir PATH      Where the synthesis files are kept.
  --json              Print the plan as JSON.
  --since PATH        The file that changed: each step says whether the change
                      reaches it.
  --report NAME=FILE  Where a report is kept, if not its canonical file
                      (coverage, satisfies, check, matrices). Repeatable.
  --run               Run the plan's steps, asking before paid and publishing
                      ones.
  -y, --yes           With --run: run the paid steps whose estimates the ceiling
                      (budget.max_usd or --max-cost) covers, unasked. It answers
                      nothing else: never a publishing step.
  --publish PAGE      With --run: publish this document's page (its path in the
                      content tree), unasked; `all` for every page the plan
                      would publish. Repeatable. Pages not named are not
                      published.
  --only LABEL        With --run: run only this step, by its label as --json
                      gives it (repeatable). Steps not named are not run; the
                      document steps the plan runs are one build, named all or
                      none. --yes and --publish still answer within the steps
                      named.
  --max-cost FLOAT    Refuse a run estimated to cost more than this many
                      dollars, and stop one whose cost passes it. Overrides
                      `budget.max_usd` in config for this run.
  --help              Show this message and exit.
```

## `publish`

```text
Usage: policyforge publish [OPTIONS]

  Publish the content tree to the pages its frontmatter declares.

  Each document names its own destination, so the file-to-page mapping lives in
  the repository under review rather than in a workflow argument. A document
  with no `confluence:` block is not published, which is how a draft stays a
  draft.

  A page somebody edited on the wiki since this tool last wrote it is not
  overwritten: it is reported as moved and the run exits non-zero, so a CI job
  fails where it would otherwise have destroyed the edit in silence.

  On Confluence, a new page goes under the page `publish.confluence.parent`
  names in config (a page id, or a title in the document's space), or at the
  space root when it names none. A page that already exists is not moved. If a
  new page's space has no such page, or more than one, the run is refused before
  anything is written, and exits non-zero.

  Plans by default and writes nothing; pass --apply once you have read it.

Options:
  --content-dir PATH              Markdown content tree to publish from.
  --host TEXT                     Confluence base URL. Defaults to
                                  `zardoz.host`.
  --target [confluence|github-wiki]
                                  Which store to publish to. Defaults to
                                  `publish.target`, else confluence.
  --repository TEXT               GitHub wiki repository as owner/name. Defaults
                                  to `publish.github_wiki.repository`.
  --token-env TEXT                Name of the environment variable holding the
                                  GitHub token. Defaults to
                                  `publish.github_wiki.token_env`; without
                                  either, git uses your credential helper.
  --allow-public                  Publish to a wiki that is public, or whose
                                  visibility could not be determined. Licensed
                                  catalog content is never published to a public
                                  wiki whether or not this is passed.
  --only TEXT                     Only publish documents whose path contains
                                  this substring, so a CI job can republish just
                                  what a merge touched.
  --apply                         Actually publish. Without it, plan only.
  --allow-macros                  Publish over pages using macros this tool
                                  cannot round-trip. This flattens them; do not
                                  pass it to get past a skip you haven't read.
  --overwrite-wiki-changes        Overwrite pages changed on the wiki since this
                                  tool last wrote them. That destroys the
                                  change; pull it and review instead unless you
                                  have decided otherwise.
  --allow-secret-findings         Allow publishing documents that contain secret
                                  findings.
  --help                          Show this message and exit.
```

## `pull`

```text
Usage: policyforge pull [OPTIONS]

  Bring live Confluence pages down into the tree as markdown.

  The way back. Somebody will edit the wiki directly - that is what a wiki is
  for - and without this, every such edit is either lost on the next publish or
  quietly makes the repo wrong. Pulling turns it into a diff on a branch.

  Pages using macros this tool cannot round-trip are refused rather than
  written, because the file would look correct and destroy them on the first
  publish.

Options:
  --content-dir PATH              Markdown content tree to write into.
  --host TEXT                     Confluence base URL. Defaults to
                                  `zardoz.host`.
  --topics PATH                   Registry whose declared pages to pull. Ignored
                                  if --title is given.
  --target [confluence|github-wiki]
                                  Which store to pull from. Defaults to
                                  `publish.target`, else confluence.
  --repository TEXT               GitHub wiki repository as owner/name. Defaults
                                  to `publish.github_wiki.repository`.
  --token-env TEXT                Name of the environment variable holding the
                                  GitHub token. Defaults to
                                  `publish.github_wiki.token_env`; without
                                  either, git uses your credential helper.
  --space TEXT                    Pull one page: its space key (Confluence
                                  only).
  --title TEXT                    Pull one page: its exact title.
  --tier [policy|standard|procedure|plan]
                                  Tier for a single --title pull, which decides
                                  where it lands.  [default: standard]
  --apply                         Actually write files. Without it, plan only.
  --allow-macros                  Pull pages whose macros would not survive a
                                  later publish. The file will look correct and
                                  destroy them the first time it is published.
  --help                          Show this message and exit.
```

## `roles`

```text
Usage: policyforge roles [OPTIONS]

  List the tool and team roles config can assign.

  These keys go under `org.vendors` and `org.teams` in config.yaml, and naming a
  role is what makes substitution deterministic: the generator is told what a
  tool is *for* rather than inferring it from a product name, and every
  placeholder for a filled role is then replaced exactly.

  The lists are not exhaustive. They cover what NIST 800-53 and HIPAA Security
  Rule procedures actually reference; a tool fitting none of them goes in the
  list under `org.vendors.other`, beside the roles, or in a plain list.

Options:
  --kind [vendors|teams|all]  Which taxonomy to list.  [default: all]
  --json                      Emit JSON instead: each role's kind (tool or
                              team), key, label, placeholder, description and
                              typical families, the control families the role
                              typically appears in, from the engine's own table
                              and the same on every project; and `unkeyed`, the
                              org.vendors key whose list holds tools fitting no
                              role (null with --kind teams).
  --help                      Show this message and exit.
```

## `satisfies`

```text
Usage: policyforge satisfies [OPTIONS] [DOCUMENT]

  What a published document can be shown against, and how strong the evidence
  is.

  The assessor's direction of travel, from the page rather than the requirement:
  name a document, by its path or with --document, and this reports the
  requirements it cites, the ones those citations reach through the crosswalk,
  and - separately - the controls its topic claims that nothing in the topic
  actually says.

  The citations in the text are the evidence. A topic anchor is an intention, so
  the two are never added together. Every crosswalked mapping says where it came
  from: the published crosswalk, an overlay row somebody reviewed, or an overlay
  row nobody has. The last are shown and marked rather than dropped. No model
  call and no network.

  The crosswalk is anchored on NIST 800-53 and is walked from the NIST
  requirements a document cites, so a document citing none reaches nothing
  through it - and the report says so rather than printing an empty section,
  which on this command would read as an absence of coverage.

  Two resolution rules worth knowing, because the counts look wrong without
  them. Citing an enhancement counts as citing its control, so a topic that
  cites AC-2(3) is not reported as never mentioning AC-2, and one citing Govern
  1.1 is not reported as never mentioning Govern 1 - the same `parent_of`
  reading `coverage` uses, and `drift` for the catalogs topics anchor. And a
  topic's anchors are answered by its documents together rather than one file at
  a time, so a Policy is not reported as missing anchors its own Procedure
  cites; the report names how much it searched. Under --document, one file is
  all there is to search, and it says so.

  With --out, the evidence goes to that file as JSON, under a header naming what
  it was made from (`policyforge plan` compares it).

Options:
  --document PATH          A single markdown document, by path. Repeatable.
  --topic TEXT             Every document of a topic. Repeatable. Matched on a
                           document's frontmatter topic or its filename slug.
  --all                    Every document in the content tree.
  --content-dir DIRECTORY  The markdown tree (default: config's
                           zardoz.content_dir, else docs/).
  --topics PATH            Topic registry (default: config/topics.yaml). Read
                           for a topic's anchors, so 'anchored but cited
                           nowhere' can be reported; the rest works without it.
  --controls PATH          Path to a controls.json. Repeatable - pass the NIST
                           catalog plus every framework you want the documents
                           resolved against. Without it, `program.catalogs` in
                           config names the set.
  --strict                 Exit non-zero if any document cites a requirement no
                           loaded catalog has. A citation pointing nowhere is a
                           defect in the document, so this is the CI gate.
  --require-reviewed       Also exit non-zero if any mapping rests on an overlay
                           entry nobody has reviewed. Separate from --strict:
                           unreviewed is a state of the program, not an error in
                           the document.
  --json                   Emit the evidence as JSON instead of a text report.
  --out FILE               Write the report as JSON to this file, under a header
                           recording what it was made from, instead of printing
                           it. `policyforge plan` runs it to
                           output/reports/satisfies.json.
  --help                   Show this message and exit.
```

## `ssp`

```text
Usage: policyforge ssp [OPTIONS]

  Build a NIST 800-53 System Security Plan as a spreadsheet workbook.

  Writes .xlsx - an open ISO standard that LibreOffice Calc opens and edits
  natively, so no Excel license is needed. Control text is copied verbatim from
  the catalog; only the implementation narratives are LLM-drafted, each from the
  Standard and Procedure sections that cite its control, and those are marked as
  drafts requiring review. See ssp/workbook.py.

Options:
  --controls PATH                 Path to a controls.json. Repeatable - pass the
                                  NIST 800-53 file plus any other framework
                                  whose mappings you want shown as crosswalk
                                  columns. Without it, `program.catalogs` in
                                  config names the set.
  --baseline [low|moderate|high]  Limit the plan to one NIST baseline. Controls
                                  and enhancements are selected independently,
                                  matching NIST's own profiles. Default:
                                  system.overall_categorization in config.
  --system-name TEXT              System name (overrides config.yaml's
                                  system.name).
  --narratives / --no-narratives  Draft implementation descriptions with the
                                  configured LLM (one request per control).
                                  --no-narratives builds the workbook with those
                                  cells left empty. Default: system.narratives
                                  in config, else on.
  --parameters PATH               Path to an organization parameters ledger
                                  (YAML). A missing file is fine - undecided
                                  parameters stay as [Assignment: ...]
                                  placeholders.
  --topics PATH                   Path to an organization topic registry (YAML)
                                  to fill Responsible Role from.
  --content-dir DIRECTORY         Your Standards and Procedures, so each
                                  narrative is drafted from the sections that
                                  cite its control. Defaults to
                                  `zardoz.content_dir`, else docs/.
  --batch                         Submit the narratives as one batch, at half
                                  the price, instead of one request at a time.
                                  The run then waits for the queue rather than
                                  for the model, so use it when nobody is
                                  watching. Anthropic provider only.
  --yes                           Skip the confirmation prompt before making LLM
                                  requests.
  --out PATH                      Where to write the workbook (default:
                                  output/ssp/<system-slug>-ssp.xlsx).
  --max-cost FLOAT                Refuse a run estimated to cost more than this
                                  many dollars, and stop one whose cost passes
                                  it. Overrides `budget.max_usd` in config for
                                  this run.
  --help                          Show this message and exit.
```

## `synthesize`

```text
Usage: policyforge synthesize [OPTIONS]

  Merge/dedupe controls for one topic into synthesized requirement prose.

  Either `--topic-name <registry topic>`, which takes the anchor controls and
  the owning team from config/topics.yaml, or `--topic` plus `--nist-controls`
  for a one-off topic that isn't in the registry.

Options:
  --topic-name TEXT     Name of a topic in the registry (config/topics.yaml).
                        Takes its anchor controls and owning team from there,
                        and records the owner in the output so `generate` names
                        the real team instead of [Responsible Team].
  --topics PATH         Topic registry to resolve --topic-name against.
  --topic TEXT          Ad-hoc topic name, when not using the registry. Requires
                        --nist-controls.
  --nist-controls TEXT  Comma-separated NIST control IDs anchoring an ad-hoc
                        topic, e.g. IA-5,IA-5(1). Ignored when --topic-name is
                        given.
  --controls PATH       Path to a controls.json (one per loaded framework).
                        Repeatable. Without it, `program.catalogs` in config
                        names the set.
  --crosswalk PATH      The crosswalk.json `policyforge map` wrote. The
                        crosswalk a topic is synthesized from is built from the
                        loaded catalogs, as `coverage` builds it; a topic this
                        file reaches the same way is drafted from the file, so
                        its request and its recorded inputs stay as they were.
                        Missing is fine.
  --parameters PATH     Ledger of decided organization-defined parameter values.
                        Missing is fine - undecided parameters stay as
                        [Assignment: ...] placeholders.
  --out-dir PATH        Directory to write the synthesized topic markdown into.
  --segment TEXT        Synthesize one segment the topic fans out to (its
                        `procedures:` in the registry): from that segment's
                        catalogs only, into <topic>--<segment>.md, the file its
                        segment Procedure is drafted from. Needs --topic-name.
  --strict              Refuse, writing nothing (exit 1), when the synthesis
                        mentions nowhere an anchor whose requirement went to the
                        model. Without it the synthesis is written and the
                        missing anchors are a warning.
  -v, --verbose         List each organization-defined phrase left as written.
  --max-cost FLOAT      Refuse a run estimated to cost more than this many
                        dollars, and stop one whose cost passes it. Overrides
                        `budget.max_usd` in config for this run.
  --help                Show this message and exit.
```

## `topics`

```text
Usage: policyforge topics [OPTIONS] [COMMAND] [ARGS]...

  List the registry's topics, their owners, and whether each declared page is
  written down: what the shell's /topics prints.

Options:
  --topics PATH            Topic registry (default: config/topics.yaml).
  --content-dir DIRECTORY  The markdown tree (default: config's
                           zardoz.content_dir, else docs/).
  --json                   Emit JSON instead: each topic's owner, anchors,
                           cadence, description and declared pages, and where
                           the pages were looked for.
  --help                   Show this message and exit.

Commands:
  anchor  Anchor every in-scope 800-53 control no topic owns, by the...
```

### `topics anchor`

```text
Usage: policyforge topics anchor [OPTIONS]

  Anchor every in-scope 800-53 control no topic owns, by the registry rule; or
  make one chosen change to a topic's anchors.

  Each one goes, in order, to: the area an override names for its subject (the
  privacy program to Privacy, SR-7 to supplier risk); the topic that owns its
  parent; the topic anchoring most of its family; or the convergence area naming
  its family, else the topic that area folds into. An enhancement whose control
  is placed is claimed through that anchor. Every anchor is printed with the
  step that placed it, and the registry's comments and order are kept.

  A chosen change (`--topic T --add ID`, `--topic T --remove ID`, or `--move ID
  --to T`) is written as it is named, the registry's comments and order kept. It
  is refused whole, with nothing written, when it can't be made as named (a
  topic not in the registry; an id the topic already anchors, or doesn't; a move
  that names no single topic to leave; a topic whose anchors aren't a block list
  with one in it, so a topic with none yet takes no first one here; an anchor
  not on a line of its own; a topic left with no anchor; a registry that would
  read back as more than that change), and when it gives coverage a problem the
  registry didn't have: a topic newly anchoring an id no catalog in scope has
  (counted per topic, as coverage counts it, so moving such an id is refused
  too), or a control two topics claim, newly or with a claimant the change adds
  to an old contest. A change that narrows an old contest is written. A control
  no owned topic claims after the change is named, not refused.

Options:
  --topics PATH    Topic registry (default: config/topics.yaml).
  --controls PATH  Path to a controls.json. Repeatable. Without it,
                   `program.catalogs` in config names the set.
  --fill           Write the anchors into the registry. Without it, print them
                   and write nothing.
  --topic TEXT     The topic --add or --remove changes; with --move, the topic
                   the id leaves (default: the one topic anchoring it).
  --add TEXT       Anchor this id to --topic, and write it.
  --remove TEXT    Take this anchor from --topic, and write it.
  --move TEXT      Move this anchor to the topic --to names, and write it.
  --to TEXT        The topic --move hands the anchor to.
  --json           With --add, --remove or --move: print the outcome as JSON.
  --help           Show this message and exit.
```

## `wiki-drift`

```text
Usage: policyforge wiki-drift [OPTIONS]

  Which published pages changed on the wiki since this tool wrote them.

  The question a policy owner asks before a review cycle. `publish` answers it
  too, but only as the reason it refused to write, which is the wrong moment to
  find out. This writes nothing and prints the `pull` command that would bring
  each edit into the repository as a reviewable diff.

  A page whose body already says what the repository says is in sync, whoever
  wrote its latest version.

Options:
  --content-dir PATH              Markdown content tree to compare against.
  --host TEXT                     Confluence base URL. Defaults to
                                  `zardoz.host`.
  --target [confluence|github-wiki]
                                  Which store to compare against. Defaults to
                                  `publish.target`, else confluence.
  --repository TEXT               GitHub wiki repository as owner/name. Defaults
                                  to `publish.github_wiki.repository`.
  --token-env TEXT                Name of the environment variable holding the
                                  GitHub token. Defaults to
                                  `publish.github_wiki.token_env`; without
                                  either, git uses your credential helper.
  --only TEXT                     Only look at documents whose path contains
                                  this substring.
  --fail-on-change                Exit non-zero when any page has moved, so a
                                  scheduled run is the notification.
  --help                          Show this message and exit.
```

## `zardoz`

```text
Usage: policyforge zardoz [OPTIONS] [COMMAND] [ARGS]...

  Ask questions about your published policy set, conversationally.

  Run with no subcommand to open the shell. Zardoz reads; it does not write. To
  change a page, run `policyforge edit-topic` yourself: every change to a live
  page goes through that command's gates.

Options:
  --topics PATH      Topic registry to load, for ownership and page lookups.
  --corpus-dir PATH  Where the synced document snapshot lives.
  --no-art           Skip the floating head on launch.
  --plain            Drop the Zardoz voice from the shell chrome entirely.
                     Answers are plain either way - this only affects greetings,
                     prompts and errors.
  --json             Print one JSON document per line answered, and nothing
                     else, on stdout: the answer, its numbered sources and its
                     checks as separate fields. The banner, notes, prompt and
                     goodbye go to stderr.
  --help             Show this message and exit.

Commands:
  discover  Propose a topic registry from a space or content tree nobody...
  sync      Build the local snapshot Zardoz answers from.
```

### `zardoz discover`

```text
Usage: policyforge zardoz discover [OPTIONS]

  Propose a topic registry from a space or content tree nobody has cataloged.

  Most of the grouping is already written down, just not as data: a governance
  space names its pages by convention (Access Control Policy, Access Control
  Standard) and cites the same controls throughout a related set, and a content
  tree's files name their topic and tier. Those signals are exact and free, and
  they place the majority of a real set with no model involved. The LLM is used
  only for the residue.

  Every proposed owner is [UNASSIGNED]. A wrong owner in a compliance artifact
  is worse than a blank one.

Options:
  --space TEXT           Confluence space key to crawl. Or --content-dir.
  --content-dir PATH     Markdown content tree to read, as `zardoz sync` does.
                         Defaults to `zardoz.content_dir`, then docs/. Needs no
                         Confluence.
  --host TEXT            With --space: Confluence base URL. Defaults to
                         `zardoz.host`.
  --out PATH             Where to write the proposal. Deliberately not
                         topics.yaml - it needs owners set before it is usable.
  --max-results INTEGER  With --space: refuse to crawl a space larger than this
                         rather than proposing a registry from an arbitrary
                         subset of it.  [default: 500]
  --no-llm               Group only by naming convention and control citations.
                         Pages no convention reaches are listed rather than
                         clustered.
  --help                 Show this message and exit.
```

### `zardoz sync`

```text
Usage: policyforge zardoz sync [OPTIONS]

  Build the local snapshot Zardoz answers from.

  Reads a markdown content tree, a Confluence space, or both. Markdown needs no
  credentials at all, so a repo-backed document set can be synced and questioned
  offline. Where both are configured the tree wins: in that arrangement the file
  is the source of truth and the page is a copy of it.

  Documents that know their owner - from the topic registry, or from their own
  frontmatter - are trusted; everything else is supporting context that answers
  may use and will say they used.

  The snapshot lives in a directory this tool owns. A directory that holds
  anything else, or that is or contains the content tree, is refused before
  anything is written.

Options:
  --content-dir PATH       Markdown content tree to read. Defaults to
                           `zardoz.content_dir` in config.yaml. Needs no
                           credentials.
  --host TEXT              Confluence base URL. Defaults to `zardoz.host` in
                           config.yaml. Omit to sync from markdown only.
  --supporting-space TEXT  Extra space to pull as unowned supporting context.
                           Defaults to `zardoz.supporting_space` in config.yaml.
                           Omit for registry pages only.
  --max-results INTEGER    Refuse to walk a supporting space larger than this,
                           rather than silently syncing an arbitrary subset of
                           it.  [default: 500]
  --allow-empty            Let a sync that resolves nothing clear the existing
                           corpus. Without this, a run that finds no documents
                           leaves the previous snapshot alone.
  --adopt-corpus           Take on a corpus an earlier version wrote at
                           --corpus-dir, which carries no marker. A sync then
                           removes only what that corpus's manifest lists.
  --help                   Show this message and exit.
```
