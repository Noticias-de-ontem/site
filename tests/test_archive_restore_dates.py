import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from archive_news_index import ArchiveNewsIndex, INDEX_DATE_PROVENANCE, verified_index_date
from archive_semantic_index import INDEX_DB, restore_dataset
from pregenerator import _source_publication_date_matches


class ArchiveRestoreDateTests(unittest.TestCase):
    def test_only_supported_publication_dates_before_capture_are_verified(self):
        self.assertEqual(verified_index_date("2015-12-16", "time:published", "20161216120000"), "2015-12-16")
        for published, evidence, capture in (
            ("2015-12-16", "capture:timestamp", "20161216120000"),
            ("2015-12-16", "time:published", "20141216120000"),
            ("2015-12-16", "time:published", "invalid"),
            ("invalid", "time:published", "20161216120000"),
        ):
            self.assertEqual(verified_index_date(published, evidence, capture), "")

    def test_restored_parquet_remains_eligible_in_local_index(self):
        try:
            import duckdb
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "snapshot"
            shard = snapshot / "articles" / "calendar_day=12-16" / "year=2015.parquet"
            shard.parent.mkdir(parents=True)
            with duckdb.connect(":memory:") as db:
                db.execute("""CREATE TABLE facts (
                    article_key VARCHAR, canonical_url VARCHAR, archive_capture_at VARCHAR,
                    source_published_at VARCHAR, date_evidence VARCHAR, title VARCHAR, summary VARCHAR
                )""")
                db.executemany("INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?, ?)", [
                    ("valid", "https://example.org/valid", "20161216120000", "2015-12-16",
                     "time:published", "Notícia", "Resumo da notícia."),
                    ("invalid", "https://example.org/invalid", "20141216120000", "2015-12-16",
                     "time:published", "Notícia inválida", "Resumo."),
                ])
                db.execute("COPY facts TO '" + str(shard).replace("'", "''") + "' (FORMAT PARQUET)")
            restored_root = root / "restored"
            restored_root.mkdir()
            with patch.object(huggingface_hub, "snapshot_download", return_value=str(snapshot)), \
                 patch("archive_semantic_index._read_dataset_token", return_value=None):
                self.assertEqual(restore_dataset(restored_root), 1)
            row, = ArchiveNewsIndex(restored_root / INDEX_DB).for_day(12, 16)
            self.assertEqual(row["source_date_verification"], INDEX_DATE_PROVENANCE)
            row["source_origin"] = "arquivo.pt"
            self.assertEqual(_source_publication_date_matches(row, date(2026, 12, 16)), "2015-12-16")
