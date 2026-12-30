"""Checkpoint the isolated archive database before Actions saves partial cache."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


def checkpoint_cache(root: Path, target_date: str) -> dict[str, str]:
    """Flush committed SQLite work without deleting or replacing cache files."""
    database = root / "arquivo_cdxj" / "archive_news_metadata.sqlite"
    result: dict[str, str] = {"database": "missing"}
    if not database.is_file():
        return result
    try:
        with sqlite3.connect(str(database), timeout=10) as connection:
            row = connection.execute("PRAGMA wal_checkpoint(FULL)").fetchone()
        result["database"] = "checkpointed" if row and row[0] == 0 else "checkpoint_incomplete"
    except sqlite3.Error as exc:
        # Preserve the database and any WAL sidecars. The workflow caches all
        # three so an open or busy database cannot lose committed pages.
        result["database"] = f"checkpoint_failed:{type(exc).__name__}"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--date", required=True)
    args = parser.parse_args()
    result = checkpoint_cache(args.root.resolve(), args.date)
    print(f"[cache] Checkpoint da cache parcial de {args.date}: {result['database']}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
