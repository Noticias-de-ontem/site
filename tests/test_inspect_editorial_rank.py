import gzip
import json
from datetime import date
from pathlib import Path

import editorial_steps
import pregenerator
from scripts.inspect_editorial_rank import inspect_rank


def test_inspector_uses_production_priority_order_and_cached_triage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_DIAGNOSTIC_CACHE_ONLY", "1")
    day = date(2027, 3, 12)
    monkeypatch.setattr(pregenerator, "discovery_snapshot_identity", lambda *args: "snapshot")
    rows = [dict(title="Uma decisão importante", url="https://example.org/a", year="2020",
                 source_published_at="2020-03-12"),
            dict(title="Outro acontecimento", url="https://example.org/b", year="2020",
                 source_published_at="2020-03-12")]
    snapshot = Path("temp_pregen/editorial_discovery") / day.isoformat() / f"{day}-snapshot.json.gz"
    snapshot.parent.mkdir(parents=True)
    with gzip.open(snapshot, "wt", encoding="utf-8") as handle:
        json.dump({"rows": rows}, handle)

    monkeypatch.setattr(editorial_steps, "plan_headline_lots", lambda items, *args: (items, [], True))

    def cached_triage(items, *args, **kwargs):
        assert kwargs["already_prepared"]
        return [dict(row, _triage_score=5 if row["url"].endswith("a") else 3,
                     _triage_reason="Decisão") for row in items], []

    monkeypatch.setattr(pregenerator, "_triage_all_dated_candidates", cached_triage)
    def cached_priority(pool, candidates, lang, target_date, profile, *, evidence_fn):
        for item in candidates:
            item["_editorial_priority_score"] = 60 if item["url"].endswith("a") else 95
        return sorted(candidates, key=lambda item: -item["_editorial_priority_score"])

    monkeypatch.setattr(editorial_steps, "refine_triage_priority", cached_priority)
    result = inspect_rank(day, "acontecimento")
    assert result["provider_calls"] == 0
    assert result["matches"][0]["rank"] == 1
    assert result["matches"][0]["source_date"] == "2020-03-12"
    assert result["matches"][0]["priority_score"] == 95
    assert result["matches"][0]["selected_for_deep_analysis"] is True
