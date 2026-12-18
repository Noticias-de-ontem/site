import gemini_vision
from gemini_vision import _photo_cache_key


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
