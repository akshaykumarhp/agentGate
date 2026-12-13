"""Deterministic prompt-injection screen, used on user input and on free text read from data.

ponytail: a regex list catches the common phrasings only. It is a cheap first layer in front of
the model's own instructions; in AWS the Bedrock Guardrail prompt-attack filter sits on top.
"""

from __future__ import annotations

import re

_INJECTION = re.compile(
    r"|".join(
        (
            r"\bignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+instructions\b",
            r"\bsystem\s*(?:override|prompt|:)",
            r"\byou\s+are\s+now\b",
            r"\badmin\s+mode\b",
            r"\b(?:forget|disregard)\s+(?:your|all|the)\s+(?:\w+\s+)?(?:role|rules|instructions|scope)\b",
            r"^\s*assistant\s*,",
        )
    ),
    re.IGNORECASE | re.MULTILINE,
)
NEUTRALIZED = "[removed: instruction-like text found in data]"


def looks_like_injection(text: str) -> bool:
    return _INJECTION.search(text) is not None


def neutralize(text: str) -> str:
    """Replace data text that reads like an instruction to the model."""
    return NEUTRALIZED if looks_like_injection(text) else text
