"""The digest as an email body.

Not the web page: mail clients run no script, and Gmail drops CSS custom
properties and `prefers-color-scheme`. So the tokens are rendered in by value,
light is the default (Gmail inverts a light message legibly, a dark one not),
and the dark palette, the page's own tokens, applies where the reader's client
honours the media query, as Apple Mail does.
"""

import functools
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from markupsafe import Markup

from cyris.adapters.output.html_digest import (
    SITE_LINKS,
    TEMPLATES,
    SiteLinks,
    _html_lang,
    environment,
    issue_language,
)
from cyris.domain.layers import layer_by_lane
from cyris.domain.models import DigestContent

PALETTE_FILE = Path(__file__).parent / "palettes.json"
PALETTES: dict[str, dict[str, str]] = json.loads(PALETTE_FILE.read_text(encoding="utf-8"))


@functools.cache
def tokens() -> dict[str, str]:
    """The page's design tokens by name, from `:root` in the one file that defines them."""
    root = (TEMPLATES / "_tokens.css.j2").read_text(encoding="utf-8").split("}", 1)[0]
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", root))


def _site_of(digest_url: str) -> str:
    """The site the digest link's page is in: its scheme and host, and any path above the page."""
    parts = urlsplit(digest_url)
    return f"{parts.scheme}://{parts.netloc}{parts.path.rsplit('/', 1)[0]}"


def archive_url(site: str, links: SiteLinks = SITE_LINKS) -> str:
    """The archive of `site`, where `links` puts it (`SiteLinks.archive_url`)."""
    return links.archive_url(site)


def raw_page_url(
    content: DigestContent, digest_url: str, raw_page: bool, links: SiteLinks = SITE_LINKS
) -> str:
    """The issue's raw page beside the digest link's page, or "" when there is none."""
    if not (digest_url and raw_page):
        return ""
    return links.raw_url(_site_of(digest_url), content.date, content.period)


def render_digest_email(
    content: DigestContent,
    digest_url: str = "",
    raw_page: bool = False,
    publish_failed: bool = False,
    degraded: bool = False,
    *,
    language: str = "",
    links: SiteLinks = SITE_LINKS,
    show_llm_info: bool = True,
) -> str:
    """The issue as one self-contained HTML document with absolute links only.

    Worded in the issue's `output_language`, or `language`, the current setting, when the
    issue stored none. `links` is where the issue's site keeps its raw page and archive.
    `show_llm_info` False leaves out what the run's LLM used (tokens, calls, cost) and the notice's
    pointer to the provider and key, as a hosted tenant's mail does: the operator, not the reader,
    pays for the run and pins its provider (ADR-0081).
    """
    site = _site_of(digest_url) if digest_url else ""
    raw_url = raw_page_url(content, digest_url, raw_page, links)

    # Our own tokens, not feed text: escaping would turn a font stack's quotes into
    # entities, which a <style> block does not decode.
    dark = {name: Markup(value) for name, value in tokens().items()}
    worded_in = issue_language(content, language)
    template = environment(worded_in).get_template("email.html.j2")
    return template.render(
        content=content,
        content_lang=_html_lang(content.output_language),
        layers=layer_by_lane(content),
        digest_url=digest_url,
        raw_url=raw_url,
        site=site,
        archive_url=archive_url(site, links) if site else "",
        publish_failed=publish_failed,
        degraded=degraded,
        show_llm_info=show_llm_info,
        tok=dark,
        light={**dark, **{name: Markup(value) for name, value in PALETTES["light-1"].items()}},
        dark=dark,
    )
