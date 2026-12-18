---
status: accepted
date: 2026-12-02
decision-makers: "the owner"
---

# A hosted tenant has one reader, and its sign-in and settings share nothing with another tenant's

> Amended by [ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) (proposed, 2026-12-05): the operator's revoke of a tenant's reader also revokes the tenant's MCP token, which was handed to that reader, so the next reader invited does not inherit it.

> Superseded in part by [ADR-0111](0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md) (2026-12-18): an address on no list may sign up at `/login` while the operator's sign-up cap has room, so a tenant's reader is no longer always an address the operator invited. One reader per tenant, the form token and the caps on asking still stand.

## Context and Problem Statement

[ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md) named a tenant as one reader
("Each reader, a tenant"), but the invite list ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md))
took any number of addresses for one tenant. The owner decided on 2026-11-23 that a tenant has
exactly one reader. On the same day the reader site moved to the reader host's root, and a request's
tenant is now decided by its session alone
([ADR-0029](0029-a-hosted-tenants-pages-live-in-its-durable-object.md)). Two reviews of that move
found what one-reader-per-tenant, decided only by the session, still needed:

* The registry let the operator put a second address on a tenant's list
  (`TenantRegistry.invite`, `workers/app/src/tenant_registry.js`).
* A settings write needed only the session cookie and this Worker's `Origin`
  ([ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md), *CSRF*). The
  cookie decides the tenant, so when reader A signs out and reader B signs in on the same browser,
  a settings tab A left open saves into B's tenant: its request carries B's cookie and the right
  `Origin`.
* The caps on asking for a sign-in link included a ceiling of 500 links a day that every tenant
  shared (`SIGN_IN_DAILY_CEILING`). Asking in the names of about 12 readers of three tenants
  reached it in about 17 hours, and then no reader of any tenant was mailed a link (ADR-0033,
  *Consequences*).

The owner also asked that a reader sent to sign in from a page return to it, through no open
redirect, and that a reply to the sign-in mail reach the operator's support address.

## Decision Drivers

* A tenant has one reader, and nothing the operator types by mistake ends that reader's access
  silently.
* A settings write lands only in the tenant of the session the page was served to.
* No sign-in link asked for in one tenant's reader's name keeps another tenant's reader from
  getting one. ADR-0033's rule stays: `/login` answers the same, in content and timing, whether or
  not an address is invited or capped.
* The mail cost a flood can cause stays bounded.
* No new table, no new external service, and no change to the self-hosted edition's behaviour.

## Considered Options

A tenant's second address:

* Refuse it until the operator revokes the first
* Let the new invitation replace the old address, revoking it
* A unique index on `members(tenant_id)`

The settings write's binding to its session:

* A form token derived from the session's own token, in the page and sent back with each write
* The page's vote token ([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md))
  sent back as the form token
* A random form token per session, stored in the registry

The caps on asking for a link:

* A cap per address in an hour and a cap per tenant in a day, and no budget shared between tenants
* The shared daily ceiling, raised
* A limit per client, by IP

## Decision Outcome

Chosen: "refuse it until the operator revokes the first", "a form token derived from the session's
own token", and "a cap per address in an hour and a cap per tenant in a day". The owner decided one
reader per tenant; the three mechanisms below are this record's.

* **One reader per tenant.** `TenantRegistry.invite` refuses an address for a tenant whose list
  already holds another, 409, `<tenant> already has a reader, <address>; revoke it first`. Inviting
  the reader again keeps the row and mails a new link, as before. To change a tenant's address the
  operator revokes the old one, which ends its sessions and links, then invites the new one. The
  check runs inside the registry's synchronous method, so two invitations cannot both pass it. No
  unique index enforces it: a registry with a tenant that already lists two addresses would fail
  to create one at start and take every sign-in down with it. A tenant invited to before this keeps
  every address it holds until the operator revokes the extra ones.
* **The settings page's form token.** The token is `SHA-256("settings form\0" + <session token>)`
  in hex (`formToken`, `workers/app/src/hosted_session.js`). The Worker computes it from the
  request's cookie on every request and stores nothing. It puts the token in the settings page as
  `<meta name="cyris-form-token">`. `settings.js`, the page every edition shares
  ([ADR-0043](0043-one-settings-page-an-edition-locks-a-key.md)), sends it back as
  `X-Cyris-Form-Token` with every write. Every write route of the settings JSON refuses a request
  whose header is not the token of the cookie's own session, compared in constant time, with 403
  `reason: "form_token"` and the catalog's `hosted_settings.refused_form_token`. The check comes
  after the `Origin` check, which stays. The registry keeps only the session token's plain
  SHA-256, from which the form token cannot be made. A self-hosted page carries no meta, so its
  writes send no header, and TriageServer reads none.
* **The caps on asking.** A reader's ask at `/login` is held when its address was mailed a link
  less than a minute ago, or three in the last hour (`SIGN_IN_ADDRESS_CAP`, unchanged), or when its
  tenant was mailed ten in the last 24 hours (`SIGN_IN_TENANT_DAILY_CAP`). Both are grade A in
  `hosted_session.js`. The hourly cap of ten per tenant (`SIGN_IN_TENANT_CAP`) is gone: with one
  address per tenant, the address's three an hour always reached first. The shared ceiling
  (`SIGN_IN_DAILY_CEILING`) is gone too. No cap counts another tenant's asks, so asking in the
  names of any number of readers holds those readers only. A held ask is still answered as an
  address off the list is, and the log line names the cap, `address` or `tenant`. The operator's
  invitation is held by neither and counts against neither, as before.
* **The page to return to.** A page of the reader site asked for with no session redirects to
  `/login?next=<path>`. The ask form, the mailed link (`/login/confirm?next=<path>#<token>`) and
  the confirm form carry the path, and a confirmed sign-in redirects to it. Only a page of the
  reader site is taken: the settings page or a path of the site's own shape, its query dropped
  (`returnTo`, `workers/app/src/hosted_login.js`, over `returnPath` in `router.js`). Anything else
  becomes `/`: another host, `//host`, a backslash form of either, a full URL, the sign-in's own
  paths, and every route that is not a page. The path rides in the link's query, not its
  fragment. It names no tenant and no token, and the confirm page's script drops it from the
  address bar with the fragment.
* **Reply-to.** The sign-in mail's `replyTo` is `contacts.support` of
  `workers/app/src/hosted_legal.json`, the support address the legal pages name.

### Consequences

* Good, because a tenant's reader is the one address the operator invited, so whose digest a
  session reads and whose settings it writes is one reader's.
* Good, because a page left open across a sign-out and another reader's sign-in saves nothing,
  to either tenant, and tells the reader to reload.
* Good, because a flood of sign-in asks holds only the tenants it names. No number of flooded
  tenants holds another tenant's reader.
* Good, because the form token needs no row and no column, and ends with its session.
* Bad, because a stranger who knows a reader's address can hold that reader for longer: past ten
  asks in a day, about three hours of asking at the address's pace, the reader gets no
  link until the first of those asks is a day old. Before, a hold of one reader lasted until an
  hour after the asking stopped. The operator's re-invite still mails a link at once.
* Bad, because the cost of a flood now grows with the tenant count: at most ten mails a day per
  tenant, for 100 tenants all flooded for a month about 30,000 mails, about ten US dollars past
  Workers Paid's included 3,000. The shared ceiling had held it to 500 a day whatever the count.
* Bad, because the Cloudflare account's own daily sending quota is still one budget every tenant
  shares, and the Worker cannot see it. A new account's quota is not published. The runbook has
  the operator keep it above ten a day per tenant.
* Bad, because changing a reader's address is two steps, a revoke and an invite, and the revoke
  ends the reader's sessions at once.
* Bad, because a settings tab opened before the same reader signs in again, on a new session,
  must be reloaded before it saves.
* Neutral, because tenants invited to before this keep their extra addresses until the operator
  revokes them; nothing migrates the list.
* Neutral, because the self-hosted edition is unchanged: its page carries no form token, and its
  sign-in is Access ([ADR-0015](0015-cloudflare-access-is-the-only-sign-in-and-the-worker-checks-its-jwt.md)).

### Confirmation

* `workers/app/test/tenant_registry.test.js` checks that a second address for a tenant is refused
  until the first is revoked, that one tenant's reader gets at most `SIGN_IN_TENANT_DAILY_CAP`
  links in a day without holding another's, and that twenty tenants flooded for a whole day hold
  neither of two others' readers.
* `workers/app/test/hosted_login.test.js` drives the Worker. It checks that a tenant's second
  invitation is refused 409, and that a day's flood of three tenants leaves a fourth's reader mailed
  and the operator's invitation sent. It checks that a held ask answers as an unlisted one, and
  that the page asked for travels through `/login`, the mail and the confirm form and is returned
  to. It checks that every external URL, `//host`, backslash form and non-page path returns to `/`,
  and that the mail's `replyTo` is the support contact.
* `workers/app/test/hosted_shared_settings.test.js` checks that the settings page carries its
  session's form token and no page without a session does. It checks that each of the six write
  routes refuses a missing or wrong token and writes nothing. For each, after A signs out and B
  signs in on the same browser, A's page's write is refused and changes neither tenant, while B's
  own page's write lands in B's tenant. It also checks that `settings.js` sends the token it reads
  from the page.
* `tests/test_build_shared_settings.py` holds the built page to the `settings.js` that sends the
  token, and `tests/test_catalog_coverage.py` holds the new refusal's two catalog entries.
* The human's check is `docs/hosted-tenants.md` step 10: a sign-in begun from an issue's page ends
  on it, and a settings tab left open across a sign-out and another reader's sign-in is refused.

## Pros and Cons of the Options

### Refuse a second address until the first is revoked

* Good, because no invitation ends a reader's access as a side effect.
* Bad, because changing an address is two operator steps.

### Let a new invitation replace the old address

* Good, because changing an address is one step.
* Bad, because a typo in the tenant id signs that tenant's reader out at once, with no warning.

### A unique index on `members(tenant_id)`

* Good, because the database itself would hold the rule.
* Bad, because creating it fails on a registry whose tenant already lists two addresses, and the
  registry creates its schema as it starts, so every sign-in would fail until someone cleaned up
  the list by hand.

### A form token derived from the session's token

* Good, because it is stored nowhere, ends with its session, and changes when the session does.
* Bad, because the page must be reloaded after any new sign-in, the same reader's included.

### The vote token as the form token

* Good, because the page already carries it.
* Bad, because it ends twelve hours after the page view, so a settings tab left open longer would
  fail to save.
* Bad, because it is the token every sandboxed digest page carries, where ADR-0033 lets an injected
  script read it. A form token should not travel where an injected script can read it.

### A random form token per session, stored in the registry

* Good, because it would be independent of the cookie's value.
* Bad, because it is a new column and a registry read per write, for no property the derived
  token lacks.

### A cap per address in an hour and per tenant in a day, nothing shared

* Good, because a flood holds only the tenants it names.
* Bad, because the worst-case cost grows with the tenant count, and one reader can be held for a
  day.

### The shared daily ceiling, raised

* Good, because it keeps one bound on the whole deployment's mail.
* Bad, because any shared budget can be spent by flooding enough tenants; raising it only raises
  the number needed.

### A limit per client, by IP

* Bad, for the reasons ADR-0033 gives: Workers Rate Limiting counts per location over at most 60
  seconds, and its documentation discourages keying it by IP.

## More Information

* ADR-0033 and ADR-0040 carry a banner pointing here. ADR-0033's caps on asking and its
  *Consequences* on a flood of three tenants, and ADR-0040's "No form token", no longer hold.
* `docs/hosted-tenants.md` step 10 has the operator's steps: change a reader's address, read a
  held link's log line, and check the return to a page and the stale settings tab in a browser.
* Unverified here: a browser's settings page sending the header (the vitest suite holds the
  script's text, not a browser), and the Cloudflare account's daily sending quota.
