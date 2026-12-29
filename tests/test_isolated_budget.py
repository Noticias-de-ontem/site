import json

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from scripts import run_isolated_editorial_test as isolated
from scripts.run_isolated_editorial_test import _seed_shared_budget


def test_isolated_generation_budget_honors_attempt_input_and_preserves_cleanup_time():
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "600"}) == 600
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "18000"}) == 16200
    assert isolated._generation_budget_seconds({"EDITORIAL_ATTEMPT_SECONDS": "invalid"}) == 16200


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
