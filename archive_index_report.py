"""Report coverage of capture discovery and article extraction separately, offline."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import re
from pathlib import Path
import sqlite3

from archive_news_index import SCHEMA_VERSION
from archive_inventory import GROUPS, VERSION as INVENTORY_VERSION, catalogue, file_positions
from archive_entities import VERSION
from archive_page import DATE_SOURCES, iso_day
from archive_routes import ROUTES


def report(root, *, verify_inventory=False):
    root = Path(root)
    result = {}
    with closing(sqlite3.connect((root / ROUTES).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result["integrity_routes"] = db.execute("PRAGMA quick_check").fetchone()[0]
        files = {path: (size, mtime) for path, size, mtime in db.execute("SELECT path,size,mtime FROM files")}
        on_disk = {}
        for path in root.glob("[0-9][0-9][0-9][0-9]/??-??.cdxj"):
            stat = path.stat()
            on_disk[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
        result["files_on_disk"] = len(on_disk)
        result["files_indexed"] = len(files)
        result["missing_changed_or_removed"] = sum(files.get(k) != on_disk.get(k) for k in files.keys() | on_disk.keys())
        result["captures"], result["invalid_lines"], result["other_day_hints"] = db.execute(
            "SELECT sum(total),sum(invalid),sum(routed) FROM files").fetchone()
        totals = dict(db.execute("SELECT path,total FROM files"))
    inventory = catalogue(root)
    if inventory:
        counts = Counter()
        invalid = []
        for key in sorted(on_disk.keys() | inventory.keys()):
            info = inventory.get(key)
            if (not info or info[:2] != on_disk.get(key) or info[2]["records"] != totals.get(key)
                    or sum(info[2][group] for group in GROUPS) != info[2]["records"]):
                invalid.append(key)
                continue
            if verify_inventory:
                # Check that every pointer identifies a distinct actual record,
                # accounting for variable line lengths, comments and empty lines.
                positions = sorted(file_positions(root, key, info))
                offset = n = 0
                with (root / key).open("rb", buffering=1024 * 1024) as source:
                    for line in source:
                        if line.strip() and not line.startswith(b"#"):
                            if n >= len(positions) or positions[n] != offset:
                                raise ValueError(f"Posição incorreta no inventário de {key}: {offset}")
                            n += 1
                        offset += len(line)
                stat = (root / key).stat()
                if n != len(positions) or (stat.st_size, stat.st_mtime_ns) != info[:2]:
                    raise ValueError(f"Inventário inconsistente: {key}")
            counts.update(info[2])
        result["inventory"] = {
            "missing_or_stale_files": len(invalid), "checked_offsets": bool(verify_inventory),
            **{name: counts[name] for name in (*GROUPS, "records", "different_publisher", "digest",
                                                "repeat_digest_in_file", "title", "publication_field")},
        }
    elif verify_inventory:
        raise FileNotFoundError("O inventário ainda não foi criado.")
    with closing(sqlite3.connect((root / "archive_news_metadata.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result["integrity_articles"] = db.execute("PRAGMA quick_check").fetchone()[0]
        # A parsed CDXJ line, an attempted replay and a supported publication
        # date are different facts. Never report a byte offset as article coverage.
        positions = {}
        retries = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_positions'").fetchone():
            positions = {path: offset for path, size, mtime, offset in db.execute(
                "SELECT path,size,mtime,offset FROM scan_positions WHERE extractor=?", (SCHEMA_VERSION,))
                if (size, mtime) == on_disk.get(path) and 0 <= offset <= size}
            retries = db.execute("SELECT count(*) FROM scan_retries").fetchone()[0]
        result["progressive_scan"] = {
            "files_started": len(positions),
            "files_finished": sum(offset == on_disk[path][0] for path, offset in positions.items()),
            "bytes_read": sum(positions.values()),
            "total_bytes": sum(size for size, _ in on_disk.values()),
            "pending_retries": retries,
        }
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inventory_cursors'").fetchone():
            cursors = {k: processed for k, s, m, processed in db.execute(
                "SELECT path,size,mtime,processed FROM inventory_cursors WHERE extractor=? AND version=?",
                (SCHEMA_VERSION, INVENTORY_VERSION)) if (s, m) == on_disk.get(k) and k in inventory
                and inventory[k][:2] == (s, m)}
            result["ordered_scan"] = {
                "files_started": len(cursors),
                "files_finished": sum(n == inventory[k][2]["records"] for k, n in cursors.items()),
                "positions_processed": sum(cursors.values()),
            }
        result["stale_articles"] = db.execute(
            "SELECT count(*) FROM articles WHERE extractor<>?", (SCHEMA_VERSION,)).fetchone()[0]
        result["replay_attempts"] = dict(db.execute(
            "SELECT outcome,count(*) FROM replay_attempts GROUP BY outcome"))
        result["import_outcomes"] = dict(db.execute("SELECT outcome,count(*) FROM imported_pages GROUP BY outcome"))
        result["import_pending_upgrade"] = db.execute(
            "SELECT count(*) FROM imported_pages WHERE fingerprint NOT LIKE ?", (f"{SCHEMA_VERSION}:%",)).fetchone()[0]
        counts = Counter()
        dates = Counter()
        modes = Counter()
        for stamp, published, evidence, raw in db.execute(
                "SELECT archive_capture_at,source_published_at,date_evidence,payload FROM articles"):
            item = json.loads(raw)
            counts["indexed_pages"] += 1
            modes[item.get("content_mode", "unknown")] += 1
            if re.search(r"[\x80-\x9f\xad\u200b\u2060\ufeff\ufffd]",
                         "".join(item.get(field) or "" for field in ("title", "summary", "global_context"))):
                counts["damaged_text"] += 1
            if item.get("entity_extractor") == VERSION:
                counts["named_entity_model"] += 1
            if (not item.get("title") or not item.get("summary") or not item.get("duplicate_key")
                    or not item.get("content_mode") or "\ufffd" in item["title"] + item["summary"]
                    or not all(isinstance(item.get(k), list) for k in ("topic_terms","people_candidates","institution_candidates"))):
                counts["incomplete_metadata"] += 1
            if item.keys() & {"_triage_score", "relevance", "score", "audience_interest_score", "editorial_tier"}:
                counts["with_editorial_score"] += 1
            if not published:
                counts["unverified"] += 1
                if evidence.startswith("conflict:"):
                    counts["date_conflicts"] += 1
                continue
            capture = datetime.strptime(stamp, "%Y%m%d%H%M%S").date().isoformat()
            day = iso_day(published)
            if (not day or day > capture or not published.startswith(day) or evidence not in DATE_SOURCES
                    or item.get("source_date_evidence") != evidence or item.get("source_published_at") != published
                    or {iso_day(v) for v, k in item.get("publication_evidence", []) if k in DATE_SOURCES} != {day}):
                counts["inconsistent_date"] += 1
                continue
            dates[evidence] += 1
            counts["date_supported"] += 1
            if day[5:] != capture[5:]:
                counts["different_day_or_month"] += 1
        result["articles"] = {key: counts[key] for key in (
            "indexed_pages","date_supported","different_day_or_month","unverified","named_entity_model",
            "incomplete_metadata","with_editorial_score","inconsistent_date","damaged_text","date_conflicts")}
        result["evidence"] = dict(dates)
        result["content_modes"] = dict(modes)
        result["distinct_titles"] = db.execute("SELECT count(DISTINCT duplicate_key) FROM articles").fetchone()[0]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--verify-inventory", action="store_true", help="Conferir todas as posições contra os CDXJ.")
    args = parser.parse_args()
    summary = report(args.root, verify_inventory=args.verify_inventory)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if (summary["integrity_routes"] != "ok" or summary["integrity_articles"] != "ok"
            or summary.get("inventory", {}).get("missing_or_stale_files", 0)
            or any(summary[k] for k in ("missing_changed_or_removed", "invalid_lines", "import_pending_upgrade", "stale_articles"))
            or any(summary["articles"][k] for k in ("inconsistent_date", "with_editorial_score", "incomplete_metadata",
                                                    "damaged_text"))):
        raise SystemExit(1)
