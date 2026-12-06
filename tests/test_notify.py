"""Tests for notification senders."""

import json
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from layered_issue import UNNAMED_SOURCES, four_layer_issue, topics_only_issue

from cyris.adapters import notify
from cyris.adapters.notify import (
    _fit_embeds,
    build_discord_embeds,
    build_discord_payload,
    is_masked_webhook_url,
    mask_discord_webhook_url,
    parse_discord_webhook_url,
    send_discord,
    send_discord_alert,
)
from cyris.domain.models import (
    NO_LLM_MODEL,
    DigestContent,
    DigestItem,
    DigestSection,
    UsageStats,
)
from cyris.i18n import translator
from cyris.service_layer.alerts import RunAlert

pytestmark = pytest.mark.unit


class TestDiscordEmbeds:
    def test_embeds_order_mirrors_digest(self):
        """Embeds follow the page's section order (ui-language.md §6), then the stats."""
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=5,
            articles_received=20,
            articles_included=8,
            featured_articles=[
                DigestSection(
                    heading="Cross-Cutting Concerns",
                    items=[
                        DigestItem(
                            title="Cross-Cutting Concerns",
                            summary="API development deep dive",
                            sources=["ByteByteGo"],
                            urls=["https://bytebytego.com/1"],
                        )
                    ],
                )
            ],
            news_clusters=[
                DigestSection(
                    heading="科技裁員潮",
                    items=[
                        DigestItem(
                            title="科技裁員潮",
                            summary="多家科技公司宣布裁員",
                            sources=["Reuters", "Bloomberg"],
                            urls=["https://reuters.com/1"],
                        )
                    ],
                )
            ],
            fan_sections=[
                DigestSection(
                    heading="IEO",
                    items=[
                        DigestItem(
                            title="IEO weekly",
                            summary="This week's issue",
                            sources=["IEO"],
                            urls=["https://ieo.example/1"],
                        )
                    ],
                )
            ],
            thematic_summaries=[
                DigestSection(
                    heading="開發工具",
                    items=[
                        DigestItem(
                            title="開發工具",
                            summary="新一代 IDE 趨勢",
                            sources=["InfoQ"],
                            urls=["https://infoq.com/1"],
                        )
                    ],
                )
            ],
            attention_sections=[
                DigestSection(
                    heading="tech",
                    items=[
                        DigestItem(
                            title="Stratechery",
                            summary="Interview analysis",
                            sources=["Stratechery"],
                            urls=["https://stratechery.com/1"],
                        )
                    ],
                )
            ],
            filtered_headlines=[
                DigestItem(
                    title="Google Intel Partnership",
                    summary="Google and Intel deepen AI partnership",
                    sources=["TechCrunch"],
                    urls=["https://techcrunch.com/1"],
                )
            ],
        )

        embeds = build_discord_embeds(content)
        titles = [e["title"] for e in embeds]

        assert titles == ["Features", "4/10"]

    def test_featured_articles_embed(self):
        """Featured articles embed has heading with link and summary."""
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=5,
            articles_included=1,
            featured_articles=[
                DigestSection(
                    heading="API 橫切關注點",
                    items=[
                        DigestItem(
                            title="API 橫切關注點",
                            summary="深入探討 cross-cutting concerns",
                            sources=["ByteByteGo"],
                            urls=["https://bytebytego.com/article"],
                        )
                    ],
                )
            ],
        )

        embeds = build_discord_embeds(content)
        featured = next(e for e in embeds if e["title"] == "Features")

        assert featured["color"] == 0xF1C40F
        assert "[API 橫切關注點](https://bytebytego.com/article)" in featured["description"]
        assert "深入探討 cross-cutting concerns" in featured["description"]
        assert "ByteByteGo" not in featured["description"]

    def test_attention_sections_embed(self):
        """Attention sections embed renders correctly."""
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=1,
            attention_sections=[
                DigestSection(
                    heading="tech",
                    items=[
                        DigestItem(
                            title="Interview Analysis",
                            summary="NYT CEO interview",
                            sources=["Stratechery"],
                            urls=["https://stratechery.com/interview"],
                        )
                    ],
                )
            ],
        )

        embeds = build_discord_embeds(content)
        digest = next(e for e in embeds if e["title"] == "Features")

        assert "[Interview Analysis](https://stratechery.com/interview)" in digest["description"]
        assert "Stratechery" not in digest["description"]
        assert "NYT CEO interview" in digest["description"]

    def test_discord_embeds_with_news_clusters(self):
        content = DigestContent(
            date="2026-03-31",
            period="morning",
            sources_processed=2,
            articles_received=5,
            articles_included=2,
            news_clusters=[
                DigestSection(
                    heading="科技裁員潮",
                    items=[
                        DigestItem(
                            title="科技裁員潮",
                            summary="多家科技公司宣布裁員計畫",
                            sources=["Reuters", "Bloomberg"],
                            urls=["https://reuters.com/1", "https://bloomberg.com/2"],
                        )
                    ],
                )
            ],
        )

        embeds = build_discord_embeds(content)

        digest = next(e for e in embeds if e["title"] == "Topics")
        assert "科技裁員潮" in digest["description"]
        assert "多家科技公司宣布裁員計畫" in digest["description"]

    def test_discord_embeds_without_news_clusters(self):
        content = DigestContent(
            date="2026-03-31",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=1,
            news_clusters=[],
            filtered_headlines=[
                DigestItem(
                    title="Tech News",
                    summary="Some tech news",
                    sources=["TechCrunch"],
                    urls=["https://techcrunch.com/1"],
                )
            ],
        )

        embeds = build_discord_embeds(content)

        for embed in embeds:
            assert embed["title"] != "📰 News"

    def test_digest_url_adds_online_link_to_stats(self):
        """A digest_url renders a 'Read online' link in the stats embed."""
        content = DigestContent(
            date="2026-07-15",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=1,
        )
        url = "https://cyris-digest.pages.dev/2026-07-15-morning"

        without = build_discord_embeds(content)
        assert not any(url in e["description"] for e in without)

        with_link = build_discord_embeds(content, digest_url=url)
        stats = with_link[-1]  # stats embed is always last
        assert f"[Read online]({url})" in stats["description"]

    def test_failed_publish_is_called_out_not_silently_omitted(self):
        """A missing link used to look like the digest simply had no online version."""
        content = DigestContent(
            date="2026-08-20",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=1,
        )

        stats = build_discord_embeds(content, publish_failed=True)[-1]
        assert "Publishing the online edition failed" in stats["description"]

        quiet = build_discord_embeds(content)[-1]
        assert "Publishing the online edition failed" not in quiet["description"]

    def test_filtered_headlines_get_no_embed(self):
        """The Glance layer is left to the page: only the stats are sent."""
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=2,
            filtered_headlines=[
                DigestItem(
                    title="Short Title",
                    summary="Brief summary",
                    sources=["Source1"],
                    urls=["https://example.com/1"],
                ),
                DigestItem(
                    title="Long Summary Article",
                    summary="A" * 100,
                    sources=["Source2"],
                    urls=["https://example.com/2"],
                ),
            ],
        )

        embeds = build_discord_embeds(content)

        assert [e["title"] for e in embeds] == ["4/10"]
        assert "Short Title" not in embeds[0]["description"]

    def test_stats_embed_always_last(self):
        """Stats embed is always the last embed."""
        content = DigestContent(
            date="2026-04-10",
            period="evening",
            sources_processed=3,
            articles_received=10,
            articles_included=4,
        )

        embeds = build_discord_embeds(content)
        assert embeds[-1]["title"] == "4/10"
        assert embeds[-1]["color"] == 0x57F287
        assert "Sources **3**" in embeds[-1]["description"]

    def test_empty_sections_skipped(self):
        """Empty sections produce no embeds (only stats)."""
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=0,
            articles_received=0,
            articles_included=0,
        )

        embeds = build_discord_embeds(content)
        assert len(embeds) == 1
        assert embeds[0]["title"] == "4/10"

    def test_stats_embed_link_health_line_when_counts_present(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            synthetic_url_count=2,
            dead_link_count=1,
        )
        desc = build_discord_embeds(content)[-1]["description"]
        assert "⚠️" in desc
        assert "2" in desc
        assert "1" in desc

    def test_stats_embed_omits_link_health_when_counts_zero(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            synthetic_url_count=0,
            dead_link_count=0,
        )
        desc = build_discord_embeds(content)[-1]["description"]
        assert "no canonical link" not in desc

    def test_one_article_received_and_kept_is_a_full_share(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
        )

        assert "**1** (100.0%)" in build_discord_embeds(content)[-1]["description"]

    @pytest.mark.parametrize(("synthetic", "dead"), [(2, 0), (0, 1)])
    def test_either_link_count_alone_reports_both_counts(self, synthetic, dead):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=3,
            articles_included=2,
            synthetic_url_count=synthetic,
            dead_link_count=dead,
        )

        line = f"⚠️ {translator('en')('notify.link_health', synthetic=synthetic, dead=dead)}"
        assert line in build_discord_embeds(content)[-1]["description"].split("\n")

    @pytest.mark.parametrize(("calls", "shown"), [(0, False), (1, True)])
    def test_the_cost_line_follows_whether_any_llm_call_was_made(self, calls, shown):
        usage = UsageStats(
            model="claude-haiku-4-5", input_tokens=1000, output_tokens=100, api_calls=calls
        )
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=usage,
        )

        lines = build_discord_embeds(content)[-1]["description"].split("\n")

        assert usage.estimated_cost is not None
        assert any(line.startswith("💰") for line in lines) is shown


class TestDiscordPayload:
    def test_a_degraded_run_adds_factual_content_line(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="gemini-3-flash", input_tokens=0),
        )

        payload = build_discord_payload(content, degraded=True)

        assert payload["content"] == (
            "⚠️ Degraded digest: LLM gemini-3-flash could not be used for every step this run, "
            "so some or all of it is unscored or plain excerpts."
        )

    def test_a_degraded_run_with_no_client_names_no_model(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model=NO_LLM_MODEL, input_tokens=0),
        )

        payload = build_discord_payload(content, degraded=True)

        assert payload["content"] == (
            "⚠️ Degraded digest: the configured LLM could not be used this run, "
            "so some or all of it is unscored or plain excerpts."
        )

    def test_a_degraded_run_names_a_model_that_sorts_after_none(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="openai/gpt-oss-120b", input_tokens=0),
        )

        payload = build_discord_payload(content, degraded=True)

        assert payload["content"] == (
            f"⚠️ {translator('en')('notify.degraded_model', model='openai/gpt-oss-120b')}"
        )

    def test_a_stored_issue_with_no_llm_is_degraded_without_naming_a_model(self):
        """An issue read back from its JSON carries an equal "none", not the constant itself."""
        stored = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model=NO_LLM_MODEL, input_tokens=0),
        ).model_dump_json()
        content = DigestContent.model_validate_json(stored)

        payload = build_discord_payload(content, degraded=True)

        assert payload["content"] == f"⚠️ {translator('en')('notify.degraded')}"

    def test_healthy_usage_omits_content_line(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="gemini-3-flash", input_tokens=12000, api_calls=3),
        )

        assert "content" not in build_discord_payload(content)

    def test_degraded_payload_preserves_embeds_and_stats_order(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="gemini-3-flash", input_tokens=0),
        )

        payload = build_discord_payload(content, degraded=True)

        assert payload["embeds"] == build_discord_embeds(content)
        assert payload["embeds"][-1]["title"] == "4/10"

    def test_default_usage_has_only_embeds(self):
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
        )

        assert build_discord_payload(content) == {"embeds": build_discord_embeds(content)}


ONLINE = "https://digest.example/2026-04-10-morning"


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _counted(embed: dict) -> int:
    """The fields Discord counts toward a message's 6000 (docs: message.mdx, Embed Limits).

    In UTF-8 bytes: on 2026-10-30 a message of 5929 characters was refused at 10833.
    """
    fields = embed.get("fields", [])
    texts = [
        embed.get("title"),
        embed.get("description"),
        embed.get("footer", {}).get("text"),
        embed.get("author", {}).get("name"),
        *(f["name"] for f in fields),
        *(f["value"] for f in fields),
    ]
    return sum(_bytes(t or "") for t in texts)


def _feature(n: int, summary_chars: int) -> DigestSection:
    summary = (f"Feature {n} goes on. " * summary_chars)[:summary_chars]
    item = DigestItem(
        title=f"Feature {n}", summary=summary, sources=["S"], urls=[f"https://ex.com/{n}"]
    )
    return DigestSection(heading=f"Feature {n}", items=[item])


def _issue(features: list[DigestSection], headlines: int) -> DigestContent:
    return DigestContent(
        date="2026-04-10",
        period="morning",
        sources_processed=3,
        articles_received=100,
        articles_included=len(features) + headlines,
        featured_articles=features,
        filtered_headlines=[
            DigestItem(
                title=f"Headline {n}",
                summary="One line about it",
                sources=["Wire"],
                urls=[f"https://wire.example/{n}"],
            )
            for n in range(headlines)
        ],
    )


def _overfull_issue() -> DigestContent:
    """Features alone over 4096, and the 6000 total running out inside it."""
    return _issue([_feature(0, 3000), *(_feature(n, 1500) for n in range(1, 4))], headlines=40)


class TestDiscordPayloadLimits:
    """Discord refuses a message over its embed limits whole, so the payload is held to them."""

    def test_a_full_issue_fits_and_keeps_its_stats_whole(self):
        content = _overfull_issue()
        assert sum(_counted(e) for e in build_discord_embeds(content, ONLINE)) > 6000

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert sum(_counted(e) for e in embeds) <= 6000
        assert len(embeds) <= 10
        assert all(_bytes(e["title"]) <= 256 and _bytes(e["description"]) <= 4096 for e in embeds)
        assert embeds[-1] == build_discord_embeds(content, ONLINE)[-1]
        assert f"[Read online]({ONLINE})" in embeds[-1]["description"]

    def test_a_layer_over_4096_continues_in_an_embed_of_its_own_title(self):
        content = _issue([_feature(0, 100), *(_feature(n, 1200) for n in range(1, 5))], 2)
        full = build_discord_embeds(content, ONLINE)

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert [e["title"] for e in embeds] == [
            "Features",
            "Features",
            full[-1]["title"],
        ]
        assert all(_bytes(e["description"]) <= 4096 for e in embeds)
        assert embeds == full
        stories = "\n".join(e["description"] for e in embeds[:2])
        for n in range(5):
            assert f"[Feature {n}](https://ex.com/{n})" in stories

    def test_pebbles_outlive_the_rows_when_stories_alone_overflow_the_total(self):
        # The review's case: one long Stories layer, then a few short rows.
        content = _issue([_feature(n, 450) for n in range(14)], headlines=10)

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert sum(_counted(e) for e in embeds) <= 6000
        assert {e["title"] for e in embeds[:-1]} == {"Features"}
        assert "Headline 0" not in json.dumps(embeds)

    def test_pebbles_stay_whole_when_the_topics_overflow_the_total(self):
        content = four_layer_issue()
        pebble = content.featured_articles[0].items[0]
        content.featured_articles[0].items = [
            pebble.model_copy(update={"title": f"Read {n}", "summary": "Why it matters. " * 45})
            for n in range(5)
        ]
        content.news_clusters = topics_only_issue(
            "en", *[" ".join(["Both agree."] * 40)] * 6
        ).news_clusters
        full = build_discord_embeds(content, ONLINE)
        topics_at = [e["title"] for e in full].index("Topics")
        # Each layer fits one embed's 4096, so only the 6000 total can cut the topics.
        assert all(_bytes(e["description"]) <= 4096 for e in full)
        assert sum(_counted(e) for e in full) > 6000

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert sum(_counted(e) for e in embeds) <= 6000
        assert embeds[:topics_at] == full[:topics_at]
        assert [e["title"] for e in embeds[topics_at:]] == ["Topics", full[-1]["title"]]
        *kept, marker = embeds[topics_at]["description"].split("\n")
        assert "more in the online edition" in marker
        assert kept == full[topics_at]["description"].split("\n")[: len(kept)]


class TestDiscordTopicsStayWhole:
    """A topic's line is never cut to fit: the hard limits leave whole topics out instead."""

    @pytest.mark.parametrize(
        ("language", "unit"),
        [("en", "Both agree."), ("zh-Hant", "兩篇報導說的是同一件事。")],
    )
    def test_topics_that_overflow_are_left_out_whole_and_the_rest_are_unchanged(
        self, language, unit
    ):
        lines = [" ".join([unit] * 60)] * 10
        content = topics_only_issue(language, *lines)
        full = build_discord_embeds(content, ONLINE)
        assert sum(_counted(e) for e in full) > 6000

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert sum(_counted(e) for e in embeds) <= 6000
        assert all(_bytes(e["description"]) <= 4096 for e in embeds)
        assert embeds[-1] == full[-1]
        topics = "\n".join(e["description"] for e in embeds[:-1] if e["title"] == full[0]["title"])
        shown = re.findall(r"### Topic \d\n(.*)", topics)
        assert 0 < len(shown) < len(lines)
        assert set(shown) == {lines[0]}
        assert topics.endswith(f"*{translator(language)('notify.more_online')}*")

    def test_a_topic_over_one_embed_is_left_out_with_the_marker_alone(self):
        content = topics_only_issue("en", "Too long. " * 600, "Short.")

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert [e["title"] for e in embeds] == ["Topics", embeds[-1]["title"]]
        assert embeds[0]["description"] == f"*{translator('en')('notify.more_online')}*"
        assert "Too long." not in json.dumps(embeds)


def _chinese_issue() -> DigestContent:
    """A mostly Chinese issue, as 2026-10-30's was: under 6000 characters, over in bytes."""
    features = [
        DigestSection(
            heading=f"長文 {n}",
            items=[
                DigestItem(
                    title=f"長文標題 {n}",
                    summary="這篇文章說明了為什麼這件事重要。" * 12,
                    sources=["來源"],
                    urls=[f"https://ex.com/zh/{n}"],
                )
            ],
        )
        for n in range(12)
    ]
    return _issue(features, headlines=0)


class TestDiscordPayloadLimitsInBytes:
    """Discord's 413 on 2026-10-30 counted a Chinese issue's embeds in bytes, not characters."""

    def test_a_chinese_issue_fits_in_bytes_and_keeps_its_first_pebbles(self):
        content = _chinese_issue()
        full = build_discord_embeds(content, ONLINE)
        chars = sum(len(e["title"]) + len(e["description"]) for e in full)
        assert chars < 6000 < sum(_counted(e) for e in full)

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert sum(_counted(e) for e in embeds) <= 6000
        assert all(_bytes(e["title"]) <= 256 for e in embeds)
        assert all(_bytes(e["description"]) <= 4096 for e in embeds)
        stories = "\n".join(e["description"] for e in embeds if e["title"] == "Features")
        for n in range(6):
            assert f"[長文標題 {n}](https://ex.com/zh/{n})" in stories
        assert embeds[-1] == full[-1]

    def test_the_last_embed_is_cut_first_at_a_line(self):
        content = _chinese_issue()
        full = build_discord_embeds(content, ONLINE)

        embeds = build_discord_payload(content, digest_url=ONLINE)["embeds"]

        assert [e["title"] for e in full[:-1]] == ["Features", "Features"]
        assert [e["title"] for e in embeds[:-1]] == ["Features", "Features"]
        assert embeds[0] == full[0]
        *kept, marker = embeds[1]["description"].split("\n")
        assert "more in the online edition" in marker
        assert kept == full[1]["description"].split("\n")[: len(kept)]

    def test_a_chinese_layer_continues_before_4096_bytes(self):
        content = _issue([], headlines=0)
        content.featured_articles = _chinese_issue().featured_articles * 2

        embeds = build_discord_embeds(content, ONLINE)

        assert [e["title"] for e in embeds[:-1]].count("Features") >= 2
        assert all(_bytes(e["description"]) <= 4096 for e in embeds)

    def test_a_long_title_is_cut_in_bytes_without_splitting_a_character(self):
        stats = {"title": "10/30", "description": "x", "color": 0}
        embed = {"title": "標" * 100, "description": "內容", "color": 0}

        title = _fit_embeds([embed, stats], "*…*")[0]["title"]

        assert _bytes(title) <= 256
        assert title == "標" * 85


MORE_ONLINE = f"*{translator('en')('notify.more_online')}*"


def _sized_story(n: int, size: int) -> tuple[DigestSection, str]:
    """A pebble whose rendered item (`### [title](link)` and its summary) is `size` bytes."""
    head = f"### [S{n}](https://ex.com/{n})\n"
    summary = "x" * (size - _bytes(head))
    item = DigestItem(title=f"S{n}", summary=summary, sources=["Src"], urls=[f"https://ex.com/{n}"])
    return DigestSection(heading=f"S{n}", items=[item]), head + summary


def _stories_issue(sections: list[DigestSection]) -> DigestContent:
    return DigestContent(
        date="2026-04-10",
        period="morning",
        sources_processed=3,
        articles_received=100,
        articles_included=10,
        featured_articles=sections,
    )


def _room_for_sections(content: DigestContent) -> int:
    """The embed total, read by name, less what the stats embed takes of it."""
    stats = build_discord_embeds(content, ONLINE)[-1]
    return notify._DISCORD_EMBED_TOTAL - _counted(stats)


def _total(embeds: list[dict]) -> int:
    return sum(_counted(e) for e in embeds)


def _two_pages(sizes: list[int], first_page: int) -> tuple[DigestContent, list[str], str, int]:
    """Stories on two embeds: one item of `first_page` bytes, then items of `sizes`.

    Returns the issue, the later items' texts, the first item's text, and the room the second
    embed has left.
    """
    lead, lead_text = _sized_story(0, first_page)
    rest = [_sized_story(n + 1, size) for n, size in enumerate(sizes)]
    content = _stories_issue([lead, *(s for s, _ in rest)])
    room = _room_for_sections(content) - _bytes("Features") - first_page - _bytes("Features")
    return content, [t for _, t in rest], lead_text, room


def _kept(texts: list[str]) -> str:
    return "\n".join(["\n\n".join(texts), MORE_ONLINE])


class TestDiscordPayloadCutsAtItems:
    """Each test builds an issue whose sizes put a cut exactly where `_fit_embeds` or
    `_cut_at_items` draws its line. The text is ASCII, so a byte is a character."""

    def test_the_last_story_that_fits_the_total_is_kept(self):
        """Three items and the marker leave ten bytes of the room unused, clear of the two the
        cut always keeps spare; a fourth is too long."""
        _, _, _, room = _two_pages([700, 700, 700, 1000], 3500)
        third = room - _bytes(MORE_ONLINE) - 1 - (700 + 2) - (700 + 2) - 10
        content, texts, lead_text, room = _two_pages([700, 700, third, 1000], 3500)
        assert _bytes(_kept(texts[:3])) == room - 10

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert [(e["title"], e["description"]) for e in embeds[:-1]] == [
            ("Features", lead_text),
            ("Features", _kept(texts[:3])),
        ]
        assert _total(embeds) <= notify._DISCORD_EMBED_TOTAL

    def test_a_story_that_would_overflow_the_total_by_one_byte_is_left_out(self):
        """A fourth item, with the marker, would end one byte past the total."""
        _, _, _, room = _two_pages([700, 702, 700, 703, 1000], 3503)
        third = room + 1 - _bytes(MORE_ONLINE) - 1 - (700 + 2) - (702 + 2) - (703 + 2)
        content, texts, _, room = _two_pages([700, 702, third, 703, 1000], 3503)
        assert _bytes(_kept(texts[:4])) == room + 1
        assert _bytes(_kept(texts[:3])) < room

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert _total(embeds) <= notify._DISCORD_EMBED_TOTAL
        assert embeds[1]["description"] == _kept(texts[:3])

    def test_a_marker_that_does_not_fit_is_left_out_with_every_section_after_it(self):
        """No story of the third embed fits and the room is one byte short of the marker: the
        section is dropped, and so is the topic after it, though the topic alone would fit."""
        p, p_text = _sized_story(0, 3000)
        r, _ = _sized_story(2, 2000)
        base = topics_only_issue("en", "x")
        topics = [e for e in build_discord_embeds(base, ONLINE) if e["title"] == "Topics"]
        assert _bytes(topics[0]["description"]) <= _bytes(MORE_ONLINE)

        def issue(q_size: int) -> tuple[DigestContent, str]:
            q, q_text = _sized_story(1, q_size)
            return base.model_copy(update={"featured_articles": [p, q, r]}), q_text

        probe, _ = issue(2500)
        q_size = _room_for_sections(probe) - 3 * _bytes("Features") - 3000 - _bytes(MORE_ONLINE) + 1
        content, q_text = issue(q_size)

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert [e["description"] for e in embeds[:-1]] == [p_text, q_text]
        assert _total(embeds) <= notify._DISCORD_EMBED_TOTAL

    def test_a_story_between_4096_bytes_and_the_room_is_left_out_with_the_marker_alone(self):
        """One item over an embed's 4096 is never shown, even when the total would hold it."""
        big, _ = _sized_story(0, 4500)
        content = _stories_issue([big])
        assert _room_for_sections(content) - _bytes("Features") > 4500

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert [(e["title"], e["description"]) for e in embeds[:-1]] == [("Features", MORE_ONLINE)]

    def test_the_sixth_section_where_the_total_runs_out_still_shows_its_marker(self):
        """Tracking, three Stories embeds (short, long, short), a short topic, then a topic too
        long for the room: the sixth section is the one the total runs out in."""
        stories = [_sized_story(0, 100)[0], _sized_story(1, 4000)[0], _sized_story(2, 100)[0]]
        topics = topics_only_issue("en", "x", "y" * 4100).news_clusters
        content = four_layer_issue().model_copy(
            update={"featured_articles": stories, "fan_sections": [], "news_clusters": topics}
        )

        embeds = build_discord_payload(content, ONLINE)["embeds"]

        assert [e["title"] for e in embeds[:-1]] == [
            "Tracking",
            "Features",
            "Features",
            "Features",
            "Topics",
            "Topics",
        ]
        assert embeds[-2]["description"] == MORE_ONLINE
        assert _total(embeds) <= notify._DISCORD_EMBED_TOTAL


class TestSendDiscord:
    async def test_posts_degraded_payload(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        client = httpx.AsyncClient
        monkeypatch.setattr(
            "cyris.adapters.notify.httpx.AsyncClient",
            lambda: client(transport=httpx.MockTransport(handler)),
        )
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="gemini-3-flash", input_tokens=0),
        )

        await send_discord("https://discord.com/api/webhooks/123/token", content, degraded=True)

        assert len(requests) == 1
        assert requests[0].method == "POST"
        assert str(requests[0].url) == "https://discord.com/api/webhooks/123/token"
        assert json.loads(requests[0].content)["content"].startswith("⚠️ Degraded digest")

    async def test_posts_healthy_payload_without_content(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        client = httpx.AsyncClient
        monkeypatch.setattr(
            "cyris.adapters.notify.httpx.AsyncClient",
            lambda: client(transport=httpx.MockTransport(handler)),
        )
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            usage=UsageStats(model="gemini-3-flash", input_tokens=12000, api_calls=3),
        )

        await send_discord("https://discord.com/api/webhooks/123/token", content)

        assert len(requests) == 1
        assert "content" not in json.loads(requests[0].content)

    async def test_empty_webhook_posts_nothing(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        client = httpx.AsyncClient
        monkeypatch.setattr(
            "cyris.adapters.notify.httpx.AsyncClient",
            lambda: client(transport=httpx.MockTransport(handler)),
        )
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
        )

        await send_discord("", content)

        assert requests == []


class TestSendDiscordOutcome:
    """The run summary records what became of the message; a failure is never raised."""

    @staticmethod
    def _content() -> DigestContent:
        return DigestContent(
            date="2026-10-30",
            period="evening",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
        )

    async def test_a_sent_message(self, monkeypatch):
        _discord_transport(monkeypatch, lambda request: httpx.Response(204))

        outcome = await send_discord("https://discord.com/api/webhooks/1/t", self._content())

        assert outcome == {"status": "sent"}

    async def test_no_webhook_is_skipped(self):
        assert await send_discord("", self._content()) == {"status": "skipped"}

    async def test_a_refusal_names_its_status_and_discords_message(self, monkeypatch):
        message = "Message size exceeds maximum allowed. Oversized fields: message.embeds=10833"
        _discord_transport(
            monkeypatch,
            lambda request: httpx.Response(413, json={"message": message, "code": 40005}),
        )

        outcome = await send_discord("https://discord.com/api/webhooks/1/t", self._content())

        assert outcome == {"status": "failed", "reason": f"HTTP 413: {message}"}

    async def test_a_refusal_echoing_the_webhook_keeps_its_token_out(self, monkeypatch):
        _discord_transport(
            monkeypatch,
            lambda request: httpx.Response(403, json={"message": f"Request denied: {request.url}"}),
        )

        outcome = await send_discord(
            "https://discord.com/api/webhooks/999/s3cr3t-token", self._content()
        )

        assert outcome["status"] == "failed"
        assert "s3cr3t-token" not in outcome["reason"]
        assert _MASKED in outcome["reason"]

    @pytest.mark.parametrize("body", [[], None, "Bad Gateway"])
    async def test_a_refusal_with_a_non_object_body_is_still_an_outcome(self, monkeypatch, body):
        _discord_transport(monkeypatch, lambda request: httpx.Response(502, json=body))

        outcome = await send_discord("https://discord.com/api/webhooks/1/t", self._content())

        assert outcome["status"] == "failed"
        assert outcome["reason"].startswith("HTTP 502: ")

    async def test_a_long_refusal_is_cut_to_500_characters(self, monkeypatch):
        _discord_transport(
            monkeypatch, lambda request: httpx.Response(400, json={"errors": "x" * 3000})
        )

        outcome = await send_discord("https://discord.com/api/webhooks/1/t", self._content())

        assert len(outcome["reason"]) <= len("HTTP 400: ") + 500

    async def test_an_unreachable_webhook_names_the_error_without_its_token(self, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"no route to {request.url}")

        _discord_transport(monkeypatch, handler)

        outcome = await send_discord(
            "https://discord.com/api/webhooks/999/s3cr3t-token", self._content()
        )

        assert outcome["status"] == "failed"
        assert outcome["reason"].startswith("ConnectError: no route to")
        assert "s3cr3t-token" not in outcome["reason"]
        assert _MASKED in outcome["reason"]


class TestMaskDiscordWebhookUrl:
    def test_replaces_token_keeps_id(self):
        assert (
            mask_discord_webhook_url("https://discord.com/api/webhooks/123/abcTOKEN")
            == "https://discord.com/api/webhooks/123/••••"
        )

    def test_empty_stays_empty(self):
        assert mask_discord_webhook_url("") == ""

    def test_unrecognised_is_never_echoed(self):
        assert mask_discord_webhook_url("garbage") == "••••"

    def test_token_is_not_in_result(self):
        masked = mask_discord_webhook_url("https://discord.com/api/webhooks/123/abcTOKEN")
        assert "abcTOKEN" not in masked


class TestIsMaskedWebhookUrl:
    def test_a_masked_url_is_recognised(self):
        masked = mask_discord_webhook_url("https://discord.com/api/webhooks/123/abcTOKEN")
        assert is_masked_webhook_url(masked)

    def test_a_real_url_is_not(self):
        assert not is_masked_webhook_url("https://discord.com/api/webhooks/123/abcTOKEN")


class TestParseDiscordWebhookUrl:
    def test_standard_webhook(self):
        assert parse_discord_webhook_url("https://discord.com/api/webhooks/123/abcTOKEN") == (
            "123",
            "abcTOKEN",
        )

    def test_api_versioned_webhook(self):
        assert parse_discord_webhook_url("https://discord.com/api/v10/webhooks/123/abcTOKEN") == (
            "123",
            "abcTOKEN",
        )

    def test_discordapp_host(self):
        assert parse_discord_webhook_url("https://discordapp.com/api/webhooks/123/abcTOKEN") == (
            "123",
            "abcTOKEN",
        )

    def test_foreign_host_is_rejected(self):
        assert parse_discord_webhook_url("https://example.com/api/webhooks/123/abc") is None

    def test_missing_token_is_rejected(self):
        assert parse_discord_webhook_url("https://discord.com/api/webhooks/123") is None

    def test_empty_is_rejected(self):
        assert parse_discord_webhook_url("") is None


def _discord_transport(monkeypatch, handler) -> None:
    client = httpx.AsyncClient
    monkeypatch.setattr(
        "cyris.adapters.notify.httpx.AsyncClient",
        lambda: client(transport=httpx.MockTransport(handler)),
    )


def _warning_records(caplog):
    return [
        record
        for record in caplog.records
        if record.name == "cyris.adapters.notify" and record.levelno == logging.WARNING
    ]


_ALERT = RunAlert(
    kind="run_failed",
    period="morning",
    started_at=datetime(2026, 11, 16, 0, 5, tzinfo=UTC),
    timezone="Asia/Taipei",
    language="en",
    error="B",
)
_SUBJECT = "Digest run failed: 11/16 0800 Asia/Taipei"


class TestSendDiscordAlert:
    async def test_posts_plain_content(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)
        webhook = "https://discord.com/api/webhooks/123/s3cr3t-token"

        await send_discord_alert(webhook, _ALERT)

        assert len(requests) == 1
        assert str(requests[0].url) == webhook
        assert json.loads(requests[0].content) == {"content": f"{_SUBJECT}\nB"}

    async def test_words_the_alert_in_its_language(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)
        alert = replace(_ALERT, kind="fetched_nothing", language="zh-Hant", sources=("Feed",))

        await send_discord_alert("https://discord.com/api/webhooks/123/s3cr3t-token", alert)

        assert json.loads(requests[0].content) == {
            "content": "精選沒抓到任何文章：11/16 0800 Asia/Taipei\n抓取失敗的來源：Feed"
        }

    async def test_truncates_content_to_discord_limit(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)
        text = "x" * 2500

        await send_discord_alert(
            "https://discord.com/api/webhooks/123/s3cr3t-token", replace(_ALERT, error=text)
        )

        assert len(requests) == 1
        content = json.loads(requests[0].content)["content"]
        assert content == (f"{_SUBJECT}\n" + text)[:2000]
        assert len(content) == 2000

    async def test_empty_webhook_posts_nothing(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)

        await send_discord_alert("", _ALERT)

        assert requests == []

    async def test_http_error_is_logged_not_raised(self, monkeypatch, caplog):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(404)

        _discord_transport(monkeypatch, handler)

        with caplog.at_level(logging.WARNING, logger="cyris.adapters.notify"):
            result = await send_discord_alert(
                "https://discord.com/api/webhooks/123/s3cr3t-token", _ALERT
            )

        assert result is None
        assert len(requests) == 1
        assert len(_warning_records(caplog)) == 1

    async def test_connect_error_is_logged_not_raised(self, monkeypatch, caplog):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            raise httpx.ConnectError("no route")

        _discord_transport(monkeypatch, handler)

        with caplog.at_level(logging.WARNING, logger="cyris.adapters.notify"):
            result = await send_discord_alert(
                "https://discord.com/api/webhooks/123/s3cr3t-token", _ALERT
            )

        assert result is None
        assert len(requests) == 1
        assert len(_warning_records(caplog)) == 1


_LEAK = (
    "HTTPStatusError: Client error '404 Not Found' for url "
    "'https://discord.com/api/webhooks/999/s3cr3t-token'"
)
_MASKED = "https://discord.com/api/webhooks/999/\u2022\u2022\u2022\u2022"


class TestDiscordAlertRedaction:
    async def test_body_redacts_a_token_in_the_text(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)

        await send_discord_alert(
            "https://discord.com/api/webhooks/123/s3cr3t-token", replace(_ALERT, error=_LEAK)
        )

        assert len(requests) == 1
        body = requests[0].content.decode()
        assert "s3cr3t-token" not in body
        assert _MASKED in body

    async def test_body_redacts_a_token_in_the_subject(self, monkeypatch):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(204)

        _discord_transport(monkeypatch, handler)
        # No field of today's subject can carry one; the redaction holds if a later one can.
        monkeypatch.setattr(notify, "alert_message", lambda alert: (_LEAK, "B"))

        await send_discord_alert("https://discord.com/api/webhooks/123/s3cr3t-token", _ALERT)

        assert len(requests) == 1
        body = requests[0].content.decode()
        assert "s3cr3t-token" not in body
        assert _MASKED in body

    async def test_failure_log_redacts_the_webhook_token(self, monkeypatch, caplog):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(404)

        _discord_transport(monkeypatch, handler)

        with caplog.at_level(logging.WARNING, logger="cyris.adapters.notify"):
            await send_discord_alert("https://discord.com/api/webhooks/999/s3cr3t-token", _ALERT)

        assert len(requests) == 1
        assert "404" in caplog.text
        assert _MASKED in caplog.text
        assert "s3cr3t-token" not in caplog.text


# Every block of `four_layer_issue`, one title each, in the page's order.
PAGE_ORDER = [
    "A tracked hit",
    "A long read",
    "A followed post",
    "Two reports of one event",
]


class TestEverySurfaceShowsThePagesOrder:
    """Discord and the mail (HTML and text) draw Tracking, pebble and sand in the page's order."""

    @staticmethod
    def _in_order(text: str) -> bool:
        positions = [text.index(title) for title in PAGE_ORDER]
        return positions == sorted(positions)

    def test_discord(self):
        assert self._in_order(
            "\n".join(e["description"] for e in build_discord_embeds(four_layer_issue()))
        )

    def test_mail_html(self):
        from cyris.adapters.output.email_digest import render_digest_email

        html = render_digest_email(four_layer_issue(), "https://digest.example/x")
        # After the preheader, which repeats the first pebble's title.
        assert self._in_order(html.split('<div class="wrap">', 1)[1])

    def test_mail_text(self):
        from cyris.adapters.mail import build_digest_mail

        assert self._in_order(build_digest_mail(four_layer_issue())[1])


class TestDiscordThreeLayers:
    """The embeds follow the page: Tracking, Stories and Topics, then the stats."""

    def test_the_embeds_are_tracking_stories_and_topics_then_the_stats(self):
        titles = [e["title"] for e in build_discord_embeds(four_layer_issue())]

        assert titles == ["Tracking", "Features", "Topics", "10/29"]

    def test_an_empty_layer_has_no_embed(self):
        content = four_layer_issue().model_copy(update={"news_clusters": [], "tracked_topics": []})

        titles = [e["title"] for e in build_discord_embeds(content)]

        assert titles == ["Features", "10/29"]

    def test_tracking_lists_each_hit_as_a_link_alone(self):
        (tracking, *_) = build_discord_embeds(four_layer_issue())

        assert tracking["description"] == (
            "### Tracked topic\n- [A tracked hit](https://tracked.example.test/hit)"
        )

    def test_a_pebble_is_its_title_link_and_summary(self):
        stories = build_discord_embeds(four_layer_issue())[1]

        assert stories["description"] == (
            "### [A long read](https://pebble.example.test/read)\n"
            "Why it matters.\n"
            "\n"
            "### [A followed post](https://fan.example.test/post)"
        )

    @pytest.mark.parametrize("language", ["en", "zh-Hant"])
    def test_sand_is_its_heading_and_its_whole_line_with_no_member_link(self, language):
        line = (
            "兩篇報導說的是同一件事。" * 80
            if language == "zh-Hant"
            else " ".join(["Both agree."] * 400)
        )

        topics = build_discord_embeds(topics_only_issue(language, line))[0]

        assert topics["title"] == translator(language)("layer.topics")
        assert topics["description"] == f"### Topic 0\n{line}"

    def test_the_headlines_layer_is_left_to_the_page(self):
        body = json.dumps(build_discord_embeds(four_layer_issue()))

        for text in ("One report", "A headline", "The filter's sentence."):
            assert text not in body, text

    def test_no_source_is_named(self):
        embeds = build_discord_embeds(four_layer_issue())
        text = "\n".join(e["description"] for e in embeds[:-1])

        for source in UNNAMED_SOURCES:
            assert source not in text, source
        assert "The model's cluster summary." not in text

    def test_the_payload_carries_no_webhook_url_or_token(self, monkeypatch):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/123/s3cr3t")
        content = DigestContent(
            date="2026-04-10",
            period="morning",
            sources_processed=1,
            articles_received=1,
            articles_included=1,
            filtered_headlines=[
                DigestItem(title="Row", summary="", sources=["S"], urls=["https://ex.com/row"])
            ],
        )

        body = json.dumps(build_discord_payload(content, digest_url="https://digest.example/x"))

        assert "/api/webhooks/" not in body
        assert "s3cr3t" not in body
        assert "https://digest.example/x" in body
