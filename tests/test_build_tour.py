"""The tour's demo pages built into the hosted Worker are the ones the renderers draw (ADR-0093).

`scripts/build_shared_settings.py` writes `workers/app/src/tour.build.json`: each catalog's demo
issue, `HtmlDigestWriter.render`'s page with the tour added by `tour_pages.render_tour_digest`, and
its demo settings page, the settings page the same script builds with the tour added by
`tour_pages.render_tour_settings` and the answers `TriageServer` makes for its routes; the hashes of
each page's inline blocks; the invented Gmail mail the Worker reads with its `mailView`
(ADR-0098); the invented address the Worker replaces with the reader's own (ADR-0100); and the
tour's `/static/` files the settings build does not hold. The file is
committed, and held here to what the script builds now. What the Worker does with it is
`workers/app/test/hosted_tour.test.js`'s.
"""

import base64
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from cyris.adapters.output.html_digest import environment
from cyris.entrypoints import tour_pages
from cyris.entrypoints.tour_pages import (
    DATA_ID,
    ENTRY,
    SETTINGS_ENTRY,
    SETTINGS_PAGE_ENTRY,
    STUB,
    STYLESHEET,
    TOUR_ISSUE,
    render_tour_digest,
    render_tour_settings,
)
from cyris.entrypoints.triage_server import STATIC_DIR
from cyris.i18n import catalogs

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build", ROOT / "scripts/build_shared_settings.py")
build_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_script)
# The top-level domain RFC 2606 reserves for names that must never resolve.
RESERVED = ".invalid"
# The one exception (ADR-0098): the Gmail verification mail's sender and link, in Gmail's own shape
# so the Inbox draws its Confirmation link, and nothing else.
HINTS = json.loads((ROOT / "workers/app/src/hosted_inbox_hints.json").read_text("utf-8"))
CASES = json.loads((ROOT / "workers/app/test/shared_settings_cases.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def shared() -> dict:
    return build_script.build()


@pytest.fixture(scope="module")
def tour(shared) -> dict:
    return build_script.build_tour(
        {*shared["files"], *shared["fonts"]},
        {tag: page["html"] for tag, page in shared["pages"].items()},
    )


def _island(html: str, element: str = DATA_ID) -> dict:
    """What the page's `<script type="application/json" id=element>` holds."""
    found = re.search(rf'<script type="application/json" id="{element}">(.*?)</script>', html)
    return json.loads(found[1])


def _hash(text: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def test_the_committed_tour_build_is_what_the_build_makes(tmp_path) -> None:
    """The Worker and vitest import the committed file, never a fresh build, so a template,
    `static/`, catalog or demo issue change committed without it reaches neither."""
    out = tmp_path / "built.json"

    assert build_script.main(["--out", str(out)]) == 0
    fresh = tmp_path / build_script.TOUR_OUT.name
    assert build_script.TOUR_OUT == ROOT / "workers/app/src/tour.build.json"
    assert fresh.read_text("utf-8") == build_script.TOUR_OUT.read_text("utf-8"), (
        f"{build_script.TOUR_OUT.relative_to(ROOT)} is stale: run "
        "`uv run python scripts/build_shared_settings.py` and commit the files it writes"
    )


def test_every_catalog_has_a_demo_digest_page(tour) -> None:
    assert set(tour["pages"]) == set(catalogs())
    for tag, page in tour["pages"].items():
        html = page["html"]
        assert html == render_tour_digest(tag)
        assert re.search(r"<html\b[^>]*>", html).group() == f'<html lang="{tag}">'
        assert f'<meta name="i18n-catalog" content="/static/i18n/{tag}.json">' in html
        assert page["script_hashes"] == [
            _hash(block) for block in re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        ]
        assert page["style_hashes"] == [
            _hash(block) for block in re.findall(r"<style>(.*?)</style>", html, re.DOTALL)
        ]


def test_the_stand_in_runs_before_any_script_of_the_page(tour) -> None:
    """The page's capability probe asks `/api/vote` as it is parsed: the stand-in must be in place
    before, and only a classic script in the head is."""
    for page in tour["pages"].values():
        html = page["html"]
        stub = html.index(f'<script src="{STUB}"></script>')
        assert stub < html.index("</head>")
        assert stub < html.index("<script>")
        assert html.count(f'<script type="module" src="{ENTRY}"></script>') == 1
        assert html.count(f'<link rel="stylesheet" href="{STYLESHEET}">') == 1


def test_the_demo_page_carries_the_notice_for_its_words_failing_to_load(tour) -> None:
    for page in tour["pages"].values():
        assert '<p class="notice err" id="i18n-failed" role="alert" hidden>' in page["html"]


def test_the_tours_files_are_the_static_files_only_its_pages_load(shared, tour) -> None:
    assert set(tour["files"]) == {
        "/static/tour.css",
        "/static/tour.js",
        "/static/tour_digest.js",
        "/static/tour_route.js",
        "/static/tour_settings.js",
        "/static/tour_stub.js",
    }
    assert not set(tour["files"]) & {*shared["files"], *shared["fonts"]}
    for path, file in tour["files"].items():
        assert file["body"] == (STATIC_DIR / Path(path).name).read_text("utf-8"), path
    # What the tour's page scripts import from the settings build is served from there.
    assert {
        "/static/i18n.js",
        "/static/settings.js",
        "/static/vendor/messageformat.js",
    } <= set(shared["files"])


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _named(value) -> list[str]:
    """Every address and URL written in `value`'s strings, without a sentence's stop after it."""
    return [
        match.rstrip(".,;:")
        for text in _strings(value)
        for match in re.findall(r"[\w.+-]+@[\w.-]+|https?://[^\s\"']+", text)
    ]


def _gmail_link(text: str) -> str:
    """The Gmail verification mail's one link, which the narrowed check below exempts."""
    return re.search(r"https://\S+", text)[0]


def test_the_demo_issue_names_only_reserved_domains_but_the_gmail_mails_two() -> None:
    """Every outlet, address and article is made up: an address or a URL is under `.invalid`, but
    the Gmail verification mail's sender and its one link, which are Gmail's own shape (ADR-0098)
    and are exempt by value, not by where they are."""
    data = json.loads(TOUR_ISSUE.read_text("utf-8"))
    mail = data["gmail_mail"]
    exempt = {mail["sender"], _gmail_link(mail["text"])}
    named = _named({k: v for k, v in data.items() if k != "_comment"})
    hosts = {
        urlsplit(name).hostname if "://" in name else name.rsplit("@", 1)[1]
        for name in named
        if name not in exempt
    }

    assert hosts and all(host.endswith(RESERVED) for host in hosts), hosts
    assert urlsplit(data["url_base"]).hostname.endswith(RESERVED)
    # The exempt two are what `mailView` takes for Gmail's verification: its sender, and an https
    # link on its host with its path hint, and the link appears once in the mail.
    link = urlsplit(_gmail_link(mail["text"]))
    assert mail["sender"] == HINTS["gmail_forwarding"]["sender"]
    assert link.scheme == "https"
    assert link.hostname == HINTS["gmail_forwarding"]["host"] or link.hostname.endswith(
        "." + HINTS["gmail_forwarding"]["host"]
    )
    assert HINTS["gmail_forwarding"]["path_hint"] in link.path
    assert mail["text"].count("https://") == 1
    # No other place names them: the mail alone is the exception.
    elsewhere = _named({k: v for k, v in data.items() if k not in ("_comment", "gmail_mail")})
    assert not set(elsewhere) & exempt


@pytest.mark.parametrize("tag", sorted(json.loads(TOUR_ISSUE.read_text("utf-8"))["issues"]))
def test_the_demo_issue_puts_each_article_in_the_layer_its_sources_lane_makes(tag) -> None:
    """The layer rule (domain/layers.py, ADR-0023): a read or follow source's article is a Features
    row, and a Topics card or a Brief is made only of skim articles (the skim lane's clustering,
    service_layer/digest_pipeline.py). The issue's source count is what a run counts, every source
    an article of it came from, the new sender's newsletter among them."""
    data = json.loads(TOUR_ISSUE.read_text("utf-8"))
    issue = data["issues"][tag]
    lane = {source["name"]: source["lane"] for source in issue["sources"]}
    featured = [*issue["featured"], *issue["followed"]]
    news = [*(m for topic in issue["topics"] for m in topic["members"]), *issue["headlines"]]

    assert {a["source"] for a in featured} - {data["new_sender"]} <= {
        name for name, held in lane.items() if held in ("read", "follow")
    }
    assert all(lane.get(a["source"]) == "skim" for a in news), [a["slug"] for a in news]
    # A Topics card gathers one story from several outlets: none lists one source twice.
    for topic in issue["topics"]:
        sources = [m["source"] for m in topic["members"]]
        assert len(set(sources)) == len(sources), topic["heading"]
    assert data["sources_processed"] == len({a["source"] for a in [*featured, *news]})


def test_the_gmail_mail_holds_no_code_so_the_inbox_puts_its_link_first() -> None:
    """The Inbox shows a mail's Confirmation link only when it holds no code (static/inbox.js): the
    mail's text and subject have no run of six to ten digits, as `mailView`'s CODE reads one."""
    mail = json.loads(TOUR_ISSUE.read_text("utf-8"))["gmail_mail"]
    for text in (mail["subject"], re.sub(r"https?://\S+", " ", mail["text"])):
        assert not re.search(r"(?<!\d)\d{6,10}(?!\d)", text), text


def test_no_link_of_the_demo_issue_leads_to_an_article(tour) -> None:
    base = json.loads(TOUR_ISSUE.read_text("utf-8"))["url_base"]
    for page in tour["pages"].values():
        assert f'href="{base}' not in page["html"]
        assert 'href="#"' in page["html"]


def test_the_demo_page_loads_nothing_from_a_network(tour) -> None:
    loads = re.compile(
        r"<(?:script|link|img)\b[^>]*\b(?:src|href)=\"(?:https?:)?//|url\(\s*[\"']?(?:https?:)?//"
    )
    for tag, page in [*tour["pages"].items(), *tour["settings_pages"].items()]:
        assert loads.findall(page["html"]) == [], tag


def test_the_inbox_placeholder_is_the_one_invented_address_the_worker_swaps(tour) -> None:
    """ADR-0100: the build holds the demo's invented address, under `.invalid`, and never the
    reader's; the Worker puts the reader's own in its place in the Gmail mail as it serves the
    page, and that placeholder is the only text of the build it replaces."""
    data = json.loads(TOUR_ISSUE.read_text("utf-8"))
    placeholder = tour["inbox_placeholder"]
    mail = tour["gmail_mail"]

    assert placeholder == data["inbox_address"] == tour_pages.inbox_placeholder()
    assert placeholder.rsplit("@", 1)[1].endswith(RESERVED)
    # The mail names it once, as the address Gmail forwards to; the Gmail account it names, in
    # the subject and the text, is not it and stays.
    assert mail["text"].count(placeholder) == 1
    assert placeholder not in mail["subject"]
    assert data["reader_email"] in mail["subject"]
    # Each demo settings page carries it as the build's data: what it shows a reader with none.
    for tag, page in tour["settings_pages"].items():
        assert _island(page["html"])["inbox_address"] == placeholder, tag
    # The Worker replaces it and nothing else: its one other replacement escapes a `<` in the JSON
    # it writes into the page.
    worker = (ROOT / "workers/app/src/hosted_tour.js").read_text("utf-8")
    swaps = re.findall(r"\.replaceAll\(([^,]+),", worker)
    assert set(swaps) == {'"<"', "TOUR.inbox_placeholder"}, swaps


def test_every_catalog_has_a_demo_settings_page(shared, tour) -> None:
    assert set(tour["settings_pages"]) == set(catalogs())
    for tag, page in tour["settings_pages"].items():
        html = page["html"]
        assert html == render_tour_settings(shared["pages"][tag]["html"], tag)
        assert re.search(r"<html\b[^>]*>", html).group() == f'<html lang="{tag}">'
        assert f'<meta name="i18n-catalog" content="/static/i18n/{tag}.json">' in html
        assert '<p class="notice err" id="i18n-failed" role="alert" hidden>' in html
        assert page["script_hashes"] == [
            _hash(block) for block in re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        ]
        assert page["style_hashes"] == [
            _hash(block) for block in re.findall(r"<style>(.*?)</style>", html, re.DOTALL)
        ]
        demo = environment(tag).globals["t"]("tour.badge")
        assert f'<span class="pill tour-badge" data-tour="badge">{demo}</span>' in html
        assert _island(html)["page"] == "settings"
        assert _island(html)["refusal"] == environment(tag).globals["t"]("tour.saves_nothing")
    # The Gmail mail goes in as the Worker serves the page, read by its own mailView.
    assert tour["gmail_mail"] == json.loads(TOUR_ISSUE.read_text("utf-8"))["gmail_mail"]


def test_the_demo_settings_page_is_the_built_page_but_its_entry(shared, tour) -> None:
    """The settings page the hosted Worker serves at /settings, with the tour's pieces in and the
    page's own entry replaced by the tour's, which imports it; the site bar's Settings link goes
    to the reader's own page; its replay entries are left out; nothing else of the page changes."""
    for tag, page in tour["settings_pages"].items():
        html = page["html"]
        built = shared["pages"][tag]["html"]
        assert f'<script type="module" src="{SETTINGS_PAGE_ENTRY}">' not in html
        assert html.count(f'<script type="module" src="{SETTINGS_ENTRY}"></script>') == 1
        undressed = re.sub(
            rf'  <script src="{STUB}"></script>\n'
            rf'|  <link rel="stylesheet" href="{STYLESHEET}">\n'
            rf'|  <script type="application/json" id="{DATA_ID}">.*?</script>\n'
            r'|<span class="pill tour-badge" data-tour="badge">[^<]*</span>',
            "",
            html,
        )
        # The hosted page's replay entries are left out of the demo: a replay from inside it makes
        # no sense (tests/test_build_shared_settings.py holds that none is left).
        undressed = undressed.replace(SETTINGS_ENTRY, SETTINGS_PAGE_ENTRY).replace(
            'class="label settings-link" href="/settings"',
            'class="label settings-link" href="settings"',
        )
        assert undressed == tour_pages.REPLAY_ENTRY.sub("", built), tag
        # The inline blocks are the page's own, so the Worker's policy for the page holds.
        assert page["script_hashes"] == shared["pages"][tag]["script_hashes"]
        assert page["style_hashes"] == shared["pages"][tag]["style_hashes"]
    entry = (STATIC_DIR / Path(SETTINGS_ENTRY).name).read_text("utf-8")
    imports = re.findall(r"""^import\b[^;]*?["'](\./[^"']+)["']""", entry, re.MULTILINE)
    assert imports == ["./settings.js", "./tour.js"]


def test_the_stand_in_runs_before_any_script_of_the_demo_settings_page(tour) -> None:
    """The settings page's capability probe asks `/api/vote` as it is parsed: the stand-in is a
    classic script in the head, ahead of every other script, then the page's one module entry."""
    for page in tour["settings_pages"].values():
        html = page["html"]
        scripts = [m.start() for m in re.finditer(r"<script\b", html)]
        stub = html.index(f'<script src="{STUB}"></script>')
        assert stub == scripts[0] < html.index("</head>")
        assert len(re.findall(r'<script type="module"', html)) == 1
        assert html.count(f'<link rel="stylesheet" href="{STYLESHEET}">') == 1
        # The tour's sheet comes after the page's own, so its rules win a tie.
        assert html.index(STYLESHEET) > html.index('href="/static/style.css"')


def test_the_demo_settings_answers_are_triage_servers_with_the_hosted_locks(tour) -> None:
    """Each route the demo settings page reads is answered from what `TriageServer`'s own handler
    answers, with the keys the hosted Worker locks (`tenantLocks`, held to the shared cases) over
    the demo tenant: its sources as the issue names them and the new sender's source still new."""
    hosted = {key: lock["reason"] for key, lock in CASES["editions"]["hosted"]["locked"].items()}
    assert tour_pages.hosted_locks() == hosted
    for tag, page in tour["settings_pages"].items():
        answers = _island(page["html"])["answers"]
        assert {path: answers[path] for path in tour_pages.SETTINGS_ROUTES} == (
            tour_pages.settings_answers(tag)
        )
        settings = answers["/api/settings"]
        assert settings["locked"] == CASES["editions"]["hosted"]["locked"]
        assert settings["missing"] == []
        assert settings["values"]["digest.output_language"] == tag
        assert settings["writable"] is True
        # Built with no key in the environment: no provider reads as set up by the build machine.
        assert [p["name"] for p in settings["providers"] if p["configured"]] == ["none"]
        sources = {s["name"]: s for s in answers["/api/sources"]["sources"]}
        new = json.loads(TOUR_ISSUE.read_text("utf-8"))["new_sender"]
        assert sources[new]["review"] == "new"
        assert sources[new]["type"] == "newsletter"
        assert answers["/api/topics"]["topics"] == []
        assert answers[tour_pages.MCP_ROUTE]["token"] is None


def test_the_readers_own_settings_page_never_names_the_tour(shared) -> None:
    """The tour is added to the demo settings page by the build alone: the page the Worker serves
    at /settings, and the wizard, carry none of it."""
    for tag in catalogs():
        for page in (shared["pages"][tag]["html"], shared["onboarding"][tag]["html"]):
            assert "/static/tour" not in page, tag
            assert 'id="tour-data"' not in page, tag
