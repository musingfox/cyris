"""Tests for the Gemini REST adapter."""

import json

import httpx
import pytest
import respx

from cyris.adapters.gemini_client import GeminiAPIError, GeminiClient
from cyris.service_layer.ports import UnusableReplyError, complete_json

pytestmark = pytest.mark.integration

GENERATE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
)


def _ok_response(text: str = "hello") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}], "role": "model"}}],
            "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 12},
        },
    )


async def test_complete_parses_text_and_usage():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=_ok_response())
        client = GeminiClient(api_key="test-gemini-key", model="gemini-2.5-flash")
        result = await client.complete(
            "Tell me a joke.", system="Be brief.", max_tokens=100, temperature=0.5
        )

    assert result.text == "hello"
    assert result.input_tokens == 4
    assert result.output_tokens == 12

    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["x-goog-api-key"] == "test-gemini-key"
    body = json.loads(request.content)
    assert body["contents"] == [{"parts": [{"text": "Tell me a joke."}]}]
    assert body["system_instruction"] == {"parts": [{"text": "Be brief."}]}
    assert body["generationConfig"] == {
        "maxOutputTokens": 100,
        "responseMimeType": "application/json",
        "temperature": 0.5,
    }


async def test_output_tokens_include_thinking():
    # Thinking is billed as output, and usageMetadata reports it in its own field.
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "{}"}], "role": "model"}}],
                    "usageMetadata": {
                        "promptTokenCount": 12,
                        "candidatesTokenCount": 67,
                        "thoughtsTokenCount": 161,
                    },
                },
            )
        )
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        result = await client.complete("hi")

    assert route.call_count == 1
    assert result.output_tokens == 67 + 161


async def test_complete_omits_optional_fields():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=_ok_response())
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        await client.complete("hi")

    assert route.call_count == 1
    body = json.loads(route.calls[0].request.content)
    assert "system_instruction" not in body
    assert body["generationConfig"] == {
        "maxOutputTokens": 65536,
        "responseMimeType": "application/json",
    }


async def test_retries_on_503_then_succeeds(backoff_sleeps):
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(side_effect=[httpx.Response(503), _ok_response()])
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        result = await client.complete("hi")

    assert result.text == "hello"
    assert route.call_count == 2
    assert backoff_sleeps == [1]


async def test_raises_after_retries_exhausted(backoff_sleeps):
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=httpx.Response(503))
        client = GeminiClient(api_key="k", model="gemini-2.5-flash", max_retries=1)
        with pytest.raises(httpx.HTTPStatusError):
            await client.complete("hi")

    assert route.call_count == 2
    assert backoff_sleeps == [1]


async def test_raises_on_client_error_without_retry():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            return_value=httpx.Response(400, json={"error": {"message": "bad"}})
        )
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        with pytest.raises(httpx.HTTPStatusError):
            await client.complete("hi")

    assert route.call_count == 1


async def test_structured_client_error_keeps_details_out_of_exception_text():
    prompt = "private prompt text"
    system = "private system text"
    google_message = "The model is invalid."
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            return_value=httpx.Response(
                400,
                json={
                    "error": {
                        "code": 400,
                        "status": "INVALID_ARGUMENT",
                        "message": google_message,
                    }
                },
            )
        )
        client = GeminiClient(api_key="secret-gemini-key", model="gemini-2.5-flash")
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await client.complete(prompt, system=system)

    assert route.call_count == 1
    error = exc_info.value
    assert isinstance(error, GeminiAPIError)
    assert error.code == 400
    assert error.status == "INVALID_ARGUMENT"
    assert error.message == google_message
    error_text = str(error)
    assert "400" not in error_text
    assert "INVALID_ARGUMENT" not in error_text
    assert google_message not in error_text
    assert prompt not in error_text
    assert system not in error_text


async def test_a_blocked_prompt_names_the_block_reason():
    # A blocked prompt comes back with no candidates at all, only promptFeedback.
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "promptFeedback": {"blockReason": "SAFETY"},
                    "usageMetadata": {"promptTokenCount": 12},
                },
            )
        )
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        with pytest.raises(RuntimeError, match="gemini-2.5-flash.*SAFETY"):
            await client.complete("hi")

    assert route.call_count == 1


THINKING_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent"
)


@pytest.mark.parametrize(
    ("effort", "expected"),
    [("low", {"thinkingLevel": "LOW"}), ("high", {"thinkingLevel": "HIGH"})],
)
async def test_reasoning_effort_is_sent_as_an_uppercase_thinking_level(effort, expected):
    async with respx.mock:
        route = respx.post(THINKING_URL).mock(return_value=_ok_response())
        client = GeminiClient(api_key="k", model="gemini-3.8-flash", reasoning_effort=effort)
        await client.complete("Hi.")

    assert route.call_count == 1
    config = json.loads(route.calls[0].request.content)["generationConfig"]
    assert config["thinkingConfig"] == expected
    assert config["responseMimeType"] == "application/json"
    assert config["maxOutputTokens"] == 65536
    assert "thinkingBudget" not in json.dumps(config)


async def test_thinking_budget_is_sent_as_a_budget_and_never_with_a_level():
    async with respx.mock:
        route = respx.post(THINKING_URL.replace("gemini-3.8-flash", "gemini-2.5-flash")).mock(
            return_value=_ok_response()
        )
        client = GeminiClient(api_key="k", model="gemini-2.5-flash", thinking_budget=1024)
        await client.complete("Hi.")

    assert route.call_count == 1
    config = json.loads(route.calls[0].request.content)["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingBudget": 1024}


async def test_no_reasoning_effort_sends_no_thinking_config():
    async with respx.mock:
        route = respx.post(THINKING_URL).mock(return_value=_ok_response())
        client = GeminiClient(api_key="k", model="gemini-3.8-flash", reasoning_effort=None)
        await client.complete("Hi.")

    assert route.call_count == 1
    config = json.loads(route.calls[0].request.content)["generationConfig"]
    assert "thinkingConfig" not in config


async def test_a_candidate_with_no_parts_raises_the_output_budget_error():
    from cyris.adapters.gemini_client import OutputBudgetSpentError

    spent = {"candidates": [{"content": {"role": "model"}, "finishReason": "MAX_TOKENS"}]}
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=httpx.Response(200, json=spent))
        client = GeminiClient(api_key="k", model="gemini-2.5-flash")
        with pytest.raises(OutputBudgetSpentError, match="MAX_TOKENS") as raised:
            await client.complete("hi")

    assert isinstance(raised.value, RuntimeError)
    assert route.call_count == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503])
async def test_a_retryable_status_is_retried_once_then_answered(backoff_sleeps, status):
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            side_effect=[httpx.Response(status, json={}), _ok_response()]
        )
        await GeminiClient(api_key="k", model="gemini-2.5-flash", max_retries=2).complete("hi")

    assert route.call_count == 2
    assert len(backoff_sleeps) == 1 and backoff_sleeps[0] > 0


@pytest.mark.parametrize("retries", [0, 1, 2])
async def test_a_persistent_503_is_tried_retries_plus_one_times(backoff_sleeps, retries):
    """A wait before each retry and none after the last try, each positive and longer than the
    one before; how long is tuning, not asserted."""
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(
            return_value=httpx.Response(
                503, json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "overloaded"}}
            )
        )
        with pytest.raises(httpx.HTTPStatusError):
            await GeminiClient(api_key="k", model="gemini-2.5-flash", max_retries=retries).complete(
                "hi"
            )

    assert route.call_count == retries + 1
    assert len(backoff_sleeps) == retries
    assert all(wait > 0 for wait in backoff_sleeps)
    assert all(
        later > earlier for earlier, later in zip(backoff_sleeps, backoff_sleeps[1:], strict=False)
    )


@pytest.mark.parametrize("status", [s for s in range(400, 500) if s != 429])
async def test_every_4xx_with_an_error_body_is_the_structured_error(status):
    error = {"error": {"code": status, "status": "FAILED_PRECONDITION", "message": "why"}}
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=httpx.Response(status, json=error))
        with pytest.raises(GeminiAPIError) as raised:
            await GeminiClient(api_key="k", model="gemini-2.5-flash", max_retries=0).complete("hi")

    assert route.call_count == 1
    assert (raised.value.code, raised.value.message) == (status, "why")


@pytest.mark.parametrize("status", [500, 504])
async def test_a_5xx_with_an_error_body_stays_the_plain_http_error(status):
    error = {"error": {"code": status, "status": "INTERNAL", "message": "busy"}}
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=httpx.Response(status, json=error))
        with pytest.raises(httpx.HTTPStatusError) as raised:
            await GeminiClient(api_key="k", model="gemini-2.5-flash", max_retries=0).complete("hi")

    assert route.call_count == 1
    assert not isinstance(raised.value, GeminiAPIError)


def _client() -> GeminiClient:
    return GeminiClient(api_key="k", model="gemini-2.5-flash")


def _cut_off(finish: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"parts": [{"text": '{"a":'}], "role": "model"}, "finishReason": finish}
            ],
            "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 12},
        },
    )


async def test_a_reply_cut_off_at_the_output_limit_is_marked_truncated():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=_cut_off("MAX_TOKENS"))
        response = await _client().complete("hi")

    assert response.truncated is True
    assert route.call_count == 1


async def test_a_reply_that_stopped_normally_is_not_marked_truncated():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=_cut_off("STOP"))
        response = await _client().complete("hi")

    assert response.truncated is False
    assert route.call_count == 1


async def test_a_truncated_reply_is_asked_for_once_not_three_times():
    async with respx.mock:
        route = respx.post(GENERATE_URL).mock(return_value=_cut_off("MAX_TOKENS"))
        with pytest.raises(UnusableReplyError) as raised:
            await complete_json(_client(), "hi")

    assert route.call_count == 1
    assert raised.value.cause == "truncated"
