"""Direct tests for the run_digest use case."""

import asyncio
import hashlib
import json
import re
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from fakes import FakeLLM, SqliteD1, keep_sources, make_config
from pydantic import ValidationError

from cyris.adapters.clef import ClefClient, ClefError
from cyris.adapters.fetch import article_page
from cyris.adapters.fetch.rss_worker_source import CloudflareRssSource
from cyris.adapters.mail import send_alert_mail
from cyris.adapters.notify import send_discord_alert
from cyris.adapters.output.html_digest import FAVICON, HtmlDigestWriter
from cyris.adapters.output.usage_log import usage_record
from cyris.adapters.promotions import sync_promotions
from cyris.adapters.run_alert import alert_message
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.digests import D1DigestStore
from cyris.adapters.store.topics import D1TopicStore
from cyris.bootstrap import Deps
from cyris.config import (
    AgentVaultConfig,
    HtmlOutputConfig,
    SourceConfig,
)
from cyris.domain.models import (
    NO_LLM_MODEL,
    Article,
    ArticleState,
    DigestContent,
    DigestItem,
    DigestSection,
    Lane,
    StoredArticle,
    TopicVote,
    UsageStats,
)
from cyris.domain.topics import topic_id
from cyris.service_layer import run_digest as run_digest_module
from cyris.service_layer.ports import EmbeddingRejectedError, LLMResponse, NoulAnswer
from cyris.service_layer.prompts import (
    FILTER_SYSTEM,
    SAND_LINE_SYSTEM,
    SCORING_SYSTEM,
    SUMMARIZE_SYSTEM,
)
from cyris.service_layer.run_digest import RunOptions, _render_site, run_digest
from cyris.utils import timezone as timezone_module
from cyris.utils.timezone import now_in_timezone

pytestmark = pytest.mark.integration


class FakeSource:
    """In-memory FetchSource."""

    def __init__(self, articles: list[Article]) -> None:
        self._articles = articles

    async def fetch_articles(self, **kwargs) -> list[Article]:
        return self._articles

    async def health_check(self) -> bool:
        return True


def make_deps(
    tmp_path: Path,
    llm: FakeLLM,
    source: FakeSource,
    *,
    discord_contents: list | None = None,
    discord_degraded: list | None = None,
) -> tuple[Deps, list]:
    html_dir = tmp_path / "html"
    agent_vault = tmp_path / "agent-vault"
    agent_vault.mkdir(parents=True)

    cfg = make_config(agent_vault=AgentVaultConfig(path=agent_vault))

    notifications: list[str] = []

    async def fake_discord(
        webhook_url, content, digest_url="", publish_failed=False, degraded=False
    ):
        notifications.append("discord")
        if discord_contents is not None:
            discord_contents.append(content)
        if discord_degraded is not None:
            discord_degraded.append(degraded)

    deps = Deps(
        cfg=cfg,
        store=D1ArticleStore(SqliteD1()),
        llm=llm,
        fetch_sources=[source],
        html_writer=HtmlDigestWriter(html_dir),
        sync_promotions=None,
        log_usage=lambda content: None,
        send_discord=fake_discord,
    )
    return deps, notifications


async def test_run_digest_happy_path(tmp_path: Path) -> None:
    article = Article(
        id=1,
        title="Enterprise AI Adoption",
        url="https://example.com/ai",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    # Call order: score batch, then summarize (no news, empty filter pool)
    llm = FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "AI 趨勢",
                            "summary": "企業加速導入 AI",
                            "articles": [
                                {
                                    "id": "0",
                                    "title": "Enterprise AI Adoption",
                                    "source": "TechSource",
                                }
                            ],
                        }
                    ]
                }
            ),
        ]
    )
    source = FakeSource([article])
    deps, notifications = make_deps(tmp_path, llm, source)

    # No clock mocking: articles saved within this run must be picked up by
    # the same run's reload (regression test for the exclusive end bound).
    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert report.html_path is not None and report.html_path.exists()
    assert "Enterprise AI Adoption" in report.html_path.read_text()

    # Article saved, scored, and accepted
    stored = deps.store.get_by_urls(["https://example.com/ai"])
    assert stored[0].state == ArticleState.ACCEPTED
    assert stored[0].score == 85.0


def _published(name: str, source_name: str, hours_ago: float) -> Article:
    return Article(
        id=name,
        title=name,
        url=f"https://example.com/{name}",
        content=f"{name} body",
        published_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        source_name=source_name,
        source_lane=Lane.FOLLOW,
    )


async def test_a_run_processes_the_windows_newest_articles_across_sources(
    tmp_path: Path,
) -> None:
    """The cap keeps the newest N by publish time, wherever each article came from.

    The store hands the window back oldest first-seen first, and every article
    one run saves shares a first-seen time, so neither order says which is newest.
    """
    earlier_pending = _published("latest", "Alpha", hours_ago=0.2)
    fetched = [
        _published("oldest", "Alpha", hours_ago=5),
        _published("middle", "Beta", hours_ago=3),
        _published("newer", "Beta", hours_ago=1),
    ]
    deps, _ = make_deps(tmp_path, llm=None, source=FakeSource(fetched))
    deps = replace(
        deps,
        cfg=make_config(
            agent_vault=deps.cfg.app.agent_vault, digest={"max_articles_per_digest": 2}
        ),
    )
    keep_sources(deps.cfg, "Alpha")
    deps.store.save([earlier_pending], now=datetime.now(UTC) - timedelta(hours=3))

    report = await run_digest(deps, RunOptions(period="morning"))

    assert report.status == "ok"
    states = {
        a.title: a.state
        for a in deps.store.get_by_urls([a.url for a in [earlier_pending, *fetched]])
    }
    assert states == {
        "latest": ArticleState.ACCEPTED,
        "newer": ArticleState.ACCEPTED,
        "middle": ArticleState.PENDING,
        "oldest": ArticleState.PENDING,
    }


@pytest.mark.parametrize(
    ("overrides", "cards"),
    [
        ({}, 3),
        ({"routing": {"score_threshold": 95}}, 3),
    ],
    ids=["grouped", "no-group"],
)
async def test_the_run_lays_out_the_page_from_the_configured_settings(
    tmp_path: Path, overrides: dict, cards: int
) -> None:
    """Every read article reaches the published page as its own card, grouped or not."""
    articles = [
        Article(
            id=n,
            title=f"Essay {n}",
            url=f"https://example.com/essay-{n}",
            content=f"Essay {n} body.",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="TechSource",
            source_lane=Lane.READ,
            source_tags=["tech"],
        )
        for n in (1, 2, 3)
    ]
    llm = FakeLLM(
        [
            json.dumps(
                {
                    "scores": [
                        {"id": 0, "score": 90, "language": "en"},
                        {"id": 1, "score": 85, "language": "en"},
                        {"id": 2, "score": 80, "language": "en"},
                    ]
                }
            ),
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Essay topic",
                            "summary": "The group summary.",
                            "summaries": {str(n): f"Essay {n + 1} alone." for n in range(3)},
                            "article_ids": [0, 1, 2],
                        }
                    ]
                }
            ),
        ]
    )
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))
    cfg = make_config(agent_vault=deps.cfg.app.agent_vault, **overrides)
    deps = replace(deps, cfg=cfg)

    report = await run_digest(deps, RunOptions(period="morning"))

    page = report.html_path.read_text()
    assert "The group summary." not in page
    assert page.count('class="featured-item"') == cards


async def test_run_digest_no_articles(tmp_path: Path) -> None:
    source = FakeSource([])
    deps, notifications = make_deps(tmp_path, FakeLLM(), source)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert report.html_path is None


async def test_run_digest_dry_run_renders_without_writing(tmp_path: Path) -> None:
    article = Article(
        id=2,
        title="Cloud Security",
        url="https://example.com/cloud",
        content="Cloud security update.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    llm = FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 60, "language": "en"}]}),
            json.dumps({"sections": []}),
        ]
    )
    source = FakeSource([article])
    deps, _ = make_deps(tmp_path, llm, source)

    # Dry run skips saving, so it only previews articles already in the store
    deps.store.save([article])

    report = await run_digest(deps, RunOptions(dry_run=True))

    assert report.status == "ok"
    assert report.rendered is not None
    assert deps.store.get_by_urls(["https://example.com/cloud"])[0].state == ArticleState.PENDING


async def test_a_dry_run_shows_the_scoring_tags_on_the_pebble_and_stores_none(
    tmp_path: Path,
) -> None:
    article = Article(
        id=3,
        title="Chip export rules",
        url="https://example.com/chips",
        content="New export rules for chips.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    scores = [{"id": 0, "score": 80, "language": "en", "tags": ["Chips", "Export Rules"]}]
    section = {
        "heading": "Trade",
        "summary": "Chips.",
        "summaries": {"0": "The rules, briefly."},
        "article_ids": [0],
    }
    llm = FakeLLM([json.dumps({"scores": scores}), json.dumps({"sections": [section]})])
    deps, _ = make_deps(tmp_path, llm, FakeSource([article]))
    deps.store.save([article])

    class RecordingTagStore:
        def __init__(self) -> None:
            self.saved: list[dict] = []

        def save(self, url_to_tags) -> None:
            self.saved.append(dict(url_to_tags))

    tag_store = RecordingTagStore()
    deps = replace(deps, tag_store=tag_store)

    report = await run_digest(deps, RunOptions(dry_run=True))

    assert report.rendered is not None
    card = report.rendered[report.rendered.index('<article class="featured-item"') :]
    card = card[: card.index("</article>")]
    assert "Chip export rules" in card
    assert re.findall(r'<span class="pill" lang="">([^<]*)</span>', card) == [
        "chips",
        "export rules",
    ]
    assert tag_store.saved == []


async def test_publish_outcome_reaches_discord(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead publish must announce itself; silently dropping the link is what
    made the missing 2026-08-18/2026-08-20 digest links look like normal runs."""

    def _llm() -> FakeLLM:
        return FakeLLM(
            [
                json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
                json.dumps(
                    {
                        "sections": [
                            {
                                "heading": "AI 趨勢",
                                "summary": "企業加速導入 AI",
                                "articles": [
                                    {"id": 3, "title": "Publish Path", "source": "TechSource"}
                                ],
                            }
                        ]
                    }
                ),
            ]
        )

    def _article() -> Article:
        return Article(
            id=3,
            title="Publish Path",
            url="https://example.com/publish",
            content="Enterprises accelerate AI adoption.",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="TechSource",
            source_lane=Lane.READ,
            source_tags=["tech"],
        )

    class StubHtmlWriter:
        # A name no other code spells, so the digest URL can only come from here.
        @staticmethod
        def digest_filename(date: str, period: str) -> str:
            return f"{date}-{period}-v2.html"

        def write(self, content, raw_page: bool = False, degraded: bool = False) -> Path:
            path = tmp_path / self.digest_filename(content.date, content.period)
            path.write_text("<html></html>")
            return path

    monkeypatch.setattr(run_digest_module, "_render_site", lambda *_a, **_k: {})

    async def run_with(
        publish_ok: bool,
        run_dir: Path,
        custom_domain: str = "",
        worker_domains=None,
        base_url: str = "",
    ) -> dict:
        deps, _ = make_deps(run_dir, _llm(), FakeSource([_article()]))
        deps.cfg.app.promote.pages_project = "cyris-digest"
        deps.cfg.app.promote.custom_domain = custom_domain
        deps.cfg.app.html_output.base_url = base_url
        sent: dict = {}

        async def capture(
            webhook_url, content, digest_url="", publish_failed=False, degraded=False
        ):
            sent["digest_url"] = digest_url
            sent["publish_failed"] = publish_failed

        deps = replace(
            deps,
            html_writer=StubHtmlWriter(),
            publish_site=lambda _pages, _slug: publish_ok,
            send_discord=capture,
            worker_domains=worker_domains,
        )
        await run_digest(deps, RunOptions())
        return sent

    failed = await run_with(False, tmp_path / "failed")
    assert failed == {"digest_url": "", "publish_failed": True}

    # A local address never stands in for the published site, or hides a failed publish.
    local = "http://127.0.0.1:8766"
    failed_local = await run_with(False, tmp_path / "failed-local", base_url=local)
    assert failed_local == {"digest_url": "", "publish_failed": True}
    published_local = await run_with(True, tmp_path / "ok-local", base_url=local)
    assert published_local["digest_url"].startswith("https://cyris-digest.pages.dev/")

    ok = await run_with(True, tmp_path / "ok")
    assert ok["publish_failed"] is False
    assert ok["digest_url"].startswith("https://cyris-digest.pages.dev/")
    assert ok["digest_url"].endswith("-v2")

    def never_asked() -> list[str]:
        raise AssertionError("an explicit custom domain needs no lookup")

    domain = await run_with(
        True, tmp_path / "domain", custom_domain="digest.example.org", worker_domains=never_asked
    )
    assert domain["digest_url"].startswith("https://digest.example.org/")
    assert domain["digest_url"].endswith("-v2")

    detected = await run_with(
        True, tmp_path / "detected", worker_domains=lambda: ["a.example.org", "b.example.org"]
    )
    assert detected["digest_url"].startswith("https://a.example.org/")

    none = await run_with(True, tmp_path / "none", worker_domains=lambda: [])
    assert none["digest_url"].startswith("https://cyris-digest.pages.dev/")

    # The fallback is right, but a silent one hides a token missing its permission.
    def denied() -> list[str]:
        raise RuntimeError("Authentication error")

    with caplog.at_level("WARNING"):
        failed_lookup = await run_with(True, tmp_path / "denied", worker_domains=denied)
    assert failed_lookup["digest_url"].startswith("https://cyris-digest.pages.dev/")
    assert "Authentication error" in caplog.text


async def _read_online_link(tmp_path: Path, base_url: str, *, writes: bool = True) -> str:
    """The Read online link of one run with nothing publishing, and its page on disk."""
    llm = FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "AI",
                            "summary": "Summary",
                            "articles": [{"id": 3, "title": "Local", "source": "TechSource"}],
                        }
                    ]
                }
            ),
        ]
    )
    article = Article(
        id=3,
        title="Local",
        url="https://example.com/local",
        content="Body.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    deps, _ = make_deps(tmp_path, llm, FakeSource([article]))
    deps.cfg.app.html_output.base_url = base_url
    sent: list[str] = []

    async def capture(webhook_url, content, digest_url="", publish_failed=False, degraded=False):
        assert publish_failed is False
        sent.append(digest_url)

    deps = replace(deps, send_discord=capture)
    if not writes:
        # A file where the directory should be: the page cannot be written.
        (tmp_path / "html").write_text("")
    await run_digest(deps, RunOptions(period="morning"))
    assert len(sent) == 1
    return sent[0]


async def test_read_online_links_the_written_page_at_the_base_url(tmp_path: Path) -> None:
    link = await _read_online_link(tmp_path, "http://127.0.0.1:8766")
    prefix, _, slug = link.rpartition("/")
    assert prefix == "http://127.0.0.1:8766"
    assert (tmp_path / "html" / f"{slug}.html").is_file()


async def test_read_online_is_absent_without_a_base_url(tmp_path: Path) -> None:
    assert await _read_online_link(tmp_path, "") == ""


async def test_read_online_is_absent_when_the_page_was_not_written(tmp_path: Path) -> None:
    assert await _read_online_link(tmp_path, "http://127.0.0.1:8766", writes=False) == ""


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("", ""),
        ("http://127.0.0.1:8766", "http://127.0.0.1:8766"),
        ("http://127.0.0.1:8766/", "http://127.0.0.1:8766"),
        ("https://reader.example/", "https://reader.example"),
        ("http://[::1]:8766", "http://[::1]:8766"),
    ],
)
def test_base_url_keeps_an_address_without_its_last_slash(given: str, kept: str) -> None:
    assert HtmlOutputConfig(base_url=given).base_url == kept


@pytest.mark.parametrize(
    "given",
    [
        "127.0.0.1:8766",
        "file:///etc/passwd",
        "javascript:x",
        "http://",
        "http://:8766",
        "http://a b",
        " http://h",
        "http://h:notaport",
        "http://h:70000",
        "http://h?x=1",
        "http://h#top",
        "http://h/cyris",
        "http://user@h",
        "http://h)",
    ],
)
def test_base_url_refuses_what_is_not_an_address(given: str) -> None:
    with pytest.raises(ValidationError, match="base_url"):
        HtmlOutputConfig(base_url=given)


def test_base_url_comes_from_the_environment_when_the_file_leaves_it_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CYRIS_HTML_OUTPUT_BASE_URL", "http://127.0.0.1:8766/")
    assert HtmlOutputConfig().base_url == "http://127.0.0.1:8766"
    assert HtmlOutputConfig(base_url="http://file.example").base_url == "http://file.example"


def _fan_article(*, article_id: int, title: str, url: str) -> Article:
    return Article(
        id=article_id,
        title=title,
        url=url,
        content="Newsletter body.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="NL",
        source_lane=Lane.FOLLOW,
        source_tags=[],
    )


def _with_progress(deps: Deps) -> tuple[Deps, list[str]]:
    messages: list[str] = []
    return replace(deps, on_progress=messages.append), messages


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_the_summarize_follow_setting_reaches_the_pipeline(tmp_path: Path, on: bool) -> None:
    llm = FakeLLM(
        json.dumps(
            {
                "sections": [
                    {
                        "heading": "H",
                        "summary": "S",
                        "summaries": {"0": "Explained."},
                        "article_ids": [0],
                    }
                ]
            }
        )
    )
    source = FakeSource([_fan_article(article_id=1, title="Issue", url="https://a.com/1")])
    contents: list = []
    deps, _ = make_deps(tmp_path, llm, source, discord_contents=contents)
    deps.cfg.app.digest.summarize_follow = on

    await run_digest(deps, RunOptions())

    item = contents[0].fan_sections[0].items[0]
    assert item.summary == ("Explained." if on else "Newsletter body.")


async def test_a_malformed_queued_vote_does_not_stop_the_runs_vote_sync(tmp_path: Path) -> None:
    """The run applies every valid vote, goes on, and acknowledges the entry it skipped."""
    voted = "https://example.com/voted"
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps.store.save(
        [
            Article(
                id=1,
                title="Voted",
                url=voted,
                content="Some text.",
                published_at=datetime.now(UTC) - timedelta(hours=1),
                source_name="A feed",
                source_lane=Lane.READ,
            )
        ]
    )
    deps = replace(
        deps, sync_promotions=partial(sync_promotions, "https://p.test", "t", deps.store)
    )
    deps, messages = _with_progress(deps)
    listed = httpx.Response(
        200,
        json=[{"url": 3, "vote": "up"}, {"url": voted, "vote": "up"}],
        request=httpx.Request("GET", "https://p.test/promotions"),
    )
    acked = httpx.Response(200, json={}, request=httpx.Request("POST", "https://p.test/ack"))

    with (
        patch("cyris.adapters.promotions.httpx.get", return_value=listed),
        patch("cyris.adapters.promotions.httpx.post", return_value=acked) as post,
    ):
        report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert "Synced 1 digest vote(s)." in messages
    assert post.call_args.kwargs["json"] == {"urls": [voted, 3]}
    [article] = deps.store.get_by_urls([voted])
    assert article.state == ArticleState.ACCEPTED


async def test_run_digest_empty_content_has_no_dead_link_progress(tmp_path: Path) -> None:
    source = FakeSource([])
    deps, _ = make_deps(tmp_path, FakeLLM(), source)
    deps, messages = _with_progress(deps)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert not any("dead" in m.lower() for m in messages)


async def test_run_digest_reports_dead_link_count(tmp_path: Path) -> None:
    source = FakeSource(
        [
            _fan_article(article_id=1, title="Dead NL", url="newsletter:x"),
            _fan_article(article_id=2, title="Live", url="https://a.com/1"),
        ]
    )
    contents: list = []
    deps, _ = make_deps(tmp_path, FakeLLM(), source, discord_contents=contents)
    deps, messages = _with_progress(deps)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert any("1" in m for m in messages)
    assert contents
    assert contents[0].dead_link_count == 1


async def test_run_digest_reports_synthetic_newsletter_url_count(tmp_path: Path) -> None:
    source = FakeSource(
        [
            _fan_article(article_id=1, title="Synth", url="newsletter:abc"),
            _fan_article(article_id=2, title="Live", url="https://example.com/a"),
        ]
    )
    contents: list = []
    deps, _ = make_deps(tmp_path, FakeLLM(), source, discord_contents=contents)
    deps, messages = _with_progress(deps)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert any("1" in m and "newsletter" in m.lower() for m in messages)
    assert contents
    assert contents[0].synthetic_url_count == 1


async def test_run_digest_omits_synthetic_url_progress_when_all_http(tmp_path: Path) -> None:
    source = FakeSource(
        [
            _fan_article(article_id=1, title="A", url="https://example.com/a"),
            _fan_article(article_id=2, title="B", url="http://example.com/b"),
        ]
    )
    contents: list = []
    deps, _ = make_deps(tmp_path, FakeLLM(), source, discord_contents=contents)
    deps, messages = _with_progress(deps)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert not any("newsletter" in m.lower() for m in messages)
    assert contents
    assert contents[0].synthetic_url_count == 0


async def test_scoring_tag_write_failure_does_not_stop_the_run(tmp_path: Path) -> None:
    """Scoring tags are saved once after all batches; that write failing costs only the tags."""
    articles = [
        Article(
            id=i,
            title=f"Article {i}",
            url=f"https://example.com/{i}",
            content="Content",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="Source",
            source_lane=Lane.SKIM,
        )
        for i in range(1, 22)
    ]
    first_scores = [{"id": i, "score": 80, "language": "en", "tags": ["First"]} for i in range(20)]
    llm = FakeLLM(
        [
            json.dumps({"scores": first_scores}),
            json.dumps(
                {
                    "scores": [
                        {
                            "id": 0,
                            "score": 81,
                            "language": "en",
                            "tags": ["Second"],
                        }
                    ]
                }
            ),
            json.dumps({"selected": []}),
        ]
    )
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))

    class ExplodingTagStore:
        def __init__(self) -> None:
            self.calls = 0
            self.seen: dict[str, list[str]] = {}

        def save(self, url_to_tags) -> None:
            self.calls += 1
            self.seen = dict(url_to_tags)
            raise RuntimeError("D1 unavailable")

    tag_store = ExplodingTagStore()
    deps = replace(deps, tag_store=tag_store)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    # One accumulated write for both scoring batches, not one per batch.
    assert tag_store.calls == 1
    assert tag_store.seen["https://example.com/1"] == ["first"]
    assert tag_store.seen["https://example.com/21"] == ["second"]
    # Both batches' scores persisted despite the failed tag write.
    stored = deps.store.get_by_urls(["https://example.com/21"])
    assert stored[0].score == 81


def _one_story(position: int) -> dict:
    """A filter entry keeping the article at `position` under one new topic."""
    return {"id": position, "title": "H", "source": "Wire", "topic_name": "One story"}


async def test_story_store_failure_does_not_stop_the_run(tmp_path: Path) -> None:
    articles = [
        Article(
            id=i,
            title=f"News {i}",
            url=f"https://news.example/{i}",
            content="News content",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="Wire",
            source_lane=Lane.SKIM,
            source_tags=["news"],
        )
        for i in (1, 2)
    ]
    # News skips scoring; the single call is the filter's.
    llm = FakeLLM(json.dumps({"selected": [_one_story(0), _one_story(1)]}))
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))

    class ExplodingStoryStore:
        def __init__(self) -> None:
            self.calls = 0

        def save(self, digest_date, period, records) -> None:
            self.calls += 1
            raise RuntimeError("D1 unavailable")

    story_store = ExplodingStoryStore()
    deps = replace(deps, story_store=story_store)

    report = await run_digest(deps, RunOptions())

    assert story_store.calls == 1  # the write was attempted, not skipped
    assert report.status == "ok"
    assert report.html_path is not None and report.html_path.exists()


async def test_a_run_saves_its_topics_and_one_new_story_is_one_topic(tmp_path: Path) -> None:
    articles = [
        Article(
            id=i,
            title=f"News {i}",
            url=f"https://news.example/{i}",
            content="News content",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="Wire",
            source_lane=Lane.SKIM,
            source_tags=["news"],
        )
        for i in (1, 2)
    ]
    llm = FakeLLM(json.dumps({"selected": [_one_story(0), _one_story(1)]}))
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))
    deps = replace(deps, topic_store=D1TopicStore(SqliteD1()))

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    urls = ["https://news.example/1", "https://news.example/2"]
    topics = deps.topic_store.topics_of_urls(urls)
    assert set(topics) == set(urls)
    assert len(set(topics.values())) == 1


def _fresh_and_earlier_deps(tmp_path: Path) -> Deps:
    """One article fetched this run, plus one the previous run already accepted."""
    fetched = Article(
        id=1,
        title="Fresh This Run",
        url="https://example.com/fresh",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    earlier = fetched.model_copy(
        update={"id": 2, "title": "Judged Last Run", "url": "https://example.com/earlier"}
    )
    llm = FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "AI 趨勢",
                            "summary": "企業加速導入 AI",
                            "articles": [
                                {"id": "0", "title": "Fresh This Run", "source": "TechSource"}
                            ],
                        }
                    ]
                }
            ),
        ]
    )
    deps, _ = make_deps(tmp_path, llm, FakeSource([fetched]))
    # The overlapping window still holds a row the previous run accepted.
    deps.store.save([earlier])
    deps.store.update_states({earlier.url: (ArticleState.ACCEPTED, None)}, digest_date="2026-01-01")
    return deps


async def test_raw_page_skips_rows_an_earlier_run_judged(tmp_path: Path) -> None:
    report = await run_digest(_fresh_and_earlier_deps(tmp_path), RunOptions())

    assert report.status == "ok"
    raw = next(report.html_path.parent.glob("*-raw.html")).read_text()
    assert "Fresh This Run" in raw
    assert "Judged Last Run" not in raw


async def test_raw_page_skips_rows_an_earlier_run_rejected(tmp_path: Path) -> None:
    deps = _fresh_and_earlier_deps(tmp_path)
    deps.store.update_states(
        {"https://example.com/earlier": (ArticleState.REJECTED, None)}, digest_date="2026-01-01"
    )

    report = await run_digest(deps, RunOptions())

    raw = next(report.html_path.parent.glob("*-raw.html")).read_text()
    assert "Fresh This Run" in raw
    assert "Judged Last Run" not in raw


async def test_a_publishing_run_writes_no_page_to_disk(tmp_path: Path) -> None:
    deps = replace(_fresh_and_earlier_deps(tmp_path), publish_site=lambda _pages, _slug: True)

    await run_digest(deps, RunOptions())

    assert list(tmp_path.rglob("*.html")) == []


async def test_a_publishing_run_whose_pages_fail_to_render_reports_publish_failed(
    tmp_path: Path,
) -> None:
    recorded: list[dict] = []
    deps = _fresh_and_earlier_deps(tmp_path)

    def broken(*_args, **_kwargs):
        raise RuntimeError("template broke")

    deps.html_writer.render = broken
    deps = replace(deps, publish_site=lambda _pages, _slug: True, record_run=recorded.append)

    await run_digest(deps, RunOptions())

    assert recorded[-1]["status"] == "publish_failed"


async def test_with_publishing_off_a_stored_issue_is_not_reported_unpublished(
    tmp_path: Path,
) -> None:
    recorded: list[dict] = []
    digests = D1DigestStore(SqliteD1())
    digests.save(
        DigestContent(
            date="2026-10-14",
            period="evening",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(),
        ),
        raw_page=False,
    )
    deps = replace(
        _fresh_and_earlier_deps(tmp_path), digest_store=digests, record_run=recorded.append
    )
    assert deps.publish_site is None

    await run_digest(deps, RunOptions())

    assert recorded[-1]["status"] == "ok"
    assert "republish_failed" not in recorded[-1]
    assert "republished" not in recorded[-1]


class _MonotonicClock:
    """run_digest's monotonic clock: a second in, moved only when a test moves it."""

    def __init__(self) -> None:
        self.now = 1.0

    def __call__(self) -> float:
        return self.now


async def test_wall_seconds_is_the_runs_elapsed_time_to_the_hundredth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, recorded = _MonotonicClock(), []
    # Patched where it is used: run_digest reads the time only as `time.monotonic`.
    monkeypatch.setattr(run_digest_module, "time", SimpleNamespace(monotonic=clock))
    deps = replace(_fresh_and_earlier_deps(tmp_path), record_run=recorded.append)
    answer = deps.llm.complete

    async def slow(*args, **kwargs):
        # The run's first model call takes 150.257 s; nothing else moves the clock.
        if not deps.llm.calls:
            clock.now += 150.257
        return await answer(*args, **kwargs)

    deps.llm.complete = slow

    await run_digest(deps, RunOptions())

    assert recorded[-1]["wall_seconds"] == 150.26


async def test_the_local_archive_links_this_runs_raw_page(tmp_path: Path) -> None:
    report = await run_digest(_fresh_and_earlier_deps(tmp_path), RunOptions())

    assert report.status == "ok"
    index = (report.html_path.parent / "index.html").read_text()
    assert '-raw.html">All articles</a>' in index


async def test_a_named_date_keys_the_issue_its_pages_and_its_archive_row(tmp_path: Path) -> None:
    """The onboarding's first issue before the morning hour is yesterday's evening issue."""
    deps, store, _ = _stored_digests(_fresh_and_earlier_deps(tmp_path))

    report = await run_digest(deps, RunOptions(period="evening", date="2026-10-19"))

    assert report.status == "ok"
    assert report.html_path.name == "2026-10-19-evening.html"
    assert (report.html_path.parent / "2026-10-19-evening-raw.html").exists()
    assert store.issues() == [("2026-10-19", "evening")]
    assert store.load("2026-10-19", "evening").content.date == "2026-10-19"
    index = (report.html_path.parent / "index.html").read_text()
    assert 'href="2026-10-19-evening' in index


async def test_without_a_named_date_the_issue_is_dated_today(tmp_path: Path) -> None:
    deps, store, _ = _stored_digests(_fresh_and_earlier_deps(tmp_path))

    report = await run_digest(deps, RunOptions(period="evening"))

    today = now_in_timezone(deps.cfg.app.general.timezone).strftime("%Y-%m-%d")
    assert report.html_path.name == f"{today}-evening.html"
    assert store.issues() == [(today, "evening")]


@pytest.mark.parametrize("raw_written", [True, False])
async def test_the_local_digest_links_all_articles_only_when_its_raw_page_was_written(
    tmp_path: Path, raw_written: bool
) -> None:
    deps = _fresh_and_earlier_deps(tmp_path)
    if not raw_written:

        def refuse(*_args):
            raise OSError("disk full")

        deps.html_writer.write_raw = refuse

    report = await run_digest(deps, RunOptions())

    digest = report.html_path.read_text()
    assert ('-raw.html">All articles</a>' in digest) is raw_written


def _stored_article() -> StoredArticle:
    now = datetime.now(UTC)
    return StoredArticle(
        url="https://example.com/collected",
        original_id="collected",
        title="Collected",
        content="",
        published_at=now,
        source_name="Src",
        source_lane=Lane.SKIM,
        state=ArticleState.PENDING,
        first_seen_at=now,
    )


@pytest.mark.parametrize(("collected", "linked"), [(True, True), (False, False)])
def test_the_published_archive_links_this_runs_raw_page_when_there_is_one(
    tmp_path: Path, collected: bool, linked: bool
) -> None:
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: [],
        archive_counts=lambda: {},
        archive_starts=None,
    )
    content = DigestContent(
        date="2026-04-15",
        period="evening",
        sources_processed=1,
        articles_received=1,
        articles_included=0,
        usage=UsageStats(),
    )

    pages = _render_site(
        deps, content, [_stored_article()] if collected else [], raw_page=collected, degraded=False
    )

    index = pages["/index.html"].decode("utf-8")
    assert ('href="2026-04-15-evening-raw.html">All articles</a>' in index) is linked
    assert (">All articles</a>" in index) is linked
    digest = pages["/2026-04-15-evening.html"].decode("utf-8")
    assert ('<a href="2026-04-15-evening-raw.html">All articles</a>' in digest) is linked
    assert (">All articles</a>" in digest) is linked


def _published_index(deps, content: DigestContent) -> str:
    return _render_site(deps, content, [], raw_page=False, degraded=False)["/index.html"].decode(
        "utf-8"
    )


def _run_content(date: str, period: str, lead: str, included: int) -> DigestContent:
    return DigestContent(
        date=date,
        period=period,
        sources_processed=1,
        articles_received=included,
        articles_included=included,
        usage=UsageStats(),
        featured_articles=[
            DigestSection(
                heading="F",
                items=[
                    DigestItem(title=lead, summary="S", sources=["Src"], urls=["https://x.test"])
                ],
            )
        ],
    )


EVENING = "2026-04-15T20:05:00+08:00"


def test_the_published_archive_leads_with_this_runs_issue(tmp_path: Path) -> None:
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: ["2026-04-15-evening.html"],
        archive_counts=lambda: {},
        archive_starts=lambda: {("2026-04-15", "evening"): datetime.fromisoformat(EVENING)},
    )

    index = _published_index(deps, _run_content("2026-04-16", "evening", "Run lead", 7))

    card = index[index.index('<article class="front-card">') :].split("</article>", 1)[0]
    assert '<span class="date">4/16</span>' in card
    assert '<h2 lang="">Run lead</h2>' in card
    assert '<span class="data">7 articles</span>' in card
    panels = index[index.index('<section class="panel">') :]
    assert 'href="2026-04-15-evening.html"' in panels
    assert (
        '<span class="date">4/15</span>\n                <span class="label">2000</span>' in panels
    )


def test_the_published_digest_is_keyed_by_the_writers_file_name(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        HtmlDigestWriter, "digest_filename", staticmethod(lambda d, p: f"{d}-{p}-v2.html")
    )
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: [],
        archive_counts=lambda: {},
        archive_starts=None,
    )

    pages = _render_site(
        deps, _run_content("2026-04-16", "evening", "Lead", 1), [], raw_page=False, degraded=False
    )

    assert "/2026-04-16-evening-v2.html" in pages
    assert "/2026-04-16-evening.html" not in pages


def test_every_published_site_carries_the_favicon(tmp_path: Path) -> None:
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: ["2026-04-15-evening.html", "favicon.svg"],
        archive_counts=lambda: {},
        archive_starts=None,
    )

    pages = _render_site(
        deps, _run_content("2026-04-16", "evening", "Lead", 1), [], raw_page=False, degraded=False
    )

    assert pages["/favicon.svg"] == FAVICON.read_bytes()


def test_the_published_archive_rows_carry_the_recorded_counts(tmp_path: Path) -> None:
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: ["2026-04-15-evening.html"],
        archive_counts=lambda: {("2026-04-15", "evening"): 12},
        archive_starts=None,
    )

    index = _published_index(deps, _run_content("2026-04-16", "morning", "Lead", 3))

    row = index[index.index('<div class="list-row archive-row">') :].split("</div>", 1)[0]
    assert "2026-04-15" in row
    assert '<span class="small">12 articles</span>' in row


def test_a_failed_count_read_still_publishes_every_issue(tmp_path: Path, caplog) -> None:
    from cyris.adapters.output.publish import _parse_archive_anchors

    def down():
        raise RuntimeError("d1 down")

    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(tmp_path),
        site_filenames=lambda: ["2026-04-15-evening.html"],
        archive_counts=down,
        archive_starts=None,
    )

    with caplog.at_level("ERROR"):
        index = _published_index(deps, _run_content("2026-04-16", "morning", "Lead", 3))

    assert _parse_archive_anchors(index) == {"/2026-04-15-evening.html", "/2026-04-16-morning.html"}
    rows = re.findall(r'<div class="list-row archive-row[^"]*">.*?</div>', index, re.S)
    assert rows
    assert [row for row in rows if 'class="small"' in row] == []
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "d1 down" in errors[0].getMessage()


def _one_article_source() -> FakeSource:
    return FakeSource(
        [
            Article(
                id=1,
                title="Enterprise AI Adoption",
                url="https://example.com/ai",
                content="Enterprises accelerate AI adoption.",
                published_at=datetime.now(UTC) - timedelta(hours=1),
                source_name="TechSource",
                source_lane=Lane.READ,
                source_tags=["tech"],
            )
        ]
    )


async def test_run_digest_warns_when_a_chosen_provider_builds_no_client(tmp_path: Path) -> None:
    """A provider whose key is missing publishes excerpts; say so.

    The digest goes out, looks thin, and nothing else reports a cause.
    """
    deps, _ = make_deps(tmp_path, llm=None, source=_one_article_source())
    cfg = make_config(
        agent_vault=deps.cfg.app.agent_vault,
        llm_provider={"provider": "gemini", "model": "gemini-3.8-flash"},
    )
    messages: list[str] = []
    deps = replace(deps, cfg=cfg, on_progress=messages.append)

    await run_digest(deps, RunOptions(period="morning"))

    assert any(m.startswith("WARNING: no LLM client for gemini") for m in messages), messages


async def test_a_provider_none_run_reports_plain_excerpts_without_a_warning(
    tmp_path: Path,
) -> None:
    """Provider none is a choice: report it, never as something to fix."""
    deps, _ = make_deps(tmp_path, llm=None, source=_one_article_source())
    assert deps.cfg.app.llm_provider.provider == "none"
    messages: list[str] = []
    deps = replace(deps, on_progress=messages.append)

    await run_digest(deps, RunOptions(period="morning"))

    assert not [m for m in messages if "WARNING" in m], messages
    assert any("provider none" in m and "plain excerpts" in m for m in messages), messages


def _run_summary(caplog) -> dict:
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("run_summary ")]
    assert len(lines) == 1, f"expected one run_summary line, got {len(lines)}"
    return json.loads(lines[0].removeprefix("run_summary "))


async def test_every_run_leaves_one_summary_line(tmp_path: Path, caplog) -> None:
    """The seven-day record: Workers Logs keeps the container's stdout, nothing else does."""
    source = FakeSource([])
    deps, _ = make_deps(tmp_path, FakeLLM(), source)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    summary = _run_summary(caplog)
    assert summary["status"] == "no_articles"
    assert summary["fetched"] == 0
    assert "wall_seconds" in summary


async def test_a_run_that_raises_still_says_so(tmp_path: Path, caplog) -> None:
    """A crashed run is the one whose numbers are worth reading.

    `status` starts at "error" and every returning path overwrites it, so the
    exception path needs no handler of its own — which is what keeps a crash
    visible in the same query as a successful run. A failing *source* is not the
    way in: `fetch_all_articles` turns that into `failed_sources` on purpose.
    """
    article = Article(
        id=1,
        title="T",
        url="https://example.com/t",
        content="c",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
    )
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([article]))

    def explode(*args, **kwargs):
        raise RuntimeError("the store is gone")

    deps.store.save = explode

    with (
        caplog.at_level("INFO", logger="cyris.service_layer.run_digest"),
        pytest.raises(RuntimeError),
    ):
        await run_digest(deps, RunOptions())

    summary = _run_summary(caplog)
    assert summary["status"] == "error"
    assert summary["fetched"] == 1


def _notify_llm(**kwargs) -> FakeLLM:
    return FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "AI 趨勢",
                            "summary": "企業加速導入 AI",
                            "articles": [
                                {"id": 7, "title": "Notify Path", "source": "NotifySource"}
                            ],
                        }
                    ]
                }
            ),
        ],
        **kwargs,
    )


def _notify_article() -> Article:
    return Article(
        id=7,
        title="Notify Path",
        url="https://example.com/notify",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="NotifySource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )


def _skip_records(caplog) -> list:
    return [r for r in caplog.records if "Discord webhook" in r.getMessage()]


async def test_notification_marks_a_quota_exhausted_configured_llm_as_degraded(
    tmp_path: Path,
) -> None:
    contents: list = []
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        FakeLLM(error=RuntimeError("quota"), model="test-model"),
        FakeSource([_notify_article()]),
        discord_contents=contents,
        discord_degraded=degraded,
    )
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/quota"
    deps.cfg.app.llm_provider.provider = "gemini"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert contents[0].usage.model == "test-model"
    assert contents[0].usage.input_tokens == 0
    assert degraded == [True]


async def test_notification_trusts_an_llm_that_answered_with_zero_tokens(tmp_path: Path) -> None:
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        _notify_llm(input_tokens=0, model="test-model"),
        FakeSource([_notify_article()]),
        discord_degraded=degraded,
    )
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/zero"
    deps.cfg.app.llm_provider.provider = "gemini"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert degraded == [False]


async def test_notification_keeps_actual_llm_model_when_config_model_is_empty(
    tmp_path: Path,
) -> None:
    contents: list = []
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        _notify_llm(model="test-model"),
        FakeSource([_notify_article()]),
        discord_contents=contents,
        discord_degraded=degraded,
    )
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/used"
    deps.cfg.app.llm_provider.provider = "gemini"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert contents[0].usage.model == "test-model"
    assert degraded == [False]


async def test_notification_marks_no_llm_as_not_degraded(tmp_path: Path) -> None:
    contents: list = []
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        llm=None,
        source=FakeSource([_notify_article()]),
        discord_contents=contents,
        discord_degraded=degraded,
    )
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/no-llm"
    assert deps.cfg.app.llm_provider.chooses_no_llm

    await run_digest(deps, RunOptions())

    assert contents[0].usage.model == NO_LLM_MODEL
    assert degraded == [False]


async def test_a_run_with_no_webhook_says_it_is_skipping_the_notification(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    assert deps.cfg.app.notify.discord_webhook_url == ""

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    records = _skip_records(caplog)
    assert len(records) == 1
    assert "skipping" in records[0].getMessage()
    assert records[0].levelname == "INFO"


async def test_a_run_with_a_webhook_stays_quiet_and_still_notifies(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/run-log"
    sent: dict = {}

    async def capture(webhook_url, content, digest_url="", publish_failed=False, degraded=False):
        sent["webhook_url"] = webhook_url

    deps = replace(deps, send_discord=capture)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert _skip_records(caplog) == []
    assert sent["webhook_url"] == "https://discord.com/api/webhooks/1/run-log"


async def test_a_run_mails_the_digest_beside_discord(tmp_path: Path) -> None:
    deps, notifications = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.email_to = "me@example.org"
    deps.cfg.app.notify.email_from = "digest@example.org"
    mailed: list[dict] = []

    async def capture(
        recipient,
        sender,
        content,
        digest_url="",
        publish_failed=False,
        raw_page=False,
        degraded=False,
    ):
        mailed.append({"recipient": recipient, "sender": sender, "digest_url": digest_url})

    deps = replace(deps, send_email=capture)
    await run_digest(deps, RunOptions())

    assert notifications == ["discord"]
    assert mailed == [
        {"recipient": "me@example.org", "sender": "digest@example.org", "digest_url": ""}
    ]


async def test_a_dry_run_mails_and_notifies_nothing(tmp_path: Path) -> None:
    deps, notifications = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.email_to = "me@example.org"
    deps.cfg.app.notify.email_from = "digest@example.org"
    mailed: list[bool] = []

    async def capture(
        recipient,
        sender,
        content,
        digest_url="",
        publish_failed=False,
        raw_page=False,
        degraded=False,
    ):
        mailed.append(raw_page)

    deps = replace(deps, send_email=capture)
    # A preview saves nothing it fetches, so it digests only what is already pending.
    deps.store.save([_notify_article()])
    report = await run_digest(deps, RunOptions(dry_run=True))

    assert notifications == []
    assert mailed == []
    assert report.status == "ok"
    assert report.rendered


async def test_a_run_with_no_email_address_mails_nothing_and_says_so(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    assert deps.cfg.app.notify.email_to == ""

    async def never(*args, **kwargs):
        raise AssertionError("no address, no mail")

    deps = replace(deps, send_email=never)
    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert "No email address configured" in caplog.text


async def test_an_address_without_a_sender_to_mail_it_is_a_warning(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.email_to = "me@example.org"
    deps.cfg.app.notify.email_from = "digest@example.org"
    assert deps.send_email is None

    with caplog.at_level("WARNING", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert "CLOUDFLARE_ACCOUNT_ID" in caplog.text


def _recording(deps: Deps) -> tuple[Deps, list[dict]]:
    recorded: list[dict] = []
    return replace(deps, record_run=recorded.append), recorded


async def test_a_lost_notification_is_in_the_summary_and_the_run_stays_ok(
    tmp_path: Path,
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/t"
    deps.cfg.app.notify.email_to = "me@example.org"
    refused = {"status": "failed", "reason": "HTTP 413: Message size exceeds maximum allowed."}
    bounced = {"status": "failed", "reason": "me@example.org bounced permanently"}

    async def discord(*args, **kwargs):
        return refused

    async def mail(*args, **kwargs):
        return bounced

    deps, recorded = _recording(replace(deps, send_discord=discord, send_email=mail))

    report = await run_digest(deps, RunOptions())

    [summary] = recorded
    assert report.status == "ok"
    assert summary["status"] == "ok"
    assert summary["discord_notification"] == refused
    assert summary["mail_notification"] == bounced


async def test_a_dry_run_sends_nothing_and_records_no_notification(tmp_path: Path) -> None:
    deps, notifications = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/t"
    deps.cfg.app.notify.email_to = "me@example.org"
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions(dry_run=True))

    [summary] = recorded
    assert notifications == []
    assert "discord_notification" not in summary and "mail_notification" not in summary


async def test_mail_with_no_address_is_skipped_and_with_no_sender_failed(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)
    await run_digest(deps, RunOptions())
    assert recorded[0]["mail_notification"] == {"status": "skipped"}

    deps, _ = make_deps(tmp_path / "with-address", _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.email_to = "me@example.org"
    assert deps.send_email is None
    deps, recorded = _recording(deps)
    await run_digest(deps, RunOptions())

    assert recorded[0]["status"] == "ok"
    assert recorded[0]["mail_notification"] == {
        "status": "failed",
        "reason": "CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is missing",
    }


async def test_an_empty_window_hands_its_summary_to_the_recorder(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["status"] == "no_articles"
    assert summary["fetched"] == 0
    assert "wall_seconds" in summary


async def test_a_run_with_nothing_pending_is_recorded(tmp_path: Path) -> None:
    # A preview saves nothing, so an article the store never held is not pending.
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions(dry_run=True))

    [summary] = recorded
    assert summary["status"] == "no_pending"


async def test_a_finished_digest_is_recorded(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["status"] == "ok"


def _exploding_store(deps: Deps) -> None:
    def explode(*args, **kwargs):
        raise RuntimeError("the store is gone")

    deps.store.save = explode


async def test_a_run_that_raises_is_recorded_as_an_error(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)
    _exploding_store(deps)

    with pytest.raises(RuntimeError):
        await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["status"] == "error"
    assert summary["fetched"] == 1


async def test_a_run_that_raises_records_what_its_alert_says(tmp_path: Path) -> None:
    """The onboarding's first issue reads why its run failed from this row."""
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)
    _exploding_store(deps)

    with pytest.raises(RuntimeError):
        await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["error"] == "RuntimeError: the store is gone"


async def test_a_run_that_ends_records_no_error(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert "error" not in summary


async def test_a_run_stopped_by_sigterm_is_recorded_as_an_error(tmp_path: Path) -> None:
    # `cyris run` answers SIGTERM by cancelling the task, and CancelledError is not
    # an Exception: only a `finally` still records the run it cut short.
    fetching = asyncio.Event()

    class HangingSource(FakeSource):
        async def fetch_articles(self, **kwargs) -> list[Article]:
            fetching.set()
            await asyncio.Event().wait()
            return []

    deps, _ = make_deps(tmp_path, FakeLLM(), HangingSource([]))
    deps, recorded = _recording(deps)
    task = asyncio.create_task(run_digest(deps, RunOptions()))
    await fetching.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [summary] = recorded
    assert summary["status"] == "error"
    assert "wall_seconds" in summary


async def test_a_sigterm_while_the_run_is_recorded_keeps_the_record(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    recorded: list[dict] = []

    def record_run(summary: dict) -> None:
        asyncio.current_task().cancel()
        recorded.append(summary)

    deps = replace(deps, record_run=record_run)
    task = asyncio.create_task(run_digest(deps, RunOptions()))

    with pytest.raises(asyncio.CancelledError):
        await task

    [summary] = recorded
    assert "wall_seconds" in summary


async def test_a_run_that_dies_before_fetching_is_recorded(tmp_path: Path, monkeypatch) -> None:
    async def refuse(**kwargs):
        raise RuntimeError("no network")

    monkeypatch.setattr("cyris.service_layer.run_digest.fetch_all_articles", refuse)
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, recorded = _recording(deps)

    with pytest.raises(RuntimeError):
        await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["status"] == "error"
    assert "fetched" not in summary


async def test_a_preview_is_recorded_as_one(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions(dry_run=True))

    [summary] = recorded
    assert summary["dry_run"] is True


async def test_no_recorder_is_no_error(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"


async def test_an_empty_window_leaves_a_d1_row(tmp_path: Path) -> None:
    from fakes import SqliteD1

    from cyris.adapters.store.runs import D1RunLog

    db = SqliteD1()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, record_run=D1RunLog(db, "sha1").record)

    await run_digest(deps, RunOptions())

    [row] = db.query("SELECT status, build_sha FROM digest_runs").rows
    assert row == {"status": "no_articles", "build_sha": "sha1"}


async def test_the_process_usage_reaches_the_stored_summary(tmp_path: Path) -> None:
    from cyris.adapters.store.runs import D1RunLog

    db = SqliteD1()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(
        deps,
        record_run=D1RunLog(db, "sha1").record,
        process_usage=lambda: {"cpu_seconds": 1.25, "peak_rss_bytes": 123456789},
    )

    await run_digest(deps, RunOptions())

    [row] = db.query("SELECT summary FROM digest_runs").rows
    stored = json.loads(row["summary"])
    assert stored["cpu_seconds"] == 1.25
    assert stored["peak_rss_bytes"] == 123456789


async def test_no_process_usage_callable_leaves_the_summary_without_its_keys(
    tmp_path: Path, caplog
) -> None:
    from cyris.adapters.store.runs import D1RunLog

    db = SqliteD1()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    assert deps.process_usage is None
    deps = replace(deps, record_run=D1RunLog(db, "sha1").record)

    await run_digest(deps, RunOptions())

    [row] = db.query("SELECT summary FROM digest_runs").rows
    stored = json.loads(row["summary"])
    assert "cpu_seconds" not in stored
    assert "peak_rss_bytes" not in stored
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == []


def test_build_deps_wires_the_process_usage_read(tmp_path: Path) -> None:
    from cyris import bootstrap

    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path / "vault"))

    usage = bootstrap.build_deps(cfg).process_usage

    assert usage is not None
    assert set(usage()) == {"cpu_seconds", "peak_rss_bytes"}


def test_build_deps_wires_no_process_usage_read_without_the_resource_module(
    tmp_path: Path, monkeypatch
) -> None:
    from cyris import bootstrap
    from cyris.adapters import process_usage

    monkeypatch.setattr(process_usage, "resource", None)
    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path / "vault"))

    assert bootstrap.build_deps(cfg).process_usage is None


def test_build_deps_wires_the_worker_domains_lookup_given_its_three_inputs(
    tmp_path: Path, monkeypatch
) -> None:
    from cyris import bootstrap

    for name in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "CYRIS_APP_WORKER_NAME"):
        monkeypatch.setenv(name, "x")
    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path / "vault"))

    assert bootstrap.build_deps(cfg).worker_domains is not None


async def test_a_failing_process_usage_read_leaves_the_run_and_its_row(
    tmp_path: Path, caplog
) -> None:
    from cyris.adapters.store.runs import D1RunLog

    def boom() -> dict:
        raise OSError("no rusage")

    db = SqliteD1()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, record_run=D1RunLog(db, "sha1").record, process_usage=boom)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    [row] = db.query("SELECT summary FROM digest_runs").rows
    assert "cpu_seconds" not in json.loads(row["summary"])
    assert "Failed to read the process's resource use: no rusage" in caplog.text


def _down(_summary: dict) -> None:
    from cyris.adapters.store.d1 import D1Error

    raise D1Error("down")


async def test_a_failed_run_row_write_leaves_the_result_and_the_log_line(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, record_run=_down)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert _run_summary(caplog)["status"] == "no_articles"


async def test_a_failed_run_row_write_does_not_replace_the_runs_exception(
    tmp_path: Path,
) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = replace(deps, record_run=_down)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())


async def test_a_failed_run_row_write_is_logged_as_an_error(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, record_run=_down)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert any(
        r.levelname == "ERROR" and r.name == "cyris.service_layer.run_digest"
        for r in caplog.records
    )


async def test_a_zero_token_run_that_was_answered_records_what_discord_shows(
    tmp_path: Path,
) -> None:
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        _notify_llm(input_tokens=0, model="test-model"),
        FakeSource([_notify_article()]),
        discord_degraded=degraded,
    )
    deps, recorded = _recording(deps)
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/zero"
    deps.cfg.app.llm_provider.provider = "gemini"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert recorded[0]["degraded"] is False
    assert degraded == [False]


async def test_a_run_that_used_its_llm_records_not_degraded(tmp_path: Path) -> None:
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        _notify_llm(model="test-model"),
        FakeSource([_notify_article()]),
        discord_degraded=degraded,
    )
    deps, recorded = _recording(deps)
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/used"
    deps.cfg.app.llm_provider.provider = "gemini"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert recorded[0]["degraded"] is False
    assert degraded == [False]


async def test_a_run_with_no_llm_records_not_degraded(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, llm=None, source=FakeSource([_notify_article()]))
    deps, recorded = _recording(deps)
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/no-llm"

    await run_digest(deps, RunOptions())

    assert recorded[0]["degraded"] is False


async def test_a_run_without_content_records_no_degraded_verdict(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, recorded = _recording(deps)

    await run_digest(deps, RunOptions())

    assert "degraded" not in recorded[0]


def _second_notify_article() -> Article:
    article = _notify_article()
    article.id = 8
    article.url = "https://example.com/notify-2"
    article.title = "Notify Path Two"
    return article


async def test_a_provider_none_run_is_not_degraded(tmp_path: Path) -> None:
    deps, _ = make_deps(
        tmp_path, llm=None, source=FakeSource([_notify_article(), _second_notify_article()])
    )
    deps, recorded = _recording(deps)
    deps.cfg.app.llm_provider.provider = "none"
    deps.cfg.app.llm_provider.model = ""

    await run_digest(deps, RunOptions())

    assert recorded[0]["degraded"] is False


async def test_a_provider_none_run_ignores_a_leftover_model(tmp_path: Path) -> None:
    """A model left behind by the provider before "none" must not name the run's usage."""
    contents: list = []
    degraded: list = []
    deps, _ = make_deps(
        tmp_path,
        llm=None,
        source=FakeSource([_notify_article(), _second_notify_article()]),
        discord_contents=contents,
        discord_degraded=degraded,
    )
    deps, recorded = _recording(deps)
    deps.cfg.app.notify.discord_webhook_url = "https://discord.com/api/webhooks/1/none"
    deps.cfg.app.llm_provider.provider = "none"
    deps.cfg.app.llm_provider.model = "gemini-3.8-flash"

    await run_digest(deps, RunOptions())

    assert contents[0].usage.model == NO_LLM_MODEL
    assert recorded[0]["degraded"] is False
    assert degraded == [False]


def _follow_only_article() -> Article:
    article = _notify_article()
    article.source_name = "FanSource"
    article.source_lane = Lane.FOLLOW
    return article


class _ScoringFails(FakeLLM):
    """Raises on the first call, which is scoring's, and answers every later one."""

    async def complete(self, prompt: str, **kwargs):
        if not self.calls:
            self.calls.append({"prompt": prompt, **kwargs})
            raise RuntimeError("quota")
        return await super().complete(prompt, **kwargs)


@pytest.mark.parametrize(
    ("llm", "provider", "article", "degraded", "spent"),
    [
        (None, "gemini", _notify_article, True, False),
        (FakeLLM(error=RuntimeError("quota")), "gemini", _notify_article, True, False),
        (_ScoringFails(), "gemini", _notify_article, True, True),
        (FakeLLM(), "gemini", _follow_only_article, False, True),
        (None, "none", _notify_article, False, False),
    ],
    ids=["missing-key", "call-failed", "scoring-failed", "follow-only", "provider-none"],
)
async def test_every_channel_agrees_on_whether_a_run_fell_back(
    tmp_path: Path, llm, provider: str, article, degraded: bool, spent: bool
) -> None:
    """Only a fallback degrades a run; a healthy client's spend says nothing either way."""
    discord: list = []
    mailed: list = []

    async def mail(recipient, sender, content, **kwargs):
        mailed.append(kwargs["degraded"])

    deps, _ = make_deps(tmp_path, llm=llm, source=FakeSource([article()]), discord_degraded=discord)
    deps, recorded = _recording(replace(deps, send_email=mail))
    deps.cfg.app.llm_provider.provider = provider
    deps.cfg.app.notify.email_to = "me@example.org"

    report = await run_digest(deps, RunOptions())

    assert (recorded[0]["llm"]["input_tokens"] > 0) is spent
    assert recorded[0]["degraded"] is degraded
    assert discord == [degraded]
    assert mailed == [degraded]
    page = report.html_path.read_text(encoding="utf-8")
    assert ('class="notice err issue-note"' in page) is degraded


async def test_a_run_without_a_digest_store_writes_its_pages_as_before(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    assert deps.digest_store is None

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert "digest_store_error" not in _run_summary(caplog)
    assert report.html_path is not None and report.html_path.exists()
    assert list(report.html_path.parent.glob("*-raw.html"))


def _stored_digests(deps: Deps):
    from fakes import SqliteD1

    from cyris.adapters.store.digests import D1DigestStore

    db = SqliteD1()
    store = D1DigestStore(db)
    return replace(deps, digest_store=store), store, db


def _digest_count(db) -> int:
    return db.query("SELECT COUNT(*) AS n FROM digests").rows[0]["n"]


async def test_the_stored_digest_is_the_final_content(tmp_path: Path, caplog) -> None:
    source = FakeSource(
        [_notify_article(), _fan_article(article_id=8, title="Synth", url="newsletter:abc")]
    )
    deps, _ = make_deps(tmp_path, _notify_llm(), source)
    deps, store, db = _stored_digests(deps)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert _digest_count(db) == 1
    [row] = db.query("SELECT date, period FROM digests").rows
    loaded = store.load(row["date"], row["period"]).content
    assert loaded.synthetic_url_count == 1
    assert loaded.dead_link_count is not None
    assert loaded.usage.api_calls == _run_summary(caplog)["llm"]["api_calls"]


def _wire_run(tmp_path: Path, topic_names: list[str | None], *replies: str):
    """Skim articles the filter keeps, each under the topic named at its position."""
    wires = [
        _vote_article(i, f"Wire {i}", f"https://wire.example.test/{i}").model_copy(
            update={"source_lane": Lane.SKIM}
        )
        for i in range(len(topic_names))
    ]
    selected = [
        {"id": i, "title": f"Wire {i}", "source": "NotifySource", "topic_name": name}
        for i, name in enumerate(topic_names)
    ]
    llm = FakeLLM([json.dumps({"scores": []}), json.dumps({"selected": selected}), *replies])
    logged: list[DigestContent] = []
    deps, _ = make_deps(tmp_path, llm, FakeSource(wires))
    return replace(deps, log_usage=logged.append), llm, logged


async def test_a_run_with_sand_makes_one_more_call_and_its_receipt_shows_it(
    tmp_path: Path, caplog
) -> None:
    lines = json.dumps({"lines": {"0": "Two reports of one outage."}})
    deps, llm, logged = _wire_run(tmp_path, ["Outage", "Outage"], lines)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    asked = [
        next(k for k in ('"scores"', '"selected"', '"lines"') if k in c["system"])
        for c in llm.calls
    ]
    assert asked == ['"scores"', '"selected"', '"lines"']
    summary = _run_summary(caplog)
    assert summary["sand_lines"] == {
        "topics": 1,
        "written": 1,
        "api_calls": 1,
        "input_tokens": 500,
        "output_tokens": 100,
        "estimated_cost_usd": None,
    }
    assert summary["llm"]["api_calls"] == 3
    (content,) = logged
    record = usage_record(content)
    assert (record["api_calls"], record["input_tokens"], record["output_tokens"]) == (
        3,
        1500,
        300,
    )
    (cluster,) = content.news_clusters
    assert cluster.summary == "Two reports of one outage."


async def test_a_run_with_no_sand_makes_no_more_calls(tmp_path: Path, caplog) -> None:
    deps, llm, logged = _wire_run(tmp_path, [None, None])

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert len(llm.calls) == 2
    summary = _run_summary(caplog)
    assert "sand_lines" not in summary
    assert summary["llm"]["api_calls"] == 2
    assert usage_record(logged[0])["api_calls"] == 2


async def test_the_stored_digest_keeps_the_start_its_run_is_named_by(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, db = _stored_digests(deps)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    [row] = db.query("SELECT date, period FROM digests").rows
    started = store.load(row["date"], row["period"]).content.started_at
    run_start = datetime.fromisoformat(_run_summary(caplog)["started_at"])
    assert started == run_start
    assert started.utcoffset() == ZoneInfo("Asia/Taipei").utcoffset(run_start)
    assert row["period"] == "morning"


class _ExplodingDigestStore:
    def __init__(self) -> None:
        self.calls = 0

    def save(self, content, *, raw_page) -> None:
        from cyris.adapters.store.d1 import D1Error

        self.calls += 1
        raise D1Error("D1 unavailable")


async def test_a_failed_digest_write_leaves_the_run_as_it_was(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    digest_store = _ExplodingDigestStore()
    deps = replace(deps, digest_store=digest_store)

    report = await run_digest(deps, RunOptions())

    assert digest_store.calls == 1
    assert report.status == "ok"
    assert report.html_path is not None and report.html_path.exists()


async def test_a_failed_digest_write_is_named_in_the_summary_and_the_run_row(
    tmp_path: Path, caplog
) -> None:
    from fakes import SqliteD1

    from cyris.adapters.store.runs import D1RunLog

    db = SqliteD1()
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps = replace(
        deps, digest_store=_ExplodingDigestStore(), record_run=D1RunLog(db, "sha1").record
    )

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    summary = _run_summary(caplog)
    assert summary["digest_store_error"] == "D1 unavailable"
    assert summary["status"] == "ok"
    [row] = db.query("SELECT summary FROM digest_runs").rows
    assert json.loads(row["summary"])["digest_store_error"] == "D1 unavailable"


async def test_a_stored_digest_leaves_no_error_in_the_summary(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, _store, db = _stored_digests(deps)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert "digest_store_error" not in _run_summary(caplog)
    assert _digest_count(db) == 1


async def test_an_empty_window_stores_no_digest_and_names_no_error(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, _store, db = _stored_digests(deps)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert "digest_store_error" not in _run_summary(caplog)
    assert _digest_count(db) == 0


async def test_a_preview_leaves_the_stored_digest_untouched(tmp_path: Path) -> None:
    from cyris.utils.timezone import now_in_timezone

    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, db = _stored_digests(deps)
    # A preview saves no articles, so it can only digest what the store already holds.
    deps.store.save([_notify_article()])
    today = now_in_timezone(deps.cfg.app.general.timezone).strftime("%Y-%m-%d")
    published = DigestContent(
        date=today,
        period="morning",
        sources_processed=1,
        articles_received=99,
        articles_included=99,
        usage=UsageStats(),
    )
    store.save(published, raw_page=True)

    report = await run_digest(deps, RunOptions(dry_run=True))

    assert report.status == "ok"
    assert today in report.rendered
    assert _digest_count(db) == 1
    assert store.load(today, "morning").content.articles_included == 99


async def test_a_run_without_html_output_still_stores_its_digest(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, db = _stored_digests(replace(deps, html_writer=None))

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert _digest_count(db) == 1
    [row] = db.query("SELECT date, period FROM digests").rows
    assert store.load(row["date"], row["period"]).raw_page is False


async def test_a_failed_publish_keeps_the_stored_digest(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.promote.pages_project = "cyris-digest"
    deps, _store, db = _stored_digests(replace(deps, publish_site=lambda _pages, _slug: False))

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert _run_summary(caplog)["status"] == "publish_failed"
    assert _digest_count(db) == 1


class _StoreLosingTheWindowAfterVerdicts:
    """The real store, except the window can no longer be read once states are written."""

    def __init__(self, store) -> None:
        self._store = store
        self._judged = False

    def __getattr__(self, name):
        return getattr(self._store, name)

    def update_states(self, *args, **kwargs):
        self._judged = True
        return self._store.update_states(*args, **kwargs)

    def load_by_time_range(self, *args, **kwargs):
        if self._judged:
            raise RuntimeError("window unreadable")
        return self._store.load_by_time_range(*args, **kwargs)


@pytest.mark.parametrize("collected", [True, False])
async def test_the_stored_digest_renders_the_published_page(
    tmp_path: Path, collected: bool
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps.cfg.app.promote.pages_project = "cyris-digest"
    published: dict[str, bytes] = {}

    def capture(pages: dict[str, bytes], _slug: str) -> bool:
        published.update(pages)
        return True

    deps, store, db = _stored_digests(replace(deps, publish_site=capture))
    if not collected:
        deps = replace(deps, store=_StoreLosingTheWindowAfterVerdicts(deps.store))

    await run_digest(deps, RunOptions())

    [key] = db.query("SELECT date, period FROM digests").rows
    row = store.load(key["date"], key["period"])
    assert row.raw_page is collected
    writer = deps.html_writer
    rerendered = writer.render(row.content, raw_page=row.raw_page).encode("utf-8")
    assert rerendered == published["/" + writer.digest_filename(key["date"], key["period"])]
    assert ("/" + writer.raw_filename(key["date"], key["period"]) in published) is collected


@pytest.mark.parametrize("raw_written", [True, False])
async def test_the_stored_digest_renders_the_written_page(
    tmp_path: Path, raw_written: bool
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, db = _stored_digests(deps)
    if not raw_written:

        def refuse(*_args):
            raise OSError("disk full")

        deps.html_writer.write_raw = refuse

    report = await run_digest(deps, RunOptions())

    [key] = db.query("SELECT date, period FROM digests").rows
    row = store.load(key["date"], key["period"])
    assert row.raw_page is raw_written
    on_disk = report.html_path.read_text(encoding="utf-8")
    assert deps.html_writer.render(row.content, raw_page=row.raw_page) == on_disk
    if not raw_written:
        assert on_disk != deps.html_writer.render(row.content, raw_page=True)


_FAILED_SUBJECT = re.compile(r"^Digest run failed: \d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$")
_ALERT_WEBHOOK = "https://discord.com/api/webhooks/1/alert"


def _with_alert_channels(deps: Deps, discord, mail) -> Deps:
    deps.cfg.app.notify.discord_webhook_url = _ALERT_WEBHOOK
    deps.cfg.app.notify.email_to = "me@example.org"
    deps.cfg.app.notify.email_from = "d@example.org"
    return replace(deps, send_discord_alert=discord, send_email_alert=mail)


def _subject_hour(subject: str, year: int) -> datetime:
    """The hour a subject names, `11/16 0800`, in `year`, which it leaves out."""
    found = re.search(r"(\d{1,2})/(\d{1,2}) (\d{2})00", subject)
    assert found is not None
    month, day, hour = map(int, found.groups())
    return datetime(year, month, day, hour, tzinfo=ZoneInfo("Asia/Taipei"))


def _recording_alert_fakes() -> tuple[list, list, object, object]:
    discord_calls: list[tuple] = []
    mail_calls: list[tuple] = []

    async def discord(webhook_url, alert):
        discord_calls.append((webhook_url, *alert_message(alert)))

    async def mail(recipient, sender, alert):
        mail_calls.append((recipient, sender, *alert_message(alert)))

    return discord_calls, mail_calls, discord, mail


def _real_alert_senders(deps: Deps) -> Deps:
    """Both channels through the adapters' own senders, mail bound as `build_deps` binds it."""
    return _with_alert_channels(
        deps, send_discord_alert, partial(send_alert_mail, account_id="acct", token="tok")
    )


def _unreadable_catalog(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every alert wording fails as a catalog read would; returns the languages asked for."""
    asked: list[str] = []

    def translator(language: str):
        asked.append(language)
        raise OSError("catalog unreadable")

    monkeypatch.setattr("cyris.adapters.run_alert.translator", translator)
    return asked


def _alert_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "ERROR" and r.name == "cyris.service_layer.run_digest"
    ]


async def test_a_raised_run_names_the_error_on_discord_and_in_mail(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    assert len(discord_calls) == 1
    webhook, subject, text = discord_calls[0]
    assert webhook == _ALERT_WEBHOOK
    assert _FAILED_SUBJECT.match(subject)
    assert text == "RuntimeError: the store is gone"
    assert mail_calls == [("me@example.org", "d@example.org", subject, text)]


async def test_a_raised_run_is_headed_in_the_output_language(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    deps.cfg.app.digest.output_language = "zh-Hant"
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    [(_, subject, text)] = discord_calls
    assert re.match(r"^精選產生失敗：\d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$", subject)
    assert text == "RuntimeError: the store is gone"
    assert mail_calls[0][2:] == (subject, text)


async def test_a_raised_run_with_no_digest_settings_still_alerts_in_english(
    tmp_path: Path,
) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    deps.cfg.app.digest = None
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    [(_, subject, _)] = discord_calls
    assert subject.startswith("Digest run failed: ")
    assert len(mail_calls) == 1


async def test_the_failure_alert_names_the_hour_the_run_started(tmp_path: Path) -> None:
    discord_calls, _, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    _exploding_store(deps)
    before = now_in_timezone("Asia/Taipei").replace(minute=0, second=0, microsecond=0)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    after = now_in_timezone("Asia/Taipei")
    when = _subject_hour(discord_calls[0][1], before.year)
    assert before <= when <= after


async def test_a_run_that_fails_before_reading_its_clock_still_alerts_with_the_time(
    tmp_path: Path, monkeypatch
) -> None:
    discord_calls, _, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)

    def no_clock(tz_name: str) -> datetime:
        raise ValueError("no clock")

    monkeypatch.setattr("cyris.service_layer.run_digest.now_in_timezone", no_clock)

    with pytest.raises(ValueError, match="no clock"):
        await run_digest(deps, RunOptions())

    assert _FAILED_SUBJECT.match(discord_calls[0][1])


async def test_the_failure_alert_is_sent_after_the_run_is_recorded(tmp_path: Path) -> None:
    events: list[str] = []

    def record(summary: dict) -> None:
        events.append("record")

    async def discord(webhook_url, alert):
        events.append("discord")

    async def mail(recipient, sender, alert):
        events.append("mail")

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    deps = replace(deps, record_run=record)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    assert events == ["record", "discord", "mail"]


async def test_a_failed_run_record_still_alerts_and_keeps_the_store_error(
    tmp_path: Path,
) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()

    def record(summary: dict) -> None:
        raise RuntimeError("d1 down")

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    deps = replace(deps, record_run=record)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    assert len(discord_calls) == 1
    assert len(mail_calls) == 1


async def test_an_error_with_no_message_is_named_by_its_type_alone(tmp_path: Path) -> None:
    discord_calls, _, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)

    def explode(*args, **kwargs):
        raise RuntimeError()

    deps.store.save = explode

    with pytest.raises(RuntimeError):
        await run_digest(deps, RunOptions())

    assert discord_calls[0][2] == "RuntimeError"


_FETCH_SUBJECT = re.compile(r"^Digest run fetched nothing: \d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$")


class BrokenSource(FakeSource):
    def __init__(self) -> None:
        super().__init__([])

    async def fetch_articles(self, **kwargs) -> list[Article]:
        raise RuntimeError("down")


class OtherBrokenSource(BrokenSource):
    pass


async def _fetch_failure_alerts(
    tmp_path: Path, sources: list, language: str = "en"
) -> tuple[object, list, list]:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, fetch_sources=sources)
    deps = _with_alert_channels(deps, discord, mail)
    deps.cfg.app.digest.output_language = language
    report = await run_digest(deps, RunOptions())
    return report, discord_calls, mail_calls


@respx.mock
async def test_a_dead_rss_buffer_alerts_as_a_failed_fetch(tmp_path: Path) -> None:
    worker = "https://cyris-rss.test"
    route = respx.get(f"{worker}/articles").mock(return_value=httpx.Response(503))

    report, discord_calls, mail_calls = await _fetch_failure_alerts(
        tmp_path, [CloudflareRssSource(worker, "tok")]
    )

    assert route.call_count == 1
    assert report.status == "no_articles"
    assert report.failed_sources == ["CloudflareRssSource"]
    assert discord_calls[0][2] == "Failed sources: CloudflareRssSource"
    assert len(mail_calls) == 1


async def test_a_failed_fetch_alerts_even_when_stored_rows_make_an_issue(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    keep_sources(deps.cfg, "Blog")
    deps.store.save(
        [
            Article(
                id=1,
                title="Stored an hour ago",
                url="https://example.com/stored",
                content="Body.",
                published_at=datetime.now(UTC) - timedelta(hours=2),
                source_name="Blog",
                source_lane=Lane.FOLLOW,
                source_tags=[],
            )
        ]
    )
    deps = _with_alert_channels(replace(deps, fetch_sources=[BrokenSource()]), discord, mail)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert [c[2] for c in discord_calls] == ["Failed sources: BrokenSource"]
    assert len(mail_calls) == 1


async def test_a_run_that_fetched_nothing_names_the_failed_source(tmp_path: Path) -> None:
    report, discord_calls, mail_calls = await _fetch_failure_alerts(tmp_path, [BrokenSource()])

    assert report.status == "no_articles"
    assert report.failed_sources == ["BrokenSource"]
    assert len(discord_calls) == 1
    assert len(mail_calls) == 1
    assert discord_calls[0][2] == "Failed sources: BrokenSource"
    assert mail_calls[0][3] == "Failed sources: BrokenSource"
    assert _FETCH_SUBJECT.match(discord_calls[0][1])
    assert mail_calls[0][2] == discord_calls[0][1]


async def test_a_run_that_fetched_nothing_names_every_failed_source(tmp_path: Path) -> None:
    _, discord_calls, mail_calls = await _fetch_failure_alerts(
        tmp_path, [BrokenSource(), OtherBrokenSource()]
    )

    assert discord_calls[0][2] == "Failed sources: BrokenSource, OtherBrokenSource"
    assert mail_calls[0][3] == "Failed sources: BrokenSource, OtherBrokenSource"


async def test_a_run_that_fetched_nothing_is_worded_in_the_output_language(
    tmp_path: Path,
) -> None:
    _, discord_calls, mail_calls = await _fetch_failure_alerts(
        tmp_path, [BrokenSource(), OtherBrokenSource()], language="zh-Hant"
    )

    [(_, subject, text)] = discord_calls
    assert re.match(r"^精選沒抓到任何文章：\d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$", subject)
    assert text == "抓取失敗的來源：BrokenSource, OtherBrokenSource"
    assert mail_calls[0][2:] == (subject, text)


async def test_a_healthy_empty_source_is_left_off_the_failed_fetch_alert(tmp_path: Path) -> None:
    _, discord_calls, _ = await _fetch_failure_alerts(tmp_path, [BrokenSource(), FakeSource([])])

    assert discord_calls[0][2] == "Failed sources: BrokenSource"


async def test_an_empty_healthy_window_sends_no_failure_alert(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = _with_alert_channels(deps, discord, mail)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert discord_calls == []
    assert mail_calls == []


async def test_nothing_pending_sends_no_failure_alert_even_if_a_source_failed(
    tmp_path: Path,
) -> None:
    article = _notify_article()
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([article]))
    deps.store.save([article])
    assert deps.store.accept([article.url]) == 1
    deps = replace(deps, fetch_sources=[BrokenSource(), FakeSource([article])])
    deps = _with_alert_channels(deps, discord, mail)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_pending"
    assert report.failed_sources == ["BrokenSource"]
    assert discord_calls == []
    assert mail_calls == []


async def test_a_finished_digest_sends_the_digest_and_no_failure_alert(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, notifications = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert notifications == ["discord"]
    assert discord_calls == []
    assert mail_calls == []


async def test_a_dry_run_that_raises_sends_no_failure_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(**kwargs):
        raise RuntimeError("no network")

    monkeypatch.setattr("cyris.service_layer.run_digest.fetch_all_articles", refuse)
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = _with_alert_channels(deps, discord, mail)

    with pytest.raises(RuntimeError, match="no network"):
        await run_digest(deps, RunOptions(dry_run=True))

    assert discord_calls == []
    assert mail_calls == []


async def test_a_dry_run_that_fetched_nothing_sends_no_failure_alert(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, fetch_sources=[BrokenSource()])
    deps = _with_alert_channels(deps, discord, mail)

    report = await run_digest(deps, RunOptions(dry_run=True))

    assert report.status == "no_articles"
    assert discord_calls == []
    assert mail_calls == []


async def test_a_run_cancelled_by_sigterm_sends_no_failure_alert(tmp_path: Path) -> None:
    fetching = asyncio.Event()

    class HangingSource(FakeSource):
        async def fetch_articles(self, **kwargs) -> list[Article]:
            fetching.set()
            await asyncio.Event().wait()
            return []

    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), HangingSource([]))
    deps = _with_alert_channels(deps, discord, mail)
    deps, recorded = _recording(deps)
    task = asyncio.create_task(run_digest(deps, RunOptions()))
    await fetching.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert discord_calls == []
    assert mail_calls == []
    [summary] = recorded
    assert summary["status"] == "error"


async def test_a_broken_discord_alert_still_sends_the_mail(tmp_path: Path) -> None:
    mail_calls: list[tuple] = []

    async def discord(webhook_url, alert):
        raise ValueError("discord broke")

    async def mail(recipient, sender, alert):
        mail_calls.append((recipient, sender, *alert_message(alert)))

    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, discord, mail)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone"):
        await run_digest(deps, RunOptions())

    assert len(mail_calls) == 1
    recipient, sender, subject, text = mail_calls[0]
    assert recipient == "me@example.org"
    assert sender == "d@example.org"
    assert text == "RuntimeError: the store is gone"
    assert _FAILED_SUBJECT.match(subject)


class StrlessError(Exception):
    """An exception whose message cannot be rendered."""

    def __str__(self) -> str:
        raise ValueError("no string")


async def _broken_alert(*_args, **_kwargs):
    raise ValueError("alert broke")


async def test_a_broken_alert_does_not_replace_the_runs_exception(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, _broken_alert, _broken_alert)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone") as caught:
        await run_digest(deps, RunOptions())

    assert type(caught.value) is RuntimeError
    errors = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "ERROR" and r.name == "cyris.service_layer.run_digest"
    ]
    assert sum("alert broke" in m for m in errors) == 2


@respx.mock
async def test_an_alert_that_cannot_be_worded_does_not_replace_the_runs_exception(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    asked = _unreadable_catalog(monkeypatch)
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _real_alert_senders(deps)
    _exploding_store(deps)

    with pytest.raises(RuntimeError, match="the store is gone") as caught:
        await run_digest(deps, RunOptions())

    assert type(caught.value) is RuntimeError
    assert asked == ["en", "en"]
    assert respx.calls.call_count == 0
    assert [m for m in _alert_errors(caplog) if "catalog unreadable" in m] == [
        "Failure alert: Discord skipped: catalog unreadable",
        "Failure alert: mail skipped: catalog unreadable",
    ]


@respx.mock
async def test_a_run_that_sends_no_alert_words_none(tmp_path: Path, caplog, monkeypatch) -> None:
    asked = _unreadable_catalog(monkeypatch)
    deps, notifications = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps = _real_alert_senders(deps)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert notifications == ["discord"]
    assert asked == []
    assert _alert_errors(caplog) == []


async def test_a_broken_alert_does_not_fail_a_run_that_fetched_nothing(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps = replace(deps, fetch_sources=[BrokenSource()])
    deps = _with_alert_channels(deps, _broken_alert, _broken_alert)

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"


async def test_an_unprintable_run_error_is_not_replaced_by_its_alert(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = _with_alert_channels(deps, _broken_alert, _broken_alert)
    deps, recorded = _recording(deps)

    def explode(*args, **kwargs):
        raise StrlessError()

    deps.store.save = explode

    with pytest.raises(StrlessError):
        await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["status"] == "error"


def _info(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "INFO" and r.name == "cyris.service_layer.run_digest"
    ]


async def test_a_due_alert_with_no_channel_configured_says_which_it_skipped(
    tmp_path: Path, caplog
) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps = replace(deps, send_discord_alert=discord, send_email_alert=mail)
    assert deps.cfg.app.notify.discord_webhook_url == ""
    assert deps.cfg.app.notify.email_to == ""
    _exploding_store(deps)

    with (
        caplog.at_level("INFO", logger="cyris.service_layer.run_digest"),
        pytest.raises(RuntimeError, match="the store is gone"),
    ):
        await run_digest(deps, RunOptions())

    messages = _info(caplog)
    assert "Failure alert: no webhook set, skipping Discord" in messages
    assert "Failure alert: no email address set, skipping mail" in messages
    assert discord_calls == []
    assert mail_calls == []


async def test_a_due_mail_alert_without_api_credentials_is_a_warning(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([_notify_article()]))
    deps.cfg.app.notify.email_to = "me@example.org"
    assert deps.send_email_alert is None
    _exploding_store(deps)

    with (
        caplog.at_level("WARNING", logger="cyris.service_layer.run_digest"),
        pytest.raises(RuntimeError, match="the store is gone"),
    ):
        await run_digest(deps, RunOptions())

    assert any(
        r.levelname == "WARNING" and "CLOUDFLARE_ACCOUNT_ID" in r.getMessage()
        for r in caplog.records
    )


async def test_a_finished_run_with_no_webhook_logs_no_failure_alert(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    assert deps.cfg.app.notify.discord_webhook_url == ""

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert not any("Failure alert:" in r.getMessage() for r in caplog.records)


class _Site:
    """A Pages site whose file list grows only on a deploy that succeeds."""

    def __init__(self, files: list[str] | None = None, *, up: bool = True) -> None:
        self.files = list(files or [])
        self.up = up
        self.deploys: list[tuple[dict[str, bytes], str]] = []

    def publish(self, pages: dict[str, bytes], slug: str) -> bool:
        self.deploys.append((pages, slug))
        if self.up:
            self.files = sorted({*self.files, *(p.lstrip("/") for p in pages)})
        return self.up

    def filenames(self) -> list[str]:
        return list(self.files)


def _on(deps: Deps, site: _Site) -> Deps:
    deps.cfg.app.promote.pages_project = "cyris-digest"
    return replace(deps, publish_site=site.publish, site_filenames=site.filenames)


def _nothing_left_pending(deps: Deps) -> None:
    """The fixture's summary names an unknown id, so its row stays pending; judge it.

    A run with an empty fetch still processes the window's pending rows, so "nothing
    new arrives" needs no pending row either.
    """
    store = deps.store
    store.update_states(
        {"https://example.com/notify": (ArticleState.REJECTED, None)},
        digest_date=now_in_timezone(deps.cfg.app.general.timezone).strftime("%Y-%m-%d"),
    )


async def test_the_next_run_publishes_the_issue_whose_publish_failed(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, db = _stored_digests(deps)
    site = _Site(up=False)
    deps = _on(deps, site)
    await run_digest(deps, RunOptions())
    [key] = db.query("SELECT date, period FROM digests").rows
    slug = f"{key['date']}-{key['period']}"
    assert site.files == []

    site.up = True
    site.deploys.clear()
    # Nothing new arrives, so this run has no issue of its own to publish.
    _nothing_left_pending(deps)
    deps = replace(deps, fetch_sources=[FakeSource([])])
    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    [(pages, deployed_slug)] = site.deploys
    assert deployed_slug == slug
    stored = store.load(key["date"], key["period"])
    writer = deps.html_writer
    # The raw page went with the failed run's memory: the republished page does not link it.
    assert pages[f"/{slug}.html"] == writer.render(stored.content, raw_page=False).encode()
    assert f"{slug}.html" in pages["/index.html"].decode()
    assert f"{slug}.html" in site.files
    assert _run_summary(caplog)["republished"] == [slug]


async def test_a_run_republishes_nothing_when_every_stored_issue_is_live(
    tmp_path: Path, caplog
) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, _store, _db = _stored_digests(deps)
    site = _Site()
    deps = _on(deps, site)
    await run_digest(deps, RunOptions())
    site.deploys.clear()
    _nothing_left_pending(deps)
    deps = replace(deps, fetch_sources=[FakeSource([])])

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    assert site.deploys == []
    assert "republished" not in _run_summary(caplog)


async def test_the_republished_archive_leads_with_the_newest_issue(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, store, _db = _stored_digests(deps)
    site = _Site(["2026-04-15-evening.html"])
    deps = _on(deps, site)

    def issue(period: str, included: int) -> DigestContent:
        return DigestContent(
            date="2026-04-15",
            period=period,
            sources_processed=1,
            articles_received=included,
            articles_included=included,
            usage=UsageStats(),
        )

    # The morning issue failed to publish; the evening one, saved after it, is live.
    store.save(issue("morning", 3), raw_page=False)
    store.save(issue("evening", 41), raw_page=False)

    await run_digest(deps, RunOptions())

    [(pages, slug)] = site.deploys
    assert slug == "2026-04-15-morning"
    index = pages["/index.html"].decode()
    expected = deps.html_writer.render_index(
        ["2026-04-15-evening.html", "2026-04-15-morning.html"],
        content=issue("evening", 41),
        counts={},
    )
    assert index == expected


async def test_an_issue_whose_content_no_longer_reads_holds_back_no_other_republish(
    tmp_path: Path, caplog
) -> None:
    """A restored tenant's older issues come back from `digests`, but one saved before
    `DigestContent` changed may not validate: it alone is left out (ADR-0066)."""
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, store, db = _stored_digests(deps)
    site = _Site()
    deps = _on(deps, site)

    def issue(date: str) -> DigestContent:
        return DigestContent(
            date=date,
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(),
        )

    for date in ("2026-04-13", "2026-04-14", "2026-04-15"):
        store.save(issue(date), raw_page=False)
    for date in ("2026-04-13", "2026-04-15"):
        db.query(
            "UPDATE digests SET content = ? WHERE date = ?",
            ['{"date": "' + date + '", "shape": "an older one"}', date],
        )

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        await run_digest(deps, RunOptions())

    [(pages, slug)] = site.deploys
    assert slug == "2026-04-14-morning"
    assert "/2026-04-14-morning.html" in pages
    assert not {"/2026-04-13-morning.html", "/2026-04-15-morning.html"} & set(pages)
    # The archive leads with the newest issue that still reads.
    assert (
        pages["/index.html"]
        == deps.html_writer.render_index(
            ["2026-04-14-morning.html"], content=issue("2026-04-14"), counts={}
        ).encode()
    )
    summary = _run_summary(caplog)
    assert summary["republished"] == ["2026-04-14-morning"]
    assert summary["republish_unreadable"] == ["2026-04-15-morning", "2026-04-13-morning"]


async def test_a_failed_republish_leaves_the_run_to_finish(tmp_path: Path, caplog) -> None:
    deps, _ = make_deps(tmp_path, _notify_llm(), FakeSource([_notify_article()]))
    deps, store, _db = _stored_digests(deps)
    store.save(
        DigestContent(
            date="2026-04-15",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(),
        ),
        raw_page=False,
    )
    site = _Site()
    deps = _on(deps, site)
    real_publish = site.publish

    def publish(pages: dict[str, bytes], slug: str) -> bool:
        if slug == "2026-04-15-morning":
            raise RuntimeError("Pages unavailable")
        return real_publish(pages, slug)

    deps = replace(deps, publish_site=publish)

    with caplog.at_level("INFO", logger="cyris.service_layer.run_digest"):
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    summary = _run_summary(caplog)
    assert summary["status"] == "ok"
    assert summary["republish_failed"] == ["2026-04-15-morning"]


async def test_a_preview_republishes_nothing(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, store, _db = _stored_digests(deps)
    store.save(
        DigestContent(
            date="2026-04-15",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(),
        ),
        raw_page=False,
    )
    site = _Site()
    deps = _on(deps, site)

    await run_digest(deps, RunOptions(dry_run=True))

    assert site.deploys == []


# ---- the vote-similarity pool: recorded beside the run, never changing it ----------

_LIKED = "https://example.com/liked"
_DISLIKED = "https://example.com/disliked"
_DISLIKED_AGAIN = "https://example.com/disliked-again"


class _TitleEmbedder:
    """Embeds each title the vote tests use to a fixed direction."""

    VECTORS = {
        "Liked before": [1.0, 0.0, 0.0],
        "Disliked before": [0.0, 1.0, 0.0],
        "Notify Path": [1.0, 0.2, 0.0],
        "Disliked again": [0.0, 1.0, 0.1],
    }

    def __init__(self) -> None:
        self.usage = SimpleNamespace(as_dict=lambda: {"embedded": 0})

    async def embed(self, texts: list[str]) -> list[list[float]]:
        from cyris.domain.similarity import normalize

        return [normalize(self.VECTORS[t]) for t in texts]


def _vote_article(article_id: int, title: str, url: str) -> Article:
    return Article(
        id=article_id,
        title=title,
        url=url,
        content="Some text.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="NotifySource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )


def _vote_llm() -> FakeLLM:
    """Summarizes the group's first article: the only one left once its neighbour is suppressed."""
    section = {"heading": "AI", "summary": "S", "articles": [{"id": 0}]}
    return FakeLLM([json.dumps({"scores": []}), json.dumps({"sections": [section]})])


def _voting_deps(
    tmp_path: Path, record_similarity, *, votes: bool = True
) -> tuple[Deps, list, list[dict]]:
    """Two candidates in the window, one close to a downvote, and the reader's two votes."""
    candidates = [_notify_article(), _vote_article(8, "Disliked again", _DISLIKED_AGAIN)]
    contents: list = []
    deps, _ = make_deps(tmp_path, _vote_llm(), FakeSource(candidates), discord_contents=contents)
    deps.cfg.app.vote_similarity.enabled = True
    deps, recorded = _recording(
        replace(
            deps,
            embedder=_TitleEmbedder(),
            record_similarity=record_similarity,
        )
    )
    deps.store.save(candidates)
    if votes:
        deps.store.save(
            [
                _vote_article(20, "Liked before", _LIKED),
                _vote_article(21, "Disliked before", _DISLIKED),
            ]
        )
        deps.store.accept([_LIKED])
        deps.store.reject([_DISLIKED], "not_interested")
        deps.store.update_triage_timestamp([_LIKED, _DISLIKED], datetime.now(UTC))
    return deps, contents, recorded


async def test_the_similarity_record_gets_one_row_per_judged_candidate(tmp_path: Path) -> None:
    calls: list[tuple] = []
    deps, _, recorded = _voting_deps(
        tmp_path, lambda run_at, period, verdicts: calls.append((run_at, period, verdicts))
    )

    await run_digest(deps, RunOptions(period="evening"))

    [summary] = recorded
    [(run_at, period, verdicts)] = calls
    assert (run_at, period) == (summary["started_at"], "evening")
    assert summary["vote_similarity_judged"] == len(verdicts) == 2
    assert sorted((v.url, v.nearest_up_url, v.nearest_down_url) for v in verdicts) == [
        (_DISLIKED_AGAIN, _LIKED, _DISLIKED),
        ("https://example.com/notify", _LIKED, _DISLIKED),
    ]
    by_url = {v.url: v for v in verdicts}
    assert by_url[_DISLIKED_AGAIN].down_similarity > by_url[_DISLIKED_AGAIN].up_similarity


async def test_the_digest_is_the_same_with_or_without_the_similarity_record(
    tmp_path: Path,
) -> None:
    recorded_deps, recorded_contents, _ = _voting_deps(tmp_path / "a", lambda *_: None)
    bare_deps, bare_contents, _ = _voting_deps(tmp_path / "b", None)

    await run_digest(recorded_deps, RunOptions())
    await run_digest(bare_deps, RunOptions())

    [with_record], [without_record] = recorded_contents, bare_contents
    # Each run stamps its own start, and two runs can straddle a second.
    assert with_record.model_dump(exclude={"started_at"}) == without_record.model_dump(
        exclude={"started_at"}
    )
    assert "Notify Path" in str(with_record.model_dump())
    assert "Disliked again" not in str(with_record.model_dump())


async def test_a_failing_similarity_record_leaves_the_run_and_its_digest(
    tmp_path: Path, caplog
) -> None:
    from cyris.adapters.store.d1 import D1Error

    def down(*_args) -> None:
        raise D1Error("down")

    failing_deps, failing_contents, recorded = _voting_deps(tmp_path / "a", down)
    bare_deps, bare_contents, _ = _voting_deps(tmp_path / "b", None)

    with caplog.at_level("ERROR", logger="cyris.service_layer.run_digest"):
        report = await run_digest(failing_deps, RunOptions())
    await run_digest(bare_deps, RunOptions())

    [summary] = recorded
    assert report.status == summary["status"] == "ok"
    assert summary["vote_similarity_record_error"] == "down"
    # Each run stamps its own start, and two runs can straddle a second.
    assert failing_contents[0].model_dump(exclude={"started_at"}) == bare_contents[0].model_dump(
        exclude={"started_at"}
    )
    assert "Failed to record vote similarity: down" in caplog.text


async def test_a_preview_judges_but_records_no_similarity(tmp_path: Path) -> None:
    calls: list = []
    deps, _, recorded = _voting_deps(tmp_path, lambda *args: calls.append(args))

    await run_digest(deps, RunOptions(dry_run=True))

    [summary] = recorded
    assert summary["vote_similarity_judged"] == 2
    assert calls == []


async def test_a_skipped_similarity_pass_records_nothing(tmp_path: Path) -> None:
    calls: list = []
    deps, _, recorded = _voting_deps(tmp_path, lambda *args: calls.append(args), votes=False)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["vote_similarity_skipped"] == "no human-voted articles yet"
    assert "vote_similarity_judged" not in summary
    assert calls == []


class _WideSeedEmbedder(_TitleEmbedder):
    """Embeds the downvote's title one dimension longer than every other title."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        from cyris.domain.similarity import normalize

        vectors = await super().embed(texts)
        return [
            normalize([*v, 1.0]) if t == "Disliked before" else v
            for t, v in zip(texts, vectors, strict=True)
        ]


async def test_a_seed_of_another_length_than_the_candidates_does_not_fail_the_run(
    tmp_path: Path,
) -> None:
    deps, contents, recorded = _voting_deps(tmp_path, None)
    deps = replace(deps, embedder=_WideSeedEmbedder())

    report = await run_digest(deps, RunOptions())

    [summary] = recorded
    assert report.status == summary["status"] == "ok"
    assert summary["vote_similarity_judged"] == 2
    assert summary["vote_similarity_length_mismatch"] == {
        "seeds": 1,
        "candidates": 0,
        "lengths": [4],
        "urls": {_DISLIKED: 4},
    }
    assert "Notify Path" in str(contents[0].model_dump())


class _FailingEmbedder(_TitleEmbedder):
    def __init__(self, failure: Exception) -> None:
        super().__init__()
        self._failure = failure

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise self._failure


_SIMILARITY_WARNING_SUBJECT = re.compile(
    r"^Vote similarity did not run: \d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$"
)


async def _similarity_failure_run(
    tmp_path: Path, failure: Exception | None = None, *, embedder=None, language="en", **fakes
):
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, contents, recorded = _voting_deps(tmp_path, lambda *args: None)
    deps = _with_alert_channels(
        replace(deps, embedder=embedder or _FailingEmbedder(failure)),
        fakes.get("discord", discord),
        fakes.get("mail", mail),
    )
    deps.cfg.app.digest.output_language = language

    report = await run_digest(deps, RunOptions())

    return report, contents, recorded, discord_calls, mail_calls


async def test_a_rejected_embedding_key_warns_each_channel_and_the_digest_still_publishes(
    tmp_path: Path,
) -> None:
    rejection = EmbeddingRejectedError(401, "Unauthorized: API key not valid")

    report, contents, recorded, discord_calls, mail_calls = await _similarity_failure_run(
        tmp_path, rejection
    )

    assert report.status == "ok"
    assert len(contents) == 1
    [(webhook, subject, text)] = discord_calls
    assert webhook == _ALERT_WEBHOOK
    assert _SIMILARITY_WARNING_SUBJECT.match(subject)
    assert "Reader votes had no effect" in text
    assert "HTTP 401 Unauthorized: API key not valid" in text
    assert mail_calls == [("me@example.org", "d@example.org", subject, text)]
    [summary] = recorded
    assert summary["status"] == "ok"
    assert summary["vote_similarity_skipped"].startswith("embedding failed: 401")


async def test_the_english_warning_says_why_votes_did_nothing_and_what_to_fix(
    tmp_path: Path,
) -> None:
    _, _, _, discord_calls, _ = await _similarity_failure_run(
        tmp_path, EmbeddingRejectedError(403, "Forbidden")
    )

    [(_, _, text)] = discord_calls
    assert text == (
        "Reader votes had no effect: the digest was published unfiltered. The embedding API "
        "refused the request: HTTP 403 Forbidden. This repeats every run until the embedding "
        "key or its permissions are fixed."
    )


async def test_a_rejected_embedding_key_warns_in_the_output_language(tmp_path: Path) -> None:
    _, _, _, discord_calls, mail_calls = await _similarity_failure_run(
        tmp_path, EmbeddingRejectedError(403, "Forbidden"), language="zh-Hant"
    )

    [(_, subject, text)] = discord_calls
    assert re.match(r"^投票相似度未執行：\d{1,2}/\d{1,2} \d{2}00 Asia/Taipei$", subject)
    assert text == (
        "讀者的投票沒有作用，精選未經過濾就直接發布。嵌入 API "
        "拒絕了請求：HTTP 403 Forbidden。在嵌入金鑰或其權限修好之前，每次產生精選都會"
        "再發生。"
    )
    assert mail_calls[0][2:] == (subject, text)


@respx.mock
async def test_a_rejected_key_the_provider_quotes_back_reaches_no_warning_and_no_summary(
    tmp_path: Path,
) -> None:
    from cyris.adapters.embedding import GEMINI_API_ROOT, GEMINI_MODEL, GeminiEmbedder

    key = "sentinel-gemini-key-9f3"
    route = respx.post(f"{GEMINI_API_ROOT}/{GEMINI_MODEL}:batchEmbedContents").mock(
        return_value=httpx.Response(
            401, json={"error": {"code": 401, "message": f"The key {key} is not valid"}}
        )
    )

    report, contents, recorded, discord_calls, mail_calls = await _similarity_failure_run(
        tmp_path, embedder=GeminiEmbedder(key)
    )

    assert route.call_count == 1
    assert report.status == "ok"
    assert len(contents) == 1
    [(_, _, text)] = discord_calls
    assert "HTTP 401 The key [redacted] is not valid" in text
    assert key not in text
    assert key not in mail_calls[0][3]
    [summary] = recorded
    assert (
        summary["vote_similarity_skipped"]
        == "embedding failed: 401 The key [redacted] is not valid"
    )
    assert key not in json.dumps(summary, default=str)


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Embedding API rate-limited after 5 retries"),
        httpx.HTTPStatusError(
            "Server error '503 Service Unavailable'",
            request=httpx.Request("POST", "https://embed.test"),
            response=httpx.Response(503),
        ),
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("connection refused"),
    ],
    ids=["rate-limited", "5xx", "timeout", "connection"],
)
async def test_a_transient_embedding_failure_is_recorded_and_warns_nobody(
    tmp_path: Path, failure: Exception
) -> None:
    report, contents, recorded, discord_calls, mail_calls = await _similarity_failure_run(
        tmp_path, failure
    )

    assert report.status == "ok"
    assert len(contents) == 1
    assert discord_calls == []
    assert mail_calls == []
    [summary] = recorded
    assert summary["vote_similarity_skipped"].startswith("embedding failed")


async def test_a_dry_run_with_a_rejected_key_sends_no_warning(tmp_path: Path) -> None:
    discord_calls, mail_calls, discord, mail = _recording_alert_fakes()
    deps, _, _ = _voting_deps(tmp_path, lambda *args: None)
    deps = _with_alert_channels(
        replace(deps, embedder=_FailingEmbedder(EmbeddingRejectedError(403, "Forbidden"))),
        discord,
        mail,
    )

    await run_digest(deps, RunOptions(dry_run=True))

    assert discord_calls == []
    assert mail_calls == []


@respx.mock
async def test_a_warning_that_cannot_be_composed_is_logged_and_the_run_stays_ok(
    tmp_path: Path, caplog, monkeypatch
) -> None:
    asked = _unreadable_catalog(monkeypatch)

    report, contents, _, _, _ = await _similarity_failure_run(
        tmp_path,
        EmbeddingRejectedError(401, "Unauthorized"),
        discord=send_discord_alert,
        mail=partial(send_alert_mail, account_id="acct", token="tok"),
    )

    assert report.status == "ok"
    assert len(contents) == 1
    assert asked == ["en", "en"]
    assert respx.calls.call_count == 0
    assert [m for m in _alert_errors(caplog) if "catalog unreadable" in m] == [
        "Failure alert: Discord skipped: catalog unreadable",
        "Failure alert: mail skipped: catalog unreadable",
    ]


async def test_a_warning_that_cannot_be_sent_is_logged_and_the_run_stays_ok(
    tmp_path: Path, caplog
) -> None:
    mail_calls: list = []

    async def discord(*_args):
        raise OSError("discord down")

    async def mail(*args):
        mail_calls.append(args)

    report, contents, _, _, _ = await _similarity_failure_run(
        tmp_path, EmbeddingRejectedError(401, "Unauthorized"), discord=discord, mail=mail
    )

    assert report.status == "ok"
    assert len(contents) == 1
    assert len(mail_calls) == 1
    assert "discord down" in caplog.text


async def test_every_run_summary_carries_its_start_time(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, FakeLLM(), FakeSource([]))
    deps, recorded = _recording(deps)
    before = datetime.now(UTC).replace(microsecond=0)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert before <= datetime.fromisoformat(summary["started_at"]) <= datetime.now(UTC)


# ---- the vote order: the reader's preference orders the cap, never a verdict ----------

_LEANS_DISLIKED = "https://example.com/leans-disliked"
_LEANS_LIKED = "https://example.com/leans-liked"
_CLEF_PICK = "https://example.com/clef-pick"
_OFF_TOPIC = "https://example.com/off-topic"


class _RankEmbedder(_TitleEmbedder):
    VECTORS = {
        "Liked before": [1.0, 0.0, 0.0],
        "Disliked before": [0.0, 1.0, 0.0],
        "Leans disliked": [0.6, 1.0, 0.6],
        "Leans liked": [1.0, 0.6, 0.6],
        "Clef pick": [0.5, 0.5, 1.0],
        "Off topic": [0.0, 0.0, 1.0],
    }


def _headline_article(article_id: int, title: str, url: str) -> Article:
    return _vote_article(article_id, title, url).model_copy(update={"source_lane": Lane.SKIM})


_KEPT = ("Leans disliked", "Leans liked", "Clef pick")


class _FakeClef:
    """Answers by article title; an Exception value is raised instead."""

    def __init__(self, answers: dict[str, float | Exception]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    async def __call__(self, state: dict, instructions: str) -> NoulAnswer:
        title = state["article"]["title"]
        self.calls.append(title)
        answer = self.answers[title]
        if isinstance(answer, Exception):
            raise answer
        return NoulAnswer(noul=answer, model="clef-flash", input_tokens=842)


_CLEF_ANSWERS = {"Leans disliked": 0.5, "Leans liked": 0.1, "Clef pick": 0.9}


# The issue's date is named, so the test knows the stand-in topic ids the run will mint.
_RANKED_RUN = RunOptions(date="2026-10-30")
_LIKED_TOPIC = topic_id("2026-10-30", "morning", "Leans liked")


def _ranking_deps(
    tmp_path: Path,
    *,
    rank: bool,
    similarity: bool = True,
    votes: bool = True,
    source: str = "cosine",
    ask_clef=None,
    kept: tuple[str, ...] = _KEPT,
    log_usage=None,
) -> tuple[Deps, list, list[dict]]:
    """Headlines the model keeps, disliked first."""
    candidates = [
        _headline_article(1, "Leans disliked", _LEANS_DISLIKED),
        _headline_article(2, "Leans liked", _LEANS_LIKED),
        _headline_article(3, "Off topic", _OFF_TOPIC),
        _headline_article(4, "Clef pick", _CLEF_PICK),
    ]
    pool = ("Leans disliked", "Leans liked", "Off topic", "Clef pick")
    selected = [
        {"id": pool.index(title), "title": title, "source": "NotifySource"} for title in kept
    ]
    llm = FakeLLM([json.dumps({"scores": []}), json.dumps({"selected": selected})])
    contents: list = []
    deps, _ = make_deps(tmp_path, llm, FakeSource(candidates), discord_contents=contents)
    deps.cfg.app.digest.rank_by_preference = rank
    deps.cfg.app.digest.preference_source = source
    deps.cfg.app.vote_similarity.enabled = similarity
    # No candidate reaches a cosine of 1.0, so nothing is suppressed and only the order moves.
    deps, recorded = _recording(
        replace(
            deps,
            embedder=_RankEmbedder(),
            embedding_model="test-embedding-model",
            record_similarity=None,
            ask_clef=ask_clef,
            log_usage=log_usage or deps.log_usage,
            topic_store=D1TopicStore(SqliteD1()),
        )
    )
    deps.store.save(candidates)
    if votes:
        deps.store.save(
            [
                _vote_article(20, "Liked before", _LIKED),
                _vote_article(21, "Disliked before", _DISLIKED),
            ]
        )
        deps.store.accept([_LIKED])
        deps.store.reject([_DISLIKED], "not_interested")
        deps.store.update_triage_timestamp([_LIKED, _DISLIKED], datetime.now(UTC))
        # An up vote on the topic "Leans liked" is in this issue, as a rerun would see it.
        vote = TopicVote(
            topic_id=_LIKED_TOPIC, direction=1, clicked_at=datetime.now(UTC) - timedelta(minutes=1)
        )
        deps.topic_store.record_topic_votes([vote])
    return deps, contents, recorded


def _headlines(content: DigestContent) -> list[str]:
    """The headlines in page order: the order the vote preference decides."""
    return [item.title for item in content.filtered_headlines]


async def test_the_headline_whose_topic_was_voted_up_leads_and_none_is_left_out(
    tmp_path: Path,
) -> None:
    on, on_contents, on_recorded = _ranking_deps(tmp_path / "on", rank=True)
    off, off_contents, off_recorded = _ranking_deps(tmp_path / "off", rank=False)

    await run_digest(on, _RANKED_RUN)
    await run_digest(off, _RANKED_RUN)

    assert _headlines(on_contents[0]) == ["Leans liked", "Leans disliked", "Clef pick"]
    assert _headlines(off_contents[0]) == list(_KEPT)
    [on_summary], [off_summary] = on_recorded, off_recorded
    assert "unplaced_news_cut" not in on_summary
    assert on_summary["preference_rank_applied"] is True
    assert on_summary["preference_rank_moved_units"] == 2
    assert on_summary["preference_rank_moved_features"] == 0
    assert "preference_rank_skipped" not in on_summary
    assert off_summary["preference_rank_applied"] is False
    assert off_summary["preference_rank_skipped"] == "switched off"
    assert "preference_rank_moved_units" not in off_summary


async def test_the_vote_order_changes_no_verdict_and_stamps_no_vote(tmp_path: Path) -> None:
    on, _, _ = _ranking_deps(tmp_path / "on", rank=True)
    off, _, _ = _ranking_deps(tmp_path / "off", rank=False)

    await run_digest(on, _RANKED_RUN)
    await run_digest(off, _RANKED_RUN)

    urls = [_LEANS_DISLIKED, _LEANS_LIKED, _OFF_TOPIC]
    on_rows = {a.url: a for a in on.store.get_by_urls(urls)}
    off_rows = {a.url: a for a in off.store.get_by_urls(urls)}
    rejected = {u for u, a in on_rows.items() if a.state == ArticleState.REJECTED}
    assert rejected == {u for u, a in off_rows.items() if a.state == ArticleState.REJECTED}
    assert rejected == {_OFF_TOPIC}
    assert [a.triaged_at for a in (*on_rows.values(), *off_rows.values())] == [None] * 6
    # The order moves a headline, never out of the issue: both are shown either way.
    for rows in (on_rows, off_rows):
        assert (rows[_LEANS_LIKED].state, rows[_LEANS_DISLIKED].state) == (
            ArticleState.ACCEPTED,
            ArticleState.ACCEPTED,
        )


async def test_the_topic_order_runs_with_vote_similarity_off(tmp_path: Path) -> None:
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, similarity=False)

    await run_digest(deps, _RANKED_RUN)

    assert _headlines(contents[0])[0] == "Leans liked"
    [summary] = recorded
    assert summary["preference_rank_applied"] is True


async def test_with_no_topic_vote_nothing_is_reordered(tmp_path: Path) -> None:
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, votes=False)

    await run_digest(deps, _RANKED_RUN)

    assert _headlines(contents[0]) == list(_KEPT)
    [summary] = recorded
    assert summary["preference_rank_applied"] is True
    assert summary["preference_rank_moved_units"] == 0


async def test_the_topic_order_names_its_source_in_the_summary(tmp_path: Path) -> None:
    clef = _FakeClef(_CLEF_ANSWERS)
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, ask_clef=clef)

    await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert _headlines(contents[0])[0] == "Leans liked"
    assert summary["preference_source"] == "topics"
    assert summary["preference_model"] is None
    assert "preference_clef_skipped" not in summary
    assert "clef" not in summary
    assert clef.calls == []


async def test_clef_orders_the_issue_and_reports_its_spend(tmp_path: Path) -> None:
    clef = _FakeClef(_CLEF_ANSWERS)
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, source="clef", ask_clef=clef)

    await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert _headlines(contents[0])[0] == "Clef pick"
    assert summary["preference_source"] == "clef"
    assert summary["preference_model"] == "clef-flash"
    assert summary["clef"] == {
        "calls": 3,
        "answered": 3,
        "input_tokens": 2526,
        "model": "clef-flash",
    }
    assert summary["preference_rank_moved_units"] == 3
    assert sorted(clef.calls) == sorted(_KEPT)


async def test_a_failed_clef_question_leaves_the_topic_order_and_a_reason(tmp_path: Path) -> None:
    clef = _FakeClef({**_CLEF_ANSWERS, "Leans liked": ClefError("x")})
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, source="clef", ask_clef=clef)

    report = await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert report.status == summary["status"] == "ok"
    assert _headlines(contents[0])[0] == "Leans liked"
    assert summary["preference_source"] == "topics"
    assert summary["preference_clef_skipped"] == "clef failed: ClefError: x"


async def test_clef_without_a_client_leaves_the_topic_order_and_a_reason(tmp_path: Path) -> None:
    deps, contents, recorded = _ranking_deps(tmp_path, rank=True, source="clef", ask_clef=None)

    await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert _headlines(contents[0])[0] == "Leans liked"
    assert summary["preference_clef_skipped"] == "no Workers AI token or account id"
    assert "clef" not in summary


async def test_ranking_off_ignores_the_clef_source(tmp_path: Path) -> None:
    clef = _FakeClef(_CLEF_ANSWERS)
    deps, contents, recorded = _ranking_deps(tmp_path, rank=False, source="clef", ask_clef=clef)

    await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert _headlines(contents[0])[0] == "Leans disliked"
    assert summary["preference_rank_applied"] is False
    assert summary["preference_rank_skipped"] == "switched off"
    assert "preference_source" not in summary
    assert "preference_clef_skipped" not in summary
    assert clef.calls == []


async def test_the_clef_order_changes_no_verdict_and_stamps_no_vote(tmp_path: Path) -> None:
    on, _, _ = _ranking_deps(
        tmp_path / "on", rank=True, source="clef", ask_clef=_FakeClef(_CLEF_ANSWERS)
    )
    off, _, _ = _ranking_deps(tmp_path / "off", rank=False)

    await run_digest(on, _RANKED_RUN)
    await run_digest(off, _RANKED_RUN)

    urls = [_LEANS_DISLIKED, _LEANS_LIKED, _CLEF_PICK, _OFF_TOPIC]
    on_rows = {a.url: a for a in on.store.get_by_urls(urls)}
    off_rows = {a.url: a for a in off.store.get_by_urls(urls)}
    rejected = {u for u, a in on_rows.items() if a.state == ArticleState.REJECTED}
    assert rejected == {u for u, a in off_rows.items() if a.state == ArticleState.REJECTED}
    assert rejected == {_OFF_TOPIC}
    assert [a.triaged_at for a in (*on_rows.values(), *off_rows.values())] == [None] * 8
    for url in (_CLEF_PICK, _LEANS_DISLIKED, _LEANS_LIKED):
        assert on_rows[url].state == off_rows[url].state == ArticleState.ACCEPTED


async def test_clef_spend_stays_out_of_the_llm_usage(tmp_path: Path) -> None:
    logged: dict[str, list] = {"clef": [], "cosine": []}
    clef_deps, _, clef_recorded = _ranking_deps(
        tmp_path / "clef",
        rank=True,
        source="clef",
        ask_clef=_FakeClef(_CLEF_ANSWERS),
        log_usage=lambda content: logged["clef"].append(content.usage.model_dump()),
    )
    cosine_deps, _, cosine_recorded = _ranking_deps(
        tmp_path / "cosine",
        rank=True,
        log_usage=lambda content: logged["cosine"].append(content.usage.model_dump()),
    )

    await run_digest(clef_deps, _RANKED_RUN)
    await run_digest(cosine_deps, _RANKED_RUN)

    [clef_summary], [cosine_summary] = clef_recorded, cosine_recorded
    assert clef_summary["llm"] == cosine_summary["llm"]
    assert logged["clef"] == logged["cosine"]
    assert len(logged["clef"]) == 1
    assert clef_summary["degraded"] == cosine_summary["degraded"]
    assert clef_summary["clef"]["input_tokens"] == 2526
    assert "clef" not in cosine_summary


_CLEF_RUN_URL = (
    "https://api.cloudflare.com/client/v4/accounts/acct-clef/ai/run/@cf/cloudflare/clef-flash"
)


@pytest.mark.parametrize("with_client", [True, False], ids=["refused", "no-client"])
async def test_a_refused_clef_call_leaks_no_token(tmp_path: Path, caplog, with_client) -> None:
    ask = (
        ClefClient(api_token="tok-secret-clef", account_id="acct-clef").ask if with_client else None
    )
    deps, _, recorded = _ranking_deps(
        tmp_path, rank=True, source="clef", ask_clef=ask, kept=("Leans liked",)
    )
    refusal = {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]}

    with caplog.at_level("DEBUG"):
        async with respx.mock:
            route = respx.post(_CLEF_RUN_URL).mock(return_value=httpx.Response(401, json=refusal))
            report = await run_digest(deps, _RANKED_RUN)

    [summary] = recorded
    assert report.status == "ok"
    if with_client:
        assert route.call_count == 1
        assert summary["preference_clef_skipped"].startswith(
            "clef failed: ClefError: Clef refused the request (HTTP 401)"
        )
        assert route.calls[0].request.headers["authorization"] == "Bearer tok-secret-clef"
    else:
        assert route.call_count == 0
        assert summary["preference_clef_skipped"] == "no Workers AI token or account id"
    assert "tok-secret-clef" not in json.dumps(summary)
    assert "tok-secret-clef" not in caplog.text


# ---- tracked topics: a section of hits, no LLM call, no title embedded twice ----------

_TOPIC_MODEL = "test-embedding-model"
_TOPIC_TEXT = "Companies putting AI to work"


class _RecordingEmbedder(_TitleEmbedder):
    """`_TitleEmbedder` that also knows the topic's sentence and keeps every payload."""

    VECTORS = {**_TitleEmbedder.VECTORS, _TOPIC_TEXT: [1.0, 0.25, 0.0]}

    def __init__(self) -> None:
        super().__init__()
        self.payloads: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.payloads.append(list(texts))
        return await super().embed(texts)

    def embedded(self) -> list[str]:
        return [text for payload in self.payloads for text in payload]


def _tracked(name: str = "AI at work", **overrides):
    from cyris.domain.models import TrackedTopic

    fields = {"description": _TOPIC_TEXT, "threshold": 0.9, "model": _TOPIC_MODEL}
    return TrackedTopic(name=name, **{**fields, **overrides})


def _tracking_deps(tmp_path: Path, topics: list, *, llm=None, embedder=None):
    contents: list = []
    deps, _ = make_deps(
        tmp_path,
        llm or _notify_llm(),
        FakeSource([_notify_article()]),
        discord_contents=contents,
    )
    deps.cfg.tracked_topics = topics
    deps, recorded = _recording(
        replace(deps, embedder=embedder or _RecordingEmbedder(), embedding_model=_TOPIC_MODEL)
    )
    return deps, contents, recorded


async def test_a_tracked_topic_lists_its_hit_in_the_issue(tmp_path: Path) -> None:
    deps, contents, recorded = _tracking_deps(tmp_path, [_tracked()])

    report = await run_digest(deps, RunOptions())

    [content], [summary] = contents, recorded
    [section] = content.tracked_topics
    assert section.heading == "AI at work"
    assert [item.urls for item in section.items] == [["https://example.com/notify"]]
    assert summary["tracking"] == {"hits": {"AI at work": 1}, "skipped": {}}
    assert summary["embedding"] == {"embedded": 0}
    page = report.html_path.read_text()
    assert ">Tracking<" in page and ">AI at work<" in page


async def test_tracking_makes_no_llm_call(tmp_path: Path) -> None:
    with_topic, without_topic = _notify_llm(), _notify_llm()
    tracked, _, _ = _tracking_deps(tmp_path / "a", [_tracked()], llm=with_topic)
    bare, _, _ = _tracking_deps(tmp_path / "b", [], llm=without_topic)

    await run_digest(tracked, RunOptions())
    await run_digest(bare, RunOptions())

    assert len(with_topic.calls) == len(without_topic.calls) > 0


async def test_a_topic_set_for_another_model_is_named_and_never_embedded(tmp_path: Path) -> None:
    embedder = _RecordingEmbedder()
    deps, contents, recorded = _tracking_deps(
        tmp_path, [_tracked(model="another-model", threshold=0.1)], embedder=embedder
    )

    await run_digest(deps, RunOptions())

    [content], [summary] = contents, recorded
    assert content.tracked_topics == []
    assert summary["tracking"]["hits"] == {}
    assert "another-model" in summary["tracking"]["skipped"]["AI at work"]
    assert embedder.payloads == []


async def test_no_topic_embeds_nothing_and_leaves_the_page_as_it_was(tmp_path: Path) -> None:
    embedder = _RecordingEmbedder()
    tracked, tracked_contents, recorded = _tracking_deps(tmp_path / "a", [], embedder=embedder)
    bare, bare_contents, _ = _tracking_deps(tmp_path / "b", [])
    bare = replace(bare, embedder=None)

    tracked_report = await run_digest(tracked, RunOptions())
    bare_report = await run_digest(bare, RunOptions())

    [summary] = recorded
    assert embedder.payloads == []
    assert "tracking" not in summary and "embedding" not in summary
    assert tracked_report.html_path.read_bytes() == bare_report.html_path.read_bytes()
    # Each run stamps its own start, and two runs can straddle a second.
    assert tracked_contents[0].model_dump(exclude={"started_at"}) == bare_contents[0].model_dump(
        exclude={"started_at"}
    )


async def test_titles_vote_similarity_embedded_are_not_embedded_again(tmp_path: Path) -> None:
    embedder = _RecordingEmbedder()
    deps, contents, recorded = _voting_deps(tmp_path, None)
    deps.cfg.tracked_topics = [_tracked()]
    deps = replace(deps, embedder=embedder, embedding_model=_TOPIC_MODEL)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert summary["vote_similarity_judged"] == 2
    embedded = embedder.embedded()
    for title in ("Notify Path", "Disliked again", _TOPIC_TEXT):
        assert embedded.count(title) == 1, title
    assert [s.heading for s in contents[0].tracked_topics] == ["AI at work"]


async def test_a_failed_tracking_embedding_leaves_the_digest(tmp_path: Path) -> None:
    class Broken(_RecordingEmbedder):
        async def embed(self, texts):
            raise RuntimeError("embedding API down")

    deps, contents, recorded = _tracking_deps(tmp_path, [_tracked()], embedder=Broken())

    report = await run_digest(deps, RunOptions())

    [summary] = recorded
    assert report.status == "ok"
    assert contents[0].tracked_topics == []
    assert summary["tracking"]["skipped"] == {"AI at work": "embedding failed: embedding API down"}


async def test_a_string_token_count_from_clef_never_fails_the_run(tmp_path: Path) -> None:
    deps, contents, recorded = _ranking_deps(
        tmp_path,
        rank=True,
        source="clef",
        ask_clef=ClefClient(api_token="tok", account_id="acct-clef").ask,
    )
    body = {
        "success": True,
        "result": {
            "model": "clef-flash",
            "answers": {"q": {"type": "noul", "noul": 0.5}},
            "usage": {"input_tokens": "842"},
        },
    }

    async with respx.mock:
        route = respx.post(_CLEF_RUN_URL).mock(return_value=httpx.Response(200, json=body))
        report = await run_digest(deps, RunOptions())

    [summary] = recorded
    assert report.status == "ok"
    assert summary["status"] == "ok"
    assert route.call_count == 3
    assert summary["preference_source"] == "clef"
    assert summary["clef"]["input_tokens"] is None
    assert len(contents) == 1


async def test_vote_similarity_judges_a_model_nobody_calibrated(tmp_path: Path) -> None:
    deps, _, recorded = _voting_deps(tmp_path, None)
    deps.cfg.app.vote_similarity.provider = "workers_ai"
    deps.cfg.app.vote_similarity.model = "some-other-model"

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert "vote_similarity_judged" in summary
    assert "vote_similarity_skipped" not in summary


def test_deps_carries_no_cutoff_field() -> None:
    from dataclasses import fields

    assert "embedding_threshold" not in {f.name for f in fields(Deps)}


def _teaser_deps(tmp_path: Path, articles: list[Article], llm: FakeLLM | None = None):
    """Deps whose `lengthen_articles` prefixes each article it is handed, and records them."""
    handed: list[tuple[list[str], int]] = []

    async def lengthen(articles, *, summarize_snippet_length):
        handed.append(([a.url for a in articles], summarize_snippet_length))
        return [a.model_copy(update={"content": f"PAGE BODY {a.content}"}) for a in articles]

    deps, _ = make_deps(tmp_path, llm or FakeLLM(), FakeSource(articles))
    recorded: list[dict] = []
    deps = replace(deps, lengthen_articles=lengthen, record_run=recorded.append)
    return deps, handed, recorded


async def test_a_teaser_is_summarized_from_its_page_but_scored_and_stored_as_its_feed(
    tmp_path: Path,
) -> None:
    article = Article(
        id=1,
        title="Enterprise AI Adoption",
        url="https://example.com/ai",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    llm = FakeLLM(
        [
            json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]}),
            json.dumps({"sections": []}),
        ]
    )
    deps, handed, _ = _teaser_deps(tmp_path, [article], llm)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert handed == [(["https://example.com/ai"], deps.cfg.app.digest.summarize_snippet_length)]
    scoring, summarize = llm.calls[0]["prompt"], llm.calls[-1]["prompt"]
    assert "Enterprises accelerate" in scoring and "PAGE BODY" not in scoring
    assert "PAGE BODY Enterprises accelerate" in summarize
    [stored] = deps.store.get_by_urls(["https://example.com/ai"])
    assert stored.content == "Enterprises accelerate AI adoption."


async def test_only_the_articles_left_after_the_cap_and_the_holds_are_lengthened(
    tmp_path: Path,
) -> None:
    articles = [
        _published("newest", "S", 1),
        _published("held", "S", 2),
        _published("capped", "S", 30),
    ]
    deps, handed, _ = _teaser_deps(tmp_path, articles)
    deps.cfg.app.digest.max_articles_per_digest = 2
    deps.cfg.app.vote_similarity.enabled = True

    class Holds:
        def active(self, at):
            return {"https://example.com/held": object()}

    deps = replace(deps, suppressions=Holds())

    await run_digest(deps, RunOptions())

    assert [urls for urls, _ in handed] == [["https://example.com/newest"]]


async def test_a_failed_lengthening_keeps_the_feed_text_and_the_run(tmp_path: Path) -> None:
    async def broken(articles, *, summarize_snippet_length):
        raise RuntimeError("pages down")

    article = _published("only", "S", 1).model_copy(update={"source_lane": Lane.READ})
    llm = FakeLLM(json.dumps({"sections": []}))
    deps, _, recorded = _teaser_deps(tmp_path, [article], llm)
    deps = replace(deps, lengthen_articles=broken)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    [summary] = recorded
    assert summary["article_pages_error"] == "pages down"
    assert "only body" in llm.calls[-1]["prompt"]


def _call_kind(system: str | None) -> str:
    """Which step made a call, by its system prompt's opening line."""
    opening = (system or "").split("\n", 1)[0]
    for kind, base in (
        ("scoring", SCORING_SYSTEM),
        ("filter", FILTER_SYSTEM),
        ("sand_line", SAND_LINE_SYSTEM),
        ("summarize_or_explain", SUMMARIZE_SYSTEM),
    ):
        if opening == base.split("\n", 1)[0]:
            return kind
    raise AssertionError(f"no step opens its system prompt so: {opening!r}")


class _AnsweringLLM:
    """An LLMClient that answers each call from its prompt alone, whatever order the calls come
    in, and records every call. What it writes carries a hash of each article's text in the
    prompt, so a different text reaches the digest as a different summary."""

    model = "test-model"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def complete(self, prompt, *, system=None, **_kwargs) -> LLMResponse:
        self.calls.append({"prompt": prompt, "system": system})
        # A turn of the loop, as a real call takes, so what runs beside it gets to run.
        await asyncio.sleep(0)
        return LLMResponse(
            text=json.dumps(self._answer(prompt, _call_kind(system))),
            input_tokens=500,
            output_tokens=100,
        )

    @staticmethod
    def _answer(prompt: str, kind: str) -> dict:
        listing = prompt.split("Articles:", 1)[-1]
        entries = re.findall(r"^\[(\d+)\] (.*)$", listing, re.MULTILINE)

        def said(i: str) -> str:
            block = listing.split(f"\n[{i}] ", 1)[1].split("\n[", 1)[0]
            return hashlib.sha1(block.encode()).hexdigest()[:8]

        if kind == "scoring":
            return {
                "scores": [
                    {"id": int(i), "score": 40 + int(i) * 7 % 60, "language": "en"}
                    for i, _ in entries
                ]
            }
        if kind == "filter":
            selected = []
            for i, rest in entries:
                title = rest.split(") ", 1)[1]
                selected.append(
                    {
                        "id": i,
                        "title": f"Headline {title}",
                        "source": "S",
                        "summary": f"saw {said(i)}",
                        "topic_name": title.split()[0],
                    }
                )
            return {"selected": selected}
        if kind == "sand_line":
            return {"lines": {i: f"line {said(i)}" for i, _ in entries}}
        # Summarize and explain: an article titled `quiet` gets no summary, so its excerpt.
        return {
            "sections": [
                {
                    "heading": "Heading",
                    "summary": "Section",
                    "article_ids": [i for i, _ in entries],
                    "summaries": {
                        i: f"sum {said(i)}" for i, rest in entries if "quiet" not in rest
                    },
                }
            ]
        }


class _StubPages:
    """An `ArticlePages` over the articles it was given, each handed out a loop turn late."""

    error = None
    gave_up = 0
    seconds = None

    def __init__(self, read: dict[str, Article]) -> None:
        self._read = read

    async def __call__(self, articles: list[Article]) -> list[Article]:
        await asyncio.sleep(0)
        return [self._read.get(a.url, a) for a in articles]


def _page_stubs(bodies: dict[str, str]):
    """A `lengthen_articles` and a `read_pages` giving the same articles the same pages, and
    the URLs `read_pages` was handed, in order."""

    def read(article: Article) -> Article:
        body = bodies.get(article.url)
        return article.model_copy(update={"content": body}) if body else article

    async def lengthen(articles, *, summarize_snippet_length):
        return [read(a) for a in articles]

    handed: list[list[str]] = []

    @asynccontextmanager
    async def read_pages(articles, *, summarize_snippet_length):
        handed.append([a.url for a in articles])
        yield _StubPages({a.url: read(a) for a in articles})

    return lengthen, read_pages, handed


def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """One start for every run of a same-digest test, as `test_suppression_clock_run.py` fixes
    it: the issue's start is on its page and in its message, so two runs a second apart differ.

    An hour ahead of the real clock: the store stamps what a run saves with the real one, and
    the run's window ends at its start, exclusive.
    """
    when = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when if tz is None else when.astimezone(tz)

    for module in (run_digest_module, timezone_module):
        monkeypatch.setattr(module, "datetime", Fixed)
    return when


def _issue_articles(now: datetime) -> list[Article]:
    """More than one filter batch of skim articles in pairs of one story, and read and follow
    articles of two tags and two sources, a page for about half of them. The lanes are
    fetched mixed, so the store's order is not the filter's."""

    def article(name: str, lane: Lane, minutes: int, **extra) -> Article:
        return Article(
            id=name,
            title=name,
            url=f"https://example.com/{name.replace(' ', '-')}",
            content=f"Teaser of {name}.",
            published_at=now - timedelta(minutes=minutes),
            source_name=extra.pop("source_name", "Wire"),
            source_lane=lane,
            **extra,
        )

    skim = [article(f"Story{i // 2} report {i}", Lane.SKIM, i) for i in range(24)]
    read = [
        article("Essay one", Lane.READ, 30, source_tags=["tech"]),
        article("Essay quiet", Lane.READ, 31, source_tags=["tech"]),
        article("Essay three", Lane.READ, 32, source_tags=["policy"]),
    ]
    follow = [
        article("Fan one", Lane.FOLLOW, 40, source_name="Blog"),
        article("Fan two", Lane.FOLLOW, 41, source_name="Letter"),
    ]
    return [*skim[:5], *follow[:1], *read[:2], *skim[5:], *read[2:], *follow[1:]]


def _issue_bodies(articles: list[Article]) -> dict[str, str]:
    return {
        a.url: f"The page of {a.title} goes on at length. " * 20
        for i, a in enumerate(articles)
        if i % 2 == 0
    }


async def _issue_run(tmp_path: Path, llm, articles: list[Article], **pages) -> list[DigestContent]:
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))
    deps.cfg.app.digest.summarize_follow = True
    contents: list[DigestContent] = []
    report = await run_digest(replace(deps, log_usage=contents.append, **pages), RunOptions())
    assert report.status == "ok"
    return contents


@pytest.mark.parametrize("with_model", [True, False], ids=["model", "no-model"])
async def test_pages_read_beside_the_filter_make_the_digest_read_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_model: bool
) -> None:
    articles = _issue_articles(_fixed_clock(monkeypatch))
    bodies = _issue_bodies(articles)
    lengthen, read_pages, handed = _page_stubs(bodies)
    lengthened_too: list = []

    async def unused_lengthen(articles, **kwargs):
        lengthened_too.append(articles)
        return await lengthen(articles, **kwargs)

    before_llm = _AnsweringLLM() if with_model else None
    beside_llm = _AnsweringLLM() if with_model else None
    [before] = await _issue_run(
        tmp_path / "before", before_llm, articles, lengthen_articles=lengthen
    )
    [beside] = await _issue_run(
        tmp_path / "beside",
        beside_llm,
        articles,
        lengthen_articles=unused_lengthen,
        read_pages=read_pages,
    )

    assert beside == before
    assert lengthened_too == []
    [urls] = handed
    lane_of = {a.url: a.source_lane for a in articles}
    order = [Lane.SKIM, Lane.READ, Lane.FOLLOW]
    assert [order.index(lane_of[u]) for u in urls] == sorted(order.index(lane_of[u]) for u in urls)
    assert set(urls) == set(lane_of)
    if with_model:
        prompts = Counter((_call_kind(c["system"]), c["prompt"]) for c in before_llm.calls)
        assert Counter((_call_kind(c["system"]), c["prompt"]) for c in beside_llm.calls) == prompts
        # Two filter batches; summarize per tag and explain per source; one sand line call.
        assert Counter(kind for kind, _ in prompts.elements()) == {
            "scoring": 2,
            "filter": 2,
            "summarize_or_explain": 4,
            "sand_line": 1,
        }
        page_text = "goes on at length"
        for kind in ("filter", "summarize_or_explain", "sand_line"):
            assert any(page_text in p for k, p in prompts if k == kind), kind
        assert all(page_text not in p for k, p in prompts if k == "scoring")
        members = [m.summary for s in beside.news_clusters for m in s.members]
        assert any(page_text in m for m in members)


async def test_the_page_reader_makes_the_digest_lengthen_articles_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    articles = _issue_articles(_fixed_clock(monkeypatch))
    sources = {
        name: SourceConfig(name=name, url=f"https://feeds.test/{name}.xml")
        for name in {a.source_name for a in articles}
    }
    with_page = {a.url for i, a in enumerate(articles) if i % 2 == 0}

    async def answer(request):
        await asyncio.sleep(0.01)
        url = str(request.url)
        if url not in with_page:
            return httpx.Response(404)
        text = " ".join(f"Paragraph {i} of {url} goes on at length here." for i in range(30))
        return httpx.Response(
            200,
            text=f"<html><body><article><p>{text}</p></article></body></html>",
            headers={"Content-Type": "text/html"},
        )

    before_llm, beside_llm = _AnsweringLLM(), _AnsweringLLM()
    async with respx.mock:
        route = respx.get(url__startswith="https://example.com/").mock(side_effect=answer)
        [before] = await _issue_run(
            tmp_path / "before",
            before_llm,
            articles,
            lengthen_articles=partial(article_page.lengthen_articles, sources=sources),
        )
        [beside] = await _issue_run(
            tmp_path / "beside",
            beside_llm,
            articles,
            read_pages=partial(article_page.read_pages, sources=sources),
        )

    # Every article is a teaser, asked once by each path.
    assert route.call_count == 2 * len(articles)
    assert beside == before
    prompts = Counter((_call_kind(c["system"]), c["prompt"]) for c in before_llm.calls)
    assert Counter((_call_kind(c["system"]), c["prompt"]) for c in beside_llm.calls) == prompts
    for kind in ("filter", "summarize_or_explain", "sand_line"):
        assert any("goes on at length" in p for k, p in prompts if k == kind), kind


class _ReadingClef(_FakeClef):
    """Records the text each question gave Clef, by article title."""

    def __init__(self, answers: dict[str, float | Exception]) -> None:
        super().__init__(answers)
        self.contents: dict[str, str] = {}

    async def __call__(self, state: dict, instructions: str) -> NoulAnswer:
        self.contents[state["article"]["title"]] = state["article"]["content"]
        return await super().__call__(state, instructions)


async def test_pages_read_beside_the_filter_give_clef_what_it_read_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixed_clock(monkeypatch)
    bodies = {
        url: f"The page of {url} goes on at length. " * 20
        for url in (_LEANS_DISLIKED, _LEANS_LIKED, _OFF_TOPIC, _CLEF_PICK)
    }
    lengthen, read_pages, handed = _page_stubs(bodies)
    runs = []
    for name, pages in (("before", {"lengthen_articles": lengthen}), ("beside", {})):
        clef = _ReadingClef(_CLEF_ANSWERS)
        issues: list[DigestContent] = []
        deps, messages, _ = _ranking_deps(
            tmp_path / name, rank=True, source="clef", ask_clef=clef, log_usage=issues.append
        )
        deps = replace(deps, **pages, read_pages=read_pages if name == "beside" else None)
        await run_digest(deps, _RANKED_RUN)
        runs.append((clef.contents, issues, messages))

    (before_asked, before_issue, before_message), (beside_asked, beside_issue, beside_message) = (
        runs
    )
    assert len(handed) == 1
    assert beside_asked == before_asked
    assert set(before_asked) == set(_KEPT)
    assert all("goes on at length" in text for text in before_asked.values())
    assert beside_issue == before_issue
    assert beside_message == before_message


async def test_pages_read_beside_the_filter_leave_scoring_and_the_store_on_feed_text(
    tmp_path: Path,
) -> None:
    article = Article(
        id=1,
        title="Enterprise AI Adoption",
        url="https://example.com/ai",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )
    _, read_pages, handed = _page_stubs({article.url: "PAGE BODY Enterprises accelerate"})
    llm = _AnsweringLLM()
    deps, _ = make_deps(tmp_path, llm, FakeSource([article]))
    contents: list[DigestContent] = []
    deps = replace(deps, read_pages=read_pages, log_usage=contents.append)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert handed == [[article.url]]
    [scoring] = [c["prompt"] for c in llm.calls if _call_kind(c["system"]) == "scoring"]
    assert "Enterprises accelerate" in scoring and "PAGE BODY" not in scoring
    assert any("PAGE BODY" in c["prompt"] for c in llm.calls if c["prompt"] != scoring)
    [stored] = deps.store.get_by_urls([article.url])
    assert stored.content == "Enterprises accelerate AI adoption."


async def test_pages_that_fail_to_start_keep_the_feed_text_and_the_run(tmp_path: Path) -> None:
    @asynccontextmanager
    async def broken(articles, *, summarize_snippet_length):
        raise RuntimeError("pages down")
        yield

    article = _published("only", "S", 1).model_copy(update={"source_lane": Lane.READ})
    llm = FakeLLM(json.dumps({"sections": []}))
    deps, _, recorded = _teaser_deps(tmp_path, [article], llm)
    deps = replace(deps, read_pages=broken)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    [summary] = recorded
    assert summary["article_pages_error"] == "pages down"
    # Not `lengthen_articles` either: the run goes on with the text it holds.
    assert "only body" in llm.calls[-1]["prompt"] and "PAGE BODY" not in llm.calls[-1]["prompt"]


_TEASER_FEED = SourceConfig(name="Teasers", url="https://pjwu.test/rss.xml")
_LONG_PAGE = " ".join(f"Paragraph {i} of the page goes on at length here." for i in range(30))


def _teaser_page(text: str = _LONG_PAGE) -> httpx.Response:
    return httpx.Response(
        200,
        text=f"<html><body><article><p>{text}</p></article></body></html>",
        headers={"Content-Type": "text/html"},
    )


def _teasers(lane: Lane, *names: str) -> list[Article]:
    return [
        Article(
            id=name,
            title=f"Story {name}",
            url=f"https://pjwu.test/{name}",
            content=f"Teaser of {name}.",
            published_at=datetime.now(UTC) - timedelta(minutes=i + 1),
            source_name=_TEASER_FEED.name,
            source_lane=lane,
            source_tags=["tech"],
        )
        for i, name in enumerate(names)
    ]


async def test_a_page_arriving_after_the_wait_limit_is_feed_text_for_every_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pages would answer at 3s, long after the 1s limit, and the filter answers at 5s.
    monkeypatch.setattr(article_page, "PAGE_WAIT_SECONDS", 1)
    articles = [*_teasers(Lane.SKIM, "late", "late-twin"), *_teasers(Lane.READ, "essay")]

    class SlowFilterLLM(_AnsweringLLM):
        """Answers the filter after the pages arrive, so what reads after it reads later."""

        async def complete(self, prompt, *, system=None, **kwargs) -> LLMResponse:
            if _call_kind(system) == "filter":
                await asyncio.sleep(5)
            return await super().complete(prompt, system=system, **kwargs)

    llm = SlowFilterLLM()
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))
    contents: list[DigestContent] = []
    recorded: list[dict] = []
    deps = replace(
        deps,
        read_pages=partial(article_page.read_pages, sources={_TEASER_FEED.name: _TEASER_FEED}),
        log_usage=contents.append,
        record_run=recorded.append,
    )

    async def late(request):
        await asyncio.sleep(3)
        return _teaser_page()

    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=late)
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    # Giving up stopped the reading, so no page ever came back.
    assert route.call_count == 0
    assert all("Paragraph" not in c["prompt"] for c in llm.calls)
    [content] = contents
    members = [m.summary for s in content.news_clusters for m in s.members]
    assert members and all("Teaser of" in m for m in members)
    assert "article_pages_error" not in recorded[0]
    assert recorded[0]["article_pages_gave_up"] == 3


async def test_a_crashed_page_reader_keeps_the_feed_text_and_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client():
        raise RuntimeError("no client")

    monkeypatch.setattr(article_page, "_page_client", no_client)
    articles = _teasers(Lane.READ, "essay")
    llm = _AnsweringLLM()
    deps, _ = make_deps(tmp_path, llm, FakeSource(articles))
    recorded: list[dict] = []
    deps = replace(
        deps,
        read_pages=partial(article_page.read_pages, sources={_TEASER_FEED.name: _TEASER_FEED}),
        record_run=recorded.append,
    )

    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(return_value=_teaser_page())
        report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert route.call_count == 0
    [summary] = recorded
    assert summary["article_pages_error"] == "no client"
    assert any(
        "Teaser of essay" in c["prompt"]
        for c in llm.calls
        if _call_kind(c["system"]) == "summarize_or_explain"
    )
