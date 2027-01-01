"""`run_summary` says how long each stage took, on every path the run can end by."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeLLM, SqliteD1, keep_sources, make_config
from test_run_digest import (
    FakeSource,
    _RecordingEmbedder,
    _tracked,
    _tracking_deps,
    make_deps,
)

from cyris.adapters.store.runs import D1RunLog
from cyris.domain.models import Article, Lane
from cyris.service_layer import stage_clock
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration


class FakeClock:
    """Time moves only when a fake below says so, so every stage's seconds are exact."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(stage_clock, "clock", fake)
    return fake


class SlowSource(FakeSource):
    def __init__(self, articles: list[Article], clock: FakeClock, seconds: float) -> None:
        super().__init__(articles)
        self._clock = clock
        self._seconds = seconds

    async def fetch_articles(self, **kwargs) -> list[Article]:
        self._clock.now += self._seconds
        return await super().fetch_articles(**kwargs)


class SlowLLM(FakeLLM):
    def __init__(self, clock: FakeClock, seconds: float, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._clock = clock
        self._seconds = seconds

    async def complete(self, prompt: str, **kwargs):
        self._clock.now += self._seconds
        return await super().complete(prompt, **kwargs)


def _article() -> Article:
    return Article(
        id=1,
        title="Enterprise AI Adoption",
        url="https://example.com/ai",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="TechSource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )


def _stored_stage_seconds(db: SqliteD1) -> dict[str, float]:
    [row] = db.query("SELECT summary FROM digest_runs").rows
    return json.loads(row["summary"])["stage_seconds"]


def _deps(tmp_path: Path, db: SqliteD1, llm: FakeLLM, source: FakeSource):
    deps, _ = make_deps(tmp_path, llm, source)
    return replace(deps, record_run=D1RunLog(db, "sha1").record)


async def test_a_publishing_run_stores_each_stage_it_ran_with_its_seconds(
    tmp_path: Path, clock: FakeClock
) -> None:
    db = SqliteD1()
    llm = SlowLLM(clock, 2.0, [json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]})])
    deps = _deps(tmp_path, db, llm, SlowSource([_article()], clock, 5.0))

    await run_digest(deps, RunOptions())

    seconds = _stored_stage_seconds(db)
    assert seconds["fetch"] == 5.0
    assert seconds["scoring"] == 2.0
    # One call each, so a stage's seconds are the calls it made.
    assert seconds["filter"] + seconds["sand_line"] + seconds["summarize"] == 2.0 * (
        len(llm.calls) - 1
    )
    # Ran and took no time on the fake clock, which is not the same as not running.
    assert set(seconds) == {
        "republish",
        "fetch",
        "save",
        "load",
        "scoring",
        "filter",
        "sand_line",
        "summarize",
        "preference",
        "persist",
        "render",
        "notify",
    }


@pytest.mark.parametrize("edition", ["local-sqlite-file", "d1-schema", "hosted-tenant"])
def test_every_edition_stores_the_new_summary_fields_with_no_migration(
    edition: str, tmp_path: Path
) -> None:
    from fakes import seeded_sqlite

    from cyris.adapters.store.tenant_gateway import apply_hosted_schema

    db = seeded_sqlite(tmp_path / "cyris.sqlite3") if edition == "local-sqlite-file" else SqliteD1()
    if edition == "hosted-tenant":
        apply_hosted_schema(db)
    summary = {
        "status": "ok",
        "period": "morning",
        "dry_run": False,
        "stage_seconds": {"fetch": 5.0, "summarize": 41.25},
        "llm_timings": [
            {"seconds": 12.5, "output_tokens": 900},
            {"seconds": 3.0, "output_tokens": None},
        ],
    }

    D1RunLog(db, "sha1").record(summary)

    [row] = db.query("SELECT summary FROM digest_runs").rows
    stored = json.loads(row["summary"])
    assert stored["stage_seconds"] == summary["stage_seconds"]
    assert stored["llm_timings"] == summary["llm_timings"]


async def test_a_stage_the_run_skipped_has_no_key(tmp_path: Path, clock: FakeClock) -> None:
    db = SqliteD1()
    deps = _deps(tmp_path, db, FakeLLM(), SlowSource([], clock, 0))
    # A dry run saves nothing, so the article has to be in the store already.
    keep_sources(deps.cfg, _article().source_name)
    deps.store.save([_article()])

    await run_digest(deps, RunOptions(dry_run=True))

    seconds = _stored_stage_seconds(db)
    assert {"republish", "persist", "notify", "publish", "sync"}.isdisjoint(seconds)
    assert "render" in seconds


async def test_the_stages_a_deployment_adds_are_timed(tmp_path: Path, clock: FakeClock) -> None:
    class ClockedEmbedder(_RecordingEmbedder):
        async def embed(self, texts: list[str]) -> list[list[float]]:
            clock.now += 4.0
            return await super().embed(texts)

    async def lengthen(articles, **_kwargs):
        clock.now += 3.0
        return articles

    def sync():
        clock.now += 1.0
        return SimpleNamespace(votes=0, topic_votes_failed=0)

    db = SqliteD1()
    deps, _, _ = _tracking_deps(tmp_path, [_tracked()], embedder=ClockedEmbedder())
    deps.cfg.app.vote_similarity.enabled = True
    deps = replace(
        deps,
        record_run=D1RunLog(db, "sha1").record,
        lengthen_articles=lengthen,
        sync_promotions=sync,
    )

    await run_digest(deps, RunOptions())

    seconds = _stored_stage_seconds(db)
    assert seconds["tracking"] == 4.0
    assert seconds["lengthen"] == 3.0
    assert seconds["sync"] == 1.0
    assert "similarity" in seconds


class _ClockedPages:
    """Pages that take 2s each time they are asked for, and say they took 3s to read."""

    error = None
    gave_up = 0
    seconds = 3.0

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock

    async def __call__(self, articles: list[Article]) -> list[Article]:
        self._clock.now += 2.0
        return articles


async def test_pages_read_beside_the_run_time_their_reading_and_the_filters_wait(
    tmp_path: Path, clock: FakeClock
) -> None:
    @asynccontextmanager
    async def read_pages(articles, **_kwargs):
        yield _ClockedPages(clock)

    db = SqliteD1()
    skim = _article().model_copy(update={"source_lane": Lane.SKIM})
    deps = replace(_deps(tmp_path, db, FakeLLM(), FakeSource([skim])), read_pages=read_pages)

    await run_digest(deps, RunOptions())

    [row] = db.query("SELECT summary FROM digest_runs").rows
    summary = json.loads(row["summary"])
    assert summary["stage_seconds"]["lengthen"] == 3.0
    # The filter's one batch waited once and the steps after it once; summarize's ask is its own.
    assert summary["stage_waits"]["lengthen"] == 4.0


async def test_the_model_calls_reach_the_stored_row_and_are_made_as_without_the_timer(
    tmp_path: Path, clock: FakeClock
) -> None:
    from cyris.adapters.llm_timing import TimedLLM

    def llm() -> SlowLLM:
        scores = json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]})
        return SlowLLM(clock, 2.0, [scores], output_tokens=33)

    bare = llm()
    await run_digest(
        _deps(tmp_path / "bare", SqliteD1(), bare, FakeSource([_article()])), RunOptions()
    )

    db = SqliteD1()
    inner = llm()
    timed = TimedLLM(inner)
    deps = replace(
        _deps(tmp_path / "timed", db, timed, FakeSource([_article()])), llm_timings=timed.timings
    )
    await run_digest(deps, RunOptions())

    assert inner.calls == bare.calls
    [row] = db.query("SELECT summary FROM digest_runs").rows
    timings = json.loads(row["summary"])["llm_timings"]
    assert [(call["seconds"], call["output_tokens"]) for call in timings] == [(2.0, 33)] * len(
        inner.calls
    )
    assert [call["stage"] for call in timings] == ["scoring", "filter", "summarize"]


def test_build_deps_times_the_model_it_builds(tmp_path: Path, monkeypatch) -> None:
    from cyris import bootstrap
    from cyris.config import AgentVaultConfig

    inner = FakeLLM()
    monkeypatch.setattr(bootstrap, "build_llm", lambda *_args, **_kwargs: inner)
    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path / "vault"))

    deps = bootstrap.build_deps(cfg)

    assert deps.llm.model == inner.model
    asyncio.run(deps.llm.complete("p"))
    [call] = deps.llm_timings()
    assert call["output_tokens"] == 100 and call["seconds"] >= 0
    assert inner.calls[0]["prompt"] == "p"


def test_build_deps_without_a_model_has_nothing_to_time(tmp_path: Path) -> None:
    from cyris import bootstrap
    from cyris.config import AgentVaultConfig

    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path / "vault"))

    deps = bootstrap.build_deps(cfg)

    assert deps.llm is None and deps.llm_timings is None


async def test_a_follow_lane_explained_by_the_model_is_timed(
    tmp_path: Path, clock: FakeClock
) -> None:
    follow = _article().model_copy(update={"source_lane": Lane.FOLLOW})
    db = SqliteD1()
    deps = _deps(tmp_path, db, SlowLLM(clock, 2.0, "{}"), SlowSource([follow], clock, 0))
    deps = replace(
        deps,
        cfg=make_config(agent_vault=deps.cfg.app.agent_vault, digest={"summarize_follow": True}),
    )

    await run_digest(deps, RunOptions())

    assert _stored_stage_seconds(db)["explain"] == 2.0


async def test_a_run_that_raised_keeps_the_stage_it_was_in(
    tmp_path: Path, clock: FakeClock
) -> None:
    db = SqliteD1()
    llm = SlowLLM(clock, 2.0, [json.dumps({"scores": []})])
    deps = _deps(tmp_path, db, llm, SlowSource([_article()], clock, 5.0))

    def update_states(*_args, **_kwargs):
        clock.now += 4.0
        raise RuntimeError("D1 down")

    deps.store.update_states = update_states

    with pytest.raises(RuntimeError, match="D1 down"):
        await run_digest(deps, RunOptions())

    seconds = _stored_stage_seconds(db)
    assert seconds["fetch"] == 5.0
    assert seconds["persist"] == 4.0
    assert "render" not in seconds and "notify" not in seconds


async def test_a_run_cancelled_mid_stage_keeps_the_stage_it_was_in(
    tmp_path: Path, clock: FakeClock
) -> None:
    started = asyncio.Event()

    class HangingSource(FakeSource):
        async def fetch_articles(self, **kwargs) -> list[Article]:
            clock.now += 7.0
            started.set()
            await asyncio.Event().wait()
            return []

    db = SqliteD1()
    deps = _deps(tmp_path, db, FakeLLM(), HangingSource([]))
    task = asyncio.ensure_future(run_digest(deps, RunOptions()))
    await started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _stored_stage_seconds(db)["fetch"] == 7.0
