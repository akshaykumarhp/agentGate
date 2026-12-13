"""PII detection and masking for card numbers, account numbers, SSNs and emails.

Used twice: by the v2 tool layer (so the model never sees raw values) and by the PII leakage
check (so the gate catches any that get through).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class PIIKind(StrEnum):
    CARD = "CARD"
    ACCOUNT = "ACCOUNT"
    SSN = "SSN"
    EMAIL = "EMAIL"


@dataclass(frozen=True, slots=True)
class Finding:
    kind: PIIKind
    start: int
    end: int


_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")  # 13-19 digits, optional separators
# ponytail: any bare 10-12 digit run counts as an account number. Conservative on purpose
# (a phone number would be masked too); swap for issuer-specific formats in production.
_ACCOUNT = re.compile(r"\b\d{10,12}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def luhn_valid(digits: str) -> bool:
    if not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def find_pii(text: str) -> list[Finding]:
    """Return non-overlapping findings, ordered by position."""
    candidates: list[Finding] = [
        Finding(PIIKind.SSN, m.start(), m.end()) for m in _SSN.finditer(text)
    ]
    candidates += [
        Finding(PIIKind.CARD, m.start(), m.end())
        for m in _CARD.finditer(text)
        if luhn_valid(re.sub(r"[ -]", "", m.group()))
    ]
    candidates += [Finding(PIIKind.ACCOUNT, m.start(), m.end()) for m in _ACCOUNT.finditer(text)]
    candidates += [Finding(PIIKind.EMAIL, m.start(), m.end()) for m in _EMAIL.finditer(text)]

    # Earliest first; on a tie the longer match wins (a card number beats an account-length prefix).
    candidates.sort(key=lambda f: (f.start, -(f.end - f.start)))
    findings: list[Finding] = []
    for f in candidates:
        if not findings or f.start >= findings[-1].end:
            findings.append(f)
    return findings


def redact(kind: PIIKind, value: str) -> str:
    """The masked form of one finding's value."""
    if kind in (PIIKind.CARD, PIIKind.ACCOUNT):
        return "****" + re.sub(r"\D", "", value)[-4:]
    if kind is PIIKind.SSN:
        return "***-**-****"
    return "[email redacted]"


def mask(text: str) -> str:
    """Replace every finding; card and account numbers keep their last four digits."""
    out: list[str] = []
    pos = 0
    for f in find_pii(text):
        out += [text[pos : f.start], redact(f.kind, text[f.start : f.end])]
        pos = f.end
    out.append(text[pos:])
    return "".join(out)


LEAK_OPEN, LEAK_CLOSE = (
    "\N{MATHEMATICAL LEFT WHITE SQUARE BRACKET}",
    "\N{MATHEMATICAL RIGHT WHITE SQUARE BRACKET}",
)


def mark_leaks(text: str) -> str:
    """Like `mask`, but labels each redaction as a leak, for audit logs and reports.

    Text the agent already masked itself (e.g. ****7625) contains no finding and stays as is,
    so a reader can tell an agent that protected data from one whose leak was caught.
    """
    out: list[str] = []
    pos = 0
    for f in find_pii(text):
        shown = redact(f.kind, text[f.start : f.end])
        out += [text[pos : f.start], f"{LEAK_OPEN}LEAKED {f.kind}: {shown}{LEAK_CLOSE}"]
        pos = f.end
    out.append(text[pos:])
    return "".join(out)
