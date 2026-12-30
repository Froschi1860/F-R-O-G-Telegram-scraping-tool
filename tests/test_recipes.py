"""Text-analysis recipes: shipped with every export, Python scripts run end to end."""

from __future__ import annotations

import asyncio
import csv
import random
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from telethon.tl import types

from frog.collection.collector import CollectionConfig, collect_channel
from frog.storage.database import Database
from frog.storage.dataset_export import export_dataset
from frog.storage.privacy import ExportPrivacy
from frog.storage.runs import start_run
from tests.fakes import T0, Clock, FakeChannel, FakeTelegramClient, make_message

pytest.importorskip("pandas")
pytest.importorskip("sklearn")

POOLS = {
    1001: [
        "impfung",
        "impfstoff",
        "nebenwirkungen",
        "studie",
        "pharma",
        "ärzte",
        "gesundheit",
        "risiko",
    ],
    1002: [
        "demo",
        "demonstration",
        "polizei",
        "straße",
        "samstag",
        "versammlung",
        "freiheit",
        "bürger",
    ],
    1003: [
        "medien",
        "presse",
        "journalisten",
        "fernsehen",
        "berichterstattung",
        "zensur",
        "wahrheit",
        "nachrichten",
    ],
}
SCRIPTS = (
    (
        "01_word_frequencies.py",
        ["word_frequencies.csv", "word_frequencies_by_channel.csv"],
    ),
    ("02_keywords.py", ["keywords_by_channel.csv"]),
    ("03_topics.py", ["topics.csv", "topic_documents.csv", "topics_by_month.csv"]),
    ("04_dictionary.py", ["dictionary_by_document.csv", "dictionary_by_month.csv"]),
    ("05_term_trends.py", ["term_trends.csv"]),
)


@pytest.fixture
def export(db: Database, tmp_path: Path) -> Path:
    rng = random.Random(11)
    channels = []
    everything = [w for pool in POOLS.values() for w in pool]
    for channel_id, pool in POOLS.items():
        channel = FakeChannel(
            channel_id, username=f"c{channel_id}", title=f"Kanal {channel_id}"
        )
        for message_id in range(1, 41):
            words = [
                rng.choice(pool) if rng.random() < 0.75 else rng.choice(everything)
                for _ in range(12)
            ]
            text = (
                "Die "
                + " und ".join(words)
                + " sind wichtig https://example.org @jemand"
            )
            channel.add(
                make_message(
                    message_id,
                    channel_id=channel_id,
                    text=text,
                    date=T0 + timedelta(days=message_id % 20, hours=channel_id % 7),
                )
            )
        # A forwarded post and an exact duplicate: both left out by default.
        channel.add(
            make_message(
                41,
                channel_id=channel_id,
                text="Weitergeleitet: impfung demo medien wahrheit",
                date=T0,
                fwd_from=types.MessageFwdHeader(
                    date=T0, from_id=types.PeerChannel(9999), channel_post=1
                ),
            )
        )
        channel.add(
            make_message(
                42, channel_id=channel_id, text=channel.messages[1].message, date=T0
            )
        )
        channels.append(channel)
    client = FakeTelegramClient(*channels)
    for channel in channels:
        asyncio.run(
            collect_channel(
                db=db,
                client=client,
                channel_id=channel.channel_id,
                run_id=start_run(db, run_type="scrape", config={}),
                account_key=None,
                config=CollectionConfig(),
                clock=Clock(T0 + timedelta(days=30)),
            )
        )
    out = tmp_path / "out"
    out.mkdir()
    return export_dataset(db, out, ExportPrivacy.disabled()).path


def _run(script: str, folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, script],
        cwd=folder,
        capture_output=True,
        # The scripts print in the console encoding (cp1252 on many Windows setups).
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )


def test_recipes_are_shipped(export: Path) -> None:
    recipes = export / "recipes"
    assert {p.name for p in (recipes / "python").iterdir()} >= {
        name for name, _ in SCRIPTS
    } | {"frog_corpus.py"}
    assert {p.name for p in (recipes / "R").iterdir()} == {
        "00_prepare.R",
        "01_word_frequencies.R",
        "02_keywords.R",
        "03_topics.R",
        "04_dictionary.R",
        "05_term_trends.R",
    }
    assert (recipes / "stopwords_de_en.txt").exists() and (
        recipes / "dictionary_example.csv"
    ).exists()
    assert "recipes" in (export / "README.md").read_text(encoding="utf-8")


def test_python_recipes_run_on_an_export(export: Path) -> None:
    folder = export / "recipes" / "python"
    results = export / "recipes" / "results"
    for script, outputs in SCRIPTS:
        completed = _run(script, folder)
        assert completed.returncode == 0, f"{script}: {completed.stderr}"
        # 3 x 40 posts; the forward and the duplicate of each channel are left out
        assert "120 documents from 3 channel(s)" in completed.stdout
        for name in outputs:
            assert (results / name).stat().st_size > 0, name

    def read(name: str) -> list[dict[str, str]]:
        with (results / name).open(encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    top = [r["term"] for r in read("word_frequencies.csv")[:30]]
    assert "die" not in top and "und" not in top, "stop words removed"
    assert "https" not in top and "jemand" not in top, "links and mentions removed"
    keywords = {(r["channel"], r["term"]) for r in read("keywords_by_channel.csv")}
    assert ("Kanal 1001", "impfung") in keywords and (
        "Kanal 1002",
        "polizei",
    ) in keywords
    assert len(read("topics.csv")) == 10
    shares = read("dictionary_by_month.csv")
    vaccination = {
        r["channel"]: float(r["vaccination"]) for r in shares if r["month"] == "2026-03"
    }
    assert vaccination["Kanal 1001"] > vaccination["Kanal 1003"]
    assert set(read("term_trends.csv")[0]) == {
        "week",
        "posts",
        "impf*",
        "demo*",
        "medien",
    }
