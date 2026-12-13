---
status: accepted
date: 2026-12-13
decision-makers: "the owner"
---

# Blind-label draws are kept whole as a golden eval set

## Context and Problem Statement

`cyris labels draw --replace` deleted every earlier draw
(`DELETE FROM blind_labels WHERE drawn_at <> ?`), and a sample stored only the URL, so an article
later pruned from `stored_articles` lost its title and content. Two earlier draws are already gone.
The blind labels are becoming the fixed evaluation set for the filter and the preference methods,
which a set that is deleted and shrinks cannot be.

On 2026-12-13 the owner decided:

* every draw stays in D1 `blind_labels`, append-only; `/labels` keeps showing only the latest;
* each sampled article's title, source name and content are frozen into `blind_labels` at draw time;
* labels keep writing votes as before (no change to `/labels`' POST or `record_votes`);
* evaluation leaves every URL of every draw out of the vote seeds;
* which draws tune a method and which are held out is each experiment script's business, with no
  column for it here;
* the metrics command is the existing `cyris labels report`, extended to every draw. A new method
  (Clef integration and the like) stays out of the repo.

## Decision Drivers

* A fixed set only measures anything if later draws cannot change or lose earlier ones.
* An article the pipeline prunes must not take the reader's label with it.
* A label is a vote (ADR-0006's measurements, `promotions.py`): it already seeds vote similarity, so
  an evaluation that seeds from votes must not seed from the items it scores.

## Considered Options

* Keep every draw, freeze the text, leave labels as votes, exclude every drawn URL from the seeds
* Keep deleting on `--replace`, and export the old draw first
* Keep the rows but not the text, and rely on `stored_articles` retention

## Decision Outcome

Chosen: "keep every draw, freeze the text, leave labels as votes, exclude every drawn URL from the
seeds", because it is what the owner asked for and it is the only option whose set cannot shrink.

* **Append-only.** `D1BlindLabels.add_draw` is one INSERT and deletes nothing. Its guard stays: a new
  `drawn_at` must be later than the latest. `--replace` survives with a smaller meaning, *draw again
  while the latest draw still has open items*; once the latest draw is finished, the next draw needs
  no flag. The flag guards the reader's open work, not any data.
* **Frozen text.** `blind_labels` gains `title`, `source_name` and `content`, copied from
  `stored_articles` by the INSERT that adds the draw. `next_card()` and `labeled()` read them there,
  not by a join. Migrations 0004 to 0007 add the columns, one a step so a boot cut short is finished
  by the next, and backfill the rows whose article is still stored. A row whose article was already
  gone keeps a NULL title: `next_card()` skips it and the report leaves it out, saying how many per
  draw. The steps live in `migrations.json`, which hosted tenants run as well, so a tenant's
  `blind_labels` gains the columns too; nothing else in the hosted Worker changes.
* **No re-draw.** `pool()` leaves out every URL already in any draw, because a skip stamps nothing on
  the article and the item would come back.
* **Seeds per draw.** `human_votes(before)` returns the human votes stamped before that draw's
  `drawn_at`, outside every URL of every draw, so a later draw is scored with what the reader had
  judged by then and a label never seeds a score.
* **Report.** `cyris labels report` prints each draw, then the pool of them: the equal-weight mean of
  the per-draw values, a bootstrap within each draw (stratified, so the weights and the filter's
  kept count hold in every resample). It reports the filter's weighted precision and recall; the
  preference's AUC weighted by stratum share; the preference's weighted precision and recall keeping
  as many labeled rows as the filter kept in that draw (raw count; a row the embedder could not
  score ranks last); and the preference minus the filter in each, on the same resample. It writes
  nothing. The statistics are pure functions in `diagnostics/blind_labels.py`.

### Consequences

* Good, because the set only grows, and its text no longer depends on article retention.
* Good, because every draw is scored against the votes the reader had made by then.
* Bad, because `blind_labels` grows by about a hundred rows with their content per draw. At that rate
  it stays small beside `stored_articles`.
* Bad, because a draw made before this change that lost an article keeps no text for it; its labeled
  row is counted and left out of the report.
* Neutral, because an equal-weight pool counts a small draw as much as a large one.

### Confirmation

`tests/test_blind_label_store.py` (a second draw leaves the first, and a pruned article's text
survives; `pool()` leaves out a skipped URL; `human_votes` stops at the cutoff and leaves out every
draw's URLs), `tests/test_blind_labels_freeze_step.py` (the steps and their backfill),
`tests/test_blind_label_report.py` (the statistics on hand-computed inputs), `tests/test_cli_labels.py`
(the report over two draws), and `workers/app/test/tenant_migrations.test.js` (the pinned step list).
