"""Tests for RssSource — the direct-polling feed adapter."""

import asyncio
import threading
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import feed_image_cases
import httpx
import pytest
from captioned_post import CAPTIONED_IMAGE, FIRST_SENTENCE, POST_HTML

from cyris.adapters.fetch.rss_source import RssSource
from cyris.domain.models import Lane, SourceConfig

pytestmark = pytest.mark.unit

AFTER = datetime(2026, 3, 17, tzinfo=UTC)
BEFORE = datetime(2026, 3, 19, tzinfo=UTC)


def _feed(*entries: str) -> bytes:
    items = "".join(entries)
    return f"""<?xml version="1.0"?>
    <rss version="2.0"><channel><title>Feed</title>{items}</channel></rss>
    """.encode()


def _item(title: str, link: str, date: str) -> str:
    return f"<item><title>{title}</title><link>{link}</link><pubDate>{date}</pubDate></item>"


def _http_returning(*bodies: bytes) -> AsyncMock:
    """A fake HttpClient handing each successive GET the next body."""
    http = AsyncMock()
    responses = []
    for body in bodies:
        response = AsyncMock()
        response.content = body
        response.raise_for_status = lambda: None
        responses.append(response)
    http.get.side_effect = responses
    return http


def _atom(*entries: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>Feed</title><id>urn:feed</id>{''.join(entries)}</feed>"
    ).encode()


async def _read(body: bytes) -> list:
    return await RssSource(_http_returning(body)).fetch_articles(
        after=AFTER, before=BEFORE, sources={"F": SourceConfig(name="F", url="https://a.test/feed")}
    )


@pytest.mark.asyncio
async def test_published_at_is_always_tz_aware():
    """Naive datetimes would raise TypeError against the tz-aware digest window."""
    http = _http_returning(_feed(_item("A", "https://a.test/1", "Tue, 18 Mar 2026 10:00:00 GMT")))
    source = RssSource(http)

    articles = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed", lane=Lane.READ)},
    )

    assert len(articles) == 1
    assert articles[0].published_at.tzinfo is not None
    assert articles[0].source_lane == Lane.READ


@pytest.mark.asyncio
async def test_entries_outside_the_window_are_dropped():
    """Window filtering is this adapter's job — nothing upstream does it."""
    http = _http_returning(
        _feed(
            _item("old", "https://a.test/old", "Mon, 10 Mar 2026 10:00:00 GMT"),
            _item("in", "https://a.test/in", "Tue, 18 Mar 2026 10:00:00 GMT"),
            _item("undated", "https://a.test/undated", "not a date"),
        )
    )

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert [a.url for a in articles] == ["https://a.test/in"]


@pytest.mark.asyncio
async def test_every_windowed_entry_of_every_feed_is_returned():
    """The run cap is applied once, after the store, so this adapter cuts nothing."""
    http = _http_returning(
        _feed(_item("a1", "https://a.test/1", "Tue, 18 Mar 2026 10:00:00 GMT")),
        _feed(_item("b1", "https://b.test/1", "Tue, 18 Mar 2026 11:00:00 GMT")),
    )

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={
            "A": SourceConfig(name="A", url="https://a.test/feed"),
            "B": SourceConfig(name="B", url="https://b.test/feed"),
        },
    )

    assert sorted(a.url for a in articles) == ["https://a.test/1", "https://b.test/1"]


@pytest.mark.asyncio
async def test_one_broken_feed_does_not_sink_the_run():
    http = AsyncMock()
    ok = AsyncMock()
    ok.content = _feed(_item("a1", "https://a.test/1", "Tue, 18 Mar 2026 10:00:00 GMT"))
    ok.raise_for_status = lambda: None
    http.get.side_effect = [OSError("connection refused"), ok]

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={
            "Broken": SourceConfig(name="Broken", url="https://broken.test/feed"),
            "A": SourceConfig(name="A", url="https://a.test/feed"),
        },
    )

    assert [a.url for a in articles] == ["https://a.test/1"]


@pytest.mark.asyncio
async def test_every_feed_failing_is_a_failed_fetch_not_an_empty_one():
    http = AsyncMock()
    http.get.side_effect = [OSError("connection refused"), OSError("timed out")]

    with pytest.raises(RuntimeError, match="every feed failed: A, B"):
        await RssSource(http).fetch_articles(
            after=AFTER,
            before=BEFORE,
            sources={
                "A": SourceConfig(name="A", url="https://a.test/feed"),
                "B": SourceConfig(name="B", url="https://b.test/feed"),
            },
        )


@pytest.mark.asyncio
async def test_an_entry_whose_link_is_no_http_address_is_skipped():
    """A feed's link is its publisher's to write; a `javascript:` one would run on the raw page."""
    date = "Tue, 18 Mar 2026 10:00:00 GMT"
    links = [
        "javascript:alert(1)",
        "data:text/html,x",
        "mailto:a@b.test",
        "https://a.test/kept",
        # Relative: resolved against the feed's own URL, as the Worker's buffer resolves it.
        "/posts/2",
    ]
    http = _http_returning(_feed(*(_item(f"T{i}", link, date) for i, link in enumerate(links))))

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert [a.url for a in articles] == ["https://a.test/kept", "https://a.test/posts/2"]


@pytest.mark.asyncio
async def test_an_entry_whose_link_does_not_parse_costs_only_that_entry():
    """`urlsplit` raises on `http://[x/`; one such link must not fail the feed's other entries."""
    date = "Tue, 18 Mar 2026 10:00:00 GMT"
    links = ["http://[x/", "//[x/path", "https://a.test/ok"]
    http = _http_returning(_feed(*(_item(f"T{i}", link, date) for i, link in enumerate(links))))

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert [a.url for a in articles] == ["https://a.test/ok"]


@pytest.mark.asyncio
async def test_tracking_params_are_stripped():
    """Unstripped tracking params defeat the store's URL primary key."""
    http = _http_returning(
        _feed(
            _item(
                "A",
                "https://dq.yam.com/post/17015?utm_source=rss&utm_medium=rss",
                "Tue, 18 Mar 2026 10:00:00 GMT",
            )
        )
    )

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert articles[0].url == "https://dq.yam.com/post/17015"


@pytest.mark.asyncio
async def test_email_only_sources_are_ignored():
    """Newsletter sources arrive via the Email Worker and have no feed URL."""
    http = _http_returning()

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"曼報": SourceConfig(name="曼報", type="newsletter", email_match="from:m@x.test")},
    )

    assert articles == []
    http.get.assert_not_called()


@pytest.mark.asyncio
async def test_a_body_naming_a_local_file_is_parsed_as_text_not_opened(tmp_path):
    """feedparser opens bare bytes that name a path, so a feed server could make a run read it."""
    local = tmp_path / "local.xml"
    local.write_bytes(
        _feed(_item("From disk", "https://a.test/1", "Tue, 18 Mar 2026 10:00:00 GMT"))
    )

    # Read as a file, the path would be a feed and the poll a success; as text, it is no feed.
    outcomes = await _outcomes(str(local).encode())

    assert outcomes == [("F", NOT_A_FEED)]


NOT_A_FEED = "not a readable RSS or Atom feed"


async def _outcomes(body: bytes) -> list[tuple[str, str | None]]:
    """The health outcome one poll of `body` records, however the poll ends."""
    recorded: list = []
    source = RssSource(
        _http_returning(body), record_health=lambda outcomes, _at: recorded.extend(outcomes)
    )
    sources = {"F": SourceConfig(name="F", url="https://a.test/feed")}
    try:
        await source.fetch_articles(after=AFTER, before=BEFORE, sources=sources)
    except RuntimeError as error:
        assert "every feed failed" in str(error)
    return recorded


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        b"<!DOCTYPE html><html><head><title>Home</title></head><body><p>Hello</p></body></html>",
        b'{"items": [], "title": "a JSON feed is not RSS"}',
        b"just some plain text",
        b"",
    ],
    ids=["html", "json", "plain-text", "empty"],
)
async def test_a_body_that_is_no_feed_is_recorded_as_a_failure(body):
    assert await _outcomes(body) == [("F", NOT_A_FEED)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        _feed(),
        _atom(),
        (
            b'<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
            b' xmlns="http://purl.org/rss/1.0/"><channel rdf:about="https://a.test/">'
            b"<title>Feed</title></channel></rdf:RDF>"
        ),
    ],
    ids=["rss", "atom", "rdf"],
)
async def test_a_feed_with_no_entry_is_recorded_as_a_success(body):
    assert await _outcomes(body) == [("F", None)]
    assert await _read(body) == []


@pytest.mark.asyncio
async def test_an_rdf_with_a_nonstandard_namespace_but_entries_still_yields_articles():
    """feedparser leaves `version` empty here, yet reads the items; they were articles before."""
    body = (
        b'<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b"<channel><title>Feed</title></channel>"
        b"<item><title>Kept</title><link>https://a.test/1</link>"
        b"<pubDate>Tue, 18 Mar 2026 10:00:00 GMT</pubDate></item></rdf:RDF>"
    )

    articles = await _read(body)

    assert [a.title for a in articles] == ["Kept"]


@pytest.mark.asyncio
async def test_entities_inside_a_cdata_title_are_decoded():
    """CDATA keeps `&amp;` as text, so the page would show it after escaping once more."""
    item = _item(
        "<![CDATA[Highly &amp; Readwise: Ukraine&#8217;s]]>",
        "https://a.test/1",
        "Tue, 18 Mar 2026 10:00:00 GMT",
    )
    source = RssSource(_http_returning(_feed(item)))

    articles = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert articles[0].title == "Highly & Readwise: Ukraine’s"


@pytest.mark.asyncio
async def test_line_breaks_and_runs_of_space_in_a_title_become_one_space():
    """A title folded across lines in the XML must stay one line in Discord and mail."""
    item = _item(
        "Vid\n   wrapped&nbsp;&nbsp;title\t end",
        "https://a.test/1",
        "Tue, 18 Mar 2026 10:00:00 GMT",
    )

    articles = await _read(_feed(item))

    assert articles[0].title == "Vid wrapped title end"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(feed_image_cases.CASES))
async def test_an_entry_takes_the_image_its_feed_names(name):
    """The same order and rules as the Worker's parser (`tests/feed_image_cases.py`)."""
    inner, wanted = feed_image_cases.CASES[name]
    source = RssSource(_http_returning(feed_image_cases.feed(inner).encode()))

    (article,) = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://d.test/feed")},
    )

    assert article.image_url == wanted


@pytest.mark.asyncio
async def test_markup_ahead_of_the_body_does_not_reach_article_content():
    """The same Substack-shaped body as the Worker path: prompts cut `content[:1000]`."""
    item = (
        "<item><title>T</title><link>https://a.test/1</link>"
        "<pubDate>Tue, 18 Mar 2026 10:00:00 GMT</pubDate>"
        f"<description><![CDATA[{POST_HTML}]]></description></item>"
    )
    source = RssSource(_http_returning(_feed(item)))

    (article,) = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert len(CAPTIONED_IMAGE) > 4000
    assert article.content.startswith(FIRST_SENTENCE)
    assert "<" not in article.content
    assert "srcset" not in article.content


@pytest.mark.asyncio
async def test_the_image_is_read_from_the_html_before_it_becomes_text():
    item = (
        "<item><title>T</title><link>https://a.test/1</link>"
        "<pubDate>Tue, 18 Mar 2026 10:00:00 GMT</pubDate>"
        f"<description><![CDATA[{POST_HTML}]]></description></item>"
    )
    source = RssSource(_http_returning(_feed(item)))

    (article,) = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert article.image_url == "https://img.test/w_1456.png"


@pytest.mark.asyncio
async def test_the_conversion_runs_in_the_thread_that_parses_the_feed(monkeypatch):
    """A feed's entries are converted off the event loop."""
    loop_thread = threading.get_ident()
    converted_on: list[int] = []
    to_thread_calls: list[object] = []
    real_to_thread = asyncio.to_thread

    def recording_plain_text(markup: str) -> str:
        converted_on.append(threading.get_ident())
        return markup

    async def recording_to_thread(func, /, *args, **kwargs):
        to_thread_calls.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr("cyris.adapters.fetch.rss_source.plain_text", recording_plain_text)
    monkeypatch.setattr(asyncio, "to_thread", recording_to_thread)
    items = "".join(
        f"<item><title>T{n}</title><link>https://a.test/{n}</link>"
        "<pubDate>Tue, 18 Mar 2026 10:00:00 GMT</pubDate>"
        "<description>body</description></item>"
        for n in range(3)
    )
    source = RssSource(_http_returning(_feed(items)))

    articles = await source.fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed")},
    )

    assert len(articles) == 3
    assert len(converted_on) == 3
    assert loop_thread not in converted_on
    assert len(to_thread_calls) == 1


@pytest.mark.asyncio
async def test_an_atom_entry_is_dated_by_published_else_updated():
    both = (
        "<entry><title>both</title><id>urn:1</id><link href='https://a.test/both'/>"
        "<published>2026-03-18T08:00:00Z</published><updated>2026-03-18T09:00:00Z</updated></entry>"
    )
    updated = (
        "<entry><title>updated</title><id>urn:2</id><link href='https://a.test/updated'/>"
        "<updated>2026-03-18T10:00:00Z</updated></entry>"
    )

    articles = await _read(_atom(both, updated))

    assert [(a.url, a.published_at.hour) for a in articles] == [
        ("https://a.test/both", 8),
        ("https://a.test/updated", 10),
    ]


@pytest.mark.asyncio
async def test_an_entry_keeps_its_seconds_and_nothing_more():
    (article,) = await _read(_feed(_item("A", "https://a.test/1", "Wed, 18 Mar 2026 10:15:42 GMT")))

    assert article.published_at == datetime(2026, 3, 18, 10, 15, 42, tzinfo=UTC)


@pytest.mark.asyncio
async def test_an_undated_entry_skips_only_itself():
    undated = "<item><title>undated</title><link>https://a.test/undated</link></item>"

    articles = await _read(
        _feed(undated, _item("dated", "https://a.test/dated", "Wed, 18 Mar 2026 10:00:00 GMT"))
    )

    assert [a.url for a in articles] == ["https://a.test/dated"]


@pytest.mark.asyncio
async def test_the_window_is_half_open():
    articles = await _read(
        _feed(
            _item("at-after", "https://a.test/at-after", "Tue, 17 Mar 2026 00:00:00 GMT"),
            _item("inside", "https://a.test/inside", "Wed, 18 Mar 2026 10:00:00 GMT"),
            _item("at-before", "https://a.test/at-before", "Thu, 19 Mar 2026 00:00:00 GMT"),
            _item("later", "https://a.test/later", "Fri, 20 Mar 2026 10:00:00 GMT"),
        )
    )

    assert [a.url for a in articles] == ["https://a.test/at-after", "https://a.test/inside"]


@pytest.mark.asyncio
async def test_an_entry_without_a_link_is_no_article():
    linkless = "<item><title>none</title><pubDate>Wed, 18 Mar 2026 09:00:00 GMT</pubDate></item>"

    articles = await _read(
        _feed(linkless, _item("linked", "https://a.test/linked", "Wed, 18 Mar 2026 10:00:00 GMT"))
    )

    assert [a.url for a in articles] == ["https://a.test/linked"]


@pytest.mark.asyncio
async def test_an_entrys_id_is_its_guid_else_its_url():
    guid = (
        "<entry><title>g</title><id>urn:guid:1</id><link href='https://a.test/g'/>"
        "<author><name>Ada</name></author><published>2026-03-18T08:00:00Z</published></entry>"
    )

    (with_guid,) = await _read(_atom(guid))
    (without,) = await _read(
        _feed(_item("plain", "https://a.test/plain", "Wed, 18 Mar 2026 10:00:00 GMT"))
    )

    assert (with_guid.id, with_guid.author) == ("urn:guid:1", "Ada")
    assert without.id == "https://a.test/plain"


@pytest.mark.asyncio
async def test_a_newsletter_with_an_address_is_not_polled():
    letters = SourceConfig(
        name="L", type="newsletter", url="https://letters.test/archive", email_match="l@l.test"
    )
    http = _http_returning(_feed(_item("A", "https://a.test/1", "Wed, 18 Mar 2026 10:00:00 GMT")))

    articles = await RssSource(http).fetch_articles(
        after=AFTER,
        before=BEFORE,
        sources={"F": SourceConfig(name="F", url="https://a.test/feed"), "L": letters},
    )

    assert [call.args[0] for call in http.get.await_args_list] == ["https://a.test/feed"]
    assert [a.url for a in articles] == ["https://a.test/1"]


@pytest.mark.asyncio
async def test_every_one_of_many_failed_feeds_is_a_failed_fetch():
    """Past CPython's small-int cache, so two equal counts are two objects."""
    http = AsyncMock()
    http.get.side_effect = httpx.ConnectError("down")
    sources = {f"F{i}": SourceConfig(name=f"F{i}", url=f"https://a.test/{i}") for i in range(257)}

    with pytest.raises(RuntimeError, match="every feed failed"):
        await RssSource(http).fetch_articles(after=AFTER, before=BEFORE, sources=sources)


@pytest.mark.asyncio
async def test_a_media_content_marked_medium_image_is_the_picture():
    media = '<media:content url="https://a.test/pic.jpg" medium="image"/>'
    item = (
        "<item><title>A</title><link>https://a.test/1</link>"
        f"<pubDate>Wed, 18 Mar 2026 10:00:00 GMT</pubDate>{media}</item>"
    )
    body = (
        '<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">'
        f"<channel><title>Feed</title>{item}</channel></rss>"
    ).encode()

    (article,) = await _read(body)

    assert article.image_url == "https://a.test/pic.jpg"
