#!/usr/bin/env python3
"""Drive /settings in headless Chromium and check what a reader actually gets.

pytest holds the settings page's markup and CSS, but not what its script does
in a browser: which category a hash opens, when Save can be pressed, where a
result appears, how the source editor behaves, and whether the page fits a
phone. This runs those checks against a real `TriageServer`, served in-process
from fixtures whose stores live in memory, so what a check wrote can be read
back afterwards.

Every check carries a sabotage that breaks the thing it reads. `--self-test`
runs each check clean, where it must pass, and sabotaged, where it must fail,
so a check that cannot fail is reported rather than trusted.

The browser half, which knows no page, is `cdp_probe.py`, shared with the raw
page's probe.

This script must never be collected by pytest: it needs Chromium and Node,
which makes it a reviewer-run gate rather than a test. Importing it is safe,
and `tests/test_css_receipt.py` does so to check its fixtures and registry.
"""

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiohttp
from aiohttp import web
from build_shared_settings import account_terms
from cdp_probe import (
    Check,
    at_largest_type_scale,
    base_prelude,
    chromium,
    largest_twin,
    require_node,
    restyle,
    run_all,
    serve,
)
from css_computed import find_browser

from cyris.adapters.notify import mask_discord_webhook_url
from cyris.adapters.output.hosted_pages import READER_SITE_LINKS
from cyris.adapters.store.feed_health import FeedHealth
from cyris.config import GRADE_D_KEYS, LLMProviderConfig
from cyris.diagnostics.doctor import Check as DoctorCheck
from cyris.domain.models import Lane, SourceConfig, TrackedTopic
from cyris.entrypoints.triage_server import TriageServer, render_settings_page
from cyris.i18n import Translator, translator
from cyris.service_layer.prompts import _language_names

# Named rather than random so a leak test can look for exactly these strings.
SENTINEL_KEY = "cyris-probe-sentinel-key"
STORED_WEBHOOK = "https://discord.com/api/webhooks/123/abcTOKEN"
OFFLINE_DETAIL = "cyris-probe: answered offline"

# What /api/settings must resolve inside the probe environment. Asserted from the
# server's answer, not from the variables this script set, because a key can
# also arrive from somewhere this script does not control.
EXPECTED_READINESS = {
    "anthropic": True,
    "gemini": True,
    "openai": False,
    "workers_ai": False,
    "ai_gateway": False,
    "none": True,
}


class FakeSettings:
    """Stands in for `D1Settings` and records every write the page makes."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def set(self, values: dict) -> None:
        self.calls.append(dict(values))


class FakeFeedHealth:
    """Stands in for `D1FeedHealth`: Hacker News keeps failing, Simon Willison is fine."""

    def read(self) -> dict[str, FeedHealth]:
        recent = datetime.now(UTC).isoformat()
        return {
            "Hacker News": FeedHealth("Hacker News", 3, "HTTP 503", recent, None, recent),
            "Simon Willison": FeedHealth("Simon Willison", 0, None, None, recent, recent),
        }


class FakeSourceStore:
    """Stands in for the D1 `sources` table; `sources` is the receipt."""

    def __init__(self, sources: dict[str, SourceConfig]) -> None:
        self.sources = sources

    def list_sources(self) -> dict[str, SourceConfig]:
        return dict(self.sources)

    def upsert(self, source: SourceConfig) -> None:
        self.sources[source.name] = source

    def delete(self, name: str) -> int:
        return 1 if self.sources.pop(name, None) else 0

    def set_review(self, name: str, review: str | None) -> int:
        if name not in self.sources:
            return 0
        self.sources[name] = self.sources[name].model_copy(update={"review": review})
        return 1


class FakeTopicStore:
    """Stands in for the D1 `tracked_topics` table; `topics` is the receipt."""

    def __init__(self, topics: dict[str, TrackedTopic]) -> None:
        self.topics = topics

    def list_topics(self) -> list[TrackedTopic]:
        return [self.topics[name] for name in sorted(self.topics)]

    def upsert(self, topic: TrackedTopic) -> None:
        self.topics[topic.name] = topic

    def delete(self, name: str) -> int:
        return 1 if self.topics.pop(name, None) else 0


# The probe values embed with workers_ai's default model, @cf/baai/bge-m3.
PROBE_EMBEDDING_MODEL = "@cf/baai/bge-m3"


def _seed_topics() -> dict[str, TrackedTopic]:
    listed = [
        TrackedTopic(
            name="Anthropic",
            description="The company that makes Claude",
            threshold=0.55,
            model=PROBE_EMBEDDING_MODEL,
        ),
        # Set for a model the probe deployment does not embed with: the run skips it.
        TrackedTopic(
            name="Chips",
            description="Semiconductor makers and export rules",
            threshold=0.7,
            model="gemini-embedding-001",
        ),
    ]
    return {topic.name: topic for topic in listed}


def _seed_sources() -> dict[str, SourceConfig]:
    listed = [
        SourceConfig(
            name="Simon Willison",
            type="rss",
            lane=Lane.READ,
            url="https://simonwillison.net/atom/everything/",
            tags=["ai", "tools"],
        ),
        SourceConfig(
            name="Hacker News",
            type="rss",
            lane=Lane.SKIM,
            url="https://hnrss.org/frontpage?points=200",
            tags=["news", "tech"],
        ),
        SourceConfig(
            name="曼報",
            type="newsletter",
            lane=Lane.READ,
            email_match="from:manpao@substack.com",
            homepage="https://manpaoreport.com",
            tags=["business"],
        ),
        # Markup as a name: the page must print it, never parse it.
        SourceConfig(
            name="<b>x</b>", type="rss", lane=Lane.FOLLOW, url="https://example.test/x.xml"
        ),
    ]
    return {source.name: source for source in listed}


_PROBE_VALUES = {
    "general.digest_schedule": ["08:00", "20:00"],
    "general.timezone": "Asia/Taipei",
    "general.digest_window_hours": 24,
    "general.ingest_window_days": 8,
    "llm_provider.provider": "gemini",
    "llm_provider.model": "",
    "llm_provider.reasoning_effort": "default",
    "notify.discord_webhook_url": STORED_WEBHOOK,
    "notify.email_to": "",
    "notify.email_from": "",
    "notify.own_addresses": "",
    "digest.max_articles_per_digest": 200,
    "digest.scoring_snippet_length": 1000,
    "digest.summarize_snippet_length": 1000,
    "digest.filter_snippet_length": 500,
    # The page is worded in the stored language (ADR-0027); the checks read English copy.
    "digest.output_language": "en",
    "interface.language": "",
    "interface.theme": "system",
    "digest.style_prompt": "x",
    "digest.type_scale": 1,
    "digest.rank_by_preference": False,
    "digest.summarize_follow": False,
    "digest.preference_source": "cosine",
    "digest.vote_half_life_days": 7,
    "digest.topic_lifetime_days": 7,
    "routing.score_threshold": 70,
    "vote_similarity.enabled": False,
    "vote_similarity.provider": "workers_ai",
    "vote_similarity.model": "",
    "vote_similarity.max_seeds": 200,
}
# Every runtime setting set, so no check meets a missing-value marker it did not ask
# for; a key the registry adds without a value here fails at import.
PROBE_VALUES = {key: _PROBE_VALUES[key] for key in GRADE_D_KEYS}
# The page's words as the catalog of the stored language gives them, so a check reads
# what the page says in the language its fixture stores, not an English literal.
PAGE = translator(PROBE_VALUES["digest.output_language"])
# The maximum line each cap in `capped-fields-say-their-most-in-words` has, by the cap.
MAXIMA_WORDS = {n: PAGE("settings.max_value", max=n) for n in (400, 1000, 2000, 4000)}
# The words a failed hours save puts before its error.
HOURS_NOT_SAVED = json.dumps(PAGE("settings.hours_not_saved", error=""))


def hour_saved(hour: str) -> str:
    """The words a saved single publish hour starts its notice with, as a JS string."""
    return json.dumps(PAGE("settings.hour_saved", morning=hour, note="").rstrip())


@dataclass
class Fixture:
    """One server and the in-memory stores a check reads its receipt from.

    `values` is the server's own snapshot of the settings home, so a check's
    setup can leave a key unset. `mcp` is the hosted token routes' state: the `token` the digest
    holds, as `GET /api/account/mcp` answers it, and every call made of them, in order.
    """

    app: web.Application
    settings: FakeSettings | None
    sources: dict[str, SourceConfig]
    values: dict
    topics: dict[str, TrackedTopic] = field(default_factory=dict)
    mcp: dict = field(default_factory=dict)


# The MCP tokens the hosted Worker would make, the first and then the one that replaces it, the
# endpoint its answers name, and when each was made, as the page writes it in the tenant's zone.
MCP_TOKEN = "cyris_mcp_probe_secret"
MCP_TOKEN_SECOND = "cyris_mcp_probe_second"
MCP_ENDPOINT = "https://app.cyris.example/mcp"
MCP_MADE_AT = "2026-10-20T02:00:00+00:00"
MCP_MADE_SHOWN = "2026-10-20 10:00"
MCP_ZONE = "Asia/Taipei"


def mcp_command(token: str) -> str:
    """The Claude Code line the Worker answers with a token it made (`connectCommand`)."""
    return (
        f"claude mcp add --transport http cyris {MCP_ENDPOINT}"
        f' --header "Authorization: Bearer {token}"'
    )


def _mcp_routes(server: TriageServer, mcp: dict) -> None:
    """The hosted Worker's `/api/account/mcp` (workers/app/src/hosted_mcp_tokens.js), over `mcp`."""
    mcp.update(token=None, calls=[], made=0)

    async def read_token(request: web.Request) -> web.Response:
        answer = {"ok": True, "token": mcp["token"], "time_zone": MCP_ZONE}
        return web.json_response({**answer, "endpoint": MCP_ENDPOINT})

    async def make_token(request: web.Request) -> web.Response:
        replace = (await request.json()).get("replace") is True
        mcp["calls"].append(("POST", replace))
        if mcp["token"] and not replace:
            refused = {"ok": False, "error": PAGE("mcp_token.refused_held"), "reason": "mcp_held"}
            return web.json_response(refused, status=409)
        token = [MCP_TOKEN, MCP_TOKEN_SECOND][min(mcp["made"], 1)]
        replaced = mcp["token"] is not None
        mcp["made"] += 1
        mcp["token"] = {"created_at": MCP_MADE_AT, "manages_sources": True}
        return web.json_response(
            {
                "ok": True,
                "token": token,
                "created_at": MCP_MADE_AT,
                "time_zone": MCP_ZONE,
                "replaced": replaced,
                "endpoint": MCP_ENDPOINT,
                "command": mcp_command(token),
                "note": PAGE("mcp_token.replaced" if replaced else "mcp_token.created"),
            }
        )

    async def revoke_token(request: web.Request) -> web.Response:
        mcp["calls"].append(("DELETE", None))
        revoked, mcp["token"] = mcp["token"] is not None, None
        note = PAGE("mcp_token.revoked" if revoked else "mcp_token.none_held")
        return web.json_response({"ok": True, "revoked": revoked, "token": None, "note": note})

    server._app.router.add_get("/api/account/mcp", read_token)
    server._app.router.add_post("/api/account/mcp", make_token)
    server._app.router.add_delete("/api/account/mcp", revoke_token)

    async def disconnect_tools(request: web.Request) -> web.Response:
        mcp["calls"].append(("DISCONNECT", None))
        mcp_tokens, mcp["token"] = int(mcp["token"] is not None), None
        note = PAGE("settings.ai_tools_disconnected")
        answer = {"ok": True, "connections": 1, "mcp_tokens": mcp_tokens, "note": note}
        return web.json_response(answer)

    server._app.router.add_post("/api/account/disconnect-tools", disconnect_tools)


def build_fixture(kind: str) -> Fixture:
    """A `readonly` deployment (no settings store, no source table) or a `writable` one.

    `writable-largest` is `writable` with the page served at the largest type size;
    `writable-health` is `writable` with one feed failing; `writable-topics` is
    `writable` with two tracked topics, one set for another embedding model;
    `writable-account` is `writable` as the hosted Worker serves it, with the AI tools and Account
    categories and the MCP token routes (`/api/account/mcp`) it answers, the digest holding no
    token; `writable-account-largest` is that at the largest type size;
    Every other writable fixture tracks no topic, so `rowNames` reads sources alone.
    """
    common = {"values": PROBE_VALUES, "sources": _seed_sources()}
    if kind == "readonly":
        server = TriageServer(**common)
        return Fixture(server._app, None, server._sources, server._values)
    if kind in (
        "writable",
        "writable-largest",
        "writable-health",
        "writable-topics",
        "writable-account",
        "writable-account-largest",
    ):
        settings = FakeSettings()
        store = FakeSourceStore(_seed_sources())
        topics = FakeTopicStore(_seed_topics() if kind == "writable-topics" else {})
        # Health only where a check asks for it: its line sits in the name cell
        # that `rowNames` reads.
        health = FakeFeedHealth() if kind == "writable-health" else None
        server = TriageServer(
            settings=settings,
            source_store=store,
            feed_health=health,
            topic_store=topics,
            **common,
        )
        mcp: dict = {}
        if kind.startswith("writable-account"):
            account = account_terms()
            server._settings_page = lambda language: render_settings_page(
                language, READER_SITE_LINKS, account
            )
            _mcp_routes(server, mcp)
        if kind in ("writable-largest", "writable-account-largest"):
            render = server._settings_page
            server._settings_page = lambda language: at_largest_type_scale(render(language))
        return Fixture(
            server._app,
            settings,
            store.sources,
            server._values,
            topics.topics,
            mcp,
        )
    raise ValueError(f"unknown fixture {kind!r}")


@contextlib.contextmanager
def probe_environment() -> Iterator[SimpleNamespace]:
    """Pin the provider keys, and answer the LLM, embedder and Discord probes offline.

    Runs from an empty directory so no `.env` there can bind a key. Yields the
    patched probes so a caller can see they were the ones answering.
    """
    absent = {
        LLMProviderConfig(provider="openai", model="").api_key_env_var,
        LLMProviderConfig(provider="workers_ai", model="").api_key_env_var,
        # workers_ai falls back to these, so removing its own variable is not enough.
        "CLOUDFLARE_EMBEDDING_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
    }
    offline = DoctorCheck(name="probe", status="ok", detail=OFFLINE_DETAIL)
    llm = mock.AsyncMock(return_value=offline)
    embedder = mock.AsyncMock(return_value=offline)
    discord = mock.AsyncMock(return_value=offline)
    present = {"GEMINI_API_KEY": SENTINEL_KEY, "ANTHROPIC_API_KEY": SENTINEL_KEY}
    with (
        tempfile.TemporaryDirectory(prefix="settings-probe-") as home,
        contextlib.chdir(home),
        mock.patch.dict(os.environ, present),
        mock.patch("cyris.diagnostics.doctor.probe_llm", llm),
        mock.patch("cyris.entrypoints.triage_server.probe_embedder", embedder),
        mock.patch("cyris.entrypoints.triage_server.probe_discord", discord),
    ):
        for name in absent:
            os.environ.pop(name, None)
        yield SimpleNamespace(llm=llm, embedder=embedder, discord=discord)


# Installed before the page loads: the settings request never answers.
HOLD_SETTINGS = """
const realFetch = window.fetch;
window.fetch = (input, init) =>
  String(input).endsWith("/api/settings") && !(init && init.method)
    ? new Promise(() => {})
    : realFetch(input, init);
"""


# Installed before the page loads: the settings answer reports no provider key.
NO_KEYS = """
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/settings") || (init && init.method)) return res;
  const data = await res.json();
  data.providers.forEach((provider) => { provider.configured = false; });
  return new Response(JSON.stringify(data), {status: res.status, headers: res.headers});
};
"""


def rewrite_post(path: str, mutation: str, method: str = "POST") -> str:
    """A preload that changes the body of the page's `method` request to `path` before it leaves.

    A block, so its `realFetch` does not clash with the one a `logged` preload declares.
    """
    return f"""
{{
const realFetch = window.fetch;
window.fetch = (input, init) => {{
  if (String(input).endsWith({json.dumps(path)}) && init && init.method === {json.dumps(method)}) {{
    const body = JSON.parse(init.body);
    {mutation}
    init = {{...init, body: JSON.stringify(body)}};
  }}
  return realFetch(input, init);
}};
}}
"""


def _stored(name: str, **wanted) -> Callable[[Fixture], str | None]:
    """A receipt: the source store holds `name` with exactly these field values."""

    def receipt(fixture: Fixture) -> str | None:
        source = fixture.sources.get(name)
        if source is None:
            return f"{name} is not stored"
        wrong = {k: getattr(source, k) for k, v in wanted.items() if getattr(source, k) != v}
        return f"{name} stored {wrong}" if wrong else None

    return receipt


def _topic_stored(name: str, **wanted) -> Callable[[Fixture], str | None]:
    """A receipt: the topic store holds `name` with exactly these field values."""

    def receipt(fixture: Fixture) -> str | None:
        topic = fixture.topics.get(name)
        if topic is None:
            return f"{name} is not stored"
        wrong = {k: getattr(topic, k) for k, v in wanted.items() if getattr(topic, k) != v}
        return f"{name} stored {wrong}" if wrong else None

    return receipt


def _topic_gone(name: str) -> Callable[[Fixture], str | None]:
    """A receipt: the topic store no longer holds `name`."""
    return lambda fixture: f"{name} is still stored" if name in fixture.topics else None


def _last_call(wanted: dict) -> Callable[[Fixture], str | None]:
    """A receipt: the settings store's last write was exactly `wanted`."""

    def receipt(fixture: Fixture) -> str | None:
        calls = fixture.settings.calls
        return None if calls and calls[-1] == wanted else f"settings writes: {calls}"

    return receipt


NEW_WEBHOOK = "https://discord.com/api/webhooks/9/NEWTOKEN"
NEW_WEBHOOK_MASKED = mask_discord_webhook_url(NEW_WEBHOOK)

SAVE_STYLE = """
await settingsLoaded();
setValue($("#style-prompt"), "Short");
saveOf("digest").click();
await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled, "the save");
"""

# Pick a type size in the Digest form and save it; `value` is the option's.
SAVE_TYPE_SCALE = """
await settingsLoaded();
setValue($("#type-scale"), "{value}");
saveOf("digest").click();
await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled, "the save");
"""


def reject_get(path: str) -> str:
    """A preload under which the page's GET of `path` fails as a network error would."""
    return f"""
const realFetch = window.fetch;
window.fetch = (input, init) =>
  String(input).endsWith({json.dumps(path)}) && !(init && init.method)
    ? Promise.reject(new TypeError("boom"))
    : realFetch(input, init);
"""


def answer_get(path: str, answer: str) -> str:
    """A preload under which the page's GET of `path` gets `answer`, a JS promise, instead."""
    return f"""
const realFetch = window.fetch;
window.fetch = (input, init) =>
  String(input).endsWith({json.dumps(path)}) && [undefined, "GET"].includes(init && init.method)
    ? {answer}
    : realFetch(input, init);
"""


# Installed before the page loads: the sources request never answers.
HOLD_SOURCES = answer_get("/api/sources", "new Promise(() => {})")


SIGN_IN_AGAIN = "Your session has expired. Reload the page to sign in again."
# What Access answers a reader whose session has expired, or who it does not admit: a redirect
# the page cannot follow. Then the app Worker's own 403, when Access is not set up here.
REDIRECTED = 'Promise.resolve({type: "opaqueredirect", status: 0, ok: false})'
SESSION_EXPIRED = REDIRECTED
ACCESS_OFF = (
    'Promise.resolve(new Response(JSON.stringify({error: "forbidden"}), '
    '{status: 403, headers: {"Content-Type": "application/json"}}))'
)
ACCESS_NOT_SET_UP = (
    "Access is not set up for this deployment. Ask the operator to finish the Cloudflare "
    "Access setup, then reload the page."
)

# What the app Worker's /api/vote answers a signed-in reader, and what a local `TriageServer`
# on its SQLite file answers too (ADR-0044). One with no such store, or on D1, adds
# `"votes": false`, which leaves the vote controls closed.
SIGNED_IN = (
    "Promise.resolve(new Response(JSON.stringify({authorized: true}), "
    '{headers: {"Content-Type": "application/json"}}))'
)
# What the hosted Worker's /api/vote answers a page carrying a signed-in reader's vote token, as
# workers/app/src/hosted_vote.js's `PROBE` holds it; the Worker puts that token in the settings page
# it serves a session (workers/app/test/hosted_shared_settings.test.js).
HOSTED_PROBE = re.search(
    r"^export const PROBE = (\{[^}]*\});$",
    (Path(__file__).resolve().parents[1] / "workers/app/src/hosted_vote.js").read_text("utf-8"),
    re.M,
)[1]
HOSTED_SIGNED_IN = (
    f"Promise.resolve(new Response(JSON.stringify({HOSTED_PROBE}), "
    '{headers: {"Content-Type": "application/json"}}))'
)


def answer_post(path: str, answer: str, method: str = "POST") -> str:
    """A preload under which the page's `method` request to `path` gets `answer`, a JS promise."""
    return f"""
const realFetch = window.fetch;
window.fetch = (input, init) =>
  String(input).endsWith({json.dumps(path)}) && init && init.method === {json.dumps(method)}
    ? {answer}
    : realFetch(input, init);
"""


def also_post(when: str, path: str, body: dict) -> str:
    """A preload that sends an extra POST to `path` whenever the page POSTs to `when`."""
    return f"""
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  if (String(input).endsWith({json.dumps(when)}) && init && init.method === "POST") {{
    await realFetch({json.dumps(path)}, {{method: "POST",
      headers: {{"Content-Type": "application/json"}}, body: {json.dumps(json.dumps(body))}}});
  }}
  return realFetch(input, init);
}};
"""


def hold_post(path: str) -> str:
    """A preload that counts the page's POSTs to `path` and holds each until `__release()`."""
    return answer_post(
        path,
        """(window.__posts = (window.__posts || 0) + 1, new Promise((resolve) => {
          window.__release = () => resolve(realFetch(input, init));
        }))""",
    )


def hold_delete() -> str:
    """A preload that holds the page's DELETE of a source until `__release()`."""
    return """
const realFetch = window.fetch;
window.fetch = (input, init) =>
  String(input).includes("/api/sources/") && init && init.method === "DELETE"
    ? new Promise((resolve) => { window.__release = () => resolve(realFetch(input, init)); })
    : realFetch(input, init);
"""


def refuse_post(path: str, error: str, field: str) -> str:
    """A preload under which the page's POST to `path` is refused for `field`."""
    body = json.dumps(json.dumps({"ok": False, "error": error, "field": field}))
    return answer_post(
        path,
        f"""Promise.resolve(new Response({body},
          {{status: 400, headers: {{"Content-Type": "application/json"}}}}))""",
    )


SAVE_BAD_TIMEZONE = """
await settingsLoaded();
offer($("#timezone"), "Mars/Base");
saveOf("digest").click();
await waitFor(() => settled(noticeOf("digest")), "the refusal");
"""
TIMEZONE_REFUSED = "Timezone: 'Mars/Base' is not a timezone this server knows"

MODEL_REFUSED = "typo refused: 404\nCheck the model name, then save again."
EMBEDDER_REFUSED = "CLOUDFLARE_EMBEDDING_API_TOKEN is not set\nSet it, or save with it off."

# The color --warn resolves to, for comparing a border against.
WARN = """
const warnOf = () => {
  const swatch = document.createElement("span");
  swatch.style.color = "var(--warn)";
  document.body.append(swatch);
  const color = getComputedStyle(swatch).color;
  swatch.remove();
  return color;
};
"""


# Per save: where it starts, the POST it sends, the change that sends it, the
# notice it reports in, and what that notice says while the POST is out.
BUSY = {
    "digest": (
        "/settings#digest",
        "/api/settings/values",
        """setValue($("#style-prompt"), "Short");""",
        "digest",
        PAGE("settings.saving"),
    ),
    "pipeline": (
        "/settings#pipeline",
        "/api/settings/values",
        """setValue($("#window-hours"), "12");""",
        "pipeline",
        PAGE("settings.saving"),
    ),
    "model-vote-off": (
        "/settings#model",
        "/api/settings/vote-similarity",
        """setValue($("#vote-seeds"), "50");""",
        "model",
        PAGE("settings.saving"),
    ),
    "discord": (
        "/settings#notifications",
        "/api/settings/notify",
        f"""setValue($("#discord-webhook"), {json.dumps(NEW_WEBHOOK)});""",
        "notifications",
        PAGE("settings.checking_discord"),
    ),
    "email": (
        "/settings#notifications",
        "/api/settings/email",
        """setValue($("#email-to"), "me@example.org");
        setValue($("#email-from"), "d@example.org");""",
        "notifications",
        PAGE("settings.sending_test"),
    ),
}

EDITED_WEBHOOK = "https://discord.com/api/webhooks/7/EDITEDTOKEN"

# Per settings form: the POST its Save sends, a change that makes it dirty, and
# a second change typed while that save is in flight.
IN_FLIGHT = {
    "model": (
        "/api/settings",
        """$('input[value="anthropic"]').click();""",
        """setValue($("#model-input"), "edited-model");""",
    ),
    "digest": (
        "/api/settings/values",
        """setValue($("#style-prompt"), "Short");""",
        """setValue($("#style-prompt"), "Shorter");""",
    ),
    "notifications": (
        "/api/settings/notify",
        f"""setValue($("#discord-webhook"), {json.dumps(NEW_WEBHOOK)});""",
        f"""setValue($("#discord-webhook"), {json.dumps(EDITED_WEBHOOK)});""",
    ),
}


def _save_edit_during(tab: str) -> str:
    """Act: change the form, press Save, then edit and press Save again while it is held."""
    _, change, edit = IN_FLIGHT[tab]
    return f"""
await settingsLoaded();
{change}
saveOf("{tab}").click();
await waitFor(() => window.__release, "the held save");
{edit}
saveOf("{tab}").click();
"""


def _calls(wanted: list[dict]) -> Callable[[Fixture], str | None]:
    """A receipt: the settings store received exactly these writes, in order."""

    def receipt(fixture: Fixture) -> str | None:
        calls = fixture.settings.calls
        return None if calls == wanted else f"settings writes: {calls}"

    return receipt


ARM_RETIRE = """
await openRow("Hacker News");
editorAct("retire").click();
"""

# A browser dialog would block the page, so calling one is recorded and refused.
REFUSE_CONFIRM = """
window.confirm = () => { window.__confirmCalled = true; throw new Error("confirm called"); };
"""

# Swallows a press on an armed Retire, so the second press does nothing.
IGNORE_ARMED_RETIRE = """
document.addEventListener("click", (event) => {
  if (event.target.closest('[data-act="retire"].armed')) event.stopImmediatePropagation();
}, true);
"""

# A sabotage: focus() stops working, so nothing the page does can move focus.
NO_FOCUS = """HTMLElement.prototype.focus = function () {};"""

# A sabotage: the page hears no key, as if it listened for none.
IGNORE_KEYS = """
document.addEventListener("keydown", (event) => event.stopImmediatePropagation(), true);
"""


def _keep_only(name: str) -> Callable[[Fixture], None]:
    """A setup: the source table holds `name` alone."""

    def setup(fixture: Fixture) -> None:
        for other in [n for n in fixture.sources if n != name]:
            fixture.sources.pop(other)

    return setup


# Installed before the page loads: every DELETE of a source is refused. The
# server refuses none by itself — retiring the last source is allowed — so a
# check that reads a failed retire stubs one here. The answer comes late, as a
# server's would: answered at once, the button is enabled again before focus
# drops, and a focus check passes with focus() broken.
ANSWER_DELETE_REFUSED = """
const realFetch = window.fetch;
const refused = JSON.stringify({ok: false, error: "Could not retire it."});
window.fetch = (input, init) =>
  String(input).includes("/api/sources/") && init && init.method === "DELETE"
    ? new Promise((resolve) => setTimeout(() => resolve(new Response(refused,
        {status: 500, headers: {"Content-Type": "application/json"}})), 100))
    : realFetch(input, init);
"""


# Installed before the page loads: every POST body the page sends, in order. A
# block, so a sabotage preload can declare its own `realFetch` beside it.
RECORD_POSTS = """
{
  const realFetch = window.fetch;
  window.__sent = [];
  window.fetch = (input, init) => {
    if (init && init.method === "POST") window.__sent.push([String(input), JSON.parse(init.body)]);
    return realFetch(input, init);
  };
}
"""


def _still_listed(name: str) -> Callable[[Fixture], str | None]:
    return lambda fixture: None if name in fixture.sources else f"{name} was retired"


def _holding(values: dict) -> Callable[[Fixture], None]:
    """A setup: the settings home holds `values` in place of what it held."""
    return lambda fixture: fixture.values.update(values)


# languages.json's languages, in its order, as the Output language field must offer them.
LANGUAGES = list(_language_names().items())
# What a deployment may hold that neither list offers: a language tag
# languages.json does not list, which the model is still told as written, and
# a zone no browser lists.
UNLISTED = {"digest.output_language": "yue-Hant", "general.timezone": "Cyris/Probe"}
# A deployment that words its pages in Traditional Chinese, and those pages' words.
TRADITIONAL_CHINESE = {"digest.output_language": "zh-Hant"}
CHINESE = translator(TRADITIONAL_CHINESE["digest.output_language"])
# The zone the probe's browser reports as its own (`PIN_ZONE`), so a check knows
# what a field with no stored zone opens on: not the probe's stored Asia/Taipei.
BROWSER_ZONE = "America/Halifax"
PIN_ZONE = f"""{{
const realOptions = Intl.DateTimeFormat.prototype.resolvedOptions;
Intl.DateTimeFormat.prototype.resolvedOptions = function () {{
  return {{...realOptions.call(this), timeZone: {json.dumps(BROWSER_ZONE)}}};
}};
}}"""


# A browser that will not say its own zone: `browserZone()` reads "" from it.
NO_ZONE = """{
const realOptions = Intl.DateTimeFormat.prototype.resolvedOptions;
Intl.DateTimeFormat.prototype.resolvedOptions = function () {
  return {...realOptions.call(this), timeZone: ""};
};
}"""


def rewrite_state(mutation: str) -> str:
    """A preload that changes the page's `GET /api/settings` answer, as `data`, before use."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/settings") || (init && init.method)) return res;
  const data = await res.json();
  {mutation}
  return new Response(JSON.stringify(data), {{status: res.status, headers: res.headers}});
}};
}}
"""


def _unset(*keys: str) -> Callable[[Fixture], None]:
    """A setup: the settings home holds every key but `keys`; none at all when empty."""

    def setup(fixture: Fixture) -> None:
        for key in keys or list(fixture.values):
            fixture.values.pop(key)

    return setup


# The label role's tracking, by the page's language (ui-language.md §3; owner, 2026-12-13):
# 0.1em, and 0.04em in Traditional Chinese.
LABEL_TRACKING = {"en": 0.1, "zh-Hant": 0.04}


def _label_tracking(tag: str) -> Check:
    """Every label the page shows, its category tabs and its field names, tracks as its language
    sets the label role."""
    chinese = tag != "en"
    return Check(
        id="label-tracking" + ("-zh-hant" if chinese else ""),
        fixture="writable" if chinese else "readonly",
        path="/settings#digest",
        setup=_holding(TRADITIONAL_CHINESE) if chinese else None,
        act="""
            await waitFor(() => visible($('label.label[for="output-language"]')), "the fields");
        """,
        script=f"""
            expect(document.documentElement.lang === {json.dumps(tag)},
              `lang: ${{document.documentElement.lang}}`);
            const em = (el) => parseFloat(getComputedStyle(el).letterSpacing)
              / parseFloat(getComputedStyle(el).fontSize);
            const labels = $$(".label").filter(visible);
            expect(labels.some((el) => el.matches("a[data-tab]"))
              && labels.some((el) => el.matches("label")), "no tab or field label shows");
            const off = labels.filter((el) => Math.abs(em(el) - {LABEL_TRACKING[tag]}) > 0.002);
            expect(!off.length, off.map((el) => `${{named(el)}} tracks ${{em(el).toFixed(3)}}em`)
              .join(", "));
        """,
        # The other language's tracking.
        sabotage=restyle(
            ".label { letter-spacing: "
            f"{LABEL_TRACKING['en' if chinese else 'zh-Hant']}em !important; }}"
        ),
    )


# ---- Import OPML on Sources --------------------------------------------------------------


def _feed(title: str, url: str) -> str:
    return f'<outline type="rss" title="{title}" xmlUrl="{url}"/>'


def _opml(*outlines: str, encoding: str | None = "UTF-8") -> str:
    declared = f'<?xml version="1.0" encoding="{encoding}"?>' if encoding else ""
    return f'{declared}<opml version="2.0"><body>{"".join(outlines)}</body></opml>'


def _import(xml: str) -> str:
    """The reader picking `xml` in the page's file input, up to the notice of its result."""
    return f"ctx.notice = await chooseOpml({json.dumps(xml)});"


def _import_bytes(data: bytes) -> str:
    """As `_import`, for a file of exactly these bytes."""
    return f"ctx.notice = await chooseOpml(new Uint8Array({list(data)}));"


def _sent(name: str, url: str) -> list:
    """The request an imported feed makes: the one Add source makes for a new RSS source."""
    body = {"name": name, "type": "rss", "lane": "skim", "url": url}
    return ["/api/sources", body | {"email_match": None, "homepage": None, "tags": []}]


def _imported(words: Translator, imported: int, there: int, *lines: str) -> str:
    """The notice an import ends on; `lines` name what was not imported."""
    done = words("settings.import_done", imported=imported, there=there)
    return "\n".join([done, *([words("settings.import_not_imported"), *lines] if lines else [])])


def _not_imported(words: Translator, name: str, reason: str) -> str:
    return words("settings.import_line", name=name, reason=reason)


def _expect_import(sent: list, notice: str) -> str:
    return f"""
        expect(same(window.__sent, {json.dumps(sent)}), `sent: ${{JSON.stringify(window.__sent)}}`);
        expect(ctx.notice === {json.dumps(notice)}, `notice: ${{ctx.notice}}`);
    """


def cap_sources(cap: int | None) -> str:
    """A preload under which the deployment holds its tenant to `cap` feeds."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/sources") || (init && init.method)) return res;
  const data = await res.json();
  data.max_sources = {json.dumps(cap)};
  return new Response(JSON.stringify(data), {{status: res.status, headers: res.headers}});
}};
}}
"""


def answer_sources(*answers: str | None) -> str:
    """A preload under which the page's n-th POST to `/api/sources` gets the n-th of `answers`,
    a JS response; None, and every POST past them, reaches the server."""
    scripted = ", ".join("null" if answer is None else f"() => {answer}" for answer in answers)
    return f"""
{{
const realFetch = window.fetch;
const answers = [{scripted}];
let posts = 0;
window.fetch = (input, init) => {{
  if (!String(input).endsWith("/api/sources") || !init || init.method !== "POST")
    return realFetch(input, init);
  const answer = answers[posts++];
  return answer ? Promise.resolve(answer()) : realFetch(input, init);
}};
}}
"""


def _json_answer(status: int, body: dict) -> str:
    text = json.dumps(json.dumps(body))
    headers = '{"Content-Type": "application/json"}'
    return f"new Response({text}, {{status: {status}, headers: {headers}}})"


# What the hosted Worker answers a write whose session has expired (hosted_router.js), and what
# Access answers one; each is scripted as the second feed's answer.
SIGN_IN_FIRST = _json_answer(401, {"error": "sign in first"})
ACCESS_REDIRECT = '({type: "opaqueredirect", status: 0, ok: false})'
FEED_REFUSED = "The address did not answer with a feed."
REFUSED_FEED = _json_answer(400, {"ok": False, "error": FEED_REFUSED, "field": "url"})
# A sabotage: an expired session's answer reads as one more refused feed.
EXPIRY_UNSEEN = """
{
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const res = await realFetch(input, init);
  if (res.status !== 401 && res.type !== "opaqueredirect") return res;
  return new Response("{}", {status: 400, headers: {"Content-Type": "application/json"}});
};
}
"""

SUBSCRIPTIONS = _opml(
    '<outline text="Tech"><outline text="Deep">',
    '<outline type="rss" title="  Ars Technica " text="not this" xmlUrl="https://a.test/ars"/>',
    "</outline>",
    '<outline type="rss" text="Text Only" xmlUrl="https://a.test/text"/>',
    _feed("Ars again", "https://a.test/ars"),
    "</outline>",
    _feed("Hacker News", "https://b.test/hn.xml"),
    _feed("Ars Technica", "https://b.test/ars"),
    _feed("Simon, held", "https://simonwillison.net/atom/everything/"),
    '<outline type="rss" xmlUrl="https://c.test/bare.xml"/>',
)
SUBSCRIPTIONS_SENT = [
    _sent("Ars Technica", "https://a.test/ars"),
    _sent("Text Only", "https://a.test/text"),
    _sent("Hacker News (2)", "https://b.test/hn.xml"),
    _sent("Ars Technica (2)", "https://b.test/ars"),
    _sent("https://c.test/bare.xml", "https://c.test/bare.xml"),
]
FOUR_FEEDS = _opml(*(_feed(name, f"https://{name}.test/feed") for name in "abcd"))
FOUR_SENT = [_sent(name, f"https://{name}.test/feed") for name in "abcd"]
SEVEN_FEEDS = _opml(*(_feed(name, f"https://{name}.test/feed") for name in "abcdefg"))
# Room for two more: the writable fixture holds three feeds.
ROOM_FOR_TWO = cap_sources(5)
FULL = PAGE("settings.import_digest_full")
HELD_EXAMPLE = SourceConfig(name="Example", type="rss", url="https://example.com/feed/")
TWO_SPELLINGS = _opml(
    _feed("Example again", "https://Example.com/feed/"),
    _feed("Without the slash", "https://EXAMPLE.com/feed"),
    _feed("Another", "HTTPS://New.Example.test"),
)
# The hosted table stores `new URL(url).href`.
STORED_AS_HREF = "window.NativeURL = URL;" + rewrite_post(
    "/api/sources", "body.url = new NativeURL(body.url).href;"
)


def fail_second_load(answer: str) -> str:
    """A preload under which the page's second GET of `/api/sources`, the reload after a write,
    gets `answer`, a JS promise."""
    return f"""
{{
const realFetch = window.fetch;
let loads = 0;
window.fetch = (input, init) => {{
  if (!String(input).endsWith("/api/sources") || (init && init.method) || ++loads !== 2)
    return realFetch(input, init);
  return {answer};
}};
}}
"""


def decode_all_as(encoding: str) -> str:
    """A sabotage: every TextDecoder reads `encoding`, whatever it is asked for."""
    return f"""{{
const Native = window.TextDecoder;
window.TextDecoder = class extends Native {{ constructor() {{ super({json.dumps(encoding)}); }} }};
}}"""


ONE_FEED = _opml(_feed("a", "https://a.test/feed"))
LONG_URL = "https://a.test/" + "unbroken" * 15
# The file's bytes are not read until `__read()`.
HOLD_READ = """
{
const read = File.prototype.arrayBuffer;
File.prototype.arrayBuffer = function () {
  return new Promise((resolve) => { window.__read = () => resolve(read.call(this)); });
};
}
"""


def _hold_example(fixture: Fixture) -> None:
    fixture.sources[HELD_EXAMPLE.name] = HELD_EXAMPLE


def _hacker_news_kept(fixture: Fixture) -> str | None:
    kept = fixture.sources["Hacker News"].url
    if kept != "https://hnrss.org/frontpage?points=200":
        return f"Hacker News was rewritten to {kept}"
    added = fixture.sources.get("Hacker News (2)")
    return None if added else "Hacker News (2) is not stored"


IMPORT_CHECKS = [
    Check(
        id="opml-import-sends-each-new-feed",
        fixture="writable",
        path="/settings#sources",
        preload=RECORD_POSTS,
        act="await sourcesLoaded();" + _import(SUBSCRIPTIONS),
        script=_expect_import(SUBSCRIPTIONS_SENT, _imported(PAGE, 5, 2))
        + """
            expect(rowNames().includes("Hacker News (2)"), `rows: ${rowNames()}`);
            const notice = $("#sources-notice");
            expect(!notice.classList.contains("err"), "the notice is an error");
        """,
        sabotage_preload=rewrite_post(
            "/api/sources", 'body.name = body.name.replace(/ \\(2\\)$/, "");'
        ),
        receipt=_hacker_news_kept,
    ),
    Check(
        id="opml-import-words-its-result-in-chinese",
        fixture="writable",
        path="/settings#sources",
        setup=_holding(TRADITIONAL_CHINESE),
        preload=RECORD_POSTS,
        act="await sourcesLoaded();" + _import(SUBSCRIPTIONS),
        script=_expect_import(SUBSCRIPTIONS_SENT, _imported(CHINESE, 5, 2))
        + f"""
            const button = $("#import-opml").textContent;
            expect(button === {json.dumps(CHINESE("settings.import_opml"))}, button);
        """,
        sabotage=f"ctx.notice = {json.dumps(_imported(PAGE, 5, 2))};",
    ),
    Check(
        id="opml-import-matches-one-address-two-ways",
        fixture="writable",
        path="/settings#sources",
        setup=_hold_example,
        preload=STORED_AS_HREF + RECORD_POSTS,
        act="await sourcesLoaded();"
        + _import(TWO_SPELLINGS)
        + "ctx.first = ctx.notice; ctx.sent = window.__sent.length;"
        + _import(TWO_SPELLINGS),
        script=f"""
            expect(ctx.sent === 1, `first import sent ${{ctx.sent}}`);
            expect(window.__sent.length === 1, `second import sent ${{window.__sent.length - 1}}`);
            expect(ctx.first === {json.dumps(_imported(PAGE, 1, 2))}, ctx.first);
            expect(ctx.notice === {json.dumps(_imported(PAGE, 0, 3))}, ctx.notice);
        """,
        # Addresses compared as written, not as URLs.
        sabotage_preload='window.URL = function () { throw new TypeError("no URL"); };',
    ),
    Check(
        id="opml-import-stops-asking-once-the-digest-is-full",
        fixture="writable",
        path="/settings#sources",
        preload=ROOM_FOR_TWO + RECORD_POSTS,
        act="await sourcesLoaded();" + _import(FOUR_FEEDS),
        script=_expect_import(
            FOUR_SENT[:2],
            _imported(PAGE, 2, 0, *(_not_imported(PAGE, name, FULL) for name in "cd")),
        ),
        sabotage_preload=cap_sources(None),
    ),
    Check(
        id="opml-import-gives-a-refused-feed-no-place",
        fixture="writable",
        path="/settings#sources",
        preload=ROOM_FOR_TWO + answer_sources(REFUSED_FEED) + RECORD_POSTS,
        act="await sourcesLoaded();" + _import(FOUR_FEEDS),
        script=_expect_import(
            FOUR_SENT[:3],
            _imported(
                PAGE,
                2,
                0,
                _not_imported(PAGE, "a", FEED_REFUSED),
                _not_imported(PAGE, "d", FULL),
            ),
        ),
        sabotage_preload=cap_sources(6),
    ),
    Check(
        id="opml-import-reports-refusals-and-goes-on",
        fixture="writable",
        path="/settings#sources",
        preload=answer_sources(*[REFUSED_FEED] * 6) + RECORD_POSTS,
        act="await sourcesLoaded();" + _import(SEVEN_FEEDS),
        script=f"""
            expect(window.__sent.length === 7, `sent ${{window.__sent.length}}`);
            const wanted = {
            json.dumps(
                "\n".join(
                    [
                        _imported(
                            PAGE, 1, 0, *(_not_imported(PAGE, n, FEED_REFUSED) for n in "abcde")
                        ),
                        PAGE("settings.import_more", count=1),
                    ]
                )
            )
        };
            expect(ctx.notice === wanted, `notice: ${{ctx.notice}}`);
            expect($("#sources-notice").classList.contains("err"), "not an error");
            expect(rowNames().includes("g"), `rows: ${{rowNames()}}`);
        """,
        sabotage_preload=answer_sources(*[_json_answer(200, {"ok": True})] * 6),
    ),
    *(
        Check(
            id=f"opml-import-stops-at-{ended}",
            fixture="writable",
            path="/settings#sources",
            preload=answer_sources(None, answer) + RECORD_POSTS,
            act="await sourcesLoaded();" + _import(FOUR_FEEDS),
            script=_expect_import(FOUR_SENT[:2], PAGE("settings.session_expired"))
            + """
                expect(!$("#add-source").disabled, "Add source stays disabled");
                expect($("#import-opml").disabled, "Import is open over a stale table");
            """,
            sabotage_preload=EXPIRY_UNSEEN,
        )
        for ended, answer in (
            ("an-expired-session", SIGN_IN_FIRST),
            ("an-access-redirect", ACCESS_REDIRECT),
        )
    ),
    *(
        Check(
            id=f"opml-import-refuses-{what}",
            fixture="writable",
            path="/settings#sources",
            preload=RECORD_POSTS,
            act="await sourcesLoaded();" + _import(text),
            script=_expect_import([], PAGE(key))
            + """expect($("#sources-notice").classList.contains("err"), "not an error");""",
            # A parser that finds a feed in anything.
            sabotage_preload=f"""{{
                const parse = DOMParser.prototype.parseFromString;
                DOMParser.prototype.parseFromString = function (_, type) {{
                  return parse.call(this, {json.dumps(FOUR_FEEDS)}, type);
                }};
            }}""",
        )
        for what, text, key in (
            ("a-file-that-is-not-xml", "name,url\nA,https://a.test/", "settings.import_not_xml"),
            (
                "a-file-with-no-feed",
                _opml('<outline text="Empty folder"/>'),
                "settings.import_no_feeds",
            ),
            (
                "a-file-with-only-empty-addresses",
                _opml(_feed("A", ""), _feed("B", "   ")),
                "settings.import_no_feeds",
            ),
        )
    ),
    *(
        Check(
            id=f"opml-import-stays-shut-when-{what}-on-the-reload",
            fixture="writable",
            path="/settings#sources",
            preload=fail_second_load(answer) + RECORD_POSTS,
            act="await sourcesLoaded();" + _import(ONE_FEED),
            script=f"""
                expect(ctx.notice === {json.dumps(notice)}, `notice: ${{ctx.notice}}`);
                expect($("#sources-notice").classList.contains("err"), "not an error");
                expect($("#add-source").disabled, "Add source is enabled");
                expect($("#import-opml").disabled, "Import is enabled");
                HTMLInputElement.prototype.click = function () {{ ctx.picked = this.id; }};
                // Drawing the table again must not open it.
                $('[data-filter="rss"]').click();
                expect($("#import-opml").disabled, "a redraw enabled Import");
                $("#import-opml").click();
                expect(ctx.picked === undefined, "a second import started");
                expect(window.__sent.length === 1, `sent ${{window.__sent.length}}`);
                // A save loads the table again.
                await openRow("Hacker News");
                setValue($("#e-tags", editor()), "news");
                editorAct("save").click();
                await waitFor(() => editor() && settled(editorAct("save").parentElement
                  .querySelector(".notice")), "the save");
                editorAct("cancel").click();
                expect(!$("#import-opml").disabled, "Import stays disabled after a load");
            """,
            sabotage="""$("#import-opml").disabled = false;""",
        )
        for what, answer, notice in (
            (
                "the-network-fails",
                'Promise.reject(new TypeError("boom"))',
                PAGE("settings.load_sources_failed", error="TypeError: boom"),
            ),
            (
                "access-redirects",
                f"Promise.resolve({ACCESS_REDIRECT})",
                PAGE("settings.session_expired"),
            ),
            (
                "the-session-has-ended",
                f"Promise.resolve({SIGN_IN_FIRST})",
                PAGE("settings.session_expired"),
            ),
        )
    ),
    *(
        Check(
            id=f"opml-import-reads-{what}",
            fixture="writable",
            path="/settings#sources",
            preload=RECORD_POSTS,
            act="await sourcesLoaded();" + _import_bytes(data),
            script=_expect_import([_sent(name, "https://a.test/feed")], _imported(PAGE, 1, 0)),
            sabotage_preload=decode_all_as(misread),
        )
        for what, name, encoding, codec, misread in (
            ("a-big5-file", "科技新聞", "Big5", "big5", "utf-8"),
            ("a-latin-1-file", "Café Méditerranée", "ISO-8859-1", "latin-1", "utf-8"),
            ("a-utf-16-file-by-its-mark", "科技新聞", None, "utf-16", "utf-8"),
            # The mark wins over the declaration.
            ("a-utf-8-mark-first", "Café", "ISO-8859-1", "utf-8-sig", "windows-1252"),
        )
        for data in [_opml(_feed(name, "https://a.test/feed"), encoding=encoding).encode(codec)]
    ),
    *(
        Check(
            id=f"opml-import-refuses-{what}",
            fixture="writable",
            path="/settings#sources",
            preload=RECORD_POSTS,
            act="await sourcesLoaded();" + _import_bytes(data),
            script=_expect_import([], PAGE("settings.import_not_xml"))
            + """expect(!$("#import-opml").disabled, "Import stays disabled");""",
            sabotage_preload=decode_all_as("utf-8"),
        )
        for what, data in (
            (
                "an-unknown-encoding",
                _opml(_feed("a", "https://a.test/feed"), encoding="x-unknown").encode("ascii"),
            ),
            (
                "bytes-outside-its-encoding",
                _opml(_feed("科技新聞", "https://a.test/feed"), encoding=None).encode("big5"),
            ),
        )
    ),
    Check(
        id="opml-import-locks-before-it-reads-the-file",
        fixture="writable",
        path="/settings#sources",
        preload=HOLD_READ,
        act=f"""
            await sourcesLoaded();
            $("#import-opml").focus();
            chooseFile({json.dumps(ONE_FEED)});
            await waitFor(() => window.__read, "the held read");
            ctx.focused = document.activeElement.id;
        """,
        gestures=(
            {"press": 'tr.src-row[data-name="Hacker News"]', "pointer": "mouse"},
            {"release": True},
        ),
        script=f"""
            expect(!editor(), "a row opened");
            expect($("#add-source").disabled, "Add source is enabled");
            expect($("#import-opml").disabled, "Import is enabled");
            const notice = $("#sources-notice");
            expect(notice.textContent === {json.dumps(PAGE("settings.import_reading"))},
              notice.textContent);
            expect(notice.getAttribute("aria-busy") === "true", "not busy");
            expect(ctx.focused === "sources-notice", `focus during the read: ${{ctx.focused}}`);
            window.__read();
            await waitFor(() => settled(notice), "the result");
            expect(!$("#import-opml").disabled, "Import stays disabled");
        """,
        sabotage="""$("#src-body").inert = false; $("#add-source").disabled = false;""",
    ),
    Check(
        id="fits-375-opml-import-notice",
        fixture="writable",
        path="/settings#sources",
        width=375,
        preload=answer_sources(REFUSED_FEED),
        act="await sourcesLoaded();" + _import(_opml(f'<outline xmlUrl="{LONG_URL}"/>')),
        script=f"""
            expect(ctx.notice.includes({json.dumps(LONG_URL)}), ctx.notice);
            expect(!overflow("sources"), overflow("sources"));
        """,
        sabotage=restyle("#sources-notice { overflow-wrap: normal !important; }"),
    ),
    Check(
        id="opml-import-locks-the-sources-while-it-runs",
        fixture="writable",
        path="/settings#sources",
        preload=hold_post("/api/sources"),
        act=f"""
            await sourcesLoaded();
            HTMLInputElement.prototype.click = function () {{ ctx.picked = this.id; }};
            $("#import-opml").focus();
            $("#import-opml").click();
            chooseFile({json.dumps(_opml(_feed("a", "https://a.test/feed")))});
            await waitFor(() => window.__release, "the held feed");
            ctx.focused = document.activeElement.id;
        """,
        # A real press: `inert` stops the reader's, not a script's `click()`.
        gestures=(
            {"press": 'tr.src-row[data-name="Hacker News"]', "pointer": "mouse"},
            {"release": True},
        ),
        script=f"""
            expect(ctx.picked === "opml-file", `the button opened ${{ctx.picked}}`);
            const notice = $("#sources-notice");
            const progress = {json.dumps(PAGE("settings.import_progress", n=1, total=1, name="a"))};
            expect(notice.textContent === progress, notice.textContent);
            expect(notice.getAttribute("aria-busy") === "true", "not busy");
            expect($("#import-opml").disabled, "Import is enabled");
            expect($("#add-source").disabled, "Add source is enabled");
            expect(!editor(), "a row opened");
            expect(getComputedStyle($("#src-body")).opacity === "0.4", "the rows look live");
            expect(ctx.focused === "sources-notice", `focus during the import: ${{ctx.focused}}`);
            window.__release();
            await waitFor(() => settled(notice), "the result");
            expect(!$("#import-opml").disabled, "Import stays disabled");
            expect(!$("#src-body").inert, "the rows stay locked");
            expect(document.activeElement === $("#import-opml"), "focus did not come back");
        """,
        sabotage="""$("#src-body").inert = false;""",
    ),
    Check(
        id="opml-import-waits-for-an-open-editor",
        fixture="writable",
        path="/settings#sources",
        act="""
            await sourcesLoaded();
            ctx.before = $("#import-opml").disabled;
            $("#add-source").click();
            ctx.adding = $("#import-opml").disabled;
            editorAct("cancel").click();
            ctx.cancelled = $("#import-opml").disabled;
            await openRow("Hacker News");
        """,
        script="""
            expect(same([ctx.before, ctx.adding, ctx.cancelled], [false, true, false]),
              `disabled: ${[ctx.before, ctx.adding, ctx.cancelled]}`);
            expect($("#import-opml").disabled, "enabled beside an open row");
        """,
        sabotage="""$("#import-opml").disabled = false;""",
    ),
    Check(
        id="opml-import-is-hidden-where-sources-cannot-be-written",
        fixture="readonly",
        path="/settings#sources",
        act="await sourcesLoaded();",
        script="""
            const button = $("#import-opml");
            expect(button && !visible(button), "Import OPML shows, or is not there");
        """,
        sabotage="""$("#import-opml").hidden = false;""",
    ),
]

CHECKS: list[Check] = [
    _label_tracking("en"),
    _label_tracking("zh-Hant"),
    Check(
        id="site-bar-current",
        fixture="readonly",
        path="/settings",
        script=f"""
            const current = $$('.site-nav a[aria-current="page"]');
            const names = current.map((a) => a.textContent.trim());
            expect(names.length === 1 && names[0] === {json.dumps(PAGE("site.settings"))},
              `current: ${{names}}`);
        """,
        sabotage="""$('.site-nav a[aria-current="page"]').removeAttribute("aria-current");""",
    ),
    Check(
        id="site-bar-links-align",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", SIGNED_IN),
        act="""await waitFor(() => $$(".site-nav a").filter(visible).length === 2, "Archive");""",
        script="""
            const shown = $$(".site-nav a").filter(visible);
            const bottoms = shown.map((a) => a.getBoundingClientRect().bottom);
            expect(bottoms.length === 2 && bottoms[0] === bottoms[1], `bottoms: ${bottoms}`);
        """,
        # The shape the bar had before: the gate on a wrapper, the link inside it.
        sabotage="""
            const link = $(".site-nav a.settings-link");
            const wrapper = document.createElement("span");
            wrapper.className = "label";
            link.classList.remove("label");
            link.replaceWith(wrapper);
            wrapper.append(link);
        """,
    ),
    Check(
        id="no-credential-in-dom",
        fixture="writable",
        path="/settings#notifications",
        act="""await waitFor(() => $("#discord-webhook").value, "the stored webhook");""",
        script=f"""
            const secrets = {json.dumps(["abcTOKEN", SENTINEL_KEY])};
            const values = $$("input").map((input) => input.value);
            const text = [document.documentElement.outerHTML, ...values].join("\\n");
            const leaked = secrets.filter((secret) => text.includes(secret));
            expect(leaked.length === 0, `leaked: ${{leaked}}`);
            expect($("#discord-webhook").value, "the webhook field is empty");
        """,
        sabotage=f"""$("#discord-webhook").value = {json.dumps(STORED_WEBHOOK)};""",
    ),
    Check(
        id="hash-direct",
        fixture="readonly",
        path="/settings#digest",
        script="""
            expect(same(panels(), ["digest"]), `visible panels: ${panels()}`);
            expect(same(currentTabs(), ["#digest"]), `current: ${currentTabs()}`);
        """,
        sabotage="""$('.tab[data-tab="model"]').hidden = false;""",
    ),
    Check(
        id="hash-refresh",
        fixture="readonly",
        path="/settings#sources",
        reload=True,
        script="""expect(same(panels(), ["sources"]), `visible panels: ${panels()}`);""",
        sabotage="""$('.tab[data-tab="sources"]').hidden = true;""",
    ),
    Check(
        id="hash-default",
        fixture="readonly",
        path=("/settings", "/settings#nope"),
        script="""
            expect(same(panels(), ["model"]), `visible panels: ${panels()}`);
            expect(same(currentTabs(), ["#model"]), `current: ${currentTabs()}`);
        """,
        sabotage="""$('.tab[data-tab="digest"]').hidden = false;""",
    ),
    Check(
        id="hash-nav-click",
        fixture="readonly",
        path="/settings",
        act="""
            $('.settings-nav a[href="#notifications"]').click();
            await waitFor(() => same(panels(), ["notifications"]), "the notifications panel");
        """,
        script="""
            expect(location.hash === "#notifications", `hash: ${location.hash}`);
            expect(same(panels(), ["notifications"]), `visible panels: ${panels()}`);
            expect(same(currentTabs(), ["#notifications"]), `current: ${currentTabs()}`);
        """,
        sabotage="""$('.settings-nav a[aria-current]').removeAttribute("aria-current");""",
    ),
    Check(
        id="model-readiness",
        fixture="writable",
        path="/settings#model",
        act="await providersLoaded();",
        script="""
            const gemini = choice("gemini"), openai = choice("openai");
            const state = (row) => $(".label", row).textContent.trim();
            expect(state(gemini) === "Key ready", `gemini: ${state(gemini)}`);
            expect(!$("input", gemini).disabled && $("input", gemini).checked, "gemini unchosen");
            expect(state(openai) === "OPENAI_API_KEY missing", `openai: ${state(openai)}`);
            expect(openai.classList.contains("unavailable"), "openai is not unavailable");
            expect($("input", openai).disabled, "openai can be chosen");
        """,
        sabotage="""$('input[value="openai"]').disabled = false;""",
    ),
    Check(
        id="unavailable-state-opaque",
        fixture="writable",
        path="/settings#model",
        act="await providersLoaded();",
        script="""
            let opacity = 1;
            for (let el = $(".label", choice("openai")); el; el = el.parentElement) {
                opacity *= Number(getComputedStyle(el).opacity);
            }
            expect(opacity === 1, `the missing-key state shows at opacity ${opacity}`);
        """,
        sabotage="""choice("openai").style.opacity = "0.5";""",
    ),
    Check(
        id="model-no-keys",
        fixture="writable",
        path="/settings#model",
        preload=NO_KEYS,
        act="""
            await settingsLoaded();
            setValue($("#model-input"), "some-model");
        """,
        script="""
            const rows = $$("#providers label.choice:not(.unavailable)");
            const available = rows.map((row) => row.textContent);
            expect(available.length === 0, `available: ${available}`);
            const checked = $$("input[name=provider]:checked").map((input) => input.value);
            expect(checked.length === 0, `checked: ${checked}`);
            const hint = $("#model-hint").textContent;
            expect(hint === "Pick a provider whose key is present.", `hint: ${hint}`);
            expect(saveOf("model").disabled, "Save is enabled with no provider to save");
        """,
        sabotage="""saveOf("model").disabled = false;""",
        receipt=_calls([]),
    ),
    Check(
        id="model-placeholder",
        fixture="writable",
        path="/settings#model",
        act="""
            await providersLoaded();
            const answer = await (await fetch("/api/settings")).json();
            ctx.fallback = answer.providers.find((p) => p.name === "gemini").default_model;
        """,
        script="""
            const placeholder = $("#model-input").placeholder;
            expect(placeholder === ctx.fallback, `placeholder: ${placeholder}`);
        """,
        sabotage="""$("#model-input").placeholder = "";""",
    ),
    Check(
        id="save-disabled-while-loading",
        fixture="writable",
        path="/settings",
        preload=HOLD_SETTINGS,
        act="await sleep(300);",
        script="""
            const tabs = ["model", "digest", "pipeline", "notifications"];
            const live = tabs.filter((t) => !saveOf(t).disabled);
            expect(live.length === 0, `enabled before settings loaded: ${live}`);
        """,
        sabotage="""saveOf("digest").disabled = false;""",
    ),
    Check(
        id="settings-loading-shown",
        fixture="writable",
        path="/settings",
        preload=HOLD_SETTINGS,
        act="await sleep(300);",
        script="""
            const shown = $$("form.tab [data-loading]").filter(visible).map((el) => el.textContent);
            expect(same(shown, ["Loading settings…"]), `shown: ${shown}`);
            const silent = $$("form.tab").filter((form) => !$("[data-loading]", form))
              .map((form) => form.dataset.tab);
            expect(silent.length === 0, `no loading line: ${silent}`);
        """,
        sabotage="""$$("form.tab [data-loading]").forEach((el) => el.remove());""",
    ),
    Check(
        id="settings-loading-clears",
        fixture="writable",
        path="/settings",
        act="await settingsLoaded();",
        script="""
            const left = $$("form.tab [data-loading]").map((el) => el.closest("form").dataset.tab);
            expect(left.length === 0, `still loading: ${left}`);
        """,
        sabotage="""
            const line = document.createElement("p");
            line.setAttribute("data-loading", "");
            $("#model-form .tab-head").append(line);
        """,
    ),
    Check(
        id="dirty-enables-save",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#style-prompt"), "Short");
        """,
        script="""
            expect(!saveOf("digest").disabled, "the digest Save is disabled");
            expect(navOf("digest").classList.contains("dirty"), "Digest has no dirty mark");
            const dot = getComputedStyle($(".dirty-dot", navOf("digest"))).visibility;
            expect(dot === "visible", `the dot is ${dot}`);
            expect(saveOf("model").disabled, "the Model Save is enabled");
        """,
        sabotage="""saveOf("digest").disabled = true;""",
    ),
    Check(
        id="revert-disables-save",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#style-prompt"), "Short");
            setValue($("#style-prompt"), "x");
        """,
        script="""
            expect(saveOf("digest").disabled, "the digest Save is enabled");
            expect(!navOf("digest").classList.contains("dirty"), "Digest is still marked");
        """,
        sabotage="""navOf("digest").classList.add("dirty");""",
    ),
    Check(
        id="dirty-radio",
        fixture="writable",
        path="/settings#model",
        act="""
            await settingsLoaded();
            $('input[value="anthropic"]').click();
            ctx.enabledByAnthropic = !saveOf("model").disabled;
            $('input[value="gemini"]').click();
        """,
        script="""
            expect(ctx.enabledByAnthropic, "choosing anthropic left Save disabled");
            expect(saveOf("model").disabled, "choosing gemini again left Save enabled");
        """,
        sabotage="""saveOf("model").disabled = false;""",
    ),
    Check(
        id="sources-columns",
        fixture="writable",
        path="/settings#sources",
        act="await sourcesLoaded();",
        script="""
            const heads = $$('[data-tab="sources"] table.src th').map((th) => th.textContent);
            const wanted = ["Name", "Type", "Lane", "Feed or sender", "Tags"];
            expect(same(heads, wanted), `headers: ${heads}`);
            expect(rowNames().length === 4, `rows: ${rowNames()}`);
            expect(rowNames().includes("<b>x</b>"), `names: ${rowNames()}`);
            expect(!$("table.src b"), "a source name was parsed as markup");
        """,
        sabotage="""$("tr.src-row td").innerHTML = "<b>x</b>";""",
    ),
    Check(
        id="sources-feed-health",
        fixture="writable-health",
        path="/settings#sources",
        act="await sourcesLoaded();",
        script="""
            const line = $(".feed-problem", rowOf("Hacker News"));
            const text = line && line.textContent;
            expect(text === "3 failures in a row · HTTP 503", `line: ${text}`);
            const probe = document.createElement("span");
            probe.style.color = "var(--warn)";
            document.body.append(probe);
            const warn = getComputedStyle(probe).color;
            probe.remove();
            const colour = getComputedStyle(line).color;
            expect(colour === warn, `colour: ${colour}, --warn: ${warn}`);
            expect(!$(".feed-problem", rowOf("Simon Willison")), "a healthy feed shows a line");
            expect(!$(".feed-problem", rowOf("曼報")), "a newsletter shows a line");
        """,
        sabotage="""$(".feed-problem").remove();""",
    ),
    Check(
        id="sources-lane-plain-pill",
        fixture="writable",
        path="/settings#sources",
        act="await sourcesLoaded();",
        script="""
            const pills = $$("table.src .pill");
            const lanes = pills.map((pill) => pill.textContent);
            expect(lanes.includes("read"), `lanes: ${lanes}`);
            const variants = pills.filter((pill) => pill.className !== "pill");
            expect(!variants.length, `a lane took a variant: ${variants.map((p) => p.className)}`);
        """,
        sabotage="""$("table.src .pill").classList.add("score");""",
    ),
    Check(
        id="sources-filter",
        fixture="writable",
        path="/settings#sources",
        act="""
            await sourcesLoaded();
            $('[data-filter="newsletter"]').click();
        """,
        script="""
            expect(same(rowNames(), ["曼報"]), `rows: ${rowNames()}`);
            const pressed = (f) => $(`[data-filter="${f}"]`).getAttribute("aria-pressed");
            expect(pressed("newsletter") === "true", "Newsletter is not pressed");
            expect(pressed("all") === "false", "All is still pressed");
        """,
        sabotage="""
            const row = $("#src-body").insertRow();
            row.className = "src-row";
            row.insertCell().textContent = "Hacker News";
        """,
    ),
    Check(
        id="sources-empty-filter",
        fixture="writable",
        path="/settings#sources",
        setup=lambda fixture: fixture.sources.pop("曼報"),
        act="""
            await sourcesLoaded();
            $('[data-filter="newsletter"]').click();
        """,
        script="""
            const rows = $$("#src-body tr").map((row) => row.textContent.trim());
            expect(same(rows, ["No newsletter sources."]), `rows: ${rows}`);
        """,
        sabotage="""$("#src-body").replaceChildren();""",
    ),
    Check(
        id="sources-empty-all",
        fixture="writable",
        path="/settings?from=onboarding#sources",
        setup=lambda fixture: fixture.sources.clear(),
        act="""
            await sourcesListed();
        """,
        script="""
            const rows = $$("#src-body tr").map((row) => row.textContent.trim());
            const copy = "No sources yet. The next run waits until one is added.";
            expect(same(rows, [copy]), `rows: ${rows}`);
        """,
        sabotage="""$("#src-body td").textContent = "No sources configured.";""",
    ),
    Check(
        id="sources-loading-shown",
        fixture="writable",
        path="/settings#sources",
        preload=HOLD_SOURCES,
        act="await sleep(300);",
        script="""
            const rows = $$("#src-body tr").filter(visible).map((row) => row.textContent.trim());
            expect(same(rows, ["Loading sources…"]), `rows: ${rows}`);
        """,
        sabotage="""$("#src-body").replaceChildren();""",
    ),
    Check(
        id="sources-empty-warn-dot",
        fixture="writable",
        path="/settings?from=onboarding#sources",
        setup=lambda fixture: fixture.sources.clear(),
        act="await sourcesListed();",
        script="""
            expect(navOf("sources").classList.contains("missing"), "Sources has no missing mark");
            const dot = getComputedStyle($(".missing-dot", navOf("sources"))).visibility;
            expect(dot === "visible", `the dot is ${dot}`);
        """,
        sabotage="""navOf("sources").classList.remove("missing");""",
    ),
    Check(
        id="sources-warn-dot-clears-on-save",
        fixture="writable",
        path="/settings?from=onboarding#sources",
        setup=lambda fixture: fixture.sources.clear(),
        act="""
            await sourcesListed();
            ctx.marked = navOf("sources").classList.contains("missing");
            $("#add-source").click();
            await waitFor(editor, "the editor");
            setValue($("#e-name", editor()), "First Feed");
            setValue($("#e-url", editor()), "https://example.test/first.xml");
            editorAct("save").click();
            await waitFor(() => rowOf("First Feed"), "the saved row");
        """,
        script="""
            expect(ctx.marked, "Sources was not marked before the save");
            expect(!navOf("sources").classList.contains("missing"), "Sources is still marked");
        """,
        sabotage="""navOf("sources").classList.add("missing");""",
        receipt=_stored("First Feed", url="https://example.test/first.xml"),
    ),
    Check(
        id="sources-warn-dot-absent-with-sources",
        fixture="writable",
        path="/settings#sources",
        act="await sourcesLoaded();",
        script="""
            expect(!navOf("sources").classList.contains("missing"), "Sources is marked");
        """,
        sabotage="""navOf("sources").classList.add("missing");""",
    ),
    Check(
        id="result-notices-are-live",
        fixture="writable",
        path="/settings#sources",
        act="""await openRow("Hacker News");""",
        script="""
            const ids = ["model-result", "digest-result", "pipeline-result", "notify-result",
              "sources-notice"];
            const notices = [...ids.map((id) => $(`#${id}`)), ...$$(".notice", editor())];
            const silent = notices.filter((n) => n.getAttribute("role") !== "status")
              .map((n) => n.id || "an editor notice");
            expect(notices.length === ids.length + 2, `notices: ${notices.length}`);
            expect(silent.length === 0, `not live: ${silent}`);
        """,
        sabotage="""$("#digest-result").removeAttribute("role");""",
    ),
    Check(
        id="editor-opens-under-row",
        fixture="writable",
        path="/settings#sources",
        act="""await openRow("Hacker News");""",
        script="""
            expect(rowOf("Hacker News").nextElementSibling === editor(), "not under its row");
            const title = $(".editor-title", editor()).textContent;
            expect(title === "Editing Hacker News", `heading: ${title}`);
            const name = $("#e-name", editor());
            expect(name.readOnly && name.value === "Hacker News", "the name is editable");
            expect(visible(editorAct("retire")), "Retire is hidden");
            expect($$("tr.editor").length === 1, "more than one editor");
        """,
        sabotage="""$("#src-body").prepend(editor());""",
    ),
    Check(
        id="editor-cancel",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "changed");
            editorAct("cancel").click();
        """,
        script="""
            expect(!editor(), "the editor is still open");
            expect(!$("tr.src-row.open"), "a row is still marked open");
            expect(!navOf("sources").classList.contains("dirty"), "Sources is still marked");
        """,
        sabotage="""
            $("#src-body").append($("#editor-tpl").content.firstElementChild.cloneNode(true));
        """,
        receipt=lambda fixture: (
            None
            if fixture.sources["Hacker News"].tags == ["news", "tech"]
            else f"Hacker News changed: {fixture.sources['Hacker News']}"
        ),
    ),
    # A row opens from the keyboard, and focus follows into the editor's first field.
    *(
        Check(
            id=f"editor-opens-on-{name}",
            fixture="writable",
            path="/settings#sources",
            focused=True,
            act="""
                await sourcesLoaded();
                rowOf("Hacker News").focus();
            """,
            gestures=({"key": key},),
            script="""
                await waitFor(editor, "the editor");
                expect(rowOf("Hacker News").nextElementSibling === editor(), "not under its row");
                const now = document.activeElement;
                const at = now && (now.id || now.tagName);
                expect(now === $("#e-name", editor()), `focus is on ${at}`);
            """,
            sabotage=sabotage,
        )
        for name, key, sabotage in (
            ("enter", "Enter", IGNORE_KEYS),
            ("space", " ", NO_FOCUS),
        )
    ),
    # Closing the editor from the keyboard puts focus back where it was opened from.
    *(
        Check(
            id=check_id,
            fixture="writable",
            path="/settings#sources",
            focused=True,
            act=act,
            gestures=({"key": "Enter"},),
            script=f"""
                await waitFor(() => !editor(), "the editor to close");
                const now = document.activeElement;
                const at = now && (now.dataset.name || now.id || now.tagName);
                expect(now === {wanted}, `focus is on ${{at}}`);
            """,
            sabotage=NO_FOCUS,
        )
        for check_id, act, wanted in (
            (
                "editor-cancel-focuses-row",
                """
                await openRow("Hacker News");
                editorAct("cancel").focus();
                """,
                'rowOf("Hacker News")',
            ),
            (
                "editor-row-close-focuses-row",
                """
                await openRow("Hacker News");
                rowOf("Hacker News").focus();
                """,
                'rowOf("Hacker News")',
            ),
            (
                "editor-new-cancel-focuses-add",
                """
                await sourcesLoaded();
                $("#add-source").click();
                await waitFor(editor, "the editor");
                editorAct("cancel").focus();
                """,
                '$("#add-source")',
            ),
        )
    ),
    Check(
        id="editor-dirty",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            ctx.disabledUntouched = editorAct("save").disabled;
            setValue($("#e-tags", editor()), "news, tech, x");
        """,
        script="""
            expect(ctx.disabledUntouched, "Save source was enabled before any change");
            expect(!editorAct("save").disabled, "Save source stayed disabled");
            expect(navOf("sources").classList.contains("dirty"), "Sources is not marked");
        """,
        sabotage="""editorAct("save").disabled = true;""",
    ),
    Check(
        id="editor-heading-escapes",
        fixture="writable",
        path="/settings#sources",
        act="""await openRow("<b>x</b>");""",
        script="""
            const title = $(".editor-title", editor());
            expect(title.textContent === "Editing <b>x</b>", `heading: ${title.textContent}`);
            expect(!$("b", title), "the name was parsed as markup");
        """,
        sabotage="""$(".editor-title", editor()).innerHTML = "Editing <b>x</b>";""",
    ),
    Check(
        id="editor-add-at-top",
        fixture="writable",
        path="/settings#sources",
        act="""
            await sourcesLoaded();
            $("#add-source").click();
            await waitFor(editor, "the editor");
            ctx.disabledEmpty = editorAct("save").disabled;
            const name = $("#e-name", editor());
            ctx.name = {readOnly: name.readOnly, value: name.value};
            setValue($("#e-name", editor()), "New Feed");
        """,
        script="""
            expect($("#src-body").firstElementChild === editor(), "not at the top of the table");
            const title = $(".editor-title", editor()).textContent;
            expect(title === "New source", `heading: ${title}`);
            expect(!ctx.name.readOnly && ctx.name.value === "", "the name is not an empty field");
            expect(!visible(editorAct("retire")), "Retire is shown for a new source");
            expect(ctx.disabledEmpty, "Save source was enabled without a name");
            expect(!editorAct("save").disabled, "Save source stayed disabled with a name");
        """,
        sabotage="""editorAct("retire").hidden = false;""",
    ),
    Check(
        id="editor-type-fields",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("曼報");
            ctx.newsletter = shownFields();
            $('[data-type="rss"]', editor()).click();
        """,
        script="""
            const both = ["e-email", "e-home"];
            expect(same(ctx.newsletter, both), `newsletter shows ${ctx.newsletter}`);
            expect(same(shownFields(), ["e-url"]), `rss shows ${shownFields()}`);
        """,
        sabotage="""$("#e-home", editor()).closest("[data-for]").hidden = false;""",
    ),
    Check(
        id="source-save-nulls-hidden-fields",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            $('[data-type="newsletter"]', editor()).click();
            setValue($("#e-email", editor()), "from:hn@example.com");
            editorAct("save").click();
            await waitFor(() => editor() && settled($(".notice", editor())), "the save");
        """,
        script="",
        sabotage_preload=rewrite_post(
            "/api/sources", 'body.url = "https://hnrss.org/frontpage?points=200";'
        ),
        receipt=_stored(
            "Hacker News",
            type="newsletter",
            url=None,
            email_match="from:hn@example.com",
            homepage=None,
        ),
    ),
    Check(
        id="source-save-tags",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Simon Willison");
            setValue($("#e-tags", editor()), " ai, , tools ");
            editorAct("save").click();
            await waitFor(() => editor() && settled($(".notice", editor())), "the save");
        """,
        script="",
        sabotage_preload=rewrite_post("/api/sources", 'body.tags = ["ai", "", "tools"];'),
        receipt=_stored("Simon Willison", tags=["ai", "tools"], email_match=None, homepage=None),
    ),
    Check(
        id="notice-ok-beside-save",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_STYLE,
        script="""
            const notice = noticeOf("digest");
            expect(!notice.classList.contains("err"), `an error: ${notice.textContent}`);
            expect(notice.textContent.includes("Style: Short."), notice.textContent);
            expect(notice.textContent.includes("Effective next run."), notice.textContent);
            expect(saveOf("digest").disabled, "the digest Save is still enabled");
        """,
        sabotage="""noticeOf("digest").classList.add("err");""",
        receipt=_last_call({"digest.style_prompt": "Short"}),
    ),
    Check(
        id="notice-err-beside-save",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            offer($("#morning"), "25");
            setValue($("#morning"), "25");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the notice");
        """,
        script="""
            const notice = noticeOf("digest"), text = notice.textContent.trim();
            expect(notice.classList.contains("err"), `not an error: ${text}`);
            expect(visible(notice) && text && text !== "HTTP 400", `notice: ${text}`);
            expect(!saveOf("digest").disabled, "the digest Save was disabled");
            expect(navOf("digest").classList.contains("dirty"), "Digest lost its dirty mark");
        """,
        sabotage="""noticeOf("digest").hidden = true;""",
        receipt=lambda fixture: (
            f"a schedule was stored: {fixture.settings.calls}"
            if any("general.digest_schedule" in call for call in fixture.settings.calls)
            else None
        ),
    ),
    Check(
        id="hours-empty-refused-beside-field",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#evening"), "");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the notice");
        """,
        script=f"""
            const field = $("#hours-error"), text = field.textContent;
            expect(visible(field) && text === "Evening needs a whole hour from 0 to 23.",
              `beside the hours: ${{visible(field) && text}}`);
            expect($("#evening").classList.contains("invalid"), "Evening is not marked");
            expect(!$("#morning").classList.contains("invalid"), "Morning is marked");
            const notice = noticeOf("digest");
            expect(notice.classList.contains("err")
              && notice.textContent.startsWith({HOURS_NOT_SAVED} + "Evening needs"),
              `notice: ${{notice.textContent}}`);
            expect(navOf("digest").classList.contains("dirty"), "Digest lost its dirty mark");
        """,
        sabotage="""$("#hours-error").hidden = true;""",
        receipt=_calls([]),
    ),
    Check(
        id="hours-empty-refused-on-first-boot",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.digest_schedule"),
        act="""
            await settingsLoaded();
            setValue($("#evening"), "20");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the notice");
        """,
        script="""
            const field = $("#hours-error"), text = field.textContent;
            expect(visible(field) && text === "Morning needs a whole hour from 0 to 23.",
              `beside the hours: ${visible(field) && text}`);
            expect($("#morning").classList.contains("invalid"), "Morning is not marked");
        """,
        sabotage="""$("#morning").classList.remove("invalid");""",
        receipt=_calls([]),
    ),
    Check(
        id="hours-error-clears-on-edit",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#evening"), "");
            saveOf("digest").click();
            await waitFor(() => visible($("#hours-error")), "the field notice");
            setValue($("#evening"), "21");
        """,
        script="""
            expect(!visible($("#hours-error")), "the field notice is still shown");
            expect(!$("#evening").classList.contains("invalid"), "Evening is still marked");
        """,
        sabotage="""$("#hours-error").hidden = false;""",
    ),
    Check(
        id="notice-hides-on-edit",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_STYLE + """setValue($("#style-prompt"), "Shorter");""",
        script="""expect(!visible(noticeOf("digest")), "the old result is still shown");""",
        sabotage="""noticeOf("digest").hidden = false;""",
    ),
    Check(
        id="model-notice-ok",
        fixture="writable",
        path="/settings#model",
        act="""
            await settingsLoaded();
            $('input[value="anthropic"]').click();
            saveOf("model").click();
            await waitFor(() => saveOf("model").disabled && !noticeOf("model").textContent
              .startsWith("Checking"), "the provider's answer");
        """,
        script=f"""
            const notice = noticeOf("model");
            expect(!notice.classList.contains("err"), `an error: ${{notice.textContent}}`);
            expect(notice.textContent.includes({json.dumps(OFFLINE_DETAIL)}), notice.textContent);
        """,
        sabotage="""noticeOf("model").classList.add("err");""",
        receipt=_last_call({"llm_provider.provider": "anthropic", "llm_provider.model": ""}),
    ),
    Check(
        id="notify-notice-masked",
        fixture="writable",
        path="/settings#notifications",
        act=f"""
            await settingsLoaded();
            setValue($("#discord-webhook"), {json.dumps(NEW_WEBHOOK)});
            saveOf("notifications").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
        """,
        script=f"""
            const notice = $("#notify-result"), field = $("#discord-webhook");
            expect(!notice.classList.contains("err"), `an error: ${{notice.textContent}}`);
            expect(field.value === {json.dumps(NEW_WEBHOOK_MASKED)}, `field: ${{field.value}}`);
            expect(!document.body.textContent.includes("NEWTOKEN"), "the token is on the page");
        """,
        sabotage=f"""$("#discord-webhook").value = {json.dumps(NEW_WEBHOOK)};""",
        receipt=_last_call({"notify.discord_webhook_url": NEW_WEBHOOK}),
    ),
    Check(
        id="notify-email-part-alone",
        fixture="writable",
        path="/settings#notifications",
        preload=answer_post(
            "/api/settings/email",
            "Promise.resolve(Response.json({ok: true, "
            '"notify.email_to": "me@example.org", "notify.email_from": "d@example.org", '
            'detail: "A test message was delivered to me@example.org.", '
            'note: "Saved. The next digest run mails this address."}))',
        ),
        act="""
            await settingsLoaded();
            setValue($("#email-to"), "me@example.org");
            setValue($("#email-from"), "d@example.org");
            saveOf("notifications").click();
            await waitFor(() => settled($("#notify-result"))
              && !$("#notify-result").textContent.startsWith("Sending"), "the notice");
        """,
        script="""
            const notice = $("#notify-result"), text = notice.textContent;
            expect(!notice.classList.contains("err"), `an error: ${text}`);
            expect(text.includes("delivered to me@example.org"), `notice: ${text}`);
            expect(saveOf("notifications").disabled, "the Save is still live");
        """,
        sabotage="""$("#notify-result").classList.add("err");""",
        # Only the mail part changed, so the webhook route is never asked to store.
        receipt=_calls([]),
    ),
    Check(
        id="notify-own-addresses-plain",
        fixture="writable",
        path="/settings#notifications",
        # The reader's other addresses are a plain setting: no test message is sent for them.
        preload=answer_post(
            "/api/settings/email", 'Promise.reject(new Error("the mail route was asked"))'
        ),
        act="""
            await settingsLoaded();
            setValue($("#own-addresses"), "a@x.example  b@y.example");
            saveOf("notifications").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
        """,
        script="""
            const notice = $("#notify-result"), text = notice.textContent;
            expect(!notice.classList.contains("err"), `an error: ${text}`);
            expect(text.includes("a@x.example, b@y.example"), `notice: ${text}`);
            expect(saveOf("notifications").disabled, "the Save is still live");
        """,
        sabotage="""$("#notify-result").classList.add("err");""",
        receipt=_calls([{"notify.own_addresses": "a@x.example, b@y.example"}]),
    ),
    Check(
        id="notice-unreachable",
        fixture="writable",
        path="/settings#notifications",
        preload=answer_post("/api/settings/notify", 'Promise.reject(new TypeError("offline"))'),
        act=f"""
            await settingsLoaded();
            setValue($("#discord-webhook"), {json.dumps(NEW_WEBHOOK)});
            saveOf("notifications").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
        """,
        script="""
            const notice = $("#notify-result"), text = notice.textContent;
            expect(notice.classList.contains("err"), `not an error: ${text}`);
            const wanted = "Could not reach cyris (offline). Check the connection and try again.";
            expect(text === wanted, `notice: ${text}`);
            expect(!saveOf("notifications").disabled, "the Save was disabled");
        """,
        sabotage="""$("#notify-result").textContent = "TypeError: offline";""",
        receipt=_calls([]),
    ),
    Check(
        id="notice-unexplained-refusal",
        fixture="writable",
        path="/settings#sources",
        preload=answer_post(
            "/api/sources", 'Promise.resolve(new Response("<h1>Bad gateway</h1>", {status: 502}))'
        ),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => settled($(".notice", editor())), "the notice");
        """,
        script="""
            const notice = editorAct("save").parentElement.querySelector(".notice");
            const text = notice.textContent;
            expect(notice.classList.contains("err"), `not an error: ${text}`);
            const wanted = "cyris answered 502 without saying why. "
              + "Try again; if it keeps failing, check the server log.";
            expect(text === wanted, `notice: ${text}`);
            expect(!editorAct("save").disabled, "Save source was disabled");
        """,
        sabotage="""
            editorAct("save").parentElement.querySelector(".notice").textContent = "HTTP 502";
        """,
        receipt=_stored("Hacker News", tags=["news", "tech"]),
    ),
    Check(
        id="source-notice-beside-save",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => editor() && settled($(".notice", editor())), "the save");
        """,
        script="""
            expect(rowOf("Hacker News").nextElementSibling === editor(), "not under its row");
            const title = $(".editor-title", editor()).textContent;
            expect(title === "Editing Hacker News", `heading: ${title}`);
            const text = editorAct("save").parentElement.querySelector(".notice").textContent;
            expect(text === "Hacker News saved. Effective next run.", `notice: ${text}`);
            expect(editorAct("save").disabled, "Save source is still enabled");
        """,
        sabotage="""editor().remove();""",
    ),
    Check(
        id="source-notice-outside-filter",
        fixture="writable",
        path="/settings#sources",
        act="""
            await sourcesLoaded();
            $('[data-filter="rss"]').click();
            await openRow("Hacker News");
            $('[data-type="newsletter"]', editor()).click();
            setValue($("#e-email", editor()), "from:hn@example.com");
            editorAct("save").click();
            await waitFor(() => editor() && settled($(".notice", editor())), "the save");
        """,
        script="""
            expect(rowOf("Hacker News").nextElementSibling === editor(), "not under its row");
            const text = editorAct("save").parentElement.querySelector(".notice").textContent;
            expect(text === "Hacker News saved. Effective next run.", `notice: ${text}`);
            const all = $('[data-filter="all"]').getAttribute("aria-pressed");
            expect(all === "true", "the filter still hides the saved source");
        """,
        # The filter the save left behind: pressing it closes the editor.
        sabotage="""$('[data-filter="rss"]').click();""",
        receipt=_stored("Hacker News", type="newsletter", email_match="from:hn@example.com"),
    ),
    Check(
        id="settings-load-failure",
        fixture="writable",
        path="/settings",
        preload=reject_get("/api/settings"),
        act="""
            await waitFor(() => $$("form.tab .actions-line .notice.err").length === 4, "4 notices");
        """,
        script="""
            const tabs = ["model", "digest", "pipeline", "notifications"];
            const wrong = tabs.filter((t) => !noticeOf(t).classList.contains("err")
              || !noticeOf(t).textContent.startsWith("Could not load settings: TypeError: boom"));
            expect(wrong.length === 0, `wrong notices: ${wrong}`);
            const live = tabs.filter((t) => !saveOf(t).disabled);
            expect(live.length === 0, `enabled: ${live}`);
            expect(!$("form.tab [data-loading]"), "a loading line is still shown");
        """,
        sabotage="""saveOf("digest").disabled = false;""",
    ),
    Check(
        id="settings-session-expired",
        fixture="writable",
        path="/settings",
        preload=answer_get("/api/settings", SESSION_EXPIRED),
        act="""
            await waitFor(() => $$("form.tab .actions-line .notice.err").length === 4, "4 notices");
        """,
        script=f"""
            const tabs = ["model", "digest", "pipeline", "notifications"];
            const wrong = tabs.filter((t) => !noticeOf(t).classList.contains("err")
              || noticeOf(t).textContent !== {json.dumps(SIGN_IN_AGAIN)});
            expect(wrong.length === 0, `wrong notices: ${{wrong}}`);
            const live = tabs.filter((t) => !saveOf(t).disabled);
            expect(live.length === 0, `enabled: ${{live}}`);
        """,
        sabotage="""noticeOf("digest").textContent = "Could not load settings: TypeError: x";""",
    ),
    *(
        Check(
            id=f"settings-{name}-on-load",
            fixture="writable",
            path="/settings",
            preload=answer_get("/api/settings", answer),
            act="""
                await waitFor(
                  () => $$("form.tab .actions-line .notice.err").length === 4, "4 notices");
            """,
            script=f"""
                const tabs = ["model", "digest", "pipeline", "notifications"];
                const wrong = tabs.filter((t) => !noticeOf(t).classList.contains("err")
                  || noticeOf(t).textContent !== {json.dumps(text)});
                expect(wrong.length === 0, `wrong: ${{wrong}}`);
            """,
            sabotage="""noticeOf("digest").textContent = "Could not load settings: x";""",
        )
        for name, answer, text in (
            ("redirected", REDIRECTED, SIGN_IN_AGAIN),
            ("access-off", ACCESS_OFF, ACCESS_NOT_SET_UP),
        )
    ),
    Check(
        id="sources-session-expired",
        fixture="writable",
        path="/settings#sources",
        preload=answer_get("/api/sources", SESSION_EXPIRED),
        act="""await waitFor(() => visible($("#sources-notice")), "the notice");""",
        script=f"""
            const notice = $("#sources-notice");
            expect(notice.classList.contains("err"), "not an error");
            expect(notice.textContent === {json.dumps(SIGN_IN_AGAIN)}, notice.textContent);
            expect($("#add-source").disabled, "Add source is enabled");
        """,
        sabotage="""$("#sources-notice").textContent = "Could not load sources: TypeError: x";""",
    ),
    Check(
        id="save-session-expired",
        fixture="writable",
        path="/settings#sources",
        preload=answer_post("/api/sources", SESSION_EXPIRED),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => settled($(".notice", editor())), "the notice");
        """,
        script=f"""
            const notice = editorAct("save").parentElement.querySelector(".notice");
            const text = notice.textContent;
            expect(notice.classList.contains("err"), `not an error: ${{text}}`);
            expect(text === {json.dumps(SIGN_IN_AGAIN)}, `notice: ${{text}}`);
        """,
        sabotage="""
            editorAct("save").parentElement.querySelector(".notice").textContent = "unauthorized";
        """,
        receipt=_stored("Hacker News", tags=["news", "tech"]),
    ),
    Check(
        id="settings-hides-the-archive-when-the-probe-refuses",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", ACCESS_OFF),
        act="await settingsLoaded();",
        script="""
            const archive = $(".site-nav a.archive-link");
            expect(archive && !visible(archive), "Archive shows on a refused probe");
            expect(!visible($(".site-nav a.signout-link")), "Sign out shows on a refused probe");
            expect(!$(".brand").hasAttribute("href"), `brand links ${$(".brand").href}`);
            expect(visible($(".brand")), "the brand is gone");
        """,
        sabotage="""$$(".site-nav a").forEach((a) => { a.hidden = false; });""",
    ),
    Check(
        id="settings-links-the-archive-on-the-worker",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", SIGNED_IN),
        act="""
            await waitFor(() => visible($(".site-nav a.archive-link")), "Archive");
        """,
        script="""
            const href = $(".brand").getAttribute("href");
            expect(href === "index.html", `brand links ${href}`);
            expect(!visible($(".signin-link")), "Sign in shows");
        """,
        sabotage="""$(".brand").removeAttribute("href");""",
    ),
    # The owner's rule (2026-11-24): a signed-in reader has the Archive and Settings links on every
    # page, the hosted settings page too, whose probe is answered as a tenant's page's is.
    Check(
        id="settings-links-archive-and-settings-on-hosted",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", HOSTED_SIGNED_IN),
        act="""await waitFor(() => visible($(".site-nav a.settings-link")), "Settings");""",
        script="""
            const archive = $(".site-nav a.archive-link");
            expect(archive && visible(archive), "Archive is hidden from a signed-in reader");
            expect(archive.getAttribute("href") === "index.html", `Archive links ${archive.href}`);
            const settings = $(".site-nav a.settings-link");
            const resolved = new URL(settings.getAttribute("href"), location.href).pathname;
            expect(resolved === location.pathname, `Settings leads to ${resolved}`);
            expect($(".brand").getAttribute("href") === "index.html", "the brand links nowhere");
            expect($$(".gated").every((g) => !visible(g)), "a gated control shows on hosted");
            expect(!visible($(".signin-link")), "Sign in shows");
        """,
        # The probe as it was: the hosted answer opened the Settings link alone.
        sabotage="""$(".site-nav a.archive-link").hidden = true;""",
    ),
    # A hosted reader signs out from the site bar, as from every page the Worker serves a session;
    # /logout is the Worker's sign-out (workers/app/src/hosted_login.js).
    Check(
        id="settings-links-sign-out-on-hosted",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", HOSTED_SIGNED_IN),
        act="""await waitFor(() => visible($(".site-nav a.settings-link")), "Settings");""",
        script=f"""
            const out = $(".site-nav a.signout-link");
            expect(out && visible(out), "Sign out is hidden from a signed-in hosted reader");
            const target = new URL(out.getAttribute("href"), location.href).pathname;
            expect(target === "/logout", `Sign out leads to ${{target}}`);
            const words = out.textContent.trim();
            expect(words === {json.dumps(PAGE("site.sign_out"))}, `Sign out reads ${{words}}`);
        """,
        # The site bar before Sign out came back: the link never opens.
        sabotage="""$(".site-nav a.signout-link").hidden = true;""",
    ),
    # A cloud or local page has no sign-out of this kind: the app Worker's answer leaves it closed.
    Check(
        id="settings-no-sign-out-off-hosted",
        fixture="readonly",
        path="/settings",
        preload=answer_get("/api/vote", SIGNED_IN),
        act="""await waitFor(() => visible($(".site-nav a.archive-link")), "Archive");""",
        script="""
            expect(!visible($(".site-nav a.signout-link")), "Sign out shows off the hosted Worker");
        """,
        sabotage="""$(".site-nav a.signout-link").hidden = false;""",
    ),
    Check(
        id="sources-load-failure",
        fixture="writable",
        path="/settings#sources",
        preload=reject_get("/api/sources"),
        act="""await waitFor(() => visible($("#sources-notice")), "the notice");""",
        script="""
            const notice = $("#sources-notice");
            expect(notice.classList.contains("err"), "not an error");
            expect(notice.textContent.startsWith("Could not load sources:"), notice.textContent);
            expect($("#add-source").disabled, "Add source is enabled");
            expect($$("tr.src-row").length === 0, "rows were listed");
            expect(!$("#src-body [data-loading]"), "the loading row is still shown");
        """,
        sabotage="""$("#add-source").disabled = false;""",
    ),
    Check(
        id="digest-posts-values-only",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_STYLE,
        script="",
        sabotage_preload=also_post(
            "/api/settings/values", "/api/settings/schedule", {"times": ["08:00", "20:00"]}
        ),
        receipt=_calls([{"digest.style_prompt": "Short"}]),
    ),
    Check(
        id="digest-posts-hours-only",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#morning"), "9");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the save");
        """,
        script="",
        sabotage_preload=also_post(
            "/api/settings/schedule",
            "/api/settings/values",
            {"values": {"digest.style_prompt": "x"}},
        ),
        receipt=_calls([{"general.digest_schedule": ["09:00", "20:00"]}]),
    ),
    Check(
        id="digest-partial-failure",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            offer($("#morning"), "25");
            setValue($("#morning"), "25");
            setValue($("#style-prompt"), "Short");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the save");
        """,
        script=f"""
            const notice = noticeOf("digest"), lines = notice.textContent.split("\\n");
            expect(notice.classList.contains("err"), `not an error: ${{notice.textContent}}`);
            expect(lines.length === 2 && lines[0].startsWith({HOURS_NOT_SAVED})
              && lines[0].length > {HOURS_NOT_SAVED}.length, `lines: ${{lines}}`);
            expect(lines[1].startsWith("Style: Short."), `lines: ${{lines}}`);
            expect(!saveOf("digest").disabled, "the digest Save was disabled");
            expect($("#morning").value === "25", `morning: ${{$("#morning").value}}`);
            setValue($("#style-prompt"), "x");
            expect(navOf("digest").classList.contains("dirty"), "the failed hours look saved");
        """,
        sabotage="""noticeOf("digest").classList.remove("err");""",
        receipt=_calls([{"digest.style_prompt": "Short"}]),
    ),
    *(
        Check(
            id=f"save-held-in-flight-{tab}",
            fixture="writable",
            path=f"/settings#{tab}",
            preload=hold_post(path),
            act=_save_edit_during(tab) + "await sleep(100);",
            script=f"""
                expect(saveOf("{tab}").disabled, "Save came back while the save was in flight");
                expect(window.__posts === 1, `POSTs: ${{window.__posts}}`);
                const notice = noticeOf("model");
                expect("{tab}" !== "model" || (visible(notice)
                  && notice.textContent === "Checking with the provider…"),
                  `the model notice: ${{visible(notice) && notice.textContent}}`);
            """,
            sabotage=f"""saveOf("{tab}").disabled = false;""",
        )
        for tab, (path, _, _) in IN_FLIGHT.items()
    ),
    *(
        Check(
            id=f"edit-during-save-stays-dirty-{tab}",
            fixture="writable",
            path=f"/settings#{tab}",
            preload=hold_post(IN_FLIGHT[tab][0]),
            act=_save_edit_during(tab)
            + f"""
                window.__release();
                await waitFor(() => settled(noticeOf("{tab}"))
                  && !noticeOf("{tab}").textContent.startsWith("Checking"), "the answer");
            """,
            script=f"""
                const value = {json.dumps(field)}, wanted = {json.dumps(typed)};
                expect($(value).value === wanted, `field: ${{$(value).value}}`);
                expect(!saveOf("{tab}").disabled, "the edit made during the save looks saved");
                expect(navOf("{tab}").classList.contains("dirty"), "no dirty mark");
            """,
            sabotage=f"""
                saveOf("{tab}").disabled = true;
                navOf("{tab}").classList.remove("dirty");
            """,
            receipt=_last_call(stored),
        )
        for tab, field, typed, stored in (
            (
                "model",
                "#model-input",
                "edited-model",
                {"llm_provider.provider": "anthropic", "llm_provider.model": ""},
            ),
            (
                "notifications",
                "#discord-webhook",
                EDITED_WEBHOOK,
                {"notify.discord_webhook_url": NEW_WEBHOOK},
            ),
        )
    ),
    Check(
        id="editor-save-held-in-flight",
        fixture="writable",
        path="/settings#sources",
        preload=hold_post("/api/sources"),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => window.__release, "the held save");
            setValue($("#e-tags", editor()), "news, edited");
            editorAct("save").click();
            await sleep(100);
        """,
        script="""
            expect(editorAct("save").disabled, "Save source came back during the save");
            expect(window.__posts === 1, `POSTs: ${window.__posts}`);
        """,
        sabotage="""editorAct("save").disabled = false;""",
    ),
    Check(
        id="editor-locked-while-saving",
        fixture="writable",
        path="/settings#sources",
        preload=hold_post("/api/sources"),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => window.__release, "the held save");
        """,
        # Typing, not setValue: an edit the reload would drop must not get in.
        script="""
            const tags = $("#e-tags", editor());
            tags.focus();
            document.execCommand("insertText", false, ", typed");
            expect(tags.value === "news", `typed during the save: ${tags.value}`);
        """,
        sabotage="""editor().inert = false;""",
    ),
    Check(
        id="retire-arms",
        fixture="writable",
        path="/settings#sources",
        act=ARM_RETIRE,
        script="""
            const retire = editorAct("retire");
            expect(retire.textContent === "Confirm retire", `text: ${retire.textContent}`);
            expect(retire.classList.contains("armed"), "not armed");
        """,
        sabotage="""editorAct("retire").classList.remove("armed");""",
        receipt=_still_listed("Hacker News"),
    ),
    Check(
        id="retire-reverts",
        fixture="writable",
        path="/settings#sources",
        act=ARM_RETIRE + "await sleep(3300);",
        script="""
            const retire = editorAct("retire");
            expect(retire.textContent === "Retire", `text: ${retire.textContent}`);
            expect(!retire.classList.contains("armed"), "still armed");
        """,
        sabotage="""editorAct("retire").classList.add("armed");""",
        receipt=_still_listed("Hacker News"),
    ),
    Check(
        id="retire-deletes",
        fixture="writable",
        path="/settings#sources",
        preload=REFUSE_CONFIRM,
        act="""
            await openRow("Simon Willison");
            editorAct("retire").click();
            await sleep(200);
            editorAct("retire").click();
            await waitFor(() => visible($("#sources-notice")), "the toolbar notice");
        """,
        script="""
            expect(!window.__confirmCalled, "window.confirm was called");
            expect(!rowNames().includes("Simon Willison"), `rows: ${rowNames()}`);
            const text = $("#sources-notice").textContent;
            expect(text === "Simon Willison retired. Effective next run.", `notice: ${text}`);
        """,
        sabotage_preload=IGNORE_ARMED_RETIRE,
        receipt=lambda fixture: (
            "Simon Willison is still listed" if "Simon Willison" in fixture.sources else None
        ),
    ),
    # A newsletter source is stopped, not deleted: with no row, its sender's next mail would make
    # it again (ADR-0050). Its row stays, marked, and the button says what it does.
    Check(
        id="stop-keeps-a-newsletter-row",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("曼報");
            ctx.label = editorAct("retire").textContent;
            editorAct("retire").click();
            await sleep(200);
            ctx.armed = editorAct("retire").textContent;
            editorAct("retire").click();
            await waitFor(() => visible($("#sources-notice")), "the toolbar notice");
        """,
        script="""
            const said = `button: ${ctx.label}, ${ctx.armed}`;
            expect(ctx.label === "Stop" && ctx.armed === "Confirm stop", said);
            expect(rowNames().some((name) => name.startsWith("曼報")), `rows: ${rowNames()}`);
            const text = $("#sources-notice").textContent;
            expect(text === "曼報 stopped. Effective next run.", `notice: ${text}`);
            const name = $$("#src-body tr.src-row").find((r) => r.dataset.name === "曼報").cells[0];
            expect(name.textContent.includes("Stopped"), `row: ${name.textContent}`);
        """,
        sabotage_preload=IGNORE_ARMED_RETIRE,
        receipt=lambda fixture: (
            None
            if fixture.sources.get("曼報") and fixture.sources["曼報"].review == "declined"
            else "曼報 is not listed as stopped"
        ),
    ),
    Check(
        id="restore-a-stopped-source",
        fixture="writable",
        path="/settings#sources",
        setup=lambda fixture: fixture.sources.update(
            {"曼報": fixture.sources["曼報"].model_copy(update={"review": "declined"})}
        ),
        act="""
            await openRow("曼報");
            ctx.retireShown = visible(editorAct("retire"));
            editorAct("restore").click();
            await waitFor(() => visible($("#sources-notice")), "the toolbar notice");
        """,
        script="""
            expect(!ctx.retireShown, "Stop is shown on a stopped source");
            const text = $("#sources-notice").textContent;
            expect(text === "曼報 restored: its mail is taken again.", `notice: ${text}`);
            const name = $$("#src-body tr.src-row").find((r) => r.dataset.name === "曼報").cells[0];
            expect(!name.textContent.includes("Stopped"), `row: ${name.textContent}`);
        """,
        sabotage="""
            const row = $$("#src-body tr.src-row").find((r) => r.dataset.name === "曼報");
            row.cells[0].append("Stopped");
        """,
        receipt=lambda fixture: (
            None if fixture.sources["曼報"].review == "kept" else "曼報 is still stopped"
        ),
    ),
    # The last source may go: an empty table is a deployment waiting for
    # onboarding, so the page leaves the empty-table line behind.
    Check(
        id="retire-last-allowed",
        fixture="writable",
        path="/settings#sources",
        setup=_keep_only("Hacker News"),
        act="""
            await openRow("Hacker News");
            editorAct("retire").click();
            await sleep(200);
            editorAct("retire").click();
            await waitFor(() => visible($("#sources-notice")), "the toolbar notice");
        """,
        script="""
            const text = $("#sources-notice").textContent;
            expect(text === "Hacker News retired. Effective next run.", `notice: ${text}`);
            const rows = $$("#src-body tr").map((row) => row.textContent.trim());
            const copy = "No sources yet. The next run waits until one is added.";
            expect(same(rows, [copy]), `rows: ${rows}`);
        """,
        sabotage_preload=IGNORE_ARMED_RETIRE,
        receipt=lambda fixture: (
            "Hacker News is still listed" if "Hacker News" in fixture.sources else None
        ),
    ),
    # A pressed button is disabled while its write is out, which drops focus; a
    # keyboard reader gets it back where the result left them.
    Check(
        id="source-save-failure-focuses-save",
        fixture="writable",
        path="/settings#sources",
        focused=True,
        act="""
            await openRow("Hacker News");
            setValue($("#e-url", editor()), "");
            editorAct("save").focus();
        """,
        gestures=({"key": "Enter"},),
        script="""
            const notice = editorAct("save").parentElement.querySelector(".notice");
            await waitFor(() => settled(notice), "the refusal");
            const now = document.activeElement;
            const at = now && (now.dataset.act || now.id || now.tagName);
            expect(now === editorAct("save"), `focus is on ${at}`);
        """,
        sabotage=NO_FOCUS,
        receipt=_stored("Hacker News", url="https://hnrss.org/frontpage?points=200"),
    ),
    Check(
        id="retire-failure-focuses-retire",
        fixture="writable",
        path="/settings#sources",
        preload=ANSWER_DELETE_REFUSED,
        focused=True,
        act="""
            await openRow("Hacker News");
            editorAct("retire").focus();
        """,
        gestures=({"key": "Enter"}, {"key": "Enter"}),
        script="""
            const notice = editorAct("retire").parentElement.querySelector(".notice");
            await waitFor(() => settled(notice), "the refusal");
            const now = document.activeElement;
            const at = now && (now.dataset.act || now.id || now.tagName);
            expect(now === editorAct("retire"), `focus is on ${at}`);
        """,
        sabotage=NO_FOCUS,
        receipt=_still_listed("Hacker News"),
    ),
    Check(
        id="retire-focuses-add",
        fixture="writable",
        path="/settings#sources",
        focused=True,
        act="""
            await openRow("Simon Willison");
            editorAct("retire").focus();
        """,
        gestures=({"key": "Enter"}, {"key": "Enter"}),
        script="""
            await waitFor(() => visible($("#sources-notice")), "the toolbar notice");
            const now = document.activeElement;
            expect(now === $("#add-source"), `focus is on ${now && (now.id || now.tagName)}`);
        """,
        sabotage=NO_FOCUS,
        receipt=lambda fixture: (
            "Simon Willison is still listed" if "Simon Willison" in fixture.sources else None
        ),
    ),
    Check(
        id="missing-marked",
        fixture="writable",
        path="/settings#digest",
        setup=_unset(),
        act="""
            await providersLoaded();
            // The border colour transitions; read it once that has settled.
            await sleep(400);
            const swatch = document.createElement("i");
            swatch.style.color = "var(--warn)";
            document.body.append(swatch);
            ctx.warn = getComputedStyle(swatch).color;
            swatch.remove();
        """,
        script="""
            const field = $("#style-prompt");
            expect(field.getAttribute("aria-invalid") === "true", "the field is not marked");
            expect(field.value === "" && field.placeholder === "Not set",
              `field: ${field.value} / ${field.placeholder}`);
            const border = getComputedStyle(field).borderTopColor;
            expect(border === ctx.warn, `border: ${border}, warn: ${ctx.warn}`);
            const notice = $("#digest-missing");
            expect(visible(notice) && notice.classList.contains("err"), "no category notice");
            expect(notice.textContent.startsWith("Not set yet: ")
              && notice.textContent.includes("Timezone"), notice.textContent);
            expect(navOf("digest").classList.contains("missing"), "Digest has no missing mark");
            expect($('.settings-nav a[data-tab="pipeline"].missing'), "Pipeline has no mark");
            const dot = getComputedStyle($(".missing-dot", navOf("digest"))).visibility;
            expect(dot === "visible", `the dot is ${dot}`);
            const checked = $$("input[name=provider]:checked").map((input) => input.value);
            expect(checked.length === 0, `checked: ${checked}`);
        """,
        sabotage="""$("#style-prompt").removeAttribute("aria-invalid");""",
    ),
    Check(
        id="missing-optional-quiet",
        fixture="writable",
        path="/settings#notifications",
        setup=_unset("notify.own_addresses"),
        act="await settingsLoaded();",
        script="""
            // An optional key with no stored value is still listed as missing (the placeholder
            // says so), but a next issue does not wait for it: no notice, no mark, no invalid.
            const field = $("#own-addresses");
            expect(field.placeholder === "Not set", `placeholder: ${field.placeholder}`);
            expect(!field.hasAttribute("aria-invalid"), "the optional field is marked invalid");
            expect(!visible($("#notifications-missing")), "the category notice is shown");
            expect(!navOf("notifications").classList.contains("missing"),
              "Notifications is marked");
        """,
        sabotage="""
            $("#own-addresses").setAttribute("aria-invalid", "true");
        """,
    ),
    Check(
        id="missing-clears-on-save",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.timezone"),
        act="""
            await providersLoaded();
            ctx.marked = navOf("digest").classList.contains("missing");
            setValue($("#timezone"), "Europe/Berlin");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(ctx.marked, "Digest was not marked before the save");
            expect(!visible($("#digest-missing")), "the category notice is still shown");
            expect(!navOf("digest").classList.contains("missing"), "Digest is still marked");
            const field = $("#timezone");
            expect(!field.hasAttribute("aria-invalid"), "the field is still marked");
            expect(!visible($("#timezone-detected")), "the saved zone is still marked detected");
        """,
        sabotage="""navOf("digest").classList.add("missing");""",
        receipt=_calls([{"general.timezone": "Europe/Berlin"}]),
    ),
    Check(
        id="missing-readonly",
        fixture="readonly",
        path="/settings#digest",
        setup=_unset("digest.style_prompt"),
        act="""await waitFor(() => visible($("#digest-missing")), "the category notice");""",
        script="""
            const text = $("#digest-missing").textContent;
            expect(text.startsWith("Not set yet: Style."), text);
        """,
        sabotage="""$("#digest-missing").textContent = "Missing: Style.";""",
    ),
    Check(
        id="missing-none-when-set",
        fixture="writable",
        path="/settings",
        act="await settingsLoaded();",
        script="""
            const marked = $$(".settings-nav a.missing").map((a) => a.dataset.tab);
            expect(marked.length === 0, `marked: ${marked}`);
            const shown = $$('[id$="-missing"]').filter(visible).map((n) => n.id);
            expect(shown.length === 0, `notices: ${shown}`);
        """,
        sabotage="""navOf("model").classList.add("missing");""",
    ),
    Check(
        id="missing-focus-visible",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.style_prompt"),
        focused=True,
        act="""
            await providersLoaded();
            $("#style-prompt").focus();
            // The border colour transitions; read it once that has settled.
            await sleep(400);
            const swatch = document.createElement("i");
            swatch.style.color = "var(--accent)";
            document.body.append(swatch);
            ctx.accent = getComputedStyle(swatch).color;
            swatch.remove();
        """,
        script="""
            const field = $("#style-prompt");
            expect(document.activeElement === field, "the field is not focused");
            expect(field.getAttribute("aria-invalid") === "true", "the field is not marked");
            const border = getComputedStyle(field).borderTopColor;
            expect(border === ctx.accent, `border: ${border}, accent: ${ctx.accent}`);
        """,
        # The cascade this fixed: the missing-value border declared after focus.
        sabotage="""
            const style = document.createElement("style");
            style.textContent = '.input[aria-invalid="true"] { border-color: var(--warn); }';
            document.head.append(style);
            await sleep(400);
        """,
    ),
    Check(
        id="digest-language-offers-the-listed-languages-by-name",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script=f"""
            const field = $("#output-language");
            expect(field.tagName === "SELECT", `the field is a ${{field.tagName}}`);
            const wanted = {json.dumps([list(pair) for pair in LANGUAGES], ensure_ascii=False)};
            expect(same(options(field), wanted), `options: ${{JSON.stringify(options(field))}}`);
            const stored = {json.dumps(PROBE_VALUES["digest.output_language"])};
            expect(field.value === stored, `selected: ${{field.value}}`);
        """,
        # After the act: the options lose the file's order.
        sabotage="""
            const field = $("#output-language");
            field.append(field.options[0]);
        """,
    ),
    Check(
        id="chinese-page-words-a-new-source-and-its-refusal-from-its-catalog",
        fixture="writable",
        path="/settings#sources",
        setup=_holding(TRADITIONAL_CHINESE),
        act="""
            await sourcesLoaded();
            $("#add-source").click();
            await waitFor(editor, "the editor");
            setValue($("#e-name", editor()), "新來源");
            editorAct("save").click();
            const notice = () => editorAct("save").parentElement.querySelector(".notice");
            await waitFor(() => settled(notice()), "the refusal");
        """,
        script=f"""
            const lang = document.documentElement.lang;
            expect(lang === "zh-Hant", `lang: ${{lang}}`);
            const tab = navOf("notifications").textContent.trim();
            expect(tab === {json.dumps(CHINESE("settings.tab_notifications"), ensure_ascii=False)},
              `Notifications tab: ${{tab}}`);
            const title = $(".editor-title", editor()).textContent;
            expect(title === {json.dumps(CHINESE("settings.new_source"), ensure_ascii=False)},
              `editor title: ${{title}}`);
            const refusal = editorAct("save").parentElement.querySelector(".notice").textContent;
            const wanted = {json.dumps(CHINESE("settings_api.rss_needs_url"), ensure_ascii=False)};
            expect(refusal === wanted, `refusal: ${{refusal}}`);
        """,
        # After the act: the server's refusal, as an English-only server words it.
        sabotage=f"""
            editorAct("save").parentElement.querySelector(".notice").textContent =
              {json.dumps(translator("en")("settings_api.rss_needs_url"))};
        """,
    ),
    Check(
        id="chinese-page-arms-turn-off-in-its-own-words",
        fixture="writable",
        path="/settings#notifications",
        setup=_holding(TRADITIONAL_CHINESE),
        act="""
            await settingsLoaded();
            ctx.label = $("#notify-off").textContent;
            $("#notify-off").click();
            ctx.armed = $("#notify-off").textContent;
        """,
        script=f"""
            const label = {json.dumps(CHINESE("settings.turn_off"), ensure_ascii=False)};
            expect(ctx.label === label, `Turn off reads ${{ctx.label}}`);
            const armed = {json.dumps(CHINESE("settings.confirm_turn_off"), ensure_ascii=False)};
            expect(ctx.armed === armed, `armed, it reads ${{ctx.armed}}`);
        """,
        # After the act: the armed label a script with English literals sets.
        sabotage=f"""ctx.armed = {json.dumps(translator("en")("settings.confirm_turn_off"))};""",
    ),
    Check(
        id="digest-keeps-an-unlisted-stored-value",
        fixture="writable",
        path="/settings#digest",
        setup=_holding(UNLISTED),
        act="await settingsLoaded();",
        script=f"""
            const language = $("#output-language"), zone = $("#timezone");
            const tag = {json.dumps(UNLISTED["digest.output_language"])};
            expect(language.value === tag, `language: ${{language.value}}`);
            expect(language.selectedOptions[0].textContent === tag,
              `shown as ${{language.selectedOptions[0].textContent}}`);
            expect(zone.value === {json.dumps(UNLISTED["general.timezone"])},
              `timezone: ${{zone.value}}`);
            expect(saveOf("digest").disabled, "Save is live over untouched values");
        """,
        # After the act: the stored language's option is gone, as a list-only select's would be.
        sabotage=f"""
            $("#output-language").querySelector(
              'option[value={json.dumps(UNLISTED["digest.output_language"])}]').remove();
        """,
    ),
    Check(
        id="digest-save-keeps-an-unlisted-value-it-did-not-change",
        fixture="writable",
        path="/settings#digest",
        setup=_holding(UNLISTED),
        act="""
            await settingsLoaded();
            setValue($("#style-prompt"), "Short");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            const text = noticeOf("digest").textContent;
            expect(!noticeOf("digest").classList.contains("err"), `an error: ${text}`);
        """,
        # The page sends the language too, as one that lost the unlisted value would.
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.output_language"] = "en";'
        ),
        receipt=_calls([{"digest.style_prompt": "Short"}]),
    ),
    Check(
        id="digest-timezone-lists-the-browsers-zones-and-utc",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script="""
            const field = $("#timezone");
            expect(field.tagName === "SELECT", `the field is a ${field.tagName}`);
            const zones = options(field).map(([value]) => value);
            const missing = Intl.supportedValuesOf("timeZone").filter((z) => !zones.includes(z));
            expect(!missing.length, `missing: ${missing.slice(0, 5)}`);
            expect(zones.includes("UTC"), "UTC is not offered");
            expect(field.value === "Asia/Taipei", `selected: ${field.value}`);
        """,
        sabotage="""$('#timezone option[value="UTC"]').remove();""",
    ),
    Check(
        id="digest-timezone-with-none-stored-opens-on-the-browsers",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.timezone"),
        preload=PIN_ZONE,
        act="await settingsLoaded();",
        script=f"""
            const field = $("#timezone");
            expect(field.value === {json.dumps(BROWSER_ZONE)}, `selected: ${{field.value}}`);
            const line = $("#timezone-detected");
            expect(visible(line) && line.textContent.startsWith("Detected from this browser"),
              "the zone is not marked detected");
            expect(!saveOf("digest").disabled, "Save is not live for the detected zone");
            expect(navOf("digest").classList.contains("dirty"), "Digest has no unsaved mark");
        """,
        sabotage="""$("#timezone-detected").hidden = true;""",
    ),
    Check(
        id="digest-timezone-detected-is-saved-as-it-stands",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.timezone"),
        preload=PIN_ZONE,
        act="""
            await settingsLoaded();
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(!visible($("#timezone-detected")), "the saved zone is still marked detected");
        """,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["general.timezone"] = "UTC";'
        ),
        receipt=_calls([{"general.timezone": BROWSER_ZONE}]),
    ),
    Check(
        id="first-boot-notify-off",
        fixture="writable",
        path="/settings#notifications",
        setup=_unset(),
        act="""
            await providersLoaded();
            ctx.shown = visible($("#notify-off"));
            $("#notify-off").click();
            await sleep(200);
            $("#notify-off").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
        """,
        script="""
            expect(ctx.shown, "Turn off is hidden while no webhook is stored");
            expect(!$("#discord-webhook").hasAttribute("aria-invalid"), "the webhook is marked");
            const text = $("#notifications-missing").textContent;
            expect(!text.includes("Discord webhook"), `notice: ${text}`);
            const state = $("#notify-state");
            expect(visible(state), "Notifications are off. is not shown");
        """,
        sabotage_preload=rewrite_post("/api/settings/notify", "body.off = false;"),
        receipt=_last_call({"notify.discord_webhook_url": ""}),
    ),
    Check(
        id="first-boot-notify-completes",
        fixture="writable",
        path="/settings#notifications",
        setup=_unset("notify.discord_webhook_url", "notify.email_to", "notify.email_from"),
        act="""
            await settingsLoaded();
            ctx.enabled = !saveOf("notifications").disabled;
            $("#notify-off").click();
            await sleep(200);
            $("#notify-off").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
            saveOf("notifications").click();
            await waitFor(() => saveOf("notifications").disabled
              && !noticeOf("notifications").textContent.startsWith("Sending"), "the save");
        """,
        script="""
            expect(ctx.enabled, "Save was disabled with the email pair missing");
            expect(!visible($("#notifications-missing")), "the category notice is still shown");
            expect(!navOf("notifications").classList.contains("missing"),
              "Notifications is still marked");
            const marked = $$('#notify-form [aria-invalid="true"]').map((el) => el.id);
            expect(marked.length === 0, `marked: ${marked}`);
        """,
        sabotage_preload=rewrite_post("/api/settings/email", 'body.email_to = "x@example.test";'),
        receipt=_calls(
            [
                {"notify.discord_webhook_url": ""},
                {"notify.email_to": "", "notify.email_from": ""},
            ]
        ),
    ),
    Check(
        id="first-boot-style-empty",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.style_prompt"),
        act="""
            await settingsLoaded();
            ctx.enabled = !saveOf("digest").disabled;
            ctx.dirty = navOf("digest").classList.contains("dirty");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(ctx.enabled, "Save was disabled with Style missing");
            expect(!ctx.dirty, "Digest had a dirty mark before any edit");
            expect(!visible($("#digest-missing")), "the category notice is still shown");
            expect(!navOf("digest").classList.contains("missing"), "Digest is still marked");
            expect(!$("#style-prompt").hasAttribute("aria-invalid"), "Style is still marked");
        """,
        # The answer before this fix: nothing is known to take an empty value.
        sabotage_preload=rewrite_state("data.sent_as_shown = [];"),
        receipt=_calls([{"digest.style_prompt": ""}]),
    ),
    Check(
        id="first-boot-select-sends-starting-value",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.summarize_follow"),
        act="""
            await settingsLoaded();
            ctx.enabled = !saveOf("digest").disabled;
            ctx.shown = $("#summarize-follow").selectedOptions[0]?.textContent;
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(ctx.enabled, "Save was disabled with Summarize follow missing");
            expect(ctx.shown === "Off", `shown before the save: ${ctx.shown}`);
            expect(!$("#summarize-follow").hasAttribute("aria-invalid"), "still marked");
        """,
        # The answer before this fix: the save is not offered the select.
        sabotage_preload=rewrite_state(
            "data.sent_as_shown = "
            'data.sent_as_shown.filter((k) => k !== "digest.summarize_follow");'
        ),
        receipt=_calls([{"digest.summarize_follow": False}]),
    ),
    Check(
        id="first-boot-select-shows-and-sends-its-starting-value",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.rank_by_preference"),
        act="""
            await settingsLoaded();
            ctx.value = $("#rank-by-preference").value;
            ctx.shown = $("#rank-by-preference").selectedOptions[0]?.textContent;
            ctx.enabled = !saveOf("digest").disabled;
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(ctx.value === "true", `value before the save: ${ctx.value}`);
            expect(ctx.shown === "On", `shown before the save: ${ctx.shown}`);
            expect(ctx.enabled, "Save was disabled with Vote order missing");
            expect(!$('#rank-by-preference option[value=""]'), "Not set is still an option");
        """,
        # The answer before this fix: the page knows no starting value, so it shows Not set.
        sabotage_preload=rewrite_state('delete data.starting["digest.rank_by_preference"];'),
        receipt=_calls([{"digest.rank_by_preference": True}]),
    ),
    Check(
        id="first-boot-select-without-starting-value-is-not-sent",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.timezone"),
        preload=NO_ZONE,
        act="""
            await settingsLoaded();
            const field = $("#timezone");
            ctx.value = field.value;
            ctx.shown = field.selectedOptions[0]?.textContent;
            setValue($("#style-prompt"), "Short");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            expect(ctx.value === "", `value before the save: ${ctx.value}`);
            expect(ctx.shown === "Not set", `shown before the save: ${ctx.shown}`);
            expect($("#timezone").hasAttribute("aria-invalid"), "Timezone is no longer marked");
            const notice = $("#digest-missing").textContent;
            expect(notice.includes("Timezone"), `notice: ${notice}`);
        """,
        # The answer before this fix: a save is offered the timezone it cannot answer.
        sabotage_preload=rewrite_state('data.sent_as_shown.push("general.timezone");'),
        receipt=_calls([{"digest.style_prompt": "Short"}]),
    ),
    Check(
        id="digest-posts-new-fields",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            setValue($("#timezone"), "Europe/Berlin");
            // A language other than the stored English, and one no catalog words, so the
            // answer stays English.
            setValue($("#output-language"), "ja");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""
            const text = noticeOf("digest").textContent;
            expect(text === "Timezone: Europe/Berlin, Output language: ja. Effective next run.",
              `notice: ${text}`);
        """,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.style_prompt"] = "x";'
        ),
        receipt=_calls([{"general.timezone": "Europe/Berlin", "digest.output_language": "ja"}]),
    ),
    Check(
        id="digest-style-empty",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            ctx.loaded = $("#style-prompt").value;
            setValue($("#style-prompt"), "");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")) && saveOf("digest").disabled,
              "the save");
        """,
        script="""expect(ctx.loaded === "x", `the style loaded as ${ctx.loaded}`);""",
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["digest.style_prompt"] = "x";'
        ),
        receipt=_calls([{"digest.style_prompt": ""}]),
    ),
    Check(
        id="digest-bad-timezone",
        fixture="writable",
        path="/settings#digest",
        act="""
            await settingsLoaded();
            offer($("#timezone"), "Mars/Base");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the notice");
        """,
        script="""
            const notice = $("#digest-result"), text = notice.textContent;
            expect(notice.classList.contains("err"), `not an error: ${text}`);
            const wanted = "Timezone not saved. Timezone: 'Mars/Base' is not a timezone this "
              + "server knows";
            expect(text === wanted, `notice: ${text}`);
            expect(navOf("digest").classList.contains("dirty"), "Digest lost its dirty mark");
            expect(!saveOf("digest").disabled, "the digest Save was disabled");
        """,
        sabotage="""$("#digest-result").classList.remove("err");""",
        receipt=_calls([]),
    ),
    Check(
        id="type-scale-saves",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_TYPE_SCALE.format(value="1.125"),
        script="""
            const text = $("#digest-result").textContent;
            expect(text.includes("Type size: 1.125."), `notice: ${text}`);
        """,
        sabotage="""$("#digest-result").textContent = "";""",
        receipt=_calls([{"digest.type_scale": 1.125}]),
    ),
    Check(
        id="type-scale-unset",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.type_scale"),
        act="await settingsLoaded();",
        script="""
            const select = $("#type-scale");
            expect(select.value === "1", `value: ${select.value}`);
            const shown = select.selectedOptions[0]?.textContent;
            expect(shown === "Default", `shown: ${shown}`);
            expect(!$('option[value=""]', select), "Not set is an option");
            expect(select.getAttribute("aria-invalid") === "true", "the field is not marked");
            const notice = $("#digest-missing").textContent;
            expect(notice.includes("Type size"), `notice: ${notice}`);
        """,
        sabotage="""$("#type-scale").prepend(new Option("Not set", "", true, true));""",
    ),
    Check(
        id="type-scale-unset-clears-on-save",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.type_scale"),
        act=SAVE_TYPE_SCALE.format(value="1"),
        script="""
            const select = $("#type-scale");
            expect(!$('option[value=""]', select), "Not set is still an option");
            expect(!select.hasAttribute("aria-invalid"), "the field is still marked");
        """,
        sabotage="""$("#type-scale").prepend(new Option("Not set", "", false, false));""",
        receipt=_calls([{"digest.type_scale": 1}]),
    ),
    Check(
        id="type-scale-applies-on-save",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_TYPE_SCALE.format(value="1.125"),
        script="""
            const scale = getComputedStyle(document.documentElement)
              .getPropertyValue("--type-scale").trim();
            expect(scale === "1.125", `--type-scale: ${scale}`);
        """,
        sabotage="""document.documentElement.style.removeProperty("--type-scale");""",
    ),
    Check(
        id="type-scale-kept-on-refusal",
        fixture="writable",
        path="/settings#digest",
        preload=answer_post(
            "/api/settings/values",
            """Promise.resolve(new Response(JSON.stringify({ok: false, error: "refused"}),
              {status: 400, headers: {"Content-Type": "application/json"}}))""",
        ),
        act="""
            await settingsLoaded();
            setValue($("#type-scale"), "1.125");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the notice");
        """,
        script="""
            const scale = getComputedStyle(document.documentElement)
              .getPropertyValue("--type-scale").trim();
            expect(scale === "1", `--type-scale: ${scale}`);
            expect($("#digest-result").classList.contains("err"), "the notice is not an error");
        """,
        sabotage="""document.documentElement.style.setProperty("--type-scale", "1.125");""",
        receipt=_calls([]),
    ),
    Check(
        id="hash-pipeline",
        fixture="readonly",
        path="/settings#pipeline",
        script="""
            expect(same(panels(), ["pipeline"]), `visible panels: ${panels()}`);
            expect(same(currentTabs(), ["#pipeline"]), `current: ${currentTabs()}`);
        """,
        sabotage="""$('.tab[data-tab="model"]').hidden = false;""",
    ),
    Check(
        id="pipeline-posts-changed-only",
        fixture="writable",
        path="/settings#pipeline",
        act="""
            await settingsLoaded();
            ctx.loaded = $("#max-articles").value;
            setValue($("#max-articles"), "400");
            saveOf("pipeline").click();
            await waitFor(() => settled(noticeOf("pipeline")) && saveOf("pipeline").disabled,
              "the save");
        """,
        script="""
            expect(ctx.loaded === "200", `loaded: ${ctx.loaded}`);
            const notice = $("#pipeline-result"), text = notice.textContent;
            expect(!notice.classList.contains("err"), `an error: ${text}`);
            expect(text === "Articles per run: 400. Effective next run.", `notice: ${text}`);
            expect(!navOf("pipeline").classList.contains("dirty"), "Pipeline is still marked");
        """,
        sabotage_preload=rewrite_post(
            "/api/settings/values", 'body.values["general.digest_window_hours"] = 24;'
        ),
        receipt=_calls([{"digest.max_articles_per_digest": 400}]),
    ),
    Check(
        id="pipeline-refusal",
        fixture="writable",
        path="/settings#pipeline",
        act="""
            await settingsLoaded();
            setValue($("#featured-threshold"), "150");
            saveOf("pipeline").click();
            await waitFor(() => settled(noticeOf("pipeline")), "the notice");
        """,
        script="""
            const notice = $("#pipeline-result"), text = notice.textContent;
            expect(visible(notice) && notice.classList.contains("err"), `not an error: ${text}`);
            expect(notice.parentElement === saveOf("pipeline").parentElement, "not beside Save");
            expect(text === "Top story score not saved. Top story score: Input should be less "
              + "than or equal to 100", text);
            expect(navOf("pipeline").classList.contains("dirty"), "Pipeline lost its dirty mark");
        """,
        sabotage="""$("#pipeline-result").hidden = true;""",
        receipt=_calls([]),
    ),
    Check(
        id="model-posts-vote-only",
        fixture="writable",
        path="/settings#model",
        act="""
            await settingsLoaded();
            ctx.loaded = $("#vote-seeds").value;
            setValue($("#vote-seeds"), "50");
            saveOf("model").click();
            await waitFor(() => settled(noticeOf("model")) && saveOf("model").disabled, "the save");
        """,
        script="""
            expect(ctx.loaded === "200", `loaded: ${ctx.loaded}`);
            const notice = noticeOf("model"), text = notice.textContent;
            expect(!notice.classList.contains("err"), `an error: ${text}`);
            expect(text.startsWith("Not checked: vote similarity is off."), `notice: ${text}`);
        """,
        sabotage_preload=also_post(
            "/api/settings/vote-similarity", "/api/settings", {"provider": "gemini", "model": ""}
        ),
        receipt=_calls(
            [
                {
                    "vote_similarity.enabled": False,
                    "vote_similarity.provider": "workers_ai",
                    "vote_similarity.model": "",
                    "vote_similarity.max_seeds": 50,
                }
            ]
        ),
    ),
    Check(
        id="model-vote-checking",
        fixture="writable",
        path="/settings#model",
        preload=hold_post("/api/settings/vote-similarity"),
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "true");
            saveOf("model").click();
            await waitFor(() => window.__release, "the held save");
        """,
        script="""
            const notice = noticeOf("model");
            expect(visible(notice) && notice.textContent === "Checking the embedder…",
              `notice: ${visible(notice) && notice.textContent}`);
            expect(saveOf("model").disabled, "Save came back while the check was out");
        """,
        sabotage="""noticeOf("model").textContent = "Checking with the provider…";""",
    ),
    # The embedder and the votes compared serve only vote similarity: they show only while it is on.
    Check(
        id="vote-fields-follow-vote-similarity",
        fixture="writable",
        path="/settings#model",
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "false");
            const fields = ["embedding-provider", "embedding-model", "vote-seeds"]
              .map((name) => `#${name}-field`);
            ctx.off = fields.map((s) => visible($(s)));
            setValue($("#vote-enabled"), "true");
        """,
        script="""
            expect(ctx.off.every((shown) => !shown), `shown while off: ${ctx.off}`);
            const fields = ["embedding-provider", "embedding-model", "vote-seeds"]
              .map((name) => `#${name}-field`);
            const on = fields.map((s) => visible($(s)));
            expect(on.every(Boolean), `hidden while on: ${on}`);
        """,
        sabotage="""$("#vote-seeds-field").hidden = true;""",
    ),
    Check(
        id="embedding-readiness",
        fixture="writable",
        path="/settings#model",
        act="""
            await waitFor(() => $$("input[name=embedding-provider]").length, "embedders");
            setValue($("#vote-enabled"), "true");
        """,
        script="""
            const radio = $('input[name=embedding-provider][value="workers_ai"]');
            const row = radio.closest("label.choice");
            const state = $(".label", row).textContent.trim();
            expect(state === "CLOUDFLARE_EMBEDDING_API_TOKEN missing", `workers_ai: ${state}`);
            expect(!radio.disabled && radio.checked, "workers_ai cannot be chosen or is unchosen");
            const input = $("#embedding-model-input");
            expect(input.placeholder === "@cf/baai/bge-m3", input.placeholder);
        """,
        sabotage="""$('input[name=embedding-provider][value="workers_ai"]').disabled = true;""",
    ),
    Check(
        id="refusal-marks-the-field",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_BAD_TIMEZONE,
        script="""
            expect($("#timezone").classList.contains("invalid"), "the field is not marked");
        """,
        sabotage="""$("#timezone").classList.remove("invalid");""",
        receipt=_calls([]),
    ),
    Check(
        id="refusal-explained-below-the-field",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_BAD_TIMEZONE,
        script=f"""
            const below = $("#timezone").nextElementSibling;
            expect(visible(below) && below.classList.contains("err"), "no error below the field");
            expect(below.textContent === {json.dumps(TIMEZONE_REFUSED)}, below.textContent);
        """,
        sabotage="""$("#timezone").nextElementSibling.hidden = true;""",
        receipt=_calls([]),
    ),
    Check(
        id="refusal-clears-on-edit",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_BAD_TIMEZONE + """setValue($("#timezone"), "Europe/Berlin");""",
        script="""
            const field = $("#timezone");
            expect(!field.classList.contains("invalid"), "the field is still marked");
            expect(!visible(field.nextElementSibling), "the field's notice is still shown");
            expect(!field.hasAttribute("aria-invalid"), "the field is still announced invalid");
            expect(!field.hasAttribute("aria-describedby"), "the field still points at a notice");
        """,
        sabotage="""$("#timezone").classList.add("invalid");""",
    ),
    Check(
        id="refusal-is-announced",
        fixture="writable",
        path="/settings#digest",
        act=SAVE_BAD_TIMEZONE,
        script=f"""
            const field = $("#timezone"), below = field.nextElementSibling;
            expect(field.getAttribute("aria-invalid") === "true", "the field is not announced");
            const described = document.getElementById(field.getAttribute("aria-describedby"));
            expect(described === below, "the field is not described by its notice");
            expect(described.textContent === {json.dumps(TIMEZONE_REFUSED)}, described.textContent);
        """,
        sabotage="""$("#timezone").removeAttribute("aria-describedby");""",
        receipt=_calls([]),
    ),
    Check(
        id="refusal-keeps-a-missing-mark",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("general.timezone"),
        act=SAVE_BAD_TIMEZONE + """setValue($("#timezone"), "Europe/Berlin");""",
        script="""
            const field = $("#timezone");
            expect(!field.classList.contains("invalid"), "the refusal is still marked");
            expect(field.getAttribute("aria-invalid") === "true", "the missing mark went with it");
        """,
        sabotage="""$("#timezone").removeAttribute("aria-invalid");""",
    ),
    Check(
        id="model-refusal-marks-the-model",
        fixture="writable",
        path="/settings#model",
        preload=refuse_post("/api/settings", MODEL_REFUSED, "llm_provider.model"),
        act="""
            await settingsLoaded();
            $('input[value="anthropic"]').click();
            saveOf("model").click();
            await waitFor(() => settled(noticeOf("model")), "the refusal");
        """,
        script=f"""
            const field = $("#model-input"), below = field.nextElementSibling;
            const wanted = {json.dumps(MODEL_REFUSED)};
            expect(field.classList.contains("invalid"), "the model is not marked");
            expect(visible(below) && below.textContent === wanted, `below: ${{below.textContent}}`);
            expect(noticeOf("model").textContent === wanted, noticeOf("model").textContent);
        """,
        sabotage="""$("#model-input").classList.remove("invalid");""",
    ),
    Check(
        id="refusal-marks-a-choice-list",
        fixture="writable",
        path="/settings#model",
        preload=refuse_post(
            "/api/settings/vote-similarity", EMBEDDER_REFUSED, "vote_similarity.provider"
        ),
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "true");
            saveOf("model").click();
            await waitFor(() => settled(noticeOf("model")), "the refusal");
        """,
        script=WARN
        + f"""
            const choices = $("#embedding-providers"), below = choices.nextElementSibling;
            const border = getComputedStyle(choices).borderTopColor;
            expect(border === warnOf(), `border: ${{border}}`);
            expect(visible(below) && below.textContent === {json.dumps(EMBEDDER_REFUSED)},
              `below: ${{below.textContent}}`);
        """,
        sabotage="""$("#embedding-providers").classList.remove("invalid");""",
    ),
    Check(
        id="source-refusal-marks-the-field",
        fixture="writable",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            setValue($("#e-url", editor()), "");
            editorAct("save").click();
            await waitFor(() => settled(editorAct("save").parentElement.querySelector(".notice")),
              "the refusal");
        """,
        script="""
            const url = $("#e-url", editor()), below = url.nextElementSibling;
            expect(url.classList.contains("invalid"), "Feed URL is not marked");
            expect(visible(below) && below.textContent === "An RSS source needs a Feed URL.",
              `below: ${below.textContent}`);
        """,
        sabotage="""$("#e-url", editor()).classList.remove("invalid");""",
        receipt=_stored("Hacker News", url="https://hnrss.org/frontpage?points=200"),
    ),
    *(
        Check(
            id=f"busy-notice-{save}",
            fixture="writable",
            path=start,
            preload=hold_post(post),
            act=f"""
                await settingsLoaded();
                {change}
                saveOf("{tab}").click();
                await waitFor(() => window.__release, "the held save");
            """,
            script=f"""
                const notice = noticeOf("{tab}");
                expect(visible(notice) && notice.textContent === {json.dumps(busy)},
                  `notice: ${{visible(notice) && notice.textContent}}`);
                expect(notice.getAttribute("aria-busy") === "true", "the notice is not busy");
            """,
            sabotage=f"""noticeOf("{tab}").removeAttribute("aria-busy");""",
        )
        for save, (start, post, change, tab, busy) in BUSY.items()
    ),
    Check(
        id="busy-notice-turn-off",
        fixture="writable",
        path="/settings#notifications",
        preload=hold_post("/api/settings/notify"),
        act="""
            await settingsLoaded();
            $("#notify-off").click();
            await sleep(200);
            $("#notify-off").click();
            await waitFor(() => window.__release, "the held turn off");
        """,
        script=f"""
            const notice = $("#notify-result");
            const busy = {json.dumps(PAGE("settings.turning_off"))};
            expect(visible(notice) && notice.textContent === busy,
              `notice: ${{visible(notice) && notice.textContent}}`);
            expect(notice.getAttribute("aria-busy") === "true", "the notice is not busy");
        """,
        sabotage="""$("#notify-result").removeAttribute("aria-busy");""",
    ),
    Check(
        id="busy-notice-source-save",
        fixture="writable",
        path="/settings#sources",
        preload=hold_post("/api/sources"),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => window.__release, "the held save");
        """,
        script=f"""
            const notice = editorAct("save").parentElement.querySelector(".notice");
            expect(visible(notice) && notice.textContent === {json.dumps(PAGE("settings.saving"))},
              `notice: ${{visible(notice) && notice.textContent}}`);
            expect(notice.getAttribute("aria-busy") === "true", "the notice is not busy");
        """,
        sabotage="""
            editorAct("save").parentElement.querySelector(".notice").removeAttribute("aria-busy");
        """,
    ),
    Check(
        id="editor-dims-while-saving",
        fixture="writable",
        path="/settings#sources",
        preload=hold_post("/api/sources"),
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "news");
            editorAct("save").click();
            await waitFor(() => window.__release, "the held save");
        """,
        script="""
            const opacity = getComputedStyle($(".form", editor())).opacity;
            expect(opacity === "0.4", `the locked fields' opacity: ${opacity}`);
        """,
        sabotage="""editor().inert = false;""",
    ),
    Check(
        id="busy-notice-retire",
        fixture="writable",
        path="/settings#sources",
        preload=hold_delete(),
        act=ARM_RETIRE
        + """
            await sleep(200);
            editorAct("retire").click();
            await waitFor(() => window.__release, "the held retire");
        """,
        script=f"""
            const notice = editorAct("retire").parentElement.querySelector(".notice");
            const busy = {json.dumps(PAGE("settings.retiring"))};
            expect(visible(notice) && notice.textContent === busy,
              `notice: ${{visible(notice) && notice.textContent}}`);
            expect(notice.getAttribute("aria-busy") === "true", "the notice is not busy");
        """,
        sabotage="""
            editorAct("retire").parentElement.querySelector(".notice").removeAttribute("aria-busy");
        """,
        receipt=_still_listed("Hacker News"),
    ),
    Check(
        id="model-vote-refusal",
        fixture="writable",
        path="/settings#model",
        act="""
            await settingsLoaded();
            setValue($("#vote-seeds"), "0");
            saveOf("model").click();
            await waitFor(() => settled(noticeOf("model")), "the notice");
        """,
        script="""
            const notice = $("#model-result"), text = notice.textContent;
            expect(visible(notice) && notice.classList.contains("err"), `not an error: ${text}`);
            expect(text === "Votes compared: Input should be greater than or equal to 1",
              `notice: ${text}`);
            expect(navOf("model").classList.contains("dirty"), "Model lost its dirty mark");
            expect(!saveOf("model").disabled, "the Model Save was disabled");
        """,
        sabotage="""$("#model-result").classList.remove("err");""",
        receipt=_calls([]),
    ),
    Check(
        id="model-none-posts",
        fixture="writable",
        path="/settings#model",
        preload=RECORD_POSTS,
        act=f"""
            await settingsLoaded();
            setValue($("#model-input"), "gemini-3.8-flash");
            $('input[name=provider][value="none"]').click();
            ctx.disabled = $("#model-input").disabled;
            saveOf("model").click();
            const checking = {json.dumps(PAGE("settings.checking_provider"))};
            await waitFor(() => settled(noticeOf("model")) && saveOf("model").disabled
              && noticeOf("model").textContent !== checking, "the save");
        """,
        script=f"""
            expect(ctx.disabled, "the model field stayed enabled under None");
            const label = $(".name", choice("none")).textContent;
            expect(label === {json.dumps(PAGE("provider.none"))}, `label: ${{label}}`);
            const text = noticeOf("model").textContent;
            expect(text.startsWith({json.dumps(PAGE("settings.model_hint_none"))}), text);
            // The server stores "" for None whatever it is sent, so read what was sent.
            const sent = window.__sent.filter(([url]) => url.endsWith("/api/settings"));
            expect(same(sent.map(([, body]) => body), [{{provider: "none", model: ""}}]),
              `sent: ${{JSON.stringify(sent)}}`);
        """,
        sabotage_preload=rewrite_post("/api/settings", 'body.model = "gemini-3.8-flash";'),
        receipt=_calls([{"llm_provider.provider": "none", "llm_provider.model": ""}]),
    ),
    Check(
        id="model-none-loaded",
        fixture="writable",
        path="/settings#model",
        setup=lambda fixture: fixture.values.update({"llm_provider.provider": "none"}),
        act="await providersLoaded();",
        script="""
            const checked = $$("input[name=provider]:checked").map((input) => input.value);
            expect(same(checked, ["none"]), `checked: ${checked}`);
            expect($("#model-input").disabled, "the model field is enabled");
        """,
        sabotage="""$("#model-input").disabled = false;""",
    ),
    Check(
        id="model-none-label",
        fixture="writable",
        path="/settings#model",
        act="await providersLoaded();",
        script="""
            const label = $(".label", choice("none")).textContent.trim();
            expect(label === "No key needed", `label: ${label}`);
        """,
        sabotage="""$(".label", choice("none")).textContent = "";""",
    ),
    Check(
        id="model-missing-unchecked",
        fixture="writable",
        path="/settings#model",
        setup=_unset("llm_provider.provider"),
        act="await providersLoaded();",
        script="""
            const checked = $$("input[name=provider]:checked").map((input) => input.value);
            expect(checked.length === 0, `checked: ${checked}`);
            expect(navOf("model").classList.contains("missing"), "Model is not marked");
        """,
        sabotage_preload="""
const realFetch = window.fetch;
window.fetch = async (input, init) => {
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/settings") || (init && init.method)) return res;
  const data = await res.json();
  data.values["llm_provider.provider"] = data.providers[0].name;
  return new Response(JSON.stringify(data), {status: res.status, headers: res.headers});
};
""",
    ),
    Check(
        id="notify-off-arms",
        fixture="writable",
        path="/settings#notifications",
        act="""
            await settingsLoaded();
            ctx.shown = visible($("#notify-off"));
            $("#notify-off").click();
            await sleep(300);
        """,
        script="""
            expect(ctx.shown, "Turn off is hidden while a webhook is stored");
            const button = $("#notify-off");
            expect(button.classList.contains("armed"), "not armed");
            expect(button.textContent === "Confirm turn off", `text: ${button.textContent}`);
        """,
        sabotage_preload="""
document.addEventListener("click", (event) => {
  if (!event.target.closest("#notify-off")) return;
  fetch("/api/settings/notify", {method: "POST",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify({off: true})});
}, true);
""",
        receipt=_calls([]),
    ),
    Check(
        id="notify-off-stores",
        fixture="writable",
        path="/settings#notifications",
        act="""
            await settingsLoaded();
            $("#notify-off").click();
            await sleep(200);
            $("#notify-off").click();
            await waitFor(() => settled($("#notify-result")), "the notice");
        """,
        script="""
            const state = $("#notify-state"), notice = $("#notify-result");
            expect(visible(state) && state.textContent === "Notifications are off.",
              `state: ${visible(state) && state.textContent}`);
            expect(!visible($("#notify-off")), "Turn off is still shown");
            expect($("#discord-webhook").value === "", `field: ${$("#discord-webhook").value}`);
            expect(!notice.classList.contains("err"), `an error: ${notice.textContent}`);
            const wanted = "Turned off.";
            expect(notice.textContent === wanted, `notice: ${notice.textContent}`);
            expect(saveOf("notifications").disabled, "Save is enabled after turning off");
        """,
        sabotage="""$("#notify-state").hidden = true;""",
        receipt=_last_call({"notify.discord_webhook_url": ""}),
    ),
    Check(
        id="notify-off-hidden-when-off",
        fixture="writable",
        path="/settings#notifications",
        setup=lambda fixture: fixture.values.update({"notify.discord_webhook_url": ""}),
        act="await settingsLoaded();",
        script="""
            expect(!visible($("#notify-off")), "Turn off is shown with notifications off");
            const state = $("#notify-state");
            expect(visible(state) && state.textContent === "Notifications are off.",
              `state: ${visible(state) && state.textContent}`);
        """,
        sabotage="""$("#notify-off").hidden = false;""",
    ),
    Check(
        id="readonly-settings",
        fixture="readonly",
        path="/settings#model",
        act="""
            await settingsLoaded();
            ctx.notices = {};
            for (const tab of ["model", "digest", "pipeline", "notifications"]) {
              location.hash = tab;
              await waitFor(() => same(panels(), [tab]), tab);
              const notice = noticeOf(tab);
              ctx.notices[tab] = visible(notice) && notice.classList.contains("err")
                && notice.textContent.includes("nothing can be saved here.");
            }
            setValue($("#style-prompt"), "Shortest");
        """,
        script="""
            const unexplained = Object.keys(ctx.notices).filter((tab) => !ctx.notices[tab]);
            expect(unexplained.length === 0, `no read-only notice: ${unexplained}`);
            const tabs = ["model", "digest", "pipeline", "notifications"];
            const live = tabs.filter((t) => !saveOf(t).disabled);
            expect(live.length === 0, `enabled: ${live}`);
            expect(!$(".settings-nav a.dirty"), "a category is marked unsaved");
        """,
        sabotage="""saveOf("digest").disabled = false;""",
    ),
    Check(
        id="readonly-sources",
        fixture="readonly",
        path="/settings#sources",
        act="""
            await openRow("Hacker News");
            setValue($("#e-tags", editor()), "x");
        """,
        script="""
            const reason = "No writable source table here.";
            expect(!$(".settings-nav a.dirty"), "Sources is marked unsaved");
            expect($("#add-source").disabled, "Add source is enabled");
            const toolbar = $("#sources-notice");
            expect(visible(toolbar) && toolbar.textContent === reason, toolbar.textContent);
            expect(editorAct("save").disabled, "Save source is enabled");
            expect(editorAct("retire").disabled, "Retire is enabled");
            const notice = editorAct("save").parentElement.querySelector(".notice");
            expect(visible(notice) && notice.textContent === reason, notice.textContent);
        """,
        sabotage="""editorAct("retire").disabled = false;""",
    ),
    Check(
        id="fits-400",
        fixture="writable",
        path="/settings",
        width=400,
        act="""
            await settingsLoaded();
            const measure = (where) => {
              const nav = $(".settings-nav"), style = getComputedStyle(nav);
              const problems = [overflow(where)];
              if (style.display !== "flex") problems.push(`${where}: nav is ${style.display}`);
              if (nav.getBoundingClientRect().bottom > visiblePanel().getBoundingClientRect().top)
                problems.push(`${where}: the nav is not above the panel`);
              return problems.filter(Boolean);
            };
            ctx.problems = await eachCategory(measure);
            await openRow("Hacker News");
            ctx.problems.push(...measure("the open editor"));
        """,
        script="""
            const problems = [...ctx.problems, overflow("now")].filter(Boolean);
            expect(problems.length === 0, problems.join("; "));
        """,
        sabotage="""
            const wide = document.createElement("div");
            wide.textContent = "wide";
            wide.className = "probe-wide";
            wide.style.width = "2000px";
            visiblePanel().append(wide);
        """,
    ),
    Check(
        id="fits-1440",
        fixture="writable",
        path="/settings",
        act="""
            await settingsLoaded();
            ctx.problems = await eachCategory(layout1440);
        """,
        script="""
            const problems = [...ctx.problems, ...layout1440("now")];
            expect(problems.length === 0, problems.join("; "));
        """,
        sabotage="""$(".settings-nav").style.display = "none";""",
    ),
    # A state pushed past its `.choices` box, or clipping inside `.table-wrap`, need not
    # widen the document, so the fits checks above cannot see it; these measure the
    # boxes themselves.
    Check(
        id="fits-375-choice-states",
        fixture="writable",
        path="/settings#model",
        width=375,
        act="""
            await providersLoaded();
            await waitFor(() => $$("input[name=embedding-provider]").length, "embedders");
            setValue($("#vote-enabled"), "true");
        """,
        script="""
            const states = $$(".choice > .label");
            expect(states.some((s) => s.textContent === "CLOUDFLARE_EMBEDDING_API_TOKEN missing"),
              "the long state is not in the fixture");
            // `.choices` clips nothing and is a grid item, so a row wider than its column
            // stretches the box and the state stays inside it. The box is therefore held
            // to the tab, whose width the page's column fixes, and the state to both.
            const cut = states.filter((state) => {
              const r = state.getBoundingClientRect();
              const list = state.closest(".choices").getBoundingClientRect();
              const tab = state.closest("form.tab").getBoundingClientRect();
              const left = Math.max(list.left, tab.left), right = Math.min(list.right, tab.right);
              return state.scrollWidth > state.clientWidth
                || r.left < left || r.right > right + 0.5;
            }).map((state) => state.textContent);
            expect(cut.length === 0, `cut off: ${cut.join("; ")}`);
        """,
        sabotage="""
            $$(".choice").forEach((row) => {
              row.style.display = "grid";
              row.style.gridTemplateColumns = "auto 1fr auto";
            });
        """,
    ),
    Check(
        id="fits-375-source-editor",
        fixture="writable",
        path="/settings#sources",
        width=375,
        act="""await openRow("Hacker News");""",
        script="""
            const wrap = $(".table-wrap");
            const outside = (where) => {
              const box = wrap.getBoundingClientRect();
              const right = Math.min(box.right, viewport());
              return $$("input, select, button, summary", editor()).filter(visible)
                .filter((el) => {
                  const r = el.getBoundingClientRect();
                  return r.left < Math.max(box.left, 0) || r.right > right + 0.5;
                })
                .map((el) => `${where}: ${el.id || el.dataset.act || el.dataset.type}`);
            };
            const problems = outside("rows unscrolled");
            wrap.scrollLeft = wrap.scrollWidth;
            await waitFor(() => wrap.scrollLeft > 0, "the rows to scroll");
            problems.push(...outside("rows scrolled to the end"));
            expect(problems.length === 0, problems.join("; "));
        """,
        sabotage="""
            const body = $(".editor-body");
            body.style.position = "static";
            body.style.width = "auto";
        """,
    ),
    Check(
        id="fits-375-tab-hint",
        fixture="writable",
        path="/settings",
        width=375,
        act="await settingsLoaded();",
        script="""
            const nav = $(".settings-nav");
            expect(nav.scrollWidth > nav.clientWidth, "the tab bar does not overflow here");
            // A pseudo-element has no box to read, and the hint takes no taps, so
            // for this measure only both pseudo-elements are made hit-testable: a
            // hit at the bar's right edge then lands on the nav while the hint is there.
            const hittable = document.createElement("style");
            hittable.textContent =
              ".settings-nav::before, .settings-nav::after { pointer-events: auto !important; }";
            document.head.append(hittable);
            try {
              const bar = nav.getBoundingClientRect();
              nav.scrollLeft = 0;
              const edge = document.elementFromPoint(bar.right - 4, bar.top + bar.height / 2);
              expect(edge === nav, `no hint at the start: ${edge?.dataset?.tab}`);
              nav.scrollLeft = nav.scrollWidth;
              await waitFor(() => nav.scrollLeft > 0, "the tab bar to scroll");
              const sources = navOf("sources"), r = sources.getBoundingClientRect();
              const hit = document.elementFromPoint(r.right - 1, r.top + r.height / 2);
              expect(r.right <= bar.right && sources.contains(hit),
                `Sources is covered at the end: ${hit?.className}`);
            } finally {
              hittable.remove();
            }
        """,
        sabotage="""
            const off = document.createElement("style");
            off.textContent = ".settings-nav::before { content: none; }";
            document.head.append(off);
        """,
    ),
    Check(
        id="fits-375-tab-hint-taps-through",
        fixture="writable",
        path="/settings",
        width=375,
        act="await settingsLoaded();",
        script="""
            const nav = $(".settings-nav"), bar = nav.getBoundingClientRect();
            nav.scrollLeft = 0;
            const tab = document.elementFromPoint(bar.right - 4, bar.top + bar.height / 2)
              ?.closest(".settings-nav a");
            expect(tab, "a tap at the bar's edge reaches no tab");
            tab.click();
            await waitFor(() => same(panels(), [tab.dataset.tab]), tab.dataset.tab);
        """,
        sabotage="""
            const eats = document.createElement("style");
            eats.textContent = ".settings-nav::before { pointer-events: auto; }";
            document.head.append(eats);
        """,
    ),
]


def answer_settings(mutation: str) -> str:
    """A preload that rewrites `data`, the page's `GET /api/settings` answer, before use.

    A block, so its `realFetch` does not clash with another preload's.
    """
    return f"""
{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const res = await realFetch(input, init);
  if (!String(input).endsWith("/api/settings") || (init && init.method)) return res;
  const data = await res.json();
  {mutation}
  return new Response(JSON.stringify(data), {{status: res.status, headers: res.headers}});
}};
}}
"""


# Installed before the page loads: a change of the Vote similarity select never
# reaches the page's own listeners, so nothing on the page follows it.
DEAF_VOTE_SELECT = """
addEventListener("change", (e) => {
  if (e.target.id === "vote-enabled") e.stopImmediatePropagation();
}, true);
"""

# Clef waits for vote similarity, whose nearest votes it reads, and for its token
# (ui-language.md §4 field): the option is disabled with a line saying why, and
# follows the page's values. The vote order itself waits for nothing: topic votes
# need no embeddings.
TOKEN = "data.clef_ready = true;"
VOTES_ON = 'data.values["vote_similarity.enabled"] = true;'
CLEF_WAITS_FOR_VOTES = """
const select = $("#preference-source"), line = $("#clef-needs-votes");
expect(!select.disabled, "the whole select is disabled");
expect($('option[value="clef"]', select).disabled, "Clef is not disabled");
expect(visible(line), "no line says Clef waits for vote similarity");
const want = "Clef needs vote similarity on, under Model.";
expect(line.textContent === want, `line: ${line.textContent}`);
"""
CLEF_WAITS = """
const select = $("#preference-source"), line = $("#clef-needs");
expect(!select.disabled, "the whole select is disabled");
expect($('option[value="clef"]', select).disabled, "Clef is not disabled");
expect(!$('option[value="cosine"]', select).disabled, "Your topic votes is disabled");
expect(visible(line), "no line says what Clef waits for");
expect(line.textContent.startsWith("Clef needs a Workers AI token"), `line: ${line.textContent}`);
"""
CHECKS += [
    Check(
        id="digest-order-free-of-vote-similarity",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script="""
            expect($("#vote-enabled").value === "false", "vote similarity is on in the fixture");
            expect(!$("#rank-by-preference").disabled, "the vote order waits for vote similarity");
        """,
        sabotage="""$("#rank-by-preference").disabled = true;""",
    ),
    Check(
        id="digest-clef-waits-for-vote-similarity",
        fixture="writable",
        path="/settings#digest",
        preload=answer_settings(TOKEN),
        act="await settingsLoaded();",
        script=CLEF_WAITS_FOR_VOTES,
        # The stored value says vote similarity is on, so a page that reads it offers Clef.
        sabotage_preload=answer_settings(TOKEN + VOTES_ON),
    ),
    Check(
        id="digest-clef-follows-vote-similarity",
        fixture="writable",
        path="/settings#model",
        preload=answer_settings(TOKEN),
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "true");
            location.hash = "digest";
            await waitFor(() => same(panels(), ["digest"]), "digest");
        """,
        script=f"""
            const clef = $('#preference-source option[value="clef"]');
            expect(!clef.disabled, "Clef stays disabled with vote similarity on");
            expect(!visible($("#clef-needs-votes")), "the line stays with vote similarity on");
            location.hash = "model";
            await waitFor(() => same(panels(), ["model"]), "model");
            setValue($("#vote-enabled"), "false");
            location.hash = "digest";
            await waitFor(() => same(panels(), ["digest"]), "digest");
            {{ {CLEF_WAITS_FOR_VOTES} }}
        """,
        sabotage_preload=answer_settings(TOKEN) + DEAF_VOTE_SELECT,
    ),
    Check(
        id="digest-clef-waits-for-its-token",
        fixture="writable",
        path="/settings#digest",
        preload=answer_settings(VOTES_ON),
        act="await settingsLoaded();",
        script=CLEF_WAITS,
        sabotage_preload=answer_settings(VOTES_ON + TOKEN),
    ),
    Check(
        id="digest-clef-offered-with-its-token",
        fixture="writable",
        path="/settings#digest",
        preload=answer_settings(VOTES_ON + TOKEN),
        act="""
            await settingsLoaded();
            setValue($("#preference-source"), "clef");
        """,
        script="""
            const select = $("#preference-source");
            expect(!$('option[value="clef"]', select).disabled, "Clef is disabled with its token");
            expect(!visible($("#clef-needs")), "the line stays with the token set");
            expect(select.value === "clef", `value: ${select.value}`);
            expect(!saveOf("digest").disabled, "Save is not live after picking Clef");
        """,
        sabotage_preload=answer_settings(VOTES_ON + "data.clef_ready = false;"),
    ),
    # A disabled option leaves the choices, so its reason must be the select's
    # description, read when a screen reader reaches the select.
    Check(
        id="digest-clef-votes-reason-describes-it",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script="""
            const ids = ($("#preference-source").getAttribute("aria-describedby") || "").split(" ");
            expect(ids.includes("clef-needs-votes"), `described by: ${ids}`);
        """,
        sabotage="""$("#preference-source").removeAttribute("aria-describedby");""",
    ),
    Check(
        id="digest-clef-reason-describes-it",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script="""
            const ids = ($("#preference-source").getAttribute("aria-describedby") || "").split(" ");
            expect(ids.includes("clef-needs"), `described by: ${ids}`);
        """,
        sabotage="""$("#preference-source").removeAttribute("aria-describedby");""",
    ),
    Check(
        id="digest-clef-votes-reason-leaves-with-vote-similarity",
        fixture="writable",
        path="/settings#digest",
        preload=answer_settings(VOTES_ON),
        act="await settingsLoaded();",
        script="""
            const ids = ($("#preference-source").getAttribute("aria-describedby") || "").split(" ");
            expect(!ids.includes("clef-needs-votes"), `described by: ${ids}`);
        """,
        sabotage=(
            """$("#preference-source").setAttribute("aria-describedby", "clef-needs-votes");"""
        ),
    ),
]
# A key an edition locks (ADR-0043) is disabled with one line below its help saying why, which is
# its description as a dependency's line is (ui-language.md §4 field), and is never marked
# missing; a tab the edition hides is neither listed nor opened by its hash.
LOCK_MODEL = (
    'data.locked = {"llm_provider.provider": {reason: "operator-set"},'
    ' "llm_provider.model": {reason: "operator-set"}};'
)
LOCK_EMBEDDER = (
    'data.locked = {"vote_similarity.provider": {reason: "operator-set"},'
    ' "vote_similarity.model": {reason: "operator-set"}};'
)
# A block, so its `realFetch` does not clash with the settings answer's.
HOLD_VOTE_SAVE = "{" + hold_post("/api/settings/vote-similarity") + "}"
CHECKING_EMBEDDER = json.dumps(PAGE("settings.checking_embedder"))
LOCKED_MODEL = f"""
const radios = $$("#providers input");
expect(radios.length > 0 && radios.every((radio) => radio.disabled), "a provider can be picked");
const model = $("#model-input");
expect(model.disabled, "the model can be typed");
for (const control of [radios[0], model]) {{
  const line = $("[data-lock]", control.closest(".form > .field"));
  expect(line && visible(line), `no line says why ${{control.id || control.name}} is locked`);
  const want = {json.dumps(PAGE("lock_reason.operator-set"))};
  expect(line.textContent === want, `line: ${{line.textContent}}`);
  const ids = (control.getAttribute("aria-describedby") || "").split(" ");
  expect(ids.includes(line.id), `described by: ${{ids}}`);
}}
"""
CHECKS += [
    Check(
        id="model-locked-with-its-reason",
        fixture="writable",
        path="/settings#model",
        preload=answer_settings(LOCK_MODEL),
        act="await settingsLoaded();",
        script=LOCKED_MODEL,
        # Installed after the preload, so it wraps it and rewrites its answer: the model is no
        # longer locked, as on a page that locks only the first key of a field.
        sabotage_preload=answer_settings('delete data.locked["llm_provider.model"];'),
    ),
    # An embedder the edition locks, provider and model, is its operator's (ADR-0049): turning
    # vote similarity on calls it for no reader, so the page promises no call and its save says
    # Saving, not Checking the embedder.
    Check(
        id="locked-embedder-promises-no-call",
        fixture="writable",
        path="/settings#model",
        preload=answer_settings(LOCK_EMBEDDER),
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "true");
        """,
        script=f"""
            const hint = $("#embedding-model-hint");
            expect(!visible(hint), `the help promises a call: ${{hint.textContent}}`);
            const field = $("#embedding-model-input").closest(".form > .field");
            const line = $("[data-lock]", field);
            const want = {json.dumps(PAGE("lock_reason.operator-set"))};
            expect(line && visible(line) && line.textContent === want,
              `line: ${{line?.textContent}}`);
        """,
        # Installed after the preload, so it rewrites its answer: the model is the reader's again.
        sabotage_preload=answer_settings('delete data.locked["vote_similarity.model"];'),
    ),
    Check(
        id="locked-embedder-save-checks-nothing",
        fixture="writable",
        path="/settings#model",
        preload=answer_settings(LOCK_EMBEDDER) + HOLD_VOTE_SAVE,
        act="""
            await settingsLoaded();
            setValue($("#vote-enabled"), "true");
            saveOf("model").click();
            await waitFor(() => window.__release, "the held save");
        """,
        script=f"""
            const notice = noticeOf("model");
            const want = {json.dumps(PAGE("settings.saving"))};
            expect(visible(notice) && notice.textContent === want,
              `notice: ${{visible(notice) && notice.textContent}}`);
        """,
        sabotage=f"""noticeOf("model").textContent = {CHECKING_EMBEDDER};""",
    ),
    Check(
        id="locked-key-not-marked-missing",
        fixture="writable",
        path="/settings#digest",
        setup=_unset("digest.style_prompt"),
        preload=answer_settings('data.locked = {"digest.style_prompt": {reason: "plan-limit"}};'),
        act="await settingsLoaded();",
        script=f"""
            expect(!visible($("#digest-missing")), "a locked key is marked missing");
            expect(!navOf("digest").classList.contains("missing"), "Digest carries the dot");
            expect($("#style-prompt").disabled, "the style prompt can be typed");
            const line = $('[data-lock="plan-limit"]');
            const want = {json.dumps(PAGE("lock_reason.plan-limit"))};
            expect(line && line.textContent === want, `line: ${{line?.textContent}}`);
            expect(saveOf("digest").disabled, "Save would send a locked key as shown");
        """,
        # The unset key arrives unlocked, so the page marks it missing, as if it ignored `locked`.
        sabotage_preload=answer_settings("data.locked = {};"),
    ),
]
# The hours are two selects of whole hours, and an edition's limits reach the page from
# `GET /api/settings`: an hour past `digest_times_max` is disabled with the plan-limit line and
# never sent, and the article cap's input takes the edition's most.
ONE_HOUR_PLAN = answer_settings(
    "data.limits = {...data.limits, digest_times_min: 1, digest_times_max: 1};"
    ' data.values["general.digest_schedule"] = ["08:00"];'
)
# A tenant allowed two hours, holding one or both: the second may be no digest at all.
TWO_HOUR_PLAN = answer_settings("data.limits = {...data.limits, digest_times_min: 1};")
TWO_HOUR_PLAN_HOLDING_ONE = answer_settings(
    "data.limits = {...data.limits, digest_times_min: 1};"
    ' data.values["general.digest_schedule"] = ["08:00"];'
)
NO_SECOND_DIGEST = json.dumps(PAGE("settings_option.schedule_none"))
# Each schedule the page posts, recorded and answered as a server allowing it answers.
RECORD_HOURS = (
    "{"
    + answer_post(
        "/api/settings/schedule",
        """(window.__hours = JSON.parse(init.body).times, Promise.resolve(new Response(
          JSON.stringify({ok: true, times: window.__hours, note: "Effective next tick."}),
          {headers: {"Content-Type": "application/json"}})))""",
    )
    + "}"
)


def refused_403(path: str, body: str) -> str:
    """A preload under which the page's POST to `path` is answered 403 with `body`, a JS object.

    A block, so its `realFetch` does not clash with another preload's, such as a sabotage's.
    """
    answer = answer_post(
        path,
        f"Promise.resolve(new Response(JSON.stringify({body}), "
        '{status: 403, headers: {"Content-Type": "application/json"}}))',
    )
    return "{" + answer + "}"


# The hosted Worker's refusal of a write from no page of its own, which TriageServer marks too.
CROSS_ORIGIN_403 = (
    f"{{ok: false, error: {json.dumps(PAGE('hosted_settings.refused_cross_origin'))},"
    ' reason: "cross_origin"}'
)
# Any other refusal a server words itself, such as TriageServer's of a foreign Host.
SERVER_403 = '{ok: false, error: "cyris-probe: refused by this server"}'
CHECKS += [
    Check(
        id="hours-are-whole-hour-selects",
        fixture="writable",
        path="/settings#digest",
        act="await settingsLoaded();",
        script="""
            const hours = Array.from({length: 24}, (_, hour) => String(hour));
            for (const id of ["morning", "evening"]) {
              const select = $(`#${id}`);
              expect(select.tagName === "SELECT", `${id} is a ${select.tagName}`);
              const offered = [...select.options].map((option) => option.value);
              expect(same(offered, hours), `${id} offers ${offered}`);
            }
            expect($("#morning").value === "8" && $("#evening").value === "20",
              `shown: ${$("#morning").value}, ${$("#evening").value}`);
        """,
        sabotage="""
            const input = Object.assign(document.createElement("input"),
              {id: "evening", type: "number", className: "input narrow", value: "20"});
            $("#evening").replaceWith(input);
        """,
    ),
    Check(
        id="second-hour-locked-by-plan",
        fixture="writable",
        path="/settings#digest",
        preload=ONE_HOUR_PLAN + RECORD_HOURS,
        act="""
            await settingsLoaded();
            setValue($("#morning"), "9");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the save");
        """,
        script=f"""
            const evening = $("#evening");
            expect(evening.disabled, "the second hour can be chosen");
            expect(!$("#morning").disabled, "the first hour is disabled");
            const line = $('[data-lock="plan-limit"]', evening.closest(".field"));
            const want = {json.dumps(PAGE("lock_reason.plan-limit"))};
            expect(line && visible(line) && line.textContent === want,
              `line: ${{line?.textContent}}`);
            const ids = (evening.getAttribute("aria-describedby") || "").split(" ");
            expect(ids.includes(line.id), `described by: ${{ids}}`);
            expect(same(window.__hours || [], ["09:00"]), `sent: ${{window.__hours}}`);
            const notice = noticeOf("digest").textContent;
            expect(notice.startsWith({hour_saved("09:00")}), `notice: ${{notice}}`);
        """,
        # Installed after the preload, so it rewrites its answer: the plan holds two hours.
        sabotage_preload=answer_settings("data.limits = {...data.limits, digest_times_max: 2};"),
    ),
    Check(
        id="second-hour-left-as-no-second-digest",
        fixture="writable",
        path="/settings#digest",
        preload=TWO_HOUR_PLAN_HOLDING_ONE + RECORD_HOURS,
        act="""
            await settingsLoaded();
            setValue($("#morning"), "9");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the save");
        """,
        script=f"""
            const evening = $("#evening");
            const shown = evening.selectedOptions[0]?.textContent;
            expect(!evening.disabled, "the second hour cannot be chosen");
            expect(evening.value === "" && shown === {NO_SECOND_DIGEST},
              `evening shows ${{shown}}`);
            expect(!visible($("#hours-error")), $("#hours-error").textContent);
            expect(same(window.__hours || [], ["09:00"]), `sent: ${{window.__hours}}`);
        """,
        # Installed after the preload, so it rewrites its answer: the schedule needs two hours.
        sabotage_preload=answer_settings("data.limits = {...data.limits, digest_times_min: 2};"),
    ),
    Check(
        id="second-hour-dropped-to-no-second-digest",
        fixture="writable",
        path="/settings#digest",
        preload=TWO_HOUR_PLAN + RECORD_HOURS,
        act=f"""
            await settingsLoaded();
            const none = [...$("#evening").options]
              .find((option) => option.textContent === {NO_SECOND_DIGEST});
            setValue($("#evening"), none ? none.value : "absent");
            saveOf("digest").click();
            await waitFor(() => settled(noticeOf("digest")), "the save");
        """,
        script=f"""
            expect(same(window.__hours || [], ["08:00"]), `sent: ${{window.__hours}}`);
            const notice = noticeOf("digest").textContent;
            expect(notice.startsWith({hour_saved("08:00")}), `notice: ${{notice}}`);
        """,
        sabotage_preload=answer_settings("data.limits = {...data.limits, digest_times_min: 2};"),
    ),
    Check(
        id="article-cap-takes-the-editions-most",
        fixture="writable",
        path="/settings#pipeline",
        preload=answer_settings(
            "data.limits = {...data.limits, max_articles_per_digest_max: 400};"
        ),
        act="await settingsLoaded();",
        script="""
            const cap = $("#max-articles");
            expect(cap.max === "400", `max: ${cap.max}`);
        """,
        sabotage_preload=answer_settings(
            "data.limits = {...data.limits, max_articles_per_digest_max: null};"
        ),
    ),
    Check(
        id="article-cap-unbounded-self-hosted",
        fixture="writable",
        path="/settings#pipeline",
        act="await settingsLoaded();",
        script="""
            const cap = $("#max-articles");
            expect(!cap.hasAttribute("max"), `max: ${cap.max}`);
        """,
        sabotage="""$("#max-articles").max = "400";""",
    ),
    Check(
        id="capped-fields-say-their-most-in-words",
        fixture="writable",
        path="/settings#pipeline",
        preload=answer_settings(
            "data.limits = {...data.limits, max_articles_per_digest_max: 400, "
            'max_values: {"vote_similarity.max_seeds": 1000, '
            '"digest.scoring_snippet_length": 4000, '
            '"digest.summarize_snippet_length": 4000, '
            '"digest.filter_snippet_length": 2000}};'
        ),
        act="await settingsLoaded();",
        script=f"""
            const most = {{"max-articles": 400, "vote-seeds": 1000, "scoring-snippet": 4000,
              "summarize-snippet": 4000, "filter-snippet": 2000}};
            const words = {json.dumps(MAXIMA_WORDS)};
            for (const [id, cap] of Object.entries(most)) {{
              const line = $(`#${{id}}-max`);
              expect(line && line.textContent === words[cap], `${{id}}: ${{line?.textContent}}`);
              expect($(`#${{id}}`).getAttribute("aria-describedby").split(" ").includes(line.id),
                `${{id}} is not described by its maximum`);
            }}
        """,
        sabotage_preload=answer_settings(
            "data.limits = {...data.limits, max_articles_per_digest_max: 400, max_values: null};"
        ),
    ),
    Check(
        id="uncapped-fields-show-no-maximum",
        fixture="writable",
        path="/settings#pipeline",
        act="await settingsLoaded();",
        script="""
            const lines = [...document.querySelectorAll('[id$="-max"]')].map((el) => el.id);
            expect(lines.length === 0, `maxima shown: ${lines}`);
        """,
        sabotage_preload=answer_settings(
            'data.limits = {...data.limits, max_values: {"digest.scoring_snippet_length": 4000}};'
        ),
    ),
    Check(
        id="locked-model-promises-no-call",
        fixture="writable",
        path="/settings#model",
        preload=answer_settings(LOCK_MODEL),
        act="await settingsLoaded();",
        script=f"""
            const call = {json.dumps(PAGE("settings.model_hint_call"))};
            const hint = $("#model-hint");
            expect(!visible(hint) || hint.textContent === "", `hint: ${{hint.textContent}}`);
            const tab = $('form.tab[data-tab="model"]');
            expect(!tab.textContent.includes(call), "a locked model promises a call");
        """,
        # Installed after the preload, so it rewrites its answer: the model is not locked.
        sabotage_preload=answer_settings("data.locked = {};"),
    ),
    Check(
        id="cross-origin-refusal-in-the-pages-words",
        fixture="writable",
        path="/settings#digest",
        preload=refused_403("/api/settings/values", CROSS_ORIGIN_403),
        act=SAVE_STYLE.replace(' && saveOf("digest").disabled', ""),
        script=f"""
            const notice = noticeOf("digest").textContent;
            const want = {json.dumps(PAGE("settings.cross_origin"))};
            expect(notice.includes(want), `notice: ${{notice}}`);
            expect(!notice.includes({json.dumps(ACCESS_NOT_SET_UP)}), `notice: ${{notice}}`);
        """,
        # The refusal arrives without its reason, so only the server's own words can be shown.
        sabotage_preload=refused_403(
            "/api/settings/values", '{ok: false, error: "Settings are saved elsewhere."}'
        ),
        receipt=_calls([]),
    ),
    Check(
        id="server-403-shows-its-reason",
        fixture="writable",
        path="/settings#digest",
        preload=refused_403("/api/settings/values", SERVER_403),
        act=SAVE_STYLE.replace(' && saveOf("digest").disabled', ""),
        script=f"""
            const notice = noticeOf("digest").textContent;
            expect(notice.includes("cyris-probe: refused by this server"), `notice: ${{notice}}`);
            expect(!notice.includes({json.dumps(ACCESS_NOT_SET_UP)}), `notice: ${{notice}}`);
        """,
        # Access's own 403 names no reason, which the page words as Access not set up.
        sabotage_preload=refused_403("/api/settings/values", '{error: "forbidden"}'),
        receipt=_calls([]),
    ),
]
# Every tap target takes taps over 44 x 44 on a phone, and none covers another.
CONTROLS = ".input, .select"
CHECKS += [
    Check(
        id="tap-tabs-375",
        fixture="writable",
        path="/settings",
        width=375,
        act="await settingsLoaded();",
        script="""expectTapTargets(".settings-nav a");""",
        sabotage=restyle(".settings-nav a { min-height: 0 !important; }"),
    ),
    Check(
        id="tap-controls-375",
        fixture="writable",
        path="/settings",
        width=375,
        act="await settingsLoaded();",
        script=f"""
            const problems = await eachCategory(() =>
              $$({json.dumps(CONTROLS)}).filter(visible).map(tapProblem).filter(Boolean));
            expect(!problems.length, problems.join("; "));
        """,
        sabotage=restyle(".input, .select { min-height: 0 !important; height: 24px !important; }"),
    ),
]
# Tracked topics: the Sources table and editor again, where no topic is a valid answer.
CHECKS += [
    Check(
        id="tracking-rows",
        fixture="writable-topics",
        path="/settings#tracking",
        act="await topicsListed();",
        script="""
            expect(same(topicNames(), ["Anthropic", "Chips"]), `rows: ${topicNames()}`);
            const line = $(".feed-problem", topicRowOf("Chips"));
            const text = line && line.textContent;
            const want = "Set for gemini-embedding-001; runs embed with @cf/baai/bge-m3, "
              + "so it is skipped";
            expect(text === want, `line: ${text}`);
            expect(!$(".feed-problem", topicRowOf("Anthropic")), "a matching topic shows a line");
        """,
        sabotage="""$(".feed-problem", topicRowOf("Chips")).remove();""",
    ),
    Check(
        id="tracking-empty-is-no-missing-mark",
        fixture="writable",
        path="/settings#tracking",
        act="await topicsListed();",
        script="""
            const rows = $$("#topic-body tr").map((row) => row.textContent.trim());
            expect(same(rows, ["No topics yet."]), `rows: ${rows}`);
            expect(!navOf("tracking").classList.contains("missing"), "Tracking is marked missing");
            expect(!$("#add-topic").disabled, "Add topic is disabled");
        """,
        sabotage="""navOf("tracking").classList.add("missing");""",
    ),
    Check(
        id="tracking-add",
        fixture="writable",
        path="/settings#tracking",
        act="""
            await topicsListed();
            $("#add-topic").click();
            await waitFor(editor, "the editor");
            ctx.model = $("#t-model", editor()).value;
            setValue($("#t-name", editor()), "Lotteries");
            setValue($("#t-description", editor()), "Lottery draws and jackpots");
            setValue($("#t-threshold", editor()), "0.6");
            editorAct("save").click();
            await waitFor(() => topicRowOf("Lotteries"), "the saved row");
        """,
        script="""
            expect(ctx.model === "@cf/baai/bge-m3", `the model started as ${ctx.model}`);
            expect(same(topicNames(), ["Lotteries"]), `rows: ${topicNames()}`);
        """,
        sabotage="""topicRowOf("Lotteries").remove();""",
        receipt=_topic_stored(
            "Lotteries",
            description="Lottery draws and jackpots",
            threshold=0.6,
            model=PROBE_EMBEDDING_MODEL,
        ),
    ),
    Check(
        id="tracking-no-threshold-refused",
        fixture="writable",
        path="/settings#tracking",
        act="""
            await topicsListed();
            $("#add-topic").click();
            await waitFor(editor, "the editor");
            setValue($("#t-name", editor()), "Lotteries");
            setValue($("#t-description", editor()), "Lottery draws and jackpots");
            editorAct("save").click();
            await waitFor(() => $("#t-threshold", editor()).classList.contains("invalid"),
                          "the refusal");
        """,
        script="""
            const field = $("#t-threshold", editor());
            expect(field.getAttribute("aria-invalid") === "true", "the threshold is not marked");
            expect(!topicRowOf("Lotteries"), "a topic with no threshold was listed");
        """,
        sabotage="""$("#t-threshold", editor()).removeAttribute("aria-invalid");""",
        receipt=_topic_gone("Lotteries"),
    ),
    Check(
        id="tracking-remove",
        fixture="writable-topics",
        path="/settings#tracking",
        act="""
            await topicsListed();
            topicRowOf("Chips").click();
            await waitFor(editor, "the editor");
            editorAct("remove").click();
            ctx.armed = editorAct("remove").textContent;
            editorAct("remove").click();
            await waitFor(() => !topicRowOf("Chips"), "the row to go");
        """,
        script="""
            expect(ctx.armed === "Confirm remove", `the first press read ${ctx.armed}`);
            expect(same(topicNames(), ["Anthropic"]), `rows: ${topicNames()}`);
        """,
        sabotage="""
            const row = $("#topic-body").insertRow();
            row.className = "src-row";
            row.insertCell().textContent = "Chips";
        """,
        receipt=_topic_gone("Chips"),
    ),
]


SETUP_MESSAGE = PAGE("mcp_token.setup_message", endpoint=MCP_ENDPOINT, token=MCP_TOKEN)
# The tools the wizard's import dialog offers, in its order (TOOLS in static/agent_tools.js), by
# the key of each button's label and of the name the other lines call it by.
TOOL_KEYS = [
    ("claude_web", "claude"),
    ("claude_code", "claude_code"),
    ("chatgpt", "chatgpt"),
    ("codex", "codex"),
    ("gemini_web", "gemini"),
    ("gemini_cli", "gemini_cli"),
    ("antigravity", "antigravity"),
    ("grok_web", "grok"),
    ("grok_bot", "grok_bot"),
    ("grok_build", "grok_build"),
    ("other", "other_name"),
]
TOOL_NAMES = [PAGE(f"onboarding.agent_tool_{name}") for _, name in TOOL_KEYS]
CLAUDE_WEB, CLAUDE_CODE, GEMINI_CLI, ANOTHER = 0, 1, 5, 10
# The tools that sign in by OAuth: each one's index and the site its link opens.
SIGN_IN_TOOLS = [
    (2, "chatgpt", "https://chatgpt.com/"),
    (4, "gemini_web", "https://gemini.google.com/"),
    (7, "grok_web", "https://grok.com/connectors"),
    (8, "grok_bot", None),
]
# The tools that sign in by OAuth after one line in a terminal: each one's index, the words of
# its steps, and its line, around the MCP URL the page is on.
LINE_TOOLS = [
    (3, "codex", ("run", "allow"), ("codex mcp add cyris --url ", "")),
    (6, "antigravity", ("run", "open", "allow"), ("agy mcp add cyris ", "")),
    (9, "grok_build", ("run", "allow"), ("grok mcp add cyris ", " && grok mcp login cyris")),
]
AI_WORDS = {
    "labels": [PAGE(f"onboarding.agent_tool_{label}") for label, _ in TOOL_KEYS],
    "titles": [PAGE("onboarding.agent_connect", tool=name) for name in TOOL_NAMES],
    "sites": {str(i): site for i, _, site in SIGN_IN_TOOLS},
    "lines": {
        str(i): {
            "steps": [PAGE(f"onboarding.agent_tool_{key}_{step}") for step in steps],
            "around": around,
            "intro": PAGE("onboarding.agent_oauth_intro", tool=TOOL_NAMES[i]),
        }
        for i, key, steps, around in LINE_TOOLS
    },
    "tab": PAGE("settings.tab_ai_tools"),
    "advanced": PAGE("settings.ai_tools_advanced"),
    "caution": PAGE("mcp_token.help_caution"),
    "stops": PAGE("settings.ai_tools_stops_others"),
    "loading": PAGE("onboarding.agent_key_loading"),
    "none": PAGE("mcp_token.none"),
    "heldState": PAGE("mcp_token.held", date=MCP_MADE_SHOWN),
    "readOnlyState": PAGE("mcp_token.held_read_only", date=MCP_MADE_SHOWN),
    "heldLine": PAGE("settings.ai_tools_held", tool=TOOL_NAMES[CLAUDE_CODE]),
    "readOnlyLine": PAGE("onboarding.agent_read_only"),
    "goOn": PAGE("onboarding.agent_go_on"),
    "goOnLine": PAGE("onboarding.agent_held", tool=TOOL_NAMES[CLAUDE_CODE]),
    "reconnectArmed": PAGE("onboarding.agent_reconnect_confirm"),
    "reconnectWarning": PAGE("onboarding.agent_reconnect_warning"),
    "replaceArmed": PAGE("mcp_token.confirm_replace"),
    "replaceWarning": PAGE("mcp_token.replace_warning"),
    "revokeArmed": PAGE("mcp_token.confirm_revoke"),
    "revokeWarning": PAGE("mcp_token.revoke_warning"),
    "disconnectArmed": PAGE("settings.ai_tools_disconnect_confirm"),
    "disconnectWarning": PAGE("settings.ai_tools_disconnect_warning"),
    "disconnected": PAGE("settings.ai_tools_disconnected"),
    "openClaude": PAGE("onboarding.agent_open_prefilled", tool=TOOL_NAMES[CLAUDE_WEB]),
    "claudeSteps": [
        PAGE(f"onboarding.agent_tool_claude_{step}") for step in ("continue", "connect", "allow")
    ],
    "copyUrl": PAGE("onboarding.agent_copy_url"),
    "run": PAGE("onboarding.agent_run", tool=TOOL_NAMES[GEMINI_CLI]),
    "otherIntro": PAGE("onboarding.agent_other_intro"),
    "setup": SETUP_MESSAGE,
    "claudeCommand": mcp_command(MCP_TOKEN),
    "secondCommand": mcp_command(MCP_TOKEN_SECOND),
    "geminiCommand": (
        "gemini mcp add --transport http --scope user"
        f' --header "Authorization: Bearer {MCP_TOKEN}" cyris {MCP_ENDPOINT}'
    ),
    "created": PAGE("mcp_token.created"),
    "copied": PAGE("mcp_token.copied"),
    "or": PAGE("settings.ai_tools_or"),
    "urlCopiedStep": PAGE("onboarding.agent_tool_chatgpt_url"),
    "revoked": PAGE("mcp_token.revoked"),
    "lostLine": PAGE("onboarding.agent_key_lost"),
    "reconnect": PAGE("onboarding.agent_reconnect"),
    "openChatgpt": PAGE("onboarding.agent_oauth_open", tool=TOOL_NAMES[2]),
    "token": MCP_TOKEN,
    "second": MCP_TOKEN_SECOND,
    "endpoint": MCP_ENDPOINT,
}
# Installed before the page loads: every copy is recorded, in order.
CLIPBOARD = """
window.__copied = [];
Object.defineProperty(navigator, "clipboard", {value: {writeText: async (text) => {
  window.__copied.push(text);
}}});
"""


def lose_answer(method: str) -> str:
    """A preload: the page's `method` of `/api/account/mcp` reaches the server, which acts on it,
    and its answer is lost on the way back. A POST only when it replaces."""
    return f"""
{{
const realFetch = window.fetch;
window.fetch = async (input, init) => {{
  const res = await realFetch(input, init);
  const method = init && init.method;
  if (String(input).endsWith("/api/account/mcp") && method === {json.dumps(method)}
      && (method !== "POST" || JSON.parse(init.body).replace === true)) {{
    throw new TypeError("the answer was lost");
  }}
  return res;
}};
}}
"""


def _holding_key(manages_sources: bool) -> Callable[[Fixture], None]:
    """A check's setup: the digest holds a token made before the page loads."""

    def setup(fixture: Fixture) -> None:
        fixture.mcp["token"] = {"created_at": MCP_MADE_AT, "manages_sources": manages_sources}

    return setup


def _mcp_calls(wanted: list) -> Callable[[Fixture], str | None]:
    """A receipt: the token routes took exactly `wanted`, each `(method, replace)`, in order."""

    def receipt(fixture: Fixture) -> str | None:
        calls = fixture.mcp["calls"]
        return None if calls == wanted else f"token calls {calls}, wanted {wanted}"

    return receipt


# Waits for the guide of the tool at `i` and, for a tool that takes the key, for its answer.
KEY_SETTLED = """await waitFor(() => $("#agent-result").getAttribute("aria-busy") !== "true"
  && (visible($("#agent-issued")) || visible($("#agent-held")) || visible($("#agent-create"))),
    "the key");"""
CHECKS += [
    Check(
        id="ai-tools-tab-is-the-hosted-pages-own",
        fixture="writable-account",
        path="/settings#ai-tools",
        act="""await waitFor(() => same(panels(), ["ai-tools"]), "the AI tools tab");""",
        script="""
            const links = $$(".settings-nav a").map((link) => link.dataset.tab);
            expect(same(links.slice(-3), ["tracking", "ai-tools", "account"]), `nav: ${links}`);
            const link = navOf("ai-tools");
            expect(link.getAttribute("href") === "#ai-tools", `href: ${link.getAttribute("href")}`);
            expect(link.textContent.trim() === AI.tab, `named ${link.textContent.trim()}`);
            expect(same(currentTabs(), ["#ai-tools"]), `current: ${currentTabs()}`);
            expect(aiTab().contains($("#mcp-field")), "the key's field is not in the tab");
            expect(!$('.tab[data-tab="account"] #mcp-field'),
              "Account still holds the key's field");
        """,
        sabotage="""$('.tab[data-tab="account"] .form').append($("#mcp-field"));""",
    ),
    Check(
        id="ai-tools-tab-is-not-on-the-local-page",
        fixture="writable",
        path="/settings#ai-tools",
        act="await settingsLoaded();",
        script="""
            expect(!navOf("ai-tools"), "the local page links AI tools");
            expect(!aiTab() && !$("#mcp-field") && !$("#agent-tools"),
              "the local page has the tab");
            expect(same(panels(), ["model"]), `shown: ${panels()}`);
        """,
        sabotage="""
            const link = document.createElement("a");
            link.dataset.tab = "ai-tools";
            $(".settings-nav").append(link);
        """,
    ),
    Check(
        id="ai-tools-offers-the-dialogs-tools-in-its-order",
        fixture="writable-account",
        path="/settings#ai-tools",
        act="""await waitFor(() => $$("#agent-tools .btn").length, "the tools");""",
        script="""
            const buttons = $$("#agent-tools .btn"), labels = buttons.map((b) => b.textContent);
            expect(same(labels, AI.labels), `tools: ${labels}`);
            const {TOOLS} = await import("/static/agent_tools.js");
            expect(same(labels, TOOLS.map((tool) => tool.label)), "not the dialog's own list");
            expect(buttons.every((b) => b.getAttribute("aria-pressed") === "false"),
              "one is pressed");
        """,
        sabotage="""$("#agent-tools").append($("#agent-tools .btn"));""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-claude-on-the-web-signs-in-by-its-prefilled-link",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD
        + """addEventListener("click", (event) => {
  if (event.target.id === "agent-site") event.preventDefault();
}, true);""",
        act=f"""
            await keyRead();
            await pick({CLAUDE_WEB});
            await waitFor(() => visible($("#agent-site")), "the link");
            $("#agent-site").click();
            await sleep(100);
        """,
        script=f"""
            const site = $("#agent-site"), url = location.origin + "/mcp";
            const want = "https://claude.ai/customize/connectors?" + new URLSearchParams(
              {{modal: "add-custom-connector", connectorName: "Cyris", connectorUrl: url}});
            expect(site.href === want, `href: ${{site.href}}`);
            expect(site.target === "_blank" && site.classList.contains("primary"),
              "not a primary new tab");
            expect(site.textContent === AI.openClaude, `words: ${{site.textContent}}`);
            expect(!window.__copied.length, `the link copied: ${{window.__copied}}`);
            const steps = $$("#agent-oauth-steps > li").map((li) => li.textContent);
            expect(same(steps, AI.claudeSteps), `steps: ${{steps}}`);
            const box = $("#agent-url-box");
            expect($("#agent-oauth-steps").nextElementSibling === box
              && $("#agent-url").textContent === url,
              "no URL to copy under the steps");
            const copy = $("#agent-url-copy");
            const small = copy.classList.contains("sm");
            expect(visible(copy) && copy.textContent === AI.copyUrl && small,
              `the URL's Copy: ${{copy.textContent}}`);
            expect(!aiTab().textContent.includes("cyris_mcp_"), "a key is in the tab");
            const extra = ["agent-ask"].filter((id) => visible($(`#${{id}}`)));
            expect(!extra.length, `a key shows: ${{extra}}`);
            const pressed = $$("#agent-tools .btn").map((b) => b.getAttribute("aria-pressed"));
            expect(pressed.indexOf("true") === {CLAUDE_WEB}
              && pressed.lastIndexOf("true") === {CLAUDE_WEB},
              `pressed: ${{pressed}}`);
        """,
        sabotage="""$("#agent-site").href = "https://claude.ai/";""",
        receipt=_mcp_calls([]),
    ),
    *(
        Check(
            id=f"ai-tools-claude-on-the-web-is-the-same-with-a-{kind}-key-held",
            fixture="writable-account",
            path="/settings#ai-tools",
            setup=_holding_key(manages_sources),
            act=f"""
                await keyRead();
                await pick({CLAUDE_WEB});
                await waitFor(() => visible($("#agent-site")), "the link");
            """,
            script="""
                const offered = ["agent-held", "agent-replace", "agent-create", "agent-retry"]
                  .filter((id) => visible($(`#${id}`)));
                expect(!offered.length, `the key's state shows: ${offered}`);
                const url = encodeURIComponent(location.origin + "/mcp");
                expect($("#agent-site").href.endsWith(`connectorUrl=${url}`),
                  `href: ${$("#agent-site").href}`);
                expect(!aiTab().textContent.includes("cyris_mcp_"), "a key is in the tab");
            """,
            sabotage="""$("#agent-ask").hidden = false;""",
            receipt=_mcp_calls([]),
        )
        for kind, manages_sources in (("full", True), ("read-only", False))
    ),
    Check(
        id="ai-tools-a-tool-that-signs-in-gets-no-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            ctx.seen = [];
            for (const i of {json.dumps([i for i, _, _ in SIGN_IN_TOOLS])}) {{
              await pick(i);
              await waitFor(() => $("#agent-title").textContent === AI.titles[i], AI.labels[i]);
              const site = $("#agent-site");
              ctx.seen.push({{
                i, url: $("#agent-url").textContent,
                urlStep: $("#agent-oauth-steps > li:nth-child(2)").contains($("#agent-url")),
                site: visible(site) ? site.href : null, primary: site.classList.contains("primary"),
                key: $$("#agent-command, #agent-setup")
                  .map((el) => el.textContent).join(""),
                ask: visible($("#agent-ask")), copy: visible($('[data-copy="agent-url"]')),
                copyPrimary: $("#agent-url-copy").classList.contains("primary"),
              }});
            }}
        """,
        script="""
            for (const seen of ctx.seen) {
              const want = {i: seen.i, url: location.origin + "/mcp", urlStep: true,
                site: AI.sites[seen.i], primary: true, key: "", ask: false, copy: true,
                copyPrimary: false};
              expect(same(seen, want), `${AI.labels[seen.i]}: ${JSON.stringify(seen)}`);
            }
            expect(!aiTab().textContent.includes("cyris_mcp_"), "a key is in the tab");
            expect(!visible($("#agent-ask")) && !visible($("#agent-create")), "a key is offered");
        """,
        sabotage="""$("#agent-ask").hidden = false; $("#agent-create").hidden = false;""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-a-tool-that-signs-in-by-a-line-copies-the-line-and-gets-no-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD,
        act=f"""
            await keyRead();
            ctx.seen = [];
            for (const i of {json.dumps([i for i, *_ in LINE_TOOLS])}) {{
              await pick(i);
              await waitFor(() => $("#agent-title").textContent === AI.titles[i], AI.labels[i]);
              const copy = $("#agent-url-copy");
              copy.click();
              await waitFor(() => window.__copied.length === ctx.seen.length + 1, "the copy");
              ctx.seen.push({{
                i, line: $("#agent-url").textContent, copied: window.__copied.at(-1),
                steps: $$("#agent-oauth-steps > li").map((li) => li.firstChild.textContent),
                inFirstStep: $("#agent-oauth-steps > li:first-child").contains($("#agent-url")),
                copyPrimary: visible(copy) && copy.classList.contains("primary")
                  && !copy.classList.contains("sm"),
                site: visible($("#agent-site")), intro: $("#agent-intro").textContent,
                key: $$("#agent-command, #agent-setup").map((el) => el.textContent).join(""),
                offered: ["agent-ask", "agent-create", "agent-replace", "agent-held"]
                  .filter((id) => visible($(`#${{id}}`))),
              }});
            }}
        """,
        script="""
            for (const seen of ctx.seen) {
              const {steps, around: [before, after], intro} = AI.lines[seen.i];
              const line = before + location.origin + "/mcp" + after;
              const want = {i: seen.i, line, copied: line, steps, inFirstStep: true,
                copyPrimary: true, site: false, intro, key: "", offered: []};
              expect(same(seen, want), `${AI.labels[seen.i]}: ${JSON.stringify(seen)}`);
            }
            expect(!aiTab().textContent.includes("cyris_mcp_"), "a key is in the tab");
        """,
        sabotage="""ctx.seen.forEach((seen) => { seen.line = location.origin + "/mcp"; });""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-a-command-tool-gets-its-line-with-the-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD,
        act=f"""
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            $('[data-copy="agent-command"]').click();
            await waitFor(() => window.__copied.length, "the copy");
            ctx.claude = $("#agent-command").textContent;
            await pick({GEMINI_CLI});
            await waitFor(() => $("#agent-command").textContent.startsWith("gemini"),
              "Gemini's line");
        """,
        script="""
            expect(ctx.claude === AI.claudeCommand, `Claude Code: ${ctx.claude}`);
            expect(same(window.__copied, [AI.claudeCommand]), `copied: ${window.__copied}`);
            const line = $("#agent-command");
            expect(visible(line) && line.textContent === AI.geminiCommand,
              `Gemini CLI: ${line.textContent}`);
            expect($('[data-copy="agent-command"]').classList.contains("primary"),
              "its Copy is not primary");
            expect($("#agent-run").textContent === AI.run, `run: ${$("#agent-run").textContent}`);
        """,
        sabotage="""
            $("#agent-command").textContent = $("#agent-command").textContent.replace(AI.token, "");
        """,
        receipt=_mcp_calls([("POST", False)]),
    ),
    Check(
        id="ai-tools-another-tool-gets-the-url-then-the-message",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD,
        act=f"""
            await pick({ANOTHER});
            await waitFor(() => $("#agent-setup").textContent, "the message");
            $('[data-copy="agent-setup"]').click();
            await waitFor(() => window.__copied.length, "the copy");
        """,
        script="""
            const url = $("#agent-connector-url"), setup = $("#agent-setup");
            expect(visible(url) && url.textContent === location.origin + "/mcp",
              `url: ${url.textContent}`);
            expect(url.compareDocumentPosition(setup) & Node.DOCUMENT_POSITION_FOLLOWING,
              "the message comes first");
            expect(visible(setup) && setup.textContent === AI.setup,
              `message: ${setup.textContent}`);
            expect(same(window.__copied, [AI.setup]), `copied: ${window.__copied}`);
            expect($("#agent-intro").textContent === AI.otherIntro,
              `intro: ${$("#agent-intro").textContent}`);
            // Two alternatives, not steps: no numbers, an "or" between, the primary on signing in.
            const or = $$('p[data-connects="message"]').find((line) => line.textContent === AI.or);
            expect(visible(or) && !url.closest("ol") && !setup.closest("ol"), "numbered, or no or");
            expect((url.compareDocumentPosition(or) & Node.DOCUMENT_POSITION_FOLLOWING)
              && (or.compareDocumentPosition(setup) & Node.DOCUMENT_POSITION_FOLLOWING),
              "the or is not between the two ways");
            const primary = (id) => $(`[data-copy="${id}"]`).classList.contains("primary");
            expect(primary("agent-connector-url") && !primary("agent-setup"),
              "the primary is not on signing in");
        """,
        sabotage="""$("#agent-guide").prepend($("#agent-issued"));""",
        receipt=_mcp_calls([("POST", False)]),
    ),
    Check(
        id="ai-tools-a-held-key-says-so-and-offers-connect-again",
        fixture="writable-account",
        path="/settings#ai-tools",
        setup=_holding_key(True),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            {KEY_SETTLED}
            const words = $$("button, p", aiTab()).filter(visible).map((el) => el.textContent);
            ctx.held = [$("#agent-held").textContent, $("#agent-command").textContent,
              words.includes(AI.goOn) || words.includes(AI.goOnLine)];
            ctx.stops = [visible($("#agent-stops")), $("#agent-stops").textContent];
            $("#agent-replace").click();
            ctx.armed = [$("#agent-replace").textContent, $("#agent-result").textContent];
            $("#agent-replace").click();
            await waitFor(() => $("#agent-command").textContent, "the new line");
        """,
        script="""
            expect(same(ctx.held, [AI.heldLine, "", false]), `held: ${ctx.held}`);
            expect(same(ctx.stops, [true, AI.stops]), `no warning before the press: ${ctx.stops}`);
            expect(same(ctx.armed, [AI.reconnectArmed, AI.reconnectWarning]),
              `armed: ${ctx.armed}`);
            expect($("#agent-command").textContent === AI.claudeCommand,
              `line: ${$("#agent-command").textContent}`);
            expect(visible($("#agent-remove-first")),
              "a replaced key does not say to remove the old one");
        """,
        sabotage="""$("#agent-remove-first").hidden = true;""",
        receipt=_mcp_calls([("POST", True)]),
    ),
    Check(
        id="ai-tools-a-read-only-key-cannot-manage-sources",
        fixture="writable-account",
        path="/settings#ai-tools",
        setup=_holding_key(False),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            {KEY_SETTLED}
        """,
        script="""
            expect($("#mcp-state").textContent === AI.readOnlyState,
              `state: ${$("#mcp-state").textContent}`);
            expect($("#agent-held").textContent === AI.readOnlyLine,
              `guide: ${$("#agent-held").textContent}`);
            expect(visible($("#agent-stops")) && $("#agent-stops").textContent === AI.stops,
              "no warning that other tools stop");
        """,
        sabotage="""$("#mcp-state").textContent = AI.heldState;""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-advanced-is-closed-and-help-stays-in-view",
        fixture="writable-account",
        path="/settings#ai-tools",
        act="await keyRead();",
        script="""
            const fold = $("#agent-advanced");
            expect(!fold.open, "Advanced opens unfolded");
            expect($("summary", fold).textContent === AI.advanced,
              `summary: ${$("summary", fold).textContent}`);
            expect(fold.contains($("#mcp-create")) && !rendered($("#mcp-create")),
              "the key's controls show");
            const line = $$("p", aiTab()).find((p) => p.textContent === AI.caution);
            expect(visible(line) && !fold.contains(line), "the caution is not in view");
            const after = $("#agent-tools").compareDocumentPosition(line);
            expect(after & Node.DOCUMENT_POSITION_FOLLOWING, "the caution is before the tools");
        """,
        sabotage="""$("#agent-advanced").open = true;""",
    ),
    Check(
        id="ai-tools-advanced-creates-replaces-and-revokes-as-before",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD,
        act="""
            await keyRead();
            $("#agent-advanced summary").click();
            await waitFor(() => visible($("#mcp-create")), "Create");
            $("#mcp-create").click();
            await waitFor(() => visible($("#mcp-issued")), "the key's panel");
            ctx.made = [$("#mcp-token").textContent, $("#mcp-state").textContent];
            $("#mcp-copy-token").click();
            await waitFor(() => window.__copied.length, "the copy");
            $("#mcp-replace").click();
            ctx.replace = [$("#mcp-replace").textContent, $("#mcp-result").textContent];
            $("#mcp-replace").click();
            await waitFor(() => $("#mcp-token").textContent === AI.second, "the new key");
            $("#mcp-revoke").click();
            ctx.revoke = [$("#mcp-revoke").textContent, $("#mcp-result").textContent];
            $("#mcp-revoke").click();
            await waitFor(() => $("#mcp-state").textContent === AI.none
              && visible($("#mcp-create")), "the revoke");
        """,
        script="""
            expect(same(ctx.made, [AI.token, AI.heldState]), `made: ${ctx.made}`);
            expect(same(window.__copied, [AI.token]), `copied: ${window.__copied}`);
            expect(same(ctx.replace, [AI.replaceArmed, AI.replaceWarning]),
              `replace: ${ctx.replace}`);
            expect(same(ctx.revoke, [AI.revokeArmed, AI.revokeWarning]), `revoke: ${ctx.revoke}`);
            expect(!visible($("#mcp-issued")) && $("#mcp-token").textContent === "",
              "the key outlives its revoke");
        """,
        sabotage="""$("#mcp-token").textContent = AI.second;""",
        receipt=_mcp_calls([("POST", False), ("POST", True), ("DELETE", None)]),
    ),
    Check(
        id="ai-tools-a-key-the-guide-makes-shows-in-advanced",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
        """,
        script="""
            expect($("#mcp-state").textContent === AI.heldState,
              `state: ${$("#mcp-state").textContent}`);
            const shown = ["mcp-create", "mcp-replace",
              "mcp-revoke"].map((id) => !$("#" + id).hidden);
            expect(same(shown, [false, true, true]), `Create, Replace, Revoke: ${shown}`);
            expect($("#mcp-token").textContent === AI.token, "Advanced does not hold the key");
        """,
        sabotage="""$("#mcp-create").hidden = false;""",
        receipt=_mcp_calls([("POST", False)]),
    ),
    Check(
        id="ai-tools-a-key-advanced-makes-fills-the-guide",
        fixture="writable-account",
        path="/settings#ai-tools",
        setup=_holding_key(True),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            {KEY_SETTLED}
            ctx.before = $("#agent-command").textContent;
            $("#agent-advanced summary").click();
            $("#mcp-replace").click();
            $("#mcp-replace").click();
            await waitFor(() => $("#mcp-token").textContent === AI.token, "the new key");
        """,
        script="""
            expect(ctx.before === "", `before: ${ctx.before}`);
            const line = $("#agent-command");
            expect(visible(line) && line.textContent === AI.claudeCommand,
              `line: ${line.textContent}`);
            expect(!visible($("#agent-held")), "the guide still says the key is held elsewhere");
        """,
        sabotage="""$("#agent-command").textContent = "";""",
        receipt=_mcp_calls([("POST", True)]),
    ),
    Check(
        id="ai-tools-a-key-advanced-revokes-leaves-the-guide",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            $("#agent-advanced summary").click();
            $("#mcp-revoke").click();
            $("#mcp-revoke").click();
            await waitFor(() => $("#mcp-state").textContent === AI.none, "the revoke");
        """,
        script="""
            expect($("#agent-command").textContent === "",
              `line: ${$("#agent-command").textContent}`);
            expect(!aiTab().textContent.includes(AI.token), "the revoked key is still in the tab");
            expect(visible($("#agent-create")), "the guide offers no new key");
        """,
        sabotage="""$("#agent-command").textContent = AI.claudeCommand;""",
        receipt=_mcp_calls([("POST", False), ("DELETE", None)]),
    ),
    Check(
        id="ai-tools-a-revoke-in-advanced-clears-the-guides-notice",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent && settled($("#agent-result")),
              "the line");
            ctx.before = [visible($("#agent-result")), $("#agent-result").textContent];
            $("#agent-advanced summary").click();
            $("#mcp-revoke").click();
            $("#mcp-revoke").click();
            await waitFor(() => $("#mcp-state").textContent === AI.none, "the revoke");
        """,
        script="""
            expect(same(ctx.before, [true, AI.created]), `before: ${ctx.before}`);
            expect(!visible($("#agent-result")),
              `the guide says: ${$("#agent-result").textContent}`);
            expect($("#mcp-result").textContent === AI.revoked,
              `Advanced: ${$("#mcp-result").textContent}`);
        """,
        sabotage="""$("#agent-result").hidden = false;""",
        receipt=_mcp_calls([("POST", False), ("DELETE", None)]),
    ),
    Check(
        id="ai-tools-disconnect-takes-the-confirm-then-drops-the-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent && settled($("#agent-result")),
              "the line");
            $("#disconnect-tools").click();
            ctx.armed = [$("#disconnect-tools").textContent, $("#disconnect-result").textContent,
              $("#agent-command").textContent];
            $("#disconnect-tools").click();
            await waitFor(() => settled($("#disconnect-result")), "the disconnect");
        """,
        script="""
            expect(same(ctx.armed, [AI.disconnectArmed, AI.disconnectWarning, AI.claudeCommand]),
              `first press: ${ctx.armed}`);
            expect($("#disconnect-result").textContent === AI.disconnected,
              `disconnect: ${$("#disconnect-result").textContent}`);
            expect($("#agent-command").textContent === "",
              `line: ${$("#agent-command").textContent}`);
            expect(!aiTab().textContent.includes(AI.token),
              "the disconnected key is still in the tab");
            expect($("#mcp-state").textContent === AI.none,
              `state: ${$("#mcp-state").textContent}`);
            expect(visible($("#agent-create")), "the guide offers no new key");
            expect(!visible($("#agent-result")),
              `the guide says: ${$("#agent-result").textContent}`);
        """,
        sabotage="""$("#agent-command").textContent = AI.claudeCommand;""",
        receipt=_mcp_calls([("POST", False), ("DISCONNECT", None)]),
    ),
    Check(
        id="ai-tools-switching-tools-disarms-connect-again",
        fixture="writable-account",
        path="/settings#ai-tools",
        setup=_holding_key(True),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            {KEY_SETTLED}
            $("#agent-replace").click();
            ctx.armed = [$("#agent-replace").textContent, visible($("#agent-result"))];
            await pick({GEMINI_CLI});
        """,
        script="""
            expect(same(ctx.armed, [AI.reconnectArmed, true]), `armed: ${ctx.armed}`);
            const button = $("#agent-replace");
            expect(button.textContent === AI.reconnect && !button.classList.contains("armed"),
              `still armed: ${button.textContent}`);
            expect(!visible($("#agent-result")),
              `the guide says: ${$("#agent-result").textContent}`);
        """,
        sabotage="""$("#agent-replace").classList.add("armed");""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-a-replace-whose-answer-is-lost-leaves-no-dead-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=lose_answer("POST"),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            $("#agent-advanced summary").click();
            $("#mcp-replace").click();
            $("#mcp-replace").click();
            await waitFor(() => settled($("#mcp-result")) && visible($("#agent-held")), "the loss");
        """,
        script="""
            expect($("#agent-command").textContent === "",
              `line: ${$("#agent-command").textContent}`);
            expect(!aiTab().textContent.includes(AI.token), "the replaced key is still in the tab");
            expect($("#agent-held").textContent === AI.lostLine,
              `guide: ${$("#agent-held").textContent}`);
            expect(visible($("#agent-replace")), "no Connect again");
            expect(visible($("#agent-stops")), "no warning that other tools stop");
            expect($("#mcp-result").classList.contains("err"), "Advanced reports no error");
            expect($("#mcp-state").textContent === AI.heldState,
              `state: ${$("#mcp-state").textContent}`);
        """,
        sabotage="""$("#agent-command").textContent = AI.claudeCommand;""",
        receipt=_mcp_calls([("POST", False), ("POST", True)]),
    ),
    Check(
        id="ai-tools-a-revoke-whose-answer-is-lost-leaves-no-dead-key",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=lose_answer("DELETE"),
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            $("#agent-advanced summary").click();
            $("#mcp-revoke").click();
            $("#mcp-revoke").click();
            await waitFor(() => $("#mcp-state").textContent === AI.none, "the state read again");
        """,
        script="""
            expect($("#agent-command").textContent === "",
              `line: ${$("#agent-command").textContent}`);
            expect(!aiTab().textContent.includes(AI.token), "the revoked key is still in the tab");
            expect(visible($("#agent-create")), "the guide offers no new key");
            expect($("#mcp-result").classList.contains("err"), "Advanced reports no error");
        """,
        sabotage="""$("#agent-command").textContent = AI.claudeCommand;""",
        receipt=_mcp_calls([("POST", False), ("DELETE", None)]),
    ),
    Check(
        id="ai-tools-a-key-made-after-a-revoke-says-to-remove-the-old-one",
        fixture="writable-account",
        path="/settings#ai-tools",
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            ctx.first = visible($("#agent-remove-first"));
            $("#agent-advanced summary").click();
            $("#mcp-revoke").click();
            $("#mcp-revoke").click();
            await waitFor(() => visible($("#agent-create")), "the revoke");
            $("#agent-create").click();
            await waitFor(() => $("#agent-command").textContent === AI.secondCommand,
              "the new line");
        """,
        script="""
            expect(ctx.first === false, "the first key says to remove an older one");
            expect(visible($("#agent-remove-first")),
              "the key after a revoke does not say to remove the old one");
        """,
        sabotage="""$("#agent-remove-first").hidden = true;""",
        receipt=_mcp_calls([("POST", False), ("DELETE", None), ("POST", False)]),
    ),
    Check(
        id="ai-tools-opening-a-sign-in-tool-copies-its-url",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD
        + """addEventListener("click", (event) => {
  if (event.target.id === "agent-site") event.preventDefault();
}, true);""",
        act="""
            await keyRead();
            await pick(2);
            await waitFor(() => visible($("#agent-site")), "the link");
            $("#agent-site").click();
            await waitFor(() => window.__copied.length, "the copy");
        """,
        script="""
            expect(same(window.__copied, [location.origin + "/mcp"]), `copied: ${window.__copied}`);
            expect($("#agent-site").textContent === AI.openChatgpt,
              `words: ${$("#agent-site").textContent}`);
            expect(visible($('[data-copy="agent-url"]')), "the URL's own Copy is gone");
            const step = $("#agent-oauth-steps > li:nth-child(2)").firstChild.textContent;
            expect(step === AI.urlCopiedStep, `the step says: ${step}`);
        """,
        sabotage="""window.__copied.length = 0;""",
        receipt=_mcp_calls([]),
    ),
    Check(
        id="ai-tools-choosing-a-tool-on-a-phone-shows-its-action",
        fixture="writable-account",
        path="/settings#ai-tools",
        width=375,
        height=812,
        act="""
            await keyRead();
            ctx.seen = [];
            for (let i = 0; i < AI.labels.length; i++) {
              scrollTo(0, 0);
              await pick(i);
              await waitFor(() => $("#agent-result").getAttribute("aria-busy") !== "true"
                && $$("#agent-guide code").some((code) => visible(code) && code.textContent),
                AI.labels[i]);
              ctx.seen.push([i, inView(guideAction()),
                document.activeElement === $("#agent-title")]);
            }
        """,
        script="""
            const wrong = ctx.seen.filter(([, seen, focused]) => !seen || !focused);
            expect(!wrong.length, `out of view or unfocused: ${JSON.stringify(wrong)}`);
            expect(inView(guideAction()) && document.activeElement === $("#agent-title"),
              "the last tool's action is out of view");
        """,
        sabotage="""
            scrollTo(0, 0);
            $("#agent-tools .btn").focus();
        """,
        receipt=_mcp_calls([("POST", False)]),
    ),
    Check(
        id="ai-tools-the-guides-notice-sits-beside-what-it-reports",
        fixture="writable-account",
        path="/settings#ai-tools",
        preload=CLIPBOARD,
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent && settled($("#agent-result")),
              "the line");
            ctx.made = [$("#agent-title").nextElementSibling === $("#agent-result"),
              $("#agent-result").textContent];
            $('[data-copy="agent-command"]').click();
            await waitFor(() => $("#agent-result").textContent === AI.copied, "the copy");
        """,
        script="""
            expect(same(ctx.made, [true, AI.created]), `the made key's notice: ${ctx.made}`);
            const copy = $('[data-copy="agent-command"]'), notice = $("#agent-result");
            expect(copy.nextElementSibling === notice && visible(notice),
              "the copy's notice is not beside its button");
        """,
        sabotage="""$("#agent-guide").append($("#agent-result"));""",
        receipt=_mcp_calls([("POST", False)]),
    ),
    Check(
        id="ai-tools-first-screen-says-one-sentence-then-the-tools",
        fixture="writable-account",
        path="/settings#ai-tools",
        width=375,
        act="""
            await keyRead();
            const head = headWords();
            ctx.first = {head, primaries: $$(".btn.primary", aiTab()).filter(visible).length,
              toolsInView: $("#agent-tools .btn").getBoundingClientRect().bottom <= innerHeight};
            ctx.primaries = [];
            for (let i = 0; i < AI.labels.length; i++) {
              await pick(i);
              await waitFor(() => $("#agent-result").getAttribute("aria-busy") !== "true"
                && ($$("#agent-guide code").some((code) => visible(code) && code.textContent)),
                AI.labels[i]);
              ctx.primaries.push($$(".btn.primary", aiTab()).filter(visible).length);
            }
        """,
        script="""
            const sentences = ctx.first.head.split(/(?<=[.!?。！？])\\s*/).filter((s) => s.trim());
            expect(sentences.length === 1, `before the tools: ${ctx.first.head}`);
            expect(ctx.first.primaries <= 1 && ctx.first.toolsInView, JSON.stringify(ctx.first));
            // Grok Bot's connector is added in its desktop app: it has no site to open.
            const none = ctx.primaries.filter((n) => !n).length;
            expect(ctx.primaries.every((n) => n <= 1) && none === 1,
              `primary buttons per tool: ${ctx.primaries}`);
            const now = headWords();
            expect(now === ctx.first.head, `the head now: ${now}`);
        """,
        sabotage="""
            const more = document.createElement("p");
            more.className = "small";
            more.textContent = "A second sentence.";
            $(".tab-head", aiTab()).append(more);
        """,
    ),
    Check(
        id="fits-375-ai-tools",
        fixture="writable-account",
        path="/settings#ai-tools",
        width=375,
        act="""
            await keyRead();
            ctx.problems = [overflow("the tools")];
            for (let i = 0; i < AI.labels.length; i++) {
              await pick(i);
              await waitFor(() => $("#agent-result").getAttribute("aria-busy") !== "true",
                AI.labels[i]);
              ctx.problems.push(overflow(AI.labels[i]));
            }
            $("#agent-advanced summary").click();
            ctx.problems.push(overflow("Advanced"));
        """,
        script="""
            const problems = [...ctx.problems, overflow("now")].filter(Boolean);
            expect(!problems.length, problems.join("; "));
        """,
        sabotage=restyle("#agent-setup { white-space: pre !important; }"),
    ),
    Check(
        id="tap-ai-tools-375",
        fixture="writable-account",
        path="/settings#ai-tools",
        width=375,
        act=f"""
            await keyRead();
            await pick({CLAUDE_CODE});
            await waitFor(() => $("#agent-command").textContent, "the line");
            $("#agent-advanced summary").click();
        """,
        script="""
            expectTapTargets("#agent-tools .btn, #agent-guide .btn, #agent-advanced summary");
            expectTapTargets("#mcp-field .btn");
        """,
        sabotage=restyle("#agent-tools .btn { height: 24px !important; }"),
    ),
]

# The hosted page's three entries to the demo tour (settings.html.j2's `data-replay`): where each
# is, what it says and where it leads. The tour's own return address is the tour probe's.
REPLAY_ENTRIES = {
    "tour": ("/tour?step=welcome&from=settings", "Take the whole tour again", None),
    "inbox": (
        "/tour/settings?step=nl-address&from=settings-inbox#inbox",
        "Replay: forward newsletters",
        "inbox",
    ),
    "ai-tools": (
        "/tour?step=ai-tool&from=settings-ai-tools",
        "Replay: use your AI tool",
        "ai-tools",
    ),
}
REPLAY_JS = f"const REPLAYS = {json.dumps(REPLAY_ENTRIES)};"


def _replay_fits(tag: str) -> Check:
    """Each replay entry, on its own category, fits at 375px: whole, on one line, a tap target,
    and the page no wider than the window."""
    chinese = tag != "en"
    return Check(
        id="fits-375-replay" + ("-zh-hant" if chinese else ""),
        fixture="writable-account",
        path="/settings",
        width=375,
        setup=_holding(TRADITIONAL_CHINESE) if chinese else None,
        act="await settingsLoaded();",
        script=REPLAY_JS
        + """
            const problems = [];
            for (const [name, [, , tab]] of Object.entries(REPLAYS)) {
              if (tab) {
                navOf(tab).click();
                await waitFor(() => same(panels(), [tab]), tab);
              }
              const entry = $(`[data-replay="${name}"]`);
              problems.push(overflow(name));
              if (!visible(entry)) { problems.push(`${name} is not shown`); continue; }
              const box = entry.getBoundingClientRect();
              if (box.right > viewport() || box.left < 0) {
                problems.push(`${name} leaves the window`);
              }
              if (entry.scrollWidth > entry.clientWidth + 1) problems.push(`${name} is cut`);
              if (box.height > 35) problems.push(`${name} wraps to ${Math.round(box.height)}px`);
              problems.push(tapProblem(entry));
            }
            const found = problems.filter(Boolean);
            expect(!found.length, found.join("; "));
        """,
        sabotage=restyle("[data-replay] { width: 520px !important; }"),
    )


CHECKS += [
    Check(
        id="replay-entries-hosted",
        fixture="writable-account",
        path="/settings",
        act="await settingsLoaded();",
        script=REPLAY_JS
        + """
            const lines = [];
            for (const [name, [href, text, tab]] of Object.entries(REPLAYS)) {
              if (tab) {
                navOf(tab).click();
                await waitFor(() => same(panels(), [tab]), tab);
              }
              const entry = $(`[data-replay="${name}"]`);
              if (!entry) { lines.push(`${name}: no entry`); continue; }
              const after = $("h1").compareDocumentPosition(entry)
                & Node.DOCUMENT_POSITION_FOLLOWING;
              const head = name === "tour"
                ? entry.closest(".page-head") && after
                : entry.closest(`.tab[data-tab="${tab}"] .tab-head`);
              const href_ = entry.getAttribute("href"), says = entry.textContent.trim();
              if (href_ !== href) lines.push(`${name}: href ${href_}`);
              if (says !== text) lines.push(`${name}: says ${says}`);
              if (!visible(entry) || !entry.matches(".btn.secondary.sm")) {
                lines.push(`${name}: not shown as a small secondary button`);
              }
              if (!head) lines.push(`${name}: not in its head, under its heading`);
            }
            expect(!lines.length, lines.join("; "));
            // A category other than the one a chapter's entry is in does not show it.
            navOf("tracking").click();
            await waitFor(() => same(panels(), ["tracking"]), "tracking");
            const elsewhere = $$("[data-replay]").filter(visible).map((el) => el.dataset.replay);
            expect(same(elsewhere, ["tour"]), `on Tracking: ${elsewhere}`);
        """,
        sabotage="""
            $('[data-replay="inbox"]').setAttribute("href", "/tour?step=welcome&from=settings");
        """,
    ),
    Check(
        id="replay-entries-not-on-a-local-page",
        fixture="writable",
        path="/settings#inbox",
        act="await settingsLoaded();",
        script="""
            expect(!$$("[data-replay]").length, "the local page offers the tour again");
            expect(!$('a[href^="/tour"]'), "the local page links the tour");
        """,
        sabotage="""
            const link = document.createElement("a");
            link.dataset.replay = "tour";
            link.href = "/tour?step=welcome&from=settings";
            $(".page-head").append(link);
        """,
    ),
    _replay_fits("en"),
    _replay_fits("zh-Hant"),
]
CHECKS += IMPORT_CHECKS

# The page fits at the largest type size too.
CHECKS += [
    largest_twin(
        check,
        check.id.replace("fits-", "fits-largest-"),
        f"{check.fixture}-largest" if check.fixture == "writable-account" else "writable-largest",
    )
    for check in CHECKS
    if check.id.startswith("fits-")
]

# Only these two may scroll sideways; anything else past the viewport is overflow.
PRELUDE = (
    base_prelude((".table-wrap", ".settings-nav"))
    + """
const setValue = (el, value) => {
  el.value = value;
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
};
// A select's option, added first when it lists none: a zone the browser offers
// that the server's own zone database may not know.
const offer = (el, value) => {
  if (![...el.options].some((option) => option.value === value)) el.add(new Option(value, value));
  setValue(el, value);
};
const options = (el) => [...el.options].map((option) => [option.value, option.textContent]);
const panels = () => $$(".tab").filter(visible).map((panel) => panel.dataset.tab);
const currentTabs = () =>
  $$(".settings-nav a[aria-current]").map((link) => link.getAttribute("href"));
const choice = (name) => $(`input[name=provider][value="${name}"]`).closest("label.choice");
const providersLoaded = () => waitFor(() => $$("input[name=provider]").length, "providers");
const saveOf = (tab) => $(`form.tab[data-tab="${tab}"] button[type="submit"]`);
const navOf = (tab) => $(`.settings-nav a[data-tab="${tab}"]`);
const settingsLoaded = () => waitFor(() => $("#window-hours").value, "settings");
const rowNames = () => $$("tr.src-row").map((row) => $("td", row).textContent);
// Picks `text` in the Sources file input, as the file picker would.
const chooseFile = (text) => {
  const data = new DataTransfer();
  data.items.add(new File([text], "feeds.opml"));
  $("#opml-file").files = data.files;
  $("#opml-file").dispatchEvent(new Event("change", {bubbles: true}));
};
// Picks it and answers what the Sources notice says once the import is over.
const chooseOpml = async (text) => {
  const notice = $("#sources-notice");
  notice.textContent = "";
  chooseFile(text);
  await waitFor(() => settled(notice) && notice.textContent, "the import's result");
  return notice.textContent;
};
const sourcesLoaded = () => waitFor(() => $$("tr.src-row").length, "source rows");
// The list answered, empty or not.
const sourcesListed = () =>
  waitFor(() => $$("#src-body tr").length && !$("#src-body [data-loading]"), "the sources list");
const rowOf = (name) => $(`tr.src-row[data-name="${CSS.escape(name)}"]`);
const editor = () => $("tr.editor");
const editorAct = (act) => $(`[data-act="${act}"]`, editor());
const openRow = async (name) => {
  await sourcesLoaded();
  rowOf(name).click();
  return waitFor(editor, "the editor");
};
const shownFields = () =>
  $$("[data-for]", editor()).filter(visible).map((field) => $("input", field).id);
const noticeOf = (tab) => $(".actions-line .notice", $(`form.tab[data-tab="${tab}"]`));
// A notice showing a save's result, not what the save is still doing.
const settled = (notice) => visible(notice) && notice.getAttribute("aria-busy") !== "true";
const eachCategory = async (measure) => {
  const problems = [];
  for (const tab of ["model", "digest", "pipeline", "notifications", "sources", "tracking"]) {
    location.hash = tab;
    await waitFor(() => same(panels(), [tab]), tab);
    problems.push(...measure(tab));
  }
  return problems;
};
const topicNames = () =>
  $$("#topic-body tr.src-row").map((row) => $("td", row).firstChild.textContent);
const topicsListed = () =>
  waitFor(() => $$("#topic-body tr").length && !$("#topic-body [data-loading]"), "the topic list");
const topicRowOf = (name) => $(`#topic-body tr.src-row[data-name="${CSS.escape(name)}"]`);
const visiblePanel = () => $$(".tab").find(visible);
// The AI tools category: its words, the tool at `i` pressed and its guide shown, and the key's
// state read, which the page asks for as it loads.
const AI = """
    + json.dumps(AI_WORDS)
    + """;
const aiTab = () => $('.tab[data-tab="ai-tools"]');
// A closed <details> hides its content without taking its offsetParent, so `visible` alone would
// call it shown.
const rendered = (el) => visible(el) && el.checkVisibility();
const headWords = () =>
  $$(".tab-head p", aiTab()).filter(visible).map((p) => p.textContent).join(" ");
// The guide's primary action, or its first button for a tool that has none (Grok Bot), and
// whether it is in the window, clear of the sticky site bar.
const guideAction = () =>
  $$(".btn.primary", $("#agent-guide")).find(visible) ?? $$("#agent-guide .btn").find(visible);
const inView = (el) => {
  const r = el.getBoundingClientRect(), bar = $(".site-bar").getBoundingClientRect().bottom;
  return r.top >= bar && r.bottom <= innerHeight;
};
const pick = async (i) => {
  const button = await waitFor(() => $$("#agent-tools .btn")[i], "the tools");
  button.click();
  await waitFor(() => visible($("#agent-guide")) && $("#agent-title").textContent === AI.titles[i],
    AI.labels[i]);
};
const keyRead = () => waitFor(() => !["", AI.loading].includes($("#mcp-state").textContent),
  "the key's state");
const layout1440 = (where) => {
  const nav = $(".settings-nav").getBoundingClientRect();
  const panel = visiblePanel().getBoundingClientRect();
  const page = $(".page"), style = getComputedStyle(page);
  const content = page.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  const problems = [overflow(where)];
  if (nav.width !== 220) problems.push(`${where}: nav is ${nav.width}px wide`);
  if (!(nav.right < panel.left)) problems.push(`${where}: nav is not left of the panel`);
  if (content > 1240) problems.push(`${where}: page content is ${content}px`);
  return problems.filter(Boolean);
};
"""
)


async def resolved_readiness(base: str) -> dict[str, bool]:
    async with aiohttp.ClientSession() as session, session.get(f"{base}/api/settings") as res:
        data = await res.json()
    return {provider["name"]: provider["configured"] for provider in data["providers"]}


async def _assert_readiness() -> None:
    runner, base = await serve(build_fixture("writable").app)
    try:
        resolved = await resolved_readiness(base)
    finally:
        await runner.cleanup()
    if resolved != EXPECTED_READINESS:
        wrong = [
            f"{name} resolved configured={resolved.get(name)}"
            for name in sorted(set(resolved) | set(EXPECTED_READINESS))
            if resolved.get(name) != EXPECTED_READINESS.get(name)
        ]
        print(f"provider readiness is not the fixture's: {'; '.join(wrong)}", file=sys.stderr)
        raise SystemExit(2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=None, help="Chromium binary (else $CYRIS_CHROMIUM)")
    parser.add_argument("--only", action="append", default=[], metavar="ID", help="run one check")
    parser.add_argument(
        "--self-test", action="store_true", help="also run every check sabotaged; each must fail"
    )
    args = parser.parse_args()

    known = {check.id for check in CHECKS}
    if unknown := sorted(set(args.only) - known):
        parser.error(f"unknown check: {', '.join(unknown)}")
    checks = [check for check in CHECKS if not args.only or check.id in args.only]

    browser = find_browser(args.browser)
    require_node()
    with probe_environment(), chromium(browser) as socket_url:
        good = asyncio.run(
            run_all(checks, socket_url, args.self_test, build_fixture, PRELUDE, _assert_readiness)
        )
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
