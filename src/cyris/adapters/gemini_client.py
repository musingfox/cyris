"""Gemini REST adapter satisfying the LLMClient protocol."""

import asyncio
from dataclasses import replace

import httpx

from cyris.service_layer.ports import LLMResponse

_ROOT = "https://generativelanguage.googleapis.com"
_API_VERSION = "v1beta"
_RETRYABLE_STATUS = (429, 500, 502, 503)
# Documented output token limit for gemini-3.x flash; thinking tokens count
# against maxOutputTokens, so anything lower risks truncated JSON.
_MAX_OUTPUT_TOKENS = 65536


class GeminiAPIError(httpx.HTTPStatusError):
    """A safe, structured error returned by the Gemini API."""

    def __init__(
        self,
        *,
        code: int,
        status: str,
        message: str,
        request: httpx.Request,
        response: httpx.Response,
    ) -> None:
        super().__init__("Gemini API request failed", request=request, response=response)
        self.code = code
        self.status = status
        self.message = message


class BilledError(RuntimeError):
    """The model took the request, was billed for it, and gave no usable answer.

    `billed` is what the response said it spent, so a meter still counts tokens that were paid
    for (`MeteredLLM`, adapters/hosted_spend.py); None when the raiser had no response to read.
    """

    def __init__(self, message: str, billed: LLMResponse | None = None) -> None:
        super().__init__(message)
        self.billed = billed


class OutputBudgetSpentError(BilledError):
    """The model took the request and spent the whole output budget thinking."""


class NoCandidatesError(BilledError):
    """The model answered with no candidate, as a blocked prompt is answered."""


def billed_usage(data: dict) -> LLMResponse:
    """The tokens a `generateContent` answer reports, with no text: what it was billed."""
    usage = data.get("usageMetadata", {})
    return LLMResponse(
        text="",
        input_tokens=usage.get("promptTokenCount", 0),
        # Thinking is billed as output but reported in its own field.
        output_tokens=usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
    )


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        max_retries: int = 2,
        timeout: float = 120.0,
        *,
        reasoning_effort: str | None = None,
        thinking_budget: int | None = None,
        root: str = _ROOT,
    ) -> None:
        """`root` is where the calls go in place of Google's own API: a hosted tenant's model
        gateway, which sends them on through the operator's AI Gateway (ADR-0123)."""
        self.model = model
        self._reasoning_effort = reasoning_effort
        self._thinking_budget = thinking_budget
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=f"{root}/{_API_VERSION}",
            headers={"x-goog-api-key": api_key},
            timeout=timeout,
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
        # Every cyris LLM call expects JSON (complete_json); JSON mode stops Gemini
        # from emitting markdown fences or unescaped quotes that break parsing.
        generation_config: dict = {
            "maxOutputTokens": max_tokens or _MAX_OUTPUT_TOKENS,
            "responseMimeType": "application/json",
        }
        if self._thinking_budget is not None:
            generation_config["thinkingConfig"] = {"thinkingBudget": self._thinking_budget}
        elif self._reasoning_effort is not None:
            generation_config["thinkingConfig"] = {"thinkingLevel": self._reasoning_effort.upper()}
        if temperature is not None:
            generation_config["temperature"] = temperature
        body: dict = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        if system is not None:
            body["system_instruction"] = {"parts": [{"text": system}]}

        for attempt in range(self._max_retries + 1):
            response = await self._client.post(f"/models/{self.model}:generateContent", json=body)
            if response.status_code not in _RETRYABLE_STATUS or attempt == self._max_retries:
                break
            await asyncio.sleep(attempt + 1)
        if 400 <= response.status_code < 500:
            try:
                error = response.json()["error"]
                code = error["code"]
                status = error["status"]
                message = error["message"]
            except (KeyError, TypeError, ValueError):
                pass
            else:
                raise GeminiAPIError(
                    code=code,
                    status=status,
                    message=message,
                    request=response.request,
                    response=response,
                )
        response.raise_for_status()

        data = response.json()
        billed = billed_usage(data)
        if not data.get("candidates"):
            block_reason = (data.get("promptFeedback") or {}).get("blockReason", "unknown")
            raise NoCandidatesError(
                f"{self.model} returned no candidates (blockReason {block_reason})", billed
            )
        candidate = data["candidates"][0]
        # A thinking model can spend the whole output budget before writing a
        # word, and then `content` carries no `parts` at all. Reading through it
        # raised KeyError('parts'), which named neither the cause nor the fix.
        parts = candidate.get("content", {}).get("parts")
        if parts is None:
            raise OutputBudgetSpentError(
                f"{self.model} returned no output "
                f"(finishReason {candidate.get('finishReason', 'unknown')}) — "
                "raise max_tokens if this is a reasoning model",
                billed,
            )
        return replace(
            billed,
            text="".join(part.get("text", "") for part in parts),
            truncated=candidate.get("finishReason") == "MAX_TOKENS",
        )
