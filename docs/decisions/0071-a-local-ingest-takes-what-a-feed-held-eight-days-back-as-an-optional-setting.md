---
status: accepted
date: 2026-12-07
decision-makers: "musingfox"
---

# A local ingest takes what a feed still holds eight days back, as an optional grade-D setting

## Context and Problem Statement

`cyris ingest` stored an article only when its publish time fell inside `digest_window_hours`
(24 by default). The rss Worker's buffer keeps 8 days (`RETENTION_DAYS`,
`workers/rss/src/buffer.js`). A local machine that was off for more than a day therefore lost, for
good, every article its feed still held but dated older than 24 hours: the next ingest dropped them
at the gate, and no later ingest could take them back. Nothing recorded the difference, and no test
pinned the bound.

## Decision Outcome

`general.ingest_window_days` bounds the local ingest, 8 by default, 1 to 30.

* **It is grade D and optional.** A reader tunes how far back a feed is taken, as they tune
  `digest_window_hours`, so it lives in the settings store and on the Pipeline tab. A deployment's
  D1 or SQLite file has no row for it yet, and a required key would stop every run until `/settings`
  saved one ([ADR-0018](0018-reasoning-effort-is-an-optional-grade-d-key.md)); an absent row runs on
  the field's own default, 8. A hosted tenant's page shows it locked, because a tenant's feeds are
  polled by the hosted Worker, which keeps its own 8 days, not by `ingest`.
* **The default is the Worker's 8 days**, so both ingestion paths take the same articles.
* **The digest window is unchanged.** A run still reads `first_seen_at` inside
  `digest_window_hours`.

### Why a longer window does not store an article twice

The store keys an article by URL, with `INSERT OR IGNORE` across the whole table, and nothing in a
local install prunes it. Taking an article again, however far back its date, saves nothing and
changes no row, so a state or a human vote already on it stays. `tests/test_ingest.py` holds this:
the second ingest of a three-day-old article saves 0 and skips 1.

### Consequences

* Good, because a machine off for days takes up what its feeds still hold when it starts.
* Bad, because the first ingest after a long gap stores up to 8 days of articles at once, all with
  that hour's `first_seen_at`. The next digest reads them as new and keeps its newest
  `max_articles_per_digest`, as the Worker's buffer already does after its own first poll.
