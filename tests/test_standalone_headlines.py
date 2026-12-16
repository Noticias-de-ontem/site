import unittest
import pregenerator as p


class StandaloneHeadlineTests(unittest.TestCase):
    def test_generic_and_relative_headlines_are_rejected(self):
        for title in ("Juíza contestada por advogada", 'Parlamento "Amarra" Pina Moura',
                      "Tribunal ouve dirigente na 5.ª feira"):
            self.assertFalse(p._is_valid_option_title(title), title)

    def test_topic_labels_and_unattributed_judgements_are_rejected(self):
        for title in ("Dirigente sobre o setor industrial", "Setor industrial: uma era dourada",
                      "País vive momento histórico mas esforço deve continuar", "Morreu Ana Martins"):
            self.assertFalse(p._is_valid_option_title(title), title)
        self.assertTrue(p._is_valid_option_title("Tribunal decide sobre a medida pública"))
        self.assertTrue(p._is_valid_option_title("Morreu Ana Martins, antiga dirigente sindical"))

    def test_office_requires_explicit_source_evidence(self):
        draft = dict(title="Marcelo promulga nova lei", _source_headline="Marcelo promulga nova lei",
                     _source_context="O Presidente da República promulgou a nova lei.")
        self.assertEqual(p._use_documented_office_in_headline(draft)["title"],
                         "Presidente da República promulga nova lei")
        draft["_source_context"] = "Uma nova lei foi discutida."
        self.assertEqual(p._use_documented_office_in_headline(draft)["title"], draft["title"])


if __name__ == "__main__":
    unittest.main()
