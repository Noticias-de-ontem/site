import json

import pytest

import editorial_runtime as runtime
from scripts.summarize_editorial_diagnostics import summarize


def test_diagnostics_only_exposes_aggregate_provider_outcomes(tmp_path):
    runtime = tmp_path / "runtime.json"
    runtime.write_text(json.dumps({
        "requests": 2,
        "secret": "credential",
        "routing_skips": {"triage": {"cloudflare:model": {"budget_exhausted": 3}}},
        "events": [
            {"stage": "triage", "model": "gemini:model", "result": "temporary", "http_status": 503,
             "prompt": "private article"},
            {"stage": "triage", "model": "gemini:model", "result": "temporary", "http_status": 503},
        ],
    }), encoding="utf-8")
    result = summarize(runtime)
    assert result["outcomes"] == [{"stage": "triage", "model": "gemini:model", "result": "temporary",
                                  "http_status": "503", "count": 2}]
    assert result["routing_skips"] == [{"stage": "triage", "model": "cloudflare:model",
                                       "reason": "budget_exhausted", "count": 3}]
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
