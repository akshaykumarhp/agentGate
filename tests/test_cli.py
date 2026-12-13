from __future__ import annotations

from pathlib import Path

import pytest

from agentgate import store
from agentgate.cli import main


def test_seed_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "nested" / "agentgate.db"
    assert main(["seed", "--db", str(db)]) == 0
    conn = store.connect(db)
    try:
        assert store.state_hash(conn)[:12] in capsys.readouterr().out
    finally:
        conn.close()


def test_unknown_command_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["nope"])
    assert exc.value.code == 2
