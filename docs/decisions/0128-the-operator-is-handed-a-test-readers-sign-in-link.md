---
status: accepted
date: 2027-01-01
decision-makers: "the owner"
---

# The operator is handed a test reader's sign-in link

> Superseded in part by [ADR-0129](0129-a-test-tenant-is-left-out-of-the-counts-and-the-schedule-and-expires.md) (2027-01-01): a test tenant is no longer an ordinary one.

## Context and Problem Statement

A hosted reader signs in only with a mailed link
([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)). The operator's invitation mails the
link and answers without it, and the registry keeps only the token's SHA-256. So on a deployed hosted
Worker neither an agent nor an end-to-end test, which read no mailbox, can open a session; only the
local test harness can, where the mail binding writes each message to a file. How does one get
a reader to test with, without giving the operator a way to sign in as a real reader, and how is such
a reader told apart afterwards?

## Decision Drivers

* An agent or an end-to-end test makes an account and signs in with one call and no mailbox.
* No route hands anyone a link for a real reader's address.
* The test signs in the way a reader does, so it tests that way.
* A test reader can be told from a real one, also after its tenant is deleted.

## Considered Options

* A route that makes an address of its own under `.invalid` and answers its sign-in link
* Answering the link from `/hosted/invite`, for any address
* A route that mints a session and skips the link
* A column on `tenants` that marks a test tenant

## Decision Outcome

Chosen option: "A route that makes an address of its own under `.invalid` and answers its sign-in
link".

* `POST /hosted/test-account` on the operator host, behind the same Access check as every operator
  route, takes no body and no query. The link is answered because its reader has no mailbox to read
  it in. No mail is sent.
* The Worker makes the address, `e2e-<12 random characters>@test.cyris.invalid`. `.invalid` is
  reserved and never resolves (RFC 6761), so the address is no person's, and since the caller names
  none the route cannot sign in as a reader.
* The link is a reader's own: single-use, short-lived, keyed by its token's SHA-256, and no cap on
  asking holds it. The first sign-in makes the tenant, as for any address invited with no tenant
  ([ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md)).
* The mark is a registry table of its own, `test_accounts`: the address, its tenant's id once the
  first sign-in makes it, and when it was made. No existing table gains a column and no existing
  column changes meaning (the owner's decision of 2027-01-01).
* Deleting the tenant leaves its `test_accounts` row. This is a stated exception to
  [ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md), which says nothing
  kept after a deletion holds an email address: this one the Worker made and no person holds. The row
  tells a deleted test tenant's kept runs from a reader's.
* Like the invitation, the route reaches no tenant's data, so the audit log does not record it.

### Consequences

* Good, because a test goes through the same confirm page and redemption as a reader.
* Bad, because whoever the operator routes admit can now make a tenant and sign in to it.
* Bad, because a test tenant is for now an ordinary one: it counts against the sign-up cap, appears
  in the dashboard's figures, is polled and scheduled, and stays until the operator deletes it.

### Confirmation

The Worker's tests hold what the route answers and writes, that it sends no mail, that the link signs
in once and names its tenant in `test_accounts`, and that a deletion keeps the row.

## Pros and Cons of the Options

### A route that makes its own address under `.invalid`

* Good, because no request can aim it at a real reader.
* Bad, because it is one more route and one more table.

### Answering the link from `/hosted/invite`, for any address

* Good, because it adds no route.
* Bad, because whoever the operator routes admit could then sign in as any invited or new address
  without its mailbox.

### A route that mints a session and skips the link

* Good, because a test needs one request fewer.
* Bad, because it is a second way to a session, and the confirm step a reader takes goes untested.

### A column on `tenants`

* Good, because one query tells a test tenant from a reader's.
* Bad, because it changes a table every route reads, and it says nothing of an address that has not
  signed in yet.
