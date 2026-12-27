from datetime import date

import pregenerator as p


def _option():
    return {
        "article_url": "https://arquivo.pt/wayback/20200312090000/https://example.org/original",
        "source_news_date": "2020-03-12",
        "year": "2020",
        "source_news_date_verified": True,
        "_source_headline": "Tribunal anula resultado e determina nova votação no município",
        "_source_context": "O tribunal anulou o resultado e determinou uma nova votação no município, após reclamações de irregularidades na contagem de votos.",
        "summary": "O tribunal anulou o resultado e determinou uma nova votação no município, após reclamações de irregularidades na contagem de votos.",
        "title": "Tribunal anula resultado e determina nova votação no município",
    }


def test_same_day_source_anchor_uses_related_verified_report_without_changing_identity(monkeypatch):
    option = _option()
    related = {
        "url": "https://arquivo.pt/wayback/20200312100000/https://example.org/related",
        "source_published_at": "2020-03-12T10:00:00Z",
        "source_date_evidence": "metadata",
        "title": "Tribunal manda repetir votação municipal após falhas na contagem dos votos",
        "summary": "O tribunal anulou o resultado e determinou que seja realizada nova votação no município, depois de reclamações de irregularidades graves na contagem dos votos. A decisão foi divulgada após análise dos recursos apresentados.",
    }
    original_url = option["article_url"]
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: [])

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [related])

    assert option["article_url"] == original_url
    assert option["_source_headline"] == related["title"]
    assert option["editorial_source_anchor_url"] == related["url"]
    assert option["editorial_source_anchor_date"] == "2020-03-12"


def test_same_subject_but_different_event_does_not_replace_anchor(monkeypatch):
    option = {
        **_option(),
        "_source_headline": "É oficial: escolas fecham até à Páscoa",
        "title": "É oficial: escolas fecham até à Páscoa",
        "summary": "O primeiro-ministro anunciou o encerramento de todas as escolas do país até 9 de abril para conter a propagação do surto.",
        "_source_context": "O primeiro-ministro anunciou o encerramento de todas as escolas do país até 9 de abril para conter a propagação do surto de coronavírus Covid-19.",
    }
    separate_regional_report = {
        "url": "https://example.org/regional",
        "source_published_at": "2020-03-12T21:04:00Z",
        "source_date_evidence": "metadata",
        "title": "Escolas, discotecas e centros de dia fecham na Madeira",
        "summary": "O Governo Regional decretou o encerramento de escolas na Madeira até ao fim das férias da Páscoa.",
    }
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: [])

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [separate_regional_report])

    assert "editorial_source_anchor_url" not in option
    assert option["_source_headline"] == "É oficial: escolas fecham até à Páscoa"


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
    assert option["_source_headline"] == _option()["_source_headline"]


def test_same_day_source_anchor_uses_index_results_only_when_date_matches(monkeypatch):
    option = _option()
    index_rows = [
        {"url": "https://example.org/wrong", "source_published_at": "2020-03-13",
         "source_date_evidence": "metadata", "title": "Tribunal manda repetir votação municipal após falhas na contagem dos votos",
         "summary": "O tribunal anulou o resultado e determinou que seja realizada nova votação no município, depois de reclamações de irregularidades graves na contagem dos votos. A decisão foi divulgada após análise dos recursos apresentados."},
        {"url": "https://example.org/right", "source_published_at": "2020-03-12",
         "source_date_evidence": "metadata",
         "title": "Tribunal manda repetir votação municipal após falhas na contagem dos votos",
         "summary": "O tribunal anulou o resultado e determinou que seja realizada nova votação no município, depois de reclamações de irregularidades graves na contagem dos votos. A decisão foi divulgada após análise dos recursos apresentados."},
    ]
    monkeypatch.setattr(p, "_same_day_index_sources", lambda *args: index_rows)

    p._refresh_selected_source_anchors([option], date(2027, 3, 12), [])

    assert option["editorial_source_anchor_url"] == "https://example.org/right"
    assert option["editorial_source_anchor_date"] == "2020-03-12"

