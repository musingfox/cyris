"""The tour's demo pages built into the hosted Worker are the ones the renderers draw (ADR-0093).

`scripts/build_shared_settings.py` writes `workers/app/src/tour.build.json`: each catalog's demo
issue, `HtmlDigestWriter.render`'s page with the tour added by `tour_pages.render_tour_digest`, the
hashes of its inline blocks, and the tour's `/static/` files the settings build does not hold. The
file is committed, and held here to what the script builds now. What the Worker does with it is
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

from cyris.entrypoints import tour_pages
from cyris.entrypoints.tour_pages import ENTRY, STUB, STYLESHEET, TOUR_ISSUE, render_tour_digest
from cyris.entrypoints.triage_server import STATIC_DIR
from cyris.i18n import catalogs

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build", ROOT / "scripts/build_shared_settings.py")
build_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_script)
# The top-level domain RFC 2606 reserves for names that must never resolve.
RESERVED = ".invalid"


@pytest.fixture(scope="module")
def shared() -> dict:
    return build_script.build()


@pytest.fixture(scope="module")
def tour(shared) -> dict:
    return build_script.build_tour({*shared["files"], *shared["fonts"]})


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
        "/static/tour_stub.js",
    }
    assert not set(tour["files"]) & {*shared["files"], *shared["fonts"]}
    for path, file in tour["files"].items():
        assert file["body"] == (STATIC_DIR / Path(path).name).read_text("utf-8"), path
    # What the tour's page script imports from the settings build is served from there.
    assert {"/static/i18n.js", "/static/vendor/messageformat.js"} <= set(shared["files"])


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_the_demo_issue_names_only_reserved_domains() -> None:
    """Every outlet, address and article is made up: an address or a URL is under `.invalid`."""
    data = json.loads(TOUR_ISSUE.read_text("utf-8"))
    named = [
        match
        for text in _strings({k: v for k, v in data.items() if k != "_comment"})
        for match in re.findall(r"[\w.+-]+@[\w.-]+|https?://[^\s\"']+", text)
    ]
    hosts = {urlsplit(name).hostname if "://" in name else name.rsplit("@", 1)[1] for name in named}

    assert hosts and all(host.endswith(RESERVED) for host in hosts), hosts
    assert urlsplit(data["url_base"]).hostname.endswith(RESERVED)


def test_no_link_of_the_demo_issue_leads_to_an_article(tour) -> None:
    base = json.loads(TOUR_ISSUE.read_text("utf-8"))["url_base"]
    for page in tour["pages"].values():
        assert f'href="{base}' not in page["html"]
        assert 'href="#"' in page["html"]


def test_the_demo_page_loads_nothing_from_a_network(tour) -> None:
    loads = re.compile(
        r"<(?:script|link|img)\b[^>]*\b(?:src|href)=\"(?:https?:)?//|url\(\s*[\"']?(?:https?:)?//"
    )
    for tag, page in tour["pages"].items():
        assert loads.findall(page["html"]) == [], tag


def test_the_demo_issues_own_links_lead_nowhere_and_the_site_bars_to_the_site() -> None:
    links = tour_pages.DemoLinks()

    assert links.issue("2026-12-11", "morning") == tour_pages.INERT
    assert links.raw("2026-12-11", "morning") == tour_pages.INERT
    assert links.archive == "/issues"
