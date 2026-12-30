import json
from datetime import date, datetime, timedelta, timezone

import pytest

from scripts import run_editorial_attempt


DAY = date(2026, 12, 19)


def _state_path(tmp_path):
    return tmp_path / "editorial_runs" / f"{DAY.isoformat()}.json"


def _write_state(tmp_path, **values):
    path = _state_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"date": DAY.isoformat(), "version": 1, **values}
    path.write_text(json.dumps(state), encoding="utf-8")
    return state


def _fixed_now():
    return datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def test_invalid_cpu_record_is_a_recoverable_failure():
    from scripts.generate_editorial_day import RECOVERABLE_ERRORS
    from scripts.summarize_editorial_progress import classify_status

    assert RECOVERABLE_ERRORS <= run_editorial_attempt.RECOVERABLE_ERRORS
    assert "archive_scan_incomplete" in RECOVERABLE_ERRORS
    assert classify_status({"status": "recovery_pending", "error": "record_invalid"}) == "pending"


def test_collects_multiple_waves_until_ready(tmp_path):
    calls = []
    progress = [0]

    def fingerprint(_root, _day):
        return str(progress[0])

    def wave(day, **kwargs):
        calls.append((day, kwargs["regenerate_pending"]))
        progress[0] += 1
        if len(calls) == 1:
            _write_state(tmp_path, status="recovery_pending", error="insufficient_verified_candidates",
                         retry_after=(_fixed_now() + timedelta(hours=1)).isoformat())
            return 75
        _write_state(tmp_path, status="ready", stage="ready", audit={"complete": True})
        return 0

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=fingerprint,
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=3,
    )

    assert code == 0
    assert len(calls) == 2
    assert calls == [(DAY, False), (DAY, False)]
    assert json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))["status"] == "ready"


def test_stops_unchanged_insufficient_candidate_wave(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(
            tmp_path,
            status="recovery_pending",
            error="insufficient_verified_candidates",
            retry_after=(_fixed_now() + timedelta(hours=1)).isoformat(),
        )
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=lambda _root, _day: "unchanged",
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=5,
    )

    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 1
    assert calls == [1]
    assert state["status"] == "attention_required"
    assert state["error"] == "no_progress"
    assert "no new verified candidates" in state["reason"]


def test_archive_scan_without_new_editorial_decisions_yields_to_later_workflow(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(tmp_path, status="recovery_pending", error="archive_scan_incomplete")
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave,
        fingerprint_fn=lambda _root, _day: "replay-attempts-changed",
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=10_000, wave_limit=16,
    )

    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 75
    assert calls == [1]
    assert state["status"] == "recovery_pending"
    assert state["error"] == "archive_scan_incomplete"
    assert datetime.fromisoformat(state["retry_after"]) >= _fixed_now() + timedelta(minutes=30)


def test_hard_failure_does_not_get_retried(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(tmp_path, status="recovery_pending", error="quality_audit_failed")
        return 1

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=lambda _root, _day: "same",
        monotonic=lambda: 0.0,
        overall_seconds=100,
    )

    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 1
    assert calls == [1]
    assert state["status"] == "attention_required"
    assert state["error"] == "quality_audit_failed"


def test_daily_quota_and_long_cooldown_suspend_without_spinning(tmp_path):
    calls = []
    retry = _fixed_now() + timedelta(hours=20)

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(tmp_path, status="recovery_pending", error="daily_quota",
                     retry_after=retry.isoformat())
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=lambda _root, _day: "same",
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=5,
        cooldown_limit=30,
    )

    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 75
    assert calls == [1]
    assert state["status"] == "recovery_pending"
    assert state["error"] == "daily_quota"
    assert state["retry_after"] == retry.isoformat()


def test_cpu_per_wave_limit_can_continue_with_daily_headroom(tmp_path, monkeypatch):
    calls = []
    progress = [0]
    runtime_path = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"

    def fingerprint(_root, _day):
        return str(progress[0])

    def wave(_day, **_kwargs):
        calls.append(1)
        progress[0] += 1
        if len(calls) == 1:
            runtime_path.parent.mkdir(parents=True, exist_ok=True)
            runtime_path.write_text(json.dumps({
                "events": [{"result": "budget_exhausted", "reason": "cpu_run_limit_bulk"}],
            }), encoding="utf-8")
            _write_state(tmp_path, status="recovery_pending", error="budget_exhausted",
                         retry_after=(_fixed_now() + timedelta(days=1)).isoformat())
            return 75
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0

    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 1}), encoding="utf-8")
    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=fingerprint,
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=2,
    )

    assert code == 0
    assert len(calls) == 2


def test_cpu_budget_with_progress_starts_a_fresh_wave(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 298}), encoding="utf-8")
    def wave(_day, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            _write_state(tmp_path, status="recovery_pending", error="budget_exhausted",
                         retry_after=(_fixed_now() + timedelta(days=1)).isoformat())
            return 75
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0
    assert run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(len(calls)),
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=100, wave_limit=2,
    ) == 0
    assert len(calls) == 2


def test_recorded_cpu_budget_wait_is_rechecked_against_current_limit(tmp_path, monkeypatch):
    from editorial_runtime import CONFIG

    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    budget = tmp_path / "shared.json"
    state = {"status": "recovery_pending", "error": "budget_exhausted"}
    limit = int(CONFIG["max_cpu_requests_per_day"])
    budget.write_text(json.dumps({"cpu_requests": max(0, limit - 1)}), encoding="utf-8")
    assert run_editorial_attempt._can_bypass_recorded_retry(state, "same", "same", root=tmp_path, day=DAY)
    budget.write_text(json.dumps({"cpu_requests": limit + 1}), encoding="utf-8")
    assert not run_editorial_attempt._can_bypass_recorded_retry(state, "same", "same", root=tmp_path, day=DAY)


def test_legacy_provider_budget_error_resumes_with_cpu_headroom(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 1}), encoding="utf-8")
    _write_state(
        tmp_path,
        status="recovery_pending",
        error="technical_error",
        retry_after=(_fixed_now() + timedelta(days=1)).isoformat(),
    )
    runtime_path = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_text(json.dumps({
        "deferred_provider_failure": {"kind": "budget_exhausted", "stage": "analysis_relevance"},
    }), encoding="utf-8")

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=lambda *_args: "same",
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=1,
    )

    assert code == 0
    assert calls == [1]


def test_legacy_temporary_provider_error_keeps_recorded_wait(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 1}), encoding="utf-8")
    _write_state(
        tmp_path,
        status="recovery_pending",
        error="technical_error",
        retry_after=(_fixed_now() + timedelta(days=1)).isoformat(),
    )
    runtime_path = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_text(json.dumps({
        "deferred_provider_failure": {"kind": "temporary", "stage": "analysis_relevance"},
    }), encoding="utf-8")

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=lambda *_args, **_kwargs: calls.append(1) or 0,
        fingerprint_fn=lambda *_args: "same",
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=1,
    )

    assert code == 75
    assert calls == []


def test_cpu_fallback_bypasses_wait_only_when_all_remote_stage_routes_are_blocked(tmp_path, monkeypatch):
    from editorial_runtime import CONFIG

    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 0}), encoding="utf-8")
    stage_models = CONFIG["models"]["triage"]
    skips = {}
    for model in stage_models:
        provider = model.partition(":")[0]
        if provider == "cloudflare" or model.endswith("gemini-3.5-flash-lite"):
            skips[model] = {"budget_exhausted": 1}
    runtime_path = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_text(json.dumps({
        "deferred_provider_failure": {"kind": "temporary", "stage": "triage"},
        "providers": {
            "provider:gemini": {
                "last_kind": "temporary",
                "retry_at": (_fixed_now() + timedelta(hours=1)).timestamp(),
                "status": 503,
            },
        },
        "routing_skips": {"triage": skips},
    }), encoding="utf-8")
    state = {
        "status": "recovery_pending",
        "error": "temporary",
        "retry_after": (_fixed_now() + timedelta(hours=1)).isoformat(),
    }

    assert run_editorial_attempt._can_bypass_recorded_retry(
        state, "same", "same", root=tmp_path, day=DAY, now=_fixed_now,
    )

    # One unblocked Gemini model means a later remote retry remains preferable.
    runtime_path.write_text(json.dumps({
        "deferred_provider_failure": {"kind": "temporary", "stage": "triage"},
        "routing_skips": {"triage": skips},
    }), encoding="utf-8")
    assert not run_editorial_attempt._can_bypass_recorded_retry(
        state, "same", "same", root=tmp_path, day=DAY, now=_fixed_now,
    )


def test_cpu_fallback_stops_after_two_waves_without_editorial_decisions(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setattr(run_editorial_attempt, "_cpu_daily_headroom", lambda _root: True)
    monkeypatch.setattr(run_editorial_attempt, "_cpu_wave_limited", lambda *args, **kwargs: True)

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(
            tmp_path,
            status="recovery_pending",
            error="budget_exhausted",
            retry_after=(_fixed_now() + timedelta(hours=1)).isoformat(),
        )
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY,
        root=tmp_path,
        wave_runner=wave,
        fingerprint_fn=lambda *args: "archive-progress",
        now=_fixed_now,
        monotonic=lambda: 0.0,
        overall_seconds=100,
        wave_limit=5,
    )
    assert code == 75
    assert len(calls) == 2
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert state["multi_wave"]["cpu_no_progress_waves"] == 2
    assert "two waves" in state["reason"]


def test_recorded_cpu_no_progress_guard_blocks_immediate_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(run_editorial_attempt, "_cpu_fallback_enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 0}), encoding="utf-8")
    decision_fingerprint = run_editorial_attempt._decision_cache_fingerprint(tmp_path, DAY)
    state = {
        "status": "recovery_pending",
        "error": "budget_exhausted",
        "multi_wave": {
            "decision_cache_fingerprint": decision_fingerprint,
            "cpu_no_progress_waves": 2,
        },
    }
    assert not run_editorial_attempt._can_bypass_recorded_retry(
        state, "archive-a", "archive-b", root=tmp_path, day=DAY
    )


def test_temporary_outage_can_wait_even_if_another_provider_is_quota_limited(tmp_path, monkeypatch):
    calls, waits = [], []
    monkeypatch.setattr(run_editorial_attempt, "_has_provider_quota_block", lambda *a: True)

    def wave(_day, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            _write_state(tmp_path, status="recovery_pending", error="temporary",
                         retry_after=(_fixed_now() + timedelta(seconds=60)).isoformat())
            return 75
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: "same",
        now=_fixed_now, monotonic=lambda: 0.0, sleep=waits.append,
        overall_seconds=1000, cooldown_limit=120, wave_limit=3,
    )
    assert code == 0
    assert len(calls) == 2
    assert waits == [60]


def test_cpu_wave_cap_can_continue_when_remote_failure_was_reported(tmp_path, monkeypatch):
    calls = []
    runtime_path = tmp_path / "temp_pregen/editorial_runtime" / f"{DAY.isoformat()}.json"
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    (tmp_path / "shared.json").write_text(json.dumps({"cpu_requests": 20}), encoding="utf-8")

    def wave(_day, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            runtime_path.parent.mkdir(parents=True, exist_ok=True)
            runtime_path.write_text(json.dumps({"events": [
                {"result": "budget_exhausted", "reason": "cpu_run_limit_analysis"}
            ]}), encoding="utf-8")
            _write_state(tmp_path, status="recovery_pending", error="temporary",
                         retry_after=(_fixed_now() + timedelta(hours=4)).isoformat())
            return 75
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0

    assert run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: "same",
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=100, wave_limit=2,
    ) == 0
    assert len(calls) == 2


@pytest.mark.parametrize("outcome", [
    "http_503", "http_404", "publisher_unavailable", "publisher_unverified",
    "publisher_too_large", "publisher_blocked",
])
def test_archive_outage_is_retried_after_its_replay_cooldown(tmp_path, outcome):
    import sqlite3

    archive = tmp_path / "arquivo_cdxj/archive_news_metadata.sqlite"
    archive.parent.mkdir()
    retry = _fixed_now() + timedelta(hours=1)
    with sqlite3.connect(archive) as db:
        db.execute("CREATE TABLE replay_attempts (key TEXT, outcome TEXT, retry_after INTEGER)")
        db.execute("INSERT INTO replay_attempts VALUES (?, ?, ?)", ("key", outcome, int(retry.timestamp())))

    def wave(_day, **_kwargs):
        _write_state(tmp_path, status="recovery_pending", error="insufficient_verified_candidates")
        return 75

    assert run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: "same",
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=100, cooldown_limit=30,
    ) == 75
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "temporary"
    assert state["archive_retry"] is True
    assert state["retry_after"] == retry.isoformat()


def test_timed_out_wave_continues_if_it_saved_progress(tmp_path):
    calls, progress = [], [0]

    def wave(_day, **_kwargs):
        calls.append(1)
        progress[0] += 1
        if len(calls) == 1:
            _write_state(tmp_path, status="in_progress", regenerate_pending=True)
            return run_editorial_attempt.WaveResult(75, timed_out=True, terminated=True)
        _write_state(tmp_path, status="ready", audit={"complete": True})
        return 0

    assert run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(progress[0]),
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=1000, wave_limit=2,
    ) == 0
    assert len(calls) == 2


def test_timed_out_wave_without_progress_suspends(tmp_path):
    def wave(_day, **_kwargs):
        _write_state(tmp_path, status="in_progress")
        return run_editorial_attempt.WaveResult(75, timed_out=True, terminated=True)

    assert run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: "same",
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=1000,
    ) == 75
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "deadline"


def test_repeated_provider_outage_without_decisions_suspends(tmp_path):
    calls, waits = [], []

    def wave(_day, **_kwargs):
        calls.append(1)
        runtime = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.write_text(json.dumps({"deferred_provider_failure": {"kind": "temporary"}}), encoding="utf-8")
        _write_state(tmp_path, status="recovery_pending", error="temporary",
                     retry_after=(_fixed_now() + timedelta(seconds=60)).isoformat())
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(len(calls)),
        now=_fixed_now, monotonic=lambda: 0.0, sleep=waits.append,
        overall_seconds=1000, cooldown_limit=120, wave_limit=8,
    )
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 75
    assert len(calls) == 2
    assert waits == [60]
    assert "same provider failure repeated in stage unknown" == state["reason"]
    assert datetime.fromisoformat(state["retry_after"]) >= _fixed_now() + timedelta(minutes=15)


def test_incomplete_validation_without_provider_marker_stops_after_two_waves(tmp_path):
    calls, waits = [], []

    def wave(_day, **_kwargs):
        calls.append(1)
        _write_state(tmp_path, status="recovery_pending", stage="historical_dedup", error="invalid_json",
                     retry_after=(_fixed_now() + timedelta(seconds=60)).isoformat())
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(len(calls)),
        now=_fixed_now, monotonic=lambda: 0.0, sleep=waits.append,
        overall_seconds=1000, cooldown_limit=120, wave_limit=8,
    )
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 75
    assert len(calls) == 2
    assert waits == [60]
    assert "same provider failure repeated in stage historical_dedup" == state["reason"]


def test_unrelated_validated_decision_does_not_reset_provider_stall_counter(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        runtime = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.write_text(json.dumps({"deferred_provider_failure": {"kind": "temporary"}}), encoding="utf-8")
        if len(calls) == 2:
            decision = tmp_path / "temp_pregen" / "editorial_batches" / DAY.isoformat() / "analysis" / "cache" / ("a" * 64 + ".json")
            decision.parent.mkdir(parents=True, exist_ok=True)
            decision.write_text('{"score": 5}', encoding="utf-8")
        if len(calls) == 4:
            _write_state(tmp_path, status="ready", audit={"complete": True})
            return 0
        _write_state(tmp_path, status="recovery_pending", error="temporary",
                     retry_after=(_fixed_now() + timedelta(seconds=60)).isoformat())
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(len(calls)),
        now=_fixed_now, monotonic=lambda: 0.0, sleep=lambda _: None,
        overall_seconds=1000, cooldown_limit=120, wave_limit=6,
    )
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 75
    assert len(calls) == 2
    assert state["status"] == "recovery_pending"
    assert state["error"] == "temporary"


def test_provider_failures_are_counted_by_stage(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        stage = "historical_dedup" if len(calls) != 2 else "analysis"
        runtime = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.write_text(json.dumps({"deferred_provider_failure": {
            "kind": "temporary", "stage": stage,
        }}), encoding="utf-8")
        _write_state(tmp_path, status="recovery_pending", error="temporary",
                     retry_after=(_fixed_now() + timedelta(seconds=60)).isoformat())
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *a: str(len(calls)),
        now=_fixed_now, monotonic=lambda: 0.0, sleep=lambda _: None,
        overall_seconds=1000, cooldown_limit=120, wave_limit=6,
    )
    assert code == 75
    assert len(calls) == 3


def test_repeated_runtime_fragmentation_is_a_hard_error_in_scheduled_attempt(tmp_path):
    calls = []

    def wave(_day, **_kwargs):
        calls.append(1)
        runtime = tmp_path / "temp_pregen" / "editorial_runtime" / f"{DAY.isoformat()}.json"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        events = []
        for index in range(10):
            events.extend([
                {"request_tag": f"triage-{index}", "model": "gemini:first", "result": "temporary"},
                {"request_tag": f"triage-{index}", "model": "cloudflare:second", "result": "ok"},
            ])
        runtime.write_text(json.dumps({
            "requests": 20,
            "events": events,
            "routing_skips": {"triage": {"model": {"split_required": 11}}},
        }), encoding="utf-8")
        _write_state(tmp_path, status="recovery_pending", error="temporary")
        return 75

    code = run_editorial_attempt.run_attempt(
        DAY, root=tmp_path, wave_runner=wave, fingerprint_fn=lambda *_: "progress",
        now=_fixed_now, monotonic=lambda: 0.0, overall_seconds=1000, wave_limit=6,
    )
    state = json.loads(_state_path(tmp_path).read_text(encoding="utf-8"))
    assert code == 1
    assert calls == [1]
    assert state["status"] == "attention_required"
    assert state["error"] == "runtime_limits_too_tight"
    assert "repeated_batch_splitting" in state["runtime_quality"]["reasons"]
    assert "excessive_model_rotation" in state["runtime_quality"]["reasons"]
