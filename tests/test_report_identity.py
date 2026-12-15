import unittest
from datetime import date
import pregenerator as p


class ReportIdentityTests(unittest.TestCase):
    def test_different_leads_can_describe_same_formal_act(self):
        common = dict(year="2024", source_news_date="2024-12-17")
        a = dict(common, title="Governo cai na região após votação",
                 _source_context="A moção de censura provocou a queda do Governo regional.")
        b = dict(common, title="Moção de censura aprovada ao Governo da região",
                 _source_context="A Assembleia aprovou a moção de censura ao executivo regional.")
        self.assertTrue(p._same_reported_event(a, b))

    def test_scheduled_study_is_not_a_completed_development(self):
        self.assertTrue(p._is_stale_or_non_action_story(
            dict(title="Cientistas vão estudar aumento de ocorrências", year="2020"), date(2026, 12, 17)))


if __name__ == "__main__":
    unittest.main()
