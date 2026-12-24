# PolicyForge

**Security compliance documentation for organizations running NIST 800-53,
HIPAA, FedRAMP, ARC-AMPE and CSF 2.0.**

PolicyForge turns overlapping control catalogs into policies, standards and
procedures an engineer can execute. Every topic has one accountable owner. It
uses an LLM you bring the API key for, grounded in the control text you
supply rather than in the model's memory of a framework. HITRUST, GovRAMP and
SOC 2 are supported through the licensed-framework plugin.

**Documentation, guides and support: [zardoz.io](https://zardoz.io).**

## Install

With Homebrew (macOS and Linux):

```bash
brew install rdazzleman/tap/policyforge
```

Without Homebrew:

```bash
pipx install git+https://github.com/rdazzleman/policyforge@v1.9.1
```

The optional extras (`bedrock`, `vertex`, `litellm`, `mcp`) aren't in the
Homebrew formula. With pipx, add them as `policyforge[mcp] @ git+…`.

<!-- The MCP registry reads the line below to tie the PyPI package to server.json's name. -->

<!-- mcp-name: io.github.rdazzleman/policyforge -->

## Quick start

Lay out a project, build the documents, check them, and publish:

```bash
policyforge init my-policies
cd my-policies
policyforge llm-check
policyforge build
policyforge check
policyforge publish
```

You get Standards, Procedures and Policies in `docs/` (or under
`zardoz.content_dir`), syntheses in `output/synthesis/`, the version history in
`output/.history/`, and a record of every model call in `policyforge model-log`.
A Policy is drafted only once every topic naming it has a Standard (`build`
holds it with a reason; there is no partial Policy, which would assert coverage
it does not have).

`init` starts you on a local model, with no key and no charge: start the model
server it names before `llm-check`. After changing a key's value in the shell or
`.env`, run `llm-check` again or `llm-check-retire`: the plan can't see a key's
value. `--provider anthropic` or another chooses a hosted one, with its key in
the variable `config/config.yaml` names, and
`build --dry-run` prints the plan and its estimated cost first. `publish` needs
somewhere to write (`zardoz.host`, or `publish.target` for a GitHub wiki), prints
its plan, and writes nothing until you pass `--apply`.

`policyforge matrices` writes the program's topic, team and tool-role tables
and its coverage line to markdown with no model call. Once published,
`policyforge zardoz` answers questions about your policy set conversationally.

Roles nobody has filled in stay as visible placeholders, such as
`[Identity Provider]`, rather than guesses. `policyforge roles` lists them;
fill them in under `org:` in `config/config.yaml` and build again. Tools
that fit no role go in the list under `other`:

```yaml
org:
  vendors:
    identity_provider: Okta
    ticketing: Jira
    other: [Wiz, Tailscale]
```

## What you may redistribute

Each catalog's own README says where it came from and how it may be cited.

| Framework                                   | License                           | In this repository                                |
| ------------------------------------------- | --------------------------------- | ------------------------------------------------- |
| NIST SP 800-53 Rev 5                        | US government work, public domain | `data/frameworks/nist-800-53-r5/`                 |
| NIST SP 800-171 Rev 3                       | US government work, public domain | `data/frameworks/nist-800-171-r3/`                |
| NIST CSF 2.0                                | US government work, public domain | `data/frameworks/nist-csf-2-0/`                   |
| NIST AI RMF 1.0                             | US government work, public domain | `data/frameworks/nist-ai-rmf/`                    |
| NIST AI RMF Playbook                        | US government work, public domain | `data/frameworks/nist-ai-rmf-playbook/`           |
| FedRAMP                                     | US government work, public domain | `data/frameworks/fedramp/`                        |
| ARC-AMPE                                    | Published by CMS, public domain   | `data/frameworks/arc-ampe/`                       |
| HIPAA Security Rule                         | Federal regulation, public domain | `data/frameworks/hipaa-security-rule/`            |
| HIPAA Privacy Rule                          | Federal regulation, public domain | `data/frameworks/hipaa-privacy-rule/`             |
| HIPAA Breach Notification Rule              | Federal regulation, public domain | `data/frameworks/hipaa-breach-notification-rule/` |
| ONC certification criteria (45 CFR 170.315) | Federal regulation, public domain | `data/frameworks/cfr-170-315-onc-certification/`  |
| Information blocking (45 CFR 171)           | Federal regulation, public domain | `data/frameworks/cfr-171-information-blocking/`   |
| SUD patient records (42 CFR Part 2)         | Federal regulation, public domain | `data/frameworks/cfr-42-part-2-sud-records/`      |
| HITRUST CSF, HITRUST AI                     | Licensed by HITRUST               | Never bundled: bring your own                     |
| GovRAMP                                     | No redistribution grant found     | Never bundled: bring your own                     |
| SOC 2 Trust Services Criteria               | Licensed by the AICPA             | Never bundled: bring your own                     |

How PolicyForge treats a licensed catalog you bring, and what it records when
one goes to a hosted model, is in [docs/licensed-frameworks.md](docs/licensed-frameworks.md).
The loaders for the bring-your-own frameworks are in the licensed-framework
plugin, which is distributed separately from the public PolicyForge (to ask for it, email [info@zardoz.io](mailto:info@zardoz.io?subject=PolicyForge%20licensed-framework%20plugin)).

## More

- **Guides, configuration and everything else:** [zardoz.io](https://zardoz.io)
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Reporting a vulnerability:** [SECURITY.md](SECURITY.md)
- **How the project uses AI:** [responsible use](https://zardoz.io/trust/responsible-ai/) and [the system card](https://zardoz.io/trust/system-card/)
- **Security, trust and measurements:** [zardoz.io/trust](https://zardoz.io/trust/)
- **License:** [LICENSE](LICENSE) (Apache 2.0)
