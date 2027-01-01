"""An early pass over a coming issue, and the run that stands on it."""

import asyncio
import json
import logging
import os
import signal
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import httpx
import pytest
import respx
from fakes import RecordingD1, SqliteD1, insert_stored, keep_sources, make_config
from test_filter_topics import ReplayModel, Source, _article, _deps, _url
from test_ingest import FakeSource, write_config
from typer.testing import CliRunner

from cyris.adapters.fetch import article_page
from cyris.adapters.output.usage_log import append_usage_d1
from cyris.adapters.store.d1 import D1Error
from cyris.adapters.store.digest_inputs import D1DigestInputStore
from cyris.adapters.store.digests import D1DigestStore
from cyris.adapters.store.early_verdicts import D1EarlyVerdicts
from cyris.adapters.store.runs import D1RunLog
from cyris.adapters.store.suppressions import D1Suppressions
from cyris.bootstrap import build_deps, filter_fingerprint
from cyris.config import LLMProviderConfig, SourceConfig
from cyris.domain.models import ArticleState, Lane, StoredArticle
from cyris.domain.selection import digest_urls
from cyris.domain.suppression import Suppression
from cyris.entrypoints.cli import app
from cyris.service_layer import prefilter as prefilter_module
from cyris.service_layer.prefilter import PrefilterReport, prefilter
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration

DATE = "2026-10-30"
STRIKE = "Harbour strike"
STORIES = {"Strike begins": STRIKE, "Strike ends": STRIKE, "A long read": "Reading"}
RUN = RunOptions(period="evening", date=DATE)


def _wired(tmp_path: Path, model=None, *, fingerprint: str = "same", db: SqliteD1 | None = None):
    """Deps over one database, their source, and the summaries of their runs."""
    db = db or SqliteD1()
    source = Source()
    summaries: list[dict] = []
    log = D1RunLog(db, "")

    def record(summary: dict) -> None:
        summaries.append(summary)
        log.record(summary)

    deps = replace(
        _deps(tmp_path, model or ReplayModel(STORIES), source, db),
        early_verdicts=D1EarlyVerdicts(db, fingerprint),
        digest_store=D1DigestStore(db),
        digest_input_store=D1DigestInputStore(db),
        log_usage=lambda content: append_usage_d1(content, db),
        record_run=record,
    )
    keep_sources(deps.cfg, *(f"Source {lane.value}" for lane in Lane))
    return deps, source, summaries, db


def _stored_passes(db: SqliteD1) -> int:
    return db.query("SELECT COUNT(*) AS n FROM early_verdicts").rows[0]["n"]


async def _early(deps, source, *articles) -> PrefilterReport:
    source.articles = list(articles)
    return await prefilter(deps, "evening", DATE)


async def test_the_run_asks_only_about_what_came_since_and_its_issue_holds_both(tmp_path) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    early = [_article(1, "Strike begins"), _article(2, "Noise")]

    report = await _early(deps, source, *early)
    source.articles = [*early, _article(3, "Strike ends")]
    await run_digest(deps, RUN)

    assert (report.status, report.articles, report.verdicts) == ("ok", 2, 2)
    _, late_prompt = deps.llm.filter_prompts()
    assert "Strike ends" in late_prompt
    assert "Strike begins" not in late_prompt
    assert "Noise" not in late_prompt
    [cluster] = deps.digest_store.load(DATE, "evening").content.news_clusters
    assert {url for item in cluster.items for url in item.urls} == {_url(1), _url(3)}
    rejected = deps.store.get_by_urls([_url(2)])[0]
    assert rejected.state == ArticleState.REJECTED
    assert summaries[-1]["early_verdicts"]["stored"] == 2
    assert summaries[-1]["early_verdicts"]["used"] == 2
    assert summaries[-1]["early_verdicts"]["skipped_reason"] is None
    assert summaries[-1]["degraded"] is False
    assert _stored_passes(db) == 0


async def test_the_issue_counts_the_early_pass_once(tmp_path) -> None:
    deps, source, _, db = _wired(tmp_path)

    await _early(deps, source, _article(1, "Strike begins"))
    source.articles.append(_article(2, "Strike ends"))
    await run_digest(deps, RUN)

    [row] = db.query("SELECT api_calls, input_tokens FROM usage_log").rows
    assert row["api_calls"] == len(deps.llm.calls)
    assert row["input_tokens"] == 500 * len(deps.llm.calls)


async def test_the_early_pass_writes_its_verdicts_and_nothing_else(tmp_path) -> None:
    db = RecordingD1()
    deps, source, _, _ = _wired(tmp_path, db=db)
    deps.store.save([_article(1, "Strike begins")])
    db.statements.clear()

    await _early(deps, source, _article(2, "Strike ends"))

    assert db.written_tables() == {"early_verdicts"}


async def test_a_new_pass_leaves_only_itself_stored(tmp_path) -> None:
    deps, source, _, db = _wired(tmp_path)
    source.articles = [_article(1, "Strike begins")]

    await prefilter(deps, "morning", DATE)
    await prefilter(deps, "evening", DATE)

    [row] = db.query("SELECT date, period FROM early_verdicts").rows
    assert (row["date"], row["period"]) == (DATE, "evening")


async def test_the_pass_judges_what_the_run_would_and_no_held_or_settled_article(tmp_path) -> None:
    deps, source, _, db = _wired(tmp_path)
    deps = replace(deps, suppressions=D1Suppressions(db, "m"))
    deps.cfg.app.vote_similarity.enabled = True
    now = datetime.now(UTC)
    accepted = StoredArticle.from_article(_article(2, "Accepted"), now - timedelta(hours=1))
    insert_stored(
        db,
        [
            StoredArticle.from_article(_article(1, "Pending"), now - timedelta(hours=1)),
            accepted.model_copy(update={"state": ArticleState.ACCEPTED}),
            StoredArticle.from_article(_article(3, "Out of window"), now - timedelta(days=9)),
            StoredArticle.from_article(_article(4, "Held"), now - timedelta(hours=1)),
        ],
    )
    hold = Suppression(
        candidate_url=_url(4),
        nearest_down_url=_url(9),
        down_cosine=0.9,
        up_cosine=None,
        outlier_score=1.0,
        until=(now + timedelta(days=1)).isoformat(timespec="seconds"),
    )
    deps.suppressions.record(now.isoformat(timespec="seconds"), "morning", [hold])

    fetched = [
        _article(1, "Pending, as the feed has it now"),
        _article(2, "Accepted"),
        _article(3, "Out of window"),
        _article(5, "New"),
    ]
    report = await _early(deps, source, *fetched)

    [prompt] = deps.llm.filter_prompts()
    assert report.articles == 2
    assert "Pending" in prompt
    assert "New" in prompt
    assert not any(
        title in prompt for title in ("as the feed has it", "Accepted", "Out of window", "Held")
    )


async def test_the_pass_reads_article_pages_and_is_offered_the_recent_topics(tmp_path) -> None:
    deps, source, _, _ = _wired(tmp_path)
    source.articles = [_article(1, "Strike begins")]
    await run_digest(deps, RunOptions(period="morning", date=DATE))

    class Pages:
        seconds = gave_up = error = None

        async def __call__(self, articles):
            return [a.model_copy(update={"content": "The whole page."}) for a in articles]

    @asynccontextmanager
    async def read_pages(articles, *, summarize_snippet_length):
        yield Pages()

    await _early(replace(deps, read_pages=read_pages), source, _article(2, "Strike ends"))

    prompt = deps.llm.filter_prompts()[-1]
    assert "The whole page." in prompt
    assert f"0: {STRIKE}" in prompt


async def test_the_run_reads_no_page_of_an_article_rejected_early(tmp_path) -> None:
    feed = SourceConfig(name="Feed", url="https://example.com/feed")
    deps, source, _, _ = _wired(tmp_path, ReplayModel(STORIES | {"Letter": "Club"}))
    early = [
        _article(1, "Strike begins", source_name="Feed"),
        _article(2, "Noise", source_name="Feed"),
        # Kept for their lane, whatever the filter says: an early verdict on them holds no item.
        _article(3, "A long read", Lane.READ, source_name="Feed"),
        _article(4, "Letter", Lane.FOLLOW, source_name="Feed"),
    ]
    await _early(deps, source, *early)
    source.articles = [*early, _article(5, "Strike ends", source_name="Feed")]
    text = " ".join(f"Sentence {n} of the whole page." for n in range(60))
    page = httpx.Response(
        200,
        text=f"<html><body><article><p>{text}</p></article></body></html>",
        headers={"Content-Type": "text/html"},
    )

    async with respx.mock:
        route = respx.get(url__startswith="https://example.com/").mock(return_value=page)
        await run_digest(
            replace(deps, read_pages=partial(article_page.read_pages, sources={"Feed": feed})), RUN
        )

    assert route.call_count == 4
    assert {str(call.request.url) for call in route.calls} == {_url(n) for n in (1, 3, 4, 5)}
    content = deps.digest_store.load(DATE, "evening").content
    assert digest_urls(content) == {_url(n) for n in (1, 3, 4, 5)}
    [cluster] = content.news_clusters
    assert all(member.summary.startswith("Sentence 0") for member in cluster.members)


async def test_a_wait_on_a_page_after_the_filter_is_the_runs_lengthen_wait(tmp_path) -> None:
    deps, source, summaries, _ = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))

    class SlowPages:
        seconds = gave_up = error = None

        async def __call__(self, articles):
            await asyncio.sleep(0.2 if articles else 0)
            return articles

    @asynccontextmanager
    async def read_pages(articles, *, summarize_snippet_length):
        yield SlowPages()

    await run_digest(replace(deps, read_pages=read_pages), RUN)

    assert len(deps.llm.filter_prompts()) == 1
    assert summaries[-1]["stage_waits"]["lengthen"] >= 0.2


async def test_the_pass_judges_no_more_than_an_issue_takes(tmp_path) -> None:
    deps, source, _, _ = _wired(tmp_path)
    deps.cfg.app.digest.max_articles_per_digest = 2
    now = datetime.now(UTC)
    articles = [_article(n, published_at=now - timedelta(hours=n)) for n in (3, 1, 2)]

    await _early(deps, source, *articles)

    assert set(deps.early_verdicts.load(DATE, "evening").verdicts) == {_url(1), _url(2)}


class _Undeletable(D1EarlyVerdicts):
    def delete(self, date, period):
        raise D1Error("no answer")


async def test_a_pass_that_cannot_be_deleted_costs_the_issue_nothing(tmp_path) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))

    report = await run_digest(replace(deps, early_verdicts=_Undeletable(db, "same")), RUN)

    assert report.status == "ok"
    assert summaries[-1]["early_verdicts"]["used"] == 1
    assert deps.store.get_by_urls([_url(1)])[0].state == ArticleState.ACCEPTED


async def test_an_issue_that_was_not_stored_leaves_the_pass(tmp_path) -> None:
    class Unsaved(D1DigestStore):
        def save(self, *args, **kwargs):
            raise D1Error("no answer")

    deps, source, _, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))

    await run_digest(replace(deps, digest_store=Unsaved(db)), RUN)

    assert _stored_passes(db) == 1


async def test_a_dry_run_stands_on_the_pass_and_leaves_it(tmp_path) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    deps.store.save([_article(1, "Strike begins")])
    await _early(deps, source)

    await run_digest(deps, replace(RUN, dry_run=True))

    assert summaries[-1]["early_verdicts"]["used"] == 1
    assert len(deps.llm.filter_prompts()) == 1
    assert _stored_passes(db) == 1


async def test_a_catch_up_with_no_saved_issue_stands_on_the_pass(tmp_path) -> None:
    deps, source, _, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))

    await run_digest(deps, replace(RUN, catch_up=True))

    assert len(deps.llm.filter_prompts()) == 1
    assert _stored_passes(db) == 0


async def test_a_catch_up_of_a_saved_issue_asks_nothing_and_leaves_the_pass(tmp_path) -> None:
    deps, source, _, db = _wired(tmp_path)
    source.articles = [_article(1, "Strike begins")]
    await run_digest(deps, RUN)
    await _early(deps, source, _article(2, "Strike ends"))
    calls = len(deps.llm.calls)

    await run_digest(deps, replace(RUN, catch_up=True))

    assert len(deps.llm.calls) == calls
    assert _stored_passes(db) == 1


@pytest.mark.parametrize(
    "options",
    [replace(RUN, force=True), RunOptions(period="evening", rerun_of=DATE)],
    ids=["force", "rerun"],
)
async def test_a_run_asked_to_judge_again_takes_no_early_verdict(tmp_path, options) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    deps.store.save([_article(1, "Strike begins")])
    deps.digest_input_store.save(DATE, "evening", [_url(1)])
    await _early(deps, source)

    await run_digest(deps, options)

    assert len(deps.llm.filter_prompts()) == 2
    assert "early_verdicts" not in summaries[-1]
    assert _stored_passes(db) == 1


async def test_a_run_with_no_model_lists_excerpts_and_leaves_the_pass(tmp_path) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"), _article(2, "Noise"))

    await run_digest(replace(deps, llm=None), RUN)

    assert "early_verdicts" not in summaries[-1]
    assert digest_urls(deps.digest_store.load(DATE, "evening").content) == {_url(1), _url(2)}
    assert _stored_passes(db) == 1


class _Unreadable(D1EarlyVerdicts):
    def load(self, date, period):
        raise D1Error("no answer")


@pytest.mark.parametrize(
    ("at_the_run", "reason", "left"),
    [
        (lambda db: D1EarlyVerdicts(db, "changed"), "stale", 0),
        (lambda db: _Unreadable(db, "same"), "read_failed", 1),
    ],
    ids=["other-settings", "unreadable"],
)
async def test_a_pass_the_run_cannot_use_costs_it_nothing(
    tmp_path, at_the_run, reason, left
) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))

    report = await run_digest(replace(deps, early_verdicts=at_the_run(db)), RUN)

    assert report.status == "ok"
    assert len(deps.llm.filter_prompts()) == 2
    assert summaries[-1]["early_verdicts"]["skipped_reason"] == reason
    assert summaries[-1]["early_verdicts"]["used"] == 0
    assert summaries[-1]["degraded"] is False
    assert _stored_passes(db) == left


async def test_a_run_with_no_early_pass_judges_everything(tmp_path) -> None:
    deps, source, summaries, _ = _wired(tmp_path)
    source.articles = [_article(1, "Strike begins")]

    await run_digest(deps, RUN)

    assert len(deps.llm.filter_prompts()) == 1
    assert summaries[-1]["early_verdicts"]["skipped_reason"] == "none_stored"


async def test_an_article_whose_lane_changed_is_judged_again(tmp_path) -> None:
    deps, source, summaries, _ = _wired(tmp_path)
    await _early(deps, source, _article(1, "A long read", Lane.READ))

    source.articles = [_article(1, "A long read", Lane.SKIM)]
    await run_digest(deps, RUN)

    assert len(deps.llm.filter_prompts()) == 2
    assert summaries[-1]["early_verdicts"]["used"] == 0
    assert digest_urls(deps.digest_store.load(DATE, "evening").content) == {_url(1)}


class _FailingFirst(ReplayModel):
    """Its first filter batches get no JSON, as many times as the filter asks for one."""

    broken = True

    def _answer(self, prompt, system):
        return [] if self.broken and '"selected"' in system else super()._answer(prompt, system)


async def test_a_batch_that_fell_back_early_does_not_make_the_issue_degraded(tmp_path) -> None:
    model = _FailingFirst(STORIES)
    deps, source, summaries, db = _wired(tmp_path, model)
    await _early(deps, source, _article(1, "Strike begins"))
    model.broken = False

    await run_digest(deps, RUN)

    assert summaries[-1]["early_verdicts"]["usage"]["fell_back_to_excerpts"] is True
    assert summaries[-1]["degraded"] is False
    [row] = db.query("SELECT api_calls FROM usage_log").rows
    assert row["api_calls"] == len(model.calls)


async def test_another_models_spend_is_reported_and_not_priced_as_this_ones(tmp_path) -> None:
    deps, source, summaries, db = _wired(tmp_path)
    await _early(deps, source, _article(1, "Strike begins"))
    other = ReplayModel(STORIES)
    other.model = "another-model"

    await run_digest(
        replace(deps, llm=other, early_verdicts=D1EarlyVerdicts(db, "other-model")), RUN
    )

    [row] = db.query("SELECT api_calls FROM usage_log").rows
    assert row["api_calls"] == len(other.calls)
    assert summaries[-1]["early_verdicts"]["usage"]["api_calls"] == 1


class _StopsInItsSecondBatch(ReplayModel):
    def __init__(self) -> None:
        super().__init__({})
        self.reached = asyncio.Event()

    async def complete(self, prompt, **kwargs):
        if self.calls:
            self.reached.set()
            await asyncio.Event().wait()
        return await super().complete(prompt, **kwargs)


async def test_a_pass_out_of_time_keeps_its_finished_batches(tmp_path, monkeypatch) -> None:
    deps, source, _, _ = _wired(tmp_path, _StopsInItsSecondBatch())
    monkeypatch.setattr(prefilter_module, "PREFILTER_SECONDS", 0.5)

    report = await _early(deps, source, *(_article(n) for n in range(30)))

    assert (report.status, report.verdicts) == ("timed_out", 20)
    assert len(deps.early_verdicts.load(DATE, "evening").verdicts) == 20


async def test_a_pass_that_is_stopped_keeps_its_finished_batches(tmp_path, caplog) -> None:
    model = _StopsInItsSecondBatch()
    deps, source, _, _ = _wired(tmp_path, model)

    with caplog.at_level(logging.INFO, logger="cyris.service_layer.prefilter"):
        task = asyncio.create_task(_early(deps, source, *(_article(n) for n in range(30))))
        await model.reached.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(deps.early_verdicts.load(DATE, "evening").verdicts) == 20
    [line] = [m for m in caplog.messages if m.startswith("prefilter_summary ")]
    assert json.loads(line.split(" ", 1)[1])["status"] == "cancelled"


@pytest.mark.parametrize(("llm", "status"), [(None, "no_llm"), ("model", "no_articles")])
async def test_a_pass_with_nothing_to_ask_stores_nothing(tmp_path, llm, status) -> None:
    deps, source, _, db = _wired(tmp_path)
    if llm is None:
        deps = replace(deps, llm=None)

    report = await _early(deps, source)

    assert report.status == status
    assert _stored_passes(db) == 0


def test_the_fingerprint_moves_with_whatever_the_verdicts_depend_on(monkeypatch) -> None:
    def of(model="m", *, provider="anthropic", effort="default", **digest) -> str:
        llm = LLMProviderConfig(provider=provider, model="", reasoning_effort=effort)
        return filter_fingerprint(make_config(llm_provider=llm, digest=digest), model)

    monkeypatch.delenv("CYRIS_GIT_SHA", raising=False)
    prints = [
        of(),
        of("n"),
        of(provider="openai"),
        of(effort="low"),
        of(output_language="ja"),
        of(style_prompt="Be terse."),
        of(filter_snippet_length=123),
    ]
    assert len(set(prints)) == len(prints)
    # OpenAI's default is `low`: the effort sent is the same, so the verdicts stand.
    assert of(provider="openai") == of(provider="openai", effort="low")
    monkeypatch.setenv("CYRIS_GIT_SHA", "abc")
    assert of() != prints[0]


def _cli(tmp_path: Path, *args: str):
    config_path, sources_path = write_config(
        tmp_path, **{"llm_provider.provider": "anthropic", "llm_provider.model": "claude-haiku-5-5"}
    )
    files = ["--config", str(config_path), "--sources", str(sources_path)]
    return CliRunner().invoke(app, ["prefilter", *args, *files])


def test_the_command_reads_the_feeds_alone(tmp_path, monkeypatch) -> None:
    feeds = FakeSource([])
    seen = []

    async def fake_prefilter(deps, period, date) -> PrefilterReport:
        seen.append((deps.fetch_sources, deps.early_verdicts, deps.read_pages, period, date))
        return PrefilterReport(status="ok")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("cyris.bootstrap.build_rss_source", lambda *a, **k: feeds)
    monkeypatch.setattr("cyris.service_layer.prefilter.prefilter", fake_prefilter)

    result = _cli(tmp_path, "--period", "evening", "--date", DATE)

    assert result.exit_code == 0, result.output
    [(sources, early_verdicts, read_pages, period, date)] = seen
    assert sources == [feeds]
    assert isinstance(early_verdicts, D1EarlyVerdicts)
    assert read_pages is not None
    assert (period, date) == ("evening", DATE)


def test_a_sigterm_unwinds_the_command_and_exits_143(tmp_path, monkeypatch) -> None:
    unwound = []

    async def stopped(deps, period, date) -> PrefilterReport:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(30)
        finally:
            unwound.append(True)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("cyris.service_layer.prefilter.prefilter", stopped)

    result = _cli(tmp_path, "--period", "evening", "--date", DATE)

    assert result.exit_code == 143
    assert unwound == [True]


@pytest.mark.parametrize(
    "args",
    [("--period", "noon", "--date", DATE), ("--period", "evening", "--date", "2026-13-01")],
    ids=["period", "date"],
)
def test_the_command_refuses_an_issue_that_cannot_be(tmp_path, args) -> None:
    assert _cli(tmp_path, *args).exit_code == 2


def test_a_run_with_no_model_is_wired_with_no_early_verdicts() -> None:
    cfg = make_config(llm_provider=LLMProviderConfig(provider="none", model=""))

    assert build_deps(cfg, dry_run=True).early_verdicts is None
