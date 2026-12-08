---
status: accepted
date: 2026-12-08
---

# A hosted run waiting for a container instance has its own bound

## Context and Problem Statement

[ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md) gives a hosted run four starts.
A start that met no container instance and a start whose lease ran out both count.

A rehearsal on Cloudflare on 2026-12-07, with five tenants due at once and four instances, showed
two faults when a run ends and a waiting one takes its slot:

* The waiting run was at its third start 11 seconds after the first slot came free. The queue frees
  a slot when a container stops, and every stop report passes the queue again at once, while the
  platform can hold the instance longer (about 10 seconds, ADR-0028). With more tenants waiting, a
  run can use all four starts this way while nothing is wrong.
* The platform also words the refusal as "Maximum number of running container instances
  exceeded", which the queue did not know. It recorded that run as `failed`.

## Considered Options

* A bound of its own for starts that met no instance
* Wait longer between starts
* Fewer run slots than instances

## Decision Outcome

Chosen option: "A bound of its own for starts that met no instance", because waiting one's turn is
not a failed run, and it needs no new column.

* Both wordings mean no instance (`NO_INSTANCE` in `workers/app/src/container.js`).
* A run that is never given an instance is `failed` at its thirtieth start
  (`MAX_WAITING_STARTS`), and the operator is told then, as before.
* A run whose leases run out is `failed` when its issue has lost four (`MAX_LOST_STARTS`), counted
  from the issue's `lost` rows, so a start that only waited does not use one up.
* A start that finds the tenant's own container still up goes back in the queue under the thirty too.

### Consequences

* Good, because tenants due together no longer fail each other when a slot changes hands.
* Bad, because a platform that gives no instance at all is reported later: each start may retry for
  90 seconds and the next comes a minute on, so thirty take up to about 75 minutes, where four took
  about 10.

### Confirmation

`workers/app/test/run_queue.test.js` and `workers/app/test/container.test.js` check both wordings,
both bounds, and that waiting starts do not use up a lease's.

## Pros and Cons of the Options

### Wait longer between starts

* Good, because four starts could then be enough.
* Bad, because the release time is only measured, so the wait is a guess, and one too long leaves a
  free slot idle each time it changes hands.

### Fewer run slots than instances

* Good, because a spare instance would hide the platform's delay.
* Bad, because several runs can end together, and one spare does not cover them.

## More Information

Supersedes the four-start bound of
[ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md), which otherwise stands.
