import pytest

pytestmark = pytest.mark.usefixtures("mock_editorial_priority")

from datetime import date
from unittest.mock import patch
from types import SimpleNamespace
import json

import requests

import post_templates
import pregenerator as p
import editorial_runtime as runtime
from editorial_copy_rules import has_relative_time, specific_headline
from editorial_steps import decisions


def test_historical_copy_rejects_relative_dates_and_unspecified_reactions():
    assert has_relative_time("A medida começa no próximo ano")
    assert has_relative_time("A decisão foi anunciada no mês seguinte")
    assert has_relative_time("O balanço refere-se à última semana")
    assert has_relative_time("A medida entrou em vigor nos últimos dias")
    assert not has_relative_time("A decisão foi tomada pelo último presidente")
    assert not has_relative_time("A medida foi anunciada em 2022")
    assert not specific_headline("A primeira reação da instituição às buscas")
    assert specific_headline("A instituição suspendeu três contratos")
    assert not p._is_valid_option_title("A medida começa no próximo ano")


def test_image_search_does_not_repeat_unreachable_host():
    post_templates._SEARCH_COOLDOWN.clear()
    try:
        with patch.object(post_templates.requests, "get", side_effect=requests.ConnectionError("unreachable")) as get:
            assert post_templates._search_get("https://example.org/search") is None
            assert post_templates._search_get("https://example.org/other") is None
        assert get.call_count == 1
    finally:
        post_templates._SEARCH_COOLDOWN.clear()


def test_archive_reserve_requires_verified_independent_interest_and_excludes_selected():
    edition = date(2026, 12, 17)
    option = {
        "title": "Parlamento aprova reforço do apoio às escolas",
        "summary": "O Parlamento aprovou um reforço do apoio às escolas.",
        "year": "2022", "source_news_date": "2022-12-17", "source_news_date_verified": True,
        "source_date_evidence": "publisher metadata", "article_url": "https://example.org/news",
        "category": "EDUCAÇÃO", "editorial_tier": "high", "audience_scope": "portugal",
        "audience_interest_score": 90,
        "independent_editorial_review": {"edition": str(edition), "source_match": True,
            "current_relevance": True, "interest": 90, "reason": "Apoio nacional às escolas."},
    }
    rows = p._archive_suggestion_reserves([option], [], edition, "pt")
    assert len(rows) == 1 and rows[0]["suggestion_type"] == "archive"
    assert rows[0]["source_news_date"] == "2022-12-17"
    assert not p._archive_suggestion_reserves([option], [option], edition, "pt")
    assert not p._archive_suggestion_reserves([dict(option, source_news_date_verified=False)], [], edition, "pt")
    assert not p._archive_suggestion_reserves([dict(option, source_news_date="2022-12-18")], [], edition, "pt")


def test_archive_reserve_fills_only_after_context_and_anniversaries():
    context = [{"title": "Ligação verificada", "suggestion_type": "contextual"}]
    anniversary = [{"title": "Efeméride verificada", "suggestion_type": "anniversary"}]
    archive = [{"title": "Notícia arquivada", "suggestion_type": "archive"}]
    with patch.object(p, "generate_archive_contextual_suggestions", return_value=context), \
            patch.object(p, "generate_external_day_suggestions", return_value=anniversary):
        assert p.generate_day_suggestions(date(2026, 12, 17), "pt", [], archive) == context + anniversary + archive


def test_optional_anniversary_research_is_bounded_when_reserves_are_available():
    archive = [{"title": f"Reserva {i}", "suggestion_type": "archive"} for i in range(3)]
    with patch.object(p, "generate_archive_contextual_suggestions", return_value=[]), \
            patch.object(p, "generate_external_day_suggestions", return_value=[]) as anniversaries:
        assert p.generate_day_suggestions(date(2026, 12, 17), "pt", [], archive) == archive
    assert anniversaries.call_args.kwargs["max_audits"] == 6


def test_used_titles_ignore_unsaved_and_same_edition(monkeypatch):
    posts = [{"lang": "pt", "date": "2026-12-16", "external_suggestions": [{"title": "Anterior"}]},
             {"lang": "pt", "date": "2026-12-17", "external_suggestions": [{"title": "Atual"}]}]
    monkeypatch.setattr(p, "load_json", lambda *args: posts)
    assert p._load_used_external_titles("pt", date(2026, 12, 17)) == ["Anterior"]


def test_decisions_resume_in_small_batches_for_cpu(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_RUNTIME_ENABLED", "1")
    calls = []
    runner = SimpleNamespace(state={"events": []}, cache_counts=lambda *args: None)
    def request(stage, prompt, *args, **kwargs):
        rows = json.loads(prompt.rsplit("\n", 1)[-1])
        calls.append(len(rows))
        if len(rows) > 1:
            raise runtime.ProviderFailure("split_required")
        runner.state["events"].append({"model": "cloudflare:@cf/openai/gpt-oss-20b"})
        return '{"items":[{"idx":0,"ok":true}]}'
    runner.request = request
    monkeypatch.setattr(runtime, "get_runtime", lambda *args: runner)
    rows = decisions(None, "analysis", date(2026, 12, 17), "pt", "Review",
                     [{"title": str(i)} for i in range(4)], lambda row: row.get("ok") is True, 4)
    assert len(rows) == 4 and calls == [4, 2, 1, 1, 2, 1, 1]


def test_selection_continues_to_find_a_reviewed_suggestion_reserve(monkeypatch):
    day = date(2026, 12, 17)
    articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                     article_url=f"https://example.org/{i}", audience_interest_score=90,
                     editorial_tier="high", _triage_score=4) for i in range(11)]
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "batch_size", lambda *args: 10)
    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *args: "2020-12-17")
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "_triage_all_dated_candidates", lambda batch, *a, **k: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], []))
    monkeypatch.setattr(p, "_analyse_sources", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda batch, *a, **k: batch)
    monkeypatch.setattr(p, "_distinct_reports", lambda batch: batch)
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda batch, *a: {1: batch[:5], 2: batch[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_archive_suggestion_reserves",
                        lambda batch, chosen, *a: [{"title": "Reserva"}] if len(batch) > len(chosen) else [])
    reserve = []
    chosen = p.rank_all_stories_for_day(articles, "pt", current_date=day, suggestion_reserve=reserve)
    assert len(chosen) == 10 and reserve == [{"title": "Reserva"}]


def test_selection_continues_until_three_reviewed_reserves_or_archive_exhaustion(monkeypatch):
    articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                     article_url=f"https://example.org/{i}", audience_interest_score=90,
                     editorial_tier="high", _triage_score=4) for i in range(14)]
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "batch_size", lambda *args: 10)
    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *args: "2020-12-17")
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "_triage_all_dated_candidates", lambda batch, *a, **k: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], []))
    monkeypatch.setattr(p, "_analyse_sources", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda batch, *a, **k: batch)
    monkeypatch.setattr(p, "_distinct_reports", lambda batch: batch)
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda batch, *a: {1: batch[:5], 2: batch[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_archive_suggestion_reserves",
                        lambda batch, chosen, *a: [{"title": item["title"]} for item in batch
                                                  if item["article_url"] not in {x["article_url"] for x in chosen}][:3])
    reserve = []
    chosen = p.rank_all_stories_for_day(articles, "pt", current_date=date(2026, 12, 17), suggestion_reserve=reserve)
    assert len(chosen) == 10 and len(reserve) == 3


def test_contextual_suggestions_avoid_unnecessary_archive_scans(monkeypatch):
    articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                     article_url=f"https://example.org/{i}", audience_interest_score=90,
                     editorial_tier="high", _triage_score=4) for i in range(10)]
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "batch_size", lambda *args: 10)
    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *args: "2020-12-17")
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "_triage_all_dated_candidates", lambda batch, *a, **k: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], []))
    monkeypatch.setattr(p, "_analyse_sources", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda batch, *a, **k: batch)
    monkeypatch.setattr(p, "_distinct_reports", lambda batch: batch)
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda batch, *a: {1: batch[:5], 2: batch[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_archive_suggestion_reserves", lambda *a: [])
    suggestions = [{"title": f"Contexto diferente {i}"} for i in range(3)]
    monkeypatch.setattr(p, "generate_day_suggestions", lambda *a: suggestions)

    def unexpected_discovery():
        yield []

    results = []
    chosen = p.rank_all_stories_for_day(articles, "pt", current_date=date(2026, 12, 17),
                                       discovery_batches=unexpected_discovery(),
                                       suggestion_reserve=[], suggestion_results=results)
    assert len(chosen) == 10 and results == suggestions


def test_disputed_stories_are_reconsidered_before_scanning_the_whole_archive(monkeypatch):
    articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                     article_url=f"https://example.org/{i}", audience_interest_score=85,
                     _triage_score=4) for i in range(30)]
    analysed, reconsidered_after = [], []
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "batch_size", lambda *args: 10)
    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *args: "2020-12-19")
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "_triage_all_dated_candidates", lambda batch, *a, **k: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], []))
    def analyse(batch, *args):
        analysed.extend(batch)
        return batch
    def review(batch, *args, reconsider=False, exclusion_counts=None):
        if reconsider:
            reconsidered_after.append(len(analysed))
        return []
    monkeypatch.setattr(p, "_analyse_sources", analyse)
    monkeypatch.setattr(p, "_red_team_editorial_review", review)
    assert p.rank_all_stories_for_day(articles, "pt", current_date=date(2026, 12, 19)) == []
    assert reconsidered_after
