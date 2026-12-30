from datetime import date, datetime, timezone

import archive_progressive_enrichment as enrichment
from scripts.select_editorial_day import generation_paused
from scripts.summarize_editorial_progress import classify_status, summarize_progress


def test_generation_pause_variable_and_isolated_bypass(tmp_path, monkeypatch):
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    monkeypatch.setenv("EDITORIAL_GENERATION_PAUSED", "true")
    assert generation_paused(now, tmp_path / "missing-resume.json")
    monkeypatch.setenv("EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE", "1")
    assert not generation_paused(now, tmp_path / "missing-resume.json")


def test_publication_pause_variable_is_not_used_for_generation(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITORIAL_GENERATION_PAUSED", raising=False)
    monkeypatch.setenv("EDITORIAL_PUBLICATION_SUSPENDED", "true")
    assert not generation_paused(datetime.now(timezone.utc), tmp_path / "missing-resume.json")


def test_progress_report_distinguishes_ready_pending_and_failure():
    ready = {"status": "ready", "audit": {"complete": True}}
    pending = {"status": "recovery_pending", "error": "temporary"}
    failed = {"status": "attention_required", "error": "quality_audit_failed"}
    assert classify_status(ready) == "ready"
    assert classify_status(pending) == "pending"
    assert classify_status(failed) == "failure"


def test_ready_with_incomplete_archive_is_not_accepted():
    state = {"status": "ready", "archive_scan_complete": False,
             "archive_retry": True, "audit": {"complete": True}}
    assert classify_status(state) == "pending"
    assert classify_status(state, workflow_status="ready") == "pending"


def test_progress_report_shows_paused_workflow_and_elapsed_time():
    report = summarize_progress([], "2027-03-12", {
        "status": "recovery_pending", "elapsed_seconds": 125,
    }, workflow_status="paused")
    markdown = __import__("scripts.summarize_editorial_progress", fromlist=["render_markdown"]).render_markdown(report)
    assert report["status_pt"] == "pausado"
    assert "Workflow: **pausado**" in markdown
    assert "Duração da tentativa: **2 min 5 s**" in markdown


def test_progress_report_includes_choices_recommendations_and_coverage():
    posts = [{
        "date": "2026-12-20", "lang": "pt", "slot": 1, "status": "pending",
        "selected_option": 1,
        "options": [
            {"title": "Primeira", "article_url": "https://example.test/a"},
            {"title": "Escolhida", "article_url": "https://example.test/b",
             "source_news_date_verified": True},
        ],
        "shadow_recommendation": {"title": "Recomendada", "article_url": "https://example.test/c"},
    }]
    report = summarize_progress(posts, date(2026, 12, 20), {"status": "recovery_pending"})
    assert report["status_pt"] == "pendente"
    assert report["progress"]["options_total"] == 2
    assert report["progress"]["source_urls"] == 2
    assert report["progress"]["recommendations"] == 1
    assert report["slots"][0]["selected"]["title"] == "Escolhida"
    assert report["slots"][0]["recommendation"]["title"] == "Recomendada"


def test_unavailable_dataset_summary_blocks_cursor_advance(tmp_path):
    enrichment._write_prefix_summary(
        tmp_path, "22", "run-1", more_due=False, retry_at=0,
        advance_cursor=False, reason="dataset_unavailable",
    )

    class Api:
        token = None
        uploads = 0

        def upload_file(self, **_kwargs):
            self.uploads += 1

    api = Api()
    assert enrichment._advance_prefix_cursor(api, "dataset", "22", tmp_path, "run-1") is False
    assert api.uploads == 0


def test_duplicate_cursor_delivery_is_idempotent(tmp_path, monkeypatch):
    enrichment._write_prefix_summary(tmp_path, "22", "run-2", more_due=False, retry_at=0)
    monkeypatch.setattr(enrichment, "_load_prefix_cursor", lambda *_: {
        "next_prefix": "23", "retry_prefixes": {}, "last_prefix": "22",
    })

    class Api:
        token = None
        uploads = 0

        def upload_file(self, **_kwargs):
            self.uploads += 1

    api = Api()
    assert enrichment._advance_prefix_cursor(api, "dataset", "22", tmp_path, "run-2") is False
    assert api.uploads == 0
