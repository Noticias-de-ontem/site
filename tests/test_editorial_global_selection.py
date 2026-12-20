from datetime import date
import json
import pregenerator as p


def test_global_selection_compares_all_groups_and_caches(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    calls = []

    def respond(prompt, **kwargs):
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
