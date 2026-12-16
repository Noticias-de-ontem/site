from datetime import date
from unittest.mock import patch

import pytest

import pregenerator as p


def test_semantic_review_never_overrides_numeric_or_status_checks():
    source = dict(_source_headline="Tribunal impõe multa à fábrica por poluição",
                  _source_context="O tribunal impôs uma multa à fábrica por poluição.", year="2020")
    assert not p._source_supports_generated_headline(dict(source, title="Instituto condena empresa por danos"))[0]
    assert p._source_supports_generated_headline(dict(source, title="Instituto condena empresa por danos"),
                                               allow_semantic_match=True)[0]
    assert not p._source_supports_generated_headline(dict(source, title="Instituto impõe multa de 500 euros"),
                                                   allow_semantic_match=True)[0]


@pytest.mark.parametrize("supported,expected", [(True, 1), (False, 0)])
def test_paraphrases_require_separate_source_and_copy_verification(supported, expected):
    option = dict(_source_headline="Tribunal impõe multa à fábrica por poluição",
                  _source_context="O tribunal impôs uma multa à fábrica por poluição.",
                  year="2020", category="JUSTIÇA", relevance={"level": 2}, summary="O tribunal aplicou uma multa.",
                  article_url="https://example.org/a")
    draft = dict(idx=0, title="Instituto condena empresa por danos ambientais", highlight_text="",
                 overlay_description="Decisão judicial sobre danos ambientais.",
                 summary="Uma empresa foi condenada por danos ambientais.",
                 caption="A decisão envolve uma fábrica e danos ambientais.", image_theme="fábrica")

    def decide(pool, stage, *args, **kwargs):
        if stage == "draft":
            return [draft]
        assert stage == "headline_audit"
        return [dict(idx=0, verdict="accept", source_match=True, copy_supported=supported, reason="Verificado")]

    with patch.object(p, "decisions", side_effect=decide), \
         patch.object(p, "_proofread_drafts", side_effect=lambda rows, *_: rows), \
         patch.object(p, "_restore_supported_source_headline", side_effect=lambda row, *_: row):
        assert len(p._draft_selected_once([option], "pt", date(2026, 12, 16))) == expected
