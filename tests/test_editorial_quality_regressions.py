from types import SimpleNamespace

import gemini_vision
import pregenerator
from editorial_copy_rules import (changes_future_to_completed, meets_relevance_floor,
                                  reviewed_interest_tier, source_title_matches)


def test_scheduled_action_cannot_be_reported_as_completed():
    assert changes_future_to_completed("Biblioteca fecha portas no dia 31", "2016-12-19",
                                       "Biblioteca encerrou portas")
    assert changes_future_to_completed("Projeto será aprovado", "2020-05-10",
                                       "Projeto foi aprovado")
    assert changes_future_to_completed("Governo vai encerrar o serviço nacional", "2020-03-12",
                                       "Governo encerra o serviço nacional")
    assert changes_future_to_completed("Governo vai decretar a medida", "2020-03-12",
                                       "Governo decreta a medida")
    assert not changes_future_to_completed("Projeto será aprovado", "2020-05-10",
                                           "Projeto será aprovado")
    assert not changes_future_to_completed("Governo vai encerrar o serviço nacional", "2020-03-12",
                                           "Governo vai encerrar o serviço nacional")
    assert not changes_future_to_completed("Biblioteca fecha portas no dia 31", "2016-12-19",
                                           "Biblioteca fecha portas no dia 31")
    assert not changes_future_to_completed("Biblioteca fechou no dia 12", "2016-12-19",
                                           "Biblioteca encerrou portas")


def test_high_interest_does_not_override_low_relevance():
    option = {"audience_scope": "portugal", "audience_interest_score": 85, "editorial_tier": "high",
              "relevance": {"weighted_score": 19, "level": 5},
              "independent_editorial_review": {"interest": 85, "source_match": True, "current_relevance": True}}
    assert not meets_relevance_floor(option, "high")
    assert not pregenerator._is_high_quality_candidate(option)
    assert not pregenerator._eligible_for_independent_review(option)
    assert reviewed_interest_tier(option) is None
    option["relevance"]["weighted_score"] = 35
    assert pregenerator._is_high_quality_candidate(option)
    assert reviewed_interest_tier(option) == "high"


def test_long_visual_description_is_omitted_without_clipping():
    title = "Decisão altera regras de acesso aos transportes"
    assert pregenerator._fit_overlay_description(title, "Texto completo. " * 12) == title
    assert pregenerator._fit_overlay_description(title, "Descrição longa. " * 10,
                                                 "Resumo demasiado longo. " * 8) == title
    assert pregenerator._fit_overlay_description(title, "Descrição curta.") == "Descrição curta."


def test_automatic_background_requires_explicit_vision_verdict(tmp_path, monkeypatch):
    path = tmp_path / "background.jpg"
    path.write_bytes(b"photo")
    verdict = {"relevant": False, "banner_suitable": True, "cover_suitable": True}
    monkeypatch.setattr(gemini_vision, "analyze_photo", lambda *a, **k: verdict)
    assert not pregenerator._verified_review_background(path, "Título")
    verdict["relevant"] = True
    assert pregenerator._verified_review_background(path, "Título")
    verdict["embedded_text"] = True
    assert not pregenerator._verified_review_background(path, "Título")
    normalized = gemini_vision.normalize_analysis({"banner_focus": [0.5, 0.5], "cover_focus": [0.5, 0.5]})
    assert normalized["relevant"] is False


def test_source_title_check_requires_identifying_words():
    source = {"source_headline": "Parlamento aprova reforma do ensino público",
              "editorial_source_excerpt": "A reforma do ensino público foi aprovada pelo Parlamento."}
    assert source_title_matches(dict(source, title="Parlamento aprova reforma do ensino público")) is True
    assert source_title_matches(dict(source, title="Banco central reduz taxas de juro")) is False
    assert source_title_matches({"title": "Sem fonte"}) is None


def test_imgbb_maintenance_skips_remaining_uploads(tmp_path, monkeypatch):
    image = tmp_path / "preview.jpg"
    image.write_bytes(b"image")
    calls = []

    def maintenance(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(status_code=400, json=lambda: {"success": False, "error": {"message": "Maintenance"}})

    monkeypatch.setattr(pregenerator, "IMGBB_API_KEY", "test")
    monkeypatch.setattr(pregenerator, "_IMGBB_RETRY_AFTER", 0)
    monkeypatch.setattr(pregenerator.requests, "post", maintenance)
    assert pregenerator.upload_to_imgbb(image, "pt") == {}
    assert pregenerator.upload_to_imgbb(image, "pt") == {}
    assert len(calls) == 1
