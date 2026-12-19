---
status: accepted
date: 2026-12-02
decision-makers: "the owner"
---

# A hosted reader's tenant is made at their first sign-in, and they onboard on the hosted Worker

> Amended by [ADR-0113](0113-a-hosted-save-fetches-a-new-feed-once.md) (2026-12-19): a pasted feed is fetched once when it is checked and saved, so the consequence that a home page or a dead address is saved no longer holds.

> Amended by [ADR-0076](0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md) (2026-12-08): the sources step also lets the reader's own AI tool add sources over MCP, beside picking them from the catalog.

> Superseded in part by [ADR-0097](0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md) (2026-12-14): the hosted wizard's steps are basics, sources and first issue.

> Superseded in part by [ADR-0111](0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md) (2026-12-18): the operator's invitation is no longer the only thing that makes a tenant; a self sign-up's link, asked for at `/login` below the operator's cap, makes one at its first sign-in in the same way.

## Context and Problem Statement

A hosted tenant was made by hand: the operator registered an id, seeded it with four of the
catalog's feeds (`workers/app/src/hosted_seed.json`, a stub), scheduled it, and only then invited
its reader (`docs/hosted-tenants.md`, steps 5 and 10). The tenant-onboarding card asks instead that
an invited reader's first sign-in make their tenant's database, apply its schema and register it,
and then take them through [ADR-0020](0020-new-deployments-start-from-onboarding.md)'s onboarding,
so that a new deployment starts from what its reader picks. No hosted page did that:
[ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md) put the settings page on
the hosted Worker and left onboarding out, and a new tenant's reader met a JSON 404, "no issue yet".

The card names what a tenant's id must be: a random short code that a tenant id may take
(`TENANT` in `workers/app/src/tenant_db.js`), holding neither the reader's name nor their address.

## Decision Drivers

* The operator invites a reader by address; nothing else makes a tenant. A waitlisted address is
  not one until the operator invites it.
* Signing in again, or going through onboarding again, never makes a second tenant or database.
* The id says nothing of the reader: it outlives their deletion in the registry's row, runs, spend
  and audit log (ADR-0059), which the privacy policy says hold no address.
* The reader picks their feeds and votes before the first issue, as ADR-0020 decided, on the
  edition's own pages and with the keys the hosted policy locks left the operator's (ADR-0043).
* A tenant whose reader has not finished onboarding costs the operator no container.

## Considered Options

Who makes the tenant:

* The operator, at the invitation: register an id, then invite the address to it, as before.
* The reader's first sign-in: the operator invites an address alone, and its first sign-in makes
  the tenant.

Where the reader onboards (the owner's choice of 2026-12-02 among three):

* A. The whole ADR-0020 wizard on the hosted Worker, built per catalog as the settings page is.
* B. The settings page as onboarding: an empty tenant is sent to its Sources, and its first issue
  waits for its tick.
* C. The wizard's sources and first-issue steps only, the votes left for later.

## Decision Outcome

The reader's first sign-in makes the tenant, and the reader onboards in the whole wizard on the
hosted Worker (A), the owner's choices of 2026-12-02.

**The invitation.** `POST /hosted/invite {"email"}` (`scripts/hosted.sh invite EMAIL`) puts an
address on the invite list with no tenant, in the registry's `pending_members`, and mails its first
sign-in link; `GET /hosted/invites` lists such addresses and `POST /hosted/invite/revoke` takes one
off with its links. An address that already reads a tenant is mailed a link to that tenant. The
operator's own flow, register, seed, schedule and `invite TENANT EMAIL`, stays for the tenants the
operator makes, `alpha` and `bravo`.

**The first sign-in.** Spending a link of an address invited with no tenant draws a new id, registers
it `active`, binds the address to it as its one member, and moves the address's links and asks to
it, in one transaction of the registry (`redeemSignIn`). An address whose earlier link made its
tenant opens that tenant, so however many links it follows, or invitations it is sent, it has one.
The id is 12 characters of lowercase base32 drawn from the runtime's CSPRNG alone, 60 bits, checked
against every id the registry ever held, deleted ones included, and the reserved ones
(`newTenantId` in `workers/app/src/tenant_registry.js`).

**The setup.** Before the sign-in sends the reader on, the Worker sets their tenant up: both schemas
with every versioned step recorded (ADR-0063), the starting settings the seed writes but no source,
each setting written only where the tenant holds none, and, while the registry holds no schedule,
the seed's one hour spread by the id, in UTC (ADR-0042), so the wizard's zone and hours each have the
other to keep. Every sign-in sets the tenant up again, which changes nothing it holds, so a setup cut
short is finished by the next one. The tick queues no run for a tenant with no source: it waits for
onboarding (ADR-0020), and a run would fetch nothing. When its poll fails, which says nothing of its
sources, the tick reads them on their own, and queues none for a tenant whose sources it cannot read
either (ADR-0054). Nor does it queue one for a tenant with no reader: with the one-argument invite,
the natural way to change a reader's address is to revoke the old one and invite the new one alone,
which leaves the old tenant with its sources, its schedule and no one to read it. It is still
polled, and runs again once a reader is invited to it; the operator's own run route still starts
it.

**The wizard.** `/onboarding` on the reader host serves `onboarding.html.j2`, rendered per catalog by
`scripts/build_shared_settings.py` with the reader site's links, as the settings page is (ADR-0043).
Its steps are language, schedule, sources, votes and first issue; notify and model are hidden, since
every key they write is the operator's (blank notify targets, the policy's provider and model). The
schedule step offers as many hours as the registry allows the tenant. Each step writes through the
settings page's own routes, with the session's form token (ADR-0060), and the Worker answers the
wizard's own: the catalog and its topics while the tenant has no source, the opening's headlines,
the check of a feed the catalog lacks, the vote cards and votes
([ADR-0065](0065-an-onboarding-vote-is-queued-on-a-buffered-article.md)), and the first issue. A
catalog pick is saved with the catalog's own tags and language, as the operator's seed saved them.
A feed the reader pastes is checked by the rules the Sources tab saves one by, with no fetch, as
ADR-0040 decided for a hosted save, and named by its host; the votes step's poll then says whether
it returned anything.

**Where the reader lands.** `/` before the tenant's first issue sends its reader to `/onboarding`,
and `/settings` does while the tenant has no source, unless the wizard's Finish link says it comes
from there (`?from=onboarding`), as on a self-hosted deployment.

**The first issue.** It is dated as ADR-0020 dates it, in the form for one digest hour a day (the
owner's choice of 2026-12-02): today's morning issue when the tenant's hour has already begun today,
else yesterday's, so no tick later today stores over it and each date keeps one issue (ADR-0042).
With the two hours an operator may allow, it is ADR-0020's own rule. The reader's start is a run the
registry queues like any other (ADR-0032), held to the tenant's daily cap and AI allowance, with the
origin `onboarding`, and only while the tenant has no issue: once its first issue is made, its runs
are its tick's.

### Consequences

* Good, because the operator invites a reader in one command, and that reader's first issue is
  built from feeds and votes they chose.
* Good, because no id is derived from a reader: the policy's promise that what outlives a deletion
  holds no address is kept by the code for every invited reader.
* Good, because an abandoned onboarding costs a database and an hourly poll of nothing, and no run.
* Bad, because the operator's own tenants are not ticked until their reader is invited: on a new
  trial, the runbook's runs before step 10 are the ones the operator starts.
* Bad, because a pasted feed is not fetched when it is added: a home page or a dead address is
  saved, and only the votes step, or the tenant's first run, shows that it gives nothing.
* Bad, because a tenant set up and left has a registry row and a database until the operator deletes
  it; nothing expires an invitation that was signed into and never onboarded.
* Neutral, because the invitation routes reach no tenant's data, so, like the waitlist's, they are
  not in the audit log (ADR-0056).
* Neutral, because every reader's sign-in sets their tenant up, the operator's own tenants included:
  a seeded tenant holds it all already, and one whose reader is invited before its seed gets the
  starting settings and the seed's hour at that first sign-in.
* Neutral, because the link is spent before the id is drawn: a first sign-in that finds no free id
  in eight draws, as good as never at 60 bits, makes no tenant, and the reader asks for another
  link.

### Confirmation

`workers/app/test/tenant_registry.test.js` (*an address invited with no tenant*) holds the registry's
part: no tenant until the first sign-in, one tenant from every link, the id's shape, its draw from
random bytes alone and its checks, the caps on an invited address's asks, and the revoke.
`workers/app/test/hosted_login.test.js` (*an address the operator invites with no tenant*) runs it
through the hosted Worker: the routes, the setup at the first sign-in, and a later sign-in that keeps
what the reader set and makes no second database. `workers/app/test/tenant_buffer.test.js` holds the
tick to no run for a tenant with no source. `workers/app/test/hosted_onboarding.test.js` holds the
wizard's page and routes and the first issue's date. The owner's check after a deploy is a real
invited address taken from its first sign-in through onboarding to a `digest_runs` row with
`status = ok`.

## Pros and Cons of the Options

### The operator makes the tenant at the invitation

* Good, because nothing changes.
* Bad, because the operator types an id, and an id typed from a reader's name outlives them.
* Bad, because the operator also picks the feeds, which ADR-0020 decided the reader picks.

### The reader's first sign-in makes the tenant

* Good, because an invitation nobody signs into leaves no tenant and no database.
* Bad, because the registry holds an address with no tenant for a while, a fifth kind of sign-in row.

### A. The whole wizard on the hosted Worker

* Good, because it is ADR-0020's onboarding: the feeds, the votes and the first issue at once.
* Bad, because the largest build: the page per catalog, the wizard's routes on the Worker, and a
  vote on an article no run has stored (ADR-0065).

### B. The settings page as onboarding

* Good, because almost nothing to build.
* Bad, because no catalog, no votes, and a first issue up to a day later.

### C. The sources and first-issue steps only

* Good, because the catalog and the first issue at once, without reopening ADR-0039.
* Bad, because the first issue is built with no vote.

## More Information

* `docs/hosted-tenants.md` step 10 is the operator's runbook for the invitation, and
  *The reader's onboarding* for what to check in a browser.
* The card's first acceptance item, a real invited address reaching a first run with `status = ok`,
  needs a deployed Worker, a real mailbox and a real model call: it is the owner's step.
