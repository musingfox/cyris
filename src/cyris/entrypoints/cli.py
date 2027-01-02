"""CLI entry point for Cyris."""

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from cyris.config import ReasoningEffort
from cyris.domain.triage import RejectReason

app = typer.Typer(help="Cyris — AI-powered information digest agent", invoke_without_command=True)
logger = logging.getLogger("cyris")

# The longest the hourly tick waits before reading the clock again. asyncio's clock stops
# while a machine sleeps, so one wait for the next hour would fire as late as the lid was shut.
# grade A: asyncio's clock stops while a machine sleeps, so the tick rereads the wall clock this
# often.
TICK_WAKE_SECONDS = 30

# How long an hourly tick waits for a digest already running, and how often it tries the lock
# meanwhile. The cap stays under the hourly spacing, so a waiting tick ends before the next fires.
# grade A: a manual run still going at a digest hour must not cost that hour its issue; the cap
# bounds only the wait.
DIGEST_LOCK_WAIT_SECONDS = 30 * 60
DIGEST_LOCK_POLL_SECONDS = 5


# The commands the operator may not aim at a hosted tenant (ADR-0036). Each starts a digest run,
# a step of the hourly tick, a scheduler or a server, or writes model output with this machine's
# keys. The hosted Worker owns all of these for a tenant: its tick and run route start the
# tenant's runs under the tenant's own lock and keys, and its routes serve the tenant's pages.
# From here, a run would race the tick on the tenant's tables, since this machine's run lock is a
# local file, and would spend the operator's keys outside the tenant's budget.
OPERATOR_REFUSED_COMMANDS = (
    "run",
    "prefilter",
    "regenerate",
    "llm-compare",
    "articles score",
    "ingest",
    "promote-sync",
    "triage-ui",
)


def _check_tenant(value: str | None) -> str | None:
    """An operator's `--tenant` names one tenant id, or the option is refused before any request."""
    from cyris.config import TENANT_ID

    # An empty value is refused, not ignored: ignoring it would run on the operator's own store.
    if value is not None and not TENANT_ID.fullmatch(value):
        raise typer.BadParameter(f"a tenant id matches {TENANT_ID.pattern}, not {value!r}")
    return value


def _refuse_as_operator(command: str) -> None:
    """Stop `command` before it reads anything when the operator named a tenant."""
    from cyris.config import OPERATOR_TENANT_ENV_VAR

    tenant = os.environ.get(OPERATOR_TENANT_ENV_VAR, "")
    if not tenant:
        return
    _usage_error(
        f"cyris {command} is refused with --tenant {tenant}: the hosted Worker starts and "
        "schedules a tenant's runs and serves its pages. Run here, it would race the hosted "
        "tick on the tenant's tables and spend this machine's model keys outside the "
        f"tenant's budget. Start a run with POST /hosted/tenants/{tenant}/run "
        "(docs/hosted-tenants.md)."
    )


@app.callback()
def main(
    tenant: Annotated[
        str | None,
        typer.Option(
            "--tenant",
            help="As the hosted operator, run the command on this tenant's database, through "
            "the hosted Worker on CYRIS_STORE_HOSTED_OPERATOR_HOST with the Access service token "
            "CYRIS_ACCESS_CLIENT_ID and CYRIS_ACCESS_CLIENT_SECRET. Refused for "
            + ", ".join(OPERATOR_REFUSED_COMMANDS),
            callback=_check_tenant,
        ),
    ] = None,
) -> None:
    """Cyris — AI-powered information digest agent."""
    from cyris.adapters.hosted import tag_output, tenant_from_environment

    if tenant is not None:
        from cyris.config import OPERATOR_TENANT_ENV_VAR

        # Every command loads its config through the environment, so one name reaches them
        # all; StoreConfig checks the id and refuses it inside a tenant's run (ADR-0036).
        os.environ[OPERATOR_TENANT_ENV_VAR] = tenant
    # Before any command writes: every hosted tenant's runs share one Workers Logs stream, so
    # each line names its tenant. A malformed id tags nothing; the config load refuses it.
    # A `--json` command's stdout is data, not a log line, so only its stderr is tagged. The
    # operator's `--tenant` is not a run's tenant and tags nothing: its lines are on this machine.
    if (run_tenant := tenant_from_environment()) is not None:
        tag_output(run_tenant, stdout="--json" not in sys.argv[1:])


def _echo_d1_failure(error: Exception) -> None:
    """What to say when the SQL store itself is unusable, and what to check for it.

    On Cloudflare all three keys can land you here; a local install's SQLite file
    has none of them, and the error names the file to look at instead.
    """
    from cyris.adapters.store.local_d1 import LocalD1Error
    from cyris.adapters.store.tenant_gateway import OperatorQueryError, TenantDbError

    if isinstance(error, OperatorQueryError):
        typer.echo(f"✗ tenant database — {error}")
        typer.echo(
            "  The operator reaches a tenant through the hosted Worker on "
            "CYRIS_STORE_HOSTED_OPERATOR_HOST, signed in with the Access service token "
            "CYRIS_ACCESS_CLIENT_ID and CYRIS_ACCESS_CLIENT_SECRET, and only a tenant "
            "the registry holds (docs/hosted-tenants.md)."
        )
        return
    if isinstance(error, TenantDbError):
        typer.echo(f"✗ tenant database — {error}")
        typer.echo(
            "  A hosted tenant's run reaches its database only through the hosted Worker, "
            "which sets CYRIS_STORE_TENANT_ID when it starts the container."
        )
        return
    if isinstance(error, LocalD1Error):
        typer.echo(f"✗ sqlite — {error}")
        typer.echo(
            f"  Check [store] sqlite_path: {error.path} must be a SQLite file this user "
            "can read and write, or a path where one can be created."
        )
        return
    typer.echo(f"✗ d1 — {error}")
    typer.echo(
        "  Check [store] database_id, CLOUDFLARE_ACCOUNT_ID and "
        "CLOUDFLARE_API_TOKEN (needs D1 edit)."
    )


class _RedactCredentials(logging.Filter):
    """Mask a Discord webhook's posting token wherever a record carries it.

    Discord puts the token in the URL path, so unlike every other credential here
    it cannot be moved to a header — see `adapters/embedding.py`, which was the
    one that could. What is left is to catch it on the way out, and there are
    three ways it arrives: httpx's own `HTTP Request: POST <url>` line at INFO,
    an `HTTPStatusError` whose message embeds the URL, and the traceback
    `notify.send_discord` logs with `exc_info=True`. The last one never passes
    through the message, which is why `exc_text` is rewritten too.

    The container's stdout is Workers Logs for seven days.

    One path this does **not** cover, stated so it is not mistaken for covered:
    an exception that escapes a command is rendered by Typer's Rich traceback
    straight to stderr, never through logging. It prints source lines, not
    values — `pretty_exceptions_show_locals` is False by default (checked
    against typer 0.24.1) — so a runtime credential does not appear there
    today. Pinning that one keyword argument would not make the path safe
    either; what would is not letting the exception escape.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        from cyris.adapters.notify import redact_webhook_tokens

        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a logging bug must stay a logging bug
            # `%` arguments that do not match the format string. A filter runs in
            # `Handler.handle`, outside the try/except that wraps `emit`, so
            # raising here would abort a digest run over a wrong `%d` — where
            # before this class existed the same record only produced a note on
            # stderr. The record goes on to fail in `format` and reach
            # `Handler.handleError`, which prints `record.args` raw, so masking
            # the arguments is what keeps the swallow from becoming the leak.
            record.args = _redacted_args(record.args)
            return True

        if (masked := redact_webhook_tokens(message)) != message:
            record.msg, record.args = masked, ()
        if record.exc_info and record.exc_text is None:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_webhook_tokens(record.exc_text)
        return True


def _redacted_args(args: object) -> object:
    """Mask every string in a record's `%` arguments, tuple or mapping."""
    from cyris.adapters.notify import redact_webhook_tokens

    mask = lambda value: redact_webhook_tokens(value) if isinstance(value, str) else value  # noqa: E731
    if isinstance(args, dict):
        return {key: mask(value) for key, value in args.items()}
    if isinstance(args, tuple):
        return tuple(mask(value) for value in args)
    return mask(args)


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # On the root handler, not on one logger: the leak is not httpx's to fix, and
    # the next library to log a URL would reopen it.
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, _RedactCredentials) for f in handler.filters):
            handler.addFilter(_RedactCredentials())


def _alert_could_not_start(
    cfg, error: Exception, *, scheduled: bool, period: str | None = None
) -> None:
    """Say that a run stopped before `run_digest`: to the reader's channels, and to a hosted
    tenant's operator.

    The reader is told only on a scheduled run's digest hour: the cron tick is hourly, and a
    broken configuration fails every tick. Settings that cannot say whether this hour is one,
    or where to send, alert no reader. A hosted tenant's operator is told whenever its run
    stops here, scheduled, catch-up or manual, and even when no setting could be read: the
    hosted Worker starts a container only when a run is due, so this does not repeat every
    hour (ADR-0035). Never raises: the run's own exit code stands.
    """
    from cyris import bootstrap
    from cyris.i18n import ENGLISH
    from cyris.service_layer.alerts import RunAlert
    from cyris.service_layer.run_digest import failure_alert_text, send_alert
    from cyris.service_layer.schedule import due_period, schedule_counts
    from cyris.utils.timezone import now_in_timezone

    alert = None
    try:
        if scheduled and cfg is not None:
            tz = cfg.app.general.timezone
            now = now_in_timezone(tz)
            counts = schedule_counts(hosted=cfg.app.store.is_hosted)
            due = due_period(now, cfg.app.general.digest_schedule, counts)
            if due is not None:
                # With no interface language and no `digest` table, the alert is in English.
                alert = RunAlert(
                    kind="could_not_start",
                    period=due,
                    started_at=now,
                    timezone=tz,
                    language=cfg.app.interface_language or ENGLISH,
                    error=failure_alert_text(error),
                )
    except Exception as e:
        logger.error("Could not send the alert that the run did not start: %s", e)
    if alert is not None:
        try:
            # A hosted tenant's reader is not shown the error (bootstrap.build_alert_senders).
            asyncio.run(send_alert(cfg.app.notify, *bootstrap.build_alert_senders(cfg), alert))
        except Exception as e:
            logger.error("Could not send the alert that the run did not start: %s", e)
    _tell_operator_could_not_start(cfg, error, alert, period)


def _tell_operator_could_not_start(cfg, error: Exception, alert, period: str | None) -> None:
    """A hosted tenant's operator hears that its run stopped before `run_digest`, with the error.

    The reader's alert when there was one, else one built here: in the run's own time zone
    when the settings name a valid one, else UTC, since a store that could not be read names
    none. Never raises.
    """
    from datetime import UTC, datetime
    from functools import partial

    from cyris import bootstrap
    from cyris.adapters import hosted
    from cyris.i18n import ENGLISH
    from cyris.service_layer.alerts import RunAlert
    from cyris.service_layer.run_digest import failure_alert_text

    try:
        if cfg is not None:
            send = bootstrap.build_operator_alert(cfg)
        elif (tenant := hosted.tenant_from_environment()) is not None:
            send = partial(hosted.send_operator_alert, tenant)
        else:
            send = None
        if send is None:
            return
        if alert is None:
            alert = RunAlert(
                kind="could_not_start",
                period=period or "",
                started_at=datetime.now(UTC),
                timezone=_alert_timezone(cfg),
                language=ENGLISH,
                error=failure_alert_text(error),
            )
        # A hosted tenant's operator is told too, with the error (ADR-0035).
        asyncio.run(send(alert))
    except Exception as e:
        logger.error("Could not tell the operator that the run did not start: %s", e)


def _alert_timezone(cfg) -> str:
    """`general.timezone` when it can be read and names a zone, else UTC."""
    from zoneinfo import ZoneInfo

    try:
        tz = cfg.app.general.timezone
        ZoneInfo(tz)
        return tz
    except Exception:  # noqa: BLE001 - incomplete or unreadable settings name no zone
        return "UTC"


def _usage_error(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(2)


def _is_issue_date(text: str) -> bool:
    """A real calendar date written YYYY-MM-DD, the shape an issue's key takes."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _write_preview(path: Path, html: str) -> None:
    """The file a preview or a regeneration leaves, at the path the user named."""
    try:
        path.write_text(html, encoding="utf-8")
    except OSError as e:
        typer.echo(f"Could not write {path}: {e.strerror or e}", err=True)
        raise typer.Exit(1) from e


@app.command("run")
def run(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview without writing")] = False,
    output: Annotated[
        Path | None, typer.Option("--output", help="Dry run: write the preview page to PATH")
    ] = None,
    period: Annotated[
        str,
        typer.Option(
            help="Digest period: morning or evening, or third or fourth for a day's further issue"
        ),
    ] = "morning",
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    force: Annotated[
        bool,
        typer.Option(
            "--force", help="Re-process all articles in time window regardless of current state"
        ),
    ] = False,
    if_due: Annotated[
        bool,
        typer.Option(
            "--if-due",
            help="Run only if this hour is on the digest schedule, or a digest hour just missed "
            "has no ok run; picks --period from it",
        ),
    ] = False,
    date: Annotated[
        str | None,
        typer.Option(
            "--date",
            help="Issue date, YYYY-MM-DD; default today in the deployment's timezone",
        ),
    ] = None,
    catch_up: Annotated[
        bool,
        typer.Option(
            "--catch-up",
            help="The Worker's catch-up of a digest hour with no ok run: an issue of --date "
            "already saved is finished from what was saved, not made again",
        ),
    ] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Run the full pipeline: fetch, score, route, and digest."""
    _refuse_as_operator("run")
    if output is not None and not dry_run:
        _usage_error("--output is only available with --dry-run")
    if catch_up and (date is None or if_due or dry_run):
        # The Worker names the missed hour's issue; `--if-due` has its own catch-up.
        _usage_error("--catch-up needs --period and --date, without --if-due or --dry-run")
    if date is not None:
        # The tick dates its issue by the clock it fires on; naming another
        # date is a manual run's choice, such as the onboarding's first issue.
        if if_due:
            _usage_error("--date cannot be combined with --if-due")
        if not _is_issue_date(date):
            _usage_error(f"--date must be a real YYYY-MM-DD date, not {date!r}")
    _setup_logging(verbose)

    from cyris.adapters.store.d1 import D1Error
    from cyris.bootstrap import load_effective_config
    from cyris.service_layer.schedule import (
        PERIOD_ORDER,
        digest_hour_at,
        missed_hour,
        schedule_counts,
    )
    from cyris.utils.timezone import now_in_timezone

    if period not in PERIOD_ORDER:
        _usage_error(f"--period must be one of {', '.join(PERIOD_ORDER)}, not {period!r}")

    cfg = None
    try:
        cfg = load_effective_config(config_path, sources_path)
        cfg.validate_required_keys()
        cfg.require_complete_settings()
        cfg.require_sources()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        if not dry_run:
            _alert_could_not_start(cfg, e, scheduled=if_due, period=period)
        raise typer.Exit(1) from e
    except D1Error as e:
        # The store itself is unusable before any setting is read: say so on one line.
        _echo_d1_failure(e)
        # No reader channel can be read from a store that answered nothing; a hosted
        # tenant's operator is reached through the hosted Worker, not the store.
        if not dry_run:
            _tell_operator_could_not_start(cfg, e, None, period)
        raise typer.Exit(1) from e

    if cfg.awaiting_onboarding():
        # A new deployment has no source until onboarding picks some, and every
        # hourly tick would otherwise report the same failure. Ending here keeps
        # the exit status 0, builds no deps, calls no LLM and sends no alert.
        logger.info("%s", cfg.onboarding_wait())
        # The one caller that asked for a file gets nothing, as when not due.
        if output is not None:
            raise typer.Exit(1)
        return

    if if_due:
        # The schedule lives in D1 so changing it does not need a rebuild. The app
        # Worker's Cron Trigger asks the same question before waking the container
        # (workers/app/src/schedule.js), so a tick ends here only when the Worker
        # could not read the schedule, or on a local install, whose tick, from
        # `cyris triage-ui` or the compose crontab, is hourly and unconditional. Not
        # due is a normal outcome.
        now = now_in_timezone(cfg.app.general.timezone)
        counts = schedule_counts(hosted=cfg.app.store.is_hosted)
        due = digest_hour_at(now, cfg.app.general.digest_schedule, counts)
        # A local install's tick also catches up a digest hour it missed (below, once it holds
        # the lock, since a run that ends meanwhile may have made it). The app Worker does that
        # on Cloudflare, and a preview publishes nothing to catch up.
        may_catch_up = not (dry_run or cfg.app.store.is_cloudflare)
        if due is None and not (
            may_catch_up and missed_hour(now, cfg.app.general.digest_schedule, counts)
        ):
            message = f"Not a digest hour ({', '.join(cfg.app.general.digest_schedule)})."
            if output is not None:
                typer.echo(message, err=True)
                raise typer.Exit(1)
            typer.echo(message)
            return
        if due is not None:
            # A tick that waits for the lock makes the issue of the hour it started in,
            # even when it gets the lock after that hour, or that date, has ended.
            period, date = due.period, due.date

    if dry_run or cfg.app.store.is_cloudflare:
        if if_due and not dry_run:
            period = _issue_period(cfg, due)
        _run_pipeline(cfg, period, dry_run, force, date, output, if_due, catch_up)
        return

    # A local install's server and its scheduler each start runs on one file, with no
    # Worker to ask first. A preview publishes nothing, and D1's schedule is the Worker's.
    try:
        lock = _take_run_lock(cfg.app.store.sqlite_path, wait=if_due)
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e
    if lock is None:
        if if_due:
            # A catch-up tick has no period yet: it is named once the lock is held.
            what = f"this {period} tick" if due is not None else "this tick"
            typer.echo(
                f"Waited {DIGEST_LOCK_WAIT_SECONDS / 60:g} minutes for another digest to finish; "
                f"{what} gives up."
            )
        else:
            typer.echo(
                f"A digest is already running on this store; this {period} run does nothing."
            )
        return
    try:
        if if_due and due is None:
            missed = _caught_up_issue(cfg, now, counts)
            if missed is None:
                typer.echo(
                    f"Not a digest hour ({', '.join(cfg.app.general.digest_schedule)}); "
                    "the last one has its issue."
                )
                return
            period, date = missed.period, missed.date
            typer.echo(f"Catching up the {date} {period} issue: no run of it finished ok.")
        elif if_due:
            period = _issue_period(cfg, due)
        if if_due and _issue_stored(cfg, date, period):
            typer.echo(
                f"The {date} {period} issue already exists; this tick does nothing. "
                f"`cyris run --period {period}` makes it again."
            )
            return
        _run_pipeline(cfg, period, dry_run, force, date, output, if_due, catch_up)
    finally:
        os.close(lock)


def _take_run_lock(store_path: Path, wait: bool) -> int | None:
    """The digest-run lock, or None when it stayed held: at once, or past the wait if `wait`."""
    from cyris.adapters.store.local_d1 import take_digest_run_lock

    # The wall clock, as the tick loop reads it: a machine asleep mid-wait still ends it on waking.
    give_up = time.time() + DIGEST_LOCK_WAIT_SECONDS
    while (lock := take_digest_run_lock(store_path)) is None and wait:
        left = give_up - time.time()
        if left <= 0:
            return None
        time.sleep(min(DIGEST_LOCK_POLL_SECONDS, left))
    return lock


def _issue_period(cfg, hour) -> str:
    """The period this digest hour's issue takes; see `issue_period`. Ends the tick when the date
    holds every issue it may."""
    from cyris.adapters.store.d1 import D1Error
    from cyris.adapters.store.digests import D1DigestStore
    from cyris.bootstrap import build_d1_client
    from cyris.service_layer.schedule import issue_period

    try:
        period = issue_period(hour, D1DigestStore(build_d1_client(cfg)).starts_on(hour.date))
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e
    if period is None:
        typer.echo(f"{hour.date} already holds every issue a day may; this tick does nothing.")
        raise typer.Exit(0)
    return period


def _caught_up_issue(cfg, now, counts):
    """The issue this tick makes in place of a missed hour's, or None; see `catch_up`.

    A store that cannot answer is None, as the app Worker's catch-up: it loses nothing the lost
    run had not already lost.
    """
    from cyris.adapters.store.d1 import D1Error
    from cyris.adapters.store.digests import D1DigestStore
    from cyris.adapters.store.runs import D1RunLog
    from cyris.bootstrap import build_d1_client
    from cyris.service_layer.schedule import catch_up

    client = build_d1_client(cfg)
    try:
        return catch_up(
            now,
            cfg.app.general.digest_schedule,
            counts,
            D1DigestStore(client).starts_on,
            D1RunLog(client, "").since,
        )
    except D1Error as e:
        logger.warning("digests or digest_runs read failed: %s", e)
        return None


def _issue_stored(cfg, date: str, period: str) -> bool:
    from cyris.adapters.store.d1 import D1Error
    from cyris.adapters.store.digests import D1DigestStore
    from cyris.bootstrap import build_d1_client

    try:
        return (date, period) in D1DigestStore(build_d1_client(cfg)).issues()
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e


def _run_pipeline(
    cfg,
    period: str,
    dry_run: bool,
    force: bool,
    date: str | None,
    output: Path | None,
    if_due: bool,
    catch_up: bool = False,
) -> None:
    from cyris.bootstrap import build_deps
    from cyris.service_layer.run_digest import RunOptions, RunReport, run_digest

    if output is not None:
        typer.echo(f"Store backend: {cfg.app.store.backend}")
    try:
        deps = build_deps(cfg, on_progress=typer.echo, dry_run=dry_run, fetch_pages=True)
    except Exception as e:
        if not dry_run:
            _alert_could_not_start(cfg, e, scheduled=if_due, period=period)
        raise
    options = RunOptions(period=period, dry_run=dry_run, force=force, date=date, catch_up=catch_up)

    # The Container stops a run with SIGTERM, whose default kills the process
    # without unwinding — `run_digest`'s `finally`, which records the run, would
    # never run. Cancelling the task unwinds it instead, and only at an await:
    # an exception raised from a signal handler could tear a sync D1 write,
    # the record in that `finally` included. 143 is 128 + SIGTERM, the status
    # a shell reports for the signal.
    async def _run() -> RunReport:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            return await run_digest(deps, options)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)

    try:
        report = asyncio.run(_run())
    except asyncio.CancelledError:
        raise typer.Exit(128 + signal.SIGTERM) from None
    if output is not None:
        if report.status != "ok" or not report.rendered:
            typer.echo(f"Nothing to preview: {report.status}", err=True)
            raise typer.Exit(1)
        _write_preview(output, report.rendered)
        typer.echo(f"Wrote {output}")
        return
    if report.rendered:
        typer.echo(report.rendered)


@app.command("regenerate")
def regenerate(
    date: Annotated[str, typer.Argument(help="Issue date, YYYY-MM-DD")],
    period: Annotated[str, typer.Argument(help="morning, evening, third or fourth")],
    mode: Annotated[
        str, typer.Option("--mode", help="rerender: the stored page; rerun: the recorded inputs")
    ],
    output: Annotated[Path | None, typer.Option("--output", help="Write the page to PATH")] = None,
    publish: Annotated[
        bool, typer.Option("--publish", help="Rerun and publish over the live page")
    ] = False,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Regenerate a stored digest: re-render its page, or rerun it over its recorded inputs."""
    _refuse_as_operator("regenerate")
    from cyris.service_layer.schedule import PERIOD_ORDER

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        _usage_error("DATE must be YYYY-MM-DD")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        _usage_error("DATE must be YYYY-MM-DD")
    if period not in PERIOD_ORDER:
        _usage_error(f"PERIOD must be one of: {', '.join(PERIOD_ORDER)}")
    if mode not in ("rerender", "rerun"):
        _usage_error("MODE must be rerender or rerun")
    if (output is None) == (not publish):
        _usage_error("Give exactly one of --output PATH and --publish")
    if publish and mode == "rerender":
        _usage_error("--publish is only available with --mode rerun")

    _setup_logging(verbose)

    from cyris.bootstrap import build_deps, load_effective_config
    from cyris.service_layer.run_digest import RunOptions, rerender_digest, run_digest

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e
    if not cfg.app.html_output.enabled:
        typer.echo("HTML output is disabled; regenerate needs [html_output] enabled", err=True)
        raise typer.Exit(1)

    rerun = mode == "rerun"
    deps = build_deps(
        cfg, on_progress=typer.echo if rerun else None, dry_run=True, fetch_pages=rerun
    )
    if publish and deps.publish_site is None:
        typer.echo("Cannot publish: publishing is not configured", err=True)
        raise typer.Exit(1)

    if not rerun:
        report = rerender_digest(deps, date, period)
        if report.status == "not_found":
            typer.echo(f"No stored digest for {date} {period}", err=True)
            raise typer.Exit(1)
        _write_preview(output, report.rendered)
        typer.echo(f"Wrote {output}")
        return

    report = asyncio.run(
        run_digest(deps, RunOptions(period=period, dry_run=not publish, rerun_of=date))
    )
    if report.status == "no_inputs":
        typer.echo(f"No recorded inputs for {date} {period}", err=True)
        raise typer.Exit(1)
    if report.status == "not_latest":
        typer.echo(
            f"A later issue exists ({report.later[0]} {report.later[1]}); publishing is refused",
            err=True,
        )
        raise typer.Exit(1)
    if report.status == "publish_failed":
        typer.echo("Publish did not land: the live page differs from the render", err=True)
        raise typer.Exit(1)
    if report.status != "ok" or (not publish and not report.rendered):
        typer.echo(f"Nothing to regenerate: {report.status}", err=True)
        raise typer.Exit(1)
    if publish:
        typer.echo(f"Published {report.slug}")
        return
    _write_preview(output, report.rendered)
    typer.echo(f"Wrote {output}")


@app.command("promote-sync")
def promote_sync(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Sync promote-button clicks from the cloud Worker into the article store (no fetch/LLM)."""
    _refuse_as_operator("promote-sync")
    _setup_logging(verbose)

    from cyris.bootstrap import build_promotion_sync, load_effective_config

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    # Not through build_deps: this command starts on an empty D1, where the
    # runtime-settings tables build_deps reads do not exist yet.
    sync = build_promotion_sync(cfg)
    if sync is None:
        # The vote Worker is optional, and this command is the last one in the
        # container's `run` role — so its failure fails the tick. Not having
        # deployed one is a deployment shape, the way an hour that is not a
        # digest hour is a normal outcome of `run --if-due`, not a failure.
        typer.echo("Promotion sync not configured (set promote.worker_url + token).")
        return

    synced = sync()
    typer.echo(f"Synced {synced.votes} digest vote(s).")
    if synced.topic_votes_failed:
        typer.echo(f"Their topic votes were not written: {synced.topic_votes_failed}")


@app.command("prefilter")
def prefilter_command(
    period: Annotated[str, typer.Option(help="The coming issue's period")],
    date: Annotated[str, typer.Option("--date", help="The coming issue's date, YYYY-MM-DD")],
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Judge what has arrived for the coming issue early, so its run asks only about the rest."""
    _refuse_as_operator("prefilter")
    from cyris.service_layer.schedule import PERIOD_ORDER

    if period not in PERIOD_ORDER:
        _usage_error(f"--period must be one of {', '.join(PERIOD_ORDER)}, not {period!r}")
    if not _is_issue_date(date):
        _usage_error(f"--date must be a real YYYY-MM-DD date, not {date!r}")
    _setup_logging(verbose)

    from cyris.adapters.store.d1 import D1Error
    from cyris.bootstrap import build_deps, build_rss_source, load_effective_config
    from cyris.service_layer.prefilter import PrefilterReport, prefilter

    try:
        cfg = load_effective_config(config_path, sources_path)
        cfg.validate_required_keys()
        cfg.require_complete_settings()
        cfg.require_sources()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e

    if cfg.awaiting_onboarding():
        logger.info("%s", cfg.onboarding_wait())
        return

    # The feeds alone: reading the newsletter queue makes a source of an unknown sender, which is
    # the run's to do.
    deps = replace(
        build_deps(cfg, on_progress=typer.echo, dry_run=True, fetch_pages=True),
        fetch_sources=[build_rss_source(cfg)],
    )

    # As `run` does: a SIGTERM unwinds the pass, which keeps what it has.
    async def _prefilter() -> PrefilterReport:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            return await prefilter(deps, period, date)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)

    try:
        report = asyncio.run(_prefilter())
    except asyncio.CancelledError:
        raise typer.Exit(128 + signal.SIGTERM) from None
    typer.echo(
        f"Prefilter {report.status}: {report.verdicts} verdict(s) on {report.articles} article(s)."
    )


@app.command("ingest")
def ingest_command(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Poll the feeds and store new articles for the next digest (no LLM, no output)."""
    _refuse_as_operator("ingest")
    _setup_logging(verbose)

    from cyris.adapters.fetch.rss_worker_source import CloudflareRssSource, TenantRssSource
    from cyris.bootstrap import (
        build_d1_client,
        build_feed_health_writer,
        build_rss_source,
        build_store,
        load_effective_config,
    )
    from cyris.service_layer.ingest import ingest

    try:
        cfg = load_effective_config(config_path, sources_path)
        # Not `validate_required_keys`: it also wants the LLM's key, and a poll calls
        # no LLM, so a missing key must not stop the buffer while it is restored.
        if missing := cfg.missing_store_keys():
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
        cfg.require_complete_settings()
        cfg.require_sources()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    if cfg.awaiting_onboarding():
        logger.info("%s", cfg.onboarding_wait())
        return

    # A local install's poll records each feed's health in its file; on D1 the rss Worker does.
    d1 = None if cfg.app.store.is_cloudflare else build_d1_client(cfg)
    record_health = build_feed_health_writer(cfg, d1).record if d1 else None
    source = build_rss_source(cfg, record_health=record_health)
    if isinstance(source, CloudflareRssSource | TenantRssSource):
        typer.echo("The RSS buffer Worker already polls hourly; nothing to ingest.")
        return

    report = asyncio.run(ingest(cfg, build_store(cfg, d1), [source]))
    typer.echo(f"Stored {report.saved} new article(s), {report.skipped} already stored.")
    if report.status != "ok":
        typer.echo(f"Fetch failed for: {', '.join(report.failed_sources)}", err=True)
        raise typer.Exit(1)


@app.command("vote-sim")
def vote_sim(
    hours: Annotated[int, typer.Option("--hours", help="Window to judge")] = 24,
    show: Annotated[int, typer.Option("--show", help="Rows to print per side")] = 15,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Preview what vote similarity would suppress, without running the pipeline.

    Read-only: judges the articles already in the store for the window and prints
    the diff, so the effect can be compared before `\\[vote_similarity] enabled`
    is turned on.
    """
    _setup_logging(verbose)

    from datetime import UTC, datetime, timedelta

    from cyris.bootstrap import build_deps, load_effective_config
    from cyris.domain.similarity import OUTLIER_MARGIN
    from cyris.service_layer.vote_similarity import judge_by_votes

    try:
        cfg = load_effective_config(config_path, sources_path)
        cfg.require_complete_settings()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    from cyris.bootstrap import build_embedder

    deps = build_deps(cfg)
    embedder = deps.embedder
    if embedder is None:
        # The preview has to work while the feature is still switched off — that
        # is the whole point of previewing it.
        cfg.app.vote_similarity.enabled = True
        embedder = build_embedder(cfg)
    now = datetime.now(UTC)
    candidates = deps.store.load_by_time_range(start=now - timedelta(hours=hours), end=now)

    report = asyncio.run(
        judge_by_votes(
            deps.store,
            embedder,
            candidates,
            max_seeds=cfg.app.vote_similarity.max_seeds,
            topics=deps.topic_store,
        )
    )
    if not report.ran:
        typer.echo(f"Nothing to compare: {report.skipped_reason}")
        raise typer.Exit(1)

    by_url = {a.url: a for a in candidates}
    typer.echo(
        f"\n{len(candidates)} candidate(s) over {hours}h, judged against "
        f"{report.upvote_seeds} up / {report.downvote_seeds} down seed(s), "
        f"outlier margin {OUTLIER_MARGIN:g}\n"
    )
    typer.echo(f"WOULD SUPPRESS ({len(report.suppressed_urls)}):")
    for url in report.suppressed_urls[:show]:
        v = report.verdicts[url]
        a = by_url[url]
        typer.echo(f"  {v.down_similarity:.3f}  [{a.source_name[:18]:18}] {a.title[:52]}")
    if len(report.suppressed_urls) > show:
        typer.echo(f"  ... and {len(report.suppressed_urls) - show} more")

    ranked = sorted(report.verdicts.values(), key=lambda v: v.up_similarity, reverse=True)
    typer.echo(f"\nCLOSEST TO UPVOTES (top {show}):")
    for v in ranked[:show]:
        a = by_url[v.url]
        typer.echo(f"  {v.up_similarity:.3f}  [{a.source_name[:18]:18}] {a.title[:52]}")


@app.command("topic-sim")
def topic_sim(
    description: Annotated[
        str, typer.Argument(help="The topic's description, as it would be saved")
    ],
    hours: Annotated[int, typer.Option(help="Hours of stored articles to rank")] = 168,
    threshold: Annotated[
        float | None, typer.Option(help="Mark this cutoff in the list and count the hits above it")
    ] = None,
    show: Annotated[int, typer.Option(help="How many ranked titles to print")] = 60,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Rank stored titles by cosine to a topic's description, to read its threshold off.

    Read-only, and no LLM call: it embeds the description and each title in the
    window once, with the embedder the next run uses, and prints them nearest
    first. A topic saved with the threshold you pick lists what sits above it.
    """
    _setup_logging(verbose)

    from datetime import UTC, datetime, timedelta

    from cyris.bootstrap import build_store, embedding_model, load_effective_config, make_embedder
    from cyris.service_layer.tracking import rank_titles

    try:
        cfg = load_effective_config(config_path, sources_path)
        cfg.require_complete_settings()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    vote = cfg.app.vote_similarity
    model = embedding_model(vote.provider, vote.model)
    now = datetime.now(UTC)
    candidates = build_store(cfg).load_by_time_range(start=now - timedelta(hours=hours), end=now)
    if not candidates:
        typer.echo(f"No stored article in the last {hours}h: nothing to rank.")
        raise typer.Exit(1)

    ranked = asyncio.run(
        rank_titles(make_embedder(vote.provider, vote.model), description, candidates)
    )
    typer.echo(f"\n{len(ranked)} title(s) over {hours}h, by cosine to the description ({model})\n")
    cut_shown = threshold is None
    for article, score in ranked[:show]:
        if not cut_shown and score < threshold:
            typer.echo(f"  ---- {threshold:.2f} ----")
            cut_shown = True
        typer.echo(f"  {score:.3f}  [{article.source_name[:18]:18}] {article.title[:60]}")
    if len(ranked) > show:
        typer.echo(f"  ... and {len(ranked) - show} more")
    if threshold is not None:
        hit_count = sum(1 for _, score in ranked if score >= threshold)
        typer.echo(f"\nAt {threshold:.2f}: {hit_count} hit(s). Save the topic with model {model}.")


@app.command("embed-compare")
def embed_compare(
    hours: Annotated[int, typer.Option("--hours", help="Window to judge")] = 24,
    as_json: Annotated[
        bool,
        typer.Option(
            "--json", help="Emit the run as one JSON line on stdout; the report goes to stderr"
        ),
    ] = False,
    show: Annotated[int, typer.Option("--show", help="Disagreements to print")] = 15,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Judge the same window with both embedding providers and report where they differ.

    The 2026-08-10 evaluation found zero disagreement across the whole store, but on a
    single wide-margin downvote class. This keeps the comparison running on real traffic
    and records what a one-off measurement cannot: cost and latency per provider.

    The per-arm disagreement key is `{arm}_only`, so a series started before
    2026-09-05 carries `workers_only` where this writes `workers_ai_only`: the
    name follows the arm now rather than being hardcoded. Nothing reads the old
    key — it was written by `--log`, removed in the same change — but a hand-kept
    file from before that date holds both spellings.

    Read-only, and it writes nothing: `--json >> parity.jsonl` is how a series is kept,
    which leaves where that file lives to whoever is keeping it.
    """
    _setup_logging(verbose)

    from datetime import UTC, datetime, timedelta

    from cyris.bootstrap import build_deps, load_effective_config
    from cyris.diagnostics.compare import (
        NothingToCompareError,
        build_embedding_arms,
        compare_embedders,
        margin,
    )

    try:
        # also loads .env into the environment
        cfg = load_effective_config(config_path, sources_path)
        cfg.require_complete_settings()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    deps = build_deps(cfg)
    now = datetime.now(UTC)
    candidates = deps.store.load_by_time_range(start=now - timedelta(hours=hours), end=now)
    try:
        arms = build_embedding_arms(
            account_id=os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
            workers_api_token=os.environ.get("CLOUDFLARE_EMBEDDING_API_TOKEN", ""),
        )
        comparison = asyncio.run(
            compare_embedders(
                deps.store,
                arms,
                candidates,
                hours=hours,
                max_seeds=cfg.app.vote_similarity.max_seeds,
                checked_at=now,
            )
        )
    except NothingToCompareError as e:
        # stderr, always: with --json a redirected stdout is an append-only series,
        # and `>>` does not care that the run failed.
        typer.echo(f"Nothing to compare: {e}", err=True)
        raise typer.Exit(1) from e

    by_url = {a.url: a for a in candidates}
    first = comparison.arms[0].report
    # With --json stdout carries the row and nothing else, so the reader's report
    # goes to stderr and `>> parity.jsonl` stays a clean append.
    report = partial(typer.echo, err=as_json)
    report(
        f"\n{len(candidates)} candidate(s) over {hours}h, "
        f"{first.upvote_seeds} up / {first.downvote_seeds} down seed(s)\n"
    )
    for arm in comparison.arms:
        u = arm.usage.as_dict()
        m = margin(arm.report)
        cost = f", {u['input_tokens']} tokens, {u['neurons']} neurons" if u["neurons"] else ""
        report(
            f"  {arm.name:<11}  "
            f"suppresses {len(arm.report.suppressed_urls):>3}   "
            f"margin {m['kept_max']} -> {m['suppressed_min']}   "
            f"({u['embedded']} embedded in {u['requests']} req, "
            f"{arm.wall_seconds:.1f}s wall / {u['api_seconds']}s api{cost})"
        )
    only = comparison.only
    report(
        f"\n  agree on {len(comparison.agreed)}, "
        f"disagree on {sum(len(urls) for urls in only.values())}"
    )
    # Arm names come from the provider, so the label width is not a constant:
    # `workers_ai_only` is 15 and overflowed the 13 this used to pad to.
    width = max((len(label) for label in only), default=0)
    for label, urls in only.items():
        for url in urls[:show]:
            a = by_url[url]
            report(f"    {label:<{width}} [{a.source_name[:18]:18}] {a.title[:48]}")

    if as_json:
        typer.echo(json.dumps(comparison.log_row(), ensure_ascii=False))


def _build_arm(spec: str, reasoning_effort: ReasoningEffort):
    """Turn "provider:model" into a labelled LLM client, or explain why it cannot.

    Goes through the same `build_llm` the pipeline uses, so an arm picks up its
    key and account id from the environment exactly as a configured provider
    would, and a provider added later costs this command nothing. An empty model
    means that provider's default. The arm runs at the configured reasoning effort,
    so the comparison differs only by model.
    """
    from pydantic import ValidationError

    from cyris.bootstrap import build_llm
    from cyris.config import LLMProviderConfig

    provider, _, model = spec.partition(":")
    try:
        arm_cfg = LLMProviderConfig(
            provider=provider.strip(), model=model.strip(), reasoning_effort=reasoning_effort
        )
    except ValidationError as e:
        raise typer.BadParameter(f"--arm {spec!r}: unknown provider {provider.strip()!r}") from e
    if arm_cfg.provider == "none":
        raise typer.BadParameter(f"--arm {spec!r}: none is not a model to compare")

    llm = build_llm(arm_cfg)
    if llm is None:
        missing = (
            "CLOUDFLARE_ACCOUNT_ID"
            if arm_cfg.provider in ("workers_ai", "ai_gateway") and arm_cfg.api_key
            else arm_cfg.api_key_env_var
        )
        raise typer.BadParameter(f"--arm {spec!r}: {missing} is empty")
    return f"{arm_cfg.provider}:{llm.model}", llm


@app.command("llm-compare")
def llm_compare(
    arm: Annotated[
        list[str] | None,
        typer.Option("--arm", help="provider:model to compare against; repeat for a three-way"),
    ] = None,
    hours: Annotated[int, typer.Option("--hours", help="Window to digest")] = 24,
    period: Annotated[str, typer.Option("--period", help="The issue's period")] = "morning",
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Digest one window with several LLM providers, side by side.

    Cost and token counts are the easy half; the question this exists to answer is
    whether the summaries read as well, and only the rendered digests can answer
    that. Every arm reuses the scores already in the store, so the model is the
    only difference between them.

    Arm one is always the provider in cyris.toml. Each --arm adds another, as
    `provider:model` (an omitted model means that provider's default):

        cyris llm-compare --arm anthropic:claude-haiku-5-5
        cyris llm-compare --arm anthropic:claude-haiku-5-5 --arm openai:gpt-6-luna

    Read-only: no state updates, no usage_log row, no publish, no Discord, and no
    file of its own. Every arm's digest goes to stdout under its own heading and
    the numbers to stderr, so `cyris llm-compare --arm ... > compare.md` is the
    artifact you read. The configured provider is left alone — switching is a
    `cyris.toml` edit you make after reading it.
    """
    _refuse_as_operator("llm-compare")
    _setup_logging(verbose)

    from datetime import UTC, datetime, timedelta

    from cyris.bootstrap import build_deps, load_effective_config
    from cyris.diagnostics.compare import compare_llms

    if not arm:
        logger.error("Nothing to compare against. Pass at least one --arm provider:model.")
        raise typer.Exit(1)

    try:
        # also loads .env into the environment
        cfg = load_effective_config(config_path, sources_path)
        cfg.require_complete_settings()
        cfg.require_sources()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    deps = build_deps(cfg)
    if deps.llm is None:
        logger.error("No LLM provider configured, so there is nothing to compare against.")
        raise typer.Exit(1)
    if deps.html_writer is None:
        # The comparison's output *is* the rendered digests, so there is nothing
        # to fall back to. `[html_output] enabled = false` is a real configuration
        # — the D1 path publishes from memory — so this is a message, not a crash.
        logger.error("Set [html_output] enabled = true: this command prints rendered digests.")
        raise typer.Exit(1)

    # Built before any LLM call, so a typo in the fourth arm fails now rather than
    # after three digests have been paid for.
    arms = [(f"{cfg.app.llm_provider.provider}:{deps.llm.model}", deps.llm)]
    arms.extend(_build_arm(spec, cfg.app.llm_provider.reasoning_effort) for spec in arm)

    now = datetime.now(UTC)
    stored = deps.store.load_by_time_range(start=now - timedelta(hours=hours), end=now)
    if not stored:
        typer.echo(f"No articles in the last {hours}h. Run `cyris run` first.", err=True)
        raise typer.Exit(1)

    articles = [a.to_article() for a in stored]
    scores = {a.url: a.score for a in stored if a.score is not None}

    typer.echo(
        f"\n{len(articles)} article(s) over {hours}h, {len(scores)} already scored\n", err=True
    )

    rows = compare_llms(arms, articles, scores, cfg, period=period, render=deps.html_writer.render)

    width = max((len(row.label) for row in rows), default=0)
    for row in rows:
        u = row.content.usage
        cost = f", {row.neurons:.1f} neurons" if row.neurons is not None else ""
        typer.echo(
            f"  {row.label:<{width}} {row.content.articles_included:>3} included   "
            f"{len(row.content.news_clusters)} cluster(s), "
            f"{len(row.content.thematic_summaries)} theme(s), "
            f"{len(row.content.filtered_headlines)} headline(s)   "
            f"({u.input_tokens:,} in / {u.output_tokens:,} out over {u.api_calls} calls, "
            f"{row.wall_seconds:.1f}s{cost})",
            err=True,
        )

    for row in rows:
        typer.echo(f"\n\n# {row.label} — {row.content.date} {period}\n")
        typer.echo(row.rendered)

    if len(rows) > 1:
        typer.echo(
            "\nRead the digests on stdout. The numbers say what it costs; only the prose "
            "says whether the summaries are worth reading.",
            err=True,
        )


@app.command("doctor")
def doctor(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    deployment: Annotated[
        str,
        typer.Option(
            "--deployment",
            help="Deployment URL to date against this checkout, e.g. https://cyris-app.you.workers.dev",
        ),
    ] = "",
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Check the configuration before a run has to prove it at 08:00."""
    _setup_logging(verbose)
    if not verbose:
        # The report is the output here; a request log per check buries it.
        logging.getLogger("httpx").setLevel(logging.WARNING)

    from cyris.adapters.store.d1 import D1Error
    from cyris.bootstrap import load_effective_config
    from cyris.config import OPERATOR_TENANT_ENV_VAR, OPERATOR_TOKEN_ENV_VARS, JsonStoreRemovedError
    from cyris.diagnostics.doctor import run_checks

    try:
        cfg = load_effective_config(config_path, sources_path, local_file="if_created")
    except JsonStoreRemovedError as e:
        # The line says what to delete, so the pointers below would only bury it.
        typer.echo(f"✗ config — {e}")
        raise typer.Exit(1) from e
    except (FileNotFoundError, ValueError) as e:
        typer.echo(f"✗ config — {e}")
        if os.environ.get(OPERATOR_TENANT_ENV_VAR):
            # The operator's file is not what reaches a tenant; the environment is.
            typer.echo(
                f"  As the operator, set {' and '.join(OPERATOR_TOKEN_ENV_VARS)} to the Access "
                "service token the hosted Worker admits, and CYRIS_STORE_HOSTED_OPERATOR_HOST "
                "to its operator host (docs/hosted-tenants.md)."
            )
        else:
            typer.echo(
                "  cyris.toml.example shows what the file holds; "
                "settings.example.toml lists the runtime settings."
            )
        raise typer.Exit(1) from e
    except D1Error as e:
        # The tables are created here on first boot, so reaching this means D1
        # itself is unusable. A traceback would bury that in a stack the reader
        # has to decode; this check line is the whole answer.
        _echo_d1_failure(e)
        raise typer.Exit(1) from e

    # No green banner here: it used to be true because a missing file raised.
    # It no longer does, and `_check_config_file` reports which file was read.
    marks = {"ok": "✓", "warn": "!", "fail": "✗", "skip": "–"}
    checks = asyncio.run(run_checks(cfg, config_path, deployment))
    for check in checks:
        typer.echo(f"{marks[check.status]} {check.name} — {check.detail}")
        if check.fix and check.status != "ok":
            typer.echo(f"  {check.fix}")

    failed = [c for c in checks if c.status == "fail"]
    if failed:
        typer.echo(f"\n{len(failed)} problem(s) would break a run.")
        raise typer.Exit(1)
    typer.echo("\nReady to run.")


config_app = typer.Typer(help="Show the configuration a run would use")
app.add_typer(config_app, name="config")


@config_app.command("show")
def config_show(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Print every setting's effective value and where it came from. Secrets show only set."""
    from cyris.adapters.store.d1 import D1Error
    from cyris.bootstrap import load_effective_config
    from cyris.diagnostics.config_show import config_rows, render, store_note

    try:
        cfg = load_effective_config(config_path, sources_path, local_file="if_created")
    except (FileNotFoundError, ValueError) as e:
        typer.echo(f"✗ config — {e}", err=True)
        raise typer.Exit(1) from e
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e

    typer.echo(render(config_rows(cfg)))
    if note := store_note(cfg):
        typer.echo(f"\n{note}")


@app.command("triage-ui")
def triage_ui(
    port: Annotated[int, typer.Option(help="Server port")] = 8766,
    host: Annotated[
        str,
        typer.Option(help="Server host. Requests must name this address or a loopback name"),
    ] = "127.0.0.1",
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    no_schedule: Annotated[
        bool,
        typer.Option(
            "--no-schedule",
            help="Do not run the hourly tick: something else schedules this store",
        ),
    ] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Start the settings web UI: LLM provider, digest hours, notifications, sources, topics;
    /labels, the blind-label page; /interest, the interest map, while it is on; and, when
    [html_output] is enabled, the archive pages in its output_dir. On a local store it also
    runs the hourly tick, unless --no-schedule says something else does."""
    _refuse_as_operator("triage-ui")
    _setup_logging(verbose)

    from cyris.adapters.output.html_digest import INTEREST_MAP_ENABLED
    from cyris.adapters.store.blind_labels import D1BlindLabels
    from cyris.adapters.store.d1 import D1Error
    from cyris.adapters.store.d1_store import D1ArticleStore
    from cyris.adapters.store.digests import D1DigestStore
    from cyris.adapters.store.feed_health import D1FeedHealth
    from cyris.adapters.store.interest import D1InterestReader
    from cyris.adapters.store.runs import D1RunLog
    from cyris.adapters.store.source_store import D1SourceStore
    from cyris.adapters.store.tracked_topics import D1TrackedTopicStore
    from cyris.bootstrap import (
        build_d1_client,
        build_feed_checker,
        build_onboarding_articles,
        build_settings,
        build_topic_store,
        load_effective_config,
    )
    from cyris.entrypoints.triage_server import (
        BEHIND_APP_WORKER_ENV,
        BEHIND_APP_WORKER_VALUE,
        TriageServer,
    )

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e

    d1 = build_d1_client(cfg)

    async def _run() -> None:
        server = TriageServer(
            host=host,
            port=port,
            settings=build_settings(cfg),
            values={**cfg.present_settings(), **cfg.defaulted_settings()},
            sources=cfg.sources,
            source_store=D1SourceStore(d1),
            feed_health=D1FeedHealth(d1),
            tracked_topics=cfg.tracked_topics,
            topic_store=D1TrackedTopicStore(d1),
            blind_labels=D1BlindLabels(d1),
            article_store=D1ArticleStore(d1),
            issue_topics=build_topic_store(cfg, d1),
            onboarding_articles=build_onboarding_articles(cfg),
            feed_checker=build_feed_checker(),
            digest_store=D1DigestStore(d1),
            run_log=D1RunLog(d1, ""),
            interest_reader=D1InterestReader(d1).read,
            behind_app_worker=os.environ.get(BEHIND_APP_WORKER_ENV) == BEHIND_APP_WORKER_VALUE,
            store_is_local=not cfg.app.store.is_cloudflare,
            html_dir=Path(cfg.app.html_output.output_dir) if cfg.app.html_output.enabled else None,
            start_run=partial(_start_detached_run, config_path, sources_path),
        )
        await server.start()
        typer.echo(f"Archive:   http://{host}:{port}/")
        typer.echo(f"Settings:  http://{host}:{port}/settings")
        typer.echo(f"Labels:    http://{host}:{port}/labels")
        if INTEREST_MAP_ENABLED:
            typer.echo(f"Interest:  http://{host}:{port}/interest")
        ticker = None
        if not no_schedule and not cfg.app.store.is_cloudflare:
            ticker = asyncio.create_task(
                _tick_on_the_hour(partial(_start_detached_tick, config_path, sources_path))
            )
            typer.echo("Schedule:  hourly, while this server runs")
        typer.echo("Press Ctrl+C to stop")

        # In the Container this process is PID 1, and Linux drops signals that
        # PID 1 has no handler for. Without these two lines the runtime's
        # SIGTERM is ignored, the instance never sleeps, and it bills all day.
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        # The platform's idle stop leaves no other trace, so these lines are
        # what tell a SIGTERM with a grace period from an outright kill.
        def on_signal(sig: signal.Signals) -> None:
            logger.info("triage-ui: %s, stopping", sig.name)
            stop.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, on_signal, sig)
        try:
            await stop.wait()
        except asyncio.CancelledError:
            pass
        finally:
            if ticker is not None:
                ticker.cancel()
            await server.stop()
            logger.info("triage-ui: stopped")

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        typer.echo("Shutting down")


def _start_detached_run(
    config_path: Path, sources_path: Path, period: str | None, date: str | None
) -> None:
    """Start `cyris run` on this server's own config, apart from the server.

    What `docker/entrypoint.sh` runs for the app Worker's run container: a period runs
    that issue whatever the hour, a date beside it names the issue's date, and neither
    leaves it to `--if-due`. Its own session, so stopping the server does not stop a
    run half way; its log goes where the server's does.
    """
    if period is None:
        args = ["--if-due"]
    else:
        args = ["--period", period, *(["--date", date] if date else [])]
    argv = _cyris_argv(config_path, sources_path, "run", *args)
    logger.info("Starting %s", " ".join(argv[2:]))
    _spawn_detached(argv)


def _start_detached_tick(config_path: Path, sources_path: Path) -> subprocess.Popen:
    """Start the hour `docker/crontab` runs, on this server's own config, apart from the server.

    One shell line, not a thread here waiting on each step: a server stopped between
    the poll and the digest would otherwise lose that hour's issue. `;` as in the
    crontab: a failed poll must not skip the digest, and the digest reads what the poll
    stored. Its own session and the server's log, as a manual run.
    """
    steps = (
        _cyris_argv(config_path, sources_path, "ingest"),
        _cyris_argv(config_path, sources_path, "run", "--if-due"),
        _cyris_argv(config_path, sources_path, "promote-sync"),
    )
    logger.info("Schedule: starting the hourly tick")
    return _spawn_detached(["sh", "-c", "; ".join(shlex.join(step) for step in steps)])


def _cyris_argv(config_path: Path, sources_path: Path, command: str, *args: str) -> list[str]:
    return [
        sys.executable, "-m", "cyris", command, *args,
        "--config", str(config_path), "--sources", str(sources_path),
    ]  # fmt: skip


def _spawn_detached(argv: list[str]) -> subprocess.Popen:
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
    # Reaped by a thread of its own, so the child leaves no zombie behind and the
    # caller goes on at once. Daemon: a server stopping mid-run does not wait for
    # it, and the child carries on in its own session.
    threading.Thread(target=child.wait, name=f"cyris-run-{child.pid}", daemon=True).start()
    return child


def _local_now() -> datetime:
    return datetime.now().astimezone()


async def _tick_on_the_hour(start_tick, clock=None, sleep=asyncio.sleep) -> None:
    """Call `start_tick` when this machine's clock enters a new hour, as cron would.

    Skips an hour whose previous tick has not ended, as supercronic does. A tick that
    cannot start is logged and the next hour tries again, so it costs the server nothing.
    """
    clock = clock or _local_now
    last_hour = clock().replace(minute=0, second=0, microsecond=0)
    running = None
    while True:
        now = clock()
        hour = now.replace(minute=0, second=0, microsecond=0)
        if hour != last_hour:
            last_hour = hour
            if running is not None and running.poll() is None:
                logger.warning("Schedule: the last tick is still running; skipping this hour")
            else:
                try:
                    running = start_tick()
                except Exception:  # noqa: BLE001 - the next hour tries again
                    logger.exception("Schedule: could not start the hourly tick")
        until_next_hour = (hour + timedelta(hours=1) - now).total_seconds()
        await sleep(min(until_next_hour, TICK_WAKE_SECONDS))


# Articles management sub-app
articles_app = typer.Typer(help="Manage article store")
app.add_typer(articles_app, name="articles")


@articles_app.command("list")
def articles_list(
    state: Annotated[str, typer.Option(help="Filter by state")] = "pending",
    limit: Annotated[int, typer.Option(help="Max articles")] = 20,
    offset: Annotated[int, typer.Option(help="Pagination offset")] = 0,
    output_format: Annotated[str, typer.Option("--format", help="Output format")] = "table",
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """List articles from store."""
    from cyris.bootstrap import build_store, load_effective_config
    from cyris.domain.models import ArticleState

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    store = build_store(cfg)

    # Parse state filter
    state_filter = None
    if state != "all":
        try:
            state_filter = ArticleState(state)
        except ValueError:
            typer.echo(f"Invalid state: {state}")
            raise typer.Exit(1) from None

    articles = store.list_articles(state=state_filter, limit=limit, offset=offset)

    if output_format == "json":
        import json

        data = [a.model_dump(mode="json") for a in articles]
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
    elif output_format == "urls":
        for article in articles:
            typer.echo(article.url)
    else:  # table
        if not articles:
            typer.echo("No articles found.")
            return

        typer.echo(f"\nFound {len(articles)} articles:\n")
        for article in articles:
            title = article.title[:50] + "..." if len(article.title) > 50 else article.title
            date_str = article.first_seen_at.strftime("%Y-%m-%d")
            typer.echo(f"[{article.state.upper()}] {date_str} | {article.source_name}")
            typer.echo(f"  {title}")
            typer.echo(f"  {article.url}\n")


@articles_app.command("accept")
def articles_accept(
    urls: Annotated[list[str], typer.Argument(help="Article URLs to accept")],
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Accept articles by URL."""
    from cyris.bootstrap import build_store, load_effective_config

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    store = build_store(cfg)

    updated = store.record_verdicts(accepted=urls, rejected=[], at=datetime.now(UTC))

    typer.echo(f"Accepted {updated} article(s).")


@articles_app.command("reject")
def articles_reject(
    urls: Annotated[list[str], typer.Argument(help="Article URLs to reject")],
    reason: Annotated[
        str,
        typer.Option(
            help="Rejection reason (canonical: not_interested | already_known; free text allowed)"
        ),
    ] = RejectReason.NOT_INTERESTED,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Reject articles by URL."""
    from cyris.bootstrap import build_store, load_effective_config

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    store = build_store(cfg)

    updated = store.record_verdicts(accepted=[], rejected=urls, at=datetime.now(UTC), reason=reason)

    typer.echo(f"Rejected {updated} article(s).")


@articles_app.command("clean")
def articles_clean(
    state: Annotated[str, typer.Option(help="State to delete")] = "rejected",
    older_than: Annotated[int, typer.Option(help="Days old")] = 30,
    confirm: Annotated[bool, typer.Option(help="Skip confirmation")] = False,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Delete old articles by state."""
    from cyris.bootstrap import build_store, load_effective_config
    from cyris.domain.models import ArticleState

    try:
        cfg = load_effective_config(config_path, sources_path)
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    # Parse state filter
    try:
        state_filter = ArticleState(state)
    except ValueError:
        typer.echo(f"Invalid state: {state}")
        raise typer.Exit(1) from None

    store = build_store(cfg)

    # Confirm deletion
    if not confirm:
        proceed = typer.confirm(
            f"Delete all {state_filter.upper()} articles older than {older_than} days? "
            "(human-triaged rows are kept)"
        )
        if not proceed:
            typer.echo("Cancelled.")
            raise typer.Exit(0) from None

    deleted = store.delete_articles(state=state_filter, older_than_days=older_than)
    typer.echo(f"Deleted {deleted} article(s).")


@articles_app.command("score")
def articles_score(
    force: Annotated[bool, typer.Option("--force", help="Rescore all articles")] = False,
    limit: Annotated[int, typer.Option(help="Max articles to score")] = 200,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging")] = False,
) -> None:
    """Score non-news articles via AI for triage ranking."""
    _refuse_as_operator("articles score")
    _setup_logging(verbose)

    from cyris.bootstrap import build_d1_client, build_store, load_effective_config
    from cyris.domain.models import ArticleState
    from cyris.service_layer.scoring import score_in_batches, select_scorable

    try:
        cfg = load_effective_config(config_path, sources_path)
        cfg.validate_required_keys()
        cfg.require_complete_settings()
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e

    d1 = build_d1_client(cfg)
    store = build_store(cfg, d1)

    # Same wiring as run_digest: the prompt asks for tags on every call, so
    # persist them instead of paying for them and discarding them.
    from cyris.adapters.store.tags import D1TagStore

    tag_store = D1TagStore(d1)

    # Get articles to score
    if force:
        articles = store.list_articles(state=None, limit=limit)
    else:
        articles = store.list_articles(state=ArticleState.PENDING, limit=limit)

    scorable = select_scorable(articles, force=force)

    if not scorable:
        typer.echo("No articles to score.")
        return

    typer.echo(f"Scoring {len(scorable)} articles...")

    async def _run() -> None:
        from cyris.bootstrap import build_llm

        llm = build_llm(cfg.app.llm_provider)

        total_updated = 0

        def persist(url_to_score_lang: dict) -> None:
            nonlocal total_updated
            total_updated += store.update_scores(url_to_score_lang)

        def persist_tags(url_to_tags) -> None:
            try:
                tag_store.save(url_to_tags)
            except Exception as e:
                logger.warning("Failed to persist scoring tags: %s", e)

        total_usage = await score_in_batches(
            scorable,
            llm,
            snippet_length=cfg.app.digest.scoring_snippet_length,
            progress=typer.echo,
            persist=persist,
            persist_tags=persist_tags,
        )

        cost = total_usage.estimated_cost
        typer.echo(
            f"\nScored {total_updated} articles. "
            f"API: {total_usage.api_calls} calls, "
            + (f"${cost:.4f}" if cost is not None else f"cost unknown for {total_usage.model}")
        )

    asyncio.run(_run())


labels_app = typer.Typer(help="Blind labels on the filter's candidates, kept in D1")
app.add_typer(labels_app, name="labels")


def _blind_labels(config_path: Path, sources_path: Path):
    """The blind-label store, or exit naming why it cannot be opened."""
    from cyris.adapters.store.blind_labels import D1BlindLabels
    from cyris.bootstrap import build_d1_client, load_effective_config

    try:
        cfg = load_effective_config(config_path, sources_path)
        d1 = build_d1_client(cfg)
    except (FileNotFoundError, ValueError) as e:
        typer.echo(f"Configuration error: {e}")
        raise typer.Exit(1) from e
    return cfg, D1BlindLabels(d1)


@labels_app.command("draw")
def labels_draw(
    since: Annotated[str, typer.Option(help="First-seen cutoff of the pool, with a UTC offset")],
    seed: Annotated[int, typer.Option(help="Seed for the draw and its order")],
    size: Annotated[int, typer.Option(help="Items to draw")] = 100,
    min_rejected: Annotated[
        int, typer.Option(help="Fewest pipeline-rejected items the sample may hold")
    ] = 30,
    replace: Annotated[
        bool, typer.Option(help="Draw again while the latest draw still has open items")
    ] = False,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Draw the sample /labels shows: filter candidates since a cutoff, stratified by
    news and by the pipeline's verdict, that no human has judged and no earlier draw took.

    Every draw is kept; none is ever deleted."""
    from cyris.diagnostics.blind_labels import STRATA, draw_sample, stratum_of

    try:
        cutoff = datetime.fromisoformat(since)
    except ValueError as e:
        typer.echo(f"--since {since} is not an ISO 8601 time, such as 2026-01-02T10:00Z.")
        raise typer.Exit(1) from e
    if cutoff.tzinfo is None:
        typer.echo(f"--since {since} has no UTC offset: write it as {since}Z.")
        raise typer.Exit(1)

    _, labels = _blind_labels(config_path, sources_path)
    answered, kept = labels.progress()
    if answered < kept and not replace:
        typer.echo(
            f"The latest draw is unfinished: {kept} items, {answered} answered. Finish it on "
            "/labels, or pass --replace to draw again and leave its open items unanswered."
        )
        raise typer.Exit(1)

    pool = labels.pool(cutoff)
    try:
        rows = draw_sample(pool, size=size, min_rejected=min_rejected, seed=seed)
    except ValueError as e:
        typer.echo(f"Nothing drawn: {e}.")
        raise typer.Exit(1) from e
    labels.add_draw(rows, seed=seed, since=cutoff, drawn_at=datetime.now(UTC))

    pooled = Counter(stratum_of(r.news, r.state) for r in pool)
    drawn = Counter(stratum_of(r.news, r.pipeline_state) for r in rows)
    typer.echo(f"Drew {len(rows)} of {len(pool)} filter candidates first seen since {since}.")
    for news, rejected in STRATA:
        name = f"{'news' if news else 'non-news'} · {'rejected' if rejected else 'kept'}"
        typer.echo(f"  {name:20} {drawn[(news, rejected)]:4} of {pooled[(news, rejected)]}")
    typer.echo("Label them at /labels on this deployment's app Worker.")


def _ratio(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _interval(ci: tuple[float, float] | None) -> str:
    return "no interval" if ci is None else f"{ci[0]:.3f} to {ci[1]:.3f}"


# What each `Measures` field is called in the report, in `METRICS` order.
_METRIC_NAMES = {
    "filter_precision": "filter precision",
    "filter_recall": "filter recall",
    "pref_precision": "preference precision",
    "pref_recall": "preference recall",
    "auc": "preference AUC",
    "precision_diff": "precision, pref - filter",
    "recall_diff": "recall, pref - filter",
}


def _echo_metrics(measures, cis) -> None:
    """The metric table of one draw or of the pool, each with its bootstrap interval."""
    from cyris.diagnostics.blind_labels import METRICS

    typer.echo(f"  {'':26} {'value':>6}  95% CI")
    for name in METRICS:
        value = _ratio(getattr(measures, name))
        typer.echo(f"  {_METRIC_NAMES[name]:26} {value:>6}  {_interval(cis[name])}")


@labels_app.command("report")
def labels_report(
    resamples: Annotated[int, typer.Option(help="Bootstrap resamples for each interval")] = 1000,
    bootstrap_seed: Annotated[int, typer.Option(help="Seed for the bootstrap")] = 0,
    draw: Annotated[
        str | None, typer.Option(help="Report only the draw made at this DRAWN_AT")
    ] = None,
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Score the filter and the embedding preference against every blind draw.

    Each draw is reported, then the pool of them: the equal-weight mean of the draws'
    values, its interval from resampling within each draw. Reads D1 and embeds titles
    with the configured embedder; writes nothing.
    """
    from cyris.adapters.store.d1_store import _iso
    from cyris.bootstrap import embedding_model, make_embedder
    from cyris.diagnostics.blind_labels import (
        STRATA,
        bootstrap_measures,
        filter_score,
        intervals,
        mean_measures,
        measure,
        pooled_replicates,
        preference_scores,
        stratum_of,
    )

    cfg, labels = _blind_labels(config_path, sources_path)
    try:
        cfg.require_complete_settings()
    except ValueError as e:
        typer.echo(f"Configuration error: {e}")
        raise typer.Exit(1) from e

    draws = labels.draws()
    if draw is not None:
        try:
            wanted = _iso(datetime.fromisoformat(draw))
        except ValueError as e:
            typer.echo(f"--draw {draw} is not an ISO 8601 time, such as a drawn_at below.")
            raise typer.Exit(1) from e
        if wanted not in {d.drawn_at for d in draws}:
            known = ", ".join(d.drawn_at for d in draws) or "none"
            typer.echo(f"No draw was made at {wanted}. Draws: {known}.")
            raise typer.Exit(1)
        draws = [d for d in draws if d.drawn_at == wanted]
    by_draw = {d.drawn_at: labels.labeled(d.drawn_at) for d in draws}
    if not any(by_draw.values()):
        typer.echo("No item is labeled up or down yet: answer some on /labels first.")
        raise typer.Exit(1)

    vote = cfg.app.vote_similarity
    model = embedding_model(vote.provider, vote.model)
    embedder = make_embedder(vote.provider, vote.model)
    typer.echo(
        f"Blind labels: {len(draws)} draw(s), scored against the embedding preference, "
        f"cosine of the title to the nearest upvote minus the nearest downvote, {model}.\n"
    )
    results = []
    replicates = []
    for d in draws:
        rows = by_draw[d.drawn_at]
        ups = sum(r.up for r in rows)
        skipped = d.answered - len(rows) - d.left_out
        typer.echo(
            f"Draw {d.drawn_at}: seed {d.seed}, filter candidates first seen since {d.pool_since}."
        )
        typer.echo(
            f"  {len(rows)} labeled ({ups} up, {len(rows) - ups} down), {skipped} skipped, "
            f"{d.size - d.answered} unanswered of {d.size}."
        )
        if d.left_out:
            typer.echo(
                f"  {d.left_out} labeled left out: their article was gone before its title "
                "was frozen."
            )
        if not rows:
            typer.echo("  Nothing labeled up or down: left out of the pool.\n")
            continue

        typer.echo(f"  {'stratum':20} {'pool':>6} {'labeled':>8} {'up':>4} {'down':>5}")
        for news, rejected in STRATA:
            cell = [r for r in rows if stratum_of(r.news, r.pipeline_state) == (news, rejected)]
            pool = str(cell[0].stratum_size) if cell else "-"
            up = sum(r.up for r in cell)
            name = f"{'news' if news else 'non-news'} · {'rejected' if rejected else 'kept'}"
            typer.echo(f"  {name:20} {pool:>6} {len(cell):>8} {up:>4} {len(cell) - up:>5}")
        kept = Counter(
            r.pipeline_state for r in rows if not stratum_of(r.news, r.pipeline_state)[1]
        )
        typer.echo(
            f"  Kept at draw: {kept['accepted']} accepted, {kept['pending']} pending "
            "(pending: cut by a cap, suppressed, or not yet judged).\n"
        )

        typer.echo("  The filter against the labels: an upvote is the positive, and the filter")
        typer.echo("  keeps what it did not reject. Each stratum is weighted by its pool share.")
        typer.echo(f"  {'':10} {'labeled':>8} {'precision':>10} {'recall':>7}")
        for name, group in (
            ("news", [r for r in rows if r.news]),
            ("non-news", [r for r in rows if not r.news]),
            ("overall", rows),
        ):
            score = filter_score(group)
            typer.echo(
                f"  {name:10} {score.labeled:>8} {_ratio(score.precision):>10} "
                f"{_ratio(score.recall):>7}"
            )

        votes = labels.human_votes(datetime.fromisoformat(d.drawn_at))
        scores = asyncio.run(preference_scores(embedder, {r.url: r.title for r in rows}, votes))
        up_seeds = sum(v.up for v in votes)
        typer.echo(
            f"\n  Seeds: {up_seeds} up, {len(votes) - up_seeds} down human votes stamped before "
            f"the draw, every drawn item left out. {len(scores)} of {len(rows)} items scored."
        )
        point = measure(rows, scores)
        boot = bootstrap_measures(
            rows,
            scores,
            resamples=resamples,
            seed=bootstrap_seed + len(results),
        )
        typer.echo(
            f"  The preference keeps its top {point.kept} items by score, as many as the filter "
            "kept; the AUC is weighted by stratum share. Intervals: "
            f"{resamples} bootstrap resamples within the draw.\n"
        )
        _echo_metrics(point, intervals(boot))
        typer.echo("")
        results.append(point)
        replicates.append(boot)

    pooled = mean_measures(results)
    typer.echo(
        f"Pooled over {len(results)} draw(s), {pooled.labeled} labeled items: the equal-weight "
        "mean of each draw's value."
    )
    typer.echo(
        f"Intervals: {resamples} bootstrap resamples within each draw, averaged resample by "
        "resample.\n"
    )
    _echo_metrics(pooled, intervals(pooled_replicates(replicates)))
    typer.echo(f"\nEmbedding spend: {json.dumps(embedder.usage.as_dict())}")


settings_app = typer.Typer(help="Fill D1's runtime settings from a settings file")
app.add_typer(settings_app, name="settings")


def _force_d1_client(config_path: Path, sources_path: Path):
    """Return (cfg, D1 client) for the commands that write to Cloudflare D1 whatever the backend.

    `settings push` and `sources push` are how an empty D1 is filled for the first
    time, and they may run from a `sqlite` install, where `load_effective_config`
    created no D1 tables. Overriding the backend here is what makes the schema apply
    on this path too; without it the first INSERT dies with `no such table`. A `sqlite`
    install's own file is not opened at all: these commands do not write there.
    """
    from cyris.adapters.store.d1 import D1Error, apply_schema
    from cyris.bootstrap import build_d1_client, load_effective_config

    try:
        # Already applies the schema when the backend is d1, so an unusable
        # database surfaces here rather than at the first INSERT.
        cfg = load_effective_config(config_path, sources_path, local_file="never")
    except (FileNotFoundError, ValueError) as e:
        logger.error("Configuration error: %s", e)
        raise typer.Exit(1) from e
    except D1Error as e:
        _echo_d1_failure(e)
        raise typer.Exit(1) from e

    # load_effective_config applied the schema to this very database only on Cloudflare:
    # a sqlite install's was its local file, not the D1 the override below reaches.
    already_applied = cfg.app.store.is_cloudflare
    cfg.app.store.backend = "d1"
    # After the override, so it asks the same question `build_d1_client` will —
    # the old check omitted CLOUDFLARE_ACCOUNT_ID and let it raise past the try.
    missing = cfg.missing_store_keys()
    if missing:
        typer.echo(f"No D1 configured: set {', '.join(missing)}.")
        raise typer.Exit(1)

    client = build_d1_client(cfg)
    if not already_applied:
        # Creating the tables is the first thing a new deployment does here, so
        # an unusable D1 surfaces on this line rather than at the first INSERT.
        # Same answer `doctor` gives, for the same error.
        try:
            apply_schema(client)
        except D1Error as e:
            _echo_d1_failure(e)
            raise typer.Exit(1) from e
    return cfg, client


def _file_settings(config_path: Path) -> dict:
    """Every grade-D key a cyris.toml sets, validated; exit naming the first invalid one."""
    import tomllib

    from cyris.config import GRADE_D_KEYS, validate_setting

    # The file itself, not cfg.app: a D1 deployment's load ignores these keys.
    raw = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    from_file: dict = {}
    for key in GRADE_D_KEYS:
        table, field = key.split(".", 1)
        body = raw.get(table)
        if not isinstance(body, dict) or field not in body:
            continue
        try:
            from_file[key] = validate_setting(key, body[field])
        except ValueError as e:
            typer.echo(f"{config_path}: {key}: {e}", err=True)
            raise typer.Exit(1) from e
    return from_file


def _add_missing_settings(settings, from_file: dict, config_path: Path) -> None:
    """Write each key `settings` lacks from `from_file`, naming each key."""
    from cyris.adapters.notify import mask_discord_webhook_url
    from cyris.config import GRADE_D_KEYS, REQUIRED_KEYS, validate_setting

    rows = settings.all()
    in_d1: dict = {}
    for key, value in rows.items():
        try:
            in_d1[key] = validate_setting(key, value)
        except ValueError:
            continue  # an invalid row counts as missing, so the file may replace it

    def shown(key: str, value) -> str:
        if key == "notify.discord_webhook_url":
            value = mask_discord_webhook_url(value)
        return json.dumps(value, ensure_ascii=False)

    added: dict = {}
    kept = missing = 0
    for key in sorted(GRADE_D_KEYS):
        if key in in_d1:
            kept += 1
            note = ""
            if key not in from_file:
                note = " (not in file)"
            elif from_file[key] != in_d1[key]:
                note = f" (file has {shown(key, from_file[key])})"
            typer.echo(f"  {'kept':<9}{key}{note}")
        elif key in from_file:
            added[key] = from_file[key]
            typer.echo(f"  {'added':<9}{key} = {shown(key, from_file[key])}")
        elif key not in REQUIRED_KEYS and key not in rows:
            typer.echo(f"  {'default':<9}{key} — in neither D1 nor {config_path}")
        else:
            missing += 1
            typer.echo(f"  {'missing':<9}{key} — in neither D1 nor {config_path}")
    if added:
        settings.set(added)
    typer.echo(
        f"Added {len(added)} of {len(GRADE_D_KEYS)} settings from {config_path}; "
        f"{kept} kept; {missing} still missing."
    )


@settings_app.command("push")
def settings_push(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Copy each runtime setting D1 lacks from --config. Never overwrites a row."""
    from cyris.adapters.store.settings import D1Settings

    from_file = _file_settings(config_path)
    cfg, client = _force_d1_client(config_path, sources_path)
    typer.echo(f"D1 database {cfg.app.store.database_id}")
    _add_missing_settings(D1Settings(client), from_file, config_path)


sources_app = typer.Typer(help="Keep source definitions in D1 so adding a feed is not a rebuild")
app.add_typer(sources_app, name="sources")


def _source_store(config_path: Path, sources_path: Path):
    """Return (yaml_sources, D1SourceStore) or exit with what is missing."""
    from cyris.adapters.store.source_store import D1SourceStore

    cfg, client = _force_d1_client(config_path, sources_path)
    return cfg, D1SourceStore(client)


@sources_app.command("push")
def sources_push(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Make D1 match sources.yaml, removals included; a source with a review stays."""
    if not sources_path.is_file():
        typer.echo(
            f"No sources file at {sources_path}. Copy sources.example.yaml to it, or pass "
            "--sources.",
            err=True,
        )
        raise typer.Exit(code=1)
    # A D1 deployment's config holds the table's sources, so read the file directly
    # or a push would just write D1's current contents back to itself.
    import yaml as _yaml

    from cyris.config import SourcesConfig

    raw = _yaml.safe_load(sources_path.read_text(encoding="utf-8")) or {}
    file_sources = SourcesConfig.model_validate(raw).sources
    # Checked before _source_store, which already applies the schema to D1: a refused
    # push touches nothing. Only a push refuses; the config loader still accepts the file.
    seen: set[str] = set()
    duplicates = sorted({s.name for s in file_sources if s.name in seen or seen.add(s.name)})
    if duplicates:
        typer.echo(
            f"Duplicate source names in {sources_path}: {', '.join(duplicates)}. "
            "Rename or remove one of each; nothing was pushed.",
            err=True,
        )
        raise typer.Exit(code=1)
    from_file = {s.name: s for s in file_sources}

    cfg, store = _source_store(config_path, sources_path)
    before = set(store.list_sources())
    written = store.replace_all(from_file)
    after = store.list_sources()

    typer.echo(f"Pushed {written} sources from {sources_path}.")
    for name in sorted(before - set(after)):
        typer.echo(f"  removed: {name}")
    for name in sorted(set(after) - set(from_file)):
        typer.echo(f"  kept, {after[name].review}: {name}")


@sources_app.command("list")
def sources_list(
    config_path: Annotated[Path, typer.Option("--config", help="Config file path")] = Path(
        "cyris.toml"
    ),
    sources_path: Annotated[Path, typer.Option("--sources", help="Sources file path")] = Path(
        "sources.yaml"
    ),
) -> None:
    """Show what D1 currently serves to the pipeline and the RSS Worker."""
    _cfg, store = _source_store(config_path, sources_path)

    sources = store.list_sources()
    if not sources:
        typer.echo(
            "D1 has no sources; runs stop until you add one on /settings "
            "or run `cyris sources push`."
        )
        return
    for source in sources.values():
        typer.echo(f"{source.lane.value:<10} {source.type:<11} {source.name} — {source.url or '—'}")
    typer.echo(f"\n{len(sources)} sources in D1.")
