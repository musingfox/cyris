"""Tests for data models."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from cyris.domain.models import (
    NO_LLM_MODEL,
    Article,
    DigestContent,
    DigestItem,
    Lane,
    SourceConfig,
    StoredArticle,
    UsageStats,
    is_degraded_run,
)

pytestmark = pytest.mark.unit


class TestArticle:
    def test_valid_article(self):
        article = Article(
            id=1,
            title="Test Article",
            url="https://example.com/article",
            content="Article content here",
            published_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
            source_name="TechCrunch",
            source_lane=Lane.SKIM,
        )
        assert article.id == 1
        assert article.source_lane == Lane.SKIM
        assert article.source_tags == []
        assert article.author is None

    def test_article_with_all_fields(self):
        article = Article(
            id=2,
            title="Full Article",
            url="https://example.com/full",
            content="Full content",
            author="Jane Doe",
            published_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
            source_name="Stratechery",
            source_lane=Lane.READ,
            source_tags=["tech", "strategy"],
        )
        assert article.author == "Jane Doe"
        assert article.source_tags == ["tech", "strategy"]

    def test_article_missing_required_field(self):
        with pytest.raises(ValidationError):
            Article(
                id=1,
                title="Missing URL",
                content="Content",
                published_at=datetime.now(tz=UTC),
                source_name="Test",
                source_lane=Lane.SKIM,
            )


class TestStoredArticle:
    def test_article_roundtrip_preserves_ref_urls(self):
        article = Article(
            id=1,
            title="Newsletter",
            url="newsletter:abc",
            content="Content",
            published_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
            source_name="Newsletter",
            source_lane=Lane.READ,
            ref_urls=["https://example.com/a"],
        )

        stored = StoredArticle.from_article(article, first_seen_at=datetime.now(UTC))

        assert stored.to_article().ref_urls == ["https://example.com/a"]

    def test_old_stored_article_defaults_ref_urls_to_empty_list(self):
        article = Article(
            id=1,
            title="Newsletter",
            url="newsletter:abc",
            content="Content",
            published_at=datetime(2026, 3, 16, 10, 0, tzinfo=UTC),
            source_name="Newsletter",
            source_lane=Lane.READ,
        )
        old_data = StoredArticle.from_article(article, first_seen_at=datetime.now(UTC)).model_dump()
        old_data.pop("ref_urls", None)

        restored = StoredArticle.model_validate(old_data)

        assert restored.ref_urls == []
        assert restored.to_article().ref_urls == []


class TestSourceConfig:
    def test_defaults(self):
        source = SourceConfig(name="Test Source")
        assert source.lane == Lane.SKIM
        assert source.type == "rss"
        assert source.language == "auto"
        assert source.tags == []

    def test_summarize_source(self):
        source = SourceConfig(
            name="Stratechery",
            url="https://stratechery.com/feed/",
            lane=Lane.READ,
        )
        assert source.lane == Lane.READ
        assert source.url == "https://stratechery.com/feed/"

    def test_a_type_no_fetcher_reads_is_refused(self):
        with pytest.raises(ValidationError, match="'rss' or 'newsletter'"):
            SourceConfig(name="Web", type="web", url="https://n.test/feed")


class TestUsageStats:
    @pytest.mark.parametrize(
        ("usage", "chooses_no_llm", "expected"),
        [
            (UsageStats(model="m", api_calls=1, fell_back_to_excerpts=True), False, True),
            (UsageStats(model="m", input_tokens=900, fell_back_to_excerpts=True), False, True),
            (UsageStats(model="m", input_tokens=15000, api_calls=4), False, False),
            (UsageStats(model="m"), False, False),
            (UsageStats(model=NO_LLM_MODEL, fell_back_to_excerpts=True), False, True),
            (UsageStats(model=NO_LLM_MODEL, fell_back_to_excerpts=True), True, False),
        ],
        ids=[
            "quota",
            "one-step-failed",
            "healthy",
            "nothing-to-do",
            "missing-key",
            "provider-none",
        ],
    )
    def test_degraded_run_wanted_an_llm_and_fell_back_to_excerpts(
        self, usage, chooses_no_llm, expected
    ):
        assert is_degraded_run(usage, chooses_no_llm=chooses_no_llm) is expected

    def test_a_run_paused_by_the_allowance_is_not_degraded(self):
        usage = UsageStats(fell_back_to_excerpts=True)

        assert is_degraded_run(usage, chooses_no_llm=False, ai_paused=True) is False
        assert is_degraded_run(usage, chooses_no_llm=False, ai_paused=False) is True

    def test_a_fallback_survives_a_merge(self):
        usage = UsageStats(model="m")
        usage.merge(UsageStats(model="m", fell_back_to_excerpts=True))
        usage.merge(UsageStats(model="m"))

        assert usage.fell_back_to_excerpts

    def test_no_llm_model_constant_replaces_pipeline_sentinels(self):
        assert NO_LLM_MODEL == "none"
        service_layer = Path(__file__).parents[1] / "src/cyris/service_layer"
        for name in ("digest_pipeline.py", "run_digest.py"):
            assert '"none"' not in (service_layer / name).read_text()


class TestDigestContent:
    def test_minimal_digest(self):
        digest = DigestContent(
            date="2026-03-17",
            period="morning",
            sources_processed=10,
            articles_received=50,
            articles_included=5,
        )
        assert digest.thematic_summaries == []
        assert digest.attention_sections == []
        assert digest.filtered_headlines == []

    def test_full_digest(self, sample_digest_content):
        assert sample_digest_content.articles_included == 3
        assert len(sample_digest_content.thematic_summaries) == 1
        assert len(sample_digest_content.filtered_headlines) == 2

    def test_attention_sections_default(self):
        digest = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=5,
            articles_received=20,
            articles_included=10,
        )
        assert digest.attention_sections == []

    def test_attention_sections_explicit(self):
        from cyris.domain.models import DigestItem, DigestSection

        sections = [
            DigestSection(
                heading="tech",
                items=[
                    DigestItem(
                        title="Article 1",
                        summary="",
                        sources=["TechNews"],
                        urls=["https://example.com/1"],
                    )
                ],
            )
        ]
        digest = DigestContent(
            date="2026-04-10",
            period="evening",
            sources_processed=3,
            articles_received=15,
            articles_included=5,
            attention_sections=sections,
        )
        assert len(digest.attention_sections) == 1
        assert digest.attention_sections[0].heading == "tech"


class TestDigestItemLink:
    def test_prefers_ref_url(self):
        item = DigestItem(
            title="t",
            summary="s",
            sources=["曼報"],
            urls=["newsletter:abc"],
            ref_urls=["https://example.com/a"],
        )
        assert item.link == "https://example.com/a"

    def test_falls_back_to_store_url(self):
        item = DigestItem(title="t", summary="s", sources=["x"], urls=["https://example.com/b"])
        assert item.link == "https://example.com/b"

    def test_synthetic_store_url_is_not_a_link(self):
        item = DigestItem(title="t", summary="s", sources=["曼報"], urls=["newsletter:abc"])
        assert item.link is None


def test_a_digest_stored_with_the_area_skeleton_still_loads() -> None:
    """Issues saved while areas existed keep `area_order`, `news_paragraphs` and item areas."""
    item = {"title": "t", "summary": "s", "sources": ["x"], "urls": ["https://x.test/1"]}
    stored = {
        "date": "2026-10-27",
        "period": "morning",
        "sources_processed": 1,
        "articles_received": 1,
        "articles_included": 1,
        "filtered_headlines": [{**item, "area": "World"}],
        "news_paragraphs": [{"text": "A paragraph.", "units": [item]}],
        "area_order": ["World"],
    }

    content = DigestContent.model_validate(stored)

    assert [i.title for i in content.filtered_headlines] == ["t"]
    dumped = content.model_dump()
    assert not {"area_order", "news_paragraphs"} & set(dumped)
    assert "area" not in dumped["filtered_headlines"][0]


def test_a_source_stored_with_an_area_id_still_loads() -> None:
    source = SourceConfig.model_validate({"name": "S", "url": "https://s.test/feed", "area_id": 3})

    assert "area_id" not in source.model_dump()
