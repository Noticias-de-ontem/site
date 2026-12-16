import unittest
from datetime import date
from unittest.mock import patch

import pregenerator as p


class SourceDraftRecoveryTests(unittest.TestCase):
    def test_recovers_exact_source_when_both_writes_fail(self):
        title = "Parlamento aprova reforma do ensino público"
        item = dict(_source_headline=title, _source_context=title + ". A medida altera regras do ensino público.",
                    title=title, category="EDUCAÇÃO", relevance={"level": 2},
                    year="2020", article_url="https://example.org/article")
        with patch.object(p, "_draft_selected_once", return_value=[]):
            recovered = p._draft_selected([item], "pt", date(2026, 12, 17))
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["title"], title)
        self.assertTrue(recovered[0]["editorial_source_fallback"])
        self.assertIn(recovered[0]["summary"], item["_source_context"])

    def test_incomplete_source_is_not_recovered(self):
        item = dict(_source_headline="Parlamento aprova...", _source_context="Sem evidência suficiente.")
        self.assertIsNone(p._source_excerpt_draft(item, "pt", date(2026, 12, 17)))


if __name__ == "__main__":
    unittest.main()
