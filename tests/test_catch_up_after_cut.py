"""A catch-up after a run cut past its issue's save finishes that issue rather than replacing it."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeLLM, SqliteD1
from test_run_digest import FakeSource, _notify_article, make_deps

from cyris.adapters.store.digest_inputs import D1DigestInputStore
from cyris.adapters.store.digests import D1DigestStore
from cyris.domain.models import Article, ArticleState, Lane
from cyris.domain.selection import digest_urls
from cyris.service_layer.run_digest import RunOptions, run_digest
from cyris.utils.timezone import now_in_timezone

pytestmark = pytest.mark.integration


def _article(n: int, title: str) -> Article:
    return Article(
        id=n,
        title=title,
        url=f"https://example.com/{n}",
        content="Enterprises accelerate AI adoption.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="NotifySource",
        source_lane=Lane.READ,
        source_tags=["tech"],
    )


def _llm(count: int) -> FakeLLM:
    """Scores `count` articles, then lists them all in one section."""
    scores = {"scores": [{"id": i, "score": 85, "language": "en"} for i in range(count)]}
    listed = [{"id": str(i), "title": "t", "source": "NotifySource"} for i in range(count)]
    sections = {"sections": [{"heading": "AI", "summary": "AI", "articles": listed}]}
    return FakeLLM([json.dumps(scores), json.dumps(sections)])


class _CutAfterStates:
    """The real store, whose verdicts are written and then the run is cut, as a deploy's
    SIGTERM or a dead container ends it: nothing after `update_states` runs."""

    def __init__(self, store) -> None:
        self._store = store

    def __getattr__(self, name):
        return getattr(self._store, name)

    def update_states(self, *args, **kwargs):
        self._store.update_states(*args, **kwargs)
        raise asyncio.CancelledError


class _Site:
    """The site publisher: each publish's pages kept by path; `cut` ends the run after one."""

    def __init__(self, *, cut: bool = False) -> None:
        self.pages: dict[str, bytes] = {}
        self._cut = cut

    def publish(self, pages: dict[str, bytes], _slug: str) -> bool:
        self.pages.update(pages)
        if self._cut:
            raise asyncio.CancelledError
        return True


def _cut_after_states(deps, site):
    return replace(deps, store=_CutAfterStates(deps.store), publish_site=site.publish)


def _cut_after_publish(deps, site):
    return replace(deps, publish_site=_Site(cut=True).publish)


async def _cut_run(tmp_path: Path, cut, first: list[Article]):
    """A first run over `first`, cut where `cut` says; its deps, store and digest stores."""
    deps, notifications = make_deps(tmp_path, _llm(len(first)), FakeSource(first))
    deps.cfg.app.promote.pages_project = "cyris-digest"
    db = SqliteD1()
    recorded: list[dict] = []
    deps = replace(
        deps,
        digest_store=D1DigestStore(db),
        digest_input_store=D1DigestInputStore(db),
        record_run=recorded.append,
    )
    with pytest.raises(asyncio.CancelledError):
        await run_digest(cut(deps, _Site()), RunOptions())
    # No ok row: the Worker's tick catches this digest hour up.
    assert [s["status"] for s in recorded] == ["error"]
    return deps, notifications


@pytest.mark.parametrize(
    "cut", [_cut_after_states, _cut_after_publish], ids=["after-states", "after-publish"]
)
async def test_a_catch_up_keeps_every_article_the_cut_run_selected(tmp_path: Path, cut) -> None:
    first = [_article(1, "First Story"), _article(2, "Second Story")]
    later = _article(3, "Later Story")
    deps, notifications = await _cut_run(tmp_path, cut, first)
    [key] = deps.digest_store.issues()
    assert digest_urls(deps.digest_store.load(*key).content) == {a.url for a in first}

    # What arrived since the cut is fetched too, and a run that made the issue again would
    # list only it: the cut run's articles are accepted, so no window holds them any more.
    llm = _llm(1)
    site = _Site()
    recorded: list[dict] = []
    catching_up = replace(
        deps,
        llm=llm,
        fetch_sources=[FakeSource([later])],
        publish_site=site.publish,
        record_run=recorded.append,
    )
    report = await run_digest(catching_up, RunOptions(period=key[1], date=key[0], catch_up=True))

    assert report.status == "ok"
    assert [s["status"] for s in recorded] == ["ok"]
    assert deps.digest_store.issues() == [key]
    assert {a.url for a in first} <= digest_urls(deps.digest_store.load(*key).content)
    page = site.pages[f"/{deps.html_writer.digest_filename(*key)}"].decode()
    for article in first:
        assert article.url in page
    for row in deps.store.get_by_urls([a.url for a in first]):
        assert row.state == ArticleState.ACCEPTED
    # The reader hears of the issue, again if the cut run had already told them.
    assert notifications[-1] == "discord"
    assert llm.calls == []


async def test_a_finished_issue_keeps_its_mail_and_its_unlisted_inputs_pending(
    tmp_path: Path,
) -> None:
    listed, unlisted = _article(1, "Listed Story"), _article(2, "Unlisted Story")
    deps, _ = make_deps(tmp_path, _llm(1), FakeSource([listed]))
    db = SqliteD1()
    deps = replace(deps, digest_store=D1DigestStore(db), digest_input_store=D1DigestInputStore(db))
    with pytest.raises(asyncio.CancelledError):
        await run_digest(_cut_after_states(deps, _Site()), RunOptions())
    [key] = deps.digest_store.issues()
    # An input the issue does not list, still pending: the saved issue says nothing of it.
    deps.store.save([unlisted])
    deps.digest_input_store.save(*key, [listed.url, unlisted.url])
    kept: list = []

    async def keep_digest_mail(content, **_kwargs):
        kept.append(content.date)
        return {"status": "kept"}

    catching_up = replace(deps, llm=FakeLLM(), keep_digest_mail=keep_digest_mail)
    report = await run_digest(catching_up, RunOptions(period=key[1], date=key[0], catch_up=True))

    assert report.status == "ok"
    assert kept == [key[0]]
    [row] = deps.store.get_by_urls([unlisted.url])
    assert row.state == ArticleState.PENDING


class _CutBeforeTheSave(D1DigestStore):
    def save(self, *_args, **_kwargs) -> None:
        raise asyncio.CancelledError


@pytest.mark.parametrize("catch_up", [True, False], ids=["catch-up", "manual"])
async def test_without_a_saved_issue_or_the_flag_the_run_makes_the_issue(
    tmp_path: Path, catch_up: bool
) -> None:
    article = _notify_article()
    deps, _ = make_deps(tmp_path, _llm(1), FakeSource([article]))
    db = SqliteD1()
    deps = replace(deps, digest_input_store=D1DigestInputStore(db))
    if catch_up:
        # Cut before the save: nothing to finish, so the catch-up is a full run.
        with pytest.raises(asyncio.CancelledError):
            await run_digest(replace(deps, digest_store=_CutBeforeTheSave(db)), RunOptions())
    else:
        # A saved issue and no flag: a manual run makes it again, as the CLI says.
        await run_digest(replace(deps, digest_store=D1DigestStore(db)), RunOptions())
    digests = D1DigestStore(db)
    date = now_in_timezone(deps.cfg.app.general.timezone).strftime("%Y-%m-%d")
    llm = _llm(2)
    later = _article(3, "Later Story")
    following = replace(deps, llm=llm, fetch_sources=[FakeSource([later])], digest_store=digests)

    report = await run_digest(following, RunOptions(date=date, catch_up=catch_up))

    assert report.status == "ok"
    assert llm.calls
    [key] = digests.issues()
    assert key == (date, "morning")
    assert later.url in digest_urls(digests.load(*key).content)


def _refused(_pages, _slug) -> bool:
    return False


def _raising(_pages, _slug) -> bool:
    raise RuntimeError("Pages unavailable")


@pytest.mark.parametrize("publish", [_refused, _raising], ids=["refused", "raised"])
async def test_a_finished_issue_whose_publish_fails_is_caught_up_again(
    tmp_path: Path, publish
) -> None:
    deps, notifications = await _cut_run(tmp_path, _cut_after_states, [_article(1, "Story")])
    [key] = deps.digest_store.issues()
    recorded: list[dict] = []

    report = await run_digest(
        replace(deps, llm=FakeLLM(), publish_site=publish, record_run=recorded.append),
        RunOptions(period=key[1], date=key[0], catch_up=True),
    )

    # Not ok, so the next tick catches the hour up again; the reader still hears of the issue.
    assert report.slug is None
    assert [s["status"] for s in recorded] == ["publish_failed"]
    assert notifications[-1] == "discord"


class _Unwritable:
    """The local writer, whose every page write fails."""

    def __init__(self, writer) -> None:
        self._writer = writer

    def __getattr__(self, name):
        return getattr(self._writer, name)

    def write_raw(self, *_args, **_kwargs):
        raise OSError("disk full")

    def write(self, *_args, **_kwargs):
        raise OSError("disk full")


@pytest.mark.parametrize("writable", [True, False], ids=["written", "unwritable"])
async def test_a_finished_local_issue_links_its_page_once_written(
    tmp_path: Path, writable: bool
) -> None:
    deps, _ = make_deps(tmp_path, _llm(1), FakeSource([_article(1, "Story")]))
    db = SqliteD1()
    deps = replace(deps, digest_store=D1DigestStore(db), digest_input_store=D1DigestInputStore(db))
    with pytest.raises(asyncio.CancelledError):
        await run_digest(_cut_after_states(deps, _Site()), RunOptions())
    [key] = deps.digest_store.issues()
    deps.cfg.app.html_output.base_url = "https://digest.example"
    writer = deps.html_writer if writable else _Unwritable(deps.html_writer)
    recorded: list[dict] = []

    report = await run_digest(
        replace(deps, llm=FakeLLM(), html_writer=writer, record_run=recorded.append),
        RunOptions(period=key[1], date=key[0], catch_up=True),
    )

    assert report.status == "ok"
    slug = Path(deps.html_writer.digest_filename(*key)).stem
    assert recorded[0]["digest_url"] == (f"https://digest.example/{slug}" if writable else "")
    assert (report.html_path is not None) is writable
