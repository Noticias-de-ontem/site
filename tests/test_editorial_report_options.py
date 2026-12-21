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
