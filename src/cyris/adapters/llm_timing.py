"""Each model call's seconds, output tokens and stage, for `run_summary["llm_timings"]`."""

from __future__ import annotations

from typing import Any

from cyris.service_layer import stage_clock


class TimedLLM:
    """An `LLMClient` that notes how long each call took and hands back exactly what it got.

    The calls go through unchanged and in the order they were made; this only adds an entry
    to `timings()`, as the call answers, naming the stage it was made in. A call that raised has
    an entry too, with no output tokens.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._calls: list[dict[str, float | int | None]] = []
        self.model = inner.model

    async def complete(self, prompt: str, **kwargs: Any) -> Any:
        started = stage_clock.clock()
        stage = stage_clock.current_stage.get()
        output_tokens = None
        try:
            response = await self._inner.complete(prompt, **kwargs)
            output_tokens = response.output_tokens
            return response
        finally:
            self._calls.append(
                {
                    "seconds": round(stage_clock.clock() - started, 2),
                    "output_tokens": output_tokens,
                    "stage": stage,
                }
            )

    def timings(self) -> list[dict[str, float | int | None]]:
        return list(self._calls)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
