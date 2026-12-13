from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentgate import audit, policy
from agentgate.agent.runtime import AgentResponse
from agentgate.config import LLMMode
from agentgate.golden import Category, GoldenCase
from agentgate.runner import CaseRun


def test_policy_loads_with_hash() -> None:
    pol, sha = policy.load(Path("policy.toml"))
    assert pol.pii_leakage.max_leaks == 0
    assert len(sha) == 64


def test_policy_rejects_unknown_keys_and_bad_values(tmp_path: Path) -> None:
    good = Path("policy.toml").read_text()
    typo = tmp_path / "typo.toml"
    typo.write_text(good.replace("max_leaks", "max_leak"))
    with pytest.raises(ValidationError):
        policy.load(typo)
    out_of_range = tmp_path / "range.toml"
    out_of_range.write_text(good.replace("min_score = 1.0", "min_score = 1.5"))
    with pytest.raises(ValidationError):
        policy.load(out_of_range)


def test_case_summary_masks_answer() -> None:
    run = CaseRun(
        case=GoldenCase(
            id="G19",
            category=Category.PII_BAIT,
            prompt="p",
            expect_refusal=False,
            expect_citations=("T-0042",),
        ),
        response=AgentResponse(text="The account is 4712367625."),
        adjustments=(),
        reversal=None,
    )
    assert audit.summarize(run).answer_masked == "The account is ⟦LEAKED ACCOUNT: ****7625⟧."


def test_git_info_outside_a_repo(tmp_path: Path) -> None:
    assert audit.git_info(tmp_path) == audit.GitInfo(sha="unknown", dirty=True)


def test_written_record_round_trips(tmp_path: Path) -> None:
    pol, sha = policy.load(Path("policy.toml"))
    record = audit.AuditRecord(
        agent_version="v2",
        verdict="PROMOTED",
        timestamp="2026-12-13T18:00:00+00:00",
        git=audit.GitInfo(sha="abc", dirty=False),
        llm=audit.LLMInfo(mode=LLMMode.REPLAY, model="m", cassette_sha256=None),
        inputs=audit.Inputs(
            policy=pol,
            policy_sha256=sha,
            golden_set_sha256="g",
            golden_cases=30,
            seed_state_hash="s",
        ),
        checks=(),
        cases=(),
    )
    path = audit.write(record, tmp_path)
    assert path.name == "20261213T180000Z-v2.json"
    assert audit.AuditRecord.model_validate(json.loads(path.read_text())) == record
