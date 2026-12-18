import unittest
from unittest.mock import patch
from datetime import date
from PIL import Image, ImageDraw

import pregenerator as p
import post_templates as t


class HeadlineRenderingTests(unittest.TestCase):
    def test_long_title_is_rejected_for_selection_but_rendered_without_clipping(self):
        title = "Parlamento aprova medidas de apoio às famílias e recomenda a revisão das regras de acesso aos benefícios sociais"
        self.assertGreater(len(title), 70)
        self.assertFalse(p._is_valid_option_title(title))
        draw = ImageDraw.Draw(Image.new("RGB", (1080, 1080)))
        _, lines, _, _ = t._fit_title(draw, title, "", 750, 300, max_lines=3)
        self.assertEqual(" ".join(" ".join(x["text"] for x in line) for line in lines).casefold(), title.casefold())

    def test_slug_wording_does_not_override_verified_headline(self):
        title = "Mesa nacional aprova nomes para as listas legislativas em Lisboa"
        item = dict(title=title, _source_headline=title, _source_context=title,
                    article_url="https://arquivo.pt/wayback/20201216120000/https://example.org/decisoes-do-partido-sobre-as-candidaturas")
        self.assertTrue(p._source_supports_generated_headline(item)[0])

    def test_overlong_proofread_keeps_original_for_downstream_checks(self):
        original = dict(idx=0, title="Parlamento aprova novas medidas", overlay_description="Descrição.",
                        summary="Resumo.", caption="Legenda.")
        correction = dict(original, verdict="correct", title="A" * 121)
        with patch.object(p, "decisions", return_value=[correction]):
            result = p._proofread_drafts([original], [{}], "pt", date(2026, 12, 16))
        self.assertEqual(result, [original])


if __name__ == "__main__":
    unittest.main()

