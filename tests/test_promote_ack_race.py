"""A vote cast while a sync runs survives that sync's ACK (promote Worker `/ack` by key).

The real Worker (`workers/promote/src/index.js`) runs in a node subprocess over an in-memory KV, and
the real client functions (`pull_promotions`, `ack_promotions`, `sync_promotions`) talk to it
through a bridge to that subprocess.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from cyris.adapters import promotions
from cyris.adapters.promotions import pull_promotions, sync_promotions

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "workers/promote/src/index.js"
STUB = ROOT / "workers/app/test/timing_safe_equal_stub.js"
pytestmark = [
    pytest.mark.integration,
    pytest.mark.js,
    pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed"),
]

WORKER_URL = "https://promote.test.workers.dev"
VOTE, SYNC = "vote-bearer", "sync-bearer"
URL_A = "https://example.com/a"
URL_B = "https://example.com/b"


# One node process per test holds the Worker over an in-memory KV (listed in key order, as
# Cloudflare KV lists). It reads one JSON step per stdin line and answers one JSON line.
DRIVER = """
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
await import(pathToFileURL(process.argv[1]).href);
const worker = (await import(pathToFileURL(process.argv[2]).href)).default;
const entries = new Map();
const kv = {
  async put(k, v) { entries.set(k, v); },
  async get(k) { return entries.get(k) ?? null; },
  async delete(k) { entries.delete(k); },
  async list({ prefix = "" } = {}) {
    const names = [...entries.keys()].filter((k) => k.startsWith(prefix)).sort();
    return { keys: names.map((name) => ({ name })) };
  },
};
const env = { PROMOTE_VOTE_TOKEN: "@VOTE@", PROMOTE_SYNC_TOKEN: "@SYNC@", PROMOTIONS: kv };
for await (const line of createInterface({ input: process.stdin })) {
  const s = JSON.parse(line);
  if (s.seed) { for (const [k, v] of Object.entries(s.seed)) entries.set(k, v); }
  const reply = { keys: [...entries.keys()].sort() };
  if (!s.seed) {
    const token = s.path === "/promote" ? env.PROMOTE_VOTE_TOKEN : env.PROMOTE_SYNC_TOKEN;
    const res = await worker.fetch(new Request("https://p.example" + s.path, {
      method: s.method,
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: s.body === undefined ? undefined : JSON.stringify(s.body),
    }), env);
    reply.status = res.status;
    reply.body = await res.json();
    reply.keys = [...entries.keys()].sort();
  }
  console.log(JSON.stringify(reply));
}
""".replace("@VOTE@", VOTE).replace("@SYNC@", SYNC)


class Node:
    """The real promote Worker in a node subprocess; `send` runs one step and returns its answer."""

    def __init__(self):
        self.proc = subprocess.Popen(
            ["node", "--input-type=module", "-e", DRIVER, str(STUB), str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def send(self, step: dict) -> dict:
        self.proc.stdin.write(json.dumps(step) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, "the node Worker exited"
        return json.loads(line)

    def queue(self) -> list[dict]:
        return self.send(LIST)["body"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


@pytest.fixture
def node():
    n = Node()
    yield n
    n.close()


def vote(url: str, v: str) -> dict:
    return {"method": "POST", "path": "/promote", "body": {"url": url, "vote": v}}


LIST = {"method": "GET", "path": "/promotions"}


def ack(**body) -> dict:
    return {"method": "POST", "path": "/ack", "body": body}


def test_a_revote_after_the_list_survives_the_ack_by_key(node):
    node.send(vote(URL_A, "up"))
    listed = node.queue()
    assert [p["vote"] for p in listed] == ["up"] and listed[0]["key"].startswith("promote:")
    node.send(vote(URL_A, "down"))
    node.send(ack(urls=[URL_A], keys=[listed[0]["key"]]))
    assert [p["vote"] for p in node.queue()] == ["down"]


def test_the_list_keeps_kv_order_and_each_vote_has_its_own_key(node):
    for step in (vote(URL_A, "up"), vote(URL_A, "down"), vote(URL_B, "up")):
        node.send(step)
    reply = node.send(LIST)
    assert [p["key"] for p in reply["body"]] == reply["keys"]
    assert len(set(reply["keys"])) == 3


def test_an_old_client_acks_by_url_and_clears_every_vote_on_it(node):
    for step in (vote(URL_A, "up"), vote(URL_A, "down"), vote(URL_B, "up")):
        node.send(step)
    node.send(ack(urls=[URL_A]))
    assert [p["url"] for p in node.queue()] == [URL_B]


def test_old_and_new_format_keys_coexist(node):
    sha = hashlib.sha256(URL_A.encode()).hexdigest()
    legacy = json.dumps({"url": URL_A, "vote": "up", "digest_date": None, "ts": "2020-01-01"})
    node.send({"seed": {f"promote:{sha}": legacy}})
    node.send(vote(URL_A, "down"))
    assert sorted(p["vote"] for p in node.queue()) == ["down", "up"]
    node.send(ack(urls=[URL_A], keys=[f"promote:{sha}"]))  # by key: only the legacy one goes
    assert [p["vote"] for p in node.queue()] == ["down"]
    node.send({"seed": {f"promote:{sha}": legacy}})
    node.send(ack(urls=[URL_A]))  # by url alone: both formats go
    assert node.send(LIST)["keys"] == []


def test_a_key_outside_the_queue_is_never_deleted(node):
    node.send({"seed": {"other:x": "{}"}})
    node.send(vote(URL_A, "up"))
    node.send(ack(urls=[], keys=["other:x"]))
    assert "other:x" in node.send(LIST)["keys"] and len(node.queue()) == 1


class _Bridge:
    """Routes the client's httpx calls to the node Worker, and records each ack body."""

    def __init__(self, monkeypatch, node: Node):
        self.node = node
        self.acks: list[dict] = []
        self.on_get = lambda: None
        monkeypatch.setattr(promotions.httpx, "get", self.get)
        monkeypatch.setattr(promotions.httpx, "post", self.post)

    def _answer(self, reply: dict) -> httpx.Response:
        request = httpx.Request("GET", WORKER_URL)
        return httpx.Response(reply["status"], json=reply["body"], request=request)

    def get(self, url, **kw):
        reply = self.node.send(LIST)
        self.on_get()
        return self._answer(reply)

    def post(self, url, json, **kw):
        self.acks.append(json)
        return self._answer(self.node.send(ack(**json)))


class _Store:
    def get_by_urls(self, urls):
        return []

    def record_verdicts(self, **kw):
        pass


def test_the_client_sync_keeps_a_revote_cast_during_it(monkeypatch, node):
    node.send(vote(URL_A, "up"))
    bridge = _Bridge(monkeypatch, node)
    bridge.on_get = lambda: node.send(vote(URL_A, "down"))  # the reader changes their mind mid-sync
    sync_promotions(WORKER_URL, SYNC, _Store())
    assert "keys" in bridge.acks[0]
    assert [p["vote"] for p in node.queue()] == ["down"]


def test_the_client_acks_an_unreadable_entry_that_has_a_url(monkeypatch, node):
    node.send(vote(URL_A, "up"))
    bad_key = "promote:" + "b" * 64 + ":2020-01-01T00:00:00.000Z-aaaa"
    node.send({"seed": {bad_key: json.dumps({"url": URL_B, "vote": 7})}})
    bridge = _Bridge(monkeypatch, node)
    sync_promotions(WORKER_URL, SYNC, _Store())
    assert bad_key in bridge.acks[0]["keys"]
    assert node.queue() == []


def test_a_worker_that_returns_no_key_gets_urls_only(monkeypatch):
    sent = {}
    monkeypatch.setattr(
        promotions.httpx,
        "get",
        lambda *a, **k: httpx.Response(
            200, json=[{"url": URL_A, "vote": "up"}], request=httpx.Request("GET", WORKER_URL)
        ),
    )

    def post(url, json, **kw):
        sent.update(json)
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", WORKER_URL))

    monkeypatch.setattr(promotions.httpx, "post", post)
    assert pull_promotions(WORKER_URL, SYNC).promotions[0].key is None
    sync_promotions(WORKER_URL, SYNC, _Store())
    assert sent == {"urls": [URL_A]}
