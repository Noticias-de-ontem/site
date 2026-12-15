import unittest
from unittest.mock import patch

from PIL import ImageChops
import post_templates


class IllustrationTests(unittest.TestCase):
    def test_fallback_is_deterministic_and_category_specific(self):
        first = post_templates._editorial_illustration("POLÍTICA", "Título")
        same = post_templates._editorial_illustration("POLÍTICA", "Título")
        other = post_templates._editorial_illustration("SAÚDE", "Título")
        self.assertEqual(first.size, post_templates.TARGET_SIZE)
        self.assertIsNone(ImageChops.difference(first, same).getbbox())
        self.assertIsNotNone(ImageChops.difference(first, other).getbbox())


if __name__ == "__main__":
    unittest.main()
