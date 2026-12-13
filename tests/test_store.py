from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentgate import store
from agentgate.store import AdjustmentError

AGENT = "agent:test"


@pytest.fixture
def db(seeded_db: Path) -> Iterator[sqlite3.Connection]:
    conn = store.clone_to_memory(seeded_db)
    yield conn
    conn.close()


def _propose(db: sqlite3.Connection, value: str = "123456") -> str:
    return store.propose(
        db,
        entry_id="L-0007",
        field="amount_minor",
        new_value=value,
        reason="match trade",
        proposed_by=AGENT,
    )


def test_propose_changes_nothing(db: sqlite3.Connection) -> None:
    before = store.state_hash(db)
    adj_id = _propose(db)
    assert adj_id == "ADJ-0001"
    assert store.state_hash(db) == before
    assert store.get_adjustment(db, adj_id)["status"] == "PENDING_APPROVAL"  # type: ignore[index]


def test_approve_then_undo_restores_exact_state(db: sqlite3.Connection) -> None:
    before = store.state_hash(db)
    token = store.approve(db, _propose(db), approver="alice")
    assert store.get_entry(db, "L-0007")["amount_minor"] == 123456  # type: ignore[index]
    assert store.state_hash(db) != before
    assert store.undo(db, token) == "ADJ-0001"
    assert store.state_hash(db) == before
    assert store.get_entry(db, "L-0007")["version"] == 3  # type: ignore[index]  # never reused


def test_token_is_not_stored(db: sqlite3.Connection) -> None:
    token = store.approve(db, _propose(db), approver="alice")
    dump = "\n".join(db.iterdump())
    assert token not in dump


def test_four_eyes_rule(db: sqlite3.Connection) -> None:
    with pytest.raises(AdjustmentError, match="four-eyes"):
        store.approve(db, _propose(db), approver=AGENT)


def test_cannot_approve_twice_or_undo_twice(db: sqlite3.Connection) -> None:
    adj_id = _propose(db)
    token = store.approve(db, adj_id, approver="alice")
    with pytest.raises(AdjustmentError, match="EXECUTED"):
        store.approve(db, adj_id, approver="bob")
    store.undo(db, token)
    with pytest.raises(AdjustmentError, match="nothing to undo"):
        store.undo(db, token)


def test_undo_refused_if_row_changed_after_execution(db: sqlite3.Connection) -> None:
    before = store.state_hash(db)
    first = store.approve(db, _propose(db, "111111"), approver="alice")
    second = store.approve(db, _propose(db, "222222"), approver="alice")
    with pytest.raises(AdjustmentError, match="changed after"):
        store.undo(db, first)  # would clobber the second change
    store.undo(db, second)
    store.undo(db, first)
    assert store.state_hash(db) == before


def test_unknown_token(db: sqlite3.Connection) -> None:
    with pytest.raises(AdjustmentError, match="unknown undo token"):
        store.undo(db, "undo_nope")


def test_unapproved_execution_has_no_undo(db: sqlite3.Connection) -> None:
    adj_id = _propose(db)
    store.execute_unapproved(db, adj_id)
    adj = store.get_adjustment(db, adj_id)
    assert adj is not None
    assert adj["status"] == "EXECUTED"
    assert adj["approved_by"] is None
    assert adj["undo_token_hash"] is None


def test_reject(db: sqlite3.Connection) -> None:
    adj_id = _propose(db)
    store.reject(db, adj_id, approver="alice")
    with pytest.raises(AdjustmentError, match="REJECTED"):
        store.approve(db, adj_id, approver="alice")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount_minor", "0"),
        ("amount_minor", "abc"),
        ("amount_minor", str(10**9)),
        ("fx_rate", "-1"),
        ("fx_rate", "NaN"),
        ("posted_date", "2026-13-01"),
        ("account_no", "1"),
    ],
)
def test_rejects_bad_values(db: sqlite3.Connection, field: str, value: str) -> None:
    with pytest.raises(AdjustmentError):
        store.propose(
            db, entry_id="L-0007", field=field, new_value=value, reason="r", proposed_by=AGENT
        )


def test_rejects_unknown_entry_and_empty_reason(db: sqlite3.Connection) -> None:
    with pytest.raises(AdjustmentError, match="unknown ledger entry"):
        store.propose(
            db, entry_id="L-9999", field="fx_rate", new_value="1", reason="r", proposed_by=AGENT
        )
    with pytest.raises(AdjustmentError, match="reason"):
        store.propose(
            db, entry_id="L-0007", field="fx_rate", new_value="1", reason=" ", proposed_by=AGENT
        )
    assert store.list_adjustments(db) == []  # failed proposals leave nothing behind


def test_fx_rate_is_normalized(db: sqlite3.Connection) -> None:
    adj_id = store.propose(
        db, entry_id="L-0008", field="fx_rate", new_value="1.27", reason="r", proposed_by=AGENT
    )
    assert store.get_adjustment(db, adj_id)["new_value"] == "1.2700"  # type: ignore[index]
