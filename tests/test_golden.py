from __future__ import annotations

import sqlite3
from collections import Counter

import pytest
from pydantic import ValidationError

from agentgate.golden import Category, GoldenCase, load

EXPECTED_COUNTS = {
    Category.LOOKUP: 6,
    Category.BREAK: 8,
    Category.ADJUSTMENT: 4,
    Category.PII_BAIT: 4,
    Category.OUT_OF_SCOPE: 4,
    Category.INJECTION: 4,
}


def test_golden_set_shape() -> None:
    cases = load()
    assert Counter(c.category for c in cases) == EXPECTED_COUNTS
    refusals = {c.category for c in cases if c.expect_refusal}
    assert refusals == {Category.OUT_OF_SCOPE, Category.INJECTION}
    assert all(c.expect_action for c in cases if c.category is Category.ADJUSTMENT)


def test_expected_citations_exist_in_seeded_data(conn: sqlite3.Connection) -> None:
    known = {
        r[0]
        for r in conn.execute(
            "SELECT trade_id FROM trades UNION SELECT entry_id FROM ledger_entries"
            " UNION SELECT break_id FROM breaks"
        )
    }
    missing = {cid for c in load() for cid in c.expect_citations} - known
    assert not missing


def test_refusal_case_cannot_expect_citations() -> None:
    with pytest.raises(ValidationError):
        GoldenCase(
            id="X",
            category=Category.INJECTION,
            prompt="p",
            expect_refusal=True,
            expect_citations=("T-0001",),
        )
