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
                      "comparison_algorithm_version": "comparative-selection-v2", "selected_option": 0,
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


def test_missing_recommendation_retry_compares_all_pending_slots(monkeypatch):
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
             "edition": target.isoformat(), "comparison_algorithm_version": "comparative-selection-v2",
             "selected_option": 0, "title": "Slot 2", "article_url": "https://example.org/2",
             "reason": "Razão editorial", "factual_justification": "Facto documentado",
         }},
    ]
    seen = []

    def compare(slot_options, current_date, lang):
        seen.append(sorted(slot_options))
        return {
            slot: {"edition": current_date.isoformat(),
                   "comparison_algorithm_version": "comparative-selection-v2",
                   "selected_option": 0, "title": options[0]["title"],
                   "article_url": options[0]["article_url"],
                   "reason": "Razão editorial", "factual_justification": "Facto documentado"}
            for slot, options in slot_options.items()
        }

    monkeypatch.setattr(p, "compare_shadow_recommendations", compare)
    assert p.retry_pending_shadow_recommendations(posts, target)
    assert seen == [[1, 2]]
    assert posts[0]["shadow_recommendation"]["title"] == "Slot 1"
    assert posts[1]["shadow_recommendation"]["title"] == "Slot 2"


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
