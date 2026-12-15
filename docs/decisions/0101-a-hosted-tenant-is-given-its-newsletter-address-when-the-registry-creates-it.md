---
status: accepted
date: 2026-12-15
decision-makers: "the owner"
---

# A hosted tenant is given its newsletter address when the registry creates it

## Context and Problem Statement

[ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md) has the operator issue
a tenant's address (`POST /hosted/tenants/<tenant>/rotate-address`), and
[ADR-0062](0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md) shows it to
the reader, with a line to write to support while the operator has not issued one. A reader who signs
in for the first time gets a tenant at once, so until someone runs the operator step their waiting
page, Settings › Inbox and the tour's chapter 2
([ADR-0100](0100-the-tours-inbox-shows-the-readers-own-newsletter-address.md)) show no address. The
operator step is a manual one that every new reader waits on, and it has no reason to be manual: the
address is random, the zone's Email Routing catch-all already sends every address to `cyris-hosted`,
and nothing about a tenant goes into it.

## Decision Drivers

* A new reader should see a real address from their first page, with no operator step.
* The address and the tenant row should exist together or not at all.
* An address the operator revoked must stay revoked: a revocation is a decision, not a gap to fill.
* One way to make an address, so its format and the registry's one-row-per-tenant shape cannot differ.

## Considered Options

* The registry issues the address in the turn that inserts the tenant row
* The reader's first read of their address issues it when it is missing
* Keep the operator's step and run it more promptly

## Decision Outcome

Chosen option: "the registry issues the address in the turn that inserts the tenant row", because it
is the only option under which a tenant never exists without one and nothing has to remember to ask.
This supersedes ADR-0034's and ADR-0062's "the operator issues a tenant's address" in part; the rest of
both stands.

* Every path on which the registry inserts a tenant row issues an address with it, through the same
  insert a rotation uses (`#insertAddress`, shared with `rotateInboundAddress`; no second way to
  make an address), in the same
  synchronous turn, so the row and the address commit together. Today those paths are `register`,
  for an id the registry does not hold (the operator's seed tenants), and the first sign-in of an
  address invited with no tenant (`#bindInvited`).
* Only an insert counts. `register` on a tenant the registry already holds, such as the operator's
  pause and resume, is never a creation and issues nothing, so a revoked tenant that is registered
  again stays without an address until the operator rotates one. A deleted tenant's id is refused by
  `register` and never gets a new row, so a deleted tenant is never given an address.
* A tenant created while it somehow already holds an address keeps it: issuing does not rotate.
* The operator's `rotate-address` and `revoke-address` stay, for an address that leaked: a rotation
  still revokes every address the tenant held and issues a new one, a revocation still issues none.
* Tenants created before this change were covered by a one-off operator run on 2026-12-15: every
  registered tenant that was not deleted and held no address was given one through `rotate-address`
  (10 tenants, none revoked), and those that held one kept it. No backfill code is added, and the
  registry does not issue an address to a tenant it already holds on any later read.

### Consequences

* Good, because a new reader's waiting page, Settings › Inbox and the tour show an address from the
  first request, with no operator step.
* Good, because the address and the tenant row cannot be apart: one turn writes both.
* Good, because the zone's catch-all already routes every address, so no Email Routing change is
  needed per tenant.
* Bad, because a tenant that is created and never used holds an address that takes mail, which the
  200-message queue cap and the 8-day hold bound.
* Bad, because a tenant the operator revoked, then registered again, has none until the operator
  rotates; the revocation is kept over convenience.
* Neutral, because the operator's address commands are now for a leak, and `address rotate` run for
  every tenant revokes each one's current address.

### Confirmation

`workers/app/test/tenant_registry.test.js` holds that each creation path leaves the tenant with
exactly one address; that `register` on a tenant the registry holds, after a revocation, with no
status, `paused` or `active`, issues none; that a deleted tenant's id is refused and no address is
issued; and that a rotation still revokes and issues.

## Pros and Cons of the Options

### The registry issues the address in the turn that inserts the tenant row

* Good, because no tenant is ever without an address, and no caller has to remember to issue one.
* Good, because it reuses the one insert, so the format and the shape stay as ADR-0034 set them.
* Bad, because every tenant row, a test tenant's too, holds an address from its first moment.

### The reader's first read of their address issues it when it is missing

* Good, because only a tenant whose reader looks gets one.
* Bad, because a read then writes, and a GET that issues an address would also reissue one the
  operator revoked.
* Bad, because the tour, the waiting page and Settings each read it, so each path has to remember.

### Keep the operator's step and run it more promptly

* Good, because nothing in the code changes.
* Bad, because a new reader still waits on a person, and the operator's step grows with every
  sign-in.
