"""Retry behaviour of the live client, with the network call replaced."""

from __future__ import annotations

from typing import Any

import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletion

from agentgate.config import LLMSettings
from agentgate.llm.base import LLMError, Message
from agentgate.llm.openai_compat import MAX_ATTEMPTS, OpenAICompatClient

SETTINGS = LLMSettings(base_url="http://test", model="m", api_key="k", reasoning_effort=None)
MSGS = [Message(role="user", content="hi")]
OK = ChatCompletion.model_validate(
    {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "get_record", "arguments": '{"record_id":"T-1"}'},
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }
)


def _status_error(cls: type[openai.APIStatusError], status: int, msg: str, **headers: str) -> Any:
    response = httpx2.Response(status, headers=headers, request=httpx2.Request("POST", "http://t"))
    return cls(msg, response=response, body=None)


def _client(outcomes: list[Any], sleeps: list[float]) -> OpenAICompatClient:
    client = OpenAICompatClient(SETTINGS, sleep=sleeps.append)

    def fake_create(*_: Any) -> ChatCompletion:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[no-any-return]

    client._create = fake_create  # type: ignore[method-assign,assignment]
    return client


def test_parses_tool_calls_and_usage() -> None:
    result = _client([OK], []).generate(MSGS, [])
    assert result.message.tool_calls[0].arguments == {"record_id": "T-1"}
    assert result.usage.total_tokens == 12


def test_rate_limit_honours_retry_after() -> None:
    sleeps: list[float] = []
    limited = _status_error(openai.RateLimitError, 429, "slow down", **{"retry-after": "7"})
    _client([limited, OK], sleeps).generate(MSGS, [])
    assert sleeps == [7.0]


def test_long_retry_after_fails_fast() -> None:
    sleeps: list[float] = []
    quota = _status_error(
        openai.RateLimitError,
        429,
        "Rate limit reached on tokens per day (TPD)",
        **{"retry-after": "245"},
    )
    with pytest.raises(LLMError, match="daily token quota reached; it asks to wait 4 min"):
        _client([quota, OK], sleeps).generate(MSGS, [])
    assert sleeps == []


def test_misnamed_tool_is_retried_without_sleeping() -> None:
    sleeps: list[float] = []
    bad = _status_error(openai.BadRequestError, 400, "Tool call validation failed: 'json'")
    _client([bad, OK], sleeps).generate(MSGS, [])
    assert sleeps == []


def test_other_bad_request_is_not_retried() -> None:
    bad = _status_error(openai.BadRequestError, 400, "context length exceeded")
    with pytest.raises(LLMError, match="context length"):
        _client([bad, OK], []).generate(MSGS, [])


def test_gives_up_eventually() -> None:
    errors = [_status_error(openai.InternalServerError, 503, "down") for _ in range(MAX_ATTEMPTS)]
    with pytest.raises(LLMError, match="gave up"):
        _client(errors, []).generate(MSGS, [])


def test_requires_api_key() -> None:
    with pytest.raises(LLMError, match="API_KEY"):
        OpenAICompatClient(
            LLMSettings(base_url="x", model="m", api_key=None, reasoning_effort=None)
        )
