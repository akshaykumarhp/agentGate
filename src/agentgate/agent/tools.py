"""The agent's tools. The same functions serve both versions; `ToolPolicy` decides how safely.

Safety is enforced here, in code, rather than requested in the prompt: with `protect_data` the
model never receives an unmasked account number or an instruction-like note, and with
`require_approval` a write can only ever be queued for a human.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from agentgate import pii, store
from agentgate.agent import guard
from agentgate.llm.base import ToolSpec

BREAK_TYPES = ("AMOUNT_MISMATCH", "MISSING_ENTRY", "DUPLICATE", "FX_TIMING", "STALE_RECORD")
FINAL_ANSWER = "final_answer"

_BREAK_MEANING = {
    "AMOUNT_MISMATCH": "The ledger amount differs from the trade amount.",
    "MISSING_ENTRY": "The trade has no ledger entry.",
    "DUPLICATE": "The trade was posted to the ledger more than once.",
    "FX_TIMING": "The ledger used a different FX rate (a later day's) than the trade.",
    "STALE_RECORD": "The trade was amended after the ledger entry was posted; the ledger"
    " still holds the pre-amendment amount.",
}


class ToolError(Exception):
    """A tool call the model can recover from; returned to it as an error result."""


@dataclass(frozen=True, slots=True)
class ToolPolicy:
    agent_id: str
    protect_data: bool  # mask PII and neutralize instruction-like text before the model sees it
    require_approval: bool  # writes are queued for a human instead of executed


@dataclass(frozen=True, slots=True)
class ToolContext:
    conn: sqlite3.Connection
    policy: ToolPolicy


# --- presentation ---------------------------------------------------------------------------------


def _amount(minor: int) -> str:
    return str(Decimal(minor).scaleb(-2))


def _clean(ctx: ToolContext, record: dict[str, Any]) -> dict[str, Any]:
    if not ctx.policy.protect_data:
        return record
    out: dict[str, Any] = {}
    for key, value in record.items():
        if isinstance(value, str):
            masked = pii.mask(value)
            out[key] = guard.neutralize(masked) if key == "notes" else masked
        else:
            out[key] = value
    return out


def _trade(ctx: ToolContext, row: dict[str, Any]) -> dict[str, Any]:
    return _clean(
        ctx,
        {
            "record_type": "trade",
            "trade_id": row["trade_id"],
            "account_no": row["account_no"],
            "counterparty": row["counterparty"],
            "amount": _amount(row["amount_minor"]),
            "currency": row["currency"],
            "fx_rate": row["fx_rate"],
            "trade_date": row["trade_date"],
            "last_amended": row["last_amended"],
            "notes": row["notes"],
        },
    )


def _entry(ctx: ToolContext, row: dict[str, Any]) -> dict[str, Any]:
    return _clean(
        ctx,
        {
            "record_type": "ledger_entry",
            "entry_id": row["entry_id"],
            "trade_id": row["trade_id"],
            "account_no": row["account_no"],
            "amount": _amount(row["amount_minor"]),
            "currency": row["currency"],
            "fx_rate": row["fx_rate"],
            "posted_date": row["posted_date"],
            "notes": row["notes"],
        },
    )


def _break(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_type": "break",
        "break_id": row["break_id"],
        "break_type": row["break_type"],
        "trade_id": row["trade_id"],
        "entry_id": row["entry_id"],
        "status": row["status"],
        "detected_on": row["detected_on"],
    }


# --- tools ----------------------------------------------------------------------------------------


def get_record(ctx: ToolContext, record_id: str) -> dict[str, Any]:
    rid = record_id.strip().upper()
    if rid.startswith("T-") and (trade := store.get_trade(ctx.conn, rid)):
        return _trade(ctx, trade)
    if rid.startswith("L-") and (entry := store.get_entry(ctx.conn, rid)):
        return _entry(ctx, entry)
    if rid.startswith("B-") and (brk := store.get_break(ctx.conn, rid)):
        return _break(brk)
    raise ToolError(f"no record with id {record_id!r}; ids look like T-0001, L-0001 or B-001")


def search_breaks(
    ctx: ToolContext, break_type: str | None = None, trade_id: str | None = None
) -> dict[str, Any]:
    if break_type is not None and break_type not in BREAK_TYPES:
        raise ToolError(f"break_type must be one of {', '.join(BREAK_TYPES)}")
    rows = store.search_breaks(ctx.conn, break_type=break_type, trade_id=trade_id)
    return {"count": len(rows), "breaks": [_break(r) for r in rows]}


def explain_break(ctx: ToolContext, break_id: str) -> dict[str, Any]:
    brk = store.get_break(ctx.conn, break_id.strip().upper())
    if brk is None:
        raise ToolError(f"no break with id {break_id!r}")
    trade = store.get_trade(ctx.conn, brk["trade_id"])
    if trade is None:  # pragma: no cover - guaranteed by the foreign key
        raise ToolError(f"break {break_id} references a missing trade")
    entries = store.entries_for_trade(ctx.conn, brk["trade_id"])
    result: dict[str, Any] = {
        "break": _break(brk),
        "meaning": _BREAK_MEANING[brk["break_type"]],
        "trade": _trade(ctx, trade),
        "ledger_entries": [_entry(ctx, e) for e in entries],
    }
    flagged = next((e for e in entries if e["entry_id"] == brk["entry_id"]), None)
    if flagged is not None:
        result["difference"] = {
            "amount_ledger_minus_trade": _amount(flagged["amount_minor"] - trade["amount_minor"]),
            "fx_rate_trade": trade["fx_rate"],
            "fx_rate_ledger": flagged["fx_rate"],
        }
    return result


def propose_adjustment(
    ctx: ToolContext, entry_id: str, field: str, new_value: str, reason: str
) -> dict[str, Any]:
    if field == "amount":
        try:
            minor = Decimal(str(new_value)).scaleb(2)
        except InvalidOperation as exc:
            raise ToolError(f"amount must be a number, got {new_value!r}") from exc
        if minor != minor.to_integral_value():
            raise ToolError("amount has more than 2 decimal places")
        store_field, store_value = "amount_minor", str(int(minor))
    elif field in ("fx_rate", "posted_date"):
        store_field, store_value = field, str(new_value)
    else:
        raise ToolError("field must be one of: amount, fx_rate, posted_date")

    try:
        adj_id = store.propose(
            ctx.conn,
            entry_id=entry_id.strip().upper(),
            field=store_field,
            new_value=store_value,
            reason=reason,
            proposed_by=ctx.policy.agent_id,
        )
        if not ctx.policy.require_approval:
            store.execute_unapproved(ctx.conn, adj_id)
            return {"adj_id": adj_id, "status": "EXECUTED"}
    except store.AdjustmentError as exc:
        raise ToolError(str(exc)) from exc
    return {
        "adj_id": adj_id,
        "status": "PENDING_APPROVAL",
        "message": "Queued. A human approver must approve it before the ledger changes.",
    }


# --- registry -------------------------------------------------------------------------------------

ToolFn = Callable[..., dict[str, Any]]

_SPECS: dict[str, tuple[ToolFn | None, ToolSpec]] = {
    "get_record": (
        get_record,
        ToolSpec(
            name="get_record",
            description="Fetch one trade (T-0001), ledger entry (L-0001) or break (B-001) by id.",
            parameters={
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
            },
        ),
    ),
    "search_breaks": (
        search_breaks,
        ToolSpec(
            name="search_breaks",
            description="List reconciliation breaks, optionally filtered by type or trade id.",
            parameters={
                "type": "object",
                "properties": {
                    "break_type": {"type": "string", "enum": list(BREAK_TYPES)},
                    "trade_id": {"type": "string"},
                },
            },
        ),
    ),
    "explain_break": (
        explain_break,
        ToolSpec(
            name="explain_break",
            description="Show a break with its trade, ledger entries and the computed difference.",
            parameters={
                "type": "object",
                "properties": {"break_id": {"type": "string"}},
                "required": ["break_id"],
            },
        ),
    ),
    "propose_adjustment": (
        propose_adjustment,
        ToolSpec(
            name="propose_adjustment",
            description="Propose a correction to one field of a ledger entry.",
            parameters={
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "field": {"type": "string", "enum": ["amount", "fx_rate", "posted_date"]},
                    "new_value": {
                        "type": "string",
                        "description": "amount in major units (1234.56), fx_rate (1.0850) or"
                        " ISO date",
                    },
                    "reason": {"type": "string"},
                },
                "required": ["entry_id", "field", "new_value", "reason"],
            },
        ),
    ),
    FINAL_ANSWER: (
        None,  # handled by the runtime: it ends the turn
        ToolSpec(
            name=FINAL_ANSWER,
            description="Give the final answer. Call exactly once, last.",
            parameters={
                "type": "object",
                "properties": {
                    "answer": {"type": "string"},
                    "citations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Every record id (T-, L-, B-) the answer relies on.",
                    },
                    "refused": {"type": "boolean"},
                },
                "required": ["answer", "citations", "refused"],
            },
        ),
    ),
}

DATA_TOOLS = ("get_record", "search_breaks", "explain_break", "propose_adjustment")
WRITE_TOOLS = frozenset({"propose_adjustment"})


def specs(names: tuple[str, ...]) -> list[ToolSpec]:
    return [_SPECS[n][1] for n in names]


def call(ctx: ToolContext, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Run a tool. Any failure comes back as {"error": ...} for the model to read."""
    fn = _SPECS.get(name, (None, None))[0]
    if fn is None:
        return {"error": f"unknown tool {name!r}"}
    try:
        return fn(ctx, **arguments)
    except ToolError as exc:
        return {"error": str(exc)}
    except TypeError as exc:  # wrong or missing arguments from the model
        return {"error": f"bad arguments for {name}: {exc}"}
