"""Tests for promotion sync from the Cloudflare Worker."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fakes import SqliteD1

from cyris.adapters.promotions import (
    PromotedArticle,
    apply_promotions,
    pull_promotions,
    sync_promotions,
    topic_votes,
    unrecorded,
)
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.topics import D1TopicStore
from cyris.domain.models import Article, ArticleState, Lane, TopicRecord, TopicVote
from cyris.domain.triage import RejectReason

pytestmark = pytest.mark.integration

WORKER_URL = "https://promote.test.workers.dev"
TOKEN = "test-token"


def _mock_response(json_data, status_code=200):
    resp = MagicMock()
    resp.json.return_value = json_data
    resp.status_code = status_code
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "error", request=MagicMock(), response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


@pytest.fixture
def store() -> D1ArticleStore:
    s = D1ArticleStore(SqliteD1())
    s.save(
        [
            Article(
                id=1,
                title="Stored Article",
                url="https://example.com/stored",
                content="Full text here",
                published_at=datetime.now(UTC),
                source_name="Source A",
                source_lane=Lane.READ,
            )
        ]
    )
    return s


def test_pull_promotions_parses_response():
    payload = [{"url": "https://example.com/a", "digest_date": "2026-07-10", "ts": "t"}]
    with patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)) as get:
        result = pull_promotions(WORKER_URL, TOKEN)

    assert result.promotions == [
        PromotedArticle(url="https://example.com/a", digest_date="2026-07-10", ts="t")
    ]
    assert result.unreadable == []
    assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_pull_promotions_raises_on_error():
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response({}, 401)),
        pytest.raises(httpx.HTTPStatusError),
    ):
        pull_promotions(WORKER_URL, TOKEN)


def _sync_with(store, payload):
    """One sync over `payload` as the Worker lists it: its result, and the calls it made."""
    calls: list[tuple[str, object]] = []

    def get(*args, **kwargs):
        calls.append(("get", None))
        return _mock_response(payload)

    def post(*args, **kwargs):
        calls.append(("ack", kwargs["json"]["urls"]))
        return _mock_response({"ok": True})

    with (
        patch("cyris.adapters.promotions.httpx.get", side_effect=get),
        patch("cyris.adapters.promotions.httpx.post", side_effect=post),
    ):
        return sync_promotions(WORKER_URL, TOKEN, store), calls


def test_sync_accepts_and_acks(store):
    payload = [{"url": "https://example.com/stored", "digest_date": "2026-07-10"}]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch(
            "cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})
        ) as post,
    ):
        synced = sync_promotions(WORKER_URL, TOKEN, store)

    assert synced.votes == 1
    [article] = store.get_by_urls(["https://example.com/stored"])
    assert article.state == ArticleState.ACCEPTED
    assert post.call_args.kwargs["json"] == {"urls": ["https://example.com/stored"]}


def test_sync_legacy_deep_vote_accepts(store):
    """Digests published before the deep-read button was dropped still send its vote."""
    payload = [{"url": "https://example.com/stored", "vote": "deep"}]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch("cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})),
    ):
        synced = sync_promotions(WORKER_URL, TOKEN, store)

    assert synced.votes == 1
    [article] = store.get_by_urls(["https://example.com/stored"])
    assert article.state == ArticleState.ACCEPTED


def test_reject_reason_supports_specific_human_feedback():
    assert RejectReason("not_interested") is RejectReason.NOT_INTERESTED
    assert RejectReason("already_known") is RejectReason.ALREADY_KNOWN
    assert RejectReason("manual_triage") is RejectReason.MANUAL_TRIAGE


def test_sync_routes_votes(store):
    """up accepts, down rejects, and both are stamped as human labels."""
    store.save(
        [
            Article(
                id=2,
                title="Disliked",
                url="https://example.com/nope",
                content="body",
                published_at=datetime.now(UTC),
                source_name="Source A",
                source_lane=Lane.READ,
            )
        ]
    )
    payload = [
        {"url": "https://example.com/stored", "vote": "up"},
        {
            "url": "https://example.com/nope",
            "vote": "down",
            "digest_date": "2026-08-28",
        },
    ]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch("cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})),
    ):
        synced = sync_promotions(WORKER_URL, TOKEN, store)

    assert synced.votes == 2

    [up] = store.get_by_urls(["https://example.com/stored"])
    [down] = store.get_by_urls(["https://example.com/nope"])
    assert up.state == ArticleState.ACCEPTED
    assert down.state == ArticleState.REJECTED
    assert up.rejection_reason is None
    assert down.rejection_reason == RejectReason.NOT_INTERESTED
    assert up.triaged_at is not None and down.triaged_at is not None


def test_sync_missing_url_acks_anyway(store):
    payload = [{"url": "https://example.com/unknown"}]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch(
            "cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})
        ) as post,
    ):
        synced = sync_promotions(WORKER_URL, TOKEN, store)

    assert synced.votes == 1
    assert post.call_args.kwargs["json"] == {"urls": ["https://example.com/unknown"]}


def test_voted_articles_reach_learning_but_pipeline_verdicts_do_not(store):
    """The whole point of the buttons: a vote becomes a label, a pipeline verdict does not."""
    store.save(
        [
            Article(
                id=3,
                title="Machine Accepted",
                url="https://example.com/machine",
                content="body",
                published_at=datetime.now(UTC),
                source_name="Source A",
                source_lane=Lane.READ,
            )
        ]
    )
    # Exactly what a digest run writes — same state, no human stamp.
    store.update_states(
        {"https://example.com/machine": (ArticleState.ACCEPTED, None)},
        digest_date=datetime.now(UTC).strftime("%Y-%m-%d"),
    )

    payload = [{"url": "https://example.com/stored", "vote": "up"}]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch("cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})),
    ):
        sync_promotions(WORKER_URL, TOKEN, store)

    # Only the vote leaves a human stamp; the digest's own verdict does not.
    # That stamp is what vote similarity seeds from — see `vote_similarity._voted`.
    stamped = [a for a in store.list_articles(state=ArticleState.ACCEPTED) if a.triaged_at]
    assert [a.url for a in stamped] == ["https://example.com/stored"]


def test_sync_empty_queue_skips_ack(store):
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response([])),
        patch("cyris.adapters.promotions.httpx.post") as post,
    ):
        synced = sync_promotions(WORKER_URL, TOKEN, store)

    assert synced.votes == 0
    post.assert_not_called()


def _sand_store() -> tuple[D1ArticleStore, D1TopicStore]:
    db = SqliteD1()
    articles = D1ArticleStore(db)
    articles.save(
        [
            Article(
                id=i,
                title=f"Member {i}",
                url=f"https://news.example/{i}",
                content="",
                published_at=datetime.now(UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
            )
            for i in range(4)
        ]
    )
    topics = D1TopicStore(db)
    sand = TopicRecord(id="sand", name="Sand", urls=[f"https://news.example/{i}" for i in range(3)])
    topics.save_topics("2026-10-30", "morning", [sand], datetime(2026, 10, 30, tzinfo=UTC))
    return articles, topics


def _sync(payload, articles, topics) -> None:
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch("cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})),
    ):
        sync_promotions(WORKER_URL, TOKEN, articles, topics)


def test_a_sand_vote_is_one_topic_vote_at_its_click_and_stamps_every_member():
    articles, topics = _sand_store()
    payload = [
        {"url": f"https://news.example/{i}", "vote": "down", "ts": f"2026-10-30T09:00:00.00{i}Z"}
        for i in range(3)
    ]

    _sync(payload, articles, topics)

    stored = articles.get_by_urls([f"https://news.example/{i}" for i in range(3)])
    assert all(a.state == ArticleState.REJECTED and a.triaged_at for a in stored)
    assert topics._db.query("SELECT topic_id, direction, clicked_at FROM topic_votes").rows == [
        {"topic_id": "sand", "direction": -1, "clicked_at": "2026-10-30T09:00:00.000000+00:00"}
    ]


def test_one_click_split_across_two_syncs_is_one_topic_vote():
    articles, topics = _sand_store()
    clicks = [
        {"url": f"https://news.example/{i}", "vote": "up", "ts": f"2026-10-30T09:00:0{i}Z"}
        for i in range(3)
    ]

    _sync(clicks[:1], articles, topics)
    _sync(clicks[1:], articles, topics)

    assert [(v.topic_id, v.direction) for v in topics.topic_votes()] == [("sand", 1)]


def test_a_later_click_on_the_same_topic_is_a_second_vote():
    articles, topics = _sand_store()

    _sync(
        [{"url": "https://news.example/0", "vote": "up", "ts": "2026-10-30T09:00:00Z"}],
        articles,
        topics,
    )
    _sync(
        [{"url": "https://news.example/0", "vote": "up", "ts": "2026-10-30T21:00:00Z"}],
        articles,
        topics,
    )

    assert len(topics.topic_votes()) == 2


def test_a_change_of_mind_within_a_minute_keeps_every_vote():
    articles, topics = _sand_store()
    for second, vote in (("00", "up"), ("10", "down"), ("20", "up")):
        _sync(
            [{"url": "https://news.example/0", "vote": vote, "ts": f"2026-10-30T09:00:{second}Z"}],
            articles,
            topics,
        )

    assert [v.direction for v in topics.topic_votes()] == [1, -1, 1]


def test_a_broken_topic_store_still_stamps_and_acks_and_names_why():
    articles, _ = _sand_store()
    payload = [{"url": "https://news.example/0", "vote": "up", "ts": "2026-10-30T09:00:00Z"}]

    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch(
            "cyris.adapters.promotions.httpx.post", return_value=_mock_response({"ok": True})
        ) as post,
    ):
        synced = sync_promotions(
            WORKER_URL, TOKEN, articles, D1TopicStore(SqliteD1(with_schema=False))
        )

    (stored,) = articles.get_by_urls(["https://news.example/0"])
    assert stored.state == ArticleState.ACCEPTED and stored.triaged_at
    assert post.call_args.kwargs["json"] == {"urls": ["https://news.example/0"]}
    assert synced.votes == 1
    assert synced.topic_votes_failed.startswith("topic store failed: OperationalError")


def test_a_vote_on_a_topic_member_gone_from_the_store_is_still_a_topic_vote():
    articles, topics = _sand_store()
    topics.save_topics(
        "2026-10-30",
        "evening",
        [TopicRecord(id="pruned", name="Pruned", urls=["https://news.example/pruned"])],
        datetime(2026, 10, 30, 12, tzinfo=UTC),
    )
    payload = [{"url": "https://news.example/pruned", "vote": "down", "ts": "2026-10-30T13:00:00Z"}]

    _sync(payload, articles, topics)

    assert articles.get_by_urls(["https://news.example/pruned"]) == []
    assert [(v.topic_id, v.direction) for v in topics.topic_votes()] == [("pruned", -1)]


def test_a_vote_on_a_url_no_topic_holds_only_stamps_it():
    articles, topics = _sand_store()
    payload = [{"url": "https://news.example/3", "vote": "up", "ts": "2026-10-30T09:00:00Z"}]

    _sync(payload, articles, topics)

    (stored,) = articles.get_by_urls(["https://news.example/3"])
    assert stored.state == ArticleState.ACCEPTED and stored.triaged_at
    assert topics._db.query("SELECT topic_id, direction, clicked_at FROM topic_votes").rows == []


def test_the_newest_click_on_a_topic_sets_its_direction():
    promotions = [
        PromotedArticle(url="a", vote="up", ts="2026-10-30T09:00:00Z"),
        PromotedArticle(url="b", vote="down", ts="2026-10-30T09:05:00Z"),
    ]

    (vote,) = topic_votes(promotions, {"a": "t", "b": "t"}, datetime.now(UTC))

    assert (vote.direction, vote.clicked_at) == (-1, datetime(2026, 10, 30, 9, 5, tzinfo=UTC))


def test_a_vote_is_dated_after_the_readers_last_change_of_direction():
    promotions = [
        PromotedArticle(url="a", vote="up", ts="2026-10-30T09:00:00Z"),
        PromotedArticle(url="b", vote="down", ts="2026-10-30T09:05:00Z"),
        PromotedArticle(url="c", vote="up", ts="2026-10-30T09:10:00Z"),
        PromotedArticle(url="d", vote="up", ts="2026-10-30T09:10:00.003Z"),
    ]
    topic_of = dict.fromkeys("abcd", "t")

    (vote,) = topic_votes(promotions, topic_of, datetime.now(UTC))

    assert (vote.direction, vote.clicked_at) == (1, datetime(2026, 10, 30, 9, 10, tzinfo=UTC))


T0 = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


class _RecordingStore:
    """The two ArticleRepository calls apply_promotions makes, recorded."""

    def __init__(self, urls: set[str]) -> None:
        self.urls, self.verdicts = urls, []

    def get_by_urls(self, urls):
        return [SimpleNamespace(url=u) for u in urls if u in self.urls]

    def record_verdicts(self, *, accepted, rejected, at):
        self.verdicts.append((sorted(accepted), sorted(rejected)))


def test_only_a_down_vote_rejects_and_a_legacy_deep_vote_accepts():
    promotions = [
        PromotedArticle(url="u-up", vote="up"),
        PromotedArticle(url="u-down", vote="down"),
        PromotedArticle(url="u-deep", vote="deep"),
    ]
    store = _RecordingStore({"u-up", "u-down", "u-deep"})

    apply_promotions(promotions, store, at=T0)

    assert store.verdicts == [(["u-deep", "u-up"], ["u-down"])]


def test_a_url_no_topic_holds_does_not_stop_the_topic_votes_after_it():
    promotions = [PromotedArticle(url="raw", vote="up"), PromotedArticle(url="member", vote="down")]

    votes = topic_votes(promotions, {"member": "t"}, T0)

    assert [(v.topic_id, v.direction) for v in votes] == [("t", -1)]


def test_a_legacy_deep_vote_is_an_up_vote_on_its_topic():
    votes = topic_votes([PromotedArticle(url="member", vote="deep")], {"member": "t"}, T0)

    assert [(v.topic_id, v.direction) for v in votes] == [("t", 1)]


def _vote(topic: str, direction: int, seconds: float) -> TopicVote:
    return TopicVote(
        topic_id=topic, direction=direction, clicked_at=T0 + timedelta(seconds=seconds)
    )


@pytest.mark.parametrize("other", ["a", "c"], ids=["sorts-before", "sorts-after"])
def test_a_recorded_vote_on_another_topic_is_not_this_click(other):
    """Upvoting two topics within a minute is two votes."""
    vote = _vote("b", 1, 10)

    assert unrecorded([vote], [_vote(other, 1, 0)]) == [vote]


def test_votes_on_other_topics_between_do_not_split_one_click():
    recorded = [_vote("b", 1, 0), _vote("a", -1, 10), _vote("c", -1, 15), _vote("a", 1, 20)]

    assert unrecorded([_vote("b", 1, 30)], recorded) == []


@pytest.mark.parametrize("direction", [1, -1], ids=["up", "down"])
def test_a_turn_the_other_way_between_splits_the_click_whichever_way(direction):
    """up, down, up (or down, up, down) within the window is three votes."""
    vote = _vote("b", direction, 20)

    assert unrecorded([vote], [_vote("b", direction, 0), _vote("b", -direction, 10)]) == [vote]


def test_a_same_direction_vote_between_does_not_split_the_click():
    assert unrecorded([_vote("b", 1, 20)], [_vote("b", 1, 0), _vote("b", 1, 10)]) == []


@pytest.mark.parametrize("at", [-30, 40], ids=["before-both", "after-both"])
def test_a_turn_outside_the_two_clicks_does_not_split_them(at):
    assert unrecorded([_vote("b", 1, 20)], [_vote("b", 1, 0), _vote("b", -1, at)]) == []


# An entry the Worker should never have queued: one malformed entry used to fail the whole
# list's validation, so every sync after it, until someone deleted it from KV.
VALID = {"url": "https://example.com/stored", "vote": "up"}
SECRET = "SECRET-RAW-VALUE"


def test_a_malformed_entry_does_not_stop_the_valid_votes_and_is_acked_by_its_url(store, caplog):
    payload = [
        {"url": 3, "vote": "up"},
        VALID,
        {"url": "https://example.com/bad-date", "vote": "up", "digest_date": 20261124},
        {"url": "https://example.com/bad-ts", "vote": "down", "ts": [SECRET]},
    ]

    with caplog.at_level("WARNING", logger="cyris.adapters.promotions"):
        synced, calls = _sync_with(store, payload)

    assert synced.votes == 1
    [article] = store.get_by_urls(["https://example.com/stored"])
    assert article.state == ArticleState.ACCEPTED
    assert calls == [
        ("get", None),
        (
            "ack",
            [
                "https://example.com/stored",
                3,
                "https://example.com/bad-date",
                "https://example.com/bad-ts",
            ],
        ),
    ]


def test_the_warning_counts_the_skipped_and_says_why_but_never_quotes_the_entry(store, caplog):
    payload = [
        VALID,
        {"url": 3, "vote": SECRET},
        {"url": "https://example.com/x", "digest_date": 7, "ts": [SECRET]},
        {"vote": "up", "note": SECRET},
        SECRET,
    ]

    with caplog.at_level("WARNING", logger="cyris.adapters.promotions"):
        _sync_with(store, payload)

    [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
    text = warning.getMessage()
    assert text.startswith(
        "Skipped 4 malformed promotion(s), 2 left queued for having no usable url"
    )
    assert "url: string_type" in text
    assert "digest_date: string_type" in text
    assert "ts: string_type" in text
    assert SECRET not in caplog.text
    assert "https://example.com/x" not in caplog.text


def test_an_entry_with_no_usable_url_is_skipped_and_never_acked(store):
    payload = [{"vote": "up"}, {"url": None, "vote": "up"}, "not an object", None, VALID]

    synced, calls = _sync_with(store, payload)

    assert synced.votes == 1
    assert calls == [("get", None), ("ack", ["https://example.com/stored"])]


def test_an_unpaired_surrogate_is_malformed_and_is_not_acked_with_its_encoding(store):
    broken = "https://example.com/\ud800"
    payload = [
        {"url": broken, "vote": "up"},
        {"url": "https://example.com/dated", "vote": "up", "digest_date": "2026-\udc00"},
        VALID,
    ]

    synced, calls = _sync_with(store, payload)

    assert synced.votes == 1
    # The acknowledgement must stay encodable, so the entry whose url holds the surrogate waits.
    assert calls == [
        ("get", None),
        ("ack", ["https://example.com/stored", "https://example.com/dated"]),
    ]
    for _, urls in calls[1:]:
        assert all(u.encode("utf-8") for u in urls)


@pytest.mark.parametrize(
    "url",
    [["https://example.com/\ud800"], {"href": "https://example.com/\ud800"}, {"\ud800": 1}],
    ids=["list", "value in an object", "key of an object"],
)
def test_a_surrogate_inside_a_non_string_url_is_not_acked_either(store, url):
    synced, calls = _sync_with(store, [{"url": url, "vote": "up"}, VALID])

    assert synced.votes == 1
    assert calls == [("get", None), ("ack", ["https://example.com/stored"])]


def test_only_malformed_entries_are_acked_without_applying_a_vote(store):
    synced, calls = _sync_with(store, [{"url": 3}])

    assert synced.votes == 0
    assert calls == [("get", None), ("ack", [3])]
    assert store.get_by_urls(["https://example.com/stored"])[0].state != ArticleState.ACCEPTED


def test_a_queue_of_only_malformed_entries_writes_no_vote(store):
    with patch("cyris.adapters.promotions.apply_promotions") as apply:
        _sync_with(store, [{"url": 3}])

    apply.assert_not_called()


def test_only_entries_with_no_usable_url_make_no_ack_at_all(store):
    synced, calls = _sync_with(store, [{"vote": "up"}])

    assert synced.votes == 0
    assert calls == [("get", None)]


def test_nothing_is_acked_before_the_valid_votes_are_applied(store):
    """A failed write leaves the malformed entry queued too: the ack waits for the votes."""
    calls: list[str] = []
    payload = [{"url": 3}, VALID]
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(payload)),
        patch(
            "cyris.adapters.promotions.httpx.post",
            side_effect=lambda *a, **k: calls.append("ack") or _mock_response({}),
        ),
        patch(
            "cyris.adapters.promotions.apply_promotions", side_effect=RuntimeError("write failed")
        ),
        pytest.raises(RuntimeError, match="write failed"),
    ):
        sync_promotions(WORKER_URL, TOKEN, store)

    assert calls == []


@pytest.mark.parametrize(
    "get",
    [
        {"side_effect": httpx.ConnectError("unreachable")},
        {"return_value": _mock_response({}, 502)},
    ],
    ids=["network", "non-2xx"],
)
def test_a_network_or_non_2xx_failure_still_raises(store, get):
    with (
        patch("cyris.adapters.promotions.httpx.get", **get),
        patch("cyris.adapters.promotions.httpx.post") as post,
        pytest.raises(httpx.HTTPError),
    ):
        sync_promotions(WORKER_URL, TOKEN, store)

    post.assert_not_called()


@pytest.mark.parametrize("answer", [{"error": "x"}, "text", None, 3], ids=type.__name__)
def test_an_answer_that_is_not_a_list_still_raises_and_acks_nothing(store, answer):
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response(answer)),
        patch("cyris.adapters.promotions.httpx.post") as post,
        pytest.raises(ValueError, match="not a list"),
    ):
        sync_promotions(WORKER_URL, TOKEN, store)

    post.assert_not_called()


def test_a_failed_ack_still_raises_after_the_votes_are_applied(store):
    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=_mock_response([VALID])),
        patch("cyris.adapters.promotions.httpx.post", return_value=_mock_response({}, 502)),
        pytest.raises(httpx.HTTPStatusError),
    ):
        sync_promotions(WORKER_URL, TOKEN, store)

    assert store.get_by_urls(["https://example.com/stored"])[0].state == ArticleState.ACCEPTED
