"""Read-only source lookup for an isolated preflight. It never calls a model."""

import argparse
import gzip
import json
import sqlite3
import unicodedata
from datetime import date
from pathlib import Path


def folded(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value or "").casefold())
                   if not unicodedata.combining(c))


def inspect(root, edition, source_date, query, limit=60):
    terms = [folded(term.strip()) for term in query.split("|") if term.strip()]
    if not terms or len(query) > 160:
        raise ValueError("Consulta inválida.")
    matches, seen, counts = [], set(), {}

    def add(row, origin, published=None):
        if not isinstance(row, dict):
            return
        title = row.get("title") or row.get("headline") or row.get("source_headline") or ""
        published = str(published or row.get("source_published_at") or row.get("source_news_date")
                        or row.get("published") or "")[:10]
        if published != source_date or not any(term in folded(title) for term in terms):
            return
        url = row.get("canonical_url") or row.get("url") or row.get("source_url") or ""
        key = (title, url, origin)
        if key in seen:
            return
        seen.add(key)
        counts[origin] = counts.get(origin, 0) + 1
        if len(matches) < limit:
            matches.append({"origin": origin, "title": title, "source_date": published, "url": url})

    directory = root / "temp_pregen" / "editorial_discovery" / edition
    for path in directory.glob("*.json.gz"):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        for row in snapshot.get("rows", []):
            add(row, "discovery")
    db = root / "arquivo_cdxj" / "archive_news_metadata.sqlite"
    if db.is_file():
        with sqlite3.connect("file:" + db.resolve().as_posix() + "?mode=ro", uri=True) as connection:
            for published, payload in connection.execute(
                    "SELECT source_published_at, payload FROM articles WHERE source_published_at LIKE ?",
                    (source_date + "%",)):
                try:
                    add(json.loads(payload), "index", published)
                except (ValueError, TypeError):
                    continue
    return {"edition": edition, "source_date": source_date, "counts": counts, "matches": matches,
            "truncated": sum(counts.values()) > len(matches)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", type=date.fromisoformat, required=True)
    parser.add_argument("--source-date", type=date.fromisoformat, required=True)
    parser.add_argument("--query", required=True)
    args = parser.parse_args()
    print(json.dumps(inspect(Path.cwd(), str(args.edition), str(args.source_date), args.query), ensure_ascii=False))
