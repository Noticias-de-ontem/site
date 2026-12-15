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
