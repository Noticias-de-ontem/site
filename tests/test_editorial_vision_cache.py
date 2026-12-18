import gemini_vision
from gemini_vision import _photo_cache_key
import io
import json
import urllib.error

import editorial_runtime
from editorial_budget import stage_limits


def test_cache_uses_content_and_context(tmp_path):
    a = tmp_path / "a" / "photo.jpg"
    b = tmp_path / "b" / "photo.jpg"
    a.parent.mkdir()
    b.parent.mkdir()
    a.write_bytes(b"abcd")
    b.write_bytes(b"efgh")
    assert _photo_cache_key(a, "title") != _photo_cache_key(b, "title")
    b.write_bytes(b"abcd")
    assert _photo_cache_key(a, "title") == _photo_cache_key(b, "title")
    assert _photo_cache_key(a, "title") != _photo_cache_key(a, "other")


def test_legacy_validated_crop_remains_available(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"existing image")
    old_key = _photo_cache_key(image, "title", legacy=True)
    assert old_key != _photo_cache_key(image, "title")
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "test")
    monkeypatch.setattr(gemini_vision, "_load_cache", lambda: {old_key: {"_final": {"subject": "cached"}}})
    assert gemini_vision.analyze_photo(image, news_title="title") == {"subject": "cached"}


def test_automatic_verification_does_not_trust_legacy_cache(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"existing image")
    legacy = _photo_cache_key(image, "title", legacy=True)
    monkeypatch.setattr(gemini_vision, "_load_cache", lambda: {legacy: {"_final": {"relevant": True}}})
    monkeypatch.setattr(gemini_vision, "cloudflare_enabled", lambda: False)
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "")
    monkeypatch.setattr(gemini_vision, "_cloudflare_analysis", lambda *_: None)
    assert gemini_vision.analyze_photo(image, news_title="title", allow_legacy_cache=False) is None


def test_photo_uses_cloudflare_when_google_is_unavailable(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "")
    monkeypatch.setattr(gemini_vision, "_cloudflare_analysis", lambda source, title: {"subject": title})
    assert gemini_vision.analyze_photo(image, use_cache=False, news_title="title") == {"subject": "title"}


def test_free_cloudflare_vision_is_preferred_and_cached(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    saved = {}
    monkeypatch.setattr(gemini_vision, "cloudflare_enabled", lambda: True)
    monkeypatch.setattr(gemini_vision, "_load_cache", lambda: {})
    monkeypatch.setattr(gemini_vision, "_save_cache", saved.update)
    monkeypatch.setattr(gemini_vision, "_cloudflare_analysis", lambda *_: {"subject": "photo"})
    monkeypatch.setattr(gemini_vision, "api_key", lambda: (_ for _ in ()).throw(AssertionError()))
    assert gemini_vision.analyze_photo(image)["subject"] == "photo"
    assert next(iter(saved.values()))["_model"].startswith("cloudflare:")


def test_free_cloudflare_vision_failure_uses_google_once(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    calls = []
    monkeypatch.setattr(gemini_vision, "cloudflare_enabled", lambda: True)
    monkeypatch.setattr(gemini_vision, "_cloudflare_analysis", lambda *_: calls.append("cloudflare"))
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "test")
    monkeypatch.setattr(gemini_vision, "_prepare_inline_data", lambda *_: ({}, {}))
    monkeypatch.setenv("EDITORIAL_SHARED_BUDGET_PATH", "budget.json")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini_vision, "_budgeted_gemini_analysis",
                        lambda *_: (calls.append("gemini") or {"subject": "photo"}, "gemma"))
    assert gemini_vision.analyze_photo(image, use_cache=False)["subject"] == "photo"
    assert calls == ["cloudflare", "gemini"]


def test_vision_preserves_production_budget_for_final_copy():
    limits = stage_limits(editorial_runtime.CONFIG, "vision", True)
    assert limits["cloudflare"] == (editorial_runtime.CONFIG["max_cloudflare_neurons_per_day"]
                                    - editorial_runtime.CONFIG["finish_reserve_cloudflare_neurons"])
    assert limits["gemma_model"] < editorial_runtime.CONFIG["max_gemma_model_requests_per_day"]


def test_budgeted_vision_uses_shared_runtime_and_records_model(monkeypatch):
    class Runner:
        def request(self, stage, prompt, pool, send, **options):
            assert stage == "vision" and options["only_provider"] == "gemini"
            assert options["retry_transient"] and options["max_attempts"] == 2
            return send("gemini", "gemma-test", prompt, pool)

    monkeypatch.setattr(editorial_runtime, "active_runtime", lambda: None)
    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda day: Runner())
    monkeypatch.setattr(gemini_vision, "_call_model", lambda *args: json.dumps({
        "banner_focus": [0.5, 0.5], "cover_focus": [0.4, 0.4], "subject": "photo"}))
    analysis, model = gemini_vision._budgeted_gemini_analysis({}, "title", "key")
    assert analysis["subject"] == "photo" and model == "gemma-test"


def test_nested_vision_reuses_active_edition_budget(monkeypatch):
    class Runner:
        def request(self, stage, prompt, pool, send, **options):
            assert stage == "vision" and options["only_provider"] == "cloudflare"
            return json.dumps({"banner_focus": [0.5, 0.5], "cover_focus": [0.4, 0.4],
                               "relevant": True})

    monkeypatch.setattr(editorial_runtime, "active_runtime", lambda: Runner())
    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda *_: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(gemini_vision, "_prepare_inline_data", lambda *a, **k: ({"inline_data": {"data": "x"}}, None))
    monkeypatch.setattr(editorial_runtime, "cloudflare_enabled", lambda: True)
    assert gemini_vision._cloudflare_analysis("photo", "title")["relevant"] is True


def test_budgeted_vision_classifies_daily_quota(monkeypatch):
    class Runner:
        def request(self, stage, prompt, pool, send, **options):
            return send("gemini", "gemma-test", prompt, pool)

    def fail(*args):
        body = io.BytesIO(b'{"error":{"details":[{"violations":[{"quotaId":"RequestsPerDay"}]}]}}')
        raise urllib.error.HTTPError("https://example.org", 429, "quota", {}, body)

    monkeypatch.setattr(editorial_runtime, "active_runtime", lambda: None)
    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda day: Runner())
    monkeypatch.setattr(gemini_vision, "_call_model", fail)
    assert gemini_vision._budgeted_gemini_analysis({}, "title", "key") == (None, None)


def test_direct_vision_retries_temporary_errors_without_disabling_model(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"photo")
    calls = []
    result = json.dumps({"banner_focus": [0.5, 0.5], "cover_focus": [0.4, 0.4], "relevant": True})

    def call_model(*args):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("https://example.org", 503, "temporary", {}, None)
        return result

    monkeypatch.delenv("EDITORIAL_SHARED_BUDGET_PATH", raising=False)
    monkeypatch.setattr(gemini_vision, "cloudflare_enabled", lambda: False)
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "test")
    monkeypatch.setattr(gemini_vision, "_prepare_inline_data", lambda *a, **k: ({}, None))
    monkeypatch.setattr(gemini_vision, "_active_models", lambda: ["model"])
    monkeypatch.setattr(gemini_vision, "_MODEL_DAILY_EXHAUSTED", set())
    monkeypatch.setattr(gemini_vision, "_MODEL_UNAVAILABLE", set())
    monkeypatch.setattr(gemini_vision, "_MODEL_RETRY_AFTER", {})
    monkeypatch.setattr(gemini_vision, "_ALL_MODELS_UNAVAILABLE", False)
    monkeypatch.setattr(gemini_vision, "_throttle", lambda: None)
    monkeypatch.setattr(gemini_vision.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(gemini_vision, "_call_model", call_model)
    assert gemini_vision.analyze_photo(image, use_cache=False, verbose=False)["relevant"]
    assert len(calls) == 2 and not gemini_vision._MODEL_UNAVAILABLE
