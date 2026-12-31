from datetime import date
import json
from pathlib import Path
import subprocess

import pytest

import pregenerator as p
from scripts import run_editorial_attempt as attempt
from scripts import run_isolated_editorial_test as isolated_test
from scripts.generate_editorial_day import can_reuse_discovery


DAY = date(2026, 12, 21)


def test_isolated_generation_stops_when_recovery_state_is_not_pending(monkeypatch, tmp_path):
    calls = []

    def run(command, *, cwd, env):
        calls.append((command, cwd, env))
        return subprocess.CompletedProcess(command, 75, "pending", "")

    monkeypatch.setattr(isolated_test, "_run", run)
    result, attempts, waits = isolated_test._run_generation_until_ready(
        ["generate"], cwd=tmp_path, env={"TEST": "1"}, state_path=tmp_path / "state.json",
    )

    assert result.returncode == 75
    assert attempts == 1 and waits == []
    assert len(calls) == 1


def test_snapshot_directory_is_durable_between_attempts(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(attempt, "ROOT", tmp_path)

    def run(day, *, wave_runner, regenerate_pending):
        directory = Path(wave_runner.keywords["discovery_dir"])
        assert directory == tmp_path / "temp_pregen" / "editorial_discovery" / str(DAY)
        if seen:
            assert (directory / "previous.json").is_file()
            assert not (directory / "abandoned.json.gz.tmp").exists()
        else:
            assert directory.is_dir() and not list(directory.iterdir())
        (directory / "previous.json").write_text("[]")
        (directory / "abandoned.json.gz.tmp").write_text("partial")
        seen.append(directory)
        return 75

    monkeypatch.setattr(attempt, "run_attempt", run)
    for _ in range(2):
        assert attempt.main(["--date", str(DAY)]) == 75
        assert seen[-1].exists()
    assert seen[0] == seen[1]


def test_only_provider_retries_reuse_discovery():
    state = dict(date=str(DAY), status="recovery_pending", error="temporary")
    for kind in ("temporary", "rate_limit", "budget_exhausted", "model_unavailable", "invalid_json", "daily_quota", "deadline"):
        assert can_reuse_discovery(dict(state, error=kind), DAY)
    for kind in ("insufficient_verified_candidates", "quality_audit_failed"):
        assert not can_reuse_discovery(dict(state, error=kind), DAY)
    assert not can_reuse_discovery(dict(state, archive_retry=True), DAY)
    assert not can_reuse_discovery(dict(state, status="in_progress"), DAY)
    assert not can_reuse_discovery(state, DAY.replace(day=22))


def test_failed_shadow_comparison_can_reuse_validated_discovery():
    state = dict(date=str(DAY), status="attention_required", error="quality_audit_failed",
                 stage="shadow_comparison")
    assert can_reuse_discovery(state, DAY)
    assert can_reuse_discovery(dict(state, status="recovery_pending"), DAY)
    assert not can_reuse_discovery(dict(state, stage="analysis"), DAY)
    assert not can_reuse_discovery(dict(state, archive_retry=True), DAY)
    assert not can_reuse_discovery(state, DAY.replace(day=22))


def test_incomplete_archive_scan_is_recoverable_but_not_reusable():
    state = dict(date=str(DAY), status="recovery_pending", error="archive_scan_incomplete")
    assert not can_reuse_discovery(state, DAY)
    assert not can_reuse_discovery(dict(state, archive_retry=True), DAY)


def test_reuse_all_batches_and_check_dates_again(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        for i in range(3):
            yield [dict(title=f"Notícia {i}", year="2001", source_published_at=f"2001-12-{19+i}")]
        if replay_completion is not None:
            replay_completion.update(complete=True, stop_reason="")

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


def test_snapshot_identity_change_invalidates_cached_discovery(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        yield [{"title": f"version-{len(calls)}", "year": "2001",
                "source_published_at": f"2001-12-{19 + len(calls)}"}]
        if replay_completion is not None:
            replay_completion.update(complete=True, stop_reason="")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    monkeypatch.setenv("ARQUIVO_DISCOVERY_ARCHIVE_ID", "archive-a")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)
    first = [row for batch in p._edition_batches(DAY, "pt", "arquivo-first") for row in batch]
    snapshot = next(tmp_path.glob("*.json.gz"))
    assert DAY.isoformat() in snapshot.name
    assert len(snapshot.name.removesuffix(".json.gz").split("-")[-1]) == 64

    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    assert [row for batch in p._edition_batches(DAY, "pt", "arquivo-first") for row in batch] == first
    assert len(calls) == 1

    monkeypatch.setenv("ARQUIVO_DISCOVERY_ARCHIVE_ID", "archive-b")
    changed = [row for batch in p._edition_batches(DAY, "pt", "arquivo-first") for row in batch]
    assert changed[0]["title"] == "version-2"
    assert len(calls) == 2
    assert len(list(tmp_path.glob("*.json.gz"))) == 1


def test_snapshot_requires_completed_metadata(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        yield [{"title": "fresh", "year": "2001", "source_published_at": "2001-12-21"}]
        if replay_completion is not None:
            replay_completion.update(complete=True, stop_reason="")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)
    list(p._edition_batches(DAY, "pt", "arquivo-first"))
    path = next(tmp_path.glob("*.json.gz"))
    import gzip
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write('{"schema":3,"completed":false,"edition":"2026-12-21","rows":[]}')
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    rows = [row for batch in p._edition_batches(DAY, "pt", "arquivo-first") for row in batch]
    assert rows[0]["title"] == "fresh"
    assert len(calls) == 2


def test_partial_archive_discovery_is_saved_but_never_reused(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        yield [{"title": f"partial-{len(calls)}", "year": "2001",
                "source_published_at": "2001-12-21"}]
        if replay_completion is not None:
            replay_completion.update(complete=False, stop_reason="time limit")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)
    from editorial_runtime import ProviderFailure
    with pytest.raises(ProviderFailure, match="archive_scan_incomplete"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))
    path = next(tmp_path.glob("*.json.gz"))
    import gzip
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        snapshot = __import__("json").load(handle)
    assert snapshot["completed"] is False
    assert snapshot["stop_reason"] == "time limit"

    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    with pytest.raises(ProviderFailure, match="archive_scan_incomplete"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))
    assert len(calls) == 2


def test_interrupted_search_never_replaces_discovery_with_partial_results(tmp_path, monkeypatch):
    def interrupted(*args, **kwargs):
        yield [{"title": "Primeiro lote"}]
        raise RuntimeError("archive error")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setattr(p, "_discover_edition_batches", interrupted)
    with pytest.raises(RuntimeError, match="archive error"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))
    assert not list(tmp_path.iterdir())


def test_isolated_interrupted_search_saves_partial_but_rescans_before_completion(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        yield [{"title": f"verified-{len(calls)}", "source_published_at": "2026-12-21"}]
        if len(calls) == 1:
            raise RuntimeError("archive error")
        replay_completion.update(complete=True, stop_reason="")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "0")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)
    with pytest.raises(RuntimeError, match="archive error"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))

    partial_path = next(tmp_path.glob("*.partial-*.json.gz"))
    import gzip
    with gzip.open(partial_path, "rt", encoding="utf-8") as handle:
        partial = json.load(handle)
    assert partial["partial"] is True and partial["completed"] is False
    assert [row["title"] for row in partial["rows"]] == ["verified-1"]

    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    fresh = [row for batch in p._edition_batches(DAY, "pt", "arquivo-first") for row in batch]
    assert [row["title"] for row in fresh] == ["verified-1", "verified-2"]
    assert len(calls) == 2
    assert not list(tmp_path.glob("*.partial-*.json.gz"))


def test_isolated_discovery_checkpoints_each_batch_before_yield(tmp_path, monkeypatch):
    def discover(day, lang, mode, *, replay_completion=None):
        yield [{"title": "Lote 1"}]
        yield [{"title": "Lote 2"}]
        raise RuntimeError("archive error")

    discovery_dir = tmp_path / "temp_pregen" / "editorial_discovery" / DAY.isoformat()
    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(discovery_dir))
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    monkeypatch.setenv("GITHUB_RUN_ID", "456789")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)

    with pytest.raises(RuntimeError, match="archive error"):
        list(p._edition_batches(DAY, "pt", "arquivo-first"))

    shards = sorted(discovery_dir.glob("*.partial-456789-2-*.json.gz"))
    assert len(shards) == 2
    from scripts.check_editorial_discovery_cache import check_partial_snapshot
    checked = check_partial_snapshot(
        tmp_path, DAY, p.discovery_snapshot_identity(DAY, "pt", "arquivo-first"),
        p.DISCOVERY_SNAPSHOT_SCHEMA)
    assert checked["valid"] is True
    assert checked["completed"] is False
    assert checked["rows"] == 2
    assert checked["files"] == 2


def test_partial_checkpoint_from_previous_identity_is_kept_and_reused(tmp_path, monkeypatch):
    import gzip

    discovery_dir = tmp_path / "temp_pregen" / "editorial_discovery" / DAY.isoformat()
    discovery_dir.mkdir(parents=True)
    old_identity = "older-discovery-identity"
    path = discovery_dir / f"{DAY.isoformat()}-{old_identity}.partial-17-1-old-scan-000001.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({
            "schema": p.DISCOVERY_SNAPSHOT_SCHEMA,
            "completed": False,
            "partial": True,
            "edition": DAY.isoformat(),
            "lang": "pt",
            "mode": "arquivo-first",
            "identity": old_identity,
            "run_id": "17",
            "run_attempt": "1",
            "rows": [{"title": "Registo confirmado anteriormente"}],
        }, handle)

    from scripts.check_editorial_discovery_cache import check_partial_snapshot
    checked = check_partial_snapshot(
        tmp_path, DAY, p.discovery_snapshot_identity(DAY, "pt", "arquivo-first"),
        p.DISCOVERY_SNAPSHOT_SCHEMA)
    assert checked["valid"] is True
    assert checked["rows"] == 1

    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(day)
        yield [{"title": "Registo novo"}]
        replay_completion.update(complete=True, stop_reason="")

    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(discovery_dir))
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    monkeypatch.setenv("EDITORIAL_REUSE_DISCOVERY", "1")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)
    batches = list(p._edition_batches(DAY, "pt", "arquivo-first"))
    titles = [row["title"] for batch in batches for row in batch]
    assert titles == ["Registo confirmado anteriormente", "Registo novo"]
    assert calls == [DAY]


def test_internal_discovery_retry_does_not_overwrite_prior_partial_shards(tmp_path, monkeypatch):
    calls = []

    def discover(day, lang, mode, *, replay_completion=None):
        calls.append(len(calls) + 1)
        yield [{"title": f"scan-{calls[-1]}"}]
        raise RuntimeError("archive error")

    discovery_dir = tmp_path / "temp_pregen" / "editorial_discovery" / DAY.isoformat()
    monkeypatch.setenv("EDITORIAL_DISCOVERY_DIR", str(discovery_dir))
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    monkeypatch.setenv("GITHUB_RUN_ID", "456789")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setattr(p, "_discover_edition_batches", discover)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="archive error"):
            list(p._edition_batches(DAY, "pt", "arquivo-first"))

    shards = sorted(discovery_dir.glob("*.partial-456789-2-*.json.gz"))
    assert len(shards) == 2
    import gzip
    titles = []
    for shard in shards:
        with gzip.open(shard, "rt", encoding="utf-8") as handle:
            titles.extend(row["title"] for row in json.load(handle)["rows"])
    assert titles == ["scan-1", "scan-2"]


def test_isolated_restore_preserves_valid_partial_checkpoint(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    day_dir = sandbox / "temp_pregen" / "editorial_discovery" / DAY.isoformat()
    day_dir.mkdir(parents=True)
    partial = day_dir / "partial.json.gz"
    partial.write_bytes(b"valid partial fixture")
    state = sandbox / "editorial_runs" / f"{DAY.isoformat()}.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"status":"recovery_pending"}', encoding="utf-8")
    payload = {"partial_snapshot": {"valid": True, "rows": 9}}
    monkeypatch.setattr(
        isolated_test, "_run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, json.dumps(payload), ""),
    )

    check, discarded = isolated_test._validate_discovery_cache(
        sandbox, DAY, {}, "requested-key", "matched-key")

    assert check.returncode == 1 and discarded is True
    assert partial.read_bytes() == b"valid partial fixture"
    assert not state.exists()


def test_isolated_checkout_keeps_restored_discovery_and_target_state(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    (source / "pending_posts.json").write_text("[]", encoding="utf-8")
    (source / "temp_pregen").mkdir()
    (source / "temp_pregen" / "source-only").write_text("old", encoding="utf-8")
    (destination / "temp_pregen" / "editorial_discovery" / str(DAY)).mkdir(parents=True)
    restored = destination / "temp_pregen" / "editorial_discovery" / str(DAY) / "snapshot.json.gz"
    restored.write_text("restored", encoding="utf-8")
    (destination / "editorial_runs").mkdir(parents=True)
    state = destination / "editorial_runs" / f"{DAY.isoformat()}.json"
    state.write_text('{"status":"recovery_pending"}', encoding="utf-8")

    isolated_test._copy_checkout(source, destination)

    assert restored.read_text(encoding="utf-8") == "restored"
    assert state.read_text(encoding="utf-8") == '{"status":"recovery_pending"}'
    assert not (destination / "temp_pregen" / "source-only").exists()


def test_invalid_automatic_discovery_cache_is_discarded_for_clean_retry(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    discovery = sandbox / "temp_pregen" / "editorial_discovery" / "2027-03-12"
    discovery.mkdir(parents=True)
    (discovery / "partial.json.gz").write_bytes(b"partial")
    state = sandbox / "editorial_runs" / "2027-03-12.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"status":"in_progress"}', encoding="utf-8")
    monkeypatch.setattr(
        isolated_test,
        "_run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "invalid snapshot"),
    )

    check, discarded = isolated_test._validate_discovery_cache(
        sandbox, date(2027, 3, 12), {}, "", "stale-default-key"
    )

    assert check is not None and check.returncode == 1
    assert discarded is True
    assert not discovery.exists()
    assert not state.exists()


def test_invalid_explicit_discovery_cache_is_discarded_for_clean_retry(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox"
    discovery = sandbox / "temp_pregen" / "editorial_discovery" / "2027-03-12"
    discovery.mkdir(parents=True)
    (discovery / "partial.json.gz").write_bytes(b"partial")
    monkeypatch.setattr(
        isolated_test,
        "_run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "invalid snapshot"),
    )

    check, discarded = isolated_test._validate_discovery_cache(
        sandbox, date(2027, 3, 12), {}, "requested-key", "requested-key"
    )

    assert check is not None and check.returncode == 1
    assert discarded is True
    assert not discovery.exists()


def test_missing_explicit_discovery_cache_falls_back_to_fresh_discovery(tmp_path):
    check, discarded = isolated_test._validate_discovery_cache(
        tmp_path, date(2027, 3, 12), {}, "requested-key", ""
    )

    assert check is None
    assert discarded is False


def test_invalid_explicit_discovery_cache_does_not_fail_isolated_preflight(tmp_path, monkeypatch):
    import json

    source = tmp_path / "source"
    sandbox = tmp_path / "sandbox"
    source.mkdir()
    discovery = sandbox / "temp_pregen" / "editorial_discovery" / "2027-03-12"
    discovery.mkdir(parents=True)
    (discovery / "partial.json.gz").write_bytes(b"partial")
    calls = []

    def run(command, *, cwd, env, capture_stdout=False):
        calls.append(command)
        if any("check_editorial_discovery_cache.py" in str(arg) for arg in command):
            return subprocess.CompletedProcess(command, 1, "", "invalid snapshot")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(isolated_test, "_copy_checkout", lambda *_args: None)
    monkeypatch.setattr(isolated_test, "_seed_shared_budget", lambda *_args: None)
    monkeypatch.setattr(isolated_test, "_run", run)
    monkeypatch.setenv("INPUT_REUSE_DISCOVERY_KEY", "requested-key")
    monkeypatch.setenv("RESTORED_DISCOVERY_KEY", "requested-key")

    report_path = tmp_path / "report.json"
    result = isolated_test.run_isolated(
        date(2027, 3, 12), source_root=source, dataset="test/dataset",
        report_path=report_path, sandbox_path=sandbox, preflight_only=True,
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert result == 0
    assert report["status"] == "preflight"
    assert report["discovery_cache_discarded"] is True
    assert any("verify_editorial_index.py" in str(arg) for command in calls for arg in command)
    assert not discovery.exists()
