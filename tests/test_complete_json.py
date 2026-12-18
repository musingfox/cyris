"""complete_json: a reply that is not a parseable JSON object is asked for again."""

import json
import logging

import pytest
from fakes import FakeLLM

from cyris.domain.models import UsageStats
from cyris.service_layer.parse import UnusableReplyError
from cyris.service_layer.ports import LLMResponse, complete_json

pytestmark = pytest.mark.unit

# The shape run 199 got back: topic "0" written twice, the "lines" object closed early, the
# other topics kept as keys of the root object, one extra closing brace at the end.
MALFORMED = (
    '{"lines":{"0":"first sentence","0":"again"},'
    '"1":"one","2":"two","3":"three","4":"four","5":"five","6":"six"}}'
)
ATTEMPTS = 3  # the contract: at most three calls in all
VALID = {"lines": {str(i): f"line {i}" for i in range(7)}}


def test_the_malformed_reply_is_what_extract_json_cannot_repair() -> None:
    with pytest.raises(json.JSONDecodeError, match="Extra data"):
        json.loads(MALFORMED)


async def test_a_malformed_reply_is_asked_for_again_and_both_calls_are_paid_for() -> None:
    llm = FakeLLM([MALFORMED, json.dumps(VALID)], input_tokens=500, output_tokens=100)
    usage = UsageStats(model="test-model")

    data = await complete_json(llm, "prompt", system="sys", temperature=1.0, usage=usage)

    assert data == VALID
    assert [c["prompt"] for c in llm.calls] == ["prompt", "prompt"]
    assert (usage.api_calls, usage.input_tokens, usage.output_tokens) == (2, 1000, 200)


async def test_the_last_parse_error_is_raised_after_the_attempts_are_spent() -> None:
    llm = FakeLLM(MALFORMED)
    usage = UsageStats(model="test-model")

    with pytest.raises(UnusableReplyError, match="malformed"):
        await complete_json(llm, "prompt", usage=usage)

    assert len(llm.calls) == ATTEMPTS
    assert usage.api_calls == ATTEMPTS
    assert usage.input_tokens == 500 * ATTEMPTS


async def test_three_malformed_replies_raise_the_cause_malformed_from_the_parse_error() -> None:
    llm = FakeLLM(MALFORMED)

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(llm, "prompt")

    assert raised.value.cause == "malformed"
    assert isinstance(raised.value, ValueError)
    assert isinstance(raised.value.__cause__, json.JSONDecodeError)
    assert str(raised.value) == f"malformed reply after {ATTEMPTS} attempts"
    assert "first sentence" not in str(raised.value)
    assert len(llm.calls) == ATTEMPTS


async def test_text_with_no_json_in_it_is_malformed_and_retried() -> None:
    llm = FakeLLM("sorry, I cannot")

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(llm, "prompt")

    assert raised.value.cause == "malformed"
    assert len(llm.calls) == ATTEMPTS


@pytest.mark.parametrize("blank", ["", "  \n\t "])
async def test_an_empty_reply_is_asked_for_again_and_a_valid_one_returns(blank: str) -> None:
    llm = FakeLLM([blank, json.dumps(VALID)])
    usage = UsageStats(model="test-model")

    assert await complete_json(llm, "prompt", usage=usage) == VALID
    assert len(llm.calls) == 2
    assert usage.api_calls == 2


async def test_empty_replies_in_a_row_raise_the_cause_empty() -> None:
    llm = FakeLLM("")

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(llm, "prompt")

    assert raised.value.cause == "empty"
    assert len(llm.calls) == ATTEMPTS


@pytest.mark.parametrize(
    ("flag", "cause"), [("truncated", "truncated"), ("refused", "refused")], ids=str
)
async def test_a_cut_off_or_refused_reply_is_not_retried(flag: str, cause: str) -> None:
    # The same prompt under the same output limit gives the same result, and each call is paid for.
    response = LLMResponse(text='{"lines": {"0": "cut', input_tokens=500, output_tokens=100)
    response = LLMResponse(**{**response.__dict__, flag: True})
    llm = FakeLLM(response)
    usage = UsageStats(model="test-model")

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(llm, "prompt", usage=usage)

    assert raised.value.cause == cause
    assert len(llm.calls) == 1
    assert (usage.api_calls, usage.input_tokens) == (1, 500)


async def test_a_refusal_with_no_text_is_refused_not_empty() -> None:
    llm = FakeLLM(LLMResponse(text="", input_tokens=5, output_tokens=0, refused=True))

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(llm, "prompt")

    assert raised.value.cause == "refused"
    assert len(llm.calls) == 1


async def test_a_reply_that_is_both_refused_and_truncated_is_named_refused() -> None:
    both = LLMResponse(text="x", input_tokens=5, output_tokens=0, refused=True, truncated=True)

    with pytest.raises(UnusableReplyError) as raised:
        await complete_json(FakeLLM(both), "prompt")

    assert raised.value.cause == "refused"


async def test_a_truncated_reply_that_still_parses_is_returned() -> None:
    # The flag explains a failure; it does not turn a parsed object into one.
    response = LLMResponse(text='{"a": 1}', input_tokens=5, output_tokens=5, truncated=True)

    assert await complete_json(FakeLLM(response), "prompt") == {"a": 1}


async def test_a_failed_call_propagates_at_once_without_a_retry() -> None:
    llm = FakeLLM(error=RuntimeError("quota"))
    usage = UsageStats(model="test-model")

    with pytest.raises(RuntimeError, match="quota"):
        await complete_json(llm, "prompt", usage=usage)

    assert len(llm.calls) == 1
    assert usage.api_calls == 0


async def test_a_reply_in_a_code_fence_that_parses_is_not_retried() -> None:
    llm = FakeLLM("Here you go:\n```json\n" + json.dumps(VALID) + "\n```")

    assert await complete_json(llm, "prompt") == VALID
    assert len(llm.calls) == 1


async def test_each_failed_parse_logs_the_attempt_and_both_ends_of_the_reply(caplog) -> None:
    reply = "{" + "a" * 300 + "MIDDLE" + "b" * 300 + "}}"
    llm = FakeLLM(reply)

    with (
        caplog.at_level(logging.WARNING, logger="cyris.service_layer.ports"),
        pytest.raises(UnusableReplyError),
    ):
        await complete_json(llm, "prompt")

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == ATTEMPTS
    for attempt, record in enumerate(warnings, start=1):
        text = record.getMessage()
        assert f"{attempt}/{ATTEMPTS}" in text
        assert reply[:200] in text and reply[-200:] in text
        assert "malformed" in text
        assert "MIDDLE" not in text


async def test_the_warning_for_a_truncated_reply_names_the_cause(caplog) -> None:
    response = LLMResponse(text='{"a": "cut', input_tokens=5, output_tokens=5, truncated=True)

    with (
        caplog.at_level(logging.WARNING, logger="cyris.service_layer.ports"),
        pytest.raises(UnusableReplyError),
    ):
        await complete_json(FakeLLM(response), "prompt")

    (record,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "truncated" in record.getMessage() and '{"a": "cut' in record.getMessage()
