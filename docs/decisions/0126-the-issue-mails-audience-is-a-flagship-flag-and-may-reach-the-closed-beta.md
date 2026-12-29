---
status: accepted
date: 2026-12-29
decision-makers: "the owner"
---

# The issue mail's audience is a Flagship flag, and it may reach the hosted closed beta's readers

## Context and Problem Statement

[ADR-0081](0081-a-hosted-issue-is-mailed-by-the-hosted-worker.md) mails a hosted issue to its
tenant's readers, and as a first-milestone stand-in only to the one tenant a deploy var,
`CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT`, names. A var changes with a deploy, and it names one
tenant. Two things now ask for more. The owner wants to change who is mailed with no deploy, which
is what Cloudflare Flagship is for ([ADR-0109](0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)).
And the owner wants the issue mail to be allowed to reach the hosted closed beta's current readers, which
ADR-0081 held back: "No reader beyond the owner is mailed before Cloudflare answers in writing that
a daily mail with the issue's content is an accepted use of Email Service". Cloudflare has not
answered.

What decides whose issues are mailed, what happens when that cannot be read, and may the mail go
to the beta's readers before Cloudflare answers?

## Decision Drivers

* The operator changes who is mailed, and stops it, with no deploy.
* What sits in the Flagship dashboard is outside a tenant's deletion and our backup
  ([ADR-0109](0109-hosted-feature-flags-are-on-cloudflare-flagship-behind-one-function.md)), so the
  rule names tenant ids and nothing a reader wrote.
* An issue mailed twice is worse than one missed
  ([ADR-0099](0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)).
* The beta's readers have mostly stopped opening the site, and the mail is how they learn of an issue.
* Each mail can be turned off by its reader in one click
  ([ADR-0125](0125-a-hosted-issue-mails-unsubscribe-token-rides-in-a-url-and-only-turns-the-mail-off.md)).

## Considered Options

* The Flagship flag `issue-mail`, asked per tenant id, failing closed.
* Keep the var, and widen it to a list of tenants.
* A column in the registry's tenants table, which the operator sets by a route.

## Decision Outcome

Chosen option: "the Flagship flag `issue-mail`", because it is the one place the operator already
changes an audience with no deploy, its rule names tenant ids alone, and failing closed on it
costs a missed mail, which ADR-0099 prefers to a second one.

* **The flag replaces the var.** Whether a tenant's issues are mailed is the answer of the flag
  `issue-mail` (`ISSUE_MAIL_FLAG`, `workers/app/src/hosted_flags.js`) for that tenant's id, through
  `flagOn` and `receivesIssueMail` (`workers/app/src/hosted_issue_mail.js`). The context holds the
  tenant id alone. A call with no tenant is false and does not ask. The wizard's first-issue answer
  tells its quiet page a mail will come by the same check, and no other onboarding request asks the
  flag. `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT`, its constant and its deploy plumbing are removed.
* **It fails closed.** No `FLAGS` binding, a flag the app does not hold, a binding that throws or
  rejects, and an answer later than `FLAG_TIMEOUT_MS` each mean not mailed. Nothing retries: an
  issue whose flag could not be read is not mailed, and no `issue_mails` claim is made for it. Its
  mail stays in the tenant's `digest_mails`, and a later run of that issue (one the operator starts,
  or a second run the reader's moved digest hour causes, ADR-0099) mails it if the flag answers true
  by then. Nothing retries it by itself. This is accepted: ADR-0099 prefers a missed
  mail to a double one.
* **The owner's decision of 2026-12-29: the closed beta's readers.** The issue mail may go to the
  hosted closed beta's current readers, eight tenants beside the owner's own, before Cloudflare
  answers in writing, once the privacy policy says each issue is mailed and the operator adds them
  to the flag's rule. This relaxes one bullet of ADR-0081, "No reader beyond the owner is mailed
  before Cloudflare answers in writing that a daily mail with the issue's content is an accepted use
  of Email Service", for those tenants only. It relaxes that wait and no other: mailing every reader
  still waits for the answer, and there is no exception to the privacy policy. It says nothing yet
  of each issue being mailed, so until a later change writes that text the rule names only the tenant
  mailed now, and every other tenant, the beta's eight included, waits for it. The
  reasons: the beta's readers have mostly stopped opening the site, so the mail is the way they learn
  of an issue; the audience is small and invited; each mail has a one-click unsubscribe (ADR-0125);
  and turning the flag off stops it with no deploy. A change to the flag can take up to about 30
  seconds to apply everywhere (Cloudflare's Flagship docs), and it does not stop a send already
  under way.

### Consequences

* Good, because the operator changes who is mailed, adds a tenant or stops all of it, in the
  Flagship dashboard with no deploy.
* Good, because a flag that cannot be read mails no one, so an outage cannot mail a reader twice or
  a reader who was never meant to be mailed.
* Bad, because an issue whose flag could not be read is missed, and nothing mails it afterwards
  unless the operator starts another run of it.
* Bad, because the number of tenants mailed is held by the operator's rule in the dashboard, not by
  code: nothing in the Worker refuses a ninth tenant or the rule "everyone".
* Bad, because the audience is in no backup of ours: Flagship's rules are outside the daily export
  (ADR-0109), so a lost or edited rule is not restored by us, and the operator must keep the list of
  tenants elsewhere.
* Bad, because the stand-ins that ADR-0081's *First milestone* list said would be replaced before any
  other reader is mailed are still stand-ins, checked against the code on 2026-12-29, and they stay
  for the beta:
  * a failed send is not retried (a later run of an issue whose every send failed mails it, and
    nothing else does);
  * no daily cap and no alert bound the sends;
  * the Worker checks neither the stored mail's size nor its subject;
  * an issue with no article is mailed in the self-hosted shape;
  * a run recorded `done` when its lease ran out is not mailed, since only a stop report sends;
  * the stored mail row is not deleted after the send, and the tenant's export does not leave it out.

  The first milestone's two other stand-ins are already replaced: the delivery record by ADR-0099
  and the missing unsubscribe link by ADR-0125. A reader still cannot turn the mail back on
  themselves, which ADR-0125 names.

### Confirmation

`workers/app/test/hosted_issue_mail.test.js` holds, over a fake `FLAGS` binding that answers by key
and tenant id, that a tenant the flag is on for is mailed and another is not, that turning it on
between two calls mails the next issue with the same env, that no binding, a missing key, a throw, a
rejection and a timeout mail nothing and claim nothing, and that the binding is asked `issue-mail`
with a context of exactly the tenant id, and not asked for no tenant.
`workers/app/test/hosted_onboarding.test.js` holds that the wizard's `mail` is true exactly when the
sender would mail, and that no other onboarding request asks the flag. `tests/test_hosted_config.py`
holds that `receivesIssueMail` uses `ISSUE_MAIL_FLAG`, and that no container is handed anything
named `ISSUE_MAIL`.

## More Information

* The operator's order for the change-over, and for adding a tenant, is in
  `docs/hosted-tenants.md`, *The issue mail*. Until the privacy policy says each issue is
  mailed, the rule names only the tenant mailed now; every other tenant, the beta's eight included,
  waits for that text, which a later change writes.
* ADR-0081 and ADR-0125 each carry a banner pointing here.
