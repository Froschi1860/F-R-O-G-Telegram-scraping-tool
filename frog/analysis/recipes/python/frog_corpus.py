"""Shared preparation for the F-R-O-G text recipes (Python).

The recipes live in the folder ``recipes`` of a FROG dataset export. They
read the exported tables from the export folder and write their results to
``recipes/results``. Requirements: ``pip install pandas scikit-learn``.

Decisions made here (change them in ``load_corpus``):

* only messages with text, no service messages;
* forwarded messages are left out by default, so content that many channels
  forward is not counted many times (``include_forwards=True`` to keep them);
* comments (messages of linked discussion groups) are left out by default;
* links and @mentions are removed from the text;
* identical texts (after cleaning, ignoring case) are kept only once;
* texts shorter than ``min_chars`` characters are dropped.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
EXPORT = HERE.parent.parent  # <export>/recipes/python -> <export>
RESULTS = HERE.parent / "results"
# Windows consoles and pipes may not encode every character (e.g. Cyrillic):
# print a replacement instead of stopping with an error.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="backslashreplace")

TOKEN_PATTERN = r"(?u)\b[^\W\d_]{2,}\b"  # words of letters, at least 2

_URL = re.compile(r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+)", re.IGNORECASE)
_MENTION = re.compile(r"@\w+")
_SPACE = re.compile(r"\s+")


def read_table(name: str) -> pd.DataFrame:
    """A table of the export (Parquet if present, else CSV)."""
    parquet = EXPORT / f"{name}.parquet"
    if parquet.exists():
        return pd.read_parquet(parquet)
    return pd.read_csv(
        EXPORT / f"{name}.csv", keep_default_na=False, na_values=[""], low_memory=False
    )


def stopwords() -> list[str]:
    path = HERE.parent / "stopwords_de_en.txt"
    words = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().lower()
        if line and not line.startswith("#"):
            words.append(line)
    return sorted(set(words))


def clean(text: str) -> str:
    text = _URL.sub(" ", text)
    text = _MENTION.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def load_corpus(
    include_forwards: bool = False,
    include_comments: bool = False,
    deduplicate: bool = True,
    min_chars: int = 20,
) -> pd.DataFrame:
    """One row per document: doc_id, channel_id, channel, date, week, month, text."""
    messages = read_table("messages")
    messages = messages[messages["message_kind"] == "message"]
    messages = messages[messages["text"].notna()].copy()
    if not include_comments and (EXPORT / "comment_threads.csv").exists():
        groups = set(
            read_table("comment_threads")["discussion_channel_id"]
            .dropna()
            .astype("int64")
        )
        messages = messages[~messages["channel_id"].astype("int64").isin(groups)]
    if not include_forwards:
        forwards = read_table("message_forwards")[["channel_id", "message_id"]]
        forwards["is_forward"] = True
        messages = messages.merge(forwards, on=["channel_id", "message_id"], how="left")
        messages = messages[messages["is_forward"].isna()].drop(columns="is_forward")
    channels = read_table("channels")[["channel_id", "title", "username"]]
    channels["channel"] = (
        channels["title"]
        .fillna(channels["username"])
        .fillna(channels["channel_id"].astype(str))
    )
    messages = messages.merge(
        channels[["channel_id", "channel"]], on="channel_id", how="left"
    )
    messages["channel"] = messages["channel"].fillna(messages["channel_id"].astype(str))
    messages["text"] = messages["text"].astype(str).map(clean)
    messages = messages[messages["text"].str.len() >= min_chars]
    if deduplicate:
        messages = messages.loc[~messages["text"].str.lower().duplicated()]
    date = pd.to_datetime(messages["date_utc"], utc=True)
    corpus = pd.DataFrame(
        {
            "doc_id": messages["channel_id"].astype(str)
            + "_"
            + messages["message_id"].astype(str),
            "channel_id": messages["channel_id"].astype("int64"),
            "channel": messages["channel"],
            "date": date,
            "week": date.dt.tz_localize(None)
            .dt.to_period("W-SUN")
            .dt.start_time.dt.date,
            "month": date.dt.strftime("%Y-%m"),
            "text": messages["text"],
        }
    ).reset_index(drop=True)
    RESULTS.mkdir(exist_ok=True)
    return corpus


def describe(corpus: pd.DataFrame) -> str:
    return (
        f"{len(corpus)} documents from {corpus['channel'].nunique()} channel(s), "
        f"{corpus['date'].min():%Y-%m-%d} to {corpus['date'].max():%Y-%m-%d}"
    )
