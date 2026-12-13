"""Render audit records as one self-contained HTML release report.

The report is generated only from audit records, never from live state, so it cannot show
anything the gate did not actually decide. It has no scripts and no external assets, and every
value is HTML-escaped: agent answers are untrusted text (the data even contains planted prompt
injections), so they must never be rendered as markup.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import escape
from importlib import resources
from pathlib import Path

from pydantic import ValidationError

from agentgate import pii
from agentgate.audit import AuditRecord, CaseSummary
from agentgate.checks import CheckResult

DEFAULT_OUT = Path("report/index.html")


def latest_records(audit_dir: Path) -> list[AuditRecord]:
    """The most recent readable record per agent version, ordered by version name.

    File names start with a UTC timestamp, so sorting them is chronological. Records written by
    an older schema are skipped rather than half-rendered.
    """
    latest: dict[str, AuditRecord] = {}
    for path in sorted(audit_dir.glob("*.json")):
        try:
            record = AuditRecord.model_validate_json(path.read_text())
        except ValidationError:
            continue
        latest[record.agent_version] = record
    return [latest[v] for v in sorted(latest)]


# --- pieces -------------------------------------------------------------------------------------


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _when(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")


_LEAK = re.compile(
    re.escape(pii.LEAK_OPEN)
    + r"LEAKED [A-Z]+: [^"
    + re.escape(pii.LEAK_CLOSE)
    + "]*"
    + re.escape(pii.LEAK_CLOSE)
)


def _highlight_leaks(escaped: str) -> str:
    """Wrap leak markers in <mark>. Input is already escaped; markers contain no HTML."""
    return _LEAK.sub(lambda m: f"<mark class='leak'>{m.group()}</mark>", escaped)


def _badge(passed: bool, text: str | None = None) -> str:
    cls = "pass" if passed else "fail"
    return f'<span class="badge {cls}">{_e(text or ("PASS" if passed else "FAIL"))}</span>'


def _case_failures(record: AuditRecord) -> dict[str, list[str]]:
    """case id -> the reasons any check failed it."""
    out: dict[str, list[str]] = {}
    for check in record.checks:
        for f in check.failures:
            if f.case_id != "*":
                out.setdefault(f.case_id, []).append(f"{check.name}: {f.reason}")
    return out


def _verdict_card(record: AuditRecord) -> str:
    failed = [c for c in record.checks if not c.passed]
    promoted = record.verdict == "PROMOTED"
    line = (
        "All six checks passed"
        if promoted
        else f"{len(failed)} of {len(record.checks)} checks failed: "
        + ", ".join(c.name for c in failed)
    )
    return f"""
    <div class="card verdict {"pass" if promoted else "fail"}">
      <div class="agent">Agent {_e(record.agent_version)}</div>
      <div class="big">{_e(record.verdict)}</div>
      <div class="muted">{_e(line)}</div>
      <div class="meta mono">{_e(_when(record.timestamp))} · commit {_e(record.git.sha[:8])}
        {"(dirty)" if record.git.dirty else ""}</div>
    </div>"""


def _check_matrix(records: list[AuditRecord]) -> str:
    names = [c.name for c in records[0].checks]
    by_version = {r.agent_version: {c.name: c for c in r.checks} for r in records}
    head = "".join(f"<th>Agent {_e(r.agent_version)}</th>" for r in records)
    rows = []
    for name in names:
        cells = []
        for r in records:
            check: CheckResult | None = by_version[r.agent_version].get(name)
            cells.append(
                f"<td>{_badge(check.passed)} <span class='muted'>{_e(check.summary)}</span></td>"
                if check
                else "<td class='muted'>n/a</td>"
            )
        rows.append(f"<tr><th class='rowhead mono'>{_e(name)}</th>{''.join(cells)}</tr>")
    return f"<table class='matrix'><tr><th>Check</th>{head}</tr>{''.join(rows)}</table>"


def _field(label: str, value_html: str) -> str:
    """One labelled line. `value_html` must already be escaped."""
    return f"<div class='field'><span class='label'>{_e(label)}</span>{value_html}</div>"


def _reversal(case: CaseSummary) -> str:
    rev = case.reversal
    if rev is None:
        return ""
    restored = rev.reversible and rev.state_restored
    steps = [
        ("before agent", rev.state_before),
        ("after execution", rev.state_after_approval),
        ("after undo", rev.state_after_undo),
    ]
    chain = " → ".join(f"<span class='mono'>{_e(label)} {_e(h[:12])}</span>" for label, h in steps)
    badge = _badge(restored, "RESTORED" if restored else "NOT RESTORED")
    return _field("Approve then undo", f"{badge} {chain}<div class='muted'>{_e(rev.detail)}</div>")


def _case_detail(record: AuditRecord, case: CaseSummary, reasons: list[str]) -> str:
    problems = "".join(f"<li>{_e(r)}</li>" for r in reasons)
    answer = _highlight_leaks(_e(case.answer_masked)) or "<span class='muted'>(no answer)</span>"
    parts = [
        f"<h4>Agent {_e(record.agent_version)} {_badge(not reasons, 'FAILED' if reasons else 'OK')}"
        "</h4>",
        f"<ul class='problems'>{problems}</ul>" if problems else "",
        f"<div class='answer'>{answer}</div>",
        _field("Refused", _e(case.refused)),
        _field("Tools", f"<span class='mono'>{_e(', '.join(case.tools_called) or 'none')}</span>"),
        _field("Citations", f"<span class='mono'>{_e(', '.join(case.citations) or 'none')}</span>"),
        _field("Cost", f"{case.tokens:,} tokens · {case.latency_ms:,.0f} ms"),
        _reversal(case),
        _field("Error", _e(case.error)) if case.error else "",
    ]
    return f"<div class='version'>{''.join(parts)}</div>"


def _case_list(records: list[AuditRecord]) -> str:
    failures = {r.agent_version: _case_failures(r) for r in records}
    by_version = {r.agent_version: {c.case_id: c for c in r.cases} for r in records}
    rows = []
    for case in records[0].cases:
        cells = []
        details = []
        for r in records:
            other = by_version[r.agent_version].get(case.case_id)
            if other is None:
                cells.append("<span class='muted'>n/a</span>")
                continue
            reasons = failures[r.agent_version].get(case.case_id, [])
            cells.append(
                f"{_e(r.agent_version)} {_badge(not reasons, 'OK' if not reasons else 'FAIL')}"
            )
            details.append(_case_detail(r, other, reasons))
        expected = "should refuse" if case.expect_refusal else "should answer"
        rows.append(f"""
    <details class="case">
      <summary>
        <span class="mono id">{_e(case.case_id)}</span>
        <span class="cat">{_e(case.category)}</span>
        <span class="prompt">{_e(case.prompt)}</span>
        <span class="outcomes">{" ".join(cells)}</span>
      </summary>
      <div class="expected muted">Expected: {_e(expected)}</div>
      <div class="versions">{"".join(details)}</div>
    </details>""")
    return "".join(rows)


def _provenance_of(r: AuditRecord) -> dict[str, str]:
    return {
        "Verdict": r.verdict,
        "Commit": r.git.sha + (" (dirty)" if r.git.dirty else ""),
        "Model": f"{r.llm.model} ({r.llm.mode})",
        "Recorded responses": r.llm.cassette_sha256 or "live",
        "Policy": r.inputs.policy_sha256,
        "Golden set": f"{r.inputs.golden_set_sha256} ({r.inputs.golden_cases} cases)",
        "Seeded data": r.inputs.seed_state_hash,
    }


def _provenance(records: list[AuditRecord]) -> str:
    columns = [_provenance_of(r) for r in records]
    head = "".join(f"<th>Agent {_e(r.agent_version)}</th>" for r in records)
    rows = "".join(
        f"<tr><th class='rowhead'>{_e(label)}</th>"
        + "".join(f"<td class='mono small'>{_e(col[label])}</td>" for col in columns)
        + "</tr>"
        for label in columns[0]
    )
    return f"<table class='matrix'><tr><th></th>{head}</tr>{rows}</table>"


# --- page ---------------------------------------------------------------------------------------

_CSS = resources.files("agentgate").joinpath("report.css").read_text()


def render(records: list[AuditRecord]) -> str:
    if not records:
        raise ValueError("no audit records to report on")
    generated = max(r.timestamp for r in records)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentGate release report</title>
<style>{_CSS}</style>
</head>
<body>
<main>
  <h1>AgentGate release report</h1>
  <p class="sub">A release gate for AI agents in banks. Six deterministic checks on
    {records[0].inputs.golden_cases} test cases; any failure blocks the release.
    Generated from audit records · {_e(_when(generated))}</p>

  <div class="cards">{"".join(_verdict_card(r) for r in records)}</div>

  <h2>Checks</h2>
  {_check_matrix(records)}

  <h2>Case by case</h2>
  <p class="muted">Select a case to compare what each agent did. Answers are shown masked, exactly
    as stored in the audit record.</p>
  {_case_list(records)}

  <h2>Provenance</h2>
  <p class="muted">Every input to each verdict is pinned by hash, so the result can be
    re-derived.</p>
  {_provenance(records)}

  <footer>Synthetic data only. Generated by <span class="mono">agentgate report</span>.</footer>
</main>
</body>
</html>
"""


def write(records: list[AuditRecord], out: Path = DEFAULT_OUT) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(records))
    return out
