import json
import sys
from types import SimpleNamespace

import editorial_runtime
import pregenerator
from scripts import generate_editorial_day
import audit_editorial_day


def setup_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_RUNTIME_ENABLED", "0")
    monkeypatch.setenv("PREGENERATOR_SKIP_HF_SYNC", "0")
    (tmp_path / "pending_posts.json").write_text('[{"id":"existing","status":"approved"}]', encoding="utf-8")
    monkeypatch.setattr(generate_editorial_day, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["generate", "--date", "2026-12-15"])
    monkeypatch.setattr(generate_editorial_day.time, "sleep", lambda _: None)
    monkeypatch.setattr(editorial_runtime, "get_runtime",
                        lambda day: SimpleNamespace(state={"requests": 0, "events": []}, shared={}, save=lambda: None))


def test_incomplete_generation_keeps_queue_untouched(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval",
                        lambda posts, *a, **k: posts.append({"id": "partial"}))
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": False})
    assert generate_editorial_day.main() == 1
    queue = json.loads((tmp_path / "pending_posts.json").read_text(encoding="utf-8"))
    assert queue == [{"id": "existing", "status": "approved"}]
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "insufficient_verified_candidates"
    assert state["retry_after"]


def test_transient_failure_retries_in_same_run(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    calls = []

    def generate(posts, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("interrupted")
        posts.append({"id": "new", "status": "pending"})

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", generate)
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": True})
    assert generate_editorial_day.main() == 0
    assert len(calls) == 2
    queue = json.loads((tmp_path / "pending_posts.json").read_text(encoding="utf-8"))
    assert queue[0]["status"] == "approved"
    assert queue[1]["id"] == "new"


def test_exhausted_provider_does_not_repeat_the_archive_scan(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    calls = []

    def generate(*args, **kwargs):
        calls.append(1)
        try:
            raise editorial_runtime.ProviderFailure("temporary")
        except editorial_runtime.ProviderFailure as exc:
            raise RuntimeError("provider unavailable") from exc

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", generate)
    assert generate_editorial_day.main() == 1
    assert len(calls) == 1
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "temporary"


def test_incomplete_discovery_with_successful_api_calls_runs_only_once(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(editorial_runtime, "get_runtime",
                        lambda day: SimpleNamespace(state={"requests": 5, "events": [{"result": "ok"}]},
                                                    shared={}, save=lambda: None))
    calls = []
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": False})
    assert generate_editorial_day.main() == 1
    assert len(calls) == 1
