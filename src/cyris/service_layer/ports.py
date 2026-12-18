"""Cross-boundary Protocols for the service layer.

Only genuine IO boundaries get a Protocol here; single-implementation
components are injected directly.

Spend is part of both provider ports, in each one's own shape. `llm-compare`
and `embed-compare` exist to answer "which provider costs less", so the number
they read cannot be an undeclared attribute a second implementation is free to
omit. The two shapes stay separate because the lifetimes differ:
`LLMResponse.neurons` is what one call cost and `UsageStats.add` sums it, while
`Embedder.usage` (`EmbeddingUsage`) accumulates across the batches one `embed`
run makes. `None` is the answer for a provider that reports nothing — Gemini's
`batchEmbedContents` returns bare vectors, and `0.0` there would read as a
measured cost of nothing.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from cyris.domain.models import (
    Article,
    ArticleState,
    SourceConfig,
    StampedArticle,
    StoredArticle,
    TopicRecord,
    TopicSummary,
    TopicVote,
    UsageStats,
)
from cyris.service_layer.parse import Cause, UnusableReplyError, extract_json

logger = logging.getLogger(__name__)

# Calls `complete_json` makes in all for a reply a second call can fix (an empty or malformed one).
# grade A: a model writes a malformed object about 2 times in 242 calls (run 199, 2026-12-18) and
# the same call then parsed 240 of 242 times, so a second try nearly always fixes it and a third
# bounds the extra spend.
COMPLETE_JSON_MAX_ATTEMPTS = 3
# How much of each end of an unparseable reply the warning keeps.
_LOGGED_REPLY_EDGE = 200  # grade A: enough to see the shape of the failure, not a whole reply


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    # Cloudflare bills Workers AI in neurons and reports them per request, which is
    # better than deriving a number from published rates. None everywhere else: a
    # provider that does not bill this way has nothing to report, and a zero would
    # read as a measurement.
    neurons: float | None = None
    # Anthropic's prompt cache: tokens of `input_tokens` that were written to it, and tokens that
    # were read from it. `input_tokens` stays everything sent to the model, these two included.
    # 0 from a provider whose response has no such field.
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    # Why the text may hold no JSON, as the provider said it: the reply was cut off at the output
    # limit, or the model declined. False is "not reported", which includes a provider whose
    # response carries no such field, so it never means the reply is whole.
    truncated: bool = False
    refused: bool = False


@dataclass(frozen=True)
class NoulAnswer:
    """One Clef noul question's answer: the probability, and what it was read from."""

    noul: float
    model: str | None
    input_tokens: int | None


AskClef = Callable[[dict, str], Awaitable[NoulAnswer]]


class LLMClient(Protocol):
    """Single-turn LLM completion boundary.

    `cache_prefix` is the leading part of `prompt` that the next calls repeat character for
    character. A provider with a prompt cache may mark the end of it as a breakpoint; the model
    still reads `system` and `prompt` exactly as sent. The others ignore it.
    """

    model: str

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResponse: ...


class ArticleRepository(Protocol):
    """Persistence boundary for the article store.

    Every method a caller actually uses belongs here, not just the ones the
    digest run touches: `D1ArticleStore` satisfies this structurally, and a
    replacement that covers less used to fail at the CLI or the triage UI rather
    than at import — there is no type checker here to say otherwise.
    `tests/test_protocol_conformance.py` is where it fails now.
    """

    def save(self, articles: list[Article], now: datetime | None = None): ...

    def load_by_time_range(
        self,
        start: datetime,
        end: datetime,
        state_filter: ArticleState | None = None,
    ) -> list[StoredArticle]: ...

    def get_by_urls(self, urls: list[str]) -> list[StoredArticle]: ...

    def update_scores(
        self, url_to_score_lang: dict[str, tuple[float, str]], scan_days: int = 30
    ) -> int: ...

    def update_states(
        self, url_to_state: dict[str, tuple[ArticleState, str | None]], digest_date: str
    ) -> int: ...

    def count_by_state(self) -> dict[ArticleState, int]: ...

    def accept(self, urls: list[str]) -> int: ...

    def reject(self, urls: list[str], reason: str) -> int: ...

    def list_articles(
        self,
        state: ArticleState | list[ArticleState] | None = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = "first_seen_at",
        descending: bool = True,
    ) -> list[StoredArticle]: ...

    def list_stamped(self, state: ArticleState) -> list[StampedArticle]:
        """Every human-stamped article in a state, newest stamp first.

        The stamp is tested where the rows live, and no full text is read: unstamped
        rows are most of the table and grow with every run, and the stamped ones grow
        with every vote, while a D1 answer is capped and the container's memory is not.
        """
        ...

    def update_article_state(
        self, url: str, state: ArticleState, reason: str | None = None
    ) -> bool: ...

    def update_triage_timestamp(self, urls: list[str], triaged_at: datetime) -> int: ...

    def record_verdicts(
        self, *, accepted: list[str], rejected: list[str], at: datetime, reason: str = ...
    ) -> int: ...

    def delete_articles(
        self, state: ArticleState | list[ArticleState], older_than_days: int | None = None
    ) -> int:
        """Delete matching articles, except human-triaged ones.

        Rows with a non-null `triaged_at` are never deleted regardless of the
        filters: that stamp marks a real human decision (digest or raw-page
        vote, `cyris articles accept|reject`), and those rows are the training
        signal that seeds vote similarity. Every implementation must honor
        this exclusion — a backend that deletes stamped rows silently erodes
        the corpus.
        """
        ...


class TopicRepository(Protocol):
    """Persistence boundary for topics, their members and tags, and the votes on them.

    Beside `ArticleRepository` rather than in it: a topic is not article state, and
    the store keeps it apart from its articles, in tables of its own.
    """

    def save_topics(
        self, digest_date: str, period: str, topics: list[TopicRecord], seen_at: datetime
    ) -> int:
        """Write an issue's topics, replacing the members that issue held before and
        each written topic's tags.

        A topic left with no member in any issue and no vote is deleted with its tags.
        Returns the number of rows written.
        """
        ...

    def topics_of_urls(self, urls: list[str]) -> dict[str, str]:
        """Each URL's topic id, from the newest save that holds it; absent if none does."""
        ...

    def topics_of_stamped(self) -> dict[str, str]:
        """`topics_of_urls` for every human-stamped article, in one query."""
        ...

    def record_topic_votes(self, votes: list[TopicVote]) -> int:
        """Append votes; one with the same topic and click time is already recorded."""
        ...

    def topic_votes(self) -> list[TopicVote]:
        """Every recorded vote; one per click, so the table stays small."""
        ...

    def recent_topics(self, since: datetime, until: datetime) -> list[TopicSummary]:
        """Topics last seen in [since, until], with their tags, entity tags first, then by tag."""
        ...

    def topics_by_ids(self, ids: list[str]) -> list[TopicSummary]:
        """The named topics that are stored, with their tags in `recent_topics`'s order."""
        ...


@runtime_checkable
class FetchSource(Protocol):
    """Protocol for pluggable article fetch sources."""

    async def fetch_articles(
        self,
        after: datetime,
        before: datetime,
        sources: dict[str, SourceConfig],
    ) -> list[Article]:
        """Fetch articles within a time window, all of them.

        The run cap is not a source's to apply: `run_digest` keeps the window's
        newest N after the store, and a source cutting first loses articles unstored.

        Raise when the source cannot be read at all: `fetch_all_articles` then lists
        it in `failed_sources`, where the failed-fetch alert looks. Returning [] makes
        an outage read as a quiet window.
        """
        ...

    async def health_check(self) -> bool:
        """Check if the source is reachable."""
        ...


class ArticlePages(Protocol):
    """A run's article pages, read beside the run: what `Deps.read_pages` yields.

    Each article has one text for the whole run, its page's or its feed's, whoever asks
    and whenever: an article is settled once and every later call returns that version.
    """

    # Why the reading stopped short, once it has crashed; None otherwise. The run puts it in
    # its summary as `article_pages_error`.
    error: str | None
    # The articles a wait gave up on, which keep their feed text; the run's summary carries
    # it as `article_pages_gave_up` when it is not 0.
    gave_up: int
    # Seconds from the start until every article was settled; None until then. The run's
    # `stage_seconds["lengthen"]`.
    seconds: float | None

    async def __call__(self, articles: list[Article]) -> list[Article]:
        """`articles` in the same order and number, each on its text for this run.

        Waits on these articles' pages alone, and raises only when cancelled.
        """
        ...


class EmbeddingUsage(Protocol):
    """What one embedding provider spent, for the side-by-side log.

    `input_tokens` and `neurons` are None where the API does not report them —
    Gemini's `batchEmbedContents` returns bare vectors — rather than filled with a
    guess that would read like a measurement.
    """

    requests: int
    embedded: int
    api_seconds: float
    input_tokens: int | None
    neurons: float | None

    def as_dict(self) -> dict[str, object]: ...


class Embedder(Protocol):
    """Text-to-vector boundary, for judging articles against what was voted on."""

    # Declared because a caller reads it: `embed-compare` cannot answer "which
    # provider costs less" without it, and an implementation that omits it would
    # fail there rather than at import — `tests/test_protocol_conformance.py`
    # catches the omission first.
    usage: EmbeddingUsage

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one unit-length vector per input, in the same order."""
        ...


class EmbeddingRejectedError(Exception):
    """The embedding API refused the request with an HTTP 4xx that retrying cannot fix.

    A key that is invalid, revoked or out of scope answers 401/403 on every run until a
    person changes it, so `vote_similarity` tells the reader's channels instead of only
    recording it. 408 and 429 are not this: they are the API being slow or busy, and an
    adapter raises its own transient error for them. Anything that is not a 4xx (5xx,
    timeouts, connection errors) is not this either, and keeps being recorded only.

    `status_code` is what the grading reads; `detail` is the text a human sees.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"{status_code} {detail}".strip())
        self.status_code = status_code
        self.detail = detail


async def complete_json(
    llm: LLMClient,
    prompt: str,
    *,
    system: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    usage: UsageStats | None = None,
    cache_prefix: str | None = None,
) -> dict:
    """Call the LLM and parse a JSON object from its response, accumulating usage.

    max_tokens=None lets each adapter default to its provider's output limit —
    thinking tokens count against the cap, so callers should not guess a number.

    A reply that does not parse raises `UnusableReplyError`, which names the cause. An empty or a
    malformed reply is asked for again, up to `COMPLETE_JSON_MAX_ATTEMPTS` calls in all. A reply
    the provider reports as cut off at the output limit or as refused is not: the same prompt under
    the same limit gives the same result, and each call is paid for. Every attempt's spend is added
    to `usage`. An error from `llm.complete` propagates at once, since the adapters own the
    transport retries. `extract_json` is not made to salvage a reply: reading only its first
    object would return one topic of seven and no sign of the six it dropped.
    """
    # Passed only when there is one, so a client that does not know it is called as before.
    extra = {"cache_prefix": cache_prefix} if cache_prefix else {}
    for attempt in range(1, COMPLETE_JSON_MAX_ATTEMPTS + 1):
        response = await llm.complete(
            prompt, system=system, max_tokens=max_tokens, temperature=temperature, **extra
        )
        if usage is not None:
            usage.add(
                response.input_tokens,
                response.output_tokens,
                response.neurons,
                cache_write_tokens=response.cache_creation_input_tokens,
                cache_read_tokens=response.cache_read_input_tokens,
            )
        try:
            return extract_json(response.text)
        except ValueError as parse_error:
            cause = _unusable_cause(response)
            text = response.text
            logger.warning(
                "Reply is not a JSON object (%s, attempt %d/%d); first %d chars: %r; "
                "last %d chars: %r",
                cause,
                attempt,
                COMPLETE_JSON_MAX_ATTEMPTS,
                _LOGGED_REPLY_EDGE,
                text[:_LOGGED_REPLY_EDGE],
                _LOGGED_REPLY_EDGE,
                text[-_LOGGED_REPLY_EDGE:],
            )
            if cause in _NOT_RETRIED or attempt == COMPLETE_JSON_MAX_ATTEMPTS:
                raise UnusableReplyError(cause, attempt) from parse_error
    raise AssertionError("unreachable: the last attempt returns or raises")


# A cause a second call cannot fix: the same prompt and output limit give the same reply.
_NOT_RETRIED: frozenset[Cause] = frozenset({"refused", "truncated"})


def _unusable_cause(response: LLMResponse) -> Cause:
    """Why a reply holds no JSON object, the provider's word first."""
    if response.refused:
        return "refused"
    if response.truncated:
        return "truncated"
    if not response.text.strip():
        return "empty"
    return "malformed"
