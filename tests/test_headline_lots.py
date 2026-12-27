from datetime import date

import pytest

pytestmark = pytest.mark.usefixtures("mock_editorial_priority")

import editorial_steps as steps
import pregenerator as p
from editorial_runtime import ProviderFailure


DAY = date(2026, 12, 20)


def articles(n):
    return [dict(title=f"Notícia {i}", url=f"https://example.org/{i}", year="2020",
                 source_published_at="2020-12-20", source_profile=f"fonte-{i % 3}") for i in range(n)]


def test_all_headlines_are_ranked_and_every_lot_remains_recoverable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = []

    def prepare(rows, profile, day, *, semantic_all):
        assert semantic_all and day == DAY
        calls.append(len(rows))
        return [dict(row, _semantic_similarity=0.5,
                     _local_editorial_rank={"score": i}) for i, row in enumerate(rows)]

    monkeypatch.setattr(steps, "_prepare_local_candidates", prepare)
    rows = articles(245)
    first, reserve, prepared = steps.plan_headline_lots(rows, "perfil", DAY)
    assert prepared and calls == [245]
    assert len(first) == 12  # Two full lots and one short lot.
    assert {r["url"] for r in first + reserve} == {r["url"] for r in rows}
    assert len(first) + len(reserve) == len(rows)
    assert steps.plan_headline_lots(rows, "perfil", DAY)[0] == first
    assert calls == [245]
    steps.plan_headline_lots(rows, "outro perfil", DAY)
    assert calls == [245, 245]


def test_production_does_not_spend_ai_quota_when_encoder_is_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setattr(steps, "_prepare_local_candidates",
                        lambda rows, *a, **k: [dict(row, _local_editorial_rank={"score": 1}) for row in rows])
    with pytest.raises(ProviderFailure, match="model_unavailable"):
        steps.plan_headline_lots(articles(121), "perfil", DAY)


def test_selection_compares_every_headline_globally_and_keeps_a_recovery_reserve(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(p.nvidia_pool, "has_keys", lambda: True)
    monkeypatch.setattr(steps, "_prepare_local_candidates",
                        lambda rows, *a, **k: [dict(row, _semantic_similarity=0.5,
                                                   _local_editorial_rank={"score": i})
                                              for i, row in enumerate(rows)])
    monkeypatch.setattr(p, "batch_size", lambda name, default, minimum, maximum: default)
    calls = []

    def triage(rows, *args, **kwargs):
        assert kwargs["already_prepared"]
        calls.append([r["url"] for r in rows])
        return [dict(r, _triage_score=5 if r["url"].endswith("/129") else 4,
                     _triage_reason="Factos") for r in rows], []

    monkeypatch.setattr(p, "_triage_all_dated_candidates", triage)
    priority_sizes = []
    priority_urls = []

    def refine_priority(pool, rows, *args, **kwargs):
        priority_sizes.append(len(rows))
        priority_urls.extend(row["url"] for row in rows)
        return rows

    monkeypatch.setattr(steps, "refine_triage_priority", refine_priority)
    monkeypatch.setattr(p, "_analyse_sources",
                        lambda rows, *a: [dict(r, article_url=r["url"], editorial_tier="high") for r in rows
                                          if int(r["url"].rsplit("/", 1)[-1]) < 70])
    monkeypatch.setattr(p, "_red_team_editorial_review", lambda rows, *a, **k: rows)
    monkeypatch.setattr(p, "_distinct_reports", lambda rows: rows)
    monkeypatch.setattr(p, "_choose_global_editorial_candidates", lambda rows, *a: rows[:10])
    monkeypatch.setattr(p, "select_diverse_slot_options", lambda rows, *a: {1: rows[:5], 2: rows[5:10]})
    monkeypatch.setattr(p, "_draft_selected", lambda rows, *a: rows)
    result = p.rank_all_stories_for_day(articles(130), "pt", current_date=DAY)
    assert len(result) == 10
    assert [len(batch) for batch in calls] == [120, 10]
    assert sorted(url for batch in calls for url in batch) == sorted(r["url"] for r in articles(130))
    assert priority_sizes == [100]
    assert "https://example.org/129" in priority_urls
