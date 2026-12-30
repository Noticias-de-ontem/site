from scripts.run_isolated_editorial_test import _file_signature, _file_was_updated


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
