import json
import os
from datetime import date
from unittest.mock import patch

import pregenerator as p


def test_source_provenance_keeps_urls_and_capture_origin():
    source = {
        "canonical_url": "https://example.org/story",
        "url": "https://example.org/story?utm_source=archive",
        "source_url": "https://arquivo.pt/wayback/20200312120000/https://example.org/story",
        "archive_capture_at": "20200312120000",
        "source_file": "2020/03-12.cdxj",
        "byte_offset": "41",
        "digest": "abc123",
        "source_origin": "arquivo.pt",
    }

    payload = p._source_provenance_record(source)

    assert payload["canonical_url"] == source["canonical_url"]
    assert payload["source_url"] == source["source_url"]
    assert payload["archive_capture_at"] == source["archive_capture_at"]
    assert payload["source_file"] == source["source_file"]
    assert payload["byte_offset"] == 41
    assert set(payload["urls"]) == {
        source["canonical_url"], source["url"], source["source_url"],
    }


def test_duplicate_capture_is_triaged_once_and_attached_to_representative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = date(2026, 12, 11)

    def article(index, *, duplicate=False):
        title = "Governo suspende aulas presenciais em todo o país" if duplicate else f"Acontecimento verificado {index}"
        return {
            "source_published_at": "2020-12-11", "year": "2020", "title": title,
            "summary": f"Facto documentado {index}",
            "url": f"https://example.org/story-{index}",
            "article_url": f"https://example.org/story-{index}",
            "source_url": f"https://arquivo.pt/wayback/20201211120000/https://example.org/story-{index}",
            "archive_capture_at": "20201211120000",
            "source_file": f"2020/12-11-{index}.cdxj", "byte_offset": index,
        }

    rows = [article(index) for index in range(10)]
    rows[0] = article(0, duplicate=True)
    rows.append(article(11, duplicate=True))
    triaged = []

    def triage_batch(batch, *_args, **_kwargs):
        triaged.extend(batch)
        return [dict(row, _triage_score=4, _triage_reason="Fonte verificada") for row in batch], []

    with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
            patch.object(p, "_triage_all_dated_candidates", side_effect=triage_batch), \
            patch("editorial_steps.refine_triage_priority", side_effect=lambda _pool, batch, *_args, **_kwargs: batch), \
            patch.object(p, "_analyse_sources", side_effect=lambda batch, *args: batch), \
                patch.object(p, "_red_team_editorial_review", side_effect=lambda batch, *args, **_kwargs: batch), \
            patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda batch, *args: batch[:10]), \
            patch.object(p, "select_diverse_slot_options", side_effect=lambda items, *args: {1: items[:5], 2: items[5:10]}), \
            patch.object(p, "_draft_selected", side_effect=lambda batch, *args: batch):
        result = p.rank_all_stories_for_day(rows, "pt", current_date=target)

    assert len(triaged) == 10
    representative = next(item for item in triaged if item["title"].startswith("Governo"))
    assert len(representative["related_sources"]) == 2
    assert {item["archive_capture_at"] for item in representative["related_sources"]} == {"20201211120000"}
    metrics = json.loads((tmp_path / "temp_pregen/editorial_batches/2026-12-11/selection_metrics.json").read_text())
    assert metrics["verified_sources"] == 10
    assert metrics["discovered_records"] == 11
    assert metrics["duplicate_copies"] == 1
    assert metrics["duplicate_groups"] == 1
