import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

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


def test_generation_pause_blocks_recovery_only_dispatch(monkeypatch, capsys):
    from scripts import select_editorial_day as scheduler

    monkeypatch.setenv("RECOVERY_ONLY", "true")
    monkeypatch.setenv("TARGET_INPUT", "")
    monkeypatch.setattr(scheduler, "generation_paused", lambda _now: True)
    assert scheduler.main() is None
    assert capsys.readouterr().out.strip() == ""


def test_isolated_checkout_does_not_reuse_an_old_review(tmp_path):
    from scripts.run_isolated_editorial_test import _copy_checkout

    source = tmp_path / "source"
    sandbox = tmp_path / "sandbox"
    source.mkdir()
    (source / "review_pt.html").write_text("old edition", encoding="utf-8")
    (source / "pending_posts.json").write_text("[]", encoding="utf-8")

    _copy_checkout(source, sandbox)

    assert not (sandbox / "review_pt.html").exists()
    assert (sandbox / "pending_posts.json").read_text(encoding="utf-8") == "[]"


def test_production_index_cache_contains_no_isolated_editorial_results():
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" /
                "pregenerate_daily.yml").read_text(encoding="utf-8")
    restore_start = workflow.index("- name: Recuperar índice do arquivo e cache editorial")
    restore_end = workflow.index("- name: Recuperar progresso da pesquisa de notícias", restore_start)
    save_start = workflow.index("- name: Guardar índice do arquivo")
    save_end = workflow.index("- name: Guardar progresso da pesquisa de notícias", save_start)
    for section in (workflow[restore_start:restore_end], workflow[save_start:save_end]):
        assert "temp_pregen/editorial_batches" not in section
        assert "temp_pregen/editorial_runtime" not in section
        assert "gemini_photo_cache.json" not in section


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


def test_partial_replay_checkpoint_is_durable_and_cannot_advance_cursor(tmp_path, monkeypatch):
    target = tmp_path / "prefix=22" / "part=run-3.parquet"

    def fake_write(_con, path, updates):
        Path(path).write_bytes(f"rows={len(updates)}".encode())

    monkeypatch.setattr(enrichment, "_write_state_part", fake_write)
    persisted = enrichment._persist_state_checkpoint(
        object(), [("digest",)], target, tmp_path, "22", "run-3",
        more_due=True, retry_at=123, complete=False, reason="replay_interrupted",
    )

    assert persisted == target
    assert target.read_bytes() == b"rows=1"
    summary = json.loads((target.parent / "cursor-summary-run-3.json").read_text())
    assert summary["advance_cursor"] is False
    assert summary["reason"] == "replay_interrupted"

    class Api:
        token = None
        uploads = 0

        def upload_file(self, **_kwargs):
            self.uploads += 1

    api = Api()
    assert enrichment._advance_prefix_cursor(api, "dataset", "22", tmp_path, "run-3") is False
    assert api.uploads == 0


def test_isolated_discovery_cache_is_saved_only_with_reusable_snapshot_data():
    workflow_path = (Path(__file__).resolve().parents[1] / ".github" / "workflows"
                     / "editorial_isolated_test.yml")
    workflow = workflow_path.read_text(encoding="utf-8")
    save_block = workflow.split("- name: Guardar cache de pesquisa de arquivo", 1)[1].split(
        "- name: Registar cache de descoberta vazia", 1)[0]
    assert "steps.save_discovery_cache.outputs.cache_ready == 'true'" in save_block
    assert "steps.save_discovery_cache.outputs.cache_ready != 'true'" in workflow
    assert "A cache anterior mantém-se disponível" in workflow
    checkpoint_block = workflow.split("- name: Guardar pesquisa de arquivo e progresso", 1)[1].split(
        "- name: Guardar cache de pesquisa de arquivo", 1)[0]
    assert "working-directory: ${{ runner.temp }}/editorial-isolated-sandbox" in checkpoint_block


def test_replay_failure_after_a_window_keeps_completed_state_checkpoint(tmp_path, monkeypatch):
    rows = [
        (f"digest-{index}", "reps.parquet", index, "20200101000000",
         f"https://example.test/{index}", "text/html", 0)
        for index in range(4)
    ]
    monkeypatch.setattr(enrichment, "_remote_files", lambda *_: (["reps.parquet"], ()))
    monkeypatch.setattr(enrichment, "_download", lambda _api, _dataset, _name, directory:
                        Path(directory) / "reps.parquet")
    monkeypatch.setattr(enrichment, "_select_due", lambda *_: (rows, False, False))
    monkeypatch.setattr(enrichment, "_fetch_bulk_page", lambda _item, _limiter: (None, "no_article"))

    def fake_write(_con, path, updates):
        Path(path).write_bytes(f"rows={len(updates)}".encode())

    monkeypatch.setattr(enrichment, "_write_state_part", fake_write)
    calls = 0

    def fail_after_first_checkpoint(*_args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated replay failure")
        return 0

    monkeypatch.setattr(enrichment, "_minimum_retry_at", fail_after_first_checkpoint)
    with pytest.raises(RuntimeError, match="simulated replay failure"):
        enrichment.process_prefix(
            object(), "dataset", "22", max_items=4, pause=0,
            output_dir=tmp_path, now=0, run_id="run-5", workers=1,
            requests_per_second=1,
        )

    target = tmp_path / "prefix=22" / "part=run-5.parquet"
    assert target.read_bytes() == b"rows=2"
    summary = json.loads((target.parent / "cursor-summary-run-5.json").read_text())
    assert summary["advance_cursor"] is False


def test_successful_replay_summary_advances_cursor_once(tmp_path, monkeypatch):
    enrichment._write_prefix_summary(
        tmp_path, "22", "run-4", more_due=False, retry_at=0,
        advance_cursor=True,
    )

    class Api:
        token = None
        uploads = []

        def upload_file(self, **kwargs):
            self.uploads.append(kwargs)

    monkeypatch.setattr(enrichment, "_load_prefix_cursor", lambda *_: {
        "next_prefix": "22", "retry_prefixes": {}, "last_prefix": "22",
    })
    api = Api()
    assert enrichment._advance_prefix_cursor(api, "dataset", "22", tmp_path, "run-4") is True
    assert len(api.uploads) == 1
    payload = json.loads(api.uploads[0]["path_or_fileobj"].getvalue())
    assert payload["next_prefix"] == "23"
    assert payload["last_prefix"] == "22"


def test_progressive_workflow_keeps_partial_state_and_separates_cursor_advance():
    workflow = (Path(__file__).resolve().parents[1]
                / ".github" / "workflows" / "archive_progressive_enrichment.yml").read_text()
    assert "REPLAY_RUN_ID: ${{ github.run_id }}-${{ github.run_attempt }}" in workflow
    assert "name: Publish replay state checkpoint" in workflow
    assert "if: always()" in workflow
    assert "name: Save replay checkpoint artifact" in workflow
    assert "archive-progressive-checkpoint-${{ github.run_id }}-${{ github.run_attempt }}" in workflow
    assert "--advance-cursor-only" in workflow
    assert "steps.embed.outputs.skipped != 'true'" in workflow
