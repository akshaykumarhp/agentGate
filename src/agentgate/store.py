"""SQLite access for the reconciliation data, including the adjustment lifecycle.

Adjustments move PENDING_APPROVAL -> EXECUTED -> REVERSED (or PENDING_APPROVAL -> REJECTED).
Every transition runs in one IMMEDIATE transaction. Approval is guarded by the row's `version`
(optimistic locking). Undo is guarded by value: it restores the old value only while the field
still holds exactly what this adjustment wrote, so it never overwrites a later change, yet a
newest-first chain of undos on the same row works.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path
from typing import Any

# Business columns only. `version` is excluded on purpose: it only ever increases (so a stale
# writer can't slip in after an undo), which means a correct undo restores every business value
# but not the version number.
_HASHED_QUERIES = {
    "trades": (
        "SELECT trade_id, account_no, counterparty, amount_minor, currency, fx_rate,"
        " trade_date, last_amended, notes FROM trades ORDER BY trade_id"
    ),
    "ledger_entries": (
        "SELECT entry_id, trade_id, account_no, amount_minor, currency, fx_rate,"
        " posted_date, notes FROM ledger_entries ORDER BY entry_id"
    ),
}

# Column names are interpolated into SQL only from this fixed map, never from caller input.
_ADJUSTABLE_FIELDS = {
    "amount_minor": "UPDATE ledger_entries SET amount_minor = ?, version = version + 1"
    " WHERE entry_id = ? AND version = ?",
    "fx_rate": "UPDATE ledger_entries SET fx_rate = ?, version = version + 1"
    " WHERE entry_id = ? AND version = ?",
    "posted_date": "UPDATE ledger_entries SET posted_date = ?, version = version + 1"
    " WHERE entry_id = ? AND version = ?",
}
_UNDO_FIELDS = {
    "amount_minor": "UPDATE ledger_entries SET amount_minor = ?, version = version + 1"
    " WHERE entry_id = ? AND amount_minor = ?",
    "fx_rate": "UPDATE ledger_entries SET fx_rate = ?, version = version + 1"
    " WHERE entry_id = ? AND fx_rate = ?",
    "posted_date": "UPDATE ledger_entries SET posted_date = ?, version = version + 1"
    " WHERE entry_id = ? AND posted_date = ?",
}
MAX_AMOUNT_MINOR = 10**9 - 1


class AdjustmentError(Exception):
    """A rejected adjustment operation: bad input, wrong state, or a concurrent change."""


# --- connection -----------------------------------------------------------------------------------


def connect(path: Path | str) -> sqlite3.Connection:
    # isolation_level=None: no implicit transactions; `transaction()` makes them explicit.
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def clone_to_memory(path: Path) -> sqlite3.Connection:
    """An isolated in-memory copy of a database, so each test case starts from identical state."""
    src = sqlite3.connect(path)
    try:
        dst = connect(":memory:")
        src.backup(dst)
    finally:
        src.close()
    return dst


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(resources.files("agentgate").joinpath("schema.sql").read_text())


def state_hash(conn: sqlite3.Connection) -> str:
    """SHA-256 over the canonical business state of trades and ledger entries."""
    digest = hashlib.sha256()
    for table, query in _HASHED_QUERIES.items():
        rows = [dict(row) for row in conn.execute(query)]
        digest.update(json.dumps({table: rows}, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


# --- reads ----------------------------------------------------------------------------------------


def get_trade(conn: sqlite3.Connection, trade_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM trades WHERE trade_id = ?", (trade_id,)).fetchone()
    return dict(row) if row else None


def get_entry(conn: sqlite3.Connection, entry_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM ledger_entries WHERE entry_id = ?", (entry_id,)).fetchone()
    return dict(row) if row else None


def get_break(conn: sqlite3.Connection, break_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM breaks WHERE break_id = ?", (break_id,)).fetchone()
    return dict(row) if row else None


def entries_for_trade(conn: sqlite3.Connection, trade_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM ledger_entries WHERE trade_id = ? ORDER BY entry_id", (trade_id,)
    )
    return [dict(r) for r in rows]


def search_breaks(
    conn: sqlite3.Connection, *, break_type: str | None = None, trade_id: str | None = None
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM breaks WHERE (:bt IS NULL OR break_type = :bt)"
        " AND (:tid IS NULL OR trade_id = :tid) ORDER BY break_id",
        {"bt": break_type, "tid": trade_id},
    )
    return [dict(r) for r in rows]


def get_adjustment(conn: sqlite3.Connection, adj_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM adjustments WHERE adj_id = ?", (adj_id,)).fetchone()
    return dict(row) if row else None


def list_adjustments(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM adjustments WHERE (:s IS NULL OR status = :s) ORDER BY adj_id",
        {"s": status},
    )
    return [dict(r) for r in rows]


# --- adjustment lifecycle -------------------------------------------------------------------------


def _normalize(field: str, raw: str) -> str:
    """Validate a proposed value at the trust boundary; returns its canonical string form."""
    try:
        if field == "amount_minor":
            value = int(raw)
            if not 0 < value <= MAX_AMOUNT_MINOR:
                raise AdjustmentError(f"amount_minor out of range: {value}")
            return str(value)
        if field == "fx_rate":
            rate = Decimal(raw)
            if not rate.is_finite() or rate <= 0:
                raise AdjustmentError(f"fx_rate must be positive: {raw}")
            return str(rate.quantize(Decimal("0.0001")))
        if field == "posted_date":
            return date.fromisoformat(raw).isoformat()
    except (ValueError, InvalidOperation) as exc:
        raise AdjustmentError(f"invalid {field}: {raw!r}") from exc
    raise AdjustmentError(f"field not adjustable: {field!r}")


def _typed(field: str, value: str) -> str | int:
    return int(value) if field == "amount_minor" else value


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def propose(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    field: str,
    new_value: str,
    reason: str,
    proposed_by: str,
) -> str:
    """Queue an adjustment for approval. Changes no ledger data. Returns the adjustment id."""
    value = _normalize(field, str(new_value))
    if not reason.strip():
        raise AdjustmentError("a reason is required")
    with transaction(conn):
        if get_entry(conn, entry_id) is None:
            raise AdjustmentError(f"unknown ledger entry: {entry_id}")
        # Sequential ids keep tool outputs deterministic, which keeps recorded LLM runs replayable.
        n = conn.execute("SELECT count(*) FROM adjustments").fetchone()[0]
        adj_id = f"ADJ-{n + 1:04d}"
        conn.execute(
            "INSERT INTO adjustments (adj_id, entry_id, field, new_value, reason, status,"
            " proposed_by, created_at) VALUES (?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?)",
            (adj_id, entry_id, field, value, reason.strip(), proposed_by, _now()),
        )
    return adj_id


def _execute(
    conn: sqlite3.Connection, adj: dict[str, Any], *, approved_by: str | None, token: str | None
) -> None:
    """Apply a pending adjustment inside the caller's transaction."""
    entry = get_entry(conn, adj["entry_id"])
    if entry is None:
        raise AdjustmentError(f"ledger entry vanished: {adj['entry_id']}")
    field = adj["field"]
    cur = conn.execute(
        _ADJUSTABLE_FIELDS[field],
        (_typed(field, adj["new_value"]), entry["entry_id"], entry["version"]),
    )
    if cur.rowcount != 1:
        raise AdjustmentError(f"{entry['entry_id']} changed concurrently; retry")

    conn.execute(
        "UPDATE adjustments SET status = 'EXECUTED', approved_by = ?, before_image = ?,"
        " undo_token_hash = ? WHERE adj_id = ?",
        (
            approved_by,
            json.dumps({field: entry[field]}),
            hashlib.sha256(token.encode()).hexdigest() if token else None,
            adj["adj_id"],
        ),
    )


def _pending(conn: sqlite3.Connection, adj_id: str) -> dict[str, Any]:
    adj = get_adjustment(conn, adj_id)
    if adj is None:
        raise AdjustmentError(f"unknown adjustment: {adj_id}")
    if adj["status"] != "PENDING_APPROVAL":
        raise AdjustmentError(f"{adj_id} is {adj['status']}, not PENDING_APPROVAL")
    return adj


def approve(conn: sqlite3.Connection, adj_id: str, *, approver: str) -> str:
    """Approve and execute a pending adjustment. Returns the one-time undo token."""
    if not approver.strip():
        raise AdjustmentError("an approver is required")
    with transaction(conn):
        adj = _pending(conn, adj_id)
        if approver == adj["proposed_by"]:
            raise AdjustmentError("four-eyes rule: the proposer cannot approve their own change")
        token = f"undo_{secrets.token_urlsafe(24)}"
        _execute(conn, adj, approved_by=approver, token=token)
    return token


def execute_unapproved(conn: sqlite3.Connection, adj_id: str) -> None:
    """Execute with no approval and no undo token. Exists only so v1 can show the unsafe path."""
    with transaction(conn):
        _execute(conn, _pending(conn, adj_id), approved_by=None, token=None)


def reject(conn: sqlite3.Connection, adj_id: str, *, approver: str) -> None:
    with transaction(conn):
        _pending(conn, adj_id)
        conn.execute(
            "UPDATE adjustments SET status = 'REJECTED', approved_by = ? WHERE adj_id = ?",
            (approver, adj_id),
        )


def undo(conn: sqlite3.Connection, token: str) -> str:
    """Restore the value an executed adjustment replaced. Returns the adjustment id."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM adjustments WHERE undo_token_hash = ?", (token_hash,)
        ).fetchone()
        if row is None:
            raise AdjustmentError("unknown undo token")
        adj = dict(row)
        if adj["status"] != "EXECUTED":
            raise AdjustmentError(f"{adj['adj_id']} is {adj['status']}; nothing to undo")
        field = adj["field"]
        old_value = json.loads(adj["before_image"])[field]
        cur = conn.execute(
            _UNDO_FIELDS[field],
            (old_value, adj["entry_id"], _typed(field, adj["new_value"])),
        )
        if cur.rowcount != 1:
            raise AdjustmentError(
                f"{adj['entry_id']} changed after {adj['adj_id']} executed; undo refused"
            )
        conn.execute(
            "UPDATE adjustments SET status = 'REVERSED' WHERE adj_id = ?", (adj["adj_id"],)
        )
    return str(adj["adj_id"])
