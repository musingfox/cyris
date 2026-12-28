"""Newsletter article fetching.

Now one email == one article; content is the email body (text preferred, else stripped html).
No network, no per-link expansion, fetch is sync.

An issue's 原文 link is chosen structurally, by `select_primary_content_url`:

- Normalize the candidates (`harvest_url_candidates`), dropping the `tracking_params` and
  moving a platform's path-named copy of a post to the publication's subdomain
  (`publication_paths`): a Substack publication on its own domain has no other copy on the
  sender's mail domain. A post on a host `bare_post_pages` names (Substack's `/p/…`) loses its
  query and fragment: the query of a mailed post link is the recipient's token.
- Keep content URLs on the sender's own host: the source's `homepage` host exactly, or a
  `host_aliases` alias of it, else the From address's domain and its subdomains. Never the most
  frequent host.
- On a large platform's host keep only that platform's post shape (`platform_post_paths` in
  `keywords.json`: one rule per platform, never per newsletter).
- Collapse links naming one page: a page and its query-string variant, or one path on two hosts
  `host_aliases` in `keywords.json` names as one site. Other hosts under one parent domain stay
  distinct.
- Accept the result only when exactly one page remains. Depth and frequency are not canonical
  confidence: an ambiguous issue gets no link from this step.

The fallbacks behind it are the "網頁版/view in browser" text scan, then the ESP-archive hostname
allowlist (`view_url_hosts`); every step drops the per-recipient `tracking_params`.

The constraint is that a returned URL should not repeat across issues. The store dedups by URL,
so a later issue of the same source whose link repeats under a different subject falls back to
its synthetic `newsletter:{id}` URL and loses its link (a different source, or the same subject,
is still skipped; see `adapters/store/newsletter_dedup.py`). `tests/test_newsletter.py` enforces
it: distinct post URLs, distinct synthetic URLs, and where `homepage` may land. Its samples are
invented, never a real issue: no third-party newsletter text, recipient address or token enters
this repo.
"""

import hashlib
import html
import logging
import re
from contextlib import suppress
from email.utils import parseaddr
from urllib.parse import urlparse, urlsplit, urlunsplit

from cyris.adapters.fetch.email_parser import (
    NEWSLETTER_TRACKING_PARAMS,
    ParsedNewsletter,
    _HrefParser,
    is_content_url,
    strip_tracking_params,
    unwrap_tracking_redirect,
)
from cyris.adapters.fetch.html_text import drop_non_text_elements
from cyris.adapters.fetch.keywords import (
    canonical_host,
    fits_platform_post_shape,
    is_bare_post_page,
    is_view_url_host,
    publication_page,
    view_in_browser_re,
)
from cyris.domain.models import Article, SourceConfig

logger = logging.getLogger(__name__)

_MIN_CONTENT_PATH_DEPTH = 2


def _generate_article_id(source_name: str, key: str) -> str:
    """Generate deterministic article ID from source name and (subject or url)."""
    return hashlib.sha256(f"{source_name}{key}".encode()).hexdigest()


def _find_newsletter_view_url(html: str) -> str | None:
    """Find the ESP-hosted public view link; hosts are `view_url_hosts` in keywords.json.

    Critical: parse .hostname of the href itself, never 'foo in href' substring.
    This prevents using a track/click wrapper (which has encoded target mailchi url)
    as the canonical url, which would leak the e= tracking param into published digest.
    """
    if not html:
        return None
    # HTMLParser, not a regex over raw html: it decodes &amp; in the attribute, so
    # a recipient parameter written as "&amp;e=" is seen as "e" and stripped.
    parser = _HrefParser()
    with suppress(Exception):
        parser.feed(html)
    for href in parser.hrefs:
        try:
            if is_view_url_host((urlsplit(href).hostname or "").lower()):
                return strip_tracking_params(href, extra_params=NEWSLETTER_TRACKING_PARAMS)
        except Exception:
            continue
    return None


_URL_RE = re.compile(r"https?://[^\s()<>\"']+")


def _normalize_candidate(url: str) -> str:
    # No html.unescape here: HTMLParser already unescaped the attribute, and text
    # URLs were never escaped. Running it anyway expands Python's semicolon-less
    # legacy entities — &section=, &times=, &copy= — and mangles the query string.
    unwrapped = unwrap_tracking_redirect(url)
    return _on_publication_host(
        strip_tracking_params(unwrapped, extra_params=NEWSLETTER_TRACKING_PARAMS)
    )


def _on_publication_host(url: str) -> str:
    """The same page on the publication's own subdomain (`publication_paths` in keywords.json).

    The copy's query and fragment are the platform app's, an action or the reader's token, so the
    page keeps neither: its variants are then one bare page, and no token rides along. A post on a
    host `bare_post_pages` names (a Substack publication's `/p/…`) keeps neither either, whichever
    host it was linked on.
    """
    try:
        parts = urlsplit(url)
        page = publication_page((parts.hostname or "").lower(), parts.path)
        if page is None:
            if is_bare_post_page((parts.hostname or "").lower(), parts.path):
                return urlunsplit(parts._replace(query="", fragment=""))
            return url
    except ValueError:
        return url
    host, path = page
    return urlunsplit((parts.scheme, host, path, "", ""))


def harvest_url_candidates(html_content: str = "", text_content: str = "") -> list[str]:
    """Collect normalized URL candidates from HTML anchors and plain text (duplicates kept)."""
    candidates: list[str] = []
    if html_content:
        parser = _HrefParser()
        with suppress(Exception):
            parser.feed(html_content)
        candidates.extend(_normalize_candidate(href) for href in parser.hrefs if href)
    if text_content:
        for match in _URL_RE.finditer(text_content):
            raw = match.group().rstrip(".,;:。，、")
            if raw:
                candidates.append(_normalize_candidate(raw))
    return candidates


def _path_depth(url: str) -> int:
    try:
        path = urlparse(url).path
    except ValueError:
        return 0
    return len([part for part in path.split("/") if part])


def sender_domain(from_email: str) -> str:
    """The domain of a From header's address, lowercased; empty when it has none."""
    _, at, domain = parseaddr(from_email or "")[1].rpartition("@")
    return domain.strip(".").lower() if at else ""


def _is_sender_host(host: str, sender_host: str, from_domain: str) -> bool:
    # A configured homepage names the host exactly, up to the aliases `host_aliases`
    # declares as one site. Without one, the From domain is the next known fact: the
    # sender owns that domain and its subdomains.
    if sender_host:
        return canonical_host(host) == canonical_host(sender_host)
    return bool(from_domain) and (host == from_domain or host.endswith("." + from_domain))


def _distinct_pages(urls: list[str]) -> list[str]:
    """Collapse links that name one page into one, keeping first-seen order.

    A page and a query-string variant of it are one page (a share or tracking
    suffix the strip lists do not cover yet), and so is one path on two hosts that
    `host_aliases` in keywords.json names as one site. Different hosts are otherwise
    different pages, even under one parent domain, and query variants with no bare
    form stay apart: on one path, different queries can be different pages.
    """
    by_page: dict[tuple[str, str], list[str]] = {}
    for url in urls:
        parsed = urlparse(url)
        key = (canonical_host((parsed.hostname or "").lower()), parsed.path.rstrip("/"))
        by_page.setdefault(key, []).append(url)
    pages: list[str] = []
    for variants in by_page.values():
        bare = [url for url in variants if not urlparse(url).query]
        pages.extend(bare[:1] or variants)
    return pages


def select_primary_content_url(
    candidates: list[str], sender_host: str | None = None, from_domain: str | None = None
) -> str | None:
    """Return a canonical sender URL only when candidates identify one unambiguously.

    Path depth and frequency describe link shape, not canonical confidence. A URL
    is canonical only when the message links a single content page on the sender's
    own host: the configured homepage host, else the From address's domain. The
    sender is known, never voted in by link counts. On a large platform's host only
    that platform's post shape counts (`platform_post_paths` in keywords.json), which
    is what keeps its legal, settings and comment pages from making an issue ambiguous.
    Anything else returns None and callers use the explicit view-link or synthetic-URL
    fallback.
    """
    sender_host = (sender_host or "").lower()
    from_domain = (from_domain or "").lower()
    if not sender_host and not from_domain:
        return None
    sender_urls = list(
        dict.fromkeys(
            url
            for url in candidates
            if is_content_url(url)
            and _is_sender_host((urlparse(url).hostname or "").lower(), sender_host, from_domain)
            and _path_depth(url) >= _MIN_CONTENT_PATH_DEPTH
            and fits_platform_post_shape((urlparse(url).hostname or "").lower(), urlparse(url).path)
        )
    )
    pages = _distinct_pages(sender_urls)
    return pages[0] if len(pages) == 1 else None


def _find_view_url_in_text(text: str) -> str | None:
    """Find the web-version link in a plain-text email body.

    Text/plain newsletters render anchors as "label (url)", so the canonical post URL
    sits on the same line as its "read on the web" label. Take the URL that *follows*
    the label, never the line's first one: footers collapse nav links onto a single
    subscribe-then-web-version line, and a join URL is identical every issue,
    so adopting it would make the store dedup every later issue away as a duplicate.
    """
    for line in (text or "").splitlines():
        marker = view_in_browser_re().search(line)
        if not marker:
            continue
        url = _URL_RE.search(line, marker.end())
        if url:
            # trailing sentence punctuation is not part of the URL ("…/posts/1。")
            return _normalize_candidate(url.group().rstrip(".,;:。，、"))
    return None


# The only schemes an issue's link may have: a mail is untrusted input, and its link is drawn as
# an href on the digest and raw pages.
_LINK_SCHEMES = {"http", "https"}


def _may_name_its_recipient(url: str) -> bool:
    """Whether a link keeps a query after the tracking strip.

    A query cannot be told apart from a per-recipient token (`?token=`) by its shape, and the
    strip lists name only the parameters known to be one, so it may sign in as the reader the
    mail was sent to. A fragment never reaches the server; `_without_fragment` drops it instead.
    """
    return bool(urlsplit(url).query)


def _without_fragment(url: str) -> str:
    """The link without its fragment, which names a place on the page and nothing the server sees,
    but would still show on the page a token written there (`#sub=`)."""
    return urlunsplit(urlsplit(url)._replace(fragment=""))


def newsletter_article(
    parsed: ParsedNewsletter, source: SourceConfig, *, recipient_links: bool = True
) -> Article | None:
    """Return the email body as the Article for this newsletter issue.

    0 or 1 article. Content from text_content or unescaped html.
    Prefer the one sender-owned post URL; else the labelled web-version link in the
    text body; else the hostname-matched ESP archive; else synthetic newsletter:ID url.
    `recipient_links=False` takes no link that may name the mail's recipient, for a
    hosted tenant's source: neither web-version fallback, whose link is the recipient's
    own copy, and no link the structural step chose that keeps a query after the
    tracking strip; a fragment is dropped and the link kept. The choice itself is
    unchanged, so an issue whose one post link carries a token gets no link rather than
    another page's.
    A link that is not http(s) is no link. Empty body -> None + WARNING (singular per D5).
    """
    article_id = _generate_article_id(source.name, parsed.subject)
    sender_host = ""
    if source.homepage:
        with suppress(ValueError):
            sender_host = urlparse(source.homepage).hostname or ""
    view_url = select_primary_content_url(
        harvest_url_candidates(parsed.html_content, parsed.text_content),
        sender_host,
        sender_domain(parsed.from_email),
    )
    if view_url is None and recipient_links:
        view_url = _find_view_url_in_text(parsed.text_content) or _find_newsletter_view_url(
            parsed.html_content
        )
    if view_url is not None and urlparse(view_url).scheme.lower() not in _LINK_SCHEMES:
        view_url = None
    if view_url is not None and not recipient_links:
        view_url = None if _may_name_its_recipient(view_url) else _without_fragment(view_url)
    html_text = re.sub(r"<[^>]+>", " ", drop_non_text_elements(parsed.html_content))
    raw = parsed.text_content.strip() or " ".join(html.unescape(html_text).split())
    content = raw.strip()
    if not content:
        logger.warning(
            "Empty newsletter body for subject=%s from source=%s; skipping ingest",
            parsed.subject,
            source.name,
        )
        return None
    ref_urls: list[str] = []
    if view_url is None and source.homepage:
        # A configured publisher homepage is the only reader link allowed without
        # a confident per-issue canonical URL. Arbitrary email-body links belong to
        # the newsletter content, not to the one Article this email represents.
        homepage = strip_tracking_params(source.homepage.strip())
        if urlparse(homepage).scheme in _LINK_SCHEMES:
            ref_urls = [homepage]

    return Article(
        id=article_id,
        title=parsed.subject,
        url=view_url or f"newsletter:{article_id}",
        content=content,
        published_at=parsed.date,
        source_name=source.name,
        source_lane=source.lane,
        source_tags=source.tags,
        ref_urls=ref_urls,
        source_type=source.type,
    )
