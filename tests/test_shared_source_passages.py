import unittest
from datetime import date

import pregenerator


class SharedSourcePassagesTest(unittest.TestCase):
    def test_confirmed_scheduled_action_remains_eligible_as_an_announcement(self):
        option = {
            "title": "Governo vai encerrar o serviço nacional",
            "year": "2020",
            "_source_headline": "Governo vai encerrar o serviço nacional",
            "_source_context": "O Governo confirmou a decisão e anunciou a medida para segunda-feira.",
        }
        self.assertFalse(pregenerator._is_stale_or_non_action_story(option, date(2027, 3, 12)))

    def test_unsupported_scheduled_proposal_remains_excluded(self):
        option = {
            "title": "Governo pretende encerrar o serviço nacional",
            "year": "2020",
            "_source_headline": "Governo pretende encerrar o serviço nacional",
            "_source_context": "O Governo estuda uma proposta sem decisão confirmada.",
        }
        self.assertTrue(pregenerator._is_stale_or_non_action_story(option, date(2027, 3, 12)))

    def test_present_tense_rewrite_of_scheduled_action_is_rejected(self):
        option = {
            "title": "Governo encerra o serviço nacional",
            "year": "2020",
            "_source_headline": "Governo vai encerrar o serviço nacional",
            "_source_context": "O Governo confirmou a decisão e anunciou a medida para segunda-feira.",
            "source_news_date": "2020-03-12",
        }
        supported, reason = pregenerator._source_supports_generated_headline(option)
        self.assertFalse(supported)
        self.assertIn("scheduled", reason)

    def test_faithful_scheduled_headline_remains_supported(self):
        option = {
            "title": "Governo vai encerrar o serviço nacional",
            "year": "2020",
            "_source_headline": "Governo vai encerrar o serviço nacional",
            "_source_context": "O Governo confirmou a decisão e anunciou a medida para segunda-feira.",
            "source_news_date": "2020-03-12",
        }
        supported, reason = pregenerator._source_supports_generated_headline(option)
        self.assertTrue(supported, reason)

    def test_historical_election_opening_without_result_is_excluded(self):
        self.assertTrue(pregenerator._is_stale_or_non_action_story(
            dict(title="Eleições internas começam com militantes inscritos", year="2020"),
            date(2026, 12, 15)))

    def test_routine_capture_without_public_consequence_is_excluded(self):
        self.assertTrue(pregenerator._is_stale_or_non_action_story(
            dict(title="Homem foragido detido para cumprir pena")))

    def test_evaluative_review_requires_a_concrete_event(self):
        review = dict(title="Livro sobre história da imprensa",
                      editorial_source_excerpt="É um livro muito útil para conhecer a história.")
        self.assertTrue(pregenerator._is_stale_or_non_action_story(review))
        release = dict(review, title="Editora lança livro sobre história da imprensa")
        # A reported launch is a concrete development.
        release["title"] = "Editora apresentou livro sobre história da imprensa"
        release["editorial_source_excerpt"] = "A editora apresentou o livro ontem."
        self.assertFalse(pregenerator._is_stale_or_non_action_story(release))

    def test_differently_titled_reports_with_shared_passage(self):
        passage = " ".join(f"palavra{i}" for i in range(50))
        # Source tokens can contain digits, as do dates and quantities in reports.
        first = dict(year="2020", source_news_date="2020-12-15",
                     title="Primeiro título", summary="Primeiro resumo",
                     editorial_source_excerpt="Primeiro início " + passage)
        second = dict(first, title="Outro título", summary="Outro resumo",
                      editorial_source_excerpt="Outro início " + passage)
        self.assertTrue(pregenerator._same_reported_event(first, second))
        self.assertFalse(pregenerator._same_reported_event(
            first, dict(second, source_news_date="2020-12-16")))


if __name__ == "__main__":
    unittest.main()
def test_scheduled_action_requires_matching_source_action():
    from editorial_copy_rules import confirmed_scheduled_action

    assert confirmed_scheduled_action("Autoridade anuncia encerramento", "", "Serviços vão fechar")
    assert not confirmed_scheduled_action("Autoridade anuncia novas medidas", "", "Serviços vão fechar")
    assert not confirmed_scheduled_action("Autoridade estuda o encerramento", "", "Serviços vão fechar")
