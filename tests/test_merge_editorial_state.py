from scripts.merge_editorial_state import merge_budget, merge_state


def test_merge_keeps_separate_gemma_model_counts():
    base = {"budget_day": "2026-12-16", "requests": 5, "gemma_requests": 5,
            "gemma_model_requests": {"26b": 3, "31b": 2}}
    current = dict(base, requests=6, gemma_requests=6, gemma_model_requests={"26b": 4, "31b": 2})
    generated = dict(base, requests=7, gemma_requests=7, gemma_model_requests={"26b": 3, "31b": 4})
    result = merge_budget(base, current, generated)
    assert result["gemma_model_requests"] == {"26b": 4, "31b": 4}


def test_merge_keeps_cloudflare_reservations_from_both_runs():
    base = {"budget_day": "2026-12-16", "requests": 10,
            "cloudflare_requests": 2, "cloudflare_neurons_reserved": 500}
    current = dict(base, requests=11, cloudflare_requests=3, cloudflare_neurons_reserved=700)
    generated = dict(base, requests=12, cloudflare_requests=4, cloudflare_neurons_reserved=1000)
    merged = merge_budget(base, current, generated)
    assert merged["requests"] == 13
    assert merged["cloudflare_requests"] == 5
    assert merged["cloudflare_neurons_reserved"] == 1200


def test_merge_keeps_provider_counts_from_both_runs():
    base = {"budget_day": "2026-12-16", "requests": 5, "provider_requests": {"gemini": 3, "nvidia": 2}}
    current = dict(base, requests=6, provider_requests={"gemini": 4, "nvidia": 2})
    generated = dict(base, requests=7, provider_requests={"gemini": 3, "nvidia": 4})
    merged = merge_budget(base, current, generated)
    assert merged["provider_requests"] == {"gemini": 4, "nvidia": 4}
    assert merged["requests"] == 8


def test_merge_keeps_flash_lite_daily_requests_from_both_runs():
    base = {"budget_day": "2026-12-16", "requests": 5,
            "gemini_flash_lite_requests": 2}
    current = dict(base, requests=6, gemini_flash_lite_requests=3)
    generated = dict(base, requests=7, gemini_flash_lite_requests=4)
    merged = merge_budget(base, current, generated)
    assert merged["gemini_flash_lite_requests"] == 5


def test_budget_preserves_concurrent_usage_and_longest_cooldown():
    base = {"budget_day": "2026-12-16", "requests": 5, "providers": {}}
    current = {"budget_day": "2026-12-16", "requests": 8,
               "providers": {"gemini": {"next_at": 30}}}
    generated = {"budget_day": "2026-12-16", "requests": 12,
                 "providers": {"gemini": {"next_at": 20, "retry_at": 50, "last_kind": "rate_limit"}}}
    merged = merge_budget(base, current, generated)
    assert merged["requests"] == 15
    assert merged["providers"]["gemini"] == {"next_at": 30, "retry_at": 50, "last_kind": "rate_limit"}


def test_budget_does_not_restore_yesterday():
    current = {"budget_day": "2026-12-17", "requests": 2}
    assert merge_budget({}, current, {"budget_day": "2026-12-16", "requests": 30}) == current


def test_merge_keeps_pacific_usage_across_utc_midnight():
    base = {"budget_day": "2026-12-16", "gemma_budget_day": "2026-12-16", "requests": 5,
            "gemma_pacific_requests": 5, "gemma_model_requests": {"26b": 3, "31b": 2}}
    current = dict(base, budget_day="2026-12-17", requests=1, gemma_pacific_requests=6,
                   gemma_model_requests={"26b": 4, "31b": 2})
    generated = dict(base, requests=7, gemma_pacific_requests=7,
                     gemma_model_requests={"26b": 3, "31b": 4})
    result = merge_budget(base, current, generated)
    assert result["gemma_pacific_requests"] == 8
    assert result["gemma_model_requests"] == {"26b": 4, "31b": 4}


def test_merge_preserves_new_pacific_day_after_reset():
    old = {"budget_day": "2026-12-17", "gemma_budget_day": "2026-12-16", "requests": 20,
           "gemma_pacific_requests": 200, "gemma_model_requests": {"26b": 100, "31b": 100}}
    new = dict(old, requests=22, gemma_budget_day="2026-12-17", gemma_pacific_requests=2,
               gemma_model_requests={"26b": 2, "31b": 0})
    result = merge_budget(old, old, new)
    assert result["gemma_pacific_requests"] == 2
    assert result["gemma_model_requests"] == {"26b": 2, "31b": 0}


def test_failed_retry_cannot_overwrite_ready_edition():
    ready = {"status": "ready"}
    assert merge_state({}, ready, {"status": "recovery_pending"}) == ready
    assert merge_state({}, {"status": "recovery_pending"}, ready) == ready

def test_newer_requested_regeneration_survives_an_older_ready_save():
    ready = {"status": "ready", "started_at": "2026-12-19T18:19:00+00:00"}
    pending = {"status": "recovery_pending", "regenerate_pending": True,
               "regeneration_requested_at": "2026-12-19T19:06:00+00:00"}
    assert merge_state({"status": "recovery_pending"}, ready, pending) == pending


def test_stale_or_undated_regeneration_cannot_replace_a_ready_edition():
    ready = {"status": "ready", "started_at": "2026-12-19T20:00:00+00:00"}
    for requested in (None, "2026-12-19T19:06:00+00:00", "not-a-date"):
        pending = {"status": "recovery_pending", "regenerate_pending": True,
                   "regeneration_requested_at": requested}
        assert merge_state({}, ready, pending) == ready

def test_explicit_regeneration_survives_legacy_ready_state_without_timestamp():
    pending = {"status": "recovery_pending", "regenerate_pending": True,
               "regeneration_requested_at": "2026-12-19T19:06:00+00:00"}
    assert merge_state({}, {"status": "ready"}, pending) == pending
