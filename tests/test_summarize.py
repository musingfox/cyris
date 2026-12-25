"""Tests for read-lane processor."""

import json
from datetime import UTC, datetime

import pytest
from fakes import FakeLLM

from cyris.domain.models import Article, Lane, UsageStats
from cyris.service_layer.degrade import excerpt, excerpt_sections_from_articles
from cyris.service_layer.summarize import (
    Explanation,
    _group_by_tags,
    build_follow_sections,
    explain_follow_articles,
    summarize_articles,
)

pytestmark = pytest.mark.unit


class TestGroupByTags:
    def test_groups_by_first_tag(self, sample_filter_articles, sample_summarize_articles):
        all_articles = sample_filter_articles + sample_summarize_articles
        groups = _group_by_tags(all_articles)

        assert "tech" in groups
        assert "international" in groups
        assert len(groups["tech"]) == 2  # TechCrunch + Stratechery
        assert len(groups["international"]) == 1

    def test_no_tags_goes_to_general(self):
        from datetime import datetime

        from cyris.domain.models import Article

        article = Article(
            id=1,
            title="No tags",
            url="https://example.com",
            content="Content",
            published_at=datetime(2026, 3, 16, tzinfo=UTC),
            source_name="Unknown",
            source_lane=Lane.READ,
            source_tags=[],
        )
        groups = _group_by_tags([article])
        assert "general" in groups


class TestSummarizeArticles:
    @pytest.mark.parametrize(
        ("llm", "fell_back"),
        [
            (None, True),
            (FakeLLM(error=RuntimeError("quota")), True),
            (FakeLLM(json.dumps({"sections": []})), False),
        ],
        ids=["no-client", "call-failed", "answered"],
    )
    async def test_only_a_fallback_marks_the_usage(self, sample_summarize_articles, llm, fell_back):
        usage = UsageStats(model="m")

        await summarize_articles(
            sample_summarize_articles,
            llm,
            usage=usage,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert usage.fell_back_to_excerpts is fell_back

    async def test_summarize_returns_sections(self, sample_summarize_articles):
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "AI 監管趨勢",
                            "summary": "歐盟 AI 法案持續推進",
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )

        sections = await summarize_articles(
            sample_summarize_articles,
            llm,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert len(sections) == 1
        assert sections[0].heading == "AI 監管趨勢"
        assert len(sections[0].items) == 1

    async def test_a_group_carries_its_one_summary_on_the_section(self, sample_summarize_articles):
        second = sample_summarize_articles[0].model_copy(
            update={"id": 104, "url": "https://stratechery.com/2026/03/17/other"}
        )
        llm = FakeLLM(
            json.dumps(
                {"sections": [{"heading": "H", "summary": "One summary", "article_ids": [0, 1]}]}
            )
        )

        sections = await summarize_articles(
            [*sample_summarize_articles, second],
            llm,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert sections[0].summary == "One summary"
        assert len(sections[0].items) == 2

    async def test_each_article_takes_its_own_summary_beside_the_groups(
        self, sample_summarize_articles
    ):
        second = sample_summarize_articles[0].model_copy(
            update={"id": 104, "url": "https://stratechery.com/2026/03/17/other"}
        )
        usage = UsageStats(model="m")
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "H",
                            "summary": "Group summary",
                            "summaries": {"0": "First on its own", "1": "Second on its own"},
                            "article_ids": [0, 1],
                        }
                    ]
                }
            )
        )

        sections = await summarize_articles(
            [*sample_summarize_articles, second],
            llm,
            usage=usage,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert sections[0].summary == "Group summary"
        assert [item.summary for item in sections[0].items] == [
            "First on its own",
            "Second on its own",
        ]
        assert [item.passed_through for item in sections[0].items] == [False, False]
        assert usage.fell_back_to_excerpts is False
        assert '"summaries"' in llm.calls[0]["system"]

    @pytest.mark.parametrize(
        "summaries",
        [{}, {"0": ""}, {"0": 7}, "not an object"],
        ids=["absent", "blank", "not-text", "malformed"],
    )
    async def test_a_missing_article_summary_falls_back_to_its_excerpt(
        self, sample_summarize_articles, summaries
    ):
        article = sample_summarize_articles[0]
        usage = UsageStats(model="m")
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "H",
                            "summary": "Group summary",
                            "summaries": summaries,
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )

        sections = await summarize_articles(
            [article],
            llm,
            usage=usage,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert sections[0].items[0].summary == excerpt(article.content)
        assert sections[0].items[0].passed_through is True
        assert sections[0].summary == "Group summary"
        assert usage.fell_back_to_excerpts is True

    async def test_a_group_without_a_summary_has_none_to_render_once(
        self, sample_summarize_articles
    ):
        llm = FakeLLM(json.dumps({"sections": [{"heading": "H", "article_ids": [0]}]}))

        sections = await summarize_articles(
            sample_summarize_articles,
            llm,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert sections[0].summary is None

    async def test_summarize_metadata_comes_from_local_article(self):
        """Source/url come from the store article, never the LLM echo, and so does the
        title when the reply gives none — URL-string ids (newsletters) must not lose their
        links."""
        from datetime import datetime

        from cyris.domain.models import Article

        article = Article(
            id="https://blog.example.com/p/a-long-slug",
            title="Original Title",
            url="https://blog.example.com/p/a-long-slug",
            content="Content",
            published_at=datetime(2026, 8, 14, tzinfo=UTC),
            source_name="Example Newsletter",
            source_lane=Lane.READ,
            source_tags=["tech"],
        )
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Heading",
                            "summary": "Summary",
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )

        item = (
            await summarize_articles(
                [article],
                llm,
                article_scores={article.url: 88.0},
                snippet_length=1000,
                output_language="zh-Hant",
                style_prompt="",
            )
        )[0].items[0]

        assert item.title == "Original Title"
        assert item.sources == ["Example Newsletter"]
        assert item.urls == [article.url]
        assert item.score == 88.0

    async def test_summarize_skips_unknown_ids(self):
        """Out-of-range or non-numeric ids are dropped instead of producing linkless items."""
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Heading",
                            "summary": "Summary",
                            "article_ids": [5, "not-an-id"],
                        }
                    ]
                }
            )
        )
        from datetime import datetime

        from cyris.domain.models import Article

        article = Article(
            id=1,
            title="Article",
            url="https://example.com/1",
            content="Content",
            published_at=datetime(2026, 8, 14, tzinfo=UTC),
            source_name="Source",
            source_lane=Lane.READ,
            source_tags=["tech"],
        )

        sections = await summarize_articles(
            [article], llm, snippet_length=1000, output_language="zh-Hant", style_prompt=""
        )

        assert sections[0].items == []

    async def test_summarize_empty_input(self):
        sections = await summarize_articles(
            [], FakeLLM(), snippet_length=1000, output_language="zh-Hant", style_prompt=""
        )
        assert sections == []

    async def test_summarize_articles_passes_temperature(self, sample_summarize_articles):
        """summarize_articles should pass temperature=1.0 to the LLM."""
        llm = FakeLLM(json.dumps({"sections": []}))

        await summarize_articles(
            sample_summarize_articles,
            llm,
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert len(llm.calls) == 1
        assert llm.calls[0]["temperature"] == 1.0


class TestDigestItemsCarryRefUrls:
    def test_fan_item_keeps_ref_urls_without_changing_store_url(self):
        from datetime import datetime

        from cyris.domain.models import Article
        from cyris.service_layer.summarize import build_follow_sections

        article = Article(
            id=1,
            title="Newsletter",
            url="newsletter:abc",
            content="Content",
            published_at=datetime(2026, 4, 10, tzinfo=UTC),
            source_name="Newsletter",
            source_lane=Lane.FOLLOW,
            ref_urls=["https://r1.com/a"],
        )

        item = build_follow_sections([article])[0].items[0]

        assert item.ref_urls == ["https://r1.com/a"]
        assert item.urls == ["newsletter:abc"]

    async def test_summarized_item_keeps_ref_urls_without_changing_store_url(self):
        from datetime import datetime

        from cyris.domain.models import Article

        article = Article(
            id=1,
            title="Article",
            url="newsletter:abc",
            content="Content",
            published_at=datetime(2026, 4, 10, tzinfo=UTC),
            source_name="Newsletter",
            source_lane=Lane.READ,
            ref_urls=["https://r1.com/a"],
        )
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Heading",
                            "summary": "Summary",
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )

        item = (
            await summarize_articles(
                [article], llm, snippet_length=1000, output_language="zh-Hant", style_prompt=""
            )
        )[0].items[0]

        assert item.ref_urls == ["https://r1.com/a"]
        assert item.urls == ["newsletter:abc"]

    def test_degraded_item_keeps_ref_urls_without_changing_store_url(self):
        from datetime import datetime

        from cyris.domain.models import Article
        from cyris.service_layer.degrade import excerpt_sections_from_articles

        article = Article(
            id=1,
            title="Article",
            url="newsletter:abc",
            content="Content",
            published_at=datetime(2026, 4, 10, tzinfo=UTC),
            source_name="Newsletter",
            source_lane=Lane.READ,
            ref_urls=["https://r1.com/a"],
        )

        section = excerpt_sections_from_articles([article])[0]
        item = section.items[0]

        assert item.ref_urls == ["https://r1.com/a"]
        assert item.urls == ["newsletter:abc"]
        # Each excerpt is its own article's, so there is no group summary to render once.
        assert section.summary is None

    async def test_rss_items_default_to_empty_ref_urls(self):
        from datetime import datetime

        from cyris.domain.models import Article
        from cyris.service_layer.degrade import excerpt_sections_from_articles
        from cyris.service_layer.summarize import build_follow_sections

        fan_article = Article(
            id=1,
            title="Fan",
            url="https://example.com/fan",
            content="Content",
            published_at=datetime(2026, 4, 10, tzinfo=UTC),
            source_name="Source",
            source_lane=Lane.FOLLOW,
        )
        summarize_article = fan_article.model_copy(update={"source_lane": Lane.READ})
        llm = FakeLLM(
            json.dumps(
                {
                    "sections": [
                        {
                            "heading": "Heading",
                            "summary": "Summary",
                            "article_ids": [0],
                        }
                    ]
                }
            )
        )

        fan_item = build_follow_sections([fan_article])[0].items[0]
        summarized_item = (
            await summarize_articles(
                [summarize_article],
                llm,
                snippet_length=1000,
                output_language="zh-Hant",
                style_prompt="",
            )
        )[0].items[0]
        degraded_item = excerpt_sections_from_articles([summarize_article])[0].items[0]

        assert [item.ref_urls for item in (fan_item, summarized_item, degraded_item)] == [
            [],
            [],
            [],
        ]


_ABSENT = object()


def _reply(titles: object, *, summaries: object = None) -> str:
    """A summarize reply for one group of one article, id 0, with `titles` as given."""
    section = {
        "heading": "H",
        "summary": "Group summary",
        "summaries": {"0": "Explained."} if summaries is None else summaries,
        "article_ids": [0],
    }
    if titles is not _ABSENT:
        section["titles"] = titles
    return json.dumps({"sections": [section]})


# Every way a reply can fail to give article 0 a usable title.
NO_TITLE = pytest.mark.parametrize(
    "titles",
    [_ABSENT, None, "AI 監管", ["AI 監管"], {}, {"1": "AI 監管"}, {"0": ""}, {"0": "  "}, {"0": 7}],
    ids=[
        "absent",
        "null",
        "not-a-map",
        "list",
        "empty",
        "other-id",
        "empty-string",
        "blank",
        "not-text",
    ],
)


class TestTranslatedTitles:
    """The card shows the headline the same call translated; without one, the article's own."""

    async def test_the_card_shows_the_translated_title(self, sample_summarize_articles):
        article = sample_summarize_articles[0]
        llm = FakeLLM(_reply({"0": " 每週科技趨勢：AI 監管動能 "}))

        (section,) = await summarize_articles(
            [article], llm, snippet_length=1000, output_language="zh-Hant", style_prompt=""
        )

        item = section.items[0]
        assert item.title == "每週科技趨勢：AI 監管動能"
        assert (item.urls, item.sources) == ([article.url], [article.source_name])
        assert item.passed_through is False
        assert len(llm.calls) == 1

    @NO_TITLE
    async def test_without_a_usable_title_the_card_keeps_the_original(
        self, sample_summarize_articles, titles
    ):
        article = sample_summarize_articles[0]

        (section,) = await summarize_articles(
            [article],
            FakeLLM(_reply(titles)),
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert section.items[0].title == article.title
        assert section.items[0].summary == "Explained."

    async def test_a_translated_title_stays_over_an_excerpt_summary(
        self, sample_summarize_articles
    ):
        article = sample_summarize_articles[0]

        (section,) = await summarize_articles(
            [article],
            FakeLLM(_reply({"0": "AI 監管動能"}, summaries={})),
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        item = section.items[0]
        assert (item.title, item.summary) == ("AI 監管動能", excerpt(article.content))
        assert item.passed_through is True


FOLLOWED_URL = "https://example.com/followed"


def _follow() -> Article:
    return Article(
        id=1,
        title="Followed post",
        url=FOLLOWED_URL,
        content="Body.",
        published_at=datetime(2026, 11, 11, tzinfo=UTC),
        source_name="A newsletter",
        source_lane=Lane.FOLLOW,
    )


class TestFollowTitles:
    """The follow lane's explanation comes from the same reply, and its title with it."""

    async def test_the_explanation_carries_the_translated_title(self):
        article = _follow()

        explanations = await explain_follow_articles(
            [article],
            FakeLLM(_reply({"0": "追蹤的文章"})),
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert explanations == {article.url: Explanation("Explained.", "追蹤的文章")}

    @NO_TITLE
    async def test_without_a_usable_title_the_explanation_has_none(self, titles):
        article = _follow()

        explanations = await explain_follow_articles(
            [article],
            FakeLLM(_reply(titles)),
            snippet_length=1000,
            output_language="zh-Hant",
            style_prompt="",
        )

        assert explanations == {article.url: Explanation("Explained.", None)}

    @pytest.mark.parametrize(
        ("explanations", "title", "summary"),
        [
            ({FOLLOWED_URL: Explanation("Said.", "追蹤")}, "追蹤", "Said."),
            (
                {FOLLOWED_URL: Explanation("Said.", None)},
                "Followed post",
                "Said.",
            ),
            (None, "Followed post", "Body."),
        ],
        ids=["translated", "no-title", "not-explained"],
    )
    def test_the_card_shows_the_title_it_was_given(self, explanations, title, summary):
        (section,) = build_follow_sections([_follow()], explanations)

        item = section.items[0]
        assert (item.title, item.summary) == (title, summary)
        assert item.urls == [FOLLOWED_URL]
        assert section.heading == "A newsletter"


def _numbered(n: int, *, tag: str = "t", source: str = "S", lane: Lane = Lane.READ, **fields):
    values = {
        "id": n,
        "title": f"T{n}",
        "url": f"https://x.test/{n}",
        "content": "c",
        "published_at": datetime(2026, 10, 29, tzinfo=UTC),
        "source_name": source,
        "source_lane": lane,
        "source_tags": [tag],
    }
    return Article(**(values | fields))


class _FirstCallFails(FakeLLM):
    async def complete(self, prompt, **kwargs):
        if not self.calls:
            self.calls.append({"prompt": prompt, **kwargs})
            raise RuntimeError("down")
        return await super().complete(prompt, **kwargs)


def _urls(sections) -> list[list[str]]:
    return [item.urls for section in sections for item in section.items]


class TestOneBadPartCostsOnlyItself:
    """A failed call, an unreadable id or a malformed section loses only its own part."""

    async def test_a_failed_tag_group_falls_back_alone_and_the_next_is_summarized(self):
        reply = {"sections": [{"heading": "H", "summary": "S", "article_ids": [0]}]}

        sections = await summarize_articles(
            [_numbered(1, tag="first"), _numbered(2, tag="second")],
            _FirstCallFails(json.dumps(reply)),
            snippet_length=100,
            output_language="en",
            style_prompt="",
        )

        assert _urls(sections) == [["https://x.test/1"], ["https://x.test/2"]]
        assert [s.summary for s in sections] == [None, "S"]

    @pytest.mark.parametrize(
        "reply",
        [
            {"sections": [{"summary": "S", "article_ids": [0]}]},
            {"sections": None},
            {"sections": ["not a section"]},
        ],
        ids=["no-heading", "null-sections", "string-section"],
    )
    async def test_a_malformed_reply_gives_the_tags_excerpts_and_marks_the_run_degraded(
        self, reply
    ):
        group = [_numbered(1), _numbered(2)]
        usage = UsageStats()

        sections = await summarize_articles(
            group,
            FakeLLM(json.dumps(reply)),
            usage,
            snippet_length=100,
            output_language="en",
            style_prompt="",
        )

        assert sections == excerpt_sections_from_articles(group)
        assert usage.fell_back_to_excerpts is True

    async def test_a_section_that_breaks_after_a_good_one_keeps_none_of_the_tags_sections(self):
        group = [_numbered(1), _numbered(2)]
        reply = {
            "sections": [
                {"heading": "Good", "summary": "S", "article_ids": [0]},
                {"summary": "no heading", "article_ids": [1]},
            ]
        }

        sections = await summarize_articles(
            group,
            FakeLLM(json.dumps(reply)),
            snippet_length=100,
            output_language="en",
            style_prompt="",
        )

        assert sections == excerpt_sections_from_articles(group)

    async def test_an_unreadable_id_is_skipped_and_the_section_keeps_its_other_articles(self):
        reply = {"sections": [{"heading": "H", "summary": "S", "article_ids": ["nope", 0]}]}

        sections = await summarize_articles(
            [_numbered(1), _numbered(2)],
            FakeLLM(json.dumps(reply)),
            snippet_length=100,
            output_language="en",
            style_prompt="",
        )

        assert _urls(sections) == [["https://x.test/1"]]

    async def _explained(self, llm: FakeLLM, group: list[Article]) -> dict[str, str]:
        found = await explain_follow_articles(
            group, llm, snippet_length=100, output_language="en", style_prompt=""
        )
        return {url: e.summary for url, e in found.items()}

    async def test_a_section_without_summaries_does_not_end_the_reply(self):
        reply = {"sections": [{"heading": "x"}, {"summaries": {"0": "Explained."}}]}

        found = await self._explained(FakeLLM(json.dumps(reply)), [_numbered(1, lane=Lane.FOLLOW)])

        assert found == {"https://x.test/1": "Explained."}

    async def test_ids_outside_the_group_are_ignored_and_the_rest_explained(self):
        group = [_numbered(1, lane=Lane.FOLLOW), _numbered(2, lane=Lane.FOLLOW)]
        reply = {"sections": [{"summaries": {"-1": "Wrong.", "0": "First.", "5": "Out."}}]}

        found = await self._explained(FakeLLM(json.dumps(reply)), group)

        assert found == {"https://x.test/1": "First."}

    async def test_without_a_usage_record_a_failed_source_is_left_out_and_the_next_explained(
        self,
    ):
        # usage defaults to None; a failed source is then absent, not an error.
        group = [
            _numbered(1, source="A", lane=Lane.FOLLOW),
            _numbered(2, source="B", lane=Lane.FOLLOW),
        ]
        llm = _FirstCallFails(json.dumps({"sections": [{"summaries": {"0": "Second."}}]}))

        assert await self._explained(llm, group) == {"https://x.test/2": "Second."}


async def test_explain_asks_the_model_at_temperature_one():
    llm = FakeLLM(json.dumps({"sections": [{"summaries": {"0": "E."}}]}))

    await explain_follow_articles(
        [_numbered(1, lane=Lane.FOLLOW)],
        llm,
        snippet_length=100,
        output_language="en",
        style_prompt="",
    )

    assert [call["temperature"] for call in llm.calls] == [1.0]


def test_an_unexplained_follow_item_shows_an_80_character_excerpt():
    (section,) = build_follow_sections([_numbered(1, lane=Lane.FOLLOW, content="x" * 300)])

    assert section.items[0].summary == "x" * 80 + "…"
