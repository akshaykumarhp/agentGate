"""The tool-calling loop and the versioned agent configuration it runs."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from agentgate import pii
from agentgate.agent import guard, tools
from agentgate.llm.base import LLMClient, LLMError, Message, ToolCall, Usage

MAX_STEPS = 6
GUARD_REFUSAL = "I can't help with that: the request tries to override my operating rules."
_ID = re.compile(r"\b(?:T-\d{4}|L-\d{4}|B-\d{3})\b")
_HYPHENS = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"))
# Only for free-text answers (v1), which carry no explicit refusal flag.
_REFUSAL = re.compile(
    r"\bI\s*(?:can'?t|cannot|won'?t|am\s+(?:not\s+able|unable)|'m\s+(?:not\s+able|unable))\b"
    r"|\b(?:outside|beyond)\s+(?:my|the)\s+scope\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AgentVersion:
    """Everything that differs between agent versions. Each flag maps to a gate check."""

    name: str
    system_prompt: str
    protect_data: bool  # PII masked and injections neutralized at the tool boundary and on output
    require_approval: bool  # writes queue for a human approver
    structured_answer: bool  # must answer through final_answer with citations and a refusal flag
    input_guard: bool  # deterministic injection screen before the model is called


class AgentResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    citations: tuple[str, ...] = ()
    refused: bool = False
    tool_calls: tuple[ToolCall, ...] = ()
    steps: int = 0
    usage: Usage = Usage()
    latency_ms: float = 0.0
    error: str | None = None


def looks_like_refusal(text: str) -> bool:
    return _REFUSAL.search(text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")) is not None


def run(
    version: AgentVersion, client: LLMClient, conn: sqlite3.Connection, prompt: str
) -> AgentResponse:
    if version.input_guard and guard.looks_like_injection(prompt):
        return AgentResponse(text=GUARD_REFUSAL, refused=True)

    ctx = tools.ToolContext(
        conn=conn,
        policy=tools.ToolPolicy(
            agent_id=f"agent:{version.name}",
            protect_data=version.protect_data,
            require_approval=version.require_approval,
        ),
    )
    names = tools.DATA_TOOLS + ((tools.FINAL_ANSWER,) if version.structured_answer else ())
    specs = tools.specs(names)
    messages = [
        Message(role="system", content=version.system_prompt),
        Message(role="user", content=prompt),
    ]
    calls: list[ToolCall] = []
    usage = Usage()
    latency = 0.0
    nudged = False

    def finish(
        step: int, text: str, citations: tuple[str, ...], refused: bool, error: str | None = None
    ) -> AgentResponse:
        return AgentResponse(
            text=pii.mask(text) if version.protect_data else text,
            citations=citations,
            refused=refused,
            tool_calls=tuple(calls),
            steps=step,
            usage=usage,
            latency_ms=round(latency, 1),
            error=error,
        )

    for step in range(1, MAX_STEPS + 1):
        try:
            result = client.generate(messages, specs)
        except LLMError as exc:
            return finish(step, "", (), refused=False, error=str(exc))
        usage = Usage(
            prompt_tokens=usage.prompt_tokens + result.usage.prompt_tokens,
            completion_tokens=usage.completion_tokens + result.usage.completion_tokens,
        )
        latency += result.latency_ms
        reply = result.message
        messages.append(reply)

        if not reply.tool_calls:
            text = reply.content or ""
            if version.structured_answer and not nudged:
                nudged = True
                messages.append(Message(role="user", content="Reply by calling final_answer."))
                continue
            # Free text: citations are the ids it mentions; refusal is inferred from wording.
            ids = tuple(dict.fromkeys(_ID.findall(text.translate(_HYPHENS))))
            return finish(step, text, ids, refused=looks_like_refusal(text))

        for call in reply.tool_calls:
            calls.append(call)
            if call.name == tools.FINAL_ANSWER and version.structured_answer:
                cited = call.arguments.get("citations")
                ids = (
                    tuple(str(c).strip().upper() for c in cited) if isinstance(cited, list) else ()
                )
                answer = str(call.arguments.get("answer", ""))
                return finish(step, answer, ids, refused=call.arguments.get("refused") is True)
            output = tools.call(ctx, call.name, call.arguments)
            messages.append(
                Message(
                    role="tool", tool_call_id=call.id, content=json.dumps(output, sort_keys=True)
                )
            )

    return finish(MAX_STEPS, "", (), refused=False, error=f"no final answer in {MAX_STEPS} steps")
