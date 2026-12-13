"""Record/replay of LLM calls, so a gate run is identical every time and needs no API key.

Each request is keyed by a SHA-256 of its canonical JSON (model, messages, tools). Any change to a
prompt, tool schema or tool output changes the key, so replay fails loudly with `CassetteMissError`
instead of quietly calling the live model. Re-recording is a deliberate, reviewable act.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agentgate.llm.base import LLMClient, LLMError, LLMResult, Message, ToolSpec


class CassetteMissError(RuntimeError):
    """A replay found no recording for this exact request.

    Not an `LLMError`: the agent runtime turns model errors into a failed case, but a missing
    recording means the gate itself cannot run, which must surface as exit code 2.
    """


def request_key(model: str, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> str:
    payload = {
        "model": model,
        "messages": [m.model_dump(mode="json") for m in messages],
        "tools": [t.model_dump(mode="json") for t in tools],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class ReplayClient:
    """Serves recorded results. With `inner` set it records misses (and resumes a partial run)."""

    def __init__(self, path: Path, *, model: str, inner: LLMClient | None = None) -> None:
        self._path = path
        self._model = model
        self._inner = inner
        self._entries: dict[str, Any] = {}
        if path.is_file():
            data = json.loads(path.read_text())
            if data.get("model") != model:
                raise LLMError(f"{path} was recorded with {data.get('model')!r}, not {model!r}")
            self._entries = data["interactions"]

    @property
    def model(self) -> str:
        return self._model

    @property
    def sha256(self) -> str | None:
        return hashlib.sha256(self._path.read_bytes()).hexdigest() if self._path.is_file() else None

    def generate(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResult:
        key = request_key(self._model, messages, tools)
        if key in self._entries:
            return LLMResult.model_validate(self._entries[key])
        if self._inner is None:
            raise CassetteMissError(
                f"no recording for request {key[:12]} in {self._path}; prompts or tools changed"
                " since recording. Re-record with --mode record."
            )
        result = self._inner.generate(messages, tools)
        self._entries[key] = result.model_dump(mode="json")
        self._save()  # after every call, so a quota stop resumes instead of starting over
        return result

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        body = {"model": self._model, "interactions": self._entries}
        tmp.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")
        tmp.replace(self._path)  # atomic: a crash never leaves a half-written cassette
