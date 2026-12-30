import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from archive_news_index import ArchiveNewsIndex, INDEX_DATE_PROVENANCE, verified_index_date
from archive_semantic_index import DATASET_DEFAULT, INDEX_DB, restore_dataset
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
            other_shard = snapshot / "articles" / "calendar_day=12-17" / "year=2015.parquet"
            other_shard.parent.mkdir(parents=True)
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
                db.execute("COPY facts TO '" + str(other_shard).replace("'", "''") + "' (FORMAT PARQUET)")
            restored_root = root / "restored"
            restored_root.mkdir()
            with patch.object(huggingface_hub, "snapshot_download", return_value=str(snapshot)) as download, \
                 patch.object(huggingface_hub, "HfApi") as api, \
                 patch("archive_semantic_index._read_dataset_token", return_value=None):
                api.return_value.dataset_info.return_value = SimpleNamespace(sha="revision-1")
                api.return_value.list_repo_files.return_value = [
                    "articles/calendar_day=12-16/year=2015.parquet",
                    "articles/calendar_day=12-17/year=2015.parquet",
                ]
                self.assertEqual(restore_dataset(restored_root, calendar_day="12-16"), 1)
            self.assertEqual(download.call_args.kwargs["allow_patterns"],
                             ["articles/calendar_day=12-16/year=*.parquet"])
            self.assertEqual(download.call_args.kwargs["revision"], "revision-1")
            self.assertEqual(api.return_value.list_repo_files.call_args.kwargs["revision"], "revision-1")
            self.assertEqual(api.return_value.dataset_info.call_args.kwargs, {"repo_id": DATASET_DEFAULT})
            row, = ArchiveNewsIndex(restored_root / INDEX_DB).for_day(12, 16)
            self.assertEqual(row["source_date_verification"], INDEX_DATE_PROVENANCE)
            row["source_origin"] = "arquivo.pt"
            self.assertEqual(_source_publication_date_matches(row, date(2026, 12, 16)), "2015-12-16")

    def test_restore_rejects_missing_shards_from_pinned_repository_snapshot(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        with tempfile.TemporaryDirectory() as temp:
            snapshot = Path(temp) / "snapshot"
            snapshot.mkdir()
            with patch.object(huggingface_hub, "snapshot_download", return_value=str(snapshot)), \
                 patch.object(huggingface_hub, "HfApi") as api, \
                 patch("archive_semantic_index._read_dataset_token", return_value=None):
                api.return_value.dataset_info.return_value = SimpleNamespace(sha="revision-1")
                api.return_value.list_repo_files.return_value = [
                    "articles/calendar_day=12-16/year=2015.parquet",
                    "articles/calendar_day=12-16/year=2016.parquet",
                ]
                with self.assertRaisesRegex(FileNotFoundError, "faltam 2 shards"):
                    restore_dataset(Path(temp) / "restored", calendar_day="12-16")

    def test_restore_rejects_invalid_calendar_days_before_download(self):
        try:
            import duckdb
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        for day in ("../*", "02-30", "12-1"):
            with patch.object(huggingface_hub, "snapshot_download") as download:
                with self.assertRaises(ValueError):
                    restore_dataset(".", calendar_day=day)
                download.assert_not_called()
