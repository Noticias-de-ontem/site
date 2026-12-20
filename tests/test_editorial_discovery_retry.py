from datetime import date
from pathlib import Path

import pytest

import pregenerator as p
from scripts import run_editorial_attempt as attempt
from scripts.generate_editorial_day import can_reuse_discovery


DAY = date(2026, 12, 21)


def test_snapshot_is_private_to_one_attempt(monkeypatch):
    seen = []

    def run(day, *, wave_runner, regenerate_pending):
        directory = Path(wave_runner.keywords["discovery_dir"])
        assert directory.is_dir() and not list(directory.iterdir())
        (directory / "previous.json").write_text("[]")
        seen.append(directory)
        return 75

    monkeypatch.setattr(attempt, "run_attempt", run)
    for _ in range(2):
        assert attempt.main(["--date", str(DAY)]) == 75
        assert not seen[-1].exists()


def test_only_provider_retries_reuse_discovery():
    state = dict(date=str(DAY), status="recovery_pending", error="temporary")
    for kind in ("temporary", "rate_limit", "budget_exhausted", "model_unavailable", "invalid_json", "daily_quota"):
        assert can_reuse_discovery(dict(state, error=kind), DAY)
    for kind in ("deadline", "insufficient_verified_candidates", "quality_audit_failed"):
        assert not can_reuse_discovery(dict(state, error=kind), DAY)
    assert not can_reuse_discovery(dict(state, archive_retry=True), DAY)
    assert not can_reuse_discovery(dict(state, status="in_progress"), DAY)
    assert not can_reuse_discovery(state, DAY.replace(day=22))


def test_reuse_all_batches_and_check_dates_again(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode):
        calls.append(day)
        for i in range(3):
            yield [dict(title=f"Notícia {i}", year="2001", source_published_at=f"2001-12-{19+i}")]

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)

    def collect(day=DAY):
        return [row for batch in p._edition_batches(day, "pt", "arquivo-first") for row in batch]

    initial = collect()
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    cached = collect()
    assert cached == initial and calls == [DAY]
    assert [row["title"] for row in cached if p._source_publication_date_matches(row, DAY)] == ["Notícia 2"]
    next(tmp_path.glob("*.gz")).write_bytes(b"damaged")
    assert collect() == initial and len(calls) == 2
    collect(DAY.replace(day=22))
    assert calls[-1].day == 22
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    collect()
    assert len(calls) == 4


def test_interrupted_search_never_replaces_discovery_with_partial_results(tmp_path, monkeypatch):
    def interrupted(*args):
        yield [{"title": "Primeiro lote"}]
        raise RuntimeError("archive error")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setattr(p, "_discover_edition_batches", interrupted)
    with pytest.raises(RuntimeError, match="archive error"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))
    assert not list(tmp_path.iterdir())
