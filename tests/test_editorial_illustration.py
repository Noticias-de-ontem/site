import unittest
from unittest.mock import patch

from PIL import ImageChops
import post_templates
from editorial_illustrations import illustration_topic


class IllustrationTests(unittest.TestCase):
    def test_title_and_query_choose_a_relevant_scene(self):
        self.assertEqual(illustration_topic("Decisão sobre propinas", "EDUCAÇÃO"), "education")
        self.assertEqual(illustration_topic("Parque de armazenagem de gasóleo", "ECONOMIA"), "energy")
        self.assertEqual(illustration_topic("Contribuições para a Segurança Social", "ECONOMIA"), "society")
        self.assertEqual(illustration_topic("Carruagem dedicada a um escritor", "CULTURA"), "transport")

    def test_fallback_is_deterministic_and_category_specific(self):
        first = post_templates._editorial_illustration("POLÍTICA", "Título")
        same = post_templates._editorial_illustration("POLÍTICA", "Título")
        other = post_templates._editorial_illustration("SAÚDE", "Título")
        self.assertEqual(first.size, post_templates.TARGET_SIZE)
        self.assertIsNone(ImageChops.difference(first, same).getbbox())
        self.assertIsNotNone(ImageChops.difference(first, other).getbbox())


if __name__ == "__main__":
    unittest.main()
