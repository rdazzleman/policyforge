"""Whether a drafted reply is one whole document (555, product's spec 7680).

A local reasoning model wrote a Policy whose reply held its working text, two
full copies of the document and a stray `</think>`, and the run wrote it and
reported success. Cutting through the stray tag (`llm/_inline_thinking`) left
one Enforcement paragraph. Neither is a document, and neither is written: the
model call re-sends a reply named here once, then fails (`effort._complete`).

For the tiers whose prompt asks for "a single '#' document title" and '##'
sections: the Standard, the Policy, the Procedure, and the Policy drafted from
its Standards. Acceptable use and the plans ask for no title, and are not
checked here. Headings in a fenced code block are text.

A reply is not one document when:

- it holds two `# ` titles;
- a `##` section's heading appears twice (numbering, emphasis, case and
  spacing ignored, as `policy_group` compares headings);
- **reasoning was cut from it and no `#` or `##` heading is left.** The cut
  left a fragment, and the document was on the reasoning side of the
  model's own marker. A reply nothing was cut from keeps today's handling
  however it is headed: nothing of it was lost.

An empty reply is not named here: it takes `effort.document_text`'s path, as
before.
"""

from __future__ import annotations

from policyforge.generate.policy_group import _headings, _key


def flaw(response) -> str | None:
    """What makes `response` not one whole document, or None."""
    text = (getattr(response, "text", "") or "").strip()
    if not text:
        return None
    heads = _headings(text)
    titles = [title for _, level, title in heads if level == 1]
    if len(titles) > 1:
        return f"{len(titles)} '# ' titles"
    seen: set[str] = set()
    for _, level, heading in heads:
        if level == 2:
            if _key(heading) in seen:
                return f"'## {heading}' twice"
            seen.add(_key(heading))
    cut = getattr(response, "stripped_reasoning_chars", None)
    if cut and not any(level <= 2 for _, level, _ in heads):
        return f"no '#' or '##' heading left after {cut:,} characters of reasoning were cut"
    return None
