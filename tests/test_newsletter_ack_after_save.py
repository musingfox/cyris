"""A run acks newsletter mail only after the store has saved what it yielded (ADR-0083).

An ack deletes the mail from its queue, so an issue acked before its article is stored is lost
for good when the save fails. Both queues are driven through `run_digest`: the self-hosted
Worker's KV (`CloudflareNewsletterSource`, answered by respx) and a hosted tenant's own table
(`TenantNewsletterSource`, answered by the fake gateway).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from fakes import FakeLLM, SqliteD1, make_config
from test_tenant_gateway import FakeGateway

from cyris.adapters.fetch.newsletter_worker_source import (
    UNMATCHED_HOLD_DAYS,
    CloudflareNewsletterSource,
    TenantNewsletterSource,
    own_address_keys,
)
from cyris.adapters.output.html_digest import HtmlDigestWriter
from cyris.adapters.store.d1_store import D1ArticleStore
from cyris.adapters.store.tenant_gateway import GatewayD1Client, apply_hosted_schema
from cyris.bootstrap import Deps
from cyris.config import AgentVaultConfig
from cyris.domain.models import Lane, SourceConfig
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration

WORKER = "https://cyris-newsletter.example.workers.dev"

SOURCES = {
    "Letter": SourceConfig(
        name="Letter",
        lane=Lane.READ,
        tags=["tech"],
        homepage="https://news.example",
        email_match="from:letter@news.example",
    )
}

# The reader: mail from this address is a forward.
READER = own_address_keys("reader@gmail.example")


class SaveFailedError(Exception):
    """What the store raised, as D1 did on 2026-11-28 with an HTTP 429."""


def _mail(id_: str, sender: str, arrived: datetime, text: str = "") -> dict:
    return {
        "id": id_,
        "from": sender,
        "subject": f"Issue {id_}",
        "html": "",
        "text": text or f"This week's letter, {id_}.",
        "date": arrived.isoformat(),
        "received_at": arrived.isoformat(),
    }


def _issue(id_: str) -> dict:
    """An issue of the configured source, which yields one article."""
    return _mail(id_, "letter@news.example", datetime.now(UTC) - timedelta(hours=1))


def _system(id_: str) -> dict:
    """A system sender's mail, past its hold: it yields no article and is acked."""
    return _mail(
        id_,
        "forwarding-noreply@google.com",
        datetime.now(UTC) - timedelta(days=UNMATCHED_HOLD_DAYS + 1),
    )


def _unreadable_forward(id_: str) -> dict:
    """The reader's forward whose quoted sender cannot be read, inside its hold: it is held."""
    return _mail(
        id_,
        "reader@gmail.example",
        datetime.now(UTC) - timedelta(hours=1),
        text="De : The Letter <letter@news.example>\n\nThis week's letter.",
    )


class KvQueue:
    """The self-hosted newsletter Worker's queue, answered by respx."""

    def __init__(self, items: list[dict]) -> None:
        self.mock = respx.mock(assert_all_called=False)
        self.mock.get(f"{WORKER}/newsletters").mock(return_value=httpx.Response(200, json=items))
        self.mock.post(f"{WORKER}/ack").mock(side_effect=self._ack)
        # Kept here, as the router forgets its calls when its context ends.
        self._acked: list[str] = []
        self.source = CloudflareNewsletterSource(WORKER, "tok", own_addresses=READER)

    def _ack(self, request: httpx.Request) -> httpx.Response:
        self._acked.extend(json.loads(request.content)["ids"])
        return httpx.Response(200, json={})

    def acked(self) -> list[str]:
        return sorted(self._acked)


class TenantQueue:
    """A hosted tenant's `newsletters` table, behind the fake gateway."""

    def __init__(self, items: list[dict]) -> None:
        self.gateway = FakeGateway("alpha")
        apply_hosted_schema(self.gateway.db)
        for item in items:
            self.gateway.db.query(
                "INSERT INTO newsletters (id, sender, subject, html, text, date, headers, "
                "received_at) VALUES (?, ?, ?, ?, ?, ?, '[]', ?)",
                [item["id"], item["from"], item["subject"], item["html"], item["text"]]
                + [item["date"], item["received_at"]],
            )
        client = GatewayD1Client("alpha")
        client._http = httpx.Client(transport=httpx.MockTransport(self.gateway))
        # No route: the gateway is reached through its own transport, and nothing else is.
        self.mock = respx.mock(assert_all_called=False)
        self.source = TenantNewsletterSource(client, own_addresses=READER)

    def acked(self) -> list[str]:
        return sorted(
            i
            for request in self.gateway.requests
            if (body := json.loads(request.content))["sql"].startswith("DELETE")
            for i in body["params"]
        )


QUEUES = [pytest.param(KvQueue, id="self-hosted"), pytest.param(TenantQueue, id="hosted")]


def _deps(tmp_path: Path, queue, *, save_fails: bool = False) -> tuple[Deps, list[list[str]]]:
    """A run over `queue` alone; each save records what the queue had acked when it began."""
    vault = tmp_path / "vault"
    vault.mkdir()
    store = D1ArticleStore(SqliteD1())
    acked_at_save: list[list[str]] = []
    real_save = store.save

    def save(articles, now=None):
        acked_at_save.append(queue.acked())
        if save_fails:
            raise SaveFailedError("D1 HTTP 429")
        return real_save(articles, now)

    store.save = save
    deps = Deps(
        cfg=make_config(agent_vault=AgentVaultConfig(path=vault), sources=SOURCES),
        store=store,
        llm=FakeLLM(),
        fetch_sources=[queue.source],
        html_writer=HtmlDigestWriter(tmp_path / "html"),
        sync_promotions=None,
        log_usage=lambda content: None,
        ack_newsletters=queue.source.ack_processed,
    )
    return deps, acked_at_save


@pytest.mark.parametrize("make_queue", QUEUES)
async def test_a_save_that_raises_acks_nothing_so_the_next_run_reads_the_mail(
    tmp_path: Path, make_queue
) -> None:
    queue = make_queue([_issue("nl:1"), _system("nl:2")])
    deps, acked_at_save = _deps(tmp_path, queue, save_fails=True)

    with queue.mock, pytest.raises(SaveFailedError):
        await run_digest(deps, RunOptions())

    assert acked_at_save == [[]]
    assert queue.acked() == []


@pytest.mark.parametrize("make_queue", QUEUES)
async def test_a_saved_run_then_acks_exactly_the_mail_it_processed(
    tmp_path: Path, make_queue
) -> None:
    queue = make_queue([_issue("nl:1"), _system("nl:2"), _unreadable_forward("nl:3")])
    deps, acked_at_save = _deps(tmp_path, queue)

    with queue.mock:
        await run_digest(deps, RunOptions())

    # Nothing was acked when the save began; after it, the issue and the article-less mail
    # are, and the held forward is not.
    assert acked_at_save == [[]]
    assert queue.acked() == ["nl:1", "nl:2"]


@pytest.mark.parametrize("make_queue", QUEUES)
async def test_a_pull_of_only_article_less_mail_is_acked(tmp_path: Path, make_queue) -> None:
    queue = make_queue([_system("nl:1"), _system("nl:2")])
    deps, acked_at_save = _deps(tmp_path, queue)

    with queue.mock:
        report = await run_digest(deps, RunOptions())

    assert report.status == "no_articles"
    assert acked_at_save == []
    assert queue.acked() == ["nl:1", "nl:2"]
