import tempfile
import threading
import unittest
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import publisher as p


class _EmptyMetadataIndex:
    def __init__(self, _path):
        pass

    def for_day(self, _month, _day):
        return []


def _coverage_metadata_index(known):
    key_for = p.ArchiveNewsIndex.key_for

    class _CoverageMetadataIndex:
        persisted = set()

        @staticmethod
        def key_for(url, stamp):
            return key_for(url, stamp)

        def __init__(self, _path):
            pass

        def for_day(self, _month, _day):
            return list(known)

        def replay_state(self, candidates):
            keys = set(candidates)
            return self.persisted & keys, set()

        def put_many(self, pages, attempts=None, return_pages=False):
            self.persisted.update(
                self.key_for(page["url"], page["archive_capture_at"])
                for page in pages
            )
            return list(pages) if return_pages else None

    return _CoverageMetadataIndex


class ArchiveSearchRecoveryTests(unittest.TestCase):
    def test_public_capture_index_requires_complete_manifest(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        with tempfile.TemporaryDirectory() as work:
            manifest = Path(work) / "index_manifest.json"
            manifest.write_text(json.dumps({"complete": True, "captures": 4}), encoding="utf-8")
            state = {}
            with patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(manifest)):
                api.return_value.list_repo_files.return_value = [
                    "index_manifest.json", "captures/source_day=12-16/data.parquet"
                ]
                paths = p._hf_capture_files_for_day(
                    "MaNmAxImO/arquivo-pt-capture-index", 12, 16, [2020], "main",
                    failure_state=state,
                )
            self.assertEqual(paths, ["captures/source_day=12-16/data.parquet"])
            self.assertEqual(state["capture_index_manifest_complete"], True)
            self.assertRegex(state["capture_index_cache_identity"], r"^main:[0-9a-f]{64}$")
            self.assertNotIn("metadata_errors", state)

    def test_partial_public_capture_manifest_blocks_remote_shards(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        with tempfile.TemporaryDirectory() as work:
            manifest = Path(work) / "index_manifest.json"
            manifest.write_text(json.dumps({"complete": False, "captures": 4}), encoding="utf-8")
            state = {}
            with patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(manifest)):
                api.return_value.list_repo_files.return_value = [
                    "index_manifest.json", "captures/source_day=12-16/data.parquet"
                ]
                paths = p._hf_capture_files_for_day(
                    "MaNmAxImO/arquivo-pt-capture-index", 12, 16, [2020], "main",
                    failure_state=state,
                )
            self.assertEqual(paths, [])
            self.assertIn("capture_index_incomplete", state["metadata_errors"])
            self.assertFalse(state["capture_index_manifest_complete"])

    def test_missing_public_capture_manifest_blocks_remote_shards(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        state = {}
        with patch.object(huggingface_hub, "HfApi") as api:
            api.return_value.list_repo_files.return_value = [
                "captures/source_day=12-16/data.parquet"
            ]
            paths = p._hf_capture_files_for_day(
                "MaNmAxImO/arquivo-pt-capture-index", 12, 16, [2020], "main",
                failure_state=state,
            )
        self.assertEqual(paths, [])
        self.assertIn("capture_index_manifest_missing", state["metadata_errors"])

    def test_malformed_public_capture_manifest_blocks_remote_shards(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        with tempfile.TemporaryDirectory() as work:
            manifest = Path(work) / "index_manifest.json"
            manifest.write_text('{"complete": true,', encoding="utf-8")
            state = {}
            with patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(manifest)):
                api.return_value.list_repo_files.return_value = [
                    "index_manifest.json", "captures/source_day=12-16/data.parquet"
                ]
                paths = p._hf_capture_files_for_day(
                    "MaNmAxImO/arquivo-pt-capture-index", 12, 16, [2020], "main",
                    failure_state=state,
                )
            self.assertEqual(paths, [])
            self.assertIn("capture_index_manifest_invalid", state["metadata_errors"])

    def test_public_capture_manifest_with_bad_checksum_blocks_remote_shards(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        with tempfile.TemporaryDirectory() as work:
            manifest = Path(work) / "index_manifest.json"
            manifest.write_text(json.dumps({
                "complete": True, "captures": 4, "manifest_sha256": "0" * 64,
            }), encoding="utf-8")
            state = {}
            with patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(manifest)):
                api.return_value.list_repo_files.return_value = [
                    "index_manifest.json", "captures/source_day=12-16/data.parquet"
                ]
                paths = p._hf_capture_files_for_day(
                    "MaNmAxImO/arquivo-pt-capture-index", 12, 16, [2020], "main",
                    failure_state=state,
                )
            self.assertEqual(paths, [])
            self.assertIn("capture_index_manifest_checksum_invalid", state["metadata_errors"])

    def test_custom_capture_repository_without_manifest_keeps_legacy_behavior(self):
        try:
            import huggingface_hub
        except ImportError:
            self.skipTest("Hugging Face dependency is not installed")
        state = {}
        with patch.object(huggingface_hub, "HfApi") as api:
            api.return_value.list_repo_files.return_value = [
                "captures/source_day=12-16/data.parquet"
            ]
            paths = p._hf_capture_files_for_day(
                "local/test-capture-index", 12, 16, [2020], "main", failure_state=state
            )
        self.assertEqual(paths, ["captures/source_day=12-16/data.parquet"])
        self.assertNotIn("metadata_errors", state)

    def test_live_discovery_rotation_changes_year_and_term_order(self):
        years = [2010, 2011, 2012]
        terms = ["a", "b", "c"]
        first_years = p._rotate_arquivo_live_values(years, 10)
        second_years = p._rotate_arquivo_live_values(years, 11)
        first_terms = p._rotate_arquivo_live_values(terms, 11)
        second_terms = p._rotate_arquivo_live_values(terms, 12)

        self.assertNotEqual(first_years[0], second_years[0])
        self.assertNotEqual(first_terms[0], second_terms[0])
        self.assertEqual(set(first_years), set(second_years))
        self.assertEqual(set(first_terms), set(second_terms))

    def test_live_discovery_cursor_advances_same_target_retry(self):
        clock = [0.0]
        requests = []

        class _EmptyResponse:
            status_code = 200
            text = '{"responseItems": []}'
            content = b""

        def live_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            clock[0] += 1.0
            return _EmptyResponse()

        def continue_with_stored(*_args, **_kwargs):
            yield []

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2012",
                "ARQUIVO_SEARCH_TERMS": "a,b,c",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "1",
            },
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "_replay_waves", side_effect=continue_with_stored), \
             patch.object(p, "cached_get", side_effect=live_request), \
             patch.object(p.time, "monotonic", side_effect=lambda: clock[0]):
            for _ in range(5):
                list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))
                clock[0] = 0.0

        text_requests = [request for request in requests if request[1] is not None]
        self.assertGreaterEqual(len(text_requests), 3)
        self.assertGreaterEqual(len({request[1]["from"][:4] for request in text_requests}), 2)
        self.assertNotEqual(text_requests[0][1]["from"][:4], text_requests[-1][1]["from"][:4])

    def test_failed_live_query_does_not_pin_cursor_to_one_year(self):
        requests = []

        def failed_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            raise ConnectionError("offline")

        def continue_with_stored(*_args, **_kwargs):
            yield []

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2012",
                "ARQUIVO_SEARCH_TERMS": "Portugal",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
                "ARQUIVO_TEXTSEARCH_MAX_FAILURES_PER_YEAR": "1",
                "ARQUIVO_TEXTSEARCH_GLOBAL_FAILURE_LIMIT": "1",
                "ARQUIVO_HOMEPAGE_MAX_FAILURES_PER_YEAR": "1",
                "ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT": "1",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "100",
            },
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "_replay_waves", side_effect=continue_with_stored), \
             patch.object(p, "cached_get", side_effect=failed_request):
            list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))
            list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

        text_requests = [request for request in requests if request[1] is not None]
        self.assertGreaterEqual(len(text_requests), 2)
        self.assertNotEqual(text_requests[0][1]["from"][:4], text_requests[1][1]["from"][:4])

    def test_live_candidates_are_staged_before_cursor_advance_if_replay_is_interrupted(self):
        requests = []
        checkpoints = []

        class _ArticleResponse:
            status_code = 200
            text = '{"responseItems": [{"title": "A sufficiently long article title", "originalURL": "https://publico.pt/noticia/story", "tstamp": "20101216120000"}]}'
            content = b""

        def live_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            return _ArticleResponse()

        replay_calls = []

        def abort_replay(*_args, **_kwargs):
            replay_calls.append(True)
            # The first wave is the coverage probe. Let live discovery run so
            # resuming that same generator exercises the durable staging
            # boundary.
            yield []
            raise KeyboardInterrupt()

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2011",
                "ARQUIVO_SEARCH_TERMS": "a",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "100",
            },
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "_replay_waves", side_effect=abort_replay), \
             patch.object(p, "cached_get", side_effect=live_request):
            real_save = p._save_arquivo_live_cursor

            def save(index, key, cursor):
                checkpoints.append((index, key, cursor))
                return real_save(index, key, cursor)

            with patch.object(p, "_save_arquivo_live_cursor", side_effect=save):
                with self.assertRaises(KeyboardInterrupt):
                    list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

            self.assertGreaterEqual(len(requests), 1)
            self.assertGreaterEqual(len(checkpoints), 3)
            staged = p._read_arquivo_live_candidates(checkpoints[-1][0], checkpoints[-1][1])
            self.assertEqual([item["url"] for item in staged], ["https://publico.pt/noticia/story"])

    def test_staged_live_candidates_reenter_replay_when_live_search_is_skipped(self):
        candidate = {
            "url": "https://publico.pt/noticia/staged",
            "title": "A staged live article candidate",
            "snippet": "Candidate retained across interruption",
            "timestamp": "20101216120000",
            "domain": "publico.pt",
            "year": 2010,
        }
        known = [
            {
                "url": f"https://publico.pt/noticia/known-{index}",
                "archive_capture_at": "20101216120000",
                "year": "2010",
            }
            for index in range(100)
        ]
        replay = {}
        selected = {}

        def continue_with_stored(ordered, *_args, **_kwargs):
            replay["ordered"] = list(ordered)
            yield []

        def select_candidates(candidates, max_total=0):
            selected["candidates"] = list(candidates)
            return list(enumerate(candidates))

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2010",
                "ARQUIVO_SEARCH_TERMS": "a",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
            },
        ):
            index = p.ArchiveNewsIndex(f"{work}/metadata.sqlite")
            cursor_key = p._arquivo_live_cursor_key(
                "pt", 12, 16, [2010], ["a"],
                [{"domain": "publico.pt", "url": "https://publico.pt/"}],
            )
            self.assertTrue(p._save_arquivo_live_candidates(index, cursor_key, [candidate]))
            with patch.object(p, "iter_hf_verified_news_for_day", return_value=known), \
                 patch.object(p, "indexed_captures", return_value=[]), \
                 patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
                 patch.object(p, "other_captures", return_value=[]), \
                 patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
                 patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
                 patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
                 patch.object(p, "select_arquivo_candidate_pool", side_effect=select_candidates), \
                 patch.object(p, "_replay_waves", side_effect=continue_with_stored), \
                 patch.object(p, "cached_get", side_effect=AssertionError("live search should be skipped")):
                result = list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

        self.assertEqual(result, [[]])
        self.assertIn(candidate, selected["candidates"])
        self.assertIn(candidate, replay["ordered"])

    def test_transient_live_failure_checkpoints_before_next_request(self):
        requests = []
        checkpoints = []

        class _UnavailableResponse:
            status_code = 503
            text = ""
            content = b""

        def live_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            if len(requests) == 1:
                return _UnavailableResponse()
            raise KeyboardInterrupt()

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2012",
                "ARQUIVO_SEARCH_TERMS": "a,b,c",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "100",
            },
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "cached_get", side_effect=live_request):
            real_save = p._save_arquivo_live_cursor

            def save(index, key, cursor):
                checkpoints.append((index, key, cursor))
                return real_save(index, key, cursor)

            with patch.object(p, "_save_arquivo_live_cursor", side_effect=save):
                with self.assertRaises(KeyboardInterrupt):
                    list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

            self.assertGreaterEqual(len(requests), 2)
            self.assertGreaterEqual(len(checkpoints), 2)
            first_query = requests[0][1]
            second_query = requests[1][1]
            self.assertIsNotNone(first_query)
            self.assertIsNotNone(second_query)
            # A temporary 503 is deferred to the next normal rotation; the
            # checkpoint must be durable before that next request is attempted.
            self.assertEqual(
                checkpoints[-1][2],
                (first_query["from"][:4], second_query["q"]),
            )
            self.assertEqual(
                checkpoints[-1][0].get_live_discovery_cursor(checkpoints[-1][1]),
                checkpoints[-1][2],
            )

    def test_staged_candidate_survives_transient_replay_failure(self):
        candidate = {
            "url": "https://publico.pt/noticia/retry",
            "title": "A staged retry candidate",
            "snippet": "Candidate remains available after temporary outage",
            "timestamp": "20101216120000",
            "domain": "publico.pt",
            "year": 2010,
        }
        with tempfile.TemporaryDirectory() as work:
            index = p.ArchiveNewsIndex(f"{work}/metadata.sqlite")
            cursor_key = "retry-cursor"
            self.assertTrue(p._save_arquivo_live_candidates(index, cursor_key, [candidate]))

            def unavailable(_candidate):
                return None, "archive_ConnectionError"

            list(p._replay_waves(
                [candidate], [], index, unavailable, 12, 16, 1,
                on_replay_persisted=lambda keys: p._drop_arquivo_live_candidates(
                    index, cursor_key, keys
                ),
            ))

            staged = p._read_arquivo_live_candidates(index, cursor_key)
            self.assertEqual([item["url"] for item in staged], [candidate["url"]])

    def test_homepage_cursor_stays_on_source_when_parsing_is_interrupted(self):
        requests = []
        checkpoints = []

        class _HomepageResponse:
            status_code = 200
            content = b"<html></html>"

        def live_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            return _HomepageResponse()

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2010",
                "ARQUIVO_SEARCH_TERMS": "",
                "ARQUIVO_SOURCE_DOMAINS": "publico.pt",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "100",
            },
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "cached_get", side_effect=live_request), \
             patch("bs4.BeautifulSoup", side_effect=KeyboardInterrupt()):
            real_save = p._save_arquivo_live_cursor

            def save(index, key, cursor):
                checkpoints.append((index, key, cursor))
                return real_save(index, key, cursor)

            with patch.object(p, "_save_arquivo_live_cursor", side_effect=save):
                with self.assertRaises(KeyboardInterrupt):
                    list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

            self.assertEqual(len(requests), 1)
            self.assertGreaterEqual(len(checkpoints), 1)
            self.assertEqual(checkpoints[-1][2], ("2010", "@homepage:0"))
            self.assertEqual(
                checkpoints[-1][0].get_live_discovery_cursor(checkpoints[-1][1]),
                checkpoints[-1][2],
            )

    def test_homepage_rotation_works_without_search_terms(self):
        class _MissingPage:
            status_code = 404

        def continue_with_stored(*_args, **_kwargs):
            yield []

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2012",
             "ARQUIVO_SEARCH_TERMS": "", "ARQUIVO_SOURCE_DOMAINS": "publico.pt"},
        ), patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "_replay_waves", side_effect=continue_with_stored), \
             patch.object(p, "cached_get", return_value=_MissingPage()):
            self.assertEqual(list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16")), [[]])

    def test_live_discovery_deadline_falls_through_to_stored_captures(self):
        candidate = {
            "url": "https://publico.pt/noticia/stored",
            "title": "Stored capture",
            "timestamp": "20101216120000",
            "domain": "publico.pt",
            "year": 2010,
        }
        clock = [0.0]
        requests = []
        replay = {}

        class _EmptyResponse:
            status_code = 200
            text = '{"responseItems": []}'
            content = b""

        def live_request(url, params=None, timeout=None):
            requests.append((url, params, timeout))
            clock[0] += 1.0
            return _EmptyResponse()

        def continue_with_stored(ordered, *_args, **_kwargs):
            replay["ordered"] = list(ordered)
            yield [candidate]

        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {
                "ARQUIVO_CDXJ_DIR": work,
                "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
                "ARQUIVO_SEARCH_YEAR_START": "2010",
                "ARQUIVO_SEARCH_YEAR_END": "2012",
                "ARQUIVO_SEARCH_TERMS": "Portugal,noticia",
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS": "1",
            },
        ), patch.object(p, "ArchiveNewsIndex", _EmptyMetadataIndex), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[candidate]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[(0, candidate)]), \
             patch.object(p, "_replay_waves", side_effect=continue_with_stored), \
             patch.object(p, "cached_get", side_effect=live_request), \
             patch.object(p.time, "monotonic", side_effect=lambda: clock[0]):
            result = list(p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16"))

        self.assertEqual(result, [[candidate]])
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][2], 1.0)
        self.assertEqual(replay["ordered"], [candidate])

    def test_unrestricted_archive_candidates_include_other_publishers(self):
        record = {"url": "https://jornal-regional.example/noticia/2016/12/16/acontecimento",
                  "timestamp": "20161217120000", "route_day": "12-16", "mime": "text/html"}
        candidate = p._capture_candidate(record, None, set(), 12, 16)
        self.assertEqual(candidate["domain"], "jornal-regional.example")
        self.assertEqual(candidate["publication_hint"], "2016-12-16")
        self.assertIsNone(p._capture_candidate(record, [{"domain": "publico.pt"}], set(), 12, 16))
        self.assertIsNone(p._capture_candidate(record, [{"domain": "publico.pt"}], set(), 12, 16, indexed=True))

    def test_unrestricted_archive_still_rejects_url_credentials(self):
        record = {"url": "https://user@jornal-regional.example/noticia/2016/12/16/acontecimento",
                  "timestamp": "20161217120000", "route_day": "12-16"}
        self.assertIsNone(p._capture_candidate(record, None, set(), 12, 16))

    def test_cross_day_hints_remain_unverified_replay_candidates(self):
        try:
            import duckdb
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "hints.parquet"
            with duckdb.connect(":memory:") as db:
                db.execute("""CREATE TABLE hints (
                    url VARCHAR, captured_at VARCHAR, digest VARCHAR, mime VARCHAR,
                    source_file VARCHAR, byte_offset BIGINT
                )""")
                db.execute("INSERT INTO hints VALUES (?, ?, ?, ?, ?, ?)", [
                    "https://publico.pt/noticia/2016/12/16/story", "20161217120000",
                    "digest", "text/html", "2016/12-17.cdxj", 10])
                db.execute("COPY hints TO '" + str(path).replace("'", "''") + "' (FORMAT PARQUET)")
            with patch.object(p, "ARQUIVO_CAPTURE_HINTS_REVISION", "test"), \
                 patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(path)):
                api.return_value.list_repo_files.return_value = [
                    "publication_hints/route_day=12-16/data.parquet"]
                rows = list(p.iter_hf_publication_hints_for_day(12, 16))
            self.assertEqual(len(rows), 1)
            row = dict(rows[0], timestamp=rows[0]["captured_at"])
            candidate = p._capture_candidate(row, [{"domain": "publico.pt"}], set(), 12, 16)
            self.assertEqual(candidate["timestamp"], "20161217120000")
            self.assertFalse(candidate["verified_pointer"])
            self.assertNotIn("source_published_at", candidate)

    def test_bootstrap_hints_remain_available_when_main_has_no_snapshot(self):
        try:
            import duckdb
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "hints.parquet"
            with duckdb.connect() as db:
                db.execute("CREATE TABLE hints AS SELECT 'https://publico.pt/a' AS url, "
                           "'20161217120000' AS captured_at, 'a' AS digest, 'text/html' AS mime, "
                           "'2016/12-17.cdxj' AS source_file, 1::BIGINT AS byte_offset")
                db.execute("COPY hints TO '" + str(path).replace("'", "''") + "' (FORMAT PARQUET)")
            with patch.object(p, "ARQUIVO_CAPTURE_HINTS_REVISION", "main"), \
                 patch.object(p, "ARQUIVO_CAPTURE_HF_REPO", "MaNmAxImO/arquivo-pt-capture-index"), \
                 patch.object(huggingface_hub, "HfApi") as api, \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(path)) as download:
                api.return_value.list_repo_files.side_effect = OSError()
                rows = list(p.iter_hf_publication_hints_for_day(12, 16))
            self.assertEqual(len(rows), 1)
            self.assertEqual(download.call_args.kwargs["revision"], p.ARQUIVO_CAPTURE_HINTS_SEED)

    def test_remote_capture_hints_prioritize_dates_and_interleave_years(self):
        try:
            import duckdb
            import huggingface_hub
        except ImportError:
            self.skipTest("Parquet dependencies are not installed")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "captures.parquet"
            with duckdb.connect(":memory:") as db:
                db.execute("""CREATE TABLE captures (
                    source_file VARCHAR, byte_offset BIGINT, captured_at VARCHAR, url VARCHAR,
                    digest VARCHAR, mime VARCHAR, source_year VARCHAR, source_day VARCHAR
                )""")
                db.executemany("INSERT INTO captures VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                    ("1999/12-16", 1, "19991216120000", "https://publico.pt/", "a", "text/html", "1999", "12-16"),
                    ("1999/12-16", 2, "19991216120000", "https://publico.pt/noticia/1999/12/16/a", "b", "text/html", "1999", "12-16"),
                    ("2015/12-16", 1, "20151216120000", "https://publico.pt/noticia/2015/12/16/b", "c", "text/html", "2015", "12-16"),
                    ("2015/12-16", 2, "20151216120000", "https://publico.pt/noticia/c", "d", "text/html", "2015", "12-16"),
                ])
                db.execute("COPY captures TO '" + str(path).replace("'", "''") + "' (FORMAT PARQUET)")
            with patch.object(p, "ARQUIVO_CAPTURE_HF_REPO", "test"), \
                 patch.object(p, "_hf_capture_files_for_day", return_value=["captures.parquet"]), \
                 patch.object(huggingface_hub, "hf_hub_download", return_value=str(path)) as download:
                downloads = {}
                rows = list(p.iter_hf_capture_records_for_day(12, 16, [1999, 2015], downloads=downloads))
                again = list(p.iter_hf_capture_records_for_day(12, 16, [1999, 2015], downloads=downloads))
                download.assert_called_once()
                self.assertEqual(rows, again)
            self.assertEqual([row["digest"] for row in rows], ["c", "b", "d", "a"])

    def test_coverage_wave_enters_competition_before_known_records_can_early_return(self):
        known = [
            {"url": f"https://publico.pt/known/{i}",
             "archive_capture_at": "20101216120000", "year": "2010"}
            for i in range(10)
        ]
        records = [
            {"url": "https://publico.pt/noticia/2010/12/16/raw-one",
             "captured_at": "20101216120000", "source_year": "2010",
             "digest": "raw-one", "mime": "text/html"},
            {"url": "https://publico.pt/noticia/2010/12/16/raw-two",
             "captured_at": "20101216120000", "source_year": "2010",
             "digest": "raw-two", "mime": "text/html"},
        ]
        fetch = MagicMock(side_effect=lambda item: (
            {"url": item["url"], "archive_capture_at": item["timestamp"],
             "source_published_at": "2010-12-16", "source_url": item["url"]}, ""
        ))
        index_class = _coverage_metadata_index(known)
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010",
             "ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_CAPTURE_HF_BATCH_ROWS": "2"},
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=records), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                  target_date="2026-12-16")
            first = next(batches)
            self.assertEqual({item["url"] for item in first},
                             {item["url"] for item in known})
            self.assertEqual(fetch.call_count, 0)
            rest = list(batches)
            selected_url = fetch.call_args_list[0].args[0]["url"]

        self.assertEqual(fetch.call_count, 2)
        replayed = {item["url"] for batch in rest for item in batch}
        self.assertIn(selected_url, replayed)
        self.assertEqual(len(replayed), 2)

    def test_coverage_window_is_diverse_across_metadata_years(self):
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        records = [
            {"url": f"https://publico.pt/old/{i}", "captured_at": "19991216120000",
             "source_year": "1999", "digest": f"old-{i}", "mime": "text/html"}
            for i in range(2)
        ] + [
            {"url": f"https://publico.pt/new/{i}", "captured_at": "20151216120000",
             "source_year": "2015", "digest": f"new-{i}", "mime": "text/html"}
            for i in range(2)
        ]
        fetch = MagicMock(side_effect=lambda item: (
            {"url": item["url"], "archive_capture_at": item["timestamp"],
             "source_published_at": "2016-12-16", "source_url": item["url"]}, ""
        ))
        index_class = _coverage_metadata_index(known)
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "1999", "ARQUIVO_SEARCH_YEAR_END": "2015",
             "ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_CAPTURE_HF_BATCH_ROWS": "4"},
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=records), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=2,
                                                       target_date="2026-12-16"))

        raw = [item for batch in batches for item in batch if item["url"] != known[0]["url"]]
        self.assertEqual({item["archive_capture_at"][:4] for item in raw}, {"1999", "2015"})

    def test_coverage_scan_can_promote_a_late_high_signal_metadata_row(self):
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        records = [
            {"url": f"https://publico.pt/archive/{i}", "captured_at": "20101216120000",
             "source_year": "2010", "digest": f"low-{i}", "mime": "text/html"}
            for i in range(8)
        ]
        records.append({
            "url": "https://publico.pt/politica/2010/12/16/decisao-do-governo",
            "captured_at": "20101216120000", "source_year": "2010",
            "digest": "high", "mime": "text/html",
        })
        fetch = MagicMock(side_effect=lambda item: (
            {"url": item["url"], "archive_capture_at": item["timestamp"],
             "source_published_at": "2010-12-16", "source_url": item["url"]}, ""
        ))
        index_class = _coverage_metadata_index(known)
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010",
             "ARQUIVO_REPLAY_WORKERS": "1"},
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=records), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                       target_date="2026-12-16"))

        replay_batches = [batch for batch in batches[1:] if batch]
        self.assertEqual(replay_batches[0][0]["url"], records[-1]["url"])
        self.assertIn(records[-1]["url"], {item["url"] for batch in batches for item in batch})

    def test_local_and_remote_overlap_does_not_hide_the_local_candidate(self):
        local = {
            "url": "https://publico.pt/politica/2010/12/16/decisao-do-governo",
            "timestamp": "20101216120000", "route_day": "12-16",
            "title": "Governo aprova decisão nacional", "digest": "same",
        }
        remote = {
            "url": local["url"], "captured_at": local["timestamp"],
            "source_year": "2010", "digest": "same", "mime": "text/html",
        }
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        fetch = MagicMock(return_value=(
            {"url": local["url"], "archive_capture_at": local["timestamp"],
             "source_published_at": "2010-12-16", "source_url": local["url"]}, ""
        ))
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010"},
        ), patch.object(p, "ArchiveNewsIndex", _coverage_metadata_index(known)), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[local]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[remote]), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1))
        self.assertIn(local["url"], {item["url"] for batch in batches for item in batch})
        fetch.assert_called_once()

    def test_capture_for_date_verified_hf_article_is_not_replayed_again(self):
        known_url = "https://publico.pt/politica/2010/12/16/noticia-verificada"
        known = [{
            "url": known_url,
            "canonical_url": known_url,
            "archive_capture_at": "20101216120000",
            "source_published_at": "2010-12-16T11:00:00Z",
            "source_date_evidence": "time:published",
            "year": "2010",
            "title": "Notícia com data de publicação confirmada",
            "summary": "Resumo guardado no índice verificado.",
        }]
        records = [
            {"url": known_url, "captured_at": "20101216130000", "source_year": "2010",
             "digest": "another-capture-of-known-article", "mime": "text/html"},
            {"url": "https://publico.pt/politica/2010/12/16/noticia-nova",
             "captured_at": "20101216130100", "source_year": "2010",
             "digest": "new-article", "mime": "text/html"},
        ]
        fetch = MagicMock(return_value=(
            {"url": records[1]["url"], "archive_capture_at": records[1]["captured_at"],
             "source_published_at": "2010-12-16", "source_date_evidence": "time:published",
             "source_url": records[1]["url"]}, ""
        ))
        completion = {}
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010",
             "ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_CAPTURE_HF_BATCH_ROWS": "2"},
        ), patch.object(p, "ArchiveNewsIndex", _coverage_metadata_index(known)), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=records), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = list(p.iter_arquivo_news_batches(
                "pt", 12, 16, max_items=2, target_date="2026-12-16", replay_completion=completion
            ))

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0]["url"], records[1]["url"])
        yielded_urls = {item["url"] for batch in batches for item in batch}
        self.assertIn(known_url, yielded_urls)
        self.assertIn(records[1]["url"], yielded_urls)
        self.assertTrue(completion["complete"])

    def test_staged_candidate_is_replayed_when_remote_metadata_is_empty(self):
        candidate = {"url": "https://publico.pt/noticia/staged", "title": "Notícia guardada",
                     "timestamp": "20101216120000", "domain": "publico.pt", "year": 2010}
        fetch = MagicMock(return_value=(
            {"url": candidate["url"], "archive_capture_at": candidate["timestamp"],
             "source_published_at": "2010-12-16", "source_url": candidate["url"]}, ""
        ))
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010"},
        ), patch.object(p, "ArchiveNewsIndex", _coverage_metadata_index([])), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_read_arquivo_live_candidates", return_value=[candidate]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            first = next(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1))
        self.assertEqual([item["url"] for item in first], [candidate["url"]])
        fetch.assert_called_once()

    def test_warm_coverage_run_is_idempotent_after_replay_state_is_persisted(self):
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        record = {"url": "https://publico.pt/noticia/2010/12/16/raw",
                  "captured_at": "20101216120000", "source_year": "2010",
                  "digest": "raw", "mime": "text/html"}
        fetch = MagicMock(return_value=(
            {"url": record["url"], "archive_capture_at": record["captured_at"],
             "source_published_at": "2010-12-16", "source_url": record["url"]}, ""
        ))
        index_class = _coverage_metadata_index(known)
        common = {"ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010",
                  "ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_CAPTURE_HF_BATCH_ROWS": "1"}
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ, {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite", **common}
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[record]), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            cold = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                    target_date="2026-12-16"))
            warm = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                    target_date="2026-12-16"))

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual([item["url"] for item in cold[0]], [known[0]["url"]])
        self.assertEqual([item["url"] for batch in cold for item in batch],
                         [known[0]["url"], record["url"]])
        self.assertEqual([item["url"] for item in warm[0]], [known[0]["url"]])

    def test_coverage_retrieval_failure_keeps_later_metadata_candidates_eligible(self):
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        records = [
            {"url": f"https://publico.pt/noticia/2010/12/16/raw-{i}",
             "captured_at": "20101216120000", "source_year": "2010",
             "digest": f"raw-{i}", "mime": "text/html"}
            for i in range(2)
        ]
        fetch = MagicMock(return_value=(None, "ConnectionError"))
        index_class = _coverage_metadata_index(known)
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010",
             "ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_CAPTURE_HF_BATCH_ROWS": "2"},
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=records), \
             patch.object(p, "fetch_archive_page", side_effect=fetch):
            batches = p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                  target_date="2026-12-16")
            first = next(batches)
            list(batches)

        self.assertEqual([item["url"] for item in first], [known[0]["url"]])
        self.assertEqual({call.args[0]["url"] for call in fetch.call_args_list},
                         {item["url"] for item in records})

    def test_metadata_scan_failure_falls_back_to_verified_cache(self):
        known = [{"url": "https://publico.pt/known", "archive_capture_at": "20101216120000",
                  "year": "2010"}]
        index_class = _coverage_metadata_index(known)
        with tempfile.TemporaryDirectory() as work, patch.dict(
            p.os.environ,
            {"ARQUIVO_CDXJ_DIR": work, "ARQUIVO_NEWS_METADATA_DB": f"{work}/metadata.sqlite",
             "ARQUIVO_SEARCH_YEAR_START": "2010", "ARQUIVO_SEARCH_YEAR_END": "2010"},
        ), patch.object(p, "ArchiveNewsIndex", index_class), \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=["capture.parquet"]), \
             patch.object(p, "iter_hf_publication_hints_for_day", side_effect=RuntimeError("metadata offline")), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]):
            completion = {}
            batches = list(p.iter_arquivo_news_batches("pt", 12, 16, max_items=1,
                                                       target_date="2026-12-16",
                                                       replay_completion=completion))

        self.assertEqual(batches[0], known)
        self.assertFalse(completion["complete"])
        self.assertEqual(completion["stop_reason"], "archive_metadata_incomplete")
        self.assertIn("capture_metadata_first_pass_failed", completion["metadata_errors"])

    def test_publisher_fallback_requires_a_verified_original_article(self):
        article = {"url": "http://www.publico.pt/noticia/arquivo", "timestamp": "20161216120000",
                   "domain": "publico.pt"}
        html = b"""<html><head><meta property="article:published_time" content="2015-12-16"></head>
        <body><article><h1>Parliament announces a new national measure</h1>
        <p>The parliament adopted a national measure affecting access to public services.</p>
        </article></body></html>"""
        response = MagicMock(status_code=200, headers={"Content-Type": "text/html"})
        response.__enter__.return_value = response
        response.iter_content.return_value = [html]
        with patch.object(p.requests, "get", return_value=response) as get:
            page, error = p.fetch_publisher_page(article)
            self.assertEqual(error, "")
            self.assertEqual(page["source_published_at"], "2015-12-16")
            self.assertEqual(page["source_url"], "https://www.publico.pt/noticia/arquivo")
            self.assertEqual(page["source_access_method"], "publisher")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
        with patch.object(p.requests, "get") as get:
            self.assertIsNone(p.fetch_publisher_page(dict(article, url="http://127.0.0.1/private"))[0])
            self.assertIsNone(p.fetch_publisher_page(dict(article, url="https://publico.pt.evil.example/a"))[0])
            get.assert_not_called()
        response.status_code = 302
        with patch.object(p.requests, "get", return_value=response):
            self.assertIsNone(p.fetch_publisher_page(article)[0])
        response.status_code = 200
        response.iter_content.return_value = [html.replace(
            b"</head>", b'<meta property="article:modified_time" content="2020-01-01"></head>')]
        with patch.object(p.requests, "get", return_value=response):
            self.assertIsNone(p.fetch_publisher_page(article)[0])

    def test_archive_outage_uses_publisher_without_fabricating_replay(self):
        article = {"url": "https://www.publico.pt/noticia/arquivo", "timestamp": "20161216120000"}
        fallback = {"source_url": article["url"], "source_access_method": "publisher"}
        with patch.object(p, "cached_get", side_effect=p.requests.ConnectionError), \
             patch.object(p, "fetch_publisher_page", return_value=(fallback, "")):
            self.assertEqual(p.fetch_archive_page(article), (fallback, ""))

    def test_archive_403_failure_keeps_origin_and_does_not_quarantine_publisher(self):
        article = {"url": "https://www.publico.pt/noticia/arquivo", "timestamp": "20161216120000"}
        response = MagicMock(status_code=403)
        with patch.object(p, "cached_get", return_value=response), \
             patch.object(p, "fetch_publisher_page", return_value=(None, "publisher_http_403")):
            self.assertEqual(p.fetch_archive_page(article), (None, "archive_http_403"))

    def test_replay_circuit_switches_to_publishers_after_network_failures(self):
        fetch = p.archive_replay_fetcher()
        with patch.object(p, "fetch_archive_page", return_value=(None, "archive_ConnectionError")) as archive, \
             patch.object(p, "fetch_publisher_page", return_value=({"title": "Original"}, "")) as publisher:
            for _ in range(6):
                fetch({})
            self.assertEqual(fetch({}), ({"title": "Original"}, ""))
            self.assertEqual(archive.call_count, 6)
            publisher.assert_called_once()

    def test_archive_replay_uses_overload_only_for_archive_origin(self):
        fetch = p.archive_replay_fetcher()
        with patch.object(p, "fetch_archive_page", return_value=(None, "archive_http_503")) as archive, \
             patch.object(p, "fetch_publisher_page", return_value=(None, "publisher_http_403")) as publisher:
            for _ in range(6):
                fetch({})
            self.assertEqual(fetch({}), (None, "publisher_http_403"))
            self.assertEqual(archive.call_count, 6)
            publisher.assert_called_once()

    def test_verified_records_are_yielded_with_coverage_replay_before_live_discovery(self):
        record = {"url": "https://example.org/article", "archive_capture_at": "20161216120000",
                  "year": "2015"}
        with patch.dict(p.os.environ, {"ARQUIVO_SEARCH_YEAR_START": "2015",
                                       "ARQUIVO_SEARCH_YEAR_END": "2015"}), \
             patch.object(p, "ArchiveNewsIndex") as index, \
             patch.object(p, "iter_hf_verified_news_for_day", return_value=[]), \
             patch.object(p, "indexed_captures", return_value=[]), \
             patch.object(p, "load_arquivo_cdxj_candidates_for_day", return_value=[]), \
             patch.object(p, "other_captures", return_value=[]), \
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
             patch.object(p, "iter_hf_capture_records_for_day", return_value=[]), \
             patch.object(p, "select_arquivo_candidate_pool", return_value=[]), \
             patch.object(p, "_replay_waves", return_value=iter([[record]])), \
             patch.object(p, "cached_get", side_effect=AssertionError("premature network")):
            index.return_value.for_day.return_value = [record]
            batches = p.iter_arquivo_news_batches("pt", 12, 16, target_date="2026-12-16")
            self.assertEqual(next(batches), [record])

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
             patch.object(p, "_hf_capture_files_for_day", return_value=[]), \
             patch.object(p, "iter_hf_publication_hints_for_day", return_value=[]), \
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
            return None, "archive_ConnectionError"

        candidates = [
            {"url": f"https://example.org/article/{i}",
             "timestamp": f"2016-12-16T{i:02d}:00:00", "year": 2016}
            for i in range(30)
        ]
        with patch.dict(
            p.os.environ,
            {
                "ARQUIVO_REPLAY_WORKERS": "1",
                "ARQUIVO_REPLAY_MAX_PER_EDITION": "100",
                "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600",
            },
        ), patch("publisher.time.sleep") as sleep:
            list(p._replay_waves(candidates, [], None, disconnected, 12, 16, 100))

        self.assertEqual(len(calls), 12)
        sleep.assert_not_called()

    def test_archive_replay_stops_after_one_fully_unavailable_batch(self):
        calls = []
        completion = {}
        candidates = [
            {"url": f"https://example.org/article/{i}",
             "timestamp": f"20161216T{i:02d}:00:00", "year": 2016}
            for i in range(250)
        ]

        def disconnected(candidate):
            calls.append(candidate)
            return None, "publisher_ConnectionError"

        with patch.dict(
            p.os.environ,
            {"ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_REPLAY_MAX_PER_EDITION": "250",
             "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600"},
        ):
            list(p._replay_waves(candidates, [], None, disconnected, 12, 16, 100,
                                 completion_state=completion))

        assert len(calls) == 100
        assert completion["complete"] is False
        assert completion["stop_reason"] == "lote integralmente indisponível"

    def test_archive_replay_summary_counts_newly_scheduled_retries(self):
        class _ReplayIndex:
            attempts = []

            def replay_state(self, _keys):
                return set(), set()

            def put_many(self, pages, attempts=None, return_pages=False):
                self.attempts.extend(attempts or [])
                return list(pages) if return_pages else None

        index = _ReplayIndex()
        index.attempts = []
        completion = {}
        candidates = [
            {"url": f"https://example.org/article/{i}",
             "timestamp": f"20161216T{i:02d}:00:00", "year": 2016}
            for i in range(3)
        ]
        output = StringIO()
        with patch.dict(
            p.os.environ,
            {"ARQUIVO_REPLAY_WORKERS": "1",
             "ARQUIVO_REPLAY_MAX_PER_EDITION": "10",
             "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600"},
        ), redirect_stdout(output):
            list(p._replay_waves(
                candidates, [], index,
                lambda _candidate: (None, "archive_ConnectionError"), 12, 16, 3,
                completion_state=completion,
            ))

        self.assertEqual(len(index.attempts), 3)
        self.assertIn("0 capturas já analisadas e ignoradas pela cache; 3 capturas adiadas para nova tentativa nesta execução.", output.getvalue())
        self.assertFalse(completion["complete"])
        self.assertIn("capturas adiadas", completion["stop_reason"])

    def test_archive_replay_resumes_after_durable_cursor_without_replaying_prefix(self):
        class _CursorIndex:
            def __init__(self):
                self.completed = set()
                self.attempts = {}
                self.cursor = None

            def replay_state(self, keys, now=None):
                now = int(p.time.time()) if now is None else now
                done = self.completed.intersection(keys)
                later = {key for key, retry_at in self.attempts.items()
                         if key in keys and retry_at > now}
                return done, later - done

            def replay_due(self, keys, now=None):
                now = int(p.time.time()) if now is None else now
                return {key for key, retry_at in self.attempts.items()
                        if key in keys and retry_at <= now}

            def put_many(self, pages, attempts=None, return_pages=False):
                for page in pages:
                    self.completed.add(self.key_for(page["url"], page["archive_capture_at"]))
                for key, _outcome, retry_at in attempts or ():
                    self.attempts[key] = retry_at
                return list(pages) if return_pages else None

            @staticmethod
            def key_for(url, stamp):
                return p.ArchiveNewsIndex.key_for(url, stamp)

            def get_replay_cursor(self, _cursor_key):
                return self.cursor

            def set_replay_cursor(self, _cursor_key, candidate_key):
                self.cursor = candidate_key

        candidates = [
            {"url": f"https://example.org/article/{i}",
             "timestamp": f"2016121612{i:02d}00", "year": 2016}
            for i in range(3)
        ]
        index = _CursorIndex()
        calls = []

        def fetch(candidate):
            calls.append(candidate["url"])
            return ({"url": candidate["url"],
                     "archive_capture_at": candidate["timestamp"],
                     "source_published_at": "2016-12-16"}, "")

        with patch.dict(p.os.environ, {
            "ARQUIVO_REPLAY_WORKERS": "1",
            "ARQUIVO_REPLAY_MAX_PER_EDITION": "1",
            "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "60",
        }):
            list(p._replay_waves(candidates, [], index, fetch, 12, 16, 1,
                                 replay_cursor_key="edition"))
            list(p._replay_waves(candidates, [], index, fetch, 12, 16, 1,
                                 replay_cursor_key="edition"))

        self.assertEqual(calls, [candidates[0]["url"], candidates[1]["url"]])
        self.assertEqual(index.cursor, index.key_for(candidates[1]["url"], candidates[1]["timestamp"]))

    def test_archive_replay_retries_a_deferred_prefix_only_after_its_retry_time(self):
        class _CursorIndex:
            def __init__(self):
                self.completed = set()
                self.attempts = {}
                self.cursor = None

            def replay_state(self, keys, now=None):
                now = int(p.time.time()) if now is None else now
                done = self.completed.intersection(keys)
                later = {key for key, retry_at in self.attempts.items()
                         if key in keys and retry_at > now}
                return done, later - done

            def replay_due(self, keys, now=None):
                now = int(p.time.time()) if now is None else now
                return {key for key, retry_at in self.attempts.items()
                        if key in keys and retry_at <= now}

            def put_many(self, pages, attempts=None, return_pages=False):
                for page in pages:
                    self.completed.add(self.key_for(page["url"], page["archive_capture_at"]))
                for key, _outcome, retry_at in attempts or ():
                    self.attempts[key] = retry_at
                return list(pages) if return_pages else None

            @staticmethod
            def key_for(url, stamp):
                return p.ArchiveNewsIndex.key_for(url, stamp)

            def get_replay_cursor(self, _cursor_key):
                return self.cursor

            def set_replay_cursor(self, _cursor_key, candidate_key):
                self.cursor = candidate_key

        candidates = [
            {"url": "https://example.org/deferred", "timestamp": "20161216120000", "year": 2016},
            {"url": "https://example.org/next", "timestamp": "20161216120100", "year": 2016},
        ]
        index = _CursorIndex()
        calls = []

        def fetch(candidate):
            calls.append(candidate["url"])
            if candidate["url"].endswith("deferred"):
                return None, "archive_ConnectionError"
            return ({"url": candidate["url"],
                     "archive_capture_at": candidate["timestamp"],
                     "source_published_at": "2016-12-16"}, "")

        clock = [0]
        with patch.dict(p.os.environ, {
            "ARQUIVO_REPLAY_WORKERS": "1",
            "ARQUIVO_REPLAY_MAX_PER_EDITION": "1",
            "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "60",
        }), patch.object(p.time, "time", side_effect=lambda: clock[0]):
            list(p._replay_waves(candidates, [], index, fetch, 12, 16, 1,
                                 replay_cursor_key="edition"))
            clock[0] = 50
            list(p._replay_waves(candidates, [], index, fetch, 12, 16, 1,
                                 replay_cursor_key="edition"))
            clock[0] = 3601
            list(p._replay_waves(candidates, [], index, fetch, 12, 16, 1,
                                 replay_cursor_key="edition"))

        self.assertEqual(calls, [
            candidates[0]["url"], candidates[1]["url"], candidates[0]["url"],
        ])

    def test_archive_replay_stops_after_failed_publisher_fallbacks_and_keeps_verified_pages(self):
        verified = {
            "url": "https://verified.example/article", "domain": "verified.example",
            "timestamp": "20161216100000", "archive_capture_at": "20161216100000",
            "year": 2016, "source_published_at": "2016-12-16", "title": "Verificada",
        }
        candidates = [
            {"url": f"https://publisher.example/article/{i}", "domain": "publisher.example",
             "timestamp": f"20161216{i:02d}0000", "year": 2016}
            for i in range(30)
        ]
        for outcome in ("publisher_unavailable", "publisher_unverified", "publisher_too_large"):
            calls = []

            def unavailable(candidate, calls=calls, outcome=outcome):
                calls.append(candidate["url"])
                return None, outcome

            with self.subTest(outcome=outcome), patch.dict(
                p.os.environ,
                {"ARQUIVO_REPLAY_WORKERS": "6", "ARQUIVO_REPLAY_MAX_PER_EDITION": "100",
                 "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600"},
            ):
                batches = list(p._replay_waves(candidates, [verified], None, unavailable, 12, 16, 100))

            self.assertEqual(len(calls), 30)
            self.assertIn(verified, [row for batch in batches for row in batch])

    def test_archive_403_does_not_open_global_circuit_or_drop_verified_pages(self):
        calls = []

        def forbidden(candidate):
            calls.append(candidate["url"])
            return None, "archive_http_403"

        candidates = [
            {"url": f"https://publisher-{i}.example/article", "domain": f"publisher-{i}.example",
             "timestamp": f"20161216{i:02d}0000", "year": 2016}
            for i in range(30)
        ]
        verified = {
            "url": "https://verified.example/article", "domain": "verified.example",
            "timestamp": "20161216100000", "archive_capture_at": "2016-12-16T10:00:00",
            "year": 2016, "source_published_at": "2016-12-16", "title": "Verificada",
        }
        with patch.dict(
            p.os.environ,
            {
                "ARQUIVO_REPLAY_WORKERS": "6",
                "ARQUIVO_REPLAY_MAX_PER_EDITION": "100",
                "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600",
            },
        ), patch("publisher.time.sleep"):
            batches = list(p._replay_waves(candidates, [verified], None, forbidden, 12, 16, 100))

        self.assertEqual(len(calls), 30)
        self.assertIn(verified, [row for batch in batches for row in batch])

    def test_archive_replay_does_not_open_global_circuit_for_unknown_capture_status(self):
        calls = []

        def unexpected_status(candidate):
            calls.append(candidate["url"])
            return None, "http_400"

        candidates = [
            {"url": f"https://publisher-{i}.example/article", "domain": f"publisher-{i}.example",
             "timestamp": f"20161216{i:02d}0000", "year": 2016}
            for i in range(30)
        ]
        with patch.dict(
            p.os.environ,
            {"ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600"},
        ), patch("publisher.time.sleep"):
            list(p._replay_waves(candidates, [], None, unexpected_status, 12, 16, 100))

        self.assertEqual(len(calls), 30)

    def test_archive_replay_quarantines_only_a_publisher_returning_403(self):
        calls = []

        def fetch(candidate):
            calls.append(candidate["url"])
            if candidate["url"].endswith("blocked-first"):
                return None, "publisher_http_403"
            if candidate["domain"] == "other.example":
                return None, "no_article"
            raise AssertionError(f"Quarantined publisher was requested again: {candidate['url']}")

        candidates = [
            {"url": "https://blocked.example/blocked-first", "domain": "blocked.example",
             "timestamp": "20161216120000"},
            {"url": "https://blocked.example/blocked-second", "domain": "blocked.example",
             "timestamp": "20161216130000"},
            {"url": "https://other.example/available", "domain": "other.example",
             "timestamp": "20161216140000"},
        ]
        with patch.dict(
            p.os.environ,
            {"ARQUIVO_REPLAY_WORKERS": "1", "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "600"},
        ):
            list(p._replay_waves(candidates, [], None, fetch, 12, 16, 10))

        self.assertEqual(calls, [
            "https://blocked.example/blocked-first",
            "https://other.example/available",
        ])

    def test_duplicate_block_does_not_hide_unseen_captures(self):
        known = {"url": "https://publico.pt/noticia/known", "timestamp": "20161216120000"}
        new = {"url": "https://publico.pt/noticia/new", "timestamp": "20161216120000"}
        verified = {"url": known["url"], "archive_capture_at": known["timestamp"]}
        fetch = MagicMock(return_value=(None, "no_article"))
        with patch.dict(p.os.environ, {"ARQUIVO_REPLAY_MAX_PER_EDITION": "12000"}):
            list(p._replay_waves([known] * 901 + [new], [verified], None, fetch,
                                 12, 16, 5, known_already_yielded=True))
        fetch.assert_called_once_with(new)

    def test_replay_limit_marks_archive_discovery_incomplete(self):
        candidates = [
            {"url": f"https://publico.pt/noticia/{i}", "timestamp": f"2016121612{i:02d}00"}
            for i in range(2)
        ]
        fetch = MagicMock(side_effect=lambda candidate: (
            {"url": candidate["url"], "source_published_at": "2016-12-16"}, ""
        ))
        completion = {}
        with patch.dict(p.os.environ, {
            "ARQUIVO_REPLAY_MAX_PER_EDITION": "1",
            "ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "60",
            "ARQUIVO_REPLAY_WORKERS": "1",
        }):
            list(p._replay_waves(candidates, [], None, fetch, 12, 16, 1,
                                 completion_state=completion))
        self.assertFalse(completion["complete"])
        self.assertIn("limite de 1 capturas", completion["stop_reason"])
        fetch.assert_called_once()

    def test_replay_budget_excludes_time_spent_in_editorial_processing(self):
        import time
        clock = [0]
        candidates = [
            {"url": f"https://publico.pt/noticia/{i}", "timestamp": "20161216120000"}
            for i in range(2)
        ]

        def fetch(candidate):
            clock[0] += 1
            return {"url": candidate["url"], "source_published_at": "2016-12-16"}, ""

        with patch.object(time, "monotonic", side_effect=lambda: clock[0]), patch.dict(
            p.os.environ, {"ARQUIVO_REPLAY_TIME_BUDGET_SECONDS": "60", "ARQUIVO_REPLAY_WORKERS": "1"}
        ):
            batches = p._replay_waves(candidates, [], None, fetch, 12, 16, 1)
            self.assertEqual(len(next(batches)), 1)
            clock[0] += 120
            self.assertEqual(len(next(batches)), 1)


if __name__ == "__main__":
    unittest.main()
