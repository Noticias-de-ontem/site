from datetime import date
from unittest.mock import patch

import requests

import post_templates
import pregenerator as p


def test_image_search_does_not_repeat_unreachable_host():
    post_templates._SEARCH_COOLDOWN.clear()
    try:
        with patch.object(post_templates.requests, "get", side_effect=requests.ConnectionError("unreachable")) as get:
            assert post_templates._search_get("https://example.org/search") is None
            assert post_templates._search_get("https://example.org/other") is None
        assert get.call_count == 1
    finally:
        post_templates._SEARCH_COOLDOWN.clear()


def test_archive_reserve_requires_verified_independent_interest_and_excludes_selected():
    edition = date(2026, 12, 17)
    option = {
        "title": "Parlamento aprova reforço do apoio às escolas",
        "summary": "O Parlamento aprovou um reforço do apoio às escolas.",
        "year": "2022", "source_news_date": "2022-12-17", "source_news_date_verified": True,
        "source_date_evidence": "publisher metadata", "article_url": "https://example.org/news",
        "category": "EDUCAÇÃO", "editorial_tier": "high", "audience_scope": "portugal",
        "audience_interest_score": 90,
        "independent_editorial_review": {"edition": str(edition), "source_match": True,
            "current_relevance": True, "interest": 90, "reason": "Apoio nacional às escolas."},
    }
    rows = p._archive_suggestion_reserves([option], [], edition, "pt")
    assert len(rows) == 1 and rows[0]["suggestion_type"] == "archive"
    assert rows[0]["source_news_date"] == "2022-12-17"
    assert not p._archive_suggestion_reserves([option], [option], edition, "pt")
    assert not p._archive_suggestion_reserves([dict(option, source_news_date_verified=False)], [], edition, "pt")
    assert not p._archive_suggestion_reserves([dict(option, source_news_date="2022-12-18")], [], edition, "pt")


def test_archive_reserve_fills_only_after_context_and_anniversaries():
    context = [{"title": "Ligação verificada", "suggestion_type": "contextual"}]
    anniversary = [{"title": "Efeméride verificada", "suggestion_type": "anniversary"}]
    archive = [{"title": "Notícia arquivada", "suggestion_type": "archive"}]
    with patch.object(p, "generate_archive_contextual_suggestions", return_value=context), \
            patch.object(p, "generate_external_day_suggestions", return_value=anniversary):
        assert p.generate_day_suggestions(date(2026, 12, 17), "pt", [], archive) == context + anniversary + archive


def test_used_titles_ignore_unsaved_and_same_edition(monkeypatch):
    posts = [{"lang": "pt", "date": "2026-12-16", "external_suggestions": [{"title": "Anterior"}]},
             {"lang": "pt", "date": "2026-12-17", "external_suggestions": [{"title": "Atual"}]}]
    monkeypatch.setattr(p, "load_json", lambda *args: posts)
    assert p._load_used_external_titles("pt", date(2026, 12, 17)) == ["Anterior"]
