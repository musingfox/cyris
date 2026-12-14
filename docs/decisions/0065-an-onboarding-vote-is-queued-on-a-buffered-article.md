---
status: superseded by [ADR-0097](0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md)
date: 2026-12-02
decision-makers: "the owner"
---

> **SUPERSEDED**: This ADR has been superseded by [ADR-0097: The hosted wizard drops its votes
> step, offers the reader's AI tool first, and its wait offers a
> tour](0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md) (2026-12-14).
> The hosted wizard has no votes step, the Worker no longer answers `/api/onboarding/cards` and
> `/api/onboarding/votes`, and `TenantDb.recordVote` no longer takes `buffered`. The run still
> stores a queued vote's article from the buffer, for a vote queued before then, until none can
> be left.

# A hosted reader's onboarding vote is queued on an article only the buffer holds, and the run stores it before applying it

## Context and Problem Statement

[ADR-0064](0064-a-hosted-readers-tenant-is-made-at-their-first-sign-in.md) puts the whole
onboarding wizard on the hosted Worker, its votes step included: the reader is dealt a few older
articles from the feeds they just picked, and votes on them before the first issue
([ADR-0020](0020-new-deployments-start-from-onboarding.md)). Those articles are in the tenant's
RSS buffer, `articles`, which the poll fills; no run has stored them in `stored_articles` yet.

[ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md) holds every hosted
vote to two rules. The Worker only queues a vote, in the tenant's `hosted_votes`, and the run is the
one writer of what it means: it applies the queue with the rule `promote-sync` writes, which stamps
`triaged_at`. And **the article must be the tenant's**: `TenantDb.recordVote` refuses a URL the
tenant's `stored_articles` lacks, with 404. An onboarding card is the tenant's, but not stored, so
the second rule refuses every card, and the run's write rule, which updates stored rows only, would
stamp nothing for one if it were queued.

A self-hosted wizard stores a voted card as fetched, then records the vote
(`_handle_post_onboarding_votes` in `entrypoints/triage_server.py`). The owner chose on 2026-12-02 to
keep ADR-0039's first rule and that only a human action stamps `triaged_at`, and to let the queue take
a card that the run stores before it applies the vote.

## Decision Drivers

* Only a human action stamps `triaged_at`, and the run is its one writer (ADR-0039).
* A card's URL is the one the first run reads from the same feed, so a vote lands on the row that
  issue would use, never on a second copy of the article.
* A page's vote keeps ADR-0039's rule: it is on an article a run stored.
* What a leaked vote token can write stays bounded.

## Considered Options

* The queue takes an onboarding card, and the run stores it from the buffer before applying it.
* The Worker stores the card in `stored_articles` itself when the vote is cast, then queues it.
* The Worker stamps the vote itself, as the self-hosted wizard's server does.

## Decision Outcome

Chosen option: "the queue takes an onboarding card, and the run stores it from the buffer", because
it keeps ADR-0039's split whole: the Worker writes only the queue row, and the run writes the article
and the stamp, by the code that maps a buffered row for a run and the one write rule.

* `TenantDb.recordVote(vote, {buffered: true})` takes a URL that the tenant's `stored_articles` or its
  buffer holds; only `POST /api/onboarding/votes` passes `buffered`, so a page's vote, through
  `POST /api/vote`, is held to `stored_articles` as before. A URL in neither is still 404, and the
  queue's 2000-row bound still holds.
* `sync_hosted_votes` (`src/cyris/adapters/hosted_votes.py`) first reads the buffer for each queued
  URL no run has stored, maps the rows as `TenantRssSource` maps them, with the run's own sources for
  their lane and tags (`articles_from_rows`), and saves them; then it applies the queue by
  `apply_promotions`, as before. A page's vote reads no buffer. A card pruned from the buffer before
  the run is acknowledged like any URL the store lacks. The buffer is read in chunks of the most
  values one statement binds (`MAX_BOUND_PARAMS`), so a long queue never stops the sync and leaves
  every vote queued.
* The deal and the votes answer only while the tenant has no issue, as the start of its first issue
  does, and one press sends at most as many votes as a deal has cards (twelve): after the first
  issue, the issues take the reader's votes, by `POST /api/vote`.
* The cards are dealt from the buffer by the self-hosted wizard's rule (`draw_cards` in
  `src/cyris/adapters/fetch/onboarding_cards.py`): each feed's oldest articles, its older half and at
  most three, alternating feeds, at most twelve. The deal polls the tenant's feeds first by the tick's
  own poll and its holds (ADR-0057), unless each was polled in the last ten minutes.

This supersedes, for the onboarding votes step alone, ADR-0039's rule that a vote's article must be
in the tenant's `stored_articles`. The rest of ADR-0039 stands.

### Consequences

* Good, because the reader's first issue is shaped by their own votes, as on a self-hosted
  deployment, and no code but the run's stamps `triaged_at`.
* Good, because a voted card is stored with the URL, lane and tags the first run would have stored it
  with, so it never reaches that issue a second time.
* Bad, because a card voted on and pruned from the buffer before the next run is lost; the buffer
  keeps eight days, and the wizard's first issue is the next run.
* Bad, because a reader's deal can fetch the tenant's feeds once every ten minutes, beside the tick's
  hourly poll.
* Neutral, because a leaked vote token still cannot queue a card: it reaches `POST /api/vote` alone,
  which never passes `buffered`.

### Confirmation

`tests/test_hosted_votes.py` holds the run's side: a card only the buffer holds is stored as the run's
read maps it, then stamped; a stored one is not stored again; one in neither is acknowledged; and a
page's vote reads no buffer. `workers/app/test/hosted_onboarding.test.js` (*the wizard's votes step*)
holds the Worker's: the deal's draw and its poll, the votes queued on cards and the ones gone, and a
page's vote still refused on a card. `tests/test_hosted_config.py` holds the deal's numbers to the
self-hosted wizard's.

## Pros and Cons of the Options

### The queue takes a card, and the run stores it

* Good, because the Worker writes only a queue row, and the run writes what the vote means.
* Bad, because the run reads the buffer for a vote, which it did not before.

### The Worker stores the card when the vote is cast

* Good, because the run's sync does not change.
* Bad, because the Worker would write `stored_articles` from a buffered row, a second mapping of a
  feed's entry beside the run's, which ADR-0039 keeps out of the Worker.

### The Worker stamps the vote itself

* Good, because the vote counts at once.
* Bad, because `triaged_at` would have two writers, which ADR-0039 decided against.

## More Information

* `docs/hosted-tenants.md`, *The reader's onboarding*, says what to check in a browser.
