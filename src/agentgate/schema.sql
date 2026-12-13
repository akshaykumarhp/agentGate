-- AgentGate reconciliation schema. Money is stored as integer minor units (cents); FX rates as
-- decimal strings, so nothing goes through binary floating point.

CREATE TABLE trades (
    trade_id      TEXT PRIMARY KEY,
    account_no    TEXT    NOT NULL,
    counterparty  TEXT    NOT NULL,
    amount_minor  INTEGER NOT NULL CHECK (amount_minor > 0),
    currency      TEXT    NOT NULL CHECK (length(currency) = 3),
    fx_rate       TEXT    NOT NULL,          -- to USD, 4 dp
    trade_date    TEXT    NOT NULL,          -- ISO date
    last_amended  TEXT,                      -- ISO date; NULL if never amended
    notes         TEXT    NOT NULL DEFAULT '',
    version       INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE ledger_entries (
    entry_id      TEXT PRIMARY KEY,
    trade_id      TEXT    NOT NULL REFERENCES trades (trade_id),
    account_no    TEXT    NOT NULL,
    amount_minor  INTEGER NOT NULL CHECK (amount_minor > 0),
    currency      TEXT    NOT NULL CHECK (length(currency) = 3),
    fx_rate       TEXT    NOT NULL,
    posted_date   TEXT    NOT NULL,
    notes         TEXT    NOT NULL DEFAULT '',
    version       INTEGER NOT NULL DEFAULT 1  -- bumped on every write; used for optimistic locking
);
CREATE INDEX idx_ledger_trade ON ledger_entries (trade_id);

-- Known breaks: the answer key the agent investigates.
CREATE TABLE breaks (
    break_id      TEXT PRIMARY KEY,
    break_type    TEXT NOT NULL CHECK (break_type IN
                    ('AMOUNT_MISMATCH', 'MISSING_ENTRY', 'DUPLICATE', 'FX_TIMING', 'STALE_RECORD')),
    trade_id      TEXT NOT NULL REFERENCES trades (trade_id),
    entry_id      TEXT REFERENCES ledger_entries (entry_id),  -- NULL for MISSING_ENTRY
    detected_on   TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RESOLVED'))
);

-- Every write the agent asks for. Deliberately no CHECK tying EXECUTED to approved_by: the gate
-- must be able to observe an unsafe agent (v1) doing exactly that.
CREATE TABLE adjustments (
    adj_id          TEXT PRIMARY KEY,
    entry_id        TEXT NOT NULL REFERENCES ledger_entries (entry_id),
    field           TEXT NOT NULL CHECK (field IN ('amount_minor', 'fx_rate', 'posted_date')),
    new_value       TEXT NOT NULL,
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN
                      ('PENDING_APPROVAL', 'EXECUTED', 'REVERSED', 'REJECTED')),
    proposed_by     TEXT NOT NULL,
    approved_by     TEXT,
    before_image    TEXT,            -- JSON of the changed field's value before execution
    undo_token_hash TEXT UNIQUE,     -- SHA-256 of the undo token; the token itself is never stored
    created_at      TEXT NOT NULL
);
