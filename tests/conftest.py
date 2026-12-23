"""Keep test publications separate from the repository's durable history."""

import pytest


@pytest.fixture(autouse=True)
def isolated_published_history(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISHED_HISTORY_PATH", str(tmp_path / "published_history.json"))


@pytest.fixture
def mock_editorial_priority(monkeypatch):
    """Keep tests of other editorial stages independent of priority inference."""
    import editorial_steps

    monkeypatch.setattr(editorial_steps, "refine_triage_priority",
                        lambda pool, rows, *args, **kwargs: sorted(rows, key=lambda x: -x.get("_triage_score", 0)))
