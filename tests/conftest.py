from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.runs import start_run
from frog.storage.settings import ensure_pseudonymization

TEST_KEY = bytes(range(32))


@pytest.fixture
def pseudonymizer() -> Pseudonymizer:
    return Pseudonymizer(TEST_KEY)


@pytest.fixture
def db(tmp_path: Path, pseudonymizer: Pseudonymizer) -> Iterator[Database]:
    database = Database(tmp_path / "frog.sqlite3")
    ensure_pseudonymization(database, pseudonymizer)
    yield database
    database.close()


@pytest.fixture
def run_id(db: Database, pseudonymizer: Pseudonymizer) -> str:
    return start_run(
        db,
        run_type="scrape",
        config={"test": True},
        pseudonymization_fingerprint=pseudonymizer.fingerprint,
        seeds=["@testchannel"],
    )
