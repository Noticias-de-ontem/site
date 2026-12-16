import tempfile
import threading
import unittest
from unittest.mock import patch

import publisher as p


class _EmptyMetadataIndex:
    def __init__(self, _path):
        pass

    def for_day(self, _month, _day):
        return []


class ArchiveSearchRecoveryTests(unittest.TestCase):
    def test_verified_records_are_yielded_before_live_discovery(self):
        record = {"url": "https://example.org/article", "archive_capture_at": "20161216120000",
                  "year": "2015"}
        with patch.dict(p.os.environ, {"ARQUIVO_SEARCH_YEAR_START": "2015",
                                       "ARQUIVO_SEARCH_YEAR_END": "2015"}), \
             patch.object(p, "ArchiveNewsIndex") as index, \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", side_effect=AssertionError("premature discovery")), \
             patch.object(p, "cached_get", side_effect=AssertionError("premature network")):
            index.return_value.for_day.return_value = [record]
            batches = p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16")
            self.assertEqual(next(batches), [record])
        self.assertEqual(list(p._replay_waves([], [record], None, None, 12, 16, 5,
                                             known_already_yielded=True)), [])

    def test_unreachable_archive_pt_opens_global_circuit_breakers(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2020",
                "ARQUIVO_SEARCH_YEAR_END": "2025",
                "ARQUIVO_SEARCH_TERMS": "Portugal",
            },
        ), patch.object(p, "ArchiveNewsIndex", _EmptyMetadataIndex), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "cached_get", side_effect=ConnectionError("offline")) as request:
            result = list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

        self.assertEqual(result, [])
        # Three textsearch failures and three homepage failures stop all
        # further network attempts for the rest of the run.
        self.assertEqual(request.call_count, 6)

    def test_archive_replay_stops_after_consecutive_connection_errors(self):
        calls = []
        lock = threading.Lock()

        def disconnected(_candidate):
            with lock:
                calls.append(True)
            return None, "ConnectionError"

        candidates = [
            {"url": f"https://example.org/article/{i}",
             "timestamp": f"2016-12-16T{i:02d}:00:00", "year": 2016}
            for i in range(30)
        ]
        with patch.dict(
            p.os.environ,
            {
                "ARQUIVO_REPLAY_WORKERS": "6",
                "ARQUIVO_REPLAY_MAX_PER_EDITION": "100",
                "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600",
            },
        ):
            list(p._replay_waves(candidates, [], None, disconnected, 12, 16, 100))

        self.assertEqual(len(calls), 12)


if __name__ == "__main__":
    unittest.main()
