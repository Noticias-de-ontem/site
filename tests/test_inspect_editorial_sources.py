import gzip
import json
import sqlite3

from scripts.inspect_editorial_sources import inspect


def test_source_inspection_filters_dates_and_preserves_origins(tmp_path):
    db = tmp_path / "arquivo_cdxj" / "archive_news_metadata.sqlite"
    db.parent.mkdir()
    row = {"title": "Decisão pública", "url": "https://example.org/a", "source_published_at": "2020-03-12"}
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE articles (source_published_at TEXT, payload TEXT)")
        connection.execute("INSERT INTO articles VALUES (?, ?)", ("2020-03-12", json.dumps(row)))
    snapshot = tmp_path / "temp_pregen" / "editorial_discovery" / "2027-03-12" / "snapshot.json.gz"
    snapshot.parent.mkdir(parents=True)
    with gzip.open(snapshot, "wt", encoding="utf-8") as handle:
        json.dump({"rows": [row, dict(row, source_published_at="2020-03-13")]}, handle)
    result = inspect(tmp_path, "2027-03-12", "2020-03-12", "decisao")
    assert result["counts"] == {"discovery": 1, "index": 1}
    assert all(match["source_date"] == "2020-03-12" for match in result["matches"])
