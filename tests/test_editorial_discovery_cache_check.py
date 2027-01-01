import gzip
import json
from datetime import date

from scripts.check_editorial_discovery_cache import check_partial_snapshot, check_snapshot


def test_snapshot_check_requires_matching_complete_snapshot_and_reusable_state(tmp_path):
    day, identity, schema = date(2027, 3, 12), "identity", 1
    state = tmp_path / "editorial_runs" / f"{day}.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"date": str(day), "status": "attention_required",
                                 "error": "quality_audit_failed", "stage": "shadow_comparison"}))
    path = tmp_path / "temp_pregen" / "editorial_discovery" / str(day) / f"{day}-{identity}.json.gz"
    path.parent.mkdir(parents=True)
    snapshot = {"schema": schema, "completed": True, "edition": str(day), "identity": identity,
                "lang": "pt", "mode": "arquivo-first", "rows": [{"title": "Fonte"}]}
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle)
    assert check_snapshot(tmp_path, day, identity, schema)["rows"] == 1
    state.write_text(json.dumps({"date": str(day), "status": "recovery_pending",
                                 "error": "budget_exhausted", "stage": "analysis"}))
    assert check_snapshot(tmp_path, day, identity, schema)["valid"]
    state.write_text(json.dumps({"date": str(day), "status": "in_progress",
                                 "stage": "discovery"}))
    assert not check_snapshot(tmp_path, day, identity, schema)["valid"]
    assert not check_snapshot(tmp_path, day, identity, schema + 1)["valid"]
    assert not check_snapshot(tmp_path, day, "other", schema)["valid"]
    state.write_text(json.dumps({"date": str(day), "status": "attention_required",
                                 "error": "quality_audit_failed", "stage": "analysis"}))
    assert not check_snapshot(tmp_path, day, identity, schema)["valid"]


def test_partial_snapshot_is_reported_but_never_as_complete(tmp_path):
    day, identity, schema = date(2027, 3, 12), "identity", 3
    path = (tmp_path / "temp_pregen" / "editorial_discovery" / str(day)
            / f"{day}-{identity}.partial-12345-1.json.gz")
    path.parent.mkdir(parents=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({"schema": schema, "partial": True, "completed": False,
                   "edition": str(day), "identity": identity,
                   "lang": "pt", "mode": "arquivo-first", "rows": [{"title": "Fonte"}]}, handle)

    partial = check_partial_snapshot(tmp_path, day, identity, schema)

    assert partial == {"valid": True, "completed": False, "rows": 1,
                       "files": 1, "run_groups": 1, "stop_reason": "partial_discovery"}
    assert not check_snapshot(tmp_path, day, identity, schema)["valid"]


def test_partial_snapshot_checker_counts_shards_from_all_compatible_runs(tmp_path):
    day, identity, schema = date(2027, 3, 12), "identity", 3
    directory = tmp_path / "temp_pregen" / "editorial_discovery" / str(day)
    directory.mkdir(parents=True)
    shared = {"title": "A"}
    for run_id, rows in (("100", [shared, {"title": "B"}]),
                         ("200", [shared, {"title": "C"}])):
        path = directory / f"{day}-{identity}.partial-{run_id}-1-scan-000001.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump({"schema": schema, "partial": True, "completed": False,
                       "edition": str(day), "identity": identity,
                       "run_id": run_id, "run_attempt": "1", "lang": "pt",
                       "mode": "arquivo-first", "rows": rows}, handle)
    assert check_partial_snapshot(tmp_path, day, identity, schema) == {
        "valid": True, "completed": False, "rows": 3,
        "files": 2, "run_groups": 2, "stop_reason": "partial_discovery",
    }


def test_stale_completed_snapshot_is_resumable_but_never_proves_full_coverage(tmp_path):
    day, identity, schema = date(2027, 3, 12), "old-identity", 3
    path = (tmp_path / "temp_pregen" / "editorial_discovery" / str(day)
            / f"{day}-{identity}.json.gz")
    path.parent.mkdir(parents=True)
    snapshot = {"schema": schema - 1, "completed": True, "edition": str(day),
                "identity": identity, "lang": "pt", "mode": "arquivo-first",
                "rows": [{"title": "Fonte guardada"}]}
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle)

    resumable = check_partial_snapshot(tmp_path, day, "new-identity", schema)

    assert resumable == {"valid": True, "completed": False, "rows": 1,
                         "files": 1, "run_groups": 1,
                         "stop_reason": "stale_completed_snapshot"}
    assert check_snapshot(tmp_path, day, "new-identity", schema)["valid"] is False


def test_legacy_incomplete_snapshot_without_partial_marker_is_resumable(tmp_path):
    day, identity, schema = date(2027, 3, 12), "old-identity", 3
    path = (tmp_path / "temp_pregen" / "editorial_discovery" / str(day)
            / f"{day}-{identity}.json.gz")
    path.parent.mkdir(parents=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({"schema": schema, "completed": False, "edition": str(day),
                   "identity": identity, "lang": "pt", "mode": "arquivo-first",
                   "rows": [{"title": "Fonte guardada"}]}, handle)

    resumable = check_partial_snapshot(tmp_path, day, "new-identity", schema)

    assert resumable == {"valid": True, "completed": False, "rows": 1,
                         "files": 1, "run_groups": 1, "stop_reason": "partial_discovery"}
    assert check_snapshot(tmp_path, day, "new-identity", schema)["valid"] is False


def test_missing_canonical_snapshot_is_reported_separately_from_partial_progress(tmp_path):
    day, identity, schema = date(2027, 3, 12), "identity", 3
    result = check_snapshot(tmp_path, day, identity, schema)
    assert result["valid"] is False
    assert result["canonical_status"] == "missing"
    assert result["error"] == "FileNotFoundError"
