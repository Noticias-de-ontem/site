import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from archive_capture_export import _complete, manifest_regresses
from archive_digest_index import INDEX_NAME, build
from archive_inventory import inventory
from build_arquivo_cdxj_index import selected_sources


class CaptureIndexExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "2015").mkdir()
        row = {"url": "https://publico.pt/2015/01/01/noticia", "digest": "A", "mime": "text/html"}
        (self.root / "2015/01-01.cdxj").write_bytes(
            ("20150101000000 " + json.dumps(row) + "\n").encode()
        )
        inventory(self.root, workers=1)
        build(self.root)

    def test_partial_checkpoint_is_explicit_and_strict_export_stays_blocked(self):
        database = self.root / INDEX_NAME
        with closing(sqlite3.connect(database)) as db:
            db.execute(
                "INSERT INTO source_files(path,size,mtime_ns,next_offset,records,digests,duplicates,invalid,complete) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("2015/01-02.cdxj", 0, 0, 0, 0, 0, 0, 0, 0),
            )
            db.commit()

        with self.assertRaises(RuntimeError):
            _complete(database)
        summary = _complete(database, require_complete=False)
        self.assertEqual(summary, (1, 0, 0))

    def test_remote_source_limit_keeps_selection_resumable(self):
        args = Namespace(
            input_dir=None,
            manifest_url="https://example.invalid/manifest",
            collections=None,
            collection_regex=None,
            all_remote=True,
            max_sources=2,
        )
        remote = [{"name": f"collection-{n}.cdxj"} for n in range(4)]
        with patch("build_arquivo_cdxj_index.discover_remote_collections", return_value=remote):
            selected = selected_sources(args)
        self.assertEqual([item["name"] for item in selected], ["collection-0.cdxj", "collection-1.cdxj"])

    def test_remote_source_limit_moves_past_processed_manifest_prefix(self):
        args = Namespace(
            input_dir=None,
            manifest_url="https://example.invalid/manifest",
            collections=None,
            collection_regex=None,
            all_remote=True,
            max_sources=2,
        )
        remote = [{"name": f"collection-{n}.cdxj"} for n in range(6)]
        state = {"processed": {f"collection-{n}.cdxj": {} for n in range(2)}}
        with patch("build_arquivo_cdxj_index.discover_remote_collections", return_value=remote):
            selected = selected_sources(args, state)
        self.assertEqual([item["name"] for item in selected], ["collection-2.cdxj", "collection-3.cdxj"])

    def test_remote_manifest_blocks_a_smaller_checkpoint(self):
        remote = {"source_files": 10, "complete_source_files": 8, "captures": 200}
        self.assertTrue(manifest_regresses(
            {"source_files": 10, "complete_source_files": 7, "captures": 200}, remote
        ))
        self.assertTrue(manifest_regresses(
            {"source_files": 9, "complete_source_files": 8, "captures": 201}, remote
        ))
        self.assertFalse(manifest_regresses(
            {"source_files": 10, "complete_source_files": 8, "captures": 200}, remote
        ))

    def test_failed_sources_share_a_bounded_pass_with_fresh_sources(self):
        args = Namespace(
            input_dir=None,
            manifest_url="https://example.invalid/manifest",
            collections=None,
            collection_regex=None,
            all_remote=True,
            max_sources=4,
        )
        remote = [{"name": f"collection-{n}.cdxj"} for n in range(6)]
        state = {
            "failed": {"collection-0.cdxj": {}},
            "processed": {"collection-1.cdxj": {}},
        }
        with patch("build_arquivo_cdxj_index.discover_remote_collections", return_value=remote):
            selected = selected_sources(args, state)
        names = [item["name"] for item in selected]
        self.assertIn("collection-0.cdxj", names)
        self.assertIn("collection-2.cdxj", names)
        self.assertEqual(len(names), 4)


if __name__ == "__main__":
    unittest.main()
