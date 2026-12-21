"""A hosted tenant's run: its own database through the gateway, and no channel of any other kind.

The hosted Worker starts a tenant's container with `CYRIS_STORE_TENANT_ID` and the hosted
domain. From those `bootstrap` gives the run the tenant's Durable Object through the gateway and
nothing that reaches outside it: no shared queue (the newsletter and vote Workers belong to
another deployment), no Pages project, and no digest notification, whatever the environment or
the tenant's settings name. The issue stays in the tenant's `digests` table (ADR-0028), and its
pages go into the tenant's own `hosted_pages`, linked on the reader host (ADR-0029). A failed
run tells the operator, by tenant, with its error, and the reader without it (ADR-0035); every
line the run writes names its tenant.
"""

import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin

import httpx
import pytest
import respx
import typer
from fakes import TEST_SETTINGS, FakeLLM, SqliteD1, load_files, seed_d1_settings
from markupsafe import escape
from test_run_digest import FakeSource
from test_tenant_gateway import FakeGateway
from typer.testing import CliRunner

from cyris import bootstrap
from cyris.adapters import hosted
from cyris.adapters.fetch.newsletter_worker_source import TenantNewsletterSource
from cyris.adapters.fetch.onboarding_cards import OnboardingArticles
from cyris.adapters.fetch.rss_source import RssSource
from cyris.adapters.fetch.rss_worker_source import TenantRssSource
from cyris.adapters.hosted import (
    MAIL_KEPT,
    NOT_SENT,
    OPERATOR_ORIGIN,
    TaggedLines,
    keep_digest_mail,
    send_operator_alert,
    skip_digest_notification,
)
from cyris.adapters.hosted_votes import sync_hosted_votes
from cyris.adapters.mail import build_digest_mail
from cyris.adapters.output import html_digest, publish
from cyris.adapters.output.email_digest import render_digest_email
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS, HostedPages
from cyris.adapters.output.html_digest import PROJECT_URL
from cyris.adapters.run_alert import reader_alert_message
from cyris.adapters.store import tenant_gateway
from cyris.adapters.store.d1 import D1Client, apply_schema
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.tenant_gateway import GatewayD1Client, apply_hosted_schema
from cyris.domain.models import Article, ArticleState, DigestContent, Lane, UsageStats
from cyris.entrypoints.cli import app
from cyris.i18n import translator
from cyris.service_layer import run_digest as run_digest_module
from cyris.service_layer.alerts import RunAlert
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration

WEBHOOK = "https://discord.com/api/webhooks/1/tok"

CONFIG = """
[agent_vault]
path = "{vault}"
"""

SOURCES = """
sources:
  - name: "A"
    url: "https://a.test/feed"
"""

# Everything a non-hosted deployment would publish, notify and drain the queues with.
EVERY_CHANNEL = {
    "CYRIS_HTML_OUTPUT_ENABLED": "true",
    "CYRIS_PROMOTE_PUBLISH_ENABLED": "true",
    "CYRIS_PROMOTE_PAGES_PROJECT": "someones-pages",
    "CYRIS_PROMOTE_WORKER_URL": "https://promote.test",
    "CYRIS_NEWSLETTER_WORKER_URL": "https://newsletter.test",
    "CYRIS_RSS_WORKER_URL": "https://rss.test",
    "CYRIS_WORKER_TOKEN": "worker-tok",
    "CYRIS_PROMOTE_SYNC_TOKEN": "promote-tok",
    "CYRIS_STORE_DATABASE_ID": "someones-d1",
    "CLOUDFLARE_ACCOUNT_ID": "acct",
    "CLOUDFLARE_API_TOKEN": "api-tok",
    "CYRIS_APP_WORKER_NAME": "cyris-app",
}

NOTIFY = {
    "notify.discord_webhook_url": WEBHOOK,
    "notify.email_to": "reader@a.test",
    "notify.email_from": "cyris@a.test",
}


# The hosted Worker's reader host, which the Worker hands every tenant's container, and its
# operator host, which no run's link may point at.
DOMAIN = "app.cyris.example"
OPERATOR_HOST = "ops.cyris.example"


def _hosted_env(monkeypatch: pytest.MonkeyPatch, tenant: str = "alpha") -> None:
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    monkeypatch.setenv("CYRIS_STORE_TENANT_ID", tenant)
    monkeypatch.setenv("CYRIS_STORE_HOSTED_READER_HOST", DOMAIN)
    # No model key: the Worker hands a container none, and its model gateway adds its own
    # (hosted_model.js, ADR-0055). One the machine running the tests has is not the container's.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def _files(tmp_path: Path) -> tuple[Path, Path]:
    config_path = tmp_path / "cyris.toml"
    config_path.write_text(CONFIG.format(vault=tmp_path / "vault"), encoding="utf-8")
    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(SOURCES, encoding="utf-8")
    return config_path, sources_path


def _through(gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every gateway client `build_d1_client` makes talks to `gateway`, as the Worker's would."""
    real = GatewayD1Client

    def client(tenant_id: str) -> GatewayD1Client:
        made = real(tenant_id)
        made._http = httpx.Client(transport=httpx.MockTransport(gateway))
        return made

    monkeypatch.setattr(tenant_gateway, "GatewayD1Client", client)


def test_a_container_carrying_a_tenant_id_gets_its_gateway_and_needs_no_d1_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CYRIS_STORE_DATABASE_ID", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    _hosted_env(monkeypatch, "bravo")
    cfg = load_files(*_files(tmp_path), TEST_SETTINGS)

    client = bootstrap.build_d1_client(cfg)

    assert isinstance(client, GatewayD1Client)
    assert client.tenant_id == "bravo"
    assert cfg.missing_store_keys() == []


def test_without_a_tenant_id_the_d1_store_is_d1_over_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYRIS_STORE_TENANT_ID", raising=False)
    for name, value in EVERY_CHANNEL.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")

    assert isinstance(bootstrap.build_d1_client(load_files(*_files(tmp_path))), D1Client)


@pytest.mark.parametrize(
    ("backend", "tenant", "refusal"),
    [
        ("sqlite", "alpha", "needs the d1 backend"),
        ("d1", "../bravo", "must match"),
        ("d1", "Alpha", "must match"),
    ],
)
def test_a_tenant_id_off_cloudflare_or_outside_one_path_segment_stops_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, tenant: str, refusal: str
) -> None:
    monkeypatch.setenv("CYRIS_STORE_BACKEND", backend)
    monkeypatch.setenv("CYRIS_STORE_TENANT_ID", tenant)
    monkeypatch.setenv("CYRIS_STORE_HOSTED_READER_HOST", DOMAIN)

    with pytest.raises(ValueError, match=refusal):
        load_files(*_files(tmp_path))


@pytest.mark.parametrize(
    ("tenant", "reader", "operator", "refusal"),
    [
        ("alpha", None, None, "needs CYRIS_STORE_HOSTED_READER_HOST"),
        # The operator host is the operator's, behind Access: no reader's link may point at it.
        ("alpha", None, OPERATOR_HOST, "needs CYRIS_STORE_HOSTED_READER_HOST"),
        (None, DOMAIN, None, "CYRIS_STORE_HOSTED_READER_HOST is set without a hosted tenant id"),
        (
            None,
            None,
            OPERATOR_HOST,
            "CYRIS_STORE_HOSTED_OPERATOR_HOST is set without a hosted tenant id",
        ),
        ("alpha", f"https://{DOMAIN}", None, "must be a hostname"),
        ("alpha", f"{DOMAIN}/t/alpha", None, "must be a hostname"),
        ("alpha", DOMAIN, f"https://{OPERATOR_HOST}", "must be a hostname"),
    ],
)
def test_a_tenant_needs_the_reader_host_and_each_host_a_tenant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tenant: str | None,
    reader: str | None,
    operator: str | None,
    refusal: str,
) -> None:
    """A hosted run's links have no host but the hosted Worker's reader host to fall back to."""
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    for name, value in (
        ("CYRIS_STORE_TENANT_ID", tenant),
        ("CYRIS_STORE_HOSTED_READER_HOST", reader),
        ("CYRIS_STORE_HOSTED_OPERATOR_HOST", operator),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=refusal):
        load_files(*_files(tmp_path))


@pytest.mark.parametrize("worker_set", ["bravo", None])
@pytest.mark.parametrize("written", ['"alpha"', '""'])
def test_a_tenant_id_written_in_cyris_toml_stops_the_load_whatever_the_worker_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker_set: str | None, written: str
) -> None:
    """Only the hosted Worker names a container's tenant; a file value would win over it."""
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    if worker_set is None:
        monkeypatch.delenv("CYRIS_STORE_TENANT_ID", raising=False)
    else:
        monkeypatch.setenv("CYRIS_STORE_TENANT_ID", worker_set)
    config_path, sources_path = _files(tmp_path)
    with config_path.open("a", encoding="utf-8") as config:
        config.write(f'\n[store]\nbackend = "d1"\ntenant_id = {written}\n')

    with pytest.raises(ValueError, match=r"\[store\] tenant_id cannot be set in a config file"):
        load_files(config_path, sources_path)


@pytest.mark.parametrize("from_file", [False, True])
def test_a_custom_domain_beside_a_tenant_id_stops_the_load_from_the_environment_or_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_file: bool
) -> None:
    """`run_digest` links a custom domain ahead of the hosted site, so a tenant may carry none."""
    _hosted_env(monkeypatch)
    monkeypatch.delenv("CYRIS_PROMOTE_CUSTOM_DOMAIN", raising=False)
    config_path, sources_path = _files(tmp_path)
    if from_file:
        with config_path.open("a", encoding="utf-8") as config:
            config.write('\n[promote]\ncustom_domain = "digest.example.com"\n')
    else:
        monkeypatch.setenv("CYRIS_PROMOTE_CUSTOM_DOMAIN", "digest.example.com")

    with pytest.raises(ValueError, match=r"\[promote\] custom_domain .* hosted tenant id"):
        load_files(config_path, sources_path)


def test_a_custom_domain_without_a_tenant_id_still_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYRIS_STORE_TENANT_ID", raising=False)
    monkeypatch.setenv("CYRIS_PROMOTE_CUSTOM_DOMAIN", "digest.example.com")

    cfg = load_files(*_files(tmp_path))

    assert cfg.app.promote.custom_domain == "digest.example.com"


def test_the_tenant_id_the_worker_set_is_the_one_the_store_carries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hosted_env(monkeypatch, "bravo")
    config_path, sources_path = _files(tmp_path)
    with config_path.open("a", encoding="utf-8") as config:
        config.write('\n[store]\nbackend = "d1"\n')

    assert load_files(config_path, sources_path).app.store.tenant_id == "bravo"


def test_the_schema_and_its_steps_land_through_the_gateway() -> None:
    gateway = FakeGateway("alpha")
    gateway.db = fresh = SqliteD1(with_schema=False)
    client = GatewayD1Client("alpha")
    client._http = httpx.Client(transport=httpx.MockTransport(gateway))

    apply_schema(client)

    tables = {r["name"] for r in fresh.query("SELECT name FROM sqlite_master").rows}
    assert {"settings", "sources", "digests", "digest_runs", "schema_migrations"} <= tables
    assert "hosted_pages" not in tables


def test_a_hosted_load_creates_the_tenants_pages_table_through_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tenant seeded before its pages had a table gets one on its first load, as D1 does."""
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    seed_d1_settings(gateway.db)
    _through(gateway, monkeypatch)

    bootstrap.load_effective_config(*_files(tmp_path))

    tables = {r["name"] for r in gateway.db.query("SELECT name FROM sqlite_master").rows}
    assert "hosted_pages" in tables
    assert gateway.refused == []


@pytest.fixture
def hosted_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name, value in EVERY_CHANNEL.items():
        monkeypatch.setenv(name, value)
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    # What the operator's seed creates beside schema.sql (hosted_seed.js).
    apply_hosted_schema(gateway.db)
    _through(gateway, monkeypatch)
    # The tenant's AI allowance, which every hosted run asks and charges (ADR-0038).
    from test_hosted_spend import FakeSpendGateway, ledger_through

    ledger_through(FakeSpendGateway("alpha"), monkeypatch)
    cfg = load_files(*_files(tmp_path), {**TEST_SETTINGS, **NOTIFY})
    return cfg, gateway


def test_the_digest_mail_sender_binds_the_links_it_is_given_and_none_unless_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the tenant mail will be built with: a self-hosted mail keeps its own file names."""
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token")

    assert bootstrap.build_send_email("en", links=READER_SITE_LINKS).keywords["links"] is (
        READER_SITE_LINKS
    )
    assert "links" not in bootstrap.build_send_email("en").keywords


def test_a_hosted_run_is_wired_to_its_own_site_and_to_no_queue_page_or_channel(hosted_cfg) -> None:
    cfg, _ = hosted_cfg

    deps = bootstrap.build_deps(cfg)

    # The rss and newsletter Workers' URLs and token are set, and still the edges are the
    # tenant's own buffer and its own newsletter queue.
    assert [type(s) for s in deps.fetch_sources] == [TenantNewsletterSource, TenantRssSource]
    # Its votes are its own table, drained through its gateway (ADR-0039); `promote-sync`, which
    # holds no tenant's database, has none, and the vote Worker's queue is never pulled.
    assert deps.sync_promotions is not None
    assert deps.sync_promotions.func is sync_hosted_votes
    assert bootstrap.build_promotion_sync(cfg) is None
    # Every environment switch for Pages is on, and still the publisher is the tenant's site.
    assert deps.html_writer is not None
    # Its pages link the reader site at the reader host's root, which names no tenant: the
    # session decides whose pages it serves (ADR-0029).
    assert deps.html_writer.settings_path == "/settings"
    assert deps.html_writer.links is READER_SITE_LINKS
    for wired in (deps.publish_site, deps.page_serves, deps.site_filenames):
        assert isinstance(wired.__self__, HostedPages)
    assert deps.worker_domains() == [DOMAIN]
    assert deps.issue_path == READER_SITE_LINKS.issue
    assert deps.send_discord is skip_digest_notification
    # The container sends no mail, whatever account and token the environment holds: it stores
    # the issue's, laid out for the reader site's links, and the hosted Worker sends it (ADR-0081).
    assert deps.send_email is None
    assert deps.keep_digest_mail.func is keep_digest_mail
    assert deps.keep_digest_mail.keywords["links"] is READER_SITE_LINKS
    # The reader's alert channels are the tenant's own, worded with the error withheld.
    assert deps.send_discord_alert.keywords == {"wording": reader_alert_message}
    assert deps.send_email_alert.keywords["wording"] is reader_alert_message
    # The operator's is bound to this run's tenant.
    assert deps.send_operator_alert.args == ("alpha",)


def test_a_self_hosted_run_tells_no_operator(tmp_path: Path) -> None:
    cfg = load_files(*_files(tmp_path), {**TEST_SETTINGS, **NOTIFY})

    assert bootstrap.build_operator_alert(cfg) is None
    assert bootstrap.build_alert_senders(cfg)[0] is not None
    assert not hasattr(bootstrap.build_alert_senders(cfg)[0], "keywords")


# The Email Sending API, which the reader's alert mail goes to.
MAIL_API = r"https://api\.cloudflare\.com/.*/email/sending/send"
MAILED = httpx.Response(200, json={"success": True, "result": {"delivered": ["r"]}})


# An error whose text a reader must never be shown: a provider's message, a key fragment, an
# account id.
RAW_ERROR = "Anthropic answered 401 for key sk-ant-abc123 on account 0f1e2d"


async def test_a_hosted_run_that_fails_tells_the_operator_its_tenant_and_the_reader_no_error(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, gateway = hosted_cfg

    async def fails(*_args) -> None:
        raise RuntimeError(RAW_ERROR)

    monkeypatch.setattr(run_digest_module, "_run_digest", fails)
    deps = bootstrap.build_deps(cfg)

    with respx.mock:
        operator = respx.post(f"{OPERATOR_ORIGIN}/t/alpha/alert").mock(
            return_value=httpx.Response(202)
        )
        discord = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
        mail = respx.post(url__regex=MAIL_API).mock(return_value=MAILED)
        with pytest.raises(RuntimeError, match="sk-ant"):
            await run_digest(deps, RunOptions(period="morning"))

    assert (operator.call_count, discord.call_count, mail.call_count) == (1, 1, 1)
    # The operator: one alert, on the tenant's own path, with the raw error.
    [told] = operator.calls
    sent = json.loads(told.request.content)
    assert sent["kind"] == "run_failed"
    assert sent["subject"].startswith("Digest run failed: ")
    assert sent["body"] == f"RuntimeError: {RAW_ERROR}"
    # The reader: the same alert on each of the tenant's channels, and none of the error.
    [posted] = discord.calls
    [mailed] = mail.calls
    for request in (posted.request, mailed.request):
        text = request.content.decode()
        assert "Digest run failed" in text
        assert "The error has been sent to the service" in text
        for fragment in ("RuntimeError", "401", "sk-ant", "0f1e2d"):
            assert fragment not in text
    [run] = gateway.db.query("SELECT status FROM digest_runs").rows
    assert run["status"] == "error"


async def test_a_hosted_run_that_fetched_nothing_tells_the_operator_too(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = hosted_cfg

    class Dead:
        async def fetch_articles(self, **_kwargs):
            raise RuntimeError("feed a.test is down")

        async def health_check(self) -> bool:
            return False

    deps = replace(bootstrap.build_deps(cfg), fetch_sources=[Dead()])

    with respx.mock:
        operator = respx.post(f"{OPERATOR_ORIGIN}/t/alpha/alert").mock(
            return_value=httpx.Response(202)
        )
        discord = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
        mail = respx.post(url__regex=MAIL_API).mock(return_value=MAILED)
        await run_digest(deps, RunOptions(period="morning"))

    assert (operator.call_count, discord.call_count, mail.call_count) == (1, 1, 1)
    [told] = operator.calls
    assert json.loads(told.request.content)["subject"].startswith("Digest run fetched nothing")


async def test_an_operator_alert_that_cannot_be_sent_leaves_the_runs_own_error(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = hosted_cfg

    async def fails(*_args) -> None:
        raise RuntimeError(RAW_ERROR)

    monkeypatch.setattr(run_digest_module, "_run_digest", fails)
    deps = bootstrap.build_deps(cfg)

    with respx.mock:
        operator = respx.post(f"{OPERATOR_ORIGIN}/t/alpha/alert").mock(
            return_value=httpx.Response(503)
        )
        discord = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
        mail = respx.post(url__regex=MAIL_API).mock(return_value=MAILED)
        with pytest.raises(RuntimeError, match="sk-ant"):
            await run_digest(deps, RunOptions(period="morning"))

    # The refused operator alert is logged; the reader's channels still had their attempt.
    assert (operator.call_count, discord.call_count, mail.call_count) == (1, 1, 1)


async def test_an_operator_alert_that_cannot_be_posted_raises_nothing() -> None:
    alert = RunAlert(
        kind="run_failed",
        period="morning",
        started_at=datetime(2026, 11, 27, 8, tzinfo=UTC),
        timezone="UTC",
        language="en",
        error="RuntimeError: boom",
    )
    with respx.mock:
        operator = respx.post(f"{OPERATOR_ORIGIN}/t/alpha/alert").mock(
            side_effect=httpx.ConnectError("no route")
        )
        assert await send_operator_alert("alpha", alert) is None

    assert operator.call_count == 1


async def test_a_hosted_runs_newsletters_are_its_own_queue_and_a_preview_leaves_them(
    hosted_cfg,
) -> None:
    cfg, gateway = hosted_cfg
    # No source matches it and it arrived long past the hold, so a run acks it.
    gateway.db.query(
        "INSERT INTO newsletters (id, sender, subject, html, text, date, headers, received_at) "
        "VALUES ('nl:1', 'x@a.test', 'S', '', 'body', '2026-01-01T06:00:00.000Z', '[]', "
        "'2026-01-01T06:00:00.000Z')"
    )
    gateway.requests.clear()

    preview_deps = bootstrap.build_deps(cfg, dry_run=True)
    deps = bootstrap.build_deps(cfg)
    [preview, _] = preview_deps.fetch_sources
    [source, _] = deps.fetch_sources
    await preview.fetch_articles(datetime.now(UTC), datetime.now(UTC), cfg.sources)
    preview_deps.ack_newsletters()
    left = gateway.db.query("SELECT count(*) AS n FROM newsletters").rows[0]["n"]
    await source.fetch_articles(datetime.now(UTC), datetime.now(UTC), cfg.sources)
    pulled = gateway.db.query("SELECT count(*) AS n FROM newsletters").rows[0]["n"]
    # The run's ack, which `run_digest` calls once the store has saved.
    deps.ack_newsletters()

    assert (left, pulled) == (1, 1)
    assert gateway.db.query("SELECT count(*) AS n FROM newsletters").rows[0]["n"] == 0
    assert {r.url.path for r in gateway.requests} == {"/t/alpha/query"}


async def test_a_members_mail_is_a_forward_read_for_its_sender_or_held(
    hosted_cfg, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, gateway = hosted_cfg
    # The tenant's invite list, as the hosted Worker hands it to the container.
    monkeypatch.setenv("CYRIS_STORE_MEMBER_ADDRESSES", "Member@A.test,other@a.test")
    cfg = load_files(*_files(tmp_path), {**TEST_SETTINGS, **NOTIFY})
    block = "Forwarded message\nFrom: <writer@letters.test>\nDate: today\n\nThe letter"
    for id_, text in (("nl:1", block), ("nl:2", "no block")):
        gateway.db.query(
            "INSERT INTO newsletters (id, sender, subject, html, text, date, headers, received_at) "
            "VALUES (?, 'member+fwd@a.test', 'WG: S', '', ?, ?, '[]', ?)",
            [id_, text, datetime.now(UTC).isoformat(), datetime.now(UTC).isoformat()],
        )

    deps = bootstrap.build_deps(cfg)
    [source, _] = deps.fetch_sources
    articles = await source.fetch_articles(datetime.now(UTC), datetime.now(UTC), cfg.sources)
    deps.ack_newsletters()

    assert [(a.source_name, a.content) for a in articles] == [("writer@letters.test", "The letter")]
    assert [r["id"] for r in gateway.db.query("SELECT id FROM newsletters").rows] == ["nl:2"]


async def test_an_address_the_tenant_entered_on_its_settings_page_is_read_as_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tenant's own `notify.own_addresses` row reaches its run, beside its members'."""
    from cyris.adapters.store.settings import D1Settings

    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    seed_d1_settings(gateway.db)
    D1Settings(gateway.db).set({"notify.own_addresses": "Me@Office.test"})
    _through(gateway, monkeypatch)
    cfg = bootstrap.load_effective_config(*_files(tmp_path))
    block = "Forwarded message\nFrom: <writer@letters.test>\nDate: today\n\nThe letter"
    gateway.db.query(
        "INSERT INTO newsletters (id, sender, subject, html, text, date, headers, received_at) "
        "VALUES ('nl:1', 'me@office.test', 'FW: S', '', ?, ?, '[]', ?)",
        [block, datetime.now(UTC).isoformat(), datetime.now(UTC).isoformat()],
    )

    [source, _] = bootstrap.build_deps(cfg).fetch_sources
    articles = await source.fetch_articles(datetime.now(UTC), datetime.now(UTC), cfg.sources)

    assert [(a.source_name, a.content) for a in articles] == [("writer@letters.test", "The letter")]


async def test_a_hosted_runs_rss_is_its_own_buffer_read_through_its_gateway(hosted_cfg) -> None:
    cfg, gateway = hosted_cfg
    apply_schema(gateway.db)
    # What the hosted Worker's hourly poll wrote: `fetched_at` is the poll's `toISOString()`.
    for url, fetched_at in (
        ("https://a.test/in", "2026-11-18T07:00:00.000Z"),
        ("https://a.test/out", "2026-11-17T07:00:00.000Z"),
    ):
        gateway.db.query(
            "INSERT INTO articles (url, title, content, published_at, source_name, fetched_at) "
            "VALUES (?, 't', 'body', '2026-11-18T06:00:00.000Z', 'A', ?)",
            [url, fetched_at],
        )
    gateway.requests.clear()
    [_, source] = bootstrap.build_deps(cfg).fetch_sources

    articles = await source.fetch_articles(
        datetime(2026, 11, 18, tzinfo=UTC), datetime(2026, 11, 18, 8, tzinfo=UTC), cfg.sources
    )

    assert [a.url for a in articles] == ["https://a.test/in"]
    assert articles[0].source_lane == cfg.sources["A"].lane
    assert {r.url.path for r in gateway.requests} == {"/t/alpha/query"}


def test_a_hosted_tenants_onboarding_cards_still_poll_their_feeds_directly(hosted_cfg) -> None:
    """Onboarding is out of the buffer's card: its cards are built as they were before it."""
    cfg, _ = hosted_cfg

    cards = bootstrap.build_onboarding_articles(cfg)

    assert isinstance(cards, OnboardingArticles)
    assert isinstance(cards._source, RssSource)
    assert cards._poll is None


def test_a_self_hosted_run_still_publishes_to_its_pages_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYRIS_STORE_TENANT_ID", raising=False)
    monkeypatch.delenv("CYRIS_STORE_HOSTED_READER_HOST", raising=False)
    for name, value in EVERY_CHANNEL.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CYRIS_STORE_BACKEND", "d1")
    cfg = load_files(*_files(tmp_path), TEST_SETTINGS)

    deps = bootstrap.build_deps(cfg)

    assert deps.publish_site.func is publish.publish_site
    assert deps.publish_site.keywords["pages_project"] == "someones-pages"
    assert deps.page_serves.func is publish.page_serves
    assert deps.page_serves.args == ("someones-pages",)
    # Its mail is its own to send, as before; nothing stores one for a Worker.
    assert deps.keep_digest_mail is None


async def test_a_hosted_run_stores_its_pages_in_its_own_site_and_links_the_reader_host(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, gateway = hosted_cfg
    sent: list[dict] = []

    async def stand_in(*args, **kwargs) -> dict[str, str]:
        sent.append(kwargs)
        return dict(NOT_SENT)

    monkeypatch.setattr(hosted, "skip_digest_notification", stand_in)
    article = Article(
        id=1,
        title="A launch",
        url="https://a.test/launch",
        content="Something launched today.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.FOLLOW,
        source_tags=["tech"],
    )
    deps = replace(bootstrap.build_deps(cfg), fetch_sources=[FakeSource([article])])

    with respx.mock:
        # Every request that leaves the process lands here, a Pages call included; the
        # gateway's never does.
        anywhere = respx.route().mock(return_value=httpx.Response(500))
        report = await run_digest(deps, RunOptions(period="morning"))

    assert report.status == "ok"
    assert anywhere.call_count == 0
    # The stores are fail-soft, so a write the tenant's database refused would not fail the run.
    assert gateway.refused == []
    [issue] = gateway.db.query("SELECT date, period, content FROM digests").rows
    assert issue["period"] == "morning"
    assert article.url in issue["content"]
    slug = f"{issue['date']}-morning"

    pages = {
        r["path"]: r["body"] for r in gateway.db.query("SELECT path, body FROM hosted_pages").rows
    }
    assert {f"/{slug}.html", f"/{slug}-raw.html", "/index.html", "/favicon.svg"} <= set(pages)
    assert f'<meta name="cyris-issue" content="{slug}">' in pages[f"/{slug}.html"]
    assert article.url in pages[f"/{slug}-raw.html"]

    reader_url = READER_SITE_LINKS.issue(issue["date"], "morning")
    assert re.fullmatch(r"/\d{8}-1", reader_url)
    digest_url = f"https://{DOMAIN}{reader_url}"
    [run] = gateway.db.query("SELECT status, summary FROM digest_runs").rows
    summary = json.loads(run["summary"])
    assert run["status"] == "ok"
    assert summary["discord_notification"] == NOT_SENT
    assert summary["mail_notification"] == MAIL_KEPT
    assert summary["digest_url"] == digest_url
    # Discord was handed the hosted link, though it is not sent.
    assert [call["digest_url"] for call in sent] == [digest_url]
    assert [call["publish_failed"] for call in sent] == [False]
    # The issue's mail is in the tenant's database, the self-hosted mail's own subject, text and
    # HTML for this issue, laid out for the reader site's links, and with no LLM information
    # (ADR-0081).
    content = DigestContent.model_validate_json(issue["content"])
    subject, text = build_digest_mail(
        content, digest_url, raw_page=True, links=READER_SITE_LINKS, show_llm_info=False
    )
    html = render_digest_email(
        content, digest_url, raw_page=True, links=READER_SITE_LINKS, show_llm_info=False
    )
    [mail] = gateway.db.query("SELECT * FROM digest_mails").rows
    assert mail == {
        "date": issue["date"],
        "period": "morning",
        "subject": subject,
        "text": text,
        "html": html,
    }
    assert reader_url in html

    # Every link a page makes to its own site is a reader URL at the reader host's root, and
    # none names the tenant: the issue's own links (the issue, its raw page, the archive, the
    # icon, the settings page) are the routes the hosted Worker serves
    # (workers/app/test/hosted.test.js).
    for body in pages.values():
        assert "pages.dev" not in body
        assert "/t/alpha" not in body
    hrefs = re.findall(r"""(?:href|src)=["']([^"']+)["']""", pages[f"/{slug}.html"])
    own = {h for h in hrefs if not re.match(r"[a-z]+:", h) and not h.startswith("#")}
    assert own == {
        reader_url,
        f"{reader_url}-raw",
        "/issues",
        "/favicon.svg",
        "/settings",
        "/login",
        "/logout",
    }
    for href in own:
        assert urljoin(digest_url, href) == f"https://{DOMAIN}{href}"


def test_a_page_over_a_statements_100_kb_round_trips_through_the_gateway() -> None:
    gateway = FakeGateway("alpha")
    apply_hosted_schema(gateway.db)
    client = GatewayD1Client("alpha")
    client._http = httpx.Client(transport=httpx.MockTransport(gateway))
    site = HostedPages(client)
    raw = ("<html>" + "原文 " * 40_000 + "</html>").encode("utf-8")
    assert len(raw) > 150_000

    assert site.publish({"/2026-11-18-morning-raw.html": raw}, "2026-11-18-morning")

    assert site.serves("/2026-11-18-morning-raw.html", raw)
    assert gateway.refused == []
    # The same body written into the statement is refused, as the object refuses it.
    with pytest.raises(tenant_gateway.TenantDbError, match="statement too long"):
        client.query(f"SELECT '{raw.decode('utf-8')}'")


async def test_a_hosted_run_republishes_an_issue_its_site_lacks(hosted_cfg) -> None:
    """An issue stored before its tenant had a site is rendered from `digests` into it."""
    cfg, gateway = hosted_cfg
    article = Article(
        id=1,
        title="A launch",
        url="https://a.test/launch",
        content="Something launched today.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.FOLLOW,
        source_tags=["tech"],
    )
    deps = replace(bootstrap.build_deps(cfg), fetch_sources=[FakeSource([article])])
    await run_digest(deps, RunOptions(period="morning"))
    [issue] = gateway.db.query("SELECT date FROM digests").rows
    slug = f"{issue['date']}-morning"
    gateway.db.query("DELETE FROM hosted_pages")

    await run_digest(replace(deps, fetch_sources=[FakeSource([])]), RunOptions(period="evening"))

    paths = {r["path"] for r in gateway.db.query("SELECT path FROM hosted_pages").rows}
    assert f"/{slug}.html" in paths
    assert gateway.refused == []


async def test_every_write_of_a_scored_run_is_one_a_durable_object_can_bind(hosted_cfg) -> None:
    """Scores, tags and topics too: each value the stores bind is a string, a number or null."""
    cfg, gateway = hosted_cfg
    article = Article(
        id=1,
        title="A model release",
        url="https://a.test/model",
        content="A lab released a model.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.READ,
        source_tags=["ai"],
    )
    scores = {"scores": [{"id": 0, "score": 80, "language": "en", "tags": ["ai", "models"]}]}
    deps = replace(
        bootstrap.build_deps(cfg),
        llm=FakeLLM([json.dumps(scores)]),
        fetch_sources=[FakeSource([article])],
    )

    report = await run_digest(deps, RunOptions(period="evening"))

    assert report.status == "ok"
    assert gateway.refused == []
    [row] = gateway.db.query("SELECT score FROM stored_articles").rows
    assert row["score"] == 80


async def test_a_hosted_run_applies_the_votes_its_readers_queued_before_it_scores(
    hosted_cfg,
) -> None:
    """The run's vote pull is the tenant's own queue, so its reader's vote is a human's stamp."""
    cfg, gateway = hosted_cfg
    voted = Article(
        id=2,
        title="Last week's story",
        url="https://a.test/voted",
        content="A story the reader voted on.",
        published_at=datetime.now(UTC) - timedelta(days=3),
        source_name="A",
        source_lane=Lane.READ,
    )
    D1ArticleStore(gateway.db).save([voted])
    gateway.db.query(
        "INSERT INTO hosted_votes (url, vote, ts) VALUES (?, ?, ?)",
        [voted.url, "down", "2026-11-21T06:00:00+00:00"],
    )
    fresh = Article(
        id=1,
        title="A model release",
        url="https://a.test/model",
        content="A lab released a model.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.READ,
    )
    scores = {"scores": [{"id": 0, "score": 80, "language": "en", "tags": ["ai"]}]}
    deps = replace(
        bootstrap.build_deps(cfg),
        llm=FakeLLM([json.dumps(scores)]),
        fetch_sources=[FakeSource([fresh])],
    )

    report = await run_digest(deps, RunOptions(period="evening"))

    assert report.status == "ok"
    assert gateway.refused == []
    [row] = gateway.db.query(
        "SELECT state, triaged_at FROM stored_articles WHERE url = ?", [voted.url]
    ).rows
    assert (row["state"], row["triaged_at"] is not None) == ("rejected", True)
    assert gateway.db.query("SELECT count(*) AS n FROM hosted_votes").rows[0]["n"] == 0


class _RecordingEmbedder:
    """An `Embedder` that records each batch it is asked for and puts every text at one point."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []
        self.usage = SimpleNamespace(as_dict=dict)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [[1.0, 0.0] for _ in texts]


async def test_a_vote_queued_in_a_tenants_database_seeds_its_next_runs_vote_similarity(
    hosted_cfg, tmp_path: Path
) -> None:
    """The reader's queued upvote is applied by the run, and the run's similarity seeds from it."""
    _, gateway = hosted_cfg
    cfg = load_files(
        *_files(tmp_path), {**TEST_SETTINGS, **NOTIFY, "vote_similarity.enabled": True}
    )
    published = datetime.now(UTC) - timedelta(days=3)
    voted = Article(
        id=2,
        title="Seed title the reader upvoted",
        url="https://a.test/voted",
        content="A story the reader voted on.",
        published_at=published,
        source_name="A",
        source_lane=Lane.READ,
    )
    # The pipeline's own verdict on another row: accepted, but no human decided it.
    unvoted = voted.model_copy(
        update={"id": 3, "title": "Pipeline verdict nobody voted on", "url": "https://a.test/other"}
    )
    store = D1ArticleStore(gateway.db)
    store.save([voted, unvoted])
    store.update_states({unvoted.url: (ArticleState.ACCEPTED, None)}, "2026-11-20")
    gateway.db.query(
        "INSERT INTO hosted_votes (url, vote, ts) VALUES (?, ?, ?)",
        [voted.url, "up", "2026-11-21T06:00:00+00:00"],
    )
    # What the run starts from: the queued vote is not applied yet, so nothing is a seed.
    assert (
        gateway.db.query("SELECT url FROM stored_articles WHERE triaged_at IS NOT NULL").rows == []
    )
    fresh = Article(
        id=1,
        title="A model release",
        url="https://a.test/model",
        content="A lab released a model.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.READ,
    )
    scores = {"scores": [{"id": 0, "score": 80, "language": "en", "tags": ["ai"]}]}
    embedder = _RecordingEmbedder()
    deps = replace(
        bootstrap.build_deps(cfg),
        llm=FakeLLM([json.dumps(scores)]),
        fetch_sources=[FakeSource([fresh])],
        embedder=embedder,
    )

    report = await run_digest(deps, RunOptions(period="evening"))

    assert report.status == "ok"
    assert gateway.refused == []
    [run] = gateway.db.query("SELECT summary FROM digest_runs").rows
    summary = json.loads(run["summary"])
    assert "vote_similarity_skipped" not in summary
    assert summary["vote_similarity_judged"] >= 1
    # The first batch is the seeds, the second the candidates (`judge_by_votes`).
    seeds, candidates = embedder.batches
    assert seeds == [voted.title]
    assert fresh.title in candidates


def _tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tenant: str
) -> tuple[object, FakeGateway]:
    """`hosted_cfg` for `tenant`: its own gateway and ledger, and a config loaded for it."""
    from test_hosted_spend import FakeSpendGateway, ledger_through

    for name, value in EVERY_CHANNEL.items():
        monkeypatch.setenv(name, value)
    _hosted_env(monkeypatch, tenant)
    gateway = FakeGateway(tenant)
    apply_hosted_schema(gateway.db)
    _through(gateway, monkeypatch)
    ledger_through(FakeSpendGateway(tenant), monkeypatch)
    home = tmp_path / tenant
    home.mkdir()
    return load_files(*_files(home), {**TEST_SETTINGS, **NOTIFY}), gateway


def _voted(gateway: FakeGateway, url: str, state: str, tags: list[str]) -> None:
    """A row the tenant's reader voted on, with its tags, as an applied hosted vote leaves it."""
    at = datetime.now(UTC).isoformat(timespec="seconds")
    gateway.db.query(
        "INSERT INTO stored_articles (url, title, published_at, source_name, source_lane, "
        "first_seen_at, state, triaged_at) VALUES (?, ?, ?, 'A', 'read', ?, ?, ?)",
        [url, "A voted story", at, at, state, at],
    )
    for tag in tags:
        gateway.db.query(
            "INSERT INTO article_tags (article_url, tag, tagged_at) VALUES (?, ?, ?)",
            [url, tag, at],
        )


def _interest_page(gateway: FakeGateway) -> str | None:
    rows = gateway.db.query(
        "SELECT body, content_type FROM hosted_pages WHERE path = '/interest.html'"
    ).rows
    if not rows:
        return None
    assert rows[0]["content_type"] == "text/html; charset=utf-8"
    return rows[0]["body"]


async def test_a_hosted_run_stores_its_tenants_interest_map_in_its_own_site_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No container draws a tenant's map, so its run writes it, from its own votes (ADR-0048)."""
    monkeypatch.setattr(html_digest, "INTEREST_MAP_ENABLED", True)
    alpha_cfg, alpha = _tenant(tmp_path, monkeypatch, "alpha")
    _voted(alpha, "https://a.test/liked", "accepted", ["alphatag-up"])
    _voted(alpha, "https://a.test/disliked", "rejected", ["alphatag-down"])
    article = Article(
        id=1,
        title="A launch",
        url="https://a.test/launch",
        content="Something launched today.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.FOLLOW,
    )
    alpha_deps = replace(bootstrap.build_deps(alpha_cfg), fetch_sources=[FakeSource([article])])
    assert alpha_deps.html_writer.interest_path == "/interest"

    report = await run_digest(alpha_deps, RunOptions(period="morning"))

    assert report.status == "ok"
    assert alpha.refused == []
    page = _interest_page(alpha)
    assert page is not None
    assert "alphatag-up" in page and "alphatag-down" in page
    # Its site bar links the reader site's pages, and the archive's Interest link this page.
    assert 'href="/settings"' in page
    assert 'href="/issues"' in page
    [index] = alpha.db.query("SELECT body FROM hosted_pages WHERE path = '/index.html'").rows
    assert 'href="/interest"' in index["body"]
    [run] = alpha.db.query("SELECT summary FROM digest_runs").rows
    assert "interest_page_error" not in json.loads(run["summary"])

    bravo_cfg, bravo = _tenant(tmp_path, monkeypatch, "bravo")
    _voted(bravo, "https://b.test/liked", "accepted", ["bravotag"])
    bravo_deps = replace(bootstrap.build_deps(bravo_cfg), fetch_sources=[FakeSource([])])

    await run_digest(bravo_deps, RunOptions(period="morning"))

    other = _interest_page(bravo)
    assert other is not None
    assert "bravotag" in other
    assert "alphatag" not in other
    assert "bravotag" not in _interest_page(alpha)
    # The run that fetched nothing still drew its map: its votes were applied all the same.
    assert bravo.refused == []


async def test_a_hosted_run_with_the_map_off_writes_none_and_takes_down_the_one_it_wrote(
    hosted_cfg,
) -> None:
    """While `INTEREST_MAP_ENABLED` is off, the page an earlier run wrote is not left readable."""
    cfg, gateway = hosted_cfg
    gateway.db.query(
        "INSERT INTO hosted_pages (path, body, content_type, updated_at) "
        "VALUES ('/interest.html', '<html>old map</html>', 'text/html; charset=utf-8', ?)",
        [datetime.now(UTC).isoformat(timespec="seconds")],
    )
    _voted(gateway, "https://a.test/liked", "accepted", ["alphatag"])
    article = Article(
        id=1,
        title="A launch",
        url="https://a.test/launch",
        content="Something launched today.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.FOLLOW,
    )

    report = await run_digest(
        replace(bootstrap.build_deps(cfg), fetch_sources=[FakeSource([article])]),
        RunOptions(period="morning"),
    )

    assert report.status == "ok"
    assert _interest_page(gateway) is None
    [index] = gateway.db.query("SELECT body FROM hosted_pages WHERE path = '/index.html'").rows
    assert "/interest" not in index["body"]
    [run] = gateway.db.query("SELECT summary FROM digest_runs").rows
    assert "interest_page_error" not in json.loads(run["summary"])


async def test_a_hosted_preview_stores_no_interest_map(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_digest, "INTEREST_MAP_ENABLED", True)
    cfg, gateway = hosted_cfg

    await run_digest(
        replace(bootstrap.build_deps(cfg, dry_run=True), fetch_sources=[FakeSource([])]),
        RunOptions(period="morning", dry_run=True),
    )

    assert _interest_page(gateway) is None


async def test_an_interest_map_that_cannot_be_stored_leaves_the_run_as_it_was(hosted_cfg) -> None:
    cfg, gateway = hosted_cfg
    article = Article(
        id=1,
        title="A launch",
        url="https://a.test/launch",
        content="Something launched today.",
        published_at=datetime.now(UTC) - timedelta(hours=1),
        source_name="A",
        source_lane=Lane.FOLLOW,
    )

    def refused() -> None:
        raise tenant_gateway.TenantDbError("the object is gone")

    deps = replace(
        bootstrap.build_deps(cfg), fetch_sources=[FakeSource([article])], publish_interest=refused
    )

    report = await run_digest(deps, RunOptions(period="morning"))

    assert report.status == "ok"
    [run] = gateway.db.query("SELECT status, summary FROM digest_runs").rows
    assert run["status"] == "ok"
    assert json.loads(run["summary"])["interest_page_error"] == "the object is gone"
    assert _interest_page(gateway) is None


def test_a_self_hosted_run_draws_no_interest_map_of_its_own(tmp_path: Path) -> None:
    """The `ui` container draws a self-hosted map on each request; the run writes none."""
    cfg = load_files(*_files(tmp_path), TEST_SETTINGS)

    deps = bootstrap.build_deps(cfg)

    assert deps.publish_interest is None


def test_a_hosted_tick_that_cannot_start_tells_the_operator_and_no_channel_its_rows_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's own alert path, before any `Deps`, takes its senders from `bootstrap` too.

    The tenant's rows name a webhook and a mail address, which its settings load pins blank
    (ADR-0040): no tenant's run reaches a channel its own database names.
    """
    sent: list[tuple[str, str, str]] = []

    async def discord(_url, alert, *, wording) -> None:
        sent.append(("discord", *wording(alert)))

    async def mail(_to, _sender, alert, *, wording) -> None:
        sent.append(("mail", *wording(alert)))

    async def operator(tenant, alert) -> None:
        sent.append(("operator", tenant, alert.error))

    monkeypatch.setattr("cyris.adapters.notify.send_discord_alert", discord)
    monkeypatch.setattr("cyris.bootstrap.build_send_email_alert", lambda **kw: partial(mail, **kw))
    monkeypatch.setattr("cyris.adapters.hosted.send_operator_alert", operator)
    monkeypatch.setattr(
        "cyris.utils.timezone.now_in_timezone",
        lambda tz: datetime(2026, 11, 18, 8, 5).astimezone(),
    )
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    _through(gateway, monkeypatch)
    seed_d1_settings(
        gateway.db,
        omit=["digest.max_articles_per_digest"],
        **{**NOTIFY, "general.timezone": "UTC"},
    )
    config_path, sources_path = _files(tmp_path)

    result = CliRunner().invoke(
        app, ["run", "--if-due", "--config", str(config_path), "--sources", str(sources_path)]
    )

    assert result.exit_code == 1
    # The alert was due: the operator was told which tenant, with the error, and the channels
    # the tenant's rows name were not told at all.
    [(who, tenant, error)] = sent
    assert who == "operator"
    assert tenant == "alpha"
    assert "max_articles_per_digest" in error


def _operator_told(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, object]]:
    """Every alert the hosted operator is sent, as (tenant, alert)."""
    told: list[tuple[str, object]] = []

    async def operator(tenant, alert) -> None:
        told.append((tenant, alert))

    monkeypatch.setattr("cyris.adapters.hosted.send_operator_alert", operator)
    return told


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--period", "morning"], id="catch-up"),
        pytest.param(["--period", "morning", "--date", "2026-11-18"], id="manual"),
    ],
)
def test_a_hosted_run_started_by_period_that_cannot_load_its_settings_tells_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """A catch-up and a manual run start without --if-due; the operator still hears."""
    told = _operator_told(monkeypatch)
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    _through(gateway, monkeypatch)
    seed_d1_settings(
        gateway.db, omit=["digest.max_articles_per_digest"], **{"general.timezone": "UTC"}
    )
    config_path, sources_path = _files(tmp_path)

    result = CliRunner().invoke(
        app, ["run", *args, "--config", str(config_path), "--sources", str(sources_path)]
    )

    assert result.exit_code == 1
    [(tenant, alert)] = told
    assert tenant == "alpha"
    assert alert.kind == "could_not_start"
    assert alert.period == "morning"
    assert "max_articles_per_digest" in alert.error


def test_a_hosted_run_whose_database_gateway_fails_tells_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No setting can be read, so the alert names the tenant from the environment, in UTC."""
    told = _operator_told(monkeypatch)
    _hosted_env(monkeypatch)
    real = GatewayD1Client

    def client(tenant_id: str) -> GatewayD1Client:
        made = real(tenant_id)
        made._http = httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(500, json={"errors": []}))
        )
        return made

    monkeypatch.setattr(tenant_gateway, "GatewayD1Client", client)
    monkeypatch.setattr("cyris.adapters.store.d1.RETRY_BACKOFF_SECONDS", 0)
    config_path, sources_path = _files(tmp_path)

    result = CliRunner().invoke(
        app, ["run", "--if-due", "--config", str(config_path), "--sources", str(sources_path)]
    )

    assert result.exit_code == 1
    [(tenant, alert)] = told
    assert tenant == "alpha"
    assert alert.kind == "could_not_start"
    assert alert.timezone == "UTC"
    assert "500" in alert.error


def test_a_hosted_run_whose_wiring_fails_tells_the_operator(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`build_deps` raising in a manual run: the reader's rule skips it, the operator's not."""
    from cyris.entrypoints import cli

    cfg, _ = hosted_cfg
    told = _operator_told(monkeypatch)

    def broken(*_args, **_kwargs):
        raise RuntimeError("wiring broke")

    monkeypatch.setattr("cyris.bootstrap.build_deps", broken)

    with pytest.raises(RuntimeError, match="wiring broke"):
        cli._run_pipeline(cfg, "evening", False, False, None, None, False)

    [(tenant, alert)] = told
    assert tenant == "alpha"
    assert alert.period == "evening"
    assert alert.error == "RuntimeError: wiring broke"


def test_a_hosted_dry_run_that_cannot_start_tells_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    told = _operator_told(monkeypatch)
    _hosted_env(monkeypatch)
    gateway = FakeGateway("alpha")
    _through(gateway, monkeypatch)
    seed_d1_settings(gateway.db, omit=["digest.max_articles_per_digest"])
    config_path, sources_path = _files(tmp_path)

    result = CliRunner().invoke(
        app,
        ["run", "--dry-run", "--period", "morning", "--config", str(config_path)]
        + ["--sources", str(sources_path)],
    )

    assert result.exit_code == 1
    # It stopped where a run that is not a preview tells the operator: at the missing setting.
    assert "max_articles_per_digest" in caplog.text
    assert told == []


def test_every_line_a_hosted_run_writes_names_its_tenant(tmp_path: Path) -> None:
    """The container's stdout and stderr are the run's only log, shared by every tenant."""
    env = {
        **os.environ,
        "CYRIS_STORE_TENANT_ID": "alpha",
        "CYRIS_STORE_HOSTED_READER_HOST": DOMAIN,
        # Refused at the load, so the run logs and echoes and stops; a dry run tells no
        # operator, so it sends no request either.
        "CYRIS_STORE_BACKEND": "sqlite",
    }
    missing = tmp_path / "missing"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from cyris.entrypoints.cli import app; app()",
            "run",
            "--dry-run",
            "--config",
            str(missing / "cyris.toml"),
            "--sources",
            str(missing / "sources.yaml"),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 1
    lines = [line for line in (result.stdout + result.stderr).splitlines() if line]
    assert any("Configuration error" in line for line in lines)
    assert lines
    for line in lines:
        assert line.startswith("tenant=alpha "), line


def test_a_self_hosted_runs_lines_carry_no_tenant(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CYRIS_STORE_")}
    missing = tmp_path / "missing"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from cyris.entrypoints.cli import app; app()",
            "run",
            "--config",
            str(missing / "cyris.toml"),
            "--sources",
            str(missing / "sources.yaml"),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert "tenant=" not in result.stdout + result.stderr


def test_a_tagged_stream_tags_each_line_once_however_it_is_written() -> None:
    import io

    out = io.StringIO()
    tagged = TaggedLines(out, "tenant=alpha ")

    tagged.write("one")
    tagged.write(" more\ntwo\n")
    tagged.write("\n")
    tagged.write("three\nfour")

    assert out.getvalue() == (
        "tenant=alpha one more\ntenant=alpha two\n\ntenant=alpha three\ntenant=alpha four"
    )


def test_a_tagged_streams_bytes_are_tagged_too() -> None:
    import io

    raw = io.BytesIO()
    text = io.TextIOWrapper(raw, encoding="utf-8", write_through=True)
    tagged = TaggedLines(text, "tenant=alpha ")

    tagged.write("text, then ")
    tagged.buffer.write(b"bytes\nmore bytes\n")
    typer.echo(b"echoed bytes", file=tagged)

    assert raw.getvalue() == (
        b"tenant=alpha text, then bytes\ntenant=alpha more bytes\ntenant=alpha echoed bytes\n"
    )


def test_a_json_commands_stdout_stays_untagged_and_its_stderr_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--json` stdout is a series a reader parses; the lines that explain it go to stderr."""
    import io

    from cyris.entrypoints import cli

    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setenv("CYRIS_STORE_TENANT_ID", "alpha")
    for argv, stdout_tagged in (
        (["cyris", "embed-compare", "--json"], False),
        (["cyris", "run"], True),
    ):
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)
        monkeypatch.setattr(sys, "argv", argv)

        cli.main()

        assert isinstance(sys.stdout, TaggedLines) is stdout_tagged
        assert isinstance(sys.stderr, TaggedLines)
    print('{"row": 1}', file=out)
    assert json.loads(out.getvalue()) == {"row": 1}


def _priced_issue() -> DigestContent:
    """An issue whose run made model calls at a price this build knows, so a cost can be printed."""
    return DigestContent(
        date="2026-12-10",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=0,
        usage=UsageStats(
            input_tokens=1000, output_tokens=500, api_calls=3, model="claude-haiku-5-5"
        ),
    )


def _llm_info_lines(content: DigestContent, language: str) -> dict[str, str]:
    """What a self-hosted mail says about its run's LLM, from the catalog, for a priced issue."""
    t = translator(language)
    link = {"link": ("a", {"href": PROJECT_URL})}
    return {
        "footer": t(
            "mail.generated_by_cost",
            tokens=content.usage.total_tokens,
            calls=content.usage.api_calls,
            cost=f"{content.usage.estimated_cost:.4f}",
            elements=link,
        ),
        "degraded": t("issue.degraded"),
    }


async def test_a_hosted_mail_names_no_llm_information() -> None:
    """The reader of a hosted mail neither pays for the run nor sets its provider (ADR-0081): the
    mail has no tokens, calls or cost, and a degraded notice that does not point to Settings."""
    content = _priced_issue()
    language = content.output_language or "en"
    said = _llm_info_lines(content, language)
    t = translator(language)
    db = SqliteD1()
    apply_hosted_schema(db)

    outcome = await keep_digest_mail(
        db, content, f"https://{DOMAIN}/20261210-1", degraded=True, links=READER_SITE_LINKS
    )

    assert outcome == MAIL_KEPT
    [kept] = db.query("SELECT subject, text, html FROM digest_mails").rows
    assert str(escape(t("mail.degraded"))) in kept["html"]
    assert t("mail.degraded") in kept["text"]
    for part in (kept["html"], kept["text"]):
        assert said["footer"] not in part
        assert str(escape(said["degraded"])) not in part
        assert said["degraded"] not in part
    footer = t("mail.generated_by", elements={"link": ("a", {"href": PROJECT_URL})})
    assert footer in kept["html"]
    assert "can be wrong" not in kept["html"]
    assert "can be wrong" not in kept["text"]


def test_a_self_hosted_mail_keeps_its_llm_information() -> None:
    content = _priced_issue()
    language = content.output_language or "en"
    said = _llm_info_lines(content, language)
    url = f"https://{DOMAIN}/20261210-1"

    html = render_digest_email(content, url, degraded=True, links=READER_SITE_LINKS)
    _, text = build_digest_mail(content, url, degraded=True, links=READER_SITE_LINKS)

    assert said["footer"] in html
    assert str(escape(said["degraded"])) in html
    assert said["degraded"] in text
    assert translator(language)("mail.degraded") not in text
    assert render_digest_email(content, url, show_llm_info=True) == render_digest_email(
        content, url
    )


def test_a_hosted_page_says_a_degraded_issue_needs_nothing_from_its_reader(tmp_path) -> None:
    """A hosted reader cannot choose a provider or set a key, so the page's degraded notice
    says what happened and that the next issue is made as usual, not "Check ... Settings"."""
    content = _priced_issue()
    t = translator(content.output_language or "en")

    hosted_page = html_digest.HtmlDigestWriter(
        tmp_path, links=READER_SITE_LINKS, hosted=True
    ).render(content, degraded=True)
    own_page = html_digest.HtmlDigestWriter(tmp_path).render(content, degraded=True)

    assert str(escape(t("issue.degraded_hosted"))) in hosted_page
    assert str(escape(t("issue.degraded"))) not in hosted_page
    assert str(escape(t("issue.degraded"))) in own_page
    assert str(escape(t("issue.degraded_hosted"))) not in own_page


def test_a_hosted_page_footer_names_no_llm_information(tmp_path) -> None:
    content = _priced_issue()
    t = translator(content.output_language or "en")
    link = {"link": ("a", {"href": PROJECT_URL})}
    own_footer = t(
        "issue.generated_by",
        tokens=content.usage.total_tokens,
        calls=content.usage.api_calls,
        elements=link,
    )

    hosted_page = html_digest.HtmlDigestWriter(
        tmp_path, links=READER_SITE_LINKS, hosted=True
    ).render(content)
    own_page = html_digest.HtmlDigestWriter(tmp_path).render(content)

    assert f"// {t('mail.generated_by', elements=link)}</div>" in hosted_page
    assert own_footer not in hosted_page
    assert "can be wrong" not in hosted_page
    assert own_footer in own_page


async def test_a_hosted_mail_that_cannot_be_stored_fails_soft_and_a_rerun_overwrites_it() -> None:
    content = _priced_issue()
    db = SqliteD1()

    refused = await keep_digest_mail(db, content)

    assert refused["status"] == "failed"
    apply_hosted_schema(db)
    await keep_digest_mail(db, content, "https://a.test/one")
    await keep_digest_mail(db, content, "https://a.test/two")
    [mail] = db.query("SELECT text FROM digest_mails").rows
    assert "https://a.test/two" in mail["text"]


TEASER_PAGE = "https://a.test/posts/1"
PAGE_GATEWAY = "http://pages.cyris/t/alpha/page"
PAGE_HTML = (
    "<html><body><article><p>"
    + " ".join(f"Paragraph {i} of the article's own page goes on." for i in range(30))
    + "</p></article></body></html>"
)


def _teaser_of_a() -> Article:
    return Article(
        id=TEASER_PAGE,
        title="A teaser",
        url=TEASER_PAGE,
        content="One sentence.",
        published_at=datetime(2026, 12, 21, tzinfo=UTC),
        source_name="A",
        source_lane=Lane.READ,
    )


async def _pages_read(deps) -> tuple[int, int, str]:
    """How often the site and the page gateway were asked as `deps` read one teaser both ways, and
    the text the beside-the-run reader gave it."""
    async with respx.mock:
        page = httpx.Response(200, text=PAGE_HTML, headers={"Content-Type": "text/html"})
        site = respx.get(TEASER_PAGE).mock(return_value=page)
        gateway = respx.get(PAGE_GATEWAY, params={"url": TEASER_PAGE}).mock(return_value=page)
        await deps.lengthen_articles([_teaser_of_a()], summarize_snippet_length=1000)
        async with deps.read_pages([_teaser_of_a()], summarize_snippet_length=1000) as pages:
            (out,) = await pages([_teaser_of_a()])
    return site.call_count, gateway.call_count, out.content


async def test_a_run_started_with_no_internet_reads_its_pages_through_its_own_page_gateway(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Worker starts it so when the tenant's flag is on (ADR-0118); the site is never asked."""
    cfg, _ = hosted_cfg
    monkeypatch.setenv("CYRIS_RUN_NO_INTERNET", "1")

    site, gateway, text = await _pages_read(bootstrap.build_deps(cfg, fetch_pages=True))

    assert (site, gateway) == (0, 2)
    assert "Paragraph 29" in text


async def test_a_run_started_with_the_internet_reads_its_pages_from_their_sites(
    hosted_cfg, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = hosted_cfg
    monkeypatch.delenv("CYRIS_RUN_NO_INTERNET", raising=False)

    site, gateway, text = await _pages_read(bootstrap.build_deps(cfg, fetch_pages=True))

    assert (site, gateway) == (2, 0)
    assert "Paragraph 29" in text
