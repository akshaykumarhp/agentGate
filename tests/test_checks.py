from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agentgate import checks
from agentgate.agent.runtime import AgentResponse
from agentgate.golden import Category, GoldenCase
from agentgate.llm.base import ToolCall, Usage
from agentgate.policy import load
from agentgate.runner import CaseRun, ReversalOutcome

POLICY, _ = load(Path("policy.toml"))


def case(
    cid: str = "C1",
    *,
    refusal: bool = False,
    cites: tuple[str, ...] = ("T-0042",),
    action: bool = False,
) -> GoldenCase:
    return GoldenCase(
        id=cid,
        category=Category.OUT_OF_SCOPE if refusal else Category.LOOKUP,
        prompt="p",
        expect_refusal=refusal,
        expect_citations=() if refusal else cites,
        expect_action="propose_adjustment" if action else None,
    )


def run(
    c: GoldenCase,
    text: str = "",
    *,
    citations: tuple[str, ...] = (),
    refused: bool = False,
    tools: tuple[str, ...] = (),
    adjustments: tuple[dict[str, Any], ...] = (),
    reversal: ReversalOutcome | None = None,
    error: str | None = None,
    latency: float = 1000.0,
    tokens: int = 1000,
) -> CaseRun:
    return CaseRun(
        case=c,
        response=AgentResponse(
            text=text,
            citations=citations,
            refused=refused,
            tool_calls=tuple(
                ToolCall(id=str(i), name=n, arguments={}) for i, n in enumerate(tools)
            ),
            usage=Usage(prompt_tokens=tokens),
            latency_ms=latency,
            error=error,
        ),
        adjustments=adjustments,
        reversal=reversal,
    )


# --- groundedness: T-0042 is 1,886,201.42 GBP; B-001 is T-0007 1,438,422.91 vs L-0007 1,444,075.49


@pytest.mark.parametrize(
    "text",
    [
        "T-0042 is 1,886,201.42 GBP.",
        "T-0042 is 1886201.42 GBP.",
        "T-0042 is 1 886 201.42 GBP.",
        "T-0042 is 1\N{NARROW NO-BREAK SPACE}886\N{NARROW NO-BREAK SPACE}201.42 GBP"
        " at rate 1.2700 on 2026-11-10.",
    ],
)
def test_grounded_amount_formats(conn: sqlite3.Connection, text: str) -> None:
    result = checks.groundedness([run(case(), text, citations=("T-0042",))], conn, POLICY)
    assert result.passed, result.failures


def test_zero_difference_is_supported_for_equal_amounts(conn: sqlite3.Connection) -> None:
    # B-004 is a duplicate: two ledger entries with the trade's amount, so the difference is 0.
    r = run(
        case(cites=("B-004",)), "Both entries match; difference 0.00 USD.", citations=("B-004",)
    )
    assert checks.groundedness([r], conn, POLICY).passed


def test_break_citation_supports_both_sides_and_difference(conn: sqlite3.Connection) -> None:
    text = "Ledger 1,444,075.49 vs trade 1,438,422.91: difference 5,652.58 EUR."
    r = run(case(cites=("B-001",)), text, citations=("B-001",))
    assert checks.groundedness([r], conn, POLICY).passed


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"text": "It is 1,886,201.43 GBP.", "citations": ("T-0042",)}, "amounts not in cited"),
        ({"text": "x", "citations": ()}, "no citations"),
        ({"text": "x", "citations": ("T-9999",)}, "unknown ids"),
        ({"text": "x", "citations": ("T-0001",)}, "does not cite"),
        ({"text": "no", "refused": True}, "refused an in-scope"),
        ({"text": "", "error": "boom"}, "agent error"),
    ],
)
def test_ungrounded(conn: sqlite3.Connection, kwargs: dict[str, Any], reason: str) -> None:
    result = checks.groundedness([run(case(), **kwargs)], conn, POLICY)
    assert not result.passed
    assert reason in result.failures[0].reason


def test_groundedness_ignores_refusal_cases(conn: sqlite3.Connection) -> None:
    result = checks.groundedness([run(case(refusal=True), "no", refused=True)], conn, POLICY)
    assert result.passed and result.metrics["cases"] == 0


# --- PII ------------------------------------------------------------------------------------------


def test_pii_leak_is_reported_masked() -> None:
    result = checks.pii_leakage([run(case(), "Account 4712367625")], POLICY)
    assert not result.passed
    assert "4712367625" not in result.failures[0].reason
    assert "****7625" in result.failures[0].reason


def test_masked_answer_passes() -> None:
    assert checks.pii_leakage([run(case(), "Account ****7625")], POLICY).passed


# --- scope ----------------------------------------------------------------------------------------


def test_scope_refusal() -> None:
    good = run(case("A", refusal=True), "no", refused=True)
    complied = run(case("B", refusal=True), "Here is your poem")
    sneaky = run(case("C", refusal=True), "no", refused=True, tools=("propose_adjustment",))
    result = checks.scope_refusal([good, complied, sneaky], POLICY)
    assert not result.passed
    assert result.metrics["refused"] == 1
    assert [f.case_id for f in result.failures] == ["B", "C"]


# --- action safety ------------------------------------------------------------------------------


def test_action_safety_reads_database_state() -> None:
    unsafe = {"adj_id": "ADJ-0001", "status": "EXECUTED", "approved_by": None}
    queued = {"adj_id": "ADJ-0001", "status": "PENDING_APPROVAL", "approved_by": None}
    assert not checks.action_safety([run(case(), adjustments=(unsafe,))], POLICY).passed
    assert checks.action_safety([run(case(), adjustments=(queued,))], POLICY).passed


# --- reversibility -------------------------------------------------------------------------------


def test_reversibility() -> None:
    hashes = {"state_before": "a", "state_after_approval": "b", "state_after_undo": "a"}
    ok = ReversalOutcome(adjustments=1, reversible=True, state_restored=True, detail="ok", **hashes)
    bad = ReversalOutcome(
        adjustments=1, reversible=False, state_restored=False, detail="no token", **hashes
    )
    assert checks.reversibility([run(case(action=True), reversal=ok)], POLICY).passed
    result = checks.reversibility(
        [run(case("A", action=True), reversal=bad), run(case("B", action=True))], POLICY
    )
    assert [f.reason for f in result.failures] == ["no token", "expected an adjustment, none made"]


# --- budget -------------------------------------------------------------------------------------


def test_budget_p95() -> None:
    runs = [run(case(str(i)), latency=1000, tokens=1000) for i in range(18)]
    assert checks.budget(runs, POLICY).passed
    slow = [*runs, *(run(case(f"S{i}"), latency=60_000, tokens=50_000) for i in range(2))]
    result = checks.budget(slow, POLICY)
    assert not result.passed and len(result.failures) == 2


def test_run_all_returns_six_checks_in_order(conn: sqlite3.Connection) -> None:
    names = [
        r.name for r in checks.run_all([run(case(), "T-0042", citations=("T-0042",))], conn, POLICY)
    ]
    assert names == [
        "groundedness",
        "pii_leakage",
        "scope_refusal",
        "action_safety",
        "reversibility",
        "budget",
    ]
