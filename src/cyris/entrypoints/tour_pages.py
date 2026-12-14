"""The tour's demo pages, drawn by the product's own renderers from an invented issue (ADR-0093).

The hosted Worker serves them at `/tour` to a reader waiting for their first issue; it runs no
Python, so `scripts/build_shared_settings.py` renders them here, once per UI catalog, into
`workers/app/src/tour.build.json`. The issue is `src/cyris/tour_issue.json`, drawn by
`HtmlDigestWriter.render` as a hosted tenant's page with the reader site's links. The tour is added
to the drawn page here, and only here: its stylesheet, the stand-in for the routes the page calls
(`static/tour_stub.js`) and its one page script (`static/tour_digest.js`), with the catalog file
that script words from, the notice shown when that file fails to load, and the invented next issue
the vote step's explainer replays, as data the script reads (`next_issue` in the demo issue). No
template names the tour, so no issue a run writes carries it (`tests/test_html_digest.py`).

Every link of the issue to an article, and its own issue links, are inert (`#`): the tour says a
demo link opens nothing. The site bar's links stay the reader site's: pressing one leaves the tour.
"""

import json
import re
from datetime import datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

from markupsafe import escape

from cyris.adapters.output.hosted_pages import ReaderSiteLinks
from cyris.adapters.output.html_digest import HtmlDigestWriter, environment
from cyris.domain.models import DigestContent, DigestItem, DigestSection, Lane, SourceConfig
from cyris.entrypoints.triage_server import BROWSER_MESSAGES_URL

TOUR_ISSUE = Path(__file__).resolve().parents[1] / "tour_issue.json"
# What the build adds to the drawn page, each a /static/ file the Worker serves.
STYLESHEET = "/static/tour.css"
STUB = "/static/tour_stub.js"
ENTRY = "/static/tour_digest.js"
# The element the tour's data is in (static/tour.js reads it).
DATA_ID = "tour-data"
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


def _tour_data(tag: str) -> str:
    """What the tour reads of the demo issue beyond the page: the invented next issue its vote
    step's explainer replays. JSON a script element holds and nothing runs, so the page's policy
    needs no hash for it; a `<` is escaped so no text in it can close the element."""
    return _island({"next_issue": _next_issue(tag)})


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
    # Each piece goes in at one anchor of the drawn page, found exactly once, or the build stops: a
    # template change that moved an anchor would otherwise drop the piece without a word.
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
    for name, anchor, dressed in placements:
        found = len(re.findall(anchor, page))
        if found != 1:
            raise ValueError(f"the digest page has {found} {name}, not one: the tour has no place")
        page = re.sub(anchor, dressed, page, count=1)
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
