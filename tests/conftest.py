from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.runs import start_run

TEST_KEY = bytes(range(32))


@pytest.fixture
def pseudonymizer() -> Pseudonymizer:
    return Pseudonymizer(TEST_KEY)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "frog.sqlite3")
    yield database
    database.close()


@pytest.fixture
def run_id(db: Database) -> str:
    return start_run(
        db,
        run_type="scrape",
        config={"test": True},
        seeds=["@testchannel"],
    )
