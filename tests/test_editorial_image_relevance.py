from unittest.mock import Mock, patch

from PIL import Image

import post_templates as images


def test_automatic_images_need_a_specific_link_to_the_story():
    title = "Salário mínimo nacional sobe para 920 euros"
    assert images._image_matches_story(title, "File:Salário mínimo em Portugal.jpg")
    assert not images._image_matches_story(title, "Ministro visita exploração agrícola")
    assert not images._image_matches_story(title, "")
    assert not images._image_matches_story("Paquistão reativa pena de morte por terrorismo",
                                          "Fatalities in Terrorist Violence in Pakistan.png")
    assert not images._image_matches_story("Parlamento aprova lei sobre eutanásia", "Parlamento debate orçamento")
    assert images._image_matches_story("Nvidia lança novo chip", "NVIDIA headquarters photo")
    assert images._is_blocked_image_candidate("https://example.test/energy_chart.png")


def test_image_queries_are_anchored_to_the_headline():
    title = "Salário mínimo nacional sobe"
    queries = images._background_search_candidates(title, "economia rendimento trabalho", "economia")
    assert all(title in query for query in queries)


def test_commons_skips_unrelated_results_before_downloading():
    response = Mock(status_code=200)
    response.json.return_value = {"query": {"pages": {
        "1": {"title": "File:Old stone building.jpg", "imageinfo": [{"url": "https://example.test/old.jpg"}]},
        "2": {"title": "File:Salário mínimo.jpg", "imageinfo": [{"url": "https://example.test/wage.jpg"}]},
    }}}
    picture = Image.new("RGB", (1200, 1100))
    with patch.object(images, "_search_get", return_value=response), \
         patch.object(images, "_download_image_from_url", return_value=picture) as download, \
         patch.object(images, "_looks_like_overlay_text_or_watermark", return_value=False):
        result, source = images.fetch_background_image("salário mínimo", "pt", story_title="Salário mínimo sobe")
    assert result is not None
    assert source == "https://example.test/wage.jpg"
    assert download.call_count == 1
    assert download.call_args.args[0] == "https://example.test/wage.jpg"
