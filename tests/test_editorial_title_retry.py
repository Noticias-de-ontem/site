"""Keep a selected source while a generated headline is repaired."""

import pregenerator


def _option():
    return {
        "article_url": "https://example.test/archive/story",
        "source_url": "https://example.test/archive/story",
        "source_news_date": "2020-03-12",
        "_source_headline": "Título de fonte completo",
        "_source_context": "A fonte documenta a decisão pública e o seu efeito.",
    }


def test_title_only_failure_gets_three_attempts_before_acceptance(monkeypatch):
    option = _option()
    calls = []

    def draft_once(options, _lang, _date, **kwargs):
        calls.append((list(options), kwargs))
        if len(calls) < 3:
            return [], [{"option": options[0], "reasons": ["título incompleto"],
                         "title_only": True}]
        return [dict(options[0], title="Título corrigido")], []

    monkeypatch.setattr(pregenerator, "_draft_selected_once", draft_once)
    monkeypatch.setattr(pregenerator, "_source_excerpt_draft",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(
                            AssertionError("fallback must wait until all title attempts")))

    result = pregenerator._draft_selected([option], "pt", "2027-03-12")

    assert len(calls) == 3
    assert [call[1].get("repair", False) for call in calls] == [False, True, True]
    assert [call[1].get("title_repair", False) for call in calls] == [False, False, True]
    assert all(call[0][0] is option for call in calls)
    assert result[0]["title"] == "Título corrigido"


def test_title_only_failure_is_rejected_only_after_final_attempt(monkeypatch):
    option = _option()
    calls = []
    fallback_calls = []

    def draft_once(options, _lang, _date, **kwargs):
        calls.append((list(options), kwargs))
        return [], [{"option": options[0], "reasons": ["título incompleto"],
                     "title_only": True}]

    monkeypatch.setattr(pregenerator, "_draft_selected_once", draft_once)
    monkeypatch.setattr(pregenerator, "_source_excerpt_draft",
                        lambda *_args, **_kwargs: fallback_calls.append(1) or None)

    assert pregenerator._draft_selected([option], "pt", "2027-03-12") == []
    assert len(calls) == pregenerator.MAX_TITLE_REWRITE_ATTEMPTS
    assert fallback_calls == [1]

