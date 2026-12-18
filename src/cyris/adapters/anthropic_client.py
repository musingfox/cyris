"""Anthropic SDK adapter satisfying the LLMClient protocol."""

import logging

import anthropic

from cyris.service_layer.ports import LLMResponse

logger = logging.getLogger(__name__)

# Well clear of the largest real JSON reply.
_MAX_OUTPUT_TOKENS = 16384


def _user_content(prompt: str, cache_prefix: str | None) -> str | list[dict]:
    """The user turn: the prompt as it is, or as two text blocks that join back into it, with a
    cache breakpoint at the end of the first.

    The breakpoint caches the system prompt and everything before it as well. A prefix that is not
    the start of the prompt, or is all of it (the API takes no empty text block), is not cached.
    """
    if not cache_prefix or not prompt.startswith(cache_prefix) or len(cache_prefix) == len(prompt):
        if cache_prefix:
            logger.warning("Prompt cache prefix is not the start of a longer prompt; not cached")
        return prompt
    return [
        {"type": "text", "text": cache_prefix, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": prompt[len(cache_prefix) :]},
    ]


class AnthropicClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        max_retries: int = 2,
        timeout: float = 120.0,
        *,
        reasoning_effort: str | None = None,
        base_url: str | None = None,
    ) -> None:
        """`base_url`, when given, is where the Messages calls go instead of Anthropic's own API:
        a hosted run's model gateway, which adds the Worker's key (ADR-0055)."""
        self.model = model
        self._reasoning_effort = reasoning_effort
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=max_retries, timeout=timeout, base_url=base_url
        )

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResponse:
        limit = max_tokens or _MAX_OUTPUT_TOKENS
        kwargs: dict = {}
        if system is not None:
            kwargs["system"] = system
        if temperature is not None:
            kwargs["temperature"] = temperature
        if self._reasoning_effort is not None:
            kwargs["output_config"] = {"effort": self._reasoning_effort}
            # Effort sets thinking depth only in adaptive mode, and Claude 4.6 does
            # not think unless asked; on Claude 5 this is already the default.
            kwargs["thinking"] = {"type": "adaptive"}
        message = await self._client.messages.create(
            model=self.model,
            max_tokens=limit,
            messages=[{"role": "user", "content": _user_content(prompt, cache_prefix)}],
            **kwargs,
        )
        # Models that think by default lead with a thinking block, which has no text.
        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "max_tokens":
            logger.warning(
                "Anthropic hit max_tokens=%d; the JSON reply is probably truncated", limit
            )
        elif message.stop_reason == "refusal":
            logger.warning("Anthropic refused the request (stop_reason=refusal)")
        # `input_tokens` leaves out what the prompt cache wrote and read; the call sent all three.
        written = getattr(message.usage, "cache_creation_input_tokens", None) or 0
        read = getattr(message.usage, "cache_read_input_tokens", None) or 0
        return LLMResponse(
            text=text,
            input_tokens=(message.usage.input_tokens or 0) + written + read,
            output_tokens=message.usage.output_tokens,
            cache_creation_input_tokens=written,
            cache_read_input_tokens=read,
            truncated=message.stop_reason == "max_tokens",
            refused=message.stop_reason == "refusal",
        )
