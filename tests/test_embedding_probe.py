"""`probe_embedder`: one real embedding call, reported as a check, never raising."""

import asyncio

import httpx
import pytest

# Imported before any test patches httpx.AsyncClient: the LLM SDKs bootstrap pulls
# in subclass it at import time, and cannot subclass the patched factory.
import cyris.bootstrap  # noqa: F401
from cyris.diagnostics.doctor import probe_embedder

pytestmark = pytest.mark.integration


class Embeddings(list):
    """Every request the embedders send, answered by the handler a test installs."""

    def __init__(self) -> None:
        super().__init__()
        self.handler = lambda request: httpx.Response(500)

    def answer(self, handler) -> None:
        self.handler = handler


@pytest.fixture
def requests(monkeypatch) -> Embeddings:
    """Route the embedders' own httpx client here, as test_embedding does."""
    seen = Embeddings()
    real = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return seen.handler(request)

    def factory(*args, **kwargs):
        return real(*args, **{**kwargs, "transport": httpx.MockTransport(handle)})

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return seen


@pytest.fixture(autouse=True)
def keys(monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "sentinel-cf-token")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("GEMINI_API_KEY", "sentinel-key-123")


async def test_workers_ai_answering_is_ok_with_its_dimensions(requests) -> None:
    requests.answer(
        lambda r: httpx.Response(200, json={"success": True, "result": {"data": [[0.1, 0.2]]}})
    )

    check = await probe_embedder("workers_ai", "")

    [request] = requests
    assert request.headers["Authorization"] == "Bearer sentinel-cf-token"
    assert check.status == "ok"
    assert check.detail == "workers_ai · @cf/baai/bge-m3 answered (2 dimensions)"


async def test_a_refusal_carries_the_providers_words_and_not_the_key(requests) -> None:
    requests.answer(lambda r: httpx.Response(400, json={"error": {"message": "model not found"}}))

    check = await probe_embedder("gemini", "typo-model")

    assert len(requests) == 1
    assert check.status == "fail"
    assert check.detail == "typo-model refused: 400 model not found"
    assert "embedding model name" in check.fix


async def test_an_invalid_gemini_key_reads_as_the_providers_message_not_the_raw_body(
    requests,
) -> None:
    requests.answer(
        lambda r: httpx.Response(
            400,
            json={
                "error": {
                    "code": 400,
                    "message": "API key not valid. Please pass a valid API key.",
                    "status": "INVALID_ARGUMENT",
                }
            },
        )
    )

    check = await probe_embedder("gemini", "m")

    assert check.status == "fail"
    assert check.detail == "m refused: 400 API key not valid. Please pass a valid API key."


async def test_a_refusal_that_quotes_the_key_back_is_redacted(requests) -> None:
    requests.answer(
        lambda r: httpx.Response(
            401, json={"error": {"message": "key sentinel-key-123 is not valid"}}
        )
    )

    check = await probe_embedder("gemini", "m")

    assert check.detail == "m refused: 401 key [redacted] is not valid"
    assert "sentinel-key-123" not in check.detail


async def test_a_missing_token_fails_without_a_request(requests, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_EMBEDDING_API_TOKEN")

    check = await probe_embedder("workers_ai", "")

    assert check.status == "fail"
    assert check.detail == "CLOUDFLARE_EMBEDDING_API_TOKEN is not set"
    assert check.fix == (
        "Set CLOUDFLARE_EMBEDDING_API_TOKEN on this deployment, or save with vote similarity off."
    )
    assert requests == []


async def test_a_transport_error_is_a_failure_not_an_exception(requests) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    requests.answer(refuse)

    check = await probe_embedder("gemini", "")

    assert len(requests) == 1
    assert check.status == "fail"
    assert "sentinel-key-123" not in check.detail


async def test_a_rate_limited_embedder_fails_within_the_probe_bound(requests, monkeypatch) -> None:
    """The embedders back off on 429 for ~90 s; a Save must not wait that out."""
    monkeypatch.setattr("cyris.diagnostics.doctor.EMBEDDING_PROBE_TIMEOUT_SECONDS", 0.2)
    requests.answer(lambda r: httpx.Response(429, json={"error": {"message": "slow down"}}))

    check = await asyncio.wait_for(probe_embedder("gemini", ""), timeout=5)

    # The first backoff (3 s) outlasts the 0.2 s bound, so no retry is sent.
    assert len(requests) == 1
    assert check.status == "fail"
    assert check.detail == "gemini-embedding-001 did not answer within 0.2 s"
    assert "rate-limiting" in check.fix
    assert "save with vote similarity off" in check.fix
    assert "sentinel-key-123" not in check.detail


def test_the_probe_builds_its_embedder_the_way_a_run_does() -> None:
    """One provider switch: a probe that built its own could pass where a run fails."""
    import inspect

    from cyris.diagnostics import doctor

    source = inspect.getsource(doctor)
    assert "GeminiEmbedder(" not in source
    assert "WorkersAIEmbedder(" not in source


async def test_a_key_straddling_the_trim_in_a_5xx_body_leaves_no_prefix_behind(
    requests, monkeypatch
) -> None:
    key = "AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY"  # 39 characters, a fake
    monkeypatch.setenv("GEMINI_API_KEY", key)
    requests.answer(lambda r: httpx.Response(503, text="x" * 290 + key))

    check = await probe_embedder("gemini", "m")

    assert check.status == "fail"
    assert "[redacted]" in check.detail
    assert key[:10] not in check.detail


async def test_a_placeholder_key_is_not_redacted_out_of_ordinary_words(
    requests, monkeypatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    requests.answer(lambda r: httpx.Response(503, json={"error": {"message": "API key not valid"}}))

    check = await probe_embedder("gemini", "m")

    assert check.detail == "m refused: 503 API key not valid"


async def test_a_workers_ai_refusal_that_quotes_the_token_back_is_redacted(requests) -> None:
    """The token, not the account id beside it, is the secret the detail must not carry."""
    requests.answer(
        lambda r: httpx.Response(
            200,
            json={
                "success": False,
                "errors": [{"code": 10000, "message": "bad token sentinel-cf-token"}],
            },
        )
    )

    check = await probe_embedder("workers_ai", "")

    assert len(requests) == 1
    assert check.status == "fail"
    assert "sentinel-cf-token" not in check.detail
