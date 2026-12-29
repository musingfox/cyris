---
status: proposed
date: 2026-12-29
decision-makers: "the owner"
---

# A hosted issue mail's unsubscribe token rides in a URL, and it can only turn that mail off

> Amended by [ADR-0126](0126-the-issue-mails-audience-is-a-flagship-flag-and-may-reach-the-closed-beta.md)
> (accepted, 2026-12-29): the stand-in below, "only the pilot tenant is mailed", is replaced by the
> Flagship flag `issue-mail`, by tenant id, and the mail may reach the hosted closed beta's current
> readers, once the privacy policy says each issue is mailed. A reader still cannot turn the mail back
> on themselves. The rest still stands.

## Context and Problem Statement

[ADR-0081](0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md) mails each hosted issue to its
tenant's reader and listed, as a first-milestone stand-in, that the mail has no unsubscribe line and
no `List-Unsubscribe` header. A mail provider shows its own Unsubscribe button only for a message
that has the header, and a mail with a daily rhythm and no way off is the one a reader reports as
spam, which the apex the mail goes from pays for. The way off has to work from the mail itself, with
no sign-in: the reader may not have a live session, and a provider's server is the one that sends
the request.

[ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md) keeps every token out of a URL: the
sign-in link's token rides in the fragment, because a request URL is kept in Workers Logs and sent
in a `Referer`. An unsubscribe link cannot follow that rule. RFC 8058's one-click unsubscribe is a
POST the provider's server makes to the URL in the header, and a server never sees a fragment. The
token has to be in the URL itself.

What may the token be, where does the state live, and how long does it last?

## Decision Drivers

* The header's URL is posted by a server with no cookie, session, `Origin` or form token (RFC 8058).
* A URL is logged by Workers Logs and may be forwarded, so whatever it holds is readable by anyone
  who reads the log or the mail, and it must name no address.
* A link that turns a mail off must not be able to do anything else if it leaks.
* The container can write its own tenant's database, so nothing that decides who is mailed may live
  there ([ADR-0081](0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md)).
* A mail scanner opens every link in a mail, so opening one must change nothing.
* A mail lives in an inbox for years; a link that stops working leaves the reader with a mail they
  cannot stop.

## Considered Options

* A token in the query string, an HMAC of the tenant and the address under the registry's key, that
  can only turn that member's issue mail off, kept nowhere and with no expiry.
* A random token for each mail, stored in the registry, single-use and expiring.
* The address in the URL, encoded or signed.
* A link to a page behind the sign-in, with the header pointing to it.

## Decision Outcome

Chosen option: "a token in the query string, an HMAC of the tenant and the address, that can only
turn that member's issue mail off, kept nowhere, with no expiry", because it is the only option that
works as a one-click POST to a URL, names no address, and leaves the reader no dead link.

* **The exception to ADR-0033.** This token is allowed in a URL, `https://<reader host>/unsubscribe?token=<token>`,
  which ADR-0033's rule that no token is in a URL forbade for every other token. The rule's reason
  holds, and is met another way: what the token can do, when it leaks, is turn off one reader's
  issue mail. It cannot turn it on, sign anyone in, vote or read anything. Every other token stays
  where ADR-0033 put it.
* **The token** is `<tenant id>.<hex mac>`, the mac an HMAC-SHA-256 under the registry's existing
  `vote_key` over `unsubscribe:`, the tenant's id and the member's address. The purpose string keeps
  it from passing as a vote token ([ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md)),
  and a vote token, which has three parts, from passing as it. It carries no address, readable or
  encoded, because the URL is logged. The key never leaves the registry object: the Worker asks the
  registry for each reader's token (`issueMailReaders`) and for the check (`unsubscribe`), which
  computes the mac for each member of the token's tenant and compares each in constant time, as a
  vote token's check does.
* **The state is in the registry.** `members.issue_mail_off_at`, nullable text, null while the mail
  is on, which is every old and new row; a timestamp once the reader turned it off. It is never in
  the tenant's own database, which the run's container can write. The registry adds the column by
  its `ADDED_COLUMNS` mechanism. A revoke deletes the member's row, so an address invited again has
  the mail on.
* **No expiry, not single-use, stored nowhere.** The token is recomputed from the key, the tenant
  and the address each time. A revoked member's token matches no row, so it does nothing. Posting
  it again is harmless and keeps the first timestamp.
* **The route**, on the reader host only. GET and HEAD change nothing and answer a page with one
  form that posts to the same URL. POST turns the mail off and takes the token from the query string
  alone, ignoring the body (`List-Unsubscribe=One-Click`). A missing, malformed, unknown or revoked
  token answers the same status and page as a valid one and writes nothing, so the answer never
  tells whether a tenant or an address exists. The page's policy is the legal pages', with
  `form-action 'self'` so the button posts, and the pages follow the browser's `Accept-Language`
  alone.
* **The mail** carries the `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`
  headers through the Email Service binding's `headers` field, and one line with the same URL in the
  HTML, in the real mail template's own `.wrap` and `.meta` classes with no new CSS, and in the text, worded in the tenant's `digest.output_language` and not its interface language
  ([ADR-0104](0104-changing-a-language-leaves-the-issues-already-made.md)). Without the
  `CYRIS_STORE_HOSTED_READER_HOST` var no mail is sent, outcome `skipped`, reason `no_reader_host`.
  When every member is off, the outcome is `skipped`, reason `reader_off`, and no `issue_mails` claim
  is made, so a later run of that same issue would mail it to a member whose mail is on by then.
  Nothing else does: the Worker mails only as a run ends, and an invite is refused while the tenant
  has a reader. A tenant restored into a new id carries no members, so its reader is invited again
  and their mail starts on.
* **No log line holds an address, a token or an unsubscribe URL.**

### Stand-ins that stay

* Only the tenant `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT` names is mailed. The next milestone replaces
  that rule.
* A reader cannot turn the mail back on by themselves. The operator does it by revoking the address
  and inviting it again, which makes a new `members` row with the mail on
  (`docs/hosted-tenants.md`). The page tells the reader to write to the support address.

### Consequences

* Good, because a mail provider's Unsubscribe button works, with no sign-in and no reader's session.
* Good, because a leaked link can only turn one reader's mail off.
* Good, because nothing the container can write decides who is mailed.
* Bad, because the token is in Workers Logs' request URLs and in whatever forwards the mail: anyone
  who reads either can turn that reader's mail off, for good, since the token never expires. The
  harm is a missed mail, which the issue's page and `/mcp` still serve.
* Bad, because a token has no expiry and the key has no rotation: the token of an address that is
  revoked and invited again works again on the new row, and changing `vote_key` would end every vote
  token and every unsubscribe token at once.
* Bad, because a reader who turned the mail off by mistake must write to the operator.
* Neutral, because the check computes the mac of each of the tenant's members and none for a tenant
  with no members, so an unknown tenant id answers a little faster than a known one. The page,
  status and headers are the same, and the difference is accepted: it is far below network jitter and
  tells only that an id is taken.
* Neutral, because the policy's `privacy.kept_account` now names whether and when the reader turned
  the issue mail off, which the registry stores.

### Confirmation

`workers/app/test/hosted_unsubscribe.test.js` holds that a POST of the header's URL, with no cookie
or `Origin`, ends the next issue's mail with `reader_off`; that GET and HEAD change nothing; that a
tampered mac, another tenant's id, a vote token, a revoked member's token and no token answer as a
valid one does and write nothing; that an unsubscribe token is refused as a vote token; that the
stored subject, text and HTML are sent but for the one line; and that no log line holds an address
or the token. `workers/app/test/tenant_registry.test.js` holds that a registry made before the
column gains it with every mail on.

## Pros and Cons of the Options

### A random token for each mail, stored in the registry

* Good, because a token can expire or be spent, and can be revoked on its own.
* Bad, because the registry then keeps one row for each mail sent, a table that grows with every
  issue, and a mail sent years ago has a dead link.

### The address in the URL, encoded or signed

* Good, because it needs no key.
* Bad, because the address is then in every log line and every forwarded copy of the mail.

### A link to a page behind the sign-in

* Good, because a session is stronger than a token.
* Bad, because it is no one-click unsubscribe: the provider's server posts to the URL and has no
  session, and a reader without a live session must sign in first to stop a mail.

## More Information

* [ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md) and
  [ADR-0081](0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md) each carry a banner pointing
  here; their text is unchanged.
* RFC 8058, *Signaling One-Click Functionality for List Email Headers*, and Cloudflare's Email
  Service reference for the headers a message may carry:
  <https://developers.cloudflare.com/email-service/reference/headers/>.
* `docs/hosted-tenants.md`, *The issue mail*, has the operator's steps to turn a reader's mail back on.
