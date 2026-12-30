import json
from typing import ClassVar

import pytest

import editorial_runtime as runtime


def quota_body(identity, dimensions):
    return json.dumps({"error": {"details": [{"violations": [{
        "quotaId": identity, "quotaDimensions": dimensions
    }]}]}})


def test_google_quota_scope_requires_explicit_project_evidence():
    assert runtime.google_quota_scope(quota_body("RequestsPerMinutePerProject", {})) == "provider"
    assert runtime.google_quota_scope(quota_body(
        "RequestsPerMinutePerProjectPerModel", {"model": "a"})) == "model"
    assert runtime.google_quota_scope("not json") == "model"
    assert runtime.google_quota_scope('{"error":{"details":null}}') == "model"


def test_project_cooldown_skips_other_models_of_same_provider(tmp_path, monkeypatch):
    import editorial_cpu

    monkeypatch.setattr(editorial_cpu, "enabled", lambda: False)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [
        "gemini:first", "gemini:second", "nvidia:third"
    ])
    clock = [100.0]
    monkeypatch.setattr(runtime.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    runner = runtime.EditorialRuntime("2026-12-21", root=tmp_path, clock=lambda: clock[0])
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if provider == "gemini":
            raise runtime.ProviderFailure("rate_limit", 90, 429, scope="provider")
        return "{}"

    class Pool:
        api_keys: ClassVar[list[str]] = ["test"]

    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    assert calls == ["first", "third"]
    assert runner.state["providers"]["provider:gemini"]["retry_at"] == 190


def test_model_cooldown_allows_another_model(tmp_path, monkeypatch):
    import editorial_cpu

    monkeypatch.setattr(editorial_cpu, "enabled", lambda: False)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "gemini:second"])
    clock = [100.0]
    monkeypatch.setattr(runtime.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    runner = runtime.EditorialRuntime("2026-12-21", root=tmp_path, clock=lambda: clock[0])
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if model == "first":
            raise runtime.ProviderFailure("rate_limit", 60, 429)
        return "{}"

    assert runner.request("analysis", "prompt", None, send) == "{}"
    assert calls == ["first", "second"]
    assert clock[0] == 101


def test_hydrogen_daily_limit_is_persisted_as_a_routing_skip(tmp_path, monkeypatch):
    import editorial_cpu

    monkeypatch.setattr(editorial_cpu, "enabled", lambda: False)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:gemini-4-hydrogen"])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    runner.shared["gemini_hydrogen_requests"] = runtime.CONFIG["max_gemini_hydrogen_requests_per_day"]

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", None,
                       lambda *args: pytest.fail("quota-routed model must not be called"))

    entry = runner.state["routing_skips"]["analysis"]["gemini:gemini-4-hydrogen"]
    assert entry == {"daily_budget_exhausted": 1}
    persisted = json.loads((tmp_path / "2027-03-12.json").read_text(encoding="utf-8"))
    assert persisted["routing_skips"]["analysis"]["gemini:gemini-4-hydrogen"] == entry


def test_generic_daily_limit_is_persisted_as_a_routing_skip(tmp_path, monkeypatch):
    import editorial_cpu

    monkeypatch.setattr(editorial_cpu, "enabled", lambda: False)
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["nvidia:daily-model"])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    runner.shared["requests"] = runtime.CONFIG["max_requests_per_day"]
    runner.shared["provider_requests"]["nvidia"] = 0

    class Pool:
        api_keys: ClassVar[list[str]] = ["test"]

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(),
                       lambda *args: pytest.fail("daily quota must be routed before transport"))

    entry = runner.state["routing_skips"]["analysis"]["nvidia:daily-model"]
    assert entry == {"daily_budget_exhausted": 1}
    persisted = json.loads((tmp_path / "2027-03-12.json").read_text(encoding="utf-8"))
    assert persisted["routing_skips"]["analysis"]["nvidia:daily-model"] == entry
