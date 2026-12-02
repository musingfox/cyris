"""Use case: judge this run's candidates against what the reader has voted on.

This runs over *every* candidate, not just the scored ones. The scorer skips news
and follow lanes (`scoring.select_scorable`), and the class that provoked the first
downvote — a newswire's lottery draw reports — is news-tagged, so a score adjustment would
never have reached it. Vote similarity therefore has to be its own pass.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from cyris.domain.models import ArticleState, StoredArticle
from cyris.domain.similarity import SimilarityVerdict, commonest_length, judge, nearest_k
from cyris.service_layer.ports import (
    ArticleRepository,
    Embedder,
    EmbeddingRejectedError,
    TopicRepository,
)

logger = logging.getLogger(__name__)

# URLs per topic lookup: a page of the store's URL batch, so each costs one D1 query.
_TOPIC_PAGE = 90

# Left-out vectors named by URL in the warning and the run summary; the counts cover the rest.
# grade A: enough to find the titles that drew a malformed answer, few enough for one log line.
_NAMED_MISMATCHES = 5


@dataclass
class VoteSimilarityReport:
    verdicts: dict[str, SimilarityVerdict] = field(default_factory=dict)
    suppressed_urls: list[str] = field(default_factory=list)
    upvote_seeds: int = 0
    downvote_seeds: int = 0
    skipped_reason: str = ""
    # url -> title vector for each candidate judged, so a later pass this run
    # (topic tracking) need not embed the same titles again.
    candidate_vectors: dict[str, list[float]] = field(default_factory=dict)
    # The same for the vote seeds and their stored titles, so a later pass can name
    # a candidate's neighbours without embedding the votes again.
    up_seed_vectors: dict[str, list[float]] = field(default_factory=dict)
    down_seed_vectors: dict[str, list[float]] = field(default_factory=dict)
    seed_titles: dict[str, str] = field(default_factory=dict)
    # Why the seeds were not counted one per topic, when the topic store could not
    # name them: each voted URL was then its own seed, as before topics.
    topic_dedup_skipped: str = ""
    # Set when the embedding API refused the request with a 4xx no retry fixes (a bad
    # key): the run warns the reader's channels. Any other failure only sets
    # `skipped_reason`.
    rejection: EmbeddingRejectedError | None = None
    # Seeds and candidates left out because the embedder answered them at another length
    # than most of this run's vectors: `cosine` cannot compare two lengths. One embedder
    # and one model answer every vector, so any such length is a malformed answer, and
    # these say which titles drew it, the first `_NAMED_MISMATCHES` by URL with the
    # length each had.
    mismatched_seeds: int = 0
    mismatched_candidates: int = 0
    mismatched_lengths: list[int] = field(default_factory=list)
    mismatched_urls: dict[str, int] = field(default_factory=dict)

    def nearest_titles(self, url: str, k: int) -> tuple[list[str], list[str]]:
        """Titles of the `k` upvotes and `k` downvotes closest to a judged candidate."""
        vector = self.candidate_vectors[url]
        return (
            [self.seed_titles[u] for u in nearest_k(vector, self.up_seed_vectors, k)],
            [self.seed_titles[u] for u in nearest_k(vector, self.down_seed_vectors, k)],
        )

    @property
    def ran(self) -> bool:
        return not self.skipped_reason


def _voted(
    store: ArticleRepository,
    state: ArticleState,
    limit: int,
    topics: TopicRepository | None = None,
) -> list[StoredArticle]:
    """The most recently human-stamped articles in a state, one per topic.

    `triaged_at` is what separates a reader's decision from the pipeline's own
    verdict, and the pipeline is demonstrably wrong on exactly the class the first
    vote was about: 48 of the 50 lottery rows it had seen were marked accepted.
    Seeding from unstamped rows would teach the filter the mistake it exists to fix.

    The whole state has to be pulled before filtering — `list_articles` orders by
    first_seen_at, so a recency-limited page of 3,000+ pipeline verdicts would
    contain no human votes at all. Same approach as `collect_triage_feedback`.

    One vote on a topic stamps every member, so a 15-article topic would take 15
    seeds for one judgment; its newest-stamped member stands for it. A row no topic
    holds is its own seed. Topics are looked up a page at a time, newest first,
    until `limit` seeds are found.
    """
    return _seeds(_stamped(store, state), limit, topics)


def _stamped(store: ArticleRepository, state: ArticleState) -> list[StoredArticle]:
    """Every human-stamped article in a state, newest stamp first."""
    rows = [a for a in store.list_articles(state=state, limit=100_000) if a.triaged_at]
    rows.sort(key=lambda a: a.triaged_at, reverse=True)
    return rows


def _seeds(
    rows: list[StoredArticle], limit: int, topics: TopicRepository | None
) -> list[StoredArticle]:
    """The first `limit` of `rows`, one per topic (`_voted`)."""
    if topics is None:
        return rows[:limit]
    seeds: list[StoredArticle] = []
    taken: set[str] = set()
    for i in range(0, len(rows), _TOPIC_PAGE):
        page = rows[i : i + _TOPIC_PAGE]
        topic_of = topics.topics_of_urls([a.url for a in page])
        for article in page:
            key = topic_of.get(article.url, article.url)
            if key in taken:
                continue
            taken.add(key)
            seeds.append(article)
            if len(seeds) == limit:
                return seeds
    return seeds


async def judge_by_votes(
    store: ArticleRepository,
    embedder: Embedder,
    candidates: list[StoredArticle],
    *,
    max_seeds: int,
    topics: TopicRepository | None = None,
) -> VoteSimilarityReport:
    """Compare candidates against upvoted and downvoted articles.

    Degrades to an empty report rather than raising: a digest must still go out
    if the embedding API is down. A seed or candidate embedded to another length
    than most of the run's vectors is left out, counted and named on the report.
    """
    if not candidates:
        return VoteSimilarityReport(skipped_reason="no candidates")

    up_rows = _stamped(store, ArticleState.ACCEPTED)
    down_rows = _stamped(store, ArticleState.REJECTED)
    dedup_skipped = ""
    try:
        up = _seeds(up_rows, max_seeds, topics)
        down = _seeds(down_rows, max_seeds, topics)
    except Exception as e:
        if topics is None:
            raise
        # Counting a topic once only evens out the seeds: losing it costs their balance,
        # not the pass.
        logger.warning("Topic store unreadable, every voted URL is its own seed: %s", e)
        dedup_skipped = f"topic store failed: {type(e).__name__}: {e}"
        up = _seeds(up_rows, max_seeds, None)
        down = _seeds(down_rows, max_seeds, None)
    if not down and not up:
        return VoteSimilarityReport(
            skipped_reason="no human-voted articles yet", topic_dedup_skipped=dedup_skipped
        )

    # An article the reader already ruled on is not a candidate for the same ruling:
    # it would match its own seed at cosine 1.0 and report a decision that was
    # already made, drowning out the generalisation that is the point here. Every
    # voted URL, not only the seeds: a topic's other members were ruled on too.
    voted_urls = {a.url for a in up_rows + down_rows}
    candidates = [a for a in candidates if a.url not in voted_urls]
    if not candidates:
        return VoteSimilarityReport(
            skipped_reason="every candidate was already voted on",
            topic_dedup_skipped=dedup_skipped,
        )

    try:
        seed_vectors = await embedder.embed([a.title for a in up + down])
        candidate_vectors = await embedder.embed([a.title for a in candidates])
        # Each vector is paired back to its article by position below.
        if len(seed_vectors) != len(up + down) or len(candidate_vectors) != len(candidates):
            raise ValueError("the embedder answered a different number of vectors than texts")
    except Exception as e:
        logger.warning("Vote similarity unavailable, digest continues unfiltered: %s", e)
        return VoteSimilarityReport(
            skipped_reason=f"embedding failed: {e}",
            topic_dedup_skipped=dedup_skipped,
            rejection=e if isinstance(e, EmbeddingRejectedError) else None,
        )

    # Paired before the empty vectors drop out, so each URL stays with its own vector.
    up_seeds = {a.url: v for a, v in zip(up, seed_vectors[: len(up)], strict=True) if v}
    down_seeds = {a.url: v for a, v in zip(down, seed_vectors[len(up) :], strict=True) if v}
    by_url = {a.url: v for a, v in zip(candidates, candidate_vectors, strict=True) if v}

    # No vector is stored: one embedder answered all of these, this run, so they should
    # share one length. One that does not cannot be compared with the rest, and is left
    # out and counted rather than failing the run (hosted trial, 2026-12-02). The adapters
    # refuse a batch whose rows disagree, so what reaches here differs between batches or
    # between the two calls. The length is the one most vectors share, seeds and candidates
    # together, so a small window whose odd vector comes first does not set it; a tie goes
    # to the candidates.
    length = commonest_length([*by_url.values(), *up_seeds.values(), *down_seeds.values()])
    odd = {
        url: len(v)
        for url, v in [*up_seeds.items(), *down_seeds.items(), *by_url.items()]
        if len(v) != length
    }
    mismatched_seeds = sum(url in up_seeds or url in down_seeds for url in odd)
    mismatched_candidates = sum(url in by_url for url in odd)
    other_lengths = sorted(set(odd.values()))
    named = dict(list(odd.items())[:_NAMED_MISMATCHES])
    if odd:
        by_url = {url: v for url, v in by_url.items() if url not in odd}
        up_seeds = {url: v for url, v in up_seeds.items() if url not in odd}
        down_seeds = {url: v for url, v in down_seeds.items() if url not in odd}
        logger.warning(
            "Vote similarity left out %d seed(s) and %d candidate(s) not of length %d, "
            "which most vectors share: %s%s",
            mismatched_seeds,
            mismatched_candidates,
            length,
            ", ".join(f"{url} ({n})" for url, n in named.items()),
            ", ..." if len(odd) > len(named) else "",
        )
        if not up_seeds and not down_seeds:
            return VoteSimilarityReport(
                skipped_reason="no seed embedded to the length most vectors share",
                topic_dedup_skipped=dedup_skipped,
                mismatched_seeds=mismatched_seeds,
                mismatched_candidates=mismatched_candidates,
                mismatched_lengths=other_lengths,
                mismatched_urls=named,
            )
    up_vectors = list(up_seeds.values())
    down_vectors = list(down_seeds.values())

    verdicts = judge(
        by_url,
        up_vectors,
        down_vectors,
        upvoted_urls=list(up_seeds),
        downvoted_urls=list(down_seeds),
    )
    suppressed = [v.url for v in verdicts if v.suppressed]
    logger.info(
        "Vote similarity: %d candidate(s) judged against %d up / %d down seed(s), %d suppressed",
        len(by_url),
        len(up_vectors),
        len(down_vectors),
        len(suppressed),
    )
    return VoteSimilarityReport(
        verdicts={v.url: v for v in verdicts},
        suppressed_urls=suppressed,
        upvote_seeds=len(up_vectors),
        downvote_seeds=len(down_vectors),
        candidate_vectors=by_url,
        up_seed_vectors=up_seeds,
        down_seed_vectors=down_seeds,
        seed_titles={a.url: a.title for a in up + down if a.url in up_seeds or a.url in down_seeds},
        topic_dedup_skipped=dedup_skipped,
        mismatched_seeds=mismatched_seeds,
        mismatched_candidates=mismatched_candidates,
        mismatched_lengths=other_lengths,
        mismatched_urls=named,
    )
