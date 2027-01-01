"""A hosted tenant's votes: the queue its Durable Object holds, drained at the start of a run.

A reader's vote on a hosted page reaches the tenant's `hosted_votes` table through the hosted
Worker (`workers/app/src/hosted_vote.js`), which takes the tenant from the reader's session and
refuses a URL the tenant's `stored_articles` lacks. The hosted wizard's votes step, which queued
votes on cards its RSS buffer held and no run had stored yet, is gone (ADR-0097), but such a vote
queued before then may still wait. The Worker only queues the vote. This module is the other half
and the one writer of what a vote means: it stores a voted card from the buffer as the run's RSS
read maps it, as a self-hosted wizard stores one, then hands the queue to
`apply_promotions`, the rule `promote-sync` writes the self-hosted queue with, so the stamp on
`triaged_at`, the topic vote and their one-click window are written by one piece of code, and a
hosted run's similarity reads a hosted vote exactly as a self-hosted run reads a synced one.
docs/decisions/0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md and
docs/decisions/0065-an-onboarding-vote-is-queued-on-a-buffered-article.md and
docs/decisions/0097-the-hosted-wizard-drops-its-votes-step-and-offers-the-ai-tool-first.md
"""

from __future__ import annotations

from datetime import UTC, datetime

from cyris.adapters.fetch.rss_worker_source import articles_from_rows
from cyris.adapters.promotions import PromotedArticle, SyncResult, apply_promotions
from cyris.adapters.store.d1 import MAX_BOUND_PARAMS, D1Queryable
from cyris.domain.models import SourceConfig
from cyris.service_layer.ports import ArticleRepository, TopicRepository

_PENDING = "SELECT id, url, vote, ts FROM hosted_votes ORDER BY id"
# Rows are taken in `id` order with no limit, so `id <= max` is exactly the rows read: a vote
# queued while the run applies the others keeps its row for the next run.
_ACK = "DELETE FROM hosted_votes WHERE id <= ?"
# The buffer's rows of the voted URLs no run has stored, in `TenantRssSource`'s columns.
_BUFFERED = (
    "SELECT url, guid, title, content, author, published_at, source_name, image_url "
    "FROM articles WHERE url IN ({})"
)


def _store_buffered(
    db: D1Queryable,
    store: ArticleRepository,
    urls: list[str],
    sources: dict[str, SourceConfig],
) -> None:
    """Store each of `urls` no run has stored that the tenant's RSS buffer holds, mapped with its
    source's lane and tags as `TenantRssSource` maps a row, one of a removed feed included, so the
    write rule finds it: an onboarding card (ADR-0065). The buffer is read only when a voted URL is
    not stored, and in chunks of `MAX_BOUND_PARAMS` URLs, the most a Durable Object binds in one
    statement, so no queue is too long to sync."""
    held = {article.url for article in store.get_by_urls(urls)}
    unstored = [url for url in dict.fromkeys(urls) if url not in held]
    rows = []
    for start in range(0, len(unstored), MAX_BOUND_PARAMS):
        chunk = unstored[start : start + MAX_BOUND_PARAMS]
        rows += db.query(_BUFFERED.format(", ".join("?" * len(chunk))), chunk).rows
    articles = articles_from_rows(rows, sources)
    if articles:
        store.save(articles, datetime.now(UTC))


def sync_hosted_votes(
    db: D1Queryable,
    store: ArticleRepository,
    topics: TopicRepository | None = None,
    sources: dict[str, SourceConfig] | None = None,
) -> SyncResult:
    """Apply the votes queued in the tenant's database, then delete exactly those rows.

    A voted card only the buffer holds is stored first (`_store_buffered`), with `sources`, the
    run's, for its lane and tags. The delete follows the write, as `sync_promotions`' ACK does, so
    a failure leaves the votes queued for the next run.
    """
    rows = db.query(_PENDING).rows
    if not rows:
        return SyncResult(0)
    promotions = [PromotedArticle(url=row["url"], vote=row["vote"], ts=row["ts"]) for row in rows]
    _store_buffered(db, store, [promotion.url for promotion in promotions], sources or {})
    result = apply_promotions(promotions, store, topics)
    db.query(_ACK, [rows[-1]["id"]])
    return result
