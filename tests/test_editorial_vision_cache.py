import gemini_vision
from gemini_vision import _photo_cache_key
import io
import json
import urllib.error

import editorial_runtime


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


def test_photo_uses_cloudflare_when_google_is_unavailable(tmp_path, monkeypatch):
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    monkeypatch.setattr(gemini_vision, "api_key", lambda: "")
    monkeypatch.setattr(gemini_vision, "_cloudflare_analysis", lambda source, title: {"subject": title})
    assert gemini_vision.analyze_photo(image, use_cache=False, news_title="title") == {"subject": "title"}


def test_budgeted_vision_uses_shared_runtime_and_records_model(monkeypatch):
    class Runner:
        def request(self, stage, prompt, pool, send, **options):
            assert stage == "vision" and options["only_provider"] == "gemini"
            return send("gemini", "gemma-test", prompt, pool)

    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda day: Runner())
    monkeypatch.setattr(gemini_vision, "_call_model", lambda *args: json.dumps({
        "banner_focus": [0.5, 0.5], "cover_focus": [0.4, 0.4], "subject": "photo"}))
    analysis, model = gemini_vision._budgeted_gemini_analysis({}, "title", "key")
    assert analysis["subject"] == "photo" and model == "gemma-test"


def test_budgeted_vision_classifies_daily_quota(monkeypatch):
    class Runner:
        def request(self, stage, prompt, pool, send, **options):
            return send("gemini", "gemma-test", prompt, pool)

    def fail(*args):
        body = io.BytesIO(b'{"error":{"details":[{"violations":[{"quotaId":"RequestsPerDay"}]}]}}')
        raise urllib.error.HTTPError("https://example.org", 429, "quota", {}, body)

    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda day: Runner())
    monkeypatch.setattr(gemini_vision, "_call_model", fail)
    assert gemini_vision._budgeted_gemini_analysis({}, "title", "key") == (None, None)
