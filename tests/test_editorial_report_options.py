from scripts.summarize_editorial_progress import render_markdown, summarize_progress


def test_report_contains_all_options_and_sources_without_changing_posts():
    posts = [{"date": "2027-03-12", "lang": "pt", "slot": 1,
              "options": [{"title": "Primeira notícia", "overlay_description": "Descrição.",
                           "article_url": "https://example.org/1"},
                          {"title": "Segunda notícia", "summary": "Outra descrição."}]}]
    report = summarize_progress(posts, "2027-03-12")
    assert len(report["slots"][0]["option_details"]) == 2
    markdown = render_markdown(report)
    assert "Primeira notícia" in markdown
    assert "Segunda notícia" in markdown
    assert "https://example.org/1" in markdown
    assert "selected_option" not in posts[0]
