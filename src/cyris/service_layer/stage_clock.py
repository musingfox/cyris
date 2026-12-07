"""Seconds spent in each stage of a run, for `run_summary["stage_seconds"]`."""

from __future__ import annotations

import time
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager

# A module attribute, so a test swaps this clock without swapping asyncio's own `time.monotonic`.
clock = time.monotonic


@contextmanager
def timed(seconds: MutableMapping[str, float], stage: str) -> Iterator[None]:
    """Add the time the block takes to `seconds[stage]`, even when it raises.

    `finally` is what lets a run that raised, or that SIGTERM cancelled, say which stage it was
    in: a `CancelledError` passes through here like any exception.
    """
    started = clock()
    try:
        yield
    finally:
        seconds[stage] = seconds.get(stage, 0.0) + (clock() - started)
