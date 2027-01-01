---
status: accepted
date: 2026-12-18
decision-makers: "the owner"
---

# Anyone may sign up to the hosted service, up to a cap the operator sets

> Superseded in part by [ADR-0112](0112-the-landing-form-signs-a-visitor-up-while-there-is-room.md) (2026-12-18): the landing page's form is a second path to a self sign-up, behind the waitlist widget and its caps, not only `POST /login` behind the sign-in check.

> Superseded in part by [ADR-0129](0129-a-test-tenant-is-left-out-of-the-counts-and-the-schedule-and-expires.md) (2027-01-01): a test reader's tenant does not count against the cap.

## Context and Problem Statement

Until now only an address the operator invited could sign in to the hosted service
([ADR-0060](0060-a-hosted-tenant-has-one-reader-and-its-sign-in-shares-nothing-with-another.md),
[ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md),
[ADR-0103](0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md)), and the
terms said so (`terms.beta`). A newcomer joined the landing page's waitlist and waited for the
operator. On 2026-12-18 the owner decided to open sign-up, so a newcomer can start at once, with a
cap on readers: 50 first, then 100 once other capacity work is done (the run slots, among others).

The decision needs four answers: where the cap lives and who sets it, how a link that may make a
tenant is told from one that may not, when the cap is checked, and what a newcomer is told at the
cap.

## Decision Drivers

* Moving the cap from 50 to 100, or closing sign-up, needs no deploy.
* The cap is the operator's, like the AI allowance (`workers/app/src/ai_budget.js`): no reader sees
  it or sets it.
* Deploying this changes nothing until the operator sets a number.
* The answer to `POST /login` says nothing about who is a member, so it is one page whatever the
  address.
* The operator's invite list and dashboard list the people the operator invited, not strangers,
  and an operator's invitation is never held back by the cap.
* ADR-0064's moment of creation stays: a tenant is made by its reader's first sign-in, never by an
  ask that nobody opens.

## Considered Options

Where the cap lives:

* A. A row of the registry, set by an operator route (`POST /hosted/sign-up?cap=N`) and
  `scripts/hosted.sh sign-up N`.
* B. A grade B variable in `wrangler.hosted.toml`.
* C. A grade D setting in `settings_fields.json`.

How a link that may make a tenant is marked:

* D. A column on the link's own row in `invites`, `self_sign_up`.
* E. The address put in `pending_members`, as an invitation's is.

When the cap is checked:

* F. When the link is asked for, and again when it is opened.
* G. Only when the link is asked for.

## Decision Outcome

Chosen options: A, D and F.

**The cap.** The registry's `sign_up` table holds one row, `cap`. No row, or 0, is sign-up closed,
and every sign-in behaves as before this decision. `GET /hosted/sign-up` answers `{cap, tenants,
open, full}`, and `POST /hosted/sign-up?cap=N` sets it (`scripts/hosted.sh sign-up [CAP]`). The
path is one of the routes that reach every tenant (`EVERY_TENANT` in
`workers/app/src/hosted_router.js`), so each request writes its audit record, with tenant null,
before it acts ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)). The count is
every tenant that is not deleted, whoever made it. The cap is operator state in the registry, like
the AI allowance; it is none of §5's grades and never appears in `settings_fields.json` or a
reader's settings.

**Asking.** `POST /login` with an address that is neither a member, nor invited with no tenant:
while sign-up is open and the count is below the cap, the registry issues it a link, held to the
same caps on asking as an invited address with no tenant (`SIGN_IN_ADDRESS_CAP` an hour,
`SIGN_IN_TENANT_DAILY_CAP` a day for the address, and the gap), marks the link `self_sign_up = 1`,
and the link is mailed in the ordinary sign-in mail. The address goes on no list:
`pending_members` stays the operator's invitations alone, so `GET /hosted/invites`, the dashboard,
and the cap's exemption for invitations are unchanged. At the cap, or closed, the ask is refused as
an unlisted address always was. The answer to `POST /login` is one page in every case. With the
sign-in form's Turnstile check on, an ask that does not pass it issues no link before any of this
is asked, so the check is what bounds how many new addresses a stranger can have mailed; the
operator turns it on before opening sign-up.

**Signing in.** A self sign-up's link makes the tenant at its first sign-in as an invited address's
does (`#bindInvited`, a random id, onboarding). The cap is checked again in the transaction that
would make the tenant. If it was reached since the ask, or sign-up was closed, the link is spent,
no tenant and no session are made, and the page says no new sign-ups are being taken, which is
true whether the cap filled or sign-up closed, with the waitlist's link. An
address the operator invited after the ask is an invitation by then, and its tenant is made
whatever the cap.

**Revoked addresses.** An address the operator takes off the service, by `revoke` (off a tenant)
or `revoke-invite` (an invitation withdrawn before it was used), is put on the registry's deny list,
`sign_up_denied`, with when. A self sign-up ask from it issues no link, writes no row and sends no
mail, and `POST /login` answers the same page as for any address, so a revoked reader cannot come
back by asking while sign-up is open. An invitation of the address, by either invite route, takes
it off the list; so does `POST /hosted/sign-up/denied/remove` (`scripts/hosted.sh sign-up-denied
remove EMAIL`), and `GET /hosted/sign-up/denied` (`scripts/hosted.sh sign-up-denied`) lists it. Both
routes are among those that reach every tenant, recorded in the audit log before they act. A
reader's own account deletion, and the operator's deletion of a tenant, put nothing on it: the
reader left, or the tenant went, but neither was a decision that the address may not come back. The
privacy policy names the list (`privacy.kept_denied`, `privacy.where`), in words true whether
sign-up is open or closed.

**Full.** While sign-up is open and the count has reached the cap, `GET /login` says new sign-ups
are full and links the landing page's waitlist, and a member still asks for a link with the same
form. A registry that cannot answer for the sign-up state is taken as not full: the page is drawn
as when sign-up is closed and the failure is logged, so the form never fails for it. The landing page's host is the grade B `CYRIS_HOSTED_LANDING_HOST` in
`wrangler.hosted.toml`'s vars, beside the reader and operator hosts; the link is its `#waitlist`
section. Unset, the notice names no link.

**Google and Claude** are unchanged: an account bound to no address opens nothing and is told to
sign in once with a mailed link (ADR-0103,
[ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md)). A self sign-up's link may bind
an account on its confirm page as any link may.

**Words.** Every reader string that said sign-in is invite-only (`sign_in.intro`, `sign_in.sent`,
`sign_in.invite_*`, `terms.beta`, `terms.beta_heading`, `privacy.intro`, and "the invite list" in
the privacy policy) now reads right whether sign-up is open or closed, and keeps the beta's free and
unstable wording. The text changes with no advance notice mail, the owner's call; `updated` in
`workers/app/src/hosted_legal.json` is already 2026-12-18. `privacy.kept_waitlist`, which keeps an
entry "until 30 days after the hosted service opens to the public", is left as it is: whether a
capped sign-up counts as opening to the public is the owner's to decide.

This supersedes the parts of ADR-0060 and ADR-0064 that say only an address the operator invited
enters a tenant ("a tenant's reader is the one address the operator invited"; "The operator invites
a reader by address; nothing else makes a tenant").

### Consequences

* Good, because moving the cap, or closing sign-up, is one operator command, recorded in the audit
  log, with no deploy.
* Good, because until the operator sets a cap nothing changes: the deploy is inert.
* Good, because the operator's invite list and dashboard still show only the operator's
  invitations, and an invitation is never held by the cap.
* Good, because a link asked for below the cap and opened after it filled makes nothing, so the cap
  holds however many links were mailed while it had room.
* Bad, because a newcomer whose link was mailed below the cap can find it spent for nothing, if
  others signed in first. The page says so and links the waitlist.
* Bad, because asks for new addresses are no longer bounded per tenant: they have no tenant. Each
  address is held to three links an hour and ten a day; what bounds a stranger asking for many
  addresses is the sign-in form's Turnstile check (`loginTurnstile`,
  `workers/app/src/hosted_login.js`), which `POST /login` runs before any link is issued, a self
  sign-up's included. It is on only once the operator sets its two values, so the operator turns it
  on before opening sign-up; without it, each address asked for is mailed, up to the Email
  Service's quota.
* Good, because an address the operator revoked does not come back by asking, and a re-invite
  needs no second step to lift that.
* Bad, because the deny list keeps an address with no end date: it is kept until the operator
  invites or removes it, which the privacy policy says.
* Neutral, because a paused or pending-deletion tenant counts against the cap, as it still holds a
  reader; only a deleted one frees its place.

### Confirmation

`workers/app/test/tenant_registry.test.js` (*the registry's sign-up*) holds the count, the cap's
refusals, the self sign-up's link and mark, the recheck at the first sign-in, and the invitations'
exemption. `workers/app/test/hosted_login.test.js` (*sign-up up to the operator's cap*) runs the
Worker over the real registry: a closed cap mails no stranger, a cap with room mails one and makes
their tenant at the first sign-in, a full cap shows the notice and mails only a member, a link
opened after the cap filled makes nothing, the operator's route sets and reads the cap and is
recorded in the audit log, both invite routes ignore it, a revoked address asking while sign-up is
open is mailed nothing until it is invited again, and the deny list is listed and emptied through
its audited routes. The registry's tests also hold that a reader's own deletion denies nothing. `workers/app/test/hosted.test.js` (*the
hosted Worker's audit log at the operator's door*) holds the route's record before it acts.

## Pros and Cons of the Options

### A. A row of the registry

* Good, because the operator changes it at runtime, and the change is audited.
* Good, because the registry already counts the tenants, in the same synchronous call that would
  make one.

### B. A grade B variable

* Good, because it is beside the other deployment values.
* Bad, because every change is a deploy, which the owner ruled out.

### C. A grade D setting

* Bad, because grade D settings are a reader's or a tenant's, and this is neither.

### D. A column on the link

* Good, because the operator's lists stay the operator's.
* Good, because an invitation, marked by `pending_members`, stays exempt from the cap with no other
  change.

### E. The address in `pending_members`

* Bad, because every stranger who asked would show up as invited, on the dashboard and in
  `GET /hosted/invites`, and would be exempt from the cap at the first sign-in.

### F. At the ask and at the first sign-in

* Good, because the cap is a bound on tenants, which only a first sign-in makes.

### G. Only at the ask

* Bad, because every link mailed while there was room could make a tenant, so the cap would be
  exceeded by as many links as were in flight.

## More Information

* `docs/hosted-tenants.md` step 10 is the operator's runbook for opening and closing sign-up.
* `docs/architecture.md` §6 describes the sign-in as it is now.
