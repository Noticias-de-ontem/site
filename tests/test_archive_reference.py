import pregenerator as editorial


def test_reference_preserves_exact_capture_and_original_article():
    original = "https://example.org/news/decision"
    article = {"url": original, "source_url": original, "archive_capture_at": "20241218123456",
               "source_access_method": "archive"}
    replay, stamp, inner = editorial._article_archive_reference(article)
    assert replay == f"https://arquivo.pt/wayback/20241218123456/{original}"
    assert (stamp, inner) == ("20241218123456", original)
    assert editorial._article_archive_reference(dict(article, source_url=replay)) == (replay, stamp, inner)


def test_reference_never_invents_a_capture():
    article = {"url": "https://example.org/news/decision", "archive_capture_at": "invalid"}
    assert editorial._article_archive_reference(article) == (article["url"], "", article["url"])
    publisher = dict(article, archive_capture_at="20241218123456", source_access_method="publisher")
    assert editorial._article_archive_reference(publisher) == (article["url"], "", article["url"])


def test_archived_photo_requires_the_same_headline():
    assert editorial._archive_headline_matches("Parlamento aprova novas regras municipais",
                                               "Parlamento aprova regras municipais")
    assert not editorial._archive_headline_matches("Parlamento aprova novas regras municipais",
                                                   "Tribunal condena empresa por fraude")


def test_article_images_are_never_borrowed_from_a_different_story():
    articles = [{"title": "Outra notícia", "year": "2020", "url": "https://example.org/other"}]
    assert editorial.match_option_to_article({"title": "Notícia", "year": "2020"}, articles) is None
    option = {"article_url": "https://arquivo.pt/wayback/20201217123456/https://example.org/other"}
    assert editorial.match_option_to_article(option, articles) is articles[0]


def test_public_image_fallback_requires_a_public_repository(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/site")
    monkeypatch.setenv("GITHUB_REF_NAME", "teste")
    monkeypatch.setenv("EDITORIAL_REPOSITORY_VISIBILITY", "public")
    assert editorial.review_public_url("images/review/pt/a.jpg") == (
        "https://raw.githubusercontent.com/example/site/teste/images/review/pt/a.jpg")
    assert not editorial.review_public_url("images/review/../private.jpg")
    monkeypatch.setenv("EDITORIAL_REPOSITORY_VISIBILITY", "private")
    assert not editorial.review_public_url("images/review/pt/a.jpg")


def test_remote_rows_fill_empty_provenance_fields():
    import publisher

    row = {"payload": '{"url":"", "archive_capture_at":"", "source_published_at":""}',
           "url": "https://example.org/article", "archive_capture_at": "20241218123456",
           "source_published_at": "2024-12-17", "date_evidence": "time:published"}
    result = publisher._remote_news_payload(row)
    assert result["url"] == row["url"]
    assert result["archive_capture_at"] == row["archive_capture_at"]
    assert result["source_published_at"] == row["source_published_at"]
