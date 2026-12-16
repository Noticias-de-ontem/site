import unittest
from datetime import date
from unittest.mock import patch
import pregenerator as p
from editorial_copy_rules import needs_day_quality_refresh
from scripts.select_editorial_day import select
from scripts.next_review_date import next_review_date


class ReconsiderationTests(unittest.TestCase):
    def test_moved_publication_cannot_fill_a_missing_edition_slot(self):
        day = date(2026, 12, 18)
        posts = [dict(id="pt_2026-12-18_1", date=str(day), lang="pt", slot=1,
                      status="pending", options=[{}]*5, external_suggestions=[{}]*3,
                      editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION),
                 dict(id="pt_2026-11-02_2", date=str(day), lang="pt", slot=2, status="published")]
        self.assertEqual(next_review_date(posts, day), day)

    def test_quality_refresh_never_changes_approved_posts(self):
        invalid = {"date": "2026-12-17", "status": "pending", "lang": "pt",
                   "options": [{"title": "Tema sobre uma medida"}]}
        day = date(2026, 12, 17)
        self.assertTrue(needs_day_quality_refresh([invalid]))
        self.assertEqual(select([invalid], {day: {"status": "ready"}}, day), day)
        approved = dict(invalid, status="approved")
        self.assertFalse(needs_day_quality_refresh([approved]))

    def test_strong_second_score_cannot_promote_a_weak_first_score(self):
        day = date(2026, 12, 17)
        item = dict(title="Medida pública", _source_headline="Medida pública",
                    _source_context="Fonte verificada.", summary="Medida aprovada.",
                    source_news_date="2020-12-17", source_date_evidence="Data verificada.",
                    _risk="", source_profile="test", editorial_tier="high",
                    audience_scope="portugal", audience_interest_score=65)
        verdict = dict(idx=0, edition=day.isoformat(), verdict="accept", source_match=True,
                       current_relevance=True, independent_interest=85, reason="Interesse concreto.")
        with patch.object(p, "decisions", return_value=[verdict]):
            self.assertEqual(p._red_team_editorial_review([item], "pt", day), [])
            reviewed = p._red_team_editorial_review([item], "pt", day, reconsider=True)
        self.assertEqual(reviewed[0]["editorial_tier"], "lower_relevance")
        self.assertEqual(reviewed[0]["independent_editorial_review"]["decision_interest"], 65)

    def test_anniversary_review_rejects_weak_and_unsupported_events(self):
        candidates = [{"title": f"Evento {i}", "historical_date": "2000-12-17"} for i in range(3)]
        rows = [dict(idx=0, source_match=True, audience_scope="portugal", interest=80, reason="Impacto"),
                dict(idx=1, source_match=True, audience_scope="international", interest=80, reason="Limitado"),
                dict(idx=2, source_match=False, audience_scope="portugal", interest=90, reason="Sem prova")]
        with patch.object(p, "decisions", return_value=rows):
            accepted = p._audit_anniversary_suggestions(candidates, date(2026, 12, 17), "pt")
        self.assertEqual([item["title"] for item in accepted], ["Evento 0"])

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

