import unittest
import pregenerator as p


class ExternalSuggestionTests(unittest.TestCase):
    def test_similar_anniversaries_do_not_fill_multiple_places(self):
        items = [
            {"title": "República insular admitida como Estado membro das Nações Unidas"},
            {"title": "Outro território admitido como Estado membro das Nações Unidas"},
            {"title": "Parlamento aprova reforma do ensino público"},
            {"title": "Cientistas descobrem novo planeta fora do sistema solar"},
        ]
        result = p._distinct_external_suggestions([], items)
        self.assertEqual(len(result), 3)
        self.assertNotIn(items[1], result)


if __name__ == "__main__":
    unittest.main()
