"""Tests for the Anthropic Messages adapter."""

import json

import httpx
import pytest
import respx

from cyris.adapters.anthropic_client import AnthropicClient

pytestmark = pytest.mark.unit

URL = "https://api.anthropic.com/v1/messages"


def _client() -> AnthropicClient:
    return AnthropicClient(api_key="test-anthropic-key", model="claude-sonnet-4-6", max_retries=0)


def _ok(content: list[dict], stop_reason: str = "end_turn") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-4-6",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 145, "output_tokens": 207},
        },
    )


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


async def test_parses_text_and_usage():
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text('{"items": []}')]))
        response = await _client().complete("Hi.")

    assert route.call_count == 1
    request = route.calls.last.request
    assert request.headers["x-api-key"] == "test-anthropic-key"
    body = json.loads(request.content)
    assert body["model"] == "claude-sonnet-4-6"
    assert body["messages"] == [{"role": "user", "content": "Hi."}]
    assert response.text == '{"items": []}'
    assert response.input_tokens == 145
    assert response.output_tokens == 207


async def test_reads_past_a_leading_thinking_block():
    # Models that think by default put a thinking block first, and it has no text.
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([thinking, _text('{"a": 1}')]))
        response = await _client().complete("Hi.")

    assert route.call_count == 1
    assert response.text == '{"a": 1}'


async def test_joins_every_text_block():
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text('{"a": '), _text("1}")]))
        response = await _client().complete("Hi.")

    assert route.call_count == 1
    assert response.text == '{"a": 1}'


async def test_warns_when_truncated(caplog):
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text('{"a":')], stop_reason="max_tokens"))
        await _client().complete("Hi.")

    assert route.call_count == 1
    assert "truncated" in caplog.text


async def test_warns_on_a_refusal(caplog):
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([], stop_reason="refusal"))
        response = await _client().complete("Hi.")

    assert route.call_count == 1
    assert response.text == ""
    assert "refused" in caplog.text


async def test_sends_output_config_effort_when_built_with_one():
    client = AnthropicClient(
        api_key="k", model="claude-sonnet-4-6", max_retries=0, reasoning_effort="medium"
    )
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text("{}")]))
        await client.complete("Hi.")

    assert route.call_count == 1
    body = json.loads(route.calls.last.request.content)
    assert body["output_config"] == {"effort": "medium"}
    assert body["thinking"] == {"type": "adaptive"}


async def test_a_client_given_a_base_url_sends_its_calls_there_and_nowhere_else():
    """A hosted run's client calls its tenant's model gateway, which adds the Worker's key."""
    client = AnthropicClient(
        api_key="held-by-the-hosted-worker",
        model="claude-haiku-5-5",
        max_retries=0,
        base_url="http://model.cyris/t/alpha/anthropic",
    )
    async with respx.mock:
        gateway = respx.post("http://model.cyris/t/alpha/anthropic/v1/messages").mock(
            return_value=_ok([_text("{}")])
        )
        anywhere = respx.route().mock(return_value=httpx.Response(500))
        response = await client.complete("Hi.")

    assert response.text == "{}"
    assert anywhere.call_count == 0
    assert gateway.call_count == 1
    assert gateway.calls.last.request.headers["x-api-key"] == "held-by-the-hosted-worker"


async def test_sends_no_output_config_without_effort():
    client = AnthropicClient(
        api_key="k", model="claude-sonnet-4-6", max_retries=0, reasoning_effort=None
    )
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text("{}")]))
        await client.complete("Hi.")

    assert route.call_count == 1
    body = json.loads(route.calls.last.request.content)
    assert "output_config" not in body
    assert "thinking" not in body


async def test_sends_the_system_prompt_and_temperature_it_was_given():
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([_text("{}")]))
        client = _client()
        await client.complete("Hi.", system="Be brief.", temperature=0.5)
        await client.complete("Hi.")

    assert route.call_count == 2
    given, bare = (json.loads(call.request.content) for call in route.calls)
    assert (given["system"], given["temperature"]) == ("Be brief.", 0.5)
    assert "system" not in bare and "temperature" not in bare


async def test_reads_past_a_redacted_thinking_block():
    redacted = {"type": "redacted_thinking", "data": "opaque"}
    async with respx.mock:
        route = respx.post(URL).mock(return_value=_ok([redacted, _text('{"a": 1}')]))
        response = await _client().complete("Hi.")

    assert route.call_count == 1
    assert response.text == '{"a": 1}'
