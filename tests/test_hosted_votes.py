"""A hosted tenant's queued votes, applied at the start of its run (ADR-0039)."""

from datetime import UTC, datetime

import pytest
from fakes import BoundParamsLimitedD1, SqliteD1

from cyris.adapters.hosted_votes import sync_hosted_votes
from cyris.adapters.store.d1 import MAX_BOUND_PARAMS
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.tenant_gateway import apply_hosted_schema
from cyris.adapters.store.topics import D1TopicStore
from cyris.domain.models import Article, ArticleState, Lane, SourceConfig, TopicRecord

pytestmark = pytest.mark.integration

URLS = [f"https://news.example/{i}" for i in range(4)]
QUEUE = "INSERT INTO hosted_votes (url, vote, ts) VALUES (?, ?, ?)"


@pytest.fixture
def tenant():
    """A tenant's database with four stored articles, three of them one topic."""
    db = SqliteD1()
    apply_hosted_schema(db)
    articles = D1ArticleStore(db)
    articles.save(
        [
            Article(
                id=i,
                title=f"Article {i}",
                url=url,
                content="text",
                published_at=datetime(2026, 11, 20, tzinfo=UTC),
                source_name="Source",
                source_lane=Lane.READ,
            )
            for i, url in enumerate(URLS)
        ]
    )
    topics = D1TopicStore(db)
    topics.save_topics(
        "2026-11-20",
        "morning",
        [TopicRecord(id="sand", name="Sand", urls=URLS[:3])],
        datetime(2026, 11, 20, tzinfo=UTC),
    )
    return db, articles, topics


def _stamped(db) -> dict[str, tuple[str, bool]]:
    rows = db.query("SELECT url, state, triaged_at FROM stored_articles").rows
    return {r["url"]: (r["state"], r["triaged_at"] is not None) for r in rows}


def test_a_queued_vote_stamps_its_article_as_a_human_decision_and_leaves_the_queue(tenant):
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[3], "down", "2026-11-20T09:00:00+00:00"])

    result = sync_hosted_votes(db, articles, topics)

    assert result.votes == 1
    assert _stamped(db)[URLS[3]] == (str(ArticleState.REJECTED), True)
    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0


def test_only_a_voted_article_is_stamped(tenant):
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[3], "up", "2026-11-20T09:00:00+00:00"])

    sync_hosted_votes(db, articles, topics)

    assert [url for url, (_, stamped) in _stamped(db).items() if stamped] == [URLS[3]]


def test_no_queued_vote_stamps_nothing(tenant):
    db, articles, topics = tenant

    result = sync_hosted_votes(db, articles, topics)

    assert result.votes == 0
    assert not any(stamped for _, stamped in _stamped(db).values())
    assert topics.topic_votes() == []


def test_a_topic_click_is_one_topic_vote_through_the_one_write_rule(tenant):
    """The same `apply_promotions` as `promote-sync`: three posts of one click are one vote."""
    db, articles, topics = tenant
    for i, url in enumerate(URLS[:3]):
        db.query(QUEUE, [url, "up", f"2026-11-20T09:00:00.00{i}+00:00"])

    sync_hosted_votes(db, articles, topics)

    assert [(v.topic_id, v.direction) for v in topics.topic_votes()] == [("sand", 1)]
    assert all(stamped for url, (_, stamped) in _stamped(db).items() if url in URLS[:3])


def test_a_reader_who_changes_their_mind_ends_on_the_later_vote(tenant):
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[3], "up", "2026-11-20T09:00:00+00:00"])
    db.query(QUEUE, [URLS[3], "down", "2026-11-20T09:05:00+00:00"])

    sync_hosted_votes(db, articles, topics)

    assert _stamped(db)[URLS[3]] == (str(ArticleState.REJECTED), True)


def test_a_vote_queued_while_the_run_applies_the_others_stays_queued(tenant):
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[3], "up", "2026-11-20T09:00:00+00:00"])
    record = articles.record_verdicts

    def record_then_a_late_vote(**kwargs):
        found = record(**kwargs)
        db.query(QUEUE, [URLS[0], "up", "2026-11-20T09:00:01+00:00"])
        return found

    articles.record_verdicts = record_then_a_late_vote

    sync_hosted_votes(db, articles, topics)

    assert [r["url"] for r in db.query("SELECT url FROM hosted_votes").rows] == [URLS[0]]


def test_a_failed_write_leaves_every_vote_queued_for_the_next_run(tenant):
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[3], "up", "2026-11-20T09:00:00+00:00"])

    def fails(**_kwargs):
        raise RuntimeError("gateway down")

    articles.record_verdicts = fails

    with pytest.raises(RuntimeError, match="gateway down"):
        sync_hosted_votes(db, articles, topics)

    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 1
    assert not any(stamped for _, stamped in _stamped(db).values())


def test_every_vote_read_leaves_the_queue_not_only_the_first(tenant):
    db, articles, topics = tenant
    for i, vote in enumerate(("up", "down", "up")):
        db.query(QUEUE, [URLS[i], vote, f"2026-11-20T09:00:0{i}+00:00"])

    sync_hosted_votes(db, articles, topics)

    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0


# An onboarding card: an article the tenant's RSS buffer holds and no run has stored yet
# (ADR-0065), in a feed whose source names its lane and tags.
CARD = "https://feed.example/older"
BUFFER = (
    "INSERT INTO articles (url, guid, title, content, author, published_at, source_name, "
    "fetched_at, image_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
FEED = SourceConfig(name="Feed", url="https://feed.example/rss", lane=Lane.FOLLOW, tags=["science"])


def _buffered(db, url: str = CARD) -> None:
    db.query(
        BUFFER,
        [
            url,
            "g-older",
            "An &amp; older piece",
            "<p>Body</p>",
            "Ana",
            "2026-11-18T08:00:00.000Z",
            "Feed",
            "2026-11-20T08:00:00.000Z",
            None,
        ],
    )


def test_a_vote_on_an_article_only_the_buffer_holds_stores_it_as_a_run_reads_it_then_stamps_it(
    tenant,
):
    """The onboarding votes step queues a vote on a card the run has not stored; the run stores
    the article from the tenant's buffer, mapped as its RSS read maps it, then applies the vote by
    the one write rule, so the reader's press is still what stamps `triaged_at`."""
    db, articles, topics = tenant
    _buffered(db)
    db.query(QUEUE, [CARD, "up", "2026-11-20T09:00:00+00:00"])

    result = sync_hosted_votes(db, articles, topics, {"Feed": FEED})

    assert result.votes == 1
    [stored] = articles.get_by_urls([CARD])
    assert (stored.title, stored.source_lane, stored.source_tags) == (
        "An & older piece",
        Lane.FOLLOW,
        ["science"],
    )
    assert _stamped(db)[CARD] == (str(ArticleState.ACCEPTED), True)
    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0


def test_a_buffered_article_already_stored_is_not_stored_again(tenant):
    db, articles, topics = tenant
    _buffered(db, URLS[0])
    db.query(QUEUE, [URLS[0], "down", "2026-11-20T09:00:00+00:00"])

    sync_hosted_votes(db, articles, topics, {"Feed": FEED})

    [stored] = articles.get_by_urls([URLS[0]])
    assert (stored.title, stored.source_name) == ("Article 0", "Source")
    assert _stamped(db)[URLS[0]] == (str(ArticleState.REJECTED), True)


def test_a_vote_on_an_article_neither_stored_nor_buffered_stores_nothing_and_leaves_the_queue(
    tenant,
):
    db, articles, topics = tenant
    db.query(QUEUE, ["https://feed.example/gone", "up", "2026-11-20T09:00:00+00:00"])

    result = sync_hosted_votes(db, articles, topics, {"Feed": FEED})

    assert result.votes == 1
    assert articles.get_by_urls(["https://feed.example/gone"]) == []
    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0


def test_a_stored_vote_reads_no_buffer(tenant):
    """A page's vote, on an article a run stored, never reaches into the buffer."""
    db, articles, topics = tenant
    db.query(QUEUE, [URLS[1], "up", "2026-11-20T09:00:00+00:00"])
    db.query("DROP TABLE articles")

    sync_hosted_votes(db, articles, topics, {"Feed": FEED})

    assert _stamped(db)[URLS[1]] == (str(ArticleState.ACCEPTED), True)


def test_more_voted_cards_than_one_statement_may_bind_are_stored_in_chunks() -> None:
    """A Durable Object binds at most `MAX_BOUND_PARAMS` values a statement: the buffer is read in
    chunks, so a long queue never stops the sync, which would leave every vote queued for good."""
    db = BoundParamsLimitedD1()
    apply_hosted_schema(db)
    articles = D1ArticleStore(db)
    urls = [f"https://feed.example/card-{i}" for i in range(MAX_BOUND_PARAMS * 2 + 5)]
    for url in urls:
        _buffered(db, url)
        db.query(QUEUE, [url, "up", "2026-11-20T09:00:00+00:00"])

    result = sync_hosted_votes(db, articles, None, {"Feed": FEED})

    assert result.votes == len(urls)
    assert len(articles.get_by_urls(urls)) == len(urls)
    assert db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0
