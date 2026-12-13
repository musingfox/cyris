"""The blind-label draws in D1: the filter pool they are drawn from, and each answer.

Every draw is kept (ADR-0092): a draw adds rows and never removes an earlier one, and
each row freezes its article's title, source and content, so a draw outlives the
pruning of `stored_articles`. `/labels` shows the latest draw; the report reads all.

Outside `ArticleRepository`: a sample is not article state, and every implementation
of that Protocol would otherwise owe these reads.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from cyris.adapters.store.d1 import D1Queryable
from cyris.adapters.store.d1_store import _iso
from cyris.domain.models import ArticleState, Lane
from cyris.domain.tags import NEWS_TAG
from cyris.domain.triage import RejectReason

# The draw `/labels` shows: the latest. Earlier draws stay for the report.
_CURRENT = "drawn_at = (SELECT MAX(drawn_at) FROM blind_labels)"

# What the pipeline left a filter row in: shown, cut by a cap or suppressed, or
# discarded by the filter itself. Any other state, or a rejection the filter did
# not make, is no verdict of the filter's and stays out of the pool.
_KEPT_STATES = (ArticleState.ACCEPTED, ArticleState.PENDING)


@dataclass(frozen=True)
class PoolRow:
    url: str
    state: ArticleState
    news: bool


@dataclass(frozen=True)
class SampleRow:
    url: str
    position: int
    news: bool
    pipeline_state: ArticleState
    stratum_size: int


@dataclass(frozen=True)
class Card:
    """What the labeling page shows of one item: nothing of the pipeline's verdict."""

    url: str
    title: str
    source: str
    content: str


@dataclass(frozen=True)
class LabeledRow:
    url: str
    title: str
    news: bool
    pipeline_state: ArticleState
    stratum_size: int
    up: bool
    source: str = ""
    content: str = ""


@dataclass(frozen=True)
class Draw:
    """One draw as the report names it.

    `answered` counts every answer, a skip too; `left_out` counts its up/down rows with
    no frozen title, which `labeled` does not return.
    """

    drawn_at: str
    seed: int
    pool_since: str
    size: int
    answered: int
    left_out: int


@dataclass(frozen=True)
class Vote:
    url: str
    title: str
    up: bool


class D1BlindLabels:
    """Read the pool, keep every draw, and record each answer against the latest."""

    def __init__(self, client: D1Queryable) -> None:
        self._db = client

    def pool(self, since: datetime) -> list[PoolRow]:
        """Filter rows first seen at or after `since` that no human has stamped, by URL.

        Leaves out every URL of every earlier draw, labeled or skipped: a skip is not
        stamped on the article, so it would otherwise come back into a later pool.
        """
        kept = ", ".join("?" for _ in _KEPT_STATES)
        rows = self._db.query(
            "SELECT url, state, source_tags FROM stored_articles "
            "WHERE source_lane = ? AND first_seen_at >= ? AND triaged_at IS NULL "
            "AND url NOT IN (SELECT url FROM blind_labels) "
            f"AND (state IN ({kept}) OR (state = ? AND rejection_reason = ?)) ORDER BY url",
            [
                str(Lane.SKIM),
                # The store's own form, so the cutoff compares as `first_seen_at` is written.
                _iso(since),
                *map(str, _KEPT_STATES),
                str(ArticleState.REJECTED),
                str(RejectReason.FILTERED),
            ],
        ).rows
        return [
            PoolRow(
                url=r["url"],
                state=ArticleState(r["state"]),
                news=NEWS_TAG in json.loads(r["source_tags"] or "[]"),
            )
            for r in rows
        ]

    def add_draw(
        self, rows: list[SampleRow], *, seed: int, since: datetime, drawn_at: datetime
    ) -> None:
        """Keep `rows` as a new draw, freezing each article's title, source and content.

        Append-only: no earlier row is touched. One INSERT, its rows carried as one JSON
        parameter and joined to `stored_articles` for the frozen text, so a failure
        adds nothing and the new draw is current from that statement on, because
        readers take the latest `drawn_at`. So `drawn_at` must be later than the
        latest draw's, or the new rows would not be the ones read.
        """
        kept = self._db.query("SELECT MAX(drawn_at) AS at FROM blind_labels").rows[0]["at"]
        if kept is not None and _iso(drawn_at) <= kept:
            raise ValueError(f"a new draw must be later than the latest one, drawn at {kept}")
        payload = json.dumps(
            [
                {
                    "url": r.url,
                    "position": r.position,
                    "news": int(r.news),
                    "pipeline_state": str(r.pipeline_state),
                    "stratum_size": r.stratum_size,
                }
                for r in rows
            ]
        )
        self._db.query(
            "INSERT INTO blind_labels (url, position, news, pipeline_state, stratum_size, "
            "seed, pool_since, drawn_at, title, source_name, content) "
            "SELECT json_extract(j.value, '$.url'), json_extract(j.value, '$.position'), "
            "json_extract(j.value, '$.news'), json_extract(j.value, '$.pipeline_state'), "
            "json_extract(j.value, '$.stratum_size'), ?, ?, ?, a.title, a.source_name, a.content "
            "FROM json_each(?) j "
            "LEFT JOIN stored_articles a ON a.url = json_extract(j.value, '$.url')",
            [seed, _iso(since), _iso(drawn_at), payload],
        )

    def draws(self) -> list[Draw]:
        """Every draw, oldest first."""
        rows = self._db.query(
            "SELECT drawn_at, seed, pool_since, COUNT(*) AS size, "
            "COUNT(label) AS answered, "
            "COALESCE(SUM(label IN ('up', 'down') AND title IS NULL), 0) AS left_out "
            "FROM blind_labels GROUP BY drawn_at, seed, pool_since ORDER BY drawn_at"
        ).rows
        return [
            Draw(
                drawn_at=r["drawn_at"],
                seed=r["seed"],
                pool_since=r["pool_since"],
                size=r["size"],
                answered=r["answered"],
                left_out=r["left_out"],
            )
            for r in rows
        ]

    def drawn(self) -> tuple[int, str] | None:
        """The latest draw's seed and pool cutoff, or None before any draw."""
        rows = self._db.query(
            f"SELECT seed, pool_since FROM blind_labels WHERE {_CURRENT} LIMIT 1"
        ).rows
        return (rows[0]["seed"], rows[0]["pool_since"]) if rows else None

    def progress(self) -> tuple[int, int]:
        """The latest draw's (answered, total), a skip counting as answered."""
        row = self._db.query(
            f"SELECT COUNT(label) AS answered, COUNT(*) AS total FROM blind_labels WHERE {_CURRENT}"
        ).rows[0]
        return row["answered"], row["total"]

    def next_card(self) -> Card | None:
        """The latest draw's first open item; one with no frozen title is passed over."""
        rows = self._db.query(
            "SELECT url, title, source_name, content FROM blind_labels "
            f"WHERE label IS NULL AND title IS NOT NULL AND {_CURRENT} ORDER BY position LIMIT 1"
        ).rows
        if not rows:
            return None
        r = rows[0]
        return Card(url=r["url"], title=r["title"], source=r["source_name"], content=r["content"])

    def record(self, url: str, label: str, at: datetime) -> bool:
        """Answer one open item; False when it is not in the sample or already answered."""
        return (
            self._db.query(
                "UPDATE blind_labels SET label = ?, labeled_at = ? "
                f"WHERE url = ? AND label IS NULL AND {_CURRENT}",
                [label, _iso(at), url],
            ).changes
            > 0
        )

    def release(self, url: str, label: str, at: datetime) -> bool:
        """Undo the answer `record(url, label, at)` kept, and no other; False when it is gone."""
        return (
            self._db.query(
                "UPDATE blind_labels SET label = NULL, labeled_at = NULL "
                f"WHERE url = ? AND label = ? AND labeled_at = ? AND {_CURRENT}",
                [url, label, _iso(at)],
            ).changes
            > 0
        )

    def labeled(self, drawn_at: str | None = None) -> list[LabeledRow]:
        """Items of one draw answered up or down, in sample order; skips are not labels.

        The latest draw by default. Read from the frozen columns, so a pruned article
        changes nothing; a row with no frozen title is left out (`Draw.left_out`).
        """
        rows = self._db.query(
            "SELECT url, title, source_name, content, news, pipeline_state, stratum_size, label "
            "FROM blind_labels WHERE label IN ('up', 'down') AND title IS NOT NULL "
            f"AND {'drawn_at = ?' if drawn_at else _CURRENT} ORDER BY position",
            [drawn_at] if drawn_at else [],
        ).rows
        return [
            LabeledRow(
                url=r["url"],
                title=r["title"],
                news=bool(r["news"]),
                pipeline_state=ArticleState(r["pipeline_state"]),
                stratum_size=r["stratum_size"],
                up=r["label"] == "up",
                source=r["source_name"],
                content=r["content"],
            )
            for r in rows
        ]

    def human_votes(self, before: datetime) -> list[Vote]:
        """Human-stamped verdicts before `before`, outside every draw, so no label seeds a score.

        `before` is a draw's `drawn_at`: what the reader had judged when it was drawn.
        Left out by URL rather than by who stamped it, over all draws: a digest vote
        that landed on a sampled article between a draw and its label is excluded too.
        """
        rows = self._db.query(
            "SELECT url, title, state FROM stored_articles "
            "WHERE triaged_at IS NOT NULL AND triaged_at < ? AND state IN (?, ?) "
            "AND url NOT IN (SELECT url FROM blind_labels)",
            [_iso(before), str(ArticleState.ACCEPTED), str(ArticleState.REJECTED)],
        ).rows
        return [
            Vote(url=r["url"], title=r["title"], up=r["state"] == str(ArticleState.ACCEPTED))
            for r in rows
        ]
