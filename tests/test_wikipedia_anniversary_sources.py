from datetime import date

import pregenerator as p


class _Response:
    status_code = 200
    headers = {"Content-Type": "text/html; charset=utf-8"}
    encoding = "utf-8"

    def __init__(self, html):
        self._html = html.encode("utf-8")

    def iter_content(self, chunk_size=65536):
        yield self._html

    def close(self):
        return None


def _candidate(url, event="A missão Apollo 17 regressou à Terra"):
    return {
        "suggestion_type": "anniversary",
        "source_type": "wikipedia_onthisday",
        "historical_date": "1972-12-19",
        "title": event,
        "summary": event,
        "source_event_text": event,
        "source_url": url,
    }


def _fetch(html):
    return lambda url, **kwargs: _Response(html)


def test_generic_wikipedia_page_is_rejected_even_when_it_mentions_the_date():
    candidate = _candidate("https://pt.wikipedia.org/wiki/Programa_Apollo")
    html = "<article>O Programa Apollo foi criado para explorar a Lua. Em 19 de dezembro de 1972 houve várias atividades espaciais.</article>"
    assert p._verify_wikipedia_anniversary_source(candidate, date(2026, 12, 19), _fetch(html)) is None


def test_malformed_wikipedia_url_is_rejected():
    candidate = _candidate("https://[invalid")
    assert p._verify_wikipedia_anniversary_source(candidate, date(2026, 12, 19), _fetch("")) is None


def test_wikipedia_page_with_a_different_date_is_rejected():
    candidate = _candidate("https://pt.wikipedia.org/wiki/Apollo_17")
    html = "<article>A Apollo 17 e a sua tripulação regressaram à Terra em 18 de dezembro de 1972.</article>"
    assert p._verify_wikipedia_anniversary_source(candidate, date(2026, 12, 19), _fetch(html)) is None


def test_wikipedia_page_preserves_exact_date_and_event_excerpt():
    candidate = _candidate("https://pt.wikipedia.org/wiki/Apollo_17?test=positive")
    html = "<article>A missão Apollo 17 regressou à Terra em 19 de dezembro de 1972, depois de concluir o último voo lunar tripulado.</article>"
    verified = p._verify_wikipedia_anniversary_source(candidate, date(2026, 12, 19), _fetch(html))
    assert verified["source_verified"] is True
    assert "19 de dezembro de 1972" in verified["date_evidence"]
    assert "Apollo 17" in verified["source_excerpt"]


def test_normalization_keeps_wikipedia_evidence_fields():
    candidate = _candidate("https://pt.wikipedia.org/wiki/Apollo_17?test=normalize")
    candidate.update({
        "day": 19,
        "month": 12,
        "year": "1972",
        "source_page_title": "Apollo 17",
        "source_verified": True,
        "date_source_url": "https://pt.wikipedia.org/api/rest_v1/feed/onthisday/events/12/19",
        "date_evidence": "A missão Apollo 17 regressou à Terra em 19 de dezembro de 1972.",
        "source_excerpt": "Apollo 17 regressou à Terra em 19 de dezembro de 1972.",
    })
    normalized = p.normalize_pending_post({
        "date": "2026-12-19",
        "external_suggestions": [candidate],
    })
    suggestion = normalized["external_suggestions"][0]
    assert suggestion["source_verified"] is True
    assert suggestion["source_page_title"] == "Apollo 17"
    assert "19 de dezembro de 1972" in suggestion["source_excerpt"]


def test_event_page_selector_prefers_specific_page_over_generic_alias():
    event = {
        "text": "Apollo 17 returns to Earth with Eugene Cernan",
        "pages": [
            {
                "title": "Programa_Apollo",
                "extract": "O Programa Apollo foi um programa espacial.",
                "content_urls": {"desktop": {"page": "https://pt.wikipedia.org/wiki/Programa_Apollo"}},
            },
            {
                "title": "Apollo_17",
                "extract": "Apollo 17 was the last crewed lunar mission with Eugene Cernan.",
                "content_urls": {"desktop": {"page": "https://pt.wikipedia.org/wiki/Apollo_17"}},
            },
        ],
    }
    selected = p._select_wikipedia_event_page(event)
    assert selected[1].endswith("/Apollo_17")
