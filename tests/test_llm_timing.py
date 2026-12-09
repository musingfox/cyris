"""`TimedLLM` notes each model call's seconds and output tokens and changes nothing else."""

import pytest
from fakes import FakeLLM

from cyris.adapters.llm_timing import TimedLLM
from cyris.service_layer import stage_clock

pytestmark = pytest.mark.unit


class ClockedLLM(FakeLLM):
    """Takes `seconds` of the fake clock on each call."""

    def __init__(self, clock: list[float], seconds: list[float], **kwargs) -> None:
        super().__init__(["a", "b", "c"], **kwargs)
        self._clock = clock
        self._seconds = list(seconds)

    async def complete(self, prompt: str, **kwargs):
        self._clock[0] += self._seconds.pop(0)
        return await super().complete(prompt, **kwargs)


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [100.0]
    monkeypatch.setattr(stage_clock, "clock", lambda: now[0])
    return now


async def test_each_call_gets_its_seconds_and_output_tokens_in_call_order(now) -> None:
    timed = TimedLLM(ClockedLLM(now, [1.5, 0.25, 3.0], output_tokens=7))

    for prompt in ("p1", "p2", "p3"):
        await timed.complete(prompt)

    assert timed.timings() == [
        {"seconds": 1.5, "output_tokens": 7, "stage": None},
        {"seconds": 0.25, "output_tokens": 7, "stage": None},
        {"seconds": 3.0, "output_tokens": 7, "stage": None},
    ]


async def test_the_call_reaches_the_client_as_made_and_its_response_comes_back_as_is(
    now,
) -> None:
    inner = ClockedLLM(now, [1.0, 1.0])
    timed = TimedLLM(inner)

    first = await timed.complete("p1", system="s", max_tokens=9, temperature=0.5)
    second = await timed.complete("p2")

    assert inner.calls == [
        {"prompt": "p1", "system": "s", "max_tokens": 9, "temperature": 0.5, "cache_prefix": None},
        {
            "prompt": "p2",
            "system": None,
            "max_tokens": None,
            "temperature": None,
            "cache_prefix": None,
        },
    ]
    assert (first.text, second.text) == ("a", "b")
    assert timed.model == inner.model


async def test_a_call_that_raised_raises_the_same_error_and_is_timed_with_no_tokens(now) -> None:
    failure = RuntimeError("overloaded")
    inner = ClockedLLM(now, [2.0], error=failure)
    timed = TimedLLM(inner)

    with pytest.raises(RuntimeError) as raised:
        await timed.complete("p")

    assert raised.value is failure
    assert timed.timings() == [{"seconds": 2.0, "output_tokens": None, "stage": None}]


async def test_what_the_client_has_beyond_the_protocol_is_still_reachable(now) -> None:
    inner = ClockedLLM(now, [])
    inner.reasoning_effort = "high"

    assert TimedLLM(inner).reasoning_effort == "high"
