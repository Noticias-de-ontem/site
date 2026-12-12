"""Import locally saved Arquivo.pt HTML. No network calls, edits to CDXJ or rankings."""
import argparse
from collections import Counter
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from lxml.etree import ParserError

from archive_news_index import ArchiveNewsIndex, SCHEMA_VERSION
from archive_page import extract_article


def import_cache(root, cache, *, refresh=False):
    index = ArchiveNewsIndex(root / "archive_news_metadata.sqlite")
    with index._connection() as db:
        seen = {} if refresh else dict(db.execute("SELECT key,fingerprint FROM imported_pages"))
        stale = set() if refresh else {
            row[0] for row in db.execute("SELECT key FROM articles WHERE extractor<>?", (SCHEMA_VERSION,))
        }
    items, outcomes, stats = [], [], Counter()
    with closing(sqlite3.connect(cache.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        for key, status, created, size, rowid in source.execute(
            "SELECT cache_key,status_code,created_at,length(content),rowid FROM http_cache ORDER BY rowid"
        ):
            match = re.fullmatch(r"https?://arquivo\.pt/(?:noFrame/replay|wayback)/(\d{14})/(https?://.+)", key)
            if not match or status != 200:
                stats["other"] += 1
                continue
            stamp, url = match.groups()
            identity = index.key_for(url, stamp)
            fingerprint = f"{SCHEMA_VERSION}:{created}:{size}"
            if seen.get(identity) == fingerprint and identity not in stale:
                stats["unchanged"] += 1
                continue
            raw = source.execute("SELECT content FROM http_cache WHERE rowid=?", (rowid,)).fetchone()[0]
            try:
                item = extract_article(raw, url, stamp)
                outcome = "no_article" if not item else item["source_date_status"]
                if item:
                    items.append(item)
            except (ParserError, ValueError, UnicodeError, TypeError) as exc:
                outcome = type(exc).__name__
            outcomes.append((identity, fingerprint, outcome))
            stats[outcome] += 1
            if len(outcomes) >= 100:
                index.put_many(items, outcomes, revalidate=True)
                items.clear()
                outcomes.clear()
                if sum(stats.values()) % 1000 == 0:
                    print(dict(stats), flush=True)
        index.put_many(items, outcomes, revalidate=True)
    print("Balanço:", dict(stats))
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("arquivo_cache.db"))
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    import_cache(args.root, args.cache, refresh=args.refresh)
