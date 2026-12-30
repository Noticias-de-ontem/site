from datetime import date

import pregenerator as p
from published_history import write_ledger


def test_published_history_survives_queue_cleanup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write_ledger([{
        "post_id": "pt_2026-11-20_1", "lang": "pt", "edition_date": "2026-11-20", "slot": 1,
        "display_title": "Título publicado", "summary": "Facto central publicado.",
        "source_headline": "Manchete original", "source_url": "https://example.org/article",
        "source_news_date": "2020-03-12", "published_at": "2026-11-20T14:35:00+00:00",
        "status": "published",
    }])
    history = p.build_selected_history([], lang="pt")
    assert len(history) == 1
    assert history[0]["source_headline"] == "Manchete original"
    assert history[0]["source_news_date"] == "2020-03-12"
    assert history[0]["date"] == date(2026, 11, 20)
    assert history[0]["published_at"] == "2026-11-20T14:35:00+00:00"
    assert history[0]["published"] is True


def test_legacy_display_title_is_not_invented_as_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    posts = [{"id": "pt_2026-11-20_1", "lang": "pt", "date": "2026-11-20", "slot": 1,
              "status": "published", "selected_option": 0,
              "options": [{"title": "Título editado", "summary": "Facto publicado.",
                           "article_url": "https://example.org/article"}]}]
    history = p.build_selected_history(posts, lang="pt")
    assert len(history) == 1
    assert history[0]["title"] == "Título editado"
    assert not history[0]["source_headline"]
    assert not history[0]["source_news_date"]


def test_exact_published_source_is_removed_before_provider_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidate = {"_source_headline": "Manchete original", "source_news_date": "2020-03-12",
                 "article_url": "https://example.org/article"}
    published = {"source_headline": "Manchete original", "source_news_date": "2020-03-12",
                 "source_url": "https://arquivo.pt/wayback/20210312000000/https://example.org/article",
                 "date": date(2026, 11, 20), "published": True, "status": "published",
                 "summary": "Facto central publicado."}
    monkeypatch.setattr(p, "decisions", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected AI call")))
    assert p._filter_historical_duplicates([candidate], date(2027, 3, 12), "pt", [published]) == []
