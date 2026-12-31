import json

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from scripts import run_isolated_editorial_test as isolated
from scripts.run_isolated_editorial_test import _seed_shared_budget


def test_isolated_generation_budget_honors_attempt_input_and_preserves_cleanup_time():
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "600"}) == 600
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "18000"}) == 10800
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "invalid"}) == 10800


def test_isolated_budget_accounts_for_production_and_prior_tests(tmp_path):
    source, sandbox = tmp_path / "source", tmp_path / "sandbox"
    for root in (source, sandbox):
        (root / "editorial_runs").mkdir(parents=True)
    original = source / "editorial_runs" / "provider_budget.json"
    working = sandbox / "editorial_runs" / "provider_budget.json"
    original.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 10}), encoding="utf-8")
    _seed_shared_budget(source, sandbox)
    working.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 15}), encoding="utf-8")
    original.write_text(json.dumps({"budget_day": "2026-12-21", "requests": 13}), encoding="utf-8")
    _seed_shared_budget(source, sandbox)
    assert json.loads(working.read_text(encoding="utf-8"))["requests"] == 18
    assert json.loads(original.read_text(encoding="utf-8"))["requests"] == 13


def test_archive_scan_recovery_does_not_repeat_inside_same_isolated_workflow(tmp_path):
    state_path = tmp_path / "editorial_runs" / "2026-12-19.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({
        "status": "recovery_pending",
        "error": "archive_scan_incomplete",
        "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
    }), encoding="utf-8")
    result = isolated.subprocess.CompletedProcess(["generate"], 75, "", "")
    with patch.object(isolated, "_run", return_value=result) as run:
        returned, attempts, waits = isolated._run_generation_until_ready(
            ["generate"], cwd=tmp_path, env={"EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS": "3600"},
            state_path=state_path)
    assert returned.returncode == 75
    assert attempts == 1
    assert waits == []
    run.assert_called_once()

def test_isolated_stops_immediately_when_wave_runner_reports_no_progress(tmp_path):
    state_path = tmp_path / "editorial_runs" / "2026-12-19.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps({
        "status": "recovery_pending",
        "error": "insufficient_verified_candidates",
        "stage": "discovery",
        "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "multi_wave": {
            "stop_reason": "no new verified candidates or cached replay progress",
            "progress": False,
            "progress_fingerprint": "same-progress",
            "decision_cache_fingerprint": "same-decisions",
        },
    }), encoding="utf-8")
    result = isolated.subprocess.CompletedProcess(["generate"], 75, "pending", "")
    with patch.object(isolated, "_run", return_value=result) as run:
        returned, attempts, waits = isolated._run_generation_until_ready(
            ["generate"], cwd=tmp_path,
            env={"EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS": "3600"},
            state_path=state_path)
    assert returned.returncode == 75
    assert attempts == 1
    assert waits == []
    run.assert_called_once()


def test_isolated_stops_after_repeated_recovery_with_same_progress_signature(tmp_path, monkeypatch):
    state_path = tmp_path / "editorial_runs" / "2026-12-19.json"
    state_path.parent.mkdir(parents=True)
    calls = []

    def run(command, *, cwd, env):
        calls.append(command)
        state_path.write_text(json.dumps({
            "status": "recovery_pending",
            "error": "invalid_json",
            "stage": "audit",
            "retry_after": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            "multi_wave": {
                "stop_reason": "provider cooldown or daily quota remains active",
                "progress": False,
                "progress_fingerprint": "same-progress",
                "decision_cache_fingerprint": "same-decisions",
            },
        }), encoding="utf-8")
        return isolated.subprocess.CompletedProcess(command, 75, "pending", "")

    monkeypatch.setattr(isolated.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(isolated, "_run", run)
    returned, attempts, waits = isolated._run_generation_until_ready(
        ["generate"], cwd=tmp_path,
        env={"EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS": "3600"},
        state_path=state_path)
    assert returned.returncode == 75
    assert attempts == 2
    assert waits == []
    assert len(calls) == 2


def test_isolated_stops_when_audit_fingerprint_changes_but_decisions_do_not(tmp_path, monkeypatch):
    state_path = tmp_path / "editorial_runs" / "2026-12-19.json"
    state_path.parent.mkdir(parents=True)
    calls = []

    def run(command, *, cwd, env):
        calls.append(command)
        state_path.write_text(json.dumps({
            "status": "recovery_pending",
            "error": "invalid_json",
            "stage": "audit",
            "retry_after": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            "multi_wave": {
                "stop_reason": "provider cooldown or daily quota remains active",
                "progress": True,
                # Archive/runtime churn must not reset the audit no-progress guard.
                "progress_fingerprint": f"archive-progress-{len(calls)}",
                "decision_cache_fingerprint": "unchanged-valid-decisions",
            },
        }), encoding="utf-8")
        return isolated.subprocess.CompletedProcess(command, 75, "pending", "")

    monkeypatch.setattr(isolated.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(isolated, "_run", run)
    returned, attempts, waits = isolated._run_generation_until_ready(
        ["generate"], cwd=tmp_path,
        env={"EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS": "3600"},
        state_path=state_path)
    assert returned.returncode == 75
    assert attempts == 2
    assert waits == []
    assert len(calls) == 2


def test_isolated_continues_when_recovery_signature_changes_with_progress(tmp_path, monkeypatch):
    state_path = tmp_path / "editorial_runs" / "2026-12-19.json"
    state_path.parent.mkdir(parents=True)
    calls = []

    def run(command, *, cwd, env):
        calls.append(command)
        if len(calls) < 3:
            fingerprint = f"progress-{len(calls)}"
            state_path.write_text(json.dumps({
                "status": "recovery_pending",
                "error": "invalid_json",
                "stage": "audit",
                "retry_after": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                "multi_wave": {
                    "stop_reason": "provider cooldown or daily quota remains active",
                    "progress": True,
                    "progress_fingerprint": fingerprint,
                    "decision_cache_fingerprint": fingerprint,
                },
            }), encoding="utf-8")
            return isolated.subprocess.CompletedProcess(command, 75, "pending", "")
        state_path.write_text(json.dumps({"status": "ready"}), encoding="utf-8")
        return isolated.subprocess.CompletedProcess(command, 0, "ready", "")

    monkeypatch.setattr(isolated.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(isolated, "_run", run)
    returned, attempts, waits = isolated._run_generation_until_ready(
        ["generate"], cwd=tmp_path,
        env={"EDITORIAL_ISOLATED_MAX_GENERATION_SECONDS": "3600"},
        state_path=state_path)
    assert returned.returncode == 0
    assert attempts == 3
    assert waits == []
    assert len(calls) == 3
