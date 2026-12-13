"""A scripted LLM for tests: returns queued replies in order and records what it was sent."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agentgate.llm.base import LLMResult, Message, ToolCall, ToolSpec, Usage


def tool(name: str, call_id: str = "c1", **arguments: Any) -> LLMResult:
    return LLMResult(
        message=Message(
            role="assistant", tool_calls=(ToolCall(id=call_id, name=name, arguments=arguments),)
        ),
        usage=Usage(prompt_tokens=100, completion_tokens=10),
        latency_ms=50.0,
    )


def text(content: str) -> LLMResult:
    return LLMResult(
        message=Message(role="assistant", content=content),
        usage=Usage(prompt_tokens=100, completion_tokens=10),
        latency_ms=50.0,
    )


class ScriptedClient:
    model = "scripted"

    def __init__(self, *replies: LLMResult) -> None:
        self._replies = list(replies)
        self.requests: list[list[Message]] = []

    def generate(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResult:
        self.requests.append(list(messages))
        return self._replies.pop(0)
