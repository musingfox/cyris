#!/usr/bin/env python3
"""Write the website's Traditional Chinese pages, `website/zh-Hant/`, from the English ones.

A crawler reads one language per URL, so Chinese needs pages of its own. Each English page
carries its Chinese beside it: `data-zh` holds an element's inner HTML and `data-zh-<name>` its
`<name>` attribute. Every other link within the site moves under `/zh-Hant/`. Git does not hold
the output, so the two cannot drift: `bun run deploy:website` runs this before it uploads.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

WEBSITE = Path(__file__).resolve().parents[1] / "website"
PAGES = ("index.html", "mcp/index.html")

_ZH_ATTRIBUTE = re.compile(r'\sdata-zh(?:-([a-z-]+))?="([^"]*)"')
_SITE_LINK = re.compile(r'(\shref=")/(?!assets/)')


def _localized_tag(tag: str) -> str:
    replaced = {name: value for name, value in _ZH_ATTRIBUTE.findall(tag) if name}
    tag = _ZH_ATTRIBUTE.sub("", tag)
    if "href" not in replaced:
        tag = _SITE_LINK.sub(r"\1/zh-Hant/", tag)
    for name, value in replaced.items():
        tag, count = re.subn(
            rf'(\s{name}=")[^"]*', lambda m, value=value: m[1] + value, tag, count=1
        )
        if not count:
            raise ValueError(f"data-zh-{name} has no {name} to replace: {tag}")
    return tag


class _Localizer(HTMLParser):
    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=False)
        self._page = page
        self._line_starts = [0, *(m.end() for m in re.finditer("\n", page))]
        self._copied = 0
        self._out: list[str] = []
        # The element whose inner HTML was replaced, and how many of its own name are open in it.
        self._inside: str | None = None
        self._depth = 0

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._inside:
            self._depth += tag == self._inside
            return
        start, source = self._offset(), self.get_starttag_text() or ""
        self._out += [self._page[self._copied : start], _localized_tag(source)]
        self._copied = start + len(source)
        translation = dict(attrs).get("data-zh")
        if translation is not None:
            self._out.append(_SITE_LINK.sub(r"\1/zh-Hant/", translation))
            self._inside, self._depth = tag, 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self._inside:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag != self._inside:
            return
        self._depth -= 1
        if not self._depth:
            self._copied, self._inside = self._offset(), None

    def result(self) -> str:
        self.feed(self._page)
        self.close()
        if self._inside:
            raise ValueError(f"<{self._inside} data-zh> is never closed")
        return "".join(self._out) + self._page[self._copied :]


def localize(page: str) -> str:
    """`page` in Traditional Chinese."""
    return _Localizer(page).result()


def main() -> None:
    for name in PAGES:
        target = WEBSITE / "zh-Hant" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        page = localize((WEBSITE / name).read_text(encoding="utf-8"))
        target.write_text(page, encoding="utf-8")


if __name__ == "__main__":
    main()
