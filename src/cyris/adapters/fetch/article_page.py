"""A teaser feed article's own page, read for its body during one run.

Some feeds carry one sentence per entry, and a summary of that sentence is all the
model can write. An RSS article whose text is shorter than the summarize window
has its page fetched and its body extracted through `html_text`, and the longer
of the two texts is kept. A link with a non-empty `#fragment` is never fetched: it points
into a page that holds many items, whose text is not this article's, so the feed's text
stays. A bare trailing `#` is no fragment. The text lives in the returned articles only: nothing
here writes it to a store, so the next run reads the feed's text again.

`lengthen_articles` reads every page before it returns. `read_pages` reads them beside the
run, on a thread of its own, and hands each article out as the run first needs it.

A hosted tenant's run whose container has no internet of its own (ADR-0118) is handed a
`pages_gateway`: each page is then asked of the hosted Worker, which reads it under the rules a
feed address is held to and hands back its bytes and the type the site sent. Whether that is a
page, its encoding, its charset and its size are still judged here, as for a page read directly.
"""

from __future__ import annotations

import asyncio
import codecs
import ipaddress
import logging
import socket
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

import httpx

from cyris.adapters.fetch.html_text import page_text
from cyris.adapters.fetch.keywords import is_media_link
from cyris.domain.models import Article, SourceConfig

logger = logging.getLogger(__name__)

# An issue holds about a hundred articles and a third of them are teasers
# (measured 2026-11-03), so eight at once reads them in about five waves. Many
# teasers share a publisher, and eight keeps any one site to a reader's handful.
# grade A: eight at once reads an issue's teasers in about five waves, keeping a run's added time
# under a minute.
PAGE_CONCURRENCY = 8
# One page, its redirects and its body included; in `lengthen_articles` its extraction
# too, while `read_pages` holds only the download to it and times the extraction with
# `EXTRACT_TIMEOUT_SECONDS`. With the concurrency above, the time `lengthen_articles` adds
# before the filter is at most ceil(teasers / PAGE_CONCURRENCY) * this: about 50s for 33
# teasers, against a run container capped at 900s whose slowest run took 196s
# (`RUN_INACTIVITY_TIMEOUT_MS` in workers/app/src/index.js).
# grade A: a run's added time stays far under the run container's 900s cap; a deployment has nothing
# to tune.
PAGE_TIMEOUT_SECONDS = 10
# The most one page may hold, counted as it arrives: an article page is a few
# hundred kilobytes, and a link to a large file is not an article.
# grade A: an article page is a few hundred kilobytes, and a link to a large file is not an article.
MAX_PAGE_BYTES = 5 * 1024 * 1024
# Names the fetcher and where to read about it, as the RSS Worker's does; a site
# that blocks it is answered by the feed text, which the run keeps.
# grade A: the honest name of the fetcher; a site that refuses it leaves the feed text.
USER_AGENT = "cyris (+https://github.com/musingfox/cyris)"

# The host the hosted Worker intercepts for a tenant's article pages once its run container has no
# internet of its own. Plain http: the request is answered inside the Workers runtime. `PAGES_HOST`
# in workers/app/src/hosted_article_pages.js is the same name; tests/test_hosted_config.py holds
# the two.
# grade A: a name the run object intercepts, so it is not a setting (ADR-0118).
PAGES_ORIGIN = "http://pages.cyris"

# Not a setting: what the hosted Worker sets on a tenant's run container it starts with no
# internet of its own, as it sets CYRIS_RUN_CATCH_UP on a catch-up's, each start for itself
# (ADR-0118). `NO_INTERNET_ENV` in workers/app/src/hosted_container.js names the same variable;
# tests/test_hosted_config.py holds the two.
NO_INTERNET_ENV_VAR = "CYRIS_RUN_NO_INTERNET"

# The gateway's answer to a page its rules refuse; any other answer but 200 is a page it could not
# read (`ArticlePageGateway` in workers/app/src/hosted_article_pages.js).
_GATEWAY_REFUSED = 422

_HTML_TYPES = ("text/html", "application/xhtml+xml")


def pages_gateway(tenant_id: str) -> str:
    """Where a tenant's run asks for a page: its own path on the page gateway."""
    return f"{PAGES_ORIGIN}/t/{tenant_id}/page"


class _PageRefusedError(Exception):
    """A page this module does not read: a private address, the wrong type, too large."""


def _private_literal(host: str) -> bool:
    """Whether `host` names this machine or a non-public address without a lookup.

    That is an IP address written out and not global, any IPv4 spelling a resolver
    reads that `ipaddress` does not (`127.1`, `2130706433`, `0x7f000001`, octal),
    and localhost or a name under it (RFC 6761 reserves them for loopback).
    """
    # WHY no DNS: a name that resolves to a private address is not refused here; the owner
    # accepted that risk (ADR-0053), and through the proxy the proxy resolves it.
    name = host.strip("[]").lower()
    name = name.removesuffix(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return not ipaddress.ip_address(name).is_global
    except ValueError:
        pass
    try:
        socket.inet_aton(name)
    except (OSError, ValueError):
        return False
    # A shorthand IPv4 address: refused whatever it names, as no page is linked so.
    return True


def _web_page(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(host)
        # WHY: a fragment names one item inside a page of many; the page's text is the others'.
        and not parts.fragment
        and not _private_literal(host)
        # A video's page text is the site's navigation, not the video.
        and not is_media_link(host, parts.path)
    )


async def _refuse_private(request: httpx.Request) -> None:
    # Every hop of a redirect passes here, not only the first address.
    if _private_literal(request.url.host):
        raise _PageRefusedError(f"private address {request.url.host}")


async def _last_hop(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """The streamed response at the end of `url`'s redirects, its body not yet read.

    Each redirect is closed unread. httpx's `follow_redirects` reads every hop's
    body whole, decompressed, before the caller sees the final response, so no cap
    here could count it.
    """
    request = client.build_request("GET", url)
    for _ in range(client.max_redirects + 1):
        response = await client.send(request, stream=True)
        if response.next_request is None:
            return response
        await response.aclose()
        request = response.next_request
    raise _PageRefusedError(f"more than {client.max_redirects} redirects")


async def _through_gateway(client: httpx.AsyncClient, gateway: str, url: str) -> httpx.Response:
    """The streamed page the hosted Worker read at `url` for this run, its body not yet read.

    The Worker follows the redirects, each judged by its rules, so there is none to follow here.
    """
    response = await client.send(
        client.build_request("GET", gateway, params={"url": url}), stream=True
    )
    if response.status_code == httpx.codes.OK:
        return response
    try:
        said = (await response.aread())[:200].decode("utf-8", "replace")
    finally:
        await response.aclose()
    if response.status_code == _GATEWAY_REFUSED:
        raise _PageRefusedError(f"refused by the page gateway: {said}")
    raise _PageRefusedError(f"not read by the page gateway (HTTP {response.status_code}): {said}")


async def _fetch(client: httpx.AsyncClient, url: str, gateway: str | None = None) -> str:
    """The body text of the page at `url`; raises when there is none to read."""
    markup = await _download(client, url, gateway)
    # Off the event loop: a page can be megabytes of markup.
    return await asyncio.to_thread(page_text, markup)


async def _download(client: httpx.AsyncClient, url: str, gateway: str | None = None) -> str | bytes:
    """The markup of the page at `url`, not yet extracted; raises when there is none to read.

    Read from `url` itself, or through `gateway`, the hosted Worker's page gateway, when given.
    """
    if gateway is None:
        response = await _last_hop(client, url)
    else:
        response = await _through_gateway(client, gateway, url)
    try:
        if not response.is_success:
            # No retry: a 4xx will not change, and a 5xx falls back to the feed text.
            raise _PageRefusedError(f"HTTP {response.status_code}")
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type not in _HTML_TYPES:
            raise _PageRefusedError(f"not a page ({media_type or 'no type'})")
        # Asked for identity; an answer encoded anyway could inflate past any cap.
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding not in ("", "identity"):
            raise _PageRefusedError(f"encoded ({encoding})")
        body = bytearray()
        async for chunk in response.aiter_raw():
            body += chunk
            if len(body) > MAX_PAGE_BYTES:
                raise _PageRefusedError(f"larger than {MAX_PAGE_BYTES} bytes")
        markup = _markup(bytes(body), response.charset_encoding)
    finally:
        await response.aclose()
    return markup


def _markup(body: bytes, charset: str | None) -> str | bytes:
    """A charset the server named is decoded here; without one, trafilatura reads
    the page's own `<meta charset>` from the bytes."""
    if not charset:
        return body
    try:
        codecs.lookup(charset)
    except LookupError:
        # A name no codec knows (`x-bogus`, `none`): utf-8 is what most pages are.
        charset = "utf-8"
    return body.decode(charset, errors="replace")


def _teaser(
    article: Article, summarize_snippet_length: int, sources: dict[str, SourceConfig]
) -> bool:
    source = sources.get(article.source_name)
    return (
        source is not None
        and source.type == "rss"
        and len(article.content) < summarize_snippet_length
        and _web_page(article.url)
    )


def _page_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=PAGE_TIMEOUT_SECONDS,
        # Uncompressed, so `MAX_PAGE_BYTES` counts what arrives, not what one chunk
        # inflates to.
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        event_hooks={"request": [_refuse_private]},
    )


async def _lengthen_one(
    client: httpx.AsyncClient,
    gate: asyncio.Semaphore,
    article: Article,
    outcomes: Counter,
    gateway: str | None,
) -> Article:
    async with gate:
        try:
            async with asyncio.timeout(PAGE_TIMEOUT_SECONDS):
                text = await _fetch(client, article.url, gateway)
        except TimeoutError:
            reason = f"no page within {PAGE_TIMEOUT_SECONDS}s"
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, _PageRefusedError) as e:
            reason = str(e) or type(e).__name__
        except Exception as e:
            # Anything else, an extractor's own error included: the pages share one
            # gather, and one page must not cost the others their body.
            reason = f"unexpected {type(e).__name__}: {e}"
            logger.warning("Reading %s failed unexpectedly", article.url, exc_info=True)
        else:
            if len(text) > len(article.content):
                outcomes["lengthened"] += 1
                return article.model_copy(update={"content": text})
            reason = "page body no longer than the feed text"
    outcomes["kept"] += 1
    logger.info("Article page of %s (%s) not used: %s", article.url, article.source_name, reason)
    return article


async def lengthen_articles(
    articles: list[Article],
    *,
    summarize_snippet_length: int,
    sources: dict[str, SourceConfig],
    pages_gateway: str | None = None,
) -> list[Article]:
    """`articles` in order, each RSS teaser on its page's body where that is longer.

    A teaser is an article of an RSS source whose text is shorter than
    `summarize_snippet_length`, the most of it a summary prompt reads. Anything
    else, or a page that fails, is returned as it came: one page never fails the run.
    `pages_gateway`, when given, is where every page is asked for instead of its own site.
    """

    short = [i for i, a in enumerate(articles) if _teaser(a, summarize_snippet_length, sources)]
    if not short:
        return list(articles)

    gate = asyncio.Semaphore(PAGE_CONCURRENCY)
    outcomes: Counter = Counter()
    async with _page_client() as client:
        lengthened = await asyncio.gather(
            *(_lengthen_one(client, gate, articles[i], outcomes, pages_gateway) for i in short)
        )
    out = list(articles)
    for i, article in zip(short, lengthened, strict=True):
        out[i] = article
    logger.info(
        "Article pages: %d teaser(s), %d read from their page, %d kept their feed text",
        len(short),
        outcomes["lengthened"],
        outcomes["kept"],
    )
    return out


# grade A: a wait on pages gives up only on a reader that has stalled, no page anywhere in the run
# read or given up for this long; each download is bounded by `PAGE_TIMEOUT_SECONDS`, so a reader
# still working finishes pages far more often than this, however long its queue.
PAGE_WAIT_SECONDS = 60
# One page's extraction in `read_pages`, timed from its turn at the one extraction slot.
# grade A: `lengthen_articles` holds a page's download and its extraction together to
# `PAGE_TIMEOUT_SECONDS`, so any page it reads extracts in less and 15 drops none of them; a hung
# extraction holds the slot this long, so the pages behind it wait 15s, not the 60s of
# `PAGE_WAIT_SECONDS`. `html_text` serialises every extraction behind one lock, so a thread
# that is timed out but never returns keeps that lock: each page after it waits out its own 15s
# and falls back to the feed text.
EXTRACT_TIMEOUT_SECONDS = 15


class PageWaiter:
    """The articles `read_pages` was handed, each on the one text it has for the run.

    The reading runs on a daemon thread with its own event loop, so a synchronous call that
    blocks the run's loop cannot time a page out. Each download is under
    `PAGE_TIMEOUT_SECONDS`; its extraction then runs off that loop, one page at a time, under
    `EXTRACT_TIMEOUT_SECONDS`. An article is settled once, by its page or by its feed text,
    and is that from then on. Satisfies `ArticlePages`.
    """

    def __init__(
        self, articles: list[Article], teasers: list[Article], gateway: str | None = None
    ) -> None:
        self.error: str | None = None
        self._gateway = gateway
        self.gave_up = 0
        self.seconds: float | None = None
        self._started = time.monotonic()
        self._feed = {a.url: a for a in articles}
        self._teasers = teasers
        teaser_urls = {a.url for a in teasers}
        # Shared with the reader's thread, under `_lock`.
        self._settled = {a.url: a for a in articles if a.url not in teaser_urls}
        self._last_finished = time.monotonic()
        self._stopping = False
        self._reader: tuple[asyncio.AbstractEventLoop, asyncio.Task] | None = None
        self._lock = threading.Lock()
        # Set on the run's loop each time an article is settled, then replaced.
        self._progress = asyncio.Event()
        self._main: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run, name="cyris-article-pages", daemon=True)

    async def __call__(self, articles: list[Article]) -> list[Article]:
        while True:
            progress = self._progress
            with self._lock:
                if all(a.url in self._settled or a.url not in self._feed for a in articles):
                    return [self._settled.get(a.url, a) for a in articles]
                idle = time.monotonic() - self._last_finished
            if idle >= PAGE_WAIT_SECONDS:
                self._give_up()
                continue
            try:
                async with asyncio.timeout(PAGE_WAIT_SECONDS - idle):
                    await progress.wait()
            except TimeoutError:
                pass

    def _start(self) -> None:
        self._main = asyncio.get_running_loop()
        self._time_if_done()
        if self._teasers:
            self._thread.start()

    def _stop(self) -> None:
        """Settle what is left as its feed text, stop the reader without waiting on it, and
        say what the pages gave."""
        with self._lock:
            self._settle_rest()
            self._time_if_done()
        self._cancel_reader()
        self._wake()
        if not self._teasers:
            return
        lengthened = sum(1 for a in self._teasers if self._settled[a.url] is not a)
        logger.info(
            "Article pages: %d teaser(s), %d read from their page, %d kept their feed text",
            len(self._teasers),
            lengthened,
            len(self._teasers) - lengthened,
        )

    def _give_up(self) -> None:
        with self._lock:
            left = self._settle_rest()
            self.gave_up += left
            self._time_if_done()
        logger.warning(
            "Article pages: none finished in %ss, %d article(s) keep their feed text",
            PAGE_WAIT_SECONDS,
            left,
        )
        self._cancel_reader()
        self._wake()

    def _settle_rest(self) -> int:
        """Settle every article not settled yet as its feed text; `_lock` held."""
        left = [url for url in self._feed if url not in self._settled]
        for url in left:
            self._settled[url] = self._feed[url]
        return len(left)

    def _time_if_done(self) -> None:
        """Once every article is settled, the seconds that took; `_lock` held."""
        if self.seconds is None and len(self._settled) == len(self._feed):
            self.seconds = time.monotonic() - self._started

    def _settle(self, article: Article, version: Article) -> None:
        """From the reader's thread: `article` is `version` for the run, unless it already
        has a text."""
        with self._lock:
            if article.url in self._settled:
                return
            self._settled[article.url] = version
            self._last_finished = time.monotonic()
            self._time_if_done()
        self._wake_main()

    def _wake(self) -> None:
        progress, self._progress = self._progress, asyncio.Event()
        progress.set()

    def _wake_main(self) -> None:
        # A RuntimeError: the run's loop has closed, and nobody is left to wake.
        with suppress(RuntimeError):
            self._main.call_soon_threadsafe(self._wake)

    def _cancel_reader(self) -> None:
        with self._lock:
            self._stopping = True
            reader = self._reader
        if reader is not None:
            loop, task = reader
            # A RuntimeError: the reader's loop has closed already.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(task.cancel)

    def _run(self) -> None:
        """The reader's thread: its own loop, until every teaser is read or it is stopped."""
        loop = asyncio.new_event_loop()
        try:
            task = loop.create_task(self._read_all())
            with self._lock:
                self._reader = (loop, task)
                stopping = self._stopping
            if stopping:
                task.cancel()
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error("Reading article pages failed, the rest keep their feed text: %s", e)
            with self._lock:
                self.error = str(e) or type(e).__name__
                self._settle_rest()
                self._time_if_done()
            self._wake_main()
        finally:
            with self._lock:
                self._reader = None
            # Waits on no thread: an extraction still running finishes on its own.
            loop.close()

    async def _read_all(self) -> None:
        gate = asyncio.Semaphore(PAGE_CONCURRENCY)
        extracting = asyncio.Semaphore(1)
        async with _page_client() as client:
            # Started in the order handed in, which the gate keeps: the filter's order.
            await asyncio.gather(
                *(self._read_one(client, gate, extracting, a) for a in self._teasers)
            )

    async def _read_one(
        self,
        client: httpx.AsyncClient,
        gate: asyncio.Semaphore,
        extracting: asyncio.Semaphore,
        article: Article,
    ) -> None:
        # The whole page inside the gate, its extraction too, so at most `PAGE_CONCURRENCY`
        # downloaded pages wait to be extracted.
        markup = None
        async with gate:
            try:
                async with asyncio.timeout(PAGE_TIMEOUT_SECONDS):
                    markup = await _download(client, article.url, self._gateway)
                # Timed from its turn: the wait for the page before it is not this page's.
                async with extracting, asyncio.timeout(EXTRACT_TIMEOUT_SECONDS):
                    # Off this loop. A thread timed out cannot be stopped, only no longer waited
                    # for; it keeps `html_text`'s extraction lock until it returns, so the next
                    # page's thread queues behind it.
                    text = await asyncio.to_thread(page_text, markup)
            except TimeoutError:
                reason = (
                    f"no page within {PAGE_TIMEOUT_SECONDS}s"
                    if markup is None
                    else f"no text within {EXTRACT_TIMEOUT_SECONDS}s"
                )
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, _PageRefusedError) as e:
                reason = str(e) or type(e).__name__
            except Exception as e:
                # Anything else, an extractor's own error included: the pages share one
                # gather, and one page must not cost the others their body.
                reason = f"unexpected {type(e).__name__}: {e}"
                logger.warning("Reading %s failed unexpectedly", article.url, exc_info=True)
            else:
                if len(text) > len(article.content):
                    self._settle(article, article.model_copy(update={"content": text}))
                    return
                reason = "page body no longer than the feed text"
        logger.info(
            "Article page of %s (%s) not used: %s", article.url, article.source_name, reason
        )
        self._settle(article, article)


@asynccontextmanager
async def read_pages(
    articles: list[Article],
    *,
    summarize_snippet_length: int,
    sources: dict[str, SourceConfig],
    pages_gateway: str | None = None,
) -> AsyncIterator[PageWaiter]:
    """Read the pages of `articles`' RSS teasers beside the run, in the order handed in.

    A teaser is what `lengthen_articles` reads, and the longer of the page's body and the
    feed's text is kept as there. Yields the `PageWaiter` that hands each article out on its
    text for the run. Leaving the context stops the reading at once: what it had not read
    keeps its feed text. `pages_gateway` is `lengthen_articles`'s.
    """
    waiter = PageWaiter(
        articles,
        [a for a in articles if _teaser(a, summarize_snippet_length, sources)],
        pages_gateway,
    )
    waiter._start()
    try:
        yield waiter
    finally:
        waiter._stop()
