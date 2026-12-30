import pytest

pytestmark = pytest.mark.usefixtures("mock_editorial_priority")

from datetime import date
import json
import pregenerator as p


def test_global_selection_compares_all_groups_and_caches(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    calls = []

    def respond(prompt, **kwargs):
        assert "regardless of where they happened" in prompt
        assert "A major international story can lead" in prompt
        assert "Reassess the story phase from the documented occurrence" in prompt
        assert "do not let a conflicting" in prompt
        assert "Prefer specific, compelling Portuguese stories" not in prompt
        assert "claramente superiores" not in prompt
        records = json.loads(prompt.rsplit("\n", 1)[-1])
        calls.append(records)
        return json.dumps({"selected": list(range(len(records) - 10, len(records)))})

    monkeypatch.setattr(p.nvidia_pool, "chat_json", respond)
    items = [dict(title=f"Notícia {i}", summary=f"Facto {i}", year="2020") for i in range(25)]
    result = p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt")
    assert len(result) == 10
    assert [len(group) for group in calls] == [20, 15]
    assert p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt") == result
    assert len(calls) == 2


def test_coverage_counts_only_selected_publications_by_original_edition(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    day = date(2026, 12, 21)
    def post(edition, title, status="published"):
        return dict(id=f"pt_{edition}_1", date="2026-12-19", slot=1, lang="pt",
                    status=status, human_choice_confirmed=True, selected_option=1,
                    options=[{"title": "Rejected"}, {"title": title}])
    posts = [post("2026-11-21", "Moved"), post("2026-12-11", "First"), post("2026-12-20", "Last"),
             post("2026-11-20", "Too old"), post("2026-12-21", "Same day"), post("2026-12-22", "Future"),
             post("2026-12-12", "Unpublished", "approved"), post("2026-12-13", "Draft", "pending")]
    history = p.build_selected_history(posts + posts[:1])
    calls = []
    def respond(prompt, **kwargs):
        calls.append(prompt)
        published = json.loads(next(line for line in prompt.splitlines() if line.startswith('[{"post_id"')))
        assert [x["title"] for x in published] == ["Moved", "First", "Last"]
        rows = json.loads(prompt.splitlines()[-1])
        return json.dumps({"items": [dict(idx=r["idx"], matches=[0, 1, 2] if r["idx"] == 0 else [])
                                     for r in rows]})
    monkeypatch.setattr(p.nvidia_pool, "chat_json", respond)
    items = [dict(title=f"Artigo {i}") for i in range(10)]
    assert p._filter_recent_coverage(items, day, "pt", history[:2]) == items
    for _ in range(2):
        assert p._filter_recent_coverage(items, day, "pt", history) == items[1:]
    assert len(calls) == 1


def test_repetition_requires_three_distinct_valid_post_ids(monkeypatch):
    from editorial_runtime import ProviderFailure
    import pytest
    def incomplete(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
        assert stage == "global_coverage"
        for invalid in ([0], [0, 1], [1, 1, 2], [0, 1, 3], [0, True, 2], "012", None):
            assert not valid({"matches": invalid})
        assert valid({"matches": []}) and valid({"matches": [2, 1, 0]})
        return []
    monkeypatch.setattr(p, "decisions", incomplete)
    history = [dict(published=True, date=date(2026, 12, i), slot=1, title=str(i)) for i in (1, 2, 3)]
    with pytest.raises(ProviderFailure, match="invalid_json"):
        p._filter_recent_coverage([{"title": "Artigo"}], date(2026, 12, 21), "pt", history)


def test_repetition_is_checked_after_the_lots_and_replaced_from_reserve(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    day = date(2026, 12, 21)
    history = [dict(published=True, date=date(2026, 12, i), slot=1, title=str(i)) for i in (1, 2, 3)]
    articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                     article_url=f"https://example.org/{i}", editorial_tier="high") for i in range(14)]
    stages = []
    def triage(batch, *args, **kwargs):
        assert not kwargs.get("history_titles")
        stages.append(("triage", len(batch)))
        return [dict(row, _triage_score=4, _triage_reason="Factos") for row in batch], []
    def compare(pool, stage, day, lang, prompt, records, *args, **kwargs):
        stages.append((stage, len(records)))
        return [dict(idx=i, matches=[0, 1, 2] if r["headline"] == "Notícia 0" else [])
                for i, r in enumerate(records)]
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "batch_size", lambda *args: 10)
    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *args: "2020-12-21")
    monkeypatch.setattr(p, "_triage_all_dated_candidates", triage)
    monkeypatch.setattr(p, "_analyse_sources", lambda batch, *a: batch)
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda batch, *a, **k: batch)
    monkeypatch.setattr(p, "_distinct_reports", lambda batch: batch)
    monkeypatch.setattr(p, "decisions", compare)
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda batch, *a: {1: batch[:5], 2: batch[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda batch, *a: batch)
    chosen = p.rank_all_stories_for_day(articles, "pt", current_date=day, selected_history=history)
    assert stages[:2] == [("triage", 10), ("triage", 4)]
    assert stages[-1] == ("global_coverage", 14)
    assert len(chosen) == 10 and all(row["title"] != "Notícia 0" for row in chosen)


def test_url_only_and_unverified_dates_never_reach_triage(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "_source_publication_date_matches",
                        lambda item, day: "" if item.get("wrong_date") else "2020-12-21")

    def unexpected(*args, **kwargs):
        raise AssertionError("Invalid source reached AI")

    monkeypatch.setattr(p, "_triage_all_dated_candidates", unexpected)
    rows = [dict(url="https://example.org/a"),
            dict(title="https://example.org/b", url="https://example.org/b"),
            dict(title="Slug", title_source="url", url="https://example.org/c"),
            dict(title="Outra notícia", wrong_date=True, url="https://example.org/d")]
    assert p.rank_all_stories_for_day(rows, "pt", current_date=date(2026, 12, 21)) == []


def test_all_reserve_waves_keep_scores_and_reused_urls(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    calls, analysed = [], []
    def evaluate(batch, *args, **kwargs):
        calls.extend(x["title"] for x in batch)
        return [dict(x, _triage_score=4, _triage_reason=x["title"]) for x in reversed(batch)], []
    def analyse(batch, *args):
        for row in batch:
            assert row["_triage_reason"] == row["title"]
            analysed.append(row["title"])
        return []
    monkeypatch.setattr(p, "_triage_all_dated_candidates", evaluate)
    monkeypatch.setattr(p, "_analyse_sources", analyse)
    rows = [dict(title=f"Headline {i}", url=f"https://example.org/{i // 2}",
                 year=str(2020 + i % 2), source_published_at=f"{2020 + i % 2}-12-21")
            for i in range(90)]
    p.rank_all_stories_for_day(rows, "pt", current_date=date(2026, 12, 21))
    assert len(calls) == len(analysed) == len(rows)
    assert set(analysed) == set(calls) == {row["title"] for row in rows}
    metrics = json.loads((tmp_path / "temp_pregen/editorial_batches/2026-12-21/selection_metrics.json").read_text())
    assert metrics["verified_sources"] == metrics["externally_triaged"] == len(rows)


def test_high_priority_candidate_outside_initial_shortlist_is_analyzed_before_ten_close(monkeypatch, tmp_path):
    import editorial_steps

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    day = date(2026, 12, 21)
    reserved = "Reserve strong candidate"
    analysed = []
    rows = [
        {"title": f"Headline {i}", "url": f"https://example.org/{i}",
         "article_url": f"https://example.org/{i}", "source_url": f"https://example.org/{i}",
         "year": "2020", "source_published_at": "2020-12-21"}
        for i in range(250)
    ]
    rows[-1]["title"] = reserved

    def triage(batch, *args, **kwargs):
        result = []
        for row in batch:
            priority = (80 if row["title"] == reserved
                        else 90 if int(row["title"].split()[-1]) < 120 else 60)
            result.append(dict(row, _triage_score=5, _triage_reason="Fonte verificada",
                               _editorial_priority_score=priority))
        return result, []

    def refine(_pool, candidates, *_args, **_kwargs):
        return sorted(candidates, key=lambda row: row.get("_editorial_priority_score", 0), reverse=True)

    def analyse(batch, *args):
        analysed.extend(row["title"] for row in batch)
        return [dict(row, editorial_tier="high", audience_interest_score=90,
                     independent_editorial_review={"source_match": True, "current_relevance": True,
                                                   "interest": 90}) for row in batch]

    monkeypatch.setattr(p, "_source_publication_date_matches", lambda *_: "2020-12-21")
    monkeypatch.setattr(p, "_triage_all_dated_candidates", triage)
    monkeypatch.setattr(editorial_steps, "refine_triage_priority", refine)
    monkeypatch.setattr(p, "_analyse_sources", analyse)
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda batch, *a, **k: batch)
    monkeypatch.setattr(p, "_distinct_reports", lambda batch: batch)
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda batch, *a: batch[:10])
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda batch, *a: {1: batch[:5], 2: batch[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda batch, *a: batch)
    monkeypatch.setattr(p, "repair_selected_metadata", lambda *a: True)

    chosen = p.rank_all_stories_for_day(rows, "pt", current_date=day)
    assert len(chosen) == 10
    assert reserved in analysed


def test_partial_triage_cannot_silently_complete(monkeypatch, tmp_path):
    import pytest
    from editorial_runtime import ProviderFailure
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(p, "_triage_all_dated_candidates", lambda batch, *a, **k: ([], []))
    row = dict(title="Verified headline", url="https://example.org/news",
               year="2020", source_published_at="2020-12-21")
    with pytest.raises(ProviderFailure, match="invalid_json"):
        p.rank_all_stories_for_day([row], "pt", current_date=date(2026, 12, 21))


def test_global_selection_invalid_indices_are_recoverable(monkeypatch, tmp_path):
    import pytest
    from editorial_runtime import ProviderFailure
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    monkeypatch.setattr(p.nvidia_pool, "chat_json", lambda *a, **k: json.dumps({"selected": [0]*10}))
    with pytest.raises(ProviderFailure, match="invalid_json"):
        p._choose_global_editorial_candidates([{"title": str(i)} for i in range(11)], date(2026,12,21), "pt")


def test_global_selection_uses_verified_scores_if_model_returns_invalid_json(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    calls = []
    def invalid(*args, **kwargs):
        calls.append(1)
        return '{"selected":[0,0]}'
    monkeypatch.setattr(p.nvidia_pool, "chat_json", invalid)
    items = [dict(title=f"Notícia {i}", year=str(2000 + i), category="SOCIEDADE",
                  editorial_tier="high", audience_interest_score=60 + i,
                  independent_editorial_review=dict(source_match=True, current_relevance=True, interest=60 + i))
             for i in range(11)]
    chosen = p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt")
    assert len(chosen) == 10 and items[0] not in chosen
    assert len(calls) == 1
    assert p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt") == chosen
    assert len(calls) == 2


def test_production_global_selection_waits_for_a_model_after_provider_failure(monkeypatch, tmp_path):
    import pytest
    import editorial_runtime
    from editorial_runtime import ProviderFailure

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_RUNTIME_ENABLED", "1")
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)

    class UnavailableRuntime:
        def request(self, *args, **kwargs):
            raise ProviderFailure("daily_quota")

    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda _day: UnavailableRuntime())
    items = [dict(title=f"Notícia {i}", year=str(2000 + i), category="SOCIEDADE",
                  editorial_tier="high", audience_interest_score=60 + i,
                  independent_editorial_review=dict(source_match=True, current_relevance=True, interest=60 + i))
             for i in range(11)]
    with pytest.raises(ProviderFailure, match="daily_quota"):
        p._choose_global_editorial_candidates(items, date(2026, 12, 21), "pt")
