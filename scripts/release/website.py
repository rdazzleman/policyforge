"""The website in the cut: a recorded check before the tag, the user's push after the publish.

The site (Forgejo `policyforge/zardoz-site`, mirrored to GitHub Pages) quotes
commands, flags, counts and figures that a release re-measures, and it is no
step of the engine's own gates. So a cut could tag an engine whose site still
described the last release, and nobody was told.

Two steps, and nothing else:

- `site` (before the main merge, and again at the tag): the cut refuses to go
  on until it is given `--site <site commit>@<engine tip>` and the tip is the
  release PR's head, the commit being released. The record says product's
  content review of the site was done against that engine commit; this
  tooling records it and checks its shape and its tip, and does not do the
  review.
- `site-push` (after the tag, after `publish` and `release-check`, which are
  `scripts/publish_public.py`'s): prints the user's push of the site commit.
  The order is tag, tap, site push: the site's install lines name this
  version, so they go live only once the tap and the mirror carry it and the
  user has run the PyPI upload line `publish_public.py` prints (it uploads
  nothing itself). `publish_public.py` runs later and apart from this cut, so
  nothing here can tell that it has run; the printed lines say to wait for it,
  and the wording and the place are what a test holds. The record of the local
  release on the tracking issue (`local-record`) follows this step. **No session
  pushes the site, and nothing here reads the site repository**: the record is
  a string.
"""

from __future__ import annotations

import release_check

from .engine import FORGEJO_URL, Check, Context
from .forge import _release_pr
from .install import _tagged


def _site_tip(ctx: Context) -> str:
    """The engine commit being released: the release PR's head, which the
    installs and the tag are proven against."""
    pr = _release_pr(ctx)
    return (pr.get("headRefOid") or "") if pr else ""


def _site_checked(ctx: Context) -> Check:
    tip = _site_tip(ctx)
    why = release_check.site_refusal(ctx.site, tip)
    if why:
        return Check(False, [why])
    site, _ = release_check.parse_site_record(ctx.site) or ("", "")
    return Check(
        True,
        [
            f"site commit {site[:12]} was checked against the engine tip {tip[:12]} "
            "(the release PR's head); recorded, not re-done here"
        ],
    )


def site_push_lines(ctx: Context) -> list[str]:
    """The user's site push, as commands: never run by a session."""
    record = release_check.parse_site_record(ctx.site)
    assert record is not None, "site_push_lines is read after the site record holds"
    site = record[0]
    url = f"{FORGEJO_URL}/{release_check.SITE_REPOSITORY}.git"
    minor = ".".join(ctx.version.split(".")[:2])
    prefix = f"git -C <your {release_check.SITE_REPOSITORY} clone> push {url} {site}"
    return [
        f"the site's push is yours, and comes after the publish: run it only once "
        f"scripts/publish_public.py has put {ctx.version} on the tap and the mirror and you have "
        f"run the PyPI upload line it printed, because the site's install lines name it; "
        f"no session runs it (site commit {site[:12]}, "
        f"checked against engine tip {record[1][:12]}):",
        f"  {prefix}:refs/heads/{release_check.SITE_PUBLISH_BRANCH}",
        f"  {prefix}:refs/heads/{minor}",
    ]


def _site_push(ctx: Context) -> Check:
    """Print the site push for the user, after publish and release-check in the plan.

    Holds only with a tag and a site record, so it never prints a push for a
    release not tagged; whether publish_public.py has run is not measured here,
    the lines say to wait."""
    tagged = _tagged(ctx)
    if not tagged.ok:
        return Check(False, ["the tag is not on Forgejo yet, so there is no site push to print"])
    checked = _site_checked(ctx)
    if not checked.ok:
        return Check(False, checked.measured)
    return Check(True, site_push_lines(ctx))
