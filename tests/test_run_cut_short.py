"""A run cut short around its issue's save leaves the issue's articles to the next run."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeLLM, SqliteD1, keep_sources
from test_run_digest import (
    FakeSource,
    _notify_article,
    _StoreLosingTheWindowAfterVerdicts,
    make_deps,
)

from cyris.adapters.store.digest_inputs import D1DigestInputStore
from cyris.adapters.store.digests import D1DigestStore
from cyris.domain.models import ArticleState
from cyris.domain.selection import digest_urls
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration


class _CountingDigestStore(D1DigestStore):
    """The real store, recording the `raw_page` of every save."""

    def __init__(self, db) -> None:
        super().__init__(db)
        self.saved: list[bool] = []

    def save(self, content, *, raw_page) -> None:
        self.saved.append(raw_page)
        super().save(content, raw_page=raw_page)


class _CutAtTheSave(D1DigestStore):
    """The real store, whose save ends the run as a hard kill does: before or after it stores.

    Not a SIGTERM: nothing awaits between the save and the states, so a cancel cannot land there.
    """

    def __init__(self, db, *, stored: bool) -> None:
        super().__init__(db)
        self._stored = stored

    def save(self, content, *, raw_page) -> None:
        if self._stored:
            super().save(content, raw_page=raw_page)
        # Not an Exception: the run catches none of it, as it cannot catch a hard kill.
        raise asyncio.CancelledError


_SCORES = json.dumps({"scores": [{"id": 0, "score": 85, "language": "en"}]})
# Lists the one article, so the issue accepts it.
_SECTIONS = json.dumps(
    {
        "sections": [
            {
                "heading": "AI",
                "summary": "AI adoption",
                "articles": [{"id": "0", "title": "Notify Path", "source": "NotifySource"}],
            }
        ]
    }
)


def _llm() -> FakeLLM:
    return FakeLLM([_SCORES, _SECTIONS])


@pytest.mark.parametrize("stored", [True, False], ids=["after-the-save", "before-the-save"])
async def test_the_run_after_a_cut_one_selects_its_articles(tmp_path: Path, stored: bool) -> None:
    article = _notify_article()
    deps, _ = make_deps(tmp_path, _llm(), FakeSource([article]))
    keep_sources(deps.cfg, article.source_name)
    db = SqliteD1()
    deps = replace(
        deps,
        digest_store=_CutAtTheSave(db, stored=stored),
        digest_input_store=D1DigestInputStore(db),
    )

    with pytest.raises(asyncio.CancelledError):
        await run_digest(deps, RunOptions())

    issues = D1DigestStore(db).issues()
    assert bool(issues) is stored
    [row] = deps.store.get_by_urls([article.url])
    assert row.state == ArticleState.PENDING

    # The next run fetches nothing new, so it has only what the cut run left in the store;
    # the article keeps the score that run stored, so it is only summarized.
    digests = D1DigestStore(db)
    following = replace(
        deps, llm=FakeLLM(_SECTIONS), fetch_sources=[FakeSource([])], digest_store=digests
    )
    report = await run_digest(following, RunOptions())

    assert report.status == "ok"
    [key] = digests.issues()
    assert article.url in digest_urls(digests.load(*key).content)
    [row] = deps.store.get_by_urls([article.url])
    assert row.state == ArticleState.ACCEPTED


async def test_a_run_stores_its_issue_once(tmp_path: Path) -> None:
    deps, _ = make_deps(tmp_path, _llm(), FakeSource([_notify_article()]))
    digests = _CountingDigestStore(SqliteD1())

    report = await run_digest(replace(deps, digest_store=digests), RunOptions())

    assert report.status == "ok"
    assert digests.saved == [True]


def _refuse_raw_page(deps):
    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    deps.html_writer.write_raw = refuse
    return deps


def _lose_the_window(deps):
    deps.cfg.app.promote.pages_project = "cyris-digest"
    return replace(
        deps,
        store=_StoreLosingTheWindowAfterVerdicts(deps.store),
        publish_site=lambda _pages, _slug: True,
    )


@pytest.mark.parametrize(
    "lose", [_refuse_raw_page, _lose_the_window], ids=["raw-page-unwritten", "window-unread"]
)
async def test_a_run_whose_raw_page_is_lost_stores_its_issue_again(tmp_path: Path, lose) -> None:
    deps, _ = make_deps(tmp_path, _llm(), FakeSource([_notify_article()]))
    digests = _CountingDigestStore(SqliteD1())

    report = await run_digest(lose(replace(deps, digest_store=digests)), RunOptions())

    assert report.status == "ok"
    assert digests.saved == [True, False]
    [key] = digests.issues()
    assert digests.load(*key).raw_page is False


class _Broken(D1DigestStore):
    def save(self, *_args, **_kwargs) -> None:
        raise RuntimeError("D1 unavailable")


class _BrokenInputs(D1DigestInputStore):
    def save(self, *_args, **_kwargs) -> None:
        raise RuntimeError("D1 unavailable")


async def test_lost_issue_and_input_saves_still_judge_publish_and_notify(tmp_path: Path) -> None:
    article = _notify_article()
    deps, notifications = make_deps(tmp_path, _llm(), FakeSource([article]))
    deps = replace(
        deps,
        digest_store=_Broken(SqliteD1()),
        digest_input_store=_BrokenInputs(SqliteD1()),
    )

    report = await run_digest(deps, RunOptions())

    assert report.status == "ok"
    assert report.html_path is not None and report.html_path.exists()
    assert notifications == ["discord"]
    [row] = deps.store.get_by_urls([article.url])
    assert row.state == ArticleState.ACCEPTED
