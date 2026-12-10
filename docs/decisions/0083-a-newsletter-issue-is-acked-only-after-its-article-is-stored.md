---
status: accepted
date: 2026-12-10
decision-makers: ""
---

# A newsletter issue is acked only after its article is stored

## Context and Problem Statement

Email reaches a run through a queue: the self-hosted newsletter Worker's KV, or a hosted tenant's
own `newsletters` table (ADR-0034). A run pulls it, and an ack deletes what the run processed.
[ADR-0001](0001-rss-arrives-through-an-hourly-buffer.md) accepted that "the email path, a queue
with an ack, loses at most its current batch" when a run fails, and
`CloudflareNewsletterSource.fetch_articles` acked inside the pull, before `run_digest` called
`store.save`, on that basis.

On 2026-11-28 a run acked 5 issues, then `store.save` failed with D1 HTTP 429 and the run exited
1. The 5 issues had been deleted from the queue and stored nowhere, so no later run could read
them. The owner now wants a failed run to lose no mail.

When may a run ack the newsletter mail it pulled?

## Decision Drivers

* A run that fails before its articles are stored loses no mail; the next run reads it again.
* Mail that yields no article (a stopped source's, a system sender's, one that failed to parse,
  one kept past its hold) must still be acked, or it piles up in the queue.
* Mail a run holds for a later run keeps the hold it has today.
* `service_layer/` may call an optional `Deps` callable whose IO lives in `adapters/` and whose
  None changes nothing (CLAUDE.md, *Where IO goes*); it takes no new Protocol for this.

## Considered Options

* Ack after `store.save`, through an optional `Deps.ack_newsletters` that `run_digest` calls
* Ack inside the pull, as before
* Ack as the run ends, after its issue is published
* Ack article-less mail at pull time and only the rest after `store.save`

## Decision Outcome

Chosen option: "ack after `store.save`, through an optional `Deps.ack_newsletters`", because an
ack deletes, so the only safe moment is once nothing of the mail is left to store, and that
moment is in `run_digest`, which no source sees.

* `fetch_articles` acks nothing. It records the ids it processed and did not hold, and
  `ack_processed` acks those, once, on both the KV source and the hosted tenant source.
* `bootstrap.build_deps` wires `Deps.ack_newsletters` to that source's `ack_processed`, or None
  where no newsletter source is wired.
* `run_digest` calls it right after `store.save` returns, and on the `no_articles` path, where a
  pull of only article-less mail has nothing to store. A save that raises ends the run before the
  call, so nothing is acked. A failed ack is logged and the run goes on.
* Every processed id is acked in that one call, an article-less one included, so a failed save
  leaves the whole pull queued as it was.
* Held mail is unchanged: it is not acked, and a hosted tenant's is still stamped `held_at` at
  pull time, since a stamp deletes nothing. A preview's source still acks nothing
  ([ADR-0052](0052-a-preview-is-wired-not-to-drain-a-queue.md)).

This is not the promote loop's shape: `sync_promotions` pulls, applies and acks inside one callable
(`adapters/promotions.py`), because what it applies is its own write. Here the write is the store's,
which runs between the pull and the ack.

### Consequences

* Good, because a run that fails before or during its save, or crashes, deletes no mail; the next
  run reads the same issues again.
* Good, because a save that landed in part is safe to repeat: the store skips an issue it already
  holds as a duplicate (`newsletter_dedup`).
* Bad, because a run whose ack fails, or that dies between its save and its ack, leaves stored
  issues queued; the next run reads them again and stores nothing new from them.
* Bad, because while every save fails the queue keeps every issue. The KV queue has no cap; a
  hosted tenant's queue refuses new mail at `MAX_QUEUED` (200) once nothing in it is held, so a
  store that stays down that long would drop later mail there instead.
* Neutral, because a source that was made for an unknown sender (ADR-0050) during a run whose save
  then failed stays made, and the next run files that sender's re-read mail under it.

### Confirmation

`tests/test_newsletter_ack_after_save.py` runs `run_digest` over each source: a `store.save` that
raises sends no ack, a save that succeeds is followed by an ack of exactly the processed ids, held
mail excluded, and a pull of only article-less mail is acked.

## Pros and Cons of the Options

### Ack after `store.save`, through an optional `Deps.ack_newsletters`

* Good, because the ack follows the one write that makes the mail safe to delete.
* Good, because a run without a newsletter source wires None, which changes nothing.
* Bad, because the source keeps the ids of its last pull between `fetch_articles` and the ack.

### Ack inside the pull, as before

* Good, because the source alone owns its queue.
* Bad, because a failed save loses the batch, as it did on 2026-11-28.

### Ack as the run ends, after its issue is published

* Good, because a run that fails at any stage leaves the queue as it was.
* Bad, because the stages after the save, scoring, the digest and publishing, cannot lose stored
  mail, so a failure there would only make the next run re-read issues already stored, and a run
  that fails every day would never empty its queue.

### Ack article-less mail at pull time and only the rest after `store.save`

* Good, because mail with nothing to store leaves the queue even when the save fails.
* Bad, because one pull is acked in two requests at two moments, for mail that a re-read files
  the same way again.

## More Information

Amends [ADR-0001](0001-rss-arrives-through-an-hourly-buffer.md): its consequence that the email
path loses at most its current batch no longer holds; a failed run loses no mail on either path.
`docs/architecture.md` §3 describes the order. The retry of a D1 429 is a separate change.
