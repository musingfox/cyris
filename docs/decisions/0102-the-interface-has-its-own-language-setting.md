---
status: accepted
date: 2026-12-16
decision-makers: owner
---

# The interface has its own language setting, apart from the digest's output language

> **Superseded in part by [ADR-0103](0103-changing-a-language-leaves-the-issues-already-made.md):** the unset rule for an issue's pages follows ADR-0103.

## Context and Problem Statement

ADR-0027 chose that the UI is worded in `digest.output_language` and rejected a separate UI-language
setting as "a second setting for a combination no reader has asked for". The owner now wants the two
apart: the language of a digest's content and the language of the interface are different choices, and
the interface will later carry other preferences, such as a colour theme, in a block of its own.

## Decision Drivers

* A reader chooses the language of the summaries and the language of the interface separately.
* Interface preferences group in one category of the settings page, so a later theme setting has a home.
* An issue's content, and the mail and messages that carry it, keep the language the issue was made in.
* A new setting must not change an existing deployment's language when it is not set, and must not stop it starting (ADR-0003, ADR-0018, ADR-0071).

## Decision Outcome

* **Two settings.** `digest.output_language` keeps the language of summaries and headlines. A new
  `interface.language` (a BCP 47 tag, matched by ADR-0027's CLDR Language Matching) sets the language of
  the interface text. It is grade D, marked `"optional": true` with **no default**: an empty value means
  not set. The settings file's default is never written for it, so `Accept-Language` is not overridden.
* **Unset means the output language.** While `interface.language` is not set, the interface uses
  `digest.output_language`, as it does today. An existing deployment keeps its language on upgrade.
* **Resolution order.** Container pages: the saved `interface.language`; else the saved
  `digest.output_language`; else the browser's `Accept-Language` (ADR-0027, for a deployment with no
  language saved yet); else English. A tag with no catalog renders English. A hosted page never reaches the browser step, because every tenant is seeded with its output language (`workers/app/src/hosted_seed.json:7`).
* **Settings page.** A category named "Interface" sits beside "Digest" and holds `interface.language`.
  `digest.type_scale` stays in "Digest". A colour theme is not decided here; a live theme would supersede
  ADR-0013 in part.
* **Saving.** A saved value is read on the next request of a container or hosted page. `/settings` reloads
  itself after a save that changes `interface.language`, as onboarding does (`onboarding.js:732-744`).
  Pages already published are not re-rendered by a save (see below).
* **What the interface language covers.** The deployment pages (settings, labels, onboarding, the archive
  index, `/interest`, `/tour`), self-hosted run alerts (hosted operator alerts stay English, ADR-0035), the settings test mail, the chrome of each issue's pages
  (buttons, headings, navigation), and the hosted account pages and mail, `/authorize`, the signed-in
  chrome of `/help`, `/privacy` and `/terms`, `/tour/settings`, and the wording of `/mcp` tools and layers.
* **What stays in the output language.** An issue's article text and summaries, its issue mail (self-hosted
  and hosted) and the Discord messages about an issue. They carry the issue's content, so they keep
  `DigestContent.output_language`. The hosted sign-in and invitation pages and mail stay English (ADR-0033).
* **Published issues.** An issue on Pages is rendered when it is published, and `publish_site` keeps older
  files by manifest hash without re-rendering (ADR-0004, `src/cyris/adapters/output/publish.py:207-237`).
  A save does not change a published issue. Its interface text changes only when a publish path renders it
  again. This ADR adds no new path.
* **Hosted tenants.** A tenant stores `interface.language` in its Durable Object, next to
  `digest.output_language`. It is writable from the tenant's settings page: it is added to the hosted
  settings policy and rules, and the hosted settings and tour pages are rebuilt (`scripts/build_shared_settings.py`). Its rule accepts an empty value. Locally it is a new `interface` table in the config with an empty default, since `DigestConfig.output_language` is non-blank (`src/cyris/config.py:277`). Hosted `/onboarding` keeps its current behaviour: it does not read
  `Accept-Language` in this ADR.
* **Unchanged from ADR-0027.** The catalogs, the MessageFormat 2 messages, the CLDR matching, the
  `{text, source}` entries, and the rule that stored values stay English identifiers.

## Consequences

* Good, because an existing deployment keeps its language on upgrade, and a reader can later choose the
  interface language separately.
* Good, because the Interface category takes the theme setting later with no further schema decision.
* Bad, because two languages must be explained together in the settings page and the onboarding.
* Bad, because a published issue keeps its old interface text until a publish path renders it again.
* Work, because the HTML issue chrome and the issue mail currently share one helper (`issue_language`,
  `src/cyris/adapters/output/html_digest.py:106-108`). The chrome moves to the interface language; the mail keeps
  the output language.

## Links

* Partly supersedes [ADR-0027](0027-the-ui-is-worded-from-messageformat-2-catalogs-in-the-output-language.md):
  the source of the interface language. Its catalog, matching and message decisions stand.
* Names `digest.output_language` as the interface's language source and needs a banner pointing here when
  this ADR is accepted: ADR-0040, ADR-0067, ADR-0093, ADR-0100.
