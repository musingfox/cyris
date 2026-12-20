---
status: accepted
date: 2026-12-13
decision-makers: "the owner"
---

# The tour's demo issue is drawn at build time by the real renderers and served by the hosted Worker, apart from the reader's data

> **Superseded in part by [ADR-0115](0115-the-hosted-workers-build-modules-are-built-not-committed.md)
> (2026-12-20):** `tour.build.json` is no longer committed and is built before every run that reads
> it, so the size a commit may hold, the "third committed file" and the committed file's test no
> longer apply. The rest of this record stands.

> **Superseded in part by [ADR-0102](0102-the-interface-has-its-own-language-setting.md):** the tour's demo pages are served in the catalog the tenant's `interface.language` reaches, else its `digest.output_language`. The rest of this record stands.

> Superseded in part by [ADR-0096](0096-after-the-tour-the-quiet-page-offers-the-first-issue-rather-than-opening-it.md)
> (2026-12-13). The waiting page the tour ends on no longer opens a published issue by itself: it
> offers `Read it`, and the reader opens it. The rest of this record stands.
>
> Superseded in part by [ADR-0098](0098-the-tours-gmail-verification-mail-names-gmails-own-sender-and-link-host.md)
> (2026-12-14). The demo's Gmail verification mail names Gmail's own sender and a `vf-` link on
> `google.com`, so the Inbox draws its `Confirmation link`; every other URL stays under `.invalid`.
>
> Superseded in part by [ADR-0100](0100-the-tours-inbox-shows-the-readers-own-newsletter-address.md)
> (2026-12-15). The demo settings page's Inbox shows the reader's own newsletter address, read by
> the Worker as it serves the page, and Copy gives it to them; a reader with none sees the invented
> one, as before.

## Context and Problem Statement

A new hosted reader waits minutes for their first issue. The owner decided on 2026-12-12 and
2026-12-13 that the wait should teach: from the waiting page, a tour over a demo issue and the
settings page, in three chapters (the page, forwarding newsletters, the reader's AI tool). The tour
runs on a digest page and the settings page as they are, so a reader learns the pages they will
use. A throwaway prototype the owner approved drew both pages with the product's own renderers
from an invented issue and invented answers. The
hosted Worker runs no Python ([ADR-0043](0043-one-settings-page-an-edition-locks-a-key.md)),
a reader waiting for a first issue has no issue and no run container up, and a demo vote or setting
must never reach the reader's tenant.

## Decision Drivers

* The pages are the product's own, drawn by `HtmlDigestWriter.render` and `settings.html.j2`.
* Nothing the reader does in the tour writes to their tenant.
* No real issue carries the tour.
* The Worker serves it with no Python, no container and no per-tenant state.

## Considered Options

* Build the demo pages at build time, per catalog, into a committed build file the Worker serves
* Render the demo issue per request in the run container
* Write the demo issue into each tenant's `hosted_pages` at its setup
* Lay the tour over the reader's real pages
* A hand-written HTML mock of the pages

## Decision Outcome

Chosen option: build time, per catalog, because it is the only one that keeps the real pages
and needs neither a container nor tenant state.

* The demo issue is an invented `DigestContent` per catalog language, data in
  `src/cyris/tour_issue.json`; every outlet, article, address and person is made up, every URL is
  under a reserved TLD (`.invalid`).
* `scripts/build_shared_settings.py` also writes `workers/app/src/tour.build.json`: each catalog's
  demo digest page (`HtmlDigestWriter.render`, with the reader site's links and `hosted=True`) and,
  with the newsletter chapter, its demo settings page (the built settings page), each with the
  tour's entry module and the hashes of its inline blocks, and the settings routes' answers made by
  `TriageServer` with the hosted locks. The tour's script, style and words are `/static/` files and
  catalog keys, never inlined into a page. Its `/static/` files the settings page does not already
  load are held in this file too, so the settings build stays under the size a commit may hold.
* The hosted Worker serves `/tour` and `/tour/settings` to a live session, in the catalog the
  tenant's output language reaches, with no vote token and no form token, under a policy whose
  `connect-src` names only `/static/i18n/`. A stub in the page answers every other route the
  page's own code calls; a write is refused in words.
* The tour itself never reads the reader's first issue (the owner's review, 2026-12-13): it ends,
  or is left, on the waiting page, which opens a published issue by itself as it does today.
* An issue a run writes is never touched: the tour is added to the demo pages by the build alone,
  and an issue page's sandboxed policy loads no `/static/` script in any case.

### Consequences

* Good, because the tour shows exactly what the product draws, and a template change reaches the
  demo at the next build, which `tests/test_build_tour.py` forces.
* Good, because a demo vote or a demo save cannot reach the tenant: the page holds no token the
  routes take, and the browser refuses any request the stub did not answer.
* Bad, because the Worker bundle grows by the two pages per catalog. With the demo issue alone,
  on 2026-12-13, `tour.build.json` is 281 KB and `wrangler deploy --dry-run` of the hosted Worker
  uploads 2,548 KiB, 734 KiB gzipped.
* Neutral, because a waiting reader's first screen of the demo issue, the page and every file it
  loads but the fonts, transfers 51 KB gzipped (en; 53 KB zh-Hant), 44 KB with brotli
  (`uv run python scripts/tour_probe.py --weight`), under the 120 KB the tour's plan set as a
  provisional budget.
* Bad, because a template change rebuilds a third committed file.
* Neutral, because the demo stores nothing: the step lives in the address.

### Confirmation

`tests/test_build_tour.py` (integration) holds the committed file to the build;
`workers/app/test/hosted_tour.test.js` holds the route, the policy and that no tenant data is read
but the output language; `tests/test_html_digest.py` holds that `render` never names the tour; the
tour probe (`scripts/tour_probe.py`) holds that every request a demo page makes is answered by its
stub or the one allowed route.

## Pros and Cons of the Options

### Render the demo issue per request in the run container

* Good, because nothing is committed.
* Bad, because a reader waiting for their first issue would start a container for a page that
  never changes.

### Write the demo issue into each tenant's `hosted_pages` at its setup

* Good, because the Worker serves it as any issue.
* Bad, because it is tenant state, and the tenant's issue page policy loads no `/static/` script
  for the tour to run.

### Lay the tour over the reader's real pages

* Good, because the reader sees their own sources.
* Bad, because a reader waiting for their first issue has no issue to lay it over, and a vote in
  the tour would be a real vote.

### A hand-written HTML mock of the pages

* Good, because it is small.
* Bad, because it drifts from the pages it teaches the moment a template changes.
