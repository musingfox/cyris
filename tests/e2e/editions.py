"""Where a reader journey meets an edition of cyris: a new reader on it, and that reader's acts.

The steps in `tests/test_e2e_reader_journeys.py` reach an edition only through an `Edition`
and the `Reader` it opens, so running a journey on another edition swaps this layer alone.
The local install is built, and so is the hosted edition short of its first issue. The
Cloudflare edition is a stub that fails when used.

A reader acts here as their browser does, over HTTP, and every request cyris makes is
answered by the fakes behind the proxy (docs/spec/e2e-egress-fails-closed.md).
`Reader.assert_what_the_fakes_received` is the check that spec and
docs/spec/e2e-asserts-what-the-fakes-received.md require after each journey; a step never
calls it.
"""

from __future__ import annotations

import json
import re
import time
import tomllib
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol

import httpx
from e2e import harness
from e2e.receipts import assert_no_unclaimed, assert_route_counts, by_route, json_body

from cyris.bootstrap import embedding_defaults
from cyris.config import REQUIRED_KEYS, SETTINGS_FIELDS, STARTING_VALUES
from cyris.diagnostics.doctor import EMBEDDING_PROBE_TEXT
from cyris.i18n import translator

# Stand-in for the system-level setting the journeys' limits will come from: the wizard's own
# wait for the first issue, RUN_WAIT_MS in src/cyris/entrypoints/static/onboarding.js.
FIRST_ISSUE_LIMIT = timedelta(minutes=15)
# Each limit a .feature names in angle brackets, by that name.
LIMITS = {"first issue limit": FIRST_ISSUE_LIMIT}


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
class FirstIssue:
    ready: bool
    # The issue's page as the reader opens it, empty when it is not ready.
    page: str
    # What a failed step prints: the edition's own logs.
    diagnostics: str


class Reader(Protocol):
    def sources(self) -> list[str]: ...
    def add_feed(self, feed: Feed) -> None: ...
    # The line the reader is shown after adding an address, before Next saves anything.
    def add_address(self, url: str) -> str: ...
    # The line the edition shows for an address whose page links no feed.
    def told_no_feed(self, url: str) -> str: ...
    def start_first_issue(self) -> None: ...
    def first_issue_within(self, limit: timedelta) -> FirstIssue: ...
    def assert_what_the_fakes_received(self) -> None: ...


class Edition(Protocol):
    def new_reader(
        self, run_dir: Path, web: list[Feed | Page]
    ) -> AbstractContextManager[Reader]: ...


# The local install's wizard answers its basics step with, and its Model step with None and
# the embedder whose key the install's .env holds.
LANGUAGE = {"digest.output_language": "en", "general.timezone": "Asia/Taipei"}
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
    "workers_ai_clef": 0,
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
    def new_reader(self, run_dir: Path, web: list[Feed | Page]) -> Iterator[LocalReader]:
        with ExitStack() as stack:
            yield LocalReader(run_dir, web, stack)


class LocalReader:
    def __init__(self, run_dir: Path, web: list[Feed | Page], stack: ExitStack) -> None:
        self._dir = run_dir
        self._stack = stack
        self._added: list[Feed] = []
        # What the feed check answered for each feed added, in order.
        self._checked: list[dict] = []
        # Each address the feed check refused, each a page the fakes serve.
        self._refused: list[str] = []
        self._issue: dict | None = None
        self._started_at: float | None = None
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
        env = harness.cyris_env(run_dir, proxy_url, ca_file)
        self._base = stack.enter_context(harness.triage_ui(run_dir, env))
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
        proxy = (self._dir / "proxy.log").read_text(encoding="utf-8", errors="replace")
        return f"\n--- triage-ui (tail) ---\n{tail[-6000:]}\n--- proxy (tail) ---\n{proxy[-3000:]}"

    def sources(self) -> list[str]:
        return [source["name"] for source in self._ok("GET", "/api/sources")["sources"]]

    def add_feed(self, feed: Feed) -> None:
        """The Sources step's own feed: its address checked, then saved under the name and
        address the check answered, as the wizard's `addOwnFeed` and `saveSources` send them."""
        checked = self._ok("POST", "/api/onboarding/feed-check", {"url": feed.url, "taken": []})
        self._ok(
            "POST", "/api/sources", {"name": checked["name"], "url": checked["url"], "tags": []}
        )
        self._added.append(feed)
        self._checked.append(checked)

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
        self._ok("POST", f"/run?period={issue['period']}&date={issue['date']}")

    def first_issue_within(self, limit: timedelta) -> FirstIssue:
        """The wizard's wait: the first-issue route until the run Start began has ended."""
        assert self._issue is not None and self._started_at is not None, "no first issue started"
        after = (self._issue["run"] or {}).get("id", 0)
        deadline = self._started_at + limit.total_seconds()
        while time.monotonic() < deadline:
            run = self._ok("GET", "/api/onboarding/first-issue")["run"]
            if run is not None and run["id"] > after:
                if run["status"] != "ok":
                    return FirstIssue(False, "", f"the run ended as {run['status']}{self._log()}")
                page = self._client.get(
                    f"{self._base}/{self._issue['date']}-{self._issue['period']}"
                )
                ready = page.status_code == 200 and page.headers["content-type"].startswith(
                    "text/html"
                )
                return FirstIssue(ready, page.text if ready else "", self._log())
            time.sleep(POLL_SECONDS)
        return FirstIssue(False, "", f"no run ended within {limit}{self._log()}")

    def assert_what_the_fakes_received(self) -> None:
        """What the fakes and the store hold after what this reader did: the feeds they added,
        the addresses refused, and the first issue if they started it."""
        # Every server stops first, so no request lands after the record is read.
        self._stack.close()
        records = harness.read_records(self._dir)
        routes = json.loads((self._dir / "routes.json").read_text(encoding="utf-8"))
        assert_no_unclaimed(records)
        assert_route_counts(records, routes, self._expected_routes())
        issue = self._issue
        started = [issue] if issue is not None else []
        # Only a run polls the feeds added and reads their new articles' pages.
        polled = self._added if started else []
        new = [item for feed in polled for item in feed.items]

        # The check asks for its answer uncompressed (feed_check.GuardedHttp); the run does not.
        reads = by_route(records, "feed_xml")
        checks = [r for r in reads if r["headers"].get("accept-encoding") == "identity"]
        polls = [r for r in reads if r not in checks]
        for asked, feeds in ((checks, self._added), (polls, polled)):
            assert sorted(_asked(asked)) == sorted(("GET", feed.url, []) for feed in feeds)
        assert all(check["seq"] < poll["seq"] for check in checks for poll in polls)
        assert [(c["name"], c["url"]) for c in self._checked] == [
            (feed.name, feed.url) for feed in self._added
        ]
        refused = by_route(records, "web_page")
        assert sorted(_asked(refused)) == sorted(("GET", url, []) for url in self._refused)
        assert all(r["headers"].get("accept-encoding") == "identity" for r in refused)
        pages = by_route(records, "article_page")
        assert sorted(_asked(pages)) == sorted(("GET", item["url"], []) for item in new)
        assert all("cyris" in r["headers"]["user-agent"] for r in pages)
        for probe in by_route(records, "gemini_embed"):
            assert (probe["method"], probe["path"], probe["query"]) == (
                "POST",
                f"/v1beta/models/{EMBED_MODEL}:batchEmbedContents",
                [],
            )
            assert probe["headers"]["x-goog-api-key"] == harness.GEMINI_KEY
            assert probe["embed"] == [EMBEDDING_PROBE_TEXT]
            assert [q["model"] for q in json_body(probe)["requests"]] == [f"models/{EMBED_MODEL}"]

        stored = {r["key"]: json.loads(r["value"]) for r in self._rows("SELECT * FROM settings")}
        # Until the first-issue step turns it on, vote similarity is as the Model step left it.
        saved = SETTINGS | (
            {}
            if started
            else {"vote_similarity.enabled": self._starting["vote_similarity.enabled"]}
        )
        assert stored == {key: saved[key] for key in REQUIRED_KEYS}
        sources = self._rows("SELECT name, url, type, config FROM sources")
        assert [(s["name"], s["url"], s["type"]) for s in sources] == [
            (checked["name"], checked["url"], "rss") for checked in self._checked
        ]
        assert all(json.loads(s["config"])["lane"] == "skim" for s in sources)
        runs = self._rows("SELECT status, period, dry_run FROM digest_runs")
        assert runs == [{"status": "ok", "period": i["period"], "dry_run": 0} for i in started]
        issues = self._rows("SELECT date, period FROM digests")
        assert issues == [{"date": i["date"], "period": i["period"]} for i in started]
        articles = self._rows("SELECT url, source_name, triaged_at FROM stored_articles")
        assert sorted((a["url"], a["source_name"], a["triaged_at"]) for a in articles) == sorted(
            (item["url"], feed.name, None) for feed in polled for item in feed.items
        )

    def _expected_routes(self) -> dict[str, int]:
        started = self._issue is not None
        polled = self._added if started else []
        return LOCAL_ROUTES | {
            "gemini_embed": int(started),
            # One read by the feed check, one by the run.
            "feed_xml": len(self._added) + len(polled),
            "article_page": sum(len(feed.items) for feed in polled),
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
MAIL_FROM = "signin@e2e.test"
# The secrets the deploy sets (docs/hosted-tenants.md) that a sign-in and the wizard's Sources
# step read; none names a real account.
HOSTED_SECRETS = {
    "CYRIS_ACCESS_TEAM_DOMAIN": harness.ACCESS_TEAM,
    "CYRIS_ACCESS_AUD": harness.ACCESS_AUD,
    "CYRIS_HOSTED_OPERATORS": harness.OPERATOR,
    "CYRIS_HOSTED_MAIL_FROM": MAIL_FROM,
}
# workers/app/src/hosted_session.js
SESSION_COOKIE = "__Host-reader_session"
# workers/app/src/tenant_db.js: the one registry object's name.
REGISTRY_NAME = "cyris:registry"
FORM_TOKEN = re.compile(r'<meta name="cyris-form-token" content="([^"]+)">')
# What wrangler prints when the Worker's send_email binding is called: the local runtime sends no
# mail, and writes each part to a file instead (miniflare's email plugin).
SENT_MAIL = re.compile(
    r"send_email binding called with MessageBuilder:\nFrom: (?P<sender>.*)\nTo: (?P<to>.*)\n"
    r"Subject: (?P<subject>.*)\n\nText: (?P<text>\S+)\nHTML: (?P<html>\S+)\n"
)
MAIL_SECONDS = 10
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


@dataclass(frozen=True)
class Mail:
    sender: str
    to: str
    subject: str
    text: str
    html: str


class HostedEdition:
    """The hosted Worker, `cyris-hosted` (wrangler.hosted.toml), on wrangler's test harness:
    workerd with its Durable Objects, KV, R2 and mail as the local runtime has them. The reader
    is one the operator invited, signed in through the mailed link.

    Stubbed in this milestone: the run container, which never starts, so a first issue fails
    when asked for."""

    @contextmanager
    def new_reader(self, run_dir: Path, web: list[Feed | Page]) -> Iterator[HostedReader]:
        with ExitStack() as stack:
            yield HostedReader(run_dir, web, stack)


class HostedReader:
    def __init__(self, run_dir: Path, web: list[Feed | Page], stack: ExitStack) -> None:
        self._dir = run_dir
        self._stack = stack
        self._refused: list[str] = []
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
        doors = stack.enter_context(
            harness.worker_edition(run_dir, HOSTED_CONFIG, HOSTED_SECRETS, proxy_url, ca_file)
        )
        self._base, self._store = doors["url"], doors["store"]
        self._client = stack.enter_context(harness.local_client())
        self._mail = self._invited()
        self._session = self._signed_in()
        self._form = self._onboarding()
        self._answer_the_basics()

    def _request(
        self, method: str, path: str, *, host: str = READER_HOST, **kwargs
    ) -> httpx.Response:
        headers = {"Host": host, **kwargs.pop("headers", {})}
        return self._client.request(method, f"{self._base}{path}", headers=headers, **kwargs)

    def _write(self, path: str, body: object) -> httpx.Response:
        """A write as the wizard's `post` sends it: same-origin, with the page's form token."""
        return self._request(
            "POST",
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
        token = (self._dir / "access.jwt").read_text(encoding="utf-8")
        answer = self._ok(
            self._request(
                "POST",
                "/hosted/invite",
                host=OPERATOR_HOST,
                json={"email": READER_EMAIL},
                headers={"Cf-Access-Jwt-Assertion": token},
            )
        )
        assert answer["mail"]["sent"], answer
        # The binding writes the mail's parts and prints where: they are read now, since the
        # runtime deletes them when it stops.
        deadline = time.monotonic() + MAIL_SECONDS
        while not (sent := SENT_MAIL.search((self._dir / "worker.log").read_text("utf-8"))):
            assert time.monotonic() < deadline, f"no sign-in mail was sent{self._log()}"
            time.sleep(0.1)
        return Mail(
            sender=sent["sender"],
            to=sent["to"],
            subject=sent["subject"],
            text=Path(sent["text"]).read_text(encoding="utf-8"),
            html=Path(sent["html"]).read_text(encoding="utf-8"),
        )

    def _signed_in(self) -> str:
        """The mail's link, opened and confirmed as its page does: the page, its look-up of the
        address, then the press that spends the link. Answers the session cookie."""
        link = re.search(rf"{re.escape(READER_ORIGIN)}/login/confirm#(\S+)", self._mail.text)
        assert link, self._mail.text
        token = link[1]
        assert self._request("GET", "/login/confirm").status_code == 200, self._log()
        self._ok(
            self._request(
                "POST",
                "/login/confirm",
                data={"token": token, "lookup": "1"},
                headers={"Origin": READER_ORIGIN},
            )
        )
        confirmed = self._request(
            "POST", "/login/confirm", data={"token": token}, headers={"Origin": READER_ORIGIN}
        )
        assert confirmed.status_code == 303, (confirmed.status_code, confirmed.text, self._log())
        session = confirmed.cookies.get(SESSION_COOKIE)
        assert session, confirmed.headers
        return f"{SESSION_COOKIE}={session}"

    def _onboarding(self) -> str:
        """Where the link sends a new reader: the wizard, by the redirects the Worker answers.
        Answers the form token its page carries."""
        path = "/"
        while (page := self._request("GET", path, headers={"Cookie": self._session})).is_redirect:
            path = page.headers["location"].removeprefix(READER_ORIGIN)
        assert (page.status_code, path) == (200, "/onboarding"), (path, page.text, self._log())
        form = FORM_TOKEN.search(page.text)
        assert form, page.text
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

    def add_feed(self, feed: Feed) -> None:
        raise NotImplementedError(STUBBED_FIRST_ISSUE)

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
        raise NotImplementedError(STUBBED_FIRST_ISSUE)

    def first_issue_within(self, limit: timedelta) -> FirstIssue:
        raise NotImplementedError(STUBBED_FIRST_ISSUE)

    def _rows(self, binding: str, name: str, sql: str) -> list[dict]:
        answer = self._client.post(self._store, json={"binding": binding, "name": name, "sql": sql})
        assert answer.status_code == 200, (answer.text, self._log())
        return answer.json()

    def assert_what_the_fakes_received(self) -> None:
        """What the fakes, the mail and the tenant's own object hold after what this reader
        did: their invitation and sign-in, the basics, and the addresses refused."""
        # The objects live as long as the runtime, so they are read before it stops.
        tenants = self._rows(
            "REGISTRY", REGISTRY_NAME, "SELECT id, digest_times, timezone FROM tenants"
        )
        assert [(t["digest_times"], t["timezone"]) for t in tenants] == [
            (json.dumps(self._hours), LANGUAGE["general.timezone"])
        ], tenants
        tenant = tenants[0]["id"]
        stored = self._rows("TENANT_DB", tenant, "SELECT key, value FROM settings")
        stored = {row["key"]: json.loads(row["value"]) for row in stored}
        assert stored == HOSTED_START | LANGUAGE | {"general.digest_schedule": self._hours}
        assert self._rows("TENANT_DB", tenant, "SELECT name FROM sources") == []
        # Every server stops next, so no request lands after the record is read.
        self._stack.close()
        records = harness.read_records(self._dir)
        routes = json.loads((self._dir / "routes.json").read_text(encoding="utf-8"))
        assert_no_unclaimed(records)
        assert_route_counts(records, routes, self._expected_routes())
        # One mail in all, the invitation: the runtime printed every one it was handed.
        assert len(SENT_MAIL.findall((self._dir / "worker.log").read_text("utf-8"))) == 1

        # The Access check of the operator's invite: the team's keys, once, since the Worker
        # keeps the key set for the isolate (workers/app/src/access_keys.js).
        assert _asked(by_route(records, "access_certs")) == [
            ("GET", f"https://{harness.ACCESS_TEAM}/cdn-cgi/access/certs", [])
        ]
        refused = by_route(records, "web_page")
        assert sorted(_asked(refused)) == sorted(("GET", url, []) for url in self._refused)
        assert all("cyris" in r["headers"]["user-agent"] for r in refused)

        # The sign-in mail is no request to a fake: the local runtime's send_email binding
        # writes it to files (see SENT_MAIL), and its receipt is read from them.
        mail = self._mail
        t = translator(UI_LANGUAGE)
        assert (mail.sender, mail.to, mail.subject) == (
            MAIL_FROM,
            READER_EMAIL,
            t("sign_in.invite_subject"),
        )
        link = re.search(rf"{re.escape(READER_ORIGIN)}/login/confirm#\S+", mail.text)
        assert link and link[0] in mail.html, (mail.text, mail.html)

    def _expected_routes(self) -> dict[str, int]:
        return HOSTED_ROUTES | {
            "access_certs": 1,
            # One read by the feed check that refused it.
            "web_page": len(self._refused),
        }


# Why a first issue cannot be asked of the hosted edition yet: the run container is the
# milestone's stub.
STUBBED_FIRST_ISSUE = (
    "the hosted edition's first issue is not built yet: its run container is a stub that never "
    "starts"
)


EDITIONS: dict[str, Edition] = {
    "local": LocalInstall(),
    "cloudflare": CloudflareEditionStub(),
    "hosted": HostedEdition(),
}
