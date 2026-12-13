from __future__ import annotations

from pathlib import Path

import pytest

from agentgate.llm.base import LLMError, Message
from agentgate.llm.replay import CassetteMissError, ReplayClient
from fakes import ScriptedClient, text

MSGS = [Message(role="user", content="hi")]


def test_record_then_replay(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    inner = ScriptedClient(text("hello"))
    recorded = ReplayClient(path, model="m", inner=inner).generate(MSGS, [])
    replayed = ReplayClient(path, model="m").generate(MSGS, [])
    assert replayed == recorded
    assert len(inner.requests) == 1


def test_record_mode_resumes_without_recalling(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    ReplayClient(path, model="m", inner=ScriptedClient(text("hello"))).generate(MSGS, [])
    again = ScriptedClient()  # would fail if called
    ReplayClient(path, model="m", inner=again).generate(MSGS, [])
    assert again.requests == []


def test_changed_request_is_a_hard_miss(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    ReplayClient(path, model="m", inner=ScriptedClient(text("hello"))).generate(MSGS, [])
    with pytest.raises(CassetteMissError, match=r"[Rr]e-record"):
        ReplayClient(path, model="m").generate([Message(role="user", content="hi!")], [])


def test_model_mismatch_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    ReplayClient(path, model="m", inner=ScriptedClient(text("x"))).generate(MSGS, [])
    with pytest.raises(LLMError, match="recorded with"):
        ReplayClient(path, model="other")
