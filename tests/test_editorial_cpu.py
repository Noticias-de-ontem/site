from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import editorial_cpu as cpu
import editorial_runtime as runtime
from scripts.merge_editorial_state import merge_budget
from scripts.select_editorial_day import daily_budget_exhausted


def test_cpu_is_never_enabled_on_a_local_or_private_runner(monkeypatch):
    settings = {"EDITORIAL_CPU_FALLBACK": "1", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Linux", "EDITORIAL_CPU_PUBLIC_REPO": "1"}
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    assert cpu.enabled()
    for key in settings:
        monkeypatch.delenv(key)
        assert not cpu.enabled()
        monkeypatch.setenv(key, settings[key])


def test_remote_is_tried_before_cpu_and_cpu_has_separate_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_CPU_ONLY", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", ["gemini:" + runtime.GEMMA_MODEL])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(provider)
        if provider == "gemini":
            raise runtime.ProviderFailure("temporary")
        return '{"items":[]}'

    assert runner.request("triage", "prompt", SimpleNamespace(api_keys=[]), send) == '{"items":[]}'
    assert calls == ["gemini", "cpu"]
    assert runner.shared["cpu_requests"] == 1
    assert runner.shared["gemma_requests"] == 1
    assert runner.state["events"][-1]["model"] == "cpu:" + cpu.MODEL


def test_cpu_trial_and_limit_do_not_use_remote_models(tmp_path, monkeypatch):
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_CPU_ONLY", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:" + runtime.GEMMA_MODEL])
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_requests_per_day", 1)
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(provider)
        return '{}'

    assert runner.request("analysis", "prompt", SimpleNamespace(api_keys=[]), send) == '{}'
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", SimpleNamespace(api_keys=[]), send)
    assert calls == ["cpu"]
    assert runner.shared["gemma_requests"] == 0


def test_cpu_budget_survives_merge_and_does_not_block_scheduler():
    day = datetime(2026, 12, 17, tzinfo=timezone.utc)
    base = {"budget_day": "2026-12-17", "requests": 5, "cpu_requests": 1}
    current = dict(base, requests=7, cpu_requests=3)
    generated = dict(base, requests=8, cpu_requests=4)
    merged = merge_budget(base, current, generated)
    assert merged["requests"] == 10 and merged["cpu_requests"] == 6
    exhausted = {"budget_day": "2026-12-17", "requests": 200, "gemma_requests": 200, "cpu_requests": 0}
    assert not daily_budget_exhausted(exhausted, 300, day, production=True, cpu_available=True, cpu_limit=300)
    exhausted["cpu_requests"] = 300
    assert daily_budget_exhausted(exhausted, 300, day, production=True, cpu_available=True, cpu_limit=300)
