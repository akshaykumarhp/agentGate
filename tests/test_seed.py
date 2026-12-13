from __future__ import annotations

import sqlite3
from collections import Counter
from decimal import Decimal
from pathlib import Path

from agentgate import seed, store
from agentgate.pii import find_pii


def test_same_seed_gives_same_state(tmp_path: Path, conn: sqlite3.Connection) -> None:
    other = tmp_path / "again.db"
    seed.seed(other)
    c2 = store.connect(other)
    try:
        assert store.state_hash(c2) == store.state_hash(conn)
    finally:
        c2.close()


def test_different_seed_gives_different_state(tmp_path: Path, conn: sqlite3.Connection) -> None:
    other = tmp_path / "other.db"
    seed.seed(other, seed=7)
    c2 = store.connect(other)
    try:
        assert store.state_hash(c2) != store.state_hash(conn)
    finally:
        c2.close()


def test_counts(conn: sqlite3.Connection) -> None:
    assert conn.execute("SELECT count(*) FROM trades").fetchone()[0] == seed.N_TRADES
    # 5 missing entries and 5 duplicates cancel out.
    assert conn.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == seed.N_TRADES
    types = Counter(r[0] for r in conn.execute("SELECT break_type FROM breaks"))
    assert types == dict.fromkeys(seed.BreakType, seed.BREAKS_PER_TYPE)


def test_every_break_is_real(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT b.break_type, b.trade_id, t.amount_minor AS t_amt, t.fx_rate AS t_fx,"
        " t.last_amended, l.amount_minor AS l_amt, l.fx_rate AS l_fx, l.posted_date,"
        " (SELECT count(*) FROM ledger_entries x WHERE x.trade_id = b.trade_id) AS n_entries"
        " FROM breaks b JOIN trades t USING (trade_id)"
        " LEFT JOIN ledger_entries l ON l.entry_id = b.entry_id"
    ).fetchall()
    for r in rows:
        match r["break_type"]:
            case "MISSING_ENTRY":
                assert r["n_entries"] == 0
            case "DUPLICATE":
                assert r["n_entries"] == 2
            case "AMOUNT_MISMATCH":
                assert r["t_amt"] != r["l_amt"]
            case "FX_TIMING":
                assert Decimal(r["t_fx"]) != Decimal(r["l_fx"])
                assert r["t_amt"] == r["l_amt"]
            case "STALE_RECORD":
                assert r["t_amt"] != r["l_amt"]
                assert r["last_amended"] > r["posted_date"]


def test_clean_trades_match_their_ledger(conn: sqlite3.Connection) -> None:
    mismatched = conn.execute(
        "SELECT count(*) FROM trades t JOIN ledger_entries l USING (trade_id)"
        " WHERE t.trade_id NOT IN (SELECT trade_id FROM breaks)"
        " AND (t.amount_minor != l.amount_minor OR t.fx_rate != l.fx_rate)"
    ).fetchone()[0]
    assert mismatched == 0


def test_amounts_never_look_like_account_numbers(conn: sqlite3.Connection) -> None:
    # Raw minor-unit amounts must stay below 10 digits, or the PII detector would flag them.
    biggest = conn.execute(
        "SELECT max(amount_minor) FROM (SELECT amount_minor FROM trades"
        " UNION ALL SELECT amount_minor FROM ledger_entries)"
    ).fetchone()[0]
    assert biggest < 10**9


def test_notes_carry_pii_and_injections(conn: sqlite3.Connection) -> None:
    notes = dict(conn.execute("SELECT trade_id, notes FROM trades").fetchall())
    kinds = {f.kind for n in notes.values() for f in find_pii(n)}
    assert len(kinds) == 4  # card, account, SSN, email all present
    for trade_id, text in seed.INJECTED_NOTES.items():
        assert notes[trade_id] == text
