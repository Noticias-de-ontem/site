import unittest
from datetime import date
from unittest.mock import patch

import pregenerator as p


class SourceDraftRecoveryTests(unittest.TestCase):
    def test_deferred_proofread_does_not_retry_or_use_unverified_copy(self):
        from types import SimpleNamespace
        runner = SimpleNamespace(state={"events": []})
        def deferred(*args, **kwargs):
            runner.state["deferred_provider_failure"] = {"kind": "budget_exhausted", "stage": "proofread"}
            return []
        with patch.dict("os.environ", EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=runner), \
             patch.object(p, "_draft_selected_once", side_effect=deferred) as generate, \
             patch.object(p, "_source_excerpt_draft") as fallback:
            result = p._draft_selected([{"article_url": "https://example.org/a"}], "pt", date(2026, 12, 17))
        self.assertEqual(result, [])
        generate.assert_called_once()
        fallback.assert_not_called()

    def test_recovers_exact_source_when_both_writes_fail(self):
        title = "Parlamento aprova reforma do ensino público"
        item = dict(_source_headline=title, _source_context=title + ". A medida altera regras do ensino público.",
                    title=title, category="EDUCAÇÃO", relevance={"level": 2},
                    year="2020", article_url="https://example.org/article")
        audit = [{"idx": 0, "verdict": "accept", "source_match": True, "copy_supported": True, "reason": "Supported."}]
        with patch.object(p, "_draft_selected_once", return_value=[]), patch.object(p, "decisions", return_value=audit):
            recovered = p._draft_selected([item], "pt", date(2026, 12, 17))
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["title"], title)
        self.assertTrue(recovered[0]["editorial_source_fallback"])
        self.assertIn(recovered[0]["summary"], item["_source_context"])

    def test_incomplete_source_is_not_recovered(self):
        item = dict(_source_headline="Parlamento aprova...", _source_context="Sem evidência suficiente.")
        self.assertIsNone(p._source_excerpt_draft(item, "pt", date(2026, 12, 17)))

    def test_overlong_source_headline_is_not_recovered_after_rewrites(self):
        title = "Parlamento aprova reforma do ensino público " + "com medidas detalhadas " * 4
        item = dict(_source_headline=title,
                    _source_context=title + ". A medida altera regras do ensino público.")
        self.assertGreater(len(title), p.MAX_EDITORIAL_TITLE_LENGTH)
        self.assertIsNone(p._source_excerpt_draft(item, "pt", date(2026, 12, 17)))

    def test_rejected_fallback_does_not_bypass_audit(self):
        title = "Parlamento aprova reforma do ensino público"
        item = dict(_source_headline=title, _source_context=title + ". A medida altera regras do ensino público.",
                    title=title, category="EDUCAÇÃO", relevance={"level": 2},
                    year="2020", article_url="https://example.org/article")
        audit = [{"idx": 0, "verdict": "reject", "source_match": False, "copy_supported": False, "reason": "Unsupported."}]
        with patch.object(p, "_draft_selected_once", return_value=[]), patch.object(p, "decisions", return_value=audit):
            self.assertEqual(p._draft_selected([item], "pt", date(2026, 12, 17)), [])

    def test_unavailable_audit_discards_fallback(self):
        title = "Parlamento aprova reforma do ensino público"
        item = dict(_source_headline=title, _source_context=title + ". A medida altera regras do ensino público.",
                    title=title, category="EDUCAÇÃO", relevance={"level": 2},
                    year="2020", article_url="https://example.org/article")
        with patch.object(p, "_draft_selected_once", return_value=[]), patch.object(
                p, "decisions", side_effect=RuntimeError("headline_audit: serviço de IA indisponível")):
            self.assertEqual(p._draft_selected([item], "pt", date(2026, 12, 17)), [])

    def test_quoted_and_unsupported_number_sources_are_not_recovered(self):
        for title in ('“Parlamento aprova reforma do ensino público”',
                      "Parlamento aprova reforma do ensino público em 2021"):
            item = dict(_source_headline=title, _source_context="Parlamento aprova reforma do ensino público.")
            self.assertIsNone(p._source_excerpt_draft(item, "pt", date(2026, 12, 17)))


if __name__ == "__main__":
    unittest.main()
