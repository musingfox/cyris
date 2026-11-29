"""Tests for timezone utilities."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from cyris.utils.timezone import now_in_timezone

pytestmark = pytest.mark.unit


class TestNowInTimezone:
    def test_returns_now_in_the_named_zone(self):
        dt = now_in_timezone("Asia/Taipei")
        assert dt.tzinfo == ZoneInfo("Asia/Taipei")
        assert dt.utcoffset() == timedelta(hours=8)
        assert abs(dt - datetime.now(UTC)) < timedelta(minutes=1)

    def test_invalid_timezone(self):
        with pytest.raises(ValueError, match="Invalid timezone"):
            now_in_timezone("Fake/Zone")
