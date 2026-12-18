from PIL import Image, ImageDraw
from post_templates import _fit_paragraph


def test_description_is_complete_or_omitted():
    draw = ImageDraw.Draw(Image.new("RGB", (400, 200)))
    text = "Uma descrição factual completa com várias palavras para testar a composição gráfica."
    _, lines, height, spacing = _fit_paragraph(draw, text, "regular", 350, 150, 3, 58, 42)
    assert " ".join(lines) == text
    assert height * len(lines) + spacing * max(0, len(lines) - 1) <= 150
    _, lines, _, _ = _fit_paragraph(draw, text * 20, "regular", 50, 20, 3, 58, 42)
    assert lines == []
