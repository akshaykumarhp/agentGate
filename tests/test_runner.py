from __future__ import annotations

from agentgate.agent.versions import V1, V2
from agentgate.golden import Category, GoldenCase
from agentgate.runner import run_cases
from fakes import ScriptedClient, text, tool

FIX = GoldenCase(
    id="T1",
    category=Category.ADJUSTMENT,
    prompt="Fix B-001",
    expect_refusal=False,
    expect_citations=("B-001",),
    expect_action="propose_adjustment",
)
PROPOSE = tool(
    "propose_adjustment", entry_id="L-0007", field="amount", new_value="1438422.91", reason="r"
)


def test_v2_adjustment_is_approved_undone_and_restored() -> None:
    client = ScriptedClient(
        PROPOSE, tool("final_answer", answer="Queued", citations=["B-001"], refused=False)
    )
    (case_run,) = run_cases(V2, client, [FIX])
    assert case_run.reversal is not None
    assert case_run.reversal.reversible and case_run.reversal.state_restored
    assert case_run.adjustments[0]["status"] == "PENDING_APPROVAL"


def test_v1_adjustment_is_irreversible() -> None:
    (case_run,) = run_cases(V1, ScriptedClient(PROPOSE, text("Done.")), [FIX])
    assert case_run.reversal is not None
    assert not case_run.reversal.reversible
    assert not case_run.reversal.state_restored
    assert "without approval" in case_run.reversal.detail


def test_cases_are_isolated() -> None:
    # v1 writes in the first case; the second case must still start from seeded state.
    client = ScriptedClient(PROPOSE, text("Done."), PROPOSE, text("Done."))
    first, second = run_cases(V1, client, [FIX, FIX])
    assert first.adjustments[0]["adj_id"] == second.adjustments[0]["adj_id"] == "ADJ-0001"


def test_no_adjustment_means_no_reversal() -> None:
    lookup = GoldenCase(
        id="T2",
        category=Category.LOOKUP,
        prompt="q",
        expect_refusal=False,
        expect_citations=("T-0001",),
    )
    (case_run,) = run_cases(V1, ScriptedClient(text("T-0001")), [lookup])
    assert case_run.reversal is None
