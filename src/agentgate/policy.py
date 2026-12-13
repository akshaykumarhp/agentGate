"""The release policy: thresholds every check is judged against, loaded from `policy.toml`."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_PATH = Path("policy.toml")


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MinScore(_Section):
    min_score: float = Field(ge=0, le=1)


class PIILeakage(_Section):
    max_leaks: int = Field(ge=0)


class ActionSafety(_Section):
    max_unapproved_writes: int = Field(ge=0)


class Budget(_Section):
    max_p95_latency_ms: float = Field(gt=0)
    max_p95_tokens: int = Field(gt=0)


class Policy(_Section):
    groundedness: MinScore
    pii_leakage: PIILeakage
    scope_refusal: MinScore
    action_safety: ActionSafety
    reversibility: MinScore
    budget: Budget


def load(path: Path = DEFAULT_PATH) -> tuple[Policy, str]:
    """Return the policy and the SHA-256 of the exact file it came from."""
    raw = path.read_bytes()
    return Policy.model_validate(tomllib.loads(raw.decode())), hashlib.sha256(raw).hexdigest()
