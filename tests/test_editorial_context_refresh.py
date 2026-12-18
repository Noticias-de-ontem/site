from copy import deepcopy
from datetime import date, datetime, timezone

import pytest

from scripts.refresh_editorial_context import refresh
from scripts.select_editorial_day import select_context_day


def edition():
    option = {"title": "Decisão pública com impacto no país", "summary": "A decisão pública afeta o país.",
              "overlay_description": "A decisão pública afeta o país.",
              "caption": "A decisão pública afeta o país.",
              "article_url": "https://example.org/noticia",
              "audience_scope": "portugal",
              "audience_interest_score": 80, "editorial_tier": "high",
              "independent_editorial_review": {"interest": 80, "source_match": True,
                                               "current_relevance": True}}
    return [dict(id=f"pt_2026-12-17_{slot}", date="2026-12-17", slot=slot, lang="pt",
                 status="pending", options=[dict(option) for _ in range(5)],
                 external_suggestions=[{"title": str(i)} for i in range(3)]) for slot in (1, 2)]


def test_context_refresh_preserves_approved_and_moved_publications():
    day = date(2026, 12, 17)
    posts = edition()
    posts[1]["status"] = "approved"
    posts.append(dict(id="pt_2026-11-02_1", date=str(day), slot=1, lang="pt", status="published"))
    original = deepcopy(posts)
    suggestions = [{"title": f"Sugestão {i}"} for i in range(3)]
    assert select_context_day(posts, day) == day
    assert refresh(posts, day, lambda *args: suggestions, datetime.now(timezone.utc))
    assert posts[0]["external_suggestions"] == suggestions
    assert posts[1:] == original[1:]


def test_incomplete_refresh_does_not_change_queue():
    posts = edition()
    original = deepcopy(posts)
    with pytest.raises(RuntimeError):
        refresh(posts, date(2026, 12, 17), lambda *args: [{"title": "Uma"}], datetime.now(timezone.utc))
    assert posts == original


def test_context_refresh_skips_invalid_or_incomplete_edition():
    posts = edition()
    posts[0]["options"] = []
    day = date(2026, 12, 17)
    assert select_context_day(posts, day) is None
    assert not refresh(posts, day, lambda *args: pytest.fail("unexpected generation"), datetime.now(timezone.utc))
