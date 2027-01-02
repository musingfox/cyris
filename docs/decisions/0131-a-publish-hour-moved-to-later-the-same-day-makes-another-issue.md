---
status: accepted
date: 2027-01-03
decision-makers: "the owner"
---

# A publish hour moved to later the same day makes another issue

## Context and Problem Statement

An issue is stored by its date and period, and the schedule names the period: a hosted tenant's one hour
is always the `morning`
([ADR-0042](0042-a-hosted-tenant-makes-one-digest-a-day-unless-allowed-two.md)). A reader who moved
their hour to later the same day therefore asked for an issue the date already had. The hosted edition
made it over the morning's, which the reader lost, and did not mail it, since that issue was mailed
([ADR-0099](0099-a-hosted-issues-mail-is-claimed-once-in-the-registry-before-it-is-sent.md)). A local
install made none. The owner decided on 2026-12-20 that the new hour makes an issue, and on 2027-01-03
that it stands beside the first. Under which key?

## Considered Options

* The date's next free period
* The hour in the key, in place of the period
* A period of its own for a moved hour

## Decision Outcome

Chosen option: "The date's next free period". A digest hour's issue takes the schedule's period, or the
one after the last period the date already holds, whichever is later. An issue whose run
started since the hour began is the hour's own, so a retry finishes it. The rule is `issuePeriod` in
`workers/app/src/schedule.js` and `issue_period` in `service_layer/schedule.py`, held together by
`schedule_cases.json`.

The periods become four, `morning`, `evening`, `third` and `fourth`: the two hours a schedule may hold,
each moved once. An hour past the fourth makes nothing, and its articles go to the next day's issue. On
the hosted site they are issues 1 to 4 of their date
([ADR-0029](0029-a-hosted-tenants-pages-live-in-its-durable-object.md)). No page shows a period's name.

* The hour in the key would change the address and the key of every issue already stored.
* A moved hour's own period would sort after an evening issue that comes out later than it.

### Consequences

* Good, because no scheduled hour replaces an issue, on any edition, and each has its own mail.
* Good, because the day after, the new hour is the morning's again with nothing to reset.
* Bad, because a digest hour, a catch-up and an early pass each cost one more read of the store. A hosted
  digest hour whose read fails queues nothing, and the next tick catches it up an hour late.
* Bad, because a hosted tenant's daily run cap (3, ADR-0042) still counts every run, so a day whose runs
  kept failing can leave none for the moved hour. The cap bounds the operator's spend, and stays.
* Bad, because an issue made by hand before an hour is an earlier issue too: the hour makes another
  where a local install used to make none.
* Bad, because a run queued for one hour that starts only after the next began counts as the next
  hour's, which then makes none; its articles go to the following issue. It takes a move to that very
  hour and a run held up until it, so the queued hour is not stored to tell them apart.
* Neutral, because an hour moved to one just past, up to two hours before the next tick and after the day's
  issue was started, is caught up as a missed one, so that tick makes another issue.
