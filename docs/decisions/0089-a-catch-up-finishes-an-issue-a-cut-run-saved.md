---
status: accepted
date: 2026-12-12
decision-makers: "the owner"
---

# A catch-up finishes an issue a cut run saved, and makes it again only when none is saved

## Context and Problem Statement

A run is cut when a deploy sends its container SIGTERM or the container dies. Since #249 a run
saves its issue (`digests`) and its inputs (`digest_inputs`) before it changes any article's
state, so a run cut anywhere after `update_states` leaves a saved issue whose articles are already
accepted. It has not yet written its `ok` row to `digest_runs`. The Worker's hourly catch-up
(`planTick`, [ADR-0054](0054-the-worker-decides-the-tick-and-a-failed-read-never-starts-a-catch-up.md))
reads that missing row as a run that never finished and runs the same date and period again. That
run sees only what arrived later, since the cut run's articles are no longer pending. Its save
then replaces the stored issue and the published page, and the cut issue's articles are in no
issue at all.

A hosted run can be lost the same way without waiting for the catch-up. When its container dies
with no stop report, the registry's queue ends the row as `lost` once its lease runs out and queues
a new row of the same issue (`expireLeases` in `run_queue.js`). That row keeps the lost row's
origin. A tick's or an operator's retry would then be a full run, which replaces the saved issue
and writes `ok`, so the catch-up never comes.

On 2026-12-12 the owner decided:

* only the automatic catch-up finishes a cut issue. It passes a flag the run reads. A manual
  `cyris run`, `POST /run` and every other run make the issue again, as the CLI says they do;
* the finishing run sends the Discord message, and on hosted keeps the issue mail, again. A
  duplicate after a cut that already notified is accepted, a missing notification is not;
* the saved issue knows only the URLs it accepted, so only those are marked accepted. Every other
  input keeps its state, and a pending one stays pending;
* a local install's `--if-due` tick already skips a slot whose issue is stored, and stays as it
  is;
* a run the hosted queue retries in place of a lost one carries the same flag, whatever its
  origin. When its issue is saved it finishes the issue, and when none is saved it is a full run. A
  first attempt of a tick, operator or onboarding run stays a full run.

The app Worker has no automatic retry of a run that died. Its run container is built with no
`startRetry` and no `onStop` (`workers/app/src/index.js:147-150`), and without them a start is one
`start()` with no retry (`workers/app/src/container.js:25-28`). A run that dies there is started
again only by the tick's catch-up.

## Decision Drivers

* The owner's points.
* A cut can land after any step past the save. The publish, the notification and the `ok` row may
  each have happened or not.
* The catch-up must make no LLM call for an issue that already exists.
* A run that is not a catch-up must behave as it did, reruns included.

## Considered Options

* A catch-up whose issue is saved finishes it from what was saved
* The catch-up reads the stored issue in the Worker and starts no run when one exists
* A catch-up merges the cut issue's articles into the issue it makes again

## Decision Outcome

Chosen option: "a catch-up whose issue is saved finishes it from what was saved", because it is
the only one that runs the steps the cut may have skipped without making the issue again.

The Worker's catch-up sets `CYRIS_RUN_CATCH_UP`: the app Worker's tick when `planTick` names a
period, and the hosted registry's queue for a run of origin `catch-up` or a row whose `retry_of`
names the lost row it replaces (`startsAsCatchUp` in `run_queue.js`). `docker/entrypoint.sh`
turns it into `cyris run --catch-up`, and the run takes it as `RunOptions.catch_up`. Before
anything else writes, such a run loads its `(date, period)` issue. When the issue is saved, the
run marks the issue's listed URLs accepted and publishes the issue, with its raw page rebuilt from
`digest_inputs` as a republish does. It then notifies and records `ok`
(`run_digest._finish_saved_issue`). When no issue is saved it is a full run. A failed read of the
stored issue fails the run instead of making the issue again, so the next catch-up tick retries
it.

### Consequences

* Good, because every article the cut run selected stays in a saved and published issue.
* Good, because a catch-up of a saved issue costs no model call.
* Neutral, because the finishing run skips the republish of other missing issues and the vote
  sync. The next run does both, and on Cloudflare the entrypoint's `cyris promote-sync` still
  follows the run.
* Bad, because a reader whose cut run had already notified them is notified twice.
* Bad, because an input the cut run would have rejected stays pending, and a later run may list
  it.
* Neutral, because the registry's `runs` table gains a nullable `retry_of` column, added in place
  on a registry created before it as its other added columns are.

### Confirmation

`tests/test_catch_up_after_cut.py` cuts a run after `update_states` and after the publish, runs
the catch-up, and asserts that each article the first run listed is in the saved issue and the
published page, and that no LLM call was made. The Worker suites assert that only a catch-up's
start, and a lost run's retry's, carries `CYRIS_RUN_CATCH_UP`, and that the first start of the same
run does not.

## Pros and Cons of the Options

### The catch-up reads the stored issue in the Worker and starts no run

* Good, because no container wakes for an issue that exists.
* Bad, because the states, the publish and the notification the cut skipped never happen, and the
  hour stays without an `ok` row.

### A catch-up merges the cut issue's articles into the issue it makes again

* Bad, because it pays for model calls to remake an issue that exists.
* Bad, because the merge has to reconcile two runs' sections, topics and stories.
