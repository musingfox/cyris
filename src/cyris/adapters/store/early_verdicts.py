"""The early pass's verdicts in D1, for the run of the issue they were taken for."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import TypeAdapter

from cyris.adapters.store.d1 import D1Queryable
from cyris.domain.models import UsageStats
from cyris.service_layer.prefilter import EarlyPass, EarlyVerdict

_VERDICTS = TypeAdapter(dict[str, EarlyVerdict])


class D1EarlyVerdicts:
    """`fingerprint` names what this process's verdicts depend on beside the articles; a pass saved
    under another one loads as stale, without its verdicts."""

    def __init__(self, client: D1Queryable, fingerprint: str) -> None:
        self._db = client
        self._fingerprint = fingerprint

    def save(self, date: str, period: str, early: EarlyPass) -> None:
        """Keep `early` as the one pass stored: the last issue's is of no use to any run."""
        self._db.query(
            "INSERT OR REPLACE INTO early_verdicts "
            "(date, period, fingerprint, verdicts, usage, saved_at) VALUES (?, ?, ?, ?, ?, ?)",
            [
                date,
                period,
                self._fingerprint,
                _VERDICTS.dump_json(early.verdicts).decode(),
                early.usage.model_dump_json(),
                datetime.now(UTC).isoformat(timespec="seconds"),
            ],
        )
        self._db.query(
            "DELETE FROM early_verdicts WHERE date != ? OR period != ?",
            [date, period],
        )

    def load(self, date: str, period: str) -> EarlyPass | None:
        rows = self._db.query(
            "SELECT fingerprint, verdicts, usage FROM early_verdicts WHERE date = ? AND period = ?",
            [date, period],
        ).rows
        if not rows:
            return None
        stale = rows[0]["fingerprint"] != self._fingerprint
        return EarlyPass(
            verdicts={} if stale else _VERDICTS.validate_json(rows[0]["verdicts"]),
            usage=UsageStats.model_validate_json(rows[0]["usage"]),
            stale=stale,
        )

    def delete(self, date: str, period: str) -> None:
        self._db.query(
            "DELETE FROM early_verdicts WHERE date = ? AND period = ?",
            [date, period],
        )
