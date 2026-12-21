import json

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
        api_keys = ["test"]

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
