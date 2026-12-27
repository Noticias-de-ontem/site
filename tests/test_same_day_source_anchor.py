from datetime import date

import pregenerator as p


def _option():
    return {
        "article_url": "https://arquivo.pt/wayback/20200312090000/https://example.org/original",
        "source_news_date": "2020-03-12",
        "source_news_date_verified": True,
        "_source_headline": "Escolas fecham em todo o país",
        "_source_context": "Encerramento anunciado.",
        "summary": "Fecho das escolas.",
        "title": "Escolas fecham em todo o país",
    }


def test_same_day_source_anchor_uses_related_verified_report_without_changing_identity(monkeypatch):
    option = _option()
    related = {
        "url": "https://arquivo.pt/wayback/20200312100000/https://example.org/related",
        "source_published_at": "2020-03-12T10:00:00Z",
        "source_date_evidence": "metadata",
        "title": "Primeiro-ministro anuncia fecho de todas as escolas até à Páscoa",
        "summary": "O primeiro-ministro anunciou o fecho de todas as escolas do país para conter a propagação.",
    }
    original_url = option["article_url"]
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: [])

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [related])

    assert option["article_url"] == original_url
    assert option["_source_headline"] == related["title"]
    assert option["editorial_source_anchor_url"] == related["url"]
    assert option["editorial_source_anchor_date"] == "2020-03-12"


def test_same_day_source_anchor_rejects_other_publication_dates(monkeypatch):
    option = _option()
    unrelated_date = {
        "url": "https://arquivo.pt/wayback/20200313090000/https://example.org/wrong-day",
        "source_published_at": "2020-03-13T09:00:00Z",
        "source_date_evidence": "metadata",
        "title": "Escolas fecham em todo o país",
        "summary": "O Governo anunciou o encerramento das escolas em todo o país.",
    }
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: [])

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [unrelated_date])

    assert "editorial_source_anchor_url" not in option
    assert option["_source_headline"] == "Escolas fecham em todo o país"


def test_same_day_source_anchor_uses_index_results_only_when_date_matches(monkeypatch):
    option = _option()
    index_rows = [
        {"url": "https://example.org/wrong", "source_published_at": "2020-03-13",
         "source_date_evidence": "metadata", "title": "Escolas fecham em todo o país",
         "summary": "O Governo fechou as escolas."},
        {"url": "https://example.org/right", "source_published_at": "2020-03-12",
         "source_date_evidence": "metadata",
         "title": "Governo determina encerramento de todas as escolas",
         "summary": "O Governo determinou o encerramento de todas as escolas do país para conter a propagação e explicou a medida em comunicado oficial."},
    ]
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: index_rows)

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [])

    assert option["editorial_source_anchor_url"] == "https://example.org/right"
    assert option["editorial_source_anchor_date"] == "2020-03-12"

