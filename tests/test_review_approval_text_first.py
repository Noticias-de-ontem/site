import copy
import base64
import gzip
import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pregenerator as p
from editorial_approval import (APPROVAL_ALGORITHM, _recommended_option, approval_mode,
                                approval_plan, eligible_option)
from scripts.audit_editorial_day import audit_day


def test_current_pipeline_publication_cover_requires_provenance_and_credit():
    from publisher import _cover_artifact_ready

    illustration = {
        "image_url": "https://example.test/cover.jpg",
        "background_source_url": "generated:editorial-illustration-v2",
        "caption": "Imagem ilustrativa. Legenda factual.",
    }
    assert _cover_artifact_ready(illustration) is True

    photo = {
        "image_url": "https://example.test/cover.jpg",
        "background_source_url": "https://example.test/photo.jpg",
        "caption": "Foto de exemplo. Autora · CC BY · https://example.test/license · https://example.test/source",
        "image_credit": {
            "author": "Autora", "license": "CC BY",
            "license_url": "https://example.test/license",
            "source_url": "https://example.test/source",
        },
    }
    assert _cover_artifact_ready(photo) is True
    assert _cover_artifact_ready({**photo, "image_url": "file://example.test/cover.jpg"}) is False
    assert _cover_artifact_ready({**photo, "image_credit": {"author": "Autora"}}) is False
    assert _cover_artifact_ready({**photo, "background_source_url": ""}) is False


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
            "editorial_selection_version": p.EDITORIAL_SELECTION_VERSION,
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
                "title": "",
                "year": "2021",
                "reason": "Fonte independente e interesse duradouro.",
                "factual_justification": "Facto documentado na fonte selecionada.",
                "algorithm_version": APPROVAL_ALGORITHM,
                "comparison_algorithm_version": "comparative-selection-v3",
                "mode": "shadow",
                "edition": "2026-12-15",
                "article_url": "",
            },
        })
        posts[-1]["shadow_recommendation"]["title"] = posts[-1]["options"][0]["title"]
        posts[-1]["shadow_recommendation"]["article_url"] = posts[-1]["options"][0]["article_url"]
    return posts


def test_incomplete_archive_coverage_cannot_auto_approve_shadow_recommendation():
    post = {"archive_scan_pending": True,
            "shadow_recommendation": {"title": "Recomendação válida"}}
    resolved, reason = _recommended_option(post, [_option(0)], date(2026, 12, 15), "automatic")
    assert resolved is None
    assert reason == "archive_scan_incomplete"


class FixedReviewDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 14, tzinfo=tz)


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


def test_discovery_capture_keeps_later_waves_for_review_preparation():
    first = [{"url": "https://example.test/first"}]
    later = [
        [{"url": "https://example.test/second"}],
        [{"url": "https://example.test/third"}],
    ]
    matching_news, batches = p._capture_discovery_batches(first, iter(later))

    assert matching_news == first
    assert list(batches) == later
    assert [row["url"] for row in matching_news] == [
        "https://example.test/first",
        "https://example.test/second",
        "https://example.test/third",
    ]


def test_review_html_has_no_cover_markup_and_keeps_recommendation_reason(tmp_path):
    posts = _pending_posts()
    output = tmp_path / "review.html"
    with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False), \
            patch.object(p, "datetime", FixedReviewDateTime), \
            patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts, focus_month="2099-12", lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    assert "<img" not in html
    assert "cover-after-approval" not in html
    assert "review-recommendation" in html
    assert "Recomendação IA" in html
    assert "Nova seleção IA" in html
    assert "Pré-seleção" in html
    assert "Escolha atual" not in html
    assert 'details class="disclosure selected-preview"' in html
    assert "Pré-visualizar inglês e legendas" in html
    assert "Ver fonte ↗" in html
    assert "Data original da notícia:" in html
    assert "option?.source_news_date" in html
    assert "option.source_date_evidence" in html
    assert "Data verificada" in html
    assert "Manhã" in html and "Tarde" in html
    assert 'data-refresh="refresh_image"' not in html
    assert "Personalizar template" not in html
    assert "reason" in html
    assert '["comparative-selection-v3", "comparative-selection-v4", "comparative-selection-v5"].includes(shadow.comparison_algorithm_version)' in html
    assert all(f"Título factual validado {i}" not in html for i in range(5, 15))
    match = re.search(r'decodeReviewPosts\("([A-Za-z0-9+/=]+)"\)', html)
    assert match
    decoded = json.loads(gzip.decompress(base64.b64decode(match.group(1))))
    assert [option["title"] for post in decoded for option in post["options"]] == [
        f"Título factual validado {i}" for i in range(5, 15)
    ]
    assert decoded == posts


def test_review_labels_a_confirmed_human_choice_separately_from_preselection(tmp_path):
    posts = _pending_posts()
    post = posts[0]
    post["human_choice_confirmed"] = True
    post["approval_source"] = "human"
    output = tmp_path / "review.html"
    with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False), \
            patch.object(p, "datetime", FixedReviewDateTime), \
            patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts, lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    assert "Escolha do editor" in html
    assert "Pré-seleção" in html


def test_review_does_not_label_missing_ai_recommendation_as_editorial_decision(tmp_path):
    posts = _pending_posts()
    for post in posts:
        post["shadow_recommendation"] = {"mode": "shadow", "selected_option": -1}
    output = tmp_path / "review.html"
    with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False), \
            patch.object(p, "datetime", FixedReviewDateTime), \
            patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts, lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    assert "Recomendação da IA pendente" in html
    assert "Ainda não existe uma comparação válida para este slot." in html
    assert "Recomendação editorial: Sem recomendação disponível" not in html
    assert "recommendation-pending" in html
    assert "hasShadowRecommendation && optionIndex === recommendationIndex" in html


def test_review_html_compresses_full_queue_without_dropping_export_data(tmp_path):
    posts = _pending_posts(with_images=True) * 100
    expected = json.dumps(posts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output = tmp_path / "review.html"
    with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False), \
            patch.object(p, "datetime", FixedReviewDateTime), \
            patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts, lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    match = re.search(r'decodeReviewPosts\("([A-Za-z0-9+/=]+)"\)', html)
    assert match
    restored = gzip.decompress(base64.b64decode(match.group(1)))
    assert json.loads(restored) == posts
    assert len(html.encode("utf-8")) < len(expected) // 4


def test_review_embeds_only_current_pipeline_and_future_posts(tmp_path):
    posts = _pending_posts()
    stale_past = dict(posts[0], id="old-past", date="2026-12-13")
    stale_future = dict(posts[0], id="old-future", date="2026-12-20",
                        editorial_pipeline_version="old")
    published_past = dict(posts[0], id="published-past", date="2026-12-13", status="published")
    output = tmp_path / "review.html"
    with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False), \
            patch.object(p, "datetime", FixedReviewDateTime), \
            patch.object(p, "REVIEW_HTML_FILES", {"pt": str(output)}):
        p.generate_review_html(posts + [stale_past, stale_future, published_past], lang_filter="pt")
    html = output.read_text(encoding="utf-8")
    match = re.search(r'decodeReviewPosts\("([A-Za-z0-9+/=]+)"\)', html)
    assert match
    decoded = json.loads(gzip.decompress(base64.b64decode(match.group(1))))
    assert [post["id"] for post in decoded] == [post["id"] for post in posts]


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
        assert approval_mode([], date(2026, 12, 15)) == "shadow"
    with patch.dict(os.environ, {
        "EDITORIAL_APPROVAL_MODE": "partial",
        "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1",
    }, clear=False):
        assert approval_mode([], date(2026, 12, 15)) == "partial"
    with patch.dict(os.environ, {
        "EDITORIAL_APPROVAL_MODE": "autonomous",
        "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1",
    }, clear=False):
        assert approval_mode([], date(2026, 12, 15)) == "autonomous"


def test_approval_plan_requires_authorization_for_partial_and_autonomous():
    posts = _pending_posts()
    for mode in ("partial", "autonomous"):
        with patch.dict(os.environ, {
            "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "",
        }, clear=False), patch("editorial_approval.summarize", side_effect=AssertionError("must stay shadow")):
            assert approval_plan(posts, date(2026, 12, 15), mode, lambda *_: [0]) == []


def test_partial_archive_scan_blocks_approval_for_the_whole_edition():
    posts = _pending_posts()
    posts[1]["archive_scan_pending"] = True
    refresh = lambda *_args: (_ for _ in ()).throw(AssertionError("refresh must not run"))
    with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False):
        with patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan(posts, date(2026, 12, 15), "partial", refresh)
    assert choices == []
    assert all(post["automatic_revalidation_error"] == "archive_scan_incomplete" for post in posts)


def test_approval_plan_revalidates_saved_recommendation_without_score_fallback():
    posts = _pending_posts()
    for post in posts:
        post["options"][0]["independent_editorial_review"]["interest"] = 100
        post["options"][1]["independent_editorial_review"]["interest"] = 60
        post["shadow_recommendation"].update(
            selected_option=1,
            title=post["options"][1]["title"],
            article_url=post["options"][1]["article_url"],
        )
    refreshed = []
    with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False), \
            patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
        choices = approval_plan(
            posts, date(2026, 12, 15), "partial",
            lambda options, _edition: refreshed.append(options[0]["article_url"]) or [0],
        )
    assert [index for _post, index in choices] == [1, 1]
    assert refreshed == [post["options"][1]["article_url"] for post in posts]


def test_rejected_recommendation_requests_recomparison_without_approving_reserve():
    posts = _pending_posts()
    for post in posts:
        post["shadow_recommendation"].update(
            title=post["options"][0]["title"],
            article_url=post["options"][0]["article_url"],
        )
    recovered = []

    def recover(post, excluded, _edition):
        recovered.append((post["slot"], excluded))
        candidate = _option(90 + post["slot"])
        candidate["article_url"] = f"https://example.test/recovered-{post['slot']}"
        return [candidate]

    with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False), \
            patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
        choices = approval_plan(
            posts, date(2026, 12, 15), "partial", lambda _options, _edition: [], recover=recover,
        )
    assert choices == []
    assert len(recovered) == 2
    assert all(post["automatic_recovery_pending"] is True for post in posts)
    assert all(len(post["options"]) == 5 for post in posts)
    assert all(post["automatic_revalidation_error"] == "shadow_recommendation_rejected" for post in posts)


def test_invalid_saved_recommendation_stays_pending_without_refresh():
    posts = _pending_posts()
    posts[0]["shadow_recommendation"]["article_url"] = "https://example.test/not-an-option"
    refresh = lambda *_args: (_ for _ in ()).throw(AssertionError("refresh must not run"))
    with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False), \
            patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
        choices = approval_plan(posts, date(2026, 12, 15), "partial", refresh)
    assert choices == []
    assert posts[0]["automatic_revalidation_error"] == "shadow_recommendation_url_mismatch"


def test_legacy_or_non_shadow_recommendation_cannot_auto_approve():
    for field, value, expected in (
            ("mode", "manual", "shadow_recommendation_mode_mismatch"),
            ("comparison_algorithm_version", "comparative-selection-v1",
             "shadow_recommendation_comparison_algorithm_mismatch"),
            ("algorithm_version", "independent-interest-v1", "shadow_recommendation_algorithm_mismatch"),
            ("factual_justification", "", "shadow_recommendation_evidence_invalid")):
        posts = _pending_posts()
        posts[0]["shadow_recommendation"][field] = value
        refresh = lambda *_args: (_ for _ in ()).throw(AssertionError("refresh must not run"))
        with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False), \
                patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan(posts, date(2026, 12, 15), "partial", refresh)
        assert choices == []
        assert posts[0]["automatic_revalidation_error"] == expected


def test_conflicting_refresh_indices_are_not_treated_as_approval():
    posts = _pending_posts()
    with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}, clear=False), \
            patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
        choices = approval_plan(
            posts, date(2026, 12, 15), "partial",
            lambda _options, _edition: {"verified_indices": [0], "rejected_indices": [0]},
        )
    assert choices == []
    assert all(post["automatic_revalidation_error"] == "incomplete_review" for post in posts)


def test_reserve_recovery_keeps_candidate_text_only_before_recommendation():
    from scripts.approve_editorial_day import build_reserve_recovery

    posts = _pending_posts()
    candidate = _option(99)
    candidate["article_url"] = "https://example.test/reserve"
    prepared_calls = []

    def prepare(options, *args, **kwargs):
        prepared_calls.append((options, kwargs))
        return [candidate]

    with patch.object(p, "_edition_batches", return_value=iter([[candidate]])), \
            patch.object(p, "rank_all_stories_for_day", return_value=[candidate]), \
            patch.object(p, "build_selected_history", return_value=[]), \
            patch.object(p, "prepare_options_for_review", side_effect=prepare):
        recover = build_reserve_recovery(posts)
        result = recover(posts[0], set(), date(2026, 12, 15))
    assert result == [candidate]
    assert prepared_calls[0][1]["render_images"] is False
    assert "render_all" not in prepared_calls[0][1]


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


def test_cover_preparation_failure_preserves_approval_and_selected_option():
    options = [_option(1), _option(2)]
    post = {
        "id": "pt_2026-12-15_1", "date": "2026-12-15", "slot": 1,
        "lang": "pt", "status": "approved", "selected_option": 1,
        "approval_source": "human", "options": options,
    }

    def draft(selected, **_):
        selected.update(
            body="texto " * 210,
            body_en="text " * 210 + "end.",
            title_en="Validated title",
            summary_en="Validated description",
            caption_narrative_en="Validated caption",
        )

    with patch.object(p, "generate_option_body_with_ai", side_effect=draft), \
            patch.object(p, "prepare_options_for_review", side_effect=RuntimeError("image service down")), \
            patch.object(p, "sync_approved_pt_to_en") as sync:
        changed, unresolved = p.finalize_approved_editions([post])

    assert changed is True
    assert unresolved == [post["id"]]
    assert post["status"] == "approved"
    assert post["selected_option"] == 1
    assert post["options"][1]["title"] == options[1]["title"]
    assert not post["options"][1].get("image_url")
    sync.assert_not_called()
