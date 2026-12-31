import json
import signal
import sys
from datetime import date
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
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    queue = json.loads((tmp_path / "pending_posts.json").read_text(encoding="utf-8"))
    assert queue == [{"id": "existing", "status": "approved"}]
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "insufficient_verified_candidates"
    assert state["retry_after"]
    assert state["started_at"].endswith("+00:00")


def test_cancel_signals_write_recovery_state_before_exit(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    installed = []
    monkeypatch.setattr(generate_editorial_day.signal, "signal",
                        lambda signum, handler: installed.append(signum))

    def interrupt(*args, **kwargs):
        generate_editorial_day.stop_at_deadline()

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", interrupt)
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert signal.SIGINT in installed
    assert signal.SIGTERM in installed
    assert state["status"] == "recovery_pending"
    assert state["error"] == "deadline"
    assert state["finished_at"]


def test_verified_review_remains_pending_until_archive_retry_completes(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION

    def generate(posts, *args, **kwargs):
        posts.extend({"id": f"pt_2026-12-15_{slot}", "date": "2026-12-15", "lang": "pt",
                      "slot": slot, "status": "pending", "archive_scan_pending": True,
                      "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
                      "editorial_selection_version": EDITORIAL_SELECTION_VERSION}
                     for slot in (1, 2))

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", generate)
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": True, "entries": 2})
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    queue = json.loads((tmp_path / "pending_posts.json").read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "archive_scan_incomplete"
    assert state["archive_scan_complete"] is False
    assert state["archive_retry"] is True
    assert state["retry_after"]
    assert all(post["archive_scan_pending"] is True for post in queue if post.get("date") == "2026-12-15")


def test_ready_partial_archive_scan_respects_cooldown_on_direct_run(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    state_path = tmp_path / "editorial_runs/2026-12-15.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    from datetime import datetime, timedelta, timezone

    state_path.write_text(json.dumps({
        "date": "2026-12-15", "status": "ready", "archive_retry": True,
        "retry_after": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
    }), encoding="utf-8")
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must respect cooldown")))
    assert generate_editorial_day.main() == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["archive_retry"] is True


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
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    assert len(calls) == 1
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["status"] == "recovery_pending"
    assert state["error"] == "temporary"


def test_invalid_cpu_record_is_recoverable_and_reuses_discovery():
    day = date(2026, 12, 15)
    state = {"status": "recovery_pending", "date": str(day), "error": "record_invalid"}
    assert generate_editorial_day.can_reuse_discovery(state, day)


def test_incomplete_discovery_with_successful_api_calls_runs_only_once(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(editorial_runtime, "get_runtime",
                        lambda day: SimpleNamespace(state={"requests": 5, "events": [{"result": "ok"}]},
                                                    shared={}, save=lambda: None))
    calls = []
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": False})
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    assert len(calls) == 1


def test_quality_failure_remains_a_hard_failure(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", lambda *a, **k: None)
    monkeypatch.setattr(audit_editorial_day, "audit_day",
                        lambda *a, **k: {"complete": False, "entries": 2, "issues": ["invalid_source"]})
    assert generate_editorial_day.main() == 1
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["error"] == "quality_audit_failed"


def test_credentials_failure_requires_attention(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)

    def generate(*args, **kwargs):
        raise editorial_runtime.ProviderFailure("credentials")

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", generate)
    assert generate_editorial_day.main() == 1
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["status"] == "attention_required"


def test_force_regeneration_preserves_approved_and_published():
    posts = [{"status": status, "editorial_pipeline_version": 3}
             for status in ("pending", "approved", "published", "rejected")]
    generate_editorial_day.invalidate_pending(posts)
    assert "editorial_pipeline_version" not in posts[0]
    assert all(p["editorial_pipeline_version"] == 3 for p in posts[1:])


def test_forced_regeneration_recovers_without_overwriting_existing_queue(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    queue = [{"id": "pending", "date": "2026-12-15", "lang": "pt",
              "status": "pending", "editorial_pipeline_version": 3}]
    (tmp_path / "pending_posts.json").write_text(json.dumps(queue), encoding="utf-8")
    state_dir = tmp_path / "editorial_runs"
    state_dir.mkdir()
    state_path = state_dir / "2026-12-15.json"
    state_path.write_text('{"status":"ready"}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["generate", "--date", "2026-12-15", "--regenerate-pending"])
    seen = []

    def generate(posts, *args, **kwargs):
        seen.append("editorial_pipeline_version" in posts[0])

    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", generate)
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": False})
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    assert json.loads((tmp_path / "pending_posts.json").read_text(encoding="utf-8")) == queue
    assert json.loads(state_path.read_text(encoding="utf-8"))["regenerate_pending"] is True
    monkeypatch.setattr(sys, "argv", ["generate", "--date", "2026-12-15"])
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": True})
    assert generate_editorial_day.main() == 0
    assert seen == [False, False]
    assert "regenerate_pending" not in json.loads(state_path.read_text(encoding="utf-8"))


def test_historical_assessment_does_not_confuse_publication_and_edition_year(monkeypatch):
    day = date(2026, 12, 17)
    article = {"title": "Decisão documentada", "source_published_at": "2017-12-17",
               "_triage_reason": "Interesse", "_triage_score": 4}

    def analyse(pool, stage, target, lang, prompt, records, valid, size, **kwargs):
        assert "2026-12-17" in prompt
        assert "regardless of execution date" in prompt
        assert "17 de dezembro" in prompt
        assert prompt.count(pregenerator.SELECTION_CRITERIA_PROMPT) == 1
        assert records[0]["publication_year"] == 2017
        assert records[0]["years_before_edition"] == 9
        assert "published" not in records[0]
        return []

    monkeypatch.setattr(pregenerator, "decisions", analyse)
    assert pregenerator._analyse_sources([article], "pt", day, "", []) == []

    option = dict(_source_headline="Decisão documentada", _source_context="Fonte", summary="Facto",
                  source_news_date="2017-12-17", source_date_evidence="meta:pubdate",
                  _risk="", source_profile="example.org", editorial_tier="high",
                  audience_scope="portugal", audience_interest_score=80)

    def audit(pool, stage, target, lang, prompt, records, valid, size, **kwargs):
        assert "2026-12-17" in prompt
        assert "regardless of execution date" in prompt
        assert "17 de dezembro" in prompt
        assert prompt.count(pregenerator.SELECTION_CRITERIA_PROMPT) == 1
        assert records[0]["publication_year"] == 2017
        row = dict(verdict="accept", source_match=True, current_relevance=True,
                   independent_interest=80, reason="Interesse concreto.")
        assert valid(row)
        assert row["edition"] == "2026-12-17"
        return []

    monkeypatch.setattr(pregenerator, "decisions", audit)
    assert pregenerator._red_team_editorial_review([option], "pt", day) == []


def test_previous_provider_failure_does_not_classify_a_new_wave(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    runtime = SimpleNamespace(state={"requests": 5, "events": [{"result": "temporary"}],
                                     "deferred_provider_failure": {"kind": "temporary", "retry_seconds": 7200},
                                     "current_stage": "analysis"}, shared={}, save=lambda: None)
    monkeypatch.setattr(editorial_runtime, "get_runtime", lambda day: runtime)
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", lambda *a, **k: None)
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": False})
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["error"] == "insufficient_verified_candidates"
    assert state["stage"] == "discovery"
    assert "retry_seconds" not in state
    assert runtime.state["events"] == [{"result": "temporary"}]


def test_daily_quota_retry_respects_provider_reset(monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("EDITORIAL_PRODUCTION", "0")
    now = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)
    runtime = SimpleNamespace(shared={})
    assert generate_editorial_day.retry_after(
        {"error": "daily_quota", "retry_seconds": 1200}, runtime, now
    ) == now + timedelta(seconds=1500)
    assert generate_editorial_day.retry_after(
        {"error": "daily_quota"}, runtime, now
    ) == datetime(2026, 12, 20, 8, 5, tzinfo=timezone.utc)


def test_ready_legacy_state_gets_a_fresh_audit(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    path = tmp_path / "editorial_runs/2026-12-15.json"
    path.parent.mkdir()
    path.write_text('{"status":"ready"}', encoding="utf-8")
    monkeypatch.setattr(audit_editorial_day, "audit_day", lambda *a, **k: {"complete": True, "entries": 2})
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected regeneration")))
    assert generate_editorial_day.main() == 0
    assert json.loads(path.read_text(encoding="utf-8"))["audit"] == {"complete": True, "entries": 2}


def test_unreplaced_legacy_slots_do_not_turn_a_shortage_into_bad_copy(tmp_path, monkeypatch):
    setup_runner(tmp_path, monkeypatch)
    queue = [{"id": f"pt_2026-12-15_{slot}", "date": "2026-12-15", "lang": "pt",
              "status": "pending", "slot": slot, "options": []} for slot in (1, 2)]
    path = tmp_path / "pending_posts.json"
    path.write_text(json.dumps(queue), encoding="utf-8")
    monkeypatch.setattr(pregenerator, "generate_pending_posts_for_interval", lambda *a, **k: (False, "2026-12"))
    assert generate_editorial_day.main() == generate_editorial_day.RETRY_EXIT_CODE
    state = json.loads((tmp_path / "editorial_runs/2026-12-15.json").read_text(encoding="utf-8"))
    assert state["error"] == "insufficient_verified_candidates"
    assert state["audit"]["retained_previous_queue"]
    assert not state["audit"]["complete"]
    assert json.loads(path.read_text(encoding="utf-8")) == queue
