"""Embedding adapters behind `ports.Embedder`.

Two providers, kept side by side deliberately. The 2026-08-10 evaluation found them
behaviourally identical on the whole store — same 69 suppressions, zero disagreement —
but that was one downvote class with a very wide margin, and the corpus is small. They
run in parallel so the comparison keeps accumulating on real traffic, including the two
things a one-off measurement cannot show: what each actually costs and how long it takes.

See docs/decisions/0006-embedding-thresholds-are-per-model-calibrations.md. Swapping is a
config choice, not a code change.

**Neither keeps a vector cache**, and that is a deliberate removal (2026-08-27). One
existed — whole-file JSON, 338 MB for Gemini — and it optimised a cost that stopped
existing when bge-m3 became the provider: 222 texts measured at 7.59 neurons, so a full
run of ~600 (400 seeds + 200 candidates) is ~20 against a 10,000/day free allowance.
Persisting 22 MB to skip five seconds of arithmetic is not a trade worth a storage tier.
The cache never extended a seed's life either — `vote_similarity._voted` reads seeds from
store rows, so a deleted row takes its seed with it, cached vector or not.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import httpx

from cyris.domain.similarity import normalize
from cyris.service_layer.ports import EmbeddingRejectedError

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-embedding-001"
GEMINI_API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
WORKERS_AI_MODEL = "@cf/baai/bge-m3"
WORKERS_AI_ROOT = "https://api.cloudflare.com/client/v4/accounts"

MAX_RETRIES = 5
TIMEOUT_SECONDS = 180

# A 4xx that is the API being slow or busy, not a request it refuses: retried or left
# transient, never `EmbeddingRejectedError`.
TRANSIENT_CLIENT_ERRORS = frozenset({408, 429})
# Enough of the API's own reason ("API key not valid") to read whole, short enough
# for a notification.
DETAIL_CHARS = 300
# A secret shorter than this is not a real key (Gemini keys run 39 characters, Cloudflare
# tokens 40), and replacing it would corrupt ordinary words: "k" is in "key". Such a value
# is a placeholder or a misconfiguration, so it is left unscrubbed.
MIN_SCRUBBED_SECRET_CHARS = 8


def provider_message(response: httpx.Response) -> str:
    """The provider's own words from an error body: Gemini's `error`, Cloudflare's `errors`.

    Shared with `cyris doctor`'s embedding probe, so the reader sees one text for one refusal.
    Untrimmed on purpose: the caller scrubs its secret first and trims after (`bounded_detail`),
    since a trim here could cut a quoted key in half and leave its prefix past the scrub.
    """
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        errors = body.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get("message", errors[0]))
    return response.text


def scrub_secrets(text: str, *secrets: str) -> str:
    """`text` with each of `secrets` replaced by `[redacted]`.

    A secret shorter than `MIN_SCRUBBED_SECRET_CHARS`, or empty, is skipped: it is no real
    key, and replacing it would mangle ordinary words.
    """
    for secret in secrets:
        if len(secret) >= MIN_SCRUBBED_SECRET_CHARS:
            text = text.replace(secret, "[redacted]")
    return text


def bounded_detail(text: str, *secrets: str) -> str:
    """Scrub `secrets` from `text`, then collapse whitespace and trim to `DETAIL_CHARS`.

    The order is the point: trimmed first, a key straddling the limit would lose its tail
    to the cut and keep a prefix no scrub can match.
    """
    return " ".join(scrub_secrets(text, *secrets).split())[:DETAIL_CHARS]


def _raise_for_status(response: httpx.Response, *secrets: str) -> None:
    """`response.raise_for_status()`, except a refusing 4xx raises `EmbeddingRejectedError`.

    The detail is the provider's own message, never the URL: `HTTPStatusError`'s message
    embeds it, and a Workers AI URL carries the account id. Each of `secrets` is scrubbed
    from it, since a provider is free to quote the rejected key back and the detail goes to
    notifications and the run summary. Scrubbed before it is trimmed, so a key cut in half
    by the trim cannot survive. A secret shorter than `MIN_SCRUBBED_SECRET_CHARS`, or empty,
    is not scrubbed: it is no real key, and replacing it would mangle ordinary words.
    """
    status = response.status_code
    if 400 <= status < 500 and status not in TRANSIENT_CLIENT_ERRORS:
        detail = bounded_detail(provider_message(response), *secrets)
        raise EmbeddingRejectedError(status, detail or response.reason_phrase)
    response.raise_for_status()


def _check_rows(
    provider: str, rows: list[list[float]], start: int, batch_size: int, shape: object = None
) -> None:
    """Raise unless every row of one batch's answer has one length, and `shape` when given.

    A row of another length is a malformed answer, not one odd vector: rows are paired to texts
    by position, so none of the batch's rows can be trusted. The batch is named by its number
    in the call and the texts it held, and the row by its text's index in the call.
    """
    batch = f"batch {start // batch_size + 1} (texts {start}-{start + len(rows) - 1})"
    for i, row in enumerate(rows):
        if len(row) != len(rows[0]):
            raise RuntimeError(
                f"{provider} answered rows of different lengths in {batch}: "
                f"text {start + i} has {len(row)}, text {start} has {len(rows[0])}"
            )
    if shape is not None and rows and shape != [len(rows), len(rows[0])]:
        raise RuntimeError(
            f"{provider} answered rows unlike their shape in {batch}: "
            f"shape {shape}, but {len(rows)} row(s) of {len(rows[0])}"
        )


class _Usage:
    """`ports.EmbeddingUsage` — see there for what the fields mean and why None."""

    def __init__(self) -> None:
        # Answered requests: one cancelled in flight because a sibling failed is not counted.
        self.requests = 0
        self.embedded = 0
        # Summed over requests, not elapsed time: Gemini's requests overlap, so this can
        # exceed what `embed` took. A caller who wants that times the call.
        self.api_seconds = 0.0
        self.input_tokens: int | None = None
        self.neurons: float | None = None
        # The texts embedded in a batch whose answer reported no neurons, in order: a provider
        # that reports what it charged did not say, so a meter cannot read their cost as 0.
        self.unreported: list[str] = []

    def as_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "embedded": self.embedded,
            "api_seconds": round(self.api_seconds, 2),
            "input_tokens": self.input_tokens,
            "neurons": round(self.neurons, 4) if self.neurons is not None else None,
        }


class GeminiEmbedder:
    """Embeds text via the Gemini API. 3072 dimensions, or fewer on request.

    `output_dimensions` truncates via Matryoshka: the API's 1024d vector is the first
    1024 dims of the 3072d one renormalised, at cosine 1.000000. Below 3072 the API
    returns non-unit vectors, which `normalize` fixes.
    """

    # grade A: 429s appear well before 100 per batch, on the paid tier too.
    BATCH_SIZE = 50
    # grade A: the measured figure. On 2026-12-08, 10 batches of 50 titles in flight took
    # about 2 s with no 429 (paid tier, from a developer machine). One batch at a time with
    # a 1.5 s pause between them took production 25 s for 500 titles.
    CONCURRENCY = 10

    def __init__(
        self,
        api_key: str,
        model: str = GEMINI_MODEL,
        output_dimensions: int | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._dims = output_dimensions
        self.usage = _Usage()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return a unit-length vector per input.

        Up to `CONCURRENCY` batches are in flight. The first to fail cancels the rest, no
        further batch starts, and its own exception is raised, not the group's.
        """
        unique = list(dict.fromkeys(texts))
        if not unique:
            return []
        logger.info("Embedding %d text(s)", len(unique))
        vectors: dict[str, list[float]] = {}
        pending = deque(range(0, len(unique), self.BATCH_SIZE))

        async def send_pending(http: httpx.AsyncClient) -> None:
            while pending:
                start = pending.popleft()
                batch = unique[start : start + self.BATCH_SIZE]
                try:
                    rows = await self._post_batch(http, batch, start)
                    for text, vector in zip(batch, rows, strict=True):
                        vectors[text] = normalize(vector)
                except Exception:
                    # Emptied here, not left to the group's cancel: a sibling whose answer
                    # is already in runs before that cancel lands, and would take another.
                    pending.clear()
                    raise
                self.usage.embedded += len(batch)

        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as http:
            try:
                async with asyncio.TaskGroup() as group:
                    for _ in range(self.CONCURRENCY):
                        group.create_task(send_pending(http))
            except ExceptionGroup as failed:
                # `vote_similarity` reads the exception's type, which a group would hide.
                first = failed.exceptions[0]
                raise first from first.__cause__
        return [vectors[t] for t in texts]

    async def _post_batch(
        self, http: httpx.AsyncClient, batch: list[str], start: int
    ) -> list[list[float]]:
        # The key rides in a header, never in the query string: httpx logs every
        # request URL at INFO, and `HTTPStatusError` embeds it too, so a `?key=`
        # here would print GEMINI_API_KEY into Workers Logs on every run. The
        # sibling LLM client has always used this header.
        url = f"{GEMINI_API_ROOT}/{self._model}:batchEmbedContents"
        request: dict[str, object] = {"model": f"models/{self._model}"}
        if self._dims:
            request["outputDimensionality"] = self._dims
        payload = {"requests": [{**request, "content": {"parts": [{"text": t}]}} for t in batch]}
        for attempt in range(MAX_RETRIES):
            started = time.monotonic()
            response = await http.post(url, json=payload, headers={"x-goog-api-key": self._api_key})
            self.usage.api_seconds += time.monotonic() - started
            self.usage.requests += 1
            if response.status_code == 429:
                # Exponential backoff: a full-corpus pass gets rate-limited partway
                # through, and the whole batch is lost if we give up here.
                if attempt == MAX_RETRIES - 1:
                    break  # no request follows, so a wait would be dead time
                wait = 3 * 2**attempt
                logger.warning("Embedding rate-limited, retrying in %ds", wait)
                await asyncio.sleep(wait)
                continue
            _raise_for_status(response, self._api_key)
            rows = [e["values"] for e in response.json()["embeddings"]]
            _check_rows("Gemini", rows, start, self.BATCH_SIZE)
            return rows
        raise RuntimeError(f"Embedding API rate-limited after {MAX_RETRIES} retries")


class WorkersAIEmbedder:
    """Embeds text via Workers AI `@cf/baai/bge-m3`. 1024 dimensions, already unit-length.

    Multilingual, which a corpus 62% of which is Chinese-language newswire requires — the
    English-only trap is the
    `bge-*-en-v1.5` family, not this model. Its cosines run lower than Gemini's across
    the board; the scale differs, the discrimination does not. Vote similarity's cutoff
    is relative to each run's window (ADR-0017), so the scale needs no number of its own.

    Needs a token with Workers AI → Read (`CLOUDFLARE_EMBEDDING_API_TOKEN`); the wrangler
    token carries account:read only.
    """

    # grade A: no pause: the text-embedding limit is 3000 req/min and a full-corpus pass at
    # 100 per batch never came near it.
    BATCH_SIZE = 100

    def __init__(
        self,
        api_token: str,
        account_id: str,
        model: str = WORKERS_AI_MODEL,
        *,
        root: str | None = None,
    ) -> None:
        """`root`, when given, is what each batch's `/ai/run/<model>` path goes under in place of
        the account's REST root: a hosted run's model gateway, which puts the operator's account
        and token on the call, so `account_id` is unused (ADR-0055)."""
        self._token = api_token
        self._root = root or f"{WORKERS_AI_ROOT}/{account_id}"
        self._model = model
        self.usage = _Usage()
        self.usage.input_tokens = 0
        self.usage.neurons = 0.0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return a unit-length vector per input."""
        unique = list(dict.fromkeys(texts))
        if not unique:
            return []
        logger.info("Embedding %d text(s)", len(unique))
        vectors: dict[str, list[float]] = {}
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as http:
            for start in range(0, len(unique), self.BATCH_SIZE):
                batch = unique[start : start + self.BATCH_SIZE]
                for text, vector in zip(
                    batch, await self._post_batch(http, batch, start), strict=True
                ):
                    vectors[text] = normalize(vector)
                self.usage.embedded += len(batch)
        return [vectors[t] for t in texts]

    async def _post_batch(
        self, http: httpx.AsyncClient, batch: list[str], start: int
    ) -> list[list[float]]:
        url = f"{self._root}/ai/run/{self._model}"
        for attempt in range(MAX_RETRIES):
            started = time.monotonic()
            response = await http.post(
                url,
                headers={"Authorization": f"Bearer {self._token}"},
                json={"text": batch},
            )
            self.usage.api_seconds += time.monotonic() - started
            self.usage.requests += 1
            if response.status_code == 429:
                if attempt == MAX_RETRIES - 1:
                    break  # no request follows, so a wait would be dead time
                wait = 3 * 2**attempt
                logger.warning("Workers AI rate-limited, retrying in %ds", wait)
                await asyncio.sleep(wait)
                continue
            _raise_for_status(response, self._token)
            body = response.json()
            if not body.get("success"):
                raise RuntimeError(f"Workers AI refused the request: {body.get('errors')}")
            result = body["result"]
            # Unlike Gemini, this API reports what it charged. Recorded rather than
            # estimated, which is the whole reason the cost comparison is worth logging.
            meta = result.get("meta") or {}
            if meta.get("cost_metric_name_1") == "input_tokens":
                self.usage.input_tokens = (self.usage.input_tokens or 0) + int(
                    meta.get("cost_metric_value_1") or 0
                )
            if meta.get("neurons") is None:
                self.usage.unreported.extend(batch)
            else:
                self.usage.neurons = (self.usage.neurons or 0.0) + float(meta["neurons"])
            # Checked after the cost is counted: a malformed answer was still charged.
            _check_rows("Workers AI", result["data"], start, self.BATCH_SIZE, result.get("shape"))
            return result["data"]
        raise RuntimeError(f"Workers AI rate-limited after {MAX_RETRIES} retries")
