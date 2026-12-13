"""Any OpenAI-compatible chat endpoint (Groq by default) with tool calling."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Sequence
from typing import Any

import openai
from openai.types.chat import ChatCompletion

from agentgate.config import LLMSettings
from agentgate.llm.base import LLMError, LLMResult, Message, ToolCall, ToolSpec, Usage

MAX_ATTEMPTS = 8
MAX_BACKOFF_S = 60.0
# Groq rejects a reply that calls a tool not in the request (e.g. a misspelled name). Sampling
# differs between attempts, so a retry usually succeeds; replay never sees the failed attempt.
_TOOL_VALIDATION = "tool call validation failed"


def _to_wire(msg: Message) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": msg.role, "content": msg.content}
    if msg.tool_calls:
        wire["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for c in msg.tool_calls
        ]
    if msg.tool_call_id:
        wire["tool_call_id"] = msg.tool_call_id
    return wire


def _backoff(attempt: int, exc: openai.APIError) -> float:
    """Seconds to wait: the server's retry-after if given, else exponential with jitter.

    A retry-after longer than we are willing to wait (e.g. a daily token quota) is not worth
    sleeping through in silence: fail now and say so.
    """
    if isinstance(exc, openai.APIStatusError):
        try:
            retry_after = float(exc.response.headers.get("retry-after", ""))
        except ValueError:
            pass
        else:
            if retry_after > MAX_BACKOFF_S:
                quota = "daily token quota" if "per day" in str(exc) else "rate limit"
                raise LLMError(
                    f"provider {quota} reached; it asks to wait {retry_after / 60:.0f} min. "
                    "Try again later, or use replay mode (the default for check and demo)."
                ) from exc
            return retry_after
    return min(2.0**attempt, MAX_BACKOFF_S) + random.uniform(0, 1)  # noqa: S311 - jitter only


class OpenAICompatClient:
    """Retries are done here, not in the SDK, so `latency_ms` times only the successful attempt.

    That keeps rate-limit waits during recording out of the budget check.
    """

    def __init__(
        self, settings: LLMSettings, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        if not settings.api_key:
            raise LLMError("AGENTGATE_LLM_API_KEY is not set (needed for record and live modes)")
        self._settings = settings
        self._sleep = sleep
        self._client = openai.OpenAI(
            base_url=settings.base_url, api_key=settings.api_key, max_retries=0
        )

    @property
    def model(self) -> str:
        return self._settings.model

    def _create(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatCompletion:
        extra: dict[str, Any] = {}
        if self._settings.reasoning_effort:
            extra["reasoning_effort"] = self._settings.reasoning_effort
        return self._client.chat.completions.create(
            model=self._settings.model,
            messages=[_to_wire(m) for m in messages],  # type: ignore[misc]
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ],
            temperature=0,
            **extra,
        )

    def generate(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResult:
        last: openai.APIError | None = None
        for attempt in range(MAX_ATTEMPTS):
            started = time.monotonic()
            try:
                resp = self._create(messages, tools)
            except openai.BadRequestError as exc:
                if _TOOL_VALIDATION not in str(exc).lower():
                    raise LLMError(f"BadRequestError: {exc}") from exc
                last = exc  # retry at once: it is the model's output, not load, that failed
                continue
            except (
                openai.RateLimitError,
                openai.InternalServerError,
                openai.APIConnectionError,
            ) as exc:
                last = exc
                self._sleep(_backoff(attempt, exc))
                continue
            except openai.APIError as exc:
                raise LLMError(f"{type(exc).__name__}: {exc}") from exc
            return self._parse(resp, (time.monotonic() - started) * 1000)
        raise LLMError(f"gave up after {MAX_ATTEMPTS} attempts: {last}")

    @staticmethod
    def _parse(resp: ChatCompletion, latency_ms: float) -> LLMResult:
        choice = resp.choices[0].message
        calls: list[ToolCall] = []
        for c in choice.tool_calls or ():
            if c.type != "function":
                continue
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_unparseable": c.function.arguments}
            calls.append(ToolCall(id=c.id, name=c.function.name, arguments=args))
        return LLMResult(
            message=Message(role="assistant", content=choice.content, tool_calls=tuple(calls)),
            usage=Usage(
                prompt_tokens=resp.usage.prompt_tokens if resp.usage else 0,
                completion_tokens=resp.usage.completion_tokens if resp.usage else 0,
            ),
            latency_ms=round(latency_ms, 1),
        )
