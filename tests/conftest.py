"""Keep test publications separate from the repository's durable history."""

import pytest


@pytest.fixture(autouse=True)
def isolated_published_history(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISHED_HISTORY_PATH", str(tmp_path / "published_history.json"))
