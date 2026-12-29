"""Feed-entry and article-page HTML to the body text prompts and language detection read."""

from __future__ import annotations

import html
import logging
import re
import threading
from html.parser import HTMLParser

import trafilatura

# trafilatura logs a bare teaser it declines to parse at ERROR, once per entry, though
# `plain_text` handles that case; the run log is read for real errors.
logging.getLogger("trafilatura").setLevel(logging.CRITICAL)

# What an unterminated tag at the end of the input starts with; a bare `<` in prose
# (`x <3`, `a < b`) does not match.
_OPEN_TAG = re.compile(r"<[A-Za-z/!?]")

_NON_TEXT_START = re.compile(r"<(style|script|title)(?![\w-])", re.IGNORECASE)
_NON_TEXT_END = {
    name: re.compile(rf"</{name}\s*>", re.IGNORECASE) for name in ("style", "script", "title")
}

# WHY: concurrent trafilatura (lxml) calls abort the whole process from native code (exit 134).
_EXTRACT_LOCK = threading.Lock()


class _TextCollector(HTMLParser):
    """Collects the text between tags, with character references decoded."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    # A tag stands for a word break: `</p><p>` must not glue two paragraphs into one word.
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(" ")


def _strip_tags(markup: str) -> str:
    collector = _TextCollector()
    try:
        collector.feed(markup)
    except AssertionError:
        # CPython 3.12 before 3.12.16 asserts on `<![` followed by a non-name; the base
        # image's patch level is not pinned, and one entry must not fail the whole read.
        return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(markup)).split())
    # A feed that cuts its summary mid-tag leaves the tag unterminated in the parser's
    # buffer: drop it rather than let `close` flush it as text.
    if not _OPEN_TAG.match(collector.rawdata):
        collector.close()
    return " ".join("".join(collector.parts).split())


def plain_text(markup: str) -> str:
    """The body text of a feed entry's HTML, for prompts and language detection.

    Both feed adapters call this: everything downstream wants words, and a post that
    opens with a few thousand characters of `<picture srcset>` otherwise fills the whole
    snippet. `RssSource` reads the story image out of the raw HTML first;
    `CloudflareRssSource` gets `image_url` from the Worker and never needs the markup.
    """
    if not markup:
        return ""
    extracted = _extract(markup)
    if extracted:
        return extracted
    # trafilatura returns None for a fragment too short or too bare to look like an
    # article (a one-line teaser); an empty content would read as "no body" to the
    # summary prompt, so keep the words the old way instead.
    return _strip_tags(markup)


def page_text(markup: str | bytes) -> str:
    """The body text of a whole web page, or "" when trafilatura finds no article in it.

    No tag-stripping fallback, unlike `plain_text`: on a page that would be the
    navigation and footer, which only looks longer than a feed's teaser. Bytes are
    decoded by trafilatura, which reads the page's own `<meta charset>`.
    """
    if not markup:
        return ""
    return _extract(markup)


def _extract(markup: str | bytes) -> str:
    with _EXTRACT_LOCK:
        extracted = trafilatura.extract(
            markup, favor_recall=True, include_comments=False, include_tables=True
        )
    return extracted.strip() if extracted else ""


def drop_non_text_elements(markup: str) -> str:
    """`markup` without its `<style>`, `<script>` and `<title>` elements, content included.

    For an email's HTML, whose tags a regex strips: those elements' content is CSS, script
    or the subject line, not words, and an HTML-only issue's first characters would be CSS.
    Only a paired element goes. A start tag with no end tag (a truncated or malformed mail)
    loses just the tag itself and its content stays, so a mail with other text is never
    emptied. One pass over the input: a search that failed once fails for every later start,
    so it is not repeated, and unterminated starts cannot make the scan quadratic.
    """
    out: list[str] = []
    pos = 0
    no_end: set[str] = set()
    while match := _NON_TEXT_START.search(markup, pos):
        name = match.group(1).lower()
        start = match.start()
        tag_end = markup.find(">", match.end())
        if tag_end < 0:
            # No `>` after this start: none after a later one either, and the rest is kept.
            break
        out.append(markup[pos:start])
        out.append(" ")
        pos = tag_end + 1
        if markup[tag_end - 1] == "/" or name in no_end:
            continue
        end = _NON_TEXT_END[name].search(markup, pos)
        if end is None:
            no_end.add(name)
            continue
        pos = end.end()
    out.append(markup[pos:])
    return "".join(out)
