"""The tour's demo pages, drawn by the product's own renderers from invented data (ADR-0093).

The hosted Worker serves them at `/tour` and `/tour/settings` to a reader waiting for their first
issue; it runs no Python, so `scripts/build_shared_settings.py` renders them here, once per UI
catalog, into `workers/app/src/tour.build.json`.

The issue is `src/cyris/tour_issue.json`, drawn by `HtmlDigestWriter.render` as a hosted tenant's
page with the reader site's links. The tour is added to the drawn page here, and only here: its
stylesheet, the stand-in for the routes the page calls (`static/tour_stub.js`) and its one page
script (`static/tour_digest.js`), with the catalog file that script words from, the notice shown
when that file fails to load, and the invented next issue the vote step's explainer replays and
chapter 3's invented chat, as data the script reads (`next_issue` and `ai_chat` in the demo
issue). No template names the tour, so no issue a run
writes carries it (`tests/test_html_digest.py`).

The settings page is the one the hosted Worker serves at `/settings`, built by the same script; the
tour is added to it here too, its own entry replaced by `static/tour_settings.js`, which imports
it. What its routes answer is made here by `TriageServer`'s own handlers, with the hosted Worker's
locks, over the demo tenant in the same file (its sources, its settings), and put in the page as
data the stand-in answers from. The Inbox's Gmail verification mail is the one thing the Worker
adds as it serves the page, read by its own `mailView` (ADR-0098), with the reader's own newsletter
address when they have one, which it also adds and writes into the mail in place of the demo's
invented one (ADR-0100); the build holds only the invented one.

Every link of the issue to an article, and its own issue links, are inert (`#`): the tour says a
demo link opens nothing. The site bar's links stay the reader site's: pressing one leaves the tour.
"""

import asyncio
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp.test_utils import make_mocked_request
from markupsafe import escape

from cyris.adapters.hosted import hosted_policy, pin_tenant_settings
from cyris.adapters.output.hosted_pages import ReaderSiteLinks
from cyris.adapters.output.html_digest import HtmlDigestWriter, environment
from cyris.config import GRADE_D_KEYS, STARTING_VALUES
from cyris.domain.models import DigestContent, DigestItem, DigestSection, Lane, SourceConfig
from cyris.entrypoints.triage_server import (
    BROWSER_MESSAGES_URL,
    OUTPUT_LANGUAGE_KEY,
    SCHEDULE_KEY,
    LockReason,
    TriageServer,
    key_env,
)

TOUR_ISSUE = Path(__file__).resolve().parents[1] / "tour_issue.json"
# What the build adds to the drawn page, each a /static/ file the Worker serves.
STYLESHEET = "/static/tour.css"
STUB = "/static/tour_stub.js"
ENTRY = "/static/tour_digest.js"
# The demo settings page's one page script, in place of the settings page's own, which it imports.
SETTINGS_ENTRY = "/static/tour_settings.js"
SETTINGS_PAGE_ENTRY = "/static/settings.js"
# The element the tour's data is in (static/tour.js and static/tour_stub.js read it), and the ones
# the Worker adds to the demo settings page: the Gmail mail its `mailView` read, and the reader's
# own newsletter address when they have one (workers/app/src/hosted_tour.js, ADR-0100).
DATA_ID = "tour-data"
MAIL_ID = "tour-mail"
ADDRESS_ID = "tour-address"
# The routes the demo settings page reads whose answers `TriageServer` makes here; and the one its
# AI tools category reads, which the hosted Worker alone serves (hosted_mcp_tokens.js).
SETTINGS_ROUTES = ("/api/settings", "/api/sources", "/api/topics")
MCP_ROUTE = "/api/account/mcp"
TIMEZONE_KEY = "general.timezone"
# Where the demo settings page's site bar link goes: the reader's own settings, leaving the tour.
OWN_SETTINGS = "/settings"
# Where a demo link goes: nowhere, and the tour says so when it is pressed.
INERT = "#"


class DemoLinks(ReaderSiteLinks):
    """The reader site's links, but for the demo issue's own pages, which do not exist."""

    def issue(self, date: str, period: str) -> str:
        return INERT

    def raw(self, date: str, period: str) -> str:
        return INERT


@cache
def _data() -> dict:
    return json.loads(TOUR_ISSUE.read_text(encoding="utf-8"))


def _item(data: dict, raw: dict) -> DigestItem:
    return DigestItem(
        title=raw["title"],
        summary=raw["summary"],
        sources=[raw["source"]],
        urls=[data["url_base"] + raw["slug"]],
        score=raw.get("score"),
        tags=raw.get("tags", []),
    )


def _topic(data: dict, n: int, raw: dict) -> DigestSection:
    """A Topics card: its articles as members, and the one merged item over all their URLs that
    its vote takes, as the run's clustering makes one."""
    members = [_item(data, member) for member in raw["members"]]
    vote = DigestItem(
        title=raw["heading"],
        summary=raw["summary"],
        sources=[m.sources[0] for m in members],
        urls=[m.urls[0] for m in members],
    )
    return DigestSection(
        heading=raw["heading"],
        summary=raw["summary"],
        items=[vote],
        members=members,
        tags=raw["tags"],
        story_id=f"{data['date']}-{data['period']}-{n}",
    )


def demo_issue(tag: str) -> DigestContent:
    """The demo issue in catalog `tag`: Features (the Top story and one more from read sources, and
    one from a followed source), three Topics of two to four articles, and six Briefs."""
    data = _data()
    issue = data["issues"][tag]
    featured = DigestSection(heading="Top", items=[_item(data, i) for i in issue["featured"]])
    followed = DigestSection(heading="Followed", items=[_item(data, i) for i in issue["followed"]])
    topics = [_topic(data, n, raw) for n, raw in enumerate(issue["topics"])]
    headlines = [_item(data, i) for i in issue["headlines"]]
    sections = [featured, followed, *topics]
    included = sum(len(s.members) or len(s.items) for s in sections) + len(headlines)
    return DigestContent(
        date=data["date"],
        period=data["period"],
        started_at=datetime.fromisoformat(data["started_at"]),
        sources_processed=data["sources_processed"],
        articles_received=data["articles_received"],
        articles_included=included,
        output_language=tag,
        featured_articles=[featured],
        fan_sections=[followed],
        news_clusters=topics,
        filtered_headlines=headlines,
    )


def _held_sources() -> dict[str, SourceConfig]:
    """The demo tenant's sources as its store would hold them: one newsletter whose first mail made
    it, not decided on yet (ADR-0050), so the page marks its Features row new."""
    sender = _data()["new_sender"]
    return {
        sender: SourceConfig(
            name=sender,
            type="newsletter",
            lane=Lane.READ,
            email_match=f"from:{sender}",
            review="new",
        )
    }


def _next_issue(tag: str) -> dict:
    """The invented next issue in catalog `tag`, each way's `related` a row of its own list: the
    explainer moves that row, and an index past the list would leave it nothing to move."""
    next_issue = _data()["issues"][tag]["next_issue"]
    for way in ("up", "down"):
        rows, related = next_issue[way]["rows"], next_issue[way]["related"]
        if type(related) is not int or not 0 <= related < len(rows):
            raise ValueError(
                f"{TOUR_ISSUE.name}: issues.{tag}.next_issue.{way}.related is {related!r}, "
                f"not the index of one of its {len(rows)} rows"
            )
    return next_issue


def _ai_chat(tag: str) -> dict:
    """Chapter 3's invented chat in catalog `tag`, each item an answer cites a Topics card of the
    issue: the tour lights that card's title, and an index past the cards would light nothing."""
    chat = _data()["issues"][tag]["ai_chat"]
    cards = len(_data()["issues"][tag]["topics"])
    cited = [(f"digest.cites[{i}]", c["topic"]) for i, c in enumerate(chat["digest"]["cites"])]
    for where, topic in [*cited, ("history.topic", chat["history"]["topic"])]:
        if type(topic) is not int or not 0 <= topic < cards:
            raise ValueError(
                f"{TOUR_ISSUE.name}: issues.{tag}.ai_chat.{where} is {topic!r}, "
                f"not the index of one of its {cards} Topics cards"
            )
    return chat


def _tour_data(tag: str) -> str:
    """What the tour reads of the demo issue beyond the page: the invented next issue its vote
    step's explainer replays, and chapter 3's invented chat and the address its simulated consent
    screen is signed in as. JSON a script element holds and nothing runs, so the page's policy
    needs no hash for it; a `<` is escaped so no text in it can close the element."""
    return _island(
        {
            "page": "digest",
            "next_issue": _next_issue(tag),
            "ai_chat": _ai_chat(tag),
            "reader_email": _data()["reader_email"],
        }
    )


def _island(data: dict) -> str:
    """`data` as the text of a `<script type="application/json">`: a `<` escaped, so no text in it
    can close the element."""
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def _dress(page: str, tag: str) -> str:
    """`page` with the tour in it: its catalog file, stylesheet, stand-in and data in the head, the
    notice for a catalog that fails to load first in the body, the Demo pill in the issue bar after
    the date, and the page script last."""
    env = environment(tag)
    t = env.globals["t"]
    catalog = BROWSER_MESSAGES_URL.format(tag=env.globals["ui_lang"])
    head = (
        f'    <meta name="i18n-catalog" content="{catalog}">\n'
        f'    <link rel="stylesheet" href="{STYLESHEET}">\n'
        f'    <script src="{STUB}"></script>\n'
        f'    <script type="application/json" id="{DATA_ID}">{_tour_data(tag)}</script>\n'
    )
    failed = (
        '    <p class="notice err" id="i18n-failed" role="alert" hidden>'
        f"{escape(t('site.text_load_failed'))}</p>"
    )
    badge = f'<span class="pill tour-badge" data-tour="badge">{escape(t("tour.badge"))}</span>'
    entry = f'    <script type="module" src="{ENTRY}"></script>\n'
    placements = (
        ("</head>", re.escape("</head>"), lambda m: f"{head}{m[0]}"),
        ("<body>", r"<body\b[^>]*>", lambda m: f"{m[0]}\n{failed}"),
        (
            "the issue bar's date",
            r'(<div class="issue-id">[^<]*(?:<(?!/?div\b)[^<]*)*)(</div>)',
            lambda m: f"{m[1]}{badge}{m[2]}",
        ),
        ("</body>", re.escape("</body>"), lambda m: f"{entry}{m[0]}"),
    )
    return _place(page, placements, "digest")


# The three replay entries the hosted settings page carries, each a link in its own `actions-line`
# (the tour, the Inbox's chapter, the AI tools'), and what finds them.
REPLAY_ENTRIES = 3
REPLAY_ENTRY = re.compile(
    r'\n[ \t]*<div class="actions-line"><a [^>]*data-replay="[^"]+"[^>]*>[^<]*</a></div>'
)


def _place(page: str, placements: tuple, kind: str) -> str:
    """`page` with each piece put in at its anchor, which is found exactly once, or the build
    stops: a template change that moved an anchor would otherwise drop the piece without a word."""
    for name, anchor, dressed in placements:
        found = len(re.findall(anchor, page))
        if found != 1:
            raise ValueError(f"the {kind} page has {found} {name}, not one: the tour has no place")
        page = re.sub(anchor, dressed, page, count=1)
    return page


def hosted_locks() -> dict[str, LockReason]:
    """The keys the hosted settings page locks for every tenant, each for the policy's operator
    reason: every grade-D key no tenant writes, as `tenantLocks` in
    workers/app/src/hosted_shared_settings.js names them (ADR-0043)."""
    policy = hosted_policy()
    writes = {*policy["writable_settings"], SCHEDULE_KEY, TIMEZONE_KEY}
    reason = policy["shared_page"]["operator_reason"]
    return {key: reason for key in GRADE_D_KEYS if key not in writes}


def demo_values(tag: str) -> dict:
    """The demo tenant's settings in catalog `tag`, as a hosted run reads them: the starting values
    and the demo's own schedule, zone and the keys onboarding leaves set, with what a tenant does
    not decide put back (`pin_tenant_settings`)."""
    stored = {**STARTING_VALUES, **_data()["settings"], OUTPUT_LANGUAGE_KEY: tag}
    return pin_tenant_settings(stored)


def demo_sources(tag: str) -> dict[str, SourceConfig]:
    """The demo tenant's sources in catalog `tag`: the outlets its issue names, in the lanes its
    layers say, and the newsletter source the new sender's first mail made, not decided on yet."""
    listed = [
        SourceConfig(name=raw["name"], url=raw["url"], lane=Lane(raw["lane"]))
        for raw in _data()["issues"][tag]["sources"]
    ]
    return {**{source.name: source for source in listed}, **_held_sources()}


class _DemoStore:
    """The demo tenant's sources and topics, read once at build time; nothing writes to it."""

    def __init__(self, sources: dict[str, SourceConfig]) -> None:
        self._sources = sources

    def list_sources(self) -> dict[str, SourceConfig]:
        return dict(self._sources)

    def list_topics(self) -> list:
        return []


class _NoSettings:
    """A settings store the build never writes to: it makes the answer say the page may save, so
    the page offers its saves, which the tour's stand-in refuses in words."""

    def set(self, values: dict) -> None:
        raise RuntimeError("the demo settings page saves nothing")


@contextmanager
def _without_keys() -> Iterator[None]:
    """The provider keys of the build's environment hidden from the answers, so every build is the
    same: each variable `key_env` names, which `GET /api/settings` reads to answer a provider
    `configured` and Clef `clef_ready` (Clef's account and tokens are among them). Only those are
    taken out, for as long as the answers take, and put back on the way out, an error or not."""
    names = {name for group in key_env().values() for names in group.values() for name in names}
    held = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(held)


async def _get(server: TriageServer, path: str) -> dict:
    """One GET through the route the server resolves `path` to, with no socket."""
    app = server._app  # noqa: SLF001 - the build asks the server's own routes, as its tests do
    request = make_mocked_request("GET", path, app=app)
    match = await app.router.resolve(request)
    request._match_info = match
    response = await match.handler(request)
    return json.loads(response.text)


def settings_answers(tag: str) -> dict[str, dict]:
    """What the demo settings page's routes answer in catalog `tag`, each made by `TriageServer`'s
    own handler with the hosted locks over the demo tenant (ADR-0093): `/api/settings`,
    `/api/sources` and `/api/topics`. The page's stand-in answers each from these."""
    store = _DemoStore(demo_sources(tag))
    with _without_keys():
        server = TriageServer(
            settings=_NoSettings(),
            values=demo_values(tag),
            source_store=store,
            topic_store=store,
            locked=hosted_locks(),
        )

        async def answers() -> dict[str, dict]:
            return {path: await _get(server, path) for path in SETTINGS_ROUTES}

        return asyncio.run(answers())


def _settings_data(tag: str) -> str:
    """What the demo settings page's stand-in and tour read beyond the page: each route's answer,
    the demo tenant's invented address, the sentence a write is answered with, and the new sender
    the Gmail filter names. The Gmail mail is not here: the Worker reads it with its own `mailView`
    and adds it as it serves the page (`MAIL_ID`), and with it the reader's own address, which
    the page shows in place of the invented one (`ADDRESS_ID`, ADR-0100)."""
    t = environment(tag).globals["t"]
    data = _data()
    return _island(
        {
            "page": "settings",
            "answers": {
                **settings_answers(tag),
                # What /api/account/mcp answers a digest holding no connection key.
                MCP_ROUTE: {"ok": True, "token": None, "time_zone": demo_values(tag)[TIMEZONE_KEY]},
            },
            "inbox_address": data["inbox_address"],
            "new_sender": data["new_sender"],
            "refusal": t("tour.saves_nothing"),
        }
    )


def gmail_mail() -> dict:
    """The invented Gmail verification mail as the tenant's `newsletters` row would hold it, which
    the Worker reads with its own `mailView` (ADR-0098)."""
    return dict(_data()["gmail_mail"])


def inbox_placeholder() -> str:
    """The demo tenant's invented newsletter address, under `.invalid`: what the page shows when
    the reader has no address yet, and the one text of the Gmail mail the Worker replaces with
    theirs when they have one (ADR-0100)."""
    return _data()["inbox_address"]


def render_tour_settings(page: str, tag: str) -> str:
    """The demo settings page in catalog `tag`: `page`, the settings page the hosted Worker serves
    (`scripts/build_shared_settings.py`), with the tour in it. The stand-in goes in the head, ahead
    of every script of the page, since its capability probe asks `/api/vote` as it is parsed; the
    page's own entry is replaced by the tour's, which imports it; the tour's stylesheet and data
    follow the page's own in the head; the Demo pill sits in the page's label, after its words;
    the site bar's Settings link leaves the tour for the reader's own page; and the page's replay
    entries are dropped, the tour's own and each chapter's."""
    t = environment(tag).globals["t"]
    stub = f'  <script src="{STUB}"></script>\n'
    head = (
        f'  <link rel="stylesheet" href="{STYLESHEET}">\n'
        f'  <script type="application/json" id="{DATA_ID}">{_settings_data(tag)}</script>\n'
    )
    badge = f'<span class="pill tour-badge" data-tour="badge">{escape(t("tour.badge"))}</span>'
    entry = f'<script type="module" src="{SETTINGS_ENTRY}"></script>'
    placements = (
        ("the head's charset", r'<head>\n\s*<meta charset="[^"]+">\n', lambda m: f"{m[0]}{stub}"),
        ("</head>", re.escape("</head>"), lambda m: f"{head}{m[0]}"),
        (
            "the page's entry",
            re.escape(f'<script type="module" src="{SETTINGS_PAGE_ENTRY}"></script>'),
            lambda m: entry,
        ),
        (
            "the page head's label",
            r'(<div class="page-head">\s*<span class="label">[^<]*)(</span>)',
            lambda m: f"{m[1]}{badge}{m[2]}",
        ),
        (
            "the site bar's Settings link",
            r'(<a class="label settings-link" href=")settings(")',
            lambda m: f"{m[1]}{OWN_SETTINGS}{m[2]}",
        ),
    )
    page = _place(page, placements, "settings")
    # The replay entries (settings.html.j2's `data-replay`) are the reader's own page's: a replay
    # from inside the demo makes no sense. Each is the only child of its `actions-line`.
    page, dropped = REPLAY_ENTRY.subn("", page)
    if dropped != REPLAY_ENTRIES:
        raise ValueError(
            f"the settings page has {dropped} replay entries, not {REPLAY_ENTRIES}: "
            "the tour keeps none out"
        )
    return page


def render_tour_digest(tag: str) -> str:
    """The demo digest page in catalog `tag`, as the hosted Worker serves it at `/tour`."""
    with TemporaryDirectory(prefix="cyris-tour-") as unused:
        writer = HtmlDigestWriter(
            Path(unused),
            language=tag,
            links=DemoLinks(),
            list_sources=_held_sources,
            hosted=True,
        )
        page = writer.render(demo_issue(tag))
    article = re.escape(_data()["url_base"])
    page = re.sub(rf'href="{article}[^"]*"', f'href="{INERT}"', page)
    return _dress(page, tag)
