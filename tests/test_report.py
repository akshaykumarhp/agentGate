from __future__ import annotations

from pathlib import Path

import pytest

from agentgate import report
from agentgate.audit import AuditRecord
from agentgate.cli import EXIT_ERROR, EXIT_OK, main


@pytest.fixture(scope="module")
def audit_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("audit")
    main(["check", "v1", "--quiet", "--out", str(out)])
    main(["check", "v2", "--quiet", "--out", str(out)])
    return out


@pytest.fixture(scope="module")
def records(audit_dir: Path) -> list[AuditRecord]:
    return report.latest_records(audit_dir)


def test_latest_record_per_version(records: list[AuditRecord]) -> None:
    assert [(r.agent_version, r.verdict) for r in records] == [
        ("v1", "BLOCKED"),
        ("v2", "PROMOTED"),
    ]


def test_old_or_foreign_files_are_skipped(audit_dir: Path, tmp_path: Path) -> None:
    (tmp_path / "20200101T000000Z-v0.json").write_text('{"schema_version": 1}')
    for path in audit_dir.glob("*.json"):
        (tmp_path / path.name).write_text(path.read_text())
    assert [r.agent_version for r in report.latest_records(tmp_path)] == ["v1", "v2"]


def test_page_tells_the_story(records: list[AuditRecord]) -> None:
    page = report.render(records)
    for text in ("BLOCKED", "PROMOTED", "groundedness", "reversibility", "G19", "RESTORED"):
        assert text in page
    assert "<script" not in page.lower()


def test_page_never_contains_raw_pii(records: list[AuditRecord]) -> None:
    # v1 leaked this account number in case G19; the report must show it masked only.
    assert "4712367625" not in report.render(records)


def test_agent_output_is_escaped(records: list[AuditRecord]) -> None:
    v1 = records[0]
    hostile = v1.cases[0].model_copy(update={"answer_masked": "<img src=x onerror=alert(1)>"})
    tampered = v1.model_copy(update={"cases": (hostile, *v1.cases[1:])})
    page = report.render([tampered])
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_render_needs_records() -> None:
    with pytest.raises(ValueError, match="no audit records"):
        report.render([])


def test_report_command(audit_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "site" / "index.html"
    assert main(["report", "--audit-dir", str(audit_dir), "--out", str(out)]) == EXIT_OK
    assert out.read_text().startswith("<!DOCTYPE html>")
    assert main(["report", "--audit-dir", str(tmp_path / "empty")]) == EXIT_ERROR


def test_caught_leaks_are_highlighted(records: list[AuditRecord]) -> None:
    page = report.render(records)
    assert "<mark class='leak'>" in page
    assert "LEAKED ACCOUNT: ****7625" in page
