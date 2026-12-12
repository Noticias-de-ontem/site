import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from archive_index_report import report
from archive_inventory import catalogue, file_positions, inventory, positions
from archive_routes import build
from archive_scan import scan


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        year = self.root / "2015"
        year.mkdir()
        self.data = year / "01-01.cdxj"
        (year / "01-02.cdxj").write_bytes(b"")
        self.rows = [
            {"url": "https://other.invalid/?url=publico.pt", "domain": "publico.pt"},
            {"url": "https://publico.pt/a?id=1234", "digest": "A"},
            {"url": "https://expresso.sapo.pt/uma-historia-com-muitas-palavras", "digest": "A"},
            {"url": "https://publico.pt/a?id=1234", "digest": "B"},
            {"url": "https://notpublico.pt/2015/01/01/example"},
            {"url": "https://noticias.publico.pt/2015/01/01/story", "title": "Uma notícia"},
        ]
        lines = [f"pt {20150101000000+i} {json.dumps(r, ensure_ascii=False)}\r\n" for i, r in enumerate(self.rows)]
        self.data.write_bytes(("# header\n\n" + "".join(lines)).encode())
        # Unit tests run in-process. CLI validation also exercises spawned workers.
        executor = patch("archive_inventory.ProcessPoolExecutor", ThreadPoolExecutor)
        executor.start()
        self.addCleanup(executor.stop)

    def test_inventory_partitions_every_capture_and_verifies_offsets(self):
        stats = inventory(self.root)
        self.assertEqual(stats["records"], 6)
        self.assertEqual(stats["title"], 1)
        self.assertEqual(stats["article_path"], 2)
        self.assertEqual(stats["other_path"], 1)
        self.assertEqual(stats["other_host"], 2)
        self.assertEqual(stats["repeat_url"], 1)
        self.assertEqual(stats["repeat_digest_in_file"], 1)
        with patch("archive_inventory.inspect_file", side_effect=AssertionError("rescan")):
            self.assertEqual(inventory(self.root), stats)
        build(self.root)
        seen = []
        def replay(item):
            seen.append(item["timestamp"])
            return None, "no_article"
        self.assertEqual(scan(self.root, 2, replay, pause=0)["requests"], 2)
        self.assertEqual(seen, ["20150101000002", "20150101000005"])
        self.assertEqual(scan(self.root, 5, replay, pause=0)["requests"], 4)
        self.assertEqual(scan(self.root, 10, replay, pause=0)["requests"], 0)
        self.assertEqual(len(set(seen)), 6)
        summary = report(self.root, verify_inventory=True)
        self.assertEqual(summary["inventory"]["missing_or_stale_files"], 0)
        self.assertEqual(summary["inventory"]["publication_field"], 0)
        self.assertEqual(summary["ordered_scan"]["positions_processed"], 6)
        self.assertEqual(summary["articles"]["date_supported"], 0)

    def test_replaced_file_does_not_inherit_ordered_cursor(self):
        inventory(self.root)
        build(self.root)
        def replay(item):
            return None, "no_article"
        scan(self.root, 6, replay, pause=0)
        self.data.write_bytes(b'pt 20150101000010 {"url":"https://rtp.pt/novo"}\n')
        self.assertEqual(report(self.root)["inventory"]["missing_or_stale_files"], 1)
        self.assertEqual(scan(self.root, 6, replay, pause=0)["requests"], 1)
        inventory(self.root)
        self.assertEqual(scan(self.root, 6, replay, pause=0)["requests"], 0)
        build(self.root)
        self.assertEqual(report(self.root, verify_inventory=True)["ordered_scan"]["positions_processed"], 1)

    def test_invalid_or_duplicate_offsets_are_detected(self):
        import zlib
        inventory(self.root)
        info = catalogue(self.root)["2015/01-01.cdxj"]
        pointers = file_positions(self.root, "2015/01-01.cdxj", info)
        self.assertEqual(len(pointers), 6)
        with self.assertRaises(ValueError):
            positions(zlib.compress(bytes(48)), info[2], info[0])
        with self.assertRaises(ValueError):
            positions(zlib.compress(bytes(8)), info[2], info[0])
