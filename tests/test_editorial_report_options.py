from datetime import date

from scripts.audit_editorial_day import _comparison_issue
from scripts.summarize_editorial_progress import render_markdown, summarize_progress
from scripts.run_isolated_editorial_test import _copy_checkout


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
