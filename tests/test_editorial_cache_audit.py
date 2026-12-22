import json

import pytest

from scripts.audit_editorial_cache import summarize_cache


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_summary_is_aggregate_only_and_counts_cross_namespace_duplicates(tmp_path):
    base = tmp_path / "temp_pregen" / "editorial_batches" / "2027-03-12"
    identity = {"version": 2, "source_url": "https://private.example/a", "title": "Private", "published": "2020-03-12"}
    _write(base / "triage" / "aaa" / "one.json", {"_model": "cpu:qwen", "score": 5, "_cache_identity": identity, "title": "Do not expose"})
    _write(base / "analysis" / "bbb" / "two.json", {"_model": "gemini:gemma", "eligible": True, "_cache_identity": identity, "source": "Do not expose"})
    _write(base / "audit" / "ccc" / "bad.json", ["invalid row"])
    report = summarize_cache(tmp_path, "2027-03-12")
    assert report["files_seen"] == 3
    assert report["decision_rows"] == 2
    assert report["unique_source_identities"] == 1
    assert report["duplicate_source_identities_across_namespaces"] == 1
    assert report["rows_in_duplicate_source_identities"] == 2
    assert report["stage_counts"] == {"analysis": 1, "audit": 1, "triage": 1}
    serialized = json.dumps(report, ensure_ascii=False)
    assert "Do not expose" not in serialized
    assert "private.example" not in serialized


def test_summary_uses_opaque_filename_for_legacy_rows(tmp_path):
    base = tmp_path / "temp_pregen" / "editorial_batches" / "2027-04-28"
    _write(base / "triage" / "abc123" / "row.json", {"_model": "cloudflare:model", "score": 3})
    report = summarize_cache(tmp_path, "2027-04-28")
    assert report["identity_sources"] == {"filename": 1}
    assert report["unique_source_identities"] == 1
    assert report["cache_root_present"] is True


def test_missing_cache_root_returns_empty_safe_summary(tmp_path):
    report = summarize_cache(tmp_path, "2027-01-01")
    assert report["cache_root_present"] is False
    assert report["files_seen"] == 0
    assert report["model_counts"] == {}


def test_cli_rejects_non_iso_target_date(tmp_path):
    from scripts.audit_editorial_cache import main

    with pytest.raises(SystemExit) as exc:
        main(["--target-date", "../secrets", "--root", str(tmp_path)])
    assert exc.value.code == 2
