"""An early pass: the filter's verdicts on what has arrived, kept for the issue that comes next.

The filter's batches run one after another, so they are most of a run's time. Taken before the
issue's hour, their verdicts stand in the run (`filter_articles`' `earlier`), which asks only
about the articles that came since. The run needs none of it: with no early pass, or one it
cannot use, it judges the whole issue as it always did.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel

from cyris.domain.models import Article, ArticleState, Lane, TopicSummary, UsageStats
from cyris.domain.topics import TopicBook
from cyris.service_layer.digest_pipeline import filter_order
from cyris.service_layer.fetching import fetch_all_articles, of_kept_sources
from cyris.service_layer.filtering import FilterVerdict, filter_articles
from cyris.service_layer.run_digest import newest_articles, reading_pages
from cyris.service_layer.schedule import Period
from cyris.service_layer.topic_order import recent_topic_list

if TYPE_CHECKING:
    from cyris.bootstrap import Deps

logger = logging.getLogger(__name__)

# The whole pass, its fetch included; what its finished batches answered is kept.
# grade A: under the run container's 15-minute inactivity cap, and a pass started an hour before
# the issue ends 48 minutes before it.
PREFILTER_SECONDS = 12 * 60


class EarlyVerdict(BaseModel):
    """One article's verdict, with the lane it was judged in: a `read` or `follow` article's holds
    no headline, which on the skim lane would read as rejected."""

    lane: Lane
    verdict: FilterVerdict


class EarlyPass(BaseModel):
    """What one early pass answered, by URL, and what it spent."""

    verdicts: dict[str, EarlyVerdict]
    usage: UsageStats
    # Taken under other settings or by another build, so its verdicts are not this run's.
    stale: bool = False

    def standing(self, articles: list[Article]) -> dict[str, FilterVerdict]:
        """The verdicts that stand for `articles`: those judged in the lane they are in now."""
        return {
            a.url: early.verdict
            for a in articles
            if (early := self.verdicts.get(a.url)) is not None and early.lane == a.source_lane
        }


@dataclass
class PrefilterReport:
    status: str  # "ok" | "timed_out" | "no_llm" | "no_articles"
    articles: int = 0
    verdicts: int = 0


async def prefilter(deps: "Deps", period: Period, date: str) -> PrefilterReport:
    """Judge what the issue of `date` and `period` would hold now, and keep the verdicts.

    Writes the early pass and nothing else: no article, state, score, topic or run record. A pass
    cut short, by its time limit or a SIGTERM, keeps what its finished batches answered.
    """
    started = time.monotonic()
    started_at = datetime.now(UTC)
    summary: dict = {
        "event": "prefilter_summary",
        "status": "error",
        "date": date,
        "period": period,
        "stage_seconds": {},
    }
    report = PrefilterReport(status="ok")
    usage = UsageStats(model=deps.llm.model if deps.llm else "")
    answered: dict[str, FilterVerdict] = {}
    articles: list[Article] = []
    try:
        if deps.llm is None or deps.early_verdicts is None:
            report.status = "no_llm"
        else:
            try:
                async with asyncio.timeout(PREFILTER_SECONDS):
                    articles = await _arrived(deps, started_at)
                    if articles:
                        await _judge(
                            deps, articles, period, date, started_at, usage, answered, summary
                        )
                    else:
                        report.status = "no_articles"
            except TimeoutError:
                report.status = "timed_out"
        summary["status"] = report.status
    except asyncio.CancelledError:
        summary["status"] = "cancelled"
        raise
    finally:
        report.articles, report.verdicts = len(articles), len(answered)
        summary |= {
            "articles": report.articles,
            "verdicts": report.verdicts,
            "wall_seconds": round(time.monotonic() - started, 2),
            "llm": usage.model_dump(),
        }
        try:
            # A pass that spent and answered nothing is kept too, so the issue counts its cost.
            if answered or usage.api_calls:
                lanes = {a.url: a.source_lane for a in articles}
                deps.early_verdicts.save(
                    date,
                    period,
                    EarlyPass(
                        verdicts={
                            url: EarlyVerdict(lane=lanes[url], verdict=verdict)
                            for url, verdict in answered.items()
                        },
                        usage=usage,
                    ),
                )
        except Exception:
            summary["status"] = "save_failed"
            raise
        finally:
            logger.info("prefilter_summary %s", json.dumps(summary, ensure_ascii=False))
    return report


async def _arrived(deps: "Deps", now: datetime) -> list[Article]:
    """What a run now would hand the filter, short of the votes it would ask about: the window's
    pending rows and what the feeds hold that the store does not."""
    cfg = deps.cfg
    window_start = now - timedelta(hours=cfg.app.general.digest_window_hours)
    fetched, failed = await fetch_all_articles(
        fetch_sources=deps.fetch_sources, after=window_start, before=now, sources=cfg.sources
    )
    if failed:
        logger.warning("Fetch failed for: %s", ", ".join(failed))
    pending = deps.store.load_by_time_range(
        start=window_start, end=now, state_filter=ArticleState.PENDING
    )
    # A stored article that is not pending in the window is not this issue's, as in the run.
    known = {a.url for a in deps.store.get_by_urls([a.url for a in fetched])} if fetched else set()
    pending = of_kept_sources(pending, fetched, cfg.sources)
    articles = [a.to_article() for a in pending] + [a for a in fetched if a.url not in known]
    if cfg.app.vote_similarity.enabled and deps.suppressions is not None:
        try:
            held = deps.suppressions.active(now.isoformat(timespec="seconds"))
        except Exception as e:
            logger.warning("Reading suppressions failed, held articles are judged too: %s", e)
        else:
            articles = [a for a in articles if a.url not in held]
    return newest_articles(articles, cfg.app.digest.max_articles_per_digest)


async def _judge(
    deps: "Deps",
    articles: list[Article],
    period: Period,
    date: str,
    now: datetime,
    usage: UsageStats,
    answered: dict[str, FilterVerdict],
    summary: dict,
) -> None:
    digest = deps.cfg.app.digest
    recent: list[TopicSummary] = []
    expires: dict[str, datetime] = {}
    if deps.topic_store is not None:
        try:
            recent, expires = recent_topic_list(
                deps.topic_store,
                now,
                half_life_days=digest.vote_half_life_days,
                lifetime_days=digest.topic_lifetime_days,
            )
        except Exception as e:
            logger.warning("Topic store unreadable, every topic this pass opens is new: %s", e)
    async with reading_pages(deps, articles, summary) as pages:
        await filter_articles(
            filter_order(articles),
            deps.llm,
            usage=usage,
            topics=TopicBook(recent, date=date, period=period, expires=expires),
            filter_snippet_length=digest.filter_snippet_length,
            output_language=digest.output_language,
            style_prompt=digest.style_prompt,
            pages=pages,
            verdicts=answered,
        )
