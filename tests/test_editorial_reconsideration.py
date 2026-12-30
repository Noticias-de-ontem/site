import pytest

pytestmark = pytest.mark.usefixtures("mock_editorial_priority")

import unittest
import json
import tempfile
from contextlib import chdir
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
import pregenerator as p
from editorial_copy_rules import hidden_pending_review_ids, needs_day_quality_refresh
from scripts.select_editorial_day import daily_budget_exhausted, select
from scripts.next_review_date import next_review_date


class ReconsiderationTests(unittest.TestCase):
    def test_source_evidence_prefers_matching_article_over_generic_context(self):
        item = {"title": "Assembleia aprova alteração das pensões",
                "global_context": "Informação geral sobre o país e os seus serviços.",
                "summary": "A Assembleia aprovou a alteração das pensões para os trabalhadores."}
        self.assertEqual(p._source_evidence_text(item), item["summary"])

    def test_source_evidence_does_not_use_unmatched_page_navigation(self):
        self.assertEqual(p._source_evidence_text({"title": "Alteração das pensões",
                                                 "global_context": "Menu principal e informação geral."}), "")

    def test_provider_outage_stops_scanning_after_the_current_analysis(self):
        day = date(2026, 12, 17)
        articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}") for i in range(50)]
        class Runtime:
            state = {}

        def analyse(*args):
            Runtime.state["deferred_provider_failure"] = {
                "stage": "analysis", "kind": "daily_quota", "retry_seconds": 3600}
            return []

        with tempfile.TemporaryDirectory() as work, chdir(work), \
             patch.dict("os.environ", EDITORIAL_RUNTIME_ENABLED="1"), \
             patch("editorial_runtime.get_runtime", return_value=Runtime()), \
             patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.object(p, "_source_publication_date_matches", return_value="2020-12-17"), \
             patch.object(p, "_triage_all_dated_candidates", side_effect=lambda batch, *a, **kw: (
                 [dict(row, _triage_score=4, _triage_reason="Verificada") for row in batch], [])), \
             patch.object(p, "_analyse_sources", side_effect=analyse) as analysis:
            self.assertEqual(p.rank_all_stories_for_day(articles, "pt", current_date=day), [])
            self.assertEqual(analysis.call_count, 1)
            metrics = Path("temp_pregen/editorial_batches") / str(day) / "selection_metrics.json"
            self.assertFalse(json.loads(metrics.read_text(encoding="utf-8"))["complete"])

    def test_review_rejects_wrong_edition_without_rejecting_historical_years(self):
        day = date(2026, 12, 19)
        self.assertTrue(p._wrong_edition_reference("Relevante para o leitor português em 2024.", day))
        self.assertTrue(p._wrong_edition_reference("Interesse para a edição de 2025.", day))
        self.assertFalse(p._wrong_edition_reference("A decisão de 2020 teve impacto em Portugal.", day))
        self.assertFalse(p._wrong_edition_reference("Interesse para a edição de 2026.", day))

    def test_budget_resets_at_utc_day_boundary(self):
        budget = {"budget_day": "2026-12-16", "requests": 250}
        self.assertTrue(daily_budget_exhausted(budget, 250, datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc)))
        self.assertFalse(daily_budget_exhausted(budget, 250, datetime(2026, 12, 17, tzinfo=timezone.utc)))
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        self.assertFalse(daily_budget_exhausted(budget, 250, now, hydrogen_limit=48, hydrogen_available=True))
        budget.update(requests=298, gemini_hydrogen_requests=48)
        self.assertTrue(daily_budget_exhausted(budget, 250, now, hydrogen_limit=48, hydrogen_available=True))

    def test_production_waits_for_a_free_provider_budget(self):
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        budget = {"budget_day": "2026-12-16", "requests": 294, "gemma_requests": 100}
        self.assertTrue(daily_budget_exhausted(budget, 300, now, production=True,
                                              gemma_limit=100, gemma_available=True))
        self.assertFalse(daily_budget_exhausted(budget, 300, now, production=True,
                                               gemma_limit=100, gemma_available=True,
                                               cloudflare_limit=8000, cloudflare_available=True))

    def test_failed_discovery_clears_previous_complete_metrics(self):
        day = date(2026, 12, 17)
        with tempfile.TemporaryDirectory() as work, chdir(work):
            path = Path("temp_pregen/editorial_batches") / str(day) / "selection_metrics.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"complete": true}', encoding="utf-8")
            with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
                 patch.object(p, "_source_publication_date_matches", return_value="2020-12-17"), \
                 patch.object(p, "_triage_all_dated_candidates", side_effect=RuntimeError("failure")):
                with self.assertRaises(RuntimeError):
                    p.rank_all_stories_for_day([dict(title="Notícia", url="https://example.org/a")],
                                               "pt", current_date=day)
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["complete"])

    def test_finish_reserve_is_reviewed_before_further_discovery(self):
        day = date(2026, 12, 17)
        articles = [dict(title=f"Notícia {i}", url=f"https://example.org/{i}",
                         article_url=f"https://example.org/{i}", audience_interest_score=80,
                         editorial_tier="high", _triage_score=4) for i in range(10)]

        def review(batch, *args, reconsider=False, exclusion_counts=None):
            if reconsider:
                return [dict(item, editorial_tier="lower_relevance") for item in batch]
            return [item for item in batch if int(item["title"].split()[-1]) < 7]

        def choose(items, *_):
            return {1: items[:5], 2: items[5:10]}

        with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.object(p, "_source_publication_date_matches", return_value="2020-12-17"), \
             patch.object(p, "_triage_all_dated_candidates", side_effect=lambda batch,*a,**kw: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], [])), \
             patch.object(p, "_analyse_sources", side_effect=lambda batch,*a: batch), \
             patch.object(p, "_red_team_editorial_review", side_effect=review) as audits, \
             patch.object(p, "_editorial_finish_reserve_due", return_value=True), \
             patch.object(p, "_distinct_reports", side_effect=lambda batch: batch), \
             patch.object(p, "_same_reported_event", return_value=False), \
             patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda batch, *a: batch[:10]), \
             patch.object(p, "select_diverse_slot_options", side_effect=choose), \
             patch.object(p, "_draft_selected", side_effect=lambda batch,*a: batch):
            result = p.rank_all_stories_for_day(articles, "pt", current_date=day)
        self.assertEqual(len(result), 10)
        self.assertTrue(any(call.kwargs.get("reconsider") for call in audits.call_args_list))
        self.assertEqual(sum(row["editorial_tier"] == "lower_relevance" for row in result), 3)

    def test_moved_publication_cannot_fill_a_missing_edition_slot(self):
        day = date(2026, 12, 18)
        posts = [dict(id="pt_2026-12-18_1", date=str(day), lang="pt", slot=1,
                      status="pending", options=[{}]*5, external_suggestions=[{}]*3,
                      editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION),
                 dict(id="pt_2026-11-02_2", date=str(day), lang="pt", slot=2, status="published")]
        self.assertEqual(next_review_date(posts, day), day)

    def test_quality_refresh_never_changes_approved_posts(self):
        invalid = {"date": "2026-12-17", "status": "pending", "lang": "pt",
                   "options": [{"title": "Tema sobre uma medida"}]}
        day = date(2026, 12, 17)
        self.assertTrue(needs_day_quality_refresh([invalid]))
        self.assertEqual(select([invalid], {day: {"status": "ready"}}, day), day)
        approved = dict(invalid, status="approved")
        self.assertFalse(needs_day_quality_refresh([approved]))

    def test_incomplete_drafts_are_hidden_until_refresh_without_hiding_publications(self):
        day = date(2026, 12, 17)
        draft = dict(id="pt_2026-12-17_1", date=str(day), lang="pt", status="pending", options=[{}])
        published = dict(id="pt_2026-11-02_2", date=str(day), lang="pt", status="published")
        self.assertEqual(hidden_pending_review_ids([draft, published]), {draft["id"]})
        self.assertEqual(select([draft, published], {}, day), day)

    def test_only_current_selection_is_visible_but_decisions_are_always_kept(self):
        draft = dict(id="pt_2026-12-21_1", date="2026-12-21", status="pending", lang="pt",
                     editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION)
        other = dict(draft, id="pt_2026-12-21_2", editorial_selection_version=p.EDITORIAL_SELECTION_VERSION)
        with patch("editorial_copy_rules.needs_day_quality_refresh", return_value=False):
            self.assertEqual(hidden_pending_review_ids([draft, other]), {draft["id"], other["id"]})
            for status in ("approved", "published", "skip"):
                self.assertEqual(hidden_pending_review_ids([dict(draft, status=status), other]), set())
            draft["editorial_selection_version"] = p.EDITORIAL_SELECTION_VERSION
            self.assertEqual(hidden_pending_review_ids([draft, other]), set())

    def test_strong_second_score_cannot_promote_a_weak_first_score(self):
        day = date(2026, 12, 17)
        item = dict(title="Medida pública", _source_headline="Medida pública",
                    _source_context="Fonte verificada.", summary="Medida aprovada.",
                    source_news_date="2020-12-17", source_date_evidence="Data verificada.",
                    _risk="", source_profile="test", editorial_tier="high",
                    audience_scope="portugal", audience_interest_score=65,
                    relevance=dict(weighted_score=40, level=4))
        verdict = dict(idx=0, edition=day.isoformat(), verdict="accept", source_match=True,
                       current_relevance=True, independent_interest=85, reason="Interesse concreto.")
        with patch.object(p, "decisions", return_value=[verdict]):
            self.assertEqual(p._red_team_editorial_review([item], "pt", day), [])
            reviewed = p._red_team_editorial_review([item], "pt", day, reconsider=True)
        self.assertEqual(reviewed[0]["editorial_tier"], "lower_relevance")
        self.assertEqual(reviewed[0]["independent_editorial_review"]["decision_interest"], 65)

    def test_anniversary_review_rejects_weak_and_unsupported_events(self):
        candidates = [{"title": f"Evento {i}", "historical_date": "2000-12-17"} for i in range(3)]
        rows = [dict(idx=0, source_match=True, audience_scope="portugal", interest=80, reason="Impacto"),
                dict(idx=1, source_match=True, audience_scope="international", interest=80, reason="Limitado"),
                dict(idx=2, source_match=False, audience_scope="portugal", interest=90, reason="Sem prova")]
        def decide(pool, stage, *args, **kwargs):
            if stage == "anniversary_reconsider":
                return [dict(idx=0, exceptional=False, reason="Impacto insuficiente.")]
            return rows
        with patch.object(p, "decisions", side_effect=decide):
            accepted = p._audit_anniversary_suggestions(candidates, date(2026, 12, 17), "pt")
        self.assertEqual([item["title"] for item in accepted], ["Evento 0"])

    def test_reconsideration_remains_an_independent_gate(self):
        day = date(2026, 12, 17)
        item = dict(title="Relatório sobre condições de trabalho", _source_headline="Relatório sobre condições de trabalho",
                    _source_context="Fonte verificada.", summary="Relatório publicado.",
                    source_news_date="2020-12-17", source_date_evidence="Data verificada.",
                    _risk="", source_profile="test", article_url="https://example.org/a")
        rejected = dict(idx=0, edition=day.isoformat(), verdict="reject", source_match=True,
                        current_relevance=False, independent_interest=30, reason="Interesse insuficiente.")
        with patch.object(p, "decisions", return_value=[rejected]) as decisions:
            result = p._red_team_editorial_review([item], "pt", day, reconsider=True)
        self.assertEqual(result, [])
        self.assertEqual(decisions.call_args.args[1], "audit_reconsider")


if __name__ == "__main__":
    unittest.main()


def test_anniversary_reconsideration_continues_after_rejections():
    candidates = [{"title": f"Acontecimento distinto {i}", "historical_date": "2000-12-17"}
                  for i in range(5)]
    calls = []

    def decide(pool, stage, day, lang, prompt, records, *args, **kwargs):
        calls.append((stage, len(records)))
        if stage == "anniversary_audit":
            return [dict(idx=i, source_match=True, audience_scope="international", interest=80,
                         reason="Interesse intermédio.") for i in range(len(records))]
        assert stage == "anniversary_reconsider"
        return [dict(idx=i, exceptional=not row["title"].endswith(("2", "4")), reason="Revisão independente.")
                for i, row in enumerate(records)]

    with patch.object(p, "decisions", side_effect=decide):
        accepted = p._audit_anniversary_suggestions(candidates, date(2026, 12, 17), "pt")
    assert len(accepted) == 3
    assert calls.count(("anniversary_reconsider", 3)) == 1
    assert ("anniversary_reconsider", 2) in calls


def test_anniversary_reconsideration_stops_before_auditing_entire_feed():
    candidates = [{"title": f"Acontecimento distinto {i}"} for i in range(30)]
    audited = []

    def decide(pool, stage, day, lang, prompt, records, *args, **kwargs):
        if stage == "anniversary_audit":
            audited.extend(records)
            return [dict(idx=i, source_match=True, audience_scope="international", interest=80,
                         reason="Interesse intermédio.") for i in range(len(records))]
        assert stage == "anniversary_reconsider"
        return [dict(idx=i, exceptional=True, reason="Interesse excecional.") for i in range(len(records))]

    with patch.object(p, "decisions", side_effect=decide):
        accepted = p._audit_anniversary_suggestions(candidates, date(2026, 12, 17), "pt")
    assert len(accepted) == 3
    assert len(audited) == 6

