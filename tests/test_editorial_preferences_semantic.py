import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from archive_semantic_index import _semantic_key
from archive_semantic_rank import encode_semantic_vector_handoff
from editorial_preferences import _read_local_semantic_vector, features, preference_hint, train


class SemanticPreferenceTests(unittest.TestCase):
    def test_features_use_a_local_e5_vector_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, "archive_news_metadata.sqlite")
            db = sqlite3.connect(database)
            db.execute("CREATE TABLE article_embeddings (semantic_key TEXT PRIMARY KEY, vector BLOB)")
            key = _semantic_key("https://example.org/news", "2022-12-15")
            db.execute("INSERT INTO article_embeddings VALUES (?, ?)", (key, bytes([127, 0, 0])))
            db.commit()
            db.close()
            option = {"article_url": "https://example.org/news", "source_news_date": "2022-12-15",
                      "title": "Notícia relevante", "summary": "Facto público"}
            with patch.dict(os.environ, {"ARQUIVO_NEWS_METADATA_DB": database}, clear=False):
                values = features(option)
            _read_local_semantic_vector.cache_clear()
            self.assertAlmostEqual(values["semantic_0"], 1.0, places=3)
            self.assertAlmostEqual(values["semantic_1"], 0.0, places=3)

    def test_confirmed_semantic_comparison_changes_preference_hint(self):
        options = [
            {"title": "Reforma com impacto nas famílias", "article_url": "https://example.org/a",
             "source_news_date": "2022-12-15", "_semantic_vector": [1, 0, 0]},
            {"title": "Rotina administrativa", "article_url": "https://example.org/b",
             "source_news_date": "2022-12-15", "_semantic_vector": [0, 1, 0]},
        ]
        post = {"id": "human-1", "date": "2026-12-15", "lang": "pt", "status": "approved",
                "human_choice_confirmed": True, "approval_source": "human", "selected_option": 0,
                "options": options,
                "review_events": [{"actor": "human", "action": "option_selected", "selected_option": 0}]}
        model = train([post])
        self.assertEqual(model["semantic_examples"], 1)
        self.assertGreater(preference_hint(options[0], model), preference_hint(options[1], model))

    def test_compact_handoff_survives_without_archive_database(self):
        payload = encode_semantic_vector_handoff([1.0, 0.0, -1.0])
        option = {"title": "Notícia", "summary": "Facto", **payload}
        with patch.dict(os.environ, {"ARQUIVO_NEWS_METADATA_DB": "Z:/missing.sqlite"}, clear=False):
            values = features(option)
        self.assertIn("semantic_0", values)
        self.assertLess(values["semantic_2"], 0)


if __name__ == "__main__":
    unittest.main()
