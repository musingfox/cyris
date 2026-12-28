"""Core data models for Cyris digest pipeline."""

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

NO_LLM_MODEL = "none"

NEWSLETTER_SOURCE_TYPE = "newsletter"
# What a fetcher reads a source as: a feed by its URL, or mail by its sender.
SourceType = Literal["rss", "newsletter"]
# A source cyris made on its own, from mail no source matched, waits for the reader's decision:
# "new" until the reader keeps it ("kept") or stops it ("declined"). A kept source reads as an
# ordinary one everywhere; its review is what keeps `cyris sources push` from dropping its row.
SOURCE_REVIEW_NEW = "new"
SOURCE_REVIEW_DECLINED = "declined"
SOURCE_REVIEW_KEPT = "kept"
SourceReview = Literal["new", "declined", "kept"]
# A reader's decision on a newsletter source, as the review it leaves, from whatever state it is
# in: kept and restored are "kept". workers/app/test/source_review_cases.json holds every door
# that takes one to the same answers (ADR-0050).
SOURCE_DECISIONS: dict[str, SourceReview] = {
    "keep": SOURCE_REVIEW_KEPT,
    "stop": SOURCE_REVIEW_DECLINED,
    "restore": SOURCE_REVIEW_KEPT,
}


class Lane(StrEnum):
    """Content processing lane determining filtering depth."""

    SKIM = "skim"
    READ = "read"
    FOLLOW = "follow"  # followed groups/newsletters: passthrough, never scored/filtered/summarized


# The tier spellings the lane replaced. Accepted on read only, so a partition or D1
# row written before the rename still loads; nothing writes them again.
LEGACY_LANE_NAMES: dict[str, Lane] = {
    "filter": Lane.SKIM,
    "summarize": Lane.READ,
    "fan": Lane.FOLLOW,
}


class SourceConfig(BaseModel):
    """Configuration for a single content source."""

    name: str
    url: str | None = None
    type: SourceType = "rss"
    lane: Lane = Lane.SKIM
    tags: list[str] = Field(default_factory=list)
    language: str = "auto"
    email_match: str | None = None
    # Where this source publishes. Its host is what makes "the sender's own domain"
    # knowable instead of guessed from link statistics.
    homepage: str | None = None
    # None for a source a reader added, "kept" for one kept or restored. A stopped source keeps
    # its row as "declined" rather than losing it: the row is what the sender's next mail
    # matches, so it is acked unread instead of making the same source again, and no other table
    # records it.
    review: SourceReview | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_tier(cls, data: Any) -> Any:
        if isinstance(data, dict) and "tier" in data:
            moves = ", ".join(f"{old} -> {new}" for old, new in LEGACY_LANE_NAMES.items())
            raise ValueError(f"`tier` is renamed to `lane`; write the lane instead ({moves})")
        return data

    @property
    def fetchable(self) -> bool:
        """Whether a fetcher reads this source: a feed by its URL, mail by its sender."""
        if self.type == "rss":
            return bool(self.url and self.url.strip())
        if self.type == NEWSLETTER_SOURCE_TYPE:
            return bool(self.email_match and self.email_match.strip())
        return False


_Filled = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TrackedTopic(BaseModel):
    """A subject the reader follows: one sentence of theirs, compared with every title.

    The threshold is a cosine on `model`'s scale, set by the reader for this one
    sentence, so it carries the model it was set for. A run embedding with any
    other model skips the topic rather than judge one model's cosines by
    another's number (docs/decisions/0006-embedding-thresholds-are-per-model-calibrations.md).
    """

    name: _Filled
    description: _Filled
    threshold: float = Field(gt=0.0, le=1.0)
    model: _Filled


class Article(BaseModel):
    """A fetched article ready for processing."""

    id: int | str
    title: str
    url: str
    content: str
    author: str | None = None
    published_at: datetime
    source_name: str
    source_lane: Lane
    source_tags: list[str] = Field(default_factory=list)
    ref_urls: list[str] = Field(default_factory=list)
    # The picture the article's feed names for it; a newsletter issue has none.
    image_url: str | None = None
    # Not persisted: only the store's save needs it, to tell a newsletter issue's
    # repeated link apart from an ordinary duplicate URL.
    source_type: str = "rss"


class DigestItem(BaseModel):
    """A single item in the digest output."""

    title: str
    summary: str
    sources: list[str]
    urls: list[str]
    score: float | None = None
    ref_urls: list[str] = Field(default_factory=list)
    # True when the summary is the article's own text, set by the excerpt fallback that
    # wrote it: it is untranslated, so the page cannot tag it with the output language. The
    # title is the article's own too, unless the summarizer gave a translated headline.
    passed_through: bool = False
    # Shown on its card or row: on a read-lane item the tags scoring gave the article this
    # run, none if it was scored in an earlier run; on a headline its topic's tags.
    tags: list[str] = Field(default_factory=list)
    # A pebble's story image, or a news cluster member's picture its sand block may show:
    # its article's feed picture, unless the issue shows that picture is the source's
    # default (`domain.story_images`).
    image_url: str | None = None

    @property
    def link(self) -> str | None:
        """First clickable link, or None. Synthetic store URLs (newsletter:<id>) are dead."""
        return next(
            (u for u in (*self.ref_urls, *self.urls) if u.startswith(("http://", "https://"))),
            None,
        )


class DigestSection(BaseModel):
    """A thematic section containing multiple digest items."""

    heading: str
    description: str | None = None
    items: list[DigestItem] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    # One summary the LLM wrote for the whole section, beside each item's own: a read-lane
    # group's, printed only when the group is the Top story, and a news cluster's sand line
    # (`service_layer.sand_lines`), None when the call wrote it none.
    summary: str | None = None
    # Persistent story id ("{date}-{period}-{n}", same shape as StoryRecord.id) for
    # news clusters; None everywhere else and on digests rendered before stories.
    story_id: str | None = None
    # A news cluster's articles, one item each, beside the one merged item in `items`
    # that carries the cluster's vote. Empty everywhere else and on clusters stored
    # before it, whose members are only the merged item's URLs.
    members: list[DigestItem] = Field(default_factory=list)


# USD per million tokens, (input, output), keyed by the exact model id the
# adapter reports. Read off each vendor's own pricing page on 2026-08-25; claude-haiku-5-5,
# gpt-6-luna and gemini-3.5-flash-lite on 2026-11-12.
# Only models this repo actually runs are here on purpose: a miss returns None,
# which is the one behaviour that cannot repeat the bug this table replaced.
# Workers AI is deliberately absent — it bills in neurons rather than tokens,
# and `LLMResponse.neurons` is the receipt for that, summed onto `UsageStats`.
# grade A: list prices of the models this repo runs, which a hosted tenant's spend is metered at
# (ADR-0038).
_PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100k tokens; 0.50/2.50 above that
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "gemini-3.8-flash": (0.75, 3.75),  # promotional, read 2026-09-17; repriced, see below
    "gemini-3.7-flash": (0.75, 3.75),  # promotional; repriced, see below
    "gemini-3.6-flash": (0.75, 3.75),  # same, and same expiry
    "gemini-3.5-flash-lite": (0.30, 2.50),  # paid tier, read 2026-11-12, again 2026-12-24
    "gemini-2.5-flash": (0.30, 2.50),
    "gpt-6-luna": (0.10, 0.50),  # prompts over 272K tokens bill at 2x input and 1.5x output
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.6-terra": (2.00, 12.00),
}

# A model whose rate changes on a date: model id -> (first UTC day of the new rate, (input, output))
# in the unit of the table above. The three promotional Gemini rates above end on 2027-01-01 and
# bill 1.50 input and 7.50 output from then on (the figures this table's comment held before it
# moved here; not re-read from the vendor).
# WHY UTC: the day is cut at 00:00 UTC, the coordinator's assumption, not a vendor-stated zone;
# it is a one-line change in `_today_utc` if the vendor cuts over in another zone.
# grade A: the vendor's published repricing, which the run's spend is metered at (ADR-0038).
_PRICE_CHANGES_PER_MTOK: dict[str, tuple[date, tuple[float, float]]] = {
    "gemini-3.8-flash": (date(2027, 1, 1), (1.50, 7.50)),
    "gemini-3.7-flash": (date(2027, 1, 1), (1.50, 7.50)),
    "gemini-3.6-flash": (date(2027, 1, 1), (1.50, 7.50)),
}


def _today_utc() -> date:
    """Today's UTC date; a module attribute, so a test swaps it the way it swaps stage_clock."""
    return datetime.now(UTC).date()


def _rate(model: str, today: date) -> tuple[float, float] | None:
    """The (input, output) rate of `model` on the UTC day `today`, or None when unpriced."""
    # AI Gateway names a model `author/model`, and bills it at the author's rate.
    for name in (model, model.rpartition("/")[2]):
        price = _PRICES_PER_MTOK.get(name)
        if price is None:
            continue
        change = _PRICE_CHANGES_PER_MTOK.get(name)
        return change[1] if change and today >= change[0] else price
    return None


# What Anthropic bills a token of its prompt cache at, as a multiple of the model's input rate: a
# write (the 5-minute lifetime, the only one this repo asks for) and a read. Read off the prompt
# caching page on 2026-12-08. The page gives a read 0.1 for every model in the table above, and
# less for newer ones (0.05 for Opus 5.5 and Sonnet 5.5, 0.025 for Fable 5.1 and 5.2): a model with
# such a rate needs its own multiplier here before it is added to the table.
# grade A: Anthropic's published cache rates, which the run's spend is metered at (ADR-0038).
CACHE_WRITE_INPUT_MULTIPLIER = 1.25
CACHE_READ_INPUT_MULTIPLIER = 0.1


class UsageStats(BaseModel):
    """LLM API usage statistics for a digest run."""

    # Everything sent to the model, the cache's tokens below included.
    input_tokens: int = 0
    output_tokens: int = 0
    # The part of `input_tokens` Anthropic wrote to its prompt cache, and the part it read from it.
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    api_calls: int = 0
    model: str = ""
    # Cloudflare's own billing unit, summed from the responses that reported one.
    # None means no call reported neurons, which is every provider but Workers AI.
    neurons: float | None = None
    # A step went on without the LLM's answer, because no client was built or its
    # call failed: filter or summarize put plain excerpts in its place, or scoring
    # left articles unscored. Provider none sets it too.
    fell_back_to_excerpts: bool = False

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def estimated_cost(self) -> float | None:
        """USD for this run at today's (UTC) rates; see `estimated_cost_on`."""
        return self.estimated_cost_on(_today_utc())

    def estimated_cost_on(self, today: date) -> float | None:
        """USD for this run at the rates in force on the UTC day `today`, or None when this
        model's rate card is not known here.

        None is an answer, not a gap. The old version applied Sonnet's $3/$15 to
        whatever had run, so a Gemini digest reported four times its real cost
        and nothing in the output said which vendor the number came from. An
        unpriced model now prints no number at all rather than borrowing one.
        """
        price = _rate(self.model, today)
        if price is None:
            return None
        input_price, output_price = price
        # The cache's tokens are inside `input_tokens` and billed at their own multiple of the rate.
        plain = max(self.input_tokens - self.cache_write_tokens - self.cache_read_tokens, 0)
        input_cost = (
            plain
            + self.cache_write_tokens * CACHE_WRITE_INPUT_MULTIPLIER
            + self.cache_read_tokens * CACHE_READ_INPUT_MULTIPLIER
        ) * input_price
        return (input_cost + self.output_tokens * output_price) / 1_000_000

    def add(
        self,
        input_tokens: int,
        output_tokens: int,
        neurons: float | None = None,
        *,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> None:
        """Account for one response. `api_calls` counts this as a single call.

        `input_tokens` is all of the input; the cache's tokens are the part of it that were written
        to the prompt cache and read from it.
        """
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_write_tokens += cache_write_tokens
        self.cache_read_tokens += cache_read_tokens
        self.api_calls += 1
        if neurons is not None:
            self.neurons = (self.neurons or 0.0) + neurons

    def merge(self, other: "UsageStats") -> None:
        """Fold an already-accumulated total into this one.

        Not `add`: that one is per response, so it both counts a single call and
        cannot be told how many neurons a *stage* spent. Every aggregation hop
        used it anyway, which cost the run its neurons entirely — the number the
        provider is chosen on — and collapsed a whole scoring stage into one
        `api_calls`.
        """
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.api_calls += other.api_calls
        if other.neurons is not None:
            self.neurons = (self.neurons or 0.0) + other.neurons
        self.fell_back_to_excerpts |= other.fell_back_to_excerpts


def is_degraded_run(usage: UsageStats, *, chooses_no_llm: bool, ai_paused: bool = False) -> bool:
    """Whether a run that wanted an LLM put plain excerpts in its place.

    A run whose AI the tenant's allowance paused (`ai_paused`) is not one: the plain list is the
    allowance's doing, not a fault in the provider, and its page and log say so instead.

    The provider is the caller's to say: a key that is missing builds no client, so
    that run's usage looks exactly like provider none's, and only the configuration
    tells the two apart. Zero input tokens is not the test: a configured LLM with
    nothing to do this run spends none and is healthy.
    """
    return not chooses_no_llm and not ai_paused and usage.fell_back_to_excerpts


# Why a hosted run may call no model (`DigestContent.ai_paused`): its month's allowance is spent,
# or the operator set it to 0. Each has its own notice on the page, since only the first comes
# back when the month turns.
AI_SPENT = "spent"
AI_OFF = "off"


class DigestContent(BaseModel):
    """Complete digest content ready for rendering."""

    date: str
    period: str
    # When the run that made the issue started, at the offset of `general.timezone` then: what a
    # reader knows the issue by. None on an issue stored before it was kept.
    started_at: datetime | None = None
    sources_processed: int
    articles_received: int
    articles_included: int
    usage: UsageStats = Field(default_factory=UsageStats)
    featured_articles: list[DigestSection] = Field(default_factory=list)
    news_clusters: list[DigestSection] = Field(default_factory=list)
    thematic_summaries: list[DigestSection] = Field(default_factory=list)
    attention_sections: list[DigestSection] = Field(default_factory=list)
    filtered_headlines: list[DigestItem] = Field(default_factory=list)
    fan_sections: list[DigestSection] = Field(default_factory=list)
    # One section per tracked topic with a hit this run, headed by the topic's name.
    # Outside the issue's cap and its article count: a hit changes no article's state.
    tracked_topics: list[DigestSection] = Field(default_factory=list)
    # Why a hosted run called no model: `spent` or `off` (ADR-0038). Stored with the issue, so a
    # re-render or a republish says the allowance did it, not the provider. None otherwise.
    ai_paused: str | None = None
    triage_pending_count: int | None = None
    dead_link_count: int | None = None
    synthetic_url_count: int | None = None
    output_language: str = ""


class ArticleState(StrEnum):
    """Article lifecycle state in persistent storage."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    AWAITING_TRIAGE = "awaiting_triage"


class StampedArticle(BaseModel):
    """What a vote pass reads of a human-stamped article: never its full text."""

    url: str
    title: str


class StoredArticle(BaseModel):
    """Persistent article with lifecycle state. Wraps Article data."""

    url: str  # primary key for dedup
    original_id: int | str
    title: str
    content: str
    author: str | None = None
    published_at: datetime
    source_name: str
    source_lane: Lane
    source_tags: list[str] = Field(default_factory=list)
    ref_urls: list[str] = Field(default_factory=list)
    image_url: str | None = None

    state: ArticleState = ArticleState.PENDING
    first_seen_at: datetime
    digest_date: str | None = None
    rejection_reason: str | None = None
    score: float | None = None
    language: str | None = None
    triaged_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_lane(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "source_tier" in data:  # legacy-tier
            data["source_lane"] = data.pop("source_tier")  # legacy-tier
        lane = data.get("source_lane")
        if isinstance(lane, str):
            data["source_lane"] = LEGACY_LANE_NAMES.get(lane, lane)
        return data

    @classmethod
    def from_article(cls, article: Article, first_seen_at: datetime) -> "StoredArticle":
        """Create StoredArticle from Article with default state."""
        return cls(
            url=article.url,
            original_id=article.id,
            title=article.title,
            content=article.content,
            author=article.author,
            published_at=article.published_at,
            source_name=article.source_name,
            source_lane=article.source_lane,
            source_tags=article.source_tags,
            ref_urls=article.ref_urls,
            image_url=article.image_url,
            first_seen_at=first_seen_at,
        )

    def to_article(self) -> Article:
        """Reconstruct Article from stored data."""
        return Article(
            id=self.original_id,
            title=self.title,
            url=self.url,
            content=self.content,
            author=self.author,
            published_at=self.published_at,
            source_name=self.source_name,
            source_lane=self.source_lane,
            source_tags=self.source_tags,
            ref_urls=self.ref_urls,
            image_url=self.image_url,
        )


class SaveResult(BaseModel):
    """Result of saving articles to store."""

    saved_count: int
    skipped_count: int


class StoryRecord(BaseModel):
    """A sand block's full membership, keyed for one digest window.

    Deliberately carries no tags: the normalized ones already live on its topic
    (`topic_tags`), and a second home for raw LLM strings would drift.
    """

    id: str  # "{digest_date}-{period}-{urlhash}", content-derived from the member URLs
    heading: str
    urls: list[str]


class TopicKind(StrEnum):
    """What a topic tag names. Only an entity tag carries vote preference (ADR-0023)."""

    ENTITY = "entity"
    DOMAIN = "domain"
    REGION = "region"


class TopicTag(BaseModel):
    tag: str  # normalized, `domain.tags.normalize_tag`
    kind: TopicKind


class TopicRecord(BaseModel):
    """One topic of an issue: the articles it holds here, and its tags."""

    id: str
    name: str
    urls: list[str]
    tags: list[TopicTag] = Field(default_factory=list)


class TopicSummary(BaseModel):
    """A stored topic as a later issue reads it: its name, when it was last seen, its tags."""

    id: str
    name: str
    last_seen: datetime
    tags: list[TopicTag] = Field(default_factory=list)


class TopicVote(BaseModel):
    """A reader's vote on a topic, at the time they clicked."""

    topic_id: str
    direction: Literal[1, -1]
    clicked_at: datetime


class ProcessResult(BaseModel):
    """Result of processing articles through lane-based pipeline."""

    content: DigestContent
    accepted_urls: list[str]
    rejected_urls: list[str]
    story_records: list[StoryRecord] = Field(default_factory=list)
    topics: list[TopicRecord] = Field(default_factory=list)
    # Features and news positions the vote preference changed; None when none was given.
    preference_moves: dict[str, int] | None = None
    # The sand line call's receipt: its topics, the lines it wrote and its spend; None when
    # it made no call.
    sand_lines: dict | None = None


class TriageFeedbackData(BaseModel):
    """Triage feedback extracted from article store."""

    accepted_articles: list[StoredArticle]
    rejected_articles: list[StoredArticle]
    date_range_start: str  # ISO format
    date_range_end: str  # ISO format

    @property
    def accepted_count(self) -> int:
        return len(self.accepted_articles)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected_articles)
