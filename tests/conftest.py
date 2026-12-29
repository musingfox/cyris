"""Shared test fixtures for Cyris."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import SqliteD1

from cyris.domain.models import (
    Article,
    DigestContent,
    DigestItem,
    DigestSection,
    Lane,
    SourceConfig,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _clear_b_grade_env(monkeypatch, tmp_path_factory):
    from cyris.config import B_GRADE_ENV_VARS, LOCAL_B_GRADE_ENV_VARS

    for name in (*B_GRADE_ENV_VARS.values(), *LOCAL_B_GRADE_ENV_VARS.values()):
        monkeypatch.delenv(name, raising=False)
    # The default backend opens `state/` beside the config, or in the working directory,
    # which is this repo. A test about the default path deletes this variable first.
    scratch = tmp_path_factory.mktemp("store") / "cyris.sqlite3"
    monkeypatch.setenv("CYRIS_STORE_SQLITE_PATH", str(scratch))


@pytest.fixture(autouse=True)
def _close_sqlite_connections(monkeypatch: pytest.MonkeyPatch):
    """Close every sqlite connection a test opened once the test is over.

    `SqliteD1`, `LocalD1Client` and a test's own `sqlite3.connect` all look the function up
    when they are called, so one wrapper sees them all. A connection nobody closes is a
    ResourceWarning (`unclosed database`) when it is collected, hundreds of lines per run.
    """
    connect = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def tracking_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracking_connect)
    yield
    for conn in opened:
        conn.close()


@pytest.fixture
def backoff_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The LLM clients back off in real seconds; record each delay instead of waiting it."""
    delays: list[float] = []

    async def record(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("asyncio.sleep", record)
    return delays


@pytest.fixture
def d1(monkeypatch: pytest.MonkeyPatch) -> SqliteD1:
    """A D1 deployment whose database is local sqlite with the schema applied.

    Patched by name, where `build_d1_client` constructs it (see test_doctor).
    """
    db = SqliteD1()
    monkeypatch.setattr("cyris.adapters.store.d1.D1Client", lambda **_kw: db)
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    monkeypatch.setenv("CYRIS_STORE_DATABASE_ID", "db")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    return db


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture
def sample_sources() -> dict[str, SourceConfig]:
    return {
        "TechCrunch": SourceConfig(
            name="TechCrunch",
            url="https://techcrunch.com/feed/",
            lane=Lane.SKIM,
            tags=["tech", "startup"],
        ),
        "Reuters - World": SourceConfig(
            name="Reuters - World",
            url="https://www.reutersagency.com/feed/",
            lane=Lane.SKIM,
            tags=["international", "news"],
        ),
        "Stratechery": SourceConfig(
            name="Stratechery",
            url="https://stratechery.com/feed/",
            lane=Lane.READ,
            tags=["tech", "business-strategy"],
        ),
    }


@pytest.fixture
def sample_filter_articles() -> list[Article]:
    return [
        Article(
            id=101,
            title="Apple Vision Pro 2 announced at $2499",
            url="https://techcrunch.com/2026/03/16/apple-vision-pro-2",
            content="Apple announced the second generation Vision Pro today.",
            published_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
            source_name="TechCrunch",
            source_lane=Lane.SKIM,
            source_tags=["tech", "startup"],
        ),
        Article(
            id=102,
            title="TSMC Arizona Phase 2 delayed by 6 months",
            url="https://reuters.com/2026/03/16/tsmc-arizona",
            content="TSMC confirmed that its Arizona Phase 2 expansion has been delayed.",
            published_at=datetime(2026, 3, 16, 8, 30, tzinfo=UTC),
            source_name="Reuters - World",
            source_lane=Lane.SKIM,
            source_tags=["international", "news"],
        ),
    ]


@pytest.fixture
def sample_summarize_articles() -> list[Article]:
    return [
        Article(
            id=103,
            title="Weekly tech trends: AI regulation momentum",
            url="https://stratechery.com/2026/03/16/weekly-trends",
            content="Ben Thompson analyzes the growing momentum behind AI regulation.",
            author="Ben Thompson",
            published_at=datetime(2026, 3, 16, 7, 0, tzinfo=UTC),
            source_name="Stratechery",
            source_lane=Lane.READ,
            source_tags=["tech", "business-strategy"],
        ),
    ]


@pytest.fixture
def sample_digest_content() -> DigestContent:
    return DigestContent(
        date="2026-03-16",
        period="morning",
        sources_processed=3,
        articles_received=10,
        articles_included=3,
        thematic_summaries=[
            DigestSection(
                heading="AI 產業本週動態",
                items=[
                    DigestItem(
                        title="AI regulation momentum",
                        summary="歐盟 AI 法案執行力度加強，科技公司面臨新的合規挑戰。",
                        sources=["Stratechery"],
                        urls=["https://stratechery.com/2026/03/16/weekly-trends"],
                    ),
                ],
            ),
        ],
        filtered_headlines=[
            DigestItem(
                title="Apple Vision Pro 第二代發表",
                summary="價格降至 $2499，新增企業功能",
                sources=["TechCrunch"],
                urls=["https://techcrunch.com/2026/03/16/apple-vision-pro-2"],
            ),
            DigestItem(
                title="台積電亞利桑那廠延期六個月",
                summary="Phase 2 因人力問題延後",
                sources=["Reuters"],
                urls=["https://reuters.com/2026/03/16/tsmc-arizona"],
            ),
        ],
    )
