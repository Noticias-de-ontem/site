"""Check that the restored index contains verified records for the target day."""
import sqlite3
import sys
from datetime import date
from pathlib import Path

day = date.fromisoformat(sys.argv[1])
database = Path("arquivo_cdxj/archive_news_metadata.sqlite").resolve()
if not database.is_file():
    raise SystemExit("Índice editorial ausente.")
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    count = connection.execute(
        "SELECT count(*) FROM articles WHERE substr(source_published_at, 6, 5) = ? "
        "AND coalesce(date_evidence, '') <> '' AND substr(source_published_at, 1, 4) < ?",
        (day.strftime("%m-%d"), str(day.year)),
    ).fetchone()[0]
if not count:
    raise SystemExit("O índice restaurado não contém notícias verificadas para a data pedida.")
print(f"Índice verificado para {day}: {count} registos.")
