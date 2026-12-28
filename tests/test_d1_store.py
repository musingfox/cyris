"""D1-specific behaviour. The shared contract lives in test_d1_store_contract.py."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from fakes import (
    BoundParamsLimitedD1,
    CompoundSelectLimitedD1,
    D1Rest,
    SqliteD1,
    insert_stored,
    make_config,
)

from cyris.adapters.output.usage_log import append_usage_d1
from cyris.adapters.store import d1
from cyris.adapters.store.d1 import MAX_BOUND_PARAMS, D1Client, D1Error, chunk_rows
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.stories import D1StoryStore
from cyris.adapters.store.topics import D1TopicStore
from cyris.bootstrap import build_store
from cyris.config import Config, StoreConfig
from cyris.domain.models import (
    Article,
    ArticleState,
    Lane,
    StoredArticle,
    StoryRecord,
    TopicKind,
    TopicRecord,
    TopicTag,
)
from cyris.service_layer.vote_similarity import judge_by_votes

pytestmark = pytest.mark.integration


@pytest.fixture
def store() -> D1ArticleStore:
    return D1ArticleStore(SqliteD1())


def _article(url: str, article_id: int | str = 1) -> Article:
    return Article(
        id=article_id,
        title="Title",
        url=url,
        content="Content",
        published_at=datetime.now(UTC),
        source_name="Source",
        source_lane=Lane.SKIM,
    )


def test_save_batches_past_the_bound_parameter_limit(store: D1ArticleStore) -> None:
    """D1 binds at most 100 parameters, and one article already needs 19."""
    articles = [_article(f"https://example.com/{i}", i) for i in range(50)]

    result = store.save(articles)

    assert result.saved_count == 50
    assert len(store.list_articles(state=None, limit=100)) == 50


def test_chunk_rows_respects_the_parameter_budget() -> None:
    assert all(len(c) * 19 <= 100 for c in chunk_rows(list(range(50)), 19))


def test_dedup_is_not_limited_to_a_window(store: D1ArticleStore) -> None:
    """A URL primary key has no horizon."""
    old = datetime.now(UTC) - timedelta(days=90)
    store.save([_article("https://example.com/a")], now=old)

    result = store.save([_article("https://example.com/a")])

    assert result.saved_count == 0
    assert result.skipped_count == 1


def test_saving_a_stored_url_again_keeps_the_decision_it_holds(store: D1ArticleStore) -> None:
    """A later fetch of the same URL must not undo a decision already made."""
    store.save([_article("https://example.com/kept")])
    store.reject(["https://example.com/kept"], reason="changed my mind")

    assert store.save([_article("https://example.com/kept")]).saved_count == 0
    assert store.get_by_urls(["https://example.com/kept"])[0].state == ArticleState.REJECTED


def test_a_row_round_trips_every_field(store: D1ArticleStore) -> None:
    now = datetime.now(UTC)
    stored = StoredArticle(
        url="https://example.com/full",
        original_id="newsletter-abc",
        title="標題",
        content="內容",
        author="Author",
        published_at=now,
        source_name="Source",
        source_lane=Lane.READ,
        source_tags=["tech", "ai"],
        ref_urls=["https://example.com/ref"],
        image_url="https://example.com/full.jpg",
        state=ArticleState.AWAITING_TRIAGE,
        first_seen_at=now,
        digest_date="2026-08-25",
        rejection_reason=None,
        score=71.5,
        language="zh",
        triaged_at=now,
    )

    insert_stored(store._db, [stored])

    assert store.get_by_urls(["https://example.com/full"])[0] == stored


def test_human_stamps_survive_the_d1_backend(store: D1ArticleStore) -> None:
    """Vote similarity seeds from triaged_at; that stamp has to survive the backend."""
    now = datetime.now(UTC)

    def _stored(url: str, state: ArticleState, triaged: bool) -> StoredArticle:
        article = StoredArticle.from_article(_article(url, url), first_seen_at=now)
        article.state = state
        article.triaged_at = now - timedelta(days=1) if triaged else None
        return article

    insert_stored(
        store._db,
        [
            *[_stored(f"https://example.com/a{i}", ArticleState.ACCEPTED, True) for i in range(5)],
            *[_stored(f"https://example.com/r{i}", ArticleState.REJECTED, True) for i in range(2)],
            # Rejected by the pipeline, not by a person: must not become training signal.
            _stored("https://example.com/pipeline", ArticleState.REJECTED, False),
        ],
    )

    stamped_up = [a for a in store.list_articles(state=ArticleState.ACCEPTED) if a.triaged_at]
    stamped_down = [a for a in store.list_articles(state=ArticleState.REJECTED) if a.triaged_at]

    assert len(stamped_up) == 5
    assert len(stamped_down) == 2


class _ReadRowsD1(SqliteD1):
    """SqliteD1 that keeps each row it handed back, the bytes a D1 REST call would carry."""

    def __init__(self) -> None:
        super().__init__()
        self.returned: list[dict] = []

    def query(self, sql, params=None):
        result = super().query(sql, params)
        self.returned.extend(result.rows)
        return result


class _ReadsD1(BoundParamsLimitedD1):
    """BoundParamsLimitedD1 that keeps each query's SQL and the columns it answered with."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[tuple[str, set[str]]] = []

    def query(self, sql, params=None):
        result = super().query(sql, params)
        self.reads.append((sql, {column for row in result.rows for column in row}))
        return result


class _TitleAxisEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


async def test_vote_similarity_reads_no_unstamped_row(store_rows: None = None) -> None:
    """The pipeline's own verdicts are most of the table; none of them is a seed to load."""
    db = _ReadRowsD1()
    now = datetime.now(UTC)

    def _row(url: str, state: ArticleState, stamped: bool) -> StoredArticle:
        row = StoredArticle.from_article(_article(url, url), first_seen_at=now)
        row.state = state
        row.triaged_at = now if stamped else None
        return row

    insert_stored(
        db,
        [
            _row("https://example.com/up", ArticleState.ACCEPTED, True),
            _row("https://example.com/down", ArticleState.REJECTED, True),
            _row("https://example.com/pipeline-up", ArticleState.ACCEPTED, False),
            _row("https://example.com/pipeline-down", ArticleState.REJECTED, False),
        ],
    )
    db.returned.clear()

    report = await judge_by_votes(
        D1ArticleStore(db),
        _TitleAxisEmbedder(),
        [StoredArticle.from_article(_article("https://example.com/new"), first_seen_at=now)],
        max_seeds=10,
    )

    assert (report.upvote_seeds, report.downvote_seeds) == (1, 1)
    assert {r["url"] for r in db.returned} == {
        "https://example.com/up",
        "https://example.com/down",
    }


async def test_vote_seeds_are_three_reads_however_many_votes_and_no_article_text() -> None:
    db = _ReadsD1()
    topics = D1TopicStore(db)
    now = datetime.now(UTC)

    def _row(url: str, state: ArticleState, age: int) -> StoredArticle:
        row = StoredArticle.from_article(_article(url, url), first_seen_at=now)
        row.state = state
        row.triaged_at = now - timedelta(minutes=age)
        return row

    # More votes than one statement can bind. `down0` and `down150` share a topic, so
    # one seed stands for both; `down1` left its old topic for another one, alone.
    down = [f"https://example.com/down{i}" for i in range(200)]
    insert_stored(db, [_row(url, ArticleState.REJECTED, i) for i, url in enumerate(down)])
    insert_stored(db, [_row("https://example.com/up", ArticleState.ACCEPTED, 0)])
    old = TopicRecord(id="old", name="Old", urls=[down[1], down[2]], tags=[])
    shared = TopicRecord(id="shared", name="Shared", urls=[down[0], down[150]], tags=[])
    moved = TopicRecord(id="moved", name="Moved", urls=[down[1]], tags=[])
    topics.save_topics("2026-10-29", "morning", [old], now - timedelta(days=1))
    topics.save_topics("2026-10-30", "morning", [shared, moved], now)
    db.reads.clear()

    report = await judge_by_votes(
        D1ArticleStore(db),
        _TitleAxisEmbedder(),
        [StoredArticle.from_article(_article("https://example.com/new"), first_seen_at=now)],
        max_seeds=500,
        topics=topics,
    )

    assert not report.topic_dedup_skipped
    assert list(report.down_seed_vectors) == [url for url in down if url != down[150]]
    assert list(report.up_seed_vectors) == ["https://example.com/up"]
    assert len(db.reads) == 3
    assert not any("content" in sql or "content" in columns for sql, columns in db.reads)


def test_list_stamped_is_one_state_newest_stamp_first(store: D1ArticleStore) -> None:
    now = datetime.now(UTC)

    def _row(url: str, state: ArticleState, stamped_days_ago: int | None) -> StoredArticle:
        row = StoredArticle.from_article(_article(url, url), first_seen_at=now)
        row.state = state
        row.triaged_at = (
            None if stamped_days_ago is None else now - timedelta(days=stamped_days_ago)
        )
        return row

    insert_stored(
        store._db,
        [
            _row("https://example.com/old", ArticleState.ACCEPTED, 3),
            _row("https://example.com/new", ArticleState.ACCEPTED, 1),
            _row("https://example.com/pipeline", ArticleState.ACCEPTED, None),
            _row("https://example.com/other-state", ArticleState.REJECTED, 2),
        ],
    )

    stamped = store.list_stamped(ArticleState.ACCEPTED)

    assert [a.url for a in stamped] == ["https://example.com/new", "https://example.com/old"]


def test_usage_is_logged_to_the_same_database(sample_digest_content) -> None:
    db = SqliteD1()
    sample_digest_content.usage.api_calls = 3

    append_usage_d1(sample_digest_content, client=db)

    rows = db.query("SELECT * FROM usage_log").rows
    assert len(rows) == 1
    assert rows[0]["digest_date"] == sample_digest_content.date
    assert rows[0]["api_calls"] == 3


def test_a_priced_model_writes_its_cost(sample_digest_content) -> None:
    db = SqliteD1()
    sample_digest_content.usage.api_calls = 3
    sample_digest_content.usage.model = "gemini-3.6-flash"
    sample_digest_content.usage.input_tokens = 1_000_000
    sample_digest_content.usage.output_tokens = 1_000_000

    append_usage_d1(sample_digest_content, client=db, today=date(2026, 12, 31))

    assert db.query("SELECT * FROM usage_log").rows[0]["cost_usd"] == 4.5


def test_the_logged_cost_follows_the_day_it_is_priced_on(sample_digest_content) -> None:
    db = SqliteD1()
    sample_digest_content.usage.api_calls = 3
    sample_digest_content.usage.model = "gemini-3.6-flash"
    sample_digest_content.usage.input_tokens = 1_000_000
    sample_digest_content.usage.output_tokens = 1_000_000

    append_usage_d1(sample_digest_content, client=db, today=date(2027, 1, 1))

    assert db.query("SELECT * FROM usage_log").rows[0]["cost_usd"] == 9.0


def test_an_unpriced_model_omits_the_column_rather_than_breaking_the_insert(
    sample_digest_content,
) -> None:
    """`cost_usd` is NOT NULL DEFAULT 0, so a NULL here would fail the write."""
    db = SqliteD1()
    sample_digest_content.usage.api_calls = 3
    sample_digest_content.usage.model = "@cf/openai/gpt-oss-120b"

    append_usage_d1(sample_digest_content, client=db)

    row = db.query("SELECT * FROM usage_log").rows[0]
    assert row["cost_usd"] == 0
    assert row["model"] == "@cf/openai/gpt-oss-120b"  # what tells 0 from unknown


def test_usage_with_no_api_calls_is_not_logged(sample_digest_content) -> None:
    db = SqliteD1()
    sample_digest_content.usage.api_calls = 0

    append_usage_d1(sample_digest_content, client=db)

    assert db.query("SELECT * FROM usage_log").rows == []


def _config(tmp_path: Path, **store_kwargs) -> Config:
    cfg = make_config(store=StoreConfig(**store_kwargs))
    cfg.app.agent_vault.path = tmp_path
    return cfg


def test_build_store_defaults_to_the_sqlite_file(tmp_path: Path) -> None:
    assert isinstance(build_store(_config(tmp_path)), D1ArticleStore)


def test_build_store_returns_d1_when_selected(tmp_path: Path) -> None:
    cfg = _config(tmp_path, backend="d1", database_id="db", account_id="acct", api_token="tok")

    assert isinstance(build_store(cfg), D1ArticleStore)


def test_d1_credentials_are_required_before_a_run(tmp_path: Path) -> None:
    cfg = _config(tmp_path, backend="d1", account_id="acct", api_token="tok")

    with pytest.raises(ValueError, match="CYRIS_STORE_DATABASE_ID"):
        cfg.validate_required_keys()


def test_api_errors_surface_instead_of_returning_empty(monkeypatch) -> None:
    """A failed query must not look like an empty table — that would delete data."""
    client = D1Client(account_id="a", database_id="b", api_token="c")

    class Response:
        status_code = 200

        def json(self) -> dict:
            return {"success": False, "errors": [{"message": "no such table"}]}

    monkeypatch.setattr(client._http, "post", lambda *a, **k: Response())

    with pytest.raises(D1Error, match="no such table"):
        client.query("SELECT 1")


def test_a_rejected_statement_reports_what_d1_said(monkeypatch) -> None:
    """D1 puts the reason in a 400's body; raise_for_status would discard it, and
    `no such table: sources` is the difference between a fix and a guess."""
    client = D1Client(account_id="a", database_id="b", api_token="c")

    class Response:
        status_code = 400

        def json(self) -> dict:
            return {"errors": [{"message": "no such table: sources: SQLITE_ERROR"}]}

    monkeypatch.setattr(client._http, "post", lambda *a, **k: Response())

    with pytest.raises(D1Error, match="no such table: sources"):
        client.query("SELECT 1 FROM sources")


def test_a_client_error_is_not_retried(monkeypatch) -> None:
    """Repeating a malformed request only delays the diagnosis."""
    client = D1Client(account_id="a", database_id="b", api_token="c")
    calls = []

    class Response:
        status_code = 400

        def json(self) -> dict:
            return {"errors": [{"message": "bad request"}]}

    def post(*_a, **_k):
        calls.append(1)
        return Response()

    monkeypatch.setattr(client._http, "post", post)

    with pytest.raises(D1Error):
        client.query("SELECT 1")
    assert len(calls) == 1


D1_URL = "https://api.cloudflare.com/client/v4/accounts/a/d1/database/b/query"


def _d1_answer(status: int) -> httpx.Response:
    if status < 400:
        return httpx.Response(status, json={"success": True, "result": [{"results": []}]})
    return httpx.Response(status, json={"errors": [{"message": "refused"}]})


@respx.mock
def test_a_query_posts_its_params() -> None:
    route = respx.post(D1_URL).mock(return_value=_d1_answer(200))

    D1Client(account_id="a", database_id="b", api_token="c").query("SELECT ?, ?", [1, "x"])

    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == {
        "sql": "SELECT ?, ?",
        "params": [1, "x"],
    }


@respx.mock
def test_a_server_error_is_retried_and_a_client_error_is_not(monkeypatch) -> None:
    monkeypatch.setattr(d1, "RETRY_BACKOFF_SECONDS", 0)
    client = D1Client(account_id="a", database_id="b", api_token="c")

    answers = [_d1_answer(status) for status in (500, 200, 499, 200)]
    route = respx.post(D1_URL).mock(side_effect=answers)

    assert client.query("SELECT 1").rows == []
    assert route.call_count == 2
    # The highest 4xx is still the request's own fault, so it is not asked again.
    with pytest.raises(D1Error, match="HTTP 499"):
        client.query("SELECT 1")
    assert route.call_count == 3


def test_a_row_wider_than_half_the_budget_goes_alone() -> None:
    width = MAX_BOUND_PARAMS // 2 + 1

    assert chunk_rows(["a", "b", "c"], width) == [["a"], ["b"], ["c"]]


def _answering(monkeypatch, client: D1Client, statuses: list[int]) -> list[int]:
    """`client` answers each status in turn, then 200 with one row; returns the statuses sent."""
    sent: list[int] = []

    def post(*_a, **_k):
        status = statuses[len(sent)] if len(sent) < len(statuses) else 200
        sent.append(status)
        if status == 200:
            body = {"success": True, "result": [{"results": [{"one": 1}]}]}
        else:
            body = {"errors": [{"message": "internal error"}]}
        return httpx.Response(status, json=body, request=httpx.Request("POST", "https://d1.test"))

    monkeypatch.setattr(client._http, "post", post)
    return sent


def test_a_rate_limited_query_is_retried_with_the_backoff(monkeypatch) -> None:
    """A burst on the account draws a short-lived 429; one used to fail a whole run."""
    client = D1Client(account_id="a", database_id="b", api_token="c")
    sent = _answering(monkeypatch, client, [429, 429])
    sleeps: list[float] = []
    monkeypatch.setattr(d1.time, "sleep", sleeps.append)

    assert client.query("SELECT 1 AS one").rows == [{"one": 1}]
    assert sent == [429, 429, 200]
    assert sleeps == [d1.RETRY_BACKOFF_SECONDS * 1, d1.RETRY_BACKOFF_SECONDS * 2]


def test_a_rate_limit_that_lasts_is_raised_after_every_attempt(monkeypatch) -> None:
    client = D1Client(account_id="a", database_id="b", api_token="c")
    sent = _answering(monkeypatch, client, [429] * d1.MAX_ATTEMPTS)
    monkeypatch.setattr(d1.time, "sleep", lambda _s: None)

    with pytest.raises(D1Error, match=f"after {d1.MAX_ATTEMPTS} attempts.*HTTP 429"):
        client.query("SELECT 1")
    assert sent == [429] * d1.MAX_ATTEMPTS


def test_scores_survive_a_batch_past_d1s_compound_select_ceiling() -> None:
    """A scoring run of more than five articles must still write every score.

    `update_scores` batched its rows as `SELECT ? UNION ALL SELECT ?`, and D1
    caps a compound SELECT at five terms. The D1Error escaped `score_in_batches`
    before the tag write, so every run lost both its scores and its tags to
    run_digest's "Scoring failed; continuing without scores".
    """
    store = D1ArticleStore(CompoundSelectLimitedD1())
    urls = [f"https://example.com/{n}" for n in range(12)]
    store.save([_article(url, n) for n, url in enumerate(urls)])

    # The scores themselves are the receipt: a count would pass with the wrong values.
    store.update_scores({url: (float(n), "en") for n, url in enumerate(urls)})

    stored = {a.url: a.score for a in store.list_articles(state=None, limit=100)}
    assert [stored[url] for url in urls] == [float(n) for n in range(len(urls))]


def test_no_test_patches_d1client_dunder_new() -> None:
    """Patching `D1Client.__new__` leaves the class broken for every later test.

    `D1Client` defines no `__new__`, so monkeypatch's undo does not remove the
    patch — it writes `object.__new__` on as a real class attribute, and
    `D1Client(account_id=..., ...)` then raises "object.__new__() takes exactly
    one argument". The failure lands in whatever unrelated test runs next, which
    is how it went unnoticed. Patch the name instead.
    """
    pattern = "D1Client." + "__new__"  # split so this file is not its own offender
    offenders = [
        f"{path.name}:{n}"
        for path in sorted(Path("tests").glob("*.py"))
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if pattern in line and "setattr" in line
    ]

    assert offenders == []


def test_a_saved_lane_is_stored_as_its_word_in_source_lane() -> None:
    db = SqliteD1()
    store = D1ArticleStore(db)
    article = _article("https://example.com/read")
    store.save([article.model_copy(update={"source_lane": Lane.READ})])

    rows = db.query("SELECT source_lane FROM stored_articles").rows

    assert [r["source_lane"] for r in rows] == ["read"]


def test_stored_articles_has_source_lane_and_no_source_tier() -> None:  # legacy-tier
    columns = {r["name"] for r in SqliteD1().query("PRAGMA table_info('stored_articles')").rows}

    assert "source_lane" in columns
    assert "source_tier" not in columns  # legacy-tier


def test_a_listed_article_reads_its_lane_back() -> None:
    store = D1ArticleStore(SqliteD1())
    store.save([_article("https://example.com/read").model_copy(update={"source_lane": Lane.READ})])

    [listed] = store.list_articles(state=None, limit=10)

    assert listed.source_lane == Lane.READ


SAVED_AT = datetime(2026, 11, 27, 8, tzinfo=UTC)


def _urls(n: int) -> list[str]:
    return [f"https://a.test/{i:03d}" for i in range(n)]


def test_nothing_to_save_or_update_reports_nothing(store: D1ArticleStore) -> None:
    result = store.save([])

    assert (result.saved_count, result.skipped_count) == (0, 0)
    assert store.update_states({}, "2026-11-27") == 0


def test_a_partly_held_batch_counts_its_skips(store: D1ArticleStore) -> None:
    store.save([_article("https://a.test/held")], now=SAVED_AT)

    result = store.save(
        [_article(u, i) for i, u in enumerate(["https://a.test/held", *_urls(2)])], now=SAVED_AT
    )

    assert (result.saved_count, result.skipped_count) == (2, 1)


def test_every_url_past_the_first_batch_is_reached(store: D1ArticleStore) -> None:
    urls = _urls(100)
    store.save([_article(u, i) for i, u in enumerate(urls)], now=SAVED_AT)

    assert len(store.get_by_urls(urls)) == 100
    verdicts = {u: (ArticleState.ACCEPTED, None) for u in urls}
    assert store.update_states(verdicts, "2026-11-27") == 100
    assert store.update_triage_timestamp(urls, SAVED_AT) == 100
    assert store.record_verdicts(accepted=[], rejected=urls, at=SAVED_AT) == 100
    assert {a.state for a in store.get_by_urls(urls)} == {ArticleState.REJECTED}


@pytest.mark.parametrize(
    ("state", "stamped"),
    [(ArticleState.ACCEPTED, True), (ArticleState.REJECTED, True), (ArticleState.PENDING, False)],
)
def test_only_undoing_to_pending_clears_the_human_stamp(
    store: D1ArticleStore, state: ArticleState, stamped: bool
) -> None:
    url = "https://a.test/voted"
    store.save([_article(url)], now=SAVED_AT)
    store.record_verdicts(accepted=[url], rejected=[], at=SAVED_AT)

    assert store.update_article_state(url, state, reason="not_interested")

    (row,) = store.get_by_urls([url])
    assert (row.triaged_at is not None) is stamped


def test_scores_are_written_within_the_parameter_budget() -> None:
    store = D1ArticleStore(BoundParamsLimitedD1())
    # One row per parameter the budget allows: every writer binding a row's worth must chunk.
    urls = _urls(MAX_BOUND_PARAMS)
    store.save([_article(u, i) for i, u in enumerate(urls)], now=SAVED_AT)

    assert store.update_scores({u: (0.5, "en") for u in urls}) == MAX_BOUND_PARAMS


def test_the_default_listing_is_newest_first(store: D1ArticleStore) -> None:
    store.save([_article("https://a.test/old", 1)], now=SAVED_AT - timedelta(days=1))
    store.save([_article("https://a.test/new", 2)], now=SAVED_AT)

    assert [a.url for a in store.list_articles()] == ["https://a.test/new", "https://a.test/old"]


# ---- one POST a call: D1's batch, as a throwaway database answered it on 2026-12-08 ----

T = datetime(2026, 12, 8, tzinfo=UTC)
SAVED = [f"https://example.com/saved/{i}" for i in range(120)]
TOPIC_IDS = [f"t{i}" for i in range(len(SAVED))]


@pytest.fixture
def rest(monkeypatch) -> D1Rest:
    monkeypatch.setattr(d1, "RETRY_BACKOFF_SECONDS", 0)
    return D1Rest()


def _seed(db) -> None:
    """120 stored articles, each the one member of its own tagged topic."""
    articles = [
        _article(url, i).model_copy(update={"published_at": T}) for i, url in enumerate(SAVED)
    ]
    D1ArticleStore(db).save(articles, now=T)
    D1TopicStore(db).save_topics(
        "2026-12-07",
        "morning",
        [
            TopicRecord(
                id=tid, name=tid, urls=[url], tags=[TopicTag(tag="x", kind=TopicKind.ENTITY)]
            )
            for tid, url in zip(TOPIC_IDS, SAVED, strict=True)
        ],
        T,
    )


def test_a_batch_is_one_post_answering_each_statement_in_order(rest: D1Rest) -> None:
    results = rest.client().batch([("SELECT ? AS n", [1]), ("SELECT ? AS n, ? AS m", [2, 3])])

    assert [r.rows for r in results] == [[{"n": 1}], [{"n": 2, "m": 3}]]
    assert rest.posts == [
        {
            "batch": [
                {"sql": "SELECT ? AS n", "params": [1]},
                {"sql": "SELECT ? AS n, ? AS m", "params": [2, 3]},
            ]
        }
    ]


def test_a_batch_past_the_byte_budget_goes_in_several_posts_in_order(
    rest: D1Rest, monkeypatch
) -> None:
    monkeypatch.setattr(d1, "MAX_BATCH_BYTES", 250)
    statements = [("SELECT ? AS n", [str(i) * 60]) for i in range(5)]

    results = rest.client().batch(statements)

    assert [r.rows for r in results] == [[{"n": params[0]}] for _, params in statements]
    assert len(rest.posts) == 3
    assert [s for post in rest.posts for s in post["batch"]] == [
        {"sql": sql, "params": params} for sql, params in statements
    ]
    assert all(len(json.dumps(post["batch"])) <= 250 for post in rest.posts)


def test_an_empty_batch_sends_nothing(rest: D1Rest) -> None:
    assert rest.client().batch([]) == []
    assert rest.posts == []


def test_a_refused_batch_raises_what_d1_said_and_is_not_retried(rest: D1Rest) -> None:
    write = "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"

    with pytest.raises(D1Error, match="no such table"):
        rest.client().batch([(write, ["k", "1", "t"]), ("SELECT * FROM nowhere", [])])

    assert len(rest.posts) == 1
    assert rest.query("SELECT COUNT(*) AS n FROM settings").rows == [{"n": 0}]


@respx.mock
def test_an_answer_short_of_a_statement_is_an_error_not_an_empty_result() -> None:
    route = respx.post(D1_URL).mock(return_value=_d1_answer(200))
    client = D1Client(account_id="a", database_id="b", api_token="c")

    with pytest.raises(D1Error, match="2 statements"):
        client.batch([("SELECT 1", []), ("SELECT 2", [])])
    assert route.call_count == 1


WRITES = {
    "save": lambda db: D1ArticleStore(db).save(
        [_article(f"https://example.com/new/{i}", i) for i in range(50)], now=T
    ),
    "story save": lambda db: D1StoryStore(db).save(
        "2026-12-08",
        "morning",
        [StoryRecord(id=f"s{i}", heading="H", urls=SAVED[i * 10 : i * 10 + 10]) for i in range(12)],
    ),
    "topic save": lambda db: D1TopicStore(db).save_topics(
        "2026-12-08",
        "morning",
        [
            TopicRecord(
                id=f"n{i}",
                name="N",
                urls=SAVED[i * 10 : i * 10 + 10],
                tags=[TopicTag(tag=f"tag{i}", kind=TopicKind.ENTITY)],
            )
            for i in range(12)
        ],
        T,
    ),
    "update_states": lambda db: D1ArticleStore(db).update_states(
        {
            url: (ArticleState.ACCEPTED, None) if i % 2 else (ArticleState.REJECTED, "filtered")
            for i, url in enumerate(SAVED)
        },
        "2026-12-08",
    ),
    "record_verdicts": lambda db: D1ArticleStore(db).record_verdicts(
        accepted=SAVED[:100], rejected=SAVED[100:], at=T
    ),
}


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_each_write_is_one_post_however_many_statements_it_takes(rest: D1Rest, write) -> None:
    _seed(rest)

    write(rest.client())

    assert len(rest.posts) == 1


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_a_write_resent_after_its_answer_was_lost_leaves_what_one_post_leaves(
    rest: D1Rest, write
) -> None:
    """The retry sends the whole batch again after D1 already committed it.

    So every statement a write batches must leave the same rows when it runs twice.
    """
    _seed(rest)
    rest.lose_next_answer()

    write(rest.client())

    first, resent = rest.posts
    assert resent == first
    once = D1Rest()
    _seed(once)
    once.execute(first)
    assert rest.dump() == once.dump()


READS = {
    "get_by_urls": (lambda db: D1ArticleStore(db).get_by_urls(SAVED), 1),
    "topics_of_urls": (lambda db: D1TopicStore(db).topics_of_urls(SAVED), 1),
    # The topics, then their tags.
    "topics_by_ids": (lambda db: D1TopicStore(db).topics_by_ids(TOPIC_IDS), 2),
    "recent_topics": (lambda db: D1TopicStore(db).recent_topics(T - timedelta(days=1), T), 2),
}


@pytest.mark.parametrize(("read", "posts"), READS.values(), ids=READS)
def test_a_list_of_any_length_is_read_without_chunks(rest: D1Rest, read, posts: int) -> None:
    _seed(rest)

    found = read(rest.client())

    assert len(found) == len(SAVED)
    assert len(rest.posts) == posts
