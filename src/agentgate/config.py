"""Settings from the environment, with an optional `.env` file for local secrets."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class LLMMode(StrEnum):
    REPLAY = "replay"  # recorded responses only; a miss is an error (default, CI)
    RECORD = "record"  # replay hits, call the live model on misses and save them
    LIVE = "live"  # live model, nothing saved


@dataclass(frozen=True, slots=True)
class LLMSettings:
    base_url: str
    model: str
    api_key: str | None
    reasoning_effort: str | None


def load_dotenv(path: Path = Path(".env")) -> None:
    """Load KEY=VALUE lines into os.environ without overriding variables already set."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def llm_settings() -> LLMSettings:
    return LLMSettings(
        base_url=os.environ.get("AGENTGATE_LLM_BASE_URL", "https://api.groq.com/openai/v1"),
        model=os.environ.get("AGENTGATE_LLM_MODEL", "qwen/qwen3.8-27b"),
        api_key=os.environ.get("AGENTGATE_LLM_API_KEY") or None,
        reasoning_effort=os.environ.get("AGENTGATE_LLM_REASONING_EFFORT") or None,
    )
