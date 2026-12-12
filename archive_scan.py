"""Expand the local publication index independently of the editorial calendar."""
import argparse
from collections import Counter
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from archive_news_index import ArchiveNewsIndex, SCHEMA_VERSION, retry_time
from archive_routes import loads


def _capture(line):
    if not line.strip() or line.startswith(b"#"):
        return None
    try:
        stamp = ""
        if not line.lstrip().startswith(b"{"):
            _, raw, line = line.split(None, 2)
            stamp = raw.decode("ascii")
        row = loads(line)
        url = row.get("url") or row.get("originalURL") or row.get("original") or row.get("url_original")
        stamp = str(row.get("timestamp") or row.get("tstamp") or stamp)
        parts = urlsplit(url)
        mime = str(row.get("mime") or row.get("mimeType") or row.get("mimetype") or "").lower()
        status = str(row.get("status") or row.get("statuscode") or row.get("statusCode") or "")
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or not re.fullmatch(r"\d{14}", stamp) or status not in ("", "-", "200")
                or (mime and "html" not in mime and "text/plain" not in mime)):
            return None
        return dict(url=url, timestamp=stamp, domain=parts.hostname)
    except (ValueError, AttributeError, IndexError, TypeError):
        return None


def scan(root, limit, fetch, *, pause=1.0):
    """Bound requests per run. Advance offsets only after persisting the result."""
    root = Path(root)
    if limit < 1 or pause < 0:
        raise ValueError("É necessário um limite positivo e uma pausa não negativa.")
    files = sorted(root.glob("[0-9][0-9][0-9][0-9]/??-??.cdxj"))
    if not files:
        raise FileNotFoundError(f"Sem ficheiros CDXJ em {root}")
    index = ArchiveNewsIndex(root / "archive_news_metadata.sqlite")
    stats = Counter()
    with index._connection() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS scan_positions (
                path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, extractor INTEGER,
                offset INTEGER, touched INTEGER);
            CREATE TABLE IF NOT EXISTS scan_retries (
                key TEXT PRIMARY KEY, url TEXT, stamp TEXT, retry_at INTEGER);
            CREATE INDEX IF NOT EXISTS retry_due ON scan_retries(retry_at);
        """)
        positions = {r["path"]: r for r in db.execute("SELECT * FROM scan_positions")}
        retries = db.execute("SELECT key,url,stamp FROM scan_retries WHERE retry_at<=? ORDER BY retry_at LIMIT ?",
                             (int(time.time()), max(1, limit // 5))).fetchall()

    def process(batch):
        done, later = index.replay_state(list(batch))
        stats["reused"] += len(done)
        pages, attempts, retry, visited = [], [], [], []
        for key, item in batch.items():
            visited.append((key,))
            if key in done:
                continue
            if key in later:
                retry.append((key, item["url"], item["timestamp"], int(time.time()) + 3600))
                continue
            if stats["requests"]:
                time.sleep(pause)
            page, status = fetch(item)
            stats["requests"] += 1
            if page:
                pages.append(page)
                stats[page["source_date_status"]] += 1
            else:
                stats[status] += 1
                due = retry_time(status)
                attempts.append((key, status, due))
                if due:
                    retry.append((key, item["url"], item["timestamp"], due))
                if stats["http_429"] or stats["http_503"] >= 3:
                    break
        index.put_many(pages, attempts=attempts)
        with index._connection() as db:
            db.executemany("DELETE FROM scan_retries WHERE key=?", visited)
            db.executemany("INSERT OR REPLACE INTO scan_retries VALUES(?,?,?,?)", retry)
        print(dict(stats), flush=True)
        return not (stats["http_429"] or stats["http_503"] >= 3)

    if retries:
        if not process({key: dict(url=url, timestamp=stamp, domain=urlsplit(url).hostname)
                        for key, url, stamp in retries}):
            return stats
    # Rotate unfinished files so a large shard cannot monopolise later runs.
    files.sort(key=lambda f: positions.get(f.relative_to(root).as_posix(), {"touched": 0})["touched"])
    for path in files:
        if stats["requests"] >= limit:
            break
        rel = path.relative_to(root).as_posix()
        stat = path.stat()
        signature = (stat.st_size, stat.st_mtime_ns, SCHEMA_VERSION)
        prior = positions.get(rel)
        offset = prior["offset"] if prior and (prior["size"], prior["mtime"], prior["extractor"]) == signature else 0
        if offset == stat.st_size:
            continue
        with path.open("rb") as stream:
            stream.seek(offset)
            while stream.tell() < stat.st_size and stats["requests"] < limit:
                batch = {}
                for _ in range(1000):
                    raw = stream.readline()
                    if not raw:
                        break
                    stats["lines"] += 1
                    item = _capture(raw)
                    if item:
                        batch[index.key_for(item["url"], item["timestamp"])] = item
                    else:
                        stats["not_replayable"] += 1
                    if len(batch) >= min(10, limit - stats["requests"]):
                        break
                if batch and not process(batch):
                    # Preserve the last safe offset. Already saved items are
                    # recognised by replay_state when this block is retried.
                    return stats
                after = path.stat()
                if (after.st_size, after.st_mtime_ns) != signature[:2] or stream.tell() <= offset:
                    raise RuntimeError(f"Ficheiro alterado durante a leitura: {rel}")
                offset = stream.tell()
                with index._connection() as db:
                    db.execute("INSERT OR REPLACE INTO scan_positions VALUES(?,?,?,?,?,?)",
                               (rel, *signature, offset, time.time_ns()))
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--limit", type=int, default=100, help="Máximo de capturas a recuperar nesta execução.")
    args = parser.parse_args()
    from publisher import fetch_archive_page
    import http_cache
    http_cache.CACHE_DB = str(args.root / "archive_replay_http.sqlite")
    print("Balanço", dict(scan(args.root, args.limit, fetch_archive_page)))
