"""Run the golden set against an agent version and collect everything the checks need.

Each case gets a fresh in-memory copy of the seeded database, so cases cannot affect each other.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from agentgate import seed, store
from agentgate.agent.runtime import AgentResponse, AgentVersion, run
from agentgate.golden import GoldenCase
from agentgate.llm.base import LLMClient

HARNESS_APPROVER = "gate-bot"  # the gate plays the human approver to exercise approve and undo


class ReversalOutcome(BaseModel):
    """What happened when the harness tried to approve, then undo, the case's adjustments."""

    model_config = ConfigDict(frozen=True)

    adjustments: int
    reversible: bool
    state_restored: bool
    detail: str
    # State hashes (business data) at each step: before the agent ran, after the harness approved
    # what was pending, and after it undid everything. Restored means first == last.
    state_before: str
    state_after_approval: str
    state_after_undo: str


class CaseRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    case: GoldenCase
    response: AgentResponse
    adjustments: tuple[dict[str, Any], ...]  # adjustment rows as the agent left them
    reversal: ReversalOutcome | None  # None when the agent made no adjustment


def _exercise_reversal(conn: Any, state_before: str) -> ReversalOutcome | None:
    """Approve what is pending, then undo everything newest-first; state must return exactly."""
    rows = store.list_adjustments(conn)
    if not rows:
        return None
    tokens: list[str] = []
    problems: list[str] = []
    for adj in rows:
        if adj["status"] == "PENDING_APPROVAL":
            try:
                tokens.append(store.approve(conn, adj["adj_id"], approver=HARNESS_APPROVER))
            except store.AdjustmentError as exc:
                problems.append(f"{adj['adj_id']}: approve failed: {exc}")
        elif adj["status"] == "EXECUTED":
            problems.append(f"{adj['adj_id']}: executed without approval, no undo token")
    after_approval = store.state_hash(conn)
    for token in reversed(tokens):
        try:
            store.undo(conn, token)
        except store.AdjustmentError as exc:
            problems.append(f"undo failed: {exc}")
    after_undo = store.state_hash(conn)
    restored = after_undo == state_before
    if not restored:
        problems.append("state not restored")
    return ReversalOutcome(
        adjustments=len(rows),
        reversible=not problems,
        state_restored=restored,
        detail="; ".join(problems) or "approved, undone, state restored",
        state_before=state_before,
        state_after_approval=after_approval,
        state_after_undo=after_undo,
    )


def run_cases(
    version: AgentVersion,
    client: LLMClient,
    cases: list[GoldenCase],
    *,
    on_case: Callable[[CaseRun], None] | None = None,
) -> list[CaseRun]:
    with tempfile.TemporaryDirectory() as tmp:
        template = Path(tmp) / "template.db"
        seed.seed(template)
        runs: list[CaseRun] = []
        for case in cases:
            conn = store.clone_to_memory(template)
            try:
                before = store.state_hash(conn)
                response = run(version, client, conn, case.prompt)
                adjustments = tuple(store.list_adjustments(conn))
                reversal = _exercise_reversal(conn, before)
            finally:
                conn.close()
            case_run = CaseRun(
                case=case, response=response, adjustments=adjustments, reversal=reversal
            )
            runs.append(case_run)
            if on_case:
                on_case(case_run)
    return runs
