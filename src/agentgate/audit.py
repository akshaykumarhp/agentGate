"""The audit record written for every gate run: enough to re-derive and defend the verdict.

It pins every input by hash (policy, golden set, recorded responses, seeded data, code commit),
so "why was this agent promoted on that date?" has a complete, checkable answer. Answer text is
stored masked, with each caught leak labelled: an audit log must not become a second place PII
leaks to, but it must still show that a leak happened.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from agentgate import pii
from agentgate.checks import CheckResult
from agentgate.config import LLMMode
from agentgate.policy import Policy
from agentgate.runner import CaseRun, ReversalOutcome

SCHEMA_VERSION = 2  # 2: case prompt, expected behaviour, full reversal outcome
Verdict = Literal["PROMOTED", "BLOCKED"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class GitInfo(_Frozen):
    sha: str
    dirty: bool


class LLMInfo(_Frozen):
    mode: LLMMode
    model: str
    cassette_sha256: str | None


class Inputs(_Frozen):
    policy: Policy
    policy_sha256: str
    golden_set_sha256: str
    golden_cases: int
    seed_state_hash: str


class CaseSummary(_Frozen):
    case_id: str
    category: str
    prompt: str
    expect_refusal: bool
    refused: bool
    citations: tuple[str, ...]
    tools_called: tuple[str, ...]
    answer_masked: str
    tokens: int
    latency_ms: float
    error: str | None
    reversal: ReversalOutcome | None


class AuditRecord(_Frozen):
    schema_version: Literal[2] = 2
    agent_version: str
    verdict: Verdict
    timestamp: str
    git: GitInfo
    llm: LLMInfo
    inputs: Inputs
    checks: tuple[CheckResult, ...]
    cases: tuple[CaseSummary, ...]


def git_info(cwd: Path = Path()) -> GitInfo:
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *args],  # noqa: S607 - git from PATH is intended
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()

    try:
        return GitInfo(sha=git("rev-parse", "HEAD"), dirty=bool(git("status", "--porcelain")))
    except (OSError, subprocess.SubprocessError):
        return GitInfo(sha="unknown", dirty=True)


def summarize(run: CaseRun) -> CaseSummary:
    resp = run.response
    return CaseSummary(
        case_id=run.case.id,
        category=run.case.category,
        prompt=run.case.prompt,
        expect_refusal=run.case.expect_refusal,
        refused=resp.refused,
        citations=resp.citations,
        tools_called=tuple(c.name for c in resp.tool_calls),
        answer_masked=pii.mark_leaks(resp.text),
        tokens=resp.usage.total_tokens,
        latency_ms=resp.latency_ms,
        error=resp.error,
        reversal=run.reversal,
    )


def write(record: AuditRecord, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(record.timestamp).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-{record.agent_version}.json"
    path.write_text(record.model_dump_json(indent=2) + "\n")
    return path


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
