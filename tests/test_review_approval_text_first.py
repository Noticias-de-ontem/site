import copy
import os
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pregenerator as p
from editorial_approval import approval_mode, eligible_option
from scripts.audit_editorial_day import audit_day


def _option(index, *, with_image=False):
    option = {
        "title": f"Título factual validado {index}",
        "summary": f"Descrição factual validada {index}.",
        "caption": f"Legenda factual validada {index}.",
        "overlay_description": f"Descrição factual validada {index}.",
        "source_headline": f"Título factual validado {index}",
        "editorial_source_excerpt": f"Título factual validado {index}",
        "article_url": f"https://example.test/article-{index}",
        "year": "2021",
        "source_news_date": "2021-12-15",
        "source_news_date_verified": True,
        "source_date_evidence": "metadata: publicação na data indicada",
        "editorial_tier": "lower_relevance",
        "audience_scope": "portugal",
        "audience_interest_score": 65,
        "relevance": {"weighted_score": 65, "level": 4,
                      "justification": "Facto documentado."},
        "independent_editorial_review": {
            "edition": "2026-12-15", "interest": 65,
            "source_match": True, "current_relevance": True,
        },
    }
    if with_image:
        option.update(
            image_url="https://example.test/cover.jpg",
            background_source_url="https://example.test/background.jpg",
        )
    return option


def _pending_posts(with_images=False):
    posts = []
    for slot in (1, 2):
        posts.append({
            "id": f"pt_2026-12-15_{slot}",
            "date": "2026-12-15",
            "slot": slot,
            "lang": "pt",
            "status": "pending",
            "editorial_pipeline_version": p.EDITORIAL_PIPELINE_VERSION,
            "selected_option": 0,
            "options": [_option(i + slot * 5, with_image=with_images) for i in range(5)],
            "external_suggestions": [
                {"suggestion_type": "archive", "source_type": "verified_archive",
                 "year": "2021", "title": f"Sugestão {slot}-{i}",
                 "source_url": f"https://example.test/suggestion-{slot}-{i}",
                 "source_news_date": "2021-12-15",
                 "source_date_evidence": "metadata: publicação na data indicada"}
                for i in range(3)
            ],
            "shadow_recommendation": {
                "selected_option": 0,
                "title": "Título factual validado 1",
                "year": "2021",
                "reason": "Fonte independente e interesse duradouro.",
            },
        })
    return posts


def test_prepare_review_is_text_first_even_when_render_all_is_requested():
    options = [_option(i) for i in range(5)]
    with patch.object(p, "create_image_with_text") as render, \
            patch.object(p, "upload_to_imgbb") as upload, \
            patch.object(p, "_archived_lead_photo") as archive_photo:
        prepared = p.prepare_options_for_review(
            options, "pt", "2026-12-15", selected_option_index=0, render_all=True,
        )
    assert len(prepared) == 5
    render.assert_not_called()
    upload.assert_not_called()
    archive_photo.assert_not_called()
    assert all(not option.get("image_url") for option in prepared)


def test_review_html_has_no_cover_markup_and_keeps_recommendation_reason(tmp_path):
    posts = _pending_posts()
    output = tmp_path / "review.html"
    with patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts, focus_month="2099-12", lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    assert "<img" not in html
    assert "cover-after-approval" not in html
    assert "review-recommendation" in html
    assert "reason" in html
    assert all(f"Título factual validado {i}" in html for i in range(5, 15))


def test_pending_audit_allows_text_only_options_and_reports_waiting_covers():
    report = audit_day(_pending_posts(), date(2026, 12, 15))
    assert report["complete"]
    assert report["options_with_image_reference"] == 0
    assert report["options_waiting_for_approval_image"] == 10


def test_automatic_approval_is_shadow_until_explicit_authorization():
    with patch.dict(os.environ, {
        "EDITORIAL_APPROVAL_MODE": "auto",
        "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "",
    }, clear=False):
        assert approval_mode([], date(2026, 12, 15)) == "shadow"
    with patch.dict(os.environ, {
        "EDITORIAL_APPROVAL_MODE": "partial",
        "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "",
    }, clear=False):
        assert approval_mode([], date(2026, 12, 15)) == "partial"


def test_automatic_text_eligibility_does_not_require_a_cover():
    option = _option(1)
    assert not option.get("image_url")
    assert not option.get("background_source_url")
    assert eligible_option(option, date(2026, 12, 15), "partial")


def test_finalization_prepares_only_the_selected_pt_cover_after_approval():
    option = _option(1)
    post = {
        "id": "pt_2026-12-15_1", "date": "2026-12-15", "slot": 1,
        "lang": "pt", "status": "approved", "selected_option": 0,
        "approval_source": "human", "options": [option],
    }

    def draft(selected, **_):
        selected.update(
            body="texto " * 210,
            body_en="text " * 210 + "end.",
            title_en="Validated title",
            summary_en="Validated description",
            caption_narrative_en="Validated caption",
            relevance={"weighted_score": 65, "level": 4,
                       "justification": "Facto documentado.",
                       "justification_en": "Documented fact."},
        )

    def prepare(options, *args, **kwargs):
        assert len(options) == 1
        assert kwargs["render_images"] is True
        assert "render_all" not in kwargs
        prepared = copy.deepcopy(options[0])
        prepared.update(
            image_url="https://example.test/pt-cover.jpg",
            background_source_url="https://example.test/background.jpg",
        )
        return [prepared]

    def sync(pair, **kwargs):
        assert kwargs["render_images"] is True
        pair.append({
            "id": "en_2026-12-15_1", "lang": "en", "status": "approved",
            "selected_option": 0,
            "options": [{"image_url": "https://example.test/en-cover.jpg",
                         "title_en": "Validated title", "summary_en": "Validated description",
                         "body_en": "text " * 210 + "end.", "caption_narrative_en": "Validated caption"}],
        })
        return 1

    with patch.object(p, "generate_option_body_with_ai", side_effect=draft), \
            patch.object(p, "prepare_options_for_review", side_effect=prepare) as prep, \
            patch.object(p, "sync_approved_pt_to_en", side_effect=sync):
        changed, unresolved = p.finalize_approved_editions([post])
    assert changed is True
    assert unresolved == []
    prep.assert_called_once()
    assert post["options"][0]["image_url"].endswith("pt-cover.jpg")
