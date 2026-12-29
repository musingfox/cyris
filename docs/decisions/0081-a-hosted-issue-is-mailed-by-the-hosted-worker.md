---
status: proposed
date: 2026-12-10
decision-makers: "the owner"
---

# A hosted issue is mailed to its readers by the hosted Worker, from a mail the run lays out

> Amended by [ADR-0126](0126-the-issue-mails-audience-is-a-flagship-flag-and-may-reach-the-closed-beta.md)
> (accepted, 2026-12-29): the first-milestone stand-in of one pilot tenant, named by a var, is replaced
> by the Flagship flag `issue-mail`, by tenant id, failing closed; and the bullet "No reader beyond
> the owner is mailed before Cloudflare answers in writing" is relaxed, for the hosted closed beta's
> current readers alone, once the privacy policy says each issue is mailed. The rest still stands.

> Amended by [ADR-0125](0125-a-hosted-issue-mails-unsubscribe-token-rides-in-a-url-and-only-turns-the-mail-off.md)
> (proposed, 2026-12-29): the first-milestone stand-in of a mail with no unsubscribe line and no
> `List-Unsubscribe` header is replaced: each mail carries a one-click unsubscribe link, and a reader
> who used it is not mailed. The rest still stands.

> Superseded in part by [ADR-0099](0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)
> (2026-12-15): the first-milestone stand-in of no delivery record is replaced by a claim per issue
> in the registry. The rest still stands.

## Context and Problem Statement

A self-hosted run mails each issue to the one address its `notify` settings name, through the
Email Service REST API with the account's API token (`adapters/mail.py`). A hosted run sends no
digest notification: `bootstrap` wired a stub in place of both senders
([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md),
[ADR-0035](0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md)), and a
tenant's notify targets are pinned blank as its settings load, because the container can write any
row of its own database
([ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md)). A hosted reader
learns of a new issue only by opening the site.

The owner wants a hosted reader to get the same mail a self-hosted reader gets: the issue's name,
counts, the titles and summaries of each layer, and the links. Three questions follow. Who sends
it, when, and to whom? How does the mail's content get to the sender? What may the container
decide?

## Decision Drivers

* The container must hold nothing that can send mail. The account's API token is account-wide,
  and no hosted container is handed it ([ADR-0055](0055-a-hosted-runs-model-keys-stay-in-the-worker.md)).
* The recipients must not come from anything the container can write.
* A hosted reader's mail is the self-hosted mail, so one template serves both and they cannot drift.
* A mail that is lost or slow must not delay an issue or change a run's record
  ([ADR-0035](0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md)).
* The hosted Worker already holds a `send_email` binding, `MAIL`, and the registry's members, the
  readers' addresses ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)).

## Considered Options

* The hosted Worker sends; the run lays the mail out with the self-hosted code and stores it in the
  tenant's own database.
* The hosted Worker sends; it lays the mail out itself from the tenant's `digests` row.
* The container sends, through a new gateway the Worker intercepts.
* The container sends with an Email Service API token.
* Either of the first two, with a Cloudflare Queue, or a separate mail Worker behind one.

## Decision Outcome

Chosen option: the hosted Worker sends, and the run lays the mail out and stores it, because it
alone keeps one template for both editions while the container decides neither the recipients,
the sender, the headers nor when a mail goes.

* **The run.** `keep_digest_mail` (`adapters/hosted.py`) takes the mail channel's place in a
  hosted run. It calls `build_digest_mail` and `render_digest_email`, as `send_digest_mail` does,
  and writes the subject, the plain text and the HTML into the tenant's `digest_mails`
  (`adapters/store/hosted_schema.sql`), keyed by the issue's date and period. The table has no
  column for a recipient, a sender or a header. A rerun overwrites its row. A mail that cannot be
  laid out or stored is logged and recorded in the run's summary, and the run goes on.
* **No LLM information in a hosted mail.** The operator pays for a hosted run and pins its
  provider and key, so its mail prints no tokens, no API calls and no cost, and no warning that an
  AI model can be wrong. A degraded issue's notice does not send the reader to Settings to check a
  provider and key; it says the issue shows excerpts in place of summaries
  (`show_llm_info=False` on `build_digest_mail` and `render_digest_email`). The signed-in page
  of a hosted issue says the same in its own notice (`issue.degraded_hosted`) and ends with the
  same plain footer, from `HtmlDigestWriter(hosted=True)`. A self-hosted mail and page are
  unchanged.
* **The Worker.** Once the registry records a run `done` on its container's exit 0, the tenant's
  run object (`TenantContainer`) reads that issue's row by the date and period the registry's run
  names, and mails it through `ISSUE_MAIL` to each of the tenant's members, one message an address,
  from `CYRIS_HOSTED_ISSUE_MAIL_FROM` with the Worker's reply address
  (`workers/app/src/hosted_issue_mail.js`). It runs after the
  stop report, so it never holds the run queue's slot, and its outcome is only logged. A run with
  no stored mail is not mailed, and is logged `no_mail_body`.
* **Accepted risk.** The container decides the mail's content, markup included, as it already
  decides the pages its reader reads. What is new is that the content is pushed into an inbox. Its
  reach is the tenant's own readers, since the recipients are the Worker's.
* **The log.** One line an issue, with the tenant, the issue, the outcome, the time to read the row,
  each send's time and the mail's size. An error is kept by its code: an Email Service message can
  quote an address, and no address is logged.

Decided by the owner on 2026-12-10, for the mail this record leads to:

* The mail goes from `digest@readcyris.com`, on the apex the operator onboarded to Email Sending,
  under the display name "Cyris Digest", and that domain's Email preview is off. A sending
  subdomain was chosen first and dropped: the owner accepts that a complaint about the mail reaches
  the apex's reputation. The mail's own `send_email` binding, `ISSUE_MAIL`, allows that one
  sender, so the Worker cannot send it as the apex's support, privacy or security address; the
  sender and its name are grade B vars (`workers/app/src/router.js`).
* One mail an issue; there is no "at most one a day". A run the operator starts is mailed too, and
  an issue is mailed once.
* Every member address of a tenant is mailed.
* An issue with no article is mailed, in a mail of its own shape.
* A delivery record holds no personal data, and outlives the tenant's deletion as an operating
  record.
* No 7-day notice is sent for this change.
* No reader beyond the owner is mailed before Cloudflare answers in writing that a daily mail with
  the issue's content is an accepted use of Email Service.
* The sign-in wall a mail's link can meet, and the operator dashboard's mail column, are separate
  work.

### First milestone

The first milestone runs the whole path with these stand-ins, each to be replaced before any reader
but the operator's own tenant is mailed:

* Only the tenant `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT` names is mailed (grade B,
  `workers/app/src/router.js`); unset, none is.
* The mail has no unsubscribe line and no `List-Unsubscribe` header.
* No delivery record is kept: a rerun of a done issue is mailed again, and a run recorded `done`
  when its lease ran out is not mailed.
* A failed send is not retried, and no daily cap or report bounds the sends.
* The Worker sends the stored mail as it is: no size or subject check, and the row is not deleted
  after the send or left out of the export.
* An issue with no article is mailed in the self-hosted shape, and a run that ends with nothing to
  digest stores no mail.

### Consequences

* Good, because one template, one catalog and one layer function make both editions' mail.
* Good, because the container gains no credential and no gateway; it writes one more row of its own
  database through the one it has.
* Good, because the recipients are the registry's members alone, read as the mail is sent.
* Bad, because the container can put any markup in its reader's mail, and the mail has no
  Content-Security-Policy as a page does.
* Bad, because a mail sent from `waitUntil` is not retried in this milestone, and how long a run
  object's `waitUntil` lasts after its monitor ends is unmeasured.
* Neutral, because the tenant's database holds one more table, written by its run and read by the
  Worker.

### Confirmation

`tests/test_hosted_run_wiring.py` holds that a hosted run stores the self-hosted mail's own parts
without the LLM information, that a self-hosted mail keeps it, and that a self-hosted run stores
none. `tests/test_hosted_config.py` holds that no container is handed the binding, the sender or
the pilot, that `digest_mails` has only the five columns, and that the issue mail's binding allows
only its sender var. `workers/app/test/hosted_issue_mail.test.js` holds that the Worker mails the stored
parts unchanged to the members alone, skips an issue with no stored mail, and logs no address;
`workers/app/test/hosted.test.js` that a run is mailed only once it is recorded `done`.

## Pros and Cons of the Options

### The Worker lays the mail out from `digests`

* Good, because the Worker writes the markup, and the container only the values.
* Bad, because the mail's template, its layer rules and its issue names would be written again in
  JavaScript, and the two editions' mail would drift.
* Bad, because the gain is smaller than it looks: the `digests` row is the container's too, so it
  still decides every word and link.

### The container sends through a new gateway

* Good, because the mail goes as the run ends.
* Bad, because the container would decide when, and how many times, a mail is sent, which
  ADR-0035 keeps with the Worker; and a send before the run is recorded is a send of an issue the
  registry has not seen made.

### The container sends with an API token

* Bad, because the token is account-wide, and a container holding it could mail anyone as any
  sender.

### A Cloudflare Queue, or a separate mail Worker behind one

* Good, because a queue retries with back-off on its own, and a separate Worker deploys apart.
* Bad, because at a few thousand readers and one issue a day the Worker's own run object and hourly
  tick carry the load, and the queue would not remove the need for a record of what was sent.
  [ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md) declined a queue for runs for
  its own reasons; this record's reason is load, and either can be added later without changing
  how one mail is sent. A queue, or a separate Worker, gets its own record when it is added.

## More Information

* `docs/architecture.md` §3.2 says where a hosted issue's mail goes, and §4 lists `digest_mails`.
* `docs/hosted-tenants.md` has the operator's steps to try the mail on one tenant.
* [ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md),
  [ADR-0035](0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md) and
  [ADR-0040](0040-a-hosted-tenant-edits-its-settings-on-the-hosted-worker.md) each said a hosted
  issue is not mailed; this record amends them. The notify targets stay pinned blank: the mail does
  not go through them.
