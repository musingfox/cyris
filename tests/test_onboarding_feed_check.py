"""The onboarding wizard's "Add your own feed": `POST /api/onboarding/feed-check`.

The handler is called directly with the body the page sends, over the real
`FeedChecker` and its `HttpClient`; respx answers every address, so no test
reaches the network. What a browser does with the answer is
`scripts/onboarding_probe.py`'s.
"""

import asyncio
import gzip
import json
import logging
import signal
import threading
import urllib.request
from pathlib import Path

import httpcore
import httpx
import pytest
import respx
from fakes import SqliteD1

import cyris
from cyris.adapters.fetch import feed_check
from cyris.adapters.fetch.feed_check import (
    MAX_BYTES,
    MAX_REDIRECTS,
    CheckedFeed,
    FeedChecker,
    FeedCheckError,
    GuardedHttp,
    feed_link,
    unique_name,
)
from cyris.adapters.store.source_store import D1SourceStore
from cyris.domain.models import SourceConfig
from cyris.entrypoints.triage_server import TriageServer

pytestmark = pytest.mark.integration

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Slow Reads</title><link>https://slow.test/</link>
<item><title>One</title><link>https://slow.test/1</link>
<pubDate>Mon, 19 Oct 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Notes</title>
<id>urn:atom-notes</id><updated>2026-10-19T08:00:00Z</updated>
<entry><title>First</title><id>urn:atom-notes:1</id><link href="https://atom.test/1"/>
<updated>2026-10-19T08:00:00Z</updated></entry>
</feed>"""

EMPTY_RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Nothing Yet</title><link>https://empty.test/</link>
</channel></rss>"""

HOME = """<!doctype html><html><head><title>Slow Reads</title>
<link rel="stylesheet" href="/style.css">
<link rel="alternate" type="application/json" href="/feed.json">
<link rel="alternate" type="application/rss+xml" title="RSS" href="/feed.xml">
<link rel="alternate" type="application/atom+xml" href="/atom.xml">
</head><body>Home</body></html>"""

BARE_HOME = "<!doctype html><html><head><title>No feed</title></head><body>Hi</body></html>"

XML = {"Content-Type": "application/rss+xml; charset=utf-8"}
HTML = {"Content-Type": "text/html; charset=utf-8"}


class Request:
    """What the handler reads of a request: its JSON body, and the languages it asks for."""

    def __init__(self, body, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self.headers = headers or {}

    async def json(self):
        return self._body


@pytest.fixture(autouse=True)
def _no_proxy_in_the_environment(monkeypatch) -> None:
    """The strict transport unless a test names a proxy, whatever the shell running the suite
    sets."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


# Every test host resolves here, as a public address would; no test asks real DNS.
PUBLIC = "93.184.216.34"


async def _public(host: str) -> list[str]:
    return [PUBLIC]


def _server(
    sources: list[SourceConfig] = (), resolve=_public, values: dict | None = None
) -> TriageServer:
    store = D1SourceStore(SqliteD1())
    for source in sources:
        store.upsert(source)
    return TriageServer(
        source_store=store,
        feed_checker=FeedChecker(GuardedHttp(resolve=resolve)),
        values=values,
    )


async def _check(server: TriageServer, url: str, taken=(), headers=None) -> tuple[int, dict]:
    request = Request({"url": url, "taken": list(taken)}, headers)
    response = await server._handle_post_feed_check(request)
    return response.status, json.loads(response.text)


class TestAFeedThatPasses:
    async def test_an_rss_feed_is_named_by_its_own_title(self) -> None:
        async with respx.mock:
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert (status, body) == (
            200,
            {"ok": True, "name": "Slow Reads", "url": "https://slow.test/feed.xml"},
        )
        assert feed.call_count == 1
        assert feed.calls.last.request.headers["Accept-Encoding"] == "identity"

    async def test_an_atom_feed_is_named_by_its_own_title(self) -> None:
        async with respx.mock:
            feed = respx.get("https://atom.test/atom").mock(
                return_value=httpx.Response(
                    200, content=ATOM, headers={"Content-Type": "application/atom+xml"}
                )
            )

            status, body = await _check(_server(), "  https://atom.test/atom  ")

        assert (status, body["name"], body["url"]) == (200, "Atom Notes", "https://atom.test/atom")
        assert feed.call_count == 1

    async def test_a_home_page_is_followed_to_the_first_rss_or_atom_feed_it_links(self) -> None:
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text=HOME, headers=HTML)
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(_server(), "https://slow.test/")

        # The JSON feed comes first on the page, and is not a type either parser reads.
        assert (status, body["name"], body["url"]) == (
            200,
            "Slow Reads",
            "https://slow.test/feed.xml",
        )
        assert home.call_count == 1
        assert feed.call_count == 1

    @pytest.mark.parametrize("element", ["a", "section"])
    def test_only_a_link_element_names_the_feed(self, element: str) -> None:
        wrong = (
            f'<{element} rel="alternate" type="application/rss+xml" href="/wrong.xml">x</{element}>'
        )
        right = '<link rel="alternate" type="application/rss+xml" href="/feed.xml">'

        assert feed_link(f"<html><body>{wrong}</body></html>", "https://slow.test/") is None
        page = f"<html><body>{wrong}{right}</body></html>"
        assert feed_link(page, "https://slow.test/") == "https://slow.test/feed.xml"


class TestARefusal:
    async def test_a_home_page_without_a_feed_link_is_refused_by_name(self) -> None:
        async with respx.mock:
            home = respx.get("https://bare.test/").mock(
                return_value=httpx.Response(200, text=BARE_HOME, headers=HTML)
            )

            status, body = await _check(_server(), "https://bare.test/")

        assert status == 422 and not body["ok"]
        assert body["error"] == (
            "The page at https://bare.test/ links no RSS or Atom feed. "
            "Find the feed's own address on the site and paste that."
        )
        assert home.call_count == 1

    async def test_an_http_error_names_the_status_quotes_nothing_and_is_asked_once(self) -> None:
        async with respx.mock:
            gone = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(
                    404, text="no such feed", headers={"Content-Type": "text/plain"}
                )
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"] == (
            # The body is never read back: the server's answer is not the reader's to see.
            "https://slow.test/feed.xml answered HTTP 404. "
            "Check the address, or paste the feed's own address."
        )
        # A 4xx is not tried again.
        assert gone.call_count == 1

    async def test_a_400_answer_is_refused_by_its_status(self) -> None:
        checker = FeedChecker(GuardedHttp(resolve=_public))
        async with respx.mock:
            bad = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(400, content=RSS, headers=XML)
            )
            with pytest.raises(FeedCheckError) as caught:
                await checker.check("https://slow.test/feed.xml")

        assert (caught.value.code, caught.value.fields.get("status")) == ("http_status", "400")
        assert bad.call_count == 1

    async def test_an_html_error_page_is_not_quoted(self) -> None:
        async with respx.mock:
            down = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(503, text="<html>busy</html>", headers=HTML)
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith("https://slow.test/feed.xml answered HTTP 503. ")
        assert down.call_count == 1

    async def test_an_address_that_cannot_be_reached_says_so(self) -> None:
        async with respx.mock:
            refused = respx.get("https://down.test/feed").mock(
                side_effect=httpx.ConnectError("connection refused")
            )

            status, body = await _check(_server(), "https://down.test/feed")

        assert status == 422
        assert body["error"] == (
            "Could not reach https://down.test/feed (connection refused). "
            "Check the address and try again."
        )
        assert refused.call_count == 1

    async def test_a_feed_with_no_article_is_refused(self) -> None:
        async with respx.mock:
            feed = respx.get("https://empty.test/rss").mock(
                return_value=httpx.Response(200, content=EMPTY_RSS, headers=XML)
            )

            status, body = await _check(_server(), "https://empty.test/rss")

        assert status == 422
        assert body["error"] == "The feed at https://empty.test/rss has no articles yet."
        assert feed.call_count == 1

    async def test_something_that_is_neither_page_nor_feed_is_not_a_feed(self) -> None:
        async with respx.mock:
            image = respx.get("https://slow.test/logo.png").mock(
                return_value=httpx.Response(
                    200, content=b"\x89PNG", headers={"Content-Type": "image/png"}
                )
            )

            status, body = await _check(_server(), "https://slow.test/logo.png")

        assert status == 422
        assert body["error"].startswith("https://slow.test/logo.png is not an RSS or Atom feed.")
        assert image.call_count == 1

    @pytest.mark.parametrize("url", ["", "slow.test/feed.xml", "ftp://slow.test/feed"])
    async def test_an_address_that_is_not_a_web_address_is_never_fetched(self, url: str) -> None:
        async with respx.mock:
            status, body = await _check(_server(), url)

        assert status == 422
        assert body["error"] == "Paste a web address that starts with http:// or https://."

    @pytest.mark.parametrize("url", ["https://exa\x00mple.test/feed", "https://xn--a.test/feed"])
    async def test_a_malformed_address_is_unreachable_not_a_crash(self, url: str) -> None:
        async with respx.mock:
            status, body = await _check(_server(), url)

        assert status == 422 and body["error"].startswith(f"Could not reach {url} (")

    async def test_a_malformed_redirect_target_is_unreachable_not_a_crash(self) -> None:
        async with respx.mock:
            hop = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(302, headers={"Location": "https://xn--a.test/"})
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith("Could not reach https://slow.test/feed.xml (")
        assert hop.call_count == 1

    async def test_an_unclosed_bracket_in_the_pasted_address_is_not_a_web_address(self) -> None:
        async with respx.mock:
            status, body = await _check(_server(), "https://[::1/feed")

        assert status == 422
        assert body["error"] == "Paste a web address that starts with http:// or https://."

    async def test_a_redirect_to_an_unclosed_bracket_is_unreachable(self) -> None:
        async with respx.mock:
            hop = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(302, headers={"Location": "http://[x/"})
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith("Could not reach https://slow.test/feed.xml (")
        assert hop.call_count == 1

    async def test_a_home_page_is_scanned_off_the_event_loop(self, monkeypatch) -> None:
        threads = []
        scan = feed_check.feed_link

        def recording(page: str, base: str):
            threads.append(threading.current_thread())
            return scan(page, base)

        monkeypatch.setattr(feed_check, "feed_link", recording)
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text=HOME, headers=HTML)
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, _ = await _check(_server(), "https://slow.test/")

        assert status == 200
        assert threads and threads[0] is not threading.main_thread()
        assert (home.call_count, feed.call_count) == (1, 1)

    async def test_a_malformed_feed_link_is_passed_over_for_the_next(self) -> None:
        page = (
            '<html><head><link rel="alternate" type="application/rss+xml" href="http://[x/feed">'
            '<link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'
        )
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text=page, headers=HTML)
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(_server(), "https://slow.test/")

        assert (status, body["url"]) == (200, "https://slow.test/feed.xml")
        assert (home.call_count, feed.call_count) == (1, 1)

    async def test_a_malformed_taken_address_matches_nothing(self) -> None:
        async with respx.mock:
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(
                _server(),
                "https://slow.test/feed.xml",
                taken=[{"name": "Odd", "url": "http://[x/"}],
            )

        assert (status, body["name"]) == (200, "Slow Reads")
        assert feed.call_count == 1

    async def test_a_body_naming_a_local_file_is_parsed_as_text_not_opened(self, tmp_path) -> None:
        local = tmp_path / "local.xml"
        local.write_bytes(RSS.replace(b"Slow Reads", b"Read From Disk"))
        async with respx.mock:
            answer = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=str(local).encode(), headers=XML)
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith("https://slow.test/feed.xml is not an RSS or Atom feed.")
        assert answer.call_count == 1

    async def test_an_answer_compressed_anyway_is_refused_before_it_is_read(self) -> None:
        async with respx.mock:
            packed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(
                    200,
                    content=gzip.compress(RSS),
                    headers={**XML, "Content-Encoding": "gzip"},
                )
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422 and "compressed" in body["error"]
        assert packed.call_count == 1

    async def test_a_check_past_its_deadline_is_unreachable(self, monkeypatch) -> None:
        monkeypatch.setattr(feed_check, "CHECK_DEADLINE_SECONDS", 0.05)

        asked = []

        async def stall(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            await asyncio.sleep(1)
            return httpx.Response(200, content=RSS, headers=XML)

        async with respx.mock:
            slow = respx.get("https://slow.test/feed.xml").mock(side_effect=stall)

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith(
            "Could not reach https://slow.test/feed.xml (no answer within"
        )
        # Cancelled mid-answer, so respx never records the call it was asked.
        assert (asked, slow.call_count) == (["https://slow.test/feed.xml"], 0)

    @pytest.mark.parametrize(
        "body", [None, [], {"url": 3}, {"url": "https://a.test/", "taken": [{"url": "x"}]}]
    )
    async def test_a_body_of_another_shape_is_a_400(self, body) -> None:
        response = await _server()._handle_post_feed_check(Request(body))

        assert response.status == 400

    async def test_a_deployment_without_the_wizard_has_no_check(self) -> None:
        response = await TriageServer()._handle_post_feed_check(Request({"url": "https://a/"}))

        assert response.status == 409


class TestOnlyPublicAddresses:
    """The check fetches from inside the deployment, so it reaches only the public web.

    An address it must not ask has no respx route: were it asked, respx would
    refuse the unmocked request and the answer would not be the refusal.
    """

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8766/settings",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/feed",
            "http://[::1]/feed",
        ],
    )
    async def test_an_address_on_a_private_or_local_network_is_never_fetched(self, url) -> None:
        async with respx.mock:
            status, body = await _check(_server(), url)

        assert status == 422
        assert "private or local network" in body["error"]

    async def test_a_name_that_resolves_inside_is_never_fetched(self) -> None:
        async def inside(host: str) -> list[str]:
            return [PUBLIC, "192.168.1.10"]

        async with respx.mock:
            status, body = await _check(_server(resolve=inside), "https://slow.test/feed.xml")

        assert status == 422 and "private or local network" in body["error"]

    async def test_a_redirect_into_a_private_network_is_not_followed(self) -> None:
        async with respx.mock:
            hop = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(
                    302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
                )
            )

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422 and "private or local network" in body["error"]
        assert hop.call_count == 1

    async def test_a_public_redirect_is_followed_and_its_end_is_the_address(self) -> None:
        async with respx.mock:
            hop = respx.get("http://slow.test/feed.xml").mock(
                return_value=httpx.Response(301, headers={"Location": "https://slow.test/feed.xml"})
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(_server(), "http://slow.test/feed.xml")

        assert (status, body["url"]) == (200, "https://slow.test/feed.xml")
        assert (hop.call_count, feed.call_count) == (1, 1)

    @pytest.mark.parametrize("code", [300, 302, 304])
    async def test_a_3xx_with_no_location_is_an_http_status_failure(self, code: int) -> None:
        checker = FeedChecker(GuardedHttp(resolve=_public))
        async with respx.mock:
            bare = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(code, headers=XML)
            )
            with pytest.raises(FeedCheckError) as caught:
                await checker.check("https://slow.test/feed.xml")

        assert (caught.value.code, caught.value.fields.get("status")) == ("http_status", str(code))
        assert bare.call_count == 1

    async def test_a_3xx_with_no_location_is_a_422_from_the_handler(self) -> None:
        async with respx.mock:
            route = respx.get("https://slow.test/feed.xml").mock(return_value=httpx.Response(304))

            status, body = await _check(_server(), "https://slow.test/feed.xml")

        assert status == 422
        assert body["error"].startswith("https://slow.test/feed.xml answered HTTP 304. ")
        assert route.call_count == 1

    async def test_a_300_with_a_location_is_still_followed(self) -> None:
        async with respx.mock:
            hop = respx.get("http://slow.test/feed.xml").mock(
                return_value=httpx.Response(300, headers={"Location": "https://slow.test/feed.xml"})
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(_server(), "http://slow.test/feed.xml")

        assert (status, body["url"]) == (200, "https://slow.test/feed.xml")
        assert (hop.call_count, feed.call_count) == (1, 1)

    async def test_endless_redirects_are_refused(self) -> None:
        async with respx.mock:
            loop = respx.get("https://slow.test/loop").mock(
                return_value=httpx.Response(302, headers={"Location": "/loop"})
            )

            status, body = await _check(_server(), "https://slow.test/loop")

        assert status == 422 and "redirect" in body["error"]
        assert loop.call_count == MAX_REDIRECTS + 1

    async def test_an_answer_past_the_size_cap_is_refused_unparsed(self) -> None:
        async with respx.mock:
            huge = respx.get("https://slow.test/huge.xml").mock(
                return_value=httpx.Response(200, content=b"x" * (MAX_BYTES + 1), headers=XML)
            )

            status, body = await _check(_server(), "https://slow.test/huge.xml")

        assert status == 422 and "too large" in body["error"]
        assert huge.call_count == 1

    async def test_an_answer_of_exactly_the_cap_is_read(self, monkeypatch) -> None:
        monkeypatch.setattr(feed_check, "MAX_BYTES", 1024)
        http = GuardedHttp(resolve=_public)
        async with respx.mock:
            big = respx.get("https://slow.test/big.xml").mock(
                return_value=httpx.Response(200, content=b"x" * 1024, headers=XML)
            )
            response = await http.get("https://slow.test/big.xml")

        assert len(response.content) == 1024
        assert big.call_count == 1

    async def test_a_scoped_link_local_answer_is_not_public(self) -> None:
        async def scoped(host: str) -> list[str]:
            return ["fe80::1%en0"]

        checker = FeedChecker(GuardedHttp(resolve=scoped))
        async with respx.mock:
            anything = respx.route().mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )
            with pytest.raises(FeedCheckError) as caught:
                await checker.check("https://slow.test/feed.xml")

        assert caught.value.code == "not_public"
        assert not anything.called

    async def test_a_name_that_turns_private_after_the_check_is_never_connected(self) -> None:
        """No respx: the connect itself must refuse, before any socket is opened."""
        answers = iter([[PUBLIC], ["127.0.0.1"]])

        async def rebinding(host: str) -> list[str]:
            return next(answers)

        status, body = await _check(_server(resolve=rebinding), "https://slow.test/feed.xml")

        assert status == 422 and "private or local network" in body["error"]

    @pytest.mark.parametrize(
        "failure", [httpcore.ConnectError("no IPv6 route"), httpcore.ConnectTimeout("dropped")]
    )
    async def test_a_connect_tries_each_checked_address_in_turn(self, failure) -> None:
        asked = []

        class Inner:
            async def connect_tcp(self, host, port, **kwargs):
                asked.append(host)
                if host == "2606:2800:220:1:248:1893:25c8:1946":
                    raise failure
                return "stream"

        async def dual_stack(host: str) -> list[str]:
            return ["2606:2800:220:1:248:1893:25c8:1946", PUBLIC, PUBLIC]

        backend = feed_check._PublicOnlyBackend(dual_stack)
        backend._inner = Inner()

        assert await backend.connect_tcp("slow.test", 443) == "stream"
        assert asked == ["2606:2800:220:1:248:1893:25c8:1946", PUBLIC]


class FakeProxy:
    """A forward proxy on loopback: it records each request line and answers from `answers`,
    by the target the line names, and 404 to anything else."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.asked: list[str] = []
        self.url = ""

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        line = head.split(b"\r\n", 1)[0].decode()
        self.asked.append(line)
        status, headers, body = self.answers.get(line.split(" ")[1], (404, {}, b""))
        fields = {**headers, "Content-Length": str(len(body)), "Connection": "close"}
        writer.write(
            f"HTTP/1.1 {status} X\r\n".encode()
            + "".join(f"{k}: {v}\r\n" for k, v in fields.items()).encode()
            + b"\r\n"
            + body
        )
        await writer.drain()
        writer.close()


@pytest.fixture
async def proxy():
    fake = FakeProxy()
    server = await asyncio.start_server(fake.serve, "127.0.0.1", 0)
    fake.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    yield fake
    server.close()
    await server.wait_closed()


async def _never(host: str) -> list[str]:
    raise AssertionError(f"{host} was resolved here")


def _resolving(*answers: list[str]):
    """A resolver that gives `answers` in turn and keeps every host it was asked."""
    asked: list[str] = []
    left = iter(answers)

    async def resolve(host: str) -> list[str]:
        asked.append(host)
        return next(left)

    return resolve, asked


FEED = "http://feeds.example.test/rss"


class TestThroughTheEnvironmentsProxy:
    """Where the process's environment names a proxy, the check asks it and resolves nothing;
    the written-form test holds on both paths, and everything the proxy does not take is
    held to the strict transport (ADR-0117)."""

    @pytest.mark.parametrize(
        "url",
        [FEED, "http://93.184.216.34:8080/feed.xml", "http://1572395042/feed.xml"],
    )
    async def test_a_feed_is_asked_of_the_proxy_and_its_name_is_not_resolved_here(
        self, proxy, monkeypatch, url
    ) -> None:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        proxy.answers[url] = (200, XML, RSS)

        checked = await FeedChecker(GuardedHttp(resolve=_never)).check(url)

        assert checked == CheckedFeed(name="Slow Reads", url=url)
        assert proxy.asked == [f"GET {url} HTTP/1.1"]

    @pytest.mark.parametrize(
        ("variable", "scheme"),
        [("HTTP_PROXY", True), ("http_proxy", True), ("ALL_PROXY", True), ("HTTP_PROXY", False)],
        ids=["upper", "lower", "all", "no-scheme"],
    )
    async def test_each_way_the_environment_names_a_proxy_is_read(
        self, proxy, monkeypatch, variable, scheme
    ) -> None:
        monkeypatch.setenv(variable, proxy.url if scheme else proxy.url.removeprefix("http://"))
        proxy.answers[FEED] = (200, XML, RSS)

        await FeedChecker(GuardedHttp(resolve=_never)).check(FEED)

        assert proxy.asked == [f"GET {FEED} HTTP/1.1"]

    async def test_a_feed_a_page_links_through_the_proxy_is_judged_again(
        self, proxy, monkeypatch
    ) -> None:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        page = (
            '<html><head><link rel="alternate" type="application/rss+xml" href="http://127.1/feed">'
        )
        proxy.answers[FEED] = (200, HTML, page.encode())

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=_never)).check(FEED)

        assert (caught.value.code, caught.value.fields["url"]) == (
            "not_public",
            "http://127.1/feed",
        )
        assert proxy.asked == [f"GET {FEED} HTTP/1.1"]

    @pytest.mark.parametrize(
        "environment",
        [
            {"ALL_PROXY": "socks5://{proxy}"},
            {"HTTP_PROXY": "ftp://{proxy}"},
            {"HTTP_PROXY": "http://{proxy}", "NO_PROXY": "fd00::/8"},
            {"HTTP_PROXY": "http://{proxy}", "SSL_CERT_FILE": "/nonexistent/ca.pem"},
        ],
        ids=["socks", "ftp", "no-proxy-ipv6-cidr", "missing-ca"],
    )
    async def test_proxy_settings_httpx_cannot_use_fail_the_check_not_the_server(
        self, proxy, monkeypatch, caplog, environment
    ) -> None:
        """Built without raising, as the triage server builds it at start; then each check is
        refused before anything is sent, and the log says why without the proxy's address."""
        address = proxy.url.removeprefix("http://")
        for name, value in environment.items():
            monkeypatch.setenv(name, value.format(proxy=address))

        with caplog.at_level(logging.WARNING, logger=feed_check.__name__):
            checker = FeedChecker(GuardedHttp(resolve=_never))
            with pytest.raises(FeedCheckError) as caught:
                await checker.check(FEED)

        assert caught.value.code == "unreachable"
        assert proxy.asked == []
        logged = " ".join(record.getMessage() for record in caplog.records)
        assert "proxy settings" in logged and address not in logged

    async def test_a_ca_file_the_environment_names_is_read_only_for_a_proxy(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/ca.pem")
        async with respx.mock:
            feed = respx.get(FEED).mock(return_value=httpx.Response(200, content=RSS, headers=XML))

            checked = await FeedChecker(GuardedHttp(resolve=_public)).check(FEED)

        assert checked.url == FEED and feed.call_count == 1

    async def test_an_https_address_is_a_tunnel_the_proxy_opens_by_name(
        self, proxy, monkeypatch
    ) -> None:
        monkeypatch.setenv("HTTPS_PROXY", proxy.url)

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=_never)).check("https://feeds.example.test/rss")

        assert caught.value.code == "unreachable"
        assert proxy.asked == ["CONNECT feeds.example.test:443 HTTP/1.1"]

    @pytest.mark.parametrize("proxied", [True, False], ids=["proxy", "strict"])
    @pytest.mark.parametrize(
        ("url", "code"),
        [
            ("http://localhost/feed", "not_public"),
            ("http://LOCALHOST./feed", "not_public"),
            ("http://admin.localhost/feed", "not_public"),
            ("http://printer.local/feed", "not_public"),
            ("http://metadata.google.internal/feed", "not_public"),
            ("http://1.0.0.127.in-addr.arpa/feed", "not_public"),
            ("http://intranet/feed", "not_public"),
            ("http://127.0.0.1:8766/settings", "not_public"),
            ("http://127.1/feed", "not_public"),
            ("http://2130706433/feed", "not_public"),
            ("http://0x7f.1/feed", "not_public"),
            ("http://0x7f000001/feed", "not_public"),
            ("http://0/feed", "not_public"),
            ("http://10.0.0.5/feed", "not_public"),
            ("http://169.254.169.254/latest/meta-data/", "not_public"),
            ("http://[::1]/feed", "not_public"),
            ("http://[::ffff:127.0.0.1]/feed", "not_public"),
            ("http://[::127.0.0.1]/feed", "not_public"),
            ("http://[64:ff9b::a00:5]/feed", "not_public"),
            ("http://[fe80::1%25en0]/feed", "not_public"),
            ("http://[fec0::1]/feed", "not_public"),
            ("http://[0:1:2::]/feed", "not_public"),
            ("http://224.0.0.1/feed", "not_public"),
            ("http://user:secret@feeds.example.test/rss", "not_a_url"),
            ("http://%31%32%37.0.0.1/feed", "not_a_url"),
            ("http://0x7f.1%2e/feed", "not_a_url"),
            ("http://foo.local%68ost/feed", "not_a_url"),
        ],
    )
    async def test_a_written_form_off_the_public_web_is_refused_before_anything_is_sent(
        self, proxy, monkeypatch, url, code, proxied
    ) -> None:
        if proxied:
            monkeypatch.setenv("HTTP_PROXY", proxy.url)

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=_never)).check(url)

        assert caught.value.code == code
        assert proxy.asked == []

    async def test_a_redirect_through_the_proxy_is_judged_again(self, proxy, monkeypatch) -> None:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        proxy.answers[FEED] = (302, {"Location": "http://0x7f.1/admin"}, b"")

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=_never)).check(FEED)

        assert (caught.value.code, caught.value.fields["url"]) == (
            "not_public",
            "http://0x7f.1/admin",
        )
        assert proxy.asked == [f"GET {FEED} HTTP/1.1"]

    @pytest.mark.parametrize(
        ("exempt", "url"),
        [
            ("feeds.example.test", FEED),
            (".example.test", FEED),
            ("*.example.test", FEED),
            ("*", FEED),
            ("example.test", "http://feeds.example.test./rss"),
        ],
    )
    async def test_a_host_no_proxy_names_takes_the_strict_transport(
        self, proxy, monkeypatch, exempt, url
    ) -> None:
        """The name answers public to the check and private to the connect: only the
        strict transport's own connect refuses it."""
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        monkeypatch.setenv("NO_PROXY", exempt)
        resolve, asked = _resolving([PUBLIC], ["127.0.0.1"])

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=resolve)).check(url)

        assert caught.value.code == "not_public"
        assert asked == ["feeds.example.test", "feeds.example.test"]
        assert proxy.asked == []

    async def test_a_redirect_to_a_scheme_with_no_proxy_takes_the_strict_transport(
        self, proxy, monkeypatch
    ) -> None:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        proxy.answers[FEED] = (301, {"Location": "https://feeds.example.test/rss"}, b"")
        resolve, asked = _resolving(["127.0.0.1"])

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=resolve)).check(FEED)

        assert caught.value.code == "not_public"
        assert asked == ["feeds.example.test"]
        assert proxy.asked == [f"GET {FEED} HTTP/1.1"]

    async def test_the_operating_systems_proxy_settings_change_nothing(
        self, proxy, monkeypatch
    ) -> None:
        """`getproxies` is where urllib, and httpx through it, read the system's settings."""
        system = {"http": proxy.url, "https": proxy.url}
        monkeypatch.setattr(urllib.request, "getproxies", lambda: system)
        monkeypatch.setattr(httpx._utils, "getproxies", lambda: system)
        resolve, asked = _resolving(["192.168.1.10"])

        with pytest.raises(FeedCheckError) as caught:
            await FeedChecker(GuardedHttp(resolve=resolve)).check(FEED)

        assert caught.value.code == "not_public"
        assert asked == ["feeds.example.test"]
        assert proxy.asked == []


class TestAFeedAlreadyListed:
    async def test_a_feed_the_page_lists_is_refused_with_its_listed_name(self) -> None:
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text=HOME, headers=HTML)
            )
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(
                _server(),
                "https://slow.test/",
                [{"name": "Slow", "url": "https://SLOW.test/feed.xml/"}],
            )

        assert status == 409
        assert body["name"] == "Slow"
        assert body["error"] == "This feed is already in the list as Slow."
        assert home.call_count == 1 and feed.call_count == 1

    async def test_an_address_already_listed_is_not_fetched(self) -> None:
        async with respx.mock:
            status, body = await _check(
                _server([SourceConfig(name="Stored", url="https://slow.test/feed.xml")]),
                "https://slow.test/feed.xml",
            )

        assert (status, body["name"]) == (409, "Stored")

    async def test_a_feed_listed_under_the_address_it_redirects_from_is_found(self) -> None:
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text=HOME, headers=HTML)
            )
            hop = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(301, headers={"Location": "https://feeds.slow.test/"})
            )
            feed = respx.get("https://feeds.slow.test/").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(
                _server(),
                "https://slow.test/",
                [{"name": "Slow", "url": "https://slow.test/feed.xml"}],
            )

        assert (status, body["name"]) == (409, "Slow")
        assert (home.call_count, hop.call_count, feed.call_count) == (1, 1, 1)

    async def test_a_title_another_source_has_takes_the_host_after_it(self) -> None:
        async with respx.mock:
            feed = respx.get("https://slow.test/feed.xml").mock(
                return_value=httpx.Response(200, content=RSS, headers=XML)
            )

            status, body = await _check(
                _server([SourceConfig(name="slow reads", url="https://other.test/rss")]),
                "https://slow.test/feed.xml",
                [{"name": "Slow Reads (slow.test)", "url": "https://third.test/rss"}],
            )

        # Its title, then the title with the host, are both taken.
        assert (status, body["name"]) == (200, "Slow Reads (slow.test) 2")
        assert feed.call_count == 1

    def test_a_title_that_is_its_host_takes_a_number_not_the_host_again(self) -> None:
        # Built at run time, as a feed's parsed title is: equal to the host, not the same object.
        title = "".join(["slow", ".test"])

        assert unique_name(title, "https://slow.test/feed.xml", ["slow.test"]) == "slow.test 2"

    def test_a_clashing_title_sorting_after_its_host_takes_the_host(self) -> None:
        assert unique_name("zines", "https://slow.test/feed.xml", ["Zines"]) == "zines (slow.test)"

    def test_a_third_clash_takes_the_next_number(self) -> None:
        def stop(signum, frame):
            raise AssertionError("unique_name did not return")

        taken = ["Slow Reads", "Slow Reads (slow.test)", "Slow Reads (slow.test) 2"]
        previous = signal.signal(signal.SIGALRM, stop)
        signal.alarm(5)
        try:
            name = unique_name("Slow Reads", "https://slow.test/feed.xml", taken)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

        assert name == "Slow Reads (slow.test) 3"


def _catalog_text(catalog: str, key: str) -> str:
    path = Path(cyris.__file__).parent / "locales" / f"{catalog}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))[key]
    return entry if catalog == "en" else entry["text"]


class TestARefusalIsWordedInThePagesLanguage:
    """The check refuses by a code; the server words it as the wizard's page is worded."""

    @pytest.mark.parametrize(
        ("values", "headers", "catalog"),
        [
            ({"digest.output_language": "zh-Hant"}, {}, "zh-Hant"),
            ({}, {"Accept-Language": "zh-TW,zh;q=0.9"}, "zh-Hant"),
            ({}, {"Accept-Language": "fr"}, "en"),
            ({"digest.output_language": "en"}, {"Accept-Language": "zh-TW"}, "en"),
        ],
    )
    async def test_a_refusal_follows_the_saved_language_else_the_browsers(
        self, values, headers, catalog
    ) -> None:
        async with respx.mock:
            status, body = await _check(_server(values=values), "ftp://slow.test/", (), headers)

        assert status == 422
        assert body["error"] == _catalog_text(catalog, "feed_check.not_a_url")

    async def test_a_refusals_fields_fill_its_translation(self) -> None:
        async with respx.mock:
            home = respx.get("https://slow.test/").mock(
                return_value=httpx.Response(200, text="<html></html>", headers=HTML)
            )

            status, body = await _check(
                _server(values={"digest.output_language": "zh-Hant"}), "https://slow.test/"
            )

        expected = _catalog_text("zh-Hant", "feed_check.no_feed_link")
        assert home.call_count == 1
        assert status == 422
        assert body["error"] == expected.replace("{$url}", "https://slow.test/")

    async def test_an_already_listed_refusal_still_names_the_listed_feed(self) -> None:
        listed = [SourceConfig(name="Stored", url="https://slow.test/feed.xml")]
        async with respx.mock:
            status, body = await _check(
                _server(listed, values={"digest.output_language": "zh-Hant"}),
                "https://slow.test/feed.xml",
            )

        expected = _catalog_text("zh-Hant", "feed_check.already_listed")
        assert (status, body["name"]) == (409, "Stored")
        assert body["error"] == expected.replace("{$name}", "Stored")
