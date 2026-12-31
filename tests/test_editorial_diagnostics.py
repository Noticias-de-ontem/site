import json

import pytest

import editorial_runtime as runtime
from scripts.summarize_editorial_diagnostics import (
    summarize, summarize_cache, summarize_fragmentation,
)


def test_diagnostics_only_exposes_aggregate_provider_outcomes(tmp_path):
    runtime = tmp_path / "runtime.json"
    runtime.write_text(json.dumps({
        "requests": 2,
        "secret": "credential",
        "routing_skips": {"triage": {"cloudflare:model": {"budget_exhausted": 3}}},
        "cache": {"analysis": {"hits": 24, "misses": 12},
                  "audit": {"hits": 16, "misses": 2}},
        "events": [
            {"stage": "triage", "model": "gemini:model", "result": "temporary", "http_status": 503,
             "prompt": "private article"},
            {"stage": "triage", "model": "gemini:model", "result": "temporary", "http_status": 503},
            {"stage": "analysis_relevance", "model": "cpu:model", "result": "record_timeout"},
            {"stage": "analysis_relevance", "model": "cpu:model", "result": "record_timeout",
             "reason": "cpu_stage_circuit_open"},
        ],
    }), encoding="utf-8")
    result = summarize(runtime)
    assert result["outcomes"] == [
        {"stage": "analysis_relevance", "model": "cpu:model", "result": "record_timeout",
         "http_status": "unknown", "count": 2},
        {"stage": "triage", "model": "gemini:model", "result": "temporary",
         "http_status": "503", "count": 2},
    ]
    assert result["routing_skips"] == [{"stage": "triage", "model": "cloudflare:model",
                                       "reason": "budget_exhausted", "count": 3}]
    assert result["cache_counts"] == {"analysis": {"hits": 24, "misses": 12},
                                      "audit": {"hits": 16, "misses": 2}}
    assert result["cpu_timeout_count"] == 1
    assert result["cpu_timeout_stages"] == {"analysis_relevance": 1}
    assert result["cpu_circuit_open_count"] == 1
    assert result["cpu_circuit_open_stages"] == {"analysis_relevance": 1}
    assert "credential" not in str(result) and "private article" not in str(result)
    assert summarize(tmp_path / "absent.json")["available"] is False


def test_budget_routing_skip_is_distinct_from_an_http_request(tmp_path, monkeypatch):
    import editorial_cpu

    monkeypatch.setattr(editorial_cpu, "enabled", lambda: False)
    monkeypatch.setattr(runtime, "cloudflare_enabled", lambda: True)
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", ["cloudflare:@cf/openai/gpt-oss-20b"])
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    runner.shared["cloudflare_neurons_reserved"] = runtime.CONFIG["max_cloudflare_neurons_per_day"]
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("triage", "prompt", None, lambda *args: pytest.fail("unexpected request"))
    assert runner.state["routing_skips"]["triage"]["cloudflare:@cf/openai/gpt-oss-20b"] == {"budget_exhausted": 1}
    assert runner.state["events"] == []


def test_diagnostics_reports_only_allowed_budget_counters(tmp_path):
    runtime_path, budget_path = tmp_path / "runtime.json", tmp_path / "budget.json"
    runtime_path.write_text('{"events": []}', encoding="utf-8")
    budget_path.write_text('{"cpu_requests": 378, "cloudflare_neurons_reserved": 9639, "token": "secret"}',
                           encoding="utf-8")
    result = summarize(runtime_path, budget_path)
    assert result["shared_budget"] == {"cpu_requests": 378, "cloudflare_neurons_reserved": 9639}
    assert "secret" not in str(result)


def test_cache_diagnostics_count_decisions_without_exposing_source_text(tmp_path):
    stage = tmp_path / "2027-03-12" / "triage" / "identity"
    stage.mkdir(parents=True)
    (stage / ("a" * 64 + ".json")).write_text(
        '{"_model":"cpu:model","reason":"private article"}', encoding="utf-8")
    (stage / ("b" * 64 + ".json")).write_text("invalid", encoding="utf-8")
    (stage / "other.json").write_text('{"_model":"ignored"}', encoding="utf-8")
    result = summarize_cache(tmp_path, "2027-03-12")
    assert result == [{"stage": "triage", "model": "cpu:model", "count": 1},
                      {"stage": "triage", "model": "unreadable", "count": 1}]
    assert "private article" not in str(result)


def test_fragmentation_diagnostics_flags_repeated_splits_rotations_and_pauses(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    events = [
        {"stage": "triage", "request_tag": "triage-1", "model": "gemini:first", "result": "temporary"},
        {"stage": "triage", "request_tag": "triage-1", "model": "cloudflare:second", "result": "temporary"},
        {"stage": "triage", "request_tag": "triage-1", "model": "cpu:third", "result": "ok"},
    ]
    runtime_path.write_text(json.dumps({
        "requests": 20,
        "events": events,
        "routing_skips": {"triage": {"cpu:model": {"split_required": 3}}},
    }), encoding="utf-8")
    result = summarize_fragmentation(runtime_path, [
        {"error": "budget_exhausted", "seconds": 900},
        {"error": "daily_quota", "seconds": 900},
    ])
    assert result["status"] == "error"
    assert result["error"] == "limits_too_tight"
    assert "excessive_model_rotation" in result["reasons"]
    assert "repeated_quota_pauses" in result["reasons"]
    assert result["max_models_per_request"] == 3


def test_one_fallback_and_one_pause_do_not_flag_fragmentation(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({
        "requests": 20,
        "events": [
            {"stage": "triage", "request_tag": "triage-1", "model": "gemini:first", "result": "temporary"},
            {"stage": "triage", "request_tag": "triage-1", "model": "cloudflare:second", "result": "ok"},
        ],
        "routing_skips": {"triage": {"cpu:model": {"split_required": 1}}},
    }), encoding="utf-8")
    result = summarize_fragmentation(runtime_path, [{"error": "rate_limit", "seconds": 60}])
    assert result["status"] == "ok"
    assert result["model_switches"] == 1
    assert result["quota_pauses"] == 1


def test_isolated_fallback_is_not_excessive_model_rotation(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    events = [
        {"stage": "audit", "request_tag": "audit-0", "model": "gemini:first",
         "result": "temporary"},
        {"stage": "audit", "request_tag": "audit-0", "model": "cpu:backup",
         "result": "ok"},
    ]
    for request in range(1, 10):
        events.append({"stage": "audit", "request_tag": f"audit-{request}",
                       "model": "gemini:first", "result": "ok"})
    runtime_path.write_text(json.dumps({"requests": 20, "events": events}), encoding="utf-8")

    result = summarize_fragmentation(runtime_path)

    assert result["status"] == "ok"
    assert result["requests_with_fallback"] == 1
    assert result["requests_with_excessive_rotation"] == 0
    assert result["fallback_rate"] == 0.1


def test_rotation_through_three_models_is_an_error(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({
        "requests": 3,
        "events": [
            {"stage": "audit", "request_tag": "audit-1", "model": "gemini:first"},
            {"stage": "audit", "request_tag": "audit-1", "model": "cloudflare:second"},
            {"stage": "audit", "request_tag": "audit-1", "model": "cpu:third"},
        ],
    }), encoding="utf-8")

    result = summarize_fragmentation(runtime_path)

    assert result["status"] == "error"
    assert "excessive_model_rotation" in result["reasons"]
    assert result["requests_with_excessive_rotation"] == 1


def test_fragmentation_diagnostics_can_ignore_previous_attempt_events(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({
        "requests": 20,
        "events": [
            {"stage": "triage", "request_tag": "old", "model": "gemini:first", "result": "temporary"},
            {"stage": "triage", "request_tag": "old", "model": "cpu:second", "result": "ok"},
            {"stage": "audit", "request_tag": "new", "model": "cpu:only", "result": "ok"},
        ],
    }), encoding="utf-8")
    result = summarize_fragmentation(runtime_path, event_start=2)
    assert result["status"] == "ok"
    assert result["requests_with_fallback"] == 0
    assert result["max_models_per_request"] == 1


def test_fragmentation_diagnostics_ignore_previous_attempt_split_counts(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({
        "requests": 20,
        "events": [],
        "routing_skips": {"triage": {"cpu:model": {"split_required": 11}}},
    }), encoding="utf-8")
    result = summarize_fragmentation(
        runtime_path, routing_baseline={"triage": {"cpu:model": {"split_required": 11}}},
    )
    assert result["status"] == "ok"
    assert result["split_events"] == 0


def test_fragmentation_distinguishes_durable_quota_blocks_from_actual_pauses(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    baseline = {"triage": {"gemini:model": {"budget_exhausted": 3}}}
    runtime_path.write_text(json.dumps({
        "requests": 15,
        "events": [],
        "routing_skips": {
            "triage": {
                "gemini:model": {"budget_exhausted": 23},
                "cloudflare:model": {"daily_budget_exhausted": 2},
            },
        },
    }), encoding="utf-8")

    result = summarize_fragmentation(runtime_path, routing_baseline=baseline)

    assert result["durable_quota_blocks"] == 22
    assert result["quota_pauses"] == 0
    assert "repeated_quota_pauses" not in result["reasons"]


def test_fragmentation_split_rate_uses_only_requests_from_current_attempt(tmp_path):
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps({
        "requests": 1010,
        "events": [],
        "routing_skips": {"triage": {"cpu:model": {"split_required": 10}}},
    }), encoding="utf-8")

    result = summarize_fragmentation(runtime_path, request_baseline=1000)

    assert result["split_events"] == 10
    assert result["split_rate"] == 1.0
    assert "repeated_batch_splitting" in result["reasons"]
