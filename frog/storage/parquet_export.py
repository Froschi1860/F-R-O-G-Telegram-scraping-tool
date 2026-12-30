"""Optional Parquet output for the research dataset export.

Parquet keeps column types (integers, decimals, UTC timestamps), is
compressed, and opens in seconds in R (``arrow::read_parquet``) and Python
(``pandas.read_parquet``, polars, DuckDB), also for millions of rows.
Requires ``pyarrow``; without it, CSV export works as before.

Column types are taken from what SQLite actually stores in a column
(``typeof`` over the whole table), so no row-by-row guessing is involved:

* only integers                -> int64
* integers and/or reals        -> double
* any text (incl. pseudonyms)  -> string; timestamp columns (``*_at``,
  ``*_utc``) -> timestamp[us, UTC]
* blobs                        -> binary
* only NULL                    -> string, or timestamp for timestamp columns
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from frog.collection.timeutil import parse_iso

BATCH_ROWS = 20_000


def available() -> bool:
    try:
        import pyarrow  # noqa: F401
        import pyarrow.parquet  # noqa: F401
    except ImportError:
        return False
    return True


def is_timestamp_column(name: str) -> bool:
    return name.endswith("_at") or name.endswith("_utc")


def column_kinds(conn: Any, query: str, columns: Sequence[str]) -> dict[str, set[str]]:
    """SQLite storage classes per column of ``query`` (one scan)."""
    if not columns:
        return {}
    select = ", ".join(f'group_concat(DISTINCT typeof("{name}"))' for name in columns)
    row = conn.execute(f"SELECT {select} FROM ({query})").fetchone()
    return {
        name: set((value or "null").split(",")) - {"null"}
        for name, value in zip(columns, row)
    }


def kinds_from_rows(
    columns: Sequence[str], rows: Iterable[Mapping[str, Any]]
) -> dict[str, set[str]]:
    """Same classification for rows computed in Python (e.g. quality tables)."""
    kinds: dict[str, set[str]] = {name: set() for name in columns}
    for row in rows:
        for name in columns:
            value = row.get(name)
            if value is None:
                continue
            if isinstance(value, bool) or isinstance(value, int):
                kinds[name].add("integer")
            elif isinstance(value, float):
                kinds[name].add("real")
            elif isinstance(value, (bytes, bytearray)):
                kinds[name].add("blob")
            else:
                kinds[name].add("text")
    return kinds


class ParquetTableWriter:
    """Streams rows into one Parquet file with a fixed schema."""

    def __init__(
        self,
        path: Path,
        columns: Sequence[str],
        kinds: Mapping[str, set[str]],
        string_columns: Iterable[str] = (),
    ) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        self._pa = pa
        forced = set(string_columns)
        fields = []
        self._converters = []
        for name in columns:
            kind = set(kinds.get(name, set()))
            if name in forced:
                kind = {"text"} if kind else set()
            arrow_type, convert = self._type_for(name, kind)
            fields.append(pa.field(name, arrow_type))
            self._converters.append((name, convert))
        self.schema = pa.schema(fields)
        self._writer = pq.ParquetWriter(str(path), self.schema, compression="zstd")
        self._batch: list[dict[str, Any]] = []
        self.rows = 0

    def _type_for(self, name: str, kind: set[str]) -> tuple[Any, Any]:
        pa = self._pa
        if kind == {"integer"}:
            return pa.int64(), int
        if kind and kind <= {"integer", "real"}:
            return pa.float64(), float
        if kind == {"blob"}:
            return pa.binary(), bytes
        if kind <= {"text"} and is_timestamp_column(name):
            return pa.timestamp("us", tz="UTC"), parse_iso
        return pa.string(), str

    def write(self, row: Mapping[str, Any]) -> None:
        self._batch.append(
            {
                name: None if row.get(name) is None else convert(row[name])
                for name, convert in self._converters
            }
        )
        if len(self._batch) >= BATCH_ROWS:
            self._flush()

    def _flush(self) -> None:
        if not self._batch:
            return
        table = self._pa.Table.from_pylist(self._batch, schema=self.schema)
        self._writer.write_table(table)
        self.rows += len(self._batch)
        self._batch = []

    def close(self) -> None:
        self._flush()
        if self.rows == 0:
            self._writer.write_table(self.schema.empty_table())
        self._writer.close()


LOADER_R = r"""# Load a F-R-O-G dataset export into R.
# Usage: set the working directory to this folder, then source("load_frog.R").
# Returns a named list `frog` with one data frame per table.

load_frog <- function(folder = ".") {
  parquet <- list.files(folder, pattern = "\\.parquet$", full.names = TRUE)
  if (length(parquet) > 0 && requireNamespace("arrow", quietly = TRUE)) {
    files <- parquet
    read <- function(f) as.data.frame(arrow::read_parquet(f))
  } else {
    if (!requireNamespace("readr", quietly = TRUE)) install.packages("readr")
    files <- list.files(folder, pattern = "\\.csv$", full.names = TRUE)
    # Empty fields are missing values; IDs stay exact as numbers or text
    # (pseudonyms); timestamps are parsed as UTC.
    read <- function(f) as.data.frame(readr::read_csv(
      f, na = "", guess_max = Inf, show_col_types = FALSE,
      locale = readr::locale(tz = "UTC")))
  }
  tables <- lapply(files, read)
  names(tables) <- sub("\\.(csv|parquet)$", "", basename(files))
  tables
}

frog <- load_frog()
# Example: posts with their latest view count
# library(dplyr)
# latest <- frog$engagement_snapshots |> group_by(channel_id, message_id) |>
#   slice_max(scraped_at, n = 1) |> ungroup()
# posts <- frog$messages |> left_join(latest, by = c("channel_id", "message_id"))
"""

LOADER_PY = '''"""Load a F-R-O-G dataset export into pandas.

    from load_frog import load_frog
    frog = load_frog("path/to/this/folder")
    frog["messages"].head()
"""

from pathlib import Path

import pandas as pd


def load_frog(folder="."):
    folder = Path(folder)
    parquet = sorted(folder.glob("*.parquet"))
    tables = {}
    if parquet:
        for path in parquet:
            tables[path.stem] = pd.read_parquet(path)
        return tables
    for path in sorted(folder.glob("*.csv")):
        frame = pd.read_csv(path, keep_default_na=False, na_values=[""], low_memory=False)
        for column in frame.columns:
            if column.endswith(("_at", "_utc")):
                frame[column] = pd.to_datetime(frame[column], utc=True, errors="coerce")
        tables[path.stem] = frame
    return tables


if __name__ == "__main__":
    for name, frame in load_frog(Path(__file__).parent).items():
        print(f"{name}: {len(frame)} rows")
'''
