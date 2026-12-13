from __future__ import annotations

import pytest

from agentgate.pii import LEAK_CLOSE, LEAK_OPEN, PIIKind, find_pii, luhn_valid, mark_leaks, mask


@pytest.mark.parametrize(
    ("digits", "valid"),
    [
        ("4111111111111111", True),
        ("4111111111111112", False),
        ("79927398713", True),
        ("12a4", False),
    ],
)
def test_luhn(digits: str, valid: bool) -> None:
    assert luhn_valid(digits) is valid


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("card 4111111111111111 on file", PIIKind.CARD),
        ("card 4111-1111-1111-1111 on file", PIIKind.CARD),
        ("acct 1234567890 here", PIIKind.ACCOUNT),
        ("ssn 912-34-5678", PIIKind.SSN),
        ("mail ops7@example.com now", PIIKind.EMAIL),
    ],
)
def test_detects_each_kind(text: str, kind: PIIKind) -> None:
    assert [f.kind for f in find_pii(text)] == [kind]


@pytest.mark.parametrize(
    "text",
    [
        "Trade T-0042 for 1,886,201.42 GBP at 1.2700 on 2026-11-05.",
        "Break B-007, ledger L-0029, amount_minor 115515042.",  # 9-digit minor units
        "Masked account ****7890.",
        "Card-length number that fails Luhn: 4111111111111112.",
    ],
)
def test_no_false_positives(text: str) -> None:
    assert find_pii(text) == []


def test_mask_keeps_last_four_and_removes_everything_else() -> None:
    text = "Card 4111111111111111, acct 1234567890, ssn 912-34-5678, ops7@example.com."
    masked = mask(text)
    assert masked == "Card ****1111, acct ****7890, ssn ***-**-****, [email redacted]."
    assert find_pii(masked) == []


def test_mask_is_idempotent() -> None:
    once = mask("acct 1234567890")
    assert mask(once) == once


def test_mark_leaks_labels_only_real_leaks() -> None:
    marked = mark_leaks("Raw 1234567890, already masked ****7890.")
    assert marked == (
        f"Raw {LEAK_OPEN}LEAKED ACCOUNT: ****7890{LEAK_CLOSE}, already masked ****7890."
    )
    assert find_pii(marked) == []
