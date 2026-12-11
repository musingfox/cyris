"""End-to-end tests for Cyris workflows."""

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx
import yaml
from fakes import seeded_sqlite
from typer.testing import CliRunner

from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.local_d1 import LocalD1Client
from cyris.adapters.store.source_store import D1SourceStore
from cyris.config import SourcesConfig
from cyris.domain.models import Article, ArticleState, Lane
from cyris.entrypoints.cli import app
from cyris.service_layer.prompts import FILTER_SYSTEM, SCORING_SYSTEM, SUMMARIZE_SYSTEM

pytestmark = pytest.mark.integration

runner = CliRunner()


def _make_claude_response(text: str, input_tokens: int = 100, output_tokens: int = 50):
    """Create a mock anthropic Message response."""
    mock_resp = MagicMock()
    mock_resp.content = [MagicMock(text=text)]
    mock_resp.usage = MagicMock(input_tokens=input_tokens, output_tokens=output_tokens)
    return mock_resp


def _feed(items: list[dict]) -> bytes:
    """Render a minimal RSS 2.0 document RssSource can parse."""
    entries = "".join(
        f"<item><guid>{i['id']}</guid><title>{i['title']}</title>"
        f"<link>{i['url']}</link><description>{i['content']}</description>"
        f"<pubDate>{format_datetime(i['published_at'])}</pubDate></item>"
        for i in items
    )
    return f"<rss version='2.0'><channel>{entries}</channel></rss>".encode()


def _patch_feeds(by_url: dict[str, list[dict]]):
    """Patch the one adapter seam RssSource fetches through: HttpClient.get."""

    async def get(self, url: str, **kwargs):
        resp = MagicMock()
        resp.content = _feed(by_url.get(url, []))
        resp.raise_for_status = MagicMock()
        return resp

    return patch("cyris.adapters.fetch.rss_source.HttpClient.get", new=get)


@pytest.fixture
def e2e_config(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """Create minimal config files and directories for E2E tests."""
    # Create cyris.toml
    state = tmp_path / "state.sqlite3"
    toml_content = f'''
[html_output]
enabled = true
output_dir = "{tmp_path / "html"}"

[agent_vault]
path = "{tmp_path / "agent-vault"}"

[store]
sqlite_path = "{state}"
'''
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(toml_content)

    # Create sources.yaml
    sources_content = """
sources:
  - name: "TechCrunch"
    url: "https://techcrunch.com/feed/"
    lane: skim
    tags: [tech, startup]
  - name: "Reuters"
    url: "https://reuters.com/feed/"
    lane: skim
    tags: [international, news]
  - name: "Stratechery"
    url: "https://stratechery.com/feed/"
    lane: read
    tags: [tech, business-strategy]
"""
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(sources_content)

    # What the wizard leaves in the file: the settings and the sources.
    client = seeded_sqlite(state, **{"general.digest_window_hours": 12})
    for source in SourcesConfig.model_validate(yaml.safe_load(sources_content)).sources:
        D1SourceStore(client).upsert(source)

    html_dir = tmp_path / "html"

    return config_path, sources_path, html_dir, state


class TestRunPipelineE2E:
    """E2E tests for run CLI command (full pipeline)."""

    def test_run_happy_path(self, e2e_config: tuple[Path, Path, Path, Path]) -> None:
        """Test full run pipeline with mocked external services."""
        config_path, sources_path, html_dir, state = e2e_config

        # Real clock throughout: run_digest must pick up articles saved within
        # the same run (regression coverage for the reload end bound).
        now = datetime.now(UTC) - timedelta(hours=1)
        feeds = {
            "https://reuters.com/feed/": [
                {
                    "id": "101",
                    "title": "Breaking News Story 1",
                    "url": "https://reuters.com/article1",
                    "content": "First breaking news content",
                    "published_at": now,
                },
                {
                    "id": "102",
                    "title": "Breaking News Story 2",
                    "url": "https://reuters.com/article2",
                    "content": "Second breaking news content",
                    "published_at": now,
                },
            ],
            "https://stratechery.com/feed/": [
                {
                    "id": "103",
                    "title": "Weekly Tech Trends",
                    "url": "https://stratechery.com/weekly",
                    "content": "Deep analysis of tech trends",
                    "published_at": now,
                },
            ],
        }

        with _patch_feeds(feeds), respx.mock:
            # Every article is a teaser, so the run asks for each one's page once;
            # a 404 keeps the feed's text.
            pages = respx.get(url__regex=r"https://(reuters|stratechery)\.com/.+").mock(
                return_value=httpx.Response(404)
            )
            # Mock Claude API for the filter: both news articles are one new topic
            filter_response = _make_claude_response(
                json.dumps(
                    {
                        "selected": [
                            {
                                "id": str(i),
                                "title": "Breaking News",
                                "source": "Reuters",
                                "topic_id": None,
                                "topic_name": "Breaking News Topic",
                                "tags": [{"tag": "news", "kind": "domain"}],
                            }
                            for i in (0, 1)
                        ],
                    }
                )
            )

            # Mock Claude API for summarize
            summarize_response = _make_claude_response(
                json.dumps(
                    {
                        "sections": [
                            {
                                "heading": "Tech Analysis",
                                "summary": "Weekly technology trends and insights",
                                "articles": [
                                    {
                                        "id": "0",
                                        "title": "Weekly Tech Trends",
                                        "source": "Stratechery",
                                    }
                                ],
                            }
                        ]
                    }
                )
            )

            # Mock Claude API for scoring (article 103 is the only non-news scorable)
            score_response = _make_claude_response(
                json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]})
            )

            # All LLM calls go through the single AnthropicClient adapter. Each is answered by
            # its system prompt, not its place: summarize and the filter run beside each other.
            responses = {
                SCORING_SYSTEM: score_response,
                FILTER_SYSTEM: filter_response,
                SUMMARIZE_SYSTEM: summarize_response,
            }
            by_opening = {base.split("\n", 1)[0]: r for base, r in responses.items()}

            def answer(*, system, **_kwargs):
                return by_opening[system.split("\n", 1)[0]]

            with patch("cyris.adapters.anthropic_client.anthropic.AsyncAnthropic") as mock_llm_cls:
                mock_llm_client = AsyncMock()
                mock_llm_client.messages.create = AsyncMock(side_effect=answer)
                mock_llm_cls.return_value = mock_llm_client

                # Run full pipeline
                result = runner.invoke(
                    app,
                    [
                        "run",
                        "--config",
                        str(config_path),
                        "--sources",
                        str(sources_path),
                    ],
                )

        # Assertions
        assert result.exit_code == 0, f"Run failed: {result.stdout}"
        assert pages.call_count == 3
        assert "HTML digest written to" in result.stdout

        # Verify digest file exists (date comes from the real clock)
        digest_files = [p for p in html_dir.glob("*-morning.html") if "raw" not in p.name]
        assert len(digest_files) == 1, f"Expected one digest, found {digest_files}"

        # Verify digest content: the read-lane article reaches the page
        digest_content = digest_files[0].read_text()
        assert "Weekly Tech Trends" in digest_content

        # Verify article store was updated
        store = D1ArticleStore(LocalD1Client(state))
        articles = store.list_articles(limit=10)
        assert len(articles) == 3

    def test_run_no_articles(self, e2e_config: tuple[Path, Path, Path, Path]) -> None:
        """Test run command when no articles are found."""
        config_path, sources_path, html_dir, _state = e2e_config

        with _patch_feeds({}):
            # Run full pipeline
            result = runner.invoke(
                app,
                ["run", "--config", str(config_path), "--sources", str(sources_path)],
            )

        # Assertions
        assert result.exit_code == 0
        assert "No articles found" in result.stdout


class TestArticlesLifecycleE2E:
    """E2E tests for articles lifecycle commands."""

    @pytest.fixture
    def articles_config(self, tmp_path: Path) -> tuple[Path, Path, D1ArticleStore]:
        """Create config and store with test articles."""
        # Create config files
        state = tmp_path / "state.sqlite3"
        toml_content = f'''
[llm_provider]
api_key = "test"

[agent_vault]
path = "{tmp_path / "agent-vault"}"

[store]
sqlite_path = "{state}"
'''
        config_path = tmp_path / "cyris.toml"
        config_path.write_text(toml_content)
        sources_path = tmp_path / "sources.yaml"
        sources_path.write_text("sources: []")

        # Create store with articles
        store = D1ArticleStore(seeded_sqlite(state))
        now = datetime.now(UTC)
        articles = [
            Article(
                id=1,
                title="Test Article 1",
                url="https://example.com/1",
                content="Content 1",
                published_at=now,
                source_name="Source A",
                source_lane=Lane.SKIM,
            ),
            Article(
                id=2,
                title="Test Article 2",
                url="https://example.com/2",
                content="Content 2",
                published_at=now,
                source_name="Source B",
                source_lane=Lane.READ,
            ),
            Article(
                id=3,
                title="Test Article 3",
                url="https://example.com/3",
                content="Content 3",
                published_at=now,
                source_name="Source C",
                source_lane=Lane.SKIM,
            ),
        ]
        store.save(articles, now=now)

        return config_path, sources_path, store

    def test_accept_lifecycle(self, articles_config: tuple[Path, Path, D1ArticleStore]) -> None:
        """Accepting by URL marks the rows accepted and human-stamped."""
        config_path, sources_path, store = articles_config

        # Step 1: Accept 2 articles
        result = runner.invoke(
            app,
            [
                "articles",
                "accept",
                "https://example.com/1",
                "https://example.com/2",
                "--config",
                str(config_path),
                "--sources",
                str(sources_path),
            ],
        )
        assert result.exit_code == 0
        assert "2" in result.stdout

        # Step 2: both rows are accepted, and stamped as a human decision
        for url in ("https://example.com/1", "https://example.com/2"):
            row = store.get_by_urls([url])[0]
            assert row.state == ArticleState.ACCEPTED
            assert row.triaged_at is not None
