---
status: accepted
date: 2026-12-09
decision-makers: "the owner"
---

# The link in a hosted invitation lasts three days

## Context and Problem Statement

[ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md) gives every sign-in link fifteen
minutes, the operator's invitation included. A reader opens an invitation when they next look at
that inbox, which is rarely within a quarter hour, so the first link the operator sends is dead
before most readers see it, and the operator has to send another.

## Decision Drivers

* The first mail a beta reader gets should work when they read it.
* A mailed link is a bearer credential: the longer it lives, the longer anyone who reads that inbox can use it.
* A reader's own ask at `/login` is made at the moment they want in, and has no such need.

## Considered Options

* Keep fifteen minutes for both, and re-invite when it lapses.
* Lengthen both links.
* Lengthen the operator's invitation alone, to three days, and keep the reader's own ask at fifteen minutes.

## Decision Outcome

Chosen option: lengthen the invitation alone, to three days (`INVITE_TTL_MS`,
`workers/app/src/hosted_session.js`). The link stays single-use and stored as a hash, and
`revoke-invite` still ends every link mailed to an address. A reader whose link has lapsed asks for
a new one at `/login` with the same address, as before. The invitation mail and the privacy policy
state the three days.

### Consequences

* Good, because an invitation read on the second day still works.
* Bad, because an invitation's link is a credential for three days. Its token is in the URL's
  fragment, so it never reaches the Worker's logs or a referrer, and one use spends it, but anyone who
  reads that inbox in the three days can use it first.
* Bad, because re-inviting an address mails a second live link while the first is still valid.
  `revoke-invite` ends them all.
* Neutral, because the sign-in a reader asks for, and the account links of ADR-0061, keep fifteen minutes.
