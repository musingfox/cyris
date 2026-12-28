"""Both feed parsers give one entry the same description text.

The Worker's `parse.js` fills the buffer and `RssSource` polls feeds directly. A feed that
puts its description in `media:description` (YouTube) or `itunes:summary` (a podcast) must
store the same text on either path; each case is compared after `plain_text`, as stored.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import feedparser
import pytest

from cyris.adapters.fetch.html_text import plain_text
from cyris.adapters.fetch.rss_source import _entry_content

pytestmark = [pytest.mark.unit, pytest.mark.js]

RSS_WORKER = Path(__file__).resolve().parents[1] / "workers" / "rss"

LINK = "https://d.test/post/1"
DATE = "Tue, 18 Mar 2026 10:00:00 GMT"
NAMESPACES = (
    'xmlns:media="http://search.yahoo.com/mrss/"'
    ' xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'
    ' xmlns:content="http://purl.org/rss/1.0/modules/content/"'
)
DESCRIPTION = "Notes at https://d.test/watch?a=1&amp;b=2 and more"
PLAIN = "Notes at https://d.test/watch?a=1&b=2 and more"

# Each case holds one kind of field only: with several, feedparser keeps the last in the
# document and the Worker a fixed order.
CASES = {
    "media:description in media:group": (
        f"<media:group><media:description>{DESCRIPTION}</media:description></media:group>"
    ),
    "media:description on the item": f"<media:description>{DESCRIPTION}</media:description>",
    "itunes:summary alone": f"<itunes:summary>{DESCRIPTION}</itunes:summary>",
}

# Reads a JSON list of feeds on stdin and prints each one's first entry's content.
WORKER_CONTENT = """
import { parseFeed } from "./src/parse.js";
let input = "";
for await (const chunk of process.stdin) input += chunk;
console.log(JSON.stringify(JSON.parse(input).map((xml) => parseFeed(xml, "F")[0].content)));
"""


def _feed(inner: str) -> str:
    return (
        f'<?xml version="1.0"?><rss version="2.0" {NAMESPACES}><channel><title>F</title>'
        f"<item><title>T</title><link>{LINK}</link><pubDate>{DATE}</pubDate>"
        f"{inner}</item></channel></rss>"
    )


def _worker_contents(feeds: list[str]) -> list[str]:
    if shutil.which("node") is None or not (RSS_WORKER / "node_modules").exists():
        assert not os.environ.get("CI"), "CI must provide node and the rss Worker's install"
        pytest.skip("node or workers/rss/node_modules missing")
    result = subprocess.run(
        ["node", "--input-type=module", "-e", WORKER_CONTENT],
        cwd=RSS_WORKER,
        input=json.dumps(feeds),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def _direct_content(xml: str) -> str:
    (entry,) = feedparser.parse(io.BytesIO(xml.encode())).entries
    return plain_text(_entry_content(entry))


def test_both_parsers_give_each_entry_the_same_description() -> None:
    names = list(CASES)
    feeds = [_feed(CASES[n]) for n in names]

    worker = dict(zip(names, map(plain_text, _worker_contents(feeds)), strict=True))
    direct = {name: _direct_content(xml) for name, xml in zip(names, feeds, strict=True)}

    assert worker == direct
    assert worker == dict.fromkeys(names, PLAIN)


def test_worker_keeps_an_existing_field_over_media_and_itunes() -> None:
    feed = _feed(
        "<description>Body text</description>"
        "<media:group><media:description>Media text</media:description></media:group>"
        "<media:description>Media text</media:description>"
        "<itunes:summary>Itunes text</itunes:summary>"
    )
    encoded = _feed(
        "<content:encoded>Encoded text</content:encoded>"
        "<media:description>Media text</media:description>"
    )
    assert _worker_contents([feed, encoded]) == ["Body text", "Encoded text"]
