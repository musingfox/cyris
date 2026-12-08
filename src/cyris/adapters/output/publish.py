"""Publish the HTML digest directory to Cloudflare Pages.

Deploying goes through `pages_deploy.PagesClient` (the REST direct-upload
protocol), not `wrangler pages deploy`. What the deploy is recorded as follows
Cloudflare's own verdict on the deployment — its stage — because the manifest
has to name what the next full snapshot must keep, and that is what Cloudflare
deployed, not what the edge happens to serve yet. Whether the digest counts as
*published* is still `_page_is_live`'s call: it is the receipt that caught the
2026-08-18/08-20 silent failures, and the reader's link depends on it.
"""

import logging
import os
import re
import time
from collections.abc import Callable

import httpx

from cyris.adapters.output import pages_deploy
from cyris.adapters.output.pages_deploy import DeploymentRecord, PagesClient, PagesDeployError

logger = logging.getLogger(__name__)

# grade A: part of the Pages publish timing, whose budget tests/test_publish.py pins against
# RUN_SLEEP_AFTER in workers/app/src/index.js.
DEPLOY_ATTEMPTS = 3
# Pages the site no longer carries, left out of every deploy and of the saved manifest.
# The interest map is served by the container behind sign-in now; a copy an earlier
# deploy put on Pages would stay readable at <project>.pages.dev, which no Worker gates.
RETIRED_PATHS = frozenset({"/interest.html"})
# One issue, a digest page and its raw page together, because one issue is the
# largest shortfall this system can legitimately produce. Two things put the site
# one issue ahead of the manifest: a deployment that landed but whose manifest
# save then failed, and one Cloudflare gave no verdict on and whose pages the
# alias did not serve in time, which land later.
# The lead cannot accumulate: the next deploy is a full snapshot of `new_files`
# plus the manifest, and those pages are in neither, so they are dropped and the
# count returns to one issue. Anything above that is a database describing a different
# archive: a staging clone or a point-in-time restore a few days behind, which
# is exactly what this guard is for. A same-size-but-different archive is caught
# regardless, because the check is a set difference and not a count.
ARCHIVE_SHORTFALL_TOLERANCE = 1
# Deploy attempts retry a deployment Cloudflare refused or reported failed, never
# one still in progress: on 2026-09-24 three deployments each reached `success`
# within 2s, the page was still the fallback 35s after the first, and each
# redeploy only restarted the wait. A new page usually shows by the second poll,
# but its worst case is not measured, so the window is 24 sleeps of 5s — two
# minutes, spent only on a slow day, and cut short by the deadline of the check
# that polls it (`_page_is_live`, or `page_serves` under VERIFY_BUDGET_SECONDS).
# grade A: a new page's worst case is unmeasured, so two minutes of polls, spent only on a slow day.
VERIFY_POLLS = 25
VERIFY_INTERVAL_SECONDS = 5
# Reading the archive that is already live waits on no propagation.
# grade A: the archive already live waits on no propagation, so a few short polls suffice.
LIVE_INDEX_POLLS = 3
VERIFY_TIMEOUT_SECONDS = 15
# A direct upload reached `success` within 2s on 2026-09-24, so the first read comes early
# and the waits grow: six reads over 30s, and a deployment still without a verdict after
# them goes to the alias check.
# grade A: success within 2s was observed (2026-09-24), so waits start short and still total 30s.
STAGE_WAITS_SECONDS = (0.5, 1, 2, 4, 8, 14.5)
# The run instance is stopped 15 minutes after it starts (`RUN_SLEEP_AFTER` in
# workers/app/src/index.js), whatever it is doing. Publishing keeps to 180s of
# that, the budget it had under the old 5-minute timer; the slowest run in
# digest_runs took 196s end to end. No Pages request starts unless its defined worst case
# fits the budget, so retries and polls never add up past it. Outside that bound:
# recovering an evicted asset (15s each), upload buckets beyond the first, and
# the D1 calls around the deploy. httpx's timeout is per phase of inactivity, not
# per request, so even a defined worst case is an estimate, not a hard deadline.
# grade A: publishing keeps to 180s of the run instance's 15 minutes, with the run reserve and a
# rerun's verify budget beside it.
PUBLISH_BUDGET_SECONDS = 180
# `page_serves` runs after `publish_site` has spent its own budget, so the byte check
# gets a budget of its own: a publishing rerun's Pages requests stay within 300s of entry.
VERIFY_BUDGET_SECONDS = 120
RUN_RESERVE_SECONDS = 120

# Patched by tests instead of time.monotonic, which the whole process shares.
_clock = time.monotonic


class _Deadline:
    def __init__(self, seconds: float) -> None:
        self._at = _clock() + seconds

    def fits(self, worst_case: float) -> bool:
        return _clock() + worst_case <= self._at

    def left(self) -> float:
        return self._at - _clock()


# The receipt a digest page carries in its head, naming its issue by slug: the title names it
# for a reader, by the hour its run started, and no longer holds the date (digest.html.j2).
_RECEIPT_RE = re.compile(r'<meta name="cyris-issue" content="([^"]*)">')
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _slash(path: str) -> str:
    return path if path.startswith("/") else f"/{path}"


_HREF_RE = re.compile(r"""href=["']([^"']+)["']""", re.IGNORECASE)
_DATED_HTML = re.compile(r"^/?\d{4}-\d{2}-\d{2}-.+\.html$")


def _parse_archive_anchors(html: str) -> set[str]:
    """Dated same-site hrefs on the live archive index, raw pages included, with a leading slash."""
    found: set[str] = set()
    for href in _HREF_RE.findall(html):
        if "://" in href or not _DATED_HTML.match(href):
            continue
        found.add(_slash(href))
    return found


def _archive_shortfall(live: set[str], manifest_paths) -> set[str]:
    """Live archive pages this manifest would not put on the next deploy."""
    kept = {_slash(p) for p in manifest_paths}
    return {_slash(p) for p in live} - kept


def unexpected_live_pages(live: set[str], manifest, drop) -> set[str]:
    """Live archive pages that `manifest` minus `drop` lacks, leaving out the `drop` pages.

    The one rule for "the live archive would lose a page nobody named": `publish_site`
    applies it before a deploy, and the prune preflight before it writes anything.
    """
    dropped = {_slash(p) for p in drop}
    kept = {_slash(p) for p in manifest} - dropped
    return _archive_shortfall(live, kept) - dropped


def _issue(path: str) -> str:
    """The `/{date}-{period}` stem a digest or raw page belongs to."""
    return _slash(path).removesuffix(".html").removesuffix("-raw")


# The Pages origin may sit behind Cloudflare Access, admitting only the service token the app
# Worker proxies it with (ADR-0051), so every read of it sends that token. Both or neither: half a
# token would only fetch Access's login page. Read here, beside `_client`'s token, because
# `scripts/prune_archive.py` calls these reads directly.
ARCHIVE_ACCESS_ENV_VARS = ("CYRIS_ARCHIVE_ACCESS_CLIENT_ID", "CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET")


def _archive_headers() -> dict[str, str]:
    client_id, secret = (os.environ.get(name, "") for name in ARCHIVE_ACCESS_ENV_VARS)
    if not (client_id and secret):
        return {}
    return {"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": secret}


def _landed_elsewhere(resp: httpx.Response, url: str) -> str | None:
    """The host a read ended on when redirects took it off the host it asked, else None.

    Access answers a read it does not admit by redirecting to its sign-in page, which answers 200.
    Taken as the archive, that page lists no issue, so the deploy guard would pass as for an empty
    site, and a recovered asset would be the sign-in page. Pages' own redirect, `.html` to the
    clean URL, stays on the host.
    """
    landed = resp.url.host
    return landed if landed != httpx.URL(url).host else None


def _fetch_live_index(pages_project: str) -> set[str] | None:
    url = f"https://{pages_project}.pages.dev/"
    for poll in range(1, LIVE_INDEX_POLLS + 1):
        if poll > 1:
            time.sleep(VERIFY_INTERVAL_SECONDS)
        try:
            resp = httpx.get(
                url,
                headers=_archive_headers(),
                timeout=VERIFY_TIMEOUT_SECONDS,
                follow_redirects=True,
            )
        except httpx.HTTPError as e:
            logger.warning("Live archive request failed (poll %d): %s", poll, e)
            continue
        if resp.status_code != 200:
            logger.warning("Live archive: %s answered %d (poll %d)", url, resp.status_code, poll)
            continue
        if landed := _landed_elsewhere(resp, url):
            logger.warning("Live archive: %s redirected to %s (poll %d)", url, landed, poll)
            continue
        return _parse_archive_anchors(resp.text)
    logger.error("The live archive could not be read at %s", url)
    return None


def _project_exists_with_deployments(client: PagesClient, pages_project: str) -> bool:
    """The empty-manifest probe, for a project that may not exist yet.

    A 404 here is not the guard's subject: the guard exists to stop a wrong
    `database_id` from deploying an empty archive over a live site, and a project
    with nothing behind it is not that. Create it and let the first publish run.
    Any other failure still refuses — the caller cannot tell an absent site from
    an unreadable one.
    """
    try:
        return client.has_deployments()
    except PagesDeployError as e:
        if e.status != 404:
            raise
    client.create_project()
    return False


def publish_site(
    new_files: dict[str, bytes],
    slug: str,
    manifest_store,
    pages_project: str,
    receipt_store,
    *,
    drop: frozenset[str] = frozenset(),
) -> bool:
    """Publish without a local archive: this run's files plus the D1 manifest.

    The archive is not a directory any more. Cloudflare's asset store already
    holds every byte ever deployed, so all that has to survive between runs is
    path → hash; the bytes of an evicted asset come back from the live site,
    which serves exactly what it was given. `drop` names pages to remove from
    the site; they leave the deploy and the saved manifest, and do not count
    toward the shortfall, which then tolerates no other missing issue.
    """
    if not pages_project:
        logger.warning("Pages publish enabled but promote.pages_project is empty")
        return False
    deadline = _Deadline(PUBLISH_BUDGET_SECONDS)
    client = _client(pages_project)
    if client is None:
        return False

    dropped = {_slash(p) for p in drop}
    new_files = {
        path: data
        for path, data in new_files.items()
        if _slash(path) not in dropped and _slash(path) not in RETIRED_PATHS
    }
    manifest = manifest_store.load()
    owned_at_entry = False
    if not manifest:
        try:
            owned_at_entry = receipt_store.exists(pages_project)
        except Exception as e:
            logger.error("Pages deploy receipt lookup failed: %s", e)
            return False
        if not owned_at_entry:
            try:
                if _project_exists_with_deployments(client, pages_project):
                    logger.error(
                        "Refusing to deploy an empty pages_manifest onto a Pages project "
                        "that already has deployments. Check [store] database_id, or "
                        "backfill with scripts/backfill_pages_manifest.py"
                    )
                    return False
            except Exception as e:
                logger.error("Pages deployment probe failed: %s", e)
                return False
            try:
                receipt_store.record(pages_project)
            except Exception as e:
                logger.error("Pages deploy receipt write failed: %s", e)
                return False
    if manifest or owned_at_entry:
        live = _fetch_live_index(pages_project)
        if live is None:
            if manifest:
                logger.error("Refusing to deploy: the live archive could not be read")
                return False
            # Armed only by the receipt, and the receipt is written before the
            # upload: an upload that failed outright leaves one behind for a
            # site that was never built. Refusing here would wait forever for
            # an index that only a deploy can create. A wrong database with a
            # full archive to lose does not reach this line — its index reads.
            logger.warning(
                "The live archive could not be read, but this database has no "
                "manifest to compare; deploying as a first publish"
            )
            live = set()
        missing = unexpected_live_pages(live, manifest, dropped)
        issues = {_issue(p) for p in missing}
        tolerance = 0 if dropped else ARCHIVE_SHORTFALL_TOLERANCE
        if len(issues) > tolerance:
            # The names, not just the count: five filenames tell an operator
            # whether this is the wrong `database_id` or a prune they meant.
            logger.error(
                "Refusing to deploy: the live archive still lists %d page(s) across "
                "%d issue(s) this manifest would drop, e.g. %s. Check [store] database_id",
                len(missing),
                len(issues),
                ", ".join(sorted(missing)[:5]),
            )
            return False
    updated: dict[str, str] = {}
    kept = {
        path: h
        for path, h in manifest.items()
        if _slash(path) not in dropped and _slash(path) not in RETIRED_PATHS
    }

    def deploy() -> DeploymentRecord:
        nonlocal updated
        record, updated = client.deploy_manifest(
            new_files, kept, recover=lambda path: _fetch_live(pages_project, path)
        )
        return record

    deployment = _deploy_until_verdict(client, deploy, deadline)
    if deployment is None:
        return False
    if deployment.landed:
        # Before the alias check, not after it: on 2026-09-24 a deployment was at
        # `success` while the alias still served the fallback, and a manifest that
        # waited for the alias lost that page to the next full-snapshot deploy.
        manifest_store.save(updated)
    if not _page_is_live(pages_project, slug, deadline):
        if deployment.landed:
            logger.warning(
                "Pages deployment %s landed but its page is not live yet; the deployment "
                "was recorded in the manifest. Deployment url: %s",
                deployment.id,
                deployment.url,
            )
        _report_unlanded(deployment)
        return False
    if not deployment.landed:
        manifest_store.save(updated)
    logger.info("Published HTML digest to Pages project %s", pages_project)
    return True


def _fetch_live(pages_project: str, path: str) -> bytes | None:
    """Re-fetch an archived page from the site it was deployed to.

    Pages serves the extensionless clean URL and 308s `.html` to it, so the
    redirect has to be followed or the bytes come back as a redirect body.
    """
    clean = path.removesuffix(".html").removesuffix("/index")
    url = f"https://{pages_project}.pages.dev{clean or '/'}"
    try:
        resp = httpx.get(
            url,
            headers=_archive_headers(),
            timeout=VERIFY_TIMEOUT_SECONDS,
            follow_redirects=True,
        )
    except httpx.HTTPError as e:
        logger.error("Could not recover %s from the live site: %s", path, e)
        return None
    if resp.status_code != 200:
        logger.error("Could not recover %s: %s answered %d", path, url, resp.status_code)
        return None
    if landed := _landed_elsewhere(resp, url):
        logger.warning("Could not recover %s: %s redirected to %s", path, url, landed)
        return None
    return resp.content


def _client(pages_project: str) -> PagesClient | None:
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not (account and token):
        logger.error(
            "Pages deploy needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN "
            "(the token needs Cloudflare Pages -> Edit)."
        )
        return None
    return PagesClient(account, token, pages_project)


def _deploy_until_verdict(
    client: PagesClient, deploy: Callable[[], DeploymentRecord], deadline: _Deadline
) -> DeploymentRecord | None:
    """Deploy until an attempt is not refused or failed; None once attempts run out.

    What comes back has landed or has no verdict yet. Only a deployment
    Cloudflare refused or reported failed is deployed again: one merely slow is
    waited on, because on 2026-09-24 each identical redeploy only restarted the
    wait.
    """
    for attempt in range(1, DEPLOY_ATTEMPTS + 1):
        if not deadline.fits(pages_deploy.DEPLOY_WORST_CASE_SECONDS):
            logger.error("Pages deploy attempt %d skipped: publish budget exhausted", attempt)
            return None
        try:
            deployment = deploy()
        except (PagesDeployError, httpx.HTTPError) as e:
            logger.error("Pages deploy failed (attempt %d): %s", attempt, e)
            continue
        deployment = _await_verdict(client, deployment, deadline)
        if deployment.failed:
            logger.error(
                "Pages deployment %s ended %s at stage %s (attempt %d)",
                deployment.id,
                deployment.status,
                deployment.stage,
                attempt,
            )
            continue
        return deployment
    return None


def _report_unlanded(deployment: DeploymentRecord) -> None:
    if deployment.landed:
        return
    # The deployment's own url is not probed, only named: whether it serves
    # sooner than the alias is unknown, and an operator can open it by hand.
    logger.error(
        "Pages deployment %s gave no verdict (last stage %s, status %s) and its page is "
        "not live; not recorded. Deployment url: %s",
        deployment.id,
        deployment.stage,
        deployment.status,
        deployment.url,
    )


def _await_verdict(
    client: PagesClient, deployment: DeploymentRecord, deadline: _Deadline
) -> DeploymentRecord:
    """Re-read a deployment until Cloudflare says it landed or failed, or polls run out.

    A poll that errors is a poll spent, not a failed deployment: the deployment
    itself may be fine, and only Cloudflare's own answer decides that.
    """
    # Whether a direct upload is already at deploy/success on creation has never
    # been observed; every run's log answers it.
    logger.info(
        "Pages deployment %s created: stage %s, status %s, url %s",
        deployment.id,
        deployment.stage,
        deployment.status,
        deployment.url,
    )
    for poll, wait in enumerate(STAGE_WAITS_SECONDS, start=1):
        if deployment.landed or deployment.failed:
            break
        # Shortened, not skipped: the read after it must still fit if it times out.
        wait = min(wait, deadline.left() - pages_deploy.TIMEOUT_SECONDS)
        if wait <= 0:
            break
        time.sleep(wait)
        try:
            deployment = client.get_deployment(deployment.id)
        except (PagesDeployError, httpx.HTTPError) as e:
            logger.warning(
                "Pages deployment %s: stage read failed (poll %d): %s", deployment.id, poll, e
            )
    return deployment


def page_serves(pages_project: str, path: str, expected: bytes) -> bool:
    """True when the live page at `path` serves exactly `expected`, within the poll budget.

    The whole body is compared, not a title: an older render of the same issue carries
    the same date and would pass `_page_is_live`. Pages serves the clean URL, so the
    `.html` suffix is dropped before the request.
    """
    clean = path.removesuffix(".html").removesuffix("/index")
    url = f"https://{pages_project}.pages.dev{clean or '/'}"
    deadline = _Deadline(VERIFY_BUDGET_SECONDS)
    for poll in range(1, VERIFY_POLLS + 1):
        if not deadline.fits(VERIFY_INTERVAL_SECONDS + VERIFY_TIMEOUT_SECONDS):
            break
        if poll > 1:
            time.sleep(VERIFY_INTERVAL_SECONDS)
        try:
            resp = httpx.get(
                url,
                headers=_archive_headers(),
                timeout=VERIFY_TIMEOUT_SECONDS,
                follow_redirects=True,
            )
        except httpx.HTTPError as e:
            logger.warning("Pages verify request failed (poll %d): %s", poll, e)
            continue
        if landed := _landed_elsewhere(resp, url):
            logger.warning("Pages verify: %s redirected to %s (poll %d)", url, landed, poll)
            continue
        if resp.status_code == 200 and resp.content == expected:
            return True
        logger.warning(
            "Pages verify: %s served %d without the rendered page (poll %d)",
            url,
            resp.status_code,
            poll,
        )
    logger.error("Pages verify: %s does not serve the rendered page", url)
    return False


def _names_issue(page: str, slug: str) -> bool:
    """Whether `page` is the digest page of `slug`, by its receipt, else by the title it had before.

    A page carrying a receipt is that issue's only when the receipt names `slug`. A page with
    none was published before the receipt was: a run, a republish and a rerun verify the page
    they just rendered, which carries one, but `scripts/prune_archive.py` verifies the newest
    issue's live page without deploying it. Such a page's title held the issue's ISO date, which
    no archive title holds.
    """
    if match := _RECEIPT_RE.search(page):
        return match.group(1) == slug
    title = _TITLE_RE.search(page)
    return title is not None and slug[:10] in title.group(1)


def _page_is_live(pages_project: str, slug: str, deadline: _Deadline) -> bool:
    """Fetch the deployed page and assert it is the digest, not the 404 fallback.

    wrangler exits 0 without deploying, and truncates its own output mid-upload,
    so neither the exit code nor a stdout receipt proves anything — that is how
    the 2026-08-18 evening and 2026-08-20 morning digests lost their Discord
    links while both deploy attempts "succeeded". A missing page is served as
    the Archive index with HTTP 200, so the status code proves nothing either:
    the receipt is the page's own `cyris-issue` meta tag, which names its slug. The
    title was the receipt until it named the issue by its hour instead of its date.

    ponytail: a re-run of the same period passes on the previous deploy's page.
    Re-runs overwrite the same URL, so the link is never dead — only possibly stale.
    """
    url = f"https://{pages_project}.pages.dev/{slug}"
    for poll in range(1, VERIFY_POLLS + 1):
        if not deadline.fits(VERIFY_INTERVAL_SECONDS + VERIFY_TIMEOUT_SECONDS):
            break
        if poll > 1:
            time.sleep(VERIFY_INTERVAL_SECONDS)
        try:
            resp = httpx.get(
                url,
                headers=_archive_headers(),
                timeout=VERIFY_TIMEOUT_SECONDS,
                follow_redirects=True,
            )
        except httpx.HTTPError as e:
            logger.warning("Pages verify request failed (poll %d): %s", poll, e)
            continue
        if landed := _landed_elsewhere(resp, url):
            logger.warning("Pages verify: %s redirected to %s (poll %d)", url, landed, poll)
            continue
        if _names_issue(resp.text, slug):
            return True
        match = _RECEIPT_RE.search(resp.text)
        served = match.group(1) if match else ""
        logger.warning(
            "Pages verify: %s served %d naming issue %r, expected %s (poll %d)",
            url,
            resp.status_code,
            served,
            slug,
            poll,
        )
    logger.error("Pages verify: %s is not live; the digest is not published", url)
    return False
