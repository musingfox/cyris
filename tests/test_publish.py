"""Tests for the Cloudflare Pages publish step."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from fakes import ModuleStandIn

from cyris.adapters.output import pages_deploy
from cyris.adapters.output import publish as publish_mod
from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.adapters.output.pages_deploy import DeploymentRecord, PagesDeployError
from cyris.adapters.output.publish import page_serves, publish_site
from cyris.domain.models import DigestContent
from cyris.service_layer import vote_order

pytestmark = pytest.mark.unit

SLUG = "2026-08-20-morning"
LANDED = DeploymentRecord("dep-1", "https://ab12.cyris-digest.pages.dev", "deploy", "success")
LIVE_PAGE = (
    '<html><head><title>CYRIS // 8/20 0800</title><meta name="cyris-issue" content="'
    + SLUG
    + '"></head></html>'
)
# A missing page is served as the Archive index — HTTP 200, and its body even
# lists other digests' dates and links. Only the issue receipt tells them apart.
ARCHIVE_PAGE = (
    "<html><head><title>CYRIS // Archive</title></head>"
    f'<body>2026-08-20 <a href="{SLUG}.html">8/20</a></body></html>'
)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(publish_mod.time, "sleep", lambda _s: None)


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")


class _Manifest:
    """An empty manifest, so `publish_site` reads no live index before it deploys."""

    def __init__(self) -> None:
        self.saved: dict[str, str] | None = None

    def load(self) -> dict[str, str]:
        return {}

    def save(self, manifest: dict[str, str]) -> None:
        self.saved = manifest


class _Receipts:
    def exists(self, _project: str) -> bool:
        return False

    def record(self, _project: str) -> None:
        pass


def _publish(project: str = "cyris-digest") -> bool:
    return publish_site({"/x.html": b"x"}, SLUG, _Manifest(), project, _Receipts())


def _fake_deploy(monkeypatch, *, fails=False, fail_first=0, records=(LANDED,)):
    """Stub the direct-upload client. `records` are the deployments it reports, in
    turn; the last one repeats."""
    runs = []

    def deploy_manifest(_self, _new_files, _manifest, recover, branch="main"):
        runs.append(branch)
        if fails or len(runs) <= fail_first:
            raise publish_mod.PagesDeployError("boom")
        return records[min(len(runs) - fail_first, len(records)) - 1], {"/x.html": "h"}

    monkeypatch.setattr(publish_mod.PagesClient, "deploy_manifest", deploy_manifest)
    monkeypatch.setattr(publish_mod.PagesClient, "has_deployments", lambda _self: False)
    return runs


def _fake_get(monkeypatch, *pages):
    """Serve each page body in turn; the last one repeats."""
    calls = []

    def get(url, **_kwargs):
        calls.append(1)
        body = pages[min(len(calls), len(pages)) - 1]
        return httpx.Response(200, text=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(publish_mod.httpx, "get", get)
    return calls


def test_the_create_stage_is_logged_even_when_cloudflare_reports_none(monkeypatch, caplog):
    blank = DeploymentRecord("dep-2", None, None, None)
    _fake_deploy(monkeypatch, records=(blank,))
    monkeypatch.setattr(publish_mod.PagesClient, "get_deployment", lambda _self, _id: blank)
    _fake_get(monkeypatch, LIVE_PAGE)

    def real_request(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("reached the real Cloudflare API")

    monkeypatch.setattr(pages_deploy.httpx, "Client", real_request)

    with caplog.at_level("INFO"):
        _publish()

    infos = [r.message for r in caplog.records if r.levelname == "INFO"]
    assert any("dep-2" in m and "None" in m for m in infos)


def test_live_page_confirms_the_deploy(monkeypatch):
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, LIVE_PAGE)

    assert _publish() is True


def test_a_landed_deployment_without_a_live_page_is_not_published(monkeypatch):
    """Cloudflare saying `success` is not the page being served, and the 404
    fallback answers 200 — that silently dropped the Discord link on 2026-08-18
    evening and 2026-08-20 morning. The alias serving the page's own receipt is what
    makes the digest count as published."""
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, ARCHIVE_PAGE)

    assert _publish() is False


def test_a_deployed_page_is_polled_not_redeployed(monkeypatch):
    """On 2026-09-24 three deployments each reached `success` within 2s, and each was
    followed by a fresh one because its page had not propagated yet. Redeploying the
    same files cannot make an edge serve them sooner."""
    runs = _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, *([ARCHIVE_PAGE] * (publish_mod.VERIFY_POLLS - 1)), LIVE_PAGE)
    slept = []
    monkeypatch.setattr(publish_mod.time, "sleep", slept.append)

    assert _publish() is True
    assert len(runs) == 1
    assert sum(slept) == 120, "the verify window is two minutes of waiting"


def _sleep_after_seconds(source: str) -> int:
    match = re.search(r"RUN_INACTIVITY_TIMEOUT_MS\s*=\s*([\d_]+);", source)
    assert match, (
        "RUN_INACTIVITY_TIMEOUT_MS is not a literal this test can read; pin the budget against it"
    )
    return int(match.group(1).replace("_", "")) // 1000


def test_the_sleep_after_parser_fails_rather_than_skipping():
    with pytest.raises(AssertionError, match="RUN_INACTIVITY_TIMEOUT_MS"):
        _sleep_after_seconds("const RUN_INACTIVITY_TIMEOUT_MS = TIMEOUT;")


def test_the_publish_time_budget_fits_inside_the_containers_sleep_after():
    """On 2026-09-24 the verify window was the only thing named; the deploy
    timeouts around it could add up to minutes past the container's clock."""
    p, d = publish_mod, pages_deploy
    # The verify window is two minutes of sleeps; the stage wait is half a minute.
    assert (p.VERIFY_POLLS - 1) * p.VERIFY_INTERVAL_SECONDS == 120
    assert sum(p.STAGE_WAITS_SECONDS) == 30
    # The worst prefix (first-publish probe, or the live-index read), one attempt
    # and one verdict read always fit, so the budget never skips the first try.
    prefix = max(
        2 * d.TIMEOUT_SECONDS,
        p.LIVE_INDEX_POLLS * p.VERIFY_TIMEOUT_SECONDS
        + (p.LIVE_INDEX_POLLS - 1) * p.VERIFY_INTERVAL_SECONDS,
    )
    first_try = d.DEPLOY_WORST_CASE_SECONDS + p.STAGE_WAITS_SECONDS[0] + d.TIMEOUT_SECONDS
    assert prefix + first_try <= p.PUBLISH_BUDGET_SECONDS
    index_js = Path(__file__).parents[1] / "workers" / "app" / "src" / "index.js"
    sleep_after = _sleep_after_seconds(index_js.read_text())
    assert sleep_after == 900
    assert (
        sleep_after
        >= vote_order.CLEF_PASS_SECONDS + p.PUBLISH_BUDGET_SECONDS + p.RUN_RESERVE_SECONDS
    )


def test_verification_tolerates_propagation_delay(monkeypatch):
    _fake_deploy(monkeypatch)
    calls = _fake_get(monkeypatch, ARCHIVE_PAGE, LIVE_PAGE)

    assert _publish() is True
    assert len(calls) == 2


def test_a_page_that_never_goes_live_is_not_redeployed(monkeypatch):
    """The alias decides the return and nothing else: a landed deployment is not
    redeployed because its page is slow to show."""
    runs = _fake_deploy(monkeypatch)
    calls = _fake_get(monkeypatch, ARCHIVE_PAGE)

    assert _publish() is False
    assert len(runs) == 1
    assert len(calls) == publish_mod.VERIFY_POLLS == 25


def test_a_refused_deployment_is_retried(monkeypatch):
    runs = _fake_deploy(monkeypatch, fail_first=1)
    _fake_get(monkeypatch, LIVE_PAGE)

    assert _publish() is True
    assert len(runs) == 2


FAILED = DeploymentRecord("dep-1", None, "deploy", "failure")


def test_a_deployment_cloudflare_reports_failed_is_deployed_again(monkeypatch):
    runs = _fake_deploy(monkeypatch, records=(FAILED, LANDED))
    _fake_get(monkeypatch, LIVE_PAGE)

    assert _publish() is True
    assert len(runs) == 2


def test_failed_deployment_retries_are_bounded(monkeypatch):
    runs = _fake_deploy(monkeypatch, records=(FAILED,))
    _fake_get(monkeypatch, LIVE_PAGE)

    assert _publish() is False
    assert len(runs) == publish_mod.DEPLOY_ATTEMPTS


def test_a_deployment_with_no_verdict_and_no_live_page_is_not_redeployed(monkeypatch):
    queued = DeploymentRecord("dep-1", None, "queued", "active")
    runs = _fake_deploy(monkeypatch, records=(queued,))
    monkeypatch.setattr(publish_mod.PagesClient, "get_deployment", lambda _self, _id: queued)
    _fake_get(monkeypatch, ARCHIVE_PAGE)

    assert _publish() is False
    assert len(runs) == 1


def test_refused_deployment_retries_are_bounded(monkeypatch):
    runs = _fake_deploy(monkeypatch, fails=True)

    assert _publish() is False
    assert len(runs) == publish_mod.DEPLOY_ATTEMPTS


def test_a_refused_deployment_skips_verification(monkeypatch):
    _fake_deploy(monkeypatch, fails=True)

    def explode(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("should not verify a deploy that never ran")

    monkeypatch.setattr(publish_mod.httpx, "get", explode)

    assert _publish() is False


def test_a_deployment_cloudflare_reports_failed_skips_verification(monkeypatch):
    _fake_deploy(monkeypatch, records=(FAILED,))

    def explode(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("should not verify a deployment Cloudflare says failed")

    monkeypatch.setattr(publish_mod.httpx, "get", explode)

    assert _publish() is False


def test_slow_refusals_are_not_retried_past_the_publish_budget(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(publish_mod, "_clock", lambda: now[0])
    runs = []

    def deploy_manifest(_self, _new_files, _manifest, recover, branch="main"):
        runs.append(branch)
        now[0] += 100
        raise publish_mod.PagesDeployError("timed out")

    monkeypatch.setattr(publish_mod.PagesClient, "deploy_manifest", deploy_manifest)
    monkeypatch.setattr(publish_mod.PagesClient, "has_deployments", lambda _self: False)

    assert _publish() is False
    assert len(runs) == 1
    assert now[0] <= publish_mod.PUBLISH_BUDGET_SECONDS


def test_unreachable_page_is_a_failure(monkeypatch):
    _fake_deploy(monkeypatch)

    def get(*_args, **_kwargs):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(publish_mod.httpx, "get", get)

    assert _publish() is False


def test_missing_project_name_short_circuits(monkeypatch):
    def explode(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("should not call the API without a project name")

    monkeypatch.setattr(publish_mod.PagesClient, "deploy_manifest", explode)

    assert _publish("") is False


def test_missing_credentials_fail_rather_than_calling_the_api(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)

    def explode(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("should not call the API without a token")

    monkeypatch.setattr(publish_mod.PagesClient, "deploy_manifest", explode)

    assert _publish() is False


def _rendered(content: DigestContent) -> str:
    return HtmlDigestWriter(Path("unused")).render(content)


def _issue(period: str) -> DigestContent:
    return DigestContent(
        date="2026-08-20",
        period=period,
        started_at=datetime(2026, 8, 20, 8, 5, tzinfo=timezone(timedelta(hours=8))),
        sources_processed=1,
        articles_received=1,
        articles_included=1,
    )


def test_the_rendered_digest_page_is_its_own_receipt(monkeypatch):
    """The live check reads what the digest template writes, not a fixture of it: on
    2026-11-17 the title stopped holding the date, and every publish failed its check."""
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, _rendered(_issue("morning")))

    assert _publish() is True


def test_another_issue_of_the_same_day_is_not_the_receipt(monkeypatch):
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, _rendered(_issue("evening")))

    assert _publish() is False


def test_the_rendered_archive_is_not_the_receipt(monkeypatch, tmp_path):
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, HtmlDigestWriter(tmp_path).render_index([f"{SLUG}.html"]))

    assert _publish() is False


def test_a_rendered_digest_page_without_its_receipt_is_refused(monkeypatch):
    page = _rendered(_issue("morning"))
    stripped = re.sub(r'<meta name="cyris-issue"[^>]*>', "", page)
    assert stripped != page
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, stripped)

    assert _publish() is False


def test_a_page_published_before_the_receipt_passes_by_the_date_in_its_title(monkeypatch):
    """`scripts/prune_archive.py` verifies the newest issue's page without redeploying it,
    so that page can be one an earlier release rendered, titled by its date."""
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, "<html><head><title>CYRIS // 2026-08-20 · 早報</title></head></html>")

    assert _publish() is True


def test_a_page_of_another_day_from_before_the_receipt_is_refused(monkeypatch):
    _fake_deploy(monkeypatch)
    _fake_get(monkeypatch, "<html><head><title>CYRIS // 2026-08-19 · 晚報</title></head></html>")

    assert _publish() is False


# The four reads of the live Pages origin, each given a page that satisfies it.
_ARCHIVE_READS = {
    "_fetch_live_index": lambda: publish_mod._fetch_live_index("proj") is not None,
    "_fetch_live": lambda: publish_mod._fetch_live("proj", "/2026-08-20-morning.html"),
    "page_serves": lambda: publish_mod.page_serves("proj", "/index.html", LIVE_PAGE.encode()),
    "_page_is_live": lambda: publish_mod._page_is_live("proj", SLUG, publish_mod._Deadline(60)),
}


def _record_headers(monkeypatch) -> list[httpx.Headers]:
    sent: list[httpx.Headers] = []

    def get(url, **kwargs):
        sent.append(httpx.Headers(kwargs.get("headers")))
        return httpx.Response(200, content=LIVE_PAGE.encode(), request=httpx.Request("GET", url))

    monkeypatch.setattr(publish_mod.httpx, "get", get)
    return sent


@pytest.mark.parametrize("read", sorted(_ARCHIVE_READS))
def test_every_read_of_the_pages_origin_sends_the_archive_token(monkeypatch, read):
    """Behind Access, the origin admits only this token; a read without it gets the login page."""
    monkeypatch.setenv("CYRIS_ARCHIVE_ACCESS_CLIENT_ID", "archive-id")
    monkeypatch.setenv("CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET", "archive-secret")
    sent = _record_headers(monkeypatch)

    assert _ARCHIVE_READS[read]()
    assert sent
    for headers in sent:
        assert headers["CF-Access-Client-Id"] == "archive-id"
        assert headers["CF-Access-Client-Secret"] == "archive-secret"


@pytest.mark.parametrize("read", sorted(_ARCHIVE_READS))
@pytest.mark.parametrize(
    "token",
    [
        {},
        {"CYRIS_ARCHIVE_ACCESS_CLIENT_ID": "archive-id"},
        {"CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET": "archive-secret"},
    ],
    ids=["unset", "id-only", "secret-only"],
)
def test_a_read_sends_no_access_header_without_the_whole_token(monkeypatch, read, token):
    for name in publish_mod.ARCHIVE_ACCESS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in token.items():
        monkeypatch.setenv(name, value)
    sent = _record_headers(monkeypatch)

    assert _ARCHIVE_READS[read]()
    assert sent
    for headers in sent:
        assert not [name for name in headers if name.lower().startswith("cf-access-")]


def _redirected(monkeypatch, landing: str, status: int = 308) -> None:
    """httpx following a redirect: the response carries the request it ended on, and its history."""

    def get(url, **_kwargs):
        first = httpx.Response(
            status, headers={"Location": landing}, request=httpx.Request("GET", url)
        )
        return httpx.Response(
            200,
            content=LIVE_PAGE.encode(),
            request=httpx.Request("GET", landing),
            history=[first],
        )

    monkeypatch.setattr(publish_mod.httpx, "get", get)


# Access answers a read it does not admit by redirecting to its sign-in page, which answers 200.
_SIGN_IN = "https://team.cloudflareaccess.com/cdn-cgi/access/login/proj.pages.dev"


@pytest.mark.parametrize("read", sorted(_ARCHIVE_READS))
def test_a_read_redirected_off_the_pages_host_fails(monkeypatch, read, caplog):
    """Taken as the archive, the sign-in page would pass the deploy guard as an empty site."""
    _redirected(monkeypatch, _SIGN_IN, status=302)

    with caplog.at_level("WARNING"):
        assert not _ARCHIVE_READS[read]()
    assert "team.cloudflareaccess.com" in caplog.text


def test_a_live_index_redirected_off_the_pages_host_is_unread_not_empty(monkeypatch):
    _redirected(monkeypatch, _SIGN_IN, status=302)

    assert publish_mod._fetch_live_index("proj") is None


@pytest.mark.parametrize("read", sorted(_ARCHIVE_READS))
def test_pages_own_redirect_to_the_clean_url_still_reads(monkeypatch, read):
    _redirected(monkeypatch, "https://proj.pages.dev/2026-08-20-morning")

    assert _ARCHIVE_READS[read]()


def _pages_answer(monkeypatch, *answers) -> list[str]:
    """publish's own httpx.get answers each body in turn, the last repeating; an exception is
    raised instead. Only the name publish reads is replaced."""
    calls: list[str] = []

    def get(url, **_kwargs):
        calls.append(url)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, content=answer, request=httpx.Request("GET", url))

    monkeypatch.setattr(publish_mod, "httpx", ModuleStandIn(httpx, get=get))
    return calls


class _CountingManifest(_Manifest):
    def __init__(self) -> None:
        super().__init__()
        self.loads = 0

    def load(self) -> dict[str, str]:
        self.loads += 1
        return super().load()


@pytest.mark.parametrize("status", [403, 500])
def test_a_probe_failing_other_than_404_refuses_the_first_publish(monkeypatch, status):
    """Only a 404 means the project is absent; anything else is a site we cannot read."""
    runs = _fake_deploy(monkeypatch)
    created = []

    def refused(_self):
        raise PagesDeployError("no", status)

    monkeypatch.setattr(publish_mod.PagesClient, "has_deployments", refused)
    monkeypatch.setattr(publish_mod.PagesClient, "create_project", lambda _self: created.append(1))
    _pages_answer(monkeypatch, LIVE_PAGE.encode())

    assert _publish() is False
    assert (created, runs) == ([], [])


def test_a_missing_token_stops_the_publish_before_any_read(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN")
    runs = _fake_deploy(monkeypatch)
    _pages_answer(monkeypatch, LIVE_PAGE.encode())
    manifest = _CountingManifest()

    assert publish_site({"/x.html": b"x"}, SLUG, manifest, "cyris-digest", _Receipts()) is False
    assert (manifest.loads, runs) == (0, [])


def _spend_on_deploy(monkeypatch, left: float, record: DeploymentRecord = LANDED) -> list[float]:
    """A deploy that leaves `left` seconds of the publish budget, on a clock the test holds."""
    now = [0.0]
    monkeypatch.setattr(publish_mod, "_clock", lambda: now[0])
    _fake_deploy(monkeypatch, records=(record,))
    deploy = publish_mod.PagesClient.deploy_manifest

    def spending(*args, **kwargs):
        now[0] = publish_mod.PUBLISH_BUDGET_SECONDS - left
        return deploy(*args, **kwargs)

    monkeypatch.setattr(publish_mod.PagesClient, "deploy_manifest", spending)
    return now


def test_no_stage_poll_starts_without_budget_for_its_worst_case(monkeypatch):
    active = DeploymentRecord("dep-1", "https://ab12.cyris-digest.pages.dev", "deploy", "active")
    # No wait fits once what is left cannot even hold the request's own timeout.
    _spend_on_deploy(monkeypatch, left=pages_deploy.TIMEOUT_SECONDS, record=active)
    polled = []
    monkeypatch.setattr(
        publish_mod.PagesClient, "get_deployment", lambda _self, _id: polled.append(1) or active
    )
    _pages_answer(monkeypatch, LIVE_PAGE.encode())

    _publish()

    assert polled == []


@pytest.mark.parametrize("beyond", [5, 12], ids=["tightest", "between-reads"])
def test_a_tight_budget_still_waits_out_all_of_it_for_a_verdict(monkeypatch, beyond):
    """A wait longer than what is left is shortened rather than skipped, so growing waits
    give up on a verdict no sooner than even 5s ones did."""
    active = DeploymentRecord("dep-1", "https://ab12.cyris-digest.pages.dev", "deploy", "active")
    now = _spend_on_deploy(monkeypatch, left=pages_deploy.TIMEOUT_SECONDS + beyond, record=active)
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(publish_mod.time, "sleep", sleep)
    monkeypatch.setattr(publish_mod.PagesClient, "get_deployment", lambda _self, _id: active)
    monkeypatch.setattr(publish_mod, "_page_is_live", lambda *_a, **_k: False)

    _publish()

    assert sum(slept) == beyond


@pytest.mark.parametrize(("short_by", "live"), [(1, False), (0, True)], ids=["short", "exact"])
def test_the_live_page_check_starts_only_when_its_worst_case_fits(monkeypatch, short_by, live):
    worst_case = publish_mod.VERIFY_INTERVAL_SECONDS + publish_mod.VERIFY_TIMEOUT_SECONDS
    _spend_on_deploy(monkeypatch, left=worst_case - short_by)
    calls = _pages_answer(monkeypatch, LIVE_PAGE.encode())

    assert _publish() is live
    assert bool(calls) is live


def test_a_failed_page_check_is_polled_again(monkeypatch):
    _fake_deploy(monkeypatch)
    calls = _pages_answer(monkeypatch, httpx.ConnectError("dropped"), LIVE_PAGE.encode())

    assert _publish() is True
    assert len(calls) == 2


@pytest.mark.parametrize(
    "page",
    [
        '<html><head><meta name="cyris-issue" content="2026-08-21-morning"></head></html>',
        "<html><head><title>CYRIS // 2026-08-21 · morning</title></head></html>",
    ],
    ids=["later-receipt", "neighbouring-legacy-title"],
)
def test_a_page_naming_another_issue_is_not_live(monkeypatch, page):
    _fake_deploy(monkeypatch)
    _pages_answer(monkeypatch, page.encode())

    assert _publish() is False


def test_the_live_page_check_follows_a_redirect(monkeypatch):
    _fake_deploy(monkeypatch)
    with respx.mock:
        moved = respx.get(f"https://cyris-digest.pages.dev/{SLUG}").mock(
            return_value=httpx.Response(308, headers={"Location": f"/{SLUG}/"})
        )
        landing = respx.get(f"https://cyris-digest.pages.dev/{SLUG}/").mock(
            return_value=httpx.Response(200, text=LIVE_PAGE)
        )

        assert _publish() is True

    assert (moved.call_count, landing.call_count) == (1, 1)


def test_the_byte_check_wants_exactly_the_rendered_bytes(monkeypatch):
    rendered = "<html>the rendered issue</html>"
    expected = rendered.encode()

    # Bytes equal to the render, but not the same object as it.
    _pages_answer(monkeypatch, rendered.encode())
    assert page_serves("cyris-digest", f"/{SLUG}.html", expected)
    _pages_answer(monkeypatch, expected + b"<!-- an older tail -->")
    assert not page_serves("cyris-digest", f"/{SLUG}.html", expected)


@respx.mock
def test_the_byte_check_follows_a_redirect():
    expected = b"<html>the rendered issue</html>"
    moved = respx.get(f"https://cyris-digest.pages.dev/{SLUG}").mock(
        return_value=httpx.Response(308, headers={"Location": f"/{SLUG}/"})
    )
    landing = respx.get(f"https://cyris-digest.pages.dev/{SLUG}/").mock(
        return_value=httpx.Response(200, content=expected)
    )

    assert page_serves("cyris-digest", f"/{SLUG}.html", expected)
    assert (moved.call_count, landing.call_count) == (1, 1)
