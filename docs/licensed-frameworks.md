# Licensed frameworks

## What a licensed catalog is

Some frameworks are published under terms that don't allow redistribution:
HITRUST CSF, GovRAMP and the SOC 2 Trust Services Criteria among them. You
can use one with PolicyForge if your organization holds a license for it,
but PolicyForge never ships one. Those catalogs are bring-your-own, and the
public tool carries a README for each and no data.

PolicyForge reads a catalog as licensed when any of these holds:

- it sits under `local_content/`;
- its ETL envelope says `"license": "licensed"`;
- its `framework.yaml` doesn't declare it public domain (a manifest that can't be read counts as licensed);
- a document's front matter says `content_class: licensed`, at the top or under `generated_by:`;
- the file lies under no project (no `config/` above it) and outside the directory
  you started in, so nothing can say what it is.

## Sending licensed content to a hosted model

Whether your licensed content may go to a hosted model provider is settled
by your organization's own agreements, with the framework's licensor and with
the provider. PolicyForge doesn't decide it for you, and it doesn't refuse.

When licensed content goes past a local model, PolicyForge prints one line
on stderr, once per process. The line names the licensed catalogs the
project holds and the provider, and points here. From `generate`,
`synthesize` and `ssp`, when the content reads as licensed only because
nothing could say what its file is, the line names that file and says so;
`policyforge boundary --path` shows the same reason. Under the MCP server or
the HTTP service, stderr is the service's log, so the line lands there and
never reaches a client. It never appears in a document,
an export, a Confluence page or a tool result. Publishing or pulling a
licensed document to or from a Confluence host off this machine prints the
same line.

`policyforge doctor` and `policyforge llm-check` report the licensed
catalogs and whether a provider is declared, as information, never as a
failure.

## What the ledger records

Every model call is a row in the ledger, `output/.model-log/calls.jsonl` by
default. Read it with `policyforge model-log`. A row records the provider,
its class, the model, the document or control, the content's class
(`licensed` for licensed content), the tokens, the cost, a hash of the
prompt, and any declared agreement. From `generate`, `synthesize` and
`ssp`, for a file nothing could classify, `content_reason` names the file
and says it was treated as licensed. It
never records the prompt itself.
A Confluence page isn't a model call, so it has no row.

## The two config keys

`llm.licensed_agreement` is optional. Declare it when your organization has
an agreement that covers sending licensed content to the configured
provider. It silences the notice for that provider, and each licensed call
records the declaration in the ledger.

```yaml
llm:
  licensed_agreement:
    provider: anthropic        # must match llm.provider
    model: claude-opus-5-5     # optional
    reference: DPA-2026-014    # optional: your agreement's own reference
```

For `openai-compat`, the local alias, and `litellm` with an `api_base`, add
`base_url`, matched by scheme, host and port. For `litellm` with no
`api_base`, add `vendor` (for example `openrouter`).

`standards.quote_licensed` is on by default. A Standard built on a licensed
catalog quotes the requirement text it cites, from your own copy of the
catalog, as it does for a public one. If your license doesn't allow that
text in your own documents, set it to `false`. The Standard then lists that
catalog by its id and title and quotes none of its text. Left unset or
blank, the setting is on. A value that is neither `true` nor `false`, such
as the quoted string `"false"`, quotes nothing, and `generate` says so.

```yaml
standards:
  quote_licensed: false
```

A Standard already written follows a change to the setting at the next
`build` or `generate`: its source blocks are rebuilt from the requirement ids
they already list, each quoted once, at its first citation, and its body hash
is recorded again. A Standard edited by
hand since `generate` wrote it is named and left as it is. Regenerate it to
rebuild its blocks.

A statement with an accepted breakdown in `config/elements/` has its
elements listed beneath it in the source block, under "Elements (the
organization's breakdown)", each by its label (`01.a Level 1 #n`). The
breakdown is yours, not the framework's. Each element's text is quoted where
its statement's is, and listed by label alone where it isn't. A Standard
written before the set was accepted gets the list at the next `build` or
`generate`, as above, and `check` warns until then. `check` reports a list
that differs from the accepted set as an error.
