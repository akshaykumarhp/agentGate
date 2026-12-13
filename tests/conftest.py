from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentgate import seed, store


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "agentgate.db"
    seed.seed(path)
    return path


@pytest.fixture
def conn(seeded_db: Path) -> Iterator[sqlite3.Connection]:
    c = store.connect(seeded_db)
    yield c
    c.close()
