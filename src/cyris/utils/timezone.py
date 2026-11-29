"""Timezone-aware current time."""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def now_in_timezone(tz_name: str) -> datetime:
    """Get current time in the specified timezone.

    Args:
        tz_name: IANA timezone name (e.g., "Asia/Taipei").

    Returns:
        Timezone-aware datetime in the specified timezone.

    Raises:
        ValueError: If timezone name is invalid.
    """
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError) as e:
        raise ValueError(f"Invalid timezone: {tz_name}") from e
    return datetime.now(tz=tz)
