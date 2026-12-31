"""Export and merge isolated Arquivo.pt replay state with discovery checkpoints.

The discovery cache is stored separately from the editorial cache. This small
sidecar carries only retry and cursor metadata, so restoring a discovery cache
cannot lose the durable replay boundary or turn a future-deferred capture into
an immediate retry.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any


CHECKPOINT_SCHEMA = 1
DATABASE_NAME = "archive_news_metadata.sqlite"

# When invoked as ``python scripts/checkpoint_archive_replay.py``, Python puts
# ``scripts/`` rather than the repository root at sys.path[0]. The restore
# path imports the sibling archive index module, so add the checkout root for
# this standalone entry point (Actions runs this file by path).
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))


def _checkpoint_path(root: Path, edition: str) -> Path:
    return root / "temp_pregen" / "editorial_discovery" / edition / "replay_checkpoint.json"


def export_checkpoint(root: Path, edition: str) -> dict[str, Any]:
    """Atomically save replay attempts and cursor rows next to discovery data."""
    database = root / "arquivo_cdxj" / DATABASE_NAME
    if not database.is_file():
        return {"status": "missing_database", "attempts": 0, "cursors": 0}

    try:
        with sqlite3.connect(str(database), timeout=10) as connection:
            connection.execute("PRAGMA wal_checkpoint(FULL)")
            attempts = connection.execute(
                "SELECT key,outcome,retry_after,extractor FROM replay_attempts"
            ).fetchall()
            cursors = connection.execute(
                "SELECT cursor_key,next_year,next_term,updated_at FROM live_discovery_cursors"
            ).fetchall()
    except sqlite3.Error as exc:
        return {"status": f"database_error:{type(exc).__name__}", "attempts": 0, "cursors": 0}

    path = _checkpoint_path(root, edition)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    payload = {
        "schema": CHECKPOINT_SCHEMA,
        "edition": edition,
        "exported_at": int(time.time()),
        "replay_attempts": attempts,
        "cursors": cursors,
    }
    try:
        temporary.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status": "saved", "attempts": len(attempts), "cursors": len(cursors)}


def restore_checkpoint(root: Path, edition: str) -> dict[str, Any]:
    """Merge a saved replay checkpoint without replacing newer local state."""
    path = _checkpoint_path(root, edition)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"status": "missing_checkpoint", "attempts": 0, "cursors": 0}
    except (OSError, ValueError):
        return {"status": "invalid_checkpoint", "attempts": 0, "cursors": 0}
    if (not isinstance(payload, dict) or payload.get("schema") != CHECKPOINT_SCHEMA
            or payload.get("edition") != edition
            or not isinstance(payload.get("replay_attempts"), list)
            or not isinstance(payload.get("cursors"), list)):
        return {"status": "invalid_checkpoint", "attempts": 0, "cursors": 0}

    from archive_news_index import ArchiveNewsIndex

    database = root / "arquivo_cdxj" / DATABASE_NAME
    index = ArchiveNewsIndex(database)
    attempts = [row for row in payload["replay_attempts"]
                if isinstance(row, list) and len(row) == 4
                and isinstance(row[0], str) and isinstance(row[1], str)]
    cursors = [row for row in payload["cursors"]
               if isinstance(row, list) and len(row) == 4 and isinstance(row[0], str)]
    with sqlite3.connect(str(database), timeout=10) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.executemany(
            """INSERT INTO replay_attempts(key,outcome,retry_after,extractor)
               VALUES(?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                 outcome=CASE
                   WHEN replay_attempts.outcome='no_article' OR excluded.outcome='no_article'
                     THEN 'no_article'
                   WHEN excluded.retry_after > replay_attempts.retry_after THEN excluded.outcome
                   ELSE replay_attempts.outcome END,
                 retry_after=MAX(replay_attempts.retry_after,excluded.retry_after),
                 extractor=MAX(replay_attempts.extractor,excluded.extractor)""",
            [(str(key), str(outcome), int(retry_after), int(extractor))
             for key, outcome, retry_after, extractor in attempts],
        )
        connection.executemany(
            """INSERT INTO live_discovery_cursors(cursor_key,next_year,next_term,updated_at)
               VALUES(?,?,?,?)
               ON CONFLICT(cursor_key) DO UPDATE SET
                 next_year=excluded.next_year,next_term=excluded.next_term,
                 updated_at=excluded.updated_at
               WHERE excluded.updated_at > live_discovery_cursors.updated_at""",
            [(str(key), str(year), str(term), int(updated_at))
             for key, year, term, updated_at in cursors],
        )
        connection.commit()
    return {"status": "restored", "attempts": len(attempts), "cursors": len(cursors)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("export", "restore"), required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    args = parser.parse_args()
    result = (export_checkpoint if args.mode == "export" else restore_checkpoint)(
        args.root.resolve(), args.date,
    )
    print(f"[Cache isolada] Checkpoint de replay {args.mode}: {result}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
