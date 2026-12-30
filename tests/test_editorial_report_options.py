from datetime import date
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from scripts.audit_editorial_day import _comparison_issue
from scripts.summarize_editorial_progress import render_markdown, summarize_progress
from scripts.run_isolated_editorial_test import _copy_checkout
from editorial_cpu import max_items, output_tokens, response_schema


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


def test_approved_choice_is_preserved_and_github_summary_reports_improvement():
    target = date(2027, 3, 12)
    options = [
        {"title": "Escolha aprovada", "article_url": "https://example.org/approved"},
        {"title": "Nova recomendação", "article_url": "https://example.org/better"},
    ]
    recommendation = {
        **options[1], "edition": target.isoformat(), "comparison_algorithm_version": "comparative-selection-v3",
        "selected_option": 1, "reason": "Maior consequência pública.",
        "factual_justification": "A fonte confirma o impacto nacional.",
    }
    post = {"date": target.isoformat(), "lang": "pt", "slot": 1, "status": "approved",
            "selected_option": 0, "human_choice_confirmed": True, "options": options,
            "shadow_recommendation": recommendation}

    state = {"approval_improvement_alerts": [{
        "slot": 1, "approved_title": "Escolha aprovada",
        "approved_source": "https://example.org/approved",
        "recommendation": {"title": "Nova recomendação", "article_url": "https://example.org/better"},
        "reason": "Maior consequência pública.",
    }]}
    report = summarize_progress([post], target, state)
    markdown = render_markdown(report)

    assert post["selected_option"] == 0
    assert report["slots"][0]["recommendation_improved_after_approval"] is True
    assert "### Nova recomendação para o slot 1" in markdown
    assert "Escolha aprovada" in markdown
    assert "Maior consequência pública." in markdown


def test_approval_improvement_alert_is_emitted_once_per_recommendation():
    from scripts.generate_editorial_day import approval_improvement_alerts

    target = date(2027, 3, 12)
    options = [{"title": "Aprovada", "article_url": "https://example.org/approved"},
               {"title": "Recomendada", "article_url": "https://example.org/better"}]
    post = {"date": target.isoformat(), "lang": "pt", "slot": 1, "status": "approved",
            "approved_at": "2027-03-11T12:00:00+00:00", "selected_option": 0, "options": options,
            "shadow_recommendation": {
                **options[1], "edition": target.isoformat(),
                "comparison_algorithm_version": "comparative-selection-v3", "selected_option": 1,
                "created_at": "2027-03-12T12:00:00+00:00",
                "reason": "Maior consequência pública.", "factual_justification": "Fonte confirmada.",
            }}
    alerts, fingerprints = approval_improvement_alerts([post], {})
    assert len(alerts) == 1
    repeated, _ = approval_improvement_alerts([post], {"approval_improvement_fingerprints": fingerprints})
    assert repeated == []


def test_partial_archive_is_visible_in_github_summary_without_changing_approval():
    target = date(2027, 4, 28)
    post = {"date": target.isoformat(), "lang": "pt", "slot": 1, "status": "approved",
            "archive_scan_pending": True, "selected_option": 0,
            "options": [{"title": "Aprovada", "article_url": "https://example.org/approved"}]}

    report = summarize_progress([post], target)

    assert report["progress"]["archive_scan_complete"] is False
    assert report["status_pt"] == "pendente"
    assert "A pesquisa do arquivo continua." in render_markdown(report)
    assert post["status"] == "approved"


def test_workflow_summary_distinguishes_recovery_pending_slot_state():
    post = {"date": "2027-04-28", "lang": "pt", "slot": 1,
            "status": "recovery_pending", "options": []}
    report = summarize_progress([post], "2027-04-28", {"stage": "triage"},
                                workflow_status="recovery_pending")
    markdown = render_markdown(report)
    assert report["progress"]["slot_status_counts"] == {"recovery_pending": 1}
    assert "recuperação pendente 1" in markdown


def test_github_summary_includes_selection_coverage_and_provider_retries():
    report = summarize_progress([], "2027-04-28", {"stage": "triage"}, workflow_status="pending")
    report["selection"] = {
        "verified_sources": 1200, "externally_triaged": 1200, "triage_lots_completed": 9,
        "deep_analyses": 36, "independent_reviews": 16, "finalists": 40, "reserve": 1160,
        "lanes": {"strong": 40, "reserve": 1160},
        "discovery_filters": {"date_unverified": 4, "duplicate_or_missing_url": 2},
        "editorial_exclusions": {"relevancia": 5, "pontuacao": 2},
        "archive_scan_complete": True,
    }
    report["provider_diagnostics"] = {
        "available": True,
        "outcomes": [{"stage": "triage", "model": "gemini-flash", "result": "success",
                      "http_status": "200", "count": 9}],
        "routing_skips": [{"stage": "triage", "model": "cf-model", "reason": "daily_quota",
                            "count": 1}],
        "saved_decisions": [{"stage": "triage", "model": "gemini-flash", "count": 1200}],
    }
    report["generation"] = {"attempts": 2, "waits": [{"seconds": 300, "error": "rate_limit"}]}

    markdown = render_markdown(report)
    assert "1200" in markdown and "lotes concluídos: 9" in markdown
    assert "Registos não enviados à triagem" in markdown
    assert "Exclusões editoriais após análise: pontuacao 2, relevancia 5" in markdown
    assert "Modelos e tentativas" in markdown and "daily_quota" in markdown
    assert "Decisões guardadas na cache: 1200" in markdown
    assert "2; esperas aplicadas: 1" in markdown and "rate_limit" in markdown


def test_selected_day_acceptance_requires_final_recommendation_with_verified_date():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 3, 12)
    event = {"title": "Encerramento das escolas presenciais em Portugal",
             "source_headline": "Governo decreta fecho de todas as escolas",
             "summary": "Suspensão das aulas presenciais a partir de segunda-feira.",
             "source_news_date": "2020-03-12", "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 12 de março de 2020",
             "article_url": "https://example.org/event"}
    other = {"title": "Notícia alternativa", "source_news_date": "2026-03-12",
             "article_url": "https://example.org/other"}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [other, event],
         "shadow_recommendation": {"selected_option": 1, "title": event["title"],
                                   "article_url": event["article_url"], "edition": target.isoformat(),
                                   "comparison_algorithm_version": "comparative-selection-v3",
                                   "reason": "O anúncio do fecho nacional mudou o acesso às aulas.",
                                   "factual_justification": "As fontes confirmam a medida."}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [other],
         "shadow_recommendation": {"selected_option": 0, "title": other["title"]}},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    selection = {"complete": True, "archive_scan_complete": True,
                 "verified_sources": 500, "externally_triaged": 500}
    assert check_acceptance(posts, target, state, selection)["passed"] is True
    selection["verified_sources"] = 499
    selection["externally_triaged"] = 499
    low_coverage = check_acceptance(posts, target, state, selection)
    assert low_coverage["passed"] is False
    assert any("pelo menos 500" in item for item in low_coverage["failures"])
    selection["verified_sources"] = 500
    selection["externally_triaged"] = 500
    posts[0]["shadow_recommendation"]["reason"] = "O fecho nacional altera o acesso às aulas."
    assert check_acceptance(posts, target, state, selection)["passed"] is True
    posts[0]["shadow_recommendation"]["reason"] = "O anúncio do fecho nacional mudou o acesso às aulas."
    posts[0]["shadow_recommendation"]["selected_option"] = 0
    assert check_acceptance(posts, target, state, selection)["passed"] is False
    posts[0]["shadow_recommendation"]["selected_option"] = 1
    posts[0]["shadow_recommendation"]["article_url"] = "https://example.org/stale"
    assert check_acceptance(posts, target, state, selection)["passed"] is False
    posts[0]["shadow_recommendation"]["article_url"] = event["article_url"]
    event["source_news_date_verified"] = False
    assert check_acceptance(posts, target, state, selection)["passed"] is False


def test_selected_day_acceptance_rejects_partial_archive_even_when_event_is_recommended():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 3, 12)
    event = {"title": "Encerramento das escolas presenciais em Portugal",
             "source_headline": "Governo decreta fecho de todas as escolas",
             "summary": "Suspensão das aulas presenciais.", "source_news_date": "2020-03-12",
             "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 12 de março de 2020",
             "article_url": "https://example.org/event"}
    other = {"title": "Outra notícia", "source_news_date": "2026-03-12",
             "article_url": "https://example.org/other"}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [event],
         "shadow_recommendation": {"selected_option": 0, "title": event["title"],
                                   "article_url": event["article_url"], "edition": target.isoformat(),
                                   "comparison_algorithm_version": "comparative-selection-v3",
                                   "reason": "O anúncio do fecho nacional alterou as aulas.",
                                   "factual_justification": "Fonte confirma o fecho."}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [other]},
    ]
    partial_state = {"status": "ready", "archive_scan_complete": False,
                     "audit": {"complete": True}}
    result = check_acceptance(posts, target, partial_state,
                              {"complete": True, "archive_scan_complete": True,
                               "verified_sources": 500, "externally_triaged": 500})
    assert result["passed"] is False
    assert any("pesquisa do arquivo" in item for item in result["failures"])


def test_selected_day_acceptance_rejects_march_16_in_person_classes_suspension():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 3, 12)
    near_miss = {"title": "Suspensão das aulas presenciais a partir de 16 de março",
                 "source_headline": "Escolas suspendem aulas presenciais na segunda-feira",
                 "summary": "A suspensão das aulas presenciais começa no dia 16.",
                 "source_news_date": "2020-03-12", "source_news_date_verified": True,
                 "source_date_evidence": "Publicada em 12 de março de 2020",
                 "article_url": "https://example.org/near-miss"}
    other = {"title": "Outra notícia", "source_news_date": "2026-03-12",
             "article_url": "https://example.org/other"}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [near_miss],
         "shadow_recommendation": {"selected_option": 0, "title": near_miss["title"],
                                   "article_url": near_miss["article_url"], "edition": target.isoformat(),
                                   "comparison_algorithm_version": "comparative-selection-v3",
                                   "reason": "A suspensão das aulas presenciais altera a rotina.",
                                   "factual_justification": "As fontes confirmam a suspensão."}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [other]},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    assert check_acceptance(posts, target, state,
                            {"complete": True, "archive_scan_complete": True,
                             "verified_sources": 500, "externally_triaged": 500})["passed"] is False


def test_selected_day_acceptance_rejects_local_power_cut_for_national_blackout():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 4, 28)
    local = {"title": "Apagão deixa bairro sem energia em Portugal",
             "source_headline": "Corte de energia afeta moradores de um bairro português",
             "summary": "Falha elétrica deixa várias ruas às escuras em Lisboa.",
             "source_news_date": "2025-04-28", "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 28 de abril de 2025",
             "article_url": "https://example.org/local"}
    other = {"title": "Outra notícia", "source_news_date": "2026-04-28",
             "article_url": "https://example.org/other"}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [local],
         "shadow_recommendation": {"selected_option": 0, "title": local["title"],
                                   "article_url": local["article_url"], "edition": target.isoformat(),
                                   "comparison_algorithm_version": "comparative-selection-v3",
                                   "reason": "O apagão deixou moradores sem energia em Portugal.",
                                   "factual_justification": "Falha elétrica confirmada."}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [other]},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    assert check_acceptance(posts, target, state,
                            {"complete": True, "archive_scan_complete": True,
                             "verified_sources": 500, "externally_triaged": 500})["passed"] is False


def test_selected_day_acceptance_recognizes_the_national_iberian_blackout():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 4, 28)
    event = {"title": "Um país às escuras: apagão em Portugal e Espanha",
             "source_headline": "Um país às escuras: as imagens do apagão em Portugal e Espanha",
             "summary": "A falha elétrica deixou Portugal e Espanha sem energia.",
             "source_news_date": "2025-04-28", "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 28 de abril de 2025",
             "article_url": "https://example.org/iberian-blackout"}
    other = {"title": "Outra notícia", "source_news_date": "2026-04-28",
             "article_url": "https://example.org/other"}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [event],
         "shadow_recommendation": {"selected_option": 0, "title": event["title"],
                                   "article_url": event["article_url"], "edition": target.isoformat(),
                                   "comparison_algorithm_version": "comparative-selection-v3",
                                   "reason": "O apagão nacional atingiu Portugal e Espanha.",
                                   "factual_justification": "As fontes confirmam a falha ibérica."}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [other]},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    assert check_acceptance(posts, target, state,
                            {"complete": True, "archive_scan_complete": True,
                             "verified_sources": 500, "externally_triaged": 500})["passed"] is True


def test_selected_day_acceptance_rejects_same_recommendation_in_both_slots():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 4, 28)
    event = {"title": "Apagão em Portugal e Espanha",
             "source_headline": "Falha elétrica deixa a Península Ibérica sem energia",
             "summary": "O apagão afetou Portugal e Espanha.",
             "source_news_date": "2025-04-28", "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 28 de abril de 2025",
             "article_url": "https://example.org/iberian-blackout"}
    recommendation = {"selected_option": 0, "title": event["title"],
                      "article_url": event["article_url"], "edition": target.isoformat(),
                      "comparison_algorithm_version": "comparative-selection-v3",
                      "reason": "O apagão nacional atingiu Portugal e Espanha.",
                      "factual_justification": "As fontes confirmam a falha ibérica."}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [event],
         "shadow_recommendation": dict(recommendation)},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [event],
         "shadow_recommendation": dict(recommendation)},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    result = check_acceptance(posts, target, state,
                              {"complete": True, "archive_scan_complete": True,
                               "verified_sources": 500, "externally_triaged": 500})

    assert result["passed"] is False
    assert "Os dois turnos recomendam a mesma notícia." in result["failures"]


def test_selected_day_acceptance_rejects_same_event_from_different_sources():
    from scripts.verify_editorial_acceptance import check_acceptance

    target = date(2027, 4, 28)
    first = {"title": "Apagão em Portugal e Espanha",
             "source_headline": "Falha elétrica deixa a Península Ibérica sem energia",
             "summary": "O apagão afetou Portugal e Espanha e interrompeu o fornecimento elétrico.",
             "source_news_date": "2025-04-28", "source_news_date_verified": True,
             "source_date_evidence": "Publicada em 28 de abril de 2025",
             "article_url": "https://example.org/iberian-blackout-a"}
    second = {**first, "article_url": "https://another.example/iberian-blackout-b"}
    recommendation = {"selected_option": 0, "title": first["title"],
                      "edition": target.isoformat(),
                      "comparison_algorithm_version": "comparative-selection-v3",
                      "reason": "O apagão nacional atingiu Portugal e Espanha.",
                      "factual_justification": "As fontes confirmam a falha ibérica."}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "options": [first],
         "shadow_recommendation": {**recommendation, "article_url": first["article_url"]}},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "options": [second],
         "shadow_recommendation": {**recommendation, "article_url": second["article_url"]}},
    ]
    state = {"status": "ready", "archive_scan_complete": True, "audit": {"complete": True}}
    result = check_acceptance(posts, target, state,
                              {"complete": True, "archive_scan_complete": True,
                               "verified_sources": 500, "externally_triaged": 500})

    assert result["passed"] is False
    assert "Os dois turnos recomendam a mesma notícia." in result["failures"]


def test_selected_day_acceptance_cli_keeps_recovery_pending_distinct_from_failure(tmp_path):
    import json
    from scripts.verify_editorial_acceptance import main

    posts_path = tmp_path / "pending_posts.json"
    state_path = tmp_path / "state.json"
    metrics_path = tmp_path / "selection.json"
    posts_path.write_text("[]", encoding="utf-8")
    state_path.write_text(json.dumps({"status": "recovery_pending"}), encoding="utf-8")
    metrics_path.write_text(json.dumps({"complete": True, "archive_scan_complete": True,
                                        "verified_sources": 0, "externally_triaged": 0}), encoding="utf-8")

    assert main(["--date", "2027-03-12", "--posts", str(posts_path),
                 "--state", str(state_path), "--selection-metrics", str(metrics_path)]) == 75


def test_selected_day_acceptance_cli_keeps_ready_partial_archive_pending(tmp_path):
    import json
    from scripts.verify_editorial_acceptance import main

    posts_path = tmp_path / "pending_posts.json"
    state_path = tmp_path / "state.json"
    metrics_path = tmp_path / "selection.json"
    posts_path.write_text("[]", encoding="utf-8")
    state_path.write_text(json.dumps({"status": "ready", "archive_scan_complete": False,
                                      "archive_retry": True}), encoding="utf-8")
    metrics_path.write_text(json.dumps({"complete": True, "archive_scan_complete": False,
                                        "verified_sources": 0, "externally_triaged": 0}), encoding="utf-8")

    assert main(["--date", "2027-03-12", "--posts", str(posts_path),
                 "--state", str(state_path), "--selection-metrics", str(metrics_path)]) == 75


def test_report_explains_current_stage_and_retry_time_in_portuguese():
    report = summarize_progress(
        [], date(2026, 12, 27),
        {"status": "recovery_pending", "stage": "shadow_comparison",
         "retry_after": "2026-12-27T12:15:00+00:00"},
    )

    markdown = render_markdown(report)

    assert "Etapa registada: **comparação das opções por slot**." in markdown
    assert "Nova tentativa prevista: **27/12/2026 às 12:15 (hora de Lisboa)**." in markdown


def test_report_recommendation_inherits_verified_date_from_matched_option():
    target = date(2027, 6, 11)
    option = {
        "title": "Serviço de transporte interrompido em Lisboa",
        "overlay_description": "Uma falha de serviço interrompeu o transporte público.",
        "year": "2025",
        "article_url": "https://example.org/archive-story",
        "source_news_date": "2025-06-11",
        "source_news_date_verified": True,
    }
    recommendation = {
        "title": option["title"],
        "year": "2025",
        "article_url": option["article_url"],
        "selected_option": 0,
        "reason": "A ocorrência teve impacto coletivo amplo e documentado.",
        "factual_justification": "A falha interrompeu o transporte público na cidade.",
    }
    post = {"date": target.isoformat(), "lang": "pt", "slot": 1,
            "options": [option], "shadow_recommendation": recommendation}

    report = summarize_progress([post], target)

    assert report["slots"][0]["recommendation"]["source_news_date"] == "2025-06-11"
    assert report["slots"][0]["recommendation"]["source_date_verified"] is True
    assert report["slots"][0]["recommendation"]["description"] == option["overlay_description"]
    assert report["slots"][0]["recommendation_reason"] == recommendation["reason"]


def test_isolated_copy_omits_local_databases_logs_and_credentials(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "sandbox"
    source.mkdir()
    for name in (".env", ".env.local", "arquivo_cache.db", "debug.log", "account.session", "app.py"):
        (source / name).write_text("test", encoding="utf-8")
    _copy_checkout(source, destination)
    assert (destination / "app.py").is_file()
    assert not any((destination / name).exists() for name in
                   (".env", ".env.local", "arquivo_cache.db", "debug.log", "account.session"))
def test_comparison_requires_matching_option_and_evidence():
    target = date(2027, 3, 12)
    option = {"title": "Título", "article_url": "https://example.org/1"}
    recommendation = {**option, "edition": target.isoformat(),
                      "comparison_algorithm_version": "comparative-selection-v3", "selected_option": 0,
                      "reason": "Razão editorial", "factual_justification": "Facto documentado"}
    post = {"options": [option], "shadow_recommendation": recommendation}
    assert _comparison_issue(post, target) is None
    recommendation["article_url"] = "https://example.org/2"
    assert _comparison_issue(post, target) == "invalid_comparative_evidence"
    post.pop("shadow_recommendation")
    assert _comparison_issue(post, target) == "missing_comparative_recommendation"


def test_ready_report_requires_both_slots_and_valid_recommendations():
    posts = [{"date": "2027-03-12", "lang": "pt", "slot": 1,
              "options": [{"title": "Opção", "article_url": "https://example.org/1"}],
              "shadow_recommendation": None}]
    report = summarize_progress(
        posts, date(2027, 3, 12), {"status": "ready", "audit": {"complete": True}},
        workflow_status="ready",
    )
    assert report["status"] == "pending"
    assert report["progress"]["recommendation_integrity"] is False
    assert report["progress"]["valid_recommendations"] == 0


def test_progress_date_count_requires_matching_source_date_evidence():
    posts = [{"date": "2027-03-12", "lang": "pt", "slot": 1,
              "options": [{
                  "title": "Opção", "source_news_date": "2020-03-13",
                  "year": "2020", "source_news_date_verified": True,
                  "source_date_evidence": "metadata disponível",
              }]}]
    report = summarize_progress(posts, date(2027, 3, 12))
    assert report["progress"]["verified_target_dates"] == 0


def test_missing_recommendation_retry_compares_only_incomplete_slots(monkeypatch):
    import pregenerator as p
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION

    target = date(2027, 3, 12)
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "status": "pending",
         "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION,
         "options": [{"title": "Slot 1", "article_url": "https://example.org/1"}],
         "shadow_recommendation": None},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "status": "pending",
         "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION,
         "options": [{"title": "Slot 2", "article_url": "https://example.org/2"}],
         "shadow_recommendation": {
             "edition": target.isoformat(), "comparison_algorithm_version": "comparative-selection-v3",
             "selected_option": 0, "title": "Slot 2", "article_url": "https://example.org/2",
             "reason": "Razão editorial", "factual_justification": "Facto documentado",
         }},
    ]
    seen = []

    def compare(slot_options, current_date, lang):
        seen.append(sorted(slot_options))
        return {
            slot: {"edition": current_date.isoformat(),
                   "comparison_algorithm_version": "comparative-selection-v3",
                   "selected_option": 0, "title": options[0]["title"],
                   "article_url": options[0]["article_url"],
                   "reason": "Razão editorial", "factual_justification": "Facto documentado"}
            for slot, options in slot_options.items()
        }

    monkeypatch.setattr(p, "compare_shadow_recommendations", compare)
    assert p.retry_pending_shadow_recommendations(posts, target)
    assert seen == [[1]]
    assert posts[0]["shadow_recommendation"]["title"] == "Slot 1"
    assert posts[1]["shadow_recommendation"]["title"] == "Slot 2"


def test_missing_recommendation_retry_keeps_valid_slot_and_compares_only_incomplete_slot(monkeypatch):
    import pregenerator as p
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION

    target = date(2027, 3, 12)
    valid = {
        "edition": target.isoformat(), "comparison_algorithm_version": "comparative-selection-v3",
        "selected_option": 0, "title": "Slot 1", "article_url": "https://example.org/1",
        "reason": "A ocorrência tem maior alcance.",
        "factual_justification": "A fonte confirma o facto.",
    }
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": 1, "status": "pending",
         "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION,
         "options": [{"title": "Slot 1", "article_url": "https://example.org/1"}],
         "shadow_recommendation": valid},
        {"date": target.isoformat(), "lang": "pt", "slot": 2, "status": "pending",
         "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION,
         "options": [{"title": "Slot 2", "article_url": "https://example.org/2"}],
         "shadow_recommendation": None},
    ]
    seen = []

    def compare(slot_options, current_date, lang):
        seen.append(sorted(slot_options))
        return {2: {"edition": current_date.isoformat(),
                    "comparison_algorithm_version": "comparative-selection-v3",
                    "selected_option": 0, "title": "Slot 2",
                    "article_url": "https://example.org/2",
                    "reason": "A opção tem maior interesse.",
                    "factual_justification": "A fonte documenta o acontecimento."}}

    monkeypatch.setattr(p, "compare_shadow_recommendations", compare)
    assert p.retry_pending_shadow_recommendations(posts, target)
    assert seen == [[2]]
    assert posts[0]["shadow_recommendation"] is valid
    assert posts[1]["shadow_recommendation"]["title"] == "Slot 2"


def test_missing_recommendation_failure_does_not_replace_valid_slot(monkeypatch):
    import pregenerator as p
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION

    target = date(2027, 3, 12)
    valid = {"edition": target.isoformat(), "comparison_algorithm_version": "comparative-selection-v3",
             "selected_option": 0, "title": "Slot 1", "article_url": "https://example.org/1",
             "reason": "A ocorrência tem maior alcance.",
             "factual_justification": "A fonte confirma o facto."}
    posts = [
        {"date": target.isoformat(), "lang": "pt", "slot": slot, "status": "pending",
         "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION,
         "options": [{"title": f"Slot {slot}", "article_url": f"https://example.org/{slot}"}],
         "shadow_recommendation": valid if slot == 1 else None}
        for slot in (1, 2)
    ]
    monkeypatch.setattr(p, "compare_shadow_recommendations", lambda *args: None)
    assert not p.retry_pending_shadow_recommendations(posts, target)
    assert posts[0]["shadow_recommendation"] is valid
    assert posts[1]["shadow_recommendation"] is None


def test_cpu_can_compare_both_slots_with_structured_output():
    assert max_items("shadow_comparison") >= 10
    assert output_tokens("shadow_comparison") >= 512
    schema = response_schema("shadow_comparison", 10)
    assert schema["properties"]["recommendations"]["maxItems"] == 2


def test_isolated_budget_import_works_when_invoked_as_script(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_isolated_editorial_test.py"
    program = (
        "import runpy, pathlib, sys; "
        "module=runpy.run_path(sys.argv[1]); "
        "root=pathlib.Path(sys.argv[2]); (root/'source').mkdir(); "
        "(root/'sandbox'/'editorial_runs').mkdir(parents=True); "
        "module['_seed_shared_budget'](root/'source',root/'sandbox')"
    )
    subprocess.run([sys.executable, "-I", "-c", program, str(script), str(tmp_path)], check=True)
    assert (tmp_path / "sandbox" / "editorial_runs" / "provider_budget.json").is_file()


def test_preflight_restores_and_checks_without_generation(tmp_path, monkeypatch):
    import scripts.run_isolated_editorial_test as isolated

    calls = []
    monkeypatch.setattr(isolated, "_copy_checkout", lambda *_: None)
    monkeypatch.setattr(isolated, "_seed_shared_budget", lambda *_: None)
    monkeypatch.setattr(isolated, "_manifest", lambda *_: {})

    def run(command, **_):
        calls.append(command[1])
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(isolated, "_run", run)
    report = tmp_path / "report.json"
    assert isolated.run_isolated(date(2027, 3, 12), source_root=tmp_path, dataset="test",
                                 report_path=report, sandbox_path=tmp_path / "sandbox",
                                 preflight_only=True) == 0
    assert len(calls) == 2
    assert calls[0].endswith("archive_semantic_index.py")
    assert calls[1].endswith("verify_editorial_index.py")
    assert '"provider_calls": 0' in report.read_text(encoding="utf-8")
