from datetime import date, datetime, timedelta, timezone
import json
import time
from unittest.mock import patch

import pytest

import editorial_runtime as runtime
from editorial_approval import eligible_option
from pregenerator import _safe_lower_interest, shadow_recommendation
from scripts.select_editorial_day import (select, select_scheduled, release_budget_retries,
                                          scheduled_start, recover_interrupted_runs)
from scripts.generate_editorial_day import retry_after


def test_generation_deadline_defaults_to_two_hours_and_validates_override(monkeypatch):
    monkeypatch.delenv("EDITORIAL_RUN_SECONDS", raising=False)
    assert runtime.run_seconds() == 7200
    monkeypatch.setenv("EDITORIAL_RUN_SECONDS", "invalid")
    assert runtime.run_seconds() == 7200
    monkeypatch.setenv("EDITORIAL_RUN_SECONDS", "600")
    assert runtime.run_seconds() == 600
    monkeypatch.setenv("EDITORIAL_RUN_SECONDS", "99999")
    assert runtime.run_seconds() == 16800


def test_provider_failure_preserves_classification_through_transport_chain():
    try:
        try:
            raise TimeoutError("transport")
        except TimeoutError as exc:
            raise runtime.ProviderFailure("temporary", 120) from exc
    except runtime.ProviderFailure as exc:
        wrapper = RuntimeError("wrapper")
        wrapper.__cause__ = exc
    assert runtime.provider_failure_in_chain(wrapper).kind == "temporary"
    assert runtime.provider_failure_in_chain(ValueError("unrelated")) is None
from scripts.select_editorial_day import daily_budget_exhausted


def test_scheduled_generation_honors_temporary_pause(tmp_path):
    from datetime import datetime, timezone
    from scripts.select_editorial_day import generation_paused

    path = tmp_path / "resume.json"
    path.write_text('{"resume_at":"2026-12-19T10:00:00Z"}', encoding="utf-8")
    assert generation_paused(datetime(2026, 12, 19, 9, 59, tzinfo=timezone.utc), path)
    assert not generation_paused(datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc), path)
from editorial_budget import minimum_cloudflare_reservation
from editorial_steps import decisions, production_cache_allowed
from types import SimpleNamespace


class Pool:
    api_keys = ["test"]

    def has_keys(self):
        return True


def test_invalid_cpu_decision_is_recorded_and_backed_off(tmp_path):
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    model = "cpu:test"
    runner.state["events"].append({"stage": "audit", "model": model, "result": "ok"})
    runner.reject_cpu_decision("audit")
    assert runner.state["events"][-1]["result"] == "invalid_decision"
    assert runner.state["providers"][model]["retry_at"] > runner.clock()
    assert runner.state["providers"][model]["last_kind"] == "invalid_json"


def test_cpu_reserves_time_for_finishing(tmp_path, monkeypatch):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: 60)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", [])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure) as failure:
        runner.request("analysis", "prompt", Pool(), lambda *args: '{}', retry_transient=False)
    assert failure.value.kind == "budget_exhausted"
    assert runner.request("audit", "prompt", Pool(), lambda *args: '{}') == '{}'


def test_cpu_requires_smaller_batches_without_charging(tmp_path, monkeypatch):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: None)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure) as failure:
        runner.request("analysis", 'instructions\n[{"idx":0},{"idx":1},{"idx":2}]', Pool(),
                       lambda *args: pytest.fail("Oversized CPU request"), retry_transient=False)
    assert failure.value.kind == "split_required"
    assert runner.shared.get("cpu_requests", 0) == 0


def test_cpu_triage_rejects_the_legacy_24_record_batch_before_inference(tmp_path, monkeypatch):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: None)
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", [])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    prompt = "instructions\n" + json.dumps([{"idx": i} for i in range(24)])
    with pytest.raises(runtime.ProviderFailure) as failure:
        runner.request("triage", prompt, Pool(),
                       lambda *args: pytest.fail("Oversized CPU request"), retry_transient=False)
    assert failure.value.kind == "split_required"
    assert runner.shared.get("cpu_requests", 0) == 0
    assert runner.state["routing_skips"]["triage"]["cpu:" + cpu.MODEL]["split_required"] == 1


def test_triage_provider_keeps_recovery_logs_brief_and_request_tag_in_state(tmp_path, monkeypatch, capsys):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: False)
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", [
        "nvidia:test-first", "nvidia:test-second", "nvidia:test-third", "nvidia:test-last",
    ])
    runner = runtime.EditorialRuntime("2027-04-28", root=tmp_path, clock=lambda: 100.0)

    def transport(provider, model, prompt, pool):
        if model != "test-last":
            raise runtime.ProviderFailure("temporary")
        return '{"items": []}'

    assert runner.request("triage", "prompt", Pool(), transport, retry_transient=False,
                          request_tag="triage-007-n24\nsource") == '{"items": []}'
    output = capsys.readouterr().out
    assert output.count("Um modelo ficou indisponível; a tentar a alternativa seguinte.") == 1
    assert "nvidia/" not in output
    assert "respondeu em" not in output
    assert runner.state["events"][-1]["request_tag"] == "triage-007-n24_source"


def test_suggestions_use_free_cpu_and_anniversary_audit_can_wait_for_it(tmp_path, monkeypatch):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: None)
    monkeypatch.setitem(runtime.CONFIG["models"], "suggestions", [])
    clock = [100.0]
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path, clock=lambda: clock[0])
    assert runner.request("suggestions", "prompt", Pool(), lambda *args: '{"wikipedia_indices":[],"ai_suggestions":[]}') == (
        '{"wikipedia_indices":[],"ai_suggestions":[]}')
    runner.state["providers"]["cpu:" + cpu.MODEL] = {"retry_at": 220, "last_kind": "temporary"}
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    assert runner.request("anniversary_audit", "prompt", Pool(), lambda *args: '{}') == '{}'
    assert clock[0] == 220


def test_cpu_record_timeout_does_not_block_the_next_source(tmp_path, monkeypatch):
    import editorial_cpu as cpu
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: None)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    runner = runtime.EditorialRuntime("2026-12-20", root=tmp_path)
    calls = []
    def transport(provider, model, prompt, pool):
        calls.append(prompt)
        if "slow" in prompt:
            raise runtime.ProviderFailure("record_timeout")
        return '{"items":[]}'
    with pytest.raises(runtime.ProviderFailure, match="record_timeout"):
        runner.request("analysis", 'slow\n[{"idx":0}]', Pool(), transport)
    assert runner.request("analysis", 'fast\n[{"idx":0}]', Pool(), transport) == '{"items":[]}'
    with pytest.raises(runtime.ProviderFailure):
        runner.request("analysis", 'excluded\n[{"idx":0}]', Pool(), transport, exclude_providers=("cpu",))
    assert len(calls) == 2


def test_production_always_uses_free_runtime_even_without_explicit_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    runner = SimpleNamespace(state={"events": [{"model": "cloudflare:@cf/openai/gpt-oss-20b"}]},
                             request=lambda *args, **kwargs: '{"items":[{"idx":0,"ok":true}]}',
                             cache_counts=lambda *args: None)
    monkeypatch.setattr(runtime, "get_runtime", lambda *args: runner)
    pool = SimpleNamespace(chat_json=lambda *args, **kwargs: pytest.fail("Legacy provider used"))
    rows = decisions(pool, "automatic_audit", datetime(2026, 12, 17).date(), "pt", "Review", [{"title": "News"}],
                     lambda row: row.get("ok") is True, 1)
    assert rows[0]["_model"] == "cloudflare:@cf/openai/gpt-oss-20b"


def test_relevance_schema_failure_switches_model_for_unresolved_rows(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from editorial_steps import decisions
    from historical_relevance import SCORE_KEYS

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_RUNTIME_ENABLED", "1")
    monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    calls = []
    runner = SimpleNamespace(state={"events": []})

    def request(stage, prompt, pool, **kwargs):
        calls.append(kwargs)
        model = ("cloudflare:@cf/google/gemma-4-26b-a4b-it" if len(calls) == 1
                 else "cloudflare:@cf/openai/gpt-oss-20b")
        runner.state["events"].append({"stage": stage, "model": model, "result": "ok"})
        if len(calls) == 1:
            return '{"items":[]}'
        records = json.loads(prompt.rsplit("\n", 1)[1])
        items = [{"idx": row["idx"], "relevance": {
            **{key: 50 for key in SCORE_KEYS}, "justification": "Avaliação sustentada pela fonte."}}
            for row in records]
        return json.dumps({"items": items})

    runner.request = request
    runner.cache_counts = lambda *args: None
    monkeypatch.setattr(runtime, "get_runtime", lambda *args: runner)

    def valid(row):
        relevance = row.get("relevance")
        return (isinstance(relevance, dict)
                and all(type(relevance.get(key)) is int for key in SCORE_KEYS)
                and bool(relevance.get("justification")))

    result = decisions(Pool(), "analysis_relevance", date(2027, 4, 28), "pt", "Review",
                       [{"headline": "A"}, {"headline": "B"}], valid, 2)

    assert len(result) == 2
    assert all(row["_model"] == "cloudflare:@cf/openai/gpt-oss-20b" for row in result)
    assert calls[0]["avoid_models"] == set()
    assert calls[1]["avoid_models"] == {"cloudflare:@cf/google/gemma-4-26b-a4b-it"}


def test_retry_after_distinguishes_daily_budget_and_provider_delay():
    now = datetime(2026, 12, 16, 23, 55, tzinfo=timezone.utc)
    runner = SimpleNamespace(shared={"requests": runtime.CONFIG["max_requests_per_day"]})
    assert retry_after({"error": "budget_exhausted"}, runner, now) == datetime(
        2026, 12, 17, 0, 5, tzinfo=timezone.utc)
    assert retry_after({"error": "rate_limit", "retry_seconds": 7200}, runner, now) == now + timedelta(hours=2)
    runner.shared = {"requests": 100, "gemma_requests": runtime.CONFIG["max_gemma_requests_per_day"]}
    assert retry_after({"error": "budget_exhausted"}, runner, now) == datetime(
        2026, 12, 17, 0, 5, tzinfo=timezone.utc)


def test_free_capacity_accounts_for_minimum_cloudflare_reservation(monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    now = datetime(2026, 12, 16, 16, tzinfo=timezone.utc)
    minimum = minimum_cloudflare_reservation(runtime.CONFIG)
    budget = {"budget_day": "2026-12-16", "gemma_requests": runtime.CONFIG["max_gemma_requests_per_day"],
              "cloudflare_neurons_reserved": runtime.CONFIG["max_cloudflare_neurons_per_day"] - minimum + 1}
    assert daily_budget_exhausted(budget, 300, now, production=True, gemma_available=True,
                                  gemma_limit=runtime.CONFIG["max_gemma_requests_per_day"],
                                  cloudflare_available=True, cloudflare_limit=runtime.CONFIG["max_cloudflare_neurons_per_day"],
                                  cloudflare_min_reservation=minimum)
    runner = SimpleNamespace(shared=budget)
    assert retry_after({"error": "temporary"}, runner, now) == datetime(2026, 12, 17, 0, 5, tzinfo=timezone.utc)


def test_cloudflare_budget_stays_within_free_allocation():
    limit = runtime.CONFIG["max_cloudflare_neurons_per_day"]
    reserve = runtime.CONFIG["finish_reserve_cloudflare_neurons"]
    assert 0 < reserve < limit < 10_000


def test_transient_cpu_failure_can_recover_before_remote_quota_reset(monkeypatch):
    monkeypatch.setattr("editorial_cpu.enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    now = datetime(2026, 12, 16, 16, tzinfo=timezone.utc)
    runner = SimpleNamespace(shared={"gemma_requests": runtime.CONFIG["max_gemma_requests_per_day"],
                                     "gemma_pacific_requests": runtime.CONFIG["max_gemma_requests_per_day"],
                                     "cloudflare_neurons_reserved": runtime.CONFIG["max_cloudflare_neurons_per_day"],
                                     "cpu_requests": 20})
    assert retry_after({"error": "temporary", "retry_seconds": 120}, runner, now) == now + timedelta(minutes=5)


@pytest.mark.parametrize(("code", "kind"), [(3036, "budget_exhausted"), (3040, "rate_limit"),
                                            (5035, "model_unavailable")])
def test_cloudflare_documented_error_codes(code, kind):
    body = json.dumps({"errors": [{"code": code, "message": "error"}]})
    assert runtime.cloudflare_failure_kind(429, body) == kind


def test_cloudflare_daily_limit_is_not_a_rolling_24_hour_cooldown():
    assert runtime.cloudflare_failure_kind(429, '{"error":"daily quota exceeded"}') == "budget_exhausted"


def test_cloudflare_invalid_request_is_not_reclassified_as_temporary(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")

    class Response:
        ok = True
        status_code = 200
        text = "invalid request"

        @staticmethod
        def json():
            return {"success": False, "errors": [{"code": 4000, "message": "invalid request"}]}

    monkeypatch.setattr(runtime.requests, "post", lambda *args, **kwargs: Response())
    with pytest.raises(runtime.ProviderFailure) as error:
        runtime.EditorialRuntime._send("cloudflare", "@cf/model", "prompt", Pool(), stage="analysis")

    assert error.value.kind == "invalid_request"
    assert error.value.scope == "model"


def test_cpu_is_last_resort_and_is_counted_separately(tmp_path, monkeypatch):
    import editorial_cpu
    monkeypatch.setattr(editorial_cpu, "enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:" + runtime.GEMMA_MODEL])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    calls = []
    def send(provider, model, prompt, pool):
        calls.append(provider)
        if provider == "gemini":
            raise runtime.ProviderFailure("temporary", status=503)
        return '{"items":[]}'
    assert runner.request("analysis", "prompt", Pool(), send, retry_transient=False) == '{"items":[]}'
    assert calls == ["gemini", "cpu"]
    assert runner.shared["cpu_requests"] == runner.state["cpu_requests"] == 1
    assert runner.shared["gemma_pacific_requests"] == 1
    assert production_cache_allowed({"_model": "cpu:" + editorial_cpu.MODEL})


def test_cpu_limit_is_shared_across_editions(tmp_path, monkeypatch):
    import editorial_cpu
    monkeypatch.setattr(editorial_cpu, "enabled", lambda: True)
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_requests_per_day", 1)
    first = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    first.request("analysis", "prompt", Pool(), lambda *args: '{}')
    second = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        second.request("analysis", "prompt", Pool(), lambda *args: pytest.fail("CPU limit exceeded"))
    now = datetime.now(timezone.utc)
    assert daily_budget_exhausted(second.shared, 300, now, production=True, cpu_available=True, cpu_limit=1)


def test_cpu_bulk_run_limit_is_resumable_and_preserves_finishing_capacity(tmp_path, monkeypatch):
    import editorial_cpu
    monkeypatch.setattr(editorial_cpu, "enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", [])
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_requests_per_run", 2)
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_bulk_requests_per_run", 1)
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_analysis_requests_per_run", 1)
    runner = runtime.EditorialRuntime("2026-12-20", root=tmp_path / "first")
    calls = []

    def send(provider, model, prompt, pool):
        calls.append((provider, model))
        return "{}"

    assert runner.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send) == "{}"
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send,
                       retry_transient=False)
    # A bulk cap is a resumable pause, not a fabricated decision, and the
    # remaining per-run allowance can still be spent on a finishing audit.
    assert runner.request("audit", "prompt", Pool(), send) == "{}"
    assert [event["result"] for event in runner.state["events"]] == ["ok", "budget_exhausted", "ok"]
    assert calls == [("cpu", editorial_cpu.MODEL), ("cpu", editorial_cpu.MODEL)]

    recovered = runtime.EditorialRuntime("2026-12-20", root=tmp_path / "first")
    assert recovered.run_cpu_requests == 0
    assert recovered.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send) == "{}"
    assert recovered.shared["cpu_requests"] == 3


def test_cpu_run_limit_resets_on_recovery_but_daily_quota_still_wins(tmp_path, monkeypatch):
    import editorial_cpu
    monkeypatch.setattr(editorial_cpu, "enabled", lambda: True)
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [])
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_requests_per_run", 1)
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_bulk_requests_per_run", 1)
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_analysis_requests_per_run", 1)
    monkeypatch.setitem(runtime.CONFIG, "max_cpu_requests_per_day", 2)
    send = lambda *args: "{}"

    first = runtime.EditorialRuntime("2026-12-20", root=tmp_path / "first")
    assert first.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send) == "{}"
    second = runtime.EditorialRuntime("2026-12-20", root=tmp_path / "second")
    assert second.run_cpu_requests == 0
    assert second.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send) == "{}"
    third = runtime.EditorialRuntime("2026-12-20", root=tmp_path / "third")
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        third.request("analysis", 'instructions\n[{"idx":0}]', Pool(), send)
    assert third.shared["cpu_requests"] == 2


def test_repeated_gemini_503s_back_off_provider_wide(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first"])
    clock = [100.0]
    runner = runtime.EditorialRuntime("2026-12-20", root=tmp_path, clock=lambda: clock[0])
    calls = []

    def unavailable(provider, model, prompt, pool):
        calls.append(model)
        raise runtime.ProviderFailure("temporary", status=503)

    final_retry_at = None
    for attempt in range(3):
        with pytest.raises(runtime.ProviderFailure, match="temporary"):
            runner.request("analysis", "prompt", Pool(), unavailable, retry_transient=False)
        retry_at = runner.state["providers"]["provider:gemini"].get("retry_at")
        retry_at = retry_at or runner.state["providers"]["gemini:first"]["retry_at"]
        if attempt == 2:
            final_retry_at = retry_at
        else:
            clock[0] = retry_at + 1

    provider = runner.state["providers"]["provider:gemini"]
    assert provider["failure_streak"] == 3
    assert final_retry_at - clock[0] >= 120
    # A provider cooldown is recorded only after the repeated outage threshold.
    assert calls == ["first", "first", "first"]


def test_first_gemini_503_can_fall_back_to_another_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "gemini:second"])
    runner = runtime.EditorialRuntime("2026-12-20", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if model == "first":
            raise runtime.ProviderFailure("temporary", status=503)
        return "{}"

    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    assert calls == ["first", "second"]
    assert "retry_at" not in runner.state["providers"]["provider:gemini"]


def test_isolated_first_503_opens_provider_circuit_but_keeps_cross_provider_fallback(
        tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setenv("EDITORIAL_ISOLATED_PROVIDER_COOLDOWN_SECONDS", "600")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setattr("editorial_cpu.enabled", lambda: False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis",
                        ["gemini:first", "gemini:second", "nvidia:fallback"])
    clock = [100.0]
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path, clock=lambda: clock[0])
    calls = []

    def send(provider, model, prompt, pool):
        calls.append((provider, model))
        if provider == "gemini":
            raise runtime.ProviderFailure("temporary", status=503)
        return "{}"

    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    assert calls == [("gemini", "first"), ("nvidia", "fallback")]
    provider = runner.state["providers"]["provider:gemini"]
    assert provider["last_kind"] == "temporary"
    assert provider["status"] == 503
    assert provider["retry_at"] >= 700


def test_isolated_routing_does_not_repeat_a_request_after_transient_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setattr("editorial_cpu.enabled", lambda: False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first"])
    runner = runtime.EditorialRuntime("2027-04-28", root=tmp_path)
    calls = []

    def unavailable(*args):
        calls.append(1)
        raise runtime.ProviderFailure("temporary", status=503)

    with pytest.raises(runtime.ProviderFailure, match="temporary"):
        runner.request("analysis", "prompt", Pool(), unavailable)
    assert calls == [1]
    assert len([event for event in runner.state["events"] if event.get("result") == "temporary"]) == 1


def test_production_cache_requires_free_model_provenance(monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    assert production_cache_allowed({"_model": "gemini:" + runtime.GEMMA_MODEL})
    assert production_cache_allowed({"_model": "gemini:gemini-3.5-flash-lite"})
    assert production_cache_allowed({"_model": "gemini:gemini-helium"})
    assert production_cache_allowed({"_model": "gemini:gemini-4-hydrogen"})
    assert production_cache_allowed({"_model": "cloudflare:@cf/openai/gpt-oss-20b"})
    assert not production_cache_allowed({"_model": "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"})
    assert not production_cache_allowed({"_model": "gemini:gemini-unknown-paid-model"})
    assert not production_cache_allowed({})


def test_early_stages_preserve_capacity_for_finishing(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    model = "@cf/openai/gpt-oss-20b"
    for role in ("triage", "audit"):
        monkeypatch.setitem(runtime.CONFIG["models"], role, ["cloudflare:" + model])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    runner.shared["cloudflare_neurons_reserved"] = (runtime.CONFIG["max_cloudflare_neurons_per_day"]
                                                     - runtime.CONFIG["finish_reserve_cloudflare_neurons"])
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("triage", "prompt", Pool(), lambda *args: "{}")
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("audit", "prompt", Pool(), lambda *args: "{}")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["cloudflare:" + model])
    assert runner.request("global_selection", "prompt", Pool(), lambda *args: "{}") == "{}"


def test_gemini_daily_reset_uses_pacific_midnight():
    now = datetime(2026, 12, 16, 12, tzinfo=timezone.utc).timestamp()
    assert runtime.gemini_daily_reset_seconds(now) == 20 * 3600
    summer = datetime(2026, 7, 16, 12, tzinfo=timezone.utc).timestamp()
    assert runtime.gemini_daily_reset_seconds(summer) == 19 * 3600


def test_retry_delay_reads_google_rpc_without_retaining_body():
    response = SimpleNamespace(headers={"Retry-After": "12"},
                               json=lambda: {"error": {"details": [{"retryDelay": "34.5s"}]}})
    assert runtime.retry_seconds(response) == 34.5


def test_batch_retries_a_short_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:" + runtime.GEMMA_MODEL])
    now = [100.0]
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path, clock=lambda: now[0])
    calls = []

    def send(*args):
        calls.append(now[0])
        if len(calls) == 1:
            raise runtime.ProviderFailure("rate_limit", retry_at=30)
        return '{"items":[]}'

    assert runner.request("analysis", "prompt", Pool(), send, retry_transient=False) == '{"items":[]}'
    assert calls == [100, 160]


def test_nvidia_transport_requests_json_without_extended_reasoning():
    class Response:
        ok = True

        def json(self):
            return {"choices": [{"message": {"content": '{"items":[]}'}}]}

    pool = Pool()
    pool.current_index = 0
    with patch.object(runtime.requests, "post", return_value=Response()) as post:
        assert runtime.EditorialRuntime._send("nvidia", "nvidia/test", "prompt", pool) == '{"items":[]}'
    payload = post.call_args.kwargs["json"]
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]


def test_invalid_json_backs_off_before_retrying_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "nvidia:second"])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if model == "first":
            return "invalid"
        return "{}"

    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    assert calls == ["first", "second"]
    assert runner.state["providers"]["gemini:first"]["retry_at"] > runner.clock()


@pytest.mark.parametrize(("status", "body", "kind"), [
    (401, "", "credentials"), (410, "", "model_unavailable"),
    (408, "", "temporary"), (429, "requests per day", "daily_quota"),
    (429, "capacity", "rate_limit"), (503, "", "temporary"),
])
def test_failure_classification(status, body, kind):
    assert runtime.failure_kind(status, body) == kind


def test_fallback_is_saved_and_budget_is_enforced(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("CLOUDFLARE_FREE_ONLY", raising=False)
    monkeypatch.setitem(runtime.CONFIG, "max_requests_per_day", 2)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [
        "gemini:first", "nvidia:second",
    ])
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if model == "first":
            raise runtime.ProviderFailure("daily_quota")
        return '{"items":[]}'

    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    assert runner.request("analysis", "prompt", Pool(), send) == '{"items":[]}'
    assert calls == ["first", "second"]
    restored = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        restored.request("analysis", "prompt", Pool(), send)
    assert restored.state["events"][-1]["model"] == "nvidia:second"


def test_provider_budget_and_cooldown_are_shared_across_editions(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setitem(runtime.CONFIG, "max_requests_per_day", 2)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first"])
    waits = []
    monkeypatch.setattr(runtime.time, "sleep", waits.append)
    send = lambda *args: "{}"
    first = runtime.EditorialRuntime("2026-12-16", root=tmp_path / "first", clock=lambda: 100)
    first.request("analysis", "prompt", Pool(), send)
    second = runtime.EditorialRuntime("2026-12-17", root=tmp_path / "second", clock=lambda: 100)
    second.request("analysis", "prompt", Pool(), send)
    assert waits == [runtime.CONFIG["gemini_cooldown"]]
    assert second.state["requests"] == 1
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        second.request("analysis", "prompt", Pool(), send)


def test_shared_budget_recovers_legacy_edition_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG, "max_requests_per_day", 2)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first"])
    utc_day = datetime.now(timezone.utc).date().isoformat()
    for day in ("2026-12-15", "2026-12-16"):
        (tmp_path / (day + ".json")).write_text(json.dumps({
            "budget_day": utc_day, "requests": 1,
            "providers": {"gemini:first": {"next_at": 200}},
        }), encoding="utf-8")
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), lambda *args: "{}")


def test_cloudflare_requires_explicit_free_account_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.delenv("CLOUDFLARE_FREE_ONLY", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", ["cloudflare:@cf/openai/gpt-oss-20b"])
    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    with pytest.raises(runtime.ProviderFailure, match="no_available_provider"):
        runner.request("triage", "prompt", Pool(), lambda *args: "{}")
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    assert runner.request("triage", "prompt", Pool(), lambda *args: "{}") == "{}"


def test_cloudflare_has_separate_conservative_daily_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    model = "@cf/openai/gpt-oss-20b"
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", ["gemini:first", "cloudflare:" + model])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["requests"] = runtime.CONFIG["max_requests_per_day"]
    calls = []
    def send(provider, selected, prompt, pool):
        calls.append(provider)
        return "{}"
    runner.request("triage", "prompt", Pool(), send)
    assert calls == ["cloudflare"]
    reserved = runtime.cloudflare_reservation(model, "prompt")
    assert runner.shared["cloudflare_neurons_reserved"] == reserved
    assert runner.shared["cloudflare_requests"] == 1
    runner.shared["cloudflare_neurons_reserved"] = runtime.CONFIG["max_cloudflare_neurons_per_day"]
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("triage", "prompt", Pool(), send)
    assert calls == ["cloudflare"]


def test_all_configured_cloudflare_models_have_cost_reservations():
    models = {entry.split(":", 1)[1] for stage in runtime.CONFIG["models"].values()
              for entry in stage if entry.startswith("cloudflare:")}
    assert models
    for model in models:
        assert runtime.cloudflare_reservation(model, "Pedido editorial") > 0


def test_cloudflare_output_limit_matches_reserved_tokens():
    model = "@cf/google/gemma-4-26b-a4b-it"
    with patch.dict("os.environ", {"CLOUDFLARE_ACCOUNT_ID": "test", "CLOUDFLARE_API_TOKEN": "test"}), \
            patch.object(runtime.requests, "post") as post:
        post.return_value.ok = True
        post.return_value.json.return_value = {"success": True, "result": {"response": "{}"}}
        assert runtime.EditorialRuntime._send("cloudflare", model, "Teste", Pool()) == "{}"
        assert post.call_args.kwargs["json"]["max_tokens"] == runtime.CONFIG["max_cloudflare_output_tokens"]
    import math
    input_rate, output_rate = runtime.CONFIG["cloudflare_neurons_per_token"][model]
    assert runtime.cloudflare_reservation(model, "Teste") == math.ceil(
        (len("Teste".encode("utf-8")) + 256) * input_rate
        + runtime.CONFIG["max_cloudflare_output_tokens"] * output_rate)


@pytest.mark.parametrize("stage,count,expected", [
    ("triage", 24, 2944), ("analysis", 1, 1362), ("audit", 4, 1344),
    ("audit_reconsider_single", 1, 624), ("proofread", 5, 3072),
])
def test_cloudflare_reserves_the_same_stage_output_limit_it_sends(stage, count, expected):
    import math
    model = "@cf/openai/gpt-oss-20b"
    prompt = "Editorial decision\n" + json.dumps([{"idx": i} for i in range(count)])
    with patch.dict("os.environ", {"CLOUDFLARE_ACCOUNT_ID": "test", "CLOUDFLARE_API_TOKEN": "test"}), \
            patch.object(runtime.requests, "post") as post:
        post.return_value.ok = True
        post.return_value.json.return_value = {"success": True, "result": {"response": "{}"}}
        runtime.EditorialRuntime._send("cloudflare", model, prompt, Pool(), stage=stage)
    assert post.call_args.kwargs["json"]["max_tokens"] == expected
    input_rate, output_rate = runtime.CONFIG["cloudflare_neurons_per_token"][model]
    assert runtime.cloudflare_reservation(model, prompt, stage) == math.ceil(
        (len(prompt.encode("utf-8")) + 256) * input_rate + expected * output_rate)


def test_cloudflare_unknown_or_malformed_prompt_keeps_full_output_limit():
    maximum = runtime.CONFIG["max_cloudflare_output_tokens"]
    assert runtime.cloudflare_output_limit(runtime.CONFIG, "audit", "invalid") == maximum
    assert runtime.cloudflare_output_limit(runtime.CONFIG, "suggestions", "[]") == maximum
    assert runtime.cloudflare_output_limit(runtime.CONFIG, "shadow_comparison", "compact prompt") == 768


def test_cloudflare_reconciles_reported_usage_and_keeps_failed_reservations(tmp_path, monkeypatch):
    model = "@cf/google/gemma-4-26b-a4b-it"
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "triage", ["cloudflare:" + model])
    runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    assert runner.request("triage", "prompt", Pool(), lambda *args: runtime.MeteredResponse('{}', 3.2)) == '{}'
    assert runner.shared["cloudflare_neurons_reserved"] == 5
    assert runner.request("triage", "prompt", Pool(), lambda *args: '{}') == '{}'
    assert runner.shared["cloudflare_neurons_reserved"] == 5 + runtime.cloudflare_reservation(model, "prompt")


def test_cloudflare_quota_failure_preserves_finish_reserve(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    model = "@cf/openai/gpt-oss-20b"
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["cloudflare:" + model])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path, clock=lambda: 1000)
    runner.shared["cloudflare_neurons_reserved"] = 1200

    def exhausted(*args):
        raise runtime.ProviderFailure("budget_exhausted", status=429, scope="provider")

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), exhausted)

    assert runner.shared["cloudflare_neurons_reserved"] == (
        1200 + runtime.cloudflare_reservation(model, "prompt", "analysis"))
    assert runner.state["providers"]["provider:cloudflare"]["last_kind"] == "budget_exhausted"


def test_isolated_shadow_comparison_can_use_reserved_cloudflare_capacity(tmp_path, monkeypatch):
    model = "@cf/openai/gpt-oss-20b"
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", ["cloudflare:" + model])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path, clock=lambda: 1000)
    runner.shared["cloudflare_neurons_reserved"] = 8894

    result = runner.request("shadow_comparison", "compact comparison prompt", Pool(),
                            lambda *args: "{}", only_provider="cloudflare", max_attempts=1)

    assert result == "{}"
    assert runner.shared["cloudflare_neurons_reserved"] > 8894


def test_isolated_shadow_comparison_prefers_reserved_cloudflare_route(tmp_path, monkeypatch):
    model = "@cf/openai/gpt-oss-20b"
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr("editorial_cpu.enabled", lambda: True)
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", [
        "gemini:gemini-4-hydrogen", "cloudflare:" + model,
    ])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path, clock=lambda: 1000)
    runner.shared["cloudflare_neurons_reserved"] = 8894
    calls = []

    def send(provider, selected_model, prompt, pool):
        calls.append((provider, selected_model))
        return "{}"

    runner.request("shadow_comparison", "compact comparison prompt", Pool(), send, max_attempts=1)

    assert calls == [("cloudflare", model)]
    assert runner.shared["cloudflare_neurons_reserved"] <= runtime.CONFIG["max_cloudflare_neurons_per_day"]


def test_production_shadow_comparison_keeps_cloudflare_finish_reserve(tmp_path, monkeypatch):
    model = "@cf/openai/gpt-oss-20b"
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.delenv("EDITORIAL_ISOLATED_ROUTING", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", ["cloudflare:" + model])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path, clock=lambda: 1000)
    runner.shared["cloudflare_neurons_reserved"] = 8894

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("shadow_comparison", "compact comparison prompt", Pool(),
                       lambda *args: "{}", only_provider="cloudflare", max_attempts=1)


def test_restoring_cloudflare_cooldown_does_not_consume_local_reserve(tmp_path, monkeypatch):
    shared_path = tmp_path / "provider-budget.json"
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(shared_path))
    now = time.time()
    today = datetime.now(timezone.utc).date().isoformat()
    shared_path.write_text(json.dumps({
        "budget_day": today,
        "gemma_budget_day": runtime.gemma_budget_day(),
        "requests": 10,
        "cloudflare_requests": 3,
        "cloudflare_neurons_reserved": 1200,
        "providers": {"provider:cloudflare": {
            "retry_at": now + 3600, "last_kind": "budget_exhausted"}},
    }), encoding="utf-8")

    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)

    assert runner.shared["cloudflare_neurons_reserved"] == 1200
    assert runner.shared["providers"]["provider:cloudflare"]["last_kind"] == "budget_exhausted"


@pytest.mark.parametrize("model", ["@cf/openai/gpt-oss-20b", "@cf/openai/gpt-oss-120b"])
def test_cloudflare_transport_extracts_neuron_meter(model):
    with patch.dict("os.environ", {"CLOUDFLARE_ACCOUNT_ID": "test", "CLOUDFLARE_API_TOKEN": "test"}), \
            patch.object(runtime.requests, "post") as post:
        post.return_value.ok = True
        post.return_value.json.return_value = {"success": True, "result": {
            "choices": [{"message": {"content": "{}"}}], "usage": {"neurons": 3.2}}}
        assert runtime.EditorialRuntime._send("cloudflare", model, "Teste", Pool()) == runtime.MeteredResponse("{}", 3.2)
        payload = post.call_args.kwargs["json"]
        assert payload["response_format"] == {"type": "json_object"}
        assert payload["reasoning_effort"] == "low"


@pytest.mark.parametrize(("model", "settings"), [
    ("@cf/google/gemma-4-26b-a4b-it", {"chat_template_kwargs": {"enable_thinking": False}}),
])
def test_cloudflare_structured_output_limits_reasoning(model, settings):
    with patch.dict("os.environ", {"CLOUDFLARE_ACCOUNT_ID": "test", "CLOUDFLARE_API_TOKEN": "test"}), \
            patch.object(runtime.requests, "post") as post:
        post.return_value.ok = True
        post.return_value.json.return_value = {"success": True, "result": {
            "choices": [{"message": {"content": "{}"}}]}}
        assert runtime.EditorialRuntime._send("cloudflare", model, "Teste", Pool()) == "{}"
        payload = post.call_args.kwargs["json"]
        assert payload["response_format"] == {"type": "json_object"}
        for key, value in settings.items():
            assert payload[key] == value


def test_cloudflare_vision_sends_image_and_reserves_input_tokens(tmp_path, monkeypatch):
    model = "@cf/google/gemma-4-26b-a4b-it"
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("CLOUDFLARE_FREE_ONLY", "1")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    runner = runtime.EditorialRuntime("2026-12-18", root=tmp_path)
    runner.request("vision", "prompt", None, lambda *args: '{}', only_provider="cloudflare",
                   extra_input_tokens=4096)
    assert runner.shared["cloudflare_neurons_reserved"] == runtime.cloudflare_reservation(model, "prompt", "vision", 4096)
    with patch.object(runtime.requests, "post") as post:
        post.return_value.ok = True
        post.return_value.json.return_value = {"success": True, "result": {"choices": [{"message": {"content": "{}"}}]}}
        runtime.EditorialRuntime._send("cloudflare", model, "prompt", None, stage="vision", image_data="abcd")
        payload = post.call_args.kwargs["json"]
        assert payload["max_tokens"] == 1200
        assert payload["messages"][0]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,abcd"


def test_production_does_not_use_nvidia_developer_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", ["nvidia:first", "gemini:gemini-3.8-flash", "gemini:" + runtime.GEMMA_MODEL])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    calls = []
    def send(provider, model, prompt, pool):
        calls.append((provider, model))
        return "{}"
    runner.request("audit", "prompt", Pool(), send)
    assert calls == [("gemini", runtime.GEMMA_MODEL)]


def test_gemma_free_model_has_bounded_separate_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:" + runtime.GEMMA_MODEL])
    monkeypatch.setitem(runtime.CONFIG, "max_gemma_requests_per_day", 1)
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["requests"] = runtime.CONFIG["max_requests_per_day"]
    assert runner.request("analysis", "prompt", Pool(), lambda *args: "{}") == "{}"
    assert runner.shared["gemma_requests"] == 1
    assert runtime.gemini_generation_config(runtime.GEMMA_MODEL, 100)["thinkingConfig"] == {"thinkingLevel": "minimal"}
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), lambda *args: "{}")


def test_temporary_outage_is_not_hidden_by_an_exhausted_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis",
                        ["gemini:gemma-4-31b-it", "gemini:" + runtime.GEMMA_MODEL])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["gemma_model_requests"][runtime.GEMMA_MODEL] = runtime.CONFIG["max_gemma_model_requests_per_day"]
    runner.shared["gemma_requests"] = runtime.CONFIG["max_gemma_model_requests_per_day"]

    def unavailable(*args):
        raise runtime.ProviderFailure("temporary", status=503)

    with pytest.raises(runtime.ProviderFailure, match="temporary") as error:
        runner.request("analysis", "prompt", Pool(), unavailable, retry_transient=False)
    assert error.value.retry_at >= 30


@pytest.mark.parametrize("production", [True, False])
def test_vision_uses_free_only_models(monkeypatch, production):
    from gemini_vision import _active_models
    if production:
        monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    else:
        monkeypatch.delenv("EDITORIAL_PRODUCTION", raising=False)
    monkeypatch.setenv("GEMINI_VISION_MODEL", "gemini-3.8-flash")
    assert _active_models() == [runtime.GEMMA_MODEL, "gemma-4-31b-it"]


def test_independent_review_prefers_a_different_free_model(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    first, second = "gemini:" + runtime.GEMMA_MODEL, "gemini:gemma-4-31b-it"
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", [first, second])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    runner.request("audit", "prompt", Pool(), send, avoid_providers={"gemini"}, avoid_models={first})
    assert calls == ["gemma-4-31b-it"]
    assert runner.shared["gemma_requests"] == 1
    assert runtime.gemini_generation_config("gemma-4-31b-it", 100)["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_gemma_model_limit_falls_back_to_other_free_model(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    first, second = runtime.GEMMA_MODEL, "gemma-4-31b-it"
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:" + first, "gemini:" + second])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    limit = runtime.CONFIG["max_gemma_model_requests_per_day"]
    runner.shared["gemma_requests"] = limit
    runner.shared["gemma_model_requests"][first] = limit
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    runner.request("analysis", "prompt", Pool(), send)
    assert calls == [second]
    assert runner.shared["gemma_model_requests"][second] == 1


def test_gemma_budget_survives_utc_midnight_and_resets_at_pacific_midnight(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    today = datetime.now(timezone.utc).date()
    prior = (today - timedelta(days=1)).isoformat()
    monkeypatch.setattr(runtime, "gemma_budget_day", lambda: prior)
    (tmp_path / "_providers.json").write_text(json.dumps({
        "budget_day": prior, "requests": 5, "gemma_requests": 5,
        "gemma_budget_day": prior, "gemma_pacific_requests": 5,
        "gemma_model_requests": {runtime.GEMMA_MODEL: 5},
    }), encoding="utf-8")
    runner = runtime.EditorialRuntime(today, root=tmp_path)
    assert runner.shared["gemma_requests"] == 0
    assert runner.shared["gemma_pacific_requests"] == 5
    assert runner.shared["gemma_model_requests"][runtime.GEMMA_MODEL] == 5
    runner.save()
    monkeypatch.setattr(runtime, "gemma_budget_day", lambda: today.isoformat())
    runner = runtime.EditorialRuntime(today, root=tmp_path)
    assert runner.shared["gemma_pacific_requests"] == 0
    assert not any(runner.shared["gemma_model_requests"].values())


def test_legacy_carried_gemma_counts_expire_at_pacific_reset():
    legacy = {"budget_day": "2026-12-17", "gemma_requests": 0,
              "gemma_model_requests": {runtime.GEMMA_MODEL: 100}}
    assert runtime.recorded_gemma_day(legacy) == "2026-12-16"
    assert runtime.gemma_budget_day(datetime(2026, 12, 17, 7, 59, tzinfo=timezone.utc)) == "2026-12-16"
    assert runtime.gemma_budget_day(datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)) == "2026-12-17"


def test_budget_retry_released_when_google_quota_resets():
    now = datetime(2026, 12, 17, 8, 1, tzinfo=timezone.utc)
    states = {now.date(): {"status": "recovery_pending", "error": "budget_exhausted",
                           "retry_after": "2026-12-18T00:05:00+00:00"}}
    budget = {"budget_day": "2026-12-17", "gemma_budget_day": "2026-12-16"}
    release_budget_retries(states, budget, now)
    assert states[now.date()]["retry_after"] == now.isoformat()


def test_hydrogen_has_a_separate_bounded_reserve(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:old", "gemini:gemini-4-hydrogen"])
    monkeypatch.setitem(runtime.CONFIG, "max_gemini_hydrogen_requests_per_day", 1)
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["requests"] = runtime.CONFIG["max_requests_per_day"]
    calls = []
    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"
    runner.request("analysis", "prompt", Pool(), send)
    assert calls == ["gemini-4-hydrogen"]
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), send)
    assert runner.shared["gemini_hydrogen_requests"] == 1


def test_global_selection_cpu_timeout_opens_run_local_circuit(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setattr("editorial_cpu.enabled", lambda: True)
    cpu_model = "cpu:" + __import__("editorial_cpu").MODEL
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [cpu_model])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    calls = []

    def timeout(*args):
        calls.append(args[0])
        raise runtime.ProviderFailure("record_timeout")

    with pytest.raises(runtime.ProviderFailure, match="record_timeout"):
        runner.request("global_selection", "prompt", Pool(), timeout, request_tag="lot_1")
    with pytest.raises(runtime.ProviderFailure, match="record_timeout"):
        runner.request("global_selection", "prompt", Pool(), timeout, request_tag="lot_2")
    assert len(calls) == 1
    assert runner.state["events"][-1]["reason"] == "cpu_stage_circuit_open"


def test_isolated_deep_cpu_timeout_opens_stage_circuit(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setattr("editorial_cpu.enabled", lambda: True)
    cpu_model = "cpu:" + __import__("editorial_cpu").MODEL
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis_relevance", [cpu_model])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    calls = []

    def timeout(*args):
        calls.append(args[0])
        raise runtime.ProviderFailure("record_timeout")

    with pytest.raises(runtime.ProviderFailure, match="record_timeout"):
        runner.request("analysis_relevance", "prompt", Pool(), timeout, request_tag="relevance_1")
    calls_after_timeout = len(calls)
    cpu_calls_after_timeout = calls.count("cpu")
    with pytest.raises(runtime.ProviderFailure, match="record_timeout"):
        runner.request("analysis_relevance", "prompt", Pool(), timeout, request_tag="relevance_2")
    assert calls_after_timeout > 0
    assert len(calls) >= calls_after_timeout
    assert calls.count("cpu") == cpu_calls_after_timeout == 1
    assert runner.state["events"][-1]["reason"] == "cpu_stage_circuit_open"


def test_isolated_route_uses_one_remote_and_cpu_fallback(tmp_path, monkeypatch):
    import editorial_cpu as cpu

    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(cpu, "enabled", lambda: True)
    monkeypatch.setattr(cpu, "seconds_remaining", lambda: None)
    monkeypatch.setattr(runtime, "cloudflare_enabled", lambda: True)
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", [
        "gemini:primary", "cloudflare:second", "gemini:third",
    ])
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    calls = []

    def transport(provider, model, prompt, pool):
        calls.append(f"{provider}:{model}")
        if provider == "gemini":
            raise runtime.ProviderFailure("temporary")
        return "{}"

    assert runner.request("audit", "prompt", Pool(), transport, retry_transient=False) == "{}"

    assert calls == ["gemini:primary", "cpu:" + cpu.MODEL]


def test_flash_lite_production_reserves_final_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [
        "gemini:gemini-3.5-flash-lite",
    ])
    monkeypatch.setitem(runtime.CONFIG, "max_gemini_flash_lite_requests_per_day", 3)
    monkeypatch.setitem(runtime.CONFIG, "finish_reserve_gemini_flash_lite_requests", 1)
    monkeypatch.setitem(runtime.CONFIG["provider_daily_request_limits"], "gemini", 10)
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["gemini_flash_lite_requests"] = 2
    runner.shared["provider_requests"]["gemini"] = 2
    runner.shared["requests"] = 2
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), send)
    assert calls == []


def test_flash_lite_explicit_test_use_reserves_final_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "0")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", [
        "gemini:gemini-3.5-flash-lite",
    ])
    monkeypatch.setitem(runtime.CONFIG, "max_gemini_flash_lite_requests_per_day", 3)
    monkeypatch.setitem(runtime.CONFIG, "finish_reserve_gemini_flash_lite_requests", 1)
    monkeypatch.setitem(runtime.CONFIG["provider_daily_request_limits"], "gemini", 10)
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    runner.shared["gemini_flash_lite_requests"] = 2
    runner.shared["provider_requests"]["gemini"] = 2
    runner.shared["requests"] = 2
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), send)
    assert runner.request("global_selection", "prompt", Pool(), send) == "{}"
    assert calls == ["gemini-3.5-flash-lite"]
    assert runner.shared["gemini_flash_lite_requests"] == 3


def test_free_flash_lite_model_is_available_in_bulk_triage_and_finish_stages():
    for role in ("triage", "analysis", "audit", "draft", "proofread", "suggestions", "translation"):
        assert "gemini:gemini-3.5-flash-lite" in runtime.CONFIG["models"][role]
    assert runtime.CONFIG["models"]["triage"][0] == "gemini:gemini-helium"


def test_helium_is_free_allowlisted_and_has_a_separate_daily_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("EDITORIAL_PRODUCTION", "1")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:gemini-helium"])
    monkeypatch.setitem(runtime.CONFIG, "max_gemini_helium_requests_per_day", 1)
    monkeypatch.setitem(runtime.CONFIG["provider_daily_request_limits"], "gemini", 5)
    runner = runtime.EditorialRuntime("2027-03-12", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    assert production_cache_allowed({"_model": "gemini:gemini-helium"})
    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), send)
    assert calls == ["gemini-helium"]
    assert runner.shared["gemini_helium_requests"] == 1


def test_editorial_batches_fit_cpu_fallback_limits():
    from editorial_cpu import max_items
    assert runtime.CONFIG["triage_batch"] <= max_items("triage")
    assert runtime.CONFIG["analysis_batch"] <= max_items("analysis")


def test_flash_lite_daily_counter_survives_utc_midnight_and_resets_at_google_quota_day(tmp_path, monkeypatch):
    shared_path = tmp_path / "provider-budget.json"
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", str(shared_path))
    monkeypatch.setattr(runtime, "gemma_budget_day", lambda: "2026-12-16")
    shared_path.write_text(json.dumps({
        "budget_day": "2026-12-16",
        "gemma_budget_day": "2026-12-16",
        "requests": 4,
        "gemini_flash_lite_requests": 42,
    }), encoding="utf-8")
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    assert runner.shared["gemini_flash_lite_requests"] == 42
    runner.save()

    monkeypatch.setattr(runtime, "gemma_budget_day", lambda: "2026-12-17")
    reset_runner = runtime.EditorialRuntime("2026-12-17", root=tmp_path)
    assert reset_runner.shared["gemini_flash_lite_requests"] == 0


def test_transient_failure_retries_after_short_backoff(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:gemini-4-hydrogen"])
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    clock = [100.0]
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path, clock=lambda: clock[0])
    calls = []
    def send(provider, model, prompt, pool):
        calls.append(model)
        if len(calls) == 1:
            raise runtime.ProviderFailure("temporary", status=503)
        return "{}"
    assert runner.request("analysis", "prompt", Pool(), send) == "{}"
    assert len(calls) == 2
    assert runner.state["events"][0]["http_status"] == 503


def test_provider_limits_are_independent_and_legacy_usage_is_conservative(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "nvidia:second"])
    day = datetime.now(timezone.utc).date().isoformat()
    (tmp_path / "2026-12-16.json").write_text(json.dumps({
        "budget_day": day, "requests": 5,
        "events": [{"model": "gemini:first"}, {"model": "nvidia:second"}],
    }), encoding="utf-8")
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    assert runner.shared["provider_requests"] == {"gemini": 4, "nvidia": 4}
    monkeypatch.setitem(runtime.CONFIG["provider_daily_request_limits"], "gemini", 4)
    monkeypatch.setitem(runtime.CONFIG["provider_daily_request_limits"], "nvidia", 5)
    calls = []
    def send(provider, model, prompt, pool):
        calls.append(provider)
        return "{}"
    runner.request("analysis", "prompt", Pool(), send)
    assert calls == ["nvidia"]
    with pytest.raises(runtime.ProviderFailure, match="budget_exhausted"):
        runner.request("analysis", "prompt", Pool(), send)


def test_gemini_hydrogen_configuration_and_thought_filtering(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    class Response:
        ok = True
        def json(self):
            return {"candidates": [{"content": {"parts": [
                {"thought": True, "text": "private reasoning"}, {"text": '{"items":[]}'},
            ]}}]}
    with patch.object(runtime.requests, "post", return_value=Response()) as post:
        assert runtime.EditorialRuntime._send("gemini", "gemini-4-hydrogen", "prompt", Pool()) == '{"items":[]}'
    assert post.call_args.kwargs["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert "thinkingConfig" not in runtime.gemini_generation_config("gemini-3.8-flash", 100)


def test_isolated_remote_timeout_caps_slow_gemma_requests(monkeypatch):
    monkeypatch.setenv("EDITORIAL_ISOLATED_ROUTING", "1")
    monkeypatch.setenv("EDITORIAL_ISOLATED_REMOTE_TIMEOUT_SECONDS", "17")
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    class Response:
        ok = True

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    with patch.object(runtime.requests, "post", return_value=Response()) as post:
        assert runtime.EditorialRuntime._send("gemini", "gemma-4-31b-it", "prompt", Pool()) == "{}"
    assert post.call_args.kwargs["timeout"] == 17


def test_provider_policy_change_preserves_validated_cache(tmp_path, monkeypatch):
    from editorial_steps import decisions
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDITORIAL_RUNTIME_ENABLED", raising=False)
    class CachedPool:
        calls = 0
        def chat_json(self, *args, **kwargs):
            self.calls += 1
            return '{"items":[{"idx":0,"valid":true}]}'
    pool = CachedPool()
    args = (pool, "analysis", date(2026, 12, 16), "pt", "same instructions",
            [{"headline": "source"}], lambda row: row.get("valid") is True, 1)
    assert decisions(*args)[0]["valid"]
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:another-model"])
    assert decisions(*args)[0]["valid"]
    assert pool.calls == 1


def test_moderate_options_are_never_automatically_recommended_or_approved():
    option = {"audience_scope": "portugal", "audience_interest_score": 65,
              "editorial_tier": "lower_relevance",
              "relevance": {"weighted_score": 30},
              "independent_editorial_review": {"interest": 65, "source_match": True,
                                                "current_relevance": True}}
    assert _safe_lower_interest(option)
    assert shadow_recommendation([option]) is None
    assert not eligible_option(option, {}, "automatic")
    assert not _safe_lower_interest(dict(option, audience_scope="international"))


def test_scheduler_prioritizes_requests_and_retries_only_when_due():
    today = date(2026, 12, 15)
    posts = [{"date": str(today), "lang": "pt", "slot": 1,
              "review_action": "regenerate"}]
    assert select(posts, {}, today) == today
    state = {"status": "recovery_pending",
             "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    assert select(posts, {today: state}, today, recovery=True) is None
    state["retry_after"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert select(posts, {today: state}, today, recovery=True) == today


def test_scheduler_retries_ready_verified_review_only_after_archive_cooldown(monkeypatch):
    from scripts import select_editorial_day as scheduler
    monkeypatch.setattr(scheduler, "needs_day_quality_refresh", lambda _posts: False)
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION
    today = date(2026, 12, 15)
    target_day = today + timedelta(days=1)
    now = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
    posts = [
        {"id": f"pt_{target_day}_{slot}", "date": str(target_day), "lang": "pt", "slot": slot,
         "status": "approved", "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
         "editorial_selection_version": EDITORIAL_SELECTION_VERSION, "archive_scan_pending": True,
         "options": [{"title": f"Opção {slot}-{i}", "editorial_tier": "high"} for i in range(5)],
         "external_suggestions": [{"title": f"Sugestão {i}"} for i in range(3)]}
        for slot in (1, 2)
    ]
    state = {"status": "ready", "archive_retry": True,
             "retry_after": (now + timedelta(minutes=30)).isoformat()}
    assert select(posts, {target_day: state}, today, now=now) != target_day
    assert select(posts, {target_day: state}, today, now=now + timedelta(minutes=31)) == target_day


def test_scheduled_recovery_does_not_block_next_edition():
    today = date(2026, 12, 16)
    state = {"status": "recovery_pending",
             "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    assert select_scheduled([], {today: state}, today) == today + timedelta(days=1)
    assert select_scheduled([], {today: state}, today, recovery_only=True) is None


def test_scheduled_generation_starts_tomorrow_and_skips_today_recovery():
    today = date(2026, 12, 18)
    state = {"status": "recovery_pending", "retry_after": "2020-01-01T00:00:00+00:00"}
    assert scheduled_start(today) == date(2026, 12, 19)
    assert select_scheduled([], {today: state}, scheduled_start(today)) == date(2026, 12, 19)
    assert select_scheduled([], {today: state}, scheduled_start(today), recovery_only=True) is None


def test_interrupted_run_gets_a_stable_retry_time_and_preserves_regeneration():
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    day = date(2026, 12, 18)
    state = {"status": "in_progress", "regenerate_pending": True,
             "started_at": "2026-12-18T10:00:00+00:00"}
    states = {day: state}
    assert recover_interrupted_runs(states, now) == (day,)
    assert state["status"] == "recovery_pending"
    assert state["error"] == "interrupted"
    assert state["regenerate_pending"] is True
    assert state["retry_after"] == "2026-12-18T10:15:00+00:00"
    retry_after = state["retry_after"]
    recover_interrupted_runs(states, now + timedelta(hours=1))
    assert state["retry_after"] == retry_after


def test_interrupted_run_obeys_cooldown_and_recovery_only_mode():
    today = date(2026, 12, 18)
    state = {"status": "in_progress", "started_at": "2026-12-18T11:55:00+00:00",
             "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    states = {today: state}
    assert select_scheduled([], states, today, recovery_only=True,
                            recovery_today=today) is None
    assert state["status"] == "recovery_pending"
    state["retry_after"] = "2020-01-01T00:00:00+00:00"
    assert select_scheduled([], states, today, recovery_only=True,
                            recovery_today=today) == today


def test_interrupted_run_can_resume_today_but_past_runs_do_not_cross_date_boundary():
    today = date(2026, 12, 18)
    same_day = {"status": "in_progress", "started_on": "2026-12-18",
                "started_at": "2020-01-01T00:00:00+00:00"}
    assert select_scheduled([], {today: same_day}, today,
                            recovery_only=True, recovery_today=today) == today
    past = {"status": "in_progress", "started_on": "2026-12-17",
            "started_at": "2020-01-01T00:00:00+00:00"}
    assert select_scheduled([], {date(2026, 12, 17): past}, today,
                            recovery_only=True, recovery_today=today) is None


def test_legacy_interrupted_record_without_start_does_not_regenerate_today():
    today = date(2026, 12, 18)
    states = {today: {"status": "in_progress", "regenerate_pending": True}}
    assert select_scheduled([], states, scheduled_start(today), recovery_only=True,
                            recovery_today=today) is None
    assert select_scheduled([], states, scheduled_start(today), recovery_today=today) == date(2026, 12, 19)


def test_ready_state_is_not_reclassified_as_interrupted():
    day = date(2026, 12, 18)
    state = {"status": "ready", "started_at": "2026-12-18T10:00:00+00:00"}
    assert recover_interrupted_runs({day: state}, datetime(2026, 12, 18, 12,
                                                           tzinfo=timezone.utc)) == ()
    assert state == {"status": "ready", "started_at": "2026-12-18T10:00:00+00:00"}


def test_scheduled_recovery_can_finish_an_edition_started_before_its_date():
    today = date(2026, 12, 19)
    state = {"status": "recovery_pending", "started_on": "2026-12-18",
             "retry_after": "2020-01-01T00:00:00+00:00"}
    assert select_scheduled([], {today: state}, scheduled_start(today), recovery_today=today) == today
    assert select_scheduled([], {today: state}, scheduled_start(today), True, recovery_today=today) == today
    for started in ("", "2026-12-19", None):
        state["started_on"] = started
        assert select_scheduled([], {today: state}, scheduled_start(today), True, recovery_today=today) is None


@pytest.mark.parametrize("count", [5, 10, 36, 120, 241])
def test_stratified_selection_preserves_every_record(count):
    from editorial_steps import _select_triage_group

    records = [{"url": f"https://example.org/{i}", "year": str(1990 + i % 30),
                "_local_editorial_rank": {"score": i % 100}} for i in range(count)]
    selected, reserve = _select_triage_group(records, 120, "2026-12-15")
    assert len(selected) == min(count, 120)
    assert len({id(r) for r in selected + reserve}) == count


def test_audit_prefers_a_different_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", ["nvidia:first", "gemini:second"])
    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(provider)
        return "{}"

    runner.request("audit", "prompt", Pool(), send, avoid_providers={"nvidia"})
    assert calls == ["gemini"]


def test_long_cooldown_uses_an_available_alternative(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["nvidia:first", "gemini:second"])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path, clock=lambda: 100)
    runner.state["providers"]["provider:nvidia"] = {"next_at": 190}
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        return "{}"

    runner.request("analysis", "prompt", Pool(), send)
    assert calls == ["second"]


def test_same_provider_without_review_evidence_cannot_be_approved():
    option = {"independent_editorial_review": {"same_provider_fallback": True}}
    assert not eligible_option(option, date(2026, 12, 15), "autonomous")


def test_invalid_model_request_can_fall_back_and_json_is_repaired(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "nvidia:second"])
    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)

    def send(provider, model, prompt, pool):
        if provider == "gemini":
            raise runtime.ProviderFailure("invalid_request")
        return '<think>reason</think>```json\n{"items":[]}\n```'

    assert '"items"' in runner.request("analysis", "prompt", Pool(), send)
    assert [event["result"] for event in runner.state["events"]] == ["invalid_request", "ok"]


def test_semantically_invalid_json_can_fall_back_to_another_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first", "nvidia:second"])
    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(model)
        if model == "first":
            return '{"selected":[0,0]}'
        return '{"selected":[0,1]} '

    valid_selection = lambda value: (isinstance(value, dict)
                                     and value.get("selected") == [0, 1])
    assert runner.request("analysis", "prompt", Pool(), send, max_attempts=1,
                          response_validator=valid_selection) == '{"selected":[0,1]} '
    assert calls == ["first", "second"]
    assert [event["result"] for event in runner.state["events"]] == ["invalid_json", "ok"]


def test_global_selection_does_not_auto_route_to_timed_out_cpu_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "analysis", ["gemini:first"])
    monkeypatch.setattr("editorial_cpu.enabled", lambda: True)
    runner = runtime.EditorialRuntime("2026-12-15", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append((provider, model))
        return '{"selected":[0]}'

    valid_selection = lambda value: isinstance(value, dict) and value.get("selected") == [0, 1]
    with pytest.raises(runtime.ProviderFailure, match="invalid_json"):
        runner.request("global_selection", "prompt", Pool(), send, max_attempts=1,
                       response_validator=valid_selection)
    assert calls == [("gemini", "first")]


def test_proofreading_can_use_nvidia_when_gemini_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setitem(runtime.CONFIG["models"], "proofread", ["gemini:first"])
    monkeypatch.setitem(runtime.CONFIG["models"], "audit", ["nvidia:second"])
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path)
    calls = []

    def send(provider, model, prompt, pool):
        calls.append(provider)
        if provider == "nvidia":
            raise runtime.ProviderFailure("temporary")
        return "{}"

    assert runner.request("proofread", "prompt", Pool(), send) == "{}"
    assert calls == ["nvidia", "gemini"]


def test_vision_can_limit_transient_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setitem(runtime.CONFIG["models"], "vision", ["gemini:" + runtime.GEMMA_MODEL])
    now = [1000.0]
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    runner = runtime.EditorialRuntime("2026-12-16", root=tmp_path, clock=lambda: now[0])
    calls = []

    def unavailable(*args):
        calls.append(1)
        raise runtime.ProviderFailure("temporary", status=503)

    with pytest.raises(runtime.ProviderFailure, match="temporary"):
        runner.request("vision", "prompt", None, unavailable, only_provider="gemini", max_attempts=2)
    assert len(calls) == 2
