"""Tests for the embedding adapters."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from cyris.adapters.embedding import (
    DETAIL_CHARS,
    MAX_RETRIES,
    GeminiEmbedder,
    WorkersAIEmbedder,
    provider_message,
)
from cyris.entrypoints.cli import app
from cyris.service_layer.ports import EmbeddingRejectedError

pytestmark = pytest.mark.integration

runner = CliRunner()


def workers_response(vectors: list[list[float]], tokens: int = 24, neurons: float = 0.0258):
    return {
        "success": True,
        "result": {
            "data": vectors,
            "shape": [len(vectors), len(vectors[0])],
            "meta": {
                "cost_metric_name_1": "input_tokens",
                "cost_metric_value_1": tokens,
                "neurons": neurons,
            },
        },
    }


def stub(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.fixture
def patched_client(monkeypatch):
    """Route the adapters' httpx client at a handler the test controls."""

    # Captured once: a second `install` in one test must replace the handler, not wrap the
    # first factory, whose transport would then win.
    real = httpx.AsyncClient

    def install(handler):
        def factory(*args, **kwargs):
            return real(*args, **{**kwargs, "transport": stub(handler)})

        monkeypatch.setattr(httpx, "AsyncClient", factory)

    return install


async def test_the_gemini_embedder_sends_its_key_as_a_header_not_a_query_string(patched_client):
    """Same rule the Gemini LLM client already follows (`gemini_client.py`).

    A key in `?key=` is printed by httpx's own INFO request log and embedded in
    every `HTTPStatusError`; a key in a header is in neither.
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}]})

    patched_client(handler)
    await GeminiEmbedder("secret-gemini-key").embed(["今彩539開獎"])

    [request] = seen
    assert request.url.query == b""
    assert "secret-gemini-key" not in str(request.url)
    assert request.headers["x-goog-api-key"] == "secret-gemini-key"


async def test_workers_ai_returns_unit_vectors_and_records_what_it_charged(patched_client):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=workers_response([[3.0, 4.0]]))

    patched_client(handler)
    embedder = WorkersAIEmbedder("tok", "acct")

    [vector] = await embedder.embed(["今彩539開獎"])

    [request] = seen
    assert request.method == "POST"
    assert request.url.path == "/client/v4/accounts/acct/ai/run/@cf/baai/bge-m3"
    assert request.headers["Authorization"] == "Bearer tok"
    assert vector == pytest.approx([0.6, 0.8])  # normalised
    assert embedder.usage.input_tokens == 24
    assert embedder.usage.neurons == pytest.approx(0.0258)
    assert embedder.usage.requests == 1


async def test_workers_ai_given_a_root_posts_under_it_and_names_no_account(patched_client):
    """A hosted run embeds through its tenant's model gateway, which puts the operator's account
    and token on the call (ADR-0055)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=workers_response([[3.0, 4.0]]))

    patched_client(handler)
    embedder = WorkersAIEmbedder(
        "held-by-the-hosted-worker", "", root="http://model.cyris/t/alpha/workers-ai"
    )

    [vector] = await embedder.embed(["A launch today"])

    [request] = seen
    assert str(request.url) == "http://model.cyris/t/alpha/workers-ai/ai/run/@cf/baai/bge-m3"
    assert request.headers["Authorization"] == "Bearer held-by-the-hosted-worker"
    assert vector == pytest.approx([0.6, 0.8])
    assert embedder.usage.neurons == pytest.approx(0.0258)


async def test_workers_ai_names_the_texts_whose_answer_reported_no_neurons(patched_client):
    """An answer with no `meta.neurons` is not read as 0 neurons: its texts are named, so a
    meter can tell them from a free call (ADR-0049)."""
    answers = iter(
        [
            workers_response([[3.0, 4.0]], neurons=0.0258),
            {"success": True, "result": {"data": [[1.0, 0.0]]}},
        ]
    )
    patched_client(lambda _request: httpx.Response(200, json=next(answers)))
    embedder = WorkersAIEmbedder("tok", "acct")

    await embedder.embed(["reported"])
    await embedder.embed(["not reported"])

    assert embedder.usage.neurons == pytest.approx(0.0258)
    assert embedder.usage.unreported == ["not reported"]
    assert embedder.usage.embedded == 2


async def test_a_repeated_text_is_embedded_once_per_call(patched_client):
    """No cache between calls (see the module docstring), but a run that asks for
    the same headline twice must not pay twice inside that run."""
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["text"])
        return httpx.Response(200, json=workers_response([[1.0, 0.0]]))

    patched_client(handler)
    embedder = WorkersAIEmbedder("tok", "acct")

    vectors = await embedder.embed(["同一個標題", "同一個標題"])

    assert calls == [["同一個標題"]]
    assert vectors == [[1.0, 0.0], [1.0, 0.0]]
    assert embedder.usage.requests == 1


async def test_a_200_carrying_success_false_is_an_error(patched_client):
    """Cloudflare answers 200 with success:false, so raise_for_status alone lets it pass."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": False, "errors": [{"code": 10000}]})

    patched_client(handler)
    embedder = WorkersAIEmbedder("tok", "acct")

    with pytest.raises(RuntimeError, match="refused"):
        await embedder.embed(["anything"])

    assert len(seen) == 1


async def test_gemini_asks_for_truncated_dimensions_when_told_to(patched_client):
    seen = {}
    sent: list[httpx.Request] = []

    def handler(request):
        sent.append(request)
        seen.update(json.loads(request.content)["requests"][0])
        return httpx.Response(200, json={"embeddings": [{"values": [0.0, 2.0]}]})

    patched_client(handler)
    embedder = GeminiEmbedder("k", output_dimensions=768)

    [vector] = await embedder.embed(["title"])

    assert len(sent) == 1
    assert seen["outputDimensionality"] == 768
    # The API returns non-unit vectors below 3072d; the adapter has to fix that.
    assert vector == pytest.approx([0.0, 1.0])


async def test_an_empty_input_never_reaches_the_api(patched_client):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500)

    patched_client(handler)
    embedder = WorkersAIEmbedder("tok", "acct")

    assert await embedder.embed([]) == []
    assert seen == []
    assert embedder.usage.requests == 0


def test_each_provider_builds_its_own_embedder(monkeypatch):
    from fakes import make_config

    from cyris.bootstrap import build_embedder

    monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "t")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("GEMINI_API_KEY", "g")

    cfg = make_config()
    cfg.app.vote_similarity.enabled = True

    cfg.app.vote_similarity.provider = "workers_ai"
    assert type(build_embedder(cfg)).__name__ == "WorkersAIEmbedder"

    cfg.app.vote_similarity.provider = "gemini"
    assert type(build_embedder(cfg)).__name__ == "GeminiEmbedder"


def test_an_embedder_named_gemini_at_run_time_is_gemini(monkeypatch):
    from cyris.bootstrap import make_embedder

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    # Built at run time, as a settings row or a form decodes it: equal, not the same object.
    provider = "".join(["gem", "ini"])

    try:
        embedder = make_embedder(provider, "")
    except IndexError as e:  # gemini reads one variable; it is never keyed as Workers AI
        embedder = e

    assert isinstance(embedder, GeminiEmbedder), embedder


def test_the_feature_off_means_no_embedder_at_all():
    from fakes import make_config

    from cyris.bootstrap import build_embedder

    assert build_embedder(make_config()) is None


def test_a_tracked_topic_needs_the_embedder_with_vote_similarity_off(monkeypatch, tmp_path):
    from fakes import make_config

    from cyris.bootstrap import build_deps
    from cyris.config import AgentVaultConfig
    from cyris.domain.models import TrackedTopic

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    cfg = make_config(agent_vault=AgentVaultConfig(path=tmp_path))
    cfg.app.vote_similarity.provider = "gemini"
    cfg.tracked_topics = [
        TrackedTopic(name="A", description="B", threshold=0.7, model="gemini-embedding-001")
    ]

    deps = build_deps(cfg)

    assert type(deps.embedder).__name__ == "GeminiEmbedder"
    # The model a topic is matched against is the resolved one, never the empty setting.
    assert cfg.app.vote_similarity.model == ""
    assert deps.embedding_model == "gemini-embedding-001"


def test_module_default_models_match_provider_defaults() -> None:
    """The adapters' fallback models must equal provider_defaults.json's.

    `bootstrap.build_embedder` and `cyris embed-compare` both name the model from
    the JSON, so a constant here that drifts from it would only surface for a
    caller that omits the model — silently embedding with the wrong one.
    """
    from cyris.adapters.embedding import GEMINI_MODEL, WORKERS_AI_MODEL
    from cyris.bootstrap import embedding_defaults

    assert embedding_defaults("gemini")["model"] == GEMINI_MODEL
    assert embedding_defaults("workers_ai")["model"] == WORKERS_AI_MODEL


def test_every_embedder_carries_the_usage_the_port_declares() -> None:
    """`Embedder.usage` is on the Protocol because `embed-compare` reads it.

    A Protocol only lists what callers use, so an adapter missing a field would
    otherwise fail mid-comparison — after both providers have been paid for.
    """
    from cyris.service_layer.ports import EmbeddingUsage

    declared = set(EmbeddingUsage.__annotations__)
    for embedder in (
        GeminiEmbedder(api_key="k"),
        WorkersAIEmbedder(api_token="t", account_id="a"),
    ):
        assert declared <= set(vars(embedder.usage)), type(embedder).__name__
        assert callable(embedder.usage.as_dict)


def test_a_provider_that_reports_no_cost_says_none_rather_than_zero() -> None:
    """Gemini's batchEmbedContents returns bare vectors: None is the honest answer."""
    usage = GeminiEmbedder(api_key="k").usage.as_dict()

    assert usage["input_tokens"] is None
    assert usage["neurons"] is None


class _WindowEmbedder:
    """Three downvotes on [1, 0]; each candidate's cosine to them is written in its title."""

    COSINES = {f"C{i}": 0.40 + 0.01 * i for i in range(11)} | {"Out": 0.95}

    def __init__(self) -> None:
        self.usage = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            if text.startswith("S"):
                out.append([1.0, 0.0])
            else:
                c = self.COSINES[text]
                out.append([c, (1 - c * c) ** 0.5])
        return out


def _vote_sim_world(tmp_path: Path, monkeypatch) -> Path:
    from datetime import UTC, datetime, timedelta

    from fakes import seeded_sqlite

    from cyris.adapters.store.d1_store import D1ArticleStore
    from cyris.domain.models import Article, Lane

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("cyris.bootstrap.build_embedder", lambda cfg: _WindowEmbedder())
    state = tmp_path / "state.sqlite3"
    (tmp_path / "cyris.toml").write_text(f'[store]\nsqlite_path = "{state}"\n')
    client = seeded_sqlite(
        state, **{"vote_similarity.enabled": True, "vote_similarity.provider": "gemini"}
    )
    sources = tmp_path / "sources.yaml"
    sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
    now = datetime.now(UTC)
    titles = [f"S{i}" for i in range(3)] + list(_WindowEmbedder.COSINES)
    articles = [
        Article(
            id=i,
            title=title,
            url=f"https://example.com/{title}",
            content="c",
            published_at=now - timedelta(hours=1),
            source_name="Src",
            source_lane=Lane.READ,
        )
        for i, title in enumerate(titles)
    ]
    store = D1ArticleStore(client)
    store.save(articles)
    seeds = [f"https://example.com/S{i}" for i in range(3)]
    store.reject(seeds, "not_interested")
    store.update_triage_timestamp(seeds, now)
    return sources


def test_vote_sim_marks_the_one_outlier_it_would_suppress(tmp_path: Path, monkeypatch) -> None:
    sources = _vote_sim_world(tmp_path, monkeypatch)

    result = runner.invoke(app, ["vote-sim", "--sources", str(sources)])

    assert result.exit_code == 0, result.output
    section = result.output.split("WOULD SUPPRESS")[1].split("CLOSEST TO UPVOTES")[0]
    rows = [line for line in section.splitlines() if line.startswith("  ")]
    assert len(rows) == 1 and rows[0].endswith("Out")
    assert "outlier margin 3.5" in result.output
    assert "threshold" not in result.output


def test_vote_sim_refuses_a_threshold_option(tmp_path: Path, monkeypatch) -> None:
    sources = _vote_sim_world(tmp_path, monkeypatch)

    result = runner.invoke(app, ["vote-sim", "--threshold", "0.5", "--sources", str(sources)])

    assert result.exit_code == 2


class _UpDownEmbedder:
    """Upvotes on one axis, downvotes on another; each candidate's up cosine is in its title."""

    UPS = {f"P{i}": 0.05 + 0.09 * i for i in range(10)}

    def __init__(self) -> None:
        self.usage = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            if text.startswith("U"):
                out.append([0.0, 1.0, 0.0])
            elif text.startswith("S"):
                out.append([1.0, 0.0, 0.0])
            else:
                up = self.UPS[text]
                out.append([0.3, up, (1 - 0.09 - up * up) ** 0.5])
        return out


def _closest_to_upvotes(tmp_path: Path, monkeypatch, *, enabled: bool) -> list[str]:
    """The titles vote-sim lists closest to the upvotes."""
    from datetime import UTC, datetime, timedelta

    from fakes import seeded_sqlite

    from cyris.adapters.store.d1_store import D1ArticleStore
    from cyris.domain.models import Article, Lane

    def build_embedder(cfg):
        # As the real one: no embedder while the feature is off.
        return _UpDownEmbedder() if cfg.app.vote_similarity.enabled else None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("cyris.bootstrap.build_embedder", build_embedder)
    state = tmp_path / "state.sqlite3"
    (tmp_path / "cyris.toml").write_text(f'[store]\nsqlite_path = "{state}"\n')
    client = seeded_sqlite(
        state, **{"vote_similarity.enabled": enabled, "vote_similarity.provider": "gemini"}
    )
    sources = tmp_path / "sources.yaml"
    sources.write_bytes((Path(__file__).parent.parent / "sources.example.yaml").read_bytes())
    now = datetime.now(UTC)
    titles = ["U0", "U1", "U2", "S0", "S1", "S2", *_UpDownEmbedder.UPS]
    store = D1ArticleStore(client)
    store.save(
        [
            Article(
                id=i,
                title=title,
                url=f"https://example.com/{title}",
                content="c",
                published_at=now - timedelta(hours=1),
                source_name="Src",
                source_lane=Lane.READ,
            )
            for i, title in enumerate(titles)
        ]
    )
    store.record_verdicts(
        accepted=[f"https://example.com/U{i}" for i in range(3)],
        rejected=[f"https://example.com/S{i}" for i in range(3)],
        at=now,
    )

    result = runner.invoke(app, ["vote-sim", "--show", "2", "--sources", str(sources)])

    assert result.exit_code == 0, result.output
    section = result.output.split("CLOSEST TO UPVOTES")[1]
    return [line.split()[-1] for line in section.splitlines() if line.startswith("  ")]


def test_vote_sim_lists_the_candidates_nearest_the_upvotes_first(tmp_path, monkeypatch) -> None:
    closest = _closest_to_upvotes(tmp_path, monkeypatch, enabled=True)

    assert closest == ["P9", "P8"]


def test_vote_sim_previews_while_the_feature_is_off(tmp_path, monkeypatch) -> None:
    closest = _closest_to_upvotes(tmp_path, monkeypatch, enabled=False)

    assert closest == ["P9", "P8"]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_a_refusing_4xx_raises_the_typed_error_without_the_url(patched_client, status):
    """The grading reads `status_code`, never the message, and the message has no URL."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text='{"error": "API key not valid"}')

    patched_client(handler)
    for embedder in (GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct-secret-id")):
        with pytest.raises(EmbeddingRejectedError) as raised:
            await embedder.embed(["anything"])
        assert raised.value.status_code == status
        assert raised.value.detail == "API key not valid"
        assert "acct-secret-id" not in str(raised.value)
        assert "https://" not in str(raised.value)


@pytest.mark.parametrize("status", [500, 503])
async def test_a_5xx_stays_the_plain_http_error(patched_client, status):
    patched_client(lambda request: httpx.Response(status))

    for embedder in (GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")):
        with pytest.raises(httpx.HTTPStatusError):
            await embedder.embed(["anything"])


async def test_a_429_is_retried_and_never_the_typed_rejection(patched_client, backoff_sleeps):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429)

    patched_client(handler)
    for embedder in (GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")):
        with pytest.raises(RuntimeError, match="rate-limited"):
            await embedder.embed(["anything"])

    assert len(calls) == 10


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_the_last_429_raises_without_a_wait_nothing_follows(
    patched_client, backoff_sleeps, embedder
):
    """A wait after the final request is dead time: no request comes after it."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429)

    patched_client(handler)
    with pytest.raises(RuntimeError, match="rate-limited"):
        await embedder.embed(["anything"])

    assert len(calls) == MAX_RETRIES
    assert len(backoff_sleeps) == len(calls) - 1
    assert backoff_sleeps == sorted(set(backoff_sleeps))


async def test_a_refusal_that_quotes_the_key_back_has_it_scrubbed(patched_client):
    """The detail reaches Discord, mail and the run summary, so the adapter scrubs it."""
    for embedder, secret in (
        (GeminiEmbedder("sentinel-gemini-key"), "sentinel-gemini-key"),
        (WorkersAIEmbedder("sentinel-cf-token", "acct"), "sentinel-cf-token"),
    ):
        patched_client(
            lambda request, secret=secret: httpx.Response(
                401, json={"error": {"message": f"bad credential {secret}"}}
            )
        )
        with pytest.raises(EmbeddingRejectedError) as raised:
            await embedder.embed(["anything"])
        assert secret not in raised.value.detail
        assert secret not in str(raised.value)
        assert raised.value.detail == "bad credential [redacted]"


async def test_the_detail_is_the_providers_message_for_either_error_shape(patched_client):
    gemini = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}
    cloudflare = {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]}
    for embedder, body, status, message in (
        (GeminiEmbedder("k"), gemini, 400, "API key not valid. Please pass a valid API key."),
        (WorkersAIEmbedder("tok", "acct"), cloudflare, 403, "Authentication error"),
    ):
        patched_client(lambda request, body=body, status=status: httpx.Response(status, json=body))
        with pytest.raises(EmbeddingRejectedError) as raised:
            await embedder.embed(["anything"])
        assert raised.value.status_code == status
        assert raised.value.detail == message


@pytest.mark.parametrize("secret", ["", "k", "short"])
async def test_a_secret_too_short_to_be_a_key_is_never_scrubbed(patched_client, secret):
    """Replacing "k" would turn "key" into "[redacted]ey"; an empty secret matches everywhere."""
    patched_client(
        lambda request: httpx.Response(
            401, json={"error": {"message": "API key not valid. Please pass a valid API key."}}
        )
    )

    with pytest.raises(EmbeddingRejectedError) as raised:
        await GeminiEmbedder(secret).embed(["anything"])

    assert raised.value.detail == "API key not valid. Please pass a valid API key."


_REAL_LENGTH_KEY = "AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY"  # 39 characters, a fake


def _body_with_the_key_straddling_the_trim(shape: str, key: str) -> httpx.Response:
    """A 401 whose text carries `key` starting 10 characters before `DETAIL_CHARS`."""
    start = DETAIL_CHARS - 10
    if shape == "non-json":
        return httpx.Response(401, text="x" * start + key)
    opening = '{"detail": "'
    return httpx.Response(401, text=opening + "x" * (start - len(opening)) + key + '"}')


@pytest.mark.parametrize("shape", ["non-json", "json-without-error"])
async def test_a_key_straddling_the_trim_leaves_no_prefix_behind(patched_client, shape):
    """Trimmed before the scrub, a key cut at character 300 would keep its first ten."""
    assert len(_REAL_LENGTH_KEY) == 39
    patched_client(lambda request: _body_with_the_key_straddling_the_trim(shape, _REAL_LENGTH_KEY))
    for embedder in (
        GeminiEmbedder(_REAL_LENGTH_KEY),
        WorkersAIEmbedder(_REAL_LENGTH_KEY, "acct"),
    ):
        with pytest.raises(EmbeddingRejectedError) as raised:
            await embedder.embed(["anything"])
        assert "[redacted]" in raised.value.detail
        assert len(raised.value.detail) <= DETAIL_CHARS
        for size in range(10, len(_REAL_LENGTH_KEY) + 1):
            assert _REAL_LENGTH_KEY[:size] not in str(raised.value)


def _vectors_for(request: httpx.Request) -> httpx.Response:
    """One vector per text asked for, in either provider's shape."""
    body = json.loads(request.content)
    if "requests" in body:
        return httpx.Response(
            200, json={"embeddings": [{"values": [1.0, 0.0]} for _ in body["requests"]]}
        )
    return httpx.Response(200, json=workers_response([[1.0, 0.0] for _ in body["text"]]))


async def test_every_4xx_but_408_and_429_is_a_refusal(patched_client, backoff_sleeps):
    """408 is the API timing out, not refusing: it stays the plain HTTP error. 429 is retried."""
    for status in [s for s in range(400, 500) if s != 429]:
        patched_client(lambda request, status=status: httpx.Response(status, json={"error": "no"}))
        for embedder in (GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")):
            expected = httpx.HTTPStatusError if status == 408 else EmbeddingRejectedError
            with pytest.raises(expected) as raised:
                await embedder.embed(["anything"])
            assert type(raised.value) is expected, status


def test_an_empty_error_list_falls_back_to_the_body():
    response = httpx.Response(400, json={"success": False, "errors": []})

    assert provider_message(response) == response.text


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_texts_past_one_batch_are_all_embedded(patched_client, backoff_sleeps, embedder):
    """BATCH_SIZE + 1 distinct texts: two requests, the second carrying the one left over."""
    sent: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(len(body.get("requests", body.get("text", []))))
        return _vectors_for(request)

    patched_client(handler)
    texts = [f"title {n}" for n in range(embedder.BATCH_SIZE + 1)]

    vectors = await embedder.embed(texts)

    assert sent == [embedder.BATCH_SIZE, 1]
    assert vectors == [[1.0, 0.0]] * len(texts)
    assert embedder.usage.embedded == len(texts)
    assert backoff_sleeps == []  # nothing waits between batches unless the API says 429


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_one_request_is_metered_once_at_its_duration(patched_client, monkeypatch, embedder):
    """A fresh meter and one request the provider takes 150.257 s to answer."""
    clock = [100.0]
    monotonic = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr("cyris.adapters.embedding.time", monotonic)

    def handler(request: httpx.Request) -> httpx.Response:
        clock[0] += 150.257
        return _vectors_for(request)

    patched_client(handler)

    await embedder.embed(["one title"])

    assert embedder.usage.requests == 1
    assert embedder.usage.api_seconds == pytest.approx(150.257, abs=1e-6)


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_a_rate_limited_batch_backs_off_exponentially(
    patched_client, backoff_sleeps, embedder
):
    """Each wait is positive and one fixed multiple, over 1, of the one before. Which multiple,
    and where it starts, is tuning."""
    patched_client(lambda request: httpx.Response(429))

    with pytest.raises(RuntimeError, match="rate-limited"):
        await embedder.embed(["anything"])

    assert len(backoff_sleeps) == MAX_RETRIES - 1
    assert all(wait > 0 for wait in backoff_sleeps)
    ratios = [
        later / earlier for earlier, later in zip(backoff_sleeps, backoff_sleeps[1:], strict=False)
    ]
    assert ratios[0] > 1
    assert all(ratio == pytest.approx(ratios[0]) for ratio in ratios)


async def test_input_tokens_add_up_across_answers(patched_client):
    patched_client(lambda request: httpx.Response(200, json=workers_response([[1.0, 0.0]], 24)))
    embedder = WorkersAIEmbedder("tok", "acct")

    for text in ("a", "b"):
        await embedder.embed([text])

    assert embedder.usage.input_tokens == 48


async def test_a_cost_metric_other_than_input_tokens_is_not_counted_as_them(patched_client):
    answer = workers_response([[1.0, 0.0]], 7)
    answer["result"]["meta"]["cost_metric_name_1"] = "output_tokens"
    patched_client(lambda request: httpx.Response(200, json=answer))
    embedder = WorkersAIEmbedder("tok", "acct")

    await embedder.embed(["a"])

    assert embedder.usage.input_tokens == 0


def _rows_by_text(rows: dict[str, list[float]], *, shape: list[int] | None = None):
    """A handler answering each text its row in `rows`, else [1, 0], in either provider's shape.

    `shape`, when given, replaces the Workers AI answer's own.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        texts = (
            [r["content"]["parts"][0]["text"] for r in body["requests"]]
            if "requests" in body
            else body["text"]
        )
        vectors = [rows.get(t, [1.0, 0.0]) for t in texts]
        if "requests" in body:
            return httpx.Response(200, json={"embeddings": [{"values": v} for v in vectors]})
        answer = workers_response(vectors)
        if shape is not None:
            answer["result"]["shape"] = shape
        return httpx.Response(200, json=answer)

    return handler


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_an_answer_whose_rows_disagree_in_length_fails_its_whole_batch(
    patched_client, embedder
):
    patched_client(_rows_by_text({"odd": [1.0, 0.0, 0.0]}))

    with pytest.raises(RuntimeError, match=r"batch 1 \(texts 0-2\).*text 1 has 3, text 0 has 2"):
        await embedder.embed(["first", "odd", "third"])

    assert embedder.usage.embedded == 0


@pytest.mark.parametrize(
    "embedder",
    [GeminiEmbedder("k"), WorkersAIEmbedder("tok", "acct")],
    ids=["gemini", "workers_ai"],
)
async def test_the_disagreeing_row_is_named_by_its_index_in_the_call(
    patched_client, backoff_sleeps, embedder
):
    texts = [f"title {n}" for n in range(embedder.BATCH_SIZE + 2)]
    patched_client(_rows_by_text({texts[-1]: [1.0, 0.0, 0.0]}))

    with pytest.raises(RuntimeError) as raised:
        await embedder.embed(texts)

    first = embedder.BATCH_SIZE
    assert f"batch 2 (texts {first}-{first + 1})" in str(raised.value)
    assert f"text {first + 1} has 3, text {first} has 2" in str(raised.value)
    assert embedder.usage.embedded == embedder.BATCH_SIZE


async def test_a_workers_ai_answer_whose_rows_do_not_match_its_shape_fails(patched_client):
    patched_client(_rows_by_text({}, shape=[2, 1024]))
    embedder = WorkersAIEmbedder("tok", "acct")

    with pytest.raises(RuntimeError, match=r"batch 1 \(texts 0-1\).*shape \[2, 1024\]"):
        await embedder.embed(["one", "two"])

    assert embedder.usage.embedded == 0


class _HeldGemini:
    """A Gemini handler that answers a one-text batch only when the test says so."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.held: dict[str, asyncio.Future[httpx.Response]] = {}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        [item] = json.loads(request.content)["requests"]
        text = item["content"]["parts"][0]["text"]
        self.sent.append(text)
        self.held[text] = asyncio.get_running_loop().create_future()
        return await self.held[text]

    def answer(self, text: str, vector: list[float]) -> None:
        self.held[text].set_result(httpx.Response(200, json={"embeddings": [{"values": vector}]}))

    def refuse(self, text: str) -> None:
        self.held[text].set_result(httpx.Response(403, json={"error": "no"}))


async def _settle() -> None:
    """Let every task run until it waits on an answer; no time passes."""
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.fixture
def held_gemini(patched_client, monkeypatch):
    """A Gemini embedder with one text per batch and three in flight, and its held handler."""
    handler = _HeldGemini()
    patched_client(handler)
    embedder = GeminiEmbedder("k")
    monkeypatch.setattr(embedder, "BATCH_SIZE", 1)
    monkeypatch.setattr(embedder, "CONCURRENCY", 3, raising=False)
    return embedder, handler


async def test_gemini_batches_overlap_up_to_the_cap_and_answer_in_input_order(held_gemini):
    embedder, api = held_gemini
    vectors = {"a": [1.0, 0.0], "b": [0.0, 1.0], "c": [-1.0, 0.0], "d": [0.0, -1.0]}
    run = asyncio.create_task(embedder.embed(["a", "b", "c", "d", "a"]))
    await _settle()

    assert api.sent == ["a", "b", "c"]

    api.answer("c", vectors["c"])
    await _settle()

    assert api.sent == ["a", "b", "c", "d"]

    for text in ("d", "b", "a"):
        api.answer(text, vectors[text])

    assert await run == [vectors[t] for t in ("a", "b", "c", "d", "a")]
    assert embedder.usage.requests == 4
    assert embedder.usage.embedded == 4


async def test_a_failed_gemini_batch_cancels_the_others_and_starts_no_more(held_gemini):
    embedder, api = held_gemini
    run = asyncio.create_task(embedder.embed(["a", "b", "c", "d", "e", "f"]))
    await _settle()
    api.answer("a", [1.0, 0.0])
    await _settle()

    api.refuse("b")
    await _settle()

    assert run.done()
    assert type(run.exception()) is EmbeddingRejectedError
    assert api.sent == ["a", "b", "c", "d"]
    assert api.held["c"].cancelled()
    assert api.held["d"].cancelled()
    assert embedder.usage.requests == 2
    assert embedder.usage.embedded == 1


async def test_an_answer_arriving_with_the_failure_starts_no_further_batch(held_gemini):
    """It resumes before the cancel reaches it, so cancelling alone would let it send "d"."""
    embedder, api = held_gemini
    run = asyncio.create_task(embedder.embed(["a", "b", "c", "d"]))
    await _settle()

    api.refuse("b")
    api.answer("a", [1.0, 0.0])
    await _settle()

    assert type(run.exception()) is EmbeddingRejectedError
    assert api.sent == ["a", "b", "c"]
    assert embedder.usage.embedded == 1
