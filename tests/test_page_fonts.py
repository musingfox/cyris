"""The reader's pages draw in Geist from their own site, in every edition.

No page asks Google Fonts, and each font a page names is one its edition serves: published beside
the pages on Pages, answered by the local server, and answered by the hosted Worker to a page
whose sandbox gives it no origin and so no cookie. The last is only provable in a browser, so the
digest is loaded in headless Chromium from a static site and from the hosted Worker's own router.
"""

import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin

import pytest
from aiohttp.test_utils import TestClient, TestServer

import cyris.entrypoints
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.adapters.output.html_digest import SITE_LINKS, HtmlDigestWriter, SiteLinks
from cyris.domain.interest_graph import InterestGraph
from cyris.domain.models import DigestContent, DigestItem, DigestSection, UsageStats
from cyris.entrypoints.triage_server import TriageServer
from cyris.service_layer.run_digest import _render_site

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from cdp_probe import CDP_SESSION, CHECK_TIMEOUT_S, chromium, require_node  # noqa: E402
from css_computed import find_browser  # noqa: E402

FONT_DIR = Path(cyris.entrypoints.__file__).parent / "static" / "fonts"
FONT_NAMES = {"Geist-Variable.woff2", "GeistMono-Variable.woff2"}
DATE = "2026-04-15"
PERIOD = "evening"
DIGEST = f"/{DATE}-{PERIOD}.html"
PAGES = ("digest", "index", "raw", "interest")


def _content() -> DigestContent:
    item = DigestItem(title="Lead", summary="S", sources=["Src"], urls=["https://x.test"])
    return DigestContent(
        date=DATE,
        period=PERIOD,
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=UsageStats(),
        featured_articles=[DigestSection(heading="F", items=[item])],
    )


def _pages(links: SiteLinks) -> dict[str, str]:
    writer = HtmlDigestWriter(Path("unused"), links=links)
    return {
        "digest": writer.render(_content()),
        "index": writer.render_index([DIGEST[1:]], content=_content()),
        "raw": writer.render_raw(DATE, PERIOD, [], ""),
        "interest": writer.render_interest(
            InterestGraph(nodes=[], edges=[]),
            holds_active=False,
            generated_at=datetime(2026, 4, 15, tzinfo=UTC).isoformat(),
            clock_days=7,
        ),
    }


def _site(links: SiteLinks) -> dict[str, bytes]:
    """The files one run hands its publisher."""
    deps = SimpleNamespace(
        html_writer=HtmlDigestWriter(Path("unused"), links=links),
        site_filenames=list,
        archive_counts=dict,
        archive_starts=None,
    )
    return _render_site(deps, _content(), [], raw_page=False, degraded=False)


def _font_paths(html: str) -> set[str]:
    """The path of each font `html` names, resolved from a page at the site's root."""
    return {urljoin(DIGEST, url) for url in re.findall(r"url\(([^)]+\.woff2)\)", html)}


@pytest.mark.parametrize("links", [SITE_LINKS, READER_SITE_LINKS], ids=["own-site", "hosted"])
@pytest.mark.parametrize("page", PAGES)
def test_a_page_names_both_faces_and_no_google_host(page: str, links: SiteLinks) -> None:
    html = _pages(links)[page]

    assert "fonts.googleapis.com" not in html
    assert "fonts.gstatic.com" not in html
    assert {Path(path).name for path in _font_paths(html)} == FONT_NAMES


@pytest.mark.parametrize("page", PAGES)
def test_the_cloud_publishes_each_font_a_page_names(page: str) -> None:
    site = _site(SITE_LINKS)

    for path in _font_paths(_pages(SITE_LINKS)[page]):
        assert site[path] == (FONT_DIR / Path(path).name).read_bytes()
        # The app Worker sends these to the container, which a page view must never wake
        # (`PROTECTED` in workers/app/src/router.js).
        assert not path.startswith(("/static/", "/api/"))


@pytest.mark.parametrize("page", PAGES)
async def test_the_local_server_answers_each_font_a_page_names(page: str) -> None:
    async with TestClient(TestServer(TriageServer()._app)) as client:
        for path in _font_paths(_pages(SITE_LINKS)[page]):
            response = await client.get(path)
            assert response.status == 200, path
            assert await response.read() == (FONT_DIR / Path(path).name).read_bytes()


@pytest.mark.parametrize("page", PAGES)
def test_the_hosted_worker_holds_each_font_a_page_names_and_no_tenant_stores_one(page: str) -> None:
    """workers/app/test/hosted_shared_settings.test.js asks the Worker for each of these."""
    built = json.loads((ROOT / "workers/app/src/shared_fonts.build.json").read_text())["files"]

    assert _font_paths(_pages(READER_SITE_LINKS)[page]) <= set(built)
    assert not [path for path in _site(READER_SITE_LINKS) if path.endswith(".woff2")]


def _skip_unless_ci(reason: str) -> None:
    """Skipping is right on a machine without a browser, and wrong in CI."""
    assert not os.environ.get("CI"), f"CI must provide Chromium, Node and Bun: {reason}"
    pytest.skip(reason)


LOAD = """
const job = JSON.parse(process.env.PROBE_JOB);
const requested = [];
socket.addEventListener('message', (event) => {
  const message = JSON.parse(event.data);
  if (message.method === 'Network.requestWillBeSent') requested.push(message.params.request.url);
});
await call('Page.enable');
await call('Network.enable');
await call('Page.navigate', { url: job.url });
await settled(`location.href === ${JSON.stringify(job.url)}`);
const faces = await evaluate(
  "document.fonts.ready.then(() => [...document.fonts].map((f) => [f.family, f.status]))");
const origin = await evaluate('self.origin');
process.stdout.write(JSON.stringify({ faces, origin, requested }));
socket.close();
"""


def _load(url: str) -> dict:
    """What Chromium, with web fonts on, says of the page at `url` once its fonts settle."""
    try:
        browser = find_browser(None)
        require_node()
    except SystemExit as missing:
        _skip_unless_ci(f"no browser to load a page in ({missing})")
    with chromium(browser, web_fonts=True) as socket_url:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", CDP_SESSION + LOAD],
            env={**os.environ, "CDP_WS": socket_url, "PROBE_JOB": json.dumps({"url": url})},
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
        )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _assert_drawn_in_geist(seen: dict, base: str, mono: str = "loaded") -> None:
    """`mono` is "unloaded" on a page that draws no data text: a browser fetches no unused face."""
    faces = {family.strip("\"'"): status for family, status in seen["faces"]}
    assert faces == {"Geist": "loaded", "Geist Mono": mono}
    assert [url for url in seen["requested"] if not url.startswith((base, "data:", "about:"))] == []


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def test_chromium_draws_a_published_digest_in_geist(tmp_path: Path) -> None:
    for path, data in _site(SITE_LINKS).items():
        file = tmp_path / path.lstrip("/")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    handler = functools.partial(_Quiet, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            seen = _load(base + DIGEST)
        finally:
            server.shutdown()

    _assert_drawn_in_geist(seen, base)


# The hosted Worker's own router over one stored digest. Only a navigation is given the session's
# cookie: a browser sends none with what a sandboxed page, or a page opened signed out, asks for.
HOSTED_SERVER = """
// What only workerd provides, for the classes the router's imports extend and this never builds.
Bun.plugin({ name: "workerd", setup: (build) => build.module("cloudflare:workers", () => ({
  loader: "object",
  exports: { DurableObject: class {}, WorkerEntrypoint: class {}, env: {} } })) });
const { handleHostedRequest } = await import("./src/hosted_router.js");
const { serveTenantPage } = await import("./src/hosted_pages.js");
const { SESSION_COOKIE } = await import("./src/hosted_session.js");
const row = { path: process.env.PAGE_PATH, body: await Bun.file(process.env.PAGE_FILE).text() };
const db = { query: async () => ({ rows: [row] }) };
const site = {
  typeScale: { current: async () => 1 },
  theme: { current: async () => "system" },
  injectStyle: (response) => response,
  markTheme: (response) => response,
};
const deps = {
  session: async () => ({ tenant_id: "alpha", status: "active", email: "ana@example.com" }),
  voteToken: async () => "vote-token",
  feedback: (response) => response,
  account: {},
  page: (request, tenant, rest, voteToken) =>
    serveTenantPage(request, { tenant, rest, db, deps: site, voteToken }),
};
const server = Bun.serve({ hostname: "127.0.0.1", port: 0, fetch(request) {
  const { pathname } = new URL(request.url);
  const headers = new Headers(request.headers);
  if (pathname === "/") headers.set("Cookie", SESSION_COOKIE + "=" + "A".repeat(43));
  const sent = new Request(request, { headers });
  return handleHostedRequest(sent, { CYRIS_STORE_HOSTED_READER_HOST: "127.0.0.1" }, deps);
} });
console.log(server.port);
"""


@contextlib.contextmanager
def _hosted_worker(page: Path) -> Iterator[str]:
    if shutil.which("bun") is None or not (ROOT / "workers/rss/node_modules").exists():
        _skip_unless_ci("bun, with the packages `scripts/check.sh deps` installs")
    process = subprocess.Popen(
        ["bun", "-e", HOSTED_SERVER],
        cwd=ROOT / "workers/app",
        env={**os.environ, "PAGE_PATH": DIGEST, "PAGE_FILE": str(page)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        port = process.stdout.readline().strip()
        assert port, "the hosted router did not start"
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=30)
        process.stdout.close()


def test_chromium_draws_the_hosted_pages_in_geist(tmp_path: Path) -> None:
    page = tmp_path / "digest.html"
    page.write_text(_pages(READER_SITE_LINKS)["digest"], encoding="utf-8")

    with _hosted_worker(page) as base:
        digest = _load(f"{base}/")
        account = _load(f"{base}/account/confirm")

    assert digest["origin"] == "null"
    _assert_drawn_in_geist(digest, base)
    _assert_drawn_in_geist(account, base, mono="unloaded")
