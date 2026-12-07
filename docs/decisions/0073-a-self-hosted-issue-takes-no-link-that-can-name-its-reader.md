---
status: accepted
date: 2026-12-07
decision-makers: "musingfox"
---

# A self-hosted issue takes no link that can name its reader, unless a setting allows it

## Context and Problem Statement

A newsletter's "view in browser" link is the recipient's own copy, and an ESP often signs the
reader in through a token in it. `newsletter_article` takes that link as the issue's article URL
when the sender has no canonical post link, and the URL is written into the archive page.
[ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md) turned this off for a
hosted tenant, with `recipient_links=False`, because the operator reads a tenant's pages. A
self-hosted deployment kept the switch on. Its archive page is public unless the owner puts it
behind Access (`CYRIS_PRIVATE_ARCHIVE`, ADR-0051), so a self-hosted digest could publish a link that
signs in as its owner. The 2026-12-06 security review found it (finding H2). The owner decided on
2026-12-07 to turn it off by default and keep a way back.

## Decision Drivers

* A default must not publish a credential.
* A reader who keeps their archive behind Access has no such risk and may want the link.
* The self-hosted and hosted editions should not differ on this by accident.

## Considered Options

* Keep it on and warn in the docs.
* Off by default, with a setting that turns it on.
* Off with no setting.

## Decision Outcome

Chosen: "Off by default, with a setting that turns it on".

* `CloudflareNewsletterSource.recipient_links` is `False` unless `newsletter.recipient_links` is
  true. The setting is grade B (deployment identity, `cyris.toml` or
  `CYRIS_NEWSLETTER_RECIPIENT_LINKS`, in `B_GRADE_ENV_VARS`), not a grade-D setting: it follows how
  the owner publishes the archive, which is also set at deploy time, and a missing grade-D key
  stops a run on every existing deployment.
* What it takes and what it drops is ADR-0034's rule, unchanged: no web-version or ESP-archive
  fallback, and no chosen link that keeps a query after the tracking strip. The hosted source stays
  `False` and cannot be set, so this record leaves ADR-0034 as it is and applies its rule to the
  other edition.
* The self-hosted install guide (`docs/install-cloudflare.md`) says that a public archive can
  expose a paid newsletter's issue and advises Access. The reader's own pages say nothing of it.
* Links already written into past archive pages are not rewritten. An owner who is worried
  re-publishes the affected issues, or rotates the sign-in the ESP link carries.

### Consequences

* Good, because the default publishes no link that signs in as its owner.
* Bad, because an issue whose only link was a view link or a post link with a query now has no
  original link, so `dead_link_count` can rise on a deployment that relied on it.
  `synthetic_url_count` is unchanged.
* Bad, because `newsletter_article` itself still defaults to `recipient_links=True`; every
  production caller passes the value, and the function's own default is left for its tests.
* Neutral, because a sender's canonical post link without a query is still the issue's link.

### Confirmation

`tests/test_newsletter_worker_source.py` (a view link is the URL only when the source is built
with `recipient_links=True`), `tests/test_config.py` (default false, env fills, file wins),
`tests/test_dry_run_consumes_nothing.py` (`build_deps` passes the setting to the source), and
`tests/test_newsletter.py` for the rule itself. `tests/test_deploy_inputs.py` holds the new
variable in the Worker, `.env.example` and the deploy form.
