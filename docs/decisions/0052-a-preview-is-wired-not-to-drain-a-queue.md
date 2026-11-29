---
status: accepted
date: 2026-11-29
decision-makers: ""
---

# A preview is wired not to drain a queue, at the composition root

## Context and Problem Statement

Email arrives through a queue, not a buffer: `cyris` pulls with `GET /newsletters`, matches each
message to a source, and then `POST /ack` deletes what it processed. The vote sync,
`sync_promotions`, drains the vote queue. Both consume rather than read.

`--dry-run` makes a preview. Until 2026-09-06 a preview got neither a newsletter source that
does not ack nor a build without `sync_promotions`, so a preview against production deleted the
issues it had just declined to store, and stamped vote verdicts on their way to draining the vote
queue.

Where is a preview kept from consuming what a later run needs?

## Decision Drivers

* A preview must not drain a queue.
* Skipping the writes downstream does not undo an upstream delete.

## Considered Options

* Decide `--dry-run` in `bootstrap.build_deps`, and wire a preview with sources that do not take
* Decide `--dry-run` inside `run_digest`, by skipping its writes downstream

## Decision Outcome

Chosen option: "decide `--dry-run` in `bootstrap.build_deps`", because a source that takes has to
be wired differently, and that is a choice only the composition root makes.

* A preview gets a newsletter source constructed with `ack=False`, and no `sync_promotions` at
  all.
* The silent dry run of `run_digest` keeps the same rule for the stores: `cyris regenerate
  --output` previews a stored period through the file only, and a rerun that publishes is the only
  form that writes a digest.
* A rerun is the one case `run_digest` enforces itself: it never pulls the vote queue, whatever it
  was built with, because it replays a period that already ran and must not consume clicks meant
  for the next one.

### Consequences

* Good, because a preview against production leaves the email queue and the vote queue as it
  found them.
* Neutral, because a rerun is the one case `run_digest` enforces itself, so the rule is kept in
  `bootstrap.build_deps` for a preview and in `run_digest` for a rerun.

## Pros and Cons of the Options

### Decide `--dry-run` in `bootstrap.build_deps`

* Good, because a preview is never handed a source that takes, so there is no upstream delete
  left to undo.

### Decide `--dry-run` inside `run_digest`

* Bad, because the delete happens upstream, and skipping the writes downstream does not undo
  it.

## More Information

Extracted on 2026-11-29 from `docs/architecture.md` at commit `c1279186`: lines 405–416 (§3.1,
*A preview must not drain a queue*), with the email queue's pull and ack from lines 342–346 (§3.1,
*Email — a queue, drained with an ack*).

The same section has a preview resolve each message as a run does and write and ack nothing
(lines 362–363), and a hosted tenant's preview leave its queue alone (lines 392–393).
