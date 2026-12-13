"""Provider-neutral chat and tool-calling types."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolSpec(_Frozen):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema for the arguments object


class ToolCall(_Frozen):
    id: str
    name: str
    arguments: dict[str, Any]


class Message(_Frozen):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


class Usage(_Frozen):
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMResult(_Frozen):
    message: Message
    usage: Usage = Field(default_factory=Usage)
    latency_ms: float = 0.0


class LLMError(Exception):
    """The model call failed in a way the caller cannot retry."""


class LLMClient(Protocol):
    @property
    def model(self) -> str: ...

    def generate(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResult: ...
