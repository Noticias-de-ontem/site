import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from editorial_approval import (approval_mode, automatic_approval_certified, certify_automatic_approval,
                                eligible_option, translation_fingerprint)
from editorial_preferences import train, preference_hint
from scripts.next_review_date import next_review_date, next_incomplete_review_date
from scripts.summarize_shadow_approval import summarize
from publication_ledger import PublicationLedger


class EditorialAutomationTests(unittest.TestCase):
    def test_only_confirmed_human_decisions_train(self):
        post = {"id": "a", "date": "2026-12-10", "lang": "pt", "status": "published",
                "human_choice_confirmed": True, "approval_source": "automatic",
                "options": [{"title": "Decisão pública relevante"}]}
        self.assertEqual(train([post])["positives"], 0)
        post["approval_source"] = "human"
        self.assertEqual(train([post])["positives"], 1)
        self.assertIsNone(preference_hint(post["options"][0], train([post])))

    def test_explicit_rejection_and_relative_choice(self):
        options = [{"title": "Decisão pública relevante"}, {"title": "Comunicação de rotina"}]
        post = {"id": "a", "date": "2026-12-10", "status": "approved", "human_choice_confirmed": True,
                "selected_option": 0, "options": options,
                "review_events": [{"actor": "human", "action": "option_selected", "selected_option": 0}]}
        model = train([post])
        self.assertEqual(model["negatives"], 0)
        self.assertEqual(model["comparisons"], 1)
        self.assertGreater(preference_hint(options[0], model), preference_hint(options[1], model))

    def test_switch_and_option_evidence(self):
        with patch.dict(os.environ, {"EDITORIAL_APPROVAL_MODE": "autonomous", "EDITORIAL_PUBLICATION_SUSPENDED": "true"}):
            self.assertEqual(approval_mode(), "manual")
        day = date(2026, 12, 15)
        option = {"title": "Parlamento aprova medida com impacto público", "source_news_date": "2022-12-15",
                  "source_news_date_verified": True, "source_date_evidence": "metadata", "article_url": "https://example.org/a",
                  "source_headline": "Título original", "editorial_source_excerpt": "Fonte factual",
                  "independent_editorial_review": {"edition": str(day), "source_match": True, "current_relevance": True, "interest": 95},
                  "editorial_tier": "high", "audience_interest_score": 95,
                  "audience_scope": "portugal", "summary": "Resumo", "caption": "Texto", "image_url": "https://example.org/image",
                  "background_source_url": "https://example.org/source"}
        self.assertTrue(eligible_option(option, day, "partial"))
        option["editorial_source_fallback"] = True
        self.assertFalse(eligible_option(option, day, "partial"))
        option.pop("editorial_source_fallback")
        option["independent_editorial_review"]["same_provider_fallback"] = True
        self.assertTrue(eligible_option(option, day, "partial"))
        option["independent_editorial_review"].pop("same_provider_fallback")
        option["source_news_date_verified"] = False
        self.assertFalse(eligible_option(option, day, "autonomous"))

    def test_fingerprint_changes_with_copy(self):
        self.assertNotEqual(translation_fingerprint({"title": "A"}, {"title": "B"}),
                            translation_fingerprint({"title": "A"}, {"title": "C"}))

    def test_reserve_fills_gaps_and_ignores_expired_retries(self):
        today = date(2026, 12, 15)
        self.assertEqual(next_review_date([{"date": "2027-01-20", "slot": 1}], today), today)
        self.assertIsNone(next_incomplete_review_date([], {"2026-12-14": {"status": "incomplete"}}, today))

    def test_shadow_never_counts_automatic_or_old_recommendations(self):
        post = {"date": "2026-12-15", "status": "published", "human_choice_confirmed": True,
                "approval_source": "automatic", "shadow_review_completed": True,
                "shadow_recommendation": {"title": "A", "edition": "2026-12-15", "algorithm_version": "independent-interest-v2"},
                "options": [{"title": "A"}]}
        self.assertEqual(summarize([post], date(2026, 12, 15))["confirmed_comparisons"], 0)

    def test_auto_mode_requires_a_real_trial_and_stops_on_critical_errors(self):
        end = date(2026, 12, 15)
        posts = []
        for offset in range(30):
            day = end - timedelta(days=offset)
            title = f"Notícia {day}"
            posts.append({"id": f"pt_{day}_1", "date": str(day), "slot": 1, "lang": "pt",
                          "status": "published", "human_choice_confirmed": True,
                          "shadow_review_completed": True, "selected_option": 0,
                          "options": [{"title": title, "year": "2020"}],
                          "shadow_recommendation": {"title": title, "year": "2020", "edition": str(day),
                                                    "algorithm_version": "independent-interest-v2"}})
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "EDITORIAL_APPROVAL_MODE": "auto", "EDITORIAL_PUBLICATION_SUSPENDED": "false",
                "EDITORIAL_AUTO_APPROVAL_AUTHORIZED": "1"}):
            certificate = Path(tmp) / "certificate.json"
            self.assertEqual(approval_mode(posts, end, certificate), "shadow")
            self.assertFalse(certify_automatic_approval(posts[:-1], end, certificate))
            self.assertTrue(certify_automatic_approval(posts, end, certificate))
            self.assertEqual(approval_mode(posts, end, certificate), "autonomous")
            tomorrow = end + timedelta(days=1)
            self.assertTrue(automatic_approval_certified(posts, tomorrow, certificate))
            posts[0]["shadow_critical_error"] = True
            self.assertEqual(approval_mode(posts, tomorrow, certificate), "shadow")
            self.assertFalse(certify_automatic_approval(posts, tomorrow, certificate))
            with patch.dict(os.environ, {"EDITORIAL_PUBLICATION_SUSPENDED": "true"}):
                self.assertEqual(approval_mode(posts, tomorrow, certificate), "manual")

    def test_ledger_reuses_confirmation_and_holds_uncertain_requests(self):
        ledger = PublicationLedger.__new__(PublicationLedger)
        ledger.ensure_branch = lambda: None
        ledger.read = lambda path: ({"status": "confirmed", "revision": "a", "result": {"success": True}}, "sha")
        send = lambda: self.fail("A confirmed publication must not be sent again")
        self.assertEqual(ledger.publish("2026-12-15/1/pt/instagram/feed", "a", send, lambda: None,
                                        lambda r: r["success"]), {"success": True})
        ledger.read = lambda path: ({"status": "sending", "revision": "a"}, "sha")
        self.assertIsNone(ledger.publish("2026-12-15/1/pt/instagram/feed", "a", send, lambda: None,
                                         lambda r: r["success"]))
        self.assertIsNone(ledger.publish("2026-12-15/1/pt/instagram/feed", "b", send, lambda: None,
                                         lambda r: r["success"]))
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required to test the review UI")
def test_confirming_human_choice_only_counts_a_prior_shadow_recommendation():
    source = (Path(__file__).resolve().parents[1] / "pregenerator.py").read_text(encoding="utf-8")
    helper = source.split("function hasValidShadowRecommendation(post) {", 1)[1].split(
        "function confirmHumanChoice(post)", 1
    )[0]
    function = source.split("function confirmHumanChoice(post) {", 1)[1].split("function selectedOption(post)", 1)[0]
    script = """const assert = require('node:assert/strict');
        function recordEditorialEvent() {}
        function hasValidShadowRecommendation(post) {""" + helper + """
        function confirmHumanChoice(post) {""" + function + """
        const base = {status:'published', date:'2026-12-19', published_at:'2026-12-19T12:00:00Z',
          options:[{title:'Notícia', article_url:'https://example.test/noticia'}],
          shadow_recommendation:{mode:'shadow', title:'Notícia', article_url:'https://example.test/noticia',
            selected_option:0, edition:'2026-12-19', algorithm_version:'independent-interest-v2',
            comparison_algorithm_version:'comparative-selection-v4', reason:'Maior impacto.',
            factual_justification:'A fonte confirma o facto.', created_at:'2026-12-19T10:00:00Z'}};
        confirmHumanChoice(base);
        assert.equal(base.human_choice_confirmed, true);
        assert.equal(base.shadow_review_completed, true);
        base.shadow_recommendation.created_at = '2026-12-19T13:00:00Z';
        confirmHumanChoice(base);
        assert.equal(base.shadow_review_completed, false);
        delete base.shadow_recommendation;
        confirmHumanChoice(base);
        assert.equal(base.shadow_review_completed, false);
    """
    subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8", check=True, capture_output=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required to test the review UI")
def test_bulk_review_approval_skips_slots_without_exactly_five_options():
    source = (Path(__file__).resolve().parents[1] / "pregenerator.py").read_text(encoding="utf-8")
    function = source.split("function approveAllVisible() {", 1)[1].split(
        "function moveOptionToSibling(postIndex, optionIndex)", 1
    )[0]
    script = """const assert = require('node:assert/strict');
        const posts = [
          {status:'pending', options:[{title:'a'}, {title:'b'}, {title:'c'}, {title:'d'}]},
          {status:'pending', options:[{title:'a'}, {title:'b'}, {title:'c'}, {title:'d'}, {title:'e'}]}
        ];
        const selectedOption = () => null;
        const matchesFilters = () => true;
        const confirmHumanChoice = () => {};
        const recordEditorialEvent = () => {};
        const markDirty = () => {};
        const render = () => {};
        const messages = [];
        const showToast = message => messages.push(message);
        function approveAllVisible() {""" + function + """
        approveAllVisible();
        assert.equal(posts[0].status, 'pending');
        assert.equal(posts[1].status, 'approved');
        assert.match(messages.at(-1), /1 ficaram pendentes por não terem exatamente cinco opções/);
    """
    subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8", check=True, capture_output=True)


def test_generated_review_matches_bulk_approval_guard():
    root = Path(__file__).resolve().parents[1]
    source = (root / "pregenerator.py").read_text(encoding="utf-8")
    generated = (root / "review_pt.html").read_text(encoding="utf-8")
    source_function = source.split("function approveAllVisible() {", 1)[1].split(
        "function moveOptionToSibling(postIndex, optionIndex)", 1
    )[0]
    generated_function = generated.split("function approveAllVisible() {", 1)[1].split(
        "function moveOptionToSibling(postIndex, optionIndex)", 1
    )[0]
    assert generated_function == source_function
    assert 'nextStatus === "approved" && (!Array.isArray(post.options) || post.options.length !== 5)' in source
    assert 'nextStatus === "approved" && (!Array.isArray(post.options) || post.options.length !== 5)' in generated
