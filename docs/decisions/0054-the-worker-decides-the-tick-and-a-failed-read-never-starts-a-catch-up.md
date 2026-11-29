---
status: accepted
date: 2026-11-29
decision-makers: ""
---

# The Worker decides the tick first; a failed schedule read still wakes the container, but never starts a catch-up

## Context and Problem Statement

The tick is a Workers Cron Trigger (the repo-root `wrangler.toml`), hourly, running
`cyris run --if-due`, which asks the effective `digest_schedule` whether this hour is a digest hour
and derives `--period` from which of the two it is. Waking the container to ask costs: the 22
other ticks each cost a ~28-second container wake, about 47% of its awake time.

A tick off the hour also catches up a digest hour whose run never finished (`planTick`).
Cloudflare sometimes replaces the `run` container's Durable Object mid-run, the replacement reads
the container as stopped and kills it, and 3 of 14 production issues in one week were lost that
way. When the last digest hour began less than `CATCH_UP_HOURS` (3) ago and D1 `digest_runs`
holds no `ok`, non-dry row of its period with a `finished_at` since that hour began, the Worker
starts the container with that period and the hour's own date (`cyris run --period P --date D`).

Both need reads in the Worker: the schedule from D1 `settings`, and for a catch-up `digest_runs`,
each over D1 REST. What does a tick do when a read fails?

## Decision Drivers

* A woken container costs one idle tick; a skipped digest hour costs an issue.
* A missed catch-up loses nothing the lost run had not already lost.

## Considered Options

* When the schedule read fails, start the container and let `--if-due` decide; when either read
  fails, start no catch-up
* When a read fails, start nothing
* When a read fails, start the container, catch-up included

## Decision Outcome

Chosen option: "when the schedule read fails, start the container and let `--if-due` decide; when
either read fails, start no catch-up", because each failure then costs what its driver says.

* **The Worker asks first** (since 2026-10-08). `workers/app/src/schedule.js` reads D1
  `settings` over REST on every tick and wakes the container only on a digest hour.
* **When it cannot read the schedule it starts the container anyway**, and `--if-due` decides:
  a woken container costs one idle tick, a skipped digest hour costs an issue.
* **A catch-up starts nothing when a read fails** (since 2026-10-22). A catch-up reads
  `digest_runs` with a second D1 REST query after the schedule read, which happens once per tick;
  when either read fails it starts nothing, unlike a digest hour, because a missed catch-up loses
  nothing the lost run had not already lost.

### Consequences

* Good, because the 22 ticks that are not a digest hour no longer wake the container.
* Good, because a schedule the Worker cannot read never costs a digest hour its issue.
* Bad, because a tick whose schedule read fails wakes the container even when the hour is not a
  digest hour, which costs one idle tick.
* Bad, because the schedule answer is one function written twice, in the Worker and in
  `--if-due`.

### Confirmation

`workers/app/test/schedule_cases.json` holds the two schedule answers together; the vitest suite
and `tests/test_schedule_gate.py` both run it.

## Pros and Cons of the Options

### Start the container on a failed schedule read, start no catch-up on a failed read

* Good, because each failed read takes the cheaper of its two outcomes.

### Start nothing

* Bad, because a skipped digest hour costs an issue.

### Start the container, catch-up included

* Bad, because it treats a missed catch-up like a skipped digest hour, though a missed catch-up
  loses nothing the lost run had not already lost.

## More Information

Extracted on 2026-11-29 from `docs/architecture.md` at commit `c1279186`: lines 1296–1319 (§5,
*Where grade D lives*), the Worker's gate and its failed-read rule at lines 1300–1306, and the
catch-up's failed-read rule at lines 1317–1319.

The same paragraph goes on to describe the catch-up's retries and how a local install catches up
through `cyris run --if-due` itself.
