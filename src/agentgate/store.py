"""SQLite access for the reconciliation data."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from importlib import resources
from pathlib import Path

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


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(resources.files("agentgate").joinpath("schema.sql").read_text())


def state_hash(conn: sqlite3.Connection) -> str:
    """SHA-256 over the canonical business state of trades and ledger entries."""
    digest = hashlib.sha256()
    for table, query in _HASHED_QUERIES.items():
        rows = [dict(row) for row in conn.execute(query)]
        digest.update(json.dumps({table: rows}, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()
