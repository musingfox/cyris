"""Tests for `lengthen_articles` and `read_pages`: a short feed article's own page, read for
its body.

respx answers every page; no test reaches a real site.
"""

import asyncio
import gzip
import logging
import threading
import time
import zlib
from datetime import UTC, datetime

import httpx
import pytest
import respx
from fakes import ModuleStandIn

from cyris.adapters.fetch import article_page
from cyris.adapters.fetch.article_page import PAGE_CONCURRENCY, lengthen_articles, read_pages
from cyris.domain.models import Article, Lane, SourceConfig

pytestmark = pytest.mark.unit

WINDOW = 200
FEED = SourceConfig(name="Teaser Feed", url="https://pjwu.test/rss.xml")
LETTERS = SourceConfig(name="Letters", type="newsletter", email_match="letters@pjwu.test")
SOURCES = {s.name: s for s in (FEED, LETTERS)}
TEASER = "One sentence about standards."
BODY = " ".join(
    f"Paragraph {i} explains why standards set by others shape the work we choose to do."
    for i in range(12)
)


def _page(body: str = BODY) -> str:
    return (
        "<!doctype html><html><head><title>Others' standards</title></head><body>"
        "<nav><a href='/'>Home</a><a href='/writing/'>Writing</a></nav>"
        f"<article><h1>Others' standards</h1><p>{body}</p></article>"
        "<footer>Site footer</footer></body></html>"
    )


def _html(body: str = BODY, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, text=_page(body), headers={"Content-Type": "text/html; charset=utf-8"}
    )


def _article(url: str, content: str = TEASER, source: SourceConfig = FEED) -> Article:
    return Article(
        id=url,
        title="Others' standards",
        url=url,
        content=content,
        published_at=datetime(2026, 11, 3, tzinfo=UTC),
        source_name=source.name,
        source_lane=Lane.READ,
    )


async def _lengthen(articles: list[Article]) -> list[Article]:
    return await lengthen_articles(articles, summarize_snippet_length=WINDOW, sources=SOURCES)


async def test_a_teaser_runs_on_its_pages_longer_body() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert "Paragraph 11 explains why standards" in out.content
    assert len(out.content) > len(TEASER)
    assert "Site footer" not in out.content
    assert (out.url, out.title, out.id) == (url, "Others' standards", url)


async def test_the_request_names_cyris_and_impersonates_no_browser() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        await _lengthen([_article(url)])

    assert page.call_count == 1
    agent = page.calls.last.request.headers["user-agent"]
    assert "cyris" in agent
    assert "Mozilla" not in agent
    assert "@" not in agent


async def test_the_request_asks_for_the_page_uncompressed() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        await _lengthen([_article(url)])

    assert page.call_count == 1
    assert page.calls.last.request.headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
async def test_a_page_sent_encoded_anyway_is_refused_undecoded(
    encoding: str, caplog: pytest.LogCaptureFixture
) -> None:
    url = "https://pjwu.test/writing/others-standards/"
    packed = (
        gzip.compress(_page().encode()) if encoding == "gzip" else zlib.compress(_page().encode())
    )
    async with respx.mock:
        page = respx.get(url).mock(
            return_value=httpx.Response(
                200,
                content=packed,
                headers={"Content-Type": "text/html", "Content-Encoding": encoding},
            )
        )
        with caplog.at_level(logging.INFO, logger=article_page.__name__):
            (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert out.content == TEASER
    # Refused for its encoding, not for what it inflated to.
    assert f"encoded ({encoding})" in caplog.text


async def test_the_cap_counts_the_bytes_as_they_arrive(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "MAX_PAGE_BYTES", len(_page().encode()))
    url = "https://pjwu.test/writing/exactly-the-cap/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert "Paragraph 11" in out.content


async def test_a_redirected_page_is_followed_to_its_body() -> None:
    url = "https://pinchlime.test/writing/others-standards/"
    moved = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        old = respx.get(url).mock(return_value=httpx.Response(301, headers={"Location": moved}))
        new = respx.get(moved).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert (old.call_count, new.call_count) == (1, 1)
    assert "Paragraph 11" in out.content
    assert out.url == url


@pytest.mark.parametrize(("past_the_cap", "read"), [(0, True), (1, False)], ids=["cap", "one-over"])
async def test_a_page_is_read_through_exactly_the_redirect_cap(
    monkeypatch, past_the_cap: int, read: bool
) -> None:
    """The cap is the client's own `max_redirects`, read off the client lengthen_articles made."""
    made: list[httpx.AsyncClient] = []

    class Recorded(httpx.AsyncClient):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(article_page, "httpx", ModuleStandIn(httpx, AsyncClient=Recorded))

    def hop(request: httpx.Request) -> httpx.Response:
        (client,) = made
        n = int(request.url.path.rsplit("/", 1)[-1])
        if n == client.max_redirects + past_the_cap:
            return _html()
        return httpx.Response(301, headers={"Location": f"/hop/{n + 1}"})

    async with respx.mock:
        hops = respx.get(url__regex=r"^https://pjwu\.test/hop/\d+$").mock(side_effect=hop)
        (out,) = await _lengthen([_article("https://pjwu.test/hop/0")])

    (client,) = made
    if read:
        assert "Paragraph 11" in out.content
    else:
        assert out.content == TEASER
    # Within the cap, every redirect and then the page; past it, every request the cap allows.
    assert hops.call_count == client.max_redirects + 1


@pytest.mark.parametrize("extra", [0, 1, 500], ids=["exactly-the-window", "one-over", "long"])
async def test_a_feed_text_as_long_as_the_window_sends_no_request(extra: int) -> None:
    content = "x" * (WINDOW + extra)
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article("https://pjwu.test/long", content)])

    assert not anything.called
    assert out.content == content


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, text="gone"),
        httpx.Response(403, text="<html>blocked</html>", headers={"Content-Type": "text/html"}),
        httpx.Response(500, text="oops"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.Response(200, content=b"%PDF-1.7", headers={"Content-Type": "application/pdf"}),
        httpx.Response(200, text="<p>Tiny.</p>", headers={"Content-Type": "text/html"}),
        httpx.Response(200, text="", headers={"Content-Type": "text/html"}),
    ],
    ids=["404", "403", "500", "timeout", "refused", "pdf", "shorter-body", "empty"],
)
async def test_a_page_that_fails_or_says_less_keeps_the_feed_text(answer) -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(side_effect=[answer])
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert out.content == TEASER


async def test_a_page_body_as_long_as_the_feed_text_keeps_the_feed_text(monkeypatch) -> None:
    same_length = "x" * len(TEASER)
    monkeypatch.setattr(article_page, "page_text", lambda markup: same_length)
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert out.content == TEASER


async def test_a_page_slower_than_the_timeout_keeps_the_feed_text(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "PAGE_TIMEOUT_SECONDS", 0.05)
    url = "https://pjwu.test/writing/slow/"
    asked = []

    async def stall(request):
        asked.append(request.url)
        await asyncio.sleep(5)
        return _html()

    async with respx.mock:
        page = respx.get(url).mock(side_effect=stall)
        (out,) = await asyncio.wait_for(_lengthen([_article(url)]), timeout=2)

    assert asked == [url]
    # respx counts a call when its answer returns, and this one never does.
    assert page.call_count == 0
    assert out.content == TEASER


async def test_a_page_larger_than_the_cap_keeps_the_feed_text(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "MAX_PAGE_BYTES", 1024)
    url = "https://pjwu.test/writing/huge/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert out.content == TEASER


@pytest.mark.parametrize(
    "url",
    [
        "newsletter:3f2a9c",
        "ftp://pjwu.test/writing/others-standards.txt",
        "mailto:editor@pjwu.test",
        "file:///etc/passwd",
        "https://",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/admin",
        "http://[::1]/",
    ],
)
async def test_an_address_that_is_not_a_public_web_page_is_never_fetched(url: str) -> None:
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert not anything.called
    assert out.content == TEASER


class _WatchedBody(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.read = False

    async def __aiter__(self):
        self.read = True
        yield b"x" * 1024


async def test_a_redirects_own_body_is_never_read() -> None:
    # httpx's own redirect following reads each hop's body whole, before any cap.
    url = "https://pjwu.test/writing/moved/"
    moved = "https://pjwu.test/writing/others-standards/"
    hop_body = _WatchedBody()
    async with respx.mock:
        hop = respx.get(url).mock(
            return_value=httpx.Response(302, headers={"Location": moved}, stream=hop_body)
        )
        page = respx.get(moved).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert (hop.call_count, page.call_count) == (1, 1)
    assert not hop_body.read
    assert "Paragraph 11" in out.content


async def test_a_redirect_to_a_private_address_is_not_followed() -> None:
    url = "https://pjwu.test/writing/moved/"
    async with respx.mock:
        hop = respx.get(url).mock(
            return_value=httpx.Response(302, headers={"Location": "http://10.0.0.7/internal"})
        )
        inside = respx.get("http://10.0.0.7/internal").mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert hop.call_count == 1
    assert not inside.called
    assert out.content == TEASER


# Loopback written the ways a resolver reads it, beyond the dotted quad: socket.inet_aton
# takes short, integer, hex and octal IPv4, and RFC 6761 reserves localhost and its names.
LOCAL_HOSTS = [
    "127.1",
    "2130706433",
    "0x7f000001",
    "0177.0.0.1",
    "localhost",
    "localhost.",
    "LOCALHOST",
    "app.localhost",
]


@pytest.mark.parametrize("host", LOCAL_HOSTS)
async def test_a_local_host_in_any_spelling_is_never_fetched(host: str) -> None:
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(f"http://{host}/admin")])

    assert not anything.called
    assert out.content == TEASER


async def test_a_public_host_sorting_before_localhost_is_read() -> None:
    url = "https://blog.example.com/writing/others-standards/"
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert "Paragraph 11" in out.content


@pytest.mark.parametrize("host", LOCAL_HOSTS)
async def test_a_redirect_to_a_local_host_in_any_spelling_is_not_followed(host: str) -> None:
    url = "https://pjwu.test/writing/moved/"
    async with respx.mock:
        hop = respx.get(url).mock(
            return_value=httpx.Response(302, headers={"Location": f"http://{host}/admin"})
        )
        inside = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert hop.call_count == 1
    assert not inside.called
    assert out.content == TEASER


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=Nbwv5wHQoj0",
        "https://www.youtube.com/shorts/Nbwv5wHQoj0",
        "https://youtu.be/Nbwv5wHQoj0",
    ],
    ids=["watch", "shorts", "short-link"],
)
async def test_a_video_whose_description_is_short_sends_no_request(url: str) -> None:
    # A video page's extracted text is its footer navigation, which beats a short
    # description on length.
    description = "A short description of the video."
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url, description)])

    assert not anything.called
    assert out.content == description


@pytest.mark.parametrize(
    "url",
    [
        "https://pjwu.test/260101/p7#a260101p7",
        "https://pjwu.test/downloads/#release-2-1",
        "https://pjwu.test/page?x=1#top",
    ],
)
async def test_a_link_with_a_fragment_sends_no_request(url: str) -> None:
    # A fragment points into a page that holds many items; its text is not this article's.
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert not anything.called
    assert out.content == TEASER


@pytest.mark.parametrize("url", ["https://pjwu.test/writing/a/#", "https://pjwu.test/writing/a#"])
async def test_a_link_ending_in_a_bare_hash_is_still_read(url: str) -> None:
    async with respx.mock:
        page = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url)])

    assert page.call_count == 1
    assert "Paragraph 11 explains why standards" in out.content


@pytest.mark.parametrize(
    "source", [LETTERS, SourceConfig(name="Gone")], ids=["newsletter", "unlisted"]
)
async def test_only_an_rss_sources_article_is_fetched(source: SourceConfig) -> None:
    url = "https://pjwu.test/p/issue-12"
    async with respx.mock:
        anything = respx.route().mock(return_value=_html())
        (out,) = await _lengthen([_article(url, source=source)])

    assert not anything.called
    assert out.content == TEASER


async def test_pages_are_fetched_at_most_the_concurrency_at_once() -> None:
    in_flight = 0
    peak = 0

    async def answer(request):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return _html()

    urls = [f"https://pjwu.test/writing/{i}/" for i in range(PAGE_CONCURRENCY * 3)]
    async with respx.mock:
        pages = respx.get(url__regex=r"https://pjwu\.test/writing/\d+/").mock(side_effect=answer)
        out = await _lengthen([_article(u) for u in urls])

    assert pages.call_count == len(urls)
    assert peak == PAGE_CONCURRENCY
    assert [a.url for a in out] == urls
    assert all("Paragraph 11" in a.content for a in out)


async def test_one_failed_page_leaves_the_others_lengthened_in_order() -> None:
    ok, down, long = (f"https://pjwu.test/writing/{name}/" for name in ("ok", "down", "long"))
    articles = [_article(ok), _article(down), _article(long, "y" * WINDOW)]
    async with respx.mock:
        good = respx.get(ok).mock(return_value=_html())
        bad = respx.get(down).mock(side_effect=httpx.ConnectError("refused"))
        skipped = respx.get(long).mock(return_value=_html())
        out = await _lengthen(articles)

    assert (good.call_count, bad.call_count) == (1, 1)
    assert not skipped.called
    assert [a.url for a in out] == [ok, down, long]
    assert "Paragraph 11" in out[0].content
    assert out[1].content == TEASER
    assert out[2].content == "y" * WINDOW


@pytest.mark.parametrize("charset", ["x-bogus", "none"])
async def test_a_page_with_an_unknown_charset_costs_the_others_nothing(charset: str) -> None:
    ok, odd = "https://pjwu.test/writing/ok/", "https://pjwu.test/writing/odd/"
    async with respx.mock:
        good = respx.get(ok).mock(return_value=_html())
        unknown = respx.get(odd).mock(
            return_value=httpx.Response(
                200,
                content=_page().encode(),
                headers={"Content-Type": f"text/html; charset={charset}"},
            )
        )
        out = await _lengthen([_article(ok), _article(odd)])

    assert (good.call_count, unknown.call_count) == (1, 1)
    assert "Paragraph 11" in out[0].content
    # Read as utf-8, the page's own body is still there to use.
    assert "Paragraph 11" in out[1].content


async def test_an_extractor_that_raises_costs_the_others_nothing(monkeypatch) -> None:
    ok, odd = "https://pjwu.test/writing/ok/", "https://pjwu.test/writing/odd/"
    real = article_page.page_text

    def page_text(markup):
        if "Odd one out" in markup:
            raise RuntimeError("lxml gave up")
        return real(markup)

    monkeypatch.setattr(article_page, "page_text", page_text)
    async with respx.mock:
        good = respx.get(ok).mock(return_value=_html())
        broken = respx.get(odd).mock(return_value=_html(f"Odd one out. {BODY}"))
        out = await _lengthen([_article(odd), _article(ok)])

    assert (good.call_count, broken.call_count) == (1, 1)
    assert out[0].content == TEASER
    assert "Paragraph 11" in out[1].content


async def test_the_articles_handed_in_are_not_changed() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    article = _article(url)
    async with respx.mock:
        page = respx.get(url).mock(return_value=_html())
        await _lengthen([article])

    assert page.call_count == 1
    assert article.content == TEASER


# `read_pages`: the same pages, read beside the run on a thread of its own.


def _reading(articles: list[Article]):
    return read_pages(articles, summarize_snippet_length=WINDOW, sources=SOURCES)


def _urls(*names: str) -> list[str]:
    return [f"https://pjwu.test/writing/{name}/" for name in names]


def _reader_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "cyris-article-pages"]


async def test_read_pages_hands_out_what_lengthen_articles_returns() -> None:
    ok, down = _urls("ok", "down")
    articles = [
        _article(ok),
        _article(down),
        _article(_urls("long")[0], "y" * WINDOW),
        _article(_urls("letter")[0], source=LETTERS),
    ]
    async with respx.mock:
        good = respx.get(ok).mock(return_value=_html())
        failing = respx.get(down).mock(return_value=_html(status=503))
        expected = await _lengthen(articles)
        async with _reading(articles) as pages:
            out = await pages(articles)

    # Once for `lengthen_articles`, once for `read_pages`.
    assert (good.call_count, failing.call_count) == (2, 2)
    assert out == expected
    assert "Paragraph 11" in out[0].content
    assert out[1:] == articles[1:]


async def test_pages_are_read_in_the_order_they_are_handed_in(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "PAGE_CONCURRENCY", 1)
    urls = _urls("c", "a", "b")
    asked: list[str] = []

    def answer(request):
        asked.append(str(request.url))
        return _html()

    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=answer)
        async with _reading([_article(u) for u in urls]) as pages:
            await pages([_article(urls[1])])
            await pages([_article(u) for u in urls])

    assert route.call_count == 3
    assert asked == urls


async def test_a_blocked_run_loop_times_no_page_out(monkeypatch) -> None:
    # A page answers in 0.5s, well inside its 2s; the loop is blocked past the 2s.
    monkeypatch.setattr(article_page, "PAGE_TIMEOUT_SECONDS", 2)
    urls = _urls("one", "two")
    asked = threading.Semaphore(0)

    async def answer(request):
        asked.release()
        await asyncio.sleep(0.5)
        return _html()

    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=answer)
        async with _reading([_article(u) for u in urls]) as pages:
            for _ in urls:
                await asyncio.to_thread(asked.acquire, timeout=30)
            # With both downloads under way, a synchronous store call longer than a page may take.
            time.sleep(3)
            out = await pages([_article(u) for u in urls])

    assert route.call_count == 2
    assert all("Paragraph 11" in a.content for a in out)


async def test_an_extraction_slower_than_the_timeout_keeps_its_page(monkeypatch) -> None:
    # Each extraction takes longer than the page timeout, which no download comes near.
    monkeypatch.setattr(article_page, "PAGE_TIMEOUT_SECONDS", 1)
    real = article_page.page_text
    running = 0
    peak = 0
    lock = threading.Lock()

    def slow_page_text(markup):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(1.5)
        with lock:
            running -= 1
        return real(markup)

    monkeypatch.setattr(article_page, "page_text", slow_page_text)
    urls = _urls("one", "two", "three")
    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(return_value=_html())
        async with _reading([_article(u) for u in urls]) as pages:
            out = await pages([_article(u) for u in urls])

    assert route.call_count == 3
    assert all("Paragraph 11" in a.content for a in out)
    # One page at a time.
    assert peak == 1


async def test_a_download_slower_than_the_timeout_keeps_the_feed_text(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "PAGE_TIMEOUT_SECONDS", 1)
    slow, quick = _urls("slow", "quick")

    async def stall(request):
        await asyncio.sleep(60)
        return _html()

    async with respx.mock:
        stalled = respx.get(slow).mock(side_effect=stall)
        answered = respx.get(quick).mock(return_value=_html())
        async with _reading([_article(slow), _article(quick)]) as pages:
            out = await asyncio.wait_for(pages([_article(slow), _article(quick)]), timeout=30)

    # respx counts a call when its answer returns, and the stalled one never does.
    assert (stalled.call_count, answered.call_count) == (0, 1)
    assert out[0].content == TEASER
    assert "Paragraph 11" in out[1].content


async def test_a_queue_longer_than_the_wait_limit_loses_no_page_while_it_moves(
    monkeypatch,
) -> None:
    # One page at a time, each in 1s and well inside the 2.5s limit; five of them take twice it.
    monkeypatch.setattr(article_page, "PAGE_WAIT_SECONDS", 2.5)
    monkeypatch.setattr(article_page, "PAGE_CONCURRENCY", 1)
    urls = _urls(*"abcde")

    async def answer(request):
        await asyncio.sleep(1)
        return _html()

    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=answer)
        async with _reading([_article(u) for u in urls]) as pages:
            # Waited on alone: nothing it waits for finishes before the limit, others do.
            (last,) = await pages([_article(urls[-1])])
            out = await pages([_article(u) for u in urls])

    assert route.call_count == len(urls)
    assert "Paragraph 11" in last.content
    assert all("Paragraph 11" in a.content for a in out)


async def test_after_the_wait_limit_a_page_not_read_is_its_feed_text_for_good(
    monkeypatch,
) -> None:
    # The late pages would answer at 4s, long after the 2s limit; the second ask comes after 4s.
    monkeypatch.setattr(article_page, "PAGE_WAIT_SECONDS", 2)
    quick, late, unasked = _urls("quick", "late", "unasked")
    arrived = threading.Event()

    async def eventually(request):
        await asyncio.sleep(4)
        arrived.set()
        return _html()

    articles = [_article(quick), _article(late), _article(unasked)]
    async with respx.mock:
        answered = respx.get(quick).mock(return_value=_html())
        stalled = respx.get(late).mock(side_effect=eventually)
        unread = respx.get(unasked).mock(side_effect=eventually)
        async with _reading(articles) as pages:
            first = await pages([articles[1]])
            await asyncio.sleep(3)
            again = await pages(articles)

    # Giving up stopped the reading, so neither late answer ever returned.
    assert (answered.call_count, stalled.call_count, unread.call_count) == (1, 0, 0)
    assert not arrived.is_set()
    assert pages.gave_up == 2
    assert first == [articles[1]]
    assert "Paragraph 11" in again[0].content
    assert again[1:] == articles[1:]


async def test_a_crashed_reader_leaves_every_article_on_its_feed_text(monkeypatch) -> None:
    def no_client():
        raise RuntimeError("no client")

    monkeypatch.setattr(article_page, "_page_client", no_client)
    articles = [_article(u) for u in _urls("one", "two")]
    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(return_value=_html())
        async with _reading(articles) as pages:
            out = await asyncio.wait_for(pages(articles), timeout=30)

    assert route.call_count == 0
    assert out == articles
    assert pages.error == "no client"


async def test_leaving_mid_read_stops_the_reading_at_once(monkeypatch) -> None:
    # Left alone, the reading would run on for a minute, far past the 10s this waits for it.
    monkeypatch.setattr(article_page, "PAGE_TIMEOUT_SECONDS", 120)
    started = threading.Event()

    async def stall(request):
        started.set()
        await asyncio.sleep(60)
        return _html()

    articles = [_article(u) for u in _urls("one", "two")]
    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=stall)
        async with _reading(articles) as pages:
            await asyncio.to_thread(started.wait, 30)
            leaving = time.monotonic()
        left_after = time.monotonic() - leaving
        for _ in range(500):
            if not _reader_threads():
                break
            await asyncio.sleep(0.02)

    # Far less than the minute the pages would take.
    assert left_after < 5
    assert _reader_threads() == []
    assert route.call_count == 0
    assert await pages(articles) == articles


async def test_the_reader_times_itself_until_every_article_is_settled() -> None:
    url = _urls("slow")[0]
    release = threading.Event()

    async def held(request):
        await asyncio.to_thread(release.wait, 60)
        return _html()

    async with respx.mock:
        route = respx.get(url).mock(side_effect=held)
        async with _reading([_article(url), _article(_urls("letter")[0], source=LETTERS)]) as pages:
            await asyncio.sleep(0.1)
            still_out = pages.seconds
            release.set()
            (out, _) = await pages([_article(url), _article(_urls("letter")[0], source=LETTERS)])
            # Before leaving, which settles and times whatever is left.
            read_in = pages.seconds

    assert route.call_count == 1
    assert still_out is None
    assert read_in >= 0.1
    assert "Paragraph 11" in out.content
    assert pages.gave_up == 0


@pytest.mark.parametrize("hung_at", [0, 5, 30])
async def test_one_hung_extraction_costs_its_own_page_alone(monkeypatch, hung_at: int) -> None:
    # A real extraction takes far less than 3s; without the limit the hung one stalls past 10s.
    monkeypatch.setattr(article_page, "EXTRACT_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(article_page, "PAGE_WAIT_SECONDS", 10)
    real = article_page.page_text
    release = threading.Event()

    def page_text(markup):
        if "Hung page" in markup:
            release.wait(300)
        return real(markup)

    monkeypatch.setattr(article_page, "page_text", page_text)
    urls = _urls(*(str(i) for i in range(40)))
    articles = [_article(u) for u in urls]

    def answer(request):
        return _html(f"Hung page. {BODY}") if str(request.url) == urls[hung_at] else _html()

    try:
        async with respx.mock:
            route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=answer)
            async with _reading(articles) as pages:
                out = await asyncio.wait_for(pages(articles), timeout=120)
    finally:
        release.set()

    assert route.call_count == len(urls)
    assert [a.url for a in out if a.content == TEASER] == [urls[hung_at]]
    assert sum("Paragraph 11" in a.content for a in out) == len(urls) - 1
    assert pages.gave_up == 0


async def test_downloaded_pages_waiting_for_extraction_are_at_most_the_concurrency(
    monkeypatch,
) -> None:
    real = article_page.page_text
    lock = threading.Lock()
    asked = extracted = backlog = 0

    def slow_page_text(markup):
        nonlocal extracted
        time.sleep(0.02)
        with lock:
            extracted += 1
        return real(markup)

    def answer(request):
        nonlocal asked, backlog
        with lock:
            asked += 1
            backlog = max(backlog, asked - extracted)
        return _html()

    monkeypatch.setattr(article_page, "page_text", slow_page_text)
    urls = _urls(*(str(i) for i in range(PAGE_CONCURRENCY * 3)))
    async with respx.mock:
        route = respx.get(url__startswith="https://pjwu.test/").mock(side_effect=answer)
        async with _reading([_article(u) for u in urls]) as pages:
            out = await pages([_article(u) for u in urls])

    assert route.call_count == len(urls)
    assert all("Paragraph 11" in a.content for a in out)
    assert backlog <= PAGE_CONCURRENCY


# A hosted tenant's run whose container has no internet of its own asks the hosted Worker's page
# gateway for each page (ADR-0118); respx answers as that gateway does.
GATEWAY = "http://pages.cyris/t/alpha/page"


async def _lengthen_through_gateway(articles: list[Article]) -> list[Article]:
    return await lengthen_articles(
        articles, summarize_snippet_length=WINDOW, sources=SOURCES, pages_gateway=GATEWAY
    )


def _gateway_page(
    url: str, body: bytes | None = None, content_type: str = "text/html"
) -> httpx.Response:
    return httpx.Response(
        200,
        content=_page().encode() if body is None else body,
        headers={"Content-Type": content_type, "Content-Location": url},
    )


async def test_through_the_gateway_a_teaser_asks_the_gateway_and_never_the_site() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        site = respx.get(url).mock(return_value=_html())
        gateway = respx.get(GATEWAY, params={"url": url}).mock(return_value=_gateway_page(url))
        (out,) = await _lengthen_through_gateway([_article(url)])

    assert site.call_count == 0
    assert gateway.call_count == 1
    assert "Paragraph 11 explains why standards" in out.content
    assert "Site footer" not in out.content


async def test_through_the_gateway_the_page_is_read_beside_the_run_too() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        site = respx.get(url).mock(return_value=_html())
        gateway = respx.get(GATEWAY, params={"url": url}).mock(return_value=_gateway_page(url))
        async with read_pages(
            [_article(url)], summarize_snippet_length=WINDOW, sources=SOURCES, pages_gateway=GATEWAY
        ) as pages:
            (out,) = await pages([_article(url)])

    assert site.call_count == 0
    assert gateway.call_count == 1
    assert "Paragraph 11 explains why standards" in out.content


async def test_through_the_gateway_the_charset_the_site_named_is_decoded_here() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    body = (
        "<html><body><article><p>"
        + "標準由他人設定，影響我們選擇的工作。" * 20
        + "</p></article></body></html>"
    )
    async with respx.mock:
        gateway = respx.get(GATEWAY, params={"url": url}).mock(
            return_value=_gateway_page(url, body.encode("big5"), "text/html; charset=big5")
        )
        (out,) = await _lengthen_through_gateway([_article(url)])

    assert gateway.call_count == 1
    assert "標準由他人設定" in out.content


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx.Response(422, json={"refused": "url_host"}), "refused by the page gateway"),
        (httpx.Response(502, json={"failed": "HTTP 404"}), "not read by the page gateway"),
        (httpx.Response(502, json={"failed": "no page within 8s"}), "no page within 8s"),
        (httpx.Response(403, json={"error": "tenant bravo is not this run's"}), "HTTP 403"),
    ],
    ids=["refused", "failed", "timed-out", "wiring"],
)
async def test_through_the_gateway_a_page_it_refuses_or_cannot_read_keeps_the_feed_text(
    answer: httpx.Response, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        site = respx.get(url).mock(return_value=_html())
        gateway = respx.get(GATEWAY, params={"url": url}).mock(return_value=answer)
        with caplog.at_level(logging.INFO, logger=article_page.__name__):
            (out,) = await _lengthen_through_gateway([_article(url)])

    assert out.content == TEASER
    assert site.call_count == 0
    assert gateway.call_count == 1
    assert reason in caplog.text


@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "application/pdf"},
        {},
        {"Content-Type": "text/html", "Content-Encoding": "gzip"},
    ],
    ids=["pdf", "no-type", "encoded"],
)
async def test_through_the_gateway_a_page_is_still_judged_here(headers: dict) -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        body = _page().encode()
        if headers.get("Content-Encoding") == "gzip":
            body = gzip.compress(body)
        gateway = respx.get(GATEWAY, params={"url": url}).mock(
            return_value=httpx.Response(200, content=body, headers=headers)
        )
        (out,) = await _lengthen_through_gateway([_article(url)])

    assert gateway.call_count == 1
    assert out.content == TEASER


class _CutOff(httpx.AsyncByteStream):
    """A body the gateway cuts off part-way, past its cap or its deadline."""

    async def __aiter__(self):
        yield b"<html><body><article><p>"
        raise httpx.ReadError("the gateway cut the page off")


async def test_through_the_gateway_a_page_cut_off_part_way_keeps_the_feed_text() -> None:
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        gateway = respx.get(GATEWAY, params={"url": url}).mock(
            return_value=httpx.Response(
                200,
                stream=_CutOff(),
                headers={"Content-Type": "text/html", "Content-Location": url},
            )
        )
        (out,) = await _lengthen_through_gateway([_article(url)])

    assert gateway.call_count == 1
    assert out.content == TEASER


async def test_through_the_gateway_the_cap_still_counts_the_bytes(monkeypatch) -> None:
    monkeypatch.setattr(article_page, "MAX_PAGE_BYTES", 1024)
    url = "https://pjwu.test/writing/others-standards/"
    async with respx.mock:
        gateway = respx.get(GATEWAY, params={"url": url}).mock(return_value=_gateway_page(url))
        (out,) = await _lengthen_through_gateway([_article(url)])

    assert gateway.call_count == 1
    assert out.content == TEASER


async def test_through_the_gateway_an_address_never_read_is_never_asked() -> None:
    async with respx.mock:
        gateway = respx.get(GATEWAY).mock(return_value=_gateway_page("x"))
        await _lengthen_through_gateway(
            [_article("http://127.0.0.1/admin"), _article("https://pjwu.test/a#one")]
        )

    assert gateway.call_count == 0
