"""Tests for DigestPipeline."""

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from fakes import TEST_SETTINGS, FakeLLM, pipeline_settings

from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.domain.layers import layer_by_lane
from cyris.domain.models import Article, DigestItem, DigestSection, Lane, TopicRecord
from cyris.domain.selection import digest_urls
from cyris.service_layer.digest_pipeline import DigestPipeline

pytestmark = pytest.mark.integration


def _expected_story_id(date: str, period: str, urls: list[str]) -> str:
    """Computed independently of the implementation: the id formula is a contract."""
    return f"{date}-{period}-" + hashlib.sha1("\n".join(sorted(urls)).encode()).hexdigest()[:8]


def _kept(**topics: list[int]) -> str:
    """A filter reply keeping the articles at these positions, each new topic by its name."""
    return json.dumps(
        {
            "selected": [
                {"id": i, "title": f"Kept {i}", "source": "Wire", "topic_name": name}
                for name, positions in topics.items()
                for i in positions
            ]
        }
    )


class TestDigestPipeline:
    @pytest.fixture
    def pipeline(self):
        return DigestPipeline(FakeLLM(), **pipeline_settings())

    async def test_process_mixed_articles(
        self,
        pipeline,
        sample_filter_articles,
        sample_summarize_articles,
        sample_sources,
    ):
        mock_filter_result = [
            DigestItem(
                title="Apple Vision Pro 第二代",
                summary="價格降至 $2499",
                sources=["TechCrunch"],
                urls=["https://techcrunch.com/2026/03/16/apple-vision-pro-2"],
            )
        ]
        mock_summarize_result = [
            DigestSection(
                heading="AI 趨勢",
                items=[
                    DigestItem(
                        title="AI regulation",
                        summary="歐盟 AI 法案推進",
                        sources=["Stratechery"],
                        urls=["https://stratechery.com/2026/03/16/weekly-trends"],
                    )
                ],
            )
        ]

        all_articles = sample_filter_articles + sample_summarize_articles

        with (
            patch(
                "cyris.service_layer.digest_pipeline.filter_articles",
                new_callable=AsyncMock,
                return_value=mock_filter_result,
            ),
            patch(
                "cyris.service_layer.digest_pipeline.summarize_articles",
                new_callable=AsyncMock,
                return_value=mock_summarize_result,
            ),
        ):
            result = await pipeline.process(
                all_articles,
                sample_sources,
                period="morning",
                timezone=TEST_SETTINGS["general.timezone"],
            )

        assert result.content.period == "morning"
        assert result.content.articles_received == 3
        assert result.content.sources_processed == 3
        assert result.content.articles_included == 2  # 1 filtered + 1 summarized
        assert len(result.content.filtered_headlines) == 1
        assert result.content.thematic_summaries == []
        assert [len(s.items) for s in result.content.featured_articles] == [1]
        # Check URL classification
        assert "https://techcrunch.com/2026/03/16/apple-vision-pro-2" in result.accepted_urls
        assert "https://stratechery.com/2026/03/16/weekly-trends" in result.accepted_urls
        assert "https://reuters.com/2026/03/16/tsmc-arizona" in result.rejected_urls

    @pytest.mark.parametrize("fan_articles", [0, 1], ids=["no-articles", "one-article"])
    async def test_the_content_records_the_language_it_was_written_in(
        self, sample_sources, fan_articles
    ):
        pipeline = DigestPipeline(FakeLLM(), **pipeline_settings(output_language="ja"))
        articles = [
            Article(
                id=90,
                title="Weekly",
                url="https://group.example/12",
                content="Notes.",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Fan source",
                source_lane=Lane.FOLLOW,
            )
        ][:fan_articles]

        result = await pipeline.process(
            articles, sample_sources, period="morning", timezone=TEST_SETTINGS["general.timezone"]
        )

        assert result.content.output_language == "ja"

    async def test_follow_lane_passthrough(self, pipeline, sample_sources):
        """Follow-lane articles get no summary, group by source, and are never discarded."""
        fan_articles = [
            Article(
                id=90,
                title="社團週報 #12",
                url="https://group.example/12",
                content="<p>本週活動整理與公告內容……</p>",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="某社團電子報",
                source_lane=Lane.FOLLOW,
            ),
            Article(
                id=91,
                title="社團週報 #13",
                url="https://group.example/13",
                content="下週活動預告",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="某社團電子報",
                source_lane=Lane.FOLLOW,
            ),
        ]

        # No filter/summarize mocks needed: a reply that places nothing still keeps them.
        result = await pipeline.process(
            fan_articles,
            sample_sources,
            period="morning",
            timezone=TEST_SETTINGS["general.timezone"],
        )

        assert len(result.content.fan_sections) == 1  # grouped by the single source
        section = result.content.fan_sections[0]
        assert section.heading == "某社團電子報"
        assert len(section.items) == 2
        assert section.items[0].summary == "本週活動整理與公告內容……"  # HTML-stripped excerpt
        # Both fan URLs accepted, none rejected
        assert set(result.accepted_urls) == {"https://group.example/12", "https://group.example/13"}
        assert result.rejected_urls == []
        assert result.content.articles_included == 2

    async def test_a_story_shows_its_feeds_picture_unless_its_source_shares_it(
        self, pipeline, sample_sources
    ):
        def article(n: int, image_url: str | None) -> Article:
            return Article(
                id=n,
                title=f"Post {n}",
                url=f"https://group.example/{n}",
                content="body",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Club",
                source_lane=Lane.FOLLOW,
                image_url=image_url,
            )

        result = await pipeline.process(
            [
                article(1, "https://group.example/own.jpg"),
                article(2, "https://group.example/logo.png"),
                article(3, "https://group.example/logo.png"),
                article(4, None),
            ],
            sample_sources,
            period="morning",
            timezone=TEST_SETTINGS["general.timezone"],
        )

        images = {
            item.urls[0]: item.image_url
            for section in result.content.fan_sections
            for item in section.items
        }
        assert images == {
            "https://group.example/1": "https://group.example/own.jpg",
            "https://group.example/2": None,
            "https://group.example/3": None,
            "https://group.example/4": None,
        }

    async def test_a_topic_member_shows_its_feeds_picture_unless_its_source_shares_it(
        self, sample_sources
    ):
        def article(n: int, image_url: str | None) -> Article:
            return Article(
                id=n,
                title=f"News {n}",
                url=f"https://news.example/{n}",
                content="News content",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
                source_tags=["news"],
                image_url=image_url,
            )

        pipeline = DigestPipeline(
            FakeLLM(_kept(A=[0, 1, 2], B=[3, 4])),
            **pipeline_settings(),
        )

        result = await pipeline.process(
            [
                article(1, None),
                article(2, "https://news.example/logo.png"),
                article(3, "https://news.example/own.jpg"),
                # In another topic, and still enough to make the logo the site's default.
                article(4, "https://news.example/logo.png"),
                article(5, None),
            ],
            sample_sources,
            period="morning",
            timezone=TEST_SETTINGS["general.timezone"],
        )

        images = {
            member.urls[0]: member.image_url
            for section in result.content.news_clusters
            for member in section.members
        }
        assert images == {
            "https://news.example/1": None,
            "https://news.example/2": None,
            "https://news.example/3": "https://news.example/own.jpg",
            "https://news.example/4": None,
            "https://news.example/5": None,
        }

    async def test_story_records_name_each_sand_block_with_its_full_membership(
        self, sample_sources
    ):
        """Story records carry each sand block's full URL list; a row of one is no story."""
        news = [
            Article(
                id=i,
                title=f"News {i}",
                url=f"https://news.example/{i}",
                content="News content",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
                source_tags=["news"],
            )
            for i in (1, 2, 3)
        ]
        pipeline = DigestPipeline(
            FakeLLM(_kept(A=[0, 1], B=[2])),
            **pipeline_settings(),
        )

        result = await pipeline.process(
            news, sample_sources, period="morning", timezone=TEST_SETTINGS["general.timezone"]
        )

        assert len(result.content.news_clusters) == 1
        # The record names the story with its full membership, under a content-derived
        # id a re-run of the same window would reproduce.
        date = result.content.date
        assert [r.id for r in result.story_records] == [
            _expected_story_id(
                date, "morning", ["https://news.example/1", "https://news.example/2"]
            ),
        ]
        assert result.story_records[0].urls == ["https://news.example/1", "https://news.example/2"]

    async def test_the_issue_counts_every_article_the_page_shows_a_topic_of_two_as_two(
        self, sample_sources, tmp_path
    ):
        news = [
            Article(
                id=i,
                title=f"News {i}",
                url=f"https://news.example/{i}",
                content="News content",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
                source_tags=["news"],
            )
            for i in (1, 2, 3)
        ]
        pipeline = DigestPipeline(
            FakeLLM(_kept(A=[0, 1], B=[2])),
            **pipeline_settings(),
        )

        result = await pipeline.process(
            news, sample_sources, period="morning", timezone=TEST_SETTINGS["general.timezone"]
        )

        html = HtmlDigestWriter(tmp_path).render(result.content)
        on_page = {
            url for group in re.findall(r"data-urls='([^']*)'", html) for url in json.loads(group)
        }
        assert len(result.content.news_clusters[0].items[0].urls) == 2
        assert result.content.articles_included == len(on_page) == 3
        assert on_page == digest_urls(result.content)

    async def test_rendered_story_id_matches_persisted_record(self, sample_sources, tmp_path):
        """Seam: the id the digest renders is the id the story store persists."""
        news = [
            Article(
                id=i,
                title=f"News {i}",
                url=f"https://news.example/{i}",
                content="News content",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
                source_tags=["news"],
            )
            for i in (1, 2, 3)
        ]
        pipeline = DigestPipeline(
            FakeLLM(_kept(A=[0, 1], B=[2])),
            **pipeline_settings(),
        )

        result = await pipeline.process(
            news, sample_sources, period="morning", timezone=TEST_SETTINGS["general.timezone"]
        )

        # (a) Sections and records carry the same ids, one-to-one, in order.
        assert result.story_records
        assert [s.story_id for s in result.content.news_clusters] == [
            r.id for r in result.story_records
        ]

        # (b) The rendered page exposes each of those ids as data-story-id, verbatim.
        writer = HtmlDigestWriter(tmp_path)
        html = writer.render(result.content)
        for record in result.story_records:
            assert f'data-story-id="{record.id}"' in html

    async def test_process_no_articles(self, pipeline, sample_sources):
        result = await pipeline.process(
            [], sample_sources, period="evening", timezone=TEST_SETTINGS["general.timezone"]
        )

        assert result.content.articles_received == 0
        assert result.content.articles_included == 0
        assert result.content.filtered_headlines == []
        assert result.content.thematic_summaries == []
        assert result.accepted_urls == []
        assert result.rejected_urls == []

    async def test_a_run_with_no_articles_processed_no_source(self, pipeline, sample_sources):
        result = await pipeline.process(
            [], sample_sources, period="evening", timezone=TEST_SETTINGS["general.timezone"]
        )

        assert result.content.sources_processed == 0


def _article(article_id: int, lane: Lane, source_name: str) -> Article:
    return Article(
        id=article_id,
        title=f"Article {article_id}",
        url=f"https://example.com/{article_id}",
        content="Body.",
        published_at=datetime(2026, 4, 10, tzinfo=UTC),
        source_name=source_name,
        source_lane=lane,
    )


def _item(article: Article) -> DigestItem:
    return DigestItem(
        title=article.title,
        summary="Summary.",
        sources=[article.source_name],
        urls=[article.url],
    )


class TestVerdictsFollowTheDigest:
    """Accepted means shown in this issue; what the issue left out stays pending."""

    async def _process(self, articles, sample_sources, *, headlines, sections):
        pipeline = DigestPipeline(FakeLLM(), **pipeline_settings())
        with (
            patch(
                "cyris.service_layer.digest_pipeline.filter_articles",
                new_callable=AsyncMock,
                return_value=headlines,
            ),
            patch(
                "cyris.service_layer.digest_pipeline.summarize_articles",
                new_callable=AsyncMock,
                return_value=sections,
            ),
        ):
            return await pipeline.process(
                articles, sample_sources, timezone=TEST_SETTINGS["general.timezone"]
            )

    async def test_every_headline_the_filter_kept_is_accepted_and_its_verdict_stands(
        self, sample_sources
    ):
        kept, also_kept, discarded = (_article(i, Lane.SKIM, "TechCrunch") for i in (1, 2, 3))

        result = await self._process(
            [kept, also_kept, discarded],
            sample_sources,
            headlines=[_item(kept), _item(also_kept)],
            sections=[],
        )

        assert sorted(result.accepted_urls) == sorted([kept.url, also_kept.url])
        assert result.rejected_urls == [discarded.url]

    async def test_no_output_cap_leaves_a_summarized_or_filtered_article_out(
        self, sample_sources, tmp_path
    ):
        read = [_article(i, Lane.READ, "Stratechery") for i in range(1, 31)]
        skim = [_article(i, Lane.SKIM, "TechCrunch") for i in range(31, 71)]

        result = await self._process(
            [*read, *skim],
            sample_sources,
            headlines=[_item(a) for a in skim],
            sections=[DigestSection(heading="Theme", items=[_item(a) for a in read])],
        )

        assert sorted(result.accepted_urls) == sorted(a.url for a in [*read, *skim])
        assert result.content.articles_included == 70
        assert len(result.content.featured_articles) == 30
        assert result.rejected_urls == []
        # The page votes on every URL the issue kept, each once.
        html = HtmlDigestWriter(tmp_path).render(result.content)
        voted = [
            url for group in re.findall(r"data-urls='([^']*)'", html) for url in json.loads(group)
        ]
        assert sorted(voted) == sorted(digest_urls(result.content))
        assert len(voted) == 70

    async def test_a_summarize_article_no_section_names_is_neither_accepted_nor_rejected(
        self, sample_sources
    ):
        named, left_out = (_article(i, Lane.READ, "Stratechery") for i in (1, 2))

        result = await self._process(
            [named, left_out],
            sample_sources,
            headlines=[],
            sections=[DigestSection(heading="Theme", items=[_item(named)])],
        )

        assert result.accepted_urls == [named.url]
        assert result.rejected_urls == []


class TestEveryReadArticleIsSummarized:
    async def test_a_low_scored_read_article_gets_the_models_summary(self, sample_sources):
        article = _article(1, Lane.READ, "Stratechery")
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Heading",
                            "summaries": {"0": "What the model wrote."},
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )
        pipeline = DigestPipeline(llm, **pipeline_settings())

        result = await pipeline.process(
            [article],
            sample_sources,
            timezone=TEST_SETTINGS["general.timezone"],
            article_scores={article.url: 1.0},
        )

        items = [item for s in result.content.featured_articles for item in s.items]
        items += [item for s in result.content.thematic_summaries for item in s.items]
        assert [(i.urls, i.summary, i.passed_through) for i in items] == [
            ([article.url], "What the model wrote.", False)
        ]
        assert result.content.attention_sections == []


class _ReplyByTag(FakeLLM):
    """Answers each summarize call by the tag its prompt names."""

    def __init__(self, replies: dict[str, str]) -> None:
        super().__init__()
        self._by_tag = replies

    async def complete(self, prompt, **kwargs):
        for tag, reply in self._by_tag.items():
            if f"'{tag}'" in prompt or f'"{tag}"' in prompt or tag in prompt:
                self._responses = [reply]
                break
        return await super().complete(prompt, **kwargs)


class TestAMalformedSummaryReplyDoesNotEndTheDigest:
    async def test_one_tag_with_a_bad_reply_falls_back_and_the_other_is_summarized(
        self, sample_sources
    ):
        good, bad = _article(1, Lane.READ, "Stratechery"), _article(2, Lane.READ, "Stratechery")
        good.source_tags, bad.source_tags = ["goodtag"], ["badtag"]
        llm = _ReplyByTag(
            {
                "goodtag": json.dumps(
                    {
                        "sections": [
                            {
                                "heading": "Fine",
                                "summaries": {"0": "Model words."},
                                "article_ids": [0],
                            }
                        ]
                    }
                ),
                "badtag": json.dumps({"sections": None}),
            }
        )
        pipeline = DigestPipeline(llm, **pipeline_settings())

        result = await pipeline.process(
            [good, bad],
            sample_sources,
            timezone=TEST_SETTINGS["general.timezone"],
            article_scores={good.url: 1.0, bad.url: 1.0},
        )

        items = [item for s in result.content.featured_articles for item in s.items]
        items += [item for s in result.content.thematic_summaries for item in s.items]
        by_url = {i.urls[0]: i for i in items}
        assert by_url[good.url].summary == "Model words."
        assert by_url[good.url].passed_through is False
        assert by_url[bad.url].passed_through is True
        assert result.content.usage.fell_back_to_excerpts is True


def _scored_topic() -> tuple[list[Article], dict[str, float], FakeLLM]:
    """Three read-lane articles on one tag, and a model that writes both summary kinds."""
    articles = [
        Article(
            id=n,
            title=f"Essay {n}",
            url=f"https://essays.example/{n}",
            content=f"Essay {n} body.",
            published_at=datetime(2026, 4, 10, tzinfo=UTC),
            source_name="Stratechery",
            source_lane=Lane.READ,
            source_tags=["tech"],
        )
        for n in range(3)
    ]
    scores = {"https://essays.example/0": 90, "https://essays.example/1": 80}
    scores["https://essays.example/2"] = 60
    llm = FakeLLM(
        json.dumps(
            {
                "sections": [
                    {
                        "heading": "Topic heading",
                        "summary": "The group summary.",
                        "summaries": {str(n): f"Essay {n} on its own." for n in range(3)},
                        "article_ids": [0, 1, 2],
                    }
                ]
            }
        )
    )
    return articles, scores, llm


async def _page(sample_sources, tmp_path, **settings) -> str:
    articles, scores, llm = _scored_topic()
    pipeline = DigestPipeline(llm, **pipeline_settings(**settings))
    result = await pipeline.process(
        articles,
        sample_sources,
        timezone=TEST_SETTINGS["general.timezone"],
        article_scores=scores,
    )
    html = HtmlDigestWriter(tmp_path).render(result.content)
    return html[html.index("<main>") : html.index("</main>")]


class TestTheLayeringSettingsReachThePage:
    @pytest.mark.parametrize("featured_threshold", [70, 85], ids=["grouped", "single"])
    async def test_every_essay_is_its_own_card_whether_or_not_the_top_story_groups(
        self, sample_sources, tmp_path, featured_threshold
    ):
        page = await _page(sample_sources, tmp_path, featured_threshold=featured_threshold)

        assert "The group summary." not in page
        assert "Topic heading" not in page
        assert page.count('class="featured-item"') == 3
        for n in range(3):
            assert f"Essay {n} on its own." in page


def _scored_item(article: Article, score: float, title: str | None = None) -> DigestItem:
    return _item(article).model_copy(update={"title": title or article.title, "score": score})


class TestKeptItemsReachThePreference:
    """The vote order scores what this issue kept, in the articles' fetched text."""

    @staticmethod
    def _kept_issue():
        h1, h2, h3 = (_article(i, Lane.SKIM, "TechCrunch") for i in (1, 2, 3))
        s1, s2 = (_article(i, Lane.READ, "Stratechery") for i in (4, 5))
        h1.title, h2.title = "Original one", "Original two"
        translated = [_item(h1).model_copy(update={"title": "譯一"})]
        translated.append(_item(h2).model_copy(update={"title": "譯二"}))
        sections = [
            DigestSection(heading="Theme", items=[_scored_item(s1, 90), _scored_item(s2, 80)])
        ]
        return [h1, h2, h3, s1, s2], translated, sections

    async def _process(self, articles, sample_sources, *, headlines, sections, preference):
        pipeline = DigestPipeline(
            FakeLLM(),
            **pipeline_settings(featured_threshold=100),
        )
        with (
            patch(
                "cyris.service_layer.digest_pipeline.filter_articles",
                new_callable=AsyncMock,
                return_value=headlines,
            ),
            patch(
                "cyris.service_layer.digest_pipeline.summarize_articles",
                new_callable=AsyncMock,
                return_value=sections,
            ),
        ):
            return await pipeline.process(
                articles,
                sample_sources,
                timezone=TEST_SETTINGS["general.timezone"],
                article_scores={a.url: 1.0 for a in articles},
                preference=preference,
            )

    async def test_the_preference_sees_the_kept_headlines_and_features_in_original_text(
        self, sample_sources
    ):
        articles, headlines, sections = self._kept_issue()
        asked: list[list[Article]] = []
        issues: list[list[TopicRecord]] = []

        async def preference(kept, topics):
            asked.append(kept)
            issues.append(topics)
            return None

        await self._process(
            articles, sample_sources, headlines=headlines, sections=sections, preference=preference
        )

        [kept] = asked
        assert [a.url for a in kept] == [articles[0].url, articles[1].url, articles[4].url]
        # Each kept article reaches the preference inside the issue's topic.
        assert {a.url for a in kept} <= {u for t in issues[0] for u in t.urls}
        assert [a.title for a in kept] == ["Original one", "Original two", articles[4].title]

    async def test_every_member_of_a_topic_reaches_the_preference(self, sample_sources):
        wires = [
            Article(
                id=9 + n,
                title=f"Wire story {n}",
                url=f"https://news.example/{9 + n}",
                content="News content",
                published_at=datetime(2026, 4, 10, tzinfo=UTC),
                source_name="Wire",
                source_lane=Lane.SKIM,
                source_tags=["news"],
            )
            for n in range(2)
        ]
        asked: list[list[Article]] = []

        async def preference(kept, _topics):
            asked.append(kept)
            return None

        pipeline = DigestPipeline(FakeLLM(_kept(News=[0, 1])), **pipeline_settings())
        await pipeline.process(
            wires,
            sample_sources,
            timezone=TEST_SETTINGS["general.timezone"],
            preference=preference,
        )

        [kept] = asked
        assert [a.url for a in kept] == [w.url for w in wires]

    async def test_without_a_preference_nothing_is_asked_and_nothing_moves(self, sample_sources):
        articles, headlines, sections = self._kept_issue()

        result = await self._process(
            articles, sample_sources, headlines=headlines, sections=sections, preference=None
        )

        assert result.preference_moves is None


class TestThePreferenceOrdersTheNews:
    """The news clusters and headlines follow the vote preference, as the Features do."""

    async def _headlines(self, sample_sources, scores):
        h1, h2 = (_article(i, Lane.SKIM, "TechCrunch") for i in (1, 2))

        async def preference(_kept, _topics):
            return scores

        pipeline = DigestPipeline(FakeLLM(), **pipeline_settings())
        with patch(
            "cyris.service_layer.digest_pipeline.filter_articles",
            new_callable=AsyncMock,
            return_value=[_item(h1), _item(h2)],
        ):
            result = await pipeline.process(
                [h1, h2],
                sample_sources,
                timezone=TEST_SETTINGS["general.timezone"],
                preference=preference,
            )
        return h1, h2, result

    async def test_the_headlines_follow_the_scores_and_the_moves_count_them(self, sample_sources):
        h1, h2 = (f"https://example.com/{i}" for i in (1, 2))
        _, _, scored = await self._headlines(sample_sources, {h1: 0.1, h2: 0.9})

        assert [i.title for i in scored.content.filtered_headlines] == ["Article 2", "Article 1"]
        assert scored.preference_moves == {"features": 0, "news": 2}

    async def test_no_scores_move_nothing_and_report_none(self, sample_sources):
        _, _, result = await self._headlines(sample_sources, None)

        assert [i.title for i in result.content.filtered_headlines] == ["Article 1", "Article 2"]
        assert result.preference_moves is None

    async def test_an_empty_mapping_still_reports(self, sample_sources):
        _, _, result = await self._headlines(sample_sources, {})

        assert result.preference_moves == {"features": 0, "news": 0}

    async def test_a_cluster_follows_its_best_members_score(self, sample_sources):
        wires = [
            _article(i, Lane.SKIM, "Wire").model_copy(update={"source_tags": ["news"]})
            for i in (1, 2, 3, 4)
        ]

        async def preference(_kept, _topics):
            return {"https://example.com/1": -0.2, "https://example.com/4": 0.6}

        pipeline = DigestPipeline(FakeLLM(_kept(quiet=[0, 1], voted=[2, 3])), **pipeline_settings())
        result = await pipeline.process(
            wires,
            sample_sources,
            timezone=TEST_SETTINGS["general.timezone"],
            preference=preference,
        )

        assert [s.heading for s in result.content.news_clusters] == ["voted", "quiet"]


class TestSummarizeFollow:
    """With the setting on, follow articles get the read lane's explanation; off, an excerpt."""

    @staticmethod
    def _follow():
        a, b = (_article(i, Lane.FOLLOW, "A group") for i in (21, 22))
        c = _article(23, Lane.FOLLOW, "A newsletter")
        return [a, b, c]

    @staticmethod
    def _llm():
        return FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Ignored heading",
                            "summary": "Ignored group line.",
                            "summaries": {"0": "Explains the first.", "1": "Explains the second."},
                            "article_ids": [0, 1],
                        }
                    ]
                }
            )
        )

    async def test_off_asks_the_model_for_their_topics_and_no_explanation(self, sample_sources):
        llm = self._llm()
        pipeline = DigestPipeline(llm, **pipeline_settings(summarize_follow=False))

        result = await pipeline.process(
            self._follow(), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        (filter_call,) = llm.calls
        assert '"selected"' in filter_call["system"]
        items = [i for s in result.content.fan_sections for i in s.items]
        assert [i.summary for i in items] == ["Body."] * 3
        assert all(i.passed_through for i in items)

    async def test_on_explains_each_source_and_keeps_the_sections_by_source(self, sample_sources):
        llm = self._llm()
        pipeline = DigestPipeline(llm, **pipeline_settings(summarize_follow=True))

        result = await pipeline.process(
            self._follow(), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        filter_call, *explain_calls = llm.calls
        assert '"selected"' in filter_call["system"]
        assert [c["prompt"].splitlines()[0] for c in explain_calls] == [
            "Topic group: A group",
            "Topic group: A newsletter",
        ]
        assert all("never analyse" in c["system"] for c in explain_calls)
        sections = result.content.fan_sections
        assert [s.heading for s in sections] == ["A group", "A newsletter"]
        group, newsletter = sections
        assert [(i.summary, i.passed_through) for i in group.items] == [
            ("Explains the first.", False),
            ("Explains the second.", False),
        ]
        # The newsletter's call explained ids 0 and 1, of which it has only 0.
        assert [(i.summary, i.passed_through) for i in newsletter.items] == [
            ("Explains the first.", False)
        ]

    async def test_on_keeps_the_excerpt_where_the_model_wrote_nothing(self, sample_sources):
        llm = FakeLLM(error=RuntimeError("down"))
        pipeline = DigestPipeline(llm, **pipeline_settings(summarize_follow=True))

        result = await pipeline.process(
            self._follow(), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        items = [i for s in result.content.fan_sections for i in s.items]
        assert [(i.summary, i.passed_through) for i in items] == [("Body.", True)] * 3
        assert result.content.usage.fell_back_to_excerpts

    @pytest.mark.parametrize(
        "reply",
        ['{"sections": null}', '{"sections": [null]}', '{"sections": [{"summaries": null}]}', "[]"],
    )
    async def test_on_survives_a_malformed_reply_with_excerpts(self, sample_sources, reply):
        pipeline = DigestPipeline(FakeLLM(reply), **pipeline_settings(summarize_follow=True))

        result = await pipeline.process(
            self._follow(), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        items = [i for s in result.content.fan_sections for i in s.items]
        assert [(i.summary, i.passed_through) for i in items] == [("Body.", True)] * 3
        assert result.content.usage.fell_back_to_excerpts

    async def test_on_keeps_the_excerpt_of_an_article_the_model_skipped(self, sample_sources):
        pipeline = DigestPipeline(self._llm(), **pipeline_settings(summarize_follow=True))
        group = [_article(i, Lane.FOLLOW, "A group") for i in (31, 32, 33)]

        result = await pipeline.process(
            group, sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        items = result.content.fan_sections[0].items
        assert [(i.summary, i.passed_through) for i in items] == [
            ("Explains the first.", False),
            ("Explains the second.", False),
            ("Body.", True),
        ]
        assert result.content.usage.fell_back_to_excerpts


class TestSandLine:
    """One more call per issue writes each sand topic's line; an issue with no sand makes none."""

    @staticmethod
    def _wires(n: int) -> list[Article]:
        return [_article(i, Lane.SKIM, "Wire") for i in range(1, n + 1)]

    async def test_an_issue_with_sand_makes_exactly_one_more_call(self, sample_sources):
        lines = json.dumps({"lines": {"0": "Two reports of the outage.", "1": "The strike."}})
        llm = FakeLLM([_kept(outage=[0, 1], strike=[2, 3], lone=[4]), lines])
        pipeline = DigestPipeline(llm, **pipeline_settings())

        result = await pipeline.process(
            self._wires(5), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        filter_call, line_call = llm.calls
        assert '"selected"' in filter_call["system"]
        assert '"lines"' in line_call["system"]
        assert [s.heading for s in layer_by_lane(result.content).sand] == ["outage", "strike"]
        assert [(s.line, s.line_untranslated) for s in layer_by_lane(result.content).sand] == [
            ("Two reports of the outage.", False),
            ("The strike.", False),
        ]
        assert result.sand_lines is not None
        assert (result.sand_lines["topics"], result.sand_lines["written"]) == (2, 2)
        assert result.content.usage.api_calls == 2

    async def test_an_issue_with_no_sand_makes_no_more_calls(self, sample_sources):
        llm = FakeLLM(_kept(a=[0], b=[1], c=[2]))
        pipeline = DigestPipeline(llm, **pipeline_settings())

        result = await pipeline.process(
            self._wires(3), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        (filter_call,) = llm.calls
        assert '"selected"' in filter_call["system"]
        assert result.content.news_clusters == []
        assert result.sand_lines is None
        assert result.content.usage.api_calls == 1

    async def test_a_failed_line_call_keeps_the_stand_in_and_the_run(self, sample_sources):
        llm = FakeLLM([_kept(outage=[0, 1]), "no json here"])
        pipeline = DigestPipeline(llm, **pipeline_settings())

        result = await pipeline.process(
            self._wires(2), sample_sources, timezone=TEST_SETTINGS["general.timezone"]
        )

        (sand,) = layer_by_lane(result.content).sand
        assert (sand.line, sand.line_untranslated) == ("Body.", True)
        assert result.sand_lines is not None and result.sand_lines["written"] == 0
        assert "error" in result.sand_lines
        assert not result.content.usage.fell_back_to_excerpts


class _SkimHeldPages:
    """Pages that hold every skim article's back until `release` is set."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def __call__(self, articles: list[Article]) -> list[Article]:
        if any(a.source_lane == Lane.SKIM for a in articles):
            await self.release.wait()
        return [a.model_copy(update={"content": f"PAGE {a.content}"}) for a in articles]


async def test_summarize_waits_on_the_read_lanes_pages_alone(
    sample_filter_articles, sample_summarize_articles, sample_sources
):
    llm = FakeLLM(json.dumps({"sections": []}))
    pipeline = DigestPipeline(llm, **pipeline_settings())
    pages = _SkimHeldPages()

    processing = asyncio.create_task(
        pipeline.process(
            [*sample_filter_articles, *sample_summarize_articles],
            sample_sources,
            timezone=TEST_SETTINGS["general.timezone"],
            pages=pages,
        )
    )
    for _ in range(100):
        await asyncio.sleep(0)
    sent_while_held = [call["prompt"] for call in llm.calls]
    pages.release.set()
    await processing

    [summarize] = sent_while_held
    assert "PAGE " in summarize
    assert "Topic group:" in summarize
