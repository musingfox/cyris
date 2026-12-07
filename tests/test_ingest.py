"""The local edition's hourly ingest: the article store is the RSS buffer.

A feed holds only a few hours of entries, so a digest that polls only at digest time
misses what a busy feed published and dropped in between (ADR-0001). `cyris ingest`
polls and stores without scoring or publishing; the digest reads the store's window
by `first_seen_at`, so what an earlier hour stored reaches it.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeLLM, SqliteD1, make_config, seeded_sqlite
from typer.testing import CliRunner

from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.local_d1 import LocalD1Client
from cyris.adapters.store.source_store import D1SourceStore
from cyris.bootstrap import Deps
from cyris.config import AgentVaultConfig
from cyris.domain.models import Article, ArticleState, Lane, SourceConfig
from cyris.entrypoints.cli import app
from cyris.service_layer.ingest import ingest
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration


class FakeSource:
    def __init__(self, articles: list[Article]) -> None:
        self.articles = articles

    async def fetch_articles(self, **kwargs) -> list[Article]:
        return self.articles

    async def health_check(self) -> bool:
        return True


class WindowedSource(FakeSource):
    """A feed that holds what it is asked for: only what was published inside [after, before)."""

    def __init__(self, articles: list[Article]) -> None:
        super().__init__(articles)
        self.asked: list[tuple[datetime, datetime]] = []

    async def fetch_articles(self, *, after: datetime, before: datetime, **kwargs) -> list[Article]:
        self.asked.append((after, before))
        return [a for a in self.articles if after <= a.published_at < before]


class BrokenSource:
    async def fetch_articles(self, **kwargs) -> list[Article]:
        raise RuntimeError("feed host down")

    async def health_check(self) -> bool:
        return False


def article(n: int) -> Article:
    return Article(
        id=n,
        title=f"Follow-lane story {n}",
        url=f"https://example.com/{n}",
        content=f"Body of story {n}.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="Blog",
        source_lane=Lane.FOLLOW,
        source_tags=[],
    )


def aged(n: int, days: int) -> Article:
    return article(n).model_copy(update={"published_at": datetime.now(UTC) - timedelta(days=days)})


def config(tmp_path: Path):
    vault = tmp_path / "agent-vault"
    vault.mkdir(exist_ok=True)
    return make_config(agent_vault=AgentVaultConfig(path=vault))


async def test_ingest_stores_pending_rows_and_calls_nothing_else(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    store = D1ArticleStore(SqliteD1())

    report = await ingest(cfg, store, [FakeSource([article(1), article(2)])])

    assert (report.status, report.fetched, report.saved, report.failed_sources) == (
        "ok",
        2,
        2,
        [],
    )
    rows = store.load_by_time_range(
        start=datetime.now(UTC) - timedelta(days=1), end=datetime.now(UTC) + timedelta(minutes=1)
    )
    assert {r.url: r.state for r in rows} == {
        "https://example.com/1": ArticleState.PENDING,
        "https://example.com/2": ArticleState.PENDING,
    }


async def test_a_second_ingest_of_the_same_feed_saves_nothing(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    store = D1ArticleStore(SqliteD1())
    source = FakeSource([article(1)])

    await ingest(cfg, store, [source])
    again = await ingest(cfg, store, [source])

    assert (again.saved, again.skipped) == (0, 1)


async def test_ingest_asks_the_feed_for_the_last_eight_days_by_default(tmp_path: Path) -> None:
    """The rss Worker's buffer keeps 8 days (workers/rss/src/buffer.js RETENTION_DAYS)."""
    source = WindowedSource([])

    await ingest(config(tmp_path), D1ArticleStore(SqliteD1()), [source])

    [(after, before)] = source.asked
    assert before - after == timedelta(days=8)


async def test_ingest_asks_the_feed_for_the_days_the_setting_names(tmp_path: Path) -> None:
    source = WindowedSource([])
    cfg = make_config(general={"ingest_window_days": 3})

    await ingest(cfg, D1ArticleStore(SqliteD1()), [source])

    [(after, before)] = source.asked
    assert before - after == timedelta(days=3)


async def test_an_article_a_machine_off_for_days_missed_is_stored_once(tmp_path: Path) -> None:
    """Off for three days, the feed still holds the article: the next ingest takes it, and the
    one after it, over the same feed, adds nothing."""
    store = D1ArticleStore(SqliteD1())
    source = WindowedSource([aged(1, days=3)])

    first = await ingest(config(tmp_path), store, [source])
    again = await ingest(config(tmp_path), store, [source])

    assert (first.saved, again.saved, again.skipped) == (1, 0, 1)
    assert sum(store.count_by_state().values()) == 1


async def test_an_ingest_that_fetches_nothing_saves_and_skips_nothing(tmp_path: Path) -> None:
    report = await ingest(config(tmp_path), D1ArticleStore(SqliteD1()), [FakeSource([])])

    assert (report.status, report.fetched, report.saved, report.skipped) == ("ok", 0, 0, 0)


async def test_a_failed_fetch_is_an_ingest_status_of_its_own(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = config(tmp_path)

    with caplog.at_level(logging.INFO, logger="cyris.service_layer.ingest"):
        report = await ingest(cfg, D1ArticleStore(SqliteD1()), [BrokenSource()])

    assert (report.status, report.failed_sources) == ("failed", ["BrokenSource"])
    events = [
        json.loads(r.getMessage().split(" ", 1)[1])
        for r in caplog.records
        if r.getMessage().startswith("ingest_summary ")
    ]
    assert [e["event"] for e in events] == ["ingest_summary"]
    assert events[0]["status"] == "failed"


@pytest.mark.parametrize(
    "at_digest_time", [[article(2)], []], ids=["feed-has-others", "feed-empty"]
)
async def test_what_an_earlier_hour_stored_reaches_the_digest(
    tmp_path: Path, at_digest_time: list[Article]
) -> None:
    """The feed dropped story 1 before the digest hour; the digest still carries it."""
    cfg = config(tmp_path)
    store = D1ArticleStore(SqliteD1())
    await ingest(cfg, store, [FakeSource([article(1)])])

    html_dir = tmp_path / "html"

    async def no_discord(*args, **kwargs):
        return {"status": "skipped"}

    deps = Deps(
        cfg=cfg,
        store=store,
        llm=FakeLLM([]),
        fetch_sources=[FakeSource(at_digest_time)],
        html_writer=HtmlDigestWriter(html_dir),
        sync_promotions=None,
        log_usage=lambda content: None,
        send_discord=no_discord,
    )
    report = await run_digest(deps, RunOptions(period="morning"))

    assert report.status == "ok"
    page = next(html_dir.glob("*-morning.html")).read_text()
    assert "https://example.com/1" in page
    assert all(a.url in page for a in at_digest_time)


def write_config(tmp_path: Path, **settings) -> tuple[Path, Path]:
    state = tmp_path / "cyris.sqlite3"
    blog = SourceConfig(name="Blog", url="https://example.com/feed")
    D1SourceStore(seeded_sqlite(state, **settings)).upsert(blog)
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(
        f'[store]\nsqlite_path = "{state}"\n\n[agent_vault]\npath = "{tmp_path / "vault"}"\n'
    )
    return config_path, tmp_path / "sources.yaml"


def test_cli_stores_what_the_feed_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path, sources_path = write_config(tmp_path)
    monkeypatch.setattr(
        "cyris.bootstrap.build_rss_source", lambda cfg, **_: FakeSource([article(1)])
    )

    result = CliRunner().invoke(
        app, ["ingest", "--config", str(config_path), "--sources", str(sources_path)]
    )

    assert result.exit_code == 0, result.output
    assert "Stored 1 new article" in result.output
    assert (
        sum(D1ArticleStore(LocalD1Client(tmp_path / "cyris.sqlite3")).count_by_state().values())
        == 1
    )


def test_cli_polls_without_the_llm_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path, sources_path = write_config(
        tmp_path,
        **{"llm_provider.provider": "anthropic", "llm_provider.model": "claude-haiku-5-5"},
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        "cyris.bootstrap.build_rss_source", lambda cfg, **_: FakeSource([article(1)])
    )

    result = CliRunner().invoke(
        app, ["ingest", "--config", str(config_path), "--sources", str(sources_path)]
    )

    assert result.exit_code == 0, result.output
    assert "Stored 1 new article" in result.output
