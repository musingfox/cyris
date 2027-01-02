"""Each issue's final DigestContent in D1, with the one render input it lacks."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from cyris.adapters.store.d1 import D1Queryable
from cyris.domain.models import DigestContent


class StoredDigest(BaseModel):
    model_config = ConfigDict(frozen=True)

    content: DigestContent
    raw_page: bool


class D1DigestStore:
    def __init__(self, client: D1Queryable) -> None:
        self._db = client

    def save(self, content: DigestContent, *, raw_page: bool) -> None:
        self._db.query(
            "INSERT OR REPLACE INTO digests (date, period, content, raw_page, saved_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                content.date,
                content.period,
                content.model_dump_json(),
                int(raw_page),
                datetime.now(UTC).isoformat(timespec="seconds"),
            ],
        )

    def load(self, date: str, period: str) -> StoredDigest | None:
        rows = self._db.query(
            "SELECT content, raw_page FROM digests WHERE date = ? AND period = ?",
            [date, period],
        ).rows
        if not rows:
            return None
        row = rows[0]
        return StoredDigest(
            content=DigestContent.model_validate_json(row["content"]),
            raw_page=bool(row["raw_page"]),
        )

    def starts_on(self, date: str) -> list[tuple[str, str]]:
        """Each issue stored for `date`, as (period, when its run started, in UTC); when it was
        saved for one stored before an issue kept its start."""
        rows = self._db.query(
            "SELECT period, strftime('%Y-%m-%dT%H:%M:%S+00:00', "
            "coalesce(json_extract(content, '$.started_at'), saved_at)) AS started_at "
            "FROM digests WHERE date = ?",
            [date],
        ).rows
        return [(row["period"], row["started_at"]) for row in rows]

    def delete(self, date: str, period: str) -> None:
        self._db.query(
            "DELETE FROM digests WHERE date = ? AND period = ?",
            [date, period],
        )

    def issues(self) -> list[tuple[str, str]]:
        """Every stored issue's (date, period), the most recently saved first."""
        rows = self._db.query(
            "SELECT date, period FROM digests ORDER BY saved_at DESC, rowid DESC"
        ).rows
        return [(row["date"], row["period"]) for row in rows]
