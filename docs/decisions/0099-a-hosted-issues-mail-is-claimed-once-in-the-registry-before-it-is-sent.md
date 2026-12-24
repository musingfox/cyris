---
status: accepted
date: 2026-12-15
decision-makers: "the owner"
---

# A hosted issue's mail is claimed once in the registry before it is sent

> Carried out further (2026-12-24). An operator report now reads the rows: `GET /hosted/issue-mails`
> (`scripts/hosted.sh issue-mails`) lists each tenant's latest record, so "no operator report reads
> the rows yet" below no longer holds. A `claimed` row still cannot be told from a send in progress.

## Context and Problem Statement

[ADR-0081](0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md) decided that an issue is mailed
once, and listed the missing delivery record as a first-milestone stand-in. Without it the hosted
Worker mails the stored mail of every run the registry records as done. A second run of the same
issue (tenant, date, period) that exits 0 therefore mails again, and a run that ends with nothing
to digest stores no mail yet still exits 0, so the earlier mail goes out a second time. A reader
moving their digest hour later on the same day causes exactly that.

## Decision Drivers

* An issue whose mail was accepted for a reader, or whose send may be in progress or was cut off,
  must not be mailed again by a later run of it, as far as the sender can tell acceptance: a send
  that throws counts as not accepted.
* The record outlives the tenant's deletion (ADR-0081), so it holds no address, mail content,
  message id or free text.
* The registry already serializes the run queue, so one synchronous turn there can decide who sends.

## Considered Options

* One claim per issue in the registry, taken before the first send and ended after the last.
* A record per reader address.
* Comparing the stored mail with the run that stored it.
* A claim taken after the sends.

## Decision Outcome

Chosen option: "one claim per issue in the registry, taken before the first send", because it is the
only option that is exact under concurrent calls and holds nothing personal.

* The registry's table `issue_mails` has one row for each tenant, date and period, with a `state`
  (`claimed`, `sent` or `failed`), a `reason`, the count of `attempts` and two times. A claim
  inserts the row `claimed`; the end of the send makes it `sent` when at least one address accepted
  the mail and `failed` when none did.
* The claim comes before the send. A send cut off by a lost object leaves the row `claimed`, which
  nothing sends again and nothing expires, so that issue's mail may be missed. The owner decided on
  2026-12-15 that a missed mail is better than a second one: most readers are expected to read their
  digest through an agent, and the issue stays on its page and over MCP whether or not its mail
  arrives.
* A later run retries only an issue with no accepted send: a `failed` row is claimed again, with one
  more attempt. A `claimed` or `sent` row refuses the claim, whatever mail the later run stored.
  Nothing retries by itself: the retry is another run of the issue.
* `reason` is null when every send was accepted, else the first error's code if it is one of
  `E_DAILY_LIMIT_EXCEEDED`, `E_RECIPIENT_SUPPRESSED` and `E_ACCOUNT_SUSPENDED`, else `other`; the
  registry maps any other value to `other`, so no caller stores free text.
* The claim comes after the stored mail and a reader are found, so `no_sender`, `no_mail_body` and
  `no_reader` leave no row, and a later run that does store a mail is still mailed.
* `deleteTenant` keeps the rows, as it keeps `runs`.

### Consequences

* Bad, because a send that throws counts as not accepted. If Email Service took the mail and the
  answer was lost, a one-reader issue becomes `failed` and a later run mails it again.
* Bad, because the record lives in the registry: a tenant restored under a new id has its
  `digest_mails` but no `issue_mails` row, and a lost registry loses the rows, so a rerun may mail an
  already mailed issue again.
* Good, because a rerun, a second run of the day or two calls at once mail an issue once.
* Bad, because a send cut off after its claim is never repeated, and its readers may miss that mail.
* Bad, because with several readers, one send failing while another is accepted leaves the issue
  `sent`: no later run mails the reader whose send failed.
* Bad, because a rerun that stores a newer mail is not mailed once the issue is `sent`.
* Bad, because an issue mailed before this shipped has no record, so a rerun of it mails it once
  more.
* Bad, because no operator report reads the rows yet, and a `claimed` row cannot be told from a
  send still in progress.
* Work due before any reader but the pilot's is mailed: the privacy policy's wording does not name
  delivery records yet, nor does the settings page's list of what is kept after a deletion
  (`account.stays_*` in `src/cyris/locales/en.json`), and the rows are kept after a tenant's
  deletion.

### Confirmation

`workers/app/test/hosted_issue_mail.test.js` covers the claim, the end, the reasons and the kept
row; `workers/app/test/hosted.test.js` runs one issue twice through the run object and the registry.

## Pros and Cons of the Options

### One claim per issue in the registry

* Good, because one synchronous turn of the registry decides who may send.
* Good, because it holds no address, so it can outlive a deletion.
* Bad, because a claim that is never ended blocks the issue for good.

### A record per reader address

* Good, because a later run could mail only the readers who were not mailed.
* Bad, because it needs an address or its hash in a record that outlives the tenant's deletion.

### Comparing the mail with the run that stored it

* Good, because it needs no new table.
* Bad, because a rerun with a newer mail would still mail twice, and a run that stores no mail
  tells nothing.

### A claim taken after the sends

* Good, because a cut-off send would be retried.
* Bad, because two calls at once both send, and a retry after a partial send mails a reader twice.
