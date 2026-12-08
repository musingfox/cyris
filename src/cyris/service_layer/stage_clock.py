"""Seconds spent in each stage of a run, for `run_summary["stage_seconds"]`."""

from __future__ import annotations

import time
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar

# A module attribute, so a test swaps this clock without swapping asyncio's own `time.monotonic`.
clock = time.monotonic

# The stage the running code is in, per asyncio task: stages overlap, so a model call names its
# own stage in `llm_timings` rather than being told apart by the order of the calls.
current_stage: ContextVar[str | None] = ContextVar("current_stage", default=None)


@contextmanager
def timed(seconds: MutableMapping[str, float], stage: str) -> Iterator[None]:
    """Add the time the block takes to `seconds[stage]`, even when it raises.

    `finally` is what lets a run that raised, or that SIGTERM cancelled, say which stage it was
    in: a `CancelledError` passes through here like any exception.
    """
    started = clock()
    token = current_stage.set(stage)
    try:
        yield
    finally:
        current_stage.reset(token)
        seconds[stage] = seconds.get(stage, 0.0) + (clock() - started)
