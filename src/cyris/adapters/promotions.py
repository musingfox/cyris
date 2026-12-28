"""Pull promote-button clicks from the Cloudflare Worker into the local store."""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from cyris.domain.models import TopicVote
from cyris.service_layer.ports import ArticleRepository, TopicRepository

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15

# One click on a topic posts once per member URL, all at once, and the page gives up on
# a post after 10 seconds (VOTE_TIMEOUT_MS in _promote_script.html.j2), so the promote
# Worker stamps one click's posts within about 10 seconds of each other. A sync can ACK
# some of those posts before the rest land, so the next sync sees the same click again:
# a same-direction vote on the same topic within this window of a recorded one is that
# click, not a second vote. Sixty seconds leaves the 10 a wide margin; a reader voting
# the same way again within a minute means nothing new either.
ONE_CLICK_WINDOW = timedelta(seconds=60)


# grade A: the schemes a vote button can post. A page posts an article's own URL, and a newsletter
# article with no web link has only the synthetic `newsletter:<id>` one
# (`adapters/fetch/newsletter.py`); the promote Worker's `URL_SCHEMES`
# (workers/promote/src/index.js) is this list.
PROMOTE_URL_SCHEMES = frozenset({"http", "https", "newsletter"})
_WEB_SCHEMES = frozenset({"http", "https"})
# The characters no host may hold, as the URL standard's parser (the Worker's `new URL`) refuses
# them: whitespace and control characters, `%`, and the delimiters `# / ? @ \ < > [ ] ^ |`.
_NOT_IN_A_HOST = re.compile(r"[\x00-\x20\x7f%#/?@\\<>\[\]^|]")


def _encodable(value: Any) -> bool:
    """False when `value` holds a string with an unpaired surrogate, which UTF-8 cannot encode.

    The acknowledgement's JSON body would not survive one, so an entry holding it can be neither
    acknowledged nor, on the page's side, queued (`url_refusal`).
    """
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(value, list):
        return all(_encodable(v) for v in value)
    if isinstance(value, dict):
        return all(_encodable(k) and _encodable(v) for k, v in value.items())
    return True


def url_refusal(url: object) -> str | None:
    """The answer the promote Worker gives a vote's `url`, or None when it queues it.

    `missing url` for none or an empty one; `bad url` for anything but a string that parses as an
    http, https or `newsletter:` URL (`PROMOTE_URL_SCHEMES`) and holds no unpaired surrogate. The
    local server (`triage_server._handle_vote`) answers the same words, held equal by
    `workers/app/test/vote_cases.json`.
    """
    if url is None or url == "":
        return "missing url"
    if not isinstance(url, str) or not _encodable(url):
        return "bad url"
    try:
        parts = urlsplit(url)
        host = parts.hostname
        # `port` is read, not used: it raises for one that is not a number or past 65535.
        parts.port  # noqa: B018
    except ValueError:
        return "bad url"
    if parts.scheme not in PROMOTE_URL_SCHEMES:
        return "bad url"
    if parts.scheme in _WEB_SCHEMES and (not host or _NOT_IN_A_HOST.search(host)):
        return "bad url"
    return None


def digest_date_refusal(digest_date: object) -> str | None:
    """The promote Worker's answer to a vote's `digest_date`, or None: absent, null or a string."""
    if digest_date is None or (isinstance(digest_date, str) and _encodable(digest_date)):
        return None
    return "bad digest_date"


@dataclass(frozen=True)
class SyncResult:
    """How many votes a sync applied, and why their topic votes were not written."""

    votes: int
    topic_votes_failed: str = ""


class PromotedArticle(BaseModel):
    url: str
    # "up" or "down". Legacy payloads (vote-less, or "deep") are anything-but-"down",
    # so they accept.
    #
    # The "deep" half is permanent, not a transition. The deep-read button shipped
    # 2026-07-30 (e235cc0) and was dropped 2026-08-08 (6931727), and the pages
    # published in between are still served: on 2026-09-05 the live archive answered
    # with 13 deep buttons across seven pages, 2026-07-31-morning through
    # 2026-08-06-evening. A published digest is never rewritten -- the deployed site
    # is the archive of record -- so this branch can only go when those seven pages
    # do. Re-check by grepping the live pages for data-vote="deep", not by counting
    # days since the removal.
    vote: str = "up"
    digest_date: str | None = None
    ts: str | None = None
    # The Worker's KV key for this vote, which an ack deletes by; an older Worker sends none.
    key: str | None = None


@dataclass(frozen=True)
class Unreadable:
    """A queued entry `PromotedArticle` cannot hold: why, and the `url` that acknowledges it.

    `reason` names fields and error kinds, never a value, so it can be logged. `url` is the entry's
    stored `url` value as the Worker read it, since the Worker keys an entry by the sha256 of its
    `url` as text, so that value acknowledges it. None when the entry has no usable one.
    """

    reason: str
    url: Any = None
    key: str | None = None


@dataclass(frozen=True)
class Pulled:
    """What the Worker's queue held: the votes to apply, and the entries that could not be read."""

    promotions: list[PromotedArticle]
    unreadable: list[Unreadable] = field(default_factory=list)


def _unreadable(item: Any) -> Unreadable | None:
    """Why `item` is not a promotion, or None when it is one."""
    try:
        PromotedArticle.model_validate(item)
    except ValidationError as e:
        reasons = sorted(
            {f"{'.'.join(map(str, err['loc'])) or 'entry'}: {err['type']}" for err in e.errors()}
        )
        reason = ", ".join(reasons)
    else:
        if _encodable(item):
            return None
        reason = "unpaired surrogate"
    url = item.get("url") if isinstance(item, dict) else None
    key = item.get("key") if isinstance(item, dict) else None
    return Unreadable(
        reason, url if _encodable(url) else None, key if isinstance(key, str) else None
    )


def pull_promotions(worker_url: str, token: str) -> Pulled:
    """Fetch pending promotions from the Worker, each entry validated on its own.

    One entry the model cannot hold must not fail the others, or every later sync, so it comes
    back in `Pulled.unreadable` instead (`sync_promotions` acknowledges it and logs why).

    Raises:
        httpx.HTTPError: On network failure or non-2xx response.
        ValueError: If the answer is not a list.
    """
    resp = httpx.get(
        f"{worker_url}/promotions",
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    queued = resp.json()
    if not isinstance(queued, list):
        # Not a queue of entries at all, so no entry is malformed: the Worker is failing.
        raise ValueError(f"the promote Worker listed {type(queued).__name__}, not a list")
    promotions: list[PromotedArticle] = []
    unreadable: list[Unreadable] = []
    for item in queued:
        bad = _unreadable(item)
        if bad is None:
            promotions.append(PromotedArticle.model_validate(item))
        else:
            unreadable.append(bad)
    return Pulled(promotions, unreadable)


def ack_promotions(
    worker_url: str, token: str, urls: list[Any], keys: list[str] | None = None
) -> None:
    """Acknowledge processed promotions so the Worker deletes them.

    With `keys` (the Worker listed them) only those votes go, so one cast after the list stays
    queued; without, the Worker deletes everything under each url, as an older one does.

    Raises:
        httpx.HTTPError: On network failure or non-2xx response.
    """
    resp = httpx.post(
        f"{worker_url}/ack",
        json={"urls": urls, "keys": keys} if keys else {"urls": urls},
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()


def record_votes(
    store: ArticleRepository, *, accepted: list[str], rejected: list[str], at: datetime
) -> None:
    """Write votes as human decisions: state and `triaged_at` stamp in one write.

    The one way a reader's verdict reaches the store. `/labels` writes its up and
    down answers through it too, so a blind label seeds vote similarity exactly
    as a digest vote does. One write, because a run that landed between a verdict
    and its stamp replaced the verdict, and the stamp then froze the wrong state.
    """
    store.record_verdicts(accepted=accepted, rejected=rejected, at=at)


def topic_votes(
    promotions: list[PromotedArticle], topic_of: dict[str, str], now: datetime
) -> list[TopicVote]:
    """One vote per topic from its articles' votes, at the time it was clicked.

    A topic's vote group posts once per member URL, so one click arrives as several
    promotions a few milliseconds apart: the newest one's direction stands, timed by
    the first click of the agreeing run it ends, so a sync retried before its ACK
    records the same row again rather than a second vote.
    """
    by_topic: dict[str, list[tuple[datetime, int]]] = {}
    for p in promotions:
        topic = topic_of.get(p.url)
        if topic is None:
            continue
        clicked = datetime.fromisoformat(p.ts) if p.ts else now
        by_topic.setdefault(topic, []).append((clicked, -1 if p.vote == "down" else 1))
    votes = []
    for topic, clicks in by_topic.items():
        clicks.sort()
        direction = clicks[-1][1]
        # The run of agreeing clicks that ends the window: a click before the reader
        # last changed direction is not when this vote was cast.
        first = clicks[-1][0]
        for clicked, d in reversed(clicks):
            if d != direction:
                break
            first = clicked
        votes.append(TopicVote(topic_id=topic, direction=direction, clicked_at=first))
    return votes


def unrecorded(votes: list[TopicVote], recorded: list[TopicVote]) -> list[TopicVote]:
    """The votes no recorded vote already stands for (`ONE_CLICK_WINDOW`).

    A recorded vote stands for one only when the reader did not turn the other way
    between the two: up, down, up within the window is three votes, not one.
    """

    def same_click(v: TopicVote, r: TopicVote) -> bool:
        if r.topic_id != v.topic_id or r.direction != v.direction:
            return False
        if abs(r.clicked_at - v.clicked_at) > ONE_CLICK_WINDOW:
            return False
        first, last = sorted((r.clicked_at, v.clicked_at))
        return not any(
            o.topic_id == v.topic_id and o.direction != v.direction and first < o.clicked_at < last
            for o in recorded
        )

    return [v for v in votes if not any(same_click(v, r) for r in recorded)]


def apply_promotions(
    promotions: list[PromotedArticle],
    store: ArticleRepository,
    topics: TopicRepository | None = None,
    *,
    at: datetime | None = None,
) -> SyncResult:
    """Write pulled votes to the store: the one write rule, whichever queue they came from.

    Votes carry the only human-labelled signal in the pipeline, so every
    voted article gets a ``triaged_at`` stamp that tells it apart from the
    digest run's own accept/reject verdicts. A "down" vote rejects, anything
    else accepts.

    A voted URL that an issue put under a topic also writes one vote on that
    topic, at the click's time (`topic_votes`); a URL no topic holds, from an issue
    published before topics or from the raw page, is stamped and nothing more.

    Promotions whose URL is no longer in the store are logged and left to the
    caller to acknowledge anyway. A failed topic-vote write is not a failure the
    caller should hold its acknowledgement for: the stamp is the vote's record, and
    holding it would re-stamp the same URLs every run, making old votes look newest.
    It is logged and named in the result, and the topic votes of that sync are lost.

    `at` is the stamp's time, now unless the caller's own clock gives it: a sync stamps
    at the sync's time, a local server at the click's (ADR-0044).

    Returns:
        The votes applied, and why their topic votes were not written.
    """
    urls = [p.url for p in promotions]
    vote_by_url = {p.url: p.vote for p in promotions}
    found = store.get_by_urls(urls)

    missing = set(urls) - {a.url for a in found}
    for url in missing:
        logger.warning("Promoted URL not in store, acking anyway: %s", url)

    rejected = [a.url for a in found if vote_by_url[a.url] == "down"]
    accepted = [a.url for a in found if vote_by_url[a.url] != "down"]
    now = at or datetime.now(UTC)
    record_votes(store, accepted=accepted, rejected=rejected, at=now)
    failed = ""
    if topics is not None:
        # Every URL, the ones the article store no longer holds included: a topic's
        # membership outlives its articles, and the vote was on the topic.
        try:
            votes = topic_votes(promotions, topics.topics_of_urls(urls), now)
            if votes:
                topics.record_topic_votes(unrecorded(votes, topics.topic_votes()))
        except Exception as e:
            logger.error("Topic votes not written, the votes are stamped and acked: %s", e)
            failed = f"topic store failed: {type(e).__name__}: {e}"

    logger.info("Synced %d vote(s) (%d down)", len(urls), len(rejected))
    return SyncResult(len(urls), failed)


def sync_promotions(
    worker_url: str,
    token: str,
    store: ArticleRepository,
    topics: TopicRepository | None = None,
) -> SyncResult:
    """Pull votes from the promote Worker, apply them to the store (`apply_promotions`), then ACK.

    ACK happens only after the store is updated, so a failure here leaves promotions
    queued for the next run.

    An entry the Worker holds that is not a promotion (`Pulled.unreadable`) does not stop the
    others: the valid votes are applied, a warning names how many entries were skipped and why
    (never the entry), and the entry is acknowledged by its stored `url` so it does not come
    back, after the votes, like the rest. One with no usable `url` is skipped and left queued.

    Returns:
        The votes applied, and why their topic votes were not written.

    Raises:
        httpx.HTTPError: If the Worker is unreachable.
    """
    pulled = pull_promotions(worker_url, token)
    if not pulled.promotions and not pulled.unreadable:
        return SyncResult(0)

    if pulled.unreadable:
        reasons = Counter(u.reason for u in pulled.unreadable)
        kept = sum(1 for u in pulled.unreadable if u.url is None)
        logger.warning(
            "Skipped %d malformed promotion(s), %d left queued for having no usable url: %s",
            len(pulled.unreadable),
            kept,
            "; ".join(f"{reason} (x{n})" for reason, n in sorted(reasons.items())),
        )
    result = SyncResult(0)
    if pulled.promotions:
        result = apply_promotions(pulled.promotions, store, topics)
    acknowledged = [
        *(p.url for p in pulled.promotions),
        *(u.url for u in pulled.unreadable if u.url is not None),
    ]
    keys = [
        *(p.key for p in pulled.promotions if p.key),
        *(u.key for u in pulled.unreadable if u.url is not None and u.key),
    ]
    if acknowledged:
        ack_promotions(worker_url, token, acknowledged, keys)
    return result
