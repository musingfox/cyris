"""What a run does beside its main path leaves the issue a sequential run makes.

Scoring and summarize run beside the filter; the teasers' pages are read beside scoring, vote
similarity and the holds.
"""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import TEST_SETTINGS, pipeline_settings
from test_run_digest import FakeSource, make_deps

from cyris.adapters.llm_timing import TimedLLM
from cyris.domain.models import Article, Lane
from cyris.service_layer.digest_pipeline import DigestPipeline
from cyris.service_layer.ports import LLMResponse
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration

# The JSON key each system prompt asks the model to answer under (service_layer/prompts.py).
PROMPT_KINDS = (
    ("scoring", '"scores"'),
    ("filter", '"selected"'),
    ("summarize", '"sections"'),
    ("sand_line", '"lines"'),
)

ANSWERS = {
    "scoring": json.dumps(
        {
            "scores": [
                {"id": 0, "score": 85, "language": "en", "tags": ["ai"]},
                {"id": 1, "score": 85, "language": "en", "tags": ["ai"]},
            ]
        }
    ),
    "filter": json.dumps(
        {"selected": [{"id": 0, "title": "Kept", "source": "Wire", "topic_name": "Chips"}]}
    ),
    "sand_line": json.dumps({"lines": {}}),
    "summarize": json.dumps(
        {
            "sections": [
                {"heading": "H", "summary": "S", "article_ids": [0], "summaries": {"0": "Own"}}
            ]
        }
    ),
}

# Enough turns of the loop for the run to reach its next model call while one is in flight.
YIELDS = 50


class RoutedLLM:
    """Answers each prompt by its kind, so no answer depends on the order of the calls.

    Each call hands the loop `yields` turns before it answers, so a call made beside it can
    start; a kind in `hang` never answers. `events` records each start and end, in order.
    """

    def __init__(self, *, yields: int = YIELDS, hang: frozenset[str] = frozenset()) -> None:
        self.model = "test-model"
        self.events: list[tuple[str, str]] = []
        self.prompts: dict[str, list[str]] = {}
        self.cancelled: list[str] = []
        self._yields = yields
        self._hang = hang

    async def complete(self, prompt, *, system=None, max_tokens=None, temperature=None):
        kind = next((k for k, key in PROMPT_KINDS if key in (system or "")), "other")
        self.events.append(("start", kind))
        self.prompts.setdefault(kind, []).append(prompt)
        try:
            if kind in self._hang:
                await asyncio.Event().wait()
            for _ in range(self._yields):
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            self.cancelled.append(kind)
            raise
        self.events.append(("end", kind))
        return LLMResponse(text=ANSWERS.get(kind, "{}"), input_tokens=500, output_tokens=100)

    def started(self, kind: str) -> bool:
        return ("start", kind) in self.events

    def started_during(self, running: str, kind: str) -> bool:
        """Whether a `kind` call started while a `running` call had not yet answered."""
        open_calls = 0
        for event, which in self.events:
            if which == running:
                open_calls += 1 if event == "start" else -1
            elif which == kind and event == "start" and open_calls:
                return True
        return False


def _articles() -> list[Article]:
    published = datetime.now(UTC) - timedelta(hours=1)
    return [
        Article(
            id=1,
            title="Chip plant opens",
            url="https://example.com/chips",
            content="A chip plant opened.",
            published_at=published,
            source_name="Wire",
            source_lane=Lane.SKIM,
            source_tags=["tech"],
        ),
        Article(
            id=2,
            title="Enterprise AI Adoption",
            url="https://example.com/ai",
            content="Enterprises accelerate AI adoption.",
            published_at=published,
            source_name="TechSource",
            source_lane=Lane.READ,
            source_tags=["tech"],
        ),
    ]


async def test_summarize_starts_while_the_filter_is_still_answering() -> None:
    llm = RoutedLLM()

    await DigestPipeline(llm, **pipeline_settings()).process(
        _articles(), {}, timezone=TEST_SETTINGS["general.timezone"]
    )

    assert llm.started_during("filter", "summarize")


async def test_the_scores_are_awaited_only_once_the_filter_answered_and_still_reach_the_issue() -> (
    None
):
    llm = RoutedLLM()
    filter_answered_first: list[bool] = []

    async def late_scores() -> dict[str, float]:
        filter_answered_first.append(("end", "filter") in llm.events)
        return {"https://example.com/chips": 77.0, "https://example.com/ai": 85.0}

    result = await DigestPipeline(llm, **pipeline_settings()).process(
        _articles(), {}, timezone=TEST_SETTINGS["general.timezone"], article_scores=late_scores()
    )

    assert filter_answered_first == [True]
    content = result.content
    assert [item.score for item in content.filtered_headlines] == [77.0]
    assert [item.score for s in content.featured_articles for item in s.items] == [85.0]


def _run_deps(tmp_path: Path, llm):
    contents: list = []
    deps, _ = make_deps(tmp_path, llm, FakeSource(_articles()), discord_contents=contents)
    recorded: list[dict] = []
    return replace(deps, record_run=recorded.append), contents, recorded


async def test_scoring_is_still_answering_when_the_filter_starts(tmp_path: Path) -> None:
    llm = RoutedLLM()
    deps, _, _ = _run_deps(tmp_path, llm)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert llm.started_during("scoring", "filter")


async def test_the_same_answers_make_the_same_issue_whether_the_calls_overlap_or_not(
    tmp_path: Path,
) -> None:
    async def issue(llm, where: str):
        deps, contents, _ = _run_deps(tmp_path / where, llm)
        await run_digest(deps, RunOptions(date="2026-12-08"))
        [content] = contents
        return content.model_dump(exclude={"started_at"})

    one_at_a_time = await issue(RoutedLLM(yields=0), "sequential")
    overlapping = await issue(RoutedLLM(), "overlapping")

    assert overlapping == one_at_a_time
    assert overlapping["featured_articles"][0]["items"][0]["score"] == 85.0
    assert overlapping["featured_articles"][0]["items"][0]["tags"] == ["ai"]


async def test_scoring_that_fails_beside_the_filter_still_publishes_a_degraded_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ANSWERS, "scoring", "not json")
    deps, contents, recorded = _run_deps(tmp_path, RoutedLLM())

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    [summary] = recorded
    # What `is_degraded_run` reads; the test config chooses no provider, so `degraded` is False.
    assert summary["llm"]["fell_back_to_excerpts"] is True
    [content] = contents
    assert content.filtered_headlines


async def test_a_cancelled_run_cancels_the_scoring_and_the_filter_it_left_running(
    tmp_path: Path,
) -> None:
    llm = RoutedLLM(hang=frozenset({"scoring", "filter", "summarize"}))
    deps, _, recorded = _run_deps(tmp_path, llm)
    run = asyncio.ensure_future(run_digest(deps, RunOptions()))
    for _ in range(YIELDS * 4):
        if llm.started("scoring") and llm.started("filter"):
            break
        await asyncio.sleep(0)
    assert llm.started("scoring") and llm.started("filter")

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    assert {"scoring", "filter"} <= set(llm.cancelled)
    left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert left == []
    [summary] = recorded
    assert "scoring" in summary["stage_seconds"]


async def test_a_run_with_every_article_held_still_stores_its_scores(tmp_path: Path) -> None:
    deps, _, recorded = _run_deps(tmp_path, RoutedLLM())
    deps.cfg.app.vote_similarity.enabled = True

    class HoldAll:
        def active(self, at):
            return {a.url: object() for a in _articles()}

    deps = replace(deps, suppressions=HoldAll())

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_pending"
    stored = deps.store.get_by_urls([a.url for a in _articles()])
    assert [a.score for a in stored] == [85.0, 85.0]


async def test_the_summary_says_what_ran_beside_the_run_and_which_stage_made_each_call(
    tmp_path: Path,
) -> None:
    timed = TimedLLM(RoutedLLM())
    deps, _, recorded = _run_deps(tmp_path, timed)
    deps = replace(deps, llm_timings=timed.timings)

    await run_digest(deps, RunOptions())

    [summary] = recorded
    assert {"scoring", "summarize"} <= set(summary["stage_waits"])
    # One article a topic, so no sand and no sand line call.
    assert {call["stage"] for call in summary["llm_timings"]} == {"scoring", "filter", "summarize"}


def _reading_pages(llm: RoutedLLM, *, hang: bool = False):
    """A `lengthen_articles` that puts PAGE BODY before each text, noting its start and end among
    the model calls; it takes as many turns of the loop as a model call, or never ends."""
    handed: list[list[str]] = []

    async def lengthen(articles, *, summarize_snippet_length):
        handed.append([a.url for a in articles])
        llm.events.append(("start", "lengthen"))
        try:
            if hang:
                await asyncio.Event().wait()
            for _ in range(YIELDS):
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            llm.cancelled.append("lengthen")
            raise
        llm.events.append(("end", "lengthen"))
        return [a.model_copy(update={"content": f"PAGE BODY {a.content}"}) for a in articles]

    return lengthen, handed


async def test_the_pages_are_still_being_read_when_scoring_starts(tmp_path: Path) -> None:
    llm = RoutedLLM()
    lengthen, _ = _reading_pages(llm)
    deps, _, recorded = _run_deps(tmp_path, llm)
    deps = replace(deps, lengthen_articles=lengthen)

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert llm.started_during("lengthen", "scoring")
    # Waited for before the filter: the filter and summarize read the page, scoring the feed.
    assert all("PAGE BODY" in prompt for prompt in llm.prompts["filter"] + llm.prompts["summarize"])
    assert all("PAGE BODY" not in prompt for prompt in llm.prompts["scoring"])
    [summary] = recorded
    assert "lengthen" in summary["stage_waits"]


async def test_a_held_article_has_its_page_read_and_stays_out_of_the_issue(tmp_path: Path) -> None:
    llm = RoutedLLM()
    lengthen, handed = _reading_pages(llm)
    deps, contents, _ = _run_deps(tmp_path, llm)
    deps.cfg.app.vote_similarity.enabled = True

    class HoldChips:
        def active(self, at):
            return {"https://example.com/chips": object()}

    deps = replace(deps, lengthen_articles=lengthen, suppressions=HoldChips())

    await run_digest(deps, RunOptions())

    assert sorted(handed[0]) == ["https://example.com/ai", "https://example.com/chips"]
    [content] = contents
    assert "https://example.com/chips" not in {
        url
        for section in (*content.featured_articles, *content.news_clusters)
        for item in section.items
        for url in item.urls
    } | {url for item in content.filtered_headlines for url in item.urls}
    assert all("Chip plant" not in prompt for prompt in llm.prompts["filter"])


async def test_a_run_with_every_article_held_cancels_the_pages_it_was_reading(
    tmp_path: Path,
) -> None:
    llm = RoutedLLM()
    lengthen, _ = _reading_pages(llm, hang=True)
    deps, _, _ = _run_deps(tmp_path, llm)
    deps.cfg.app.vote_similarity.enabled = True

    class HoldAll:
        def active(self, at):
            return {a.url: object() for a in _articles()}

    deps = replace(deps, lengthen_articles=lengthen, suppressions=HoldAll())

    report = await run_digest(deps, RunOptions())

    assert report.status == "no_pending"
    assert llm.cancelled == ["lengthen"]
    left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert left == []
