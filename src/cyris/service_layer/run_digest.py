"""Use case: full pipeline run — fetch, store, score, digest, output."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from cyris.domain.models import (
    NO_LLM_MODEL,
    Article,
    ArticleState,
    Lane,
    StoredArticle,
    TopicSummary,
    UsageStats,
    is_degraded_run,
)
from cyris.domain.selection import count_dead_links, digest_urls
from cyris.domain.suppression import Suppression, suppression_until
from cyris.domain.triage import RejectReason
from cyris.service_layer.alerts import AlertKind, RunAlert
from cyris.service_layer.digest_pipeline import DigestPipeline, filter_order
from cyris.service_layer.fetching import fetch_all_articles, of_kept_sources
from cyris.service_layer.ports import EmbeddingRejectedError
from cyris.service_layer.schedule import PERIOD_ORDER, Period, is_latest_issue
from cyris.service_layer.scoring import score_in_batches, select_scorable
from cyris.service_layer.stage_clock import timed
from cyris.service_layer.topic_order import recent_topic_list
from cyris.service_layer.vote_order import VoteOrder
from cyris.utils.timezone import now_in_timezone

if TYPE_CHECKING:
    from cyris.bootstrap import Deps
    from cyris.service_layer.ports import ArticlePages
    from cyris.service_layer.prefilter import EarlyPass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunOptions:
    period: Period = "morning"
    dry_run: bool = False
    force: bool = False
    rerun_of: str | None = None
    # The issue's date, YYYY-MM-DD. A `--if-due` tick names the date of the clock
    # reading that chose its period, taken when it started, so one that waits past
    # midnight for the digest-run lock keeps it. A manual run names one only when
    # asked: the onboarding's first issue names yesterday when both of today's
    # publish hours are still to come. None dates it today in the deployment's
    # timezone when the pipeline writes it.
    date: str | None = None
    # Set only by the Worker's catch-up of a digest hour with no ok run. Its issue already
    # saved means a run was cut after the save: this run finishes that one from what it
    # saved (`_finish_saved_issue`) instead of making the issue again over what arrived
    # since. No saved issue, a dry run or a rerun: a full run, as without it.
    catch_up: bool = False


@dataclass
class RunReport:
    status: str  # "ok" | "no_articles" | "no_pending"
    rendered: str | None = None  # dry-run render of the digest
    html_path: Path | None = None
    failed_sources: list[str] = field(default_factory=list)
    # `not_latest`: the later (date, period) that refused the rerun.
    later: tuple[str, str] | None = None
    # `ok` on a publish: the slug the site now serves.
    slug: str | None = None


def newest_articles[A: (Article, StoredArticle)](articles: list[A], n: int) -> list[A]:
    """The `n` most recently published of `articles`, in their original order.

    Published, not first seen: every article one run saves shares a first-seen
    time. The order is kept so the cap changes which articles run, never how.
    """
    keep = {a.url for a in sorted(articles, key=lambda a: a.published_at, reverse=True)[:n]}
    return [a for a in articles if a.url in keep]


def _render_site(
    deps: "Deps", content, collected, *, raw_page: bool, degraded: bool
) -> dict[str, bytes]:
    """This run's pages as bytes, keyed by the path Pages will serve them at."""
    writer = deps.html_writer
    page = "/" + writer.digest_filename(content.date, content.period)
    pages = {page: writer.render(content, raw_page=raw_page, degraded=degraded)}
    if collected:
        raw = "/" + writer.raw_filename(content.date, content.period)
        pages[raw] = writer.render_raw(
            content.date,
            content.period,
            collected,
            content.output_language,
            started_at=content.started_at,
        )
    # The archive leads with this run's issue: its title and count come from memory.
    return _with_archive(deps, pages, lead=content)


def _with_archive(deps: "Deps", pages: dict[str, str], *, lead) -> dict[str, bytes]:
    """`pages` plus the archive page and the site's assets, as bytes.

    The archive lists every digest the site holds, `pages` included, and leads
    with `lead`'s issue.
    """
    writer = deps.html_writer
    known = sorted({*deps.site_filenames(), *(p.lstrip("/") for p in pages)})
    # Counts are decoration; the list is what Pages recovery rebuilds from. A failed
    # read costs the rows their counts, never the index its issues or the publish.
    try:
        counts = deps.archive_counts()
    except Exception as e:
        logger.error("Failed to read the archive's article counts: %s", e)
        counts = {}
    # The same for each issue's start: a row without one is named by its date.
    starts = {}
    if deps.archive_starts is not None:
        try:
            starts = deps.archive_starts()
        except Exception as e:
            logger.error("Failed to read the archive's issue starts: %s", e)
    index = writer.render_index(known, content=lead, counts=counts, starts=starts)
    pages = {**pages, "/index.html": index}
    # Every deploy, not only the first: a manifest rebuilt from the archive's
    # anchors would not name it.
    assets = {f"/{name}": data for name, data in writer.site_assets().items()}
    return {**{path: html.encode("utf-8") for path, html in pages.items()}, **assets}


def _recorded_rows(deps: "Deps", key: tuple[str, str]) -> list[StoredArticle]:
    """The stored rows of `key`'s recorded inputs, in the order the run was given them,
    each as its state is now. A recorded URL whose row is gone is skipped."""
    urls = deps.digest_input_store.load(*key) or []
    by_url = {a.url: a for a in deps.store.get_by_urls(urls)}
    return [by_url[url] for url in urls if url in by_url]


def _raw_page_for(deps: "Deps", key: tuple[str, str], stored) -> tuple[bool, dict[str, str]]:
    """The raw page of a republished issue, rebuilt from its recorded inputs.

    Each article is read as its state is now, in the order the run was given it. No
    record, no row left, or a failed read gives no raw page, and the digest page
    republishes without a link to one.
    """
    if not stored.raw_page or deps.digest_input_store is None:
        return False, {}
    try:
        rows = _recorded_rows(deps, key)
        if not rows:
            return False, {}
        writer = deps.html_writer
        path = "/" + writer.raw_filename(*key)
        html = writer.render_raw(
            *key, rows, stored.content.output_language, started_at=stored.content.started_at
        )
        return True, {path: html}
    except Exception as e:
        logger.error("Failed to rebuild the raw page for %s %s: %s", *key, e)
        return False, {}


def _issue_start(deps: "Deps", options: RunOptions, started_at: datetime) -> datetime | None:
    """The start the issue is named by: this run's, or the one a rerun's issue has.

    A rerun replaces its issue rather than adding one, so the issue keeps its name; one stored
    without a start stays without, and so does one whose stored row cannot be read.
    """
    if options.rerun_of is None:
        return started_at
    if deps.digest_store is None:
        return None
    try:
        stored = deps.digest_store.load(options.rerun_of, options.period)
    except Exception as e:
        logger.error("Failed to read the start of the issue being rerun: %s", e)
        return None
    return stored.content.started_at if stored is not None else None


def _rerun_rows(deps: "Deps", options: RunOptions, summary: dict) -> list[StoredArticle]:
    """The stored articles a rerun was given, in recorded order, whatever their state.

    A recorded URL whose row is gone is skipped and counted in `inputs_missing`.
    """
    if deps.digest_input_store is None:
        return []
    urls = deps.digest_input_store.load(options.rerun_of, options.period) or []
    found = {a.url: a for a in deps.store.get_by_urls(urls)}
    summary["inputs_missing"] = len(urls) - len(found)
    return [found[url] for url in urls if url in found]


def _keeping_scores(kept: dict[str, float], then):
    """A score persist that also keeps each batch's scores by URL, then calls `then`."""

    def persist(url_to_score_lang: dict[str, tuple[float, str]]) -> None:
        kept.update({url: score for url, (score, _lang) in url_to_score_lang.items()})
        if then is not None:
            then(url_to_score_lang)

    return persist


def _republish_missing(deps: "Deps", summary: dict, *, chooses_no_llm: bool) -> None:
    """Publish every stored issue the site does not list: one whose run failed to publish.

    That run marked the issue's articles accepted, so no later run digests them
    again; the issue survives as its D1 `digests` row, and its raw page is rebuilt
    from the `digest_inputs` row when one exists. A run killed between the save and
    the states left its articles pending: its issue is published here all the same,
    and a later run digests those articles again, unless the Worker's catch-up has
    finished it first (`_finish_saved_issue`). A hosted tenant restored from an
    export holds none of the older issues' pages that export left out (ADR-0066),
    so its first run publishes them all here. An issue whose stored content no longer
    reads, such as one saved before `DigestContent` changed, is named in
    `republish_unreadable` and the rest are published.
    """
    if deps.digest_store is None or deps.publish_site is None or deps.html_writer is None:
        return
    issues = deps.digest_store.issues()
    if not issues:
        return
    writer = deps.html_writer
    live = set(deps.site_filenames())
    missing = [key for key in issues if writer.digest_filename(*key) not in live]
    if not missing:
        return
    pages: dict[str, str] = {}
    slugs: list[str] = []
    unreadable: list[str] = []
    newest = None
    for key in missing:
        slug = Path(writer.digest_filename(*key)).stem
        try:
            stored = deps.digest_store.load(*key)
        except Exception as e:  # noqa: BLE001 - one unreadable issue must not hold back the rest
            logger.error("Failed to read the stored issue %s to republish it: %s", slug, e)
            unreadable.append(slug)
            continue
        if newest is None:
            newest = stored.content
        degraded = is_degraded_run(stored.content.usage, chooses_no_llm=chooses_no_llm)
        raw_page, extra = _raw_page_for(deps, key, stored)
        pages["/" + writer.digest_filename(*key)] = writer.render(
            stored.content, raw_page=raw_page, degraded=degraded
        )
        pages.update(extra)
        slugs.append(slug)
    if unreadable:
        summary["republish_unreadable"] = unreadable
    if not slugs:
        return
    # The most recently saved issue, not the republished one, so a newer live
    # issue keeps the archive's headline card; the newest republished one when
    # that issue's content no longer reads.
    try:
        lead = deps.digest_store.load(*issues[0]).content
    except Exception as e:  # noqa: BLE001 - the archive still lists every issue it can
        logger.error("Failed to read the newest stored issue for the archive: %s", e)
        lead = newest
    published = False
    try:
        published = deps.publish_site(_with_archive(deps, pages, lead=lead), slugs[0])
    except Exception as e:
        logger.error("Failed to republish %s: %s", ", ".join(slugs), e)
    if published:
        deps.on_progress(f"Republished {', '.join(slugs)}")
        summary["republished"] = slugs
    else:
        summary["republish_failed"] = slugs


def _publish_verified(deps: "Deps", pages: dict[str, bytes], slug: str) -> bool:
    """True only when the site took `pages` and the live page serves the bytes just rendered.

    Any failure, a missing publisher or page check included, is logged and reads as False.
    """
    path = f"/{slug}.html"
    try:
        if deps.publish_site is None or deps.page_serves is None:
            logger.error("Publish: the site publisher or its page check is not wired")
            return False
        if not deps.publish_site(pages, slug):
            return False
        return deps.page_serves(path, pages[path])
    except Exception as e:
        logger.error("Publish verification failed for %s: %s", slug, e)
        return False


def rerender_digest(deps: "Deps", date: str, period: str) -> RunReport:
    """A stored issue re-rendered with today's templates; no LLM call, no write, no send."""
    if deps.digest_store is None or deps.html_writer is None:
        raise ValueError("rerendering needs the digest store and the HTML writer")
    stored = deps.digest_store.load(date, period)
    if stored is None:
        return RunReport(status="not_found")
    degraded = is_degraded_run(
        stored.content.usage, chooses_no_llm=deps.cfg.app.llm_provider.chooses_no_llm
    )
    html = deps.html_writer.render(stored.content, raw_page=stored.raw_page, degraded=degraded)
    return RunReport(status="ok", rendered=html)


async def run_digest(deps: "Deps", options: RunOptions) -> RunReport:
    """Run the full pipeline, and leave one line saying what it cost.

    The summary is emitted whatever happens, including the exception path — a
    run that died is the one whose numbers are worth reading. It is JSON on one
    line because the container's stdout is the only log this deployment keeps:
    `wrangler.toml` sends it to Workers Logs, which retains it for seven days.
    Nothing here is a substitute for `usage_log`, which is the permanent record;
    this is what the seven-day window is for.
    """
    started = time.monotonic()
    started_at = datetime.now(UTC)
    summary: dict[str, object] = {
        "event": "run_summary",
        # Overwritten on every path that returns; an exception leaves it as it
        # is, which is what makes a crash visible in the same query as a run.
        "status": "error",
        "period": options.period,
        "dry_run": options.dry_run,
        # The key D1 `vote_similarity_shadow` rows are stamped with, so the two join.
        "started_at": started_at.isoformat(timespec="seconds"),
        # Seconds per stage, filled as each stage ends, so a run that died or was cancelled
        # still says where it was. A stage the run did not reach or skip has no key. Some
        # stages run beside others, so these can add up to more than `wall_seconds`.
        "stage_seconds": {},
        # Seconds the run waited, where it first needed them, for what ran beside it: scoring
        # (its read-back included), summarize, and the article pages (`lengthen`, the filter's
        # waits and the one after it) when they are read beside the run. That wait, not their
        # `stage_seconds`, is what `wall_seconds` paid for them.
        "stage_waits": {},
    }
    # Held here, not read back off `summary["status"]`: a SIGTERM is a
    # CancelledError, which is not an Exception, and that run's status is also
    # "error". Alerting on the status would page somebody for a deploy.
    failure: Exception | None = None
    # What `_run_digest` started beside itself; nothing it started runs on after it ends.
    background: list[asyncio.Task] = []
    try:
        return await _run_digest(deps, options, summary, background)
    except Exception as exc:
        failure = exc
        raise
    finally:
        # A run that raised lets them finish, so scoring stores what it scored, as it did when
        # it ran before the filter; a cancelled run (a SIGTERM) stops them.
        if failure is None:
            for task in background:
                task.cancel()
        for outcome in await asyncio.gather(*background, return_exceptions=True):
            if isinstance(outcome, Exception) and outcome is not failure:
                logger.error("Work the run started beside itself failed: %r", outcome)
        summary["wall_seconds"] = round(time.monotonic() - started, 2)
        for timing in ("stage_seconds", "stage_waits"):
            summary[timing] = {
                stage: round(seconds, 2) for stage, seconds in summary[timing].items()
            }
        if deps.llm_timings is not None:
            try:
                summary["llm_timings"] = deps.llm_timings()
            except Exception as e:  # noqa: BLE001 - a failed read must not replace the run's result
                logger.error("Failed to read the model call timings: %s", e)
        if deps.process_usage is not None:
            try:
                summary.update(deps.process_usage())
            except Exception as e:  # noqa: BLE001 - a failed read must not replace the run's result
                logger.error("Failed to read the process's resource use: %s", e)
        if deps.record_spend is not None:
            # Whatever ended the run: a run that raised after its model calls spent them too.
            try:
                summary["ai_spend"] = deps.record_spend()
            except Exception as e:  # noqa: BLE001 - a lost record must not replace the result
                logger.error("Failed to record the run's AI spend: %s", e)
        if deps.publish_interest is not None and not options.dry_run:
            # Whatever ended the run, an early return included: its votes and holds are applied
            # by now, and the map is drawn from them (ADR-0048). Never the run's failure.
            try:
                deps.publish_interest()
            except Exception as e:  # noqa: BLE001 - a lost map must not replace the result
                logger.error("Failed to store the interest map: %s", e)
                summary["interest_page_error"] = str(e)
        if failure is not None:
            # What the failure alert says, kept with the run: the onboarding's
            # first issue tells the reader why the run it started failed.
            try:
                summary["error"] = failure_alert_text(failure)
            except Exception:  # noqa: BLE001 - str() of the failure raised; its type still says something
                summary["error"] = type(failure).__name__
        logger.info("run_summary %s", json.dumps(summary, ensure_ascii=False, default=str))
        if deps.record_run is not None:
            # Raising in `finally` would replace the run's own exception, or turn
            # a return into one; the line above already holds the result.
            try:
                deps.record_run(summary)
            except Exception as e:
                logger.error("Failed to record the run: %s", e)
        # After the record. Its own guard, and one per channel inside: composing
        # the message calls str() on the run error, and a channel that raises
        # must not replace that error or skip the other channel.
        try:
            await _send_failure_alert(deps, options, summary, failure, started_at)
        except Exception as e:
            logger.error("Failed to send the failure alert: %s", e)


def failure_alert_text(failure: Exception) -> str:
    """`RuntimeError: ...`, or just the type when the message is empty.

    `str(failure)` can itself raise. Callers keep that inside the alert guard.
    """
    message = str(failure)
    name = type(failure).__name__
    return f"{name}: {message}" if message else name


async def _send_failure_alert(
    deps: "Deps",
    options: RunOptions,
    summary: dict,
    failure: Exception | None,
    started_at: datetime,
) -> None:
    """One alert per configured channel when a run raised, or fetched nothing
    while at least one source failed — also when the window's stored rows still
    made an issue, since a dead source stays dead behind them.

    An empty window whose sources all answered is not an alert.
    """
    if options.dry_run:
        return
    if failure is not None:
        alert = _run_alert(
            deps, options, started_at, "run_failed", error=failure_alert_text(failure)
        )
    else:
        failed = summary.get("failed_sources") or []
        if summary.get("fetched") != 0 or not failed:
            return
        alert = _run_alert(deps, options, started_at, "fetched_nothing", sources=tuple(failed))
    await _send_run_alert(deps, alert)


def _run_alert(
    deps: "Deps",
    options: RunOptions,
    started_at: datetime,
    kind: AlertKind,
    **values: str | tuple[str, ...],
) -> RunAlert:
    """The alert about this run, in the interface language (ADR-0027, ADR-0102).

    A rerun may load settings with no `digest` table; its alert still goes out, in English.
    """
    return RunAlert(
        kind=kind,
        period=options.period,
        started_at=started_at,
        timezone=deps.cfg.app.general.timezone,
        language=deps.cfg.app.interface_language,
        **values,
    )


async def _send_run_alert(deps: "Deps", alert: RunAlert) -> None:
    await send_alert(deps.cfg.app.notify, deps.send_discord_alert, deps.send_email_alert, alert)
    if deps.send_operator_alert is not None:
        # A hosted run's operator, beside the reader: its own guard, as each channel has.
        try:
            await deps.send_operator_alert(alert)
        except Exception as e:
            logger.error("Failure alert: operator skipped: %s", e)


async def _warn_vote_similarity_rejected(
    deps: "Deps", options: RunOptions, started_at: datetime, rejection: EmbeddingRejectedError
) -> None:
    """A separate warning that vote similarity could not run, beside the normal digest.

    The run is not degraded and the digest is not touched: this only tells the reader
    why their votes did nothing. Never raises, since a lost warning must not fail a run
    that is publishing.
    """
    if options.dry_run:
        return
    try:
        alert = _run_alert(
            deps,
            options,
            started_at,
            "vote_similarity_rejected",
            status=str(rejection.status_code),
            detail=rejection.detail,
        )
        await _send_run_alert(deps, alert)
    except Exception as e:
        logger.error("Failed to send the vote similarity warning: %s", e)


async def send_alert(notify, send_discord_alert, send_email_alert, alert: RunAlert) -> None:
    """`alert` to each channel `notify` configures; each sender words it as it sends.

    Empty configuration does not call the sender, so nothing is worded. Each call has
    its own guard so one channel's failure, wording included, still leaves the other
    its attempt.
    """
    if not notify.discord_webhook_url:
        logger.info("Failure alert: no webhook set, skipping Discord")
    else:
        try:
            await send_discord_alert(notify.discord_webhook_url, alert)
        except Exception as e:
            logger.error("Failure alert: Discord skipped: %s", e)
    if not notify.email_to:
        logger.info("Failure alert: no email address set, skipping mail")
    elif send_email_alert is None:
        logger.warning(
            "Failure alert: an email address is set, but CLOUDFLARE_ACCOUNT_ID or "
            "CLOUDFLARE_API_TOKEN is missing, so no mail can be sent"
        )
    else:
        try:
            await send_email_alert(notify.email_to, notify.email_from, alert)
        except Exception as e:
            logger.error("Failure alert: mail skipped: %s", e)


def _worker_domain(deps: "Deps") -> str:
    """The first of the app Worker's custom domains, or "" to fall back to pages.dev.

    Pages lacks `/api/vote`, so a reader who arrives there sees no vote buttons.
    A failed lookup still falls back, and the warning keeps a token that lacks
    Workers Scripts Read from passing as a Worker with no domain.
    """
    if deps.worker_domains is None:
        return ""
    try:
        hosts = deps.worker_domains()
    except Exception as e:  # noqa: BLE001 - any failure means the same fallback
        logger.warning("Could not list the app Worker's custom domains: %s", e)
        return ""
    if len(hosts) > 1:
        logger.info("The app Worker has %s; the digest link uses %s", ", ".join(hosts), hosts[0])
    return hosts[0] if hosts else ""


def _published_url(deps: "Deps", content, slug: str) -> str:
    """The online URL of `content`'s issue, published as `slug`.

    Cloudflare Pages serves the extensionless clean URL; a hosted tenant's site its reader
    URL (`Deps.issue_path`).
    """
    promote = deps.cfg.app.promote
    host = promote.custom_domain or _worker_domain(deps)
    if not host:
        return f"https://{promote.pages_project}.pages.dev/{slug}"
    path = (
        deps.issue_path(content.date, content.period) if deps.issue_path is not None else f"/{slug}"
    )
    return f"https://{host}{path}"


async def _notify(
    deps: "Deps",
    content,
    summary: dict,
    *,
    digest_url: str,
    publish_failed: bool,
    raw_page: bool,
    degraded: bool,
) -> None:
    """The issue's Discord message, and its mail: kept for the hosted Worker, or sent."""
    notify = deps.cfg.app.notify

    def stage():
        return timed(summary["stage_seconds"], "notify")

    if not notify.discord_webhook_url:
        # A run that notifies nobody looks exactly like a run that notified
        # everybody, from the log. Say which one it was.
        logger.info("No Discord webhook configured — skipping the digest notification")

    with stage():
        summary["discord_notification"] = await deps.send_discord(
            notify.discord_webhook_url,
            content,
            digest_url=digest_url,
            publish_failed=publish_failed,
            degraded=degraded,
        )

    if deps.keep_digest_mail is not None:
        with stage():
            summary["mail_notification"] = await deps.keep_digest_mail(
                content,
                digest_url=digest_url,
                publish_failed=publish_failed,
                raw_page=raw_page,
                degraded=degraded,
            )
    elif not notify.email_to:
        logger.info("No email address configured — skipping the digest mail")
        summary["mail_notification"] = {"status": "skipped"}
    elif deps.send_email is None:
        missing = "CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is missing"
        logger.warning("An email address is set, but %s, so no mail can be sent", missing)
        summary["mail_notification"] = {"status": "failed", "reason": missing}
    else:
        with stage():
            summary["mail_notification"] = await deps.send_email(
                notify.email_to,
                notify.email_from,
                content,
                digest_url=digest_url,
                publish_failed=publish_failed,
                raw_page=raw_page,
                degraded=degraded,
            )


async def _finish_saved_issue(deps: "Deps", summary: dict, stored) -> RunReport:
    """The steps a cut run left after saving its issue, done from what it saved; no LLM call.

    The saved issue lists only the URLs it accepted, so those alone are marked: every other
    recorded input keeps its state, and one still pending is judged by a later run. The
    issue is published over whatever the cut run published, its raw page rebuilt from its
    recorded inputs as a republish does, and the reader is notified, again if the cut run
    already had: a duplicate is the price, a missing message is not. The `ok` row the
    caller records is what stops the next tick catching the hour up once more.
    """
    content = stored.content
    key = (content.date, content.period)
    summary["finished_saved_issue"] = True
    progress = deps.on_progress
    progress(f"Finishing the {content.date} {content.period} issue a cut run saved.")

    def stage(name: str):
        return timed(summary["stage_seconds"], name)

    accepted = {url: (ArticleState.ACCEPTED, None) for url in digest_urls(content)}
    with stage("persist"):
        updated_count = deps.store.update_states(accepted, digest_date=content.date)
    logger.info("Updated states for %d articles", updated_count)

    degraded = is_degraded_run(
        content.usage,
        chooses_no_llm=deps.cfg.app.llm_provider.chooses_no_llm,
        ai_paused=content.ai_paused is not None,
    )
    summary["degraded"] = degraded
    summary["received"] = content.articles_received
    summary["included"] = content.articles_included

    report = RunReport(status="ok")
    digest_url = ""
    publish_failed = False
    raw_page = False
    writer = deps.html_writer
    if writer is not None:
        filename = writer.digest_filename(*key)
        slug = Path(filename).stem
        if deps.publish_site is not None:
            published = False
            try:
                with stage("render"):
                    raw_page, extra = _raw_page_for(deps, key, stored)
                    page = writer.render(content, raw_page=raw_page, degraded=degraded)
                    pages = _with_archive(deps, {f"/{filename}": page, **extra}, lead=content)
                with stage("publish"):
                    published = deps.publish_site(pages, slug)
                report.html_path = Path(filename)  # published, not written
            except Exception as e:
                logger.error("Failed to publish the HTML digest: %s", e)
            if published:
                report.slug = slug
                digest_url = _published_url(deps, content, slug)
            else:
                publish_failed = True
        else:
            # Own try/except, as the run's: a broken raw page must not cost the digest page.
            if stored.raw_page and deps.digest_input_store is not None:
                try:
                    with stage("render"):
                        rows = _recorded_rows(deps, key)
                        if rows:
                            writer.write_raw(
                                *key, rows, content.output_language, started_at=content.started_at
                            )
                            raw_page = True
                except Exception as e:
                    logger.error("Failed to write raw HTML page: %s", e)
            try:
                with stage("render"):
                    report.html_path = writer.write(content, raw_page=raw_page, degraded=degraded)
                progress(f"HTML digest written to {report.html_path}")
            except Exception as e:
                logger.error("Failed to write HTML digest: %s", e)
            if report.html_path is not None and deps.cfg.app.html_output.base_url:
                digest_url = f"{deps.cfg.app.html_output.base_url}/{slug}"

    await _notify(
        deps,
        content,
        summary,
        digest_url=digest_url,
        publish_failed=publish_failed,
        raw_page=raw_page,
        degraded=degraded,
    )
    summary["status"] = "publish_failed" if publish_failed else "ok"
    summary["digest_url"] = digest_url
    return report


def _ack_newsletters(deps: "Deps") -> None:
    """Ack the newsletter mail this run's fetch processed, once nothing of it is left to store.

    A failed ack leaves the mail queued, and the next run reads it again: its articles are
    skipped there as duplicates, so the run goes on.
    """
    if deps.ack_newsletters is None:
        return
    try:
        deps.ack_newsletters()
    except Exception as e:  # noqa: BLE001 - an unacked issue is only read again
        logger.warning("Newsletter ack failed: %s", e)


def _early_pass(deps: "Deps", date: str, period: Period, summary: dict) -> "EarlyPass | None":
    """The early pass kept for this issue, or None. A failed read is none: the run judges all."""
    receipt: dict = {"stored": 0, "used": 0, "skipped_reason": None}
    summary["early_verdicts"] = receipt
    try:
        early = deps.early_verdicts.load(date, period)
    except Exception as e:
        logger.warning("Early verdicts unreadable, the filter judges every article: %s", e)
        receipt["skipped_reason"] = "read_failed"
        return None
    if early is None:
        receipt["skipped_reason"] = "none_stored"
        return None
    receipt["stored"] = len(early.verdicts)
    receipt["usage"] = early.usage.model_dump()
    if early.stale:
        receipt["skipped_reason"] = "stale"
    return early


@asynccontextmanager
async def reading_pages(
    deps: "Deps", articles: list[Article], summary: dict
) -> AsyncIterator["ArticlePages | None"]:
    """`deps.read_pages` over `articles` in the filter's order, for the length of the block.

    Yields None without `read_pages`, or when it fails to start: the run goes on with the
    text it holds. On leaving, the reading's time, its give-ups and its error go in `summary`.
    """
    pages = None
    try:
        async with AsyncExitStack() as reading:
            if deps.read_pages is not None:
                try:
                    pages = await reading.enter_async_context(
                        deps.read_pages(
                            filter_order(articles),
                            summarize_snippet_length=deps.cfg.app.digest.summarize_snippet_length,
                        )
                    )
                except Exception as e:
                    logger.error("Reading article pages failed, the run keeps feed text: %s", e)
                    summary["article_pages_error"] = str(e)
            yield pages
    finally:
        # After the reading has stopped, so what it left is settled and timed.
        if pages is not None:
            if pages.seconds is not None:
                summary["stage_seconds"]["lengthen"] = pages.seconds
            if pages.gave_up:
                summary["article_pages_gave_up"] = pages.gave_up
            if pages.error is not None:
                summary["article_pages_error"] = pages.error


async def _run_digest(
    deps: "Deps", options: RunOptions, summary: dict, background: list[asyncio.Task]
) -> RunReport:
    """Run the full pipeline: fetch → store → score → digest → output.

    Each task it starts beside itself goes in `background`, which the caller cancels.
    """
    cfg = deps.cfg
    store = deps.store
    progress = deps.on_progress

    def stage(name: str):
        return timed(summary["stage_seconds"], name)

    tz = cfg.app.general.timezone
    now = now_in_timezone(tz)
    window_start = now - timedelta(hours=cfg.app.general.digest_window_hours)

    # Before anything else writes: a catch-up whose issue a cut run saved finishes that run.
    # Made again, the issue would hold only what arrived since and replace the saved one,
    # losing its articles from every issue. A failed read raises, so this tick records an
    # error and the next one tries again, rather than risking that replacement. The
    # republish and the vote sync are left to the next run.
    finishing = options.catch_up and not options.dry_run and options.rerun_of is None
    if finishing and deps.digest_store is not None:
        date = options.date or now.strftime("%Y-%m-%d")
        stored = deps.digest_store.load(date, options.period)
        if stored is not None:
            return await _finish_saved_issue(deps, summary, stored)

    # A provider whose key is missing builds no client, and its digest is plain
    # excerpts. Say so on every run: a quietly worse digest is the failure least
    # likely to be noticed. Provider none is the same digest by choice.
    llm_cfg = cfg.app.llm_provider
    if deps.llm is None and llm_cfg.chooses_no_llm:
        progress("LLM provider none: this digest lists plain excerpts, by choice.")
    elif deps.llm is None and deps.ai_paused:
        # `build_deps` said so already, and the provider's key is not the matter.
        pass
    elif deps.llm is None:
        progress(
            f"WARNING: no LLM client for {llm_cfg.provider} — this digest is plain excerpts, "
            "unscored and unsummarised. Set its API key, or choose another provider "
            "on /settings."
        )

    # Before anything that can end the run early: the run after a failed publish
    # is often one with nothing new, and it still owes the site that issue.
    if not options.dry_run and options.rerun_of is None:
        try:
            with stage("republish"):
                _republish_missing(deps, summary, chooses_no_llm=llm_cfg.chooses_no_llm)
        except Exception as e:
            logger.error("Failed to check for unpublished issues: %s", e)

    # Pull promote-button clicks from the cloud Worker (non-blocking on failure)
    if deps.sync_promotions is not None and options.rerun_of is None:
        try:
            with stage("sync"):
                synced = await asyncio.to_thread(deps.sync_promotions)
            if synced.votes:
                progress(f"Synced {synced.votes} digest vote(s).")
            if synced.topic_votes_failed:
                summary["topic_votes_failed"] = synced.topic_votes_failed
        except Exception as e:
            logger.warning("Promotion sync failed: %s", e)

    rerun = options.rerun_of is not None
    failed_sources: list[str] = []
    fresh_scores: dict[str, float] = {}
    inputs: list[StoredArticle] = []
    if rerun:
        summary["rerun_of"] = options.rerun_of
        # Before any LLM call or write: a publishing rerun only ever replaces the newest issue.
        issues = deps.digest_store.issues() if deps.digest_store is not None else []
        key = (options.rerun_of, options.period)
        if not options.dry_run and not is_latest_issue(key, issues):
            summary["status"] = "not_latest"
            later = max(issues, key=lambda issue: (issue[0], PERIOD_ORDER.index(issue[1])))
            return RunReport(status="not_latest", later=later)
        pending_articles = _rerun_rows(deps, options, summary)
        if not pending_articles:
            summary["status"] = "no_inputs"
            return RunReport(status="no_inputs")
        inputs = pending_articles
        scorable = select_scorable(pending_articles, force=True)
        load_end = datetime.now(UTC)
    else:
        # Fetch
        with stage("fetch"):
            articles, failed_sources = await fetch_all_articles(
                fetch_sources=deps.fetch_sources,
                after=window_start,
                before=now,
                sources=cfg.sources,
            )

        summary["fetched"] = len(articles)
        summary["failed_sources"] = failed_sources

        if failed_sources:
            progress(f"WARNING: fetch failed for: {', '.join(failed_sources)}")

        # An empty fetch still leaves the window's stored rows to process: a local
        # install's hourly `cyris ingest` stores what a feed dropped before this hour.
        state_filter = None if options.force else ArticleState.PENDING
        stored_in_window = None
        if not articles:
            with stage("load"):
                stored_in_window = of_kept_sources(
                    store.load_by_time_range(
                        start=window_start, end=datetime.now(UTC), state_filter=state_filter
                    ),
                    articles,
                    cfg.sources,
                )
        if not articles and not stored_in_window:
            # Mail that yielded no article (a stopped source's, a system sender's) has nothing
            # left to store, so it is acked here, or it would pile up in the queue.
            _ack_newsletters(deps)
            logger.warning("No articles found in time window")
            progress("No articles found. Nothing to process.")
            summary["status"] = "no_articles"
            return RunReport(status="no_articles", failed_sources=failed_sources)

        # Save articles to store
        if articles and not options.dry_run:
            with stage("save"):
                save_result = store.save(articles)
            logger.info(
                "Saved %d new articles to store (%d skipped duplicates)",
                save_result.saved_count,
                save_result.skipped_count,
            )
        # Only now: an ack deletes, so a save that raised leaves the mail for the next run.
        _ack_newsletters(deps)

        # Articles saved in this run get a first_seen_at later than the `now`
        # captured at run start, and load_by_time_range's end bound is exclusive —
        # take a fresh end bound so this run's own articles are included.
        load_end = datetime.now(UTC)
        # Score unscored PENDING non-news articles
        with stage("load"):
            stored = store.load_by_time_range(
                start=window_start, end=load_end, state_filter=state_filter
            )
            pending_articles = newest_articles(
                of_kept_sources(stored, articles, cfg.sources),
                cfg.app.digest.max_articles_per_digest,
            )

        scorable = select_scorable(pending_articles, force=options.force)

    total_usage = UsageStats(model=cfg.app.llm_provider.model or NO_LLM_MODEL)

    # Kept in memory for the page whether or not anything stores them: a dry run, or
    # a deployment with no tag store, still shows each article's tags.
    scoring_tags: dict[str, list[str]] = {}
    save_tags = not options.dry_run and deps.tag_store is not None

    def persist_tags(url_to_tags) -> None:
        scoring_tags.update(url_to_tags)
        if not save_tags:
            return
        try:
            deps.tag_store.save(url_to_tags)
        except Exception as e:
            logger.warning("Failed to persist scoring tags: %s", e)

    persist_scores = None if options.dry_run else store.update_scores
    if rerun:
        persist_scores = _keeping_scores(fresh_scores, persist_scores)

    async def score(pending: list[StoredArticle]) -> dict[str, float]:
        """Score `scorable`, then each of `pending`'s scores by URL, this run's included."""
        if scorable and deps.llm is not None:
            progress(f"Scoring {len(scorable)} articles...")
            try:
                with stage("scoring"):
                    usage = await score_in_batches(
                        scorable,
                        deps.llm,
                        snippet_length=cfg.app.digest.scoring_snippet_length,
                        progress=progress,
                        persist=persist_scores,
                        persist_tags=persist_tags,
                    )
                total_usage.merge(usage)
            except Exception:
                logger.warning("Scoring failed; continuing without scores", exc_info=True)
                total_usage.fell_back_to_excerpts = True
        elif scorable:
            logger.info("No LLM configured; skipping scoring for %d articles", len(scorable))

        # Read back what scoring stored: a dry run stores none, so its issue has no new score.
        if rerun:
            scored = [
                a.model_copy(update={"score": fresh_scores[a.url]}) if a.url in fresh_scores else a
                for a in pending
            ]
        else:
            with stage("load"):
                scored = store.load_by_time_range(
                    start=window_start, end=load_end, state_filter=state_filter
                )
        return {a.url: a.score for a in scored if a.score is not None}

    # Vote similarity runs over every candidate, not just the scored ones: the
    # scorer skips news, and the class that drew the first downvote is news-tagged.
    similarity = None
    if cfg.app.vote_similarity.enabled and deps.embedder is not None:
        from cyris.service_layer.vote_similarity import judge_by_votes

        with stage("similarity"):
            similarity = await judge_by_votes(
                store,
                deps.embedder,
                pending_articles,
                max_seeds=cfg.app.vote_similarity.max_seeds,
                topics=deps.topic_store,
            )
        # `Embedder.usage` exists because `embed-compare` needs it; until this
        # line a digest run embedded ~600 texts and reported none of it.
        summary["embedding"] = deps.embedder.usage.as_dict()
        summary["suppressed"] = len(similarity.suppressed_urls)
        if similarity.ran:
            summary["vote_similarity_judged"] = len(similarity.verdicts)
            if deps.record_similarity is not None and not options.dry_run:
                # Its own guard: the record is data for later calibration, and
                # losing it must cost nothing this run selects or publishes.
                try:
                    deps.record_similarity(
                        summary["started_at"], options.period, list(similarity.verdicts.values())
                    )
                except Exception as e:
                    logger.error("Failed to record vote similarity: %s", e)
                    summary["vote_similarity_record_error"] = str(e)

        if similarity.mismatched_seeds or similarity.mismatched_candidates:
            summary["vote_similarity_length_mismatch"] = {
                "seeds": similarity.mismatched_seeds,
                "candidates": similarity.mismatched_candidates,
                "lengths": similarity.mismatched_lengths,
                "urls": similarity.mismatched_urls,
            }
        if similarity.topic_dedup_skipped:
            summary["vote_similarity_topic_dedup_skipped"] = similarity.topic_dedup_skipped
        if not similarity.ran:
            summary["vote_similarity_skipped"] = similarity.skipped_reason
            logger.info("Vote similarity skipped: %s", similarity.skipped_reason)
        if similarity.rejection is not None:
            await _warn_vote_similarity_rejected(
                deps, options, datetime.fromisoformat(summary["started_at"]), similarity.rejection
            )

    # Read after judging, and whether or not judging ran: a hold set by an earlier
    # run stands on its own clock, not on this run's embeddings.
    flagged = set(similarity.suppressed_urls) if similarity is not None else set()
    held: dict = {}
    holding: set[str] = set()
    if cfg.app.vote_similarity.enabled and deps.suppressions is not None:
        try:
            held = deps.suppressions.active(summary["started_at"])
            # `active` already leaves out a hold whose article a human has decided since.
            holding = {a.url for a in pending_articles if a.url in held}
            # Only what the clock alone removed: a held URL this run flagged again
            # is already counted in `suppressed`.
            summary["suppression_honoured"] = len(holding - flagged)
        except Exception as e:
            logger.error("Reading suppressions failed, this run judges alone: %s", e)
            summary["suppression_read_error"] = str(e)
    dropped = flagged | holding
    if dropped:
        pending_articles = [a for a in pending_articles if a.url not in dropped]
        progress(f"Vote similarity suppressed {len(dropped)} article(s).")
    if similarity is not None:
        new_holds = []
        for url in flagged - held.keys():
            verdict = similarity.verdicts[url]
            new_holds.append(
                Suppression(
                    candidate_url=url,
                    nearest_down_url=verdict.nearest_down_url,
                    down_cosine=verdict.down_similarity,
                    up_cosine=None if verdict.nearest_up_url is None else verdict.up_similarity,
                    outlier_score=verdict.outlier_score,
                    until=suppression_until(summary["started_at"]),
                )
            )
        if new_holds and deps.suppressions is not None and not options.dry_run:
            try:
                deps.suppressions.record(summary["started_at"], options.period, new_holds)
            except Exception as e:
                logger.error("Failed to record suppressions: %s", e)
                summary["suppression_record_error"] = str(e)

    # Beside the rest of the run up to the filter's answer, which is where the scores are
    # first read. Over the same articles as before the holds: a held article is scored too.
    scoring = asyncio.create_task(score(pending_articles))
    background.append(scoring)
    # One turn of the loop, so the scoring calls start ahead of the filter's, in the order a
    # run made them before the two overlapped.
    await asyncio.sleep(0)

    # Over what vote similarity left: a candidate close to a downvote is not in
    # this issue, so it is not listed as a hit either. No LLM call; its spend is
    # embedding only, and `summary["embedding"]` is the embedder's running total.
    tracked_sections = []
    if cfg.tracked_topics and pending_articles and deps.embedder is not None:
        from cyris.service_layer.tracking import track_topics

        try:
            with stage("tracking"):
                tracking = await track_topics(
                    deps.embedder,
                    deps.embedding_model,
                    cfg.tracked_topics,
                    pending_articles,
                    # The titles vote similarity already embedded this run, by URL.
                    known=similarity.candidate_vectors if similarity else {},
                )
        except Exception as e:
            logger.error("Topic tracking failed, digest continues without it: %s", e)
            summary["tracking_error"] = str(e)
        else:
            tracked_sections = tracking.sections
            summary["embedding"] = deps.embedder.usage.as_dict()
            summary["tracking"] = {"hits": tracking.hits, "skipped": tracking.skipped}
            if tracking.skipped:
                logger.warning("Tracked topics skipped: %s", tracking.skipped)

    order = VoteOrder(
        rank=cfg.app.digest.rank_by_preference,
        source=cfg.app.digest.preference_source,
        similarity=similarity,
        ask_clef=deps.ask_clef,
        topics=deps.topic_store,
        at=datetime.fromisoformat(summary["started_at"]),
        half_life_days=cfg.app.digest.vote_half_life_days,
        lifetime_days=cfg.app.digest.topic_lifetime_days,
        snippet_length=cfg.app.digest.scoring_snippet_length,
    )
    digest_articles = [a.to_article() for a in pending_articles]

    if not digest_articles:
        # Scoring still stores what it scored: the held articles stay pending, scored.
        with timed(summary["stage_waits"], "scoring"):
            await scoring
        progress("No pending articles to process.")
        summary["status"] = "no_pending"
        return RunReport(status="no_pending", failed_sources=failed_sources)

    # After scoring and the holds, so only what this issue summarizes is fetched and
    # the score stays on the feed's text; the longer text is never saved. `read_pages`, when
    # wired, reads the same pages beside the pipeline instead.
    if deps.read_pages is None and deps.lengthen_articles is not None:
        try:
            with stage("lengthen"):
                digest_articles = await deps.lengthen_articles(
                    digest_articles,
                    summarize_snippet_length=cfg.app.digest.summarize_snippet_length,
                )
        except Exception as e:
            logger.error("Reading article pages failed, the run keeps feed text: %s", e)
            summary["article_pages_error"] = str(e)

    recent_topics: list[TopicSummary] = []
    recent_expires: dict[str, datetime] = {}
    if deps.topic_store is not None:
        try:
            recent_topics, recent_expires = recent_topic_list(
                deps.topic_store,
                datetime.fromisoformat(summary["started_at"]),
                half_life_days=cfg.app.digest.vote_half_life_days,
                lifetime_days=cfg.app.digest.topic_lifetime_days,
            )
        except Exception as e:
            # A failed read costs this issue its continuing topics, not the issue.
            logger.warning("Topic store unreadable, every topic this run opens is new: %s", e)
            summary["recent_topics_error"] = str(e)

    # Process all articles through digest pipeline
    digest_pipeline = DigestPipeline(
        deps.llm,
        summarize_snippet_length=cfg.app.digest.summarize_snippet_length,
        filter_snippet_length=cfg.app.digest.filter_snippet_length,
        featured_threshold=cfg.app.routing.score_threshold,
        output_language=cfg.app.digest.output_language,
        style_prompt=cfg.app.digest.style_prompt,
        summarize_follow=cfg.app.digest.summarize_follow,
    )

    issue_date = options.date or now.strftime("%Y-%m-%d")
    early = None
    if deps.early_verdicts is not None and deps.llm is not None and not (rerun or options.force):
        early = _early_pass(deps, issue_date, options.period, summary)
    standing = early.standing(digest_articles) if early is not None else {}
    if early is not None:
        summary["early_verdicts"]["used"] = len(standing)

    # The issue shows nothing of an article already rejected, so nothing waits on its page.
    rejected = {url for url, verdict in standing.items() if verdict.item is None}
    to_read = [a for a in digest_articles if a.source_lane != Lane.SKIM or a.url not in rejected]

    # Leaving it stops the page reading: what it had not read keeps its feed text.
    async with reading_pages(deps, to_read, summary) as pages:
        result = await digest_pipeline.process(
            digest_articles,
            cfg.sources,
            period=options.period,
            timezone=tz,
            date=options.rerun_of or options.date,
            article_scores=scoring,
            article_tags=scoring_tags,
            preference=order,
            recent_topics=recent_topics,
            recent_expires=recent_expires,
            stage_seconds=summary["stage_seconds"],
            stage_waits=summary["stage_waits"],
            pages=pages,
            earlier_verdicts=standing,
        )
    content = result.content
    content.ai_paused = deps.ai_paused
    content.started_at = _issue_start(
        deps, options, datetime.fromisoformat(summary["started_at"]).astimezone(now.tzinfo)
    )
    summary["preference_rank_applied"] = result.preference_moves is not None
    if result.preference_moves is None:
        summary["preference_rank_skipped"] = order.receipt.skipped
    else:
        summary["preference_rank_moved_features"] = result.preference_moves["features"]
        summary["preference_rank_moved_units"] = result.preference_moves["news"]
    summary.update(order.receipt.as_summary())
    if result.sand_lines is not None:
        summary["sand_lines"] = result.sand_lines
    # A view, not a verdict: no hit changes its article's state or the issue's counts.
    content.tracked_topics = tracked_sections
    # Deliberately no empty-records guard: a re-run with no sand must clear the
    # window's rows, not leave a previous run's stories looking current.
    if not options.dry_run and deps.story_store is not None:
        try:
            with stage("persist"):
                deps.story_store.save(content.date, content.period, result.story_records)
        except Exception as e:
            logger.warning("Failed to persist story membership: %s", e)
    if not options.dry_run and deps.topic_store is not None:
        try:
            seen_at = datetime.fromisoformat(summary["started_at"])
            with stage("persist"):
                deps.topic_store.save_topics(content.date, content.period, result.topics, seen_at)
        except Exception as e:
            logger.warning("Failed to persist topics: %s", e)
            summary["topics_error"] = str(e)

    content.synthetic_url_count = sum(1 for a in digest_articles if a.url.startswith("newsletter:"))
    if content.synthetic_url_count:
        progress(
            f"{content.synthetic_url_count} newsletter article(s) fell back to a synthetic URL."
        )

    content.dead_link_count = count_dead_links(content)
    if content.dead_link_count:
        progress(f"This digest has {content.dead_link_count} dead link(s).")

    # Add scoring usage to content
    content.usage.merge(total_usage)
    # The run that deletes the early pass counts its spend; one cut in between has its catch-up
    # count it again. `UsageStats` prices one model, so another model's stays in the summary
    # alone; a batch that fell back there was asked again here, so it does not make this issue
    # degraded.
    if early is not None and not options.dry_run and early.usage.model == content.usage.model:
        content.usage.merge(early.usage.model_copy(update={"fell_back_to_excerpts": False}))
    summary["llm"] = content.usage.model_dump()
    # Only this path has usage to judge; the early returns leave the key absent.
    degraded = is_degraded_run(
        content.usage, chooses_no_llm=llm_cfg.chooses_no_llm, ai_paused=deps.ai_paused is not None
    )
    summary["degraded"] = degraded
    summary["received"] = content.articles_received
    summary["included"] = content.articles_included

    # Its own try/except, like every call below it: this one used to be the
    # single unguarded step between a finished digest and its publish, so a D1
    # hiccup here cost the period its digest rather than its usage row.
    if not options.dry_run:
        try:
            with stage("persist"):
                deps.log_usage(content)
        except Exception as e:
            logger.error("Failed to log usage: %s", e)

    report = RunReport(status="ok", failed_sources=failed_sources)
    digest_url = ""  # online URL: a successful publish, or a written page and a base_url
    publish_failed = False
    raw_page = False
    if options.dry_run:
        with stage("render"):
            report.rendered = (
                deps.html_writer.render(content, degraded=degraded) if deps.html_writer else ""
            )
    else:
        url_to_state: dict[str, tuple[ArticleState, str | None]] = {}
        for url in digest_urls(content):
            url_to_state[url] = (ArticleState.ACCEPTED, None)
        for url in result.rejected_urls:
            url_to_state[url] = (ArticleState.REJECTED, RejectReason.FILTERED)

        def store_issue(raw_page: bool) -> None:
            # Own try/except: a failed save costs the run neither its states nor its publish.
            try:
                with stage("persist"):
                    deps.digest_store.save(content, raw_page=raw_page)
            except Exception as e:
                logger.error("Failed to store the digest content: %s", e)
                summary["digest_store_error"] = str(e)

        # The issue is stored before any article state changes: a run killed between
        # the two leaves its articles pending, so the next run judges them again, or the
        # Worker's catch-up finishes the stored issue (`_finish_saved_issue`). A repeated
        # article is the price; the other order lost them, accepted with no issue.
        # After the last change to `content`, before any page is written or published:
        # the row must reproduce the page the reader gets, and a failed publish must not
        # cost the period its content. Its raw page is predicted from the rows in hand,
        # which the reload below returns again: every one this run judged, and any still
        # pending; a rerun lists all it was given.
        expected = (
            inputs
            if rerun
            else [
                a
                for a in pending_articles
                if a.url in url_to_state or a.state == ArticleState.PENDING
            ]
        )
        stored_raw_page = deps.html_writer is not None and bool(expected)
        if deps.digest_store is not None:
            store_issue(stored_raw_page)

        # The record a rerun rebuilds from: the URLs this run was given, after the
        # cap and the suppression. Its own guard, so losing it costs the run nothing.
        if deps.digest_input_store is not None and options.rerun_of is None:
            try:
                with stage("persist"):
                    deps.digest_input_store.save(
                        content.date, content.period, [a.url for a in pending_articles]
                    )
            except Exception as e:
                logger.error("Failed to store the digest inputs: %s", e)
                summary["digest_inputs_error"] = str(e)

        # Only once the issue is stored: a run cut before that leaves them for its catch-up.
        if early is not None and "digest_store_error" not in summary:
            try:
                with stage("persist"):
                    deps.early_verdicts.delete(issue_date, options.period)
            except Exception as e:
                logger.error("Failed to delete the early verdicts: %s", e)

        # Before the raw outputs, so they show this run's verdicts rather than a
        # store snapshot taken one step early.
        with stage("persist"):
            updated_count = store.update_states(url_to_state, digest_date=content.date)
        logger.info("Updated states for %d articles", updated_count)

        # The raw page: what this run judged, plus what is still pending. The 24h
        # window overlaps the previous run's, so rows judged there are left off —
        # they were on that run's raw page. Nothing in the window escapes every raw
        # page: a row stays pending (and listed) until some run judges it.
        # A run whose publish failed has judged rows but no live raw page; the next
        # run republishes both, the raw page from `digest_inputs` at live state.
        # None of this may raise: the Discord notification still has to go out.
        collected = []
        if rerun:
            # Re-read after update_states, as the normal path reloads its window, so the
            # raw page shows this run's verdicts rather than the rows read before scoring.
            try:
                with stage("load"):
                    fresh = {a.url: a for a in store.get_by_urls([a.url for a in inputs])}
                collected = [fresh[a.url] for a in inputs if a.url in fresh]
            except Exception as e:
                logger.error("Failed to reload the rerun's articles: %s", e)
                collected = inputs
        else:
            try:
                with stage("load"):
                    window = store.load_by_time_range(start=window_start, end=load_end)
                    collected = [
                        a
                        for a in of_kept_sources(window, articles, cfg.sources)
                        if a.url in url_to_state or a.state == ArticleState.PENDING
                    ]
            except Exception as e:
                logger.error("Failed to load the window's collected articles: %s", e)

        raw_page = deps.html_writer is not None and bool(collected)
        if raw_page and deps.publish_site is None:
            # Raw goes first so the archive index the digest write regenerates
            # already sees it and offers its All articles entry. Own try/except:
            # a broken raw page must not cost the digest its publish.
            try:
                with stage("render"):
                    raw = deps.html_writer.write_raw(
                        content.date,
                        content.period,
                        collected,
                        content.output_language,
                        started_at=content.started_at,
                    )
                progress(f"Raw page written to {raw}")
            except Exception as e:
                logger.error("Failed to write raw HTML page: %s", e)
                raw_page = False

        # A failed reload or raw page write makes the prediction wrong: store the
        # issue once more, so its row still reproduces the page the reader gets.
        if deps.digest_store is not None and raw_page != stored_raw_page:
            store_issue(raw_page)

        # HTML output (optional, non-blocking)
        if deps.html_writer is not None:
            filename = deps.html_writer.digest_filename(content.date, content.period)
            slug = Path(filename).stem
            published = False
            if deps.publish_site is not None:
                # No local archive: the pages are built in memory and the site's
                # file list comes from D1. Nothing here touches the filesystem.
                try:
                    with stage("render"):
                        pages = _render_site(
                            deps, content, collected, raw_page=raw_page, degraded=degraded
                        )
                    with stage("publish"):
                        published = (
                            _publish_verified(deps, pages, slug)
                            if rerun
                            else deps.publish_site(pages, slug)
                        )
                    report.html_path = Path(filename)  # published, not written
                except Exception as e:
                    logger.error("Failed to publish the HTML digest: %s", e)
            else:
                try:
                    with stage("render"):
                        report.html_path = deps.html_writer.write(
                            content, raw_page=raw_page, degraded=degraded
                        )
                    progress(f"HTML digest written to {report.html_path}")
                except Exception as e:
                    logger.error("Failed to write HTML digest: %s", e)

            if deps.publish_site is not None:
                if published:
                    report.slug = slug
                    digest_url = _published_url(deps, content, slug)
                else:
                    publish_failed = True
            elif report.html_path is not None and cfg.app.html_output.base_url:
                digest_url = f"{cfg.app.html_output.base_url}/{slug}"

    if not options.dry_run and not rerun:
        await _notify(
            deps,
            content,
            summary,
            digest_url=digest_url,
            publish_failed=publish_failed,
            raw_page=raw_page,
            degraded=degraded,
        )

    summary["status"] = "publish_failed" if publish_failed else "ok"
    if rerun and publish_failed:
        report.status = "publish_failed"
    summary["digest_url"] = digest_url

    return report
