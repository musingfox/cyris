#!/usr/bin/env python3
"""Drive /onboarding in headless Chromium and check what a reader actually gets.

pytest holds the wizard's markup, its redirects and the shape of the bodies it
sends, but not what its script does in a browser: which step a press opens, what
a Next on a changed step writes, that a Skip writes nothing but what it names,
what the model step opens on and saves, and whether the page fits a phone. This
runs those checks against a real `TriageServer` whose settings home, `sources`
table and article store are in memory, so what a step wrote can be read back
afterwards, with the Discord, embedder and LLM probes and the mail send answered
offline. The votes step's cards come from the real card reader and draw over a
fake RSS edge, which answers each feed in the table with the
same articles every time, as a buffer read again would. The first-issue step
starts its run through a stand-in for the app Worker's `POST /run`, which records
the period it was given and writes the run's row to an in-memory `digest_runs`,
and the step's clock is pinned, so the period it picks is known.

Every check carries a sabotage that breaks the thing it reads. `--self-test`
runs each check clean, where it must pass, and sabotaged, where it must fail,
so a check that cannot fail is reported rather than trusted.

The browser half, which knows no page, is `cdp_probe.py`, shared with the
settings, raw, digest and labels probes.

This script must never be collected by pytest: it needs Chromium and Node,
which makes it a reviewer-run gate rather than a test. Importing it is safe,
and `tests/test_css_receipt.py` does so to check its fixtures and registry.
"""

import argparse
import asyncio
import contextlib
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit
from xml.sax.saxutils import quoteattr
from zoneinfo import ZoneInfo

import httpx
from aiohttp import web
from build_shared_settings import ONBOARDING_HIDDEN_STEPS
from cdp_probe import (
    LARGEST_TYPE_SCALE,
    NO_SITE_BAR_AREAS,
    Check,
    at_largest_type_scale,
    base_prelude,
    chromium,
    largest_twin,
    require_node,
    restyle,
    run_all,
)
from css_computed import find_browser

from cyris.adapters.fetch.feed_check import FeedChecker
from cyris.adapters.fetch.onboarding_cards import OnboardingArticles, draw_cards
from cyris.adapters.fetch.rss_worker_source import POLL_CONCURRENCY, POLL_FEED_TIMEOUT_SECONDS
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.config import GRADE_D_KEYS, SETTINGS_FIELDS, STARTING_VALUES
from cyris.diagnostics.doctor import Check as DoctorCheck
from cyris.domain.models import Article, ArticleState, Lane, SourceConfig
from cyris.entrypoints.triage_server import (
    READER_EMAIL_HEADER,
    TriageServer,
    load_onboarding_feeds,
    load_onboarding_topics,
    render_onboarding_page,
)
from cyris.i18n import translator
from cyris.service_layer.prompts import _language_names

PAGE = "/onboarding"
# The first step by its own hash: with none the page opens on the opening.
FIRST = f"{PAGE}#basics"
SETTINGS = "/settings"

KINDS = (
    "empty",
    "empty-largest",
    "refuses-one",
    "has-sources",
    "partial",
    "cards",
    "cards-largest",
    "cards-slow",
    "own-feed-slow",
    "first-issue",
    "first-issue-slow",
    "first-issue-fails",
    "first-issue-early",
    "no-timezone",
    "unlisted",
    "empty-english",
    "fresh",
    "fresh-largest",
    "answered",
    "trial",
    "model-skipped",
    "zh-hant",
    "hosted",
    "hosted-refused",
    "hosted-first-issue-largest",
    "hosted-largest",
    "hosted-held",
    "hosted-read-only",
    "hosted-has-pick",
    "hosted-first-issue",
    "hosted-first-issue-no-inbox",
    "hosted-zh",
    "hosted-zh-largest",
    "hosted-table",
    "hosted-zh-table",
    "hosted-cap",
    "hosted-zh-cap",
)

# What the reader types, and what each step must then store.
NEW_LANGUAGE = "en"
NEW_TIMEZONE = "Europe/Lisbon"
NEW_WEBHOOK = "https://discord.com/api/webhooks/9/NEWTOKEN"
NEW_MAIL_TO = "me@example.org"
NEW_MAIL_FROM = "digest@example.org"
NEW_MAIL_TO_OTHER = "typed@example.org"
# The reader the app Worker would have verified: the page's own GET /api/settings carries
# the header the Worker sets, so the server answers it as it does on the cloud edition.
READER_EMAIL = "reader@example.com"
UNKNOWN_TIMEZONE = "Mars/Base"
SCHEDULE_FIELD = "general.digest_schedule"
# The zone the probe's browser reports as its own (`PIN_ZONE`), so a check knows
# what a field with no stored zone opens on: not the probe's stored Asia/Taipei.
BROWSER_ZONE = "America/Halifax"
# What the `unlisted` deployment stores: a language tag languages.json does not
# list, which the model is still told as written, and a zone no browser lists.
# Like every stored language here, it reaches no UI catalog but English's, so
# the page the checks read is worded in English (ADR-0027).
UNLISTED_LANGUAGE = "eo"
UNLISTED_TIMEZONE = "Cyris/Probe"
OFFLINE_DETAIL = "cyris-probe: answered offline"

# A deployment whose settings are all stored and whose notifications are not set
# yet: what the wizard opens on after a first boot. A key the registry adds
# without a value here fails at import. Its language has no UI catalog of its
# own, so the page is worded in English, the words the checks read.
_VALUES = {
    "general.digest_schedule": ["08:00", "20:00"],
    "general.timezone": "Asia/Taipei",
    "general.digest_window_hours": 24,
    "general.ingest_window_days": 8,
    "llm_provider.provider": "gemini",
    "llm_provider.model": "",
    "llm_provider.reasoning_effort": "default",
    "notify.discord_webhook_url": "",
    "notify.email_to": "",
    "notify.email_from": "",
    "notify.own_addresses": "",
    "digest.max_articles_per_digest": 200,
    "digest.scoring_snippet_length": 1000,
    "digest.summarize_snippet_length": 1000,
    "digest.filter_snippet_length": 500,
    "digest.output_language": "ja",
    "interface.language": "",
    "interface.theme": "system",
    "digest.style_prompt": "",
    "digest.type_scale": 1,
    "digest.rank_by_preference": False,
    "digest.summarize_follow": False,
    "digest.preference_source": "cosine",
    "digest.vote_half_life_days": 7,
    "digest.topic_lifetime_days": 7,
    "routing.score_threshold": 70,
    "vote_similarity.enabled": False,
    "vote_similarity.provider": "workers_ai",
    "vote_similarity.model": "",
    "vote_similarity.max_seeds": 200,
}
PROBE_VALUES = {key: _VALUES[key] for key in GRADE_D_KEYS}
# What the first step stores: the issue's language, its clock and its hours.
ANSWERED_FIRST = ("digest.output_language", "general.timezone", "general.digest_schedule")
# A store whose earlier steps were answered and whose model step was not: what the
# model step's fold and the first-issue step's switch then start from.
_ANSWERED = {k: v for k, v in PROBE_VALUES.items() if k not in STARTING_VALUES}
# A cloud trial's first-boot push of some tuned settings (ADR-0020), each differing
# from its starting value, so a write over one shows.
TRIAL_PUSHED = {
    "vote_similarity.provider": "gemini",
    "vote_similarity.max_seeds": 50,
    "digest.max_articles_per_digest": 12,
    "digest.rank_by_preference": False,
    "digest.style_prompt": "Short and dry.",
}
# Each fixture's stored values where they are not PROBE_VALUES. `fresh` is a store
# nothing has written yet.
FIXTURE_VALUES = {
    "no-timezone": {k: v for k, v in PROBE_VALUES.items() if k != "general.timezone"},
    "empty-english": PROBE_VALUES | {"digest.output_language": "en"},
    "unlisted": PROBE_VALUES
    | {"digest.output_language": UNLISTED_LANGUAGE, "general.timezone": UNLISTED_TIMEZONE},
    "fresh": {},
    "fresh-largest": {},
    "answered": {k: PROBE_VALUES[k] for k in ANSWERED_FIRST},
    "trial": _ANSWERED | {"llm_provider.provider": "none", "llm_provider.model": ""} | TRIAL_PUSHED,
    "model-skipped": _ANSWERED,
    "zh-hant": PROBE_VALUES | {"digest.output_language": "zh-Hant"},
    "hosted-zh": PROBE_VALUES | {"digest.output_language": "zh-Hant"},
    "hosted-zh-table": PROBE_VALUES | {"digest.output_language": "zh-Hant"},
    "hosted-zh-cap": PROBE_VALUES | {"digest.output_language": "zh-Hant"},
    "hosted-zh-largest": PROBE_VALUES | {"digest.output_language": "zh-Hant"},
}
# The LLM key the probe's environment holds, and the ones it clears, so which
# provider the model step offers does not depend on the reviewer's own shell.
PROBE_LLM_KEY = "GEMINI_API_KEY"
CLEARED_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "CLOUDFLARE_AI_TOKEN",
    "CLOUDFLARE_AIG_TOKEN",
    "CLOUDFLARE_EMBEDDING_API_TOKEN",
)
# What the model step's Next writes on a fresh store: the provider whose key is
# present, then the embedder and its switch, then the plain tuned settings, each
# at its starting value.
_VOTE_KEYS = [k for k in STARTING_VALUES if SETTINGS_FIELDS[k]["route"] == "vote"]
_PLAIN_KEYS = [k for k in STARTING_VALUES if SETTINGS_FIELDS[k]["route"] == "plain"]
GEMINI_STORED = {"llm_provider.provider": "gemini", "llm_provider.model": ""}
NONE_STORED = {"llm_provider.provider": "none", "llm_provider.model": ""}
STARTING_VOTE = {k: STARTING_VALUES[k] for k in _VOTE_KEYS}
STARTING_PLAIN = {k: STARTING_VALUES[k] for k in _PLAIN_KEYS}
# On the `trial` store: the vote route is sent the pushed embedder and seeds as
# stored, and the plain route only what was not pushed.
TRIAL_VOTE = {k: TRIAL_PUSHED.get(k, STARTING_VALUES[k]) for k in _VOTE_KEYS}
TRIAL_PLAIN = {k: v for k, v in STARTING_PLAIN.items() if k not in TRIAL_PUSHED}
# What the first-issue step turns vote similarity on with when the model step was skipped.
STARTING_ON = STARTING_VOTE | {"vote_similarity.enabled": True}
# languages.json's languages, in its order, as the language field must offer them.
LANGUAGES = list(_language_names().items())

A_SOURCE = SourceConfig(name="Simon Willison", url="https://simonwillison.net/atom/everything/")

# The feed list the server offers, and the two the reader picks: those with the
# most tags, so a body that lost one, or its order, is told from the list's own.
# Ranked rather than filtered, so a list with one multi-tag entry still gives two,
# and kept in the list's order, which is the order the page posts them in.
FEEDS = load_onboarding_feeds()
TOPICS = load_onboarding_topics()
LABELS = {topic["id"]: translator("en")(f"onboarding_topic.{topic['id']}") for topic in TOPICS}
_MOST_TAGS = sorted(FEEDS, key=lambda entry: -len(entry["tags"]))[:2]
PICKS = [entry for entry in FEEDS if entry in _MOST_TAGS]
# What the sources step says once both picks are added: the names joined as the
# page's language, English here, joins two.
ADDED_PICKS = "Added 2 feeds: " + " and ".join(p["name"] for p in PICKS)
# The feed the `refuses-one` table turns down once, and the one it takes beside it.
REFUSED, TAKEN = FEEDS[1], FEEDS[0]
REFUSAL = "D1 is busy; try again"
MISNAMED = f"Added 1 of 2 feeds. {TAKEN['name']}: {REFUSAL}"


def as_posted(entry: dict) -> dict:
    """What the page posts for a picked entry: the entry without the list's own `topics`."""
    return {key: value for key, value in entry.items() if key != "topics"}


def shown_feeds(chosen: list[str]) -> list[str]:
    """The feed names the step shows with `chosen` topics, in its order.

    One checklist per chosen topic, in the topic list's order; a feed sits under
    the first of its own topics that is chosen, so it shows once.
    """
    order = [topic["id"] for topic in TOPICS if topic["id"] in chosen]
    home = {e["name"]: next((t for t in e["topics"] if t in chosen), None) for e in FEEDS}
    return [e["name"] for topic in order for e in FEEDS if home[e["name"]] == topic]


# The topic checks: one topic alone, and the first two topics in the list's order
# that share a feed, which must then show once.
ONE_TOPIC = TOPICS[0]["id"]
OTHER_TOPIC = next(
    t["id"] for t in TOPICS if set(shown_feeds([t["id"]])) - set(shown_feeds([ONE_TOPIC]))
)
TWO_TOPICS, SHARED = next(
    ([a["id"], b["id"]], e["name"])
    for i, a in enumerate(TOPICS)
    for b in TOPICS[i + 1 :]
    for e in FEEDS
    if {a["id"], b["id"]} <= set(e["topics"])
)
# The pick kept when its topic is dropped: one feed with a single topic.
KEPT_PICK = next(entry for entry in FEEDS if len(entry["topics"]) == 1)
# What the `zh-hant` deployment shows on the sources step: its progress line and
# its topic tiles, from the zh-Hant catalog.
ZH_PROGRESS = translator("zh-Hant")("onboarding.progress", step=2, steps=6)
ZH_TOPICS = [translator("zh-Hant")(f"onboarding_topic.{topic['id']}") for topic in TOPICS]
# What a browser asking for Chinese gets on a store with no language saved: the
# zh-Hant catalog's first step, which `Accept-Language` picks until onboarding saves one.
ZH_BROWSER = "zh-TW"
ZH_FIRST_STEP = translator("zh-Hant")("onboarding.progress", step=1, steps=6)
# The step's heading over such picks (onboarding.js KEPT, worded in English
# from the catalog), and the key the chosen topics are kept under for a reload
# (onboarding.js TOPICS_KEY).
# The opening's cards, worded as the digest words its three layers, and the topics card's count.
LAYER_NAMES = [translator("en")(f"layer.{layer}") for layer in ("stories", "topics", "glance")]
TOPICS_COUNT = translator("en")("onboarding.opening_topics_count", count=3)
KEPT = translator("en")("onboarding.kept")
TOPICS_KEY = "cyris-onboarding-topics"
# How many picks the Votes step's poll fetches within a minute (onboarding.js
# SLOW_PICKS): past it the feeds screen warns of the wait.
SLOW_PICKS = POLL_CONCURRENCY * (60 // POLL_FEED_TIMEOUT_SECONDS)

# The `cards` table: the two picks, which the fake RSS edge answers, and a
# third feed it answers with nothing, which the step must name.
QUIET = next(entry for entry in FEEDS if entry not in PICKS)
CARDS_TABLE = {entry["name"]: SourceConfig.model_validate(entry) for entry in [*PICKS, QUIET]}
ARTICLES_PER_FEED = 6
# How long the `cards-slow` read takes: long enough to look at the wait.
SLOW_SECONDS = 3
_NOW = datetime.now(UTC)

# The first-issue fixtures' clock: 10:30 in the probe's Asia/Taipei, between its
# 08:00 and 20:00, so the step takes today's morning; `first-issue-early` is
# 06:30, before both, so it takes yesterday's evening.
TAIPEI = ZoneInfo(PROBE_VALUES["general.timezone"])
ISSUE_DATE = "2026-10-20"
YESTERDAY = "2026-10-19"
BETWEEN = datetime(2026, 10, 20, 10, 30, tzinfo=TAIPEI)
EARLY = datetime(2026, 10, 20, 6, 30, tzinfo=TAIPEI)
ISSUE_PERIOD = "morning"
# What `POST /run` is given, as (period, date), for each fixture's first issue.
ISSUE_RUN = (ISSUE_PERIOD, ISSUE_DATE)
EARLY_RUN = ("evening", YESTERDAY)
DIGEST_URL = f"https://cyris.example/{ISSUE_DATE}-{ISSUE_PERIOD}"
# What the step says of the first issue, worded in English from the catalog: it is
# named by no period, so the key a check reads is the run's and the link's.
PLAN_TODAY = translator("en")("onboarding.plan_today")
PUBLISHED = translator("en")("onboarding.issue_published")
NO_SOURCES = translator("en")("onboarding.plan_no_sources")
BUILDING = "Building the first issue:"
ARCHIVE_URL = "https://cyris.example/"
FAILURE = "RuntimeError: the Gemini key was refused"
# What each first-issue fixture's runs end as, one per POST /run in order; a POST
# past the end starts a run that never records a row, as one still going.
RUN_ENDS = {
    "first-issue": ["ok"],
    "first-issue-slow": [],
    "first-issue-fails": ["error", "ok"],
    "first-issue-early": ["ok"],
}
# How long a check waits for the page to read a run's row: the page reads every
# 5 seconds (POLL_MS in onboarding.js).
RUN_READ_MS = 15000


# "Add your own feed": a home page that links its feed, the feed itself, and a
# page that links none, each answered by `FakeHttp`; any other address is
# unreachable. The feed's title is no name the list holds.
OWN_HOME = "https://own.test/"
OWN_FEED = "https://own.test/feed.xml"
OWN_NAME = "Own Probe Notes"
BARE_HOME = "https://bare.test/"
# What Next posts for the own feed: its name and address, no tags, the lane left
# to the source's default.
OWN_BODY = {"name": OWN_NAME, "url": OWN_FEED, "tags": []}
# A listed feed outside ONE_TOPIC: pasting its address checks its row instead.
LISTED = next(entry for entry in FEEDS if ONE_TOPIC not in entry["topics"])
NO_FEED_LINK = translator("en")("feed_check.no_feed_link", url=BARE_HOME)
# The most RSS feeds the `-cap` fixtures' hosted tenant reads.
FEED_CAP = 2
# What the `-table` fixtures' hosted tenant holds: a listed feed, which has a row, a feed the
# reader's AI tool added and a newsletter, which have none.
BY_TOOL = SourceConfig(name="Added By Tool", url="https://tool.example/feed.xml")
HELD_TABLE = {
    PICKS[0]["name"]: SourceConfig.model_validate(PICKS[0]),
    BY_TOOL.name: BY_TOOL,
    "A letter": SourceConfig(name="A letter", type="newsletter", email_match="a@example.com"),
}
_OWN_ANSWERS = {
    OWN_HOME: (
        "text/html",
        '<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml">'
        f"</head><body>{OWN_NAME}</body></html>",
    ),
    OWN_FEED: (
        "application/rss+xml",
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>{OWN_NAME}</title>'
        "<item><title>One</title><link>https://own.test/1</link></item></channel></rss>",
    ),
    BARE_HOME: ("text/html", "<html><head><title>Bare</title></head><body>Hi</body></html>"),
}


class FakeHttp:
    """Stands in for `HttpClient` under the feed check: `_OWN_ANSWERS`, else unreachable."""

    def __init__(self, delay: float = 0) -> None:
        self.delay = delay

    async def get(self, url: str) -> httpx.Response:
        await asyncio.sleep(self.delay)
        if url not in _OWN_ANSWERS:
            raise httpx.ConnectError("cyris-probe: offline")
        kind, text = _OWN_ANSWERS[url]
        return httpx.Response(
            200, text=text, headers={"Content-Type": kind}, request=httpx.Request("GET", url)
        )

    async def close(self) -> None:
        pass


def feed_articles(name: str) -> list[Article]:
    """What the fake RSS edge answers for one feed: the n-th article (n + 1) * 6 hours old."""
    slug = "".join(char for char in name.lower() if char.isalnum()) or "feed"
    return [
        Article(
            id=f"{slug}-{n}",
            title=f"{name}: story {n}",
            url=f"https://cards.test/{slug}/{n}",
            content=f"<p>What story {n} is about.</p>",
            published_at=_NOW - timedelta(hours=6 * (n + 1)),
            source_name=name,
            source_lane=Lane.SKIM,
        )
        for n in range(ARTICLES_PER_FEED)
    ]


def _answered(sources: dict[str, SourceConfig]) -> list[Article]:
    return [a for name in sources if name != QUIET["name"] for a in feed_articles(name)]


# The cards the `cards` fixture deals, in the order the page shows them.
CARDS = draw_cards(_answered(CARDS_TABLE), CARDS_TABLE).cards
VOTE_SIMILARITY_ON = {
    "vote_similarity.enabled": True,
    "vote_similarity.provider": PROBE_VALUES["vote_similarity.provider"],
    "vote_similarity.model": PROBE_VALUES["vote_similarity.model"],
    "vote_similarity.max_seeds": PROBE_VALUES["vote_similarity.max_seeds"],
}


# What the first-issue step writes on a deployment with a source, voted or not.
ON = (VOTE_SIMILARITY_ON,)


class FakeSettings:
    """Stands in for `D1Settings` and records every write a step makes."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def set(self, values: dict) -> None:
        self.calls.append(dict(values))


class FakeSourceStore:
    """Stands in for the D1 `sources` table, empty or not, and records every row it stored.

    A name in `refuse_once` is turned down the first time it is written, as a
    busy D1 would, and taken the next.
    """

    def __init__(self, sources: dict[str, SourceConfig], refuse_once: set[str] = frozenset()):
        self.sources = sources
        self.refuse = set(refuse_once)
        self.writes: list[SourceConfig] = []

    def list_sources(self) -> dict[str, SourceConfig]:
        return dict(self.sources)

    def upsert(self, source: SourceConfig) -> None:
        if source.name in self.refuse:
            self.refuse.discard(source.name)
            raise RuntimeError(REFUSAL)
        self.writes.append(source)
        self.sources[source.name] = source

    def delete(self, name: str) -> bool:
        return self.sources.pop(name, None) is not None


class FakeArticleStore:
    """Stands in for `D1ArticleStore`, keeping each row's state and stamp by URL.

    As D1 does, `save` inserts only a URL not held yet, and a verdict or a stamp
    lands only on a row that exists, so a vote sent before its save leaves no trace.
    """

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def save(self, articles: list[Article], now: datetime | None = None) -> None:
        for article in articles:
            self.rows.setdefault(
                article.url, {"state": ArticleState.PENDING.value, "triaged_at": None}
            )

    def _set(self, urls: list[str], **values) -> int:
        held = [url for url in urls if url in self.rows]
        for url in held:
            self.rows[url].update(values)
        return len(held)

    def accept(self, urls: list[str]) -> int:
        return self._set(urls, state=ArticleState.ACCEPTED.value)

    def reject(self, urls: list[str], reason: str) -> int:
        return self._set(urls, state=ArticleState.REJECTED.value)

    def update_triage_timestamp(self, urls: list[str], triaged_at: datetime) -> int:
        return self._set(urls, triaged_at=triaged_at.isoformat())

    def record_verdicts(
        self, *, accepted: list[str], rejected: list[str], at: datetime, reason: str = ""
    ) -> int:
        held = self._set(accepted, state=ArticleState.ACCEPTED.value, triaged_at=at.isoformat())
        return held + self._set(
            [url for url in rejected if url not in accepted],
            state=ArticleState.REJECTED.value,
            triaged_at=at.isoformat(),
        )


class FakeRunLog:
    """Stands in for `D1RunLog`: rows in the order they were recorded, the newest read back.

    It opens with one earlier run, so the page has to tell its own run's row
    from one already there.
    """

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.record("ok", "evening", digest_url="https://cyris.example/2026-10-18-evening")

    def record(self, status: str, period: str, **summary) -> None:
        self.rows.append(
            {
                "id": len(self.rows) + 1,
                "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "status": status,
                "period": period,
                "digest_url": summary.get("digest_url"),
                "error": summary.get("error"),
                "failed_sources": [],
            }
        )

    def newest(self) -> dict | None:
        return self.rows[-1] if self.rows else None


class FakeDigestStore:
    """Stands in for `D1DigestStore`'s list of stored issues; none for the first issue's key."""

    def issues(self) -> list[tuple[str, str]]:
        return [("2026-10-18", "evening")]


class FakeRssEdge:
    """The run's RSS `FetchSource`, answering each feed it is asked for but `QUIET`."""

    def __init__(self, delay: float = 0) -> None:
        self.delay = delay

    async def fetch_articles(self, after, before, sources) -> list[Article]:
        await asyncio.sleep(self.delay)
        return _answered(sources)

    async def health_check(self) -> bool:
        return True


@dataclass
class Fixture:
    """One server and the in-memory homes a check reads its receipt from."""

    app: web.Application
    settings: FakeSettings | None
    calls: list[dict] = field(default_factory=list)
    # Every source the table stored, in order; None on a `partial` server.
    sources: FakeSourceStore | None = None
    # The article rows the votes step wrote; None on a `partial` server.
    articles: FakeArticleStore | None = None
    # The period of each POST /run, in order.
    runs: list[str] = field(default_factory=list)
    # The body of each POST /api/sources, as the page sent it, in order.
    posted: list[dict] = field(default_factory=list)
    # The body of each POST /api/account/mcp, on a `hosted` one.
    tokens: list[dict] = field(default_factory=list)
    # What the hosted registry holds of the tenant's runs, and whether its site shows an issue.
    queue: dict | None = None
    made: bool = False
    # An issue stored that the site does not show, and a start whose run is not queued yet.
    unpublished: bool = False
    start: dict | None = None
    # Whether the hosted Worker says the tenant's issues are mailed.
    mail: bool = False
    # How often `/` was asked for.
    roots: int = 0


# An MCP token as the hosted Worker would make one, which no page may keep.
MCP_TOKEN = "cyris_mcp_probe_secret"
MCP_ENDPOINT = "https://app.cyris.example/mcp"
# Where a hosted fixture's first issue is, on its own site, and the hosted first issue's run.
HOSTED_ISSUE = "/20261020-1"
RUN_REFUSAL = translator("en")("onboarding_api.run_cap")
# The newsletter address a hosted fixture's GET /api/inbox answers with.
INBOX_ADDRESS = "probe-reader@inbox.cyris.example"


def add_hosted_routes(
    app: web.Application, fixture: Fixture, kind: str, run_log: FakeRunLog
) -> None:
    """The hosted Worker's answers the wizard reads there and TriageServer has none of: the MCP
    token, a lane saved by its source's name, and the feed list offered beside a source.
    `POST /probe/agent` stands in for the reader's AI tool, adding list entries, by name, or
    others, whole, to the table over MCP;
    `POST /probe/session` ends the reader's session or begins it again, and a GET without one is
    sent to sign in. `POST /run` queues a run the registry then holds, and `POST /probe/run` is what
    becomes of it: `live` queues one from elsewhere a minute ago, `end` ends it with that status, or
    with no row at all for "lost", "publish_failed" leaving an issue stored that the site does not
    show, `hold` keeps a start's run from being queued, as a poll of the feeds does, until it is let
    go, and `refuse` ends such a start with that reason. `/`, with no issue to show, goes to the
    first-issue step."""
    held = {"hosted-held": True, "hosted-read-only": False}
    token = (
        {"created_at": "2026-10-19T02:00:00+00:00", "manages_sources": held[kind]}
        if kind in held
        else None
    )

    async def read_token(request: web.Request) -> web.Response:
        return web.json_response(
            {"ok": True, "token": token, "time_zone": "Asia/Taipei", "endpoint": MCP_ENDPOINT}
        )

    async def make_token(request: web.Request) -> web.Response:
        nonlocal token
        body = await request.json()
        fixture.tokens.append(body)
        if token and not body["replace"]:
            refusal = {"ok": False, "reason": "mcp_held", "error": "Reload this page."}
            return web.json_response(refusal, status=409)
        replaced = token is not None
        token = {"created_at": "2026-10-20T02:00:00+00:00", "manages_sources": True}
        command = (
            f'claude mcp add cyris {MCP_ENDPOINT} --header "Authorization: Bearer {MCP_TOKEN}"'
        )
        return web.json_response(
            {
                "ok": True,
                "token": MCP_TOKEN,
                "endpoint": MCP_ENDPOINT,
                "command": command,
                "replaced": replaced,
                "note": "Token made.",
            }
        )

    async def agent_adds(request: web.Request) -> web.Response:
        for added in await request.json():
            entry = added if isinstance(added, dict) else {e["name"]: e for e in FEEDS}[added]
            fixture.sources.sources[entry["name"]] = SourceConfig.model_validate(entry)
        return web.json_response({"ok": True})

    signed_in = True

    async def sign(request: web.Request) -> web.Response:
        nonlocal signed_in
        signed_in = await request.json()
        return web.json_response({"ok": True})

    holding = False

    def queued(since: timedelta = timedelta()) -> dict:
        return {"live": True, "queued_at": (datetime.now(UTC) - since).isoformat()}

    async def run_becomes(request: web.Request) -> web.Response:
        nonlocal holding
        body = await request.json()
        if "hold" in body:
            holding = body["hold"]
            if fixture.start and not holding:
                fixture.start, fixture.queue = None, queued()
        if "refuse" in body:
            fixture.start = {**fixture.start, "live": False, "error": body["refuse"]}
        if "live" in body:
            fixture.queue = queued(timedelta(seconds=65))
        if status := body.get("end"):
            fixture.queue = {**fixture.queue, "live": False}
            if status != "lost":
                url = f"{request.url.origin()}{HOSTED_ISSUE}" if status == "ok" else None
                run_log.record(status, ISSUE_PERIOD, digest_url=body.get("url", url))
            fixture.made = status == "ok"
            fixture.unpublished = status == "publish_failed"
        return web.json_response({"ok": True})

    async def start_hosted_run(request: web.Request) -> web.Response:
        fixture.runs.append((request.query["period"], request.query["date"]))
        if kind == "hosted-refused":
            return web.json_response({"ok": False, "error": RUN_REFUSAL}, status=429)
        if holding:
            fixture.start = {"live": True, "at": datetime.now(UTC).isoformat(), "error": None}
        else:
            fixture.queue = queued()
        return web.json_response({"ok": True, "started": True}, status=202)

    async def read_inbox(request: web.Request) -> web.Response:
        if kind == "hosted-first-issue-no-inbox":
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        return web.json_response({"address": INBOX_ADDRESS, "messages": []})

    async def issue_page(request: web.Request) -> web.Response:
        return web.Response(text="<h1>The first issue</h1>", content_type="text/html")

    @web.middleware
    async def tell_queue(request: web.Request, handler):
        response = await handler(request)
        if request.path != "/api/onboarding/first-issue":
            return response
        answer = json.loads(response.text)
        held = {"made": fixture.made, "unpublished": fixture.unpublished, "mail": fixture.mail}
        return web.json_response(answer | held | {"queue": fixture.queue, "start": fixture.start})

    @web.middleware
    async def root(request: web.Request, handler):
        if request.path != "/":
            return await handler(request)
        fixture.roots += 1
        raise web.HTTPFound(f"{PAGE}#first-issue")

    @web.middleware
    async def ask_sign_in(request: web.Request, handler):
        if not signed_in and request.method == "GET" and request.path.startswith("/api/"):
            raise web.HTTPFound("/login")
        return await handler(request)

    @web.middleware
    async def save_lane(request: web.Request, handler):
        if (request.method, request.path) != ("POST", "/api/sources"):
            return await handler(request)
        body = await request.json()
        if set(body) != {"name", "lane"}:
            return await handler(request)
        source = fixture.sources.sources.get(body["name"])
        if not source:
            refusal = {"ok": False, "reason": "source_missing", "error": "No such source."}
            return web.json_response(refusal, status=404)
        try:
            fixture.sources.upsert(source.model_copy(update={"lane": body["lane"]}))
        except RuntimeError as error:
            return web.json_response({"ok": False, "error": str(error)}, status=502)
        return web.json_response({"ok": True, "name": body["name"]})

    @web.middleware
    async def offer_feeds(request: web.Request, handler):
        if request.path != "/api/onboarding/feeds":
            return await handler(request)
        topics = [{"id": key, "label": label} for key, label in LABELS.items()]
        awaiting = not fixture.sources.sources
        offered = {"awaiting": awaiting, "topics": topics, "feeds": FEEDS}
        if kind.endswith("-cap"):
            offered["max_sources"] = FEED_CAP
        return web.json_response(offered)

    app.middlewares.extend([offer_feeds, ask_sign_in, tell_queue, root, save_lane])
    app.router.add_post("/run", start_hosted_run)
    app.router.add_post("/probe/run", run_becomes)
    app.router.add_get(HOSTED_ISSUE, issue_page)
    app.router.add_post("/probe/session", sign)
    app.router.add_get("/api/inbox", read_inbox)
    app.router.add_get("/api/account/mcp", read_token)
    app.router.add_post("/api/account/mcp", make_token)
    app.router.add_post("/probe/agent", agent_adds)


def build_fixture(kind: str) -> Fixture:
    """A deployment the wizard is for, or one of the two it is not.

    `empty` has a writable, empty source table, which is what waiting for
    onboarding is; `empty-largest` is that page at the largest type size, and
    `refuses-one` is that table turning `REFUSED` down once. `has-sources` has
    one source, so the wizard opens without the feed list, and `partial` has no
    writable table at all, so it has no wizard. `cards` holds `CARDS_TABLE`, so the votes
    step deals `CARDS` and names `QUIET`; `cards-largest` is it at the largest type size, and
    `cards-slow` takes `SLOW_SECONDS` to read its feeds, as `own-feed-slow`
    takes them to check a pasted address. The `first-issue`
    ones hold `A_SOURCE` and a clock pinned at `BETWEEN`, and their runs end as
    `RUN_ENDS` says; `first-issue-early`'s clock is at `EARLY`. The basics step
    opens on the browser's own values where a setting is unset or the table has no
    source, so the stored values win only on a fixture with one: `no-timezone` is
    `has-sources` with no zone stored, `unlisted` is it storing a language and a zone
    neither list holds (`FIXTURE_VALUES`), and `empty-english` is `empty` storing
    English, which a browser asking for another language is offered over. `fresh`
    stores no setting at all, and `fresh-largest` is it at the largest type size; `answered`
    stores only what the first step saves, so the first-issue step can read its key;
    `trial` has every step but the
    model step answered and `TRIAL_PUSHED` stored, as a trial's first boot leaves it;
    `model-skipped` has the same answers, none of the tuned settings and `A_SOURCE`.
    `zh-hant` is `empty` storing zh-Hant, the one language here with a UI catalog
    of its own, so its page is worded in Chinese. The `hosted` ones serve the hosted Worker's
    wizard with its import from an AI tool (`add_hosted_routes`), over an empty table:
    `hosted-largest` at the largest type size (`hosted-zh-largest` the zh-Hant one),
    `hosted-held` with an MCP token that manages
    sources and `hosted-read-only` with one that does not, `hosted-has-pick` with the first of
    `PICKS` in the table, `hosted-first-issue` as `first-issue`, `hosted-refused` as it with every
    run refused, `hosted-first-issue-no-inbox` as it with `GET /api/inbox` failing, and `hosted-zh`
    as `zh-hant`.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown fixture {kind!r}")
    settings = FakeSettings()
    table = {"Simon Willison": A_SOURCE} if kind == "has-sources" else {}
    if kind.startswith("cards"):
        table = dict(CARDS_TABLE)
    if kind == "hosted-has-pick":
        table = {PICKS[0]["name"]: SourceConfig.model_validate(PICKS[0])}
    if kind.endswith("-table"):
        table = dict(HELD_TABLE)
    if kind.startswith(("first-issue", "hosted-first-issue")) or kind in (
        "hosted-refused",
        "model-skipped",
        "no-timezone",
        "unlisted",
    ):
        table = {A_SOURCE.name: A_SOURCE}
    run_log = None if kind == "partial" else FakeRunLog()
    refuse = {REFUSED["name"]} if kind == "refuses-one" else set()
    store = None if kind == "partial" else FakeSourceStore(table, refuse)
    articles = None if kind == "partial" else FakeArticleStore()
    edge = FakeRssEdge(SLOW_SECONDS if kind == "cards-slow" else 0)
    server = TriageServer(
        settings=settings,
        values=dict(FIXTURE_VALUES.get(kind, PROBE_VALUES)),
        source_store=store,
        article_store=articles,
        onboarding_articles=None if kind == "partial" else OnboardingArticles(edge),
        feed_checker=None
        if kind == "partial"
        else FeedChecker(FakeHttp(SLOW_SECONDS if kind == "own-feed-slow" else 0)),
        digest_store=None if kind == "partial" else FakeDigestStore(),
        run_log=run_log,
        clock=(lambda: EARLY) if kind == "first-issue-early" else (lambda: BETWEEN),
        # The wizard runs on a local install, whose store is the SQLite file (ADR-0044).
        store_is_local=articles is not None,
    )
    if kind.startswith("hosted"):
        server._onboarding_page = lambda language: render_onboarding_page(
            language, READER_SITE_LINKS, ONBOARDING_HIDDEN_STEPS, agent_import=True
        )
    if kind.endswith("-largest"):
        render = server._onboarding_page
        server._onboarding_page = lambda language: at_largest_type_scale(render(language))

    fixture = Fixture(server._app, settings, settings.calls, store, articles)

    # Each source body as it arrived, before the route reads it as a
    # `SourceConfig`, which would drop a field the page should not have sent.
    @web.middleware
    async def record_posts(request: web.Request, handler):
        if request.method == "POST" and request.path == "/api/sources":
            fixture.posted.append(await request.json())
        return await handler(request)

    server._app.middlewares.append(record_posts)
    if kind.startswith("hosted"):
        add_hosted_routes(server._app, fixture, kind, run_log)
        return fixture
    ends = list(RUN_ENDS.get(kind, []))

    # The app Worker's `POST /run?period=&date=`, which the container does not
    # serve either: it starts the run and answers at once, and the run records
    # its row. As the Worker does, it takes a date only for today or yesterday
    # in the deployment's time zone, here on the fixture's own clock.
    today = server._clock().date()
    known = {today.isoformat(), (today - timedelta(days=1)).isoformat()}

    async def start_run(request: web.Request) -> web.Response:
        period = request.query.get("period")
        date = request.query.get("date")
        if period not in ("morning", "evening"):
            return web.json_response(
                {"error": "period must be one of morning, evening"}, status=400
            )
        if date is not None and date not in known:
            return web.json_response({"error": "date must be today or yesterday"}, status=400)
        fixture.runs.append((period, date))
        if ends:
            status = ends.pop(0)
            dated = date or today.isoformat()
            url = f"https://cyris.example/{dated}-{period}" if status == "ok" else None
            error = FAILURE if status == "error" else None
            run_log.record(status, period, digest_url=url, error=error)
        return web.json_response({"started": "run", "at": datetime.now(UTC).isoformat()})

    server._app.router.add_post("/run", start_run)
    return fixture


@contextlib.contextmanager
def probe_environment() -> Iterator[SimpleNamespace]:
    """Answer the Discord, embedder and LLM probes and the mail send offline, from an empty
    directory.

    Each route reaches a third party on a real save, and the mail route also
    needs this deployment's Cloudflare credentials to get that far. Yields the
    patched edges so a caller can see they were the ones answering.
    """
    offline = DoctorCheck(name="probe", status="ok", detail=OFFLINE_DETAIL)
    discord = mock.AsyncMock(return_value=offline)
    embedder = mock.AsyncMock(return_value=offline)
    llm = mock.AsyncMock(return_value=offline)
    egress = mock.AsyncMock(return_value={})
    mail = mock.AsyncMock(return_value="delivered")
    present = {
        "CLOUDFLARE_ACCOUNT_ID": "cyris-probe-account",
        "CLOUDFLARE_API_TOKEN": "cyris-probe-token",
        PROBE_LLM_KEY: "cyris-probe-key",
    }
    with (
        tempfile.TemporaryDirectory(prefix="onboarding-probe-") as home,
        contextlib.chdir(home),
        mock.patch.dict(os.environ, present),
        mock.patch("cyris.entrypoints.triage_server.probe_discord", discord),
        mock.patch("cyris.entrypoints.triage_server.probe_embedder", embedder),
        mock.patch("cyris.diagnostics.doctor.probe_llm", llm),
        mock.patch("cyris.diagnostics.doctor.probe_egress", egress),
        mock.patch("cyris.adapters.mail.send_mail", mail),
    ):
        # Restored with the rest of the environment when the patch ends.
        for name in CLEARED_KEYS:
            os.environ.pop(name, None)
        yield SimpleNamespace(discord=discord, embedder=embedder, llm=llm, mail=mail)


def rewrite_post(path: str, mutation: str) -> str:
    """A preload that changes the body of the page's POST to `path` before it leaves."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = (input, init) => {{
  if (String(input).endsWith({json.dumps(path)}) && init && init.method === "POST") {{
    const body = JSON.parse(init.body);
    {mutation}
    init = {{...init, body: JSON.stringify(body)}};
  }}
  return realFetch(input, init);
}};
}}
"""


# The second card dealt carries a URL no feed holds, as one a feed rotated out
# after the cards were dealt: the votes route then finds no such article.
GONE_CARD = """{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const response = await realFetch(input, init);
  if (!String(input).endsWith("/api/onboarding/cards")) return response;
  const body = await response.json();
  body.cards[1].url = "https://gone.test/rolled-off";
  return new Response(JSON.stringify(body), {status: response.status});
};
}"""


def pin_zone(zone: str) -> str:
    """A preload: the browser reports `zone` as its own zone, whatever the machine's is."""
    return f"""{{
const realOptions = Intl.DateTimeFormat.prototype.resolvedOptions;
Intl.DateTimeFormat.prototype.resolvedOptions = function () {{
  return {{...realOptions.call(this), timeZone: {json.dumps(zone)}}};
}};
}}"""


# The browser reports `BROWSER_ZONE` as its own zone, whatever the machine's is.
PIN_ZONE = pin_zone(BROWSER_ZONE)

# The UTC hours the hosted operator's backup keeps clear (`backupHours()` in
# workers/app/src/hosted_backup.js), as the hosted Worker names them in GET /api/settings.
BACKUP_HOURS = [4, 5, 6]


def hosted_tenant(*, stored_hour: int, zone: str, fail_first_schedule: bool = False) -> str:
    """A preload: this page is a hosted tenant's, whose one publish hour is `stored_hour`.

    GET /api/settings answers the hosted edition's limits, with one hour and the backup's hours,
    and the stored schedule is that one hour. POST /api/settings/schedule never reaches the
    server, which holds a self-hosted two, but is answered here and each body kept in
    `window.__schedules`; the first is refused when `fail_first_schedule`. The browser's own
    zone is `zone`.
    """
    refused = json.dumps(
        {"ok": False, "error": "cyris-probe: the schedule was refused", "field": SCHEDULE_FIELD}
    )
    return (
        pin_zone(zone)
        + f"""{{
const realFetch = window.fetch;
window.__schedules = [];
window.fetch = async (input, init) => {{
  const url = String(input);
  if (url.endsWith("/api/settings") && !(init && init.method)) {{
    const body = await (await realFetch(input, init)).json();
    body.limits = {{...body.limits, digest_times_min: 1, digest_times_max: 1,
      backup_hours_utc: {json.dumps(BACKUP_HOURS)}}};
    body.values[{json.dumps(SCHEDULE_FIELD)}] = [{json.dumps(f"{stored_hour:02d}:00")}];
    return new Response(JSON.stringify(body), {{status: 200}});
  }}
  if (url.endsWith("/api/settings/schedule") && init && init.method === "POST") {{
    window.__schedules.push(JSON.parse(init.body).times);
    const refuse = {json.dumps(fail_first_schedule)} && window.__schedules.length === 1;
    return new Response(refuse ? {json.dumps(refused)} : JSON.stringify({{ok: true}}),
      {{status: refuse ? 400 : 200}});
  }}
  return realFetch(input, init);
}};
}}"""
    )


# A sabotage: Skip presses Next, so a step the reader skipped is saved after all.
SKIP_SAVES = """{
document.addEventListener("DOMContentLoaded", () => {
  const skip = document.getElementById("o-skip");
  skip.addEventListener("click", (e) => e.stopImmediatePropagation(), true);
  skip.addEventListener("click", () => document.getElementById("o-next").click(), true);
});
}"""


# The wizard's way out, kept on the page: a press on Finish records where it leads
# in `window.__left` instead of leaving, so the check can read it afterwards.
# Storage the browser refuses, as with site data blocked: every write throws.
NO_STORAGE = """{
Storage.prototype.setItem = () => { throw new DOMException("blocked", "SecurityError"); };
}"""

STAY = """{
document.addEventListener("click", (e) => {
  const finish = e.target.closest && e.target.closest("#o-finish");
  if (!finish) return;
  e.preventDefault();
  window.__left = finish.getAttribute("href");
}, true);
}"""

# A sabotage: Skip on the last step presses Start, so a skipped first issue runs after all.
SKIP_STARTS = """{
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("o-skip").addEventListener("click", (e) => {
    e.stopImmediatePropagation();
    document.getElementById("o-start").click();
  }, true);
});
}"""

# A sabotage: the first issue before the morning is dated today, a key the
# 20:00 tick stores over.
RUN_TODAY = """{
const realFetch = window.fetch;
window.fetch = (input, init) => {
  if (String(input).startsWith("/run?")) {
    input = String(input).replace("date=2026-10-19", "date=2026-10-20");
  }
  return realFetch(input, init);
};
}"""

# A sabotage: the run is started for the evening, which the 20:00 tick stores over.
RUN_EVENING = """{
const realFetch = window.fetch;
window.fetch = (input, init) => {
  if (String(input).startsWith("/run?")) {
    input = String(input).replace("period=morning", "period=evening");
  }
  return realFetch(input, init);
};
}"""


# The pool never arrives, as a request stalled behind a waking container: the
# opening must still reach its sentence and Show me how without it.
NO_HEADLINES = """{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/onboarding/headlines")
  ? new Promise(() => {}) : realFetch(input, init);
}"""


def settings_load_fails(how: str) -> str:
    """A preload: GET /api/settings answers with `how`, a promise for the response."""
    return f"""{{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/settings")
  ? {how} : realFetch(input, init);
}}"""


# A sabotage: no animation frame ever runs, so the stage never plays to its end.
NO_FRAMES = """{
window.requestAnimationFrame = () => 0;
}"""

# Every font any canvas is given, in `window.__fonts`, so a check can read the sizes the
# headline bitmaps are drawn at.
CANVAS_FONTS = """{
window.__fonts = [];
const font = Object.getOwnPropertyDescriptor(CanvasRenderingContext2D.prototype, "font");
Object.defineProperty(CanvasRenderingContext2D.prototype, "font", {
  get() { return font.get.call(this); },
  set(value) { window.__fonts.push(value); font.set.call(this, value); },
});
}"""

# What a frame spends, in `window.__spent`: text drawn or measured on the stage's own canvas, any
# canvas filter set to something, and the bitmaps the stage draws. Headlines are drawn to
# offscreen canvases once, so a frame spends no text.
FRAME_SPY = """{
window.__spent = {text: 0, filter: 0, images: 0};
const proto = CanvasRenderingContext2D.prototype;
const stage = (context) => context.canvas.id === "o-canvas";
for (const name of ["fillText", "strokeText", "measureText"]) {
  const real = proto[name];
  proto[name] = function (...args) {
    if (stage(this)) window.__spent.text++;
    return real.apply(this, args);
  };
}
const drawImage = proto.drawImage;
proto.drawImage = function (...args) {
  if (stage(this)) window.__spent.images++;
  return drawImage.apply(this, args);
};
const filter = Object.getOwnPropertyDescriptor(proto, "filter");
if (filter) {
  Object.defineProperty(proto, "filter", {
    get() { return filter.get.call(this); },
    set(value) { if (value !== "none") window.__spent.filter++; filter.set.call(this, value); },
  });
}
}"""

# Each bitmap the stage draws, in `window.__bitmaps`: a headline is one.
BITMAP_SPY = """{
window.__bitmaps = new Set();
const drawImage = CanvasRenderingContext2D.prototype.drawImage;
CanvasRenderingContext2D.prototype.drawImage = function (image, ...rest) {
  const own = this.canvas.id === "o-canvas";
  if (own && image instanceof HTMLCanvasElement) window.__bitmaps.add(image);
  return drawImage.call(this, image, ...rest);
};
}"""

# A sabotage: the pool holds three headlines, however many the stage is meant to draw.
THREE_HEADLINES = """{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/onboarding/headlines")
  ? realFetch(input, init).then((r) => r.json()).then((data) =>
      new Response(JSON.stringify({headlines: data.headlines.slice(0, 3)})))
  : realFetch(input, init);
}"""

# Every beat the opening enters, in order, in `window.__beats`.
BEAT_LOG = """{
window.__beats = [];
new MutationObserver((records) => {
  for (const record of records) window.__beats.push(record.target.dataset.beat);
}).observe(document, {attributes: true, subtree: true, attributeFilter: ["data-beat"]});
}"""

# A sabotage: the page is told the reader asked for no reduced motion.
MOTION_ALLOWED = """{
const realMatch = window.matchMedia;
window.matchMedia = (query) => query.includes("reduced-motion")
  ? realMatch("(min-width: 1000000px)") : realMatch(query);
}"""


def reduced_motion_switch(heard: bool = True) -> str:
    """A preload: reduced motion starts off, and `window.__reduce()` turns it on.

    The reader changes the preference mid-page, as a system setting does. With
    `heard` false the page is never told, a sabotage that leaves it moving.
    """
    return f"""{{
const realMatch = window.matchMedia;
const reduced = {{matches: false, media: "(prefers-reduced-motion: reduce)", listeners: []}};
reduced.addEventListener = (type, fn) => {{ if (type === "change") reduced.listeners.push(fn); }};
reduced.removeEventListener = () => {{}};
window.matchMedia = (query) => query.includes("reduced-motion") ? reduced : realMatch(query);
window.__reduce = () => {{
  reduced.matches = true;
  if ({json.dumps(heard)}) reduced.listeners.forEach((fn) => fn({{matches: true}}));
}};
}}"""


def dead(button: str) -> str:
    """A sabotage: the button is swapped for a copy, which carries none of its listeners."""
    return f"""$("#{button}").replaceWith($("#{button}").cloneNode(true));"""


PRELUDE = (
    base_prelude()
    + """
const setValue = (el, value) => {
  el.value = value;
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
};
// A select's option, added first when it lists none: a zone the browser offers
// that the server's own zone database may not know.
const offer = (el, value) => {
  if (![...el.options].some((option) => option.value === value)) el.add(new Option(value, value));
  setValue(el, value);
};
const options = (el) => [...el.options].map((option) => [option.value, option.textContent]);
const shownSteps = () => $$(".step").filter(visible).map((panel) => panel.dataset.step);
const marked = () => $$('#o-steps li[aria-current="step"]').map((item) => item.dataset.step);
const progress = () => $("#o-progress").textContent;
const notice = () => $("#o-result");
// A notice showing a save's result, not what the save is still doing.
const settled = () => visible(notice()) && notice().getAttribute("aria-busy") !== "true";
const onStep = (step) => waitFor(() => same(shownSteps(), [step]), `the ${step} step`);
const press = (id) => $(`#${id}`).click();
// The stored settings arrived: the step's own values are in its fields.
const loaded = () => waitFor(() => $("#o-timezone").value && !$("[data-loading]"), "the settings");
const skipTo = async (step) => {
  for (let left = 12; left > 0 && shownSteps()[0] !== step; left--) {
    press("o-skip");
    await sleep(25);
  }
  return onStep(step);
};
const marks = () => $$('.step:not([hidden]) [aria-invalid="true"]').map((el) => el.id);
// The sources step, drawn: its topic tiles, or the line saying the table has
// sources. A feed row shows only on the feeds screen, once one of its topics
// is chosen.
const topicRows = () => $$("#o-topics .tile");
const feedRows = () => $$("#o-feeds .choice");
const feedsDrawn = () => waitFor(
  () => topicRows().length || visible($("#o-feeds-had")), "the feed list");
const rowIn = (rows, name) => rows.find((row) => $(".name", row).textContent === name);
const rowNamed = (name) => rowIn(feedRows(), name);
const shownFeeds = () => feedRows().filter(visible).map((row) => $(".name", row).textContent);
const groupsShown = () => $$("#o-feeds fieldset").filter(visible)
  .map((set) => $("legend", set).textContent);
const topicTile = (label) => rowIn(topicRows(), label);
const topicChosen = (label) => topicTile(label).getAttribute("aria-pressed") === "true";
// Idempotent: a topic already chosen stays chosen.
const choose = (label) => { if (!topicChosen(label)) topicTile(label).click(); };
const unchoose = (label) => { if (topicChosen(label)) topicTile(label).click(); };
// The step's two screens: the topics, then their feeds, each with its own hash.
const topicsScreen = () => visible($("#o-topics-screen"));
const feedsScreen = () => visible($("#o-feeds-screen"));
const toFeeds = async () => {
  if (!feedsScreen()) press("o-next");
  await waitFor(feedsScreen, "the feeds screen");
};
const toTopics = async () => {
  if (!topicsScreen()) press("o-back");
  await waitFor(topicsScreen, "the topics screen");
};
const picked = () => $("#o-picked").textContent;
// "Add your own feed": its rows under Your feeds, and its own notice.
const ownRows = () => $$("#o-own .choice");
const ownNotice = () => $("#o-own-result");
const ownSettled = () => visible(ownNotice()) && ownNotice().getAttribute("aria-busy") !== "true";
const addOwn = async (url) => {
  setValue($("#o-own-url"), url);
  press("o-own-add");
  await waitFor(ownSettled, "the feed check");
};
const pick = (name) => { rowNamed(name).querySelector("input").click(); };
// The votes step, dealt: its cards, or the line saying there is nothing to vote on.
const cardRows = () => $$("#o-cards .vote-card");
const cardsDrawn = () => waitFor(
  () => cardRows().length || visible($("#o-cards-none")), "the cards");
const cardTitle = (row) => $(".title", row).textContent;
const cardSource = (row) => $(".label", row).textContent;
const vote = (index, answer) => { $(`button[data-vote="${answer}"]`, cardRows()[index]).click(); };
// The first-issue step, read: its plan, or the reason it could not be read.
const issueRead = () => waitFor(
  () => !visible($("#o-issue-loading")) && (visible($("#o-issue-plan")) || visible(notice())),
  "the first issue's plan");
const plan = () => $("#o-issue-plan").textContent;
// The run's outcome, read from its row: the page reads one every few seconds.
const runEnded = () => waitFor(settled, "the run's outcome", RUN_READ_MS);
// The opening: the beat its stage is in, and whether its sentence shows.
const beat = () => $("#o-opening").dataset.beat;
const claimShown = () => visible($("#o-claim")) && !$("#o-claim").hasAttribute("data-held");
const ended = () => claimShown() && visible($("#o-show"));
const playing = () => waitFor(beat, "the opening");
// The three cards are in: shown whole, and no longer on their way.
const cardsIn = () => $$(".opening-card").every((card) => {
  const style = getComputedStyle(card);
  return style.opacity === "1" && style.transform === "none";
});
// The pool has answered and been drawn: a still frame read before then would
// change when it lands.
const poolDrawn = async () => {
  await waitFor(() => performance.getEntriesByType("resource")
    .some((e) => e.name.endsWith("/api/onboarding/headlines")), "the headlines");
  await sleep(100);
};
// The basics step's reading of the browser has run: it waits on the feed list,
// whose answer says whether the table has a source, and the settings.
const detected = async () => {
  await loaded();
  await waitFor(() => performance.getEntriesByType("resource")
    .some((e) => e.name.endsWith("/api/onboarding/feeds")), "the feed list read");
  await sleep(100);
};
const toClaim = async () => {
  await playing();
  press("o-skip-intro");
  await waitFor(ended, "the claim");
};
// The page scrolls neither way: its document is no taller or wider than the window.
const scrolls = () => {
  const el = document.documentElement;
  return el.scrollHeight > innerHeight || el.scrollWidth > el.clientWidth
    ? `${el.scrollWidth}x${el.scrollHeight} in ${el.clientWidth}x${innerHeight}` : "";
};
// The model step, read: its providers drawn, and its fold's fields, each read off
// its control as its route would store it: the choice checked, a number, a switch,
// the reader's own words, or a trimmed name. The page's own reader is inside its
// module, out of a check's reach.
const modelDrawn = () => waitFor(() => $$("#o-providers .choice").length, "the providers");
const providerRadio = (name) => $(`#o-providers input[value="${name}"]`);
const foldFields = () => $$("#o-advanced [data-key]").filter((f) => !f.hidden);
const foldKeys = () => foldFields().map((f) => f.dataset.key);
const foldValue = (key) => {
  const field = $(`#o-advanced [data-key="${key}"]`);
  const el = field.querySelector(".choices, input, select, textarea");
  if (el.classList.contains("choices")) return el.querySelector("input:checked")?.value ?? null;
  if (el.dataset.kind === "number") return el.value === "" ? null : Number(el.value);
  if (el.dataset.kind === "bool") return {true: true, false: false}[el.value] ?? null;
  return el.dataset.kind === "prose" ? el.value : el.value.trim();
};
// The first-issue step turns vote similarity on once it has sources: its save has
// answered when the browser holds the request's timing, and the page has drawn
// the answer a moment later.
const voteSimilaritySaved = async () => {
  await waitFor(() => performance.getEntriesByType("resource")
    .some((e) => e.name.endsWith("/api/settings/vote-similarity")), "the vote similarity save");
  await sleep(100);
};
// The hosted import dialog: the view it shows, what it lists, and the AI tool adding sources.
const BASELINE = "cyris-onboarding-agent-baseline";
const agentView = () => $$("#o-agent [data-view]").find(visible)?.dataset.view;
const onView = (name, ms) => waitFor(() => agentView() === name, `the ${name} view`, ms);
const waysShown = () => visible($("#o-ways"));
const dialogOpen = () => $("#o-agent").open;
// Open, its sources read once, so an import is told from what was held.
const openImport = async (id = "o-way-agent") => {
  await waitFor(() => visible($(`#${id}`)), id);
  press(id);
  await waitFor(() => dialogOpen() && sessionStorage.getItem(BASELINE), "the import dialog");
};
const tokenRead = async () => {
  await waitFor(() => performance.getEntriesByType("resource")
    .some((e) => e.name.endsWith("/api/account/mcp")), "the token's state");
  await sleep(100);
};
const tool = (index) => $$("#o-agent-tools button")[index].click();
const importWayShown = () => waitFor(() => visible($("#o-way-import")), "the import way");
// An import left pending on the ways, which a tab keeps beside the baseline.
const PENDING = "cyris-onboarding-agent-pending";
const pendingShown = () => visible($("#o-pending"));
// Sent from the sources step to ask a tool, Claude Code on the held key, and the dialog closed.
const leftAsking = async () => {
  await openImport();
  await chooseHeld();
  press("o-agent-go-on");
  await onView("ask");
  press("o-agent-close");
  await waitFor(() => !dialogOpen(), "the dialog closing");
};
// The token as the dialog shows it: inside the line or the message it fills in.
const keyOnScreen = () => $("#o-agent-command").textContent + $("#o-agent-setup").textContent;
// With no token held, choosing a tool that takes one (Claude Code by default) makes it; with one,
// it offers to go on.
const makeToken = async (index = 1) => {
  tool(index);
  await waitFor(keyOnScreen, "the token");
};
const chooseHeld = async (index = 1) => {
  tool(index);
  await waitFor(() => visible($("#o-agent-replace")), "the held token");
};
// The confirm screen, and a source's lanes on it or in the dialog, the chosen one starred.
const confirmScreen = () => visible($("#o-lanes"));
const toConfirm = () => waitFor(confirmScreen, "the confirm screen");
const laneRows = () => $$(".lane-list li").filter(visible);
const lanesOf = (name) => $$(".seg button",
  laneRows().find((li) => $(".name", li).textContent === name));
const lanes = (name) => lanesOf(name)
  .map((el) => (el.getAttribute("aria-pressed") === "true" ? "*" : "") + el.textContent).join(" ");
const setLane = (name, lane) => lanesOf(name).find((el) => el.textContent === lane).click();
const agentTitle = () => $("#o-agent-title").textContent;
// The last step's quiet page, what it says, and what becomes of the run it waits on.
const waiting = () => visible($("#o-wait"));
const waitSays = () => $("#o-wait-heading").textContent;
const onWait = (words, ms = 8000) => waitFor(() => waiting() && waitSays() === words, words, ms);
const runDoes = (what) => tell("/probe/run", what);
// The sentences an element says outright, but for a message to copy: none of a fold's.
const sentences = (el) => $$("p, li", el)
  .filter((one) => visible(one) && !one.closest("details") && !one.matches(".agent-prompt"))
  .filter((one) => !$("code, .btn, .name", one) && !one.closest(".lane-help, .agent-steps"))
  .flatMap((one) => one.textContent.split(/[.!?](?:\\s|$)/)).filter((one) => one.trim());
// What the quiet page must not show with it: the wizard's head, its step list, its buttons, a step.
const loud = () => [".page-head", "#o-steps", ".step-nav", ".step"]
  .filter((selector) => $$(selector).some(visible));
const tell = (url, body) => fetch(url, {method: "POST",
  headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
const agentAdds = (...entries) => tell("/probe/agent", entries);
const agentSays = () => visible($("#o-agent-result")) ? $("#o-agent-result").textContent : "";
const rowOf = (name) => $$("#o-agent-list li").find((li) => $(".name", li).textContent === name);
const removeRow = (name) => [1, 2].forEach(() => $(".danger", rowOf(name)).click());
const comeBack = () => window.dispatchEvent(new Event("focus"));
const imported = () => $$("#o-agent-list .name").map((el) => el.textContent);
// The wizard's own import: a file picked into its hidden input, and what the screen then shows.
const chooseBytes = (bytes) => {
  const input = $("#o-own-file");
  const picked = new DataTransfer();
  picked.items.add(new File([new Uint8Array(bytes)], "feeds.opml"));
  input.files = picked.files;
  input.dispatchEvent(new Event("change", {bubbles: true}));
};
const chooseText = (text) => chooseBytes(new TextEncoder().encode(text));
const importReady = () => waitFor(() => visible($("#o-own-import")) && !$("#o-own-import").disabled,
  "the import button");
const fromFile = async (bytes) => {
  await importReady();
  chooseBytes(bytes);
  await waitFor(ownSettled, "the import");
};
const ownNames = () => ownRows().map((row) => $(".name", row).textContent);
const importOf = async (...entries) => {
  await agentAdds(...entries);
  // A read already out may have left before the tool added them.
  await sleep(100);
  comeBack();
  await onView("confirm", 8000);
};
""".replace("RUN_READ_MS", str(RUN_READ_MS))
)


def _calls(*wanted: dict) -> Callable[[Fixture], str | None]:
    """A receipt: the settings home took exactly these writes, in order."""
    return lambda fixture: None if fixture.calls == list(wanted) else f"writes: {fixture.calls}"


def _sources(*wanted: dict) -> Callable[[Fixture], str | None]:
    """A receipt: the table stored exactly these list entries, field for field, in order.

    Each stored row is read back in the entry's own fields but `topics`, which
    is the list's and not a source's, so a tag or a lane the page changed shows.
    """
    wanted = tuple(as_posted(entry) for entry in wanted)

    def receipt(fixture: Fixture) -> str | None:
        rows = fixture.sources.writes
        if len(rows) == len(wanted) and fixture.calls == []:
            pairs = zip(rows, wanted, strict=True)
            if all(
                row.model_dump(mode="json", include=set(entry)) == entry and row.type == "rss"
                for row, entry in pairs
            ):
                return None
        dumped = [row.model_dump(mode="json") for row in rows]
        return f"sources: {dumped}, settings: {fixture.calls}"

    return receipt


def _posted(*entries: dict) -> Callable[[Fixture], str | None]:
    """A receipt: each POST /api/sources body was its entry less `topics`, and the table took them.

    Read from the bodies as sent: the route reads a body as a `SourceConfig`,
    which drops `topics`, so the stored rows alone could not tell.
    """
    stored = _sources(*entries)

    def receipt(fixture: Fixture) -> str | None:
        if fixture.posted != [as_posted(entry) for entry in entries]:
            return f"posted: {fixture.posted}"
        return stored(fixture)

    return receipt


def _own_posted(fixture: Fixture) -> str | None:
    """A receipt: Next posted the own feed alone, as `OWN_BODY`, stored in the default lane."""
    rows = [row.model_dump(mode="json") for row in fixture.sources.writes]
    wanted = SourceConfig.model_validate(OWN_BODY).model_dump(mode="json")
    if fixture.posted == [OWN_BODY] and rows == [wanted] and fixture.calls == []:
        return None
    return f"posted: {fixture.posted}, sources: {rows}, settings: {fixture.calls}"


# A sabotage: the feed check answers that a page with no feed link is a feed.
CHECK_PASSES = f"""{{
const realFetch = window.fetch;
window.fetch = (input, init) => {{
  if (String(input).endsWith("/api/onboarding/feed-check")) {{
    const body = {{ok: true, name: "Bare", url: {json.dumps(BARE_HOME)}}};
    return Promise.resolve(new Response(JSON.stringify(body), {{status: 200}}));
  }}
  return realFetch(input, init);
}};
}}"""


def _both_untouched(fixture: Fixture) -> str | None:
    """A receipt: neither the settings home nor the table took a write."""
    return _sources()(fixture)


def _votes(*, up: tuple[int, ...] = (), down: tuple[int, ...] = ()) -> Callable:
    """A receipt: exactly these `CARDS` were stored, each with its verdict and a stamp.

    The step writes no setting: vote similarity is the first-issue step's.
    """
    wanted = {CARDS[i].url: ArticleState.ACCEPTED.value for i in up}
    wanted |= {CARDS[i].url: ArticleState.REJECTED.value for i in down}
    settings = []

    def receipt(fixture: Fixture) -> str | None:
        rows = fixture.articles.rows
        stored = {url: row["state"] for url, row in rows.items()}
        stamped = all(row["triaged_at"] for row in rows.values())
        no_source = fixture.sources.writes == []
        if stored == wanted and stamped and fixture.calls == settings and no_source:
            return None
        return f"articles: {rows}, settings: {fixture.calls}, sources: {fixture.sources.writes}"

    return receipt


_NOTHING_VOTED = _votes()


def _runs(
    *keys: tuple[str, str | None], settings: tuple[dict, ...] = ()
) -> Callable[[Fixture], str | None]:
    """A receipt: `POST /run` took exactly these (period, date), in order, and the
    settings home only these writes; no source was written."""

    def receipt(fixture: Fixture) -> str | None:
        ok = fixture.runs == list(keys) and fixture.calls == list(settings)
        if ok and not fixture.sources.writes:
            return None
        return f"runs: {fixture.runs}, settings: {fixture.calls}, sources: {fixture.sources.writes}"

    return receipt


def _choose(*topics: str) -> str:
    return "\n".join(f"choose({json.dumps(LABELS[topic])});" for topic in topics)


def _feeds_of(*topics: str) -> str:
    """Choose `topics` on the topics screen, then open the feeds screen."""
    return _choose(*topics) + "\nawait toFeeds();"


def _pick(*entries: dict) -> str:
    """Choose each entry's first topic, open the feeds screen, so its row shows, then check it."""
    topics = list(dict.fromkeys(entry["topics"][0] for entry in entries))
    return "\n".join(
        [_feeds_of(*topics), *(f"pick({json.dumps(entry['name'])});" for entry in entries)]
    )


# Typing into one step, by the step it belongs to.
TYPE_LANGUAGE = f"""
setValue($("#o-output-language"), {json.dumps(NEW_LANGUAGE)});
setValue($("#o-timezone"), {json.dumps(NEW_TIMEZONE)});
"""
TYPE_HOURS = """
setValue($("#o-morning"), "7");
setValue($("#o-evening"), "19");
"""
TYPE_WEBHOOK = f"""setValue($("#o-discord-webhook"), {json.dumps(NEW_WEBHOOK)});"""
TYPE_MAIL = f"""
setValue($("#o-email-to"), {json.dumps(NEW_MAIL_TO)});
setValue($("#o-email-from"), {json.dumps(NEW_MAIL_FROM)});
"""

# The page's GET /api/settings carries the header the app Worker sets on the cloud edition.
SIGNED_IN_AS_READER = f"""{{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/settings") && !(init && init.method)
  ? realFetch(input, {{...init, headers: {{
      ...(init && init.headers), {json.dumps(READER_EMAIL_HEADER)}: {json.dumps(READER_EMAIL)},
    }}}})
  : realFetch(input, init);
}}"""

# GET /api/settings answers as though this machine held no LLM key, so only None is
# ready; the server's own environment, and so its saves, are unchanged.
NO_KEYS = """{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const response = await realFetch(input, init);
  if (!String(input).endsWith("/api/settings") || (init && init.method)) return response;
  const body = await response.json();
  body.providers.forEach((p) => { if (p.env_var) p.configured = false; });
  return new Response(JSON.stringify(body), {status: response.status});
};
}"""

# What the fold shows on a fresh store: every starting value but vote similarity's
# switch, which the first-issue step turns on and has no field.
FOLD_STARTING = {k: v for k, v in STARTING_VALUES.items() if k != "vote_similarity.enabled"}
# A step's result notice, where one shows, is no error. A save that succeeds shows none:
# the next step opening is its receipt.
NO_ERROR = """
expect(!visible(notice()) || !notice().classList.contains("err"),
  `an error: ${notice().textContent}`);
"""


LANGUAGE_STORED = {"digest.output_language": NEW_LANGUAGE, "general.timezone": NEW_TIMEZONE}
HOURS_STORED = {"general.digest_schedule": ["07:00", "19:00"]}
WEBHOOK_STORED = {"notify.discord_webhook_url": NEW_WEBHOOK}
MAIL_STORED = {"notify.email_to": NEW_MAIL_TO, "notify.email_from": NEW_MAIL_FROM}

_CHECKS: list[Check] = [
    Check(
        id="a-zh-hant-deployment-is-worded-in-chinese",
        fixture="zh-hant",
        path=f"{PAGE}#sources",
        act="""
            await loaded();
            await feedsDrawn();
        """,
        script=f"""
            expect(document.documentElement.lang === "zh-Hant",
              `lang: ${{document.documentElement.lang}}`);
            expect(progress() === {json.dumps(ZH_PROGRESS, ensure_ascii=False)},
              `progress: ${{progress()}}`);
            const tiles = topicRows().map((tile) => $(".name", tile).textContent);
            expect(same(tiles, {json.dumps(ZH_TOPICS, ensure_ascii=False)}), `topics: ${{tiles}}`);
        """,
        # After the act: the progress line is written in English, as a script that
        # formats from no catalog would write it.
        sabotage="""$("#o-progress").textContent = "Step 2 of 6";""",
        receipt=_both_untouched,
    ),
    Check(
        id="a-browser-asking-for-chinese-opens-a-fresh-store-in-chinese",
        fixture="fresh",
        path=f"{PAGE}#basics",
        language=ZH_BROWSER,
        act="""
            await loaded();
        """,
        script=f"""
            expect(document.documentElement.lang === "zh-Hant",
              `lang: ${{document.documentElement.lang}}`);
            expect(progress() === {json.dumps(ZH_FIRST_STEP, ensure_ascii=False)},
              `progress: ${{progress()}}`);
        """,
        # After the act: the progress line is written in English, as a page that
        # ignored the browser's language would write it.
        sabotage="""$("#o-progress").textContent = "Step 1 of 6";""",
        receipt=_both_untouched,
    ),
    Check(
        id="opens-on-the-first-step",
        fixture="empty",
        path=PAGE,
        act="""
            await loaded();
            press("o-skip-intro");
            press("o-show");
            await onStep("basics");
        """,
        script="""
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            expect(location.hash === "#basics", `hash: ${location.hash}`);
            expect(same(marked(), ["basics"]), `marked: ${marked()}`);
            expect(progress() === "Step 1 of 6", `progress: ${progress()}`);
            expect(!visible($("#o-opening")), "the opening still shows");
            expect(!visible($("#o-back")), "Back shows on the first step");
            expect(visible($("#o-next")) && visible($("#o-skip")), "Next or Skip is hidden");
            expect(!visible($("#o-finish")), "Finish shows before the last step");
        """,
        sabotage="""$('.step[data-step="sources"]').hidden = false;""",
        receipt=lambda fixture: _calls()(fixture) or _both_untouched(fixture),
    ),
    Check(
        id="show-me-how-hands-focus-to-the-first-step",
        fixture="empty",
        path=PAGE,
        act="""
            await toClaim();
            $("#o-show").focus();
            press("o-show");
            await onStep("basics");
        """,
        script="""
            const heading = $('.step[data-step="basics"] h2');
            expect(document.activeElement === heading, `focus on ${named(document.activeElement)}`);
        """,
        sabotage="""document.activeElement.blur();""",
    ),
    Check(
        id="the-opening-shows-with-no-hash",
        fixture="empty",
        path=PAGE,
        act="await playing();",
        script="""
            expect(visible($("#o-opening")), "the opening is hidden");
            expect(location.hash === "", `hash: ${location.hash}`);
            const shown = [".page-head", "#o-steps", ".step-nav"].filter((s) => visible($(s)));
            expect(!shown.length, `on the opening: ${shown.join(" ")}`);
            expect(!shownSteps().length, `steps shown: ${shownSteps()}`);
            expect(visible($("#o-skip-intro")), "no Skip intro while it plays");
            expect(!visible($("#o-show")) && !claimShown(), "the claim shows before its beat");
            expect($("#o-stage").getAttribute("aria-hidden") === "true", "the stage is read aloud");
            expect($("#o-canvas").getAttribute("aria-hidden") === "true",
              "the canvas is read aloud");
        """,
        sabotage="""$(".page-head").hidden = false;""",
    ),
    Check(
        id="the-beats-run-overload-calm-claim-in-order",
        fixture="empty",
        path=PAGE,
        preload=BEAT_LOG,
        act="""await waitFor(() => beat() === "claim", "the unfold", 15000);""",
        script="""
            expect(same(window.__beats, ["overload", "calm", "claim"]),
              `beats: ${window.__beats}`);
        """,
        sabotage="""window.__beats.reverse();""",
    ),
    Check(
        id="skip-intro-jumps-to-the-claim",
        fixture="empty",
        path=PAGE,
        act="await toClaim();",
        script="""
            expect(claimShown(), "the sentence is hidden");
            expect(visible($("#o-show")), "no Show me how");
            expect(!visible($("#o-skip-intro")), "Skip intro still shows");
            await waitFor(cardsIn, "the cards", 2000);
        """,
        sabotage="""$("#o-claim").hidden = true;""",
    ),
    Check(
        id="skip-intro-hands-focus-to-show-me-how",
        fixture="empty",
        path=PAGE,
        act="""
            await playing();
            $("#o-skip-intro").focus();
            press("o-skip-intro");
            await waitFor(claimShown, "the claim");
        """,
        script="""
            expect(document.activeElement === $("#o-show"),
              `focus on ${named(document.activeElement)}`);
        """,
        sabotage="""$("#o-show").blur();""",
    ),
    Check(
        id="skip-intro-leaves-when-the-unfold-begins",
        fixture="empty",
        path=PAGE,
        act="""await waitFor(() => beat() === "claim", "the unfold", 15000);""",
        script="""
            expect(!visible($("#o-skip-intro")), "Skip intro outlasts the first two beats");
            expect(!visible($("#o-show")) && !claimShown(), "the sentence or Show me how is early");
        """,
        sabotage=restyle("#o-skip-intro[hidden] { display: inline-flex !important; }"),
    ),
    Check(
        id="focus-on-skip-intro-follows-it-to-show-me-how",
        fixture="empty",
        path=PAGE,
        act="""
            await playing();
            $("#o-skip-intro").focus();
            await waitFor(() => visible($("#o-show")), "Show me how", 15000);
        """,
        script="""
            expect(document.activeElement === $("#o-show"),
              `focus on ${named(document.activeElement)}`);
        """,
        sabotage="""$("#o-show").blur();""",
    ),
    Check(
        id="the-opening-ends-on-its-own",
        fixture="empty",
        path=PAGE,
        act="""await waitFor(ended, "the end of the unfold", 15000);""",
        script="""
            expect(claimShown() && visible($("#o-show")), "no sentence or Show me how");
            expect(!visible($("#o-skip-intro")), "Skip intro outlasts the sentence");
            await waitFor(cardsIn, "the cards", 2000);
        """,
        sabotage_preload=NO_FRAMES,
    ),
    Check(
        id="the-opening-ends-though-the-headlines-stall",
        fixture="empty",
        path=PAGE,
        preload=NO_HEADLINES,
        act="""await waitFor(ended, "the end of the unfold", 15000);""",
        script="""expect(claimShown() && visible($("#o-show")), "no sentence or Show me how");""",
        sabotage=restyle("#o-show { display: none !important; }"),
    ),
    Check(
        id="skip-intro-works-though-the-headlines-stall",
        fixture="empty",
        path=PAGE,
        preload=NO_HEADLINES,
        act="""
            await waitFor(() => visible($("#o-skip-intro")), "Skip intro");
            press("o-skip-intro");
            await waitFor(() => visible($("#o-show")), "Show me how", 1000);
        """,
        script="""expect(claimShown() && beat() === "claim", `beat: ${beat()}`);""",
        sabotage=restyle("#o-claim { display: none !important; }"),
    ),
    Check(
        id="reduced-motion-draws-the-end-though-the-headlines-stall",
        fixture="empty",
        path=PAGE,
        media=(("prefers-reduced-motion", "reduce"),),
        preload=NO_HEADLINES,
        act="""await waitFor(() => visible($("#o-show")), "Show me how", 1000);""",
        script="""
            expect(claimShown() && beat() === "claim", `beat: ${beat()}`);
            expect(cardsIn(), "the cards are not in");
        """,
        sabotage="""$("#o-claim").setAttribute("data-held", "");""",
    ),
    Check(
        id="reduced-motion-draws-the-end-at-once",
        fixture="empty",
        path=PAGE,
        media=(("prefers-reduced-motion", "reduce"),),
        act="""
            await waitFor(() => beat() === "claim", "the end", 1000);
            await poolDrawn();
            ctx.before = $("#o-canvas").toDataURL();
            await sleep(400);
        """,
        script="""
            expect(claimShown() && visible($("#o-show")), "no sentence or Show me how");
            expect($("#o-canvas").toDataURL() === ctx.before, "the stage still moves");
        """,
        sabotage_preload=MOTION_ALLOWED,
    ),
    Check(
        id="reduced-motion-shows-the-cards-and-sentence-with-no-skip",
        fixture="empty",
        path=PAGE,
        media=(("prefers-reduced-motion", "reduce"),),
        act="""await waitFor(() => visible($("#o-show")), "Show me how", 1000);""",
        script="""
            expect(cardsIn(), "a card is not in");
            expect(claimShown() && getComputedStyle($("#o-claim")).opacity === "1",
              "the sentence is not in");
            expect(!visible($("#o-skip-intro")), "Skip intro shows under reduced motion");
        """,
        sabotage="""$$(".opening-card")[1].style.opacity = "0";""",
    ),
    Check(
        id="reduced-motion-end-draws-the-logo-over-a-still-flow",
        fixture="empty",
        path=PAGE,
        media=(("prefers-reduced-motion", "reduce"),),
        act="""await waitFor(() => visible($("#o-show")), "Show me how", 1000);""",
        script="""
            const canvas = $("#o-canvas"), pen = canvas.getContext("2d");
            const frame = canvas.getBoundingClientRect();
            const slot = $("#o-slot").getBoundingClientRect();
            const k = canvas.width / frame.width;
            const pixel = (x, y) => pen.getImageData(Math.round((x - frame.left) * k),
              Math.round((y - frame.top) * k), 1, 1).data;
            const [r, g, b, a] = pixel(slot.left + slot.width / 2, slot.top + slot.height / 2);
            const accent = [191, 228, 122];
            expect(a > 240 && [r, g, b].every((v, i) => Math.abs(v - accent[i]) < 8),
              `the logo's centre is ${[r, g, b, a]}`);
            const deck = $("#o-deck").getBoundingClientRect();
            expect(slot.bottom <= deck.top, "the logo is below the cards");
            const band = pen.getImageData(0, 0, canvas.width,
              Math.max(1, Math.round((slot.top - frame.top) * k))).data;
            let lit = 0;
            for (let i = 3; i < band.length; i += 4) if (band[i] > 8) lit++;
            expect(lit > 200, `${lit} pixels of flow above the logo`);
        """,
        sabotage="""$("#o-canvas").getContext("2d").clearRect(0, 0, 100000, 100000);""",
    ),
    Check(
        id="the-cards-carry-the-layers-own-names",
        fixture="empty",
        path=PAGE,
        act="await toClaim();",
        script=f"""
            const labels = $$(".opening-card .label").map((el) => el.textContent);
            expect(same(labels, {json.dumps(LAYER_NAMES)}), `labels: ${{labels}}`);
            const count = $('[data-layer="topics"] .opening-count').textContent.trim();
            expect(count === {json.dumps(TOPICS_COUNT)}, `count line: ${{count}}`);
            const glance = $$('[data-layer="glance"] .opening-glance span');
            expect(glance.length === 2, `${{glance.length}} glance headlines`);
            expect(getComputedStyle(glance[1]).borderTopWidth === "1px",
              "no hairline between them");
            const loose = $$(".opening-card")
              .filter((card) => !card.closest('[aria-hidden="true"]'));
            expect(!loose.length, "a card is read aloud");
        """,
        sabotage="""$$(".opening-card .label")[1].textContent = "Cards";""",
    ),
    Check(
        id="a-frame-draws-bitmaps-and-no-text-or-filter",
        fixture="empty",
        path=PAGE,
        preload=FRAME_SPY,
        act="""
            await playing();
            await sleep(2500);
        """,
        script="""
            const spent = window.__spent;
            expect(spent.images > 0, "no bitmap is drawn");
            expect(spent.text === 0, `${spent.text} text calls on the stage canvas`);
            expect(spent.filter === 0, `${spent.filter} canvas filters set`);
        """,
        sabotage="""$("#o-canvas").getContext("2d").fillText("x", 0, 0);""",
    ),
    Check(
        id="the-opening-has-no-css-filter",
        fixture="empty",
        path=PAGE,
        act="await playing();",
        script="""
            const nodes = $$("#o-opening, #o-opening *");
            const bad = nodes.flatMap((el) => [null, "::before", "::after"].map((pseudo) =>
              [el, getComputedStyle(el, pseudo)])).filter(([, style]) =>
              style.filter !== "none" || (style.backdropFilter || "none") !== "none");
            expect(!bad.length, `filter on ${bad.map(([el]) => named(el))}`);
        """,
        sabotage="""$("#o-canvas").style.filter = "blur(2px)";""",
    ),
    *(
        Check(
            id=f"the-opening-draws-{count}-headlines-at-{width}",
            fixture="empty",
            path=PAGE,
            width=width,
            height=height,
            preload=BITMAP_SPY,
            act="""
                await playing();
                await sleep(900);
                window.__bitmaps.clear();
                await sleep(1800);
            """,
            script=f"""expect(window.__bitmaps.size === {count},
              `${{window.__bitmaps.size}} headlines drawn`);""",
            sabotage_preload=THREE_HEADLINES,
        )
        for count, width, height in ((12, 1280, 800), (6, 390, 844))
    ),
    *(
        Check(
            id=f"a-settings-load-{name}-shows-after-the-opening",
            fixture="empty",
            path=PAGE,
            preload=settings_load_fails(how),
            act="""
                await toClaim();
                press("o-show");
                await waitFor(() => visible($(`.step[data-step="basics"]`)), "the first step");
            """,
            script=f"""
                const text = $("#o-result").textContent;
                const shown = visible($("#o-result")) && text.includes({json.dumps(said)});
                expect(shown, `notice: ${{text}}`);
            """,
            sabotage="""$("#o-result").hidden = true;""",
        )
        for name, how, said in (
            (
                "failure",
                'Promise.reject(new TypeError("Failed to fetch"))',
                "Could not load settings",
            ),
            (
                "expired-session",
                'Promise.resolve(new Response("", {status: 401}))',
                "session has expired",
            ),
        )
    ),
    Check(
        id="reduced-motion-turned-on-mid-play-stills-the-stage",
        fixture="empty",
        path=PAGE,
        preload=reduced_motion_switch(),
        act="""
            await playing();
            await sleep(300);
            await poolDrawn();
            window.__reduce();
            await sleep(100);
            ctx.before = $("#o-canvas").toDataURL();
            await sleep(400);
        """,
        script="""
            expect(beat() === "claim" && claimShown(), `beat: ${beat()}`);
            expect($("#o-canvas").toDataURL() === ctx.before, "the stage still moves");
        """,
        sabotage_preload=reduced_motion_switch(heard=False),
    ),
    Check(
        id="reduced-motion-turned-on-after-the-claim-stills-the-stage",
        fixture="empty",
        path=PAGE,
        preload=reduced_motion_switch(),
        act="""
            await toClaim();
            await sleep(300);
            await poolDrawn();
            window.__reduce();
            await sleep(100);
            ctx.before = $("#o-canvas").toDataURL();
            await sleep(400);
        """,
        script="""expect($("#o-canvas").toDataURL() === ctx.before, "the stage still moves");""",
        sabotage_preload=reduced_motion_switch(heard=False),
    ),
    Check(
        id="the-opening-fits-390",
        fixture="empty",
        path=PAGE,
        width=390,
        height=844,
        act="await toClaim();",
        script="""
            const problem = scrolls();
            expect(!problem, problem);
            const box = (selector) => $(selector).getBoundingClientRect();
            const slot = box("#o-slot"), deck = box("#o-deck");
            const claim = box("#o-claim"), show = box("#o-show");
            expect(slot.top >= 0 && show.bottom <= innerHeight,
              `Show me how ends at ${show.bottom} in ${innerHeight}`);
            expect(slot.bottom <= deck.top, "the logo overlaps the cards");
            expect(deck.bottom <= claim.top, "the cards overlap the sentence");
        """,
        sabotage="""$("#o-opening").style.height = "1200px";""",
    ),
    Check(
        id="the-opening-stage-text-follows-the-type-scale",
        fixture="empty-largest",
        path=PAGE,
        preload=CANVAS_FONTS,
        act="""
            await playing();
            await waitFor(() => window.__fonts.some((f) => f.includes("Mono")), "the headlines");
        """,
        script=f"""
            const sizes = window.__fonts.filter((f) => !f.includes("Mono"))
              .map((f) => parseFloat(f.split(" ")[1]));
            const smallest = Math.min(...sizes);
            expect(sizes.length && smallest >= 22 * {LARGEST_TYPE_SCALE} - 0.01,
              `smallest headline ${{smallest}}px`);
        """,
        sabotage="""
            document.documentElement.style.setProperty("--type-scale", "1");
            window.__fonts.length = 0;
            $("#o-opening").style.height = "500px";
            await sleep(400);
        """,
    ),
    Check(
        id="the-opening-fits-1280x800",
        fixture="empty",
        path=PAGE,
        width=1280,
        height=800,
        act="await toClaim();",
        script="""
            const problem = scrolls();
            expect(!problem, problem);
            const box = (selector) => $(selector).getBoundingClientRect();
            const slot = box("#o-slot"), deck = box("#o-deck");
            const claim = box("#o-claim"), show = box("#o-show");
            expect(slot.top >= 0 && show.bottom <= innerHeight,
              `Show me how ends at ${show.bottom} in ${innerHeight}`);
            expect(slot.bottom <= deck.top, "the logo overlaps the cards");
            expect(deck.bottom <= claim.top, "the cards overlap the sentence");
        """,
        sabotage="""$("#o-opening").style.height = "1200px";""",
    ),
    Check(
        id="the-step-list-names-every-step",
        fixture="empty",
        path=FIRST,
        act="await loaded();",
        script="""
            const names = $$("#o-steps li").filter(visible).map((li) => li.dataset.step);
            const wanted = [
              "basics", "sources", "votes", "notify", "model", "first-issue",
            ];
            expect(same(names, wanted), `listed: ${names}`);
            const words = $$("#o-steps li").map((li) => li.textContent.trim());
            expect(words.every(Boolean), `an unnamed step: ${words.join("|")}`);
        """,
        sabotage="""$('#o-steps li[data-step="sources"]').hidden = true;""",
    ),
    Check(
        id="first-issue-starts-a-run-no-later-tick-replaces",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        script=f"""
            expect(plan() === {json.dumps(PLAN_TODAY)}, `plan: ${{plan()}}`);
            const text = notice().textContent;
            expect(!notice().classList.contains("err"), `an error: ${{text}}`);
            expect(text.includes({json.dumps(PUBLISHED)}), `notice: ${{text}}`);
            const read = $("#o-result a").getAttribute("href");
            expect(read === "{DIGEST_URL}", `Read it: ${{read}}`);
            expect(!visible($("#o-start")), "Start still shows once the issue is out");
            expect(visible($("#o-finish")), "no way out once the issue is out");
        """,
        sabotage_preload=RUN_EVENING,
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="first-issue-says-where-to-read-it",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        script=f"""
            const links = $$("#o-result a").map((a) => [a.textContent, a.getAttribute("href")]);
            const wanted = [["Read it", "{DIGEST_URL}"], ["archive", "{ARCHIVE_URL}"]];
            expect(same(links, wanted), `links: ${{JSON.stringify(links)}}`);
        """,
        sabotage="""$("#o-result a").removeAttribute("href");""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="first-issue-shows-the-run-while-it-is-out",
        fixture="first-issue-slow",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await waitFor(() => notice().textContent.startsWith("Building"), "the wait");
        """,
        script=f"""
            const text = notice().textContent;
            expect(visible(notice()), "nothing says the run is out");
            expect(notice().getAttribute("aria-busy") === "true", "the wait is not busy");
            expect(text.startsWith({json.dumps(BUILDING)}), `notice: ${{text}}`);
            expect(!visible($("#o-start")), "Start shows while the run is out");
            expect(!visible($("#o-back")) && !visible($("#o-skip")),
              "Back or Skip shows while the run is out");
            expect(visible($("#o-finish")), "no way out while the run is out");
        """,
        sabotage="""notice().removeAttribute("aria-busy");""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="first-issue-says-why-its-run-failed",
        fixture="first-issue-fails",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        script=f"""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${{text}}`);
            expect(text.includes("The run stopped with an error."), `notice: ${{text}}`);
            expect(text.includes({json.dumps(FAILURE)}), `notice: ${{text}}`);
            const again = $("#o-start");
            expect(visible(again) && again.textContent === "Try again",
              `no Try again: ${{again.textContent}}`);
            expect(visible($("#o-finish")), "no way out after the failure");
        """,
        sabotage="""$("#o-start").hidden = true;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="first-issue-tries-again-after-a-failure",
        fixture="first-issue-fails",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        # After the act, so the failed run's Try again is the one swapped.
        sabotage=dead("o-start"),
        gestures=({"press": "#o-start", "pointer": "mouse"}, {"release": True}),
        script="""
            await waitFor(() => notice().textContent.includes("published"), "the retry",
              RUN_READ_MS);
            expect(!notice().classList.contains("err"), `an error: ${notice().textContent}`);
        """.replace("RUN_READ_MS", str(RUN_READ_MS)),
        receipt=_runs(ISSUE_RUN, ISSUE_RUN, settings=ON),
    ),
    Check(
        id="first-issue-skipped-starts-no-run",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        preload=STAY,
        act="""
            await loaded();
            await issueRead();
            await waitFor(() => visible($("#o-skip")) && visible($("#o-start")), "Skip and Start");
        """,
        gestures=({"press": "#o-skip", "pointer": "mouse"}, {"release": True}),
        script="""
            await waitFor(() => window.__left, "the way out");
            expect(window.__left === "/settings?from=onboarding", `left for ${window.__left}`);
            // Long enough for a run the press started to reach the server.
            await sleep(500);
        """,
        sabotage_preload=SKIP_STARTS,
        receipt=_runs(settings=ON),
    ),
    Check(
        id="first-issue-before-the-morning-takes-yesterdays-evening",
        fixture="first-issue-early",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        script=f"""
            const text = notice().textContent;
            expect(plan().includes("first issue now, dated yesterday"), `plan: ${{plan()}}`);
            expect(plan().includes("08:00 and 20:00 Asia/Taipei"), `plan: ${{plan()}}`);
            expect(!notice().classList.contains("err"), `an error: ${{text}}`);
            expect(text.includes({json.dumps(PUBLISHED)}), `notice: ${{text}}`);
            const read = $("#o-result a").getAttribute("href");
            expect(read === "https://cyris.example/{YESTERDAY}-evening", `Read it: ${{read}}`);
        """,
        # The run is dated today instead: the 20:00 tick would store over it.
        sabotage_preload=RUN_TODAY,
        receipt=_runs(EARLY_RUN, settings=ON),
    ),
    Check(
        id="first-issue-turns-on-vote-similarity-with-no-vote",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            await voteSimilaritySaved();
        """,
        script="""
            const line = $("#o-vote-similarity");
            expect(!visible(line), `refused: ${line.textContent}`);
        """,
        sabotage_preload=rewrite_post("/api/settings/vote-similarity", "body.enabled = false;"),
        receipt=_calls(*ON),
    ),
    Check(
        id="first-issue-starts-though-vote-similarity-is-refused",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        preload=rewrite_post("/api/settings/vote-similarity", 'body.max_seeds = "many";'),
        act="""
            await loaded();
            await issueRead();
            await waitFor(() => visible($("#o-vote-similarity")), "the refusal");
            press("o-start");
            await runEnded();
        """,
        script=f"""
            expect(visible($("#o-vote-similarity")), "the refusal is not shown");
            const line = $("#o-vote-similarity").textContent;
            expect(line.startsWith("Vote similarity is still off"), `line: ${{line}}`);
            expect(line.includes("under Model in Settings"), `line: ${{line}}`);
            const text = notice().textContent;
            expect(text.includes({json.dumps(PUBLISHED)}), `notice: ${{text}}`);
        """,
        sabotage="""$("#o-vote-similarity").hidden = true;""",
        receipt=_runs(ISSUE_RUN),
    ),
    Check(
        id="first-issue-with-no-source-says-so",
        fixture="empty",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
        """,
        script=f"""
            expect(visible($("#o-issue-plan")), "nothing says there is no source");
            expect(plan().includes({json.dumps(NO_SOURCES)}), `plan: ${{plan()}}`);
            expect(!visible($("#o-start")), "Start shows with no source to read");
        """,
        sabotage="""$("#o-issue-plan").hidden = true;""",
        receipt=_runs(),
    ),
    Check(
        id="own-feed-joins-your-feeds-checked",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            setValue($("#o-own-url"), {json.dumps(OWN_HOME)});
        """,
        # After the act: Add is a copy, which carries none of its listeners.
        sabotage=dead("o-own-add"),
        gestures=({"press": "#o-own-add", "pointer": "mouse"}, {"release": True}),
        script=f"""
            await waitFor(() => ownRows().length, "the own feed's row");
            const row = ownRows()[0];
            const name = $(".name", row).textContent;
            expect(name === {json.dumps(OWN_NAME)}, `named ${{name}}`);
            expect($("input", row).checked, "the own feed starts unchecked");
            const legend = $("legend", row.closest("fieldset")).textContent;
            expect(legend === "Your feeds", `it sits under ${{legend}}`);
            expect(picked() === "1 feed picked.", `count: ${{picked()}}`);
            const text = ownNotice().textContent;
            expect(!ownNotice().classList.contains("err"), `an error: ${{text}}`);
            expect(!$("#o-own-url").value, "the address is still in the field");
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="own-feed-needs-no-topic",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            press("o-next");
            await waitFor(() => visible($("#o-own-url")), "the feeds screen");
            await addOwn({json.dumps(OWN_HOME)});
        """,
        script=f"""
            expect(location.hash === "#sources/feeds", `on ${{location.hash}}`);
            expect(!shownFeeds().length, `listed feeds with no topic: ${{shownFeeds().join("|")}}`);
            const names = ownRows().map((row) => $(".name", row).textContent);
            expect(same(names, [{json.dumps(OWN_NAME)}]), `own feeds: ${{names.join("|")}}`);
        """,
        # After the act: the own feed's row is gone, as if the screen had turned it away.
        sabotage='$("#o-own").replaceChildren();',
        receipt=_both_untouched,
    ),
    Check(
        id="own-feed-is-posted-by-next",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            await addOwn({json.dumps(OWN_HOME)});
            press("o-next");
            await onStep("votes");
        """,
        script=f"""
            {NO_ERROR}
        """,
        # The home page pasted is posted in place of the feed it links.
        sabotage_preload=rewrite_post("/api/sources", f"body.url = {json.dumps(OWN_HOME)};"),
        receipt=_own_posted,
    ),
    Check(
        id="own-feed-pressed-next-during-the-check-is-posted",
        fixture="own-feed-slow",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            setValue($("#o-own-url"), {json.dumps(OWN_HOME)});
            press("o-own-add");
            press("o-next");
            // Two slow fetches, the home page and its feed, before Next can save.
            await waitFor(() => same(shownSteps(), ["votes"]), "the votes step", 15000);
        """,
        script=f"""
            {NO_ERROR}
        """,
        sabotage_preload=rewrite_post("/api/sources", f"body.url = {json.dumps(OWN_HOME)};"),
        receipt=_own_posted,
    ),
    Check(
        id="own-feed-refused-says-why-and-adds-nothing",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            await addOwn({json.dumps(BARE_HOME)});
        """,
        script=f"""
            const text = ownNotice().textContent;
            expect(ownNotice().classList.contains("err"), `not an error: ${{text}}`);
            expect(text === {json.dumps(NO_FEED_LINK)}, `notice: ${{text}}`);
            expect(!ownRows().length, `${{ownRows().length}} own feeds listed`);
            expect(picked() === "0 feeds picked.", `count: ${{picked()}}`);
            const invalid = $("#o-own-url").getAttribute("aria-invalid") === "true";
            expect(invalid, "the field is not marked");
        """,
        sabotage_preload=CHECK_PASSES,
        receipt=_both_untouched,
    ),
    Check(
        id="own-feed-shows-the-check-while-it-is-out",
        fixture="own-feed-slow",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            setValue($("#o-own-url"), {json.dumps(OWN_HOME)});
            press("o-own-add");
            await waitFor(() => visible(ownNotice()), "the check");
        """,
        script=f"""
            const text = ownNotice().textContent;
            expect(ownNotice().getAttribute("aria-busy") === "true", "the check is not busy");
            expect(text === "Checking {OWN_HOME}…", `notice: ${{text}}`);
            expect($("#o-own-add").disabled, "Add is live while the check is out");
        """,
        sabotage="""ownNotice().removeAttribute("aria-busy");""",
        receipt=_both_untouched,
    ),
    Check(
        id="own-feed-already-listed-checks-its-row",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            await addOwn({json.dumps(LISTED["url"])});
        """,
        script=f"""
            const row = rowNamed({json.dumps(LISTED["name"], ensure_ascii=False)});
            expect(row && visible(row), "the listed feed is not shown");
            expect($("input", row).checked, "the listed feed is not checked");
            const legend = $("legend", row.closest("fieldset")).textContent;
            expect(legend === {json.dumps(KEPT)}, `it sits under ${{legend}}`);
            expect(!ownRows().length, "it was added a second time, as an own feed");
            expect(picked() === "1 feed picked.", `count: ${{picked()}}`);
        """,
        # After the act: the row is unchecked again, and leaves with its pick.
        sabotage=f"""pick({json.dumps(LISTED["name"], ensure_ascii=False)});""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-shows-no-feed-before-a-topic",
        fixture="empty",
        path=FIRST,
        act="""
            await loaded();
            await skipTo("sources");
            await feedsDrawn();
        """,
        script=f"""
            const topics = topicRows().filter(visible).map((row) => $(".name", row).textContent);
            const wanted = {json.dumps(list(LABELS.values()))};
            expect(same(topics, wanted), `topics: ${{topics.join("|")}}`);
            const chosen = topicRows().filter((row) => row.getAttribute("aria-pressed") === "true");
            expect(chosen.length === 0, `${{chosen.length}} topics start chosen`);
            expect(!shownFeeds().length, `feeds before a topic: ${{shownFeeds().join("|")}}`);
            expect(visible($("#o-feeds-hint")), "nothing says to pick a topic");
            // The feeds screen also takes the reader's own feed, which needs no topic.
            expect(!$("#o-next").disabled, "Next waits for a topic");
        """,
        sabotage=_choose(ONE_TOPIC),
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-one-topic-lists-its-feeds",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
        """,
        script=f"""
            const wanted = {json.dumps(shown_feeds([ONE_TOPIC]), ensure_ascii=False)};
            expect(same(shownFeeds(), wanted), `listed: ${{shownFeeds().join("|")}}`);
            expect(same(groupsShown(), [{json.dumps(LABELS[ONE_TOPIC])}]),
              `groups: ${{groupsShown().join("|")}}`);
            expect(!visible($("#o-feeds-hint")), "the pick-a-topic line outlived the choice");
        """,
        # After the act: a second topic is chosen, and its own feeds show too.
        sabotage=_choose(OTHER_TOPIC),
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-lists-feeds-when-storage-refuses-the-topics",
        fixture="empty",
        path=f"{PAGE}#sources",
        preload=NO_STORAGE,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
        """,
        script=f"""
            const wanted = {json.dumps(shown_feeds([ONE_TOPIC]), ensure_ascii=False)};
            expect(same(shownFeeds(), wanted), `listed: ${{shownFeeds().join("|")}}`);
        """,
        # After the act: the redraw a throwing save would have stopped is undone.
        sabotage='$("#o-feeds").replaceChildren();',
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-two-topics-list-a-shared-feed-once",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(*TWO_TOPICS)}
        """,
        script=f"""
            const wanted = {json.dumps(shown_feeds(TWO_TOPICS), ensure_ascii=False)};
            expect(same(shownFeeds(), wanted), `listed: ${{shownFeeds().join("|")}}`);
            const shared = {json.dumps(SHARED, ensure_ascii=False)};
            const times = shownFeeds().filter((name) => name === shared).length;
            expect(times === 1, `${{shared}} shows ${{times}} times`);
            const groups = {json.dumps([LABELS[topic] for topic in TWO_TOPICS])};
            expect(same(groupsShown(), groups), `groups: ${{groupsShown().join("|")}}`);
        """,
        # The shared feed shows under its second topic as well.
        sabotage=f"""
            $$("#o-feeds fieldset").pop()
              .append(rowNamed({json.dumps(SHARED, ensure_ascii=False)}).cloneNode(true));
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-keeps-a-pick-when-its-topic-is-dropped",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(KEPT_PICK)}
            await toTopics();
            unchoose({json.dumps(LABELS[KEPT_PICK["topics"][0]])});
            // No topic is chosen now, yet Next opens the feeds: a pick is still checked.
            await toFeeds();
        """,
        script=f"""
            const row = rowNamed({json.dumps(KEPT_PICK["name"], ensure_ascii=False)});
            expect(row && visible(row), "the pick left the page with its topic");
            expect($("input", row).checked, "the pick was unchecked with its topic");
            const legend = $("legend", row.closest("fieldset")).textContent;
            expect(legend === {json.dumps(KEPT)}, `it sits under ${{legend}}`);
            expect(same(shownFeeds(), [{json.dumps(KEPT_PICK["name"], ensure_ascii=False)}]),
              `listed: ${{shownFeeds().join("|")}}`);
        """,
        sabotage=f"""rowNamed({json.dumps(KEPT_PICK["name"], ensure_ascii=False)}).remove();""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-a-reload-keeps-the-topics",
        fixture="empty",
        # The same tab twice: the second load is the reload, with this tab's
        # sessionStorage, on the feeds screen the first one left open. Only the
        # first one chooses.
        path=(f"{PAGE}#sources", f"{PAGE}#sources/feeds"),
        act=f"""
            await loaded();
            await feedsDrawn();
            if (!sessionStorage.getItem("probe-chose")) {{
              sessionStorage.setItem("probe-chose", "1");
              {_feeds_of(ONE_TOPIC)}
            }}
        """,
        script=f"""
            expect(feedsScreen(), "the reload left the feeds screen");
            expect(topicChosen({json.dumps(LABELS[ONE_TOPIC])}), "the topic is not chosen");
            const wanted = {json.dumps(shown_feeds([ONE_TOPIC]), ensure_ascii=False)};
            expect(same(shownFeeds(), wanted), `listed: ${{shownFeeds().join("|")}}`);
        """,
        # After the first load's choice: what the reload reads is gone.
        sabotage=f"""sessionStorage.removeItem({json.dumps(TOPICS_KEY)});""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-topics-are-toggle-buttons",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_choose(ONE_TOPIC)}
        """,
        script=f"""
            const group = $("#o-topics");
            expect(group.getAttribute("role") === "group", "the tiles are not a group");
            const name = document.getElementById(group.getAttribute("aria-labelledby"));
            expect(name && name.textContent === "Topics", "the group is not named Topics");
            const odd = topicRows().filter((tile) => tile.tagName !== "BUTTON"
              || tile.type !== "button" || !tile.hasAttribute("aria-pressed"));
            expect(!odd.length, `${{odd.length}} tiles are not toggle buttons`);
            const pressed = topicRows()
              .filter((tile) => tile.getAttribute("aria-pressed") === "true")
              .map((tile) => $(".name", tile).textContent);
            expect(same(pressed, [{json.dumps(LABELS[ONE_TOPIC])}]), `pressed: ${{pressed}}`);
            expect(!$("#o-topics input"), "a topic is still a checkbox");
        """,
        # After the act: the chosen tile no longer says it is pressed.
        sabotage=f"""topicTile({json.dumps(LABELS[ONE_TOPIC])}).removeAttribute("aria-pressed");""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-a-pressed-topic-shows-it",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_choose(ONE_TOPIC)}
            // The colours transition; read them once that has settled.
            await sleep(400);
            const swatch = document.createElement("i");
            swatch.style.color = "var(--accent)";
            document.body.append(swatch);
            ctx.accent = getComputedStyle(swatch).color;
            swatch.remove();
        """,
        script=f"""
            const on = topicTile({json.dumps(LABELS[ONE_TOPIC])});
            const off = topicRows().find((tile) => tile !== on);
            const border = getComputedStyle(on).borderTopColor;
            expect(border === ctx.accent, `pressed border: ${{border}}, accent: ${{ctx.accent}}`);
            // The mark, which says it without colour: filled when pressed, empty when not.
            const mark = (tile) => getComputedStyle(tile, "::after").backgroundColor;
            expect(mark(on) === ctx.accent, `pressed mark: ${{mark(on)}}`);
            expect(mark(off) !== ctx.accent, `unpressed mark: ${{mark(off)}}`);
        """,
        sabotage=restyle(
            '.tile[aria-pressed="true"], .tile[aria-pressed="true"]::after'
            " { border-color: var(--border-strong) !important; background: none !important;"
            # The tile's own transition would still be fading when the script reads.
            " transition: none !important; }"
        ),
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-a-topic-answers-the-keyboard",
        fixture="empty",
        path=f"{PAGE}#sources",
        focused=True,
        act="""
            await loaded();
            await feedsDrawn();
            topicRows()[0].focus();
        """,
        # After the act: the focused tile is a copy, which carries none of its listeners.
        sabotage="""
            const tile = topicRows()[0], copy = tile.cloneNode(true);
            tile.replaceWith(copy);
            copy.focus();
        """,
        gestures=({"key": " "},),
        script=f"""
            const first = {json.dumps(LABELS[TOPICS[0]["id"]])};
            await waitFor(() => topicChosen(first), "the topic chosen");
            expect(!$("#o-next").disabled, "Next still waits for a topic");
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-next-opens-the-feeds-screen",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_choose(ONE_TOPIC)}
        """,
        sabotage=dead("o-next"),
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script=f"""
            await waitFor(feedsScreen, "the feeds screen");
            expect(!topicsScreen(), "the topics screen is still shown");
            expect(location.hash === "#sources/feeds", `hash: ${{location.hash}}`);
            expect(same(marked(), ["sources"]), `marked: ${{marked()}}`);
            expect(progress() === "Step 2 of 6", `progress: ${{progress()}}`);
            const wanted = {json.dumps(shown_feeds([ONE_TOPIC]), ensure_ascii=False)};
            expect(same(shownFeeds(), wanted), `listed: ${{shownFeeds().join("|")}}`);
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-back-returns-to-the-topics",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(KEPT_PICK)}
        """,
        sabotage=dead("o-back"),
        gestures=({"press": "#o-back", "pointer": "mouse"}, {"release": True}),
        script=f"""
            await waitFor(topicsScreen, "the topics screen");
            expect(!feedsScreen(), "the feeds screen is still shown");
            expect(same(marked(), ["sources"]), `marked: ${{marked()}}`);
            expect(topicChosen({json.dumps(LABELS[KEPT_PICK["topics"][0]])}),
              "the topic was unchosen");
            const row = rowNamed({json.dumps(KEPT_PICK["name"], ensure_ascii=False)});
            expect($("input", row).checked, "the pick was unchecked");
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-skip-on-the-topics-screen-leaves-the-step",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_choose(ONE_TOPIC)}
        """,
        sabotage=dead("o-skip"),
        gestures=({"press": "#o-skip", "pointer": "mouse"}, {"release": True}),
        script="""
            await onStep("votes");
            expect(!visible(notice()), `a notice: ${notice().textContent}`);
        """,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-counts-the-picked-feeds",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(*PICKS)}
        """,
        script="""
            const line = $("#o-picked");
            expect(visible(line), "the count is hidden");
            expect(line.getAttribute("aria-live") === "polite", "the count is not announced");
            expect(picked() === "2 feeds picked.", `count: ${picked()}`);
        """,
        # After the act: one pick is taken back, and the count must follow.
        sabotage=f"""pick({json.dumps(PICKS[0]["name"], ensure_ascii=False)});""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-warns-past-twelve-picks",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(*LABELS)}
            feedRows().slice(0, {SLOW_PICKS + 1}).forEach((row) => $("input", row).click());
        """,
        script=f"""
            const text = picked();
            expect(text.startsWith("{SLOW_PICKS + 1} feeds picked."), `count: ${{text}}`);
            expect(text.includes("about a minute") && text.includes("longer"), `count: ${{text}}`);
            expect(!$("#o-next").disabled, "the warning blocks Next");
        """,
        # After the act: back to the most the poll fetches within a minute.
        sabotage="""$("input", feedRows()[0]).click();""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-twelve-picks-carry-no-warning",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(*LABELS)}
            feedRows().slice(0, {SLOW_PICKS}).forEach((row) => $("input", row).click());
        """,
        script=f"""expect(picked() === "{SLOW_PICKS} feeds picked.", `count: ${{picked()}}`);""",
        # After the act: one more pick, past what the poll fetches within a minute.
        sabotage=f"""$("input", feedRows()[{SLOW_PICKS}]).click();""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-posts-no-topics",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(*PICKS)}
            press("o-next");
            await onStep("votes");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/sources", f"body.topics = {json.dumps(PICKS[0]['topics'])};"
        ),
        receipt=_posted(*PICKS),
    ),
    Check(
        id="sources-step-lists-every-entry",
        fixture="empty",
        path=FIRST,
        act=f"""
            await loaded();
            await skipTo("sources");
            await feedsDrawn();
            {_feeds_of(*LABELS)}
        """,
        script=f"""
            const names = shownFeeds();
            const wanted = {json.dumps(shown_feeds(list(LABELS)), ensure_ascii=False)};
            expect(same(names, wanted), `listed: ${{names.join("|")}}`);
            expect(new Set(names).size === {len(FEEDS)}, `${{new Set(names).size}} feeds listed`);
            const picked = feedRows().filter((row) => $("input", row).checked).length;
            expect(picked === 0, `${{picked}} feeds start picked`);
            expect(!visible($("#o-feeds-had")), "the has-sources line shows over the list");
        """,
        sabotage="""feedRows()[3].remove();""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-stores-the-picked-entries",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(*PICKS)}
            press("o-next");
            await onStep("votes");
        """,
        script=f"""
            {NO_ERROR}
        """,
        sabotage_preload=rewrite_post("/api/sources", "body.tags = body.tags.slice(1);"),
        receipt=_sources(*PICKS),
    ),
    Check(
        id="sources-step-stores-the-listed-lane",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(PICKS[0])}
            press("o-next");
            await onStep("votes");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/sources", 'body.lane = "read";'),
        receipt=_sources(PICKS[0]),
    ),
    Check(
        id="sources-step-skipped-writes-no-source",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(*PICKS)}
            press("o-skip");
            await onStep("votes");
        """,
        script="""
            expect(same(marked(), ["votes"]), `marked: ${marked()}`);
            expect(!visible(notice()), `a notice: ${notice().textContent}`);
        """,
        sabotage_preload=SKIP_SAVES,
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-with-nothing-picked-writes-nothing",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
        """,
        # After the act, so the pick is made on the drawn list.
        sabotage=_pick(PICKS[0]),
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""await onStep("votes");""",
        receipt=_both_untouched,
    ),
    Check(
        id="sources-step-names-a-feed-it-could-not-add",
        fixture="refuses-one",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(TAKEN, REFUSED)}
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script=f"""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${{text}}`);
            expect(text.includes("Added 1 of 2 feeds"), `notice: ${{text}}`);
            const refused = {json.dumps(f"{REFUSED['name']}: {REFUSAL}", ensure_ascii=False)};
            expect(text.includes(refused), `notice: ${{text}}`);
            expect(text.includes("Press Next to try again"), `notice: ${{text}}`);
            expect(same(shownSteps(), ["sources"]), `shown: ${{shownSteps()}}`);
            const failed = feedRows().filter((row) => $('[aria-invalid="true"]', row))
              .map((row) => $(".name", row).textContent);
            expect(same(failed, [{json.dumps(REFUSED["name"], ensure_ascii=False)}]),
              `marked: ${{failed}}`);
        """,
        # The notice names the wrong feed: the one that was added.
        sabotage=f"notice().textContent = {json.dumps(MISNAMED)};",
        receipt=_sources(TAKEN),
    ),
    Check(
        id="sources-step-retries-only-what-it-could-not-add",
        fixture="refuses-one",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(TAKEN, REFUSED)}
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        # After the first try: a retry that sends the added feed again. Enabling its row is no
        # longer enough, since Next reads the table and redraws the rows before it posts.
        sabotage=f"""{{
          const realFetch = window.fetch;
          window.fetch = async (input, init) => {{
            if (init?.method === "POST" && String(input).endsWith("/api/sources")) {{
              const body = JSON.stringify({json.dumps(as_posted(TAKEN), ensure_ascii=False)});
              await realFetch(input, {{...init, body}});
            }}
            return realFetch(input, init);
          }};
        }}""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script=f"""
            await onStep("votes");
            {NO_ERROR}
        """,
        receipt=_sources(TAKEN, REFUSED),
    ),
    Check(
        id="votes-step-deals-the-drawn-cards",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
        """,
        script=f"""
            const titles = cardRows().filter(visible).map(cardTitle);
            const wanted = {json.dumps([card.title for card in CARDS], ensure_ascii=False)};
            expect(same(titles, wanted), `cards: ${{titles.join("|")}}`);
            const links = cardRows().map((row) => $(".title", row).getAttribute("href"));
            const urls = {json.dumps([card.url for card in CARDS])};
            expect(same(links, urls), `links: ${{links.join("|")}}`);
            for (const row of cardRows()) {{
              const answers = $$("button", row)
                .map((b) => [b.textContent, b.getAttribute("aria-pressed")]);
              expect(same(answers, [["Interested", "false"], ["Not interested", "false"]]),
                `a card's answers: ${{JSON.stringify(answers)}}`);
            }}
            expect(!visible($("#o-cards-loading")), "the loading line outlived the cards");
        """,
        sabotage="""cardRows()[1].remove();""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-names-a-feed-with-no-article",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
        """,
        script=f"""
            const hint = $("#o-cards-empty");
            expect(visible(hint), "no line names the feed that gave no article");
            const quiet = {json.dumps(QUIET["name"], ensure_ascii=False)};
            expect(hint.textContent.includes(`this feed: ${{quiet}}.`),
              `it says: ${{hint.textContent}}`);
            for (const name of {json.dumps([p["name"] for p in PICKS], ensure_ascii=False)}) {{
              expect(!hint.textContent.includes(name), `it names ${{name}}, which gave cards`);
            }}
        """,
        sabotage="""$("#o-cards-empty").hidden = true;""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-shows-the-wait",
        fixture="cards-slow",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await waitFor(() => visible($("#o-cards-loading")), "the loading line");
        """,
        script="""
            const line = $("#o-cards-loading");
            expect(visible(line), "nothing says the cards are on their way");
            expect(line.getAttribute("aria-busy") === "true", "the loading line is not busy");
            expect(line.textContent.includes("a minute or two"), `it says: ${line.textContent}`);
            expect(!cardRows().length, "cards before the read answered");
        """,
        sabotage="""$("#o-cards-loading").hidden = true;""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-deals-the-feeds-just-added",
        fixture="empty",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_pick(*PICKS)}
            press("o-next");
            await onStep("votes");
            await cardsDrawn();
        """,
        script=f"""
            const sources = [...new Set(cardRows().map(cardSource))];
            const wanted = {json.dumps([p["name"] for p in PICKS], ensure_ascii=False)};
            expect(same(sources, wanted), `cards from: ${{sources.join("|")}}`);
        """,
        sabotage=f"""
            cardRows().filter((row) => cardSource(row) === {json.dumps(PICKS[1]["name"])})
              .forEach((row) => row.remove());
        """,
        receipt=_sources(*PICKS),
    ),
    Check(
        id="votes-step-records-the-marked-cards",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
            vote(0, "up");
            vote(1, "down");
            press("o-next");
            await onStep("notify");
        """,
        script="""
            expect(!visible(notice()), `a notice: ${notice().textContent}`);
        """,
        # Each vote sent as its opposite: the rows say so, whatever the notice counts.
        sabotage_preload=rewrite_post(
            "/api/onboarding/votes",
            'body.votes.forEach((v) => { v.vote = v.vote === "up" ? "down" : "up"; });',
        ),
        receipt=_votes(up=(0,), down=(1,)),
    ),
    Check(
        id="votes-step-keeps-the-votes-when-one-article-is-gone",
        fixture="cards",
        path=f"{PAGE}#votes",
        # The second card's article leaves its feed before Next: the server finds
        # no such URL, as when a feed rotates it out after the cards were dealt.
        preload=GONE_CARD,
        act="""
            await loaded();
            await cardsDrawn();
            vote(0, "up");
            vote(1, "down");
            press("o-next");
            await onStep("notify");
        """,
        script="""
            const text = notice().textContent;
            expect(visible(notice()), "the warning is not shown on the next step");
            expect(!notice().classList.contains("err"), `an error: ${text}`);
            expect(text.includes("left its feed"), `notice: ${text}`);
            const state = [...$$(".label", cardRows()[1])].pop().textContent;
            expect(state.startsWith("No longer in the feed"), `the gone card says: ${state}`);
        """,
        sabotage="""
            [...$$(".label", cardRows()[1])].pop().textContent = "Recorded · Not interested";
        """,
        receipt=_votes(up=(0,)),
    ),
    Check(
        id="votes-step-skipped-writes-nothing",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
            vote(0, "up");
            vote(1, "down");
            press("o-skip");
            await onStep("notify");
        """,
        script="""
            expect(same(marked(), ["notify"]), `marked: ${marked()}`);
            expect(!visible(notice()), `a notice: ${notice().textContent}`);
        """,
        sabotage_preload=SKIP_SAVES,
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-with-no-vote-writes-nothing",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
        """,
        # After the act, so the press marks a card the page dealt.
        sabotage="""vote(0, "down");""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""await onStep("notify");""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-a-second-press-takes-the-vote-back",
        fixture="cards",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
            vote(0, "up");
            vote(0, "up");
        """,
        # After the act: the card is marked again, so Next has a vote to send.
        sabotage="""vote(0, "up");""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""await onStep("notify");""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="votes-step-with-no-feed-says-so",
        fixture="empty",
        path=f"{PAGE}#votes",
        act="""
            await loaded();
            await cardsDrawn();
        """,
        script="""
            const line = $("#o-cards-none");
            expect(visible(line), "nothing says there is no feed to draw from");
            expect(line.textContent.includes("no feeds to draw from"), line.textContent);
            expect(!cardRows().length, `${cardRows().length} cards`);
        """,
        sabotage="""$("#o-cards-none").hidden = true;""",
        receipt=_NOTHING_VOTED,
    ),
    Check(
        id="next-walks-to-the-next-step",
        fixture="has-sources",
        path=FIRST,
        act="""
            await detected();
            press("o-next");
            await onStep("sources");
        """,
        script="""
            expect(same(marked(), ["sources"]), `marked: ${marked()}`);
            expect(progress() === "Step 2 of 6", `progress: ${progress()}`);
            expect(location.hash === "#sources", `hash: ${location.hash}`);
            expect(visible($("#o-back")), "Back is hidden off the first step");
            const done = $$("#o-steps li.done").map((li) => li.dataset.step);
            expect(same(done, ["basics"]), `done: ${done}`);
        """,
        sabotage="""location.hash = "#basics";""",
        # Nothing was typed, and the stored values win on a deployment with a source,
        # so walking past a step stores nothing.
        receipt=_calls(),
    ),
    Check(
        id="back-returns-to-the-previous-step",
        fixture="empty",
        path=f"{PAGE}#sources",
        act="""
            await loaded();
            press("o-back");
            await onStep("basics");
        """,
        script="""
            expect(progress() === "Step 1 of 6", `progress: ${progress()}`);
            expect(!visible($("#o-back")), "Back shows on the first step");
        """,
        sabotage="""$("#o-progress").textContent = "Step 2 of 6";""",
        receipt=_calls(),
    ),
    Check(
        id="skip-walks-to-the-last-step",
        fixture="first-issue",
        path=FIRST,
        act="""
            await loaded();
            await skipTo("first-issue");
            await issueRead();
            await voteSimilaritySaved();
        """,
        script="""
            expect(progress() === "Step 6 of 6", `progress: ${progress()}`);
            expect(!visible($("#o-next")), "Next still shows on the last step");
            expect(visible($("#o-start")) && visible($("#o-skip")),
              "Start or Skip is hidden on the last step");
            expect(!visible($("#o-finish")), "Finish shows before the run is started or skipped");
        """,
        sabotage="""location.hash = "#notify";""",
        receipt=_calls(*ON),
    ),
    Check(
        id="skip-writes-nothing",
        fixture="empty",
        path=FIRST,
        act=f"""
            await loaded();
            {TYPE_LANGUAGE}
            press("o-skip");
            await onStep("sources");
        """,
        script="""expect(!visible(notice()), `a notice: ${notice().textContent}`);""",
        sabotage_preload=SKIP_SAVES,
        receipt=_calls(),
    ),
    Check(
        id="language-step-saves-both-values",
        fixture="empty",
        path=FIRST,
        act=f"""
            await loaded();
            {TYPE_LANGUAGE}
            press("o-next");
            await onStep("sources");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["general.timezone"] = "UTC";'
        ),
        receipt=_calls(LANGUAGE_STORED),
    ),
    Check(
        id="language-step-sends-only-what-changed",
        fixture="has-sources",
        path=FIRST,
        act=f"""
            await detected();
            setValue($("#o-timezone"), {json.dumps(NEW_TIMEZONE)});
            press("o-next");
            await onStep("sources");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.output_language"] = "en";'
        ),
        receipt=_calls({"general.timezone": NEW_TIMEZONE}),
    ),
    Check(
        id="a-fresh-deployment-offers-the-browsers-language-over-a-stored-one",
        fixture="empty-english",
        path=FIRST,
        language=ZH_BROWSER,
        act="await detected();",
        script="""
            const field = $("#o-output-language"), line = $("#o-language-detected");
            expect(field.value === "zh-Hant", `selected: ${field.value}`);
            expect(visible(line), "the language is not marked detected");
        """,
        # After the act: the field is back on the stored language, which is what a
        # page that kept it would show.
        sabotage="""setValue($("#o-output-language"), "en");""",
        receipt=_calls(),
    ),
    Check(
        id="a-deployment-with-a-source-keeps-its-stored-language",
        fixture="has-sources",
        path=FIRST,
        language=ZH_BROWSER,
        act="await detected();",
        script=f"""
            const field = $("#o-output-language"), line = $("#o-language-detected");
            const stored = {json.dumps(PROBE_VALUES["digest.output_language"])};
            expect(field.value === stored, `selected: ${{field.value}}`);
            expect(!visible(line), "a stored language is marked detected");
        """,
        # After the act: the page offers the browser's language over the stored one.
        sabotage="""
            $("#o-output-language").value = "zh-Hant";
            $("#o-language-detected").hidden = false;
        """,
        receipt=_calls(),
    ),
    Check(
        id="a-saved-step-leaves-no-notice-on-the-next",
        fixture="empty",
        path=FIRST,
        act=f"""
            await loaded();
            {TYPE_LANGUAGE}
            press("o-next");
            await onStep("sources");
            // Past the delay a busy notice waits before it shows.
            await sleep(600);
        """,
        script="""expect(!visible(notice()), `a notice: ${notice().textContent}`);""",
        # After the act: the save is reported, as a page that kept its receipts would.
        sabotage="""
            notice().textContent = "Output language: en. Effective next run.";
            notice().hidden = false;
        """,
        receipt=_calls(LANGUAGE_STORED),
    ),
    Check(
        id="an-untouched-step-writes-nothing",
        fixture="has-sources",
        path=FIRST,
        act="await detected();",
        # After the act, so the value is not one the page loaded with.
        sabotage=f"""setValue($("#o-timezone"), {json.dumps(NEW_TIMEZONE)});""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""await onStep("sources");""",
        receipt=_calls(),
    ),
    Check(
        id="hours-step-saves-the-schedule",
        fixture="has-sources",
        path=FIRST,
        act=f"""
            await detected();
            {TYPE_HOURS}
            press("o-next");
            await onStep("sources");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/settings/schedule", 'body.times = ["08:00", "20:00"];'),
        receipt=_calls(HOURS_STORED),
    ),
    Check(
        id="hours-step-refuses-an-empty-hour",
        fixture="empty",
        path=FIRST,
        act="""
            await loaded();
            setValue($("#o-morning"), "");
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(visible(notice()), "the refusal is not shown");
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("whole hour from 0 to 23"), `notice: ${text}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            expect(same(marks(), ["o-morning"]), `marked: ${marks()}`);
        """,
        sabotage="""notice().hidden = true;""",
        # Refused on the page: the server was never asked to store an 00:00 morning.
        receipt=_calls(),
    ),
    Check(
        id="hours-step-refuses-hours-never-set",
        fixture="fresh",
        path=FIRST,
        act="""
            await detected();
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(visible(notice()), "the refusal is not shown");
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("need a whole hour from 0 to 23"), `notice: ${text}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            expect(same(marks(), ["o-morning", "o-evening"]), `marked: ${marks()}`);
        """,
        sabotage="""notice().hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-reader-who-changes-nothing-reaches-sources-with-a-morning-hour",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            press("o-next");
            await onStep("sources");
        """,
        script="""
            expect(progress() === "Step 2 of 6", `progress: ${progress()}`);
            const sent = JSON.stringify(window.__schedules);
            expect(sent === '[["07:00"]]', `schedules: ${sent}`);
        """,
        # After the act: the stored hour went out, as a page that suggested none would send it.
        sabotage="""window.__schedules = [["13:00"]];""",
        # Only the zone was changed on the page; the language already is the browser's.
        receipt=_calls({"general.timezone": "Asia/Tokyo"}),
    ),
    Check(
        id="a-hosted-reader-is-suggested-an-hour-spread-over-the-three-morning-hours-low",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=12, zone="Asia/Tokyo"),
        act="await detected();",
        script="""
            const field = $("#o-morning"), line = $("#o-hour-suggested");
            expect(field.value === "6", `hour: ${field.value}`);
            expect(visible(line) && line.textContent.startsWith("Suggested"),
              "the hour is not marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-reader-is-suggested-an-hour-spread-over-the-three-morning-hours-high",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=14, zone="Asia/Tokyo"),
        act="await detected();",
        script="""
            const field = $("#o-morning"), line = $("#o-hour-suggested");
            expect(field.value === "8", `hour: ${field.value}`);
            expect(visible(line) && line.textContent.startsWith("Suggested"),
              "the hour is not marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-reader-is-suggested-an-hour-skips-a-morning-hour-in-the-backups-window",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=12, zone="Africa/Lagos"),
        act="await detected();",
        script="""
            const field = $("#o-morning"), line = $("#o-hour-suggested");
            expect(field.value === "8", `hour: ${field.value}`);
            expect(visible(line) && line.textContent.startsWith("Suggested"),
              "the hour is not marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-reader-is-suggested-an-hour-falls-to-late-morning-when-the-backup-takes-all-three",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Africa/Johannesburg"),
        act="await detected();",
        script="""
            const field = $("#o-morning"), line = $("#o-hour-suggested");
            expect(field.value === "10", `hour: ${field.value}`);
            expect(visible(line) && line.textContent.startsWith("Suggested"),
              "the hour is not marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-hour-follows-the-zone-until-the-reader-sets-it",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            setValue($("#o-timezone"), "Africa/Johannesburg");
            ctx.followed = $("#o-morning").value;
            setValue($("#o-morning"), "9");
            setValue($("#o-timezone"), "Asia/Tokyo");
        """,
        script="""
            expect(ctx.followed === "10", `after the zone: ${ctx.followed}`);
            expect($("#o-morning").value === "9", `hour: ${$("#o-morning").value}`);
            expect(!visible($("#o-hour-suggested")), "a typed hour is marked as a suggestion");
        """,
        sabotage="""setValue($("#o-morning"), "10");""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-deployment-with-a-source-keeps-its-stored-hour",
        fixture="has-sources",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="await detected();",
        script="""
            expect($("#o-morning").value === "13", `hour: ${$("#o-morning").value}`);
            expect(!visible($("#o-hour-suggested")), "a stored hour is marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = false;""",
        receipt=_calls(),
    ),
    Check(
        id="a-self-hosted-deployment-is-suggested-no-hour",
        fixture="empty-english",
        path=FIRST,
        preload=pin_zone("Asia/Tokyo"),
        act="await detected();",
        script=f"""
            const hours = [$("#o-morning").value, $("#o-evening").value];
            const stored = {json.dumps([t[:2].lstrip("0") for t in PROBE_VALUES[SCHEDULE_FIELD]])};
            expect(same(hours, stored), `hours: ${{hours}}`);
            expect(!visible($("#o-hour-suggested")), "an hour is marked as a suggestion");
        """,
        sabotage="""$("#o-hour-suggested").hidden = false;""",
        receipt=_calls(),
    ),
    Check(
        id="basics-sends-nothing-while-a-needed-hour-is-empty",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            setValue($("#o-output-language"), "zh-Hant");
            setValue($("#o-morning"), "");
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("whole hour from 0 to 23"), `notice: ${text}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            expect(same(marks(), ["o-morning"]), `marked: ${marks()}`);
            expect(!window.__schedules.length, `schedules: ${JSON.stringify(window.__schedules)}`);
        """,
        sabotage="""notice().classList.remove("err");""",
        # The language and the zone were changed too, and neither reached the server.
        receipt=_calls(),
    ),
    Check(
        id="basics-sends-nothing-while-the-language-is-empty",
        fixture="fresh",
        path=FIRST,
        language="tlh",
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("Choose the language"), `notice: ${text}`);
            expect(same(marks(), ["o-output-language"]), `marked: ${marks()}`);
            expect(!window.__schedules.length, `schedules: ${JSON.stringify(window.__schedules)}`);
        """,
        sabotage="""notice().classList.remove("err");""",
        receipt=_calls(),
    ),
    Check(
        id="basics-stays-when-the-hours-are-refused-and-a-retry-sends-only-them",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo", fail_first_schedule=True),
        act="""
            await detected();
            press("o-next");
            await waitFor(settled, "the refusal");
            window.__first = {
              shown: shownSteps(), marked: marks(), text: notice().textContent,
              err: notice().classList.contains("err"),
            };
            press("o-next");
            await onStep("sources");
        """,
        script="""
            const first = window.__first;
            expect(same(first.shown, ["basics"]), `stayed: ${first.shown}`);
            const refused = first.text.includes("the schedule was refused");
            expect(first.err && refused, `reason: ${first.text}`);
            expect(same(first.marked, ["o-morning"]), `marked: ${first.marked}`);
            const sent = JSON.stringify(window.__schedules);
            expect(sent === '[["07:00"],["07:00"]]', `schedules: ${sent}`);
        """,
        sabotage="""window.__first.shown = ["sources"];""",
        # The zone went once: the retry sent only the hours.
        receipt=_calls({"general.timezone": "Asia/Tokyo"}),
    ),
    Check(
        id="basics-does-not-reload-into-the-new-language-while-the-hours-are-refused",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo", fail_first_schedule=True),
        act="""
            await detected();
            window.__same_page = true;
            setValue($("#o-output-language"), "zh-Hant");
            press("o-next");
            await waitFor(settled, "the refusal");
            await sleep(500);
        """,
        script="""
            expect(window.__same_page === true, "the page reloaded");
            const lang = document.documentElement.lang;
            expect(lang === "en", `lang: ${lang}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
        """,
        sabotage="""location.reload();""",
        receipt=_calls({"digest.output_language": "zh-Hant", "general.timezone": "Asia/Tokyo"}),
    ),
    Check(
        id="a-hosted-hour-the-reader-saved-is-not-suggested-over-again",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            setValue($("#o-morning"), "20");
            press("o-next");
            await onStep("sources");
            press("o-back");
            await onStep("basics");
            setValue($("#o-timezone"), "Europe/Paris");
            press("o-next");
            await onStep("sources");
        """,
        script="""
            const sent = JSON.stringify(window.__schedules);
            expect(sent === '[["20:00"]]', `schedules: ${sent}`);
            expect($("#o-morning").value === "20", `hour: ${$("#o-morning").value}`);
        """,
        # After the act: the suggestion goes out after the saved hour, as a page would send it
        # that took a saved hour for an untouched one.
        sabotage="""window.__schedules.push(["08:00"]);""",
        receipt=_calls({"general.timezone": "Asia/Tokyo"}, {"general.timezone": "Europe/Paris"}),
    ),
    Check(
        id="a-hosted-hour-typed-equal-to-the-stored-one-is-not-suggested-over",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            setValue($("#o-morning"), "13");
            setValue($("#o-timezone"), "Europe/Paris");
        """,
        script="""
            expect($("#o-morning").value === "13", `hour: ${$("#o-morning").value}`);
            expect(!visible($("#o-hour-suggested")), "a typed hour is marked as a suggestion");
        """,
        sabotage="""setValue($("#o-timezone"), "Asia/Tokyo"); $("#o-morning").value = "8";""",
        receipt=_calls(),
    ),
    Check(
        id="a-hosted-hour-is-suggested-after-a-reload-when-the-hours-were-refused",
        fixture="empty-english",
        # The same tab twice: the first load saves the zone and has its hours refused, the
        # second is the reload, with this tab's sessionStorage.
        path=(FIRST, FIRST),
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo", fail_first_schedule=True),
        act="""
            await detected();
            if (!sessionStorage.getItem("probe-pressed")) {
              sessionStorage.setItem("probe-pressed", "1");
              press("o-next");
              await waitFor(settled, "the refusal");
            }
        """,
        script="""
            const field = $("#o-morning");
            expect(field.value === "7", `hour: ${field.value}`);
            expect(visible($("#o-hour-suggested")), "the hour is not marked as a suggestion");
        """,
        sabotage="""sessionStorage.setItem("cyris-onboarding-hour-saved", "1");
            $("#o-morning").value = "13"; $("#o-hour-suggested").hidden = true;""",
        receipt=_calls({"general.timezone": "Asia/Tokyo"}),
    ),
    Check(
        id="a-hosted-hour-kept-as-stored-is-not-suggested-over-after-a-reload",
        fixture="empty-english",
        path=(FIRST, FIRST),
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tokyo"),
        act="""
            await detected();
            if (!sessionStorage.getItem("probe-pressed")) {
              sessionStorage.setItem("probe-pressed", "1");
              const field = $("#o-morning");
              field.value = "13";
              field.dispatchEvent(new Event("input", {bubbles: true}));
              press("o-next");
              await waitFor(() => location.hash === "#sources", "the sources step");
            }
        """,
        script="""
            const field = $("#o-morning");
            expect(field.value === "13", `hour: ${field.value}`);
            expect(!visible($("#o-hour-suggested")), "the hour is marked as a suggestion");
        """,
        sabotage="""$("#o-morning").value = "7";""",
        receipt=_calls({"general.timezone": "Asia/Tokyo"}),
    ),
    Check(
        id="a-hosted-hour-in-a-half-hour-zone-is-judged-by-the-tick-it-runs-at",
        fixture="empty-english",
        path=FIRST,
        preload=hosted_tenant(stored_hour=13, zone="Asia/Tehran"),
        act="await detected();",
        # 07:00 and 08:00 in Tehran are 03:30 and 04:30 UTC, which run at the 04:00 and 05:00
        # ticks, in the backup's window.
        script="""
            const field = $("#o-morning");
            expect(field.value === "6", `hour: ${field.value}`);
        """,
        sabotage="""$("#o-morning").value = "7";""",
        receipt=_calls(),
    ),
    Check(
        id="a-refused-value-is-marked-in-its-own-field",
        fixture="empty",
        path=FIRST,
        act=f"""
            await loaded();
            offer($("#o-timezone"), {json.dumps(UNKNOWN_TIMEZONE)});
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("is not a timezone this server knows"), `notice: ${text}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            expect(same(marks(), ["o-timezone"]), `marked: ${marks()}`);
        """,
        sabotage="""$("#o-timezone").removeAttribute("aria-invalid");""",
        receipt=_calls(),
    ),
    Check(
        id="language-step-refuses-a-language-never-set",
        fixture="fresh",
        path=FIRST,
        act="""
            await loaded();
            setValue($("#o-output-language"), "");
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(visible(notice()), "the refusal is not shown");
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("Choose the language"), `notice: ${text}`);
            expect(same(shownSteps(), ["basics"]), `shown: ${shownSteps()}`);
            // A fresh store holds no hours either: the refusal marks every empty field.
            const wanted = ["o-output-language", "o-morning", "o-evening"];
            expect(same(marks(), wanted), `marked: ${marks()}`);
        """,
        sabotage="""notice().hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="language-step-offers-the-listed-languages-by-name",
        fixture="has-sources",
        path=FIRST,
        act="await detected();",
        script=f"""
            const field = $("#o-output-language");
            expect(field.tagName === "SELECT", `the field is a ${{field.tagName}}`);
            const wanted = {json.dumps([list(pair) for pair in LANGUAGES], ensure_ascii=False)};
            expect(same(options(field), wanted), `options: ${{JSON.stringify(options(field))}}`);
            expect(field.value === {json.dumps(PROBE_VALUES["digest.output_language"])},
              `selected: ${{field.value}}`);
        """,
        # After the act: the options lose the file's order.
        sabotage="""
            const field = $("#o-output-language");
            field.append(field.options[0]);
        """,
        receipt=_calls(),
    ),
    Check(
        id="language-step-keeps-an-unlisted-stored-value",
        fixture="unlisted",
        path=FIRST,
        act="await detected();",
        script=f"""
            const language = $("#o-output-language"), zone = $("#o-timezone");
            const tag = {json.dumps(UNLISTED_LANGUAGE)}, other = {json.dumps(UNLISTED_TIMEZONE)};
            expect(language.value === tag, `language: ${{language.value}}`);
            expect(language.selectedOptions[0].textContent === tag,
              `shown as ${{language.selectedOptions[0].textContent}}`);
            expect(zone.value === other, `timezone: ${{zone.value}}`);
            expect(!visible($("#o-timezone-detected")), "a stored zone is marked detected");
            expect(!visible($("#o-language-detected")), "a stored language is marked detected");
        """,
        # After the act: the stored language's option is gone, as a list-only select's would be.
        sabotage=f"""
            $("#o-output-language").querySelector(
              'option[value={json.dumps(UNLISTED_LANGUAGE)}]').remove();
        """,
        receipt=_calls(),
    ),
    Check(
        id="language-step-leaves-an-unlisted-value-it-did-not-change",
        fixture="unlisted",
        path=FIRST,
        act=f"""
            await detected();
            setValue($("#o-timezone"), {json.dumps(NEW_TIMEZONE)});
            press("o-next");
            await onStep("sources");
        """,
        script=NO_ERROR,
        # The page sends the language too, as one that lost the unlisted value would.
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.output_language"] = "en";'
        ),
        receipt=_calls({"general.timezone": NEW_TIMEZONE}),
    ),
    Check(
        id="timezone-lists-the-browsers-zones-and-utc",
        fixture="empty",
        path=FIRST,
        act="await loaded();",
        script="""
            const field = $("#o-timezone");
            expect(field.tagName === "SELECT", `the field is a ${field.tagName}`);
            const zones = options(field).map(([value]) => value);
            const known = Intl.supportedValuesOf("timeZone");
            const missing = known.filter((zone) => !zones.includes(zone));
            expect(!missing.length, `missing: ${missing.slice(0, 5)}`);
            expect(zones.includes("UTC"), "UTC is not offered");
            expect(same(zones, [...zones].sort()), "the zones are not in order");
        """,
        sabotage="""$('#o-timezone option[value="UTC"]').remove();""",
        receipt=_calls(),
    ),
    Check(
        id="timezone-opens-on-the-stored-zone-not-the-browsers",
        fixture="has-sources",
        path=FIRST,
        preload=PIN_ZONE,
        act="await detected();",
        script=f"""
            const field = $("#o-timezone");
            expect(field.value === {json.dumps(PROBE_VALUES["general.timezone"])},
              `selected: ${{field.value}}`);
            expect(!visible($("#o-timezone-detected")), "a stored zone is marked detected");
        """,
        sabotage="""$("#o-timezone-detected").hidden = false;""",
        receipt=_calls(),
    ),
    Check(
        id="timezone-with-none-stored-opens-on-the-browsers-marked-detected",
        fixture="no-timezone",
        path=FIRST,
        preload=PIN_ZONE,
        act="await detected();",
        script=f"""
            const field = $("#o-timezone");
            expect(field.value === {json.dumps(BROWSER_ZONE)}, `selected: ${{field.value}}`);
            const line = $("#o-timezone-detected");
            expect(visible(line) && line.textContent.startsWith("Detected from this browser"),
              "the zone is not marked detected");
        """,
        sabotage="""$("#o-timezone-detected").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="timezone-detected-is-saved-by-next",
        fixture="no-timezone",
        path=FIRST,
        preload=PIN_ZONE,
        act="""
            await detected();
            press("o-next");
            await onStep("sources");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["general.timezone"] = "UTC";'
        ),
        receipt=_calls({"general.timezone": BROWSER_ZONE}),
    ),
    Check(
        id="timezone-detected-is-not-saved-by-skip",
        fixture="no-timezone",
        path=FIRST,
        preload=PIN_ZONE,
        act="""
            await detected();
            press("o-skip");
            await onStep("sources");
        """,
        script="""expect(!visible(notice()), `a notice: ${notice().textContent}`);""",
        sabotage_preload=SKIP_SAVES,
        receipt=_calls(),
    ),
    Check(
        id="notify-step-saves-the-webhook",
        fixture="empty",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            {TYPE_WEBHOOK}
            press("o-next");
            await onStep("model");
        """,
        script="""
            expect(!visible(notice()), `a notice: ${notice().textContent}`);
            expect(!document.body.textContent.includes("NEWTOKEN"), "the token is on the page");
        """,
        sabotage_preload=rewrite_post(
            "/api/settings/notify", 'body.discord_webhook_url += "-sabotaged";'
        ),
        receipt=_calls(WEBHOOK_STORED),
    ),
    Check(
        id="notify-step-saves-the-mail-pair",
        fixture="empty",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            {TYPE_MAIL}
            press("o-next");
            await onStep("model");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/settings/email", 'body.email_to = "x@example.test";'),
        receipt=_calls(MAIL_STORED),
    ),
    Check(
        id="notify-step-saves-both-parts",
        fixture="empty",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            {TYPE_WEBHOOK}
            {TYPE_MAIL}
            press("o-next");
            await onStep("model");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/settings/email", "body.email_to = body.email_from;"),
        # The webhook first, as the settings form sends them.
        receipt=_calls(WEBHOOK_STORED, MAIL_STORED),
    ),
    Check(
        id="notify-step-refuses-a-sender-without-a-recipient",
        fixture="empty",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            setValue($("#o-email-from"), {json.dumps(NEW_MAIL_FROM)});
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(visible(notice()), "the refusal is not shown");
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("sent to, too"), `notice: ${text}`);
            expect(same(shownSteps(), ["notify"]), `shown: ${shownSteps()}`);
            expect(same(marks(), ["o-email-to"]), `marked: ${marks()}`);
        """,
        sabotage="""notice().hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="notify-step-offers-the-readers-email-as-the-recipient",
        fixture="fresh",
        path=f"{PAGE}#notify",
        preload=SIGNED_IN_AS_READER,
        act="await loaded();",
        script=f"""
            expect($("#o-email-to").value === {json.dumps(READER_EMAIL)},
              `recipient: ${{$("#o-email-to").value}}`);
            expect($("#o-email-from").value === "", `sender: ${{$("#o-email-from").value}}`);
        """,
        sabotage="""$("#o-email-to").value = "";""",
        receipt=_calls(),
    ),
    Check(
        id="notify-step-offers-no-recipient-without-a-signed-in-email",
        fixture="fresh",
        path=f"{PAGE}#notify",
        act="await loaded();",
        script="""expect($("#o-email-to").value === "", `recipient: ${$("#o-email-to").value}`);""",
        sabotage="""$("#o-email-to").value = "someone@example.org";""",
        receipt=_calls(),
    ),
    Check(
        id="notify-step-keeps-a-stored-recipient-over-the-readers-email",
        fixture="trial",
        path=f"{PAGE}#notify",
        preload=SIGNED_IN_AS_READER,
        act="await loaded();",
        script="""expect($("#o-email-to").value === "", `recipient: ${$("#o-email-to").value}`);""",
        sabotage=f"""$("#o-email-to").value = {json.dumps(READER_EMAIL)};""",
        receipt=_calls(),
    ),
    Check(
        id="notify-step-saves-the-offered-recipient-beside-a-typed-sender",
        fixture="fresh",
        path=f"{PAGE}#notify",
        preload=SIGNED_IN_AS_READER,
        act=f"""
            await loaded();
            setValue($("#o-email-from"), {json.dumps(NEW_MAIL_FROM)});
            press("o-next");
            await onStep("model");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/settings/email", 'body.email_to = "x@example.test";'),
        receipt=_calls(
            {"notify.email_to": READER_EMAIL, "notify.email_from": NEW_MAIL_FROM},
            {"notify.discord_webhook_url": ""},
        ),
    ),
    Check(
        id="notify-step-with-only-the-offered-recipient-saves-no-mail",
        fixture="fresh",
        path=f"{PAGE}#notify",
        preload=SIGNED_IN_AS_READER,
        act="await loaded();",
        sabotage=f"""setValue($("#o-email-to"), {json.dumps(NEW_MAIL_TO_OTHER)});""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""
            await onStep("model");
            expect(!visible(notice()) || !notice().classList.contains("err"),
              `an error: ${notice().textContent}`);
        """,
        receipt=_calls(
            {"notify.discord_webhook_url": ""}, {"notify.email_to": "", "notify.email_from": ""}
        ),
    ),
    Check(
        id="notify-step-refuses-a-typed-recipient-without-a-sender",
        fixture="fresh",
        path=f"{PAGE}#notify",
        preload=SIGNED_IN_AS_READER,
        act=f"""
            await loaded();
            setValue($("#o-email-to"), {json.dumps(NEW_MAIL_TO_OTHER)});
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            expect(visible(notice()), "the refusal is not shown");
            expect(notice().classList.contains("err"), `not an error: ${notice().textContent}`);
            expect(same(shownSteps(), ["notify"]), `shown: ${shownSteps()}`);
        """,
        sabotage="""notice().hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="notify-step-left-empty-writes-nothing",
        fixture="empty",
        path=f"{PAGE}#notify",
        act="await loaded();",
        sabotage=TYPE_WEBHOOK,
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""await onStep("model");""",
        receipt=_calls(),
    ),
    Check(
        id="model-step-opens-on-a-provider-whose-key-is-present",
        fixture="fresh",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
        """,
        script="""
            expect(providerRadio("gemini").checked, "the keyed provider is not picked");
            const off = $$("#o-providers input:disabled").map((i) => i.value);
            expect(same(off, ["anthropic", "openai", "workers_ai", "ai_gateway"]), `off: ${off}`);
            expect(!providerRadio("none").disabled, "None cannot be picked");
            const missing = $$("#o-providers .key-missing").map((el) => el.textContent);
            expect(missing.includes("ANTHROPIC_API_KEY missing"), `labels: ${missing}`);
            expect(!visible($("#o-no-key")), "the no-key line shows with a key present");
            expect(visible($("#o-check")), "no Check for a provider with a model");
        """,
        sabotage="""providerRadio("gemini").checked = false;""",
        receipt=_calls(),
    ),
    Check(
        id="model-step-with-no-key-names-every-variable",
        fixture="fresh",
        path=f"{PAGE}#model",
        preload=NO_KEYS,
        act="""
            await loaded();
            await modelDrawn();
        """,
        script="""
            const line = $("#o-no-key");
            expect(visible(line), "nothing says which variable to set");
            for (const name of ["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
                                "CLOUDFLARE_AI_TOKEN", "CLOUDFLARE_AIG_TOKEN"]) {
              expect(line.textContent.includes(name), `no ${name}: ${line.textContent}`);
            }
            expect(providerRadio("none").checked, "None is not the one choice");
            expect(!visible($("#o-check")), "Check shows for None");
        """,
        sabotage="""$("#o-no-key").hidden = true;""",
    ),
    Check(
        id="model-step-with-no-key-saves-none",
        fixture="answered",
        path=f"{PAGE}#model",
        preload=NO_KEYS,
        act="""
            await loaded();
            press("o-next");
            await onStep("first-issue");
        """,
        script=NO_ERROR,
        # On top of the check's own NO_KEYS: the page sends a provider it showed as keyless.
        sabotage_preload=rewrite_post("/api/settings", 'body.provider = "gemini";'),
        receipt=_calls(NONE_STORED, STARTING_VOTE, STARTING_PLAIN),
    ),
    Check(
        id="model-step-check-asks-the-provider-and-stores-nothing",
        fixture="fresh",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
            press("o-check");
            await waitFor(() => visible($("#o-check-result"))
              && $("#o-check-result").getAttribute("aria-busy") !== "true", "the check");
        """,
        script=f"""
            const text = $("#o-check-result").textContent;
            expect(visible($("#o-check-result")), "the check's result is hidden");
            expect(text.includes({json.dumps(OFFLINE_DETAIL)}), `result: ${{text}}`);
            expect(same(shownSteps(), ["model"]), `shown: ${{shownSteps()}}`);
        """,
        sabotage="""$("#o-check-result").hidden = true;""",
        receipt=_calls(),
    ),
    Check(
        id="model-step-fold-starts-closed",
        fixture="fresh",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
        """,
        script="""
            const fold = $("#o-advanced");
            expect(visible($("#o-advanced summary")), "no fold on a fresh store");
            expect(!fold.open, "the fold opens on its own");
            expect($("#o-advanced summary").textContent.startsWith("Advanced: "),
              `summary: ${$("#o-advanced summary").textContent}`);
        """,
        sabotage="""$("#o-advanced").open = true;""",
    ),
    Check(
        id="model-step-fold-opens-on-the-starting-values",
        fixture="fresh",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
        """,
        script=f"""
            const wanted = {json.dumps(FOLD_STARTING)};
            expect(same(foldKeys().sort(), Object.keys(wanted).sort()), `shown: ${{foldKeys()}}`);
            const off = Object.keys(wanted).filter((key) => !same(foldValue(key), wanted[key]));
            const said = off.map((k) => `${{k}}=${{foldValue(k)}}`);
            expect(!off.length, `not at its starting value: ${{said}}`);
        """,
        sabotage="""setValue($("#o-window-hours"), "25");""",
    ),
    Check(
        id="model-step-saves-the-provider-and-every-starting-value",
        fixture="answered",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
            press("o-next");
            await onStep("first-issue");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.max_articles_per_digest"] = 7;'
        ),
        receipt=_calls(GEMINI_STORED, STARTING_VOTE, STARTING_PLAIN),
    ),
    Check(
        id="model-step-shows-only-what-the-store-lacks",
        fixture="trial",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
        """,
        script=f"""
            const pushed = {json.dumps(sorted(TRIAL_PUSHED))};
            const shown = pushed.filter((key) => foldKeys().includes(key));
            expect(!shown.length, `a stored setting is shown: ${{shown}}`);
            expect(foldKeys().includes("digest.topic_lifetime_days"), `shown: ${{foldKeys()}}`);
            expect(providerRadio("none").checked, "the stored provider is not the one picked");
        """,
        sabotage="""
            $('#o-advanced [data-key="digest.max_articles_per_digest"]').hidden = false;
        """,
    ),
    Check(
        id="model-step-never-writes-over-a-stored-value",
        fixture="trial",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
            press("o-next");
            await onStep("first-issue");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.max_articles_per_digest"] = 400;'
        ),
        # The stored provider is left alone, and the vote route is sent the stored
        # embedder and seeds as they are, beside the starting values for the rest.
        receipt=_calls(TRIAL_VOTE, TRIAL_PLAIN),
    ),
    Check(
        id="model-step-untouched-on-a-complete-store-writes-nothing",
        fixture="empty",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
        """,
        # After the act, so the value is not one the page loaded with.
        sabotage="""setValue($("#o-model"), "gemini-2.5-pro");""",
        gestures=({"press": "#o-next", "pointer": "mouse"}, {"release": True}),
        script="""
            await onStep("first-issue");
            expect(!visible($("#o-advanced")), "a fold on a complete store");
        """,
        receipt=_calls(),
    ),
    Check(
        id="model-step-a-refused-value-is-marked-in-the-fold",
        fixture="fresh",
        path=f"{PAGE}#model",
        act="""
            await loaded();
            await modelDrawn();
            $("#o-advanced").open = true;
            setValue($("#o-max-articles"), "");
            $("#o-advanced").open = false;
            press("o-next");
            await waitFor(settled, "the refusal");
        """,
        script="""
            const text = notice().textContent;
            expect(notice().classList.contains("err"), `not an error: ${text}`);
            expect(text.includes("Articles per run"), `notice: ${text}`);
            expect(same(shownSteps(), ["model"]), `shown: ${shownSteps()}`);
            expect($("#o-advanced").open, "the fold hides the refused field");
            expect(same(marks(), ["o-max-articles"]), `marked: ${marks()}`);
        """,
        sabotage="""$("#o-advanced").open = false;""",
        # The provider and the embedder saved; the refused plain part stored nothing.
        receipt=_calls(GEMINI_STORED, STARTING_VOTE),
    ),
    Check(
        id="notify-step-skipped-turns-off-what-was-never-set",
        fixture="fresh",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            {TYPE_WEBHOOK}
            press("o-skip");
            await onStep("model");
        """,
        script=NO_ERROR,
        # Skip pressing Next saves the typed webhook instead of turning it off.
        sabotage_preload=SKIP_SAVES,
        receipt=_calls(
            {"notify.discord_webhook_url": ""}, {"notify.email_to": "", "notify.email_from": ""}
        ),
    ),
    Check(
        id="notify-step-skipped-keeps-what-is-stored",
        fixture="trial",
        path=f"{PAGE}#notify",
        act=f"""
            await loaded();
            {TYPE_WEBHOOK}
            press("o-skip");
            await onStep("model");
        """,
        script="""expect(!visible(notice()), `a notice: ${notice().textContent}`);""",
        sabotage_preload=SKIP_SAVES,
        receipt=_calls(),
    ),
    Check(
        id="notify-step-left-empty-on-a-fresh-store-turns-it-off",
        fixture="fresh",
        path=f"{PAGE}#notify",
        act="""
            await loaded();
            press("o-next");
            await onStep("model");
        """,
        script=NO_ERROR,
        sabotage_preload=rewrite_post("/api/settings/notify", "body.off = false;"),
        receipt=_calls(
            {"notify.discord_webhook_url": ""}, {"notify.email_to": "", "notify.email_from": ""}
        ),
    ),
    Check(
        id="first-issue-turns-on-vote-similarity-with-the-starting-embedder",
        fixture="model-skipped",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
            await voteSimilaritySaved();
        """,
        script="""
            const line = $("#o-vote-similarity");
            expect(!visible(line), `refused: ${line.textContent}`);
        """,
        sabotage_preload=rewrite_post("/api/settings/vote-similarity", "body.provider = null;"),
        receipt=_calls(STARTING_ON),
    ),
    Check(
        id="finish-leaves-for-settings",
        fixture="empty",
        path=f"{PAGE}#first-issue",
        act="""
            await loaded();
            await issueRead();
        """,
        script="""
            const finish = $("#o-finish");
            expect(visible(finish), "Finish is hidden on the last step");
            expect(finish.getAttribute("href") === "/settings?from=onboarding",
              `Finish points at ${finish.getAttribute("href")}`);
            const bar = $(".site-nav .settings-link");
            expect(bar.getAttribute("href") === "/settings?from=onboarding",
              `the site bar points at ${bar.getAttribute("href")}`);
        """,
        sabotage="""$("#o-finish").setAttribute("href", "/settings");""",
    ),
    Check(
        id="an-empty-deployment-is-sent-from-settings-to-the-wizard",
        fixture="empty",
        path=SETTINGS,
        act="await loaded();",
        script="""
            expect(location.pathname === "/onboarding", `landed on ${location.pathname}`);
            expect(visible($("#o-opening")), "no opening");
        """,
        sabotage="""$("#o-opening").hidden = true;""",
    ),
    Check(
        id="has-sources-opens-the-wizard-without-the-list",
        fixture="has-sources",
        path=FIRST,
        act="""
            await loaded();
            await skipTo("sources");
            await feedsDrawn();
        """,
        script="""
            expect(location.pathname === "/onboarding", `landed on ${location.pathname}`);
            expect(visible($("#o-steps")), "no step list");
            const line = $("#o-feeds-had");
            expect(visible(line), "the line saying this deployment has sources is hidden");
            expect(line.textContent.includes("under Sources in Settings"), line.textContent);
            expect(!feedRows().filter(visible).length, `${feedRows().length} feeds listed`);
            expect(!topicRows().filter(visible).length, `${topicRows().length} topics listed`);
            expect(!$("#o-next").disabled, "Next waits for a topic no one can choose");
        """,
        sabotage="""$("#o-feeds-had").hidden = true;""",
        receipt=_both_untouched,
    ),
    Check(
        id="has-sources-keeps-the-step-a-reload-opens",
        fixture="has-sources",
        path=f"{PAGE}#votes",
        act="await loaded();",
        script="""
            expect(location.pathname === "/onboarding", `landed on ${location.pathname}`);
            expect(same(shownSteps(), ["votes"]), `shown: ${shownSteps()}`);
        """,
        sabotage="""$('.step[data-step="votes"]').hidden = true;""",
    ),
    Check(
        id="partial-has-no-wizard",
        fixture="partial",
        path=PAGE,
        act="""await waitFor(() => $(".settings-nav"), "the settings page");""",
        script="""
            expect(location.pathname === "/settings", `landed on ${location.pathname}`);
            expect(!$("#o-steps"), "the wizard is on the page");
            expect($(".settings-nav"), "not the settings page");
        """,
        sabotage="""$(".settings-nav").remove();""",
    ),
    Check(
        id="fits-375",
        fixture="empty",
        path=FIRST,
        width=375,
        act="await loaded();",
        script="""
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""$(".steps").style.minWidth = "600px";""",
    ),
    Check(
        id="fits-sources-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(*LABELS)}
        """,
        script="""
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""feedRows()[0].style.minWidth = "600px";""",
    ),
    Check(
        id="fits-topics-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_choose(*LABELS)}
        """,
        script="""
            expect(topicsScreen(), "the topics screen is hidden");
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""topicRows()[0].style.minWidth = "600px";""",
    ),
    Check(
        id="fits-votes-375",
        fixture="cards",
        path=f"{PAGE}#votes",
        width=375,
        act="""
            await loaded();
            await cardsDrawn();
        """,
        script="""
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""cardRows()[0].style.minWidth = "600px";""",
    ),
    Check(
        id="fits-first-issue-375",
        fixture="first-issue",
        path=f"{PAGE}#first-issue",
        width=375,
        act="""
            await loaded();
            await issueRead();
            press("o-start");
            await runEnded();
        """,
        script="""
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""notice().style.minWidth = "600px";""",
    ),
    Check(
        id="fits-model-375",
        fixture="fresh",
        path=f"{PAGE}#model",
        width=375,
        act="""
            await loaded();
            await modelDrawn();
            $("#o-advanced").open = true;
        """,
        script="""
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""$("#o-advanced").style.minWidth = "600px";""",
    ),
    Check(
        id="tap-model-375",
        fixture="fresh",
        path=f"{PAGE}#model",
        width=375,
        act="""
            await loaded();
            await modelDrawn();
        """,
        script="""expectTapTargets("#o-providers .choice, #o-check, #o-advanced summary");""",
        sabotage=restyle(
            "#o-providers .choice { padding: 0 !important; line-height: 1 !important; }"
        ),
    ),
    Check(
        id="fits-own-feed-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            await addOwn({json.dumps(OWN_HOME)});
            await addOwn({json.dumps(BARE_HOME)});
        """,
        script="""
            expect(ownRows().length === 1 && ownNotice().classList.contains("err"),
              "the own feed or the refusal is missing");
            const problem = overflow("onboarding");
            expect(!problem, problem);
        """,
        sabotage="""$(".add-feed").style.minWidth = "600px";""",
    ),
    Check(
        id="tap-own-feed-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(ONE_TOPIC)}
            await addOwn({json.dumps(OWN_HOME)});
        """,
        script="""expectTapTargets("#o-own-url, #o-own-add, #o-own-import, #o-own .choice");""",
        sabotage=restyle(
            "#o-own-add, #o-own .choice { height: 30px !important; min-height: 0 !important;"
            " padding: 0 !important; line-height: 1 !important; }"
        ),
    ),
    Check(
        id="tap-votes-375",
        fixture="cards",
        path=f"{PAGE}#votes",
        width=375,
        act="""
            await loaded();
            await cardsDrawn();
        """,
        # The control is tapped as one: `.seg` clips its buttons' outer corners to
        # its own radius, which the per-element sampling would read as a lost tap.
        script="""
            expectTapTargets("#o-cards .seg");
            const small = $$("#o-cards .seg button").filter((b) => {
              const r = b.getBoundingClientRect();
              return r.width < TAP || r.height < TAP;
            });
            expect(!small.length, `under ${TAP}px: ${small.map(named).join(", ")}`);
        """,
        sabotage=restyle("#o-cards .seg > * { height: 30px !important; }"),
    ),
    Check(
        id="tap-feeds-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await loaded();
            await feedsDrawn();
            {_feeds_of(*LABELS)}
        """,
        script="""expectTapTargets("#o-feeds .choice");""",
        sabotage=restyle("#o-feeds .choice { padding: 0 !important; line-height: 1 !important; }"),
    ),
    Check(
        id="tap-topics-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act="""
            await loaded();
            await feedsDrawn();
        """,
        script="""expectTapTargets("#o-topics .tile");""",
        sabotage=restyle(
            "#o-topics .tile { min-height: 0 !important; padding: 0 !important; }"
            " #o-topics .tile .label { display: none !important; }"
        ),
    ),
    Check(
        id="tap-steps-375",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=375,
        act="await loaded();",
        script="""expectTapTargets(".step-nav .btn");""",
        sabotage=restyle(".step-nav .btn { height: 30px !important; }"),
    ),
    Check(
        id="tap-site-bar-375",
        fixture="empty",
        path=PAGE,
        width=375,
        act="""await waitFor(() => visible($(".site-nav a.archive-link")), "the archive link");""",
        script="""expectTapTargets(".brand, .site-nav a");""",
        sabotage=NO_SITE_BAR_AREAS,
    ),
]
# The page never scrolls sideways at the largest type size either.
_CHECKS += [
    largest_twin(check, check.id.replace("fits-", "fits-largest-"), f"{check.fixture}-largest")
    for check in _CHECKS
    if check.id
    in (
        "fits-375",
        "fits-topics-375",
        "fits-sources-375",
        "fits-votes-375",
        "fits-own-feed-375",
        "fits-model-375",
    )
]


def _outline(url: str, **named: str) -> str:
    attributes = "".join(f" {key}={quoteattr(value)}" for key, value in named.items())
    return f'<outline type="rss"{attributes} xmlUrl={quoteattr(url)}/>'


def _folder(*outlines: str) -> str:
    return f'<outline text="Folder">{"".join(outlines)}</outline>'


def _opml(*outlines: str, encoding: str = "UTF-8") -> str:
    return (
        f'<?xml version="1.0" encoding="{encoding}"?>'
        f'<opml version="2.0"><body>{"".join(outlines)}</body></opml>'
    )


def _from_file(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return f"await fromFile({json.dumps(list(data))});"


def _own(name: str, url: str) -> dict:
    return {"name": name, "url": url, "tags": []}


def _bodies_posted(*bodies: dict) -> Callable[[Fixture], str | None]:
    """A receipt: Next posted exactly these bodies, in this order."""
    wanted = list(bodies)
    return lambda fixture: None if fixture.posted == wanted else f"posted: {fixture.posted}"


_NEXT = ({"press": "#o-next", "pointer": "mouse"}, {"release": True})


def _zh_fixture(fixture: str) -> str:
    return "zh-hant" if fixture == "empty" else fixture.replace("hosted-", "hosted-zh-")


def _notice(language: str, added: int, listed: int = 0, left: int = 0) -> str:
    t = translator(language)
    lines = [t("onboarding.import_added", count=added)]
    if listed:
        lines.append(t("onboarding.import_listed", count=listed))
    if left:
        lines.append(t("onboarding.import_left_out", count=left, max=FEED_CAP))
    return "\n".join(lines)


def _import_checks(
    check_id: str,
    content: str | bytes,
    names: list[str],
    posted: list[dict],
    *,
    counts: dict[str, int],
    fixture: str = "empty",
    before: str = "",
    script: str = "",
    sabotage: str = "",
    sabotage_preload: str = "",
) -> list[Check]:
    """A file imported on the feeds screen, then Next: the own rows, checked, the notice, and the
    bodies posted; once in English and once, as `-zh`, in zh-Hant."""
    checks = []
    for language, suffix in (("en", ""), ("zh-Hant", "-zh")):
        served = _zh_fixture(fixture) if suffix else fixture
        after = "#sources/confirm" if fixture.startswith("hosted") else "#votes"
        checks.append(
            Check(
                id=check_id + suffix,
                fixture=served,
                path=f"{PAGE}#sources/feeds",
                act=f"""
                    await loaded();
                    await feedsDrawn();
                    await importReady();
                    {before}
                    {_from_file(content)}
                """,
                gestures=_NEXT,
                script=f"""
                    await waitFor(() => location.hash === {json.dumps(after)}, "Next", 8000);
                    const names = ownNames();
                    expect(same(names, {json.dumps(names)}), `own feeds: ${{names.join("|")}}`);
                    const unchecked = ownRows().filter((row) => !$("input", row).checked);
                    expect(!unchecked.length, "an own feed is unchecked");
                    const text = ownNotice().textContent;
                    expect(text === {json.dumps(_notice(language, **counts))}, `notice: ${{text}}`);
                    expect(!ownNotice().classList.contains("err"), "the notice is an error");
                    {script}
                """,
                sabotage=sabotage,
                sabotage_preload=sabotage_preload,
                receipt=_bodies_posted(*posted),
            )
        )
    return checks


# Sabotages of what the import reads: a file read without its nested folders, an address compared
# as written, every file read as UTF-8, the table read as empty, and a list offered with no cap.
TOP_LEVEL_ONLY = """{
const parse = DOMParser.prototype.parseFromString;
DOMParser.prototype.parseFromString = function (...args) {
  const doc = parse.apply(this, args);
  doc.querySelectorAll("outline outline outline").forEach((outline) => outline.remove());
  return doc;
};
}"""
ADDRESSES_AS_WRITTEN = """window.URL = class { constructor() { throw new TypeError("probe"); } };"""
ALL_AS_UTF8 = """{
const Decoder = window.TextDecoder;
window.TextDecoder = class extends Decoder { constructor() { super("utf-8"); } };
}"""
ANY_FILE_HAS_A_FEED = """{
const parse = DOMParser.prototype.parseFromString;
DOMParser.prototype.parseFromString = function () {
  return parse.call(this, '<opml><body><outline xmlUrl="https://stray.example/feed"/></body></opml>',
    "text/xml");
};
}"""


BLANKS_ARE_FEEDS = """{
const read = Element.prototype.getAttribute;
Element.prototype.getAttribute = function (name) {
  const value = read.call(this, name);
  const blank = name === "xmlUrl" && value !== null && !value.trim();
  return blank ? "https://stray.example/feed" : value;
};
}"""


def answer_feeds(change: str) -> str:
    """A preload that changes the feed list's answer on its way to the page."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/onboarding/feeds")) return res;
  const data = await res.json();
  {change}
  return new Response(JSON.stringify(data), {{status: res.status}});
}};
}}
"""


def answer_table(when: str, body: str, status: int = 200) -> str:
    """A preload that answers the page's GET /api/sources itself while `when` holds."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = (input, init) => {{
  if (String(input).endsWith("/api/sources") && !init?.method && ({when})) {{
    return Promise.resolve(new Response({json.dumps(body)}, {{status: {status}}}));
  }}
  return realFetch(input, init);
}};
}}
"""


_UNREAD = translator("en")("settings.load_sources_failed", error="Error: D1 is busy")
NO_CAP = answer_feeds("delete data.max_sources;")
EMPTY_TABLE = answer_table("true", '{"sources": []}')
# The file's bytes arrive late, so what the page does while it reads them can be seen.
SLOW_FILE = """{
const bytes = File.prototype.arrayBuffer;
File.prototype.arrayBuffer = function () {
  return new Promise((done) => setTimeout(done, 1500)).then(() => bytes.call(this));
};
}"""
# Next goes on at once, waiting for nothing and posting nothing.
NEXT_WAITS_FOR_NOTHING = """$("#o-next").addEventListener("click", (event) => {
  event.stopImmediatePropagation();
  location.hash = "votes";
}, true);"""

_NESTED = [
    ("Top", "https://top.example/feed"),
    ("From text", "https://text.example/feed"),
    ("https://bare.example/feed", "https://bare.example/feed"),
    ("Deep", "https://deep.example/feed?format=rss"),
]
_NESTED_FILE = _opml(
    _outline(_NESTED[0][1], title="Top", text="Not this"),
    _folder(
        _outline(_NESTED[1][1], text="From text"),
        _folder(_outline(_NESTED[2][1]), _folder(_outline(_NESTED[3][1], title="  Deep  "))),
    ),
)
_TWICE_FILE = _opml(
    _outline("https://Dup.Example/feed", title="Dup"),
    _folder(_outline("https://dup.example/feed/", title="Dup again")),
    _outline(OWN_FEED.replace("own.test", "OWN.test"), title="The own feed again"),
)
_CLASH = [
    ("Same Name", "https://one.example/feed"),
    ("Same Name (2)", "https://two.example/feed"),
    (f"{LISTED['name'].upper()} (2)", "https://three.example/feed"),
]
_CLASH_FILE = _opml(
    _outline(_CLASH[0][1], title="Same Name"),
    _outline(_CLASH[1][1], title="Same Name"),
    _outline(_CLASH[2][1], title=LISTED["name"].upper()),
)
_LISTED_HOST = urlsplit(LISTED["url"]).netloc
_LISTED_SPELT = LISTED["url"].replace(_LISTED_HOST, _LISTED_HOST.upper(), 1)
_NEW = [(f"New {n}", f"https://new{n}.example/feed") for n in range(1, 5)]
_BIG5 = [("測試用週報甲", "https://big5.example/feed")]


def _added_elsewhere(name: str, url: str) -> dict:
    """A source another request adds while the page is open, as it posts it."""
    return {"name": name, "type": "rss", "url": url, "lane": "skim"}


def _adds_elsewhere(*sources: dict) -> str:
    return "".join(f'await tell("/api/sources", {json.dumps(source)});' for source in sources)


def _table_holds(*posted: dict, **addresses: str) -> Callable[[Fixture], str | None]:
    """A receipt: these bodies were posted, and each named source still has that address."""
    bodies = _bodies_posted(*posted)

    def receipt(fixture: Fixture) -> str | None:
        held = {name: source.url for name, source in fixture.sources.sources.items()}
        moved = [name for name, url in addresses.items() if held.get(name) != url]
        if moved:
            return f"held: {held}"
        return bodies(fixture)

    return receipt


_OWN_SPELT = OWN_FEED.replace("own.test", "OWN.test")


def _file_of(*feeds: tuple[str, str]) -> str:
    return _opml(*(_outline(url, title=name) for name, url in feeds))


_LISTED_ROW = f"""rowNamed({json.dumps(LISTED["name"], ensure_ascii=False)})"""

_CHECKS += [
    *_import_checks(
        "opml-nested-folders",
        _NESTED_FILE,
        [name for name, _ in _NESTED],
        [_own(*feed) for feed in _NESTED],
        counts={"added": 4},
        sabotage_preload=TOP_LEVEL_ONLY,
    ),
    *_import_checks(
        "opml-same-address-in-another-case",
        _TWICE_FILE,
        [OWN_NAME, "Dup"],
        [OWN_BODY, _own("Dup", "https://Dup.Example/feed")],
        counts={"added": 1, "listed": 2},
        before=f"await addOwn({json.dumps(OWN_HOME)});",
        sabotage_preload=ADDRESSES_AS_WRITTEN,
    ),
    *_import_checks(
        "opml-name-clash-takes-a-number",
        _CLASH_FILE,
        [name for name, _ in _CLASH],
        [_own(*feed) for feed in _CLASH],
        counts={"added": 3},
        sabotage="""$$("#o-own .name").forEach((el) => {
          el.textContent = el.textContent.replace(" (2)", "");
        });""",
    ),
    *_import_checks(
        "opml-listed-address-checks-its-row",
        _file_of(("Another title", _LISTED_SPELT)),
        [],
        [as_posted(LISTED)],
        counts={"added": 0, "listed": 1},
        script=f"""
            const row = {_LISTED_ROW};
            expect(row && $("input", row).checked, "the listed row is not checked");
        """,
        sabotage=f"""pick({json.dumps(LISTED["name"], ensure_ascii=False)});""",
    ),
    *_import_checks(
        "opml-held-address-is-left-as-it-is",
        _file_of(
            ("Listed and held", PICKS[0]["url"]),
            ("By another title", BY_TOOL.url.replace("tool.example", "TOOL.example")),
            (BY_TOOL.name.lower(), "https://fresh.example/feed"),
        ),
        [f"{BY_TOOL.name.lower()} (2)"],
        [_own(f"{BY_TOOL.name.lower()} (2)", "https://fresh.example/feed")],
        counts={"added": 1, "listed": 2},
        fixture="hosted-table",
        sabotage_preload=EMPTY_TABLE,
    ),
    *_import_checks(
        "opml-cap-leaves-the-rest-out",
        _file_of(*_NEW),
        [name for name, _ in _NEW[:2]],
        [_own(*feed) for feed in _NEW[:2]],
        counts={"added": 2, "left": 2},
        fixture="hosted-cap",
        sabotage_preload=NO_CAP,
    ),
    *_import_checks(
        "opml-at-the-cap-a-listed-row-stays-unchecked",
        _file_of(*_NEW[:2], (LISTED["name"], LISTED["url"])),
        [name for name, _ in _NEW[:2]],
        [_own(*feed) for feed in _NEW[:2]],
        counts={"added": 2, "left": 1},
        fixture="hosted-cap",
        script=f"""
            const row = {_LISTED_ROW};
            expect(!row || !$("input", row).checked, "the listed row is checked past the cap");
        """,
        sabotage_preload=NO_CAP,
    ),
    *_import_checks(
        "opml-a-left-out-address-named-again-stays-left-out",
        _file_of(*_NEW[:3], _NEW[2]),
        [name for name, _ in _NEW[:2]],
        [_own(*feed) for feed in _NEW[:2]],
        counts={"added": 2, "left": 2},
        fixture="hosted-cap",
        sabotage_preload=NO_CAP,
    ),
    *(
        Check(
            id=f"opml-leaves-an-unchecked-own-row-alone{suffix}",
            fixture=fixture,
            path=f"{PAGE}#sources/feeds",
            act=f"""
                await loaded();
                await feedsDrawn();
                await addOwn({json.dumps(OWN_HOME)});
                $("input", ownRows()[0]).click();
                {_from_file(_file_of(*new, ("Named again", _OWN_SPELT)))}
            """,
            # The row checked again, as an import that changed it would leave it.
            sabotage="""const box = $("input", ownRows()[0]); box.disabled = false; box.click();""",
            gestures=_NEXT,
            script=f"""
                await waitFor(() => location.hash === {json.dumps(after)}, "Next", 8000);
                expect(!$("input", ownRows()[0]).checked, "the own row is checked again");
                expect(ownRows().length === {len(new) + 1}, `${{ownRows().length}} own rows`);
                const text = ownNotice().textContent;
                const wanted = {json.dumps(_notice("en", len(new), listed=1))};
                expect(text === wanted, `notice: ${{text}}`);
            """,
            receipt=_bodies_posted(*(_own(*feed) for feed in new)),
        )
        for suffix, fixture, new, after in (
            ("", "empty", _NEW[:1], "#votes"),
            ("-at-the-cap", "hosted-cap", _NEW[:2], "#sources/confirm"),
        )
    ),
    Check(
        id="opml-held-table-unread-is-read-with-the-file",
        fixture="hosted-table",
        path=f"{PAGE}#sources/feeds",
        preload=answer_table("!window.tableUp", '{"error": "D1 is busy"}', 500),
        act=f"""
            await loaded();
            await feedsDrawn();
            await importReady();
            window.tableUp = true;
            {_from_file(_file_of(("By another title", BY_TOOL.url)))}
        """,
        script=f"""
            const names = ownNames();
            expect(!names.length, `a held address was added: ${{names.join("|")}}`);
            const text = ownNotice().textContent;
            expect(text === {json.dumps(_notice("en", 0, listed=1))}, `notice: ${{text}}`);
        """,
        sabotage_preload=EMPTY_TABLE,
        receipt=_bodies_posted(),
    ),
    Check(
        id="opml-held-table-unreadable-adds-nothing",
        fixture="hosted-table",
        path=f"{PAGE}#sources/feeds",
        preload=answer_table("true", '{"error": "D1 is busy"}', 500),
        act=f"""
            await loaded();
            await feedsDrawn();
            {_from_file(_file_of(*_NEW[:1]))}
        """,
        script=f"""
            const names = ownNames();
            expect(!names.length, `added with the table unread: ${{names.join("|")}}`);
            expect(ownNotice().classList.contains("err"), "the notice is not an error");
            const text = ownNotice().textContent;
            expect(text === {json.dumps(_UNREAD)}, `notice: ${{text}}`);
        """,
        sabotage_preload=EMPTY_TABLE,
        receipt=_bodies_posted(),
    ),
    *_import_checks(
        "opml-big5-gives-the-names",
        _opml(*(_outline(url, title=name) for name, url in _BIG5), encoding="Big5").encode("big5"),
        [name for name, _ in _BIG5],
        [_own(*feed) for feed in _BIG5],
        counts={"added": 1},
        sabotage_preload=ALL_AS_UTF8,
    ),
    *(
        Check(
            id=f"opml-refuses-{slug}",
            fixture="empty",
            path=f"{PAGE}#sources/feeds",
            act=f"""
                await loaded();
                await feedsDrawn();
                {_from_file(content)}
            """,
            gestures=_NEXT,
            script=f"""
                await onStep("votes");
                const text = ownNotice().textContent;
                expect(ownNotice().classList.contains("err"), `not an error: ${{text}}`);
                expect(text === {json.dumps(translator("en")(key))}, `notice: ${{text}}`);
                expect(!ownRows().length, `${{ownRows().length}} own feeds listed`);
                expect(picked() === "0 feeds picked.", `count: ${{picked()}}`);
            """,
            sabotage_preload=broken,
            receipt=_bodies_posted(),
        )
        for slug, content, key, broken in (
            ("a-file-not-xml", "a list of feeds", "settings.import_not_xml", ANY_FILE_HAS_A_FEED),
            (
                "an-unknown-encoding",
                _opml(_outline("https://x.example/feed"), encoding="x-nope"),
                "settings.import_not_xml",
                ALL_AS_UTF8,
            ),
            (
                "a-file-with-no-feed",
                _opml('<outline text="Folder"/>'),
                "settings.import_no_feeds",
                ANY_FILE_HAS_A_FEED,
            ),
            (
                "a-file-with-only-empty-addresses",
                _opml(_outline("", title="A"), _folder(_outline("   ", title="B"))),
                "settings.import_no_feeds",
                BLANKS_ARE_FEEDS,
            ),
        )
    ),
    Check(
        id="opml-pressed-next-while-reading-is-posted",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        preload=SLOW_FILE,
        act=f"""
            await loaded();
            await feedsDrawn();
            await importReady();
            chooseText({json.dumps(_file_of(*_NEW[:2]))});
        """,
        sabotage=NEXT_WAITS_FOR_NOTHING,
        gestures=_NEXT,
        script="""
            await onStep("votes");
        """,
        receipt=_bodies_posted(*(_own(*feed) for feed in _NEW[:2])),
    ),
    Check(
        id="opml-shuts-both-adds-while-reading",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        preload=SLOW_FILE,
        act=f"""
            await loaded();
            await feedsDrawn();
            await importReady();
            $("#o-own-import").focus();
            chooseText({json.dumps(_file_of(*_NEW[:1]))});
        """,
        script=f"""
            expect($("#o-own-add").disabled && $("#o-own-import").disabled, "an add is live");
            expect(!$("#o-next").disabled, "Next is shut");
            const text = ownNotice().textContent;
            expect(text === {json.dumps(translator("en")("settings.import_reading"))},
              `notice: ${{text}}`);
            expect(ownNotice().getAttribute("aria-busy") === "true", "the notice is not busy");
            const focused = document.activeElement;
            expect(focused === ownNotice(), `focus: ${{focused.tagName}}`);
            await waitFor(ownSettled, "the import");
            expect(!$("#o-own-add").disabled && !$("#o-own-import").disabled, "an add stays shut");
            expect(document.activeElement === $("#o-own-import"), "focus did not come back");
        """,
        sabotage="""$("#o-own-add").disabled = false;""",
    ),
    Check(
        id="opml-shut-while-a-check-is-out",
        fixture="own-feed-slow",
        path=f"{PAGE}#sources/feeds",
        act=f"""
            await loaded();
            await feedsDrawn();
            await importReady();
            setValue($("#o-own-url"), {json.dumps(OWN_HOME)});
            press("o-own-add");
        """,
        script="""
            expect($("#o-own-import").disabled, "the import is live while a check is out");
            await waitFor(ownSettled, "the check", 15000);
            expect(!$("#o-own-import").disabled, "the import stays shut");
        """,
        sabotage="""$("#o-own-import").disabled = false;""",
    ),
    Check(
        id="opml-waits-for-the-list",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        preload="""{
          const realFetch = window.fetch;
          window.fetch = (input, init) => String(input).endsWith("/api/onboarding/feeds")
            ? new Promise(() => {}) : realFetch(input, init);
        }""",
        act="await loaded();",
        script="""expect($("#o-own-import").disabled, "the import is live with no list read");""",
        sabotage="""$("#o-own-import").disabled = false;""",
    ),
    Check(
        id="opml-button-opens-the-file-picker",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        preload="""HTMLInputElement.prototype.click = function () { window.opened = this.id; };""",
        act="""
            await loaded();
            await feedsDrawn();
            await importReady();
        """,
        sabotage=dead("o-own-import"),
        gestures=({"press": "#o-own-import", "pointer": "mouse"}, {"release": True}),
        script="""expect(window.opened === "o-own-file", `opened: ${window.opened}`);""",
    ),
]

# One unbroken run: no hyphen, space or slash a line may break at.
# What Next reads before it posts, against sources added while the page is open.
_MINE = ("Foo", "https://mine.example/feed")
_THEIRS = "https://theirs.example/feed"
_OTHERS = "https://others.example/feed"
_AS_EMPTY_WHILE_PICKING = answer_table('location.hash === "#sources/feeds"', '{"sources": []}')
_GAINED_SPELT = _NEW[0][1].replace("new1.example", "NEW1.example") + "/"
_AS_UNREACHABLE = """{
const realFetch = window.fetch;
window.fetch = (input, init) => window.tableDown && String(input).endsWith("/api/sources")
  && !init?.method ? Promise.reject(new TypeError("probe")) : realFetch(input, init);
}"""

_CHECKS += [
    Check(
        id="sources-next-renumbers-a-name-the-tool-added",
        fixture="hosted",
        path=f"{PAGE}#sources/feeds",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_from_file(_file_of(_MINE))}
            await agentAdds({{name: "Foo", url: {json.dumps(_THEIRS)}}});
        """,
        gestures=_NEXT,
        script="""
            await waitFor(() => location.hash === "#sources/confirm", "Next", 8000);
            expect(same(ownNames(), ["Foo (2)"]), `own feeds: ${ownNames().join("|")}`);
        """,
        sabotage_preload=_AS_EMPTY_WHILE_PICKING,
        receipt=_table_holds(_own("Foo (2)", _MINE[1]), Foo=_THEIRS),
    ),
    Check(
        id="sources-next-renumbers-a-name-another-request-added",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        act=f"""
            await loaded();
            await feedsDrawn();
            await addOwn({json.dumps(OWN_HOME)});
            {_from_file(_file_of(_MINE))}
            {
            _adds_elsewhere(
                _added_elsewhere(OWN_NAME.upper(), _OTHERS),
                _added_elsewhere("Foo", _THEIRS),
            )
        }
        """,
        gestures=_NEXT,
        script=f"""
            await onStep("votes");
            const names = ownNames();
            expect(same(names, [{json.dumps(OWN_NAME + " (2)")}, "Foo (2)"]),
              `own feeds: ${{names.join("|")}}`);
        """,
        sabotage_preload=_AS_EMPTY_WHILE_PICKING,
        receipt=_table_holds(
            _added_elsewhere(OWN_NAME.upper(), _OTHERS),
            _added_elsewhere("Foo", _THEIRS),
            _own(f"{OWN_NAME} (2)", OWN_FEED),
            _own("Foo (2)", _MINE[1]),
            Foo=_THEIRS,
        ),
    ),
    Check(
        id="sources-next-posts-no-address-the-table-gained",
        fixture="empty",
        path=f"{PAGE}#sources/feeds",
        act=f"""
            await loaded();
            await feedsDrawn();
            {_from_file(_file_of(*_NEW[:2]))}
            {_adds_elsewhere(_added_elsewhere("Elsewhere", _GAINED_SPELT))}
        """,
        gestures=_NEXT,
        script=f"""
            await onStep("votes");
            const row = ownRows()[0];
            expect($("input", row).disabled, "the held row can still be picked");
            const side = $(".label", row).textContent;
            expect(side === {json.dumps(translator("en")("onboarding.state_added"))}, side);
        """,
        sabotage_preload=_AS_EMPTY_WHILE_PICKING,
        receipt=_bodies_posted(_added_elsewhere("Elsewhere", _GAINED_SPELT), _own(*_NEW[1])),
    ),
    *(
        Check(
            id=f"sources-next-posts-nothing-when-{slug}",
            fixture="empty",
            path=f"{PAGE}#sources/feeds",
            preload=broken,
            act=f"""
                await loaded();
                await feedsDrawn();
                {_from_file(_file_of(*_NEW[:2]))}
                window.tableDown = true;
            """,
            gestures=_NEXT,
            script=f"""
                await waitFor(() => settled() && notice().classList.contains("err"), "why");
                const text = notice().textContent;
                expect(text === {json.dumps(said)}, `notice: ${{text}}`);
                expect(location.hash === "#sources/feeds", `on ${{location.hash}}`);
                expect(!$("#o-next").disabled, "Next stays shut");
            """,
            sabotage_preload=answer_table("window.tableDown", '{"sources": []}'),
            receipt=_bodies_posted(),
        )
        for slug, broken, said in (
            (
                "the-table-read-is-refused",
                answer_table("window.tableDown", '{"error": "D1 is busy"}', 500),
                "D1 is busy",
            ),
            (
                "the-session-ended-before-the-table-read",
                answer_table("window.tableDown", "{}", 401),
                translator("en")("onboarding.session_expired"),
            ),
            (
                "the-table-read-gets-no-answer",
                _AS_UNREACHABLE,
                translator("en")("onboarding.unreachable", reason="probe"),
            ),
        )
    ),
]

_LONG = "https://long.example/" + "unbrokenaddress" * 8
_LONG_FILE = _opml(_outline(_LONG), _outline(LISTED["url"]))
_REFUSES_A_SAVE = """{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/sources") && init?.method === "POST"
  ? Promise.resolve(new Response('{"error": "no"}', {status: 422})) : realFetch(input, init);
}"""

_CHECKS += [
    check
    for fixture, suffix in (("empty", ""), ("zh-hant", "-zh"))
    for check in (
        Check(
            id=f"fits-375-opml-import{suffix}",
            fixture=fixture,
            path=f"{PAGE}#sources/feeds",
            width=375,
            act=f"""
                await loaded();
                await feedsDrawn();
                await importReady();
                {_from_file(_LONG_FILE)}
            """,
            script="""
                expect(visible($("#o-own-import")), "no import button");
                expect(ownRows().length === 1, "nothing was imported");
                const problem = overflow("onboarding");
                expect(!problem, problem);
            """,
            sabotage=restyle("#o-own .name { overflow-wrap: normal !important; }"),
        ),
        Check(
            id=f"fits-375-opml-not-added{suffix}",
            fixture=fixture,
            path=f"{PAGE}#sources/feeds",
            width=375,
            preload=_REFUSES_A_SAVE,
            act=f"""
                await loaded();
                await feedsDrawn();
                await importReady();
                {_from_file(_LONG_FILE)}
                press("o-next");
                await waitFor(() => settled() && notice().classList.contains("err"), "the refusal");
            """,
            script="""
                const problem = overflow("onboarding");
                expect(!problem, problem);
            """,
            sabotage=restyle(".step-nav .notice { overflow-wrap: normal !important; }"),
        ),
    )
]


def _label_tracking(kind: str, tag: str) -> Check:
    """Every label the wizard shows, its step labels and its field names, tracks as the page's
    language sets the label role (ui-language.md §3; owner, 2026-12-13): 0.1em, and 0.04em in
    Traditional Chinese. In English the step labels keep the wizard's own 0.06em."""
    chinese = tag != "en"
    wanted = 0.04 if chinese else 0.1
    return Check(
        id="label-tracking" + ("-zh-hant" if chinese else ""),
        fixture=kind,
        path=f"{PAGE}#basics",
        act="await loaded();",
        script=f"""
            expect(document.documentElement.lang === {json.dumps(tag)},
              `lang: ${{document.documentElement.lang}}`);
            const em = (el) => parseFloat(getComputedStyle(el).letterSpacing)
              / parseFloat(getComputedStyle(el).fontSize);
            const labels = $$(".label").filter(visible);
            expect(labels.some((el) => el.closest(".steps"))
              && labels.some((el) => el.matches("label")), "no step or field label shows");
            const want = (el) => {json.dumps(chinese)} || !el.closest(".steps") ? {wanted} : 0.06;
            const off = labels.filter((el) => Math.abs(em(el) - want(el)) > 0.002);
            expect(!off.length, off.map((el) => `${{named(el)}} tracks ${{em(el).toFixed(3)}}em`)
              .join(", "));
        """,
        # The other language's tracking.
        sabotage=restyle(f".label {{ letter-spacing: {0.1 if chinese else 0.04}em !important; }}"),
    )


_CHECKS += [_label_tracking("empty", "en"), _label_tracking("zh-hant", "zh-Hant")]
_CHECKS += [
    Check(
        id="the-buttons-are-pills-and-none-glows",
        fixture="empty",
        path=FIRST,
        act="await loaded();",
        script="""
            const radius = (el) => parseFloat(getComputedStyle(el).borderTopLeftRadius);
            const pill = (el) => radius(el) >= el.getBoundingClientRect().height / 2;
            for (const id of ["o-next", "o-skip"]) {
              expect(pill($("#" + id)), `#${id} is no pill: ${radius($("#" + id))}px`);
            }
            const shadow = (el) => getComputedStyle(el).boxShadow;
            for (const id of ["o-next", "o-skip"]) {
              expect(shadow($("#" + id)) === "none", `#${id} glows: ${shadow($("#" + id))}`);
            }
            const card = $(".step:not([hidden])");
            expect(radius(card) === 24, `the step card's radius: ${radius(card)}px`);
            expect(shadow(card) !== "none", "the step card casts no shadow");
        """,
        sabotage="""
            $("#o-next").style.borderRadius = "6px";
            $("#o-next").style.boxShadow = "0 0 28px -8px lime";
        """,
    ),
    Check(
        id="the-step-card-and-two-tile-columns-hold-at-390",
        fixture="empty",
        path=f"{PAGE}#sources",
        width=390,
        # A phone draws an overlay scrollbar; the classic one would take 15px of the 390.
        act="""
            document.documentElement.style.scrollbarWidth = "none";
            await loaded();
            await feedsDrawn();
        """,
        script="""
            const card = $(".step:not([hidden])");
            const radius = parseFloat(getComputedStyle(card).borderTopLeftRadius);
            expect(radius === 20, `the step card's radius: ${radius}px`);
            const tiles = topicRows();
            expect(tiles.length > 2, "the topics are not drawn");
            const [a, b] = tiles.map((tile) => tile.getBoundingClientRect());
            expect(Math.abs(a.top - b.top) < 1 && b.left > a.left, "the tiles are in one column");
            const el = document.documentElement;
            expect(el.scrollWidth <= el.clientWidth, `${el.scrollWidth} wide in ${el.clientWidth}`);
        """,
        sabotage="""$("#o-topics").style.gridTemplateColumns = "1fr";""",
    ),
]
_CHECKS += [
    largest_twin(check, check.id + "-largest", "empty-largest")
    for check in _CHECKS
    if check.id in ("the-opening-fits-390", "the-opening-fits-1280x800")
]

A_PICK, B_PICK = json.dumps(PICKS[0]["name"]), json.dumps(PICKS[1]["name"])
# The dialog's timer never fires, so only a return to the tab reads the sources.
NO_TIMER = """{
const real = window.setInterval;
window.setInterval = (fn, ms, ...rest) => ms === 5000 ? 0 : real(fn, ms, ...rest);
}"""
# The tab can be put behind another: `window.__hide(true)`.
HIDEABLE = """{
let hidden = false;
Object.defineProperty(document, "hidden", {get: () => hidden});
window.__hide = (on) => { hidden = on; document.dispatchEvent(new Event("visibilitychange")); };
}"""
# A sabotage: the page hears nothing of the tab coming back.
DEAF_TO_RETURN = """{
const drop = new Set(["visibilitychange", "focus"]);
for (const target of [document, window]) {
  const real = target.addEventListener;
  target.addEventListener = (type, ...rest) => {
    if (!drop.has(type)) real.call(target, type, ...rest);
  };
}
}"""


def sources_answer(how: str) -> str:
    """A preload: GET /api/sources answers `how`, a promise or null for the server's own."""
    return f"""{{
const realFetch = window.fetch;
window.fetch = (input, init) => {{
  const read = String(input) === "/api/sources" && !(init && init.method);
  return (read && ({how})) || realFetch(input, init);
}};
}}"""


# A sabotage: a removal is answered as done and never sent.
DELETE_UNSENT = """{
const realFetch = window.fetch;
window.fetch = (input, init) => init && init.method === "DELETE"
  ? Promise.resolve(new Response('{"ok": true}')) : realFetch(input, init);
}"""


def _tokens(*bodies: dict) -> Callable[[Fixture], str | None]:
    """A receipt: POST /api/account/mcp took exactly these bodies."""
    return lambda fixture: (
        None if fixture.tokens == list(bodies) else f"token posts: {fixture.tokens}"
    )


def _table(*entries: dict) -> Callable[[Fixture], str | None]:
    """A receipt: the table holds exactly these sources."""
    wanted = {entry["name"] for entry in entries}
    return lambda fixture: (
        None if set(fixture.sources.sources) == wanted else f"table: {set(fixture.sources.sources)}"
    )


_EN = translator("en")
MAKING, CLOSE, CLOSE_MAIL, READING, FAILED, LATER, DONE = (
    json.dumps(_EN(f"onboarding.wait_{key}"))
    for key in ("making", "close", "close_mail", "reading", "failed", "later", "done")
)


def at_clock(moment: datetime) -> str:
    """A preload: the browser's clock opens at `moment` and runs on from there."""
    return f"""{{
const Real = Date;
const now = () => {int(moment.timestamp() * 1000)} + performance.now();
window.Date = class extends Real {{
  constructor(...args) {{ if (args.length) super(...args); else super(now()); }}
  static now() {{ return now(); }}
}};
}}"""


def first_issue_answer(change: str) -> str:
    """A preload: each GET /api/onboarding/first-issue is changed, as `data`, by `change`."""
    return f"""{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const answer = await realFetch(input, init);
  if (String(input) !== "/api/onboarding/first-issue") return answer;
  const data = await answer.json();
  {change}
  return new Response(JSON.stringify(data), {{status: answer.status}});
}};
}}"""


# The start's answer is lost, with the start itself or after it, as `sent` says.
def start_cut_off(sent: bool) -> str:
    return f"""{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  if (!String(input).startsWith("/run")) return realFetch(input, init);
  if ({json.dumps(sent)}) await realFetch(input, init);
  throw new TypeError("cut off");
}};
}}"""


_TO_START = """
    await loaded();
    await waitFor(() => visible($("#o-start")), "Start");
"""
_STARTED = (
    _TO_START
    + f"""
    press("o-start");
    await onWait({MAKING});
    await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
"""
)

# The first issue made and published, as the hosted Worker answers it.
_MADE = (
    "data.made = true; data.queue = null; data.start = null; data.run = {id: 1, status: 'ok',"
    f" digest_url: location.origin + {json.dumps(HOSTED_ISSUE)}}};"
)
# The tour's way back (static/tour.js `BACK.wait`).
_FROM_TOUR = f"{PAGE}?from=tour#first-issue"
# Preloads: the address gains the tour's mark, or loses it, before the page reads it.
_MARKED = 'history.replaceState(null, "", "?from=tour" + location.hash);'
_UNMARKED = 'history.replaceState(null, "", location.pathname + location.hash);'
# What the page come back from the tour shows of a made issue: Read it, the one primary, and no
# move.
_OFFERS_READ = f"""
    expect(location.pathname === "/onboarding", location.href);
    expect(waitSays() === {DONE}, waitSays());
    const primaries = $$("#o-wait .btn.primary").filter(visible).map((el) => el.id);
    expect(same(primaries, ["o-wait-read"]), `primaries: ${{primaries}}`);
    const read = $("#o-wait-read");
    expect(read.getAttribute("href").endsWith({json.dumps(HOSTED_ISSUE)}), read.href);
    expect(read.textContent.trim() === {json.dumps(_EN("onboarding.wait_read"))}, read.textContent);
"""


def _running(fixture: Fixture) -> None:
    """A setup: the registry holds the tenant's run, queued a minute ago and under way."""
    queued_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    fixture.queue = {"live": True, "queued_at": queued_at}


# The note of a run under way, once the page has read it.
_NOTED = f"""
    await onWait({MAKING});
    const note = () => $("#o-wait-note").textContent;
    await waitFor(() => [{CLOSE}, {CLOSE_MAIL}].includes(note()), "the note");
    ctx.note = $("#o-wait-note").textContent;
"""

_CHECKS += [
    Check(
        id="waiting-page-says-the-sources-are-read-before-the-run",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_TO_START
        + f"""
            await runDoes({{hold: true}});
            press("o-start");
            await onWait({MAKING});
            await sleep(1200);
            const note = $("#o-wait-note");
            ctx.busy = [note.textContent, note.getAttribute("aria-busy"), visible(note)];
            await runDoes({{hold: false}});
            await waitFor(() => note.textContent === {CLOSE}, "the run queued", 8000);
            ctx.after = note.getAttribute("aria-busy");
        """,
        script=f"""
            expect(same(ctx.busy, [{READING}, "true", true]), `${{ctx.busy}}`);
            expect(ctx.after === null, "still busy");
        """,
        # The start seems answered at once.
        sabotage_preload=start_cut_off(False)
        + first_issue_answer("data.queue = {live: true, queued_at: new Date().toISOString()};"),
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="start-becomes-the-waiting-page",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + """
            ctx.focus = document.activeElement.id;
            ctx.said = [
              $("#o-wait").innerText, $("#o-wait-note").textContent, visible($("#o-wait-line")),
            ];
            await sleep(2100);
            ctx.later = $("#o-wait").innerText;
        """,
        script=f"""
            expect(!loud().length, `still shows: ${{loud()}}`);
            expect(visible($(".site-bar")), "the site bar is gone");
            expect(ctx.focus === "o-wait-heading", `focus: ${{ctx.focus}}`);
            // A run under way shows the note and no timer: no line, no figure, nothing moving.
            expect(same(ctx.said.slice(1), [{CLOSE}, false]), `${{ctx.said}}`);
            expect(!/\\d/.test(ctx.said[0]) && ctx.said[0] === ctx.later,
              `${{ctx.said[0]}} / ${{ctx.later}}`);
            const pressable = $$("#o-wait .btn").filter(visible).map((el) => el.id);
            expect(same(pressable, ["o-wait-tour", "o-wait-agent", "o-wait-copy"]),
              `${{pressable}}`);
            expect(location.hash === "#first-issue", location.hash);
            expect($("#o-finish").getAttribute("href") === "/", "Finish goes to Settings");
        """,
        sabotage="""$(".step-nav").hidden = false;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    # While the issue is made, or left for later, the quiet page's one primary is the tour over a
    # demo issue, first (ADR-0093); a run that made none offers Try again alone.
    Check(
        id="wait-offers-tour",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED,
        script=f"""
            const primaries = $$("#o-wait .btn.primary").filter(visible).map((el) => el.id);
            expect(same(primaries, ["o-wait-tour"]), `primaries: ${{primaries}}`);
            const first = $$("#o-wait .btn").filter(visible)[0];
            expect(first.id === "o-wait-tour", `first: ${{first.id}}`);
            const tour = $("#o-wait-tour");
            expect(tour.getAttribute("href") === "/tour?step=welcome&from=wait", tour.href);
            expect(tour.textContent.trim() === {json.dumps(_EN("onboarding.wait_tour"))},
              tour.textContent);
        """,
        sabotage="""$("#o-wait-tour").hidden = true;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="wait-offers-tour-later",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/later",
        act=f"""
            await loaded();
            await onWait({LATER});
        """,
        script="""
            const primaries = $$("#o-wait .btn.primary").filter(visible).map((el) => el.id);
            expect(same(primaries, ["o-wait-tour"]), `primaries: ${primaries}`);
            const now = $("#o-wait-go");
            expect(visible(now) && now.classList.contains("secondary"),
              `Make it now: ${now.className}`);
        """,
        sabotage="""$("#o-wait-go").className = "btn primary";""",
    ),
    Check(
        id="wait-offers-no-tour-after-a-failure",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            await runDoes({{end: "no_articles"}});
            await onWait({FAILED});
        """,
        script="""
            const primaries = $$("#o-wait .btn.primary").filter(visible).map((el) => el.id);
            expect(same(primaries, ["o-wait-go"]), `primaries: ${primaries}`);
            expect(!visible($("#o-wait-tour")), "the tour is offered");
        """,
        sabotage="""$("#o-wait-tour").hidden = false;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-is-what-a-reload-and-a-new-tab-open",
        fixture="hosted-first-issue",
        path=(
            f"{PAGE}#first-issue",
            f"{PAGE}#first-issue",
            PAGE,
            f"{PAGE}#votes",
            f"{PAGE}#sources/agent",
        ),
        act=f"""
            if (!sessionStorage.getItem("probe-live")) await runDoes({{live: true}});
            else await onWait({MAKING});
            ctx.note = $("#o-wait-note").textContent;
            ctx.first = !sessionStorage.getItem("probe-live");
            // All a new tab has of the one before it.
            sessionStorage.clear();
            sessionStorage.setItem("probe-live", "1");
        """,
        script=f"""
            if (!ctx.first) {{
              expect(location.hash === "#first-issue", location.hash);
              expect(!visible($("#o-start")) && !visible($("#o-opening")) && !loud().length,
                `still shows: ${{loud()}}`);
              // A tab that made no start reads `running` off the server alone: a start of its own
              // would have said the sources were being read first.
              expect(ctx.note === {CLOSE}, ctx.note);
              expect(!dialogOpen(), "the import dialog is over it");
            }}
        """,
        sabotage_preload=first_issue_answer("data.queue = null;"),
    ),
    Check(
        id="waiting-page-opens-the-issue-by-itself",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED + """await runDoes({end: "ok"});""",
        gestures=({"wait": 7000},),
        script=f"""
            expect(location.pathname === {json.dumps(HOSTED_ISSUE)}, location.href);
            expect(document.body.textContent === "The first issue", "not the issue");
        """,
        sabotage_preload=first_issue_answer("data.made = false;"),
    ),
    # Arriving with the first issue made, the page opens it by itself (b), unless the tour brought
    # the reader back: then it stays with Read it as its primary (a; ADR-0096), as it does when the
    # run ends while it waits (e). The tour's mark leaves the address on arrival (d).
    Check(
        id="waiting-page-opens-a-made-issue-on-arrival",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=first_issue_answer(_MADE),
        gestures=({"wait": 3000},),
        script=f"""
            expect(location.pathname === {json.dumps(HOSTED_ISSUE)}, location.href);
            expect(document.body.textContent === "The first issue", "not the issue");
        """,
        # The address says the reader came back from the tour.
        sabotage_preload=_MARKED,
    ),
    Check(
        id="waiting-page-back-from-the-tour-offers-a-made-issue",
        fixture="hosted-first-issue",
        path=_FROM_TOUR,
        preload=first_issue_answer(_MADE),
        # Long enough for the page to have read the route and settled, and for a poll after.
        gestures=({"wait": 7000},),
        script=_OFFERS_READ,
        sabotage_preload=_UNMARKED,
    ),
    Check(
        id="waiting-page-back-from-the-tour-drops-the-mark",
        fixture="hosted-first-issue",
        path=_FROM_TOUR,
        preload=first_issue_answer(_MADE),
        act=f"await onWait({DONE});",
        script="""
            expect(location.search === "" && location.hash === "#first-issue", location.href);
        """,
        # The page cannot change its address.
        sabotage_preload="history.replaceState = () => {};",
    ),
    Check(
        id="waiting-page-back-from-the-tour-offers-the-issue-its-run-made",
        fixture="hosted-first-issue",
        path=_FROM_TOUR,
        setup=_running,
        act=f"""
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run under way");
            await runDoes({{end: "ok"}});
        """,
        # The page's next read finds the issue made, and one more read after it.
        gestures=({"wait": 11000},),
        script=_OFFERS_READ,
        sabotage_preload=_UNMARKED,
    ),
    # While a run is under way the note says the page may be closed; only when the route says the
    # tenant's issues are mailed does it add that an email tells of the issue (c).
    Check(
        id="waiting-note-promises-no-mail-unasked",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        setup=_running,
        act=_NOTED,
        script=f"""
            expect(ctx.note === {CLOSE}, ctx.note);
            expect(!/\\d/.test(ctx.note), ctx.note);
        """,
        sabotage_preload=first_issue_answer("data.mail = true;"),
    ),
    Check(
        id="waiting-note-tells-of-the-mail",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        setup=lambda fixture: (_running(fixture), setattr(fixture, "mail", True)),
        act=_NOTED,
        script=f"""
            expect(ctx.note === {CLOSE_MAIL}, ctx.note);
            expect(!/\\d/.test(ctx.note), ctx.note);
        """,
        sabotage_preload=first_issue_answer("data.mail = false;"),
    ),
    Check(
        id="waiting-page-links-an-issue-on-another-site",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            await runDoes({{end: "ok", url: "https://elsewhere.example/1"}});
            await onWait({DONE});
        """,
        script="""
            const read = $("#o-wait-read");
            expect(visible(read) && read.href === "https://elsewhere.example/1", read.href);
            expect(!visible($("#o-wait-line")) && !visible($("#o-wait-note")), "it still waits");
        """,
        sabotage="""$("#o-wait-read").href = "/";""",
    ),
    Check(
        id="waiting-page-says-why-a-run-failed-and-tries-again",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            const told = () => [$("#o-wait-line").textContent, visible($("#o-wait-note")),
              $$(".btn.primary").filter(visible).map((el) => el.textContent).join()];
            // The run's end is stamped to the second.
            await sleep(1100);
            await runDoes({{end: "no_articles"}});
            await onWait({FAILED});
            ctx.none = told();
            ctx.loud = loud();
            press("o-wait-go");
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
            await sleep(1100);
            await runDoes({{end: "lost"}});
            await onWait({FAILED});
            ctx.lost = told();
        """,
        script=f"""
            const again = {json.dumps(_EN("onboarding.try_again"))};
            expect(same(ctx.none, [{json.dumps(_EN("onboarding.run_no_articles"))}, false, again]),
              `${{ctx.none}}`);
            expect(same(ctx.lost, [{json.dumps(_EN("onboarding.run_error"))}, false, again]),
              `${{ctx.lost}}`);
            expect(!ctx.loud.length, `still shows: ${{ctx.loud}}`);
        """,
        # Every run ends with no row of its own.
        sabotage_preload=first_issue_answer("data.run = null;"),
        receipt=_runs(ISSUE_RUN, ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-says-why-a-run-was-refused",
        fixture="hosted-refused",
        path=f"{PAGE}#first-issue",
        act=_TO_START + f"""press("o-start"); await onWait({FAILED});""",
        script=f"""
            const line = $("#o-wait-line").textContent;
            expect(line === {json.dumps(RUN_REFUSAL)}, line);
            expect(visible($("#o-wait-go")), "no Try again");
        """,
        sabotage="""$("#o-wait-line").textContent = "";""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-waits-for-a-run-whose-start-was-cut-off",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=start_cut_off(True),
        act=_STARTED,
        script=f"""expect(waitSays() === {MAKING}, waitSays());""",
        sabotage_preload=start_cut_off(False),
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-says-the-session-expired-and-waits-on",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            const note = () => $("#o-wait-note").textContent;
            await tell("/probe/session", false);
            await waitFor(() => note() !== {CLOSE}, "the notice", 8000);
            ctx.said = [note(), waitSays()];
            await tell("/probe/session", true);
            await waitFor(() => note() === {CLOSE}, "the notice going", 8000);
        """,
        script=f"""
            const expired = {json.dumps(_EN("onboarding.session_expired"))};
            expect(same(ctx.said, [expired, {MAKING}]), `${{ctx.said}}`);
        """,
        sabotage_preload="""{
const realFetch = window.fetch;
window.fetch = (input, init) => realFetch(input, {...init, redirect: "follow"});
}""",
    ),
    *(
        Check(
            id=f"skipping-the-first-issue-names-the-next-hour-{part}",
            fixture="hosted-first-issue",
            path=f"{PAGE}#first-issue",
            preload=at_clock(datetime(2026, 10, 20, hour, 30, tzinfo=TAIPEI)),
            act=_TO_START + f"""press("o-skip"); await onWait({LATER});""",
            script=f"""
                const line = $("#o-wait-line").textContent;
                expect(line === {json.dumps(_EN("onboarding.wait_next", time=time))}, line);
                expect(location.pathname === "/onboarding"
                  && location.hash === "#first-issue/later", location.href);
                expect(!loud().length, `still shows: ${{loud()}}`);
                expect(!visible($("#o-wait-note")), "it says a run is out");
            """,
            sabotage="""$("#o-wait-line").textContent = "";""",
            receipt=_calls(VOTE_SIMILARITY_ON),
        )
        for part, hour, time in (("evening", 10, "20:00"), ("morning", 21, "08:00"))
    ),
    Check(
        id="skipped-first-issue-can-be-made-after-a-reload",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/later",
        reload=True,
        act=f"""
            await onWait({LATER});
            await openImport("o-wait-agent");
            ctx.over = location.hash;
            press("o-agent-close");
            await sleep(100);
            ctx.back = [location.hash, waitSays()];
            press("o-wait-go");
            await onWait({MAKING});
        """,
        script=f"""
            expect(ctx.over === "#first-issue/later/agent"
              && same(ctx.back, ["#first-issue/later", {LATER}]), `${{ctx.over}} ${{ctx.back}}`);
            expect(location.hash === "#first-issue", location.hash);
        """,
        sabotage="""location.hash = "basics";""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
]
_CHECKS += [
    Check(
        id="hosted-three-steps",
        fixture="hosted",
        path=FIRST,
        act="""
            await loaded();
            ctx.first = progress();
            location.hash = "sources";
            await onStep("sources");
            ctx.second = progress();
        """,
        script="""
            const names = $$("#o-steps li").map((li) => li.dataset.step);
            expect(same(names, ["basics", "sources", "first-issue"]), `listed: ${names}`);
            expect(ctx.first === "Step 1 of 3" && ctx.second === "Step 2 of 3",
              `${ctx.first} ${ctx.second}`);
            expect(!$$(".step").some((panel) => panel.dataset.step === "votes" && visible(panel)),
              "the votes panel shows");
        """,
        sabotage="""$('#o-steps li[data-step="first-issue"]').insertAdjacentHTML("beforebegin",
            '<li class="label" data-step="votes">Votes</li>');""",
    ),
    Check(
        id="agent-way-first",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="await loaded(); await feedsDrawn(); await importWayShown();",
        script=f"""
            const ways = $$("#o-ways .way").filter(visible);
            expect(same(ways.map((el) => el.id), ["o-way-agent", "o-way-self", "o-way-import"]),
              `ways: ${{ways.map((el) => el.id)}}`);
            const drawn = ways.map((el) => el.getBoundingClientRect());
            expect(drawn.slice(1).every((box, i) => drawn[i].top < box.top
              || (drawn[i].top === box.top && drawn[i].left < box.left)),
              "the ways are not drawn in order, the AI tool first");
            const name = ways[0].querySelector(".name").textContent;
            expect(name === {json.dumps(_EN("onboarding.way_agent"))}, name);
        """,
        sabotage="""$("#o-ways").append($("#o-way-agent"));""",
    ),
    Check(
        id="first-issue-with-no-source-offers-one-way-back-to-sources",
        fixture="hosted",
        path=f"{PAGE}#first-issue",
        act="""await loaded(); await waitFor(() => visible($("#o-more")), "the block");""",
        script=f"""
            const shown = $$('.step[data-step="first-issue"] button, .step-nav .btn')
              .filter(visible);
            const ids = shown.map((el) => el.id);
            expect(same(ids, ["o-more-back"]), `buttons: ${{ids}}`);
            const back = shown[0];
            expect(back.textContent === {json.dumps(_EN("onboarding.back_to_sources"))}
              && back.classList.contains("primary"), back.outerHTML);
            const line = $("#o-more p").textContent;
            expect(line === {json.dumps(_EN("onboarding.first_issue_no_sources"))}, line);
            expect(!$$(".way").some(visible), "a way to add sources shows");
        """,
        sabotage="""const again = document.createElement("button");
            again.className = "btn secondary";
            again.id = "o-more-agent";
            $("#o-more-back").after(again);""",
    ),
    Check(
        id="old-votes-hash-to-first-issue",
        fixture="hosted",
        path=f"{PAGE}#votes",
        act="""await loaded(); await onStep("first-issue");""",
        script="""
            expect(location.hash === "#first-issue", location.hash);
            expect(same(marked(), ["first-issue"]), `marked: ${marked()}`);
            expect(progress() === "Step 3 of 3", `progress: ${progress()}`);
        """,
        sabotage="""location.hash = "basics"; await onStep("basics");""",
    ),
    Check(
        id="a-local-sources-step-has-no-ways-and-no-import",
        fixture="empty",
        path=f"{PAGE}#sources",
        act="await loaded(); await feedsDrawn();",
        script="""
            expect(!$("#o-ways") && !$("#o-agent") && !$("#o-more") && !$("#o-wait")
              && !$("#o-lanes"),
              "the hosted edition's parts are in the page");
            expect(topicsScreen() && visible($("#o-next")), "the topics are not the first screen");
            const asked = performance.getEntriesByType("resource").map((e) => e.name);
            expect(!asked.some((url) => /api\\/(account|sources)/.test(url)), `asked: ${asked}`);
            location.hash = "sources/confirm";
            await onStep("basics");
            location.hash = "sources/topics";
            await onStep("basics");
        """,
        sabotage="""const planted = document.createElement("p");
            planted.id = "o-agent";
            document.body.append(planted);""",
    ),
    Check(
        id="hosted-pick-myself-walks-to-the-feeds-and-back",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await loaded(); await feedsDrawn();
            press("o-way-self");
            await waitFor(topicsScreen, "the topics");
            ctx.hashes = [location.hash];
            ctx.focus = document.activeElement.tagName;
            press("o-next");
            await waitFor(feedsScreen, "the feeds");
            ctx.hashes.push(location.hash);
            press("o-back");
            await waitFor(topicsScreen, "the topics");
            ctx.hashes.push(location.hash);
            press("o-back");
            await waitFor(waysShown, "the ways");
            ctx.hashes.push(location.hash);
        """,
        script="""
            const wanted = ["#sources/topics", "#sources/feeds", "#sources/topics", "#sources"];
            expect(same(ctx.hashes, wanted), `hashes: ${ctx.hashes}`);
            expect(ctx.focus === "H2", `focus: ${ctx.focus}`);
            expect(!topicsScreen(), "the topics still show");
        """,
        sabotage="""$("#o-topics-screen").hidden = false;""",
    ),
    Check(
        id="hosted-shows-a-held-feed-as-added-and-does-not-post-it",
        fixture="hosted-has-pick",
        path=f"{PAGE}#sources/topics",
        act=f"""
            await loaded(); await feedsDrawn();
            {_feeds_of(*dict.fromkeys(e["topics"][0] for e in PICKS))}
            ctx.held = rowNamed({A_PICK}).textContent;
            ctx.disabled = $("input", rowNamed({A_PICK})).disabled;
            ctx.none = $("#o-picked").textContent;
            pick({B_PICK});
            ctx.one = $("#o-picked").textContent;
            press("o-next");
            await toConfirm();
        """,
        script="""
            expect(ctx.none.startsWith("0 ") && ctx.one.startsWith("1 "), `${ctx.none} ${ctx.one}`);
            expect(ctx.disabled && ctx.held.includes("Added"), `held row: ${ctx.held}`);
        """,
        sabotage_preload=sources_answer("""Promise.resolve(new Response('{"sources": []}'))"""),
        receipt=lambda fixture: (
            None if fixture.posted == [as_posted(PICKS[1])] else f"posted: {fixture.posted}"
        ),
    ),
    Check(
        id="import-with-no-token-makes-one-for-a-tool-that-takes-it",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            ctx.before = [agentView(), keyOnScreen(), agentTitle(),
              $$("#o-agent-tools button").map((el) => el.textContent).join()];
            await makeToken();
        """,
        script=f"""
            expect(same(ctx.before, {
            json.dumps(
                [
                    "choose",
                    "",
                    _EN("onboarding.agent_title"),
                    "Claude on the web,Claude Code,ChatGPT,Codex,Gemini on the web,Gemini CLI,"
                    "Antigravity,Grok on the web,Grok Bot,Grok Build,Another AI tool",
                ]
            )
        }), `${{ctx.before}}`);
            expect(agentView() === "connect" && agentTitle() === "Connect Claude Code",
              agentTitle());
            expect($("#o-agent-command").textContent.includes({json.dumps(MCP_TOKEN)})
              && visible($("#o-agent-command")), "no command with the token");
            expect(visible($("#o-agent-next")) && !$("#o-agent-next").disabled, "Next is shut");
            expect(!visible($("#o-agent-remove-first")),
              "a first token says to remove an older one");
            press("o-agent-back");
            tool(0);
            expect(agentTitle() === "Connect Claude" && !visible($("#o-agent-command"))
              && visible($("#o-agent-site")), "Claude on the web asks for the key");
            press("o-agent-next");
            expect(agentView() === "ask" && agentTitle() === "Ask Claude", agentTitle());
        """,
        sabotage="""$("#o-agent-command").textContent = "claude mcp add --transport http cyris";""",
        receipt=_tokens({"replace": False}),
    ),
    Check(
        id="import-with-a-token-goes-straight-on",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await chooseHeld();
            press("o-agent-replace");
            ctx.warned = $("#o-agent-result").textContent;
            ctx.armed = $("#o-agent-replace").textContent;
        """,
        script=f"""
            expect(ctx.warned === {json.dumps(_EN("onboarding.agent_reconnect_warning"))}
              && ctx.armed === {json.dumps(_EN("onboarding.agent_reconnect_confirm"))}, ctx.warned);
            expect(visible($("#o-agent-go-on")) && !visible($("#o-agent-next"))
              && !visible($("#o-agent-command")), "wrong state");
            press("o-agent-go-on");
            await onView("ask");
            expect(visible($("#o-agent-prompt-first")) && !visible($("#o-agent-prompt-more")),
              "not the first import's prompt");
            press("o-agent-back");
            await onView("connect");
            press("o-agent-back");
            await onView("choose");
        """,
        sabotage="""$("#o-agent-go-on").disabled = true;""",
        receipt=_tokens(),
    ),
    Check(
        id="import-with-a-read-only-token-must-replace-it-by-two-presses",
        fixture="hosted-read-only",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await chooseHeld();
            ctx.shut = !visible($("#o-agent-next")) && !visible($("#o-agent-go-on"));
            ctx.state = visible($("#o-agent-held")) && $("#o-agent-held").textContent;
            press("o-agent-replace");
            ctx.armed = $("#o-agent-replace").textContent;
            await sleep(100);
            ctx.early = keyOnScreen();
            press("o-agent-replace");
            await waitFor(keyOnScreen, "the token");
        """,
        script=f"""
            expect(ctx.shut && ctx.early === "", `next shut: ${{ctx.shut}}, token: ${{ctx.early}}`);
            expect(ctx.state === {json.dumps(_EN("onboarding.agent_read_only"))}, ctx.state);
            const confirm = {json.dumps(_EN("onboarding.agent_reconnect_confirm"))};
            expect(ctx.armed === confirm, ctx.armed);
            const next = $("#o-agent-next");
            expect(visible(next) && !next.disabled, "Next is still shut");
            expect(visible($("#o-agent-remove-first")), "nothing says to remove the old one there");
        """,
        sabotage_preload=rewrite_post("/api/account/mcp", "body.replace = false;"),
        receipt=_tokens({"replace": True}),
    ),
    Check(
        id="import-token-is-gone-once-the-dialog-closes",
        fixture="hosted",
        path=f"{PAGE}#sources",
        focused=True,
        act="await openImport(); await makeToken();",
        gestures=({"key": "Escape"}, {"wait": 200}),
        script="""
            const kept = [document.documentElement.outerHTML, location.href, document.cookie,
              ...[localStorage, sessionStorage].map((store) => JSON.stringify({...store}))];
            expect(!kept.some((text) => text.includes("cyris_mcp_")), "the token is kept");
            expect(!dialogOpen() && location.hash === "#sources", location.hash);
        """,
        sabotage="""sessionStorage.setItem("kept", $("#o-agent-command").textContent);""",
    ),
    Check(
        id="import-token-answered-after-the-close-is-dropped",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload="""{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const answer = await realFetch(input, init);
  if (init && init.method === "POST" && String(input) === "/api/account/mcp") {
    await new Promise((resolve) => setTimeout(resolve, 500));
    window.__answered = true;
  }
  return answer;
};
}""",
        act="""
            await openImport();
            await tokenRead();
            tool(1);
            await sleep(50);
            press("o-agent-close");
            await waitFor(() => window.__answered, "the late token");
            await sleep(100);
        """,
        script="""
            expect(!document.documentElement.outerHTML.includes("cyris_mcp_"), "the token is kept");
        """,
        sabotage="""$("#o-agent-command").textContent = "cyris_mcp_x";""",
    ),
    Check(
        id="import-is-found-by-the-poll-with-the-token-on-screen",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await makeToken();
            await agentAdds({A_PICK}, {B_PICK});
            await onView("confirm", 9000);
        """,
        script=f"""
            expect(same(imported().sort(), [{A_PICK}, {B_PICK}].sort()), `${{imported()}}`);
            const count = $("#o-agent-count");
            expect(count.textContent === {json.dumps(_EN("onboarding.agent_imported", count=2))},
              count.textContent);
            expect(count.getAttribute("role") === "status" && visible(count), "not announced");
            expect(document.activeElement.id === "o-agent-title", "focus was lost");
        """,
        sabotage_preload=NO_TIMER,
    ),
    Check(
        id="import-is-found-on-coming-back-to-the-tab-and-not-read-behind-it",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=NO_TIMER + HIDEABLE,
        act=f"""
            await openImport();
            __hide(true);
            await agentAdds({A_PICK});
            comeBack();
            await sleep(400);
            ctx.behind = agentView();
            __hide(false);
            await onView("confirm", 2000);
        """,
        script=f"""
            expect(ctx.behind === "choose", `read behind another tab: ${{ctx.behind}}`);
            expect(same(imported(), [{A_PICK}]), `${{imported()}}`);
        """,
        sabotage_preload=DEAF_TO_RETURN,
    ),
    Check(
        id="import-baseline-survives-a-reload",
        fixture="hosted-held",
        path=(f"{PAGE}#sources/agent", f"{PAGE}#sources/agent"),
        act=f"""
            await waitFor(() => dialogOpen() && sessionStorage.getItem(BASELINE), "the dialog");
            if (!sessionStorage.getItem("probe-added")) {{
              sessionStorage.setItem("probe-added", "1");
              await agentAdds({A_PICK});
              await sleep(100);
              comeBack();
            }}
            await onView("confirm", 8000);
        """,
        script=f"""expect(same(imported(), [{A_PICK}]), `${{imported()}}`);""",
        sabotage_preload="""if (sessionStorage.getItem("probe-added"))
            sessionStorage.removeItem("cyris-onboarding-agent-baseline");""",
    ),
    Check(
        id="import-does-not-count-a-source-added-by-hand",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded(); await feedsDrawn();
            await openImport();
            press("o-agent-close");
            press("o-way-self");
            await waitFor(topicsScreen, "the topics");
            {_pick(PICKS[0])}
            press("o-next");
            await toConfirm();
            location.hash = "sources";
            await openImport();
            await sleep(300);
            ctx.before = agentView();
            await importOf({B_PICK});
        """,
        script=f"""
            expect(ctx.before === "choose", `${{ctx.before}}`);
            expect(same(imported(), [{B_PICK}]), `${{imported()}}`);
        """,
        # Stored under a name the page did not note as the reader's own.
        sabotage_preload=rewrite_post("/api/sources", 'body.name += " other";'),
    ),
    Check(
        id="import-lists-later-additions-after-find-more",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await chooseHeld();
            await importOf({A_PICK});
            press("o-agent-more");
            await onView("ask");
            comeBack();
            await sleep(300);
            ctx.stayed = agentView();
            await importOf({B_PICK});
        """,
        script=f"""
            expect(ctx.stayed === "ask", "an import already seen took the message away");
            expect(same(imported(), [{A_PICK}, {B_PICK}]), `${{imported()}}`);
        """,
        sabotage="""$("#o-agent-list").lastElementChild.remove();""",
    ),
    Check(
        id="import-removes-a-source-by-two-presses-and-waits-again-with-none-left",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await chooseHeld();
            await importOf({A_PICK}, {B_PICK});
            const button = () => $("#o-agent-list .danger");
            button().focus();
            button().click();
            ctx.armed = button().textContent;
            await sleep(200);
            ctx.one = imported().length;
            button().click();
            await waitFor(() => imported().length === 1, "the removal");
            ctx.focus = document.activeElement === button();
            button().click();
            button().click();
            await onView("ask");
            comeBack();
            await sleep(500);
        """,
        script=f"""
            expect(ctx.armed === {json.dumps(_EN("onboarding.agent_remove_confirm"))}, ctx.armed);
            expect(ctx.one === 2, "one press removed it");
            expect(ctx.focus, "focus did not go to the next source");
            expect(agentView() === "ask" && !imported().length,
              `${{agentView()}}: ${{imported()}}`);
        """,
        sabotage_preload=DELETE_UNSENT,
        receipt=_table(),
    ),
    Check(
        id="import-confirm-to-first-issue",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        # Every address the page goes by, so a confirm that went on to #votes, which the hosted
        # wizard then sends on to the first issue, is told apart from one that went there itself.
        preload="""{
window.__hashes = [];
addEventListener("hashchange", (event) => window.__hashes.push(new URL(event.newURL).hash));
for (const name of ["pushState", "replaceState"]) {
  const real = history[name].bind(history);
  history[name] = (state, title, url) => {
    if (url != null) window.__hashes.push(new URL(url, location.href).hash);
    return real(state, title, url);
  };
}
}""",
        act=f"""
            await loaded();
            await openImport();
            await importOf({A_PICK});
            press("o-agent-confirm");
            await onStep("first-issue");
        """,
        script="""
            expect(!dialogOpen() && location.hash === "#first-issue", location.hash);
            expect(progress() === "Step 3 of 3", `progress: ${progress()}`);
            expect(!sessionStorage.getItem(BASELINE), "the import is not over");
            const heading = $('.step[data-step="first-issue"] h2');
            expect(document.activeElement === heading, "focus is not on the first issue's heading");
            expect(!window.__hashes.includes("#votes"), `went by: ${window.__hashes}`);
        """,
        # The confirm going on to #votes, as one that named the step would.
        sabotage_preload="""document.addEventListener("close", (event) => {
  if (event.target.id === "o-agent") setTimeout(() => { location.hash = "votes"; });
}, true);""",
    ),
    Check(
        id="import-confirmed-from-a-first-issue-with-no-source-reads-its-plan-again",
        fixture="hosted-held",
        path=f"{PAGE}#first-issue",
        act=f"""
            await loaded();
            await waitFor(() => visible($("#o-more")), "the block");
            ctx.none = [visible($("#o-more-back")), visible($("#o-start")), visible($("#o-skip")),
              visible($("#o-finish")), visible($("#o-back")), waiting()];
            press("o-more-back");
            await waitFor(waysShown, "the ways");
            ctx.ways = location.hash;
            await openImport();
            ctx.prompt = [$("#o-agent-prompt-first").hidden, $("#o-agent-prompt-more").hidden];
            await importOf({A_PICK});
            press("o-agent-confirm");
            await waitFor(() => visible($("#o-start")), "Start");
        """,
        script="""
            expect(same(ctx.none, [true, false, false, false, false, false]), `${ctx.none}`);
            expect(ctx.ways === "#sources", ctx.ways);
            expect(same(ctx.prompt, [false, true]), "not the first import's prompt");
            expect(location.hash === "#first-issue", location.hash);
            expect(!visible($("#o-more")), "the step still asks for sources");
            expect(same(shownSteps(), ["first-issue"]), `${shownSteps()}`);
        """,
        sabotage="""$("#o-more").hidden = false;""",
    ),
    Check(
        id="first-issue-with-no-source-goes-back-to-a-pending-import",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act="""
            await leftAsking();
            location.hash = "first-issue";
            await waitFor(() => visible($("#o-more-back")), "Back to sources");
            press("o-more-back");
            await waitFor(waysShown, "the ways");
        """,
        script="""
            expect(location.hash === "#sources", location.hash);
            expect(pendingShown() && !visible($("#o-way-agent")) && visible($("#o-way-self")),
              "the ways do not show the import under way");
        """,
        sabotage="""sessionStorage.removeItem(PENDING);
            location.hash = "basics";
            await onStep("basics");""",
    ),
    Check(
        id="import-leaves-a-running-first-issue-alone",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=f"""
            await loaded();
            await waitFor(() => visible($("#o-start")), "Start");
            press("o-start");
            await onWait({MAKING});
            $("#o-wait-agent").focus();
            await openImport("o-wait-agent");
            ctx.hash = location.hash;
            press("o-agent-close");
            await sleep(100);
            ctx.closed = [waiting(), waitSays(), document.activeElement.id, location.hash];
            await openImport("o-wait-agent");
            await runDoes({{end: "ok"}});
            await sleep(6500);
            ctx.open = [dialogOpen(), location.pathname];
            press("o-agent-close");
            await sleep(100);
        """,
        script=f"""
            expect(ctx.hash === "#first-issue/agent", ctx.hash);
            expect(same(ctx.closed, [true, {MAKING}, "o-wait-agent", "#first-issue"]),
              `${{ctx.closed}}`);
            expect(same(ctx.open, [true, "/onboarding"]), `${{ctx.open}}`);
            expect(waitSays() === {DONE} && location.pathname === "/onboarding", waitSays());
            const read = $("#o-wait-read");
            expect(visible(read) && read.getAttribute("href").endsWith({json.dumps(HOSTED_ISSUE)}),
              "no way to read it");
            expect(!loud().length, `still shows: ${{loud()}}`);
        """,
        sabotage="""$("#o-wait-read").hidden = true;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="import-outlives-a-failed-read",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload="window.__fail = 0;"
        + sources_answer(
            """window.__fail === 1 ? Promise.reject(new TypeError("offline"))
            : window.__fail === 2 ? Promise.resolve(new Response("<html>", {status: 503})) : null"""
        ),
        act=f"""
            await openImport();
            await tokenRead();
            for (const how of [1, 2]) {{
              window.__fail = how;
              comeBack();
              await sleep(200);
            }}
            ctx.quiet = !visible($("#o-agent-result"));
            window.__fail = 0;
            await importOf({A_PICK});
        """,
        script=f"""
            expect(ctx.quiet, "a failed read is shown");
            expect(same(imported(), [{A_PICK}]), `${{imported()}}`);
        """,
        sabotage="""$("#o-agent-list").replaceChildren();""",
    ),
    Check(
        id="import-says-the-session-expired",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=sources_answer(
            """window.__lapsed ? Promise.resolve(new Response("{}", {status: 401})) : null"""
        ),
        act="""
            await openImport();
            await tokenRead();
            window.__lapsed = true;
            comeBack();
            await waitFor(() => visible($("#o-agent-result")), "the notice");
            ctx.said = $("#o-agent-result").textContent;
            window.__lapsed = false;
            comeBack();
            await waitFor(() => !visible($("#o-agent-result")), "the notice going");
        """,
        script=f"""
            expect(ctx.said === {json.dumps(_EN("onboarding.session_expired"))}, ctx.said);
            expect(dialogOpen(), "the dialog closed");
        """,
        sabotage="""ctx.said = "";""",
    ),
    Check(
        id="import-opens-and-closes-by-keyboard-with-focus-handed-both-ways",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        focused=True,
        act="""
            await waitFor(waysShown, "the ways");
            $("#o-way-agent").focus();
            new MutationObserver(() => {
              if (dialogOpen()) setTimeout(() => { ctx.at = document.activeElement.id; });
            }).observe($("#o-agent"), {attributeFilter: ["open"]});
        """,
        gestures=({"key": "Enter"}, {"wait": 400}, {"key": "Escape"}, {"wait": 200}),
        script="""
            expect(ctx.at === "o-agent-close", `focus on opening: ${ctx.at}`);
            expect(!dialogOpen() && location.hash === "#sources", location.hash);
            expect(document.activeElement.id === "o-way-agent", "focus did not come back");
        """,
        sabotage="""$("#o-way-agent").blur();""",
    ),
    Check(
        id="fits-import-375",
        fixture="hosted",
        path=f"{PAGE}#sources",
        width=375,
        act=f"""
            await waitFor(waysShown, "the ways");
            ctx.problems = [];
            const look = (what) => {{
              const box = $("#o-agent");
              const r = box.getBoundingClientRect();
              if (box.scrollWidth > box.clientWidth)
                ctx.problems.push(`${{what}}: ${{box.scrollWidth}}`);
              if (r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight)
                ctx.problems.push(`${{what}}: outside the window`);
              $$("#o-agent .btn").filter((el) => visible(el) && !el.closest("details"))
                .map(tapProblem).filter(Boolean)
                .forEach((problem) => ctx.problems.push(`${{what}}: ${{problem}}`));
              const said = sentences(box);
              if (said.length > 2) ctx.problems.push(`${{what}} says ${{said.length}}: ${{said}}`);
              const heads = $$("h1, h2, h3", box).filter(visible).length;
              if (heads !== 1) ctx.problems.push(`${{what}}: ${{heads}} headings`);
              if ($$("details[open]", box).some(visible)) ctx.problems.push(`${{what}}: open`);
              if ($$("details", box).filter(visible).length > 1)
                ctx.problems.push(`${{what}}: more than one fold`);
              if ($$(".btn.primary", box).filter(visible).length > 1)
                ctx.problems.push(`${{what}}: more than one primary`);
            }};
            const page = overflow("the ways");
            if (page) ctx.problems.push(page);
            await openImport();
            ctx.look = look;
            look("choose");
            await makeToken();
            look("command");
            press("o-agent-back");
            tool(0);
            look("claude");
            press("o-agent-next");
            look("ask");
            await importOf({A_PICK}, {B_PICK});
        """,
        script="""
            ctx.look("confirm");
            expect(!ctx.problems.length, ctx.problems.join("; "));
        """,
        sabotage="""const more = document.createElement("p");
            more.textContent = "One thing. And another. And a third.";
            $("#o-agent-list").before(more);""",
    ),
    Check(
        id="fits-waiting-page-375",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        width=375,
        act=f"""
            await loaded();
            await waitFor(() => visible($("#o-start")), "Start");
            ctx.problems = [];
            ctx.look = (what) => {{
              const page = overflow(what);
              if (page) ctx.problems.push(page);
              $$("#o-wait .btn").filter(visible).map(tapProblem).filter(Boolean)
                .forEach((problem) => ctx.problems.push(`${{what}}: ${{problem}}`));
              // The address block is the page's one secondary block, not one of its two lines.
              const block = $("#o-wait-inbox");
              if (!visible(block)) ctx.problems.push(`${{what}}: no address block`);
              const all = sentences($("#o-wait"));
              const said = all.length - (visible(block) ? sentences(block).length : 0);
              if (said > 2) ctx.problems.push(`${{what}} says ${{said}}: ${{all}}`);
              const heads = $$("h1, h2, h3").filter(visible).length;
              if (heads !== 1) ctx.problems.push(`${{what}}: ${{heads}} headings`);
              if ($$(".btn.primary").filter(visible).length > 1)
                ctx.problems.push(`${{what}}: more than one primary`);
            }};
            press("o-skip");
            await onWait({LATER});
            await waitFor(() => visible($("#o-wait-inbox")), "the address block");
            ctx.look("later");
            press("o-wait-go");
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
            ctx.look("making");
            await runDoes({{end: "no_articles"}});
            await onWait({FAILED});
        """,
        script="""
            ctx.look("failed");
            expect(!ctx.problems.length, ctx.problems.join("; "));
        """,
        sabotage="""$("#o-wait-line").textContent = "One thing. And another. And a third.";""",
    ),
]
# The page's calls, by method and path, in `window.__calls`.
CALLS = """{
window.__calls = [];
const realFetch = window.fetch;
window.fetch = (input, init) => {
  window.__calls.push(`${(init && init.method) || "GET"} ${input}`);
  return realFetch(input, init);
};
}"""
# A removal's answer waits half a second.
DELETE_SLOW = """{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  if (init && init.method === "DELETE") await new Promise((resolve) => setTimeout(resolve, 500));
  return realFetch(input, init);
};
}"""
# A sabotage: no button can be disabled.
NEVER_DISABLED = """Object.defineProperty(HTMLButtonElement.prototype, "disabled",
  {get: () => false, set: () => {}});"""
CLIPBOARD = """{
window.__copied = [];
Object.defineProperty(navigator, "clipboard", {value: {writeText: async (text) => {
  if (window.__deny) throw new Error("denied");
  window.__copied.push(text);
}}});
}"""
# The visits of one tab, counted: the third is a reload.
THIRD_IS_RELOAD = """try {
  const visit = Number(sessionStorage.getItem("probe-visit")) + 1;
  sessionStorage.setItem("probe-visit", visit);
  window.__visit = visit;
  const real = performance.getEntriesByType.bind(performance);
  performance.getEntriesByType = (type) => type === "navigation"
    ? [{type: visit === 3 ? "reload" : "navigate"}] : real(type);
} catch {}"""
TOOL_LABELS = [
    _EN(f"onboarding.agent_tool_{key}")
    for key in (
        "claude_web",
        "claude_code",
        "chatgpt",
        "codex",
        "gemini_web",
        "gemini_cli",
        "antigravity",
        "grok_web",
        "grok_bot",
        "grok_build",
        "other",
    )
]
OPEN_CHATGPT = json.dumps(_EN("onboarding.agent_oauth_open", tool="ChatGPT"))
CHATGPT_STEPS = [
    _EN(f"onboarding.agent_tool_chatgpt_{key}") for key in ("add", "url", "auth", "allow", "use")
]


def _oauth_tool(slug: str, index: int, key: str, name: str, site: str | None) -> tuple:
    """The other tools that sign in by OAuth: the check's slug, the button's index, then what the
    screen says, in the catalog's words (the steps, the title, the link's text),
    and the site its link opens, None for no link."""
    called = _EN(f"onboarding.agent_tool_{name}")
    return (
        slug,
        index,
        [_EN(f"onboarding.agent_tool_{key}_{part}") for part in ("add", "url", "allow")],
        _EN("onboarding.agent_connect", tool=called),
        _EN("onboarding.agent_oauth_open", tool=called),
        site,
    )


OAUTH_TOOLS = [
    _oauth_tool("gemini-web", 4, "gemini_web", "gemini", "https://gemini.google.com/"),
    _oauth_tool("grok-web", 7, "grok_web", "grok", "https://grok.com/connectors"),
    _oauth_tool("grok-bot", 8, "grok_bot", "grok_bot", None),
]
# The tools that sign in by OAuth after one line in a terminal: the check's slug, the button's
# index, the tool's name, the words of its steps, and its line around the MCP URL.
LINE_TOOLS = [
    (
        slug,
        index,
        _EN(f"onboarding.agent_tool_{key}"),
        [_EN(f"onboarding.agent_tool_{key}_{step}") for step in steps],
        around,
    )
    for slug, index, key, steps, around in (
        ("codex", 3, "codex", ("run", "allow"), ("codex mcp add cyris --url ", "")),
        ("antigravity", 6, "antigravity", ("run", "open", "allow"), ("agy mcp add cyris ", "")),
        (
            "grok-build",
            9,
            "grok_build",
            ("run", "allow"),
            ("grok mcp add cyris ", " && grok mcp login cyris"),
        ),
    )
]
OTHER_TITLE = _EN("onboarding.agent_connect", tool=_EN("onboarding.agent_tool_other_name"))
OTHER_ASK = _EN("onboarding.agent_ask", tool=_EN("onboarding.agent_tool_other_name"))
SETUP_MESSAGE = _EN("mcp_token.setup_message", endpoint=MCP_ENDPOINT, token=MCP_TOKEN)
CONNECTOR_HELP = _EN("onboarding.agent_connector_help")
SETUP_LEAD = _EN("onboarding.agent_setup_lead")
OTHER_INTRO = _EN("onboarding.agent_other_intro")
A_LETTER = json.dumps({"name": "A letter", "type": "newsletter", "email_match": "a@example.com"})

# The inbox answers with no address, as a mailbox not yet set up does.
INBOX_NO_ADDRESS = """{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  if (String(input) !== "/api/inbox") return realFetch(input, init);
  window.__inboxAsked = true;
  return new Response(JSON.stringify({address: null, messages: []}), {status: 200});
};
}"""
_BLOCK = """$("#o-wait-inbox")"""
# The waiting page's address block, and whether it was asked for.
_INBOX_ASKED = (
    """performance.getEntriesByType("resource").some((e) => e.name.endsWith("/api/inbox"))"""
)

_CHECKS += [
    Check(
        id="waiting-page-shows-the-newsletter-address-and-copies-it",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=CLIPBOARD,
        act=_STARTED
        + f"""
            await waitFor(() => visible({_BLOCK}), "the address block");
            ctx.api = (await (await fetch("/api/inbox")).json()).address;
            press("o-wait-copy");
            await waitFor(() => visible($("#o-wait-copy-result")), "the copy status");
            ctx.copied = [...window.__copied];
            const result = $("#o-wait-copy-result");
            ctx.status = [result.textContent, result.getAttribute("role")];
            window.__deny = true;
            press("o-wait-copy");
            await waitFor(
              () => $("#o-wait-copy-result").textContent === {json.dumps(_EN("inbox.copy_failed"))},
              "the copy failure");
            // The block stays through a failed run.
            await sleep(1100);
            await runDoes({{end: "no_articles"}});
            await onWait({FAILED});
            ctx.failed = visible({_BLOCK});
        """,
        script=f"""
            const shown = $("#o-wait-address").textContent;
            expect(ctx.api === {json.dumps(INBOX_ADDRESS)} && shown === ctx.api,
              `${{shown}} ${{ctx.api}}`);
            expect(same(ctx.copied, [ctx.api]), `${{ctx.copied}}`);
            expect(same(ctx.status, [{json.dumps(_EN("inbox.copied"))}, "status"]),
              `${{ctx.status}}`);
            expect(ctx.failed, "the block is gone from a failed run's page");
            const words = {_BLOCK}.textContent;
            expect(words.includes({json.dumps(_EN("onboarding.wait_inbox"))}), words);
            expect(!/subscribe/i.test(words), words);
            expect(!loud().length, `still shows: ${{loud()}}`);
        """,
        sabotage="""$("#o-wait-address").textContent += "x";""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-has-no-address-block-once-the-issue-is-ready",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            await waitFor(() => visible({_BLOCK}), "the address block");
            await runDoes({{end: "ok", url: "https://elsewhere.example/1"}});
            await onWait({DONE});
            await sleep(200);
        """,
        script=f"""expect(!visible({_BLOCK}), "the address block stays on the done page");""",
        sabotage=f"""{_BLOCK}.hidden = false;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-has-no-address-block-when-the-inbox-fails",
        fixture="hosted-first-issue-no-inbox",
        path=f"{PAGE}#first-issue",
        act=_STARTED
        + f"""
            await waitFor(() => {_INBOX_ASKED}, "the inbox read");
            await sleep(300);
        """,
        script=f"""
            expect(!visible({_BLOCK}), "the address block is drawn");
            const said = $$("#o-wait .notice").filter(visible).map((el) => el.textContent);
            expect(!said.length, `${{said}}`);
        """,
        sabotage=f"""{_BLOCK}.hidden = false;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
    Check(
        id="waiting-page-has-no-address-block-when-the-inbox-has-no-address",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=INBOX_NO_ADDRESS,
        act=_STARTED
        + """
            await waitFor(() => window.__inboxAsked, "the inbox read");
            await sleep(300);
        """,
        script=f"""expect(!visible({_BLOCK}), "the address block is drawn");""",
        sabotage=f"""{_BLOCK}.hidden = false;""",
        receipt=_runs(ISSUE_RUN, settings=ON),
    ),
]

# The visits of one tab, counted: the second is a reload.
SECOND_IS_RELOAD = THIRD_IS_RELOAD.replace("visit === 3", "visit === 2")
# Sources' line and primary once the tool's one source was shown and its list closed.
READY_ONE = json.dumps(_EN("onboarding.agent_pending_ready", tool="Claude Code", count=1))
REVIEW = json.dumps(_EN("onboarding.agent_pending_review"))
ASK_STEPS = [
    _EN("onboarding.agent_ask_open", tool="Claude"),
    _EN("onboarding.agent_ask_send", tool="Claude"),
    _EN("onboarding.agent_ask_keep"),
]

_CHECKS += [
    Check(
        id="import-ask-opens-the-tool-beside-the-copy-and-says-it-waits",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD,
        act="""
            await openImport();
            await makeToken();
            press("o-agent-next");
            await onView("ask");
            ctx.code = [visible($("#o-agent-ask-site")),
              $("#o-agent-ask-copy").classList.contains("primary"),
              $("#o-agent-ask-open").textContent, $("#o-agent-ask-paste").textContent];
            press("o-agent-back");
            press("o-agent-back");
            await onView("choose");
            tool(0);
            press("o-agent-next");
            await onView("ask");
        """,
        script=f"""
            const code = {json.dumps(_EN("onboarding.agent_ask_open", tool="Claude Code"))};
            const paste = {json.dumps(_EN("onboarding.agent_ask_paste"))};
            expect(same(ctx.code, [false, true, code, paste]), `Claude Code: ${{ctx.code}}`);
            const steps = $$('#o-agent [data-view="ask"] .agent-steps > li')
              .map((li) => $("p", li).textContent);
            expect(same(steps, {json.dumps(ASK_STEPS)}), `${{steps}}`);
            const link = $("#o-agent-ask-site");
            const copyButton = $("#o-agent-ask-copy");
            const chat = new URL(link.href);
            expect(visible(link) && chat.origin + chat.pathname === "https://claude.ai/new"
              && chat.searchParams.get("q") === $("#o-agent-prompt-first").textContent
              && link.target === "_blank"
              && link.textContent === {json.dumps(_EN("onboarding.agent_ask_site", tool="Claude"))},
              `${{visible(link)}} ${{link.href}} ${{link.textContent}}`);
            expect(link.classList.contains("primary") && visible(copyButton)
              && copyButton.classList.contains("secondary")
              && link.parentElement === copyButton.parentElement, "the link and Copy are apart");
            const waits = $("#o-agent-waiting");
            expect(visible(waits)
              && waits.textContent === {json.dumps(_EN("onboarding.agent_waiting", tool="Claude"))}
              && waits.parentElement.getAttribute("role") === "status"
              && visible($(".agent-dot", waits.parentElement)), "nothing shows the wait");
            link.addEventListener("click", (event) => event.preventDefault(), {{once: true}});
            link.click();
            await waitFor(() => window.__copied.length, "the copy");
            expect(same(window.__copied, [$("#o-agent-prompt-first").textContent]),
              `${{window.__copied}}`);
        """,
        sabotage="""$("#o-agent-ask-site").hidden = true;""",
    ),
    Check(
        id="import-left-at-the-message-stays-pending-on-the-ways-and-reopens-there",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        focused=True,
        act="""
            await leftAsking();
            await sleep(100);
            ctx.closed = [location.hash, pendingShown(), $("#o-pending-line").textContent,
              visible($("#o-way-agent")), visible($("#o-way-self")), document.activeElement.id];
            press("o-pending-open");
            await waitFor(dialogOpen, "the dialog");
        """,
        script=f"""
            expect(same(ctx.closed, ["#sources", true,
              {json.dumps(_EN("onboarding.agent_pending", tool="Claude Code"))},
              false, true, "o-pending-open"]), `${{ctx.closed}}`);
            expect($("#o-pending-open").classList.contains("primary"),
              "Back to the import is not primary");
            expect(agentView() === "ask"
              && agentTitle() === {json.dumps(_EN("onboarding.agent_ask", tool="Claude Code"))},
              `${{agentView()}}: ${{agentTitle()}}`);
            expect(location.hash === "#sources/agent", location.hash);
        """,
        sabotage="""press("o-agent-back");""",
    ),
    Check(
        id="import-pending-survives-a-reload",
        fixture="hosted-held",
        path=(f"{PAGE}#sources", f"{PAGE}#sources"),
        preload=SECOND_IS_RELOAD,
        act="""
            if (window.__visit === 1) {
              await leftAsking();
            } else {
              await waitFor(pendingShown, "the pending import");
              press("o-pending-open");
              await onView("ask");
            }
        """,
        script="""
            if (window.__visit === 1) expect(pendingShown(), "no pending import");
            else expect(agentView() === "ask"
              && $("#o-agent-ask-open").textContent.includes("Claude Code"), `${agentView()}`);
        """,
        sabotage_preload="""try {
  if (sessionStorage.getItem("probe-visit") === "2") sessionStorage.removeItem(PENDING_KEY);
} catch {}""".replace("PENDING_KEY", json.dumps("cyris-onboarding-agent-pending")),
    ),
    Check(
        id="import-pending-opens-the-confirm-list-when-the-tools-sources-arrive",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await leftAsking();
            ctx.closed = [dialogOpen(), pendingShown()];
            await agentAdds({A_PICK});
            await sleep(100);
            comeBack();
            await onView("confirm", 8000);
            ctx.opened = [location.hash, imported()];
            press("o-agent-confirm");
            await onStep("first-issue");
        """,
        script=f"""
            expect(same(ctx.closed, [false, true]), `${{ctx.closed}}`);
            expect(same(ctx.opened, ["#sources/agent", [{A_PICK}]]), `${{ctx.opened}}`);
            expect(!sessionStorage.getItem(PENDING), "the import is still pending");
            location.hash = "sources";
            await waitFor(waysShown, "the ways");
            expect(!pendingShown() && visible($("#o-way-agent")), "the ways still show the import");
        """,
        sabotage_preload=NO_TIMER + DEAF_TO_RETURN,
    ),
    Check(
        id="import-pending-closed-on-its-list-asks-for-review-and-stays-closed",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await leftAsking();
            await agentAdds({A_PICK});
            await sleep(100);
            comeBack();
            await onView("confirm", 8000);
            press("o-agent-close");
            await waitFor(() => !dialogOpen(), "the dialog closing");
            ctx.closed = [location.hash, pendingShown(), $("#o-pending-line").textContent,
              $("#o-pending-open").textContent];
        """,
        script=f"""
            expect(same(ctx.closed, ["#sources", true, {READY_ONE}, {REVIEW}]), `${{ctx.closed}}`);
            // Longer than the watch's interval, with the tab come back to on top.
            comeBack();
            await sleep(6000);
            expect(!dialogOpen() && location.hash === "#sources",
              `reopened by itself: ${{dialogOpen()}} ${{location.hash}}`);
            press("o-pending-open");
            await onView("confirm", 3000);
            await waitFor(() => imported().length, "the list read");
            expect(same(imported(), [{A_PICK}]) && visible($("#o-agent-confirm")),
              `${{imported()}}`);
        """,
        # The watch opening the dialog for sources it has already shown, as it did.
        sabotage="""setInterval(() => {
              if (location.hash === "#sources") location.hash = "sources/agent";
            }, 1000);""",
    ),
    Check(
        id="import-pending-is-watched-only-on-the-ways-and-never-behind-another-tab",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CALLS + HIDEABLE,
        act=f"""
            await leftAsking();
            const reads = () => window.__calls.filter((call) => call === "GET /api/sources").length;
            press("o-way-self");
            await waitFor(topicsScreen, "the topics");
            ctx.before = reads();
            comeBack();
            await sleep(5500);
            ctx.topics = reads() - ctx.before;
            location.hash = "sources";
            await waitFor(waysShown, "the ways");
            // The read coming back to the ways starts is over before the tab goes behind.
            await sleep(300);
            __hide(true);
            ctx.before = reads();
            await agentAdds({A_PICK});
            comeBack();
            await sleep(5500);
            ctx.behind = [reads() - ctx.before, dialogOpen()];
            __hide(false);
            await onView("confirm", 2000);
        """,
        script=f"""
            expect(ctx.topics === 0, `${{ctx.topics}} reads on the topics`);
            expect(same(ctx.behind, [0, false]), `behind another tab: ${{ctx.behind}}`);
            expect(same(imported(), [{A_PICK}]), `${{imported()}}`);
        """,
        sabotage="""ctx.topics += 1;""",
    ),
    Check(
        id="import-pending-is-given-up-by-cancel-or-by-choosing-again",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        focused=True,
        act="""
            await leftAsking();
            press("o-pending-cancel");
            await sleep(100);
            ctx.cancelled = [pendingShown(), visible($("#o-way-agent")),
              Boolean(sessionStorage.getItem(PENDING)), document.activeElement.id];
            await openImport();
            ctx.reopened = agentView();
            await chooseHeld();
            press("o-agent-go-on");
            await onView("ask");
            press("o-agent-back");
            await onView("connect");
            press("o-agent-back");
            await onView("choose");
            press("o-agent-close");
            await waitFor(() => !dialogOpen(), "the dialog closing");
        """,
        script="""
            expect(same(ctx.cancelled, [false, true, false, "o-way-agent"]), `${ctx.cancelled}`);
            expect(ctx.reopened === "choose", ctx.reopened);
            expect(!pendingShown() && !sessionStorage.getItem(PENDING),
              "the import is still pending");
        """,
        sabotage="""sessionStorage.setItem(PENDING, JSON.stringify({tool: 1}));""",
    ),
]

_CHECKS += [
    Check(
        id="import-find-more-leads-back-to-the-imported-and-asks-for-more",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await chooseHeld();
            await importOf({A_PICK});
            press("o-agent-more");
            await onView("ask");
            ctx.prompts = [visible($("#o-agent-prompt-first")), visible($("#o-agent-prompt-more"))];
            ctx.offered = [visible($("#o-agent-see")) && $("#o-agent-see").textContent];
            press("o-agent-back");
            await onView("connect");
            ctx.offered.push(visible($("#o-agent-see")) && $("#o-agent-see").textContent);
        """,
        script=f"""
            const words = {json.dumps(_EN("onboarding.agent_see_imported", count=1))};
            expect(same(ctx.offered, [words, words]), `${{ctx.offered}}`);
            expect(same(ctx.prompts, [false, true]), "the first import's prompt again");
            press("o-agent-see");
            await onView("confirm");
            expect(same(imported(), [{A_PICK}]) && visible($("#o-agent-confirm")), "no list");
        """,
        sabotage=dead("o-agent-see"),
    ),
    Check(
        id="import-does-not-count-a-source-added-by-hand-on-a-later-visit",
        fixture="hosted-held",
        path=(f"{PAGE}#sources", f"{PAGE}#sources/topics", f"{PAGE}#sources"),
        preload=THIRD_IS_RELOAD,
        act=f"""
            await loaded(); await feedsDrawn();
            if (window.__visit === 1) {{
              await openImport();
              press("o-agent-close");
            }} else if (window.__visit === 2) {{
              {_pick(PICKS[0])}
              press("o-next");
              await toConfirm();
            }} else {{
              await openImport();
              await sleep(500);
              ctx.view = agentView();
            }}
        """,
        script="""
            if (window.__visit === 3) expect(ctx.view === "choose", `${ctx.view}: ${imported()}`);
        """,
        # The first visit's empty baseline, kept as it was.
        sabotage_preload="""try {
          if (window.__visit === 3) sessionStorage.setItem("cyris-onboarding-agent-baseline", "[]");
        } catch {}""",
        receipt=_table(PICKS[0]),
    ),
    Check(
        id="import-first-opened-after-a-hand-pick-does-not-count-it",
        fixture="hosted-held",
        path=f"{PAGE}#sources/topics",
        act=f"""
            await loaded(); await feedsDrawn();
            {_pick(PICKS[0])}
            press("o-next");
            await toConfirm();
            location.hash = "#sources";
            await openImport();
            await sleep(500);
            ctx.view = agentView();
        """,
        script="""expect(ctx.view === "choose", `${ctx.view}: ${imported()}`);""",
        sabotage="""ctx.view = "confirm";""",
        receipt=_table(PICKS[0]),
    ),
    Check(
        id="import-does-not-start-until-the-sources-are-read",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload="window.__fail = true;"
        + sources_answer("""window.__fail ? Promise.reject(new TypeError("offline")) : null"""),
        act=f"""
            await loaded();
            press("o-way-agent");
            await waitFor(dialogOpen, "the dialog");
            await chooseHeld();
            comeBack();
            await waitFor(agentSays, "the notice");
            ctx.shut = [$("#o-agent-go-on").disabled, agentSays()];
            $("#o-agent-result").textContent = "Copied.";
            comeBack();
            await sleep(500);
            ctx.again = agentSays();
            window.__fail = false;
            comeBack();
            await waitFor(() => !$("#o-agent-go-on").disabled, "the way on");
            ctx.quiet = agentSays();
            await importOf({A_PICK});
        """,
        script=f"""
            const words = {json.dumps(_EN("onboarding.agent_sources_unread"))};
            expect(same(ctx.shut, [true, words]), `${{ctx.shut}}`);
            expect(ctx.again === words, `another notice hides why it is shut: ${{ctx.again}}`);
            expect(ctx.quiet === "", ctx.quiet);
        """,
        sabotage_preload="window.__fail = false;",
    ),
    Check(
        id="import-is-told-from-the-sources-the-page-loaded-with",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=NO_TIMER
        + sources_answer("""window.__fail ? Promise.reject(new TypeError("offline")) : null"""),
        act=f"""
            await loaded(); await feedsDrawn();
            window.__fail = true;
            press("o-way-agent");
            await waitFor(dialogOpen, "the dialog");
            await tokenRead();
            await agentAdds({A_PICK});
            window.__fail = false;
            comeBack();
            await onView("confirm", 3000);
        """,
        script=f"""expect(same(imported(), [{A_PICK}]), `${{imported()}}`);""",
        sabotage_preload="window.__fail = true;",
    ),
    Check(
        id="import-remove-is-disabled-while-its-removal-is-out",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CALLS + DELETE_SLOW,
        act=f"""
            await openImport();
            await importOf({A_PICK}, {B_PICK});
            $(".danger", rowOf({A_PICK})).focus();
            removeRow({A_PICK});
            ctx.disabled = $(".danger", rowOf({A_PICK})).disabled;
            removeRow({A_PICK});
            await waitFor(() => imported().length === 1, "the removal");
            await sleep(600);
        """,
        script=f"""
            expect(ctx.disabled, "Remove can be pressed again");
            const sent = window.__calls.filter((call) => call.startsWith("DELETE")).length;
            expect(sent === 1, `${{sent}} removals sent`);
            expect(document.activeElement === $(".danger", rowOf({B_PICK})), "focus was lost");
        """,
        sabotage_preload=NEVER_DISABLED,
        receipt=_table(PICKS[1]),
    ),
    Check(
        id="import-drops-a-read-a-removal-overtook",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=NO_TIMER
        + """{
const realFetch = window.fetch;
const gate = new Promise((resolve) => { window.__release = resolve; });
window.fetch = async (input, init) => {
  const hold = window.__hold && String(input) === "/api/sources" && !(init && init.method);
  if (hold) window.__hold = false;
  const answer = await realFetch(input, init);
  if (hold) {
    window.__held = true;
    await gate;
  }
  return answer;
};
}""",
        act=f"""
            await openImport();
            await importOf({A_PICK}, {B_PICK});
            await sleep(200);
            window.__hold = true;
            comeBack();
            await waitFor(() => window.__held, "a read out");
            removeRow({A_PICK});
            await waitFor(() => imported().length === 1, "the removal");
            await sleep(300);
            window.__release();
            await sleep(300);
        """,
        script=f"""
            expect(same(imported(), [{B_PICK}]), `${{imported()}}`);
        """,
        sabotage_preload=DELETE_UNSENT,
        receipt=_table(PICKS[1]),
    ),
    Check(
        id="import-remove-armed-and-left-disarms",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await importOf({A_PICK});
            const button = $(".danger", rowOf({A_PICK}));
            button.click();
            ctx.words = [button.textContent];
            await sleep(3300);
            ctx.words.push(button.textContent);
            button.click();
            await sleep(300);
            ctx.words.push(button.textContent);
        """,
        script=f"""
            const [arm, rest] = {
            json.dumps([_EN("onboarding.agent_remove_confirm"), _EN("onboarding.agent_remove")])
        };
            expect(same(ctx.words, [arm, rest, arm]), `${{ctx.words}}`);
        """,
        sabotage_preload="""{
const real = window.setTimeout;
window.setTimeout = (fn, ms, ...rest) => ms === 3000 ? 0 : real(fn, ms, ...rest);
}""",
        receipt=_table(PICKS[0]),
    ),
    Check(
        id="import-copies-the-command-and-the-prompt",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD,
        act="""
            await openImport();
            await makeToken();
            const copy = async () => {
              $$("#o-agent [data-copy]").find(visible).click();
              await sleep(50);
              return agentSays();
            };
            ctx.said = [await copy()];
            press("o-agent-next");
            await onView("ask");
            ctx.said.push(await copy());
            window.__deny = true;
            ctx.said.push(await copy());
        """,
        script=f"""
            const [ok, no] = {json.dumps([_EN("mcp_token.copied"), _EN("mcp_token.copy_failed")])};
            expect(same(ctx.said, [ok, ok, no]), `${{ctx.said}}`);
            const wanted = [$("#o-agent-command").textContent,
              {json.dumps(_EN("onboarding.agent_prompt_first"))}];
            expect(same(window.__copied, wanted), `${{window.__copied}}`);
        """,
        sabotage_preload="""addEventListener("click", (event) => {
          if (event.target.dataset?.copy) event.stopImmediatePropagation();
        }, true);""",
    ),
    *(
        Check(
            id=f"import-copies-the-{slug}-command-and-its-removal",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            preload=CLIPBOARD,
            act=f"""
                await openImport();
                await chooseHeld({index});
                press("o-agent-replace");
                press("o-agent-replace");
                await waitFor(() => visible($("#o-agent-command")), "the command");
                for (const id of ["o-agent-removal", "o-agent-command"]) {{
                  $(`#o-agent [data-copy="${{id}}"]`).click();
                  await sleep(50);
                }}
            """,
            script=f"""
                expect(agentTitle() === "Connect {name}", agentTitle());
                expect(same(window.__copied, {json.dumps([removal, command])}),
                  `${{window.__copied}}`);
                expect(visible($("#o-agent-remove-first")), "the removal is not offered");
                expect(!visible($("#o-agent-setup")), "the message shows for a tool with a line");
            """,
            sabotage="""window.__copied[1] = window.__copied[1].replace("http", "sse");""",
            receipt=_tokens({"replace": True}),
        )
        for index, slug, name, removal, command in (
            (
                5,
                "gemini-cli",
                "Gemini CLI",
                "gemini mcp remove cyris --scope user",
                f"gemini mcp add --transport http --scope user"
                f' --header "Authorization: Bearer {MCP_TOKEN}" cyris {MCP_ENDPOINT}',
            ),
        )
    ),
    Check(
        id="import-another-tool-copies-the-setup-message-and-offers-no-replacement",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD,
        act="""
            await openImport();
            await chooseHeld(10);
            press("o-agent-replace");
            press("o-agent-replace");
            await waitFor(() => visible($("#o-agent-setup")), "the message");
            $('#o-agent [data-copy="o-agent-setup"]').click();
            await sleep(50);
        """,
        script=f"""
            expect(agentTitle() === {json.dumps(OTHER_TITLE)}, agentTitle());
            const [message] = window.__copied;
            expect(same(window.__copied, [{json.dumps(SETUP_MESSAGE)}]),
              `${{window.__copied}}`);
            expect(message.includes("Authorization: Bearer " + {json.dumps(MCP_TOKEN)})
              && message.includes({json.dumps(MCP_ENDPOINT)})
              && message.includes("Streamable HTTP"), message);
            expect(!visible($("#o-agent-remove-first")) && !visible($("#o-agent-command")),
              "a replacement is offered");
            expect(visible($("#o-agent-next")), "Next is shut");
        """,
        sabotage="""window.__copied[0] = window.__copied[0].replace("Authorization: ", "");""",
        receipt=_tokens({"replace": True}),
    ),
    *(
        Check(
            id=f"import-another-tool-offers-its-url-to-sign-in-first-{slug}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            preload=CALLS,
            act=f"""
                await openImport();
                await tokenRead();
                tool(10);
                await waitFor(() => visible($("#o-agent-connector-url")), "the connector URL");
                {settle}
            """,
            script=f"""
                const url = $("#o-agent-connector-url");
                expect(agentView() === "connect" && agentTitle() === {json.dumps(OTHER_TITLE)},
                  agentTitle());
                expect(visible(url) && url.textContent === location.origin + "/mcp",
                  url.textContent);
                expect(!url.closest("#o-agent-issued, #o-agent-ask"), "the URL waits on the key");
                const said = url.closest("li").firstElementChild.textContent;
                expect(said === {json.dumps(CONNECTOR_HELP)}, said);
                const lead = $("#o-agent-setup-lead");
                expect(visible(lead) === {lead_shown}, "the lead shows when its step does not");
                expect(lead.textContent === {json.dumps(SETUP_LEAD)}, lead.textContent);
                const intro = $("#o-agent-intro");
                expect(visible(intro) && intro.textContent === {json.dumps(OTHER_INTRO)},
                  intro.textContent);
                {unposted}
            """,
            sabotage="""$("#o-agent-issued").prepend($("#o-agent-connector"));""",
            receipt=receipt,
        )
        for slug, fixture, settle, lead_shown, unposted, receipt in (
            (
                "with-no-key-yet",
                "hosted",
                """await waitFor(() => visible($("#o-agent-setup")), "the message");""",
                "true",
                "",
                _tokens({"replace": False}),
            ),
            *(
                (
                    slug,
                    fixture,
                    "await sleep(300);",
                    "false",
                    """const posts = window.__calls.filter(
                  (call) => call.startsWith("POST /api/account/mcp"));
                expect(!posts.length && !visible($("#o-agent-setup")), `${posts}`);""",
                    _tokens(),
                )
                for slug, fixture in (
                    ("with-a-key-held", "hosted-held"),
                    ("with-a-read-only-key", "hosted-read-only"),
                )
            ),
        )
    ),
    *(
        Check(
            id=f"import-another-tool-copies-its-server-url-and-nothing-else-{slug}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            preload=CLIPBOARD,
            act=f"""
                await openImport();
                await tokenRead();
                tool(10);
                await waitFor(() => visible($("#o-agent-connector-url")), "the connector URL");
                {settle}
                $('#o-agent [data-copy="o-agent-connector-url"]').click();
                await sleep(50);
            """,
            script="""
                const wanted = location.origin + "/mcp";
                expect(same(window.__copied, [wanted]), `${window.__copied}`);
            """,
            sabotage="""window.__copied[0] += "/";""",
            receipt=receipt,
        )
        for slug, fixture, settle, receipt in (
            (
                "with-no-key-yet",
                "hosted",
                """await waitFor(() => visible($("#o-agent-setup")), "the message");""",
                _tokens({"replace": False}),
            ),
            ("with-a-key-held", "hosted-held", "await sleep(300);", _tokens()),
        )
    ),
    Check(
        id="import-another-tool-follows-its-url-with-the-message-for-a-tool-that-cannot",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            tool(10);
            await waitFor(() => visible($("#o-agent-setup")), "the message");
        """,
        script=f"""
            const [url, lead, message] = ["#o-agent-connector", "#o-agent-setup-lead",
              "#o-agent-setup"].map((selector) => $(selector));
            const follows = (a, b) => Boolean(a.compareDocumentPosition(b)
              & Node.DOCUMENT_POSITION_FOLLOWING);
            expect(follows(url, lead) && follows(lead, message), "the steps are out of order");
            const list = message.closest("ol");
            expect(lead.closest("#o-agent-issued") && lead.nextElementSibling === list,
              "the lead is not with the step it introduces");
            expect(lead.textContent === {json.dumps(SETUP_LEAD)}, lead.textContent);
            expect(message.textContent === {json.dumps(SETUP_MESSAGE)}, message.textContent);
        """,
        sabotage="""$("#o-agent-issued").after($("#o-agent-connector"));""",
        receipt=_tokens({"replace": False}),
    ),
    *(
        Check(
            id=f"import-another-tool-says-at-most-two-sentences-outside-its-steps-{slug}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            act="""
                await openImport();
                await tokenRead();
                tool(10);
                await waitFor(() => visible($("#o-agent-connector-url")), "the connector URL");
                await sleep(300);
            """,
            script="""
                const said = sentences($("#o-agent"));
                expect(said.length <= 2, `${said.length}: ${said}`);
            """,
            sabotage="""const more = document.createElement("p");
                more.textContent = "One thing. And another.";
                $("#o-agent-intro").after(more);""",
            receipt=_tokens(),
        )
        for slug, fixture in (
            ("with-a-key-held", "hosted-held"),
            ("with-a-read-only-key", "hosted-read-only"),
        )
    ),
    Check(
        id="import-another-tool-goes-on-to-ask-with-a-read-only-key-and-replaces-nothing",
        fixture="hosted-read-only",
        path=f"{PAGE}#sources",
        preload=CALLS,
        act="""
            await openImport();
            await tokenRead();
            tool(10);
            await waitFor(() => visible($("#o-agent-next")) && !$("#o-agent-next").disabled,
              "Next");
            press("o-agent-next");
            await onView("ask");
        """,
        script=f"""
            expect(agentView() === "ask" && agentTitle() === {json.dumps(OTHER_ASK)}, agentTitle());
            const posts = window.__calls.filter(
              (call) => call.startsWith("POST /api/account/mcp"));
            expect(!posts.length, `${{posts}}`);
        """,
        sabotage="""$('#o-agent [data-view="ask"]').hidden = true;""",
        receipt=_tokens(),
    ),
    Check(
        id="import-lists-the-tools-in-order",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
        """,
        script=f"""
            const tools = $$("#o-agent-tools button").map((el) => el.textContent);
            expect(same(tools, {json.dumps(TOOL_LABELS)}), `${{tools}}`);
        """,
        sabotage="""$("#o-agent-tools").prepend($("#o-agent-tools").lastElementChild);""",
    ),
    *(
        Check(
            id=f"import-{slug}-asks-for-no-key-and-shows-no-token-or-command",
            fixture=fixture,
            path=f"{PAGE}#sources",
            act="""
                await openImport();
                await tokenRead();
                tool(2);
                await waitFor(() => visible($("#o-agent-oauth-steps")), "the steps");
                await sleep(300);
            """,
            script=f"""
                const hidden = ["o-agent-held", "o-agent-go-on", "o-agent-replace", "o-agent-retry",
                  "o-agent-command", "o-agent-setup", "o-agent-removal"];
                const shown = hidden.filter((id) => visible($(`#${{id}}`)));
                expect(!shown.length, `${{shown}}`);
                expect(agentView() === "connect" && agentTitle() === "Connect ChatGPT",
                  agentTitle());
                const said = $("#o-agent").innerText;
                expect(!/token|cyris_mcp_|Bearer/i.test(said),
                  said.match(/.{{20}}(token|Bearer).{{20}}/i)?.[0]);
                expect(same($$("#o-agent-oauth-steps > li").map((li) => li.firstChild.textContent),
                  {json.dumps(CHATGPT_STEPS)}), "the steps");
            """,
            sabotage="""$("#o-agent-ask").hidden = false;
                $("#o-agent-replace").hidden = false;""",
            receipt=_tokens(),
        )
        for slug, fixture in (("chatgpt", "hosted"), ("chatgpt-with-a-key-held", "hosted-held"))
    ),
    Check(
        id="import-chatgpt-copies-its-server-url-and-nothing-else",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD,
        act="""
            await openImport();
            await tokenRead();
            tool(2);
            await waitFor(() => visible($("#o-agent-url")), "the server URL");
            ctx.shown = $("#o-agent-url").textContent;
            $$("#o-agent [data-copy]").filter(visible).forEach((button) => button.click());
            await sleep(50);
        """,
        script="""
            const wanted = location.origin + "/mcp";
            expect(ctx.shown === wanted, ctx.shown);
            expect(same(window.__copied, [wanted]), `${window.__copied}`);
            expect($("#o-agent-url").closest("li") === $$("#o-agent-oauth-steps > li")[1],
              "the URL is not in the step that pastes it");
        """,
        sabotage="""window.__copied[0] += "/";""",
        receipt=_tokens(),
    ),
    Check(
        id="import-chatgpt-links-to-its-site-in-a-new-tab-and-copies-its-url",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD
        + """addEventListener("click", (event) => {
  if (event.target.id === "o-agent-site") event.preventDefault();
}, true);""",
        act="""
            await openImport();
            await tokenRead();
            tool(2);
            await waitFor(() => visible($("#o-agent-site")), "the link");
            press("o-agent-site");
            await sleep(100);
        """,
        script=f"""
            const link = $("#o-agent-site");
            expect(link.href === "https://chatgpt.com/" && link.target === "_blank"
              && link.rel.includes("noopener"), `${{link.href}} ${{link.target}}`);
            expect(link.textContent === {OPEN_CHATGPT}, link.textContent);
            expect(same(window.__copied, [location.origin + "/mcp"]), `${{window.__copied}}`);
        """,
        sabotage="""$("#o-agent-site").target = "_self";""",
        receipt=_tokens(),
    ),
    Check(
        id="import-chatgpt-goes-on-to-ask-without-a-key",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            tool(2);
            await waitFor(() => visible($("#o-agent-next")) && !$("#o-agent-next").disabled,
              "Next");
            press("o-agent-next");
            await onView("ask");
        """,
        script="""
            expect(agentTitle() === "Ask ChatGPT", agentTitle());
            expect(visible($("#o-agent-prompt-first")) && !visible($("#o-agent-prompt-more")),
              "no message to send");
        """,
        sabotage="""$("#o-agent-title").textContent = "Ask Claude";""",
        receipt=_tokens(),
    ),
    Check(
        id="import-chatgpt-keeps-next-shut-until-the-sources-are-read",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload="window.__fail = true;"
        + sources_answer("""window.__fail ? Promise.reject(new TypeError("offline")) : null"""),
        act="""
            await loaded();
            press("o-way-agent");
            await waitFor(dialogOpen, "the dialog");
            await tokenRead();
            tool(2);
            await waitFor(() => visible($("#o-agent-next")), "Next");
            ctx.shut = $("#o-agent-next").disabled;
            window.__fail = false;
            comeBack();
            await waitFor(() => !$("#o-agent-next").disabled, "the way on");
        """,
        script="""expect(ctx.shut === true, "Next was open before the sources were read");""",
        sabotage_preload="window.__fail = false;",
        receipt=_tokens(),
    ),
    Check(
        id="import-chatgpt-chosen-while-a-token-read-is-out-makes-no-token",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=CALLS
        + """{
const realFetch = window.fetch;
window.__held = new Promise((resolve) => { window.__release = resolve; });
window.fetch = async (input, init) => {
  if (String(input) === "/api/account/mcp" && !(init && init.method)) await window.__held;
  return realFetch(input, init);
};
}""",
        act="""
            await openImport();
            tool(1);
            await sleep(100);
            press("o-agent-back");
            tool(2);
            await sleep(100);
            window.__release();
            await sleep(500);
        """,
        script="""
            const posts = window.__calls.filter((call) => call.startsWith("POST /api/account/mcp"));
            expect(!posts.length, `${posts}`);
            expect(agentView() === "connect" && agentTitle() === "Connect ChatGPT", agentTitle());
            expect(!keyOnScreen(), "a token reached the page");
        """,
        sabotage="""await tell("/api/account/mcp", {replace: false});""",
        receipt=_tokens(),
    ),
    *(
        Check(
            id=f"import-{slug}-shows-no-key-token-or-command",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-oauth-steps")), "the steps");
                await sleep(300);
            """,
            script="""
                const hidden = ["o-agent-held", "o-agent-go-on", "o-agent-replace", "o-agent-retry",
                  "o-agent-command", "o-agent-setup", "o-agent-removal"];
                const shown = hidden.filter((id) => visible($(`#${id}`)));
                expect(!shown.length, `${shown}`);
                const said = $("#o-agent").innerText;
                expect(!/token|cyris_mcp_|Bearer/i.test(said),
                  said.match(/.{20}(token|Bearer).{20}/i)?.[0]);
            """,
            sabotage="""$("#o-agent-ask").hidden = false;
                $("#o-agent-replace").hidden = false;""",
            receipt=_tokens(),
        )
        for slug, index, *_ in OAUTH_TOOLS
    ),
    *(
        Check(
            id=f"import-{slug}-makes-no-token",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            preload=CALLS,
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-oauth-steps")), "the steps");
                await sleep(300);
            """,
            script=f"""
                const posts = window.__calls.filter(
                  (call) => call.startsWith("POST /api/account/mcp"));
                expect(!posts.length, `${{posts}}`);
                expect(agentView() === "connect" && agentTitle() === {json.dumps(title)},
                  agentTitle());
                expect(!keyOnScreen(), "a token reached the page");
            """,
            sabotage="""await tell("/api/account/mcp", {replace: false});""",
            receipt=_tokens(),
        )
        for slug, index, _, title, *_ in OAUTH_TOOLS
    ),
    *(
        Check(
            id=f"import-{slug}-says-the-steps-in-order",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-oauth-steps")), "the steps");
                await sleep(300);
            """,
            script=f"""
                expect(same($$("#o-agent-oauth-steps > li").map((li) => li.firstChild.textContent),
                  {json.dumps(steps)}), "the steps");
            """,
            sabotage="""$("#o-agent-oauth-steps").prepend(
                  $("#o-agent-oauth-steps").lastElementChild);""",
            receipt=_tokens(),
        )
        for slug, index, steps, *_ in OAUTH_TOOLS
    ),
    *(
        Check(
            id=f"import-{slug}-copies-its-server-url-and-nothing-else",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            preload=CLIPBOARD,
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-url")), "the server URL");
                ctx.shown = $("#o-agent-url").textContent;
                $$("#o-agent [data-copy]").filter(visible).forEach((button) => button.click());
                await sleep(50);
            """,
            script="""
                const wanted = location.origin + "/mcp";
                expect(ctx.shown === wanted, ctx.shown);
                expect(same(window.__copied, [wanted]), `${window.__copied}`);
                expect($("#o-agent-url").closest("li") === $$("#o-agent-oauth-steps > li")[1],
                  "the URL is not in the step that pastes it");
            """,
            sabotage="""window.__copied[0] += "/";""",
            receipt=_tokens(),
        )
        for slug, index, *_ in OAUTH_TOOLS
    ),
    *(
        Check(
            id=f"import-{slug}-links-to-its-site-in-a-new-tab-and-copies-its-url",
            fixture="hosted-held",
            path=f"{PAGE}#sources",
            preload=CLIPBOARD
            + """addEventListener("click", (event) => {
  if (event.target.id === "o-agent-site") event.preventDefault();
}, true);""",
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-site")), "the link");
                press("o-agent-site");
                await sleep(100);
            """,
            script=f"""
                const link = $("#o-agent-site");
                expect(link.href === {json.dumps(site)} && link.target === "_blank"
                  && link.rel.includes("noopener"), `${{link.href}} ${{link.target}}`);
                expect(link.textContent === {json.dumps(open_site)}, link.textContent);
                expect(same(window.__copied, [location.origin + "/mcp"]), `${{window.__copied}}`);
            """,
            sabotage="""$("#o-agent-site").target = "_self";""",
            receipt=_tokens(),
        )
        for slug, index, _, _, open_site, site in OAUTH_TOOLS
        if site
    ),
    Check(
        id="import-grok-bot-shows-no-button-to-open-a-site",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            tool(2);
            await waitFor(() => visible($("#o-agent-site")), "ChatGPT's link");
            press("o-agent-back");
            tool(8);
            await waitFor(() => visible($("#o-agent-oauth-steps")), "the steps");
            await sleep(300);
        """,
        script="""
            expect(agentTitle() === "Connect Grok Bot", agentTitle());
            expect(!visible($("#o-agent-site")), "Grok Bot shows an Open button");
        """,
        sabotage="""$("#o-agent-site").hidden = false;
            $("#o-agent-site").textContent = "Open Grok Bot";""",
        receipt=_tokens(),
    ),
    *(
        Check(
            id=f"import-{slug}-copies-its-line-and-makes-no-key-{state}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            preload=CALLS + CLIPBOARD,
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-url")), "the line");
                await sleep(300);
                ctx.shown = $("#o-agent-url").textContent;
                $$("#o-agent [data-copy]").filter(visible).forEach((button) => button.click());
                await sleep(50);
            """,
            script=f"""
                const [before, after] = {json.dumps(around)};
                const line = before + location.origin + "/mcp" + after;
                expect(agentTitle() === {json.dumps(_EN("onboarding.agent_connect", tool=name))},
                  agentTitle());
                expect(ctx.shown === line, ctx.shown);
                expect(same(window.__copied, [line]), `${{window.__copied}}`);
                const steps = $$("#o-agent-oauth-steps > li");
                expect(same(steps.map((li) => li.firstChild.textContent), {json.dumps(steps)}),
                  "the steps");
                expect($("#o-agent-url").closest("li") === steps[0],
                  "the line is not in the step that runs it");
                const copy = $("#o-agent-url-copy");
                expect(copy.classList.contains("primary") && !copy.classList.contains("sm"),
                  "its Copy is not the primary");
                expect(!visible($("#o-agent-site")), "a link to open shows");
                const hidden = ["o-agent-held", "o-agent-go-on", "o-agent-replace", "o-agent-retry",
                  "o-agent-command", "o-agent-setup", "o-agent-removal", "o-agent-remove-first"];
                const shown = hidden.filter((id) => visible($(`#${{id}}`)));
                expect(!shown.length, `${{shown}}`);
                const said = $("#o-agent").innerText;
                expect(!/token|cyris_mcp_|Bearer/i.test(said),
                  said.match(/.{{20}}(token|Bearer).{{20}}/i)?.[0]);
                const posts = window.__calls.filter(
                  (call) => call.startsWith("POST /api/account/mcp"));
                expect(!posts.length, `${{posts}}`);
                expect(visible($("#o-agent-next")) && !$("#o-agent-next").disabled, "Next is shut");
            """,
            sabotage="""window.__copied[0] = location.origin + "/mcp";""",
            receipt=_tokens(),
        )
        for slug, index, name, steps, around in LINE_TOOLS
        for state, fixture in (("with-no-key-yet", "hosted"), ("with-a-key-held", "hosted-held"))
    ),
    *(
        Check(
            id=f"import-{slug}-asks-with-no-site-to-open",
            fixture="hosted",
            path=f"{PAGE}#sources",
            act=f"""
                await openImport();
                await tokenRead();
                tool({index});
                await waitFor(() => visible($("#o-agent-next")) && !$("#o-agent-next").disabled,
                  "Next");
                press("o-agent-next");
                await onView("ask");
            """,
            script=f"""
                expect(agentTitle() === {json.dumps(_EN("onboarding.agent_ask", tool=name))},
                  agentTitle());
                expect(!visible($("#o-agent-ask-site")), "a site to open shows");
                expect($("#o-agent-ask-copy").classList.contains("primary"),
                  "the message's Copy is not the primary");
            """,
            sabotage="""$("#o-agent-ask-site").hidden = false;""",
            receipt=_tokens(),
        )
        for slug, index, name, *_ in LINE_TOOLS
    ),
    Check(
        id="import-does-not-count-a-newsletter",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await openImport();
            await tokenRead();
            await agentAdds({A_LETTER});
            await sleep(100);
            comeBack();
            await sleep(400);
            ctx.view = agentView();
            await importOf({A_PICK});
        """,
        script=f"""
            expect(ctx.view === "choose", `${{ctx.view}}`);
            expect(same(imported(), [{A_PICK}]), `${{imported()}}`);
        """,
        sabotage_preload="""{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const answer = await realFetch(input, init);
  if (String(input) !== "/api/sources") return answer;
  return new Response((await answer.text()).replaceAll('"newsletter"', '"rss"'));
};
}""",
    ),
    Check(
        id="import-makes-one-token-on-a-double-press",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            tool(1);
            tool(1);
            await waitFor(keyOnScreen, "the token");
            await sleep(300);
        """,
        script="""expect(visible($("#o-agent-issued")), "no token shown");""",
        sabotage_preload="""{
const realFetch = window.fetch;
window.fetch = (input, init) => {
  const made = String(input) === "/api/account/mcp" && init && init.method === "POST";
  const answer = realFetch(input, init);
  return made ? answer.then((first) => realFetch(input, init).then(() => first)) : answer;
};
}""",
        receipt=_tokens({"replace": False}),
    ),
    Check(
        id="import-reads-nothing-once-closed",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CALLS,
        act="""
            await loaded(); await feedsDrawn();
            const reads = () => window.__calls.filter((call) => call === "GET /api/sources").length;
            await openImport();
            await sleep(5500);
            ctx.open = reads();
            press("o-agent-close");
            await sleep(100);
            ctx.closed = reads();
            comeBack();
            await sleep(5500);
            ctx.after = reads();
        """,
        # One read as the page loaded, one on opening and at least one by the timer.
        script="""
            expect(ctx.open >= 3, `${ctx.open} reads while open`);
            expect(ctx.after === ctx.closed, `${ctx.after - ctx.closed} reads once closed`);
        """,
        sabotage="""ctx.after += 1;""",
    ),
    Check(
        id="import-says-the-session-expired-on-the-hosted-redirect",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            await tell("/probe/session", false);
            comeBack();
            await waitFor(agentSays, "the notice");
            ctx.said = agentSays();
            await tell("/probe/session", true);
            comeBack();
            await waitFor(() => !agentSays(), "the notice going");
        """,
        script=f"""
            expect(ctx.said === {json.dumps(_EN("onboarding.session_expired"))}, ctx.said);
        """,
        sabotage_preload="""{
const realFetch = window.fetch;
window.fetch = (input, init) => realFetch(input, {...init, redirect: "follow"});
}""",
    ),
    Check(
        id="import-with-a-token-made-in-another-tab-offers-to-replace-it",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await tokenRead();
            await tell("/api/account/mcp", {replace: false});
            tool(1);
            await waitFor(() => visible($("#o-agent-replace")) && agentSays(), "the refusal");
        """,
        script=f"""
            expect(agentSays() === {json.dumps(_EN("onboarding.agent_key_taken"))}, agentSays());
        """,
        sabotage="""$("#o-agent-result").textContent = "Reload this page.";""",
    ),
    Check(
        id="import-hash-for-the-other-step-opens-it-there",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            location.hash = "first-issue/agent";
            await sleep(300);
            ctx.on = [dialogOpen(), $("#o-agent-prompt-more").hidden, shownSteps()[0],
              location.hash];
            press("o-agent-close");
            await sleep(100);
        """,
        script="""
            expect(same(ctx.on, [true, false, "first-issue", "#first-issue/agent"]), `${ctx.on}`);
            expect(location.hash === "#first-issue", location.hash);
        """,
        # The page hears of no new hash.
        sabotage_preload="""addEventListener("hashchange",
          (event) => {
            if (location.hash === "#first-issue/agent") event.stopImmediatePropagation();
          }, true);""",
    ),
    Check(
        id="import-sends-no-removal-of-a-name-a-path-cannot-hold",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CALLS,
        act=f"""
            await openImport();
            await importOf({{...{json.dumps(PICKS[0])}, name: ".."}});
            removeRow("..");
            await sleep(200);
        """,
        script=f"""
            const sent = window.__calls.filter((call) => call.startsWith("DELETE"));
            expect(!sent.length, `sent: ${{sent}}`);
            expect(agentSays() === {json.dumps(_EN("onboarding.agent_remove_in_settings"))},
              agentSays());
        """,
        sabotage="""await fetch("/api/sources/..", {method: "DELETE"});""",
    ),
    Check(
        id="import-rows-name-their-own-source",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=sources_answer(
            """window.__list
            ? Promise.resolve(new Response(JSON.stringify({sources: window.__list}))) : null"""
        ),
        act="""
            await openImport();
            const list = (...names) => {
              window.__list = names.map((name) => ({name, type: "rss", url: `https://e.test/${name}`}));
            };
            list("a", "b", "c");
            await sleep(100);
            comeBack();
            await onView("confirm", 8000);
            list("b", "c", "d");
            await sleep(100);
            comeBack();
            await waitFor(() => rowOf("d"), "the new row");
        """,
        script="""
            for (const name of ["b", "c", "d"]) {
              const told = $(".danger", rowOf(name)).getAttribute("aria-describedby");
              expect(document.getElementById(told).textContent === name, `${name}: ${told}`);
            }
        """,
        sabotage="""$(".name", rowOf("d")).id = $(".name", rowOf("c")).id;
            $(".danger", rowOf("d"))
              .setAttribute("aria-describedby", $(".name", rowOf("c")).id);""",
    ),
]
_CHECKS += [
    Check(
        id="waiting-page-stays-when-the-issue-was-made-and-not-published",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_STARTED + """await sleep(1100); await runDoes({end: "publish_failed"});""",
        gestures=({"wait": 9000},),
        script=f"""
            expect(waitSays() === {FAILED}, waitSays());
            const line = $("#o-wait-line").textContent;
            expect(line === {json.dumps(_EN("onboarding.run_publish_failed"))}, line);
            press("o-wait-go");
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
        """,
        sabotage_preload=first_issue_answer("data.made ||= data.unpublished;"),
        receipt=lambda fixture: (
            None
            if not fixture.roots and len(fixture.runs) == 2
            else f"visits of /: {fixture.roots}, runs: {fixture.runs}"
        ),
    ),
    Check(
        id="waiting-page-fails-on-an-issue-stored-and-never-published",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=first_issue_answer("data.unpublished = true;"),
        act=f"""await onWait({FAILED});""",
        script="""expect(visible($("#o-wait-go")), "no Try again");""",
        sabotage_preload=first_issue_answer("data.unpublished = false;"),
    ),
    Check(
        id="waiting-page-is-what-a-reload-while-the-sources-are-read-opens",
        fixture="hosted-first-issue",
        path=(f"{PAGE}#first-issue", f"{PAGE}#first-issue", PAGE),
        act=f"""
            if (!sessionStorage.getItem("probe-started")) {{
              sessionStorage.setItem("probe-started", "1");
              // An older run's failure is not this start's.
              await runDoes({{live: true}});
              await runDoes({{end: "lost"}});
              await runDoes({{hold: true}});
              await loaded();
              const startable = () => visible($("#o-start")) || visible($("#o-wait-go"));
              await waitFor(startable, "a start", 8000);
              press(visible($("#o-start")) ? "o-start" : "o-wait-go");
            }}
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {READING}, "the notice");
            await sleep(500);
        """,
        script="""
            expect(!visible($("#o-wait-go")) && !visible($("#o-start")), "it offers to start");
        """,
        sabotage_preload=first_issue_answer("data.start = null;"),
        receipt=lambda fixture: None if len(fixture.runs) == 1 else f"runs: {fixture.runs}",
    ),
    Check(
        id="waiting-page-says-why-a-start-queued-no-run",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        act=_TO_START
        + f"""
            await runDoes({{hold: true}});
            press("o-start");
            await onWait({MAKING});
            await sleep(500);
            await runDoes({{refuse: {json.dumps(_EN("onboarding_api.start_late"))}}});
            await onWait({FAILED});
        """,
        script=f"""
            const line = $("#o-wait-line").textContent;
            expect(line === {json.dumps(_EN("onboarding_api.start_late"))}, line);
        """,
        sabotage_preload=first_issue_answer("if (data.start) data.start.error = null;"),
    ),
    Check(
        id="waiting-page-waits-for-a-start-that-arrives-after-it-was-cut-off",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=start_cut_off(False),
        act=_TO_START
        + f"""
            press("o-start");
            await onWait({MAKING});
            await sleep(1500);
            ctx.cut = waitSays();
            await runDoes({{live: true}});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run", 8000);
        """,
        script=f"""expect(ctx.cut === {MAKING}, ctx.cut);""",
        sabotage_preload=first_issue_answer("data.queue = null;"),
    ),
    Check(
        id="waiting-page-gives-up-on-a-start-that-never-arrived",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        preload=start_cut_off(False),
        act=_TO_START
        + f"""
            press("o-start");
            await onWait({MAKING});
            await sleep(500);
            const real = Date.now;
            Date.now = () => real() + 16000;
            await onWait({FAILED});
        """,
        script="""expect(visible($("#o-wait-go")), "no Try again");""",
        sabotage_preload=first_issue_answer(
            "data.queue = {live: true, queued_at: new Date().toISOString()};"
        ),
    ),
    Check(
        id="skipped-first-issue-becomes-the-waiting-page-when-its-run-starts",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/later",
        act=f"""
            await onWait({LATER});
            await runDoes({{live: true}});
            await onWait({MAKING});
            ctx.note = $("#o-wait-note").textContent;
        """,
        # A start of its own would have moved the hash to #first-issue and read the sources first.
        script=f"""
            expect(ctx.note === {CLOSE}, ctx.note);
            expect(location.hash === "#first-issue/later", location.hash);
        """,
        sabotage_preload=first_issue_answer("data.queue = null;"),
    ),
    Check(
        id="skipped-first-issue-is-read-again-on-coming-back",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/later",
        preload=NO_TIMER,
        act=f"""
            await onWait({LATER});
            await runDoes({{live: true}});
            comeBack();
            await onWait({MAKING}, 2000);
        """,
        script=f"""expect(waitSays() === {MAKING}, waitSays());""",
        sabotage_preload=DEAF_TO_RETURN,
    ),
]
_CHECKS += [
    Check(
        id="import-whose-token-was-lost-leads-with-connecting-again",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload="""{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const answer = await realFetch(input, init);
  if (init && init.method === "POST" && String(input) === "/api/account/mcp") {
    throw new TypeError("lost");
  }
  return answer;
};
}""",
        act="""
            await openImport();
            await tokenRead();
            tool(1);
            await waitFor(() => visible($("#o-agent-retry")), "Try again");
            press("o-agent-retry");
            await waitFor(() => visible($("#o-agent-replace")), "the held token");
        """,
        script=f"""
            const [again, goOn] = [$("#o-agent-replace"), $("#o-agent-go-on")];
            expect(again.getBoundingClientRect().top < goOn.getBoundingClientRect().top,
              "going on leads");
            expect(!goOn.matches(".primary"), "going on is the main choice");
            const said = $("#o-agent-held").textContent;
            expect(said === {json.dumps(_EN("onboarding.agent_key_lost"))}, said);
        """,
        sabotage="""$("#o-agent-replace").before($("#o-agent-go-on"));""",
        receipt=_tokens({"replace": False}),
    ),
    Check(
        id="import-reconnects-a-command-tool-by-removing-it-first",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        preload=CLIPBOARD,
        act="""
            await openImport();
            await chooseHeld(1);
            press("o-agent-replace");
            press("o-agent-replace");
            await waitFor(() => visible($("#o-agent-command")), "the command");
            $$("#o-agent [data-copy]").find(visible).click();
            await sleep(50);
        """,
        script="""
            expect(same(window.__copied, ["claude mcp remove cyris"]), String(window.__copied));
            expect($("#o-agent-removal").getBoundingClientRect().top
              < $("#o-agent-command").getBoundingClientRect().top, "it is not first");
        """,
        sabotage="""$("#o-agent-command").closest("ol").append($("#o-agent-remove-first"));""",
        receipt=_tokens({"replace": True}),
    ),
    *(
        Check(
            id=f"import-says-connection-key-and-never-token-{fixture}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            act="""
                await openImport();
                await tokenRead();
                ctx.said = [];
                const heard = () => ctx.said.push($("#o-agent").innerText);
                new MutationObserver(heard).observe($("#o-agent"),
                  {subtree: true, childList: true, characterData: true, attributes: true});
                $$("#o-agent details").forEach((el) => { el.open = true; });
                heard();
                for (const index of [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]) {
                  tool(index);
                  await waitFor(() => visible($("#o-agent-next")) || visible($("#o-agent-replace")),
                    "the connection");
                  if (visible($("#o-agent-replace"))) {
                    press("o-agent-replace");
                    press("o-agent-replace");
                  }
                  await sleep(100);
                  heard();
                  press("o-agent-back");
                }
            """,
            script="""
                const said = ctx.said.join(" ");
                expect(!/token/i.test(said), said.match(/.{20}token.{20}/i)?.[0] ?? "token");
                expect(/connection key/i.test(said), "nothing names the key");
            """,
            sabotage="""ctx.said.push("Copy the token here");""",
        )
        for fixture in ("hosted", "hosted-held", "hosted-read-only")
    ),
]
FOLLOWED, LETTER = "Followed", "A letter"
C_FOLLOWED = json.dumps(FOLLOWED)


def holds_lanes(fixture: Fixture) -> None:
    """The table holds one source of each lane, and a newsletter; a write of the read one is
    turned down once."""
    fixture.sources.sources.update(
        {
            PICKS[0]["name"]: SourceConfig.model_validate({**PICKS[0], "lane": "skim"}),
            PICKS[1]["name"]: SourceConfig.model_validate({**PICKS[1], "lane": "read"}),
            FOLLOWED: SourceConfig(name=FOLLOWED, url="https://e.test/feed", lane="follow"),
            LETTER: SourceConfig(name=LETTER, type="newsletter", email_match="a@e.test"),
        }
    )
    fixture.sources.refuse.add(PICKS[1]["name"])


def lane_body(entry: dict, lane: str) -> dict:
    """What a changed lane posts: the source's key and the lane, nothing else."""
    return {"name": entry["name"], "lane": lane}


def _bodies(*wanted: dict) -> Callable[[Fixture], str | None]:
    """A receipt: POST /api/sources took exactly these bodies."""
    return lambda fixture: None if fixture.posted == list(wanted) else f"posted: {fixture.posted}"


# A sabotage: every choice of a lane is sent whether or not it was made.
CHANGES_EVERY_LANE = """addEventListener("click", (event) => {
  if (!["o-next", "o-agent-confirm"].includes(event.target.id)) return;
  document.querySelectorAll(".lane-list li").forEach((li) =>
    li.querySelectorAll(".seg button")[1].click());
}, true);"""
FIFTY = json.dumps(
    [
        {"name": f"A source with quite a long name, number {n}", "type": "rss", "lane": "skim"}
        | {"url": f"https://e.test/{n}"}
        for n in range(50)
    ]
)
_CONFIRMING = """
    await loaded();
    await toConfirm();
"""

_CHECKS += [
    Check(
        id="confirm-follows-a-hand-pick-and-sends-no-unchanged-lane",
        fixture="hosted",
        path=f"{PAGE}#sources/topics",
        act=f"""
            await loaded(); await feedsDrawn();
            {_pick(PICKS[0])}
            press("o-next");
            await toConfirm();
            ctx.hash = location.hash;
            ctx.heading = document.activeElement.textContent;
            ctx.rows = laneRows().length;
            ctx.lanes = lanes({A_PICK});
            const group = laneRows()[0].querySelector("[role=group]");
            ctx.label = document.getElementById(group.getAttribute("aria-labelledby")).textContent;
            press("o-back");
            await waitFor(feedsScreen, "the feeds");
            ctx.shown = confirmScreen() || $("#o-sources-heading").textContent;
            press("o-next");
            await toConfirm();
            press("o-next");
            await onStep("first-issue");
        """,
        script=f"""
            const heading = {json.dumps(_EN("onboarding.agent_confirm_heading"))};
            expect(ctx.hash === "#sources/confirm", ctx.hash);
            expect(ctx.heading === heading, ctx.heading);
            expect(ctx.rows === 1 && ctx.lanes === "*skim read", `${{ctx.rows}} ${{ctx.lanes}}`);
            expect(ctx.label === {A_PICK}, ctx.label);
            expect(ctx.shown === {json.dumps(_EN("onboarding.sources_heading"))}, ctx.shown);
        """,
        sabotage_preload=CHANGES_EVERY_LANE,
        receipt=_bodies(as_posted(PICKS[0])),
    ),
    Check(
        id="confirm-is-passed-by-with-no-source",
        fixture="hosted",
        path=(f"{PAGE}#sources/feeds", f"{PAGE}#sources/confirm"),
        act="""
            await loaded(); await feedsDrawn();
            if (location.hash === "#sources/feeds") press("o-next");
            await onStep("first-issue");
        """,
        script="""expect(location.hash === "#first-issue", location.hash);""",
        sabotage="""location.hash = "sources/feeds";""",
    ),
    Check(
        id="confirm-skipped-saves-nothing",
        fixture="hosted-has-pick",
        path=(f"{PAGE}#sources/feeds", f"{PAGE}#sources/confirm"),
        act=f"""
            await loaded(); await feedsDrawn();
            if (!feedsScreen()) {{
              await toConfirm();
              setLane({A_PICK}, "read");
            }}
            press("o-skip");
            await onStep("first-issue");
        """,
        script="""expect(location.hash === "#first-issue", location.hash);""",
        sabotage="""await tell("/api/sources", {name: "x", url: "https://e.test/x"});""",
        receipt=_bodies(),
    ),
    Check(
        id="confirm-reloaded-keeps-its-place-and-saves-the-changed-lane-alone",
        fixture="hosted",
        setup=holds_lanes,
        path=f"{PAGE}#sources/confirm",
        reload=True,
        act=_CONFIRMING
        + f"""
            ctx.hash = location.hash;
            setLane({A_PICK}, "read");
            setLane({C_FOLLOWED}, "skim");
            setLane({C_FOLLOWED}, "follow");
            ctx.lanes = lanes({A_PICK});
            press("o-next");
            await onStep("first-issue");
        """,
        script="""
            expect(ctx.hash === "#sources/confirm", ctx.hash);
            expect(ctx.lanes === "skim *read", ctx.lanes);
        """,
        sabotage_preload=rewrite_post("/api/sources", 'body.lane = "skim";'),
        receipt=_bodies(lane_body(PICKS[0], "read")),
    ),
    Check(
        id="confirm-offers-follow-to-the-source-that-has-it-alone",
        fixture="hosted",
        setup=holds_lanes,
        path=f"{PAGE}#sources/confirm",
        act=_CONFIRMING,
        script=f"""
            expect(lanes({A_PICK}) === "*skim read", lanes({A_PICK}));
            expect(lanes({B_PICK}) === "skim *read", lanes({B_PICK}));
            expect(lanes({C_FOLLOWED}) === "skim read *follow", lanes({C_FOLLOWED}));
            expect(laneRows().length === 3, "a newsletter is listed");
        """,
        sabotage=f"""lanesOf({C_FOLLOWED})[2].remove();""",
    ),
    Check(
        id="confirm-names-a-lane-that-was-not-saved-and-keeps-the-choice",
        fixture="hosted",
        setup=holds_lanes,
        path=f"{PAGE}#sources/confirm",
        act=_CONFIRMING
        + f"""
            setLane({A_PICK}, "read");
            setLane({B_PICK}, "skim");
            press("o-next");
            await waitFor(settled, "the refusal");
            ctx.said = notice().textContent;
            ctx.held = confirmScreen() && lanes({B_PICK});
            press("o-next");
            await onStep("first-issue");
        """,
        script=f"""
            expect(ctx.said.includes({B_PICK}) && ctx.said.includes({json.dumps(REFUSAL)})
              && !ctx.said.includes({A_PICK}), ctx.said);
            expect(ctx.held === "*skim read", ctx.held);
        """,
        sabotage="""ctx.said = "";""",
        receipt=_bodies(
            lane_body(PICKS[0], "read"), lane_body(PICKS[1], "skim"), lane_body(PICKS[1], "skim")
        ),
    ),
    Check(
        id="confirm-adds-no-source-back-that-was-removed-meanwhile",
        fixture="hosted-has-pick",
        path=f"{PAGE}#sources/confirm",
        act=_CONFIRMING
        + f"""
            setLane({A_PICK}, "read");
            await fetch("/api/sources/" + encodeURIComponent({A_PICK}), {{method: "DELETE"}});
            press("o-next");
            await onStep("first-issue");
        """,
        script="",
        sabotage_preload=DELETE_UNSENT,
        receipt=_table(),
    ),
    Check(
        id="confirm-whose-list-failed-to-load-reads-it-again",
        fixture="hosted-has-pick",
        path=f"{PAGE}#sources/confirm",
        preload=sources_answer("window.__read ? null : Promise.reject(new TypeError('down'))"),
        act="""
            await loaded();
            await waitFor(settled, "the failure");
            ctx.said = notice().textContent;
            window.__read = true;
            press("o-next");
            await toConfirm();
            await sleep(200);
        """,
        script=f"""
            expect(ctx.said === {json.dumps(_EN("onboarding.lanes_unread"))}, ctx.said);
            expect(location.hash === "#sources/confirm" && laneRows().length === 1, location.hash);
            expect(!visible(notice()), notice().textContent);
        """,
        sabotage="""press("o-next"); await onStep("first-issue");""",
    ),
    Check(
        id="import-confirm-saves-the-changed-lane-alone",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await openImport();
            await importOf({A_PICK});
            ctx.before = lanes({A_PICK});
            setLane({A_PICK}, "read");
            press("o-agent-more");
            await sleep(100);
            await importOf({B_PICK});
            ctx.kept = lanes({A_PICK});
            press("o-agent-confirm");
            await onStep("first-issue");
        """,
        script="""
            expect(ctx.before === "*skim read" && ctx.kept === "skim *read",
              `${ctx.before} ${ctx.kept}`);
            expect(location.hash === "#first-issue", location.hash);
        """,
        sabotage_preload=CHANGES_EVERY_LANE,
        receipt=_bodies(lane_body(PICKS[0], "read")),
    ),
    Check(
        id="import-confirm-with-no-lane-changed-sends-nothing",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/agent",
        act=f"""
            await loaded();
            await importOf({A_PICK});
            press("o-agent-confirm");
            await waitFor(() => !dialogOpen(), "the close");
        """,
        script="""expect(location.hash === "#first-issue", location.hash);""",
        sabotage_preload=CHANGES_EVERY_LANE,
        receipt=_bodies(),
    ),
    Check(
        id="import-more-from-the-first-issue-saves-a-changed-lane",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue/agent",
        act=f"""
            await loaded();
            await importOf({A_PICK});
            setLane({A_PICK}, "read");
            press("o-agent-confirm");
            await waitFor(() => !dialogOpen(), "the close");
        """,
        script="""expect(location.hash === "#first-issue", location.hash);""",
        sabotage_preload=rewrite_post("/api/sources", 'body.lane = "skim";'),
        receipt=_bodies(lane_body(PICKS[0], "read")),
    ),
    Check(
        id="import-confirm-names-a-lane-that-was-not-saved-and-keeps-the-choice",
        fixture="hosted-held",
        setup=lambda fixture: fixture.sources.refuse.add(PICKS[0]["name"]),
        path=f"{PAGE}#sources",
        act=f"""
            await loaded();
            await openImport();
            await importOf({A_PICK});
            setLane({A_PICK}, "read");
            press("o-agent-confirm");
            await waitFor(() => agentSays().includes({json.dumps(REFUSAL)}), "the refusal");
            ctx.said = agentSays();
            comeBack();
            await sleep(300);
            ctx.held = dialogOpen() && lanes({A_PICK});
            press("o-agent-confirm");
            await onStep("first-issue");
        """,
        script=f"""
            expect(ctx.said.includes({A_PICK}), ctx.said);
            expect(ctx.held === "skim *read", ctx.held);
        """,
        sabotage="""ctx.said = "";""",
        receipt=_bodies(lane_body(PICKS[0], "read"), lane_body(PICKS[0], "read")),
    ),
    Check(
        id="fits-confirm-375",
        fixture="hosted",
        path=f"{PAGE}#sources/confirm",
        width=375,
        preload=sources_answer(
            f"Promise.resolve(new Response(JSON.stringify({{sources: {FIFTY}}})))"
        ),
        act=_CONFIRMING,
        script="""
            const problem = overflow("confirm");
            expect(!problem, problem);
            expect(laneRows().length === 50, `rows: ${laneRows().length}`);
            const tall = laneRows().filter((li) => li.offsetHeight > innerHeight / 4).length;
            expect(!tall, `rows over a quarter of the window: ${tall}`);
            const small = $$("#o-lanes .seg button")
              .filter((el) => el.offsetHeight < 44 || el.offsetWidth < 44).length;
            expect(!small, `buttons under 44px: ${small}`);
            const inSight = (el) => {
              const r = el.getBoundingClientRect();
              const [x, y] = [r.left + r.width / 2, r.top + r.height / 2];
              return r.top >= 0 && r.bottom <= innerHeight
                && el.contains(document.elementFromPoint(x, y));
            };
            for (const at of [0, document.documentElement.scrollHeight]) {
              scrollTo(0, at);
              await sleep(50);
              expect(inSight($("#o-next")), `Next is out of sight at ${scrollY}`);
            }
            expect(inSight($("button", laneRows()[49])), "the last row is covered");
        """,
        sabotage="""$(".step-nav").style.position = "static";""",
    ),
]
# The lane saves wait until `window.__let()`.
LANES_HELD = """{
const realFetch = window.fetch;
const held = new Promise((resolve) => { window.__let = resolve; });
window.fetch = async (input, init) => {
  if (String(input) === "/api/sources" && init && init.method === "POST") await held;
  return realFetch(input, init);
};
}"""
# A lane pressed, or a removal, while a save is out would be lost or undone by it.
_LOCKED = """
    const locked = () => $$(".lane-list button").filter(visible).map((el) => el.disabled);
    await sleep(100);
    ctx.during = locked();
"""

_CHECKS += [
    Check(
        id="confirm-locks-its-lanes-while-they-are-saved",
        fixture="hosted",
        setup=holds_lanes,
        path=f"{PAGE}#sources/confirm",
        preload=LANES_HELD,
        act=_CONFIRMING
        + f"""
            setLane({B_PICK}, "skim");
            press("o-next");
            {_LOCKED}
            window.__let();
            await waitFor(settled, "the refusal");
            ctx.after = locked();
        """,
        script="""
            expect(ctx.during.length && ctx.during.every(Boolean), `during: ${ctx.during}`);
            expect(!ctx.after.some(Boolean), `after: ${ctx.after}`);
        """,
        sabotage="""ctx.during[0] = false;""",
    ),
    Check(
        id="import-locks-its-list-while-its-lanes-are-saved",
        fixture="hosted-held",
        setup=lambda fixture: fixture.sources.refuse.add(PICKS[0]["name"]),
        path=f"{PAGE}#sources",
        preload=LANES_HELD,
        act=f"""
            await loaded();
            await openImport();
            await importOf({A_PICK});
            setLane({A_PICK}, "read");
            press("o-agent-confirm");
            {_LOCKED}
            await agentAdds({B_PICK});
            comeBack();
            await sleep(300);
            ctx.rows = laneRows().length;
            window.__let();
            await waitFor(() => agentSays().includes({json.dumps(REFUSAL)}), "the refusal");
            await sleep(50);
            ctx.after = locked();
        """,
        script="""
            expect(ctx.during.length === 3 && ctx.during.every(Boolean), `during: ${ctx.during}`);
            expect(ctx.rows === 1, "a row came in unlocked");
            expect(!ctx.after.some(Boolean), `after: ${ctx.after}`);
        """,
        sabotage="""ctx.during[2] = false;""",
    ),
    Check(
        id="confirm-says-in-its-own-words-that-a-lane-was-never-sent",
        fixture="hosted-has-pick",
        path=f"{PAGE}#sources/confirm",
        preload="""{
const realFetch = window.fetch;
window.fetch = (input, init) => init && init.method === "POST"
  ? Promise.reject(new TypeError("Failed to fetch")) : realFetch(input, init);
}""",
        act=_CONFIRMING
        + f"""
            setLane({A_PICK}, "read");
            press("o-next");
            await waitFor(settled, "the failure");
        """,
        script=f"""
            const said = notice().textContent;
            expect(said.includes({json.dumps(_EN("onboarding.lane_unsent"))}), said);
            expect(!said.includes("Failed to fetch"), said);
        """,
        sabotage="""notice().textContent += "Failed to fetch";""",
    ),
]
# What Claude on the web's sign-in says, in the catalog's words, as JS literals.
CLAUDE_WORDS = {
    "open": json.dumps(_EN("onboarding.agent_open_prefilled", tool="Claude")),
    "steps": json.dumps(
        [_EN(f"onboarding.agent_tool_claude_{step}") for step in ("continue", "connect", "allow")]
    ),
    "copy": json.dumps(_EN("onboarding.agent_copy_url")),
}
_CHECKS += [
    *(
        Check(
            id=f"import-claude-on-the-web-signs-in-by-its-prefilled-link-{fixture}",
            fixture=fixture,
            path=f"{PAGE}#sources",
            width=375,
            height=812,
            preload=CLIPBOARD
            + """addEventListener("click", (event) => {
  if (event.target.id === "o-agent-site") event.preventDefault();
}, true);""",
            act="""
                await openImport();
                await tokenRead();
                tool(0);
                await waitFor(() => visible($("#o-agent-site")), "the link");
                press("o-agent-site");
                await sleep(100);
            """,
            script=f"""
                expect(agentTitle() === "Connect Claude", agentTitle());
                const site = $("#o-agent-site"), url = location.origin + "/mcp";
                const want = "https://claude.ai/customize/connectors?" + new URLSearchParams(
                  {{modal: "add-custom-connector", connectorName: "Cyris", connectorUrl: url}});
                expect(site.href === want, `href: ${{site.href}}`);
                expect(site.target === "_blank" && site.rel.includes("noopener")
                  && site.classList.contains("primary"), "not a primary new tab");
                expect(site.textContent === {CLAUDE_WORDS["open"]}, site.textContent);
                expect(!window.__copied.length, `the link copied: ${{window.__copied}}`);
                const steps = $$("#o-agent-oauth-steps > li").map((li) => li.textContent);
                expect(same(steps, {CLAUDE_WORDS["steps"]}), `steps: ${{steps}}`);
                expect($("#o-agent-oauth-steps").nextElementSibling === $("#o-agent-url-box")
                  && $("#o-agent-url").textContent === url
                  && $("#o-agent-url-copy").textContent === {CLAUDE_WORDS["copy"]},
                  "no URL to copy under the steps");
                const offered = ["o-agent-held", "o-agent-replace", "o-agent-go-on",
                  "o-agent-retry", "o-agent-command", "o-agent-setup"]
                  .filter((id) => visible($(`#${{id}}`)));
                expect(!offered.length, `${{offered}}`);
                expect(!$("#o-agent").innerText.includes("cyris_mcp_"), "a token is on screen");
                expect(visible($("#o-agent-next")) && !$("#o-agent-next").disabled, "Next is shut");
                const box = $("#o-agent");
                const over = [box.scrollWidth - box.clientWidth,
                  box.scrollHeight - box.clientHeight];
                expect(over.every((by) => by <= 0), `the dialog scrolls by ${{over}}`);
            """,
            sabotage="""$("#o-agent-site").href = "https://claude.ai/";""",
            receipt=_tokens(),
        )
        for fixture in ("hosted", "hosted-held", "hosted-read-only")
    ),
    Check(
        id="import-says-the-line-holds-the-key",
        fixture="hosted",
        path=f"{PAGE}#sources",
        act="""
            await openImport();
            await makeToken(1);
        """,
        script=f"""
            const said = $$("#o-agent .agent-steps p").filter(visible).map((el) => el.textContent);
            expect(said.includes({json.dumps(_EN("onboarding.agent_line_key"))}), said.join(" "));
        """,
        sabotage="""$$("#o-agent .agent-steps p").forEach((el) => el.remove());""",
    ),
    Check(
        id="waiting-page-turns-a-ring-round-the-mark-only-while-it-waits",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        width=375,
        act=f"""
            {_TO_START}
            ctx.shown = {{}};
            const look = (what) => {{ ctx.shown[what] = visible($("#o-wait-mark")); }};
            press("o-skip");
            await onWait({LATER});
            look("later");
            await runDoes({{hold: true}});
            press("o-wait-go");
            await onWait({MAKING});
            const top = () => $("#o-wait-heading").getBoundingClientRect().top;
            await waitFor(() => $("#o-wait-note").textContent === {READING}, "the reading");
            look("reading");
            ctx.tops = [top()];
            await runDoes({{hold: false}});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
            look("making");
            ctx.tops.push(top());
            const turned = () => getComputedStyle($(".wait-ring")).transform;
            const still = () => $("#o-wait-mark .brand-mark").getBoundingClientRect().left;
            const before = [turned(), still()];
            await sleep(300);
            ctx.turned = before[0] !== turned();
            ctx.still = before[1] === still();
            const ring = getComputedStyle($(".wait-ring"));
            ctx.spin = [ring.animationDuration, ring.animationTimingFunction];
            const [ours, bar] = $$(".brand-mark").map((el) => el.innerHTML);
            ctx.same = ours === bar;
            ctx.silent = Boolean($("#o-wait-mark").closest("[aria-hidden=true]"));
            await runDoes({{end: "no_articles"}});
            await onWait({FAILED});
            look("failed");
            press("o-wait-go");
            await onWait({MAKING});
            await waitFor(() => $("#o-wait-note").textContent === {CLOSE}, "the run queued");
            press("o-wait-agent");
            await runDoes({{end: "ok"}});
            await onWait({DONE});
            look("done");
        """,
        script="""
            const wanted = {later: false, reading: true, making: true, failed: false, done: false};
            expect(same(Object.entries(ctx.shown).flat(), Object.entries(wanted).flat()),
              JSON.stringify(ctx.shown));
            expect(ctx.turned && ctx.still, `turned ${ctx.turned}, mark still ${ctx.still}`);
            expect(same(ctx.spin, ["4s", "linear"]), `${ctx.spin}`);
            expect(ctx.same && ctx.silent, "not the site bar's mark, or read aloud");
            expect(ctx.tops[0] === ctx.tops[1], `the heading moved: ${ctx.tops}`);
        """,
        sabotage="""ctx.shown.done = true;""",
    ),
    Check(
        id="waiting-page-ring-holds-still-under-reduced-motion",
        fixture="hosted-first-issue",
        path=f"{PAGE}#first-issue",
        media=(("prefers-reduced-motion", "reduce"),),
        act=_STARTED,
        script="""
            expect(visible($(".wait-ring")), "no ring");
            const moving = document.getAnimations().length;
            expect(!moving, `animations: ${moving}`);
        """,
        sabotage="""$(".wait-ring").animate([{opacity: 0}, {opacity: 1}], 5000);""",
    ),
]
_CHECKS += [
    largest_twin(check, "fits-largest-confirm-375", "hosted-largest")
    for check in _CHECKS
    if check.id == "fits-confirm-375"
]
_CHECKS += [
    largest_twin(check, "fits-largest-import-375", "hosted-largest")
    for check in _CHECKS
    if check.id == "fits-import-375"
]
_CHECKS += [
    largest_twin(check, "fits-largest-waiting-page-375", "hosted-first-issue-largest")
    for check in _CHECKS
    if check.id == "fits-waiting-page-375"
]


# The hosted ways' third way: an OPML file picked from the ways, imported on the feeds screen.
def _three_ways(language: str) -> str:
    """The ways in the decided order, worded in `language`, of one size and one look."""
    t = translator(language)
    words = [
        [t(f"onboarding.way_{way}"), t(f"onboarding.way_{way}_help")]
        for way in ("agent", "self", "import")
    ]
    return f"""
        const ways = $$("#o-ways .way").filter(visible);
        const words = ways.map((el) => [$(".name", el).textContent, $(".small", el).textContent]);
        expect(same(words, {json.dumps(words)}), `ways: ${{words.join(" | ")}}`);
        const sizes = new Set(ways.map((el) => [el.offsetWidth, el.offsetHeight].join("x")));
        expect(sizes.size === 1, `sizes: ${{[...sizes]}}`);
        const parts = (el) => [el, $(".name", el), $(".small", el)];
        const looks = new Set(ways.map((el) => parts(el).map((part) => {{
          const s = getComputedStyle(part);
          return [s.padding, s.border, s.borderRadius, s.backgroundColor, s.color, s.fontSize,
            s.fontWeight, s.opacity].join();
        }}).join()));
        expect(looks.size === 1, "the ways differ in look");
    """


_CHECKS += [
    Check(
        id="hosted-sources-opens-on-three-equal-ways" + suffix,
        fixture=fixture,
        path=f"{PAGE}#sources",
        act="await loaded(); await feedsDrawn(); await importWayShown();",
        script=_three_ways(language)
        + """
            expect(!topicsScreen() && !feedsScreen(), "the list shows too");
            expect(!visible($("#o-next")) && visible($("#o-skip")), "Next shows or Skip does not");
            press("o-skip");
            await onStep("first-issue");
        """,
        sabotage="""$("#o-way-import").style.padding = "40px";""",
    )
    for language, suffix, fixture in (("en", "", "hosted"), ("zh-Hant", "-zh", "hosted-zh"))
]

# Every file input pressed: which, and whether the browser would still open its picker.
PICKERS = """
window.__pickers = [];
const press = HTMLInputElement.prototype.click;
HTMLInputElement.prototype.click = function () {
  if (this.type !== "file") return press.call(this);
  window.__pickers.push([this.id, navigator.userActivation.isActive]);
};
"""
_PRESS_IMPORT_WAY = ({"press": "#o-way-import", "pointer": "mouse"}, {"release": True})
_WAYS_UP = "await loaded(); await feedsDrawn(); await importWayShown();"
_PICKED_FILE = _opml(*(_outline(url, title=name) for name, url in _NEW[:2]))
_PICK_FROM_WAYS = f"""
    {_WAYS_UP}
    press("o-way-import");
    chooseText({json.dumps(_PICKED_FILE)});
    await waitFor(ownSettled, "the import");
"""

_CHECKS += [
    Check(
        id="import-way-opens-the-picker-in-its-own-press",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=PICKERS,
        act=_WAYS_UP,
        gestures=_PRESS_IMPORT_WAY,
        script="""
            expect(same(window.__pickers, [["o-own-file", true]]),
              `pickers: ${JSON.stringify(window.__pickers)}`);
            expect(location.hash === "#sources" && waysShown(), "the ways went before a file did");
        """,
        sabotage="""const way = $("#o-way-import"); way.replaceWith(way.cloneNode(true));""",
    ),
    Check(
        id="import-way-cancelled-leaves-the-ways",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=PICKERS,
        act=_WAYS_UP,
        gestures=_PRESS_IMPORT_WAY,
        script="""
            $("#o-own-file").dispatchEvent(new Event("cancel", {bubbles: true}));
            await sleep(100);
            expect(window.__pickers.length === 1, "no picker was opened");
            expect(location.hash === "#sources" && waysShown(), `at ${location.hash}`);
            expect(!feedsScreen() && !ownRows().length && !visible(ownNotice()), "it changed");
        """,
        sabotage_preload="""document.addEventListener("click", (event) => {
          if (event.target.closest("#o-way-import")) location.hash = "sources/feeds";
        }, true);""",
    ),
]
_CHECKS += [
    Check(
        id="import-way-imports-on-the-feeds-screen" + suffix,
        fixture=fixture,
        path=f"{PAGE}#sources",
        act=_PICK_FROM_WAYS
        + """
            ctx.landed = [location.hash, feedsScreen(), waysShown(), document.activeElement.id];
        """,
        gestures=_NEXT,
        script=f"""
            expect(same(ctx.landed, ["#sources/feeds", true, false, "o-own-import"]),
              `landed: ${{ctx.landed}}`);
            await waitFor(() => location.hash === "#sources/confirm", "Next", 8000);
            const names = ownNames();
            const wanted = {json.dumps([name for name, _ in _NEW[:2]])};
            expect(same(names, wanted), `own feeds: ${{names}}`);
            const text = ownNotice().textContent;
            expect(text === {json.dumps(_notice(language, 2))}, `notice: ${{text}}`);
        """,
        # The screen is left to the hash's own event, too late for the notice to take the focus.
        sabotage_preload="""document.addEventListener("change", (event) => {
          if (event.target.id === "o-own-file") location.hash = "sources/feeds";
        }, true);""",
        receipt=_bodies_posted(*(_own(*feed) for feed in _NEW[:2])),
    )
    for language, suffix, fixture in (("en", "", "hosted"), ("zh-Hant", "-zh", "hosted-zh"))
]
_CHECKS += [
    Check(
        id="import-way-leaves-a-pending-import-waiting",
        fixture="hosted-held",
        path=f"{PAGE}#sources",
        act=f"""
            await leftAsking();
            await importWayShown();
            press("o-way-import");
            chooseText({json.dumps(_PICKED_FILE)});
            await waitFor(ownSettled, "the import");
        """,
        gestures=_NEXT,
        script="""
            await waitFor(() => location.hash === "#sources/confirm", "Next", 8000);
            location.hash = "sources";
            await waitFor(waysShown, "the ways");
            // The ways' watch reads the table, which now holds the file's feeds.
            comeBack();
            await sleep(500);
            expect(location.hash === "#sources" && !dialogOpen(), "the file's feeds reopened it");
            expect(pendingShown() && !visible($("#o-way-agent")) && visible($("#o-way-self"))
              && visible($("#o-way-import")), "the ways do not show the import under way");
        """,
        sabotage_preload="""document.addEventListener("click", (event) => {
          if (event.target.closest("#o-way-import"))
            document.getElementById("o-pending-cancel").click();
        }, true);""",
        receipt=_bodies_posted(*(_own(*feed) for feed in _NEW[:2])),
    ),
    Check(
        id="import-way-is-not-offered-without-a-list",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=answer_feeds("data.feeds = [];"),
        act="""await loaded(); await waitFor(() => !$("#o-feeds-loading"), "the empty list");""",
        script="""
            expect(waysShown() && visible($("#o-way-self")), "the ways are not up");
            expect(!visible($("#o-way-import")), "the import is offered with no list");
        """,
        sabotage="""$("#o-way-import").hidden = false;""",
    ),
    Check(
        id="import-way-is-not-offered-when-the-list-fails",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload="""{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/api/onboarding/feeds")
  ? Promise.resolve(new Response("{}", {status: 500}))
  : realFetch(input, init);
}""",
        act="""
            await loaded();
            await waitFor(() => $("#o-feeds-loading")?.textContent.includes("500"), "the failure");
        """,
        script="""
            expect(waysShown() && visible($("#o-way-self")), "the ways are not up");
            expect(!visible($("#o-way-import")), "the import is offered with no list");
        """,
        sabotage="""$("#o-way-import").hidden = false;""",
    ),
    Check(
        id="import-way-waits-for-a-check-or-a-file-still-out",
        fixture="hosted",
        path=f"{PAGE}#sources",
        preload=SLOW_FILE
        + """{
const realFetch = window.fetch;
window.fetch = (input, init) => String(input).endsWith("/feed-check")
  ? new Promise((done) => setTimeout(done, 1500)).then(() => realFetch(input, init))
  : realFetch(input, init);
}""",
        act=f"""
            {_WAYS_UP}
            const way = $("#o-way-import");
            const backToWays = async () => {{
              press("o-back");
              await waitFor(topicsScreen, "the topics");
              press("o-back");
              await waitFor(waysShown, "the ways");
            }};
            ctx.seen = [way.disabled];
            press("o-way-self");
            await waitFor(topicsScreen, "the topics");
            await toFeeds();
            $("#o-own-url").value = {json.dumps(OWN_FEED)};
            press("o-own-add");
            await backToWays();
            ctx.seen.push(way.disabled);
            // Not `ownSettled`: the notice is on the screen left behind.
            const done = () => ownNotice().getAttribute("aria-busy") !== "true";
            await waitFor(done, "the check", 8000);
            ctx.seen.push(way.disabled);
            press("o-way-import");
            chooseText({json.dumps(_PICKED_FILE)});
            await backToWays();
            ctx.seen.push(way.disabled, getComputedStyle(way).opacity);
            await waitFor(done, "the import", 8000);
            ctx.seen.push(way.disabled);
        """,
        script="""
            expect(same(ctx.seen, [false, true, false, true, "0.4", false]), `seen: ${ctx.seen}`);
        """,
        sabotage_preload="""new MutationObserver(() =>
          document.getElementById("o-way-import")?.removeAttribute("disabled"))
          .observe(document, {subtree: true, childList: true, attributes: true});""",
    ),
    Check(
        id="a-local-feeds-step-has-no-import-way",
        fixture="empty",
        path=f"{PAGE}#sources",
        act="await loaded(); await feedsDrawn();",
        script="""
            expect(!$("#o-way-import") && !$(".way"), "a way shows on a local install");
        """,
        sabotage="""document.body.insertAdjacentHTML("beforeend",
            '<button id="o-way-import" type="button"></button>');""",
    ),
]

# The ways with all three up, on a phone.
_FITS_WAYS = [
    Check(
        id="fits-ways-375" + suffix,
        fixture=fixture,
        path=f"{PAGE}#sources",
        width=375,
        act="await loaded(); await feedsDrawn(); await importWayShown();",
        script="""
            const ways = $$("#o-ways .way").filter(visible);
            expect(ways.length === 3, `ways: ${ways.length}`);
            const wide = overflow("the ways");
            expect(!wide, wide);
            const spilt = ways.filter((el) => el.scrollWidth > el.clientWidth
              || el.scrollHeight > el.clientHeight);
            expect(!spilt.length, `spilt: ${spilt.map((el) => el.id)}`);
            const sizes = new Set(ways.map((el) => [el.offsetWidth, el.offsetHeight].join("x")));
            expect(sizes.size === 1, `sizes: ${[...sizes]}`);
        """,
        sabotage="""$("#o-way-import").style.width = "600px";""",
    )
    for suffix, fixture in (("", "hosted"), ("-zh", "hosted-zh"))
]
_CHECKS += _FITS_WAYS
_CHECKS += [
    largest_twin(check, check.id.replace("fits-", "fits-largest-"), f"{check.fixture}-largest")
    for check in _FITS_WAYS
]

CHECKS = _CHECKS


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=None, help="Chromium binary (else $CYRIS_CHROMIUM)")
    parser.add_argument("--only", action="append", default=[], metavar="ID", help="run one check")
    parser.add_argument(
        "--self-test", action="store_true", help="also run every check sabotaged; each must fail"
    )
    args = parser.parse_args()

    known = {check.id for check in CHECKS}
    if unknown := sorted(set(args.only) - known):
        parser.error(f"unknown check: {', '.join(unknown)}")
    checks = [check for check in CHECKS if not args.only or check.id in args.only]

    browser = find_browser(args.browser)
    require_node()
    # Chromium first: probe_environment() moves into a temporary home, where a
    # relative --browser path would no longer resolve.
    with chromium(browser) as socket_url, probe_environment():
        good = asyncio.run(run_all(checks, socket_url, args.self_test, build_fixture, PRELUDE))
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
