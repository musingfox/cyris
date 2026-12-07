---
status: proposed
date: 2026-12-07
decision-makers: "musingfox"
---

# The hosted tick alerts the operator when a poll, a tick or a migration fails, and checks each day that issues came out

## Context and Problem Statement

[ADR-0035](0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md) gave the
operator one channel for a hosted run's failure: the Discord webhook the hosted Worker holds. The
Worker's own work on a tenant had no such alert. A poll that threw, a tick that threw for a tenant
and a migration step that failed (ADR-0063) each wrote one log line. A migration step that breaks
for every tenant stops every tenant's digest while Discord stays quiet. A tenant whose issue is
never made, because no run was queued or the run died without a trace, gave no signal either. The
2026-12-06 review of the hosted Worker found both gaps.

## Decision Drivers

* The owner chose to use the notification channel already set up, and no new one.
* A failure must name the tenant and where it failed, as ADR-0035's alerts do.
* The Worker's logs already hold each raw error under its tenant. A Discord message is kept
  longer and read in more places.
* The daily check must not tell the operator of the same tenant more than once a day.

## Considered Options

* The webhook of ADR-0035 for every alert; mail to the operator; a new channel for the tick's alerts
* A poll, tick or migration error's text in the alert, as a run's alert carries it; no text
* Dedupe by a marker row per tenant and day; one tick a day that checks

## Decision Outcome

Chosen: the webhook of ADR-0035 through `alertOperator`, no error text, and one tick a day.

* **Poll, tick and migration.** A tenant's poll that threw, a tenant whose tick threw after its
  poll, and a tick that could not list the tenants are each told when they happen, as
  `[<tenant>] <subject>`, or `[every tenant]` for the list. A poll refused because a migration
  step failed is told as the migration, with the step's id, which `tenant_migrations.js` names in
  its error. The body holds the stage, the error's class and the step, and says the message is in
  the Worker's logs under the tenant. The message is left out because it can quote a feed's URL
  with credentials in it, or a row. This differs from ADR-0035, whose alerts carry a run's raw
  error: those errors are about a run's own work, and the run's gateway has always posted them.
* **Told again while it lasts.** The alert is not deduplicated: a poll or a migration that keeps
  failing is told at every hourly tick, since the tick is where the Worker finds out. A fault in
  every tenant's object is one alert per tenant per hour, and a `429` from Discord drops some of
  them, as ADR-0035 accepts.
* **The daily check.** The tick at `ISSUE_CHECK_HOUR_UTC` (6), after the backup and its check,
  reads every active tenant with a reader, a schedule and a source. For each digest hour that began
  between 3 and 26 hours before, the span no catch-up retries and one day long, it asks the
  tenant's own `digest_runs`, as the catch-up does (`planTick`), for an ok, non-dry run of that
  period finished between the hour's start and the period's next hour on the tenant's clock, 23 or
  25 hours on where the clocks change. A tenant with a missing issue gets one alert
  listing each. An hour from before the tenant was registered is not counted. Because the check
  runs in one hour of the day, a tenant is told once a day, as the backup's check is
  ([ADR-0041](0041-the-hosted-databases-are-exported-daily-to-r2-and-copied-to-b2-outside-cloudflare.md));
  no row records that it was told. A tick skipped in that hour skips that day's check.

### Consequences

* Good, because a poll, a tick or a migration that fails reaches the operator within the hour.
* Good, because a run the queue never made, or a run that finished without an ok row, is told the
  next morning, with no dependence on how the run died.
* Bad, because the alert alone does not say why: the operator reads the Worker's logs, filtered by
  tenant.
* Bad, because a persistent fault repeats hourly, and a fault in every tenant sends one alert each.
  This is a known limitation, kept for now: the poll, tick and migration alerts are neither
  deduplicated nor coalesced, and an operator dashboard with its own alerting is later work.
* Bad, because a tenant the operator registered and gave a reader but has not seeded is told at
  every tick until it is seeded.

## More Information

* `workers/app/src/hosted.js` (`pollTenant`, `scheduled`), `workers/app/src/hosted_issues.js`,
  `workers/app/src/hosted_alerts.js` (`failureAlert`), `workers/app/src/schedule.js`
  (`settledDigestHours`).
* `workers/app/test/hosted_tick_alerts.test.js`.
