from editorial_backgrounds import add_image_credit, find_background


def test_catalogue_returns_only_relevant_unexcluded_photos():
    image, credit = find_background("Livraria anunciou encerramento")
    assert image is not None and credit["license"] == "CC BY 2.0"
    assert credit["source_url"].startswith("https://commons.wikimedia.org/")
    assert find_background("Livraria anunciou encerramento", exclude_urls=[credit["source_url"]]) == (None, {})
    assert find_background("Decisão sobre eleições locais") == (None, {})


def test_credits_are_preserved_without_duplication_in_both_languages():
    _, credit = find_background("Gasoduto em construção")
    for lang, footer in (("pt", "Este post recorda o passado."), ("en", "This post recalls the past.")):
        text = add_image_credit("Notícia.\n\n" + footer, credit, lang)
        assert credit["author"] in text and credit["license_url"] in text
        assert credit["source_url"] in text and text.endswith(footer)
        assert add_image_credit(text, credit, lang) == text
