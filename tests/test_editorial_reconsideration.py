import unittest
from datetime import date
from unittest.mock import patch
import pregenerator as p


class ReconsiderationTests(unittest.TestCase):
    def test_reconsideration_remains_an_independent_gate(self):
        day = date(2026, 12, 17)
        item = dict(title="Relatório sobre condições de trabalho", _source_headline="Relatório sobre condições de trabalho",
                    _source_context="Fonte verificada.", summary="Relatório publicado.",
                    source_news_date="2020-12-17", source_date_evidence="Data verificada.",
                    _risk="", source_profile="test", article_url="https://example.org/a")
        rejected = dict(idx=0, edition=day.isoformat(), verdict="reject", source_match=True,
                        current_relevance=False, independent_interest=30, reason="Interesse insuficiente.")
        with patch.object(p, "decisions", return_value=[rejected]) as decisions:
            result = p._red_team_editorial_review([item], "pt", day, reconsider=True)
        self.assertEqual(result, [])
        self.assertEqual(decisions.call_args.args[1], "audit_reconsider")


if __name__ == "__main__":
    unittest.main()

