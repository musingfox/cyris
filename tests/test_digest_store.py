from datetime import datetime

import pytest
from fakes import SqliteD1

from cyris.adapters.store.digests import D1DigestStore
from cyris.domain.models import DigestContent, DigestItem, DigestSection, UsageStats

pytestmark = pytest.mark.unit


def _content(period: str = "morning", articles_included: int = 5) -> DigestContent:
    return DigestContent(
        date="2026-09-24",
        period=period,
        sources_processed=4,
        articles_received=20,
        articles_included=articles_included,
        usage=UsageStats(
            input_tokens=1200, output_tokens=300, api_calls=3, model="m", neurons=0.1 + 0.2
        ),
        featured_articles=[
            DigestSection(
                heading="今日要聞",
                items=[
                    DigestItem(
                        title="標題",
                        summary="摘要",
                        sources=["S"],
                        urls=["newsletter:abc"],
                        score=87.5,
                    )
                ],
            )
        ],
        dead_link_count=1,
        synthetic_url_count=1,
    )


def test_load_returns_the_saved_content_and_flag() -> None:
    store = D1DigestStore(SqliteD1())
    content = _content()

    store.save(content, raw_page=True)

    loaded = store.load("2026-09-24", "morning")
    assert loaded.content == content
    assert loaded.raw_page is True


def test_a_false_flag_is_stored_as_zero() -> None:
    db = SqliteD1()
    store = D1DigestStore(db)

    store.save(_content(), raw_page=False)

    assert store.load("2026-09-24", "morning").raw_page is False
    assert db.query("SELECT raw_page FROM digests").rows == [{"raw_page": 0}]


def test_the_row_is_keyed_by_date_and_period_and_stamped() -> None:
    db = SqliteD1()

    D1DigestStore(db).save(_content(), raw_page=True)

    assert db.query("SELECT date, period, raw_page FROM digests").rows == [
        {"date": "2026-09-24", "period": "morning", "raw_page": 1}
    ]
    saved_at = db.query("SELECT saved_at FROM digests").rows[0]["saved_at"]
    assert saved_at
    datetime.fromisoformat(saved_at)


def test_an_issue_is_known_by_when_its_run_started_else_when_it_was_saved() -> None:
    db = SqliteD1()
    store = D1DigestStore(db)
    started = datetime.fromisoformat("2026-09-24T19:58:30.5+08:00")
    store.save(_content().model_copy(update={"started_at": started}), raw_page=False)
    store.save(_content("evening"), raw_page=False)
    db.query("UPDATE digests SET saved_at = ?", ["2026-09-24T12:03:00+00:00"])

    assert sorted(store.starts_on("2026-09-24")) == [
        ("evening", "2026-09-24T12:03:00+00:00"),
        ("morning", "2026-09-24T11:58:30+00:00"),
    ]
    assert store.starts_on("2026-09-25") == []


def test_each_period_keeps_its_own_row() -> None:
    db = SqliteD1()
    store = D1DigestStore(db)
    morning, evening = _content("morning", 5), _content("evening", 7)

    store.save(morning, raw_page=True)
    store.save(evening, raw_page=False)

    assert store.load("2026-09-24", "morning").content == morning
    assert store.load("2026-09-24", "evening").content == evening
    assert db.query("SELECT COUNT(*) AS n FROM digests").rows == [{"n": 2}]


def test_an_empty_table_loads_nothing() -> None:
    assert D1DigestStore(SqliteD1()).load("2026-09-24", "evening") is None


def test_another_period_loads_nothing() -> None:
    store = D1DigestStore(SqliteD1())
    store.save(_content("morning"), raw_page=True)

    assert store.load("2026-09-24", "evening") is None


def test_a_rerun_replaces_the_issue_row() -> None:
    db = SqliteD1()
    store = D1DigestStore(db)

    store.save(_content(articles_included=5), raw_page=True)
    store.save(_content(articles_included=7), raw_page=False)

    assert db.query("SELECT COUNT(*) AS n FROM digests").rows == [{"n": 1}]
    loaded = store.load("2026-09-24", "morning")
    assert loaded.content.articles_included == 7
    assert loaded.raw_page is False


def test_issues_lists_the_most_recently_saved_first() -> None:
    store = D1DigestStore(SqliteD1())
    assert store.issues() == []

    store.save(_content("morning"), raw_page=False)
    store.save(_content("evening"), raw_page=False)
    store.save(_content("morning", articles_included=6), raw_page=False)

    assert store.issues() == [("2026-09-24", "morning"), ("2026-09-24", "evening")]


def test_delete_removes_only_the_named_issue() -> None:
    store = D1DigestStore(SqliteD1())
    store.save(_content("morning"), raw_page=True)
    store.save(_content("evening"), raw_page=True)

    store.delete("2026-09-24", "morning")

    assert store.load("2026-09-24", "morning") is None
    assert store.issues() == [("2026-09-24", "evening")]


def test_deleting_an_absent_issue_is_a_no_op() -> None:
    store = D1DigestStore(SqliteD1())
    store.save(_content("morning"), raw_page=True)

    store.delete("2026-09-09", "morning")

    assert store.issues() == [("2026-09-24", "morning")]
