"""DigestPipeline - stage-based digest processing pipeline."""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, MutableMapping, Sequence
from datetime import datetime

from cyris.domain.models import (
    NO_LLM_MODEL,
    Article,
    DigestContent,
    DigestItem,
    DigestSection,
    Lane,
    ProcessResult,
    SourceConfig,
    StoryRecord,
    TopicRecord,
    TopicSummary,
    UsageStats,
)
from cyris.domain.selection import (
    digest_urls,
    layer_by_score,
    order_by_preference,
    preference_moves,
)
from cyris.domain.story_images import stamp_story_images, stamp_topic_images
from cyris.domain.topics import TopicBook
from cyris.service_layer.filtering import FilterVerdict, filter_articles, sections_by_topic
from cyris.service_layer.ports import LLMClient
from cyris.service_layer.sand_lines import write_sand_lines
from cyris.service_layer.schedule import Period
from cyris.service_layer.stage_clock import timed
from cyris.service_layer.summarize import (
    build_follow_sections,
    explain_follow_articles,
    summarize_articles,
)
from cyris.utils.timezone import now_in_timezone

logger = logging.getLogger(__name__)

PreferenceSource = Callable[
    [list[Article], list[TopicRecord]], Awaitable[Mapping[str, float] | None]
]


def _story_id(date: str, period: str, member_urls: list[str]) -> str:
    """Content-derived story id: the same member set yields the same id.

    An enumerate position would be deterministic only per run — a re-run of
    the same window that clusters differently would bind an old id to a new
    story. Hashing the sorted member URLs keys the id to the story itself.
    """
    membership = hashlib.sha1("\n".join(sorted(member_urls)).encode("utf-8")).hexdigest()[:8]
    return f"{date}-{period}-{membership}"


def _stamp_scores(items: Iterable[DigestItem], scores: Mapping[str, float]) -> None:
    """Give each item its article's score, as the filter and summarize would have, had the scores
    been known when they ran: every item they make holds one article, or none."""
    for item in items:
        item.score = scores.get(item.urls[0]) if item.urls else None


def lanes(articles: Iterable[Article]) -> tuple[list[Article], list[Article], list[Article]]:
    """`articles` split by lane, each in its own order: (skim, read, follow)."""
    articles = list(articles)
    return (
        [a for a in articles if a.source_lane == Lane.SKIM],
        [a for a in articles if a.source_lane == Lane.READ],
        [a for a in articles if a.source_lane == Lane.FOLLOW],
    )


def filter_order(articles: Iterable[Article]) -> list[Article]:
    """The order the filter reads `articles` in, so the order their pages are read in too."""
    skim, read, follow = lanes(articles)
    return [*skim, *read, *follow]


def _stamp_tags(sections: list[DigestSection], article_tags: Mapping[str, list[str]]) -> None:
    """Give each item the tags of its articles, in order, each tag once."""
    for section in sections:
        for item in section.items:
            item.tags = list(
                dict.fromkeys(tag for url in item.urls for tag in article_tags.get(url, []))
            )


class DigestPipeline:
    """Stage-based pipeline for digest articles.

    Does no IO beyond LLM calls: everything else is injected by the caller.
    """

    def __init__(
        self,
        llm: LLMClient,
        *,
        summarize_snippet_length: int,
        filter_snippet_length: int,
        featured_threshold: int,
        output_language: str,
        style_prompt: str,
        summarize_follow: bool,
    ) -> None:
        self._llm = llm
        self.summarize_snippet_length = summarize_snippet_length
        self.filter_snippet_length = filter_snippet_length
        self.featured_threshold = featured_threshold
        self.output_language = output_language
        self.style_prompt = style_prompt
        self.summarize_follow = summarize_follow

    async def process(
        self,
        articles: list[Article],
        sources: dict[str, SourceConfig],
        period: Period = "morning",
        *,
        timezone: str,
        article_scores: Mapping[str, float] | Awaitable[Mapping[str, float]] | None = None,
        article_tags: Mapping[str, list[str]] | None = None,
        preference: PreferenceSource | None = None,
        date: str | None = None,
        recent_topics: Sequence[TopicSummary] = (),
        recent_expires: Mapping[str, datetime] | None = None,
        stage_seconds: MutableMapping[str, float] | None = None,
        stage_waits: MutableMapping[str, float] | None = None,
        pages: Callable[[list[Article]], Awaitable[list[Article]]] | None = None,
        earlier_verdicts: Mapping[str, FilterVerdict] | None = None,
    ) -> ProcessResult:
        """Process articles through lane-based pipeline.

        Splits articles by lane, delegates to filter/summarize processors,
        and assembles a complete DigestContent with URL classification.

        Args:
            articles: All fetched articles.
            sources: Source configs keyed by name.
            period: Digest period ("morning" or "evening").
            timezone: IANA timezone for date formatting.
            article_scores: Each article's score by URL, or an awaitable of them, awaited once
                the filter has answered, so scoring can run beside the filter.
            article_tags: The tags scoring gave each article this run, by URL; each
                read-lane item carries its articles' tags. Read only after `article_scores`
                is awaited, so scoring may still be filling it when this starts.
            preference: Scores the articles this issue kept, by URL, given the
                issue's topics, to order the Features, the news clusters and the
                headlines; None keeps the order of the score and the model.
            date: The issue's date, YYYY-MM-DD; None means today in `timezone`.
            recent_topics: The earlier topics an article of this issue may join.
            recent_expires: When each of `recent_topics` leaves the recent list, by id;
                None means none has a vote, so the newest leaves last.
            stage_seconds: Takes the seconds of each stage that runs: filter, sand_line,
                summarize, explain and preference. Added to as each stage ends or raises.
                Summarize runs beside the filter and sand_line, so these can add up to more
                than the time `process` takes.
            stage_waits: Takes the seconds this waited for what ran beside it: summarize,
                scoring when `article_scores` is an awaitable, and `lengthen`, the
                waits on `pages` of the filter and of the steps after it.
            pages: Each article on its text for this run (`ArticlePages`), awaited where it is
                first read: each filter batch its own, summarize the read lane, and every
                later step the whole issue. None means `articles` already hold that text.
            earlier_verdicts: The filter's verdicts from a pass before this run, by URL; it is
                sent only the other articles. None sends it every article.

        Returns:
            ProcessResult with content and URL classification.
        """
        seconds = stage_seconds if stage_seconds is not None else {}
        waits = stage_waits if stage_waits is not None else {}
        today = date or now_in_timezone(timezone).strftime("%Y-%m-%d")
        source_names = {a.source_name for a in articles}

        if not articles:
            logger.warning("No articles to process")
            return ProcessResult(
                content=DigestContent(
                    date=today,
                    period=period,
                    sources_processed=0,
                    articles_received=0,
                    articles_included=0,
                    output_language=self.output_language,
                ),
                accepted_urls=[],
                rejected_urls=[],
            )

        skim_lane, read_lane, follow_lane = lanes(articles)

        logger.info(
            "Processing %d articles: %d skim, %d read, %d follow",
            len(articles),
            len(skim_lane),
            len(read_lane),
            len(follow_lane),
        )

        usage = UsageStats(
            model=self._llm.model if self._llm else NO_LLM_MODEL,
            fell_back_to_excerpts=self._llm is None,
        )

        topics = TopicBook(recent_topics, date=today, period=period, expires=recent_expires)

        async def summarize() -> list[DigestSection]:
            with timed(seconds, "summarize"):
                return await summarize_articles(
                    read_lane if pages is None else await pages(read_lane),
                    self._llm,
                    usage=usage,
                    snippet_length=self.summarize_snippet_length,
                    output_language=self.output_language,
                    style_prompt=self.style_prompt,
                )

        filter_pages = None
        if pages is not None:

            async def filter_pages(batch: list[Article]) -> list[Article]:
                with timed(waits, "lengthen"):
                    return await pages(batch)

        # Beside the filter: it reads the read lane alone, and none of the filter's answer.
        summarizing = asyncio.create_task(summarize())
        try:
            # Every lane, since every article needs a topic; only the skim lane can be left out.
            with timed(seconds, "filter"):
                filtered = await filter_articles(
                    filter_order(articles),
                    self._llm,
                    usage=usage,
                    topics=topics,
                    filter_snippet_length=self.filter_snippet_length,
                    output_language=self.output_language,
                    style_prompt=self.style_prompt,
                    pages=filter_pages,
                    earlier=earlier_verdicts,
                )
            if pages is not None:
                # The filter waited on the pages of what it was sent, so this waits only on those
                # an earlier verdict stands for: from here on every step reads each article's
                # text for this run.
                with timed(waits, "lengthen"):
                    articles = await pages(articles)
                skim_lane, read_lane, follow_lane = lanes(articles)
            if isinstance(article_scores, Awaitable):
                with timed(waits, "scoring"):
                    scores = await article_scores
            else:
                scores = article_scores or {}
            _stamp_scores(filtered, scores)
            news_clusters, headlines = sections_by_topic(filtered, topics, skim_lane, scores)
            for article in (*read_lane, *follow_lane):
                topics.ensure(article.url, article.title)
            with timed(seconds, "sand_line"):
                sand_lines = await write_sand_lines(
                    news_clusters,
                    self._llm,
                    usage,
                    output_language=self.output_language,
                    style_prompt=self.style_prompt,
                )
            with timed(waits, "summarize"):
                summaries = await summarizing
        finally:
            # A no-op once it has answered; gathered either way, so an error it raised while
            # something else raised is retrieved, not left for asyncio to log.
            summarizing.cancel()
            await asyncio.gather(summarizing, return_exceptions=True)
        _stamp_scores((item for section in summaries for item in section.items), scores)

        # Follow lane: grouped by source, never scored or filtered; explained only when
        # the reader asked for it.
        explanations = None
        if self.summarize_follow and self._llm is not None and follow_lane:
            with timed(seconds, "explain"):
                explanations = await explain_follow_articles(
                    follow_lane,
                    self._llm,
                    usage=usage,
                    snippet_length=self.summarize_snippet_length,
                    output_language=self.output_language,
                    style_prompt=self.style_prompt,
                )
        follow_sections = build_follow_sections(follow_lane, explanations)

        _stamp_tags(summaries, article_tags or {})

        cost = usage.estimated_cost
        logger.info(
            "API usage: %d calls, %d input + %d output tokens, %s",
            usage.api_calls,
            usage.input_tokens,
            usage.output_tokens,
            f"~${cost:.4f}" if cost is not None else f"cost unknown for {usage.model}",
        )

        # Rejected is the filter's verdict: what it kept is shown.
        filter_urls = {a.url for a in skim_lane}
        accepted_filter_urls = set()
        for item in filtered:
            accepted_filter_urls.update(item.urls)
        for cluster in news_clusters:
            for item in cluster.items:
                accepted_filter_urls.update(item.urls)
        rejected_urls = list(filter_urls - accepted_filter_urls)

        # The section takes the same id the record persists — computed once, so the
        # rendered data-story-id and the D1 row can never drift apart.
        story_records = []
        for section in news_clusters:
            member_urls = [url for item in section.items for url in item.urls]
            section.story_id = _story_id(today, period, member_urls)
            story_records.append(
                StoryRecord(
                    id=section.story_id,
                    heading=section.heading,
                    urls=member_urls,
                )
            )

        content = DigestContent(
            date=today,
            period=period,
            sources_processed=len(source_names),
            articles_received=len(articles),
            articles_included=0,
            usage=usage,
            news_clusters=news_clusters,
            thematic_summaries=summaries,
            filtered_headlines=headlines,
            fan_sections=follow_sections,
            output_language=self.output_language,
        )

        laid_out = layer_by_score(content, featured_threshold=self.featured_threshold)
        issue_topics = topics.records(digest_urls(laid_out))
        scores = None
        if preference is not None:
            by_url = {a.url: a for a in articles}
            kept_urls = dict.fromkeys(
                url
                for entry in (
                    *laid_out.filtered_headlines,
                    *(item for section in laid_out.featured_articles[1:] for item in section.items),
                    # Every member, not one per cluster: a cluster is ordered by its
                    # best member's preference, and which that is is not known yet.
                    *(item for section in laid_out.news_clusters for item in section.items),
                )
                for url in entry.urls
            )
            with timed(seconds, "preference"):
                scores = await preference(
                    [by_url[u] for u in kept_urls if u in by_url], issue_topics
                )
        content = order_by_preference(laid_out, scores)
        moves = None if scores is None else preference_moves(laid_out, content)
        # Stories show a picture, on the sections `layer_by_lane` makes pebbles of, and
        # so do Topics, each from its members; Headlines never do.
        stamp_story_images(
            (
                *content.featured_articles,
                *content.thematic_summaries,
                *content.fan_sections,
            ),
            articles,
        )
        stamp_topic_images(content.news_clusters, articles)
        # Accepted means shown in this issue. What the summarizer left out of every
        # section stays pending for the next run in the window.
        accepted_urls = list(digest_urls(content))
        # Counted as the page shows them: a topic of three reports is three articles.
        content.articles_included = len(accepted_urls)

        return ProcessResult(
            content=content,
            accepted_urls=accepted_urls,
            rejected_urls=rejected_urls,
            story_records=story_records,
            topics=issue_topics,
            preference_moves=moves,
            sand_lines=sand_lines,
        )
