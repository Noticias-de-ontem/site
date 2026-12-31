import re
from pathlib import Path

from scripts.run_isolated_editorial_test import (
    _file_signature, _file_was_updated, _read_quality_waits, _write_quality_waits,
)


def test_stale_isolated_draft_is_not_mistaken_for_current_output(tmp_path):
    draft = tmp_path / "2027-03-12-isolated-draft.json"
    draft.write_text('[{"title":"older draft"}]', encoding="utf-8")
    before = _file_signature(draft)

    assert before is not None
    assert not _file_was_updated(draft, before)

    draft.write_text('[{"title":"new partial draft"}]', encoding="utf-8")

    assert _file_was_updated(draft, before)


def test_new_partial_draft_is_kept_when_generation_created_it(tmp_path):
    draft = tmp_path / "2027-03-12-isolated-draft.json"

    assert _file_signature(draft) is None
    assert not _file_was_updated(draft, None)

    draft.write_text('[{"title":"current partial draft"}]', encoding="utf-8")

    assert _file_was_updated(draft, None)


def test_isolated_cache_restore_and_save_paths_match():
    workflow = Path(__file__).parents[1] / ".github" / "workflows" / "editorial_isolated_test.yml"
    source = workflow.read_text(encoding="utf-8")

    def paths(step_name):
        match = re.search(
            rf"- name: {re.escape(step_name)}\n.*?\n          path: \|\n(?P<paths>.*?)\n          key:",
            source, re.S,
        )
        assert match, step_name
        return [line.strip() for line in match.group("paths").splitlines() if line.strip()]

    saved = paths("Guardar resultados editoriais")
    assert paths("Recuperar cache editorial indicada") == saved
    assert paths("Recuperar resultados editoriais anteriores") == saved


def test_cached_quality_waits_are_preserved_without_replaying_logs(tmp_path):
    path = tmp_path / "editorial_runtime" / "2027-03-12-quality-waits.json"
    waits = [{"error": "rate_limit", "seconds": 120}]

    _write_quality_waits(path, waits)

    assert _read_quality_waits(path) == waits
