"""Topics, their members and tags, and the votes on them, in D1."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from cyris.adapters.store.d1 import D1Queryable, chunk_rows
from cyris.domain.models import TopicRecord, TopicSummary, TopicTag, TopicVote

# A list as one bound JSON array, so no list is chunked against D1's 100 parameters.
_IN_LIST = "IN (SELECT value FROM json_each(?))"


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _newest_topics(rows: list[dict]) -> dict[str, str]:
    """Each URL's topic among its membership rows: the one seen last."""
    found: dict[str, tuple[str, str]] = {}
    for row in rows:
        url = row["article_url"]
        if url not in found or row["seen_at"] > found[url][0]:
            found[url] = (row["seen_at"], row["topic_id"])
    return {url: topic for url, (_, topic) in found.items()}


class D1TopicStore:
    """TopicRepository over Cloudflare D1."""

    def __init__(self, client: D1Queryable) -> None:
        self._db = client

    def save_topics(
        self, digest_date: str, period: str, topics: list[TopicRecord], seen_at: datetime
    ) -> int:
        """Insert first, then delete what this save did not write, as `D1StoryStore` does.

        One batch, which the hosted gateway runs one statement at a time, so a failure
        part-way there leaves the union of the old and new rows rather than an issue with
        no topics. Every statement leaves the same rows run twice, as a retried batch runs them.
        """
        stamp = _iso(seen_at)
        topic_rows = [[t.id, t.name, stamp, stamp] for t in topics]
        member_rows = [[t.id, url, digest_date, period, stamp] for t in topics for url in t.urls]
        tag_rows = [[t.id, tag.tag, str(tag.kind), stamp] for t in topics for tag in t.tags]

        writes = (
            [
                (
                    "INSERT INTO topics (id, name, first_seen, last_seen) VALUES "
                    + ", ".join("(?, ?, ?, ?)" for _ in chunk)
                    + " ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
                    "last_seen = max(topics.last_seen, excluded.last_seen)",
                    [v for row in chunk for v in row],
                )
                for chunk in chunk_rows(topic_rows, 4)
            ]
            + [
                (
                    "INSERT OR REPLACE INTO topic_members "
                    "(topic_id, article_url, digest_date, period, seen_at) VALUES "
                    + ", ".join("(?, ?, ?, ?, ?)" for _ in chunk),
                    [v for row in chunk for v in row],
                )
                for chunk in chunk_rows(member_rows, 5)
            ]
            + [
                (
                    "INSERT OR REPLACE INTO topic_tags (topic_id, tag, kind, seen_at) VALUES "
                    + ", ".join("(?, ?, ?, ?)" for _ in chunk),
                    [v for row in chunk for v in row],
                )
                for chunk in chunk_rows(tag_rows, 4)
            ]
        )
        orphan = (
            "SELECT id FROM topics WHERE id NOT IN (SELECT topic_id FROM topic_members) "
            "AND id NOT IN (SELECT topic_id FROM topic_votes)"
        )
        cleanup = [
            (
                "DELETE FROM topic_members WHERE digest_date = ? AND period = ? AND seen_at <> ?",
                [digest_date, period, stamp],
            ),
            (
                "DELETE FROM topic_tags WHERE seen_at <> ? AND topic_id IN (SELECT topic_id "
                "FROM topic_members WHERE digest_date = ? AND period = ? AND seen_at = ?)",
                [stamp, digest_date, period, stamp],
            ),
            (f"DELETE FROM topic_tags WHERE topic_id IN ({orphan})", []),
            (f"DELETE FROM topics WHERE id IN ({orphan})", []),
        ]
        results = self._db.batch(writes + cleanup)
        return sum(result.changes for result in results[: len(writes)])

    def topics_of_urls(self, urls: list[str]) -> dict[str, str]:
        if not urls:
            return {}
        sql = (
            f"SELECT article_url, topic_id, seen_at FROM topic_members WHERE article_url {_IN_LIST}"
        )
        return _newest_topics(self._db.query(sql, [json.dumps(urls)]).rows)

    def topics_of_stamped(self) -> dict[str, str]:
        # A join, not the URLs bound back: no parameter or string limit grows with the votes.
        sql = (
            "SELECT m.article_url, m.topic_id, m.seen_at FROM topic_members m "
            "JOIN stored_articles a ON a.url = m.article_url WHERE a.triaged_at IS NOT NULL"
        )
        return _newest_topics(self._db.query(sql).rows)

    def record_topic_votes(self, votes: list[TopicVote]) -> int:
        rows = [[v.topic_id, v.direction, _iso(v.clicked_at)] for v in votes]
        written = 0
        for chunk in chunk_rows(rows, 3):
            sql = (
                "INSERT OR IGNORE INTO topic_votes (topic_id, direction, clicked_at) VALUES "
                + ", ".join("(?, ?, ?)" for _ in chunk)
            )
            written += self._db.query(sql, [v for row in chunk for v in row]).changes
        return written

    def topic_votes(self) -> list[TopicVote]:
        rows = self._db.query("SELECT topic_id, direction, clicked_at FROM topic_votes").rows
        return [TopicVote.model_validate(r) for r in rows]

    def recent_topics(self, since: datetime, until: datetime) -> list[TopicSummary]:
        rows = self._db.query(
            "SELECT id, name, last_seen FROM topics WHERE last_seen >= ? AND last_seen <= ? "
            "ORDER BY last_seen, id",
            [_iso(since), _iso(until)],
        ).rows
        return self._with_tags(rows)

    def topics_by_ids(self, ids: list[str]) -> list[TopicSummary]:
        if not ids:
            return []
        sql = f"SELECT id, name, last_seen FROM topics WHERE id {_IN_LIST}"
        return self._with_tags(self._db.query(sql, [json.dumps(ids)]).rows)

    def _with_tags(self, rows: list[dict]) -> list[TopicSummary]:
        tags: dict[str, list[TopicTag]] = {}
        if rows:
            # Entity tags first: they alone carry preference, so a save's cut at
            # MAX_TOPIC_TAGS drops a stored domain or region tag before them.
            sql = (
                f"SELECT topic_id, tag, kind FROM topic_tags WHERE topic_id {_IN_LIST} "
                "ORDER BY CASE kind WHEN 'entity' THEN 0 ELSE 1 END, tag"
            )
            for r in self._db.query(sql, [json.dumps([r["id"] for r in rows])]).rows:
                tags.setdefault(r["topic_id"], []).append(TopicTag(tag=r["tag"], kind=r["kind"]))
        return [
            TopicSummary(
                id=r["id"], name=r["name"], last_seen=r["last_seen"], tags=tags.get(r["id"], [])
            )
            for r in rows
        ]
