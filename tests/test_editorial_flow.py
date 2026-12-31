import pytest
from contextlib import chdir

pytestmark = pytest.mark.usefixtures("mock_editorial_priority")

import unittest
import os
import tempfile
from datetime import date
from unittest.mock import patch
import pregenerator as p
import editorial_shortlist
import editorial_steps


class EditorialFlowTests(unittest.TestCase):
    def test_isolated_review_can_finish_after_500_sources_without_closing_archive(self):
        previous_cwd = os.getcwd()
        try:
            for target in (date(2027, 3, 12), date(2027, 4, 28)):
                with tempfile.TemporaryDirectory() as temp_dir, chdir(temp_dir), patch.dict(
                        os.environ, {"EDITORIAL_ISOLATED_TEST_BYPASS_PAUSE": "1"}):
                    metrics_path = ("temp_pregen/editorial_batches/" + target.isoformat()
                                    + "/selection_metrics.json")
                    os.makedirs(os.path.dirname(metrics_path), exist_ok=True)
                    with open(metrics_path, "w", encoding="utf-8") as metrics_file:
                        metrics_file.write('{"edition":"' + target.isoformat()
                                           + '","verified_sources":1900}')

                    def article(i):
                        source_day = f"2020-{target.month:02}-{target.day:02}"
                        return {"source_published_at": source_day, "year": "2020",
                                "title": f"Notícia verificada {i}", "summary": f"Facto {i}",
                                "category": "SOCIEDADE", "url": f"https://example.org/{target}/{i}",
                                "article_url": f"https://example.org/{target}/{i}", "audience_interest_score": 85,
                                "editorial_tier": "high", "_triage_score": 4,
                                "_triage_reason": "Fonte verificada", "_editorial_priority_score": 90,
                                "_source_headline": f"Notícia verificada {i}",
                                "_source_context": f"Contexto verificado {i}", "_source": f"Fonte {i}",
                                "_risk": "low", "source_profile": "newspaper"}

                    selected_before_queue_end = []
                    analyzed_rows = []
                    suggestion_results = []
                    suggestion_candidate_counts = []
                    verified_suggestions = [
                        {"suggestion_type": "archive", "source_type": "verified_archive",
                         "year": "2020", "source_news_date": f"2020-{target.month:02}-{target.day:02}",
                         "source_date_evidence": "time:published", "source_url": f"https://example.org/suggestion/{i}",
                         "title": f"Sugestão verificada {i}", "summary": f"Facto independente {i}"}
                        for i in range(3)
                    ]

                    def choose(items, *_):
                        selected_before_queue_end.append(True)
                        return {1: items[:5], 2: items[5:10]}

                    def analyze(rows, *args):
                        analyzed_rows.extend(rows)
                        return [dict(row, editorial_tier="high") for row in rows]

                    def suggestion_reserve_candidates(rows, selected, *args):
                        suggestion_candidate_counts.append(len(rows))
                        return verified_suggestions

                    sources = [article(i) for i in range(500)]
                    discovery_status = {}
                    suggestion_reserve = []
                    with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
                         patch.object(editorial_steps, "plan_headline_lots",
                                      side_effect=lambda rows, *a, **k: (rows, [], True)), \
                         patch.object(p, "_triage_all_dated_candidates",
                                      side_effect=lambda rows, *a, **k: ([dict(row, _triage_score=4,
                                      _triage_reason="Fonte verificada", _editorial_priority_score=90)
                                                                       for row in rows], [])), \
                         patch.object(editorial_shortlist, "rank_verified_candidates",
                                      side_effect=lambda rows, *a, limit, **k: (
                                          list(rows[:limit]), list(rows[limit:]))), \
                         patch.object(editorial_steps, "refine_triage_priority",
                                      side_effect=lambda _pool, rows, *a, **k: rows), \
                         patch.object(p, "_analyse_sources", side_effect=analyze), \
                         patch.object(p, "_red_team_editorial_review", side_effect=lambda rows, *a, **k: rows), \
                         patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda rows, *a: rows[:10]), \
                         patch.object(p, "select_diverse_slot_options", side_effect=choose), \
                         patch.object(p, "_refresh_selected_source_anchors"), \
                         patch.object(p, "_archive_suggestion_reserves",
                                      side_effect=suggestion_reserve_candidates), \
                         patch.object(p, "generate_day_suggestions", side_effect=AssertionError("não deve chamar modelos opcionais")), \
                         patch.object(p, "_draft_selected", side_effect=lambda rows, *a: rows), \
                         patch.object(p, "repair_selected_metadata", return_value=True):
                        result = p.rank_all_stories_for_day(
                            sources[:100], "pt", current_date=target, further_batches=[sources[100:]],
                            discovery_status=discovery_status, suggestion_reserve=suggestion_reserve,
                            suggestion_results=suggestion_results)

                    self.assertEqual(len(result), 10)
                    self.assertTrue(selected_before_queue_end)
                    self.assertLess(len(analyzed_rows), 100)
                    self.assertFalse(discovery_status["archive_scan_complete"])
                    self.assertEqual(discovery_status["archive_scan_error"], "source_threshold_reached")
                    self.assertEqual(discovery_status["verified_sources"], 500)
                    self.assertEqual(discovery_status["archive_scan_limit"], 500)
                    self.assertEqual(suggestion_results, verified_suggestions)
                    self.assertGreater(suggestion_candidate_counts[0], 10)
        finally:
            os.chdir(previous_cwd)

    def test_historical_anniversaries_can_reach_editorial_review(self):
        milestone = {"date": "2015-12-16 12:00:00", "title": "Marco histórico assinala 50 anos"}
        with patch.object(p, "load_posts_for_date", return_value=[milestone]):
            self.assertEqual(p.get_historical_news_for_date(date(2026, 12, 16), "pt"), [milestone])
        candidate = {"audience_scope": "international", "audience_interest_score": 65,
                     "relevance": {"weighted_score": 88, "level": 2}}
        self.assertTrue(p._eligible_for_independent_review(candidate))
        self.assertFalse(p._is_high_quality_candidate(candidate))

    def test_verified_huggingface_fact_can_use_indexed_date_provenance(self):
        source = {
            "source_platform": "arquivo.pt",
            "source_published_at": "2015-12-16",
            "source_date_evidence": "time:published",
            "archive_capture_at": "20161216120000",
            "year": "2015",
        }
        target = date(2026, 12, 16)
        self.assertEqual(p._source_publication_date_matches(source, target), "")
        verified = dict(source, source_date_verified=True,
                        source_date_verification="archive_news_index_v7")
        self.assertEqual(p._source_publication_date_matches(verified, target), "2015-12-16")
        for invalid in (
            dict(verified, source_date_verification="unrecognized"),
            dict(verified, archive_capture_at="20141216120000"),
            dict(verified, source_date_evidence="capture:timestamp"),
        ):
            self.assertEqual(p._source_publication_date_matches(invalid, target), "")

    def test_same_day_named_action_survives_different_headline_rewrites(self):
        first = dict(year="2015", source_news_date="2015-12-11",
                     _source_headline="Maria Martins distinguida em Lisboa",
                     title="Prémio entregue em Lisboa", summary="A cerimónia decorreu na capital.")
        second = dict(first, _source_headline="Maria Martins distinguida pela Academia",
                      title="Academia homenageia investigadora", summary="O júri escolheu a vencedora.")
        self.assertTrue(p._same_reported_event(first, second))
        self.assertFalse(p._same_reported_event(first, dict(second, source_news_date="2015-12-12")))
        self.assertFalse(p._same_reported_event(first, dict(second, _source_headline="Maria Martins eleita em Lisboa")))

    def test_same_source_story_is_deduplicated_across_archive_years(self):
        first = dict(
            year="2020", source_news_date="2020-03-12",
            _source_headline="Ministério suspende serviço após falha técnica",
            _source_context="O Ministério suspendeu o serviço após uma falha técnica. A suspensão afetou o funcionamento nacional.",
            title="Serviço suspenso após falha técnica",
        )
        second = dict(
            year="2021", source_news_date="2021-03-12",
            _source_headline="Ministério suspende serviço após falha técnica",
            _source_context="O Ministério suspendeu o serviço após uma falha técnica. A suspensão afetou o funcionamento nacional.",
            title="Falha técnica leva à suspensão do serviço",
        )
        self.assertTrue(p._same_reported_event(first, second))
        self.assertEqual(len(p._distinct_reports([first, second])), 1)

    def test_same_subject_in_distinct_yearly_phases_is_not_deduplicated(self):
        first = dict(
            year="2020", source_news_date="2020-03-12",
            _source_headline="Ministério anuncia investigação ao serviço",
            _source_context="O Ministério anunciou uma investigação para apurar falhas no serviço.",
        )
        second = dict(
            year="2021", source_news_date="2021-03-12",
            _source_headline="Ministério publica resultados da investigação",
            _source_context="O Ministério divulgou os resultados e anunciou novas medidas para o serviço.",
        )
        self.assertFalse(p._same_reported_event(first, second))

    def test_external_partial_selection_retains_choices_and_fills_from_dated_feed(self):
        events = [dict(year=y, text=f"Acontecimento {y}") for y in range(2000, 2004)]
        with patch.object(p.requests, "get") as get, patch.object(p, "_load_used_external_titles", return_value=[]), \
             patch.object(p, "NVIDIA_DISABLED", False), \
             patch.object(p, "score_nvidia_candidate", return_value=0), \
             patch.object(p, "_select_wikipedia_event_page", return_value=("Acontecimento", "https://pt.wikipedia.org/wiki/Acontecimento", {})), \
             patch.object(p, "_verify_wikipedia_anniversary_source", side_effect=lambda item, *_: dict(item, source_verified=True, source_excerpt="Data verificada")), \
             patch.object(p, "_audit_anniversary_suggestions", side_effect=lambda rows, *_: rows[:3]), \
             patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.object(p.nvidia_pool, "chat_json", return_value='{"wikipedia_indices":[3,1]}'):
            get.return_value.json.return_value = {"events": events}
            result = p.generate_external_day_suggestions(date(2026, 12, 11), "pt")
        self.assertEqual([x["historical_date"] for x in result], ["2003-12-11", "2001-12-11", "2000-12-11"])

    def test_archived_photo_fallback_only_considers_same_event_on_same_date(self):
        from archive_news_index import ArchiveNewsIndex
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as work, patch.dict(p.os.environ, ARQUIVO_CDXJ_DIR=work):
            db = ArchiveNewsIndex(Path(work) / "archive_news_metadata.sqlite")
            def source(i, day, title):
                url = f"https://example.org/article/{i}"
                return dict(title=title, summary="A estudante Maria Martins recebeu o prémio nacional em Lisboa.",
                            url=url, source_url=f"https://arquivo.pt/wayback/20151213123456/{url}",
                            archive_capture_at="20151213123456", source_published_at=day,
                            source_date_evidence="meta:pubdate", publication_evidence=[[day, "meta:pubdate"]])
            rows = [source(0, "2015-12-11", "Maria Martins distinguida pela Academia"),
                    source(1, "2015-12-12", "Maria Martins distinguida pela Academia"),
                    source(2, "2015-12-11", "Maria Martins eleita presidente"),
                    source(3, "2015-12-11", "Maria Martins distinguida em Lisboa")]
            db.put_many(rows)
            option = dict(rows[0], source_news_date_verified=True, source_news_date="2015-12-11",
                          article_url=rows[0]["source_url"])
            with patch.object(p, "_single_archived_photo", side_effect=[(None, ""), ("image", "link")]) as find:
                self.assertEqual(p._archived_lead_photo(option), ("image", "link"))
                self.assertEqual(find.call_args.args[0]["article_url"], rows[3]["source_url"])

    def test_archive_pair_must_match_the_selected_story_before_publication(self):
        import json
        import tempfile
        from pathlib import Path
        from en_sync import sync_approved_pt_to_en
        from publisher import get_approved_post
        day = "2026-12-11"
        story = dict(title="Título", year="2012", category="POLÍTICA", source_news_date_verified=True,
                     article_url="https://www.publico.pt/2012/12/11/noticia/decisao-1234567",
                     source_news_date="2012-12-11", body="texto " * 202 + "fim.", caption="Legenda.",
                     image_url="https://example.org/pt.jpg", title_en="Headline", summary_en="Lead.",
                     body_en="text " * 185 + "end.", caption_narrative_en="Caption.")
        posts = [dict(id=f"pt_{day}_1", lang="pt", status="approved", selected_option=1,
                      options=[{}, story], date=day, slot=1)]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "pending.json"

            def allowed(lang):
                path.write_text(json.dumps(posts), encoding="utf-8")
                return get_approved_post(lang, 1, day, path)[0] is not None

            self.assertFalse(allowed("pt"))
            with patch("en_sync.ensure_option_en_fields"):
                self.assertEqual(sync_approved_pt_to_en(posts, pool=object(), render_images=False), 1)
            en = posts[1]["options"][0]
            self.assertEqual(en["caption_narrative_en"], story["caption_narrative_en"])
            self.assertFalse(allowed("en"))
            en["image_url"] = "https://example.org/en.jpg"
            self.assertTrue(allowed("pt"))
            self.assertTrue(allowed("en"))
            en["article_url"] = "https://example.org/different"
            self.assertFalse(allowed("pt"))
            en["article_url"] = story["article_url"]
            en["source_news_date"] = "2012-12-10"
            self.assertFalse(allowed("en"))
            en["source_news_date"] = story["source_news_date"]
            posts[0]["selected_option"] = -1
            self.assertFalse(allowed("en"))
            self.assertFalse(allowed("pt"))
            posts[0]["selected_option"] = 1
            posts[0]["status"] = "published"
            self.assertTrue(allowed("en"))
            posts[1]["status"] = "pending"
            self.assertTrue(allowed("pt"))  # retry missing platforms

    def test_unusual_urls_are_retained_without_trusting_the_capture_date(self):
        from publisher import _capture_candidate
        sources = [{"domain": "publico.pt"}]
        seen = set()
        item = dict(url="https://publico.pt/?id=123", timestamp="20101211010101", digest="-")
        for stamp in ("20101211010101", "20101211020202"):
            result = _capture_candidate(dict(item, timestamp=stamp), sources, seen, 12, 11, 2010)
            self.assertTrue(result["uncertain_path"])
            self.assertFalse(result["publication_hint"])
        self.assertIsNone(_capture_candidate(dict(item, url="https://other.example/?publico.pt"),
                                             sources, seen, 12, 11, 2010))

    def test_audience_interest_precedes_badge_in_slot_selection(self):
        options = [dict(year="2000", title="Conselho revê acesso aos transportes públicos",
                        editorial_tier="high", audience_interest_score=77, relevance=dict(weighted_score=90)),
                   dict(year="2013", title="Governo aumenta bolsas de estudo universitárias",
                        editorial_tier="high", audience_interest_score=84, relevance=dict(weighted_score=30))]
        self.assertEqual(p.select_diverse_slot_options(options, date(2026, 12, 11), [], [1])[1][0]["year"], "2013")

    def test_headline_may_use_full_name_only_if_supported_by_lead(self):
        source = dict(_source_headline="Júri distingue investigadora portuguesa",
                      _source_context="A investigadora Maria Matos foi distinguida pelo instituto regional.",
                      title="Investigadora Maria Matos distinguida pelo instituto")
        self.assertTrue(p._source_supports_generated_headline(source)[0])
        self.assertFalse(p._source_supports_generated_headline(dict(source,
                         title="Investigadora Maria Lopes distinguida pelo instituto"))[0])
        self.assertFalse(p._source_supports_generated_headline(dict(source,
                         title="Investigadora Maria Matos contratada pelo instituto"))[0])

    def test_proofreading_matches_edits_to_original_ids_and_drops_rejections(self):
        fields = dict(title="Título original", caption="Texto", summary="Resumo", overlay_description="Descrição")
        drafts = [dict(fields, idx=0, rejected=True), dict(fields, idx=2), dict(fields, idx=1, highlight_text="original")]
        edits = [dict(fields, idx=1, verdict="correct", title="Título revisto"), dict(idx=0, verdict="reject")]
        with patch.object(p, "decisions", return_value=edits) as check:
            result = p._proofread_drafts(drafts, [{"source": i} for i in range(3)], "pt", date(2026, 12, 11))
        self.assertEqual([x["source"] for x in check.call_args.args[5]], [2, 1])
        self.assertEqual([(x["idx"], x["title"], x["highlight_text"]) for x in result], [(1, "Título revisto", "")])
        self.assertEqual(drafts[2]["title"], "Título original")

    def test_reaction_headline_does_not_create_a_second_event(self):
        first = dict(year="2000", title="Instituição saúda distinção de Maria Lopes",
                     summary="Maria Lopes foi distinguida pelo júri do concurso no sábado.")
        second = dict(year="2000", title="Prémio entregue a Maria Lopes",
                      summary="A investigadora Maria Lopes foi distinguida em Lisboa pelo trabalho publicado.")
        other = dict(year="2000", title="Maria Lopes escolhida para cargo internacional",
                     summary="Maria Lopes foi nomeada para a direção da organização.")
        self.assertEqual(p._distinct_reports([first, second, other]), [first, other])

    def test_domestic_editorial_interest_is_separate_from_historical_badge(self):
        story = dict(editorial_tier="high", audience_scope="portugal", audience_interest_score=85,
                     relevance=dict(weighted_score=24, level=5))
        self.assertFalse(p._is_high_quality_candidate(story))
        story["relevance"]["weighted_score"] = 35
        self.assertTrue(p._is_high_quality_candidate(story))
        self.assertTrue(p._is_high_quality_candidate(dict(story, audience_interest_score=75)))
        self.assertFalse(p._is_high_quality_candidate(dict(story, audience_interest_score=74)))
        self.assertFalse(p._is_high_quality_candidate(dict(story, audience_scope="international", audience_interest_score=90)))
        self.assertTrue(p._is_high_quality_candidate(dict(story, audience_scope="international", audience_interest_score=90,
                                                         relevance=dict(weighted_score=85, level=2))))

    def test_preliminary_screen_defers_final_interest_to_independent_review(self):
        domestic = dict(editorial_tier="high", audience_scope="portugal", audience_interest_score=60,
                        relevance=dict(weighted_score=40, level=4))
        self.assertTrue(p._eligible_for_independent_review(domestic))
        self.assertFalse(p._is_high_quality_candidate(domestic))
        international = dict(domestic, audience_scope="international", audience_interest_score=75)
        self.assertFalse(p._eligible_for_independent_review(international))
        international["relevance"] = dict(weighted_score=70, level=3)
        self.assertTrue(p._eligible_for_independent_review(international))
        self.assertFalse(p._is_high_quality_candidate(international))

    def test_multiple_sources_for_one_event_only_occupy_one_slot(self):
        first = dict(year="2020", title="Conselho altera regras de acesso aos transportes",
                     summary="O Conselho alargou o acesso aos transportes urbanos a 20 municípios até 2024.")
        second = dict(year="2020", title="Conselho estende acesso à rede regional",
                      summary="A decisão do Conselho sobre acesso aos transportes urbanos abrange 20 municípios até 2024.")
        independent = dict(year="2020", title="Conselho altera acesso a bolsas escolares",
                           summary="O Conselho reviu o acesso às bolsas escolares em 20 distritos até 2024.")
        new_year = dict(first, year="2021")
        self.assertEqual(p._distinct_reports([first, second, independent, new_year]), [first, independent, new_year])
        self.assertEqual(p._distinct_reports([second, independent]), [second, independent])

    def test_daily_run_repairs_missing_pt_options_before_suggestions(self):
        from scripts.next_review_date import next_review_date
        first, later = date(2026, 12, 12), date(2026, 12, 13)
        posts = [dict(date=first.isoformat(), slot=i, lang="pt", options=[{}]*5,
                      editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION) for i in (1, 2)]
        posts.extend([dict(date=later.isoformat(), slot=1, lang="pt", options=[{}]*5,
                           editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION),
                      dict(date=later.isoformat(), slot=2, lang="en", options=[{}]*5)])
        self.assertEqual(next_review_date(posts, first), later)
        posts.append(dict(date=later.isoformat(), slot=2, lang="pt", options=[{}]*5,
                          editorial_pipeline_version=p.EDITORIAL_PIPELINE_VERSION))
        self.assertEqual(next_review_date(posts, first), first)
        for post in posts:
            post["external_suggestions"] = [{}]*3
        self.assertEqual(next_review_date(posts, first), date(2026, 12, 14))

    def test_archive_capture_or_url_alone_cannot_validate_publication(self):
        target = date(2026, 12, 11)
        story = dict(source_platform="arquivo.pt", year="2021", source_published_at="2021-12-11",
                     archive_capture_at="20211211123456", source_url_date="2021-12-11")
        self.assertFalse(p._source_publication_date_matches(story, target))
        story.update(source_date_evidence="meta:pubdate", publication_evidence=[["2021-12-10", "meta:pubdate"]])
        self.assertFalse(p._source_publication_date_matches(story, target))
        story["publication_evidence"][0][0] = "2021-12-11"
        self.assertEqual(p._source_publication_date_matches(story, target), "2021-12-11")

    def test_verified_reserve_never_borrows_another_articles_image(self):
        option = dict(year="2020", source_news_date_verified=True, article_url="https://example.org/a")
        other = dict(year="2020", source_url="https://example.org/b")
        self.assertIsNone(p.match_option_to_article(option, [other]))
        exact = dict(other, source_url=option["article_url"])
        self.assertIs(p.match_option_to_article(option, [other, exact]), exact)

    def test_external_suggestions_share_three_slots_between_context_and_anniversaries(self):
        contextual = [{"title": f"Atualidade {i}", "suggestion_type": "contextual"} for i in range(4)]
        anniversary = [{"title": f"Efeméride {i}", "suggestion_type": "anniversary"} for i in range(4)]
        with patch.object(p, "generate_archive_contextual_suggestions", return_value=contextual), \
             patch.object(p, "generate_external_day_suggestions", return_value=anniversary):
            rows = p.generate_day_suggestions(date(2026, 12, 11), "pt")
        self.assertEqual(len(rows), 3)
        self.assertEqual([row["suggestion_type"] for row in rows], ["contextual"] * 3)

    def test_anniversaries_fill_only_missing_contextual_suggestions(self):
        contextual = [{"title": f"Atualidade {i}", "suggestion_type": "contextual"} for i in range(2)]
        anniversary = [{"title": "Efeméride", "suggestion_type": "anniversary"}]
        with patch.object(p, "generate_archive_contextual_suggestions", return_value=contextual), \
             patch.object(p, "generate_external_day_suggestions", return_value=anniversary):
            rows = p.generate_day_suggestions(date(2026, 12, 11), "pt")
        self.assertEqual([row["suggestion_type"] for row in rows], ["contextual", "contextual", "anniversary"])

    def test_topic_diversity_is_preferred_but_does_not_leave_review_slots_empty(self):
        words = ["Zephyrus", "Quartz", "Nimbus", "Cobalt", "Velvet",
                 "Orchid", "Comet", "Harbor", "Meadow", "Beacon"]
        options = [
            {"title": f"COVID Público evento {word}", "_source_headline": f"COVID Público evento {word}",
             "summary": "Relato sobre a pandemia de COVID-19.",
             "category": "SOCIEDADE", "year": str(2000 + i), "article_url": f"https://example.org/{i}",
             "audience_interest_score": 75, "editorial_tier": "high"}
            for i, word in enumerate(words)
        ]
        slots = p.select_diverse_slot_options(options, date(2026, 12, 11), [], [1, 2])
        self.assertEqual([len(slots.get(i, [])) for i in (1, 2)], [5, 5])
        self.assertEqual(len({option["article_url"] for values in slots.values() for option in values}), 10)

    def test_calendar_evidence_rejects_ambiguous_dates_and_mismatched_year(self):
        source = date(2020, 12, 11)
        self.assertFalse(p._event_date_is_in_evidence("A decisão ocorreu a 12/11/2020.", source))
        self.assertFalse(p._event_date_is_in_evidence("A decisão ocorreu a 11/12/2020.", source))
        self.assertTrue(p._event_date_is_in_evidence("A decisão ocorreu a 11 de dezembro de 2020.", source))
        self.assertTrue(p._event_date_is_in_evidence("The decision was taken on December 11, 2020.", source))
        row = dict(day=11, month=12, historical_date="2020-12-10", year="2020", title="Notícia")
        post = p.normalize_pending_post(dict(date="2026-12-11", options=[], external_suggestions=[row]))
        self.assertEqual(post["external_suggestions"], [])

    def test_independent_review_rejects_wrong_target_or_impossible_chronology(self):
        target = date(2026, 12, 11)
        item = dict(_source_headline="Título", _source_context="Fonte", summary="Facto",
                    source_news_date="2025-12-11", source_date_evidence="meta:pubdate",
                    _risk="", source_profile="example.org", editorial_tier="high", audience_scope="portugal",
                    audience_interest_score=80, relevance=dict(weighted_score=45, level=4))
        def verify(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
            self.assertEqual(records[0]["years_before_edition"], 1)
            row = dict(verdict="reject", edition="2026-12-11", current_relevance=False,
                       source_match=True, independent_interest=80, reason="Ano posterior à data editorial.")
            self.assertFalse(valid(row))
            self.assertFalse(valid(dict(row, edition="2025-12-11", reason="Fraca relevância.")))
            row.update(verdict="accept", current_relevance=True, reason="Consequência concreta.")
            self.assertTrue(valid(row))
            return [dict(row, idx=0)]
        with patch.object(p, "decisions", side_effect=verify):
            self.assertEqual(p._red_team_editorial_review([item], "pt", target), [item])

    def test_proofread_accepts_complete_unlabelled_correction_only(self):
        target = date(2026, 12, 15)
        def verify(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
            correction = dict(title="Título", overlay_description="Descrição", summary="Resumo", caption="Texto")
            self.assertTrue(valid(correction))
            self.assertEqual(correction["verdict"], "correct")
            self.assertFalse(valid(dict(title="Título")))
            return [dict(correction, idx=0)]
        with patch.object(p, "decisions", side_effect=verify):
            result = p._proofread_drafts([dict(idx=0, title="Antigo", overlay_description="Antiga",
                                                summary="Antigo", caption="Antigo")], [{}], "pt", target)
        self.assertEqual(result[0]["title"], "Título")

    def test_conditional_links_require_specific_shared_evidence(self):
        self.assertFalse(p._has_specific_context_overlap("Condenação por corrupção na Rússia", "Bem-estar dos portugueses"))
        self.assertTrue(p._has_specific_context_overlap("Parlamento aprova orçamento regional",
                                                       "Debate sobre orçamento regional no Parlamento"))

    def test_conditional_audit_rejects_unsupported_links(self):
        pair = ({"title": "Registo histórico", "trigger": "Fonte", "relevance_reason": "Ligação proposta", "event_phase": "decisão"},
                {"title": "Notícia atual", "summary": "Fonte atual"})
        def review(pool, stage, day, lang, prompt, records, valid, size, **kwargs):
            row = dict(idx=0, same_event=False, direct_link=False, supported=True, reason="Tema amplo.")
            self.assertFalse(valid(row))
            return [row]
        with patch.object(p, "decisions", side_effect=review):
            self.assertEqual(p._audit_contextual_pairs([pair], date(2026, 12, 15), "pt"), [])

    def test_relative_time_is_detected_in_historical_copy(self):
        self.assertTrue(p.has_relative_time("O prémio foi anunciado hoje"))
        self.assertFalse(p.has_relative_time("O prémio distinguiu a obra"))

    def test_resolution_headline_keeps_its_procedural_status(self):
        item = dict(_source_headline="Parlamento aprova projeto de resolução sobre carreiras",
                    _source_context="O Parlamento aprovou um projeto de resolução que recomenda uma medida.",
                    title="Parlamento aprova nova regra para carreiras", year="2020",
                    article_url="https://example.org/news")
        self.assertFalse(p._source_supports_generated_headline(item)[0])
        item["title"] = "Parlamento aprova resolução sobre carreiras"
        self.assertTrue(p._source_supports_generated_headline(item)[0])

    def test_headlines_require_identified_subject_and_attributed_quotes(self):
        self.assertFalse(p._is_valid_option_title("O prémio é repartido com o meu irmão"))
        self.assertFalse(p._is_valid_option_title("É portuguesa, transforma hotéis e vence prémio"))
        self.assertTrue(p._is_valid_option_title("Investigadora explica a descoberta premiada"))
        self.assertTrue(p._is_valid_option_title("Ministra disse que o nosso país apoiará a medida"))

    def test_source_headline_fallback_still_checks_the_evidence(self):
        target = date(2026, 12, 15)
        source = dict(_source_headline="Parlamento aprova novo regime de apoios às famílias")
        draft = dict(title="Governo corta apoios às famílias", _source_headline=source["_source_headline"],
                     _source_context="O Parlamento aprovou um novo regime de apoios às famílias.",
                     year="2020", article_url="https://example.org/news", highlight_text="corta")
        repaired = p._restore_supported_source_headline(draft, source, "pt", target)
        self.assertEqual(repaired["title"], source["_source_headline"])
        self.assertEqual(repaired["highlight_text"], "")
        self.assertEqual(p._restore_supported_source_headline(draft, dict(_source_headline="Título..."),
                                                              "pt", target), draft)

    def test_only_the_chosen_approved_item_is_finalized(self):
        def entry(slot, status):
            return dict(id=f"pt_2026-12-11_{slot}", date="2026-12-11", slot=slot, lang="pt",
                        selected_option=1, options=[{}, {"source_news_date_verified": True}], status=status)
        posts = [entry(1, "approved"), entry(2, "pending")]
        def prepare(opt, **kwargs):
            opt.update(body="texto " * 201 + "fim.", body_en="text " * 185 + "end.", title_en="Headline",
                       summary_en="Description", caption_narrative_en="Caption")
        def sync(pair, **kw):
            pair.append(dict(
                id="en_2026-12-11_1", lang="en", status="approved", selected_option=0,
                options=[{
                    "title_en": "Headline", "summary_en": "Description",
                    "body_en": "text " * 185 + "end.",
                    "caption_narrative_en": "Caption", "image_url": "https://example.org/image.jpg",
                }],
            ))
            return 1
        with patch.object(p, "generate_option_body_with_ai", side_effect=prepare) as draft, \
             patch.object(p, "sync_approved_pt_to_en", side_effect=sync):
            self.assertEqual(p.finalize_approved_editions(posts), (True, []))
            draft.assert_called_once_with(posts[0]["options"][1], edition_date="2026-12-11")
        self.assertEqual(len(posts), 3)
        self.assertEqual(posts[0]["options"][0], {})
        self.assertNotIn("body", posts[1]["options"][1])

    def test_incomplete_translation_never_becomes_an_approved_pair(self):
        posts = [dict(id="pt_2026-12-11_1", date="2026-12-11", slot=1, lang="pt", status="approved",
                      options=[{"source_news_date_verified": True}])]
        def partial_body(option, **kwargs):
            option["body"] = "texto " * 210
            raise RuntimeError("temporary translation failure")
        with patch.object(p, "generate_option_body_with_ai", side_effect=partial_body), \
             patch.object(p, "sync_approved_pt_to_en") as sync:
            self.assertEqual(p.finalize_approved_editions(posts), (True, ["pt_2026-12-11_1"]))
            sync.assert_not_called()
        self.assertEqual(len(posts[0]["options"][0]["body"].split()), 210)

    def test_partial_english_sync_keeps_pt_progress_without_adding_english_pair(self):
        posts = [dict(id="pt_2026-12-11_1", date="2026-12-11", slot=1, lang="pt", status="approved",
                      options=[{"source_news_date_verified": True}])]
        def prepare(option, **kwargs):
            option.update(body="texto " * 210, body_en="text " * 204 + "complete.",
                          title_en="Headline", summary_en="Description",
                          caption_narrative_en="Caption")
        def partial_sync(pair, **kwargs):
            pair[0]["options"][0]["title_en"] = "Headline in progress"
            return 0
        with patch.object(p, "generate_option_body_with_ai", side_effect=prepare), \
             patch.object(p, "sync_approved_pt_to_en", side_effect=partial_sync):
            self.assertEqual(p.finalize_approved_editions(posts), (True, ["pt_2026-12-11_1"]))
        self.assertEqual(posts[0]["options"][0]["title_en"], "Headline in progress")
        self.assertEqual(len(posts), 1)

    def test_selected_history_contains_no_unchosen_titles(self):
        posts = [dict(id="pt_2026-10-23_1", date="2026-10-23", slot=1, lang="pt", status="approved",
                      human_choice_confirmed=True,
                      selected_option=0, options=[{"title": "Escolhida", "year": "2001"},
                                                  {"title": "Não escolhida", "year": "1999"}])]
        history = p.build_selected_history(posts)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["title"], "Escolhida")
        self.assertNotIn("other_titles", history[0])

    def test_draft_rows_use_their_source_indices(self):
        options = [
            {"_source_headline": f"Fonte {i}", "_source_context": f"Contexto {i}",
             "summary": f"Facto {i}", "category": "SOCIEDADE", "year": "2020",
             "relevance": {"level": 2}, "article_url": f"https://example.org/{i}",
             "title": f"Fonte {i}"}
            for i in range(2)
        ]
        row = {"idx": 1, "title": "Manchete da fonte 1", "overlay_description": "Descrição factual.",
               "summary": "Resumo factual.", "caption": "Legenda factual.", "image_theme": "tema",
               "highlight_text": "fonte 1", "layout_preference": "template_1",
               "conditional_trigger": "", "breaking_candidate": False, "networks": []}
        with patch.object(p, "decisions", side_effect=[[row], [{"idx": 0, "verdict": "keep"}]]), \
             patch.object(p, "headline_summary_share_subject", return_value=True), \
             patch.object(p, "_is_valid_option_title", return_value=True), \
             patch.object(p, "_has_accidental_english_in_portuguese", return_value=False), \
             patch.object(p, "_has_internal_editorial_artifact", return_value=False), \
             patch.object(p, "_is_stale_or_non_action_story", return_value=False), \
             patch.object(p, "_source_supports_generated_headline", return_value=(True, "")):
            result = p._draft_selected_once(options, "pt", date(2026, 12, 11))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["article_url"], "https://example.org/1")

    def test_refreshed_approved_slot_keeps_the_human_choice_among_five_options(self):
        approved = {"selected_option": 2, "options": [
            {"title": f"Antiga {i}", "article_url": f"https://example.org/old/{i}"}
            for i in range(5)
        ], "shadow_recommendation": {"selected_option": 4,
                                     "article_url": "https://example.org/old/4"}}
        refreshed = [
            {"title": f"Nova {i}", "article_url": f"https://example.org/new/{i}"}
            for i in range(5)
        ]

        result, selected = p.preserve_approved_option(refreshed, approved)

        self.assertEqual(len(result), 5)
        self.assertEqual(result[0], approved["options"][2])
        self.assertEqual(result[1], approved["options"][4])
        self.assertEqual(selected, 0)
        self.assertEqual(result[2:], refreshed[:3])

    def test_archive_pending_approved_slots_are_stale_in_monthly_and_daily_flows(self):
        target = "2027-03-12"
        existing = {
            f"pt_{target}_1": {"status": "approved", "archive_scan_pending": True},
            f"pt_{target}_2": {"status": "approved", "archive_scan_pending": True},
            "pt_2027-03-13_1": {"status": "approved", "archive_scan_pending": False},
            "pt_2027-03-13_2": {"status": "pending", "archive_scan_pending": False,
                                "editorial_pipeline_version": p.EDITORIAL_PIPELINE_VERSION,
                                "editorial_selection_version": p.EDITORIAL_SELECTION_VERSION},
        }

        stale = p.stale_editorial_slot_ids(existing, "pt", target)

        self.assertEqual(stale, {f"pt_{target}_1", f"pt_{target}_2"})

    def test_monthly_archive_retry_refreshes_approved_slots_and_keeps_both_prior_picks(self):
        target = date(2027, 3, 12)
        posts = []
        for slot in (1, 2):
            old_options = [
                {"title": f"Escolha antiga {slot}-{index}",
                 "article_url": f"https://example.org/old/{slot}/{index}"}
                for index in range(5)
            ]
            posts.append({
                "id": f"pt_{target}_{slot}", "date": str(target), "slot": slot, "lang": "pt",
                "status": "approved", "selected_option": 2, "human_choice_confirmed": True,
                "options": old_options, "archive_scan_complete": False, "archive_scan_pending": True,
                "shadow_recommendation": {
                    "selected_option": 4, "title": old_options[4]["title"],
                    "article_url": old_options[4]["article_url"], "edition": str(target),
                    "comparison_algorithm_version": "comparative-selection-v3",
                    "reason": "A recomendação anterior continua disponível.",
                    "factual_justification": "A fonte verificou o acontecimento.",
                },
            })
        sources = [{"title": f"Arquivo {index}", "article_url": f"https://example.org/source/{index}"}
                   for index in range(500)]
        fresh = [{"title": f"Nova opção {index}", "article_url": f"https://example.org/new/{index}"}
                 for index in range(10)]
        captured = {}

        def rank(news_items, _lang, **_kwargs):
            captured["archive_count"] = len(news_items)
            return fresh

        def save_queue(_path, value):
            captured["posts"] = value

        previous_cwd = os.getcwd()
        temporary = tempfile.TemporaryDirectory()
        try:
            os.chdir(temporary.name)
            with patch("sys.argv", ["pregenerator.py", "--lang", "pt"]), \
                 patch.object(p, "load_json", return_value=posts), \
                 patch.object(p, "load_pregeneration_state", return_value={}), \
                 patch.object(p, "determine_next_target_month", return_value=target), \
                 patch.object(p, "end_of_month", return_value=target), \
                 patch.object(p, "_edition_batches", return_value=iter([sources])), \
                 patch.object(p, "rank_all_stories_for_day", side_effect=rank), \
                 patch.object(p, "generate_day_suggestions",
                              return_value=[{"title": f"Sugestão {i}"} for i in range(3)]), \
                 patch.object(p, "select_diverse_slot_options",
                              return_value={1: fresh[:5], 2: fresh[5:]}), \
                 patch.object(p, "prepare_options_for_review", side_effect=lambda options, *_a, **_k: options), \
                 patch.object(p, "compare_shadow_recommendations", return_value=None), \
                 patch.object(p, "finalize_approved_editions", return_value=(False, [])), \
                 patch.object(p, "save_json", side_effect=save_queue), \
                 patch.object(p, "save_pregeneration_state"), \
                 patch.object(p, "generate_review_files"):
                p.main()
        finally:
            os.chdir(previous_cwd)
            temporary.cleanup()

        self.assertEqual(captured["archive_count"], 500)
        refreshed = {post["slot"]: post for post in captured["posts"]}
        self.assertEqual(set(refreshed), {1, 2})
        for slot, post in refreshed.items():
            self.assertEqual(post["status"], "approved")
            self.assertEqual(post["selected_option"], 0)
            self.assertEqual(post["options"][0]["article_url"], f"https://example.org/old/{slot}/2")
            self.assertEqual(post["options"][1]["article_url"], f"https://example.org/old/{slot}/4")
            self.assertEqual(post["shadow_recommendation"]["selected_option"], 1)
            self.assertEqual(post["archive_scan_pending"], False)
            self.assertTrue(post["shadow_recommendation_pending"])

    def test_reserves_are_scanned_before_drafting_and_used_for_replacements(self):
        target = date(2026, 12, 11)
        def article(i):
            return dict(source_published_at="2022-12-11", year="2022", title=f"Manchete {i}",
                        url=f"https://example.org/{i}", article_url=f"https://example.org/{i}")
        def reserve():
            yield [article(i) for i in range(8, 13)]
        def choose(items, *_):
            return {1: items[:5], 2: items[5:10]}
        def draft(items, *_):
            return [item for item in items if item["title"] != "Manchete 3"]
        with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.object(p, "_triage_all_dated_candidates", side_effect=lambda batch,*a,**kw: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], [])) as triage, \
             patch.object(p, "_analyse_sources", side_effect=lambda batch,*a: batch), \
             patch.object(p, "_red_team_editorial_review", side_effect=lambda batch,*a,**_kw: batch), \
             patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda batch, *a: batch[:10]), \
             patch.object(p, "select_diverse_slot_options", side_effect=choose), \
             patch.object(p, "_draft_selected", side_effect=draft) as writing:
            rows = p.rank_all_stories_for_day([article(i) for i in range(9)], "pt",
                                              current_date=target, further_batches=reserve())
        self.assertEqual(len(rows), 10)
        self.assertNotIn("Manchete 3", [item["title"] for item in rows])
        self.assertEqual(len({x["url"] for c in triage.call_args_list for x in c.args[0]}), 13)
        self.assertEqual([len(c.args[0]) for c in writing.call_args_list], [10, 1])

    def test_all_dated_waves_triaged_before_deep_analysis_of_best(self):
        target = date(2026, 12, 11)
        def article(i):
            return {"source_published_at": "2020-12-11", "year": "2020",
                    "title": f"Manchete {i}", "summary": f"Facto {i}",
                    "category": "SOCIEDADE", "url": f"https://example.org/{i}",
                    "article_url": f"https://example.org/{i}", "audience_interest_score": 80,
                    "editorial_tier": "high", "_triage_score": 5 if i == 24 else 3}
        consumed_reserve = []
        def reserve():
            consumed_reserve.append(True)
            yield [article(24)]
        def discovery():
            yield []
        def choose(items, *_):
            return {1: items[:5], 2: items[5:10]}
        with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.dict(p.os.environ, {"PREGENERATOR_REVIEW_BATCH_SIZE": "12", "PREGENERATOR_EXTERNAL_TRIAGE_GROUP_SIZE": "24"}), \
             patch.object(p, "_triage_all_dated_candidates", side_effect=lambda batch,*args,**kw: ([dict(x, _triage_score=x.get("_triage_score", 4), _triage_reason="Fonte verificada") for x in batch], [])) as triage, \
             patch.object(p, "_analyse_sources", side_effect=lambda batch,*args: batch) as analysis, \
             patch.object(p, "_red_team_editorial_review", side_effect=lambda batch,*args,**_kw: batch), \
             patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda batch, *a: batch[:10]), \
             patch.object(p, "select_diverse_slot_options", side_effect=choose), \
             patch.object(p, "_draft_selected", side_effect=lambda batch,*args: batch):
            result = p.rank_all_stories_for_day([article(i) for i in range(24)], "pt",
                                                current_date=target, further_batches=reserve(),
                                                discovery_batches=discovery())
        self.assertEqual(len(result), 10)
        self.assertTrue(consumed_reserve)
        self.assertEqual([len(c.args[0]) for c in triage.call_args_list], [24, 1])
        self.assertEqual(sum(len(c.args[0]) for c in analysis.call_args_list), 25)
        self.assertIn("Manchete 24", [item["title"] for item in result])

    def test_verified_sources_are_triaged_before_remote_discovery_finishes(self):
        target = date(2026, 12, 11)
        def article(i):
            return {"source_published_at": "2020-12-11", "year": "2020",
                    "title": f"Manchete verificada {i}",
                    "url": f"https://example.org/verified/{i}"}
        def interrupted_discovery():
            from editorial_runtime import ProviderFailure
            raise ProviderFailure("archive_scan_incomplete")
            yield []
        def triage_batch(batch, *_args, **_kwargs):
            return ([dict(row, _triage_score=4, _triage_reason="Fonte verificada") for row in batch], [])
        from editorial_runtime import ProviderFailure
        with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.object(p, "_triage_all_dated_candidates", side_effect=triage_batch) as triage:
            with self.assertRaises(ProviderFailure):
                p.rank_all_stories_for_day(
                    [article(i) for i in range(120)], "pt", current_date=target,
                    discovery_batches=interrupted_discovery())
        self.assertEqual(triage.call_count, 1)
        self.assertEqual(len(triage.call_args.args[0]), 120)

    def test_verified_pool_can_finish_review_while_archive_replay_is_deferred(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        previous_cwd = os.getcwd()
        self.addCleanup(os.chdir, previous_cwd)
        os.chdir(temporary.name)
        target = date(2026, 12, 11)
        def article(i):
            return {"source_published_at": "2020-12-11", "year": "2020",
                    "title": f"Manchete verificada {i}", "summary": f"Facto confirmado {i}",
                    "category": "SOCIEDADE", "url": f"https://example.org/verified/{i}",
                    "article_url": f"https://example.org/verified/{i}", "audience_interest_score": 80,
                    "editorial_tier": "high", "_triage_score": 4}

        def interrupted_discovery():
            from editorial_runtime import ProviderFailure
            raise ProviderFailure("archive_scan_incomplete")
            yield []

        def choose(items, *_):
            return {1: items[:5], 2: items[5:10]}

        discovery_status = {}
        with patch.object(p.nvidia_pool, "has_keys", return_value=True), \
             patch.dict(p.os.environ, {"PREGENERATOR_EXTERNAL_TRIAGE_GROUP_SIZE": "24"}), \
             patch.object(p, "_triage_all_dated_candidates",
                          side_effect=lambda batch,*a,**kw: ([dict(x, _triage_score=4,
                                                                    _triage_reason="Fonte verificada") for x in batch], [])), \
             patch.object(p, "_analyse_sources", side_effect=lambda batch,*a: batch), \
             patch.object(p, "_red_team_editorial_review", side_effect=lambda batch,*a,**_kw: batch), \
             patch.object(p, "_choose_global_editorial_candidates", side_effect=lambda batch,*a: batch[:10]), \
             patch.object(p, "select_diverse_slot_options", side_effect=choose), \
             patch.object(p, "_draft_selected", side_effect=lambda batch,*a: batch):
            result = p.rank_all_stories_for_day(
                [article(i) for i in range(24)], "pt", current_date=target,
                discovery_batches=interrupted_discovery(), allow_partial_pool=True,
                discovery_status=discovery_status,
            )

        self.assertEqual(len(result), 10)
        self.assertFalse(discovery_status["archive_scan_complete"])
        self.assertEqual(discovery_status["archive_scan_error"], "archive_scan_incomplete")
        self.assertEqual(discovery_status["verified_sources"], 24)

    def test_reused_url_is_not_a_duplicate_across_publication_years(self):
        source = dict(year="2020", source_published_at="2020-12-11", title="Primeira notícia",
                      url="https://example.org/article")
        later = dict(source, year="2021", source_published_at="2021-12-11", title="Segunda notícia")
        with patch.object(p, "triage", side_effect=lambda pool, items, *args, **kwargs: (items, [])):
            rows, deferred = p._triage_all_dated_candidates([source, source, later], "pt", date(2026, 12, 11))
        self.assertEqual(rows, [source, later])
        self.assertEqual(deferred, [])
