import os
import unittest
from datetime import date, datetime, timedelta, timezone
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from editorial_approval import (
    PUBLICATION_REVALIDATION_VERSION,
    approval_plan,
    publication_revalidation_status,
    revalidate_option_for_publication,
)


def make_option(day="2022-12-15", title="Parlamento aprova medida relevante"):
    return {
        "title": title,
        "summary": "Medida com efeito concreto para o público.",
        "caption": "A decisão teve impacto documentado.",
        "image_url": "https://example.org/image.jpg",
        "background_source_url": "https://example.org/photo",
        "source_news_date": day,
        "source_news_date_verified": True,
        "source_date_evidence": "meta:pubdate",
        "article_url": "https://example.org/article",
        "source_headline": "Parlamento aprova medida relevante",
        "editorial_source_excerpt": "O parlamento aprovou a medida relevante.",
        "audience_scope": "portugal",
        "editorial_tier": "high",
        "audience_interest_score": 95,
        "independent_editorial_review": {
            "edition": "2026-12-15",
            "source_match": True,
            "current_relevance": True,
            "interest": 95,
        },
    }


def add_recommendation(post, index=0):
    option = post["options"][index]
    post["shadow_recommendation"] = {
        "mode": "shadow",
        "algorithm_version": "independent-interest-v2",
        "comparison_algorithm_version": "comparative-selection-v2",
        "selected_option": index,
        "edition": post["date"],
        "title": option["title"],
        "year": option.get("year", ""),
        "article_url": option["article_url"],
        "reason": "Comparação independente.",
        "factual_justification": "Facto documentado na fonte selecionada.",
    }
    return post


class PublicationRevalidationTests(unittest.TestCase):
    def test_incomplete_or_relative_copy_cannot_be_published(self):
        edition = date(2026, 12, 15)
        for field, value in (("summary", "A medida foi aprovada com"),
                             ("caption", "A decisão foi \"aprovada."),
                             ("title", "Parlamento aprova medida hoje")):
            option = make_option()
            option[field] = value
            self.assertEqual(publication_revalidation_status(option, edition),
                             (False, "copy is incomplete or lacks a historical context"))

    def test_publisher_runs_independent_reviewer_for_a_prepared_reserve(self):
        from publisher import get_approved_post

        edition = "2026-12-15"
        option = make_option()
        entry = {
            "id": f"pt_{edition}_1", "date": edition, "slot": 1,
            "lang": "pt", "status": "approved", "selected_option": 0,
            "approval_source": "human", "options": [option],
        }
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "pending.json"
            path.write_text(json.dumps([entry]), encoding="utf-8")
            with patch("publisher._archive_pair_ready", return_value=True), \
                 patch("publisher._independent_publication_verifier", return_value={"verified": True, "reason": "fresh"}) as verifier:
                result, rows = get_approved_post("pt", 1, edition, path)
        self.assertIsNotNone(result)
        self.assertEqual(verifier.call_count, 1)
        self.assertEqual(result["publication_revalidation_status"], "passed")
        self.assertEqual(rows[0]["publication_revalidation_status"], "passed")

    def test_revalidation_requires_exact_date_and_recent_independent_check(self):
        edition = date(2026, 12, 15)
        option = make_option()
        checked = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)
        self.assertEqual(
            publication_revalidation_status(
                option, edition, now=checked, require_fresh=True
            ),
            (False, "publication revalidation timestamp is missing"),
        )
        option["publication_revalidated_at"] = checked.isoformat()
        self.assertEqual(
            publication_revalidation_status(
                option, edition, now=checked + timedelta(hours=37), require_fresh=True
            ),
            (False, "publication revalidation has expired"),
        )
        option["source_news_date"] = "2022-12-14"
        self.assertEqual(
            publication_revalidation_status(option, edition),
            (False, "source date does not match the target edition"),
        )

    def test_independent_verifier_stamps_successful_reserve_option(self):
        option = make_option()
        now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        ok, reason = revalidate_option_for_publication(
            option, date(2026, 12, 15), lambda _option, _edition: {"verified": True, "reason": "atualizado"}, now=now
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "atualizado")
        self.assertEqual(option["publication_revalidation_version"], PUBLICATION_REVALIDATION_VERSION)
        self.assertEqual(option["publication_revalidated_at"], now.isoformat())

    def test_automatic_plan_recovers_a_candidate_after_all_displayed_options_fail(self):
        edition = date(2026, 12, 15)
        posts = []
        for slot in (1, 2):
            options = []
            for idx in range(5):
                option = make_option(title=f"Parlamento aprova medida relevante {slot}-{idx}")
                option["article_url"] = f"https://example.org/{slot}-{idx}"
                options.append(option)
            posts.append({
                "id": f"pt_{edition}_{slot}", "date": edition.isoformat(), "slot": slot,
                "lang": "pt", "status": "pending", "options": options,
            })
            add_recommendation(posts[-1], 0)

        def refresh(_options, _edition):
            return []

        def recover(post, excluded, _edition):
            option = make_option(title=f"Recuperada para o slot {post['slot']}")
            option["article_url"] = f"https://example.org/recovered-{post['slot']}"
            self.assertNotIn(option["article_url"], excluded)
            return [option]

        with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}), \
                patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan(posts, edition, "partial", refresh, recover=recover)
        self.assertEqual(choices, [])
        self.assertTrue(all(post.get("automatic_recovery_pending") for post in posts))
        self.assertTrue(all(len(post["options"]) == 5 for post in posts))

    def test_automatic_plan_ignores_a_moved_publication_on_the_same_calendar_day(self):
        edition = date(2026, 12, 15)
        posts = [add_recommendation(dict(id=f"pt_{edition}_{slot}", date=str(edition), slot=slot,
                                         lang="pt", status="pending",
                                         options=[dict(make_option(), article_url=f"https://example.org/{slot}")]))
                 for slot in (1, 2)]
        posts.append(dict(id="pt_2026-11-02_2", date=str(edition), slot=2, lang="pt", status="published"))
        with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}), \
                patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan(posts, edition, "partial", lambda options, day: [0])
        self.assertEqual([post["slot"] for post, _ in choices], [1, 2])

    def test_provider_failure_does_not_trigger_recovery_or_approval(self):
        edition = date(2026, 12, 15)
        post = {
            "id": f"pt_{edition}_1", "date": edition.isoformat(), "slot": 1,
            "lang": "pt", "status": "pending", "options": [make_option()],
        }
        add_recommendation(post)
        second = {
            "id": f"pt_{edition}_2", "date": edition.isoformat(), "slot": 2,
            "lang": "pt", "status": "pending", "options": [make_option(title="Outra medida pública relevante")],
        }
        add_recommendation(second)
        recovered = []

        def refresh(_options, _edition):
            raise TimeoutError("provider unavailable")

        def recover(*_args):
            recovered.append(True)
            return [make_option(title="Nunca deve ser usada")]

        with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}), \
                patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan([post, second], edition, "partial", refresh, recover=recover)
        self.assertEqual(choices, [])
        self.assertEqual(recovered, [])
        self.assertEqual(post["automatic_revalidation_error"], "TimeoutError")

    def test_incomplete_review_does_not_reject_or_replace_unanswered_options(self):
        edition = date(2026, 12, 15)
        posts = [add_recommendation({"id": f"pt_{edition}_{slot}", "date": str(edition), "slot": slot,
                                     "lang": "pt", "status": "pending",
                                     "options": [dict(make_option(), article_url=f"https://example.org/{slot}")]})
                 for slot in (1, 2)]
        recovered = []
        with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}), \
                patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": True}):
            choices = approval_plan(posts, edition, "partial",
                                    lambda *_: {"verified_indices": [], "rejected_indices": []},
                                    recover=lambda *args: recovered.append(args))
        self.assertEqual(choices, [])
        self.assertEqual(recovered, [])
        self.assertTrue(all("automatic_rejected_urls" not in post for post in posts))
        self.assertTrue(all(post["automatic_revalidation_error"] == "incomplete_review" for post in posts))

    def test_partial_review_reports_only_explicit_decisions(self):
        from scripts.approve_editorial_day import refresh

        options = [make_option(title=f"Decisão pública relevante {i}") for i in range(3)]
        with patch("pregenerator.get_current_portugal_news_context", return_value=[]), \
             patch("editorial_steps.decisions", return_value=[{"idx": 0, "verified": True},
                                                             {"idx": 2, "verified": False}]):
            result = refresh(options, date(2026, 12, 15), detailed=True)
        self.assertEqual(result, {"verified_indices": [0], "rejected_indices": [2]})

    def test_certified_auto_mode_continues_after_human_window_moves(self):
        import json
        import tempfile
        from pathlib import Path

        edition = date(2026, 12, 15)
        posts = [add_recommendation({"id": f"pt_{edition}_{slot}", "date": str(edition), "slot": slot,
                                     "lang": "pt", "status": "pending",
                                     "options": [dict(make_option(), article_url=f"https://example.org/{slot}")]})
                 for slot in (1, 2)]
        certificate = {"algorithm_version": "independent-interest-v2", "window_start": "2026-11-15",
                       "window_end": "2026-12-14", "days_covered": 30, "confirmed_comparisons": 60,
                       "concordance_rate": 0.95, "critical_errors": 0}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "certificate.json"
            path.write_text(json.dumps(certificate), encoding="utf-8")
            with patch.dict(os.environ, {"EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}), \
                 patch("editorial_approval.APPROVAL_CERTIFICATE", path), \
                 patch("editorial_approval.summarize", return_value={"meets_experimental_threshold": False}):
                choices = approval_plan(posts, edition, "autonomous", lambda *_: [0])
        self.assertEqual(len(choices), 2)


if __name__ == "__main__":
    unittest.main()
