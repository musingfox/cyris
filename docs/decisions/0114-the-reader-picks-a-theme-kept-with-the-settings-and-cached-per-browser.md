---
status: accepted
date: 2026-12-20
decision-makers: "the owner"
---

# The reader picks a theme, kept with the settings and cached per browser

## Context and Problem Statement

[ADR-0013](0013-reader-type-size-is-injected-by-the-worker.md) made the type size the only live
reader preference and did not open a theme override: the colour literals then were hand-derived
from one palette, so overriding `--accent` would have left parts of a page behind. Since then every
page takes one of four palettes that differ only in colour, declared on `:root[data-theme="…"]`
from `src/cyris/adapters/output/palettes.json`, and a page with no `data-theme` follows the
system (docs/design/ui-language.md §2 *Palettes*). Nothing lets a reader choose one. Where should
the choice live, and how does a page show it before it is first drawn?

## Considered Options

* Keep it in the browser alone (`localStorage`)
* Keep it with the other grade D settings, and inject it into each page as the Worker injects the
  type size
* Keep it with the other grade D settings, and cache it per browser for a head script to apply

## Decision Outcome

Chosen option: "keep it with the settings, and cache it per browser", because the owner chose a
theme that follows the reader to each device they sign in on (2026-12-20), and only a script that
runs before the first paint shows it without a flash on every edition, a local install's pages and
a file opened directly included.

* `interface.theme` is an optional grade D key: "system" (its default) or a palette's name. It is
  saved through `POST /api/settings/values` like any plain key, and refused otherwise, by
  `validate_setting` and on the hosted Worker by `hosted_settings_rules.js`.
* Every page's head runs `templates/_theme_script.html.j2` before any style. It sets `data-theme`
  from `localStorage` `cyris-theme`, or from the `data-theme-saved` attribute a page was served
  with, and caches that one; a value no palette has sets none. The Worker-written hosted pages carry
  the same script, allowed by its hash (`shared_settings.build.json` `theme_script`).
* The server's value reaches the cache through calls a page already makes: `GET /api/vote` answers
  `theme`, and `GET /api/settings` carries the key. A hosted tenant's page is sandboxed to an
  opaque origin with no storage, so the hosted Worker marks the page it serves a signed-in reader
  with `data-theme-saved`, read from the tenant's own object.
* The app Worker and the hosted Worker read the key as they read the type size: one read per
  isolate for 60 s, forgotten on a values save, "system" on any failure.

The type size stays injected by the Worker; this decision supersedes ADR-0013 only in its
"only live reader preference" and in its theme bullet.

### Consequences

* Good, because a reader's theme reaches every page they open, on every device they sign in on.
* Good, because no page waits on a request before it is drawn, and no new request is made.
* Bad, because a browser shows its cached theme until the page's own call answers: a theme changed
  on another device shows on this one after that call, and a signed-out page, which makes none,
  keeps the cache.
* Bad, because an app Worker isolate may answer a theme up to 60 s old after a save from another
  isolate, as for the type size.
* Neutral, because mail keeps its own light and dark palettes and takes no reader theme.

## More Information

* The palettes and how a reader picks one: docs/design/ui-language.md §2 *Palettes*.
* Where the key is read outside a run: docs/architecture.md §5 *Where grade D lives*.
