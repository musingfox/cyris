"""Where a reader journey meets an edition of cyris: a new reader on it, and that reader's acts.

The steps in `tests/test_e2e_reader_journeys.py` reach an edition only through an `Edition`
and the `Reader` it opens, so running a journey on another edition swaps this layer alone.
The local install and the hosted edition are built. The Cloudflare edition is a stub that
fails when used.

A reader acts here as their browser does, over HTTP, and every request cyris makes is
answered by the fakes behind the proxy (docs/spec/e2e-egress-fails-closed.md).
`Reader.assert_what_the_fakes_received` is the check that spec and
docs/spec/e2e-asserts-what-the-fakes-received.md require after each journey; a step never
calls it.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import tomllib
from base64 import urlsafe_b64encode
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from e2e import door, harness
from e2e.receipts import assert_no_unclaimed, assert_route_counts, by_route, json_body
from playwright.sync_api import Page as BrowserPage
from playwright.sync_api import sync_playwright

from cyris.bootstrap import embedding_defaults
from cyris.config import REQUIRED_KEYS, SETTINGS_FIELDS, STARTING_VALUES
from cyris.diagnostics.doctor import EMBEDDING_PROBE_TEXT
from cyris.i18n import translator
from cyris.service_layer.schedule import PERIOD_ORDER

_SCRIPTS = str(harness.REPO / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from css_computed import find_browser  # noqa: E402

# Stand-in for the system-level setting the journeys' limits will come from: the wizard's own
# wait for the first issue, RUN_WAIT_MS in src/cyris/entrypoints/static/onboarding.js.
FIRST_ISSUE_LIMIT = timedelta(minutes=15)
# How long after its hour an issue is still on time: ON_TIME_TOLERANCE_MINUTES in
# workers/app/src/ops_overview.js, which the operator's on-time rate is counted by.
ON_TIME_LIMIT = timedelta(minutes=30)
# The "few minutes" the Inbox says Gmail's verification takes to show (inbox.guide_verify).
VERIFICATION_LIMIT = timedelta(minutes=3)
# How long before the day an account is deleted its reader is reminded: the owner's number, which
# the Worker's tick reads from the same file.
DELETION_REMINDER = timedelta(
    days=json.loads(
        (harness.REPO / "workers/app/src/hosted_legal.json").read_text(encoding="utf-8")
    )["deletion_reminder_days"]
)
# Each limit a .feature names in angle brackets, by that name.
LIMITS = {
    "deletion reminder": DELETION_REMINDER,
    "first issue limit": FIRST_ISSUE_LIMIT,
    "on-time limit": ON_TIME_LIMIT,
    "verification limit": VERIFICATION_LIMIT,
}


@dataclass(frozen=True)
class Feed:
    """A publisher's feed on the web the fakes serve: its items, each a title, url, content
    and ISO `published_at`."""

    name: str
    url: str
    items: tuple[dict, ...]


@dataclass(frozen=True)
class Page:
    """A publisher's web page that is not a feed, on the web the fakes serve: its HTML."""

    url: str
    html: str


@dataclass(frozen=True)
class Newsletter:
    """One issue a sender mails: its subject is the title an article made of it takes."""

    sender: str
    subject: str
    text: str

    @property
    def marks(self) -> tuple[str, ...]:
        return self.sender, self.subject


@dataclass(frozen=True)
class Issue:
    ready: bool
    # The issue's page as the reader opens it, empty when it is not ready.
    page: str
    # What a failed step prints: the edition's own logs.
    diagnostics: str


class AiTool(Protocol):
    """An AI tool that was connected to a reader's digest."""

    # What it gets for the reader's latest issue: the text, and the address of the issue in it.
    def latest_issue(self) -> tuple[str, str]: ...
    def is_shut_out(self) -> bool: ...
    def add_feed(self, feed: Feed) -> None: ...


class Reader(Protocol):
    def sources(self) -> list[str]: ...
    def add_feed(self, feed: Feed) -> None: ...
    # The line the reader is shown after adding an address, before Next saves anything.
    def add_address(self, url: str) -> str: ...
    # The line the edition shows for an address whose page links no feed.
    def told_no_feed(self, url: str) -> str: ...
    # A feed taken out in the reader's Settings, and an hour gone by that is not theirs.
    def remove_feed(self, feed: Feed) -> None: ...
    def an_hour_passes(self) -> None: ...
    def start_first_issue(self) -> None: ...
    def first_issue_within(self, limit: timedelta) -> Issue: ...
    # The daily issue: the hour the reader chooses, the hour coming, and today's issue as the
    # archive lists it.
    def choose_this_hour(self) -> None: ...
    # The issue they have, made an hour earlier than it was.
    def an_hour_since_their_issue(self) -> None: ...
    def hour_comes(self) -> None: ...
    # What the hour started, over.
    def hour_is_over(self) -> None: ...
    # `besides` are the addresses of the issues they had before it.
    def todays_issue_within(self, limit: timedelta, besides: Collection[str] = ()) -> Issue: ...
    def todays_pages(self) -> dict[str, str]: ...
    # The issue by mail, which the operator turns on for a hosted reader, and the address the
    # mail's own link opens.
    def get_issues_by_mail(self) -> None: ...
    def mailed_issue_within(self, limit: timedelta) -> Mail: ...
    def issue_link(self, mail: Mail) -> str: ...
    # The hosted reader's Inbox: Gmail's verification mail sent to the address it shows, and each
    # mail waiting there as the page is told it.
    def gmail_asks_to_verify(self) -> Verification: ...
    def inbox(self) -> list[dict]: ...
    # A newsletter mailed to that address, and its sender stopped from the issue that shows one.
    def is_mailed(self, newsletter: Newsletter) -> None: ...
    def stop_sender(self, issue: Issue, sender: str) -> None: ...
    def choose_an_hour_to_come(self) -> None: ...
    # A story of the issue at `path` voted down, and that issue opened: its page, less what each
    # opening puts in it, and the votes it is served with, by story.
    def vote_down(self, path: str, item: dict) -> None: ...
    def opened(self, path: str) -> tuple[str, dict[str, str]]: ...
    def sign_out(self) -> None: ...
    # Signed out: what they are sent to at an address of theirs.
    def sent_to(self, path: str) -> str: ...
    # The sign-in page, and what it answers an address that asks for a link, this reader's own or
    # one that is nobody's.
    def sign_in_page(self, path: str = "/login") -> str: ...
    def ask_for_a_link(self, path: str = "/login") -> Told: ...
    def someone_new_asks_for_a_link(self) -> Told: ...
    # Where the link takes them.
    def open_the_mailed_link(self) -> str: ...
    # Each address mailed a sign-in link since the invitations.
    def mailed_a_link(self) -> list[str]: ...
    # Settings' Delete account, and the link they are then mailed, opened and confirmed.
    def delete_account(self) -> None: ...
    # What an address of theirs shows while the deletion waits, and the mail that says it does.
    def paused_at(self, path: str) -> Paused: ...
    def mailed_that_it_is_paused(self) -> Mail: ...
    def days_a_deletion_asked_for_now_is_due(self) -> set[str]: ...
    def deletion_day_comes(self) -> None: ...
    # Time passing until the deletion is `left` away. Answers the day it is due.
    def deletion_is_near(self, left: timedelta) -> str: ...
    # The mail of that, and nothing more at the hour after.
    def reminded_once(self) -> Mail: ...
    # Their hour and a newsletter to their address, while the deletion waits.
    def hour_comes_while_paused(self, newsletter: Newsletter) -> None: ...
    # The Cancel deletion of the page each of their addresses shows.
    def cancel_deletion(self, page: str) -> None: ...
    # Asked at an address that is no reader's any more, so no mail is waited for.
    def ask_for_a_link_in_vain(self) -> Told: ...
    # The operator lets in no more readers than there are.
    def every_place_is_taken(self) -> None: ...
    def connect_an_ai_tool(self) -> AiTool: ...
    def disconnect_all_ai_tools(self) -> None: ...
    # Another reader on the same service, which the hosted edition alone has.
    def another_reader(self) -> Reader: ...
    # Each page of this reader's issues, by its address in their archive.
    def issue_pages(self) -> dict[str, str]: ...
    # What this reader is shown at an address, empty when there is no such page for them.
    def shown_at(self, path: str) -> str: ...
    def assert_what_the_fakes_received(self) -> None: ...


class Edition(Protocol):
    def new_reader(
        self, run_dir: Path, web: list[Feed | Page | Newsletter]
    ) -> AbstractContextManager[Reader]: ...


# A zone where it is 9:00 to 18:59 as the suite starts, whenever that is: the basics' morning hour
# has begun, and their evening hour, the day's last two and midnight are still to come.
ZONE = next(
    zone
    for zone in ("Asia/Taipei", "UTC", "Pacific/Honolulu")
    if 9 <= datetime.now(ZoneInfo(zone)).hour < 19
)
# What a tick may take to start the hour's run, polling every feed first.
TICK_SECONDS = 120


def _this_hour() -> datetime:
    """Now in ZONE, with room for a tick to start its run before the hour turns. A tick that
    crosses it catches the hour missed up, but not one an issue was already made in, and a
    reader's first issue may have been made in this one."""
    now = datetime.now(ZoneInfo(ZONE))
    left = timedelta(hours=1) - timedelta(minutes=now.minute, seconds=now.second)
    if left.total_seconds() > TICK_SECONDS:
        return now
    time.sleep(left.total_seconds())
    return datetime.now(ZoneInfo(ZONE))


# The store's record of the issue a reader has, an hour earlier: the tick goes by the real clock, so
# an hour goes by since an issue by moving the issue.
_EARLIER = "strftime('%Y-%m-%dT%H:%M:%S+00:00', {}, '-1 hour')"
_STARTED = _EARLIER.format("json_extract(content, '$.started_at')")
AN_HOUR_EARLIER = (
    f"UPDATE digests SET saved_at = {_EARLIER.format('saved_at')}, "
    f"content = json_set(content, '$.started_at', {_STARTED})",
    f"UPDATE digest_runs SET finished_at = {_EARLIER.format('finished_at')}",
)


def _next_period(first: dict | None, today: date) -> str:
    """The period today's scheduled issue takes: the one after the first issue's, when that is
    today's too (ADR-0131)."""
    if first is None or first["date"] != today.isoformat():
        return PERIOD_ORDER[0]
    return PERIOD_ORDER[PERIOD_ORDER.index(first["period"]) + 1]


# The local install's wizard answers its basics step with, and its Model step with None and
# the embedder whose key the install's .env holds.
LANGUAGE = {"digest.output_language": "en", "general.timezone": ZONE}
# What the local install words its pages and answers in once the basics are saved
# (TriageServer._ui_language).
UI_LANGUAGE = LANGUAGE["digest.output_language"]
HOURS = ["08:00", "20:00"]
EMBEDDER = "gemini"
EMBED_MODEL = embedding_defaults(EMBEDDER)["model"]
# The tuned settings the Model step's fold saves through the values route.
FOLD_VALUES = tuple(key for key in STARTING_VALUES if SETTINGS_FIELDS[key]["route"] == "plain")
SETTINGS = {
    **STARTING_VALUES,
    **LANGUAGE,
    "general.digest_schedule": HOURS,
    "llm_provider.provider": "none",
    "llm_provider.model": "",
    "notify.discord_webhook_url": "",
    "notify.email_to": "",
    "notify.email_from": "",
    "vote_similarity.provider": EMBEDDER,
    # The first-issue step turns it on.
    "vote_similarity.enabled": True,
}
POLL_SECONDS = 1

# Every route the fakes serve, for a reader on a local install whose feeds' new articles are
# each shorter than the summarize window. `feed_xml`, `article_page` and `web_page` follow
# what the reader did, set by `_expected_routes`.
LOCAL_ROUTES = {
    "d1_query": 0,
    "pages_deployments_list": 0,
    "pages_upload_token": 0,
    "pages_check_missing": 0,
    "pages_upload": 0,
    "pages_upsert_hashes": 0,
    "pages_deployment_create": 0,
    "pages_deployment_get": 0,
    "pages_project_create": 0,
    "pages_site": 0,
    "workers_domains": 0,
    "email_send": 0,
    "discord_webhook": 0,
    "gemini_generate": 0,
    # Set by `_expected_routes`: the embedder's probe when the first-issue step turns vote
    # similarity on. No vote was cast, so the run's vote similarity stops before it embeds
    # (service_layer/vote_similarity.py).
    "gemini_embed": 0,
    "aig_messages": 0,
    "workers_ai_clef": 0,
    "workers_ai_embed": 0,
    "rss_articles": 0,
    "newsletter_list": 0,
    "newsletter_ack": 0,
    "promote_list": 0,
    "promote_ack": 0,
    "article_page": 0,
    "feed_xml": 0,
    "web_page": 0,
    "access_certs": 0,
}


class LocalInstall:
    """A new local install (ADR-0025): `cyris triage-ui` on `cyris.toml.example` copied
    unchanged, with no source. The reader is whoever opens its pages; there is no sign-in."""

    @contextmanager
    def new_reader(
        self, run_dir: Path, web: list[Feed | Page | Newsletter]
    ) -> Iterator[LocalReader]:
        with ExitStack() as stack:
            yield LocalReader(run_dir, web, stack)


class LocalReader:
    def __init__(
        self, run_dir: Path, web: list[Feed | Page | Newsletter], stack: ExitStack
    ) -> None:
        self._dir = run_dir
        self._stack = stack
        self._added: list[Feed] = []
        self._removed: list[Feed] = []
        # The feeds added in the wizard, which checks each, and each feed's name as it was saved.
        self._checked: list[Feed] = []
        self._names: dict[str, str] = {}
        # Each address the feed check refused, each a page the fakes serve.
        self._refused: list[str] = []
        # How often each feed was polled, what those polls stored, by its feed, and each run's new
        # articles.
        self._polls: Counter[str] = Counter()
        self._stored: dict[str, tuple[Feed, dict]] = {}
        self._runs: list[list[dict]] = []
        self._votes: dict[str, str] = {}
        # What a run with votes to go by embeds: the stories voted on, then its own new ones.
        self._embedded: list[list[str]] = []
        self._page: BrowserPage | None = None
        self._hours = HOURS
        self._issue: dict | None = None
        self._started_at: float | None = None
        # The issue the tick makes, by its date and period.
        self._scheduled: dict | None = None
        self._today: date | None = None
        # The period of each hour that made no issue, for having nothing new.
        self._quiet: list[str] = []
        self._ticks: list[subprocess.Popen] = []
        self._ticked_at: float | None = None
        harness.write_local_install(run_dir)
        scenario = harness.Scenario(
            settings={},
            sources=[],
            rss_rows=[],
            newsletters=[],
            llm={},
            feeds={feed.url: list(feed.items) for feed in web if isinstance(feed, Feed)},
            web_pages={page.url: page.html for page in web if isinstance(page, Page)},
        )
        proxy_url, ca_file = stack.enter_context(harness.fakes(run_dir, scenario))
        self._proxy = proxy_url
        self._page_errors: list[str] = []
        self._env = harness.cyris_env(run_dir, proxy_url, ca_file)
        self._base = stack.enter_context(harness.triage_ui(run_dir, self._env))
        self._client = stack.enter_context(harness.local_client())
        self._answer_the_basics()

    def _ok(self, method: str, path: str, body: object = None) -> dict:
        response = self._client.request(method, f"{self._base}{path}", json=body)
        assert response.status_code == 200, (method, path, response.text, self._log())
        return response.json()

    def _answer_the_basics(self) -> None:
        """The wizard's steps before and after Sources, as tests/test_e2e_local_install.py
        sends them: language, timezone and hours, notifications left empty, the model None
        with the embedder, and the fold as it opened."""
        self._starting = self._ok("GET", "/api/settings")["starting"]
        self._ok("POST", "/api/settings/values", {"values": LANGUAGE})
        self._ok("POST", "/api/settings/schedule", {"times": HOURS})
        self._ok("POST", "/api/settings/notify", {"off": True})
        self._ok("POST", "/api/settings/email", {"email_to": "", "email_from": ""})
        self._ok("POST", "/api/settings", {"provider": "none", "model": ""})
        enabled = self._starting["vote_similarity.enabled"]
        self._ok("POST", "/api/settings/vote-similarity", {"enabled": enabled, **self._vote()})
        fold = {key: self._starting[key] for key in FOLD_VALUES}
        self._ok("POST", "/api/settings/values", {"values": fold})

    def _vote(self) -> dict:
        return {
            "provider": EMBEDDER,
            "model": self._starting["vote_similarity.model"],
            "max_seeds": self._starting["vote_similarity.max_seeds"],
        }

    def _log(self) -> str:
        tail = (self._dir / "triage-ui.log").read_text(encoding="utf-8", errors="replace")
        if (ticked := self._dir / "tick.log").exists():
            tail += f"\n--- tick ---\n{ticked.read_text(encoding='utf-8', errors='replace')}"
        proxy = (self._dir / "proxy.log").read_text(encoding="utf-8", errors="replace")
        return f"\n--- triage-ui (tail) ---\n{tail[-6000:]}\n--- proxy (tail) ---\n{proxy[-3000:]}"

    def sources(self) -> list[str]:
        return [source["name"] for source in self._ok("GET", "/api/sources")["sources"]]

    def add_feed(self, feed: Feed) -> None:
        """The Sources step's own feed: its address checked, then saved under the name and
        address the check answered, as the wizard's `addOwnFeed` and `saveSources` send them.
        Once a run has been started the wizard is done, and a feed is added in Settings, as
        settings.js `saveSource` sends it, which no check reads."""
        if self._runs:
            name = urlsplit(feed.url).hostname
            typed = {"type": "rss", "lane": "skim", "email_match": None, "homepage": None}
            self._ok("POST", "/api/sources", {"name": name, "url": feed.url, "tags": []} | typed)
        else:
            checked = self._ok("POST", "/api/onboarding/feed-check", {"url": feed.url, "taken": []})
            assert (checked["name"], checked["url"]) == (feed.name, feed.url)
            self._ok("POST", "/api/sources", {"name": feed.name, "url": feed.url, "tags": []})
            name = feed.name
            self._checked.append(feed)
        self._added.append(feed)
        self._names[feed.url] = name

    def remove_feed(self, feed: Feed) -> None:
        """Settings' Retire on the feed, pressed twice (settings.js)."""
        self._ok("DELETE", f"/api/sources/{self._names[feed.url]}")
        self._removed.append(feed)

    def add_address(self, url: str) -> str:
        """The Sources step's own feed before Next, with nothing listed yet: the feed check, and
        the line the wizard's `addOwnFeed` then shows. A refusal's line is the check's `error`,
        and the address is neither listed nor saved; a feed that passes is listed, unsaved."""
        answer = self._client.post(
            f"{self._base}/api/onboarding/feed-check", json={"url": url, "taken": []}
        ).json()
        if answer["ok"]:
            return translator(UI_LANGUAGE)("onboarding.own_added", name=answer["name"])
        self._refused.append(url)
        return answer["error"]

    def told_no_feed(self, url: str) -> str:
        """The local check reads the page for a feed it links (feed_check.py)."""
        return translator(UI_LANGUAGE)("feed_check.no_feed_link", url=url)

    def start_first_issue(self) -> None:
        """The first-issue step: its plan, vote similarity on, the plan again, Start."""
        self._ok("GET", "/api/onboarding/first-issue")
        self._ok("POST", "/api/settings/vote-similarity", {"enabled": True, **self._vote()})
        self._issue = self._ok("GET", "/api/onboarding/first-issue")
        issue = self._issue
        self._started_at = time.monotonic()
        self._are_polled()
        self._a_run_starts()
        self._ok("POST", f"/run?period={issue['period']}&date={issue['date']}")

    def first_issue_within(self, limit: timedelta) -> Issue:
        """The wizard's wait: the first-issue route until the run Start began has ended."""
        assert self._issue is not None and self._started_at is not None, "no first issue started"
        after = (self._issue["run"] or {}).get("id", 0)
        deadline = self._started_at + limit.total_seconds()
        while time.monotonic() < deadline:
            run = self._ok("GET", "/api/onboarding/first-issue")["run"]
            if run is not None and run["id"] > after:
                if run["status"] != "ok":
                    return Issue(False, "", f"the run ended as {run['status']}{self._log()}")
                # The wizard's Read it (onboarding.js `endIssue`).
                assert run["digest_url"], (run, self._log())
                page = self._client.get(run["digest_url"])
                ready = page.status_code == 200 and page.headers["content-type"].startswith(
                    "text/html"
                )
                return Issue(ready, page.text if ready else "", self._log())
            time.sleep(POLL_SECONDS)
        return Issue(False, "", f"no run ended within {limit}{self._log()}")

    def _are_polled(self) -> None:
        for feed in self._added:
            if feed not in self._removed:
                self._polls[feed.url] += 1
                for item in feed.items:
                    self._stored.setdefault(item["url"], (feed, item))

    def _a_run_starts(self) -> None:
        """It reads what no run has read yet of the feeds they have."""
        read = [item for run in self._runs for item in run]
        kept = [item for feed, item in self._stored.values() if feed not in self._removed]
        self._runs.append([item for item in kept if item not in read])
        if self._votes and self._runs[-1]:
            voted = [item["title"] for item in read if item["url"] in self._votes]
            self._embedded += [voted, [item["title"] for item in self._runs[-1]]]

    def choose_an_hour_to_come(self) -> None:
        """Both hours at the day's end, which ZONE keeps from having begun: a first issue started
        before them takes yesterday's date (service_layer/schedule.py `first_issue_key`), so
        today's are still to come."""
        self._choose(["22:00", "23:00"])

    def _choose(self, hours: list[str]) -> None:
        self._hours = hours
        self._ok("POST", "/api/settings/schedule", {"times": hours})

    def choose_this_hour(self) -> None:
        """The schedule's first hour is the hour it now is in the reader's zone: the tick goes by
        the real clock. The other is still to come."""
        now = _this_hour()
        self._today = now.date()
        self._period = _next_period(self._issue, self._today)
        self._choose([f"{now:%H}:00", "23:00"])

    def an_hour_since_their_issue(self) -> None:
        # The server holds the file too, which SQLite's own lock keeps in order.
        with closing(sqlite3.connect(self._dir / harness.LOCAL_SQLITE_PATH, timeout=30)) as store:
            for sql in AN_HOUR_EARLIER:
                store.execute(sql)
            store.commit()

    def an_hour_passes(self) -> None:
        """A tick at an hour that is not theirs, which polls their feeds and makes no issue."""
        self._are_polled()
        assert self._tick().wait(FIRST_ISSUE_LIMIT.total_seconds()) == 0, self._log()

    def hour_comes(self) -> None:
        if f"{_this_hour():%H}:00" not in self._hours:
            # The hour turned since it was chosen.
            self.choose_this_hour()
        self._ticked_at = time.monotonic()
        # The hour's poll, then the run's own.
        self._are_polled()
        self._are_polled()
        self._a_run_starts()
        if self._runs[-1]:
            self._scheduled = {"date": self._today.isoformat(), "period": self._period}
        else:
            self._quiet.append(self._period)
        self._tick()

    def hour_is_over(self) -> None:
        assert self._ticks[-1].wait(FIRST_ISSUE_LIMIT.total_seconds()) == 0, self._log()

    def _tick(self) -> subprocess.Popen:
        """What the hour starts on a local install (docker/crontab, and `cyris triage-ui`'s own
        tick the same), on the server's own config."""
        tick = harness.local_tick(self._dir, self._env)
        self._ticks.append(tick)
        # Before the server stops, so a run's requests all reach the record.
        self._stack.callback(tick.wait, FIRST_ISSUE_LIMIT.total_seconds())
        return tick

    def todays_issue_within(self, limit: timedelta, besides: Collection[str] = ()) -> Issue:
        """The archive, until it links an issue of today's, then that issue opened from it. It gives
        up early once the hour's own work has ended."""
        assert self._ticked_at is not None, "the hour has not come"
        deadline = self._ticked_at + limit.total_seconds()
        while time.monotonic() < deadline:
            ended = self._ticks[-1].poll() is not None
            todays = [page for path, page in self.todays_pages().items() if path not in besides]
            if todays:
                return Issue(True, todays[0], self._log())
            if ended:
                return Issue(False, "", f"the hour made no issue{self._log()}")
            time.sleep(POLL_SECONDS)
        return Issue(False, "", f"no issue of today's within {limit}{self._log()}")

    def issue_pages(self) -> dict[str, str]:
        archive = self._client.get(f"{self._base}/")
        if archive.status_code == 404 and self._issue is None:
            # No issue has come out yet, so there is no archive.
            return {}
        assert archive.status_code == 200, (archive.text, self._log())
        return {f"/{name}": self.shown_at(f"/{name}") for name in LOCAL_PAGE.findall(archive.text)}

    def todays_pages(self) -> dict[str, str]:
        pages = self.issue_pages()
        return {path: page for path, page in pages.items() if path.startswith(f"/{self._today}-")}

    def shown_at(self, path: str) -> str:
        page = self._client.get(f"{self._base}{path}")
        assert page.status_code == 200, (path, page.status_code, self._log())
        return page.text

    def _opened_in_the_browser(self, path: str) -> BrowserPage:
        """The issue in one browser throughout, since a local page's votes are kept in its storage
        (_promote_script.html.j2)."""
        if self._page is None:
            runtime = self._stack.enter_context(sync_playwright())
            # Whatever the page asks of another host is the fakes' to claim; the local server is
            # asked directly.
            browser = runtime.chromium.launch(
                executable_path=find_browser(None),
                proxy={"server": self._proxy, "bypass": "127.0.0.1"},
            )
            self._stack.callback(browser.close)
            self._page = browser.new_page(ignore_https_errors=True)
            self._page.on("pageerror", lambda error: self._page_errors.append(str(error)))
            self._page.set_default_timeout(PAGE_SECONDS * 1000)
        self._page.goto(f"{self._base}{path}")
        # Shown once the page's question to the server is answered (_probe_script.html.j2).
        self._page.locator(".vote-group").first.wait_for()
        return self._page

    def vote_down(self, path: str, item: dict) -> None:
        """The story's ↓, pressed."""
        page = self._opened_in_the_browser(path)
        group = page.locator(f"""[data-urls='{json.dumps([item["url"]])}']""").first
        group.locator('[data-vote="down"]').click()
        # Pressed once the server took the vote and the page kept it.
        group.locator('[data-vote="down"][aria-pressed="true"]').wait_for()
        self._votes[item["url"]] = "down"

    def opened(self, path: str) -> tuple[str, dict[str, str]]:
        pressed = self._opened_in_the_browser(path).eval_on_selector_all(
            '.vote-group [data-vote][aria-pressed="true"]',
            "pressed => pressed.map(b => [JSON.parse(b.closest('.vote-group').dataset.urls)[0], "
            "b.dataset.vote])",
        )
        return self.shown_at(path), dict(pressed)

    def assert_what_the_fakes_received(self) -> None:
        """What the fakes and the store hold after what this reader did: the feeds they added
        and removed, the addresses refused, each issue made and each vote."""
        # Every server stops first, so no request lands after the record is read.
        self._stack.close()
        assert self._page_errors == [], "a page's script failed"
        records = harness.read_records(self._dir)
        routes = json.loads((self._dir / "routes.json").read_text(encoding="utf-8"))
        assert_no_unclaimed(records)
        assert_route_counts(records, routes, self._expected_routes())
        made = [issue for issue in (self._issue, self._scheduled) if issue is not None]
        new = [item for run in self._runs for item in run]

        # The check asks for its answer uncompressed (feed_check.GuardedHttp); the run does not.
        reads = by_route(records, "feed_xml")
        checks = [r for r in reads if r["headers"].get("accept-encoding") == "identity"]
        polls = [r for r in reads if r not in checks]
        assert sorted(_asked(checks)) == sorted(("GET", feed.url, []) for feed in self._checked)
        assert sorted(_asked(polls)) == sorted(("GET", url, []) for url in self._polls.elements())
        assert all(check["seq"] < poll["seq"] for check in checks for poll in polls)
        refused = by_route(records, "web_page")
        assert sorted(_asked(refused)) == sorted(("GET", url, []) for url in self._refused)
        assert all(r["headers"].get("accept-encoding") == "identity" for r in refused)
        pages = by_route(records, "article_page")
        assert sorted(_asked(pages)) == sorted(("GET", item["url"], []) for item in new)
        assert all("cyris" in r["headers"]["user-agent"] for r in pages)
        embeds = by_route(records, "gemini_embed")
        # The embedder's probe as the first-issue step turns vote similarity on, then each run's.
        probe = [[EMBEDDING_PROBE_TEXT]] if self._issue is not None else []
        assert [sorted(call["embed"]) for call in embeds] == [
            sorted(titles) for titles in probe + self._embedded
        ]
        for call in embeds:
            assert (call["method"], call["path"], call["query"]) == (
                "POST",
                f"/v1beta/models/{EMBED_MODEL}:batchEmbedContents",
                [],
            )
            assert call["headers"]["x-goog-api-key"] == harness.GEMINI_KEY
            models = {q["model"] for q in json_body(call)["requests"]}
            assert models == {f"models/{EMBED_MODEL}"}

        stored = {r["key"]: json.loads(r["value"]) for r in self._rows("SELECT * FROM settings")}
        # Until the first-issue step turns it on, vote similarity is as the Model step left it.
        saved = SETTINGS | {"general.digest_schedule": self._hours}
        if self._issue is None:
            saved["vote_similarity.enabled"] = self._starting["vote_similarity.enabled"]
        assert stored == {key: saved[key] for key in REQUIRED_KEYS}
        sources = self._rows("SELECT name, url, type, config FROM sources")
        assert [(s["name"], s["url"], s["type"]) for s in sources] == [
            (self._names[feed.url], feed.url, "rss")
            for feed in self._added
            if feed not in self._removed
        ]
        assert all(json.loads(s["config"])["lane"] == "skim" for s in sources)
        runs = self._rows("SELECT status, period, dry_run FROM digest_runs")
        # A run that found nothing new ends with no issue.
        quiet = [{"status": "no_pending", "period": p, "dry_run": 0} for p in self._quiet]
        assert runs == [{"status": "ok", "period": i["period"], "dry_run": 0} for i in made] + quiet
        issues = self._rows("SELECT date, period FROM digests ORDER BY rowid")
        assert issues == [{"date": i["date"], "period": i["period"]} for i in made]
        articles = self._rows("SELECT url, source_name FROM stored_articles")
        assert sorted((a["url"], a["source_name"]) for a in articles) == sorted(
            (url, self._names[feed.url]) for url, (feed, _) in self._stored.items()
        )
        # A vote is the reader's own verdict, at once; no run stamps one.
        voted = self._rows("SELECT url, state FROM stored_articles WHERE triaged_at IS NOT NULL")
        assert {row["url"]: row["state"] for row in voted} == {
            url: {"down": "rejected"}[vote] for url, vote in self._votes.items()
        }

    def _expected_routes(self) -> dict[str, int]:
        return LOCAL_ROUTES | {
            "gemini_embed": int(self._issue is not None) + len(self._embedded),
            # Each feed checked in the wizard, then each poll.
            "feed_xml": len(self._checked) + self._polls.total(),
            "article_page": sum(len(run) for run in self._runs),
            # One read by the feed check that refused it.
            "web_page": len(self._refused),
        }

    def _rows(self, sql: str) -> list[dict]:
        return harness._rows(self._dir / harness.LOCAL_SQLITE_PATH, sql)


def _asked(records: list[dict]) -> list[tuple[str, str, list]]:
    """Each request as (method, URL without its query, query)."""
    return [(r["method"], f"https://{r['host']}{r['path']}", r["query"]) for r in records]


class CloudflareEditionStub:
    """Stub for the Cloudflare edition, a later milestone. It fails rather than skips: a
    skip would show a journey as run on an edition it never ran on."""

    def new_reader(self, run_dir: Path, web: list[Feed]):
        raise NotImplementedError("the Cloudflare edition's reader journeys are not built yet")


# The hosted edition's own config, and the two hosts it serves (its [vars], grade B).
HOSTED_CONFIG = harness.REPO / "wrangler.hosted.toml"
_HOSTED_VARS = tomllib.loads(HOSTED_CONFIG.read_text(encoding="utf-8"))["vars"]
READER_HOST = _HOSTED_VARS["CYRIS_STORE_HOSTED_READER_HOST"]
OPERATOR_HOST = _HOSTED_VARS["CYRIS_STORE_HOSTED_OPERATOR_HOST"]
READER_ORIGIN = f"https://{READER_HOST}"
# The reader the operator invites, and the sender of their sign-in mail.
READER_EMAIL = "reader@e2e.test"
OTHER_READER_EMAIL = "other-reader@e2e.test"
NEWCOMER_EMAIL = "newcomer@e2e.test"
# The landing page's waitlist form.
WAITLIST = f"https://{_HOSTED_VARS['CYRIS_HOSTED_LANDING_HOST']}/#waitlist"
MAIL_FROM = "signin@e2e.test"
# The sender of every issue mail, as the runtime prints a name with its address.
ISSUE_MAIL_FROM = '"{CYRIS_HOSTED_ISSUE_MAIL_FROM_NAME}" <{CYRIS_HOSTED_ISSUE_MAIL_FROM}>'.format(
    **_HOSTED_VARS
)
# The secrets the deploy sets (docs/hosted-tenants.md) that a sign-in and the wizard's Sources
# step read; none names a real account.
HOSTED_SECRETS = {
    "CYRIS_ACCESS_TEAM_DOMAIN": harness.ACCESS_TEAM,
    "CYRIS_ACCESS_AUD": harness.ACCESS_AUD,
    "CYRIS_HOSTED_OPERATORS": harness.OPERATOR,
    "CYRIS_HOSTED_MAIL_FROM": MAIL_FROM,
    # A run's model calls, which the Worker sends through the operator's AI Gateway
    # (CYRIS_HOSTED_AI_GATEWAY_ID, a var), and its embeddings, on the operator's Workers AI.
    "CLOUDFLARE_ACCOUNT_ID": harness.ACCOUNT_ID,
    "CLOUDFLARE_AIG_TOKEN": harness.AIG_TOKEN,
    "CLOUDFLARE_EMBEDDING_API_TOKEN": harness.WORKERS_AI_TOKEN,
}
# workers/app/src/hosted_session.js
SESSION_COOKIE = "__Host-reader_session"
# workers/app/src/hosted_flags.js `RUN_NO_INTERNET_FLAG`
RUN_NO_INTERNET = "run-no-internet"
# workers/app/src/hosted_flags.js `ISSUE_MAIL_FLAG`
ISSUE_MAIL = "issue-mail"
# workers/app/src/hosted_onboarding.js
FIRST_ISSUE = "/api/onboarding/first-issue"
# workers/app/src/hosted_inbox.js
INBOX = "/api/inbox"
# workers/app/src/tenant_db.js: the one registry object's name.
REGISTRY_NAME = "cyris:registry"
# workers/app/src/hosted_pages.js `ARCHIVE_PAGE`, and its link to each issue (index.html.j2).
ARCHIVE = "/issues"
ISSUE_LINK = re.compile(r'<a class="[^"]*\bdigest-link\b[^"]*" href="([^"]+)"')
# An issue and its page of every article, as a local archive links them, then as a hosted one does
# (workers/app/src/hosted_pages.js `storedPath`).
LOCAL_PAGE = re.compile(r'href="/?(\d{4}-\d{2}-\d{2}-[^"]+)"')
ISSUE_PAGE_LINK = re.compile(r'href="(/\d{8}-[^"]+)"')
VOTE_TOKEN = re.compile(r'<meta name="cyris-vote-token" content="([^"]+)"')
VOTES = re.compile(r'<meta name="cyris-votes" content="([^"]*)">')
VIEW = re.compile(r'<meta name="cyris-view" content="[^"]*">')
# Its mail names the minute the page was served (workers/app/src/hosted_feedback.js).
FEEDBACK = re.compile(r'<a class="label feedback-link" href="[^"]*">')
FORM_TOKEN = re.compile(r'<meta name="cyris-form-token" content="([^"]+)">')
# What wrangler prints when the Worker's send_email binding is called: the local runtime sends no
# mail, and writes each part to a file instead (miniflare's email plugin).
SENT_MAIL = re.compile(
    r"send_email binding called with MessageBuilder:\nFrom: (?P<sender>.*)\nTo: (?P<to>.*)\n"
    r"Subject: (?P<subject>.*)\n\nText: (?P<text>\S+)\n(?:HTML: (?P<html>\S+)\n)?"
)
MAIL_SECONDS = 10
# How long a link a reader asks for works (workers/app/src/hosted_session.js `SIGN_IN_TTL_MS`).
LINK_MINUTES = "15"
# How long a deletion waits (docs/decisions/0061-*.md), held here so that a change of it is seen.
GRACE_DAYS = 14
# How long a run may take to end once its issue is out.
RUN_END_SECONDS = 60
# What a tenant its reader's first sign-in made starts with: every starting value with the
# operator's seed over them, less the hours and zone, which onboarding sets
# (workers/app/src/hosted_seed.js `startSettings`).
_SEED = json.loads((harness.REPO / "workers/app/src/hosted_seed.json").read_text(encoding="utf-8"))
HOSTED_START = {
    key: value
    for key, value in (STARTING_VALUES | _SEED["settings"]).items()
    if key not in ("general.digest_schedule", "general.timezone")
}
# Every route the fakes serve, none of which a hosted reader reaches unless `_expected_routes`
# sets it.
HOSTED_ROUTES = dict.fromkeys(LOCAL_ROUTES, 0)
# The model every tenant's run calls (workers/app/src/hosted_settings_policy.json).
HOSTED_MODEL = json.loads(
    (harness.REPO / "workers/app/src/hosted_settings_policy.json").read_text(encoding="utf-8")
)["model"]


def sign_in(
    request: Callable[..., httpx.Response], link: str, log: Callable[[], str] = lambda: ""
) -> str:
    """A sign-in link, opened and confirmed (`_confirmed`). Answers the session cookie."""
    return _confirmed(request, link, log)[0]


def _confirmed(
    request: Callable[..., httpx.Response], link: str, log: Callable[[], str] = lambda: ""
) -> tuple[str, str]:
    """A sign-in link, opened and confirmed as its page does: the page, its look-up of the
    address, then the press that spends the link. `request` asks the reader host, and `log` is
    what a failure prints. Answers the session cookie and where the reader lands."""
    address, _, token = link.removeprefix(READER_ORIGIN).partition("#")
    page = request("GET", address)
    assert page.status_code == 200, log()
    looked = request(
        "POST",
        "/login/confirm",
        data={"token": token, "lookup": "1"},
        headers={"Origin": READER_ORIGIN},
    )
    assert looked.status_code == 200, (looked.status_code, looked.text, log())
    looked.json()
    confirmed = request(
        "POST",
        "/login/confirm",
        data={"token": token} | _returns_to(page.text),
        headers={"Origin": READER_ORIGIN},
    )
    assert confirmed.status_code == 303, (confirmed.status_code, confirmed.text, log())
    session = confirmed.cookies.get(SESSION_COOKIE)
    assert session, confirmed.headers
    landed = confirmed.headers["location"].removeprefix(READER_ORIGIN)
    return f"{SESSION_COOKIE}={session}", landed


def _returns_to(page: str) -> dict[str, str]:
    """The field of a sign-in form that holds the page to return to, when it has one."""
    held = re.search(r'name="next" type="hidden" value="([^"]*)"', page)
    return {"next": html.unescape(held[1])} if held else {}


def _mailed_link(mail: Mail) -> str:
    link = re.search(rf"{re.escape(READER_ORIGIN)}/login/confirm(?:\?[^#\s]+)?#\S+", mail.text)
    assert link, mail.text
    return link[0]


def open_onboarding(
    request: Callable[..., httpx.Response], session: str, log: Callable[[], str] = lambda: ""
) -> str:
    """Where a sign-in sends a new reader: the wizard, by the redirects the Worker answers.
    Answers its page."""
    path = "/"
    while (page := request("GET", path, headers={"Cookie": session})).is_redirect:
        path = page.headers["location"].removeprefix(READER_ORIGIN)
    assert (page.status_code, path) == (200, "/onboarding"), (path, page.text, log())
    return page.text


@dataclass(frozen=True)
class Told:
    """What the sign-in page answers an ask for a link: its text, and the headers but the time."""

    page: str
    headers: dict[str, str]


@dataclass(frozen=True)
class Mail:
    sender: str
    to: str
    subject: str
    text: str
    html: str


@dataclass(frozen=True)
class Paused:
    """What a reader is shown once they asked for their account's deletion, and the day it names."""

    page: str
    deleted_from: str
    offers_to_cancel: bool


@dataclass(frozen=True)
class Verification:
    """Gmail's request to confirm a forwarding address, its words invented: the code and the link
    a reader confirms with."""

    sender: str
    subject: str
    code: str
    link: str

    @property
    def marks(self) -> tuple[str, ...]:
        """What a page that shows this mail would hold."""
        return self.sender, self.code, self.link


# workers/app/src/hosted_mcp.js `MCP_PATH`, and a protocol revision it serves without `_meta`.
MCP = "/mcp"
MCP_VERSION = "2025-11-25"
# The connecting tool's own callback, which nothing fetches: the test reads the code off the
# redirect to it, as the tool's page there would.
TOOL_CALLBACK = "https://ai-tool.e2e.test/callback"
CONSENT_HANDLE = re.compile(r'name="handle" value="([^"]+)"')
CONSENT_FORM = re.compile(r'name="form" value="([^"]+)"')
ISSUE_URL_LINE = re.compile(rf"^issue_url: {re.escape(READER_ORIGIN)}(/\S+)$", re.MULTILINE)


class HostedAiTool:
    """An AI tool as an MCP client: it learns where to ask from the endpoint's own refusal,
    registers itself, and holds the tokens the reader's consent gives it (RFC 9728, 8414, 7591)."""

    def __init__(
        self,
        request: Callable[..., httpx.Response],
        log: Callable[[], str],
        added: Callable[[Feed], None],
    ) -> None:
        self._request = request
        self._log = log
        self._added = added
        self._access = self._refresh = ""
        refused = self._ask("tools/list")
        assert refused.status_code == 401, (refused.text, log())
        metadata = re.search(r'resource_metadata="([^"]+)"', refused.headers["www-authenticate"])
        assert metadata, refused.headers
        resource = self._json(self._request("GET", self._path(metadata[1])))
        self._resource = resource["resource"]
        [issuer] = resource["authorization_servers"]
        assert issuer == READER_ORIGIN
        self._server = self._json(self._request("GET", "/.well-known/oauth-authorization-server"))
        registered = self._json(
            self._request(
                "POST",
                self._path(self._server["registration_endpoint"]),
                json={
                    "client_name": "E2E tool",
                    "redirect_uris": [TOOL_CALLBACK],
                    "token_endpoint_auth_method": "none",
                },
            ),
            status=201,
        )
        self._client_id = registered["client_id"]
        self._verifier = secrets.token_urlsafe(48)
        self._state = secrets.token_urlsafe(16)

    def _path(self, url: str) -> str:
        assert url.startswith(f"{READER_ORIGIN}/"), url
        return url.removeprefix(READER_ORIGIN)

    def _json(self, response: httpx.Response, status: int = 200) -> dict:
        assert response.status_code == status, (
            response.status_code,
            response.url,
            response.text,
            self._log(),
        )
        return response.json()

    def consent_page(self) -> str:
        """The page of Cyris it sends its reader to."""
        digest = hashlib.sha256(self._verifier.encode()).digest()
        query = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": TOOL_CALLBACK,
            "scope": "mcp",
            "state": self._state,
            "code_challenge": urlsafe_b64encode(digest).decode().rstrip("="),
            "code_challenge_method": "S256",
            "resource": self._resource,
        }
        return f"{self._path(self._server['authorization_endpoint'])}?{urlencode(query)}"

    def is_called_back(self, url: str) -> None:
        answer = dict(parse_qsl(urlsplit(url).query))
        assert url.startswith(f"{TOOL_CALLBACK}?"), url
        assert answer["state"] == self._state
        tokens = self._json(
            self._token(
                grant_type="authorization_code",
                code=answer["code"],
                redirect_uri=TOOL_CALLBACK,
                code_verifier=self._verifier,
            )
        )
        self._access, self._refresh = tokens["access_token"], tokens["refresh_token"]

    def _token(self, **asked: str) -> httpx.Response:
        return self._request(
            "POST",
            self._path(self._server["token_endpoint"]),
            data={"client_id": self._client_id, "resource": self._resource} | asked,
        )

    def _ask(self, method: str, **params: object) -> httpx.Response:
        return self._request(
            "POST",
            MCP,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            headers={"MCP-Protocol-Version": MCP_VERSION}
            | ({"Authorization": f"Bearer {self._access}"} if self._access else {}),
        )

    def _call(self, name: str, **arguments: object) -> str:
        asked = self._ask("tools/call", name=name, arguments=arguments)
        result = self._json(asked)["result"]
        assert not result["isError"], (result, self._log())
        [content] = result["content"]
        return content["text"]

    def latest_issue(self) -> tuple[str, str]:
        text = self._call("get_digest")
        link = ISSUE_URL_LINE.search(text)
        assert link, text
        return text, link[1]

    def add_feed(self, feed: Feed) -> None:
        self._call("add_sources", feeds=[{"url": feed.url}])
        self._added(feed)

    def is_shut_out(self) -> bool:
        """Whether the tools that read the digest and its sources are refused, and a new token."""
        reads = [
            self._ask("tools/call", name="get_digest", arguments={}),
            self._ask("tools/call", name="search_articles", arguments={"query": "article"}),
            self._ask("tools/call", name="list_sources", arguments={}),
        ]
        renewed = self._token(grant_type="refresh_token", refresh_token=self._refresh)
        return [r.status_code for r in reads] == [401, 401, 401] and (
            renewed.status_code,
            renewed.json().get("error"),
        ) == (400, "invalid_grant")


# The browser door's files, under the run directory: a second mitmdump beside the fakes'.
DOOR_DIR = "door"
CONNECTIONS = "connections.jsonl"


@contextmanager
def browser_door(door_dir: Path, front: str) -> Iterator[tuple[str, Path]]:
    """The door in front of the Worker at `front`; yields (proxy URL, CA file)."""
    door_dir.mkdir()
    address = urlsplit(front)
    script = door_dir / "script.json"
    script.write_text(
        json.dumps(
            {
                "ready": str(door_dir / "proxy.ready"),
                "reader_host": READER_HOST,
                "front": [address.hostname, address.port],
                "connections": str(door_dir / CONNECTIONS),
            }
        ),
        encoding="utf-8",
    )
    with harness._proxy(door_dir, script, addon=Path(door.__file__)) as proxy:
        yield proxy


class HostedEdition:
    """The hosted Worker, `cyris-hosted` (wrangler.hosted.toml), on wrangler's test harness:
    workerd with its Durable Objects, KV, R2 and mail as the local runtime has them. The reader
    is one the operator invited, signed in through the mailed link. Its run container is the
    image built from the repo, on Docker, and starts with no internet of its own: the operator
    turns the flag for that on for the reader's tenant (ADR-0118), so all a run reaches goes
    through the Worker, and through the proxy. Every hosted journey runs in this one
    environment, its image built whether or not the journey starts a run."""

    @contextmanager
    def new_reader(
        self, run_dir: Path, web: list[Feed | Page | Newsletter]
    ) -> Iterator[HostedReader]:
        with ExitStack() as stack:
            yield HostedReader(run_dir, web, stack)


class HostedReader:
    def __init__(
        self, run_dir: Path, web: list[Feed | Page | Newsletter], stack: ExitStack
    ) -> None:
        self._dir = run_dir
        self._stack = stack
        scenario = harness.Scenario(
            settings={},
            sources=[],
            rss_rows=[],
            newsletters=[],
            llm=_model_answers(
                [feed for feed in web if isinstance(feed, Feed)],
                [mail for mail in web if isinstance(mail, Newsletter)],
            ),
            feeds={feed.url: list(feed.items) for feed in web if isinstance(feed, Feed)},
            web_pages={page.url: page.html for page in web if isinstance(page, Page)},
        )
        proxy_url, ca_file = stack.enter_context(harness.fakes(run_dir, scenario))
        doors = stack.enter_context(
            harness.worker_edition(
                run_dir,
                HOSTED_CONFIG,
                HOSTED_SECRETS,
                proxy_url,
                ca_file,
                containers=True,
                flagship=True,
            )
        )
        self._base, self._store, self._flags = doors["url"], doors["store"], doors["flags"]
        self._tick, self._post = doors["tick"], doors["post"]
        self._client = stack.enter_context(harness.local_client())
        # Every reader on this service, in the order they joined.
        self._readers: list[HostedReader] = []
        self._join(READER_EMAIL)

    def another_reader(self) -> HostedReader:
        other = copy.copy(self)
        other._join(OTHER_READER_EMAIL)
        return other

    def _join(self, email: str) -> None:
        """Invited at `email`, signed in, and through the wizard's basics."""
        self._readers.append(self)
        self._email = email
        self._refused: list[str] = []
        self._added: list[Feed] = []
        self._removed: list[Feed] = []
        self._checked: list[dict] = []
        # What no run has read yet, each run's own share of it, and how often each feed was read.
        self._unread: list[dict] = []
        self._runs: list[list[dict]] = []
        self._feed_reads: Counter[str] = Counter()
        self._senders: dict[str, str] = {}
        # The votes no run has applied yet, and those one has.
        self._queued_votes: dict[str, str] = {}
        self._applied_votes: dict[str, str] = {}
        # What a run with votes to go by embeds: the stories voted on, then its own new ones.
        self._embedded: list[list[str]] = []
        self._issue: dict | None = None
        self._started_at: float | None = None
        # The issue the tick makes, by its date and period.
        self._scheduled: dict | None = None
        # The period of each hour that made no issue, for having nothing new.
        self._quiet: list[str] = []
        self._today: date | None = None
        self._ticked_at: float | None = None
        self._by_mail = False
        self._verification: Verification | None = None
        # The mails from the sign-in's sender they were due after the invitation: each sign-in link
        # they asked for, and the two of a deletion.
        self._mails_due = 0
        self._deleted = False
        self._mail = self._invited()
        self._session = self._signed_in()
        self._tenant = self._closed_runs()
        self._form = self._onboarding()
        self._answer_the_basics()

    def _request(
        self, method: str, path: str, *, host: str = READER_HOST, **kwargs
    ) -> httpx.Response:
        headers = {"Host": host, **kwargs.pop("headers", {})}
        return self._client.request(method, f"{self._base}{path}", headers=headers, **kwargs)

    def _write(self, path: str, body: object, *, method: str = "POST") -> httpx.Response:
        """A write as the wizard's `post` sends it: same-origin, with the page's form token."""
        return self._request(
            method,
            path,
            json=body,
            headers={
                "Cookie": self._session,
                "Origin": READER_ORIGIN,
                "X-Cyris-Form-Token": self._form,
            },
        )

    def _ok(self, response: httpx.Response) -> dict:
        request = response.request
        assert response.status_code == 200, (
            request.method,
            request.url.path,
            response.text,
            self._log(),
        )
        return response.json()

    def _log(self) -> str:
        worker = (self._dir / "worker.log").read_text(encoding="utf-8", errors="replace")
        proxy = (self._dir / "proxy.log").read_text(encoding="utf-8", errors="replace")
        return f"\n--- worker (tail) ---\n{worker[-6000:]}\n--- proxy (tail) ---\n{proxy[-3000:]}"

    def _invited(self) -> Mail:
        """The operator invites the reader from the operator host, signed in through Access
        (docs/hosted-tenants.md), and the Worker mails them their first link."""
        answer = self._operator_posts("/hosted/invite", json={"email": self._email})
        assert answer["mail"]["sent"], answer
        return self._sign_in_mail()

    def _operator_posts(self, path: str, **kwargs) -> dict:
        token = (self._dir / "access.jwt").read_text(encoding="utf-8")
        headers = {"Cf-Access-Jwt-Assertion": token}
        return self._ok(self._request("POST", path, host=OPERATOR_HOST, headers=headers, **kwargs))

    def _sign_in_mail(self) -> Mail:
        """The latest mail this reader was due from the sign-in's sender."""
        # The binding writes the mail's parts and prints where: they are read now, since the
        # runtime deletes them when it stops.
        deadline = time.monotonic() + MAIL_SECONDS
        while not (sent := self._sent_mail(MAIL_FROM, after=self._mails_due)):
            assert time.monotonic() < deadline, f"no sign-in mail was sent{self._log()}"
            time.sleep(0.1)
        return sent

    def _sent_mail(self, sender: str, *, after: int = 0) -> Mail | None:
        """The first mail from `sender` to this reader past the `after` earlier ones."""
        printed = SENT_MAIL.finditer((self._dir / "worker.log").read_text("utf-8"))
        theirs = [s for s in printed if (s["sender"], s["to"]) == (sender, self._email)]
        if len(theirs) <= after:
            return None
        sent = theirs[after]
        return Mail(
            sender=sent["sender"],
            to=sent["to"],
            subject=sent["subject"],
            text=Path(sent["text"]).read_text(encoding="utf-8"),
            html=Path(sent["html"]).read_text(encoding="utf-8") if sent["html"] else "",
        )

    def _signed_in(self) -> str:
        """The mail's link, opened and confirmed. Answers the session cookie."""
        return sign_in(self._request, _mailed_link(self._mail), self._log)

    def sign_out(self) -> None:
        """Sign out of the site bar, and the button of the page it opens (hosted_login.js). The
        browser drops the cookie; it is kept here, to see that it opens nothing any more."""
        archive = self._get_page(ARCHIVE)
        assert 'class="label signout-link" href="/logout"' in archive, archive
        self._opens_its_controls(archive)
        assert '<form method="post" action="/logout">' in self._get_page("/logout")
        headers = {"Cookie": self._session, "Origin": READER_ORIGIN}
        answer = self._request("POST", "/logout", headers=headers)
        assert (answer.status_code, answer.headers["location"]) == (303, "/login"), self._log()
        assert f"{SESSION_COOKIE}=;" in answer.headers["set-cookie"], answer.headers

    def _get_page(self, path: str) -> str:
        page = self._request("GET", path, headers={"Cookie": self._session})
        assert page.status_code == 200, (path, page.text, self._log())
        return page.text

    def sent_to(self, path: str) -> str:
        answer = self._request("GET", path, headers={"Cookie": self._session})
        assert answer.is_redirect, (path, answer.status_code, self._log())
        return answer.headers["location"].removeprefix(READER_ORIGIN)

    def sign_in_page(self, path: str = "/login") -> str:
        page = self._request("GET", path)
        assert page.status_code == 200, (page.text, self._log())
        return page.text

    def _asks_for_a_link(self, email: str, path: str) -> Told:
        """The form of the sign-in page at `path`, sent."""
        form = {"email": email} | _returns_to(self.sign_in_page(path))
        headers = {"Origin": READER_ORIGIN}
        answer = self._request("POST", "/login", data=form, headers=headers)
        assert answer.status_code == 200, (answer.text, self._log())
        set_by_the_page = {k: v for k, v in answer.headers.items() if k != "date"}
        return Told(answer.text, set_by_the_page)

    def ask_for_a_link(self, path: str = "/login") -> Told:
        answer = self._asks_for_a_link(self._email, path)
        self._mails_due += 1
        asked = self._sign_in_mail()
        t = translator(UI_LANGUAGE)
        assert asked.subject == t("sign_in.mail_subject"), asked
        assert _mailed_link(asked) in asked.html, asked
        self._link_mail = asked
        return answer

    def someone_new_asks_for_a_link(self) -> Told:
        return self._asks_for_a_link(NEWCOMER_EMAIL, "/login")

    def open_the_mailed_link(self) -> str:
        link = _mailed_link(self._link_mail)
        self._session, landed = _confirmed(self._request, link, self._log)
        return landed

    def mailed_a_link(self) -> list[str]:
        sent = SENT_MAIL.finditer((self._dir / "worker.log").read_text("utf-8"))
        subject = translator(UI_LANGUAGE)("sign_in.mail_subject")
        return [
            mail["to"] for mail in sent if (mail["sender"], mail["subject"]) == (MAIL_FROM, subject)
        ]

    def ask_for_a_link_in_vain(self) -> Told:
        return self._asks_for_a_link(self._email, "/login")

    def delete_account(self) -> None:
        """Settings' Delete account and Send confirmation mail, then the mail's link. The browser
        is still signed in, so the link opens on the settings page (ADR-0061), where the press
        posts its token (settings.js)."""
        self._wait_for_its_run()
        # Their own senders know it, whatever the pages show meanwhile.
        self._address = self._get(INBOX)["address"]
        self._ok(self._write("/api/account/link", {"purpose": "delete"}))
        self._mails_due += 1
        mail = self._sign_in_mail()
        assert mail.subject == translator(UI_LANGUAGE)("account_mail.delete_subject"), mail
        link = re.search(
            rf"{re.escape(READER_ORIGIN)}(/account/confirm\S*)#delete\.(\S+)", mail.text
        )
        assert link, mail.text
        assert self.sent_to(link[1]) == "/settings"
        assert 'id="delete-link-panel"' in self._get_page("/settings")
        # As settings.js `spend` sends it, with no form token.
        pressed = self._ok(
            self._request(
                "POST",
                "/account/delete",
                params={"lang": UI_LANGUAGE},
                json={"token": link[2]},
                headers={"Cookie": self._session, "Origin": READER_ORIGIN},
            )
        )
        assert pressed["reload"], pressed
        # Sent after the answer, so waited for: the next mail is then the one after it.
        self._mails_due += 1
        self._paused_mail = self._sign_in_mail()

    def paused_at(self, path: str) -> Paused:
        """The one page every address of theirs shows while the deletion waits
        (workers/app/src/hosted_account.js `pendingPage`)."""
        page = self._get_page(path)
        t = translator(UI_LANGUAGE)
        assert t("account.pending_title") in page, page
        # The day it was asked for, then the day it is due.
        _, due = re.findall(r"\d{4}-\d{2}-\d{2}", page.partition(t("account.paused_label"))[0])
        cancel = re.search(
            r'<form method="post" action="/account/cancel">.*?<button[^>]*>([^<]+)</button>', page
        )
        return Paused(page, due, cancel is not None and cancel[1] == t("account.cancel"))

    def mailed_that_it_is_paused(self) -> Mail:
        return self._paused_mail

    def days_a_deletion_asked_for_now_is_due(self) -> set[str]:
        """In the reader's zone; two, should its day have turned since the press."""
        due = datetime.now(ZoneInfo(LANGUAGE["general.timezone"])) + timedelta(days=GRACE_DAYS)
        return {f"{day:%Y-%m-%d}" for day in (due, due - timedelta(minutes=5))}

    def deletion_day_comes(self) -> None:
        """The tick goes by the real clock, so the day is brought to it: the registry's own row is
        made due, in its own shape, which it compares as text, and the tick then deletes the
        account as it does on the day."""
        self._deletion_is_due(datetime.now(UTC) - timedelta(minutes=1))
        self._deleted = True
        for other in self._readers:
            if not other._deleted:
                other._wait_for_its_run()
                # So the tick makes no issue of theirs, should their own hour have just begun.
                other.choose_an_hour_to_come()
                other._are_polled()
        self._ticks()

    def _deletion_is_due(self, at: datetime) -> None:
        due = at.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        self._rows(
            "REGISTRY",
            REGISTRY_NAME,
            f"UPDATE tenants SET deletion_due_at = '{due}' WHERE id = '{self._tenant}'",
        )

    def deletion_is_near(self, left: timedelta) -> str:
        """As `deletion_day_comes`, the registry's own row brought near, and the tick after it. The
        tick before, with a day more to go, mails nothing."""
        self._deletion_is_due(datetime.now(UTC) + left + timedelta(days=1))
        self._ticks()
        due = datetime.now(UTC) + left - timedelta(minutes=1)
        self._deletion_is_due(due)
        self._ticks()
        return f"{due.astimezone(ZoneInfo(LANGUAGE['general.timezone'])):%Y-%m-%d}"

    def reminded_once(self) -> Mail:
        # The next mail after the one that said it was paused.
        self._mails_due += 1
        reminder = self._sign_in_mail()
        # A second would be one too many for `assert_what_the_fakes_received`.
        self._ticks()
        return reminder

    def hour_comes_while_paused(self, newsletter: Newsletter) -> None:
        self._deliver(self._address, newsletter.sender, newsletter.subject, newsletter.text)
        # No feed is read, and no run starts.
        self._ticks()

    def cancel_deletion(self, page: str) -> None:
        """Cancel deletion on `page`, which opens Settings with its notice."""
        # Without it the browser names no origin, and the press is refused.
        assert '<meta name="referrer" content="same-origin">' in page, page
        form = re.search(
            r'<form method="post" action="(/account/cancel)">'
            r'<input type="hidden" name="form_token" value="([^"]+)">',
            page,
        )
        assert form, page
        pressed = self._request(
            "POST",
            form[1],
            data={"form_token": form[2]},
            headers={"Cookie": self._session, "Origin": READER_ORIGIN},
        )
        assert pressed.status_code == 303, (pressed.text, self._log())
        assert pressed.headers["location"] == "/settings#cancelled", pressed.headers
        self._get_page("/settings")
        # The address their senders know is theirs still.
        assert self._get(INBOX)["address"] == self._address
        # Should the paused hour have started a run after all, its issue is in the archive by now.
        self._wait_for_its_run()

    def every_place_is_taken(self) -> None:
        places = len(self._readers)
        answer = self._operator_posts("/hosted/sign-up", params={"cap": places})
        assert answer == {"cap": places, "tenants": places, "open": True, "full": True}

    def _closed_runs(self) -> str:
        """The operator turns the flag that closes a run's container on for the new reader's
        tenant (ADR-0118), as a dashboard rule naming the tenant does. Answers the tenant."""
        members = self._rows("REGISTRY", REGISTRY_NAME, "SELECT email, tenant_id FROM members")
        [tenant] = [row["tenant_id"] for row in members if row["email"] == self._email]
        answer = self._client.post(self._flags, json={"key": RUN_NO_INTERNET, "tenantId": tenant})
        assert answer.status_code == 200, (answer.text, self._log())
        return tenant

    def _onboarding(self) -> str:
        """The wizard the link sends a new reader to. Answers the form token its page carries."""
        page = open_onboarding(self._request, self._session, self._log)
        form = FORM_TOKEN.search(page)
        assert form, page
        return form[1]

    def _answer_the_basics(self) -> None:
        """The wizard's one step before Sources on this edition, as its `saveBasics` sends it:
        the language and timezone, then the hours the tenant may hold."""
        self._limits = self._ok(
            self._request("GET", "/api/settings", headers={"Cookie": self._session})
        )["limits"]
        self._hours = HOURS[: self._limits["digest_times_max"]]
        self._ok(self._write("/api/settings/values", {"values": LANGUAGE}))
        self._ok(self._write("/api/settings/schedule", {"times": self._hours}))

    def sources(self) -> list[str]:
        answer = self._ok(self._request("GET", "/api/sources", headers={"Cookie": self._session}))
        return [source["name"] for source in answer["sources"]]

    def _get(self, path: str) -> dict:
        return self._ok(self._request("GET", path, headers={"Cookie": self._session}))

    def add_feed(self, feed: Feed) -> None:
        """The Sources step's own feed: its address checked, then saved under the name and
        address the check answered, as the wizard's `addOwnFeed` and `saveSources` send them.
        Once a run has been started the wizard is done, and a feed is added in Settings."""
        if self._runs:
            self._add_in_settings(feed)
            return
        checked = self._ok(
            self._write("/api/onboarding/feed-check", {"url": feed.url, "taken": []})
        )
        self._ok(
            self._write(
                "/api/sources", {"name": checked["name"], "url": checked["url"], "tags": []}
            )
        )
        self._checked.append(checked)
        # Read by its check and by the save.
        self._is_added(feed, reads=2)

    def _add_in_settings(self, feed: Feed) -> None:
        """Settings' Add source, as settings.js `saveSource` sends it."""
        named = {"name": urlsplit(feed.url).hostname, "url": feed.url}
        typed = {"type": "rss", "lane": "skim", "email_match": None, "homepage": None, "tags": []}
        self._ok(self._write("/api/sources", named | typed))
        self._checked.append(named)
        # Read by the save alone.
        self._is_added(feed, reads=1)

    def remove_feed(self, feed: Feed) -> None:
        """Settings' Retire on the feed, pressed twice (settings.js)."""
        name = urlsplit(feed.url).hostname
        self._ok(self._write(f"/api/sources/{name}", None, method="DELETE"))
        self._removed.append(feed)
        self._unread = [item for item in self._unread if item not in feed.items]

    def _is_added(self, feed: Feed, reads: int) -> None:
        self._added.append(feed)
        self._unread += feed.items
        self._feed_reads[feed.url] += reads

    def add_address(self, url: str) -> str:
        """The Sources step's own feed before Next, with nothing listed yet: the feed check, and
        the line the wizard's `addOwnFeed` then shows, the check's `error` for a refusal."""
        answer = self._write("/api/onboarding/feed-check", {"url": url, "taken": []}).json()
        if answer["ok"]:
            return translator(UI_LANGUAGE)("onboarding.own_added", name=answer["name"])
        self._refused.append(url)
        return answer["error"]

    def told_no_feed(self, url: str) -> str:
        """The hosted check fetches the address itself and refuses a body that is no feed
        (workers/app/src/hosted_feed_check.js)."""
        return translator(UI_LANGUAGE)("hosted_settings.refused_url_not_feed")

    def start_first_issue(self) -> None:
        """The hosted first-issue step's Start (onboarding_first_issue.js `start`): the route,
        vote similarity on as the settings it read hold it, then the run for the route's key."""
        issue = self._get(FIRST_ISSUE)
        assert issue["sources"] and not issue["made"], issue
        held = self._get("/api/settings")
        values = held["values"]
        if values["vote_similarity.enabled"] is not True:
            # onboarding.js `turnOnVoteSimilarity`: each key as stored, else its starting value.
            stored = {**held["starting"], **{k: v for k, v in values.items() if v is not None}}
            self._ok(
                self._write(
                    "/api/settings/vote-similarity",
                    {
                        "enabled": True,
                        "provider": stored["vote_similarity.provider"],
                        "model": stored["vote_similarity.model"] or "",
                        "max_seeds": stored["vote_similarity.max_seeds"],
                    },
                )
            )
        self._issue = issue
        self._started_at = time.monotonic()
        self._a_run_starts()
        started = self._request(
            "POST",
            f"/run?period={issue['period']}&date={issue['date']}",
            headers={
                "Cookie": self._session,
                "Origin": READER_ORIGIN,
                "X-Cyris-Form-Token": self._form,
            },
        )
        assert started.status_code == 202, (started.text, self._log())

    def first_issue_within(self, limit: timedelta) -> Issue:
        """The quiet page's wait: the first-issue route until the site shows an issue made by a
        run newer than Start's, then the page the route names, as the wizard opens it."""
        assert self._issue is not None and self._started_at is not None, "no first issue started"
        after = (self._issue["run"] or {}).get("id", 0)
        deadline = self._started_at + limit.total_seconds()
        while time.monotonic() < deadline:
            data = self._get(FIRST_ISSUE)
            run = data["run"] if data["run"] and data["run"]["id"] > after else None
            if data["made"] and run and run["status"] == "ok":
                path = urlsplit(run["digest_url"] or "/").path
                page = self._request("GET", path, headers={"Cookie": self._session})
                ready = page.status_code == 200 and page.headers["content-type"].startswith(
                    "text/html"
                )
                return Issue(ready, page.text if ready else "", self._log())
            if run and not (data["queue"] or {}).get("live"):
                return Issue(False, "", f"the run ended as {run}{self._log()}")
            if data["start"] and data["start"]["error"]:
                return Issue(False, "", f"no run started: {data['start']}{self._log()}")
            time.sleep(POLL_SECONDS)
        return Issue(False, "", f"no run ended within {limit}{self._log()}")

    def _a_run_starts(self) -> None:
        """Its poll reads each feed they have, and its run what no run has read yet."""
        self._are_polled()
        self._runs.append(self._unread)
        self._unread = []
        self._applied_votes |= self._queued_votes
        self._queued_votes = {}
        if self._applied_votes:
            read = [item for run in self._runs for item in run]
            voted = [item["title"] for item in read if item["url"] in self._applied_votes]
            self._embedded += [voted, [item["title"] for item in self._runs[-1]]]

    def _are_polled(self) -> None:
        self._feed_reads.update(feed.url for feed in self._added if feed not in self._removed)

    def an_hour_passes(self) -> None:
        """A tick at an hour that is not theirs, which polls their feeds and queues no run."""
        # Their last issue is in the archive before its run has ended.
        self._wait_for_its_run()
        self._are_polled()
        self._ticks()
        assert not (self._get(FIRST_ISSUE)["queue"] or {}).get("live"), self._log()

    def choose_an_hour_to_come(self) -> None:
        """The day's last hour, which ZONE keeps from having begun: a first issue started before it
        takes yesterday's date (first_issue_key.js), so today's is still to come."""
        self._hours = ["23:00"]
        self._ok(self._write("/api/settings/schedule", {"times": self._hours}))

    def choose_this_hour(self) -> None:
        """The schedule's own route, with the hour it now is in the reader's zone: the tick goes by
        the real clock."""
        now = _this_hour()
        self._hours = [f"{now:%H}:00"]
        self._today = now.date()
        self._ok(self._write("/api/settings/schedule", {"times": self._hours}))

    def an_hour_since_their_issue(self) -> None:
        # Their issue is in the archive before its run has ended.
        self._wait_for_its_run()
        for sql in AN_HOUR_EARLIER:
            self._rows("TENANT_DB", self._tenant, sql)

    def hour_comes(self) -> None:
        """The Cron Trigger's hourly tick, which has queued the run by the time it answers."""
        if self._hours != [f"{_this_hour():%H}:00"]:
            # The hour turned since it was chosen.
            self.choose_this_hour()
        self._ticked_at = time.monotonic()
        self._a_run_starts()
        self._ticks()
        period = _next_period(self._issue, self._today)
        if self._runs[-1]:
            self._scheduled = {"date": self._today.isoformat(), "period": period}
        else:
            self._quiet.append(period)

    def hour_is_over(self) -> None:
        # The whole of a run, since it makes no issue to wait for first.
        self._wait_for_its_run(FIRST_ISSUE_LIMIT.total_seconds())

    def _ticks(self) -> None:
        answer = self._client.post(self._tick)
        assert (answer.status_code, answer.json()["outcome"]) == (200, "ok"), (
            answer.text,
            self._log(),
        )

    def todays_issue_within(self, limit: timedelta, besides: Collection[str] = ()) -> Issue:
        """The archive, until it links an issue of today's, then that issue opened from it. It gives
        up early once no run of the reader's is under way, as the wizard's own wait does."""
        assert self._ticked_at is not None, "the hour has not come"
        deadline = self._ticked_at + limit.total_seconds()
        while time.monotonic() < deadline:
            # The queue first: a run that ends between the two reads has its issue in the archive.
            live = (self._get(FIRST_ISSUE)["queue"] or {}).get("live")
            archive = self._request("GET", ARCHIVE, headers={"Cookie": self._session})
            listed = ISSUE_LINK.findall(archive.text) if archive.status_code == 200 else []
            today = f"/{self._today:%Y%m%d}-"
            todays = [path for path in listed if path.startswith(today) and path not in besides]
            if todays:
                page = self._request("GET", todays[0], headers={"Cookie": self._session})
                # A run publishes the archive first, so an issue it links may not be there yet.
                if page.status_code == 200:
                    return Issue(True, page.text, self._log())
            if not live:
                return Issue(False, "", f"no run is under way; listed: {listed}{self._log()}")
            time.sleep(POLL_SECONDS)
        return Issue(False, "", f"no issue of today's within {limit}{self._log()}")

    def get_issues_by_mail(self) -> None:
        """The operator's flag for this reader's tenant (ADR-0126)."""
        answer = self._client.post(self._flags, json={"key": ISSUE_MAIL, "tenantId": self._tenant})
        assert answer.status_code == 200, (answer.text, self._log())
        self._by_mail = True

    def mailed_issue_within(self, limit: timedelta) -> Mail:
        """The reader's inbox, until the last issue made is in it. It gives up early once no run of
        the reader's has been under way for as long as a mail takes."""
        assert self._ticked_at is not None, "the hour has not come"
        deadline = self._ticked_at + limit.total_seconds()
        live_at = time.monotonic()
        while (now := time.monotonic()) < deadline:
            if mail := self._sent_mail(ISSUE_MAIL_FROM, after=len(self._made()) - 1):
                return mail
            if (self._get(FIRST_ISSUE)["queue"] or {}).get("live"):
                live_at = now
            assert now - live_at < MAIL_SECONDS, f"the run ended and mailed nothing{self._log()}"
            time.sleep(POLL_SECONDS)
        raise AssertionError(f"no issue was mailed within {limit}{self._log()}")

    def gmail_asks_to_verify(self) -> Verification:
        address = self._get(INBOX)["address"]
        code = "482915307"
        asked = Verification(
            sender="forwarding-noreply@google.com",
            subject=f"(#{code}) Forwarding confirmation: receive mail from {self._email}",
            code=code,
            link="https://mail-settings.google.com/mail/vf-e2e-not-a-real-request",
        )
        self._post_mail(
            asked.sender,
            asked.subject,
            f"{self._email} asked to forward mail to {address}.\n\n"
            f"Confirmation code: {asked.code}\n\nTo confirm, open this link:\n\n{asked.link}\n",
        )
        self._verification = asked
        return asked

    def _post_mail(self, sender: str, subject: str, text: str) -> None:
        """A mail to the address the reader's Inbox shows, handed to the Worker as Email Routing
        does."""
        self._deliver(self._get(INBOX)["address"], sender, subject, text)

    def _deliver(self, address: str, sender: str, subject: str, text: str) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = sender, address, subject
        message["Date"] = format_datetime(datetime.now(UTC))
        message["Message-ID"] = make_msgid(domain="e2e.test")
        message.set_content(text)
        raw = message.as_bytes(policy=SMTP).decode("ascii")
        answer = self._client.post(self._post, json={"from": sender, "to": address, "raw": raw})
        assert answer.status_code == 200, (answer.text, self._log())

    def is_mailed(self, newsletter: Newsletter) -> None:
        self._post_mail(newsletter.sender, newsletter.subject, newsletter.text)
        if self._senders.setdefault(newsletter.sender, "new") == "new":
            self._unread.append({"title": newsletter.subject, "url": None})

    def stop_sender(self, issue: Issue, sender: str) -> None:
        """The source dialog's Stop, opened from the sender's mark on a story
        (_source_review_script.html.j2), sent as the sandboxed page sends it."""
        assert f'class="pill source-mark" data-source="{sender}" data-review="new"' in issue.page
        stopped = self._vote(issue.page, {"source": sender, "decision": "stop"})
        assert stopped["review"] == "declined", stopped
        self._senders[sender] = "declined"

    def _vote(self, page: str, body: dict) -> dict:
        headers = {"Origin": "null", "X-Cyris-Vote": self._opens_its_controls(page)}
        return self._ok(self._request("POST", "/api/vote", json=body, headers=headers))

    def _opens_its_controls(self, page: str) -> str:
        """The question a page asks as it opens, whose answer shows its vote buttons, its source
        marks' dialog and Sign out (_probe_script.html.j2). Answers the page's vote token."""
        token = VOTE_TOKEN.search(page)
        assert token, page
        headers = {"Origin": "null", "X-Cyris-Vote": token[1]}
        answer = self._ok(self._request("GET", "/api/vote", headers=headers))
        opened = (answer["authorized"], answer["settings_link"], answer.get("votes", True))
        assert opened == (True, True, True), answer
        return token[1]

    def vote_down(self, path: str, item: dict) -> None:
        """The story's ↓ (_promote_script.html.j2)."""
        page = self.shown_at(path)
        assert f"data-urls='{json.dumps([item['url']])}'" in page, page
        self._vote(page, {"url": item["url"], "vote": "down"})
        self._queued_votes[item["url"]] = "down"

    def opened(self, path: str) -> tuple[str, dict[str, str]]:
        page = self.shown_at(path)
        votes = VOTES.search(page)
        for served in (VOTE_TOKEN, VOTES, VIEW, FEEDBACK):
            page = served.sub("", page)
        return page, json.loads(html.unescape(votes[1])) if votes else {}

    def connect_an_ai_tool(self) -> HostedAiTool:
        """The consent page the tool sends its reader to, and Allow pressed on it."""
        tool = HostedAiTool(self._request, self._log, self._tool_added)
        page = self._request("GET", tool.consent_page(), headers={"Cookie": self._session})
        assert page.status_code == 200, (page.text, self._log())
        handle, form = CONSENT_HANDLE.search(page.text), CONSENT_FORM.search(page.text)
        assert handle and form, page.text
        held = [f"{name}={value}" for name, value in page.cookies.items()]
        allowed = self._request(
            "POST",
            "/authorize",
            data={"handle": handle[1], "form": form[1], "decision": "approve"},
            headers={"Cookie": "; ".join([self._session, *held]), "Origin": READER_ORIGIN},
        )
        assert allowed.status_code == 302, (allowed.text, self._log())
        tool.is_called_back(allowed.headers["location"])
        return tool

    def _tool_added(self, feed: Feed) -> None:
        self._checked.append({"name": urlsplit(feed.url).hostname, "url": feed.url})
        # Read by the tool's call alone.
        self._is_added(feed, reads=1)

    def disconnect_all_ai_tools(self) -> None:
        """Settings' Disconnect all AI tools, pressed twice (settings.js)."""
        self._ok(self._write("/api/account/disconnect-tools", {}))

    def inbox(self) -> list[dict]:
        return self._get(INBOX)["messages"]

    def issue_link(self, mail: Mail) -> str:
        label = re.escape(translator(UI_LANGUAGE)("email.read_online"))
        [link] = set(re.findall(rf'href="([^"]+)">{label}</a>', mail.html))
        assert link.startswith(f"{READER_ORIGIN}/"), link
        assert translator(UI_LANGUAGE)("mail.read_online_at", url=link) in mail.text, mail.text
        return link.removeprefix(READER_ORIGIN)

    def issue_pages(self) -> dict[str, str]:
        archive = self._request("GET", ARCHIVE, headers={"Cookie": self._session})
        assert archive.status_code == 200, (archive.text, self._log())
        return {path: self.shown_at(path) for path in ISSUE_PAGE_LINK.findall(archive.text)}

    def todays_pages(self) -> dict[str, str]:
        today = f"/{self._today:%Y%m%d}-"
        return {path: page for path, page in self.issue_pages().items() if path.startswith(today)}

    def shown_at(self, path: str) -> str:
        page = self._request("GET", path, headers={"Cookie": self._session})
        # Any other answer would pass for a page that shows nothing.
        assert page.status_code in (200, 404), (path, page.status_code, self._log())
        return page.text if page.status_code == 200 else ""

    def _rows(self, binding: str, name: str, sql: str) -> list[dict]:
        answer = self._client.post(self._store, json={"binding": binding, "name": name, "sql": sql})
        assert answer.status_code == 200, (answer.text, self._log())
        return answer.json()

    def assert_what_the_fakes_received(self) -> None:
        """What the fakes, the mail and each reader's own object hold after what the readers did:
        their invitation and sign-in, the basics, the feeds they added, the addresses refused,
        and the issue made, whether they started their first or the tick made it."""
        readers = self._readers
        # An issue is in the archive before its run has recorded itself and ended.
        for reader in readers:
            if not reader._deleted:
                reader._wait_for_its_run()
        # The objects live as long as the runtime, so they are read before it stops.
        tenants = self._rows(
            "REGISTRY", REGISTRY_NAME, "SELECT id, digest_times, timezone FROM tenants"
        )
        assert sorted((t["id"], t["digest_times"], t["timezone"]) for t in tenants) == sorted(
            (r._tenant, json.dumps(r._hours), LANGUAGE["general.timezone"]) for r in readers
        ), tenants
        # A deleted reader's address is in no list, and their digest's database is empty.
        for table in ("members", "invites", "sessions", "sign_in_asks", "account_links"):
            held = self._rows("REGISTRY", REGISTRY_NAME, f"SELECT DISTINCT email FROM {table}")
            deleted = {r._email for r in readers if r._deleted}
            assert deleted.isdisjoint(row["email"] for row in held), table
        for reader in readers:
            if reader._deleted:
                reader._assert_its_object_is_empty()
            else:
                reader._assert_what_its_object_holds()
        # Every server stops next, so no request lands after the record is read.
        self._stack.close()
        records = harness.read_records(self._dir)
        routes = json.loads((self._dir / "routes.json").read_text(encoding="utf-8"))
        assert_no_unclaimed(records)
        assert_route_counts(records, routes, self._expected_routes())
        # Each reader's invitation, each link they asked for, and each issue made for one the flag
        # `issue-mail` is on for (ADR-0126), once: the runtime printed every mail it was handed.
        sent = SENT_MAIL.finditer((self._dir / "worker.log").read_text("utf-8"))
        assert sorted((mail["sender"], mail["to"]) for mail in sent) == sorted(
            [(MAIL_FROM, r._email) for r in readers for _ in range(1 + r._mails_due)]
            + [(ISSUE_MAIL_FROM, r._email) for r in readers if r._by_mail for _ in r._made()]
        )

        # The Access check of the operator's invites: the team's keys, once, since the Worker
        # keeps the key set for the isolate (workers/app/src/access_keys.js).
        assert _asked(by_route(records, "access_certs")) == [
            ("GET", f"https://{harness.ACCESS_TEAM}/cdn-cgi/access/certs", [])
        ]
        refused = by_route(records, "web_page")
        assert sorted(_asked(refused)) == sorted(
            ("GET", url, []) for r in readers for url in r._refused
        )
        assert all("cyris" in r["headers"]["user-agent"] for r in refused)
        assert sorted(_asked(by_route(records, "feed_xml"))) == sorted(
            ("GET", feed.url, [])
            for r in readers
            for feed in r._added
            for _ in range(r._feed_reads[feed.url])
        )
        # Each new article's page, once, and from the Worker: only the Node process that holds the
        # Worker is sent through the proxy. The run's container has no proxy, and with the flag on
        # it starts with no internet (enableInternet false, ADR-0118), its pages asked of the
        # Worker at pages.cyris; with the flag off it would read them itself, and none would be
        # here. `cf-worker` is the header the runtime puts on a Worker's own fetch.
        pages = by_route(records, "article_page")
        assert sorted(_asked(pages)) == sorted(
            ("GET", item["url"], []) for r in readers for item in r._pages_read()
        )
        assert all("cf-worker" in r["headers"] for r in pages)
        # Each run's model calls, which the Worker sends through the operator's AI Gateway with
        # its token.
        calls = by_route(records, "aig_messages")
        for call in calls:
            assert (call["method"], call["path"], call["query"]) == (
                "POST",
                f"/v1/{harness.ACCOUNT_ID}/{_HOSTED_VARS['CYRIS_HOSTED_AI_GATEWAY_ID']}"
                "/anthropic/v1/messages",
                [],
            )
            assert call["headers"]["cf-aig-authorization"] == f"Bearer {harness.AIG_TOKEN}"
            assert json_body(call)["model"] == HOSTED_MODEL
        asked = [(c["llm"]["kind"], sorted(t for _, _, t in c["llm"]["articles"])) for c in calls]
        assert sorted(asked) == sorted(call for r in readers for call in r._asked_of_the_model())
        embedded = [sorted(call["embed"]) for call in by_route(records, "workers_ai_embed")]
        assert sorted(embedded) == sorted(sorted(titles) for r in readers for titles in r._embedded)

    def _wait_for_its_run(self, seconds: float = RUN_END_SECONDS) -> None:
        deadline = time.monotonic() + seconds
        while (self._get(FIRST_ISSUE)["queue"] or {}).get("live"):
            assert time.monotonic() < deadline, f"the run has not ended{self._log()}"
            time.sleep(POLL_SECONDS)

    def _assert_its_object_is_empty(self) -> None:
        # The names the runtime keeps for itself aside.
        tables = self._rows(
            "TENANT_DB",
            self._tenant,
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB '_cf_*'",
        )
        assert tables == []

    def _assert_what_its_object_holds(self) -> None:
        """This reader's own tenant, and the invitation mailed to them."""
        made = self._made()
        stored = self._rows("TENANT_DB", self._tenant, "SELECT key, value FROM settings")
        stored = {row["key"]: json.loads(row["value"]) for row in stored}
        # The first-issue step turns vote similarity on.
        on = {"vote_similarity.enabled": True} if self._issue is not None else {}
        assert stored == HOSTED_START | LANGUAGE | {"general.digest_schedule": self._hours} | on
        sources = self._rows(
            "TENANT_DB", self._tenant, "SELECT name, url FROM sources WHERE type = 'rss'"
        )
        removed = {feed.url for feed in self._removed}
        assert sources == [
            {"name": checked["name"], "url": checked["url"]}
            for checked in self._checked
            if checked["url"] not in removed
        ]
        made_sources = self._rows(
            "TENANT_DB",
            self._tenant,
            "SELECT name, json_extract(config, '$.review') AS review FROM sources "
            "WHERE type = 'newsletter'",
        )
        assert {source["name"]: source["review"] for source in made_sources} == self._senders
        assert [(c["name"], c["url"]) for c in self._checked] == [
            (urlsplit(feed.url).hostname, feed.url) for feed in self._added
        ]
        # Each vote waits for the next run, which applies it as the reader's own verdict.
        queued = self._rows("TENANT_DB", self._tenant, "SELECT url, vote FROM hosted_votes")
        assert {row["url"]: row["vote"] for row in queued} == self._queued_votes
        if made:
            voted = self._rows(
                "TENANT_DB",
                self._tenant,
                "SELECT url, state FROM stored_articles WHERE triaged_at IS NOT NULL",
            )
            assert {row["url"]: row["state"] for row in voted} == {
                url: {"down": "rejected"}[vote] for url, vote in self._applied_votes.items()
            }
        runs = self._rows(
            "TENANT_DB", self._tenant, "SELECT status, period, dry_run FROM digest_runs"
        )
        # A run that found nothing new ends with no issue.
        quiet = [{"status": "no_pending", "period": p, "dry_run": 0} for p in self._quiet]
        assert runs == [{"status": "ok", "period": i["period"], "dry_run": 0} for i in made] + quiet
        issues = self._rows(
            "TENANT_DB", self._tenant, "SELECT date, period FROM digests ORDER BY rowid"
        )
        assert issues == [{"date": i["date"], "period": i["period"]} for i in made]

        # Gmail's verification is the one mail sent to a reader here. A run that reads it holds it
        # (`held_at`), so it is not in the issue for having gone unread.
        held = self._rows(
            "TENANT_DB", self._tenant, "SELECT sender, held_at IS NOT NULL AS held FROM newsletters"
        )
        asked = self._verification
        assert held == ([{"sender": asked.sender, "held": int(bool(made))}] if asked else [])

        # The sign-in mail is no request to a fake: the local runtime's send_email binding
        # writes it to files (see SENT_MAIL), and its receipt is read from them.
        mail = self._mail
        t = translator(UI_LANGUAGE)
        assert (mail.sender, mail.to, mail.subject) == (
            MAIL_FROM,
            self._email,
            t("sign_in.invite_subject"),
        )
        assert _mailed_link(mail) in mail.html, (mail.text, mail.html)

    def _made(self) -> list[dict]:
        """Each issue a run made for this reader, by its date and period."""
        return [issue for issue in (self._issue, self._scheduled) if issue is not None]

    def _pages_read(self) -> list[dict]:
        """The articles whose own pages the runs read: a feed's teasers, never a newsletter."""
        return [item for run in self._runs for item in run if item["url"]]

    def _asked_of_the_model(self) -> list[tuple[str, list[str]]]:
        """Each run's calls, each with the titles it holds: every new article scored and filtered,
        and a newsletter summarized too."""
        calls = []
        for run in self._runs:
            new = [item["title"] for item in run]
            mailed = [item["title"] for item in run if not item["url"]]
            calls += [("scoring", new), ("filter", new), ("summarize", mailed)]
        return [(kind, sorted(titles)) for kind, titles in calls if titles]

    def _expected_routes(self) -> dict[str, int]:
        readers = self._readers
        return HOSTED_ROUTES | {
            "access_certs": 1,
            "feed_xml": sum(r._feed_reads[feed.url] for r in readers for feed in r._added),
            "article_page": sum(len(r._pages_read()) for r in readers),
            "aig_messages": sum(len(r._asked_of_the_model()) for r in readers),
            "workers_ai_embed": sum(len(r._embedded) for r in readers),
            # One read by the feed check that refused it.
            "web_page": sum(len(r._refused) for r in readers),
        }


class HostedBrowserEdition:
    """The hosted edition as `HostedEdition` runs it, its reader in Chromium."""

    @contextmanager
    def new_reader(
        self, run_dir: Path, web: list[Feed | Page | Newsletter]
    ) -> Iterator[HostedBrowserReader]:
        with ExitStack() as stack:
            yield HostedBrowserReader(run_dir, web, stack)


# The wait on any one thing the page does. The first issue alone has a limit of its own.
PAGE_SECONDS = 30
# The reader URL of an issue (workers/app/src/hosted_pages.js `issueRoute`).
ISSUE_URL = re.compile(rf"{re.escape(READER_ORIGIN)}/\d{{8}}-\d$")


class HostedBrowserReader(HostedReader):
    """A hosted reader who presses what the pages show, through the door (door.py), so the
    wizard's own script makes each request `HostedReader` makes for it. The sign-in, the basics,
    a feed of their own and the first issue are pressed; any other act is still over HTTP."""

    def _signed_in(self) -> str:
        proxy, _ = self._stack.enter_context(browser_door(self._dir / DOOR_DIR, self._base))
        playwright = self._stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch(
            executable_path=find_browser(None), proxy={"server": proxy}
        )
        self._stack.callback(browser.close)
        # The wizard proposes the browser's own language.
        context = browser.new_context(ignore_https_errors=True, locale=UI_LANGUAGE)
        self._page = context.new_page()
        self._page.set_default_timeout(PAGE_SECONDS * 1000)
        self._page_errors: list[str] = []
        self._page.on("pageerror", lambda error: self._page_errors.append(str(error)))
        # The door refuses what a page asks of any other host.
        self._page.on(
            "response",
            lambda answer: answer.status == 403 and self._page_errors.append(answer.url),
        )
        self._page.goto(_mailed_link(self._mail))
        # The sign-in pages are in English for everyone (ADR-0033).
        self._page.get_by_role("button", name="Sign in", exact=True).click()
        self._page.wait_for_url(f"{READER_ORIGIN}/onboarding")
        [session] = [c for c in self._page.context.cookies() if c["name"] == SESSION_COOKIE]
        return f"{SESSION_COOKIE}={session['value']}"

    def _onboarding(self) -> str:
        form = self._page.locator('meta[name="cyris-form-token"]').get_attribute("content")
        assert form, self._page.content()
        self._page.click("#o-skip-intro")
        self._page.click("#o-show")
        # Until the topics are read, Next on the Sources step takes the step as answered.
        self._page.wait_for_selector("#o-feeds-loading", state="detached")
        return form

    def _answer_the_basics(self) -> None:
        self._hours = HOURS[:1]
        self._page.select_option("#o-output-language", LANGUAGE["digest.output_language"])
        self._page.select_option("#o-timezone", LANGUAGE["general.timezone"])
        self._page.fill("#o-morning", str(int(self._hours[0].partition(":")[0])))
        self._page.click("#o-next")
        self._page.wait_for_selector("#o-way-self")

    def add_feed(self, feed: Feed) -> None:
        """Pick them myself, no topic, the feed's address, then Next past the lanes."""
        self._page.click("#o-way-self")
        self._page.click("#o-next")
        self._page.fill("#o-own-url", feed.url)
        with self._page.expect_response("**/api/onboarding/feed-check") as checked:
            self._page.click("#o-own-add")
        self._checked.append(checked.value.json())
        self._page.wait_for_selector("#o-own input[type=checkbox]:checked")
        self._page.click("#o-next")
        # Next on this screen only reads the list again until the list is shown.
        self._page.wait_for_selector("#o-lanes")
        self._page.click("#o-next")
        self._page.wait_for_selector("#o-start")
        self._is_added(feed, reads=2)

    def start_first_issue(self) -> None:
        with self._page.expect_request("**/run?*") as run:
            self._page.click("#o-start")
        self._issue = dict(parse_qsl(urlsplit(run.value.url).query))
        self._started_at = time.monotonic()
        self._a_run_starts()

    def first_issue_within(self, limit: timedelta) -> Issue:
        """The quiet page, until it opens the issue by itself or offers Try again."""
        assert self._started_at is not None, "no first issue started"
        deadline = self._started_at + limit.total_seconds()
        while time.monotonic() < deadline:
            if ISSUE_URL.match(self._page.url):
                self._page.wait_for_load_state()
                return Issue(True, self._page.inner_text("body"), self._log())
            if self._page.is_visible("#o-wait-go"):
                line = self._page.inner_text("#o-wait-line")
                return Issue(False, "", f"the page says: {line}{self._log()}")
            self._page.wait_for_timeout(POLL_SECONDS * 1000)
        return Issue(False, "", f"the page opened no issue within {limit}{self._log()}")

    def assert_what_the_fakes_received(self) -> None:
        super().assert_what_the_fakes_received()
        assert self._page_errors == [], "a page's script failed, or a page was refused something"


# What the fake model scores every article: above the score threshold a new tenant starts with, so
# no article is cut for its score.
MODEL_SCORE = (STARTING_VALUES | _SEED["settings"])["routing.score_threshold"] + 10


def _model_answers(feeds: list[Feed], newsletters: list[Newsletter] = ()) -> dict:
    """The fake model's answers for a run over `feeds`, in the fakes' rules (fakes.py
    `_llm_answer`): each article scored, and picked by the filter as a story of its own with a
    line of its own. What it writes is no part of the journey; that the run asked it is."""
    titles = [item["title"] for feed in feeds for item in feed.items]
    titles += [newsletter.subject for newsletter in newsletters]
    return {
        "rewrite_id": "{}",
        "scores": dict.fromkeys(titles, MODEL_SCORE),
        "filter_select": titles,
        "filter_summaries": {title: f"{title}, in one line." for title in titles},
        # A newsletter of no tag is summarized, in the group of that name (summarize.py).
        "groups": {"general": {"heading": "Letters", "summary": "The letters, in one line."}},
        "own_summaries": {mail.subject: f"{mail.subject}, in one line." for mail in newsletters},
        "topics": {title: {"topic_id": None, "topic_name": title, "tags": []} for title in titles},
    }


EDITIONS: dict[str, Edition] = {
    "local": LocalInstall(),
    "cloudflare": CloudflareEditionStub(),
    "hosted": HostedEdition(),
    "hosted-browser": HostedBrowserEdition(),
}
