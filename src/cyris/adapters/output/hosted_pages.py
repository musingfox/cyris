"""A hosted tenant's site: the pages its runs publish, kept in the tenant's own Durable Object.

Hosted mode's publisher. `bootstrap.build_deps` wires it into the seam the Pages publisher fills
(`publish_site`, `page_serves`, `site_filenames`) when the store carries a tenant id, so a hosted
run renders its pages as every run does and then writes them through the gateway into the
tenant's `hosted_pages` table (`adapters/store/hosted_schema.sql`), never to a Pages project.
The hosted Worker reads them back from the same object and serves them at the root of its reader
host, to the tenant the reader's session names; no URL names a tenant. The pages link that site
by its reader URLs (`ReaderSiteLinks`), and are stored under their file names.
docs/decisions/0029-a-hosted-tenants-pages-live-in-its-durable-object.md.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from cyris.adapters.output.html_digest import FAVICON, SiteLinks
from cyris.adapters.store.d1 import D1Queryable

logger = logging.getLogger(__name__)

# Each run period's number in an issue's reader URL, `/<YYYYMMDD>-<n>`: fixed, and always in the
# URL, so an issue keeps its URL whatever periods a tenant's schedule runs. `ISSUE_PERIODS` in
# workers/app/src/hosted_pages.js reads them back; tests/test_hosted_config.py holds the two.
# grade A: the reader URL's shape, the owner's (2026-11-23, ADR-0029).
ISSUE_NUMBERS = {"morning": 1, "evening": 2, "third": 3, "fourth": 4}

# The reader URL of the archive, stored as `/index.html`: the root serves the latest issue.
# `ARCHIVE_PAGE` in workers/app/src/hosted_pages.js; tests/test_hosted_config.py holds them.
ARCHIVE_PAGE = "/issues"

# The suffix of an issue's raw page's reader URL, as of its file name.
RAW_SUFFIX = "-raw"

# What a page is served as, by its suffix: the site holds HTML pages and its favicon.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
}

# A digest page, "/2026-11-18-morning.html": written after every other page of a publish, so a
# digest page in the table means its raw page and the archive already went in before it.
_DIGEST_PAGE = re.compile(r"^/\d{4}-\d{2}-\d{2}-[^/]+(?<!-raw)\.html$")

_UPSERT = (
    "INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?) "
    "ON CONFLICT(path) DO UPDATE SET body = excluded.body, "
    "content_type = excluded.content_type, updated_at = excluded.updated_at"
)


# The tenant's settings page in its site: the page every edition shares, which the hosted
# Worker serves (ADR-0043). `SHARED_PAGE` in workers/app/src/hosted_shared_settings.js;
# tests/test_hosted_config.py holds them.
SETTINGS_PAGE = "/settings"

# The tenant's interest map in its site: a page its run writes beside the digest pages, as of
# the run's end, which the Worker serves at the clean URL (ADR-0048). `INTEREST_PAGE` in
# workers/app/src/hosted_pages.js; tests/test_hosted_config.py holds them.
INTEREST_PAGE = "/interest"


class ReaderSiteLinks(SiteLinks):
    """A hosted tenant's site as its readers reach it: at the reader host's root, by URLs that
    name no tenant (ADR-0029). `/` is the latest issue, `/issues` the archive, `/<YYYYMMDD>-<n>`
    an issue and `/<YYYYMMDD>-<n>-raw` its raw page; the files keep their names.
    """

    archive = ARCHIVE_PAGE
    favicon = f"/{FAVICON.name}"
    # The hosted Worker's own copy, which every tenant's pages share.
    fonts = "/static/fonts/"

    def assets(self) -> dict[str, bytes]:
        return {FAVICON.name: FAVICON.read_bytes()}

    def issue(self, date: str, period: str) -> str:
        """`/<YYYYMMDD>-<n>`. Raises ValueError for a period with no number: no URL serves it."""
        if period not in ISSUE_NUMBERS:
            raise ValueError(f"a reader URL names no issue of period {period!r}")
        return f"/{date.replace('-', '')}-{ISSUE_NUMBERS[period]}"

    def raw(self, date: str, period: str) -> str:
        return self.issue(date, period) + RAW_SUFFIX

    def archive_url(self, site: str) -> str:
        return site + self.archive

    def raw_url(self, site: str, date: str, period: str) -> str:
        return site + self.raw(date, period)


READER_SITE_LINKS = ReaderSiteLinks()


def _slash(path: str) -> str:
    return path if path.startswith("/") else f"/{path}"


class HostedPages:
    """The pages of one hosted tenant's site, in its Durable Object behind the gateway."""

    def __init__(
        self,
        client: D1Queryable,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = client
        self._now = now

    def publish(self, new_files: dict[str, bytes], slug: str) -> bool:
        """Write `new_files` into the tenant's site; True once every page is in it.

        Each body is a bound value, never part of the statement, because a raw page is over a
        statement's 100 KB. `slug` names the issue the run published; the write itself is the
        receipt, since the Worker serves exactly the row it reads.
        """
        stamp = self._now().isoformat(timespec="seconds")
        rows = []
        for path, data in new_files.items():
            path = _slash(path)
            content_type = CONTENT_TYPES.get(PurePosixPath(path).suffix)
            if content_type is None:
                logger.error("Hosted pages: the site serves no page like %s; nothing written", path)
                return False
            try:
                body = data.decode("utf-8")
            except UnicodeDecodeError:
                logger.error("Hosted pages: %s is not UTF-8 text; nothing written", path)
                return False
            rows.append((path, body, content_type))
        rows.sort(key=lambda row: bool(_DIGEST_PAGE.match(row[0])))
        try:
            for path, body, content_type in rows:
                written = self._db.query(_UPSERT, [path, body, content_type, stamp]).changes
                if written != 1:
                    logger.error("Hosted pages: writing %s changed %d rows, not 1", path, written)
                    return False
        except Exception as e:
            logger.error("Hosted pages: the write for %s failed: %s", slug, e)
            return False
        logger.info("Stored %d page(s) of %s in the tenant's site", len(rows), slug)
        return True

    def publish_interest(self, render: Callable[[datetime], str]) -> None:
        """Draw the interest map as of now with `render` and store it in the tenant's site.

        A hosted vote takes effect only at the next run (ADR-0039), so the page the run writes
        as it ends is never older than the state it draws. Raises when the page cannot be
        rendered or written; the run logs that and goes on (ADR-0048).
        """
        stamp = self._now()
        path = INTEREST_PAGE + ".html"
        body = render(stamp)
        written = self._db.query(
            _UPSERT, [path, body, CONTENT_TYPES[".html"], stamp.isoformat(timespec="seconds")]
        ).changes
        if written != 1:
            raise RuntimeError(f"writing {path} changed {written} rows, not 1")
        logger.info("Stored the interest map in the tenant's site")

    def retire_interest(self) -> None:
        """Take the interest map an earlier run wrote out of the tenant's site.

        The Worker then answers its path with the fixed 404 it gives a page no run wrote.
        Raises when the delete fails; the run logs that and goes on, as for `publish_interest`.
        """
        path = INTEREST_PAGE + ".html"
        if self._db.query("DELETE FROM hosted_pages WHERE path = ?", [path]).changes:
            logger.info("Took the interest map out of the tenant's site")

    def serves(self, path: str, expected: bytes) -> bool:
        """Whether the site holds exactly `expected` at `path`, the bytes the Worker would serve."""
        rows = self._db.query("SELECT body FROM hosted_pages WHERE path = ?", [_slash(path)]).rows
        return bool(rows) and rows[0]["body"].encode("utf-8") == expected

    def filenames(self) -> list[str]:
        """Every page and asset the site holds, by file name, as the Pages manifest lists them."""
        rows = self._db.query("SELECT path FROM hosted_pages ORDER BY path").rows
        return [row["path"].lstrip("/") for row in rows]
