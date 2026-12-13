"""D1 `blind_labels`: the filter pool, every draw kept whole, and each label against the latest."""

import json
from datetime import UTC, datetime

import pytest
from fakes import CountingD1, SqliteD1

from cyris.adapters.store.blind_labels import D1BlindLabels, SampleRow
from cyris.adapters.store.d1_store import _iso
from cyris.domain.models import ArticleState

pytestmark = pytest.mark.unit

SINCE = datetime(2026, 9, 18, 10, tzinfo=UTC)
AFTER = "2026-09-19T00:00:00.000000+00:00"
BEFORE = "2026-09-18T09:59:59.000000+00:00"
DRAWN = datetime(2026, 10, 8, 12, tzinfo=UTC)
LATER = datetime(2026, 10, 9, 12, tzinfo=UTC)


def put(
    db: SqliteD1,
    url: str,
    *,
    state: str = "accepted",
    lane: str = "skim",
    tags: tuple[str, ...] = (),
    seen: str = AFTER,
    reason: str | None = None,
    triaged_at: str | None = None,
    title: str = "",
    content: str = "",
) -> None:
    db.query(
        "INSERT INTO stored_articles (url, title, content, published_at, source_name, "
        "source_lane, source_tags, state, first_seen_at, rejection_reason, triaged_at) "
        "VALUES (?, ?, ?, ?, 'Source', ?, ?, ?, ?, ?, ?)",
        [
            url,
            title or url,
            content,
            seen,
            lane,
            json.dumps(list(tags)),
            state,
            seen,
            reason,
            triaged_at,
        ],
    )


def row(url: str, position: int, state=ArticleState.ACCEPTED, *, news=False, size=10):
    return SampleRow(url=url, position=position, news=news, pipeline_state=state, stratum_size=size)


class TestPool:
    def test_takes_filter_rows_since_the_cutoff_that_no_human_stamped(self) -> None:
        db = SqliteD1()
        put(db, "kept")
        put(db, "pending", state="pending")
        put(db, "filtered", state="rejected", reason="filtered")
        put(db, "early", seen=BEFORE)
        put(db, "summarize", lane="read")
        put(db, "voted", state="rejected", reason="not_interested", triaged_at=AFTER)

        pool = D1BlindLabels(db).pool(SINCE)

        assert [(r.url, r.state) for r in pool] == [
            ("filtered", ArticleState.REJECTED),
            ("kept", ArticleState.ACCEPTED),
            ("pending", ArticleState.PENDING),
        ]

    def test_a_rejection_the_filter_did_not_make_is_left_out(self) -> None:
        db = SqliteD1()
        put(db, "other", state="rejected", reason="already_known")
        put(db, "awaiting", state="awaiting_triage")

        assert D1BlindLabels(db).pool(SINCE) == []

    def test_news_is_the_canonical_tag_among_the_source_tags(self) -> None:
        db = SqliteD1()
        put(db, "a", tags=("tech", "news"))
        put(db, "b", tags=("newsletter",))

        assert [(r.url, r.news) for r in D1BlindLabels(db).pool(SINCE)] == [
            ("a", True),
            ("b", False),
        ]


class TestSample:
    def test_a_saved_sample_records_its_frozen_verdict_seed_and_cutoff(self) -> None:
        db = SqliteD1()
        labels = D1BlindLabels(db)

        labels.add_draw(
            [row("u1", 0, ArticleState.REJECTED, news=True, size=7)],
            seed=3,
            since=SINCE,
            drawn_at=DRAWN,
        )

        assert db.query("SELECT * FROM blind_labels").rows == [
            {
                "url": "u1",
                "position": 0,
                "news": 1,
                "pipeline_state": "rejected",
                "stratum_size": 7,
                "seed": 3,
                "pool_since": "2026-09-18T10:00:00.000000+00:00",
                "drawn_at": "2026-10-08T12:00:00.000000+00:00",
                "label": None,
                "labeled_at": None,
                "title": None,
                "source_name": None,
                "content": None,
            }
        ]
        assert labels.progress() == (0, 1)

    def test_the_draw_names_its_seed_and_cutoff(self) -> None:
        db = SqliteD1()
        labels = D1BlindLabels(db)
        assert labels.drawn() is None

        labels.add_draw([row("u1", 0)], seed=5, since=SINCE, drawn_at=DRAWN)

        assert labels.drawn() == (5, "2026-09-18T10:00:00.000000+00:00")

    def test_a_new_draw_keeps_every_row_of_the_earlier_one(self) -> None:
        db = SqliteD1()
        labels = D1BlindLabels(db)
        labels.add_draw([row("old", 0)], seed=1, since=SINCE, drawn_at=DRAWN)

        labels.add_draw([row("new", 0)], seed=2, since=SINCE, drawn_at=LATER)

        assert [
            r["url"] for r in db.query("SELECT url FROM blind_labels ORDER BY drawn_at").rows
        ] == [
            "old",
            "new",
        ]

    def test_a_draw_no_later_than_the_latest_is_refused(self) -> None:
        db = SqliteD1()
        labels = D1BlindLabels(db)
        labels.add_draw([row("old", 0)], seed=1, since=SINCE, drawn_at=LATER)

        with pytest.raises(ValueError, match="later than"):
            labels.add_draw([row("new", 0)], seed=2, since=SINCE, drawn_at=DRAWN)

        assert [r["url"] for r in db.query("SELECT url FROM blind_labels").rows] == ["old"]

    def test_a_draw_at_the_latest_draws_instant_is_refused(self) -> None:
        db = SqliteD1()
        labels = D1BlindLabels(db)
        labels.add_draw([row("old", 0)], seed=1, since=SINCE, drawn_at=DRAWN)

        with pytest.raises(ValueError, match="later than"):
            labels.add_draw([row("new", 0)], seed=2, since=SINCE, drawn_at=DRAWN)

        assert [r["url"] for r in db.query("SELECT url FROM blind_labels").rows] == ["old"]

    def test_a_draw_freezes_its_articles_title_source_and_content(self) -> None:
        db = SqliteD1()
        put(db, "a", title="A", content="<p>Body</p>")
        labels = D1BlindLabels(db)

        labels.add_draw([row("a", 0), row("gone", 1)], seed=1, since=SINCE, drawn_at=DRAWN)

        assert db.query("SELECT url, title, source_name, content FROM blind_labels").rows == [
            {"url": "a", "title": "A", "source_name": "Source", "content": "<p>Body</p>"},
            {"url": "gone", "title": None, "source_name": None, "content": None},
        ]

    def test_a_hundred_rows_go_in_one_statement_under_the_parameter_budget(self) -> None:
        db = BudgetD1()

        D1BlindLabels(db).add_draw(
            [row(f"u{i}", i) for i in range(100)], seed=1, since=SINCE, drawn_at=DRAWN
        )

        # A read of the latest draw, then one INSERT holding every row.
        assert db.query_count == 2
        assert D1BlindLabels(db).progress() == (0, 100)

    def test_draws_are_listed_oldest_first_with_their_counts(self) -> None:
        db = SqliteD1()
        put(db, "a", title="A")
        labels = D1BlindLabels(db)
        assert labels.draws() == []
        labels.add_draw([row("a", 0), row("b", 1)], seed=1, since=SINCE, drawn_at=DRAWN)
        labels.add_draw([row("c", 0)], seed=2, since=SINCE, drawn_at=LATER)
        db.query("UPDATE blind_labels SET label = 'up' WHERE url IN ('a', 'b')")
        db.query("UPDATE blind_labels SET label = 'skip' WHERE url = 'c'")

        first, second = labels.draws()

        assert (first.drawn_at, first.seed, first.size) == (_iso(DRAWN), 1, 2)
        assert (first.pool_since, first.answered, first.left_out) == (_iso(SINCE), 2, 1)
        assert (second.drawn_at, second.seed, second.size) == (_iso(LATER), 2, 1)
        assert (second.answered, second.left_out) == (1, 0)


class FailingD1(SqliteD1):
    """SqliteD1 that refuses every statement starting with `refused`, as D1 would on an outage."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused

    def query(self, sql, params=None):
        from cyris.adapters.store.d1 import D1Error

        if self.refused and sql.startswith(self.refused):
            raise D1Error("HTTP 500: unavailable")
        return super().query(sql, params)


class BudgetD1(CountingD1):
    """CountingD1 that also enforces D1's 100 bound parameters a statement."""

    def query(self, sql, params=None):
        from cyris.adapters.store.d1 import D1Error

        if len(params or []) > 100:
            raise D1Error("HTTP 400: too many SQL variables")
        return super().query(sql, params)


class TestAddingIsAllOrNothing:
    """A draw that fails adds nothing: the earlier draw and its answers stay whole."""

    def test_a_failed_insert_keeps_the_earlier_draw_and_its_answers(self) -> None:
        db = FailingD1("")
        put(db, "old", title="Old")
        labels = D1BlindLabels(db)
        labels.add_draw([row("old", 0)], seed=1, since=SINCE, drawn_at=DRAWN)
        labels.record("old", "up", DRAWN)
        for i in range(30):
            put(db, f"new{i}", title=f"New {i}")
        db.refused = "INSERT INTO blind_labels"

        with pytest.raises(Exception, match="unavailable"):
            labels.add_draw(
                [row(f"new{i}", i) for i in range(30)], seed=2, since=SINCE, drawn_at=LATER
            )

        assert labels.progress() == (1, 1)
        assert labels.drawn() == (1, "2026-09-18T10:00:00.000000+00:00")
        assert [r.url for r in labels.labeled()] == ["old"]


def sampled(db: SqliteD1, *urls: str) -> D1BlindLabels:
    labels = D1BlindLabels(db)
    labels.add_draw(
        [row(url, i) for i, url in enumerate(urls)], seed=1, since=SINCE, drawn_at=DRAWN
    )
    return labels


class TestCards:
    def test_the_next_card_is_the_lowest_unanswered_position(self) -> None:
        db = SqliteD1()
        put(db, "a", title="A", content="<p>Body</p>")
        put(db, "b", title="B")
        labels = sampled(db, "a", "b")

        first = labels.next_card()
        labels.record("a", "skip", DRAWN)
        second = labels.next_card()

        assert (first.url, first.title, first.source, first.content) == (
            "a",
            "A",
            "Source",
            "<p>Body</p>",
        )
        assert second.url == "b"

    def test_no_card_once_every_item_is_answered(self) -> None:
        db = SqliteD1()
        put(db, "a")
        labels = sampled(db, "a")
        labels.record("a", "up", DRAWN)

        assert labels.next_card() is None
        assert labels.progress() == (1, 1)

    def test_progress_counts_every_answer_against_the_sample(self) -> None:
        db = SqliteD1()
        labels = sampled(db, "a", "b", "c")
        labels.record("a", "down", DRAWN)

        assert labels.progress() == (1, 3)


class TestRecord:
    def test_an_open_item_takes_one_label_and_its_time(self) -> None:
        db = SqliteD1()
        labels = sampled(db, "a")

        assert labels.record("a", "up", DRAWN) is True
        assert db.query("SELECT label, labeled_at FROM blind_labels").rows == [
            {"label": "up", "labeled_at": "2026-10-08T12:00:00.000000+00:00"}
        ]

    def test_an_answered_item_keeps_its_first_label(self) -> None:
        db = SqliteD1()
        labels = sampled(db, "a")
        labels.record("a", "up", DRAWN)

        assert labels.record("a", "down", DRAWN) is False
        assert db.query("SELECT label FROM blind_labels").rows == [{"label": "up"}]

    def test_a_url_outside_the_sample_is_not_open(self) -> None:
        labels = sampled(SqliteD1(), "a")

        assert labels.record("elsewhere", "up", DRAWN) is False

    def test_a_release_reopens_only_the_answer_it_names(self) -> None:
        db = SqliteD1()
        labels = sampled(db, "a")
        labels.record("a", "up", DRAWN)

        assert labels.release("a", "down", DRAWN) is False
        assert labels.release("a", "up", DRAWN) is True
        assert db.query("SELECT label, labeled_at FROM blind_labels").rows == [
            {"label": None, "labeled_at": None}
        ]
        assert labels.record("a", "down", DRAWN) is True

    def test_the_table_refuses_a_label_that_is_not_up_down_or_skip(self) -> None:
        labels = sampled(SqliteD1(), "a")

        with pytest.raises(Exception, match="CHECK"):
            labels.record("a", "maybe", DRAWN)


class TestReportReads:
    def test_labeled_rows_are_the_up_and_down_answers_with_their_frozen_verdict(self) -> None:
        db = SqliteD1()
        put(db, "a", title="A")
        put(db, "b", title="B")
        put(db, "c", title="C")
        labels = D1BlindLabels(db)
        labels.add_draw(
            [
                row("a", 0, ArticleState.REJECTED, news=True, size=4),
                row("b", 1),
                row("c", 2),
            ],
            seed=1,
            since=SINCE,
            drawn_at=DRAWN,
        )
        labels.record("a", "up", DRAWN)
        labels.record("b", "skip", DRAWN)

        assert [
            (r.url, r.title, r.news, r.pipeline_state, r.stratum_size, r.up)
            for r in labels.labeled()
        ] == [("a", "A", True, ArticleState.REJECTED, 4, True)]

    def test_human_votes_leave_out_every_sampled_url(self) -> None:
        db = SqliteD1()
        put(db, "seed-up", title="Up", triaged_at=AFTER)
        put(db, "seed-down", title="Down", state="rejected", triaged_at=AFTER)
        put(db, "pipeline", title="Pipeline")
        put(db, "labeled", title="Labeled", triaged_at=AFTER)
        sampled(db, "labeled")

        votes = D1BlindLabels(db).human_votes(LATER)

        assert sorted((v.url, v.title, v.up) for v in votes) == [
            ("seed-down", "Down", False),
            ("seed-up", "Up", True),
        ]

    def test_human_votes_stop_at_the_cutoff(self) -> None:
        db = SqliteD1()
        put(db, "before", title="Before", triaged_at=AFTER)
        put(db, "at", title="At", triaged_at=_iso(DRAWN))
        put(db, "after", title="After", triaged_at=_iso(LATER))

        votes = D1BlindLabels(db).human_votes(DRAWN)

        assert [v.url for v in votes] == ["before"]

    def test_human_votes_leave_out_the_urls_of_every_draw_not_only_the_latest(self) -> None:
        db = SqliteD1()
        put(db, "first-draw", triaged_at=AFTER)
        put(db, "second-draw", triaged_at=AFTER)
        put(db, "seed", triaged_at=AFTER)
        labels = D1BlindLabels(db)
        labels.add_draw([row("first-draw", 0)], seed=1, since=SINCE, drawn_at=DRAWN)
        labels.add_draw([row("second-draw", 0)], seed=2, since=SINCE, drawn_at=LATER)

        assert [v.url for v in labels.human_votes(LATER)] == ["seed"]


class TestEveryDrawIsKept:
    """The golden set: a new draw adds to the old and the old outlives its articles."""

    def two_draws(self, db: SqliteD1) -> D1BlindLabels:
        for url in ("a1", "a2", "b1"):
            put(db, url, title=f"Title {url}", content=f"Body {url}")
        labels = D1BlindLabels(db)
        labels.add_draw([row("a1", 0), row("a2", 1)], seed=1, since=SINCE, drawn_at=DRAWN)
        labels.record("a1", "up", DRAWN)
        labels.record("a2", "skip", DRAWN)
        labels.add_draw([row("b1", 0)], seed=2, since=SINCE, drawn_at=LATER)
        return labels

    def test_the_earlier_draws_rows_and_labels_stay_and_labels_shows_the_new_draw(self) -> None:
        db = SqliteD1()
        labels = self.two_draws(db)

        assert db.query(
            "SELECT url, label FROM blind_labels WHERE drawn_at = ? ORDER BY position",
            [_iso(DRAWN)],
        ).rows == [{"url": "a1", "label": "up"}, {"url": "a2", "label": "skip"}]
        assert labels.next_card().url == "b1"
        assert labels.progress() == (0, 1)
        assert labels.drawn() == (2, _iso(SINCE))
        assert labels.record("a2", "up", LATER) is False

    def test_an_earlier_draws_labeled_rows_keep_their_text_after_the_article_is_pruned(
        self,
    ) -> None:
        db = SqliteD1()
        labels = self.two_draws(db)
        db.query("DELETE FROM stored_articles")

        [earlier] = labels.labeled(_iso(DRAWN))

        assert (earlier.url, earlier.title, earlier.source, earlier.content) == (
            "a1",
            "Title a1",
            "Source",
            "Body a1",
        )
        assert labels.labeled() == []

    def test_a_card_comes_from_the_frozen_text_when_the_article_is_gone(self) -> None:
        db = SqliteD1()
        labels = self.two_draws(db)
        db.query("DELETE FROM stored_articles")

        card = labels.next_card()

        assert (card.url, card.title, card.source, card.content) == (
            "b1",
            "Title b1",
            "Source",
            "Body b1",
        )

    def test_a_row_with_no_frozen_title_has_no_card_and_is_left_out_of_labeled(self) -> None:
        db = SqliteD1()
        put(db, "kept", title="Kept")
        labels = D1BlindLabels(db)
        labels.add_draw(
            [row("never-stored", 0), row("kept", 1)], seed=1, since=SINCE, drawn_at=DRAWN
        )

        assert labels.next_card().url == "kept"

        labels.record("never-stored", "up", DRAWN)
        labels.record("kept", "down", DRAWN)
        assert [r.url for r in labels.labeled()] == ["kept"]
        assert labels.draws()[0].left_out == 1

    def test_the_pool_leaves_out_a_url_an_earlier_draw_skipped_or_took(self) -> None:
        db = SqliteD1()
        for url in ("skipped", "labeled", "unanswered", "fresh"):
            put(db, url)
        labels = D1BlindLabels(db)
        labels.add_draw(
            [row("skipped", 0), row("labeled", 1), row("unanswered", 2)],
            seed=1,
            since=SINCE,
            drawn_at=DRAWN,
        )
        labels.record("skipped", "skip", DRAWN)
        labels.record("labeled", "up", DRAWN)

        assert [r.url for r in labels.pool(SINCE)] == ["fresh"]


def test_the_pool_draws_only_skim_lane_rows() -> None:
    db = SqliteD1()
    put(db, "a", lane="skim")
    put(db, "b", lane="read")
    put(db, "c", lane="follow")

    pool = D1BlindLabels(db).pool(SINCE)

    assert [r.url for r in pool] == ["a"]
