import unittest
from datetime import date

from editorial_calendar import EDITORIAL_PIPELINE_VERSION
from scripts.audit_editorial_day import audit_day


def _option(index, *, article_day="2021-12-15", title=None, **extra):
    year = article_day[:4]
    title = title or f"Decisão pública relevante número {index}"
    option = {
        "title": title,
        "summary": f"Resumo factual da decisão pública relevante número {index}.",
        "caption": f"A decisão pública relevante número {index} teve impacto concreto.",
        "overlay_description": f"Decisão pública relevante número {index}.",
        "source_headline": title,
        "editorial_source_excerpt": title,
        "article_url": f"https://example.test/noticia-{index}",
        "year": year,
        "source_news_date": article_day,
        "source_news_date_verified": True,
        "source_date_evidence": "metadata: publicação na data indicada",
        "image_url": f"https://example.test/image-{index}.jpg",
        "background_source_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
        "editorial_tier": "high",
        "audience_scope": "portugal",
        "audience_interest_score": 80,
        "relevance": {"weighted_score": 80, "level": 2,
                      "justification": "Decisão com impacto público documentado."},
        "independent_editorial_review": {"interest": 80, "source_match": True, "current_relevance": True},
    }
    option.update(extra)
    return option


def _posts(*, status="pending", bad=None, with_translation=False):
    target = "2026-12-15"
    bad = bad or {}
    slots = []
    counter = 0
    for slot in (1, 2):
        options = []
        for _ in range(5):
            counter += 1
            options.append(_option(counter, **bad.get(counter, {})))
        suggestions = [
            {
                "suggestion_type": "anniversary", "source_type": "wikipedia_onthisday",
                "year": "2001", "day": 15, "month": 12,
                "historical_date": "2001-12-15", "title": f"Efeméride documentada {slot}",
                "summary": "Acontecimento histórico documentado.",
                "source_url": f"https://example.test/wiki-{slot}",
                "date_source_url": "https://pt.wikipedia.org/api/rest_v1/feed/onthisday/events/12/15",
                "source_verified": True, "date_evidence": "15 de dezembro de 2001",
                "source_excerpt": "Acontecimento documentado em 15 de dezembro de 2001.",
            },
            {
                "suggestion_type": "contextual", "source_type": "verified_context",
                "year": "2020", "historical_date": "2020-12-15",
                "title": f"Ligação documentada {slot}", "summary": "Ligação factual documentada.",
                "source_url": f"https://example.test/history-{slot}",
                "current_event_url": f"https://example.test/current-{slot}",
                "current_context_seen_date": "2026-12-14",
                "context_evidence": {
                    "event_anchor": "Acordo Aurora", "anchor_kind": "event",
                    "historical_quote": "O Acordo Aurora foi assinado.",
                    "current_quote": "O Acordo Aurora voltou a ser debatido.",
                },
            },
            {
                "suggestion_type": "archive", "source_type": "verified_archive",
                "year": "2021", "title": f"Arquivo verificado {slot}",
                "summary": "Notícia de arquivo com data confirmada.",
                "source_url": f"https://example.test/archive-{slot}",
                "source_news_date": "2021-12-15",
                "source_date_evidence": "metadata: publicação na data indicada",
            },
        ]
        slots.append({
            "id": f"pt_{target}_{slot}", "date": target, "slot": slot,
            "lang": "pt", "status": status,
            "editorial_pipeline_version": EDITORIAL_PIPELINE_VERSION,
            "selected_option": 0, "options": options,
            "external_suggestions": suggestions,
        })
    if with_translation:
        chosen = slots[0]["options"][0]
        slots.append({
            "id": f"en_{target}_1", "date": target, "slot": 1, "lang": "en",
            "status": status, "selected_option": 0,
            "options": [{**chosen, "title": "A relevant public decision"}],
        })
    return slots


class AuditEditorialDayTests(unittest.TestCase):
    target = date(2026, 12, 15)

    def test_quality_fields_are_reported_for_a_complete_day(self):
        report = audit_day(_posts(), self.target)
        self.assertTrue(report["complete"])
        self.assertEqual(report["options_with_verified_target_date"], 10)
        self.assertEqual(report["options_with_image_provenance"], 10)
        self.assertEqual(report["options_with_source_title_match"], 10)
        self.assertEqual(report["options_with_clean_text"], 10)

    def test_encoding_and_truncated_title_are_critical(self):
        posts = _posts(bad={1: {"title": "Notícia truncada…"},
                           2: {"summary": "Texto com � acento danificado"}})
        report = audit_day(posts, self.target)
        self.assertFalse(report["complete"])
        self.assertIn("slot_1_has_truncated_title", report["issues"])
        self.assertIn("slot_1_has_text_encoding_or_truncation_artifact", report["issues"])

    def test_metadata_artifact_and_title_limit_are_critical(self):
        posts = _posts(bad={1: {
            "title": "Uma decisão pública com consequências muito amplas para todas as comunidades portuguesas",
            "relevance": {"weighted_score": 80, "level": 2, "justification": "Análise concluída áreas邻"},
        }})
        report = audit_day(posts, self.target)
        self.assertIn("slot_1_has_title_over_70_characters", report["issues"])
        self.assertIn("slot_1_has_editorial_metadata_artifact", report["issues"])
        self.assertIn({"slot": 1, "option": 0, "fields": ["relevance.justification"]}, report["metadata_artifacts"])

    def test_suggestions_can_be_shared_by_slots_but_must_be_distinct_within_a_day(self):
        posts = _posts()
        shared = dict(posts[0]["external_suggestions"][0],
                      source_url="https://example.test/context", title="Contexto repetido")
        posts[0]["external_suggestions"][0] = shared
        posts[1]["external_suggestions"][0] = dict(shared)
        self.assertTrue(audit_day(posts, self.target)["complete"])
        posts[1]["external_suggestions"][1] = dict(shared)
        report = audit_day(posts, self.target)
        self.assertIn("slot_2_has_duplicate_external_suggestions", report["issues"])

    def test_different_headline_focus_requires_semantic_verification(self):
        posts = _posts(bad={1: {"summary": "Os transportes ferroviários terão horários diferentes."}})
        self.assertIn("slot_1_option_has_unverified_headline_focus", audit_day(posts, self.target)["issues"])
        posts[0]["options"][0]["headline_fact_alignment_verified"] = True
        self.assertTrue(audit_day(posts, self.target)["complete"])

    def test_missing_source_url_cannot_pass_as_verified(self):
        posts = _posts(bad={1: {"article_url": ""}})
        self.assertIn("slot_1_option_missing_valid_source_url", audit_day(posts, self.target)["issues"])

    def test_isolated_500_source_gate_allows_optional_suggestions_to_be_missing(self):
        posts = _posts()
        for post in posts:
            post["external_suggestions"] = []

        ordinary = audit_day(posts, self.target)
        isolated = audit_day(posts, self.target, allow_missing_external_suggestions=True)

        self.assertIn("slot_1_has_0_external_suggestions", ordinary["issues"])
        self.assertIn("slot_2_has_0_external_suggestions", ordinary["issues"])
        self.assertNotIn("slot_1_has_0_external_suggestions", isolated["issues"])
        self.assertNotIn("slot_2_has_0_external_suggestions", isolated["issues"])
        self.assertIn("slot_1_has_0_external_suggestions", isolated["warnings"])
        self.assertIn("slot_2_has_0_external_suggestions", isolated["warnings"])

        posts[0]["external_suggestions"] = [_posts()[0]["external_suggestions"][0]]
        partial = audit_day(posts, self.target, allow_missing_external_suggestions=True)
        self.assertIn("slot_1_has_1_external_suggestions", partial["issues"])

    def test_missing_provenance_is_a_warning_for_published_legacy_data(self):
        posts = _posts(status="published", bad={1: {"background_source_url": ""}})
        report = audit_day(posts, self.target)
        self.assertTrue(report["complete"])
        self.assertIn("slot_1_published_image_provenance_unknown", report["warnings"])

    def test_published_legacy_records_report_old_review_shape_as_warnings(self):
        posts = _posts(status="published")
        for post in posts:
            post.pop("editorial_pipeline_version")
            post["options"] = post["options"] + [dict(option) for option in post["options"]]
            post["external_suggestions"] = []
        posts[0]["options"][0]["title"] = "Título legado truncado…"
        posts[1]["options"][0]["article_url"] = "https://example.test/extra-legacy-story"

        report = audit_day(posts, self.target)

        self.assertTrue(report["complete"])
        self.assertIn("slot_1_has_10_options", report["warnings"])
        self.assertIn("slot_1_has_truncated_title", report["warnings"])
        self.assertIn("slot_1_has_0_external_suggestions", report["warnings"])
        self.assertIn("only_11_distinct_stories_for_10_options", report["warnings"])

    def test_missing_source_date_is_a_warning_for_published_legacy_data(self):
        posts = _posts(status="published", bad={1: {
            "source_news_date": "", "source_news_date_verified": False,
            "source_date_evidence": "",
        }})
        report = audit_day(posts, self.target)
        self.assertTrue(report["complete"])
        self.assertIn("slot_1_option_missing_verified_target_date", report["warnings"])

    def test_context_without_evidence_is_reported_for_review(self):
        posts = _posts()
        posts[0]["status"] = "published"
        posts[0]["external_suggestions"][1].pop("context_evidence")
        report = audit_day(posts, self.target)
        self.assertIn("slot_1_contextual_missing_context_evidence", report["warnings"])
        posts[0]["status"] = "pending"
        posts[0]["external_suggestions"][1]["context_evidence"] = {
            "event_anchor": "Acordo Aurora", "anchor_kind": "event",
            "historical_quote": "O Acordo Aurora foi assinado.",
            "current_quote": "O Acordo Aurora voltou a ser debatido.",
        }
        self.assertNotIn("slot_1_contextual_missing_context_evidence", audit_day(posts, self.target)["issues"])

    def test_current_pipeline_rejects_missing_anniversary_and_archive_evidence(self):
        posts = _posts()
        posts[0]["external_suggestions"][0].pop("date_source_url")
        posts[0]["external_suggestions"][2].pop("source_date_evidence")
        report = audit_day(posts, self.target)
        self.assertIn("slot_1_anniversary_wikipedia_missing_date_source", report["issues"])
        self.assertIn("slot_1_archive_missing_source_date_evidence", report["issues"])

    def test_ai_anniversary_needs_date_evidence_and_urls_must_parse(self):
        posts = _posts()
        suggestion = posts[0]["external_suggestions"][0]
        suggestion["source_type"] = "ai_verified_source"
        suggestion.pop("date_evidence")
        self.assertIn("slot_1_anniversary_ai_missing_date_evidence", audit_day(posts, self.target)["issues"])
        suggestion["date_evidence"] = "O acontecimento ocorreu em 15 de dezembro de 2001."
        suggestion["source_url"] = "https://[invalid"
        self.assertIn("slot_1_external_suggestion_missing_valid_source_url", audit_day(posts, self.target)["issues"])

    def test_anniversary_requires_verified_source_excerpt(self):
        posts = _posts()
        posts[0]["external_suggestions"][0].pop("source_verified")
        self.assertIn("slot_1_anniversary_missing_verified_source_evidence", audit_day(posts, self.target)["issues"])

    def test_translation_pair_must_point_to_same_source(self):
        posts = _posts(status="approved", with_translation=True)
        posts[-1]["options"][0]["article_url"] = "https://example.test/other"
        report = audit_day(posts, self.target)
        self.assertFalse(report["complete"])
        self.assertIn("slot_1_translation_source_mismatch", report["issues"])

    def test_moved_publication_does_not_count_as_an_edition_slot(self):
        posts = _posts()
        posts.append({"id": "pt_2026-11-02_2", "date": self.target.isoformat(),
                      "slot": 2, "lang": "pt", "status": "published", "options": [{}]})
        self.assertTrue(audit_day(posts, self.target)["complete"])
        self.assertEqual(audit_day(posts, self.target)["entries"], 2)


if __name__ == "__main__":
    unittest.main()
